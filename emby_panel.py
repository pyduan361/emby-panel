#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Emby 管理面板 · 后端服务
====================================================
纯 Python 3 标准库实现，零第三方依赖。

功能：
  · Emby API 反向代理（API Key 只存在服务端，浏览器拿不到）
  · 面板登录（首次启动设置密码）
  · 用户管理：新增 / 启用禁用 / 改密码 / 删除 / 管理员与用户白名单排序 / 播放策略 / 配额 / 到期时间
  · 邀请码注册：生成邀请码 → 用户自助注册 → 自动建号并套用策略
  · 媒体库：查看 / 全库扫描 / 单库刷新元数据
  · 会话与统计：活跃会话、停止播放、播放历史、按用户/按天统计
  · 设备管理：查看 / 删除设备（强制登出）
  · 播放器黑白名单：按客户端/设备名拦截播放（黑名单 / 白名单两种模式）
  · 每日观看配额：超额自动停止播放
  · 服务器运维：计划任务、重启、清理缓存、日志查看

用法：
    python3 emby_panel.py --host 127.0.0.1 --port 8097

在 DSH 内嵌 Python 中常驻运行见 run_panel.py / README.md
"""

from __future__ import annotations

import argparse
import atexit
import base64
import builtins
import datetime as _dt
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "2.1.0"
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from admin_features import AdminFeatures
from billing import Billing, default_billing, BillError
from gateway import GatewayManager, default_gateway
from panel_v2 import PanelV2, default_risk, enforce_keepalive
PUBLIC_DIR = BASE_DIR / "public"
RUNTIME_KEY = "__emby_panel_runtime__"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8097

# 邀请码字符集（去掉容易混淆的 0/O/1/I）
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# 静态资源内存缓存：文件 → (签名, 原文, gzip 版本, ETag)。
# 面板前端只有几个文件，却每次刷新都要读盘 + 序列化，缓存后首字节几乎是内存拷贝。
_STATIC_CACHE: dict = {}
_STATIC_CACHE_LIMIT = 64


def _static_asset(target: Path):
    try:
        stat = target.stat()
    except OSError:
        raise ApiError(404, "文件不存在")
    signature = (int(stat.st_mtime), stat.st_size)
    hit = _STATIC_CACHE.get(str(target))
    if hit and hit[0] == signature:
        return hit[1], hit[2], hit[3]
    raw = target.read_bytes()
    gz = gzip.compress(raw, 6) if len(raw) > 1024 else b""
    etag = '"%x-%x"' % (int(stat.st_mtime * 1000), stat.st_size)
    if len(_STATIC_CACHE) >= _STATIC_CACHE_LIMIT:
        _STATIC_CACHE.clear()
    _STATIC_CACHE[str(target)] = (signature, raw, gz, etag)
    return raw, gz, etag



# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def now_ts() -> int:
    return int(time.time())


def iso_local(ts: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def parse_iso(value) -> int:
    """把 ISO 时间（含 Z / 时区）转成时间戳，失败返回 0。"""
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    if not s:
        return 0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(_dt.datetime.fromisoformat(s).timestamp())
    except Exception:
        return 0


def bounded_int(value, default: int, low: int, high: int, label: str = "数值") -> int:
    """Parse user supplied integer values and turn malformed input into 400."""
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ApiError(400, "%s必须是整数" % label)
    return max(low, min(high, number))


def today_str() -> str:
    return time.strftime("%Y-%m-%d", time.localtime())


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "*" * len(value)
    return value[:3] + "****" + value[-4:]


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000)
    return "pbkdf2$200000$%s$%s" % (salt, dk.hex())


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, rounds, salt, digest = stored.split("$")
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False


def wildcard_match(pattern: str, text: str) -> bool:
    """支持 * 通配符的忽略大小写匹配。"""
    pat = pattern.strip().lower()
    if not pat:
        return False
    if "*" in pat or "?" in pat:
        regex = "^" + re.escape(pat).replace(r"\*", ".*").replace(r"\?", ".") + "$"
        return re.search(regex, text.lower()) is not None
    return pat in text.lower()


def local_ip_addresses() -> list:
    """尽力枚举本机的局域网 IPv4 地址（用于打印可访问地址）。"""
    ips = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            ip = info[4][0]
            if ip and ip not in ips and not ip.startswith("127.") and ":" not in ip:
                ips.append(ip)
    except Exception:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.settimeout(1.5)
        probe.connect(("8.8.8.8", 80))
        ip = probe.getsockname()[0]
        if ip and ip not in ips and not ip.startswith("127."):
            ips.insert(0, ip)
        probe.close()
    except Exception:
        pass
    return ips


# ---------------------------------------------------------------------------
# JSON 持久化
# ---------------------------------------------------------------------------

class JsonStore:
    """JSON 持久化。

    大站点（数百到上千用户）的 state.json 里 90% 体积是播放历史，每 30 秒全量
    序列化 + 写盘会长时间持有锁，直接把接口拖慢。这里的策略是：
      · save()      关键数据（配置、用户、订单）立即落盘；
      · save_soon() 高频数据（播放历史、违规记录）合并延迟落盘，且写盘在独立线程，
                    请求线程只做一次内存引用操作，不等磁盘。
    """

    def __init__(self, path: Path, default: dict, skip_keys=None):
        self.path = path
        self.lock = threading.RLock()
        self._flush_lock = threading.Lock()
        self._flush_pending = False
        self._closed = False
        self.skip_keys = set(skip_keys or ())
        self.data = json.loads(json.dumps(default))
        if path.exists():
            try:
                loaded = json.loads(path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except Exception:
                pass
        self.save()

    def _dump(self, pretty: bool) -> str:
        data = self.data
        if self.skip_keys:
            data = {k: v for k, v in self.data.items() if k not in self.skip_keys}
        if pretty:
            return json.dumps(data, ensure_ascii=False, indent=2)
        # 紧凑格式：体积约为缩进版的 60%，序列化快 3 倍以上
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    def save(self, pretty: bool = True) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(self._dump(pretty), "utf-8")
            os.replace(tmp, self.path)
            self._flush_pending = False

    def save_soon(self, delay: float = 2.0) -> None:
        """合并写盘：delay 秒内的多次调用只写一次，且不阻塞调用方。"""
        if self._closed:
            return
        with self._flush_lock:
            if self._flush_pending:
                return
            self._flush_pending = True

        def run():
            try:
                self.save()
            except Exception:
                traceback.print_exc()
            finally:
                with self._flush_lock:
                    self._flush_pending = False

        timer = threading.Timer(max(0.2, delay), run)
        timer.daemon = True
        timer.start()

    def flush(self) -> None:
        """进程退出前把待写数据落盘。"""
        self._closed = True
        try:
            self.save()
        except Exception:
            pass


def default_config() -> dict:
    return {
        "emby_url": "",
        "api_key": "",
        "verify_ssl": True,
        "panel_password": "",
        "enforcement": {
            "enabled": False,
            "mode": "blacklist",   # blacklist | whitelist
            "list": [],            # 客户端 / 设备名关键词，支持 * 通配
            "action": "stop",      # stop
            "interval": 30,        # 巡检间隔（秒）
        },
        "registration": {"enabled": True},
        "gateway": default_gateway(),
        "risk": default_risk(),
        "notifications": {"expiry_notice_days": 3, "webhook_url": "", "concurrency_notice": True},
        # 容量与性能：面向「先 600 人、后续继续加人」的站点，这些值可以直接在设置里调
        "capacity": {
            "expected_users": 600,       # 预期账号规模，用于自动调节巡检频率
            "history_max": 60000,        # 播放历史保留条数上限
            "history_days": 90,          # 播放历史保留天数
            "page_size": 50,             # 用户列表默认每页条数
            "users_cache_ttl": 3,        # Emby 用户快照缓存秒数
            "monitor_interval": 30,      # 巡检基础间隔（秒）
        },
    }


def default_state() -> dict:
    return {
        "invites": [],
        "users_meta": {},
        "history": [],
        "active": {},
        "violations": [],
        "stopped": {},
        "policy_templates": [],
        "renewal_codes": [],
        "audit_log": [],
        "notices_sent": [],
        "gw_devices": {},
    }


# ---------------------------------------------------------------------------
# 错误
# ---------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class EmbyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------------------
# Emby 客户端
# ---------------------------------------------------------------------------

class Emby:
    def __init__(self, base_url: str, api_key: str, verify_ssl: bool = True):
        self.base = (base_url or "").rstrip("/")
        self.key = api_key or ""
        self.verify_ssl = verify_ssl

    def _context(self):
        if self.base.lower().startswith("https:") and not self.verify_ssl:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        return None

    def call(self, method: str, path: str, body=None, timeout: int = 10, raw: bool = False, extra_headers: dict | None = None):
        if not self.base:
            raise EmbyError(0, "尚未配置 Emby 服务器地址，请到「设置」页填写")
        url = self.base + path
        data = None
        headers = {"Accept": "application/json", "User-Agent": "EmbyPanel/%s" % VERSION}
        if self.key:
            headers["X-Emby-Token"] = self.key
        if extra_headers:
            headers.update({str(k): str(v) for k, v in extra_headers.items()})
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._context()) as resp:
                payload = resp.read()
                if raw:
                    return payload, resp.headers.get("Content-Type", "application/octet-stream")
                if not payload:
                    return {}
                ctype = resp.headers.get("Content-Type", "")
                if "json" in ctype:
                    return json.loads(payload.decode("utf-8"))
                try:
                    return json.loads(payload.decode("utf-8"))
                except Exception:
                    return payload
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw_body = exc.read().decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw_body)
                    detail = parsed.get("message") or parsed.get("Message") or raw_body
                except Exception:
                    detail = raw_body
            except Exception:
                pass
            if exc.code == 401:
                raise EmbyError(401, "Emby 拒绝了请求（API Key 无效或无权限）")
            if exc.code == 404:
                raise EmbyError(404, "Emby 接口不存在（%s），可能是版本不支持" % path)
            raise EmbyError(exc.code, "Emby 返回 %s：%s" % (exc.code, (detail or "").strip()[:300]))
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise EmbyError(0, "连接 Emby 超时（%d 秒）：服务器过载、地址不可达或被防火墙拦截" % timeout)
            if isinstance(reason, ConnectionRefusedError):
                raise EmbyError(0, "Emby 拒绝连接：该端口没有服务（Emby 没启动或端口填错）")
            if isinstance(reason, socket.gaierror):
                raise EmbyError(0, "无法解析 Emby 域名：%s" % reason)
            if isinstance(reason, OSError):
                raise EmbyError(0, "无法连接 Emby（%s）：检查地址、端口、防火墙" % reason)
            raise EmbyError(0, "无法连接 Emby（%s）" % reason)
        except (TimeoutError, socket.timeout):
            raise EmbyError(0, "连接 Emby 超时（%d 秒）：服务器过载、地址不可达或被防火墙拦截" % timeout)
        except Exception as exc:
            raise EmbyError(0, "请求 Emby 失败：%s" % exc)

    def url(self, path: str) -> str:
        return self.base + path


# ---------------------------------------------------------------------------
# 面板核心
# ---------------------------------------------------------------------------

USERS = "/Users"
POLICY_TOGGLES = {
    "admin": "IsAdministrator",
    "hidden": "IsHidden",
    "disabled": "IsDisabled",
    "allow_remote": "EnableRemoteAccess",
    "allow_download": "EnableContentDownloading",
    "allow_live_tv": "EnableLiveTvAccess",
    "allow_live_tv_manage": "EnableLiveTvManagement",
    "allow_media_playback": "EnableMediaPlayback",
    "allow_video_transcode": "EnableVideoPlaybackTranscoding",
    "allow_audio_transcode": "EnableAudioPlaybackTranscoding",
    "allow_remux": "EnablePlaybackRemuxing",
    "allow_sync": "EnableSyncTranscoding",
    "allow_media_conversion": "EnableMediaConversion",
    "allow_subtitle_download": "EnableSubtitleDownloading",
    "allow_subtitle_manage": "EnableSubtitleManagement",
}


class Panel:
    def __init__(self, data_dir: Path | None = None, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT):
        self.host = host
        self.port = port
        data_dir = Path(data_dir) if data_dir else (BASE_DIR / "data")
        data_dir.mkdir(parents=True, exist_ok=True)
        self.config_store = JsonStore(data_dir / "config.json", default_config())
        # 播放历史单独存 NDJSON：它是唯一会持续长大的数据，混在 state.json 里会导致
        # 每 30 秒重写几十 MB，随人数增长越来越慢、也越来越磨损磁盘。
        self.state_store = JsonStore(data_dir / "state.json", default_state(), skip_keys={"history"})
        self.history_path = data_dir / "history.ndjson"
        self._history_lock = threading.Lock()
        self.tokens: dict[str, int] = {}
        self.login_attempts: dict[str, list] = {}
        self.stopped_at: dict[str, int] = {}
        self.stop_event = threading.Event()
        self.monitor_thread: threading.Thread | None = None
        self.started_at = now_ts()
        self.cache: dict[str, tuple] = {}
        self.cache_epoch = 0
        self.monitor_busy = False
        self.account_sessions: dict[str, tuple] = {}
        self.account_login_attempts: dict[str, list] = {}
        self.batch_previews: dict[str, tuple] = {}
        self.renewal_lock = threading.RLock()
        self.invite_lock = threading.RLock()
        self.user_locks = {}
        self.user_locks_guard = threading.Lock()
        self.notice_cursor = 0
        self._ka_last = 0
        self._tick_count = 0
        self._totals_cache = (0, {})       # (过期时间, 今日分钟数)
        self._month_cache = (0, {})
        self._stats_cache = (0, 0, None)   # (过期时间, days, 结果)
        self._users_cache = (0, [])        # (过期时间, Emby /Users 快照)
        self._day_bounds_cache = (0, 0, 0)
        self.data_dir = data_dir
        self.billing_store = JsonStore(data_dir / "billing.json", default_billing())
        self.billing = Billing(self, self.billing_store)
        self.gateway = GatewayManager(self)
        self._ensure_config_defaults()
        self._load_history()
        try:
            self.gateway.load_devices()
            if self.config.get("gateway", {}).get("lines"):
                self.gateway.apply()
            self.gateway.start_health()
        except Exception:
            traceback.print_exc()

    def _ensure_config_defaults(self) -> None:
        """老版本 config.json 缺少新字段时补齐，避免升级后 KeyError / 取不到默认值。"""
        data = self.config_store.data
        base = default_config()
        changed = False
        for key, value in base.items():
            if key not in data:
                data[key] = value
                changed = True
            elif isinstance(value, dict) and isinstance(data.get(key), dict):
                for sub, sub_default in value.items():
                    if sub not in data[key]:
                        data[key][sub] = sub_default
                        changed = True
        if changed:
            self.config_store.save()

    @property
    def capacity(self) -> dict:
        merged = dict(default_config()["capacity"])
        current = self.config.get("capacity") or {}
        if isinstance(current, dict):
            merged.update({k: v for k, v in current.items() if v is not None})
        return merged

    def user_lock(self, uid: str):
        """Serialize policy/expiry edits for one user without blocking others."""
        with self.user_locks_guard:
            return self.user_locks.setdefault(str(uid), threading.RLock())

    def audit(self, action: str, user_ids=None, result: str = "ok", changed_fields=None, detail: str = "") -> None:
        record = {"at": now_ts(), "actor": "admin", "action": str(action)[:80],
                  "user_ids": [str(x)[:80] for x in (user_ids or [])][:100],
                  "changed_fields": [str(x)[:80] for x in (changed_fields or [])][:40],
                  "result": str(result)[:32], "detail": str(detail)[:240]}
        with self.state_store.lock:
            log = self.state.setdefault("audit_log", [])
            log.append(record)
            del log[:-1000]
        self.state_store.save_soon(3.0)

    # ---- 缓存（避免重复请求慢接口） ----
    def cached(self, key: str, ttl: int, producer):
        full_key = "%s|%s" % (self.cache_epoch, key)
        hit = self.cache.get(full_key)
        if hit and hit[0] > now_ts():
            return hit[1]
        value = producer()
        self.cache[full_key] = (now_ts() + ttl, value)
        return value

    def invalidate_cache(self) -> None:
        self.cache_epoch += 1
        self.cache.clear()
        self._totals_cache = (0, {})
        self._month_cache = (0, {})
        self._stats_cache = (0, 0, None)

    # ---- 基础 ----
    @property
    def config(self) -> dict:
        return self.config_store.data

    @property
    def state(self) -> dict:
        return self.state_store.data

    def emby(self) -> Emby:
        cfg = self.config
        return Emby(cfg.get("emby_url", ""), cfg.get("api_key", ""), cfg.get("verify_ssl", True))

    def emby_ready(self) -> bool:
        cfg = self.config
        return bool(cfg.get("emby_url") and cfg.get("api_key"))

    def save_config(self) -> None:
        self.config_store.save()

    def save_state(self) -> None:
        # 任何状态写入都可能改动了账号集合/策略，顺手让用户快照缓存失效，
        # 保证「改完立刻看列表」拿到的是新数据
        self._users_cache = (0, [])
        self.state_store.save()

    # ---- 播放历史：NDJSON 追加写 ----
    def _load_history(self) -> None:
        items = []
        if self.history_path.exists():
            try:
                with self.history_path.open("r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(rec, dict):
                            items.append(rec)
            except Exception:
                traceback.print_exc()
        legacy = self.state.get("history") or []
        if legacy and not items:
            # 从 2.0 及更早版本升级：把 state.json 里的历史搬到独立文件
            items = [r for r in legacy if isinstance(r, dict)]
            self._rewrite_history_sync(items)
            print("[EmbyPanel] 已迁移 %d 条播放历史到 %s" % (len(items), self.history_path.name))
        self.state["history"] = items

    def _rewrite_history_sync(self, items) -> None:
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.history_path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                for rec in items:
                    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            os.replace(tmp, self.history_path)
        except Exception:
            traceback.print_exc()

    def compact_history(self) -> None:
        """裁剪后重写历史文件；放后台线程，避免请求期间卡一下。"""
        with self.state_store.lock:
            items = list(self.state.get("history") or [])

        def run():
            self._rewrite_history_sync(items)

        threading.Thread(target=run, name="history-compact", daemon=True).start()

    def append_history(self, records) -> None:
        """只追加新记录：常态下每次几百字节，而不是重写几十 MB。"""
        if not records:
            return
        try:
            with self._history_lock:
                with self.history_path.open("a", encoding="utf-8") as fh:
                    for rec in records:
                        fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        except Exception:
            traceback.print_exc()

    def users_snapshot(self, producer, ttl: int | None = None) -> list:
        """Emby /Users 快照缓存。600+ 人时这份响应有好几百 KB，切换页面不该反复拉。"""
        now = now_ts()
        expire, data = self._users_cache
        if expire > now:
            return data
        value = producer() or []
        self._users_cache = (now + int(ttl or self.capacity.get("users_cache_ttl") or 3), value)
        return value

    # ---- 登录态 ----
    def new_token(self) -> str:
        token = secrets.token_urlsafe(32)
        self.tokens[token] = now_ts() + 86400 * 7
        return token

    def token_valid(self, token: str | None) -> bool:
        if not token:
            return False
        exp = self.tokens.get(token)
        if not exp:
            return False
        if exp < now_ts():
            self.tokens.pop(token, None)
            return False
        return True

    # ---- 用户辅助 ----
    def get_policy(self, uid: str) -> dict:
        user = self.emby().call("GET", "%s/%s" % (USERS, uid))
        return user.get("Policy") or {}

    def apply_policy(self, uid: str, toggles: dict) -> dict:
        """把 UI 用的开关映射成 Emby 策略字段并提交。"""
        with self.user_lock(uid):
            return self._apply_policy(uid, toggles)

    def _apply_policy(self, uid: str, toggles: dict) -> dict:
        emby = self.emby()
        user = emby.call("GET", "%s/%s" % (USERS, uid))
        policy = user.get("Policy") or {}
        for key, field in POLICY_TOGGLES.items():
            if key in toggles and toggles[key] is not None:
                policy[field] = bool(toggles[key])
        if "all_devices" in toggles and toggles["all_devices"] is not None:
            policy["EnableAllDevices"] = bool(toggles["all_devices"])
            if not toggles["all_devices"]:
                policy["EnabledDevices"] = toggles.get("devices") or []
        elif "devices" in toggles and toggles["devices"] is not None:
            policy["EnabledDevices"] = toggles["devices"]
            policy["EnableAllDevices"] = len(toggles["devices"]) == 0
        if "all_folders" in toggles and toggles["all_folders"] is not None:
            policy["EnableAllFolders"] = bool(toggles["all_folders"])
            if not toggles["all_folders"]:
                policy["EnabledFolders"] = toggles.get("folders") or []
        elif "folders" in toggles and toggles["folders"] is not None:
            policy["EnabledFolders"] = toggles["folders"]
            policy["EnableAllFolders"] = len(toggles["folders"]) == 0
        emby.call("POST", "%s/%s/Policy" % (USERS, uid), policy)
        return policy

    def set_password(self, uid: str, password: str) -> None:
        emby = self.emby()
        try:
            emby.call("POST", "%s/%s/Password" % (USERS, uid), {"CurrentPw": "", "NewPw": password})
        except EmbyError:
            emby.call("POST", "%s/%s/Password" % (USERS, uid), {"NewPw": password})

    def delete_user(self, uid: str, quiet: bool = False) -> None:
        try:
            self.emby().call("DELETE", "%s/%s" % (USERS, uid))
        except EmbyError:
            if not quiet:
                raise
        with self.state_store.lock:
            self.state["users_meta"].pop(str(uid), None)
            self.save_state()
        if not quiet:
            self.audit("user_delete", [uid], changed_fields=["user"])

    def user_meta(self, uid: str) -> dict:
        with self.state_store.lock:
            return self.state["users_meta"].setdefault(str(uid), {})

    def user_by_id(self, uid: str):
        try:
            return self.emby().call("GET", "%s/%s" % (USERS, uid))
        except EmbyError:
            return None

    def set_user_enabled(self, uid: str, enabled: bool) -> None:
        policy = self.get_policy(uid)
        if bool(policy.get("IsDisabled")) == (not enabled):
            return
        policy["IsDisabled"] = not enabled
        self.emby().call("POST", "%s/%s/Policy" % (USERS, uid), policy)

    def disable_user(self, uid: str, reason: str = "", by: str = "admin") -> None:
        with self.user_lock(uid):
            self.set_user_enabled(uid, False)
        with self.state_store.lock:
            m = self.state["users_meta"].setdefault(str(uid), {})
            m["disabled_reason"] = str(reason)[:120]
            m["disabled_by"] = str(by)[:20]
            m["disabled_at"] = now_ts()
            self.save_state()
        self.audit("user_disable", [uid], detail=str(reason)[:120])

    def warn_user(self, uid: str, text: str) -> None:
        with self.state_store.lock:
            m = self.state["users_meta"].setdefault(str(uid), {})
            notices = m.setdefault("warnings", [])
            notices.append({"at": now_ts(), "text": str(text)[:240]})
            del notices[:-20]
            self.save_state()

    def apply_plan(self, uid: str, plan: dict, days: int, source: str = "billing", enable: bool = True) -> dict:
        """按套餐开通/续期：累加有效期、下发设备上限/并发/线路授权，并解禁。"""
        with self.user_lock(uid):
            now = now_ts()
            with self.state_store.lock:
                m = self.state["users_meta"].setdefault(str(uid), {})
                expire = int(m.get("expire_at") or 0)
                base = max(now, expire) if expire else now
                m["expire_at"] = base + int(days) * 86400
                m["expired_handled"] = False
                m.pop("disabled_by_expiry", None)
                m["plan_id"] = plan.get("id") or m.get("plan_id") or ""
                m["plan_name"] = plan.get("name") or m.get("plan_name") or ""
                m["device_limit"] = int(plan.get("device_limit") or 0)
                m["max_concurrent"] = int(plan.get("concurrent") or 0)
                m["lines"] = [str(x) for x in (plan.get("lines") or [])]
                m["plan_source"] = source
                m["plan_updated"] = now
                self.save_state()
            if enable:
                try:
                    self.set_user_enabled(uid, True)
                except EmbyError:
                    pass
            try:
                self.audit("user_plan", [uid], changed_fields=["expire_at", "device_limit", "max_concurrent"],
                           detail="%s / %s 天 / %s" % (plan.get("name", ""), days, source))
            except Exception:
                pass
        return dict(self.state["users_meta"].get(str(uid), {}))

    def shrink_plan(self, uid: str, days: int) -> None:
        with self.state_store.lock:
            m = self.state["users_meta"].setdefault(str(uid), {})
            expire = int(m.get("expire_at") or 0)
            if expire:
                m["expire_at"] = max(now_ts(), expire - int(days) * 86400)
                m["expired_handled"] = False
                self.save_state()

    def expiring_users(self, days: int = 7) -> list:
        now = now_ts()
        limit = now + max(0, int(days)) * 86400
        try:
            users = {str(u.get("Id")): u.get("Name", "") for u in (self.emby().call("GET", USERS, timeout=8) or [])}
        except EmbyError:
            users = {}
        with self.state_store.lock:
            metas = list(self.state["users_meta"].items())
        out = []
        for uid, m in metas:
            exp = int(m.get("expire_at") or 0)
            if exp and now < exp <= limit:
                out.append({"uid": uid, "name": users.get(uid) or m.get("name") or uid,
                            "expire_at": exp, "days_left": max(1, (exp - now + 86399) // 86400),
                            "plan": m.get("plan_name") or ""})
        out.sort(key=lambda x: x["expire_at"])
        return out

    def notify_paid(self, order: dict) -> None:
        meta = self.state["users_meta"].get(str(order.get("uid"))) or {}
        exp = int(meta.get("expire_at") or 0)
        text = "订单 %s 已支付：%s，有效期至 %s。" % (
            order.get("no"), order.get("plan_name") or "",
            time.strftime("%Y-%m-%d", time.localtime(exp)) if exp else "—")
        self.warn_user(str(order.get("uid")), text)

    def create_user(self, name: str, password: str = "", toggles: dict | None = None, disabled: bool = False) -> dict:
        emby = self.emby()
        body = {"Name": name}
        if password:
            body["Password"] = password
        created = emby.call("POST", "%s/New" % USERS, body)
        uid = created.get("Id") if isinstance(created, dict) else None
        if not uid:
            raise ApiError(502, "创建用户失败：Emby 未返回用户 ID")
        if password:
            self.set_password(uid, password)
        if toggles:
            self.apply_policy(uid, toggles)
        if disabled:
            self.set_user_enabled(uid, False)
        user = emby.call("GET", "%s/%s" % (USERS, uid))
        return user

    def user_by_name(self, name: str):
        try:
            users = self.emby().call("GET", USERS) or []
        except EmbyError:
            return None
        for u in users:
            if str(u.get("Name", "")).lower() == name.lower():
                return u
        return None

    # ---- 邀请码 ----
    def find_invite(self, code: str):
        code = (code or "").strip().upper()
        for inv in self.state["invites"]:
            if inv.get("code") == code:
                return inv
        return None

    @staticmethod
    def invite_status(inv: dict) -> str:
        if inv.get("revoked"):
            return "revoked"
        if inv.get("expires_at") and inv["expires_at"] < now_ts():
            return "expired"
        if len(inv.get("uses", [])) >= int(inv.get("max_uses", 1)):
            return "used"
        return "active"

    # ---- 播放历史 / 配额 ----
    def _day_bounds(self) -> tuple[int, int]:
        """当天 00:00 与次日 00:00 的时间戳，10 分钟内复用，避免每条记录都做本地时间换算。"""
        now = now_ts()
        cached_at, start, end = self._day_bounds_cache
        if start and start <= now < end:
            return start, end
        local = time.localtime(now)
        start = int(time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1)))
        end = start + 86400
        self._day_bounds_cache = (now, start, end)
        return start, end

    def today_minutes(self, uid: str) -> float:
        start, end = self._day_bounds()
        total = 0.0
        for rec in self.state["history"]:
            if rec.get("user_id") != uid:
                continue
            ts = int(rec.get("start") or 0)
            if not (start <= ts < end):
                continue
            total += max(0, rec.get("duration", 0))
        now = now_ts()
        for info in self.state["active"].values():
            if info.get("user_id") == uid:
                total += max(0, now - info.get("start", now))
        return round(total / 60.0, 1)

    def today_totals(self) -> dict:
        """一次遍历算出全部用户今日分钟数；结果缓存几秒，用户列表/概览共用。"""
        expire, cached = self._totals_cache
        now = now_ts()
        if expire > now:
            return cached
        start, end = self._day_bounds()
        raw = {}
        for rec in self.state.get("history", []):
            ts = int(rec.get("start") or 0)
            if not (start <= ts < end):
                continue
            uid = str(rec.get("user_id") or "")
            if not uid:
                continue
            raw[uid] = raw.get(uid, 0) + max(0, int(rec.get("duration") or 0))
        for info in (self.state.get("active") or {}).values():
            uid = str(info.get("user_id") or "")
            if uid:
                raw[uid] = raw.get(uid, 0) + max(0, now - int(info.get("start") or now))
        result = {k: round(v / 60.0, 1) for k, v in raw.items()}
        self._totals_cache = (now + int(self.capacity.get("users_cache_ttl") or 3), result)
        return result

    def month_totals(self) -> dict:
        expire, cached = self._month_cache
        if expire > now_ts():
            return cached
        start, _ = self._day_bounds()
        local = time.localtime(start)
        month_start = int(time.mktime((local.tm_year, local.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
        raw = {}
        for rec in self.state.get("history", []):
            ts = int(rec.get("start") or 0)
            if ts < month_start:
                continue
            uid = str(rec.get("user_id") or "")
            if not uid:
                continue
            raw[uid] = raw.get(uid, 0) + max(0, int(rec.get("duration") or 0))
        result = {k: int(v // 60) for k, v in raw.items()}
        self._month_cache = (now_ts() + 30, result)
        return result

    def add_violation(self, reason: str, user: str, client: str, device: str, item: str) -> None:
        violations = self.state["violations"]
        violations.append({
            "at": now_ts(),
            "time": iso_local(now_ts()),
            "reason": reason,
            "user": user,
            "client": client,
            "device": device,
            "item": item,
        })
        del violations[:-200]

    def stop_session(self, session_id: str, reason: str = "", force: bool = False) -> None:
        key = str(session_id)
        last = self.stopped_at.get(key, 0)
        if not force and now_ts() - last < 90:
            return
        self.stopped_at[key] = now_ts()
        self.emby().call("POST", "/Sessions/%s/Playing/Stop" % urllib.parse.quote(key))

    # ---- 监控线程 ----
    def start_monitor(self) -> None:
        if self.monitor_thread and self.monitor_thread.is_alive():
            return
        self.stop_event.clear()

        def loop():
            while not self.stop_event.is_set():
                try:
                    self.monitor_tick()
                except EmbyError:
                    pass
                except Exception:
                    traceback.print_exc()
                interval = self._effective_interval()
                self.stop_event.wait(interval)

        self.monitor_thread = threading.Thread(target=loop, name="emby-panel-monitor", daemon=True)
        self.monitor_thread.start()

    def _effective_interval(self) -> int:
        """巡检间隔随账号规模自动放宽：人越多，单轮 /Sessions 越重，避免拖累接口响应。"""
        base = self.config.get("enforcement", {}).get("interval", 30)
        try:
            base = int(base)
        except Exception:
            base = 30
        try:
            expected = int(self.capacity.get("expected_users") or 0)
        except Exception:
            expected = 0
        if expected >= 2000:
            base = max(base, 90)
        elif expected >= 1000:
            base = max(base, 60)
        elif expected >= 600:
            base = max(base, 45)
        return max(5, min(600, base))

    def stop_monitor(self) -> None:
        self.stop_event.set()
        try:
            self.gateway.stop_all()
        except Exception:
            pass

    def maintenance_tick(self) -> None:
        """与 Emby 无关的本地维护：订单超时、保号、设备台账落盘。"""
        try:
            self.billing.sweep_orders()
        except Exception:
            traceback.print_exc()
        try:
            if now_ts() - self._ka_last > 3600:
                self._ka_last = now_ts()
                if (self.config.get("risk", {}).get("keepalive") or {}).get("enabled"):
                    enforce_keepalive(self, dry_run=False)
        except Exception:
            traceback.print_exc()
        try:
            self.gateway.flush_devices()
        except Exception:
            pass

    def monitor_tick(self) -> None:
        self.maintenance_tick()
        if not self.emby_ready() or self.monitor_busy:
            return
        self.monitor_busy = True
        try:
            self._monitor_tick_inner()
        finally:
            self.monitor_busy = False

    def _monitor_tick_inner(self) -> None:
        emby = self.emby()
        sessions = emby.call("GET", "/Sessions", timeout=8) or []
        playing = {}
        for s in sessions:
            item = s.get("NowPlayingItem")
            if not item:
                continue
            sid = str(s.get("Id") or "")
            if not sid:
                continue
            playing[sid] = {
                "session_id": sid,
                "user": s.get("UserName", ""),
                "user_id": str(s.get("UserId", "")),
                "item": item.get("Name", ""),
                "item_id": str(item.get("Id", "")),
                "series": item.get("SeriesName", ""),
                "client": s.get("Client", ""),
                "device": s.get("DeviceName", ""),
                "app_version": s.get("ApplicationVersion", ""),
            }
        now = now_ts()
        with self.state_store.lock:
            active = dict(self.state["active"])
            history = self.state["history"]
            new_active = {}
            for sid, info in playing.items():
                prev = active.get(sid)
                if prev:
                    keep = dict(prev)
                    keep.update(info)
                    keep["start"] = prev.get("start", now)
                    new_active[sid] = keep
                else:
                    info["start"] = now
                    new_active[sid] = info
            new_records = []
            for sid, info in active.items():
                if sid in playing:
                    continue
                rec = dict(info)
                rec["end"] = now
                rec["duration"] = max(0, now - int(info.get("start", now)))
                if rec.get("duration", 0) >= 20:
                    history.append(rec)
                    new_records.append(rec)
            # 裁剪不再每轮全表扫描：只在超过上限时按天数裁一次（大约每 20 轮）
            self._tick_count += 1
            cap = self.capacity
            limit = max(1000, int(cap.get("history_max") or 60000))
            keep_days = max(7, min(365, int(cap.get("history_days") or 90)))
            trimmed = False
            if len(history) > limit or self._tick_count % 20 == 0:
                cutoff = now - 86400 * keep_days
                kept = [r for r in history if int(r.get("start", 0)) >= cutoff]
                if len(kept) > limit:
                    kept = kept[-limit:]
                trimmed = len(kept) != len(history)
                history[:] = kept
            self.state["active"] = new_active
        # 新记录只追加到 history.ndjson（几百字节），不再重写整个历史
        self.append_history(new_records)
        if trimmed:
            self.compact_history()
        # 播放历史变化后，统计缓存立即失效；落盘交给合并写，不阻塞接口
        self._totals_cache = (0, {})
        self._month_cache = (0, {})
        self._stats_cache = (0, 0, None)
        self.state_store.save_soon(2.0)

        self.enforce_players(playing, sessions)
        self.enforce_concurrency(playing, sessions)
        self.enforce_quotas(playing)
        self.enforce_expiry()
        self.notify_expiring(sessions)

    def enforce_players(self, playing: dict, sessions: list) -> None:
        cfg = self.config.get("enforcement", {})
        if not cfg.get("enabled"):
            return
        patterns = [p for p in (cfg.get("list") or []) if str(p).strip()]
        if not patterns:
            return
        mode = cfg.get("mode", "blacklist")
        for sid, info in playing.items():
            haystack = "%s %s %s" % (info.get("client", ""), info.get("device", ""), info.get("app_version", ""))
            matched = any(wildcard_match(p, haystack) for p in patterns)
            blocked = matched if mode == "blacklist" else not matched
            if not blocked:
                continue
            try:
                self.stop_session(sid, force=True)
                self.add_violation(
                    "播放器%s命中：%s" % ("黑名单" if mode == "blacklist" else "不在白名单", ", ".join(patterns[:3])),
                    info.get("user", ""), info.get("client", ""), info.get("device", ""), info.get("item", ""),
                )
                self.save_state()
            except EmbyError:
                pass

    def send_webhook(self, event: str, payload: dict) -> bool:
        """Best-effort HTTPS notification; monitor failures never escape."""
        url = str(self.config.get("notifications", {}).get("webhook_url") or "").strip()
        if not url:
            return False
        try:
            data = json.dumps({"event": event, **payload}, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5, context=ssl.create_default_context()) as response:
                return 200 <= int(response.status) < 300
        except Exception:
            return False

    def _deliver_notice(self, key: str, uid: str, title: str, text: str, sessions: list, event: str) -> bool:
        sent = set(self.state.setdefault("notices_sent", []))
        if key in sent:
            return False
        delivered = False
        for session in sessions:
            sid = str((session or {}).get("Id") or "")
            if not sid:
                continue
            try:
                self.emby().call("POST", "/Sessions/%s/Message" % urllib.parse.quote(sid),
                                 {"Header": title, "Text": text, "TimeoutMs": 8000}, timeout=5)
                delivered = True
            except Exception:
                pass
        if self.send_webhook(event, {"user_id": str(uid), "title": title, "text": text}):
            delivered = True
        if delivered:
            sent.add(key)
            self.state["notices_sent"] = list(sent)[-1000:]
            self.save_state()
        return delivered

    def enforce_concurrency(self, playing: dict, sessions: list) -> None:
        grouped = {}
        for sid, info in playing.items():
            uid = str(info.get("user_id") or "")
            if uid: grouped.setdefault(uid, []).append((sid, info))
        for uid, entries in grouped.items():
            limit = max(0, min(50, int(self.state["users_meta"].get(uid, {}).get("max_concurrent") or 0)))
            if not limit or len(entries) <= limit: continue
            entries.sort(key=lambda pair: (int(self.state.get("active", {}).get(pair[0], {}).get("start", 0)), pair[0]))
            for sid, info in entries[limit:]:
                try:
                    if self.config.get("notifications", {}).get("concurrency_notice", True):
                        key = "concurrency:%s:%s:%s" % (uid, sid, today_str())
                        target = [session for session in sessions if str(session.get("Id") or "") == sid]
                        self._deliver_notice(key, uid, "并发播放提醒",
                                             "账号 %s 已超过并发播放上限（%d），本次播放将停止。" % (info.get("user", uid), limit),
                                             target, "concurrency")
                    self.stop_session(sid, force=True)
                    self.add_violation("超过用户并发上限（%d）" % limit, info.get("user", ""), info.get("client", ""), info.get("device", ""), info.get("item", ""))
                    self.audit("concurrency_limit", [uid], changed_fields=["session"], detail="超过并发上限")
                except EmbyError:
                    pass
        if grouped: self.save_state()

    def notify_expiring(self, sessions: list) -> None:
        days = max(0, min(365, int(self.config.get("notifications", {}).get("expiry_notice_days", 3) or 0)))
        if not days: return
        now = now_ts()
        with self.state_store.lock:
            users = list(self.state["users_meta"].items())
        if not users:
            return
        start = self.notice_cursor % len(users)
        count = min(500, len(users))
        self.notice_cursor = (start + count) % len(users)
        for index in range(count):
            uid, meta = users[(start + index) % len(users)]
            expiry = int(meta.get("expire_at") or 0)
            key = "expiry:%s:%s" % (uid, expiry)
            if not expiry or expiry <= now or expiry - now > days * 86400: continue
            text = "你的 Emby 账号将在 %d 天内到期，请及时联系管理员续期。" % max(1, (expiry-now+86399)//86400)
            matching = [session for session in sessions if str(session.get("UserId") or "") == str(uid)]
            if self._deliver_notice(key, uid, "账号到期提醒", text, matching, "expiry"):
                self.audit("expiry_notice", [uid], detail="站内/Webhook提醒")

    def enforce_quotas(self, playing: dict) -> None:
        meta = self.state["users_meta"]
        for sid, info in playing.items():
            m = meta.get(info.get("user_id", ""))
            if not m:
                continue
            quota = int(m.get("quota_minutes") or 0)
            if quota <= 0:
                continue
            used = self.today_minutes(info.get("user_id", ""))
            if used >= quota:
                try:
                    self.stop_session(sid, force=True)
                    self.add_violation(
                        "超出每日观看配额（%d 分钟）" % quota,
                        info.get("user", ""), info.get("client", ""), info.get("device", ""), info.get("item", ""),
                    )
                    self.save_state()
                except EmbyError:
                    pass

    def enforce_expiry(self) -> None:
        with self.state_store.lock:
            ids = list(self.state["users_meta"])
        for uid in ids:
            with self.user_lock(uid):
                m = self.state["users_meta"].get(uid, {})
                exp = int(m.get("expire_at") or 0)
                if exp <= 0 or exp > now_ts() or m.get("expired_handled"):
                    continue
                try:
                    policy = self.get_policy(uid)
                    was_disabled = bool(policy.get("IsDisabled"))
                    if not was_disabled:
                        policy["IsDisabled"] = True
                        self.emby().call("POST", "%s/%s/Policy" % (USERS, uid), policy)
                    with self.state_store.lock:
                        m["expired_handled"] = True
                        if not was_disabled:
                            m["disabled_by_expiry"] = True
                        self.audit("user_expired", [uid], changed_fields=["IsDisabled"], detail="自动到期禁用")
                        self.save_state()
                except EmbyError:
                    pass

    # ---- 统计 ----
    def stats(self, days: int = 7) -> dict:
        days = max(1, min(90, int(days or 7)))
        expire, cached_days, cached = self._stats_cache
        if cached is not None and cached_days == days and expire > now_ts():
            return cached
        since = now_ts() - days * 86400
        per_user: dict[str, dict] = {}
        per_day: dict[str, dict] = {}
        per_item: dict[str, dict] = {}
        total_minutes = 0.0
        plays = 0
        for rec in self.state["history"]:
            if int(rec.get("start", 0)) < since:
                continue
            minutes = max(0, rec.get("duration", 0)) / 60.0
            total_minutes += minutes
            plays += 1
            uid = rec.get("user_id", "")
            name = rec.get("user", "") or uid
            pu = per_user.setdefault(uid, {"user_id": uid, "user": name, "minutes": 0.0, "plays": 0})
            pu["minutes"] += minutes
            pu["plays"] += 1
            day = time.strftime("%Y-%m-%d", time.localtime(rec.get("start", 0)))
            pd = per_day.setdefault(day, {"date": day, "minutes": 0.0, "plays": 0})
            pd["minutes"] += minutes
            pd["plays"] += 1
            item_name = rec.get("item", "") or "未知"
            pi = per_item.setdefault(item_name, {"item": item_name, "item_id": rec.get("item_id", ""), "minutes": 0.0, "plays": 0})
            pi["minutes"] += minutes
            pi["plays"] += 1
        users = sorted(per_user.values(), key=lambda x: -x["minutes"])
        for u in users:
            u["minutes"] = round(u["minutes"], 1)
        days_list = sorted(per_day.values(), key=lambda x: x["date"])
        for d in days_list:
            d["minutes"] = round(d["minutes"], 1)
        items = sorted(per_item.values(), key=lambda x: -x["plays"])[:10]
        for it in items:
            it["minutes"] = round(it["minutes"], 1)
        result = {
            "days": days,
            "total_minutes": round(total_minutes, 1),
            "total_plays": plays,
            "per_user": users,
            "per_day": days_list,
            "top_items": items,
            "active_now": len(self.state.get("active", {})),
        }
        self._stats_cache = (now_ts() + 15, days, result)
        return result


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------

class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # 默认队列只有 5，人一多就会拒绝连接；面板 + 网关都是长连接，队列放宽到 256
    request_queue_size = 256

    def __init__(self, addr, panel: Panel):
        super().__init__(addr, PanelHandler)
        self.panel = panel


class PanelHandler(AdminFeatures, PanelV2, BaseHTTPRequestHandler):
    # HTTP/1.1 支持 keep-alive：首屏 6 个静态资源 + 若干接口复用同一条 TCP，
    # 省掉每个请求重新握手的开销。所有响应都显式带 Content-Length，可安全长连接。
    protocol_version = "HTTP/1.1"

    def feature_error(self, status, message):
        raise ApiError(status, message)

    server_version = "EmbyPanel/" + VERSION
    server: PanelServer

    # ---- 入口 ----
    def log_message(self, fmt, *args):  # 静音标准日志，避免刷屏
        pass

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")

    def do_PATCH(self):
        self.handle_request("PATCH")

    def do_DELETE(self):
        self.handle_request("DELETE")

    def handle_request(self, method: str):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = urllib.parse.parse_qs(parsed.query)
            if path.startswith("/emby/"):
                self.proxy(method, path[5:], parsed.query)
                return
            if path.startswith("/api/"):
                if method in ("POST", "PUT", "PATCH", "DELETE"):
                    header = self.headers.get("X-Requested-With") or ""
                    if "emby-panel" not in header.lower() and path != "/api/pay/notify":
                        raise ApiError(403, "非法请求来源")
                body = {}
                if method in ("POST", "PUT", "PATCH") and path != "/api/pay/notify":
                    body = self.read_json()
                self.dispatch(method, path, query, body)
                return
            if method != "GET":
                raise ApiError(405, "不支持的请求")
            self.serve_static(path)
        except ApiError as exc:
            self.send_json({"error": exc.message}, exc.status)
        except EmbyError as exc:
            self.send_json({"error": exc.message}, 502)
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            try:
                self.send_json({"error": "面板内部错误"}, 500)
            except Exception:
                pass

    # ---- 通用响应 ----
    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _write_body(self, body: bytes, status: int = 200, ctype: str = "application/json; charset=utf-8",
                    headers: dict | None = None, cache_control: str = "no-store") -> None:
        """统一出口：大于 1KB 的响应按需 gzip，600+ 人的用户列表可从 ~300KB 降到 ~30KB。"""
        encoding = ""
        if len(body) > 1024 and self._accepts_gzip():
            body = gzip.compress(body, 5)
            encoding = "gzip"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Vary", "Accept-Encoding")
        if encoding:
            self.send_header("Content-Encoding", encoding)
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, status: int = 200, headers: dict | None = None):
        payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._write_body(payload, status, "application/json; charset=utf-8", headers)
        return True

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 4 * 1024 * 1024:
            raise ApiError(413, "请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiError(400, "请求数据不是合法 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求数据必须是 JSON 对象")
        return data

    def cookie_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "panel_sid":
                return v
        return ""

    def authed(self) -> bool:
        return self.server.panel.token_valid(self.cookie_token())

    def require_auth(self) -> None:
        if not self.authed():
            raise ApiError(401, "请先登录面板")

    # ---- 静态文件 ----
    def serve_static(self, path: str):
        if path in ("/", "/index.html", "/register", "/login"):
            path = "/index.html"
        ext = Path(path).suffix.lower()
        if ext in (".html", ".js", ".css", ".svg", ".png", ".ico", ".webmanifest"):
            if ext == ".html" and not (PUBLIC_DIR / path.lstrip("/")).exists():
                raise ApiError(404, "页面不存在")
        target = (PUBLIC_DIR / path.lstrip("/")).resolve()
        if not str(target).startswith(str(PUBLIC_DIR.resolve())) or not target.is_file():
            raise ApiError(404, "文件不存在")
        cache_control = "no-cache"   # 允许浏览器缓存，但每次用 ETag 校验，命中即 304
        raw, gz, etag = _static_asset(target)
        inm = (self.headers.get("If-None-Match") or "").strip()
        if inm and etag in inm:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        use_gz = bool(gz) and self._accepts_gzip()
        body = gz if use_gz else raw
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(body)

    # ---- Emby 代理 ----
    def proxy(self, method: str, emby_path: str, query: str):
        self.require_auth()
        if not self.server.panel.emby_ready():
            raise ApiError(400, "尚未配置 Emby 服务器")
        length = int(self.headers.get("Content-Length") or 0)
        body_bytes = self.rfile.read(length) if length > 0 else None
        emby = self.server.panel.emby()
        url = emby.url(emby_path + (("?" + query) if query else ""))
        headers = {"Accept": "*/*", "User-Agent": "EmbyPanel/" + VERSION}
        if emby.key:
            headers["X-Emby-Token"] = emby.key
        if body_bytes is not None:
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60, context=emby._context()) as resp:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/octet-stream"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as exc:
            data = exc.read() or b""
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    # ---- 路由 ----
    def dispatch(self, method: str, path: str, query: dict, body: dict):
        panel = self.server.panel

        # 公开接口（无需登录）
        if path == "/api/session" and method == "GET":
            cfg = panel.config
            return self.send_json({
                "authed": self.authed(),
                "needs_setup": not cfg.get("panel_password"),
                "emby_configured": panel.emby_ready(),
                "version": VERSION,
            })
        if path == "/api/login" and method == "POST":
            return self.api_login(body)
        if path == "/api/setup" and method == "POST":
            return self.api_setup(body)
        if path == "/api/logout" and method == "POST":
            panel.tokens.pop(self.cookie_token(), None)
            return self.send_json({"ok": True}, headers={"Set-Cookie": "panel_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"})
        if path == "/api/register" and method == "POST":
            return self.api_register(body)
        if path == "/api/register/check" and method == "GET":
            return self.api_register_check(query)
        if path == "/api/account/login" and method == "POST":
            return self.api_account_login(body)
        if path == "/api/account" and method == "GET":
            return self.api_account_get()
        if path == "/api/account/logout" and method == "POST":
            return self.api_account_logout()
        if path == "/api/account/password" and method == "POST":
            return self.api_account_password(body)
        if path == "/api/renewals/check" and method == "GET":
            return self.api_renewal_check(query)
        if path == "/api/renewals/redeem" and method == "POST":
            return self.api_renewal_redeem(body)

        if self.route_public(method, path, query, body):
            return

        self.require_auth()

        if path == "/api/config" and method == "GET":
            return self.api_config_get()
        if path == "/api/config" and method in ("PUT", "PATCH"):
            return self.api_config_put(body)
        if path == "/api/config/test" and method == "POST":
            return self.api_config_test()
        if path == "/api/password" and method == "POST":
            return self.api_password(body)
        if path == "/api/diagnose" and method == "GET":
            return self.api_diagnose()
        if path == "/api/overview" and method == "GET":
            return self.api_overview()

        if path == "/api/users" and method == "GET":
            return self.api_users_list()
        if path == "/api/users" and method == "POST":
            return self.api_user_create(body)
        if path == "/api/policy-templates" and method == "GET":
            return self.api_templates_list()
        if path == "/api/policy-templates" and method == "POST":
            return self.api_template_create(body)
        if path == "/api/users/batch/preview" and method == "POST":
            return self.api_batch_preview(body)
        if path == "/api/users/batch/apply" and method == "POST":
            return self.api_batch_apply(body)
        if path == "/api/renewals" and method == "GET":
            return self.api_renewals_list()
        if path == "/api/renewals" and method == "POST":
            return self.api_renewal_create(body)
        if path == "/api/audit" and method == "GET":
            return self.api_audit_list(query)
        if path == "/api/libraries" and method == "GET":
            return self.api_libraries()
        if path == "/api/libraries/scan" and method == "POST":
            return self.api_library_scan(body)
        if path == "/api/sessions" and method == "GET":
            return self.api_sessions()
        if path == "/api/stats" and method == "GET":
            return self.api_stats(query)
        if path == "/api/activity" and method == "GET":
            return self.api_activity(query)
        if path == "/api/devices" and method == "GET":
            return self.api_devices()
        if path == "/api/enforce" and method == "GET":
            return self.api_enforce_get()
        if path == "/api/enforce" and method in ("PUT", "PATCH"):
            return self.api_enforce_put(body)
        if path == "/api/invites" and method == "GET":
            return self.api_invites_list()
        if path == "/api/invites" and method == "POST":
            return self.api_invite_create(body)
        if path == "/api/tasks" and method == "GET":
            return self.api_tasks()
        if path == "/api/logs" and method == "GET":
            return self.api_logs()
        if path == "/api/logs/file" and method == "GET":
            return self.api_log_file(query)
        if path == "/api/server/restart" and method == "POST":
            return self.api_restart()
        if path == "/api/server/shutdown" and method == "POST":
            return self.api_shutdown()
        if path == "/api/server/cache-clean" and method == "POST":
            return self.api_cache_clean()

        m = re.match(r"^/api/users/([^/]+)/renew$", path)
        if m and method == "POST":
            return self.api_user_renew(m.group(1), body)
        m = re.match(r"^/api/policy-templates/([^/]+)$", path)
        if m and method == "DELETE":
            return self.api_template_delete(m.group(1))
        m = re.match(r"^/api/renewals/([^/]+)/revoke$", path)
        if m and method == "POST":
            return self.api_renewal_revoke(m.group(1))
        m = re.match(r"^/api/users/([^/]+)/password$", path)
        if m and method == "POST":
            return self.api_user_password(m.group(1), body)
        m = re.match(r"^/api/users/([^/]+)$", path)
        if m and method in ("PATCH", "PUT"):
            return self.api_user_patch(m.group(1), body)
        if m and method == "DELETE":
            return self.api_user_delete(m.group(1))
        m = re.match(r"^/api/invites/([^/]+)/(revoke|remove)$", path)
        if m and method == "POST":
            return self.api_invite_action(m.group(1), m.group(2))
        m = re.match(r"^/api/sessions/([^/]+)/stop$", path)
        if m and method == "POST":
            return self.api_session_stop(m.group(1))
        m = re.match(r"^/api/sessions/([^/]+)/message$", path)
        if m and method == "POST":
            return self.api_session_message(m.group(1), body)
        m = re.match(r"^/api/devices/([^/]+)$", path)
        if m and method == "DELETE":
            return self.api_device_delete(m.group(1))
        m = re.match(r"^/api/tasks/([^/]+)/run$", path)
        if m and method == "POST":
            return self.api_task_run(m.group(1))

        if self.route_billing(method, path, query, body):
            return
        if self.route_gateway(method, path, query, body):
            return
        if self.route_risk(method, path, query, body):
            return

        raise ApiError(404, "接口不存在：%s" % path)

    # ---- 认证 ----
    def api_login(self, body: dict):
        panel = self.server.panel
        ip = self.client_address[0]
        attempts = [t for t in panel.login_attempts.get(ip, []) if t > now_ts() - 60]
        if len(attempts) >= 10:
            raise ApiError(429, "尝试次数过多，请稍后再试")
        cfg = panel.config
        if not cfg.get("panel_password"):
            raise ApiError(400, "面板尚未设置密码，请先完成初始化")
        password = str(body.get("password") or "")
        if not password or not verify_password(password, cfg["panel_password"]):
            attempts.append(now_ts())
            panel.login_attempts[ip] = attempts
            raise ApiError(401, "密码错误")
        panel.login_attempts.pop(ip, None)
        token = panel.new_token()
        self.send_json({"ok": True}, headers={
            "Set-Cookie": "panel_sid=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % (token, 86400 * 7)
        })

    def api_setup(self, body: dict):
        panel = self.server.panel
        if panel.config.get("panel_password"):
            raise ApiError(400, "面板密码已设置")
        password = str(body.get("password") or "")
        if len(password) < 6:
            raise ApiError(400, "密码至少 6 位")
        panel.config["panel_password"] = hash_password(password)
        panel.save_config()
        token = panel.new_token()
        self.send_json({"ok": True}, headers={
            "Set-Cookie": "panel_sid=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % (token, 86400 * 7)
        })

    def api_password(self, body: dict):
        panel = self.server.panel
        old = str(body.get("old_password") or "")
        new = str(body.get("new_password") or "")
        if not verify_password(old, panel.config.get("panel_password", "")):
            raise ApiError(400, "原密码错误")
        if len(new) < 6:
            raise ApiError(400, "新密码至少 6 位")
        panel.config["panel_password"] = hash_password(new)
        panel.save_config()
        self.send_json({"ok": True})

    # ---- 配置 ----
    def api_config_get(self):
        panel = self.server.panel
        cfg = panel.config
        return self.send_json({
            "emby_url": cfg.get("emby_url", ""),
            "api_key_masked": mask_secret(cfg.get("api_key", "")),
            "has_api_key": bool(cfg.get("api_key")),
            "verify_ssl": bool(cfg.get("verify_ssl", True)),
            "enforcement": cfg.get("enforcement", {}),
            "registration": cfg.get("registration", {}),
            "notifications": {
                "expiry_notice_days": int(cfg.get("notifications", {}).get("expiry_notice_days", 3) or 0),
                "concurrency_notice": bool(cfg.get("notifications", {}).get("concurrency_notice", True)),
                "has_webhook": bool(cfg.get("notifications", {}).get("webhook_url")),
            },
            "version": VERSION,
            "port": panel.port,
            "emby_configured": panel.emby_ready(),
            "capacity": panel.capacity,
        })

    def api_config_put(self, body: dict):
        panel = self.server.panel
        with panel.config_store.lock:
            self._config_update(body)
        panel.invalidate_cache()
        return self.api_config_get()

    def _config_update(self, body: dict):
        panel = self.server.panel
        cfg = json.loads(json.dumps(panel.config))
        if "emby_url" in body:
            url = str(body.get("emby_url") or "").strip()
            if url and not re.match(r"^https?://[^\s/]+", url):
                raise ApiError(400, "Emby 地址需以 http:// 或 https:// 开头")
            cfg["emby_url"] = url.rstrip("/")
        if "api_key" in body:
            key = str(body.get("api_key") or "").strip()
            if key:
                cfg["api_key"] = key
        if "clear_api_key" in body and body.get("clear_api_key"):
            cfg["api_key"] = ""
        if "verify_ssl" in body:
            cfg["verify_ssl"] = bool(body.get("verify_ssl"))
        if "registration" in body and isinstance(body["registration"], dict):
            reg = cfg.setdefault("registration", {})
            if "enabled" in body["registration"]:
                reg["enabled"] = bool(body["registration"]["enabled"])
        if "enforcement" in body and isinstance(body["enforcement"], dict):
            enf = cfg.setdefault("enforcement", {})
            src = body["enforcement"]
            if "enabled" in src:
                enf["enabled"] = bool(src["enabled"])
            if "mode" in src and src["mode"] in ("blacklist", "whitelist"):
                enf["mode"] = src["mode"]
            if "list" in src and isinstance(src["list"], list):
                enf["list"] = [str(x).strip() for x in src["list"] if str(x).strip()]
            if "interval" in src:
                try:
                    enf["interval"] = max(5, min(600, int(src["interval"])))
                except Exception:
                    pass
        if "notifications" in body and isinstance(body["notifications"], dict):
            cfg_not = cfg.setdefault("notifications", {})
            src = body["notifications"]
            if "expiry_notice_days" in src:
                cfg_not["expiry_notice_days"] = bounded_int(src["expiry_notice_days"], 0, 0, 365, "到期提醒天数")
            if "concurrency_notice" in src:
                cfg_not["concurrency_notice"] = bool(src["concurrency_notice"])
            if "webhook_url" in src:
                value = str(src["webhook_url"] or "").strip()
                if value and not re.match(r"^https://[^\s/]+", value, re.I):
                    raise ApiError(400, "Webhook 地址必须使用 HTTPS")
                cfg_not["webhook_url"] = value[:1000]
        if "capacity" in body and isinstance(body["capacity"], dict):
            cap = cfg.setdefault("capacity", {})
            src = body["capacity"]
            if "expected_users" in src:
                cap["expected_users"] = bounded_int(src["expected_users"], 600, 1, 100000, "预期账号规模")
            if "history_max" in src:
                cap["history_max"] = bounded_int(src["history_max"], 60000, 1000, 500000, "历史保留条数")
            if "history_days" in src:
                cap["history_days"] = bounded_int(src["history_days"], 90, 7, 365, "历史保留天数")
            if "page_size" in src:
                size = bounded_int(src["page_size"], 50, 20, 500, "每页条数")
                cap["page_size"] = size
            if "users_cache_ttl" in src:
                cap["users_cache_ttl"] = bounded_int(src["users_cache_ttl"], 3, 0, 60, "用户缓存秒数")
        previous = panel.config_store.data
        panel.config_store.data = cfg
        try:
            panel.save_config()
        except Exception:
            panel.config_store.data = previous
            raise

    def api_config_test(self):
        panel = self.server.panel
        if not panel.emby_ready():
            raise ApiError(400, "请先填写 Emby 地址和 API Key")
        info = panel.emby().call("GET", "/System/Info")
        return self.send_json({
            "ok": True,
            "server": {
                "name": info.get("ServerName") or info.get("Name"),
                "version": info.get("Version"),
                "id": info.get("Id"),
                "os": info.get("OperatingSystem"),
            },
        })

    # ---- 概览 ----
    def api_diagnose(self):
        """逐步诊断 Emby 连通性，返回每一步耗时与错误，便于快速定位问题。"""
        panel = self.server.panel
        cfg = panel.config
        url = (cfg.get("emby_url") or "").strip()
        if not url:
            raise ApiError(400, "尚未配置 Emby 地址，请先在设置页填写")
        steps = []

        def add(name, ok, ms, error="", detail=""):
            steps.append({
                "name": name,
                "ok": bool(ok),
                "ms": round(ms, 1),
                "error": error,
                "detail": detail,
            })

        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        t0 = time.monotonic()
        try:
            sock = socket.create_connection((host, port), timeout=4)
            sock.close()
            add("TCP 连接 %s:%d" % (host, port), True, (time.monotonic() - t0) * 1000)
        except Exception as exc:
            add("TCP 连接 %s:%d" % (host, port), False, (time.monotonic() - t0) * 1000, "%s: %s" % (type(exc).__name__, exc))
            return self.send_json({"ok": False, "steps": steps, "emby_url": url})

        t0 = time.monotonic()
        try:
            public = panel.emby().call("GET", "/System/Info/Public", timeout=5) or {}
            add("Emby 公开信息接口", True, (time.monotonic() - t0) * 1000,
                detail="%s v%s" % (public.get("ServerName", "?"), public.get("Version", "?")))
        except EmbyError as exc:
            add("Emby 公开信息接口", False, (time.monotonic() - t0) * 1000, exc.message)

        if not cfg.get("api_key"):
            add("API Key 鉴权", False, 0, "未填写 API Key")
        else:
            t0 = time.monotonic()
            try:
                info = panel.emby().call("GET", "/System/Info", timeout=6) or {}
                add("API Key 鉴权", True, (time.monotonic() - t0) * 1000,
                    detail="%s v%s" % (info.get("ServerName", "?"), info.get("Version", "?")))
                t0 = time.monotonic()
                users = panel.emby().call("GET", "/Users", timeout=6) or []
                add("读取用户列表", True, (time.monotonic() - t0) * 1000, detail="%d 个用户" % len(users))
            except EmbyError as exc:
                add("API Key 鉴权", False, (time.monotonic() - t0) * 1000, exc.message)

        ok = all(step["ok"] for step in steps)
        return self.send_json({"ok": ok, "steps": steps, "emby_url": url})

    def api_overview(self):
        panel = self.server.panel
        if not panel.emby_ready():
            raise ApiError(400, "尚未配置 Emby 服务器，请先到「设置」页填写")
        emby = panel.emby()
        errors: dict = {}

        def run(name, fn, default):
            try:
                return fn()
            except EmbyError as exc:
                errors[name] = exc.message
                return default

        jobs = {
            "info": (lambda: emby.call("GET", "/System/Info", timeout=8), {}),
            # 概览只需要账号数量，与用户列表共用同一份快照缓存，避免重复拉几百 KB
            "users": (lambda: panel.users_snapshot(
                lambda: emby.call("GET", "/Users", timeout=8) or []), []),
            "sessions": (lambda: emby.call("GET", "/Sessions", timeout=8), []),
            "counts": (lambda: panel.cached("counts", 30,
                                            lambda: emby.call("GET", "/Items/Counts", timeout=8)), {}),
            "libraries": (lambda: panel.cached("libraries_raw", 60,
                                               lambda: emby.call("GET", "/Library/VirtualFolders", timeout=8)), []),
            "activity": (lambda: panel.cached("activity", 20,
                                              lambda: emby.call("GET", "/System/ActivityLog/Entries?Limit=12", timeout=8)), {}),
        }
        results: dict = {}
        with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="overview") as pool:
            futures = {pool.submit(run, name, fn, default): name for name, (fn, default) in jobs.items()}
            for fut in as_completed(futures):
                results[futures[fut]] = fut.result()

        info = results.get("info") or {}
        if not info and len(errors) >= len(jobs):
            raise ApiError(502, errors.get("info", "无法连接 Emby"))
        users = results.get("users") or []
        sessions = results.get("sessions") or []
        counts = results.get("counts") or {}
        libraries = results.get("libraries") or []
        activity = results.get("activity") or {}
        activity_items = activity.get("Items") or []
        active = [s for s in sessions if s.get("NowPlayingItem")]
        return self.send_json({
            "server": {
                "name": info.get("ServerName"),
                "version": info.get("Version"),
                "os": info.get("OperatingSystem"),
                "uptime": info.get("StartupWizardCompleted"),
                "id": info.get("Id"),
            },
            "counts": {
                "movies": counts.get("MovieCount", 0),
                "series": counts.get("SeriesCount", 0),
                "episodes": counts.get("EpisodeCount", 0),
                "songs": counts.get("SongCount", 0),
                "albums": counts.get("AlbumCount", 0),
                "trailers": counts.get("TrailerCount", 0),
            },
            "users": len(users),
            "libraries": len(libraries),
            "active_sessions": len(active),
            "stats": panel.stats(7),
            "activity": [self._activity_item(a) for a in activity_items],
            "sessions": [self._session_item(s) for s in active],
            "errors": errors,
        })

    @staticmethod
    def _activity_item(a: dict) -> dict:
        return {
            "name": a.get("Name", ""),
            "overview": a.get("ShortOverview", ""),
            "type": a.get("Type", ""),
            "user": a.get("UserName", ""),
            "time": a.get("Date", ""),
        }

    @staticmethod
    def _session_item(s: dict) -> dict:
        item = s.get("NowPlayingItem") or {}
        state = s.get("PlayState") or {}
        ticks = state.get("PositionTicks") or 0
        runtime = item.get("RunTimeTicks") or 0
        progress = round(ticks / runtime * 100, 1) if runtime else 0
        transcode = s.get("TranscodingInfo") or {}
        return {
            "id": s.get("Id"),
            "user": s.get("UserName", ""),
            "user_id": s.get("UserId"),
            "item_id": item.get("Id"),
            "item": item.get("Name", ""),
            "type": item.get("Type", ""),
            "series": item.get("SeriesName", ""),
            "season": item.get("ParentIndexNumber"),
            "episode": item.get("IndexNumber"),
            "progress": progress,
            "paused": bool(state.get("IsPaused")),
            "client": s.get("Client", ""),
            "device": s.get("DeviceName", ""),
            "app_version": s.get("ApplicationVersion", ""),
            "play_method": state.get("PlayMethod", ""),
            "bitrate": transcode.get("Bitrate") or item.get("Bitrate") or 0,
            "remote": s.get("RemoteEndPoint", ""),
            "last_activity": s.get("LastActivityDate", ""),
            "runtime_ticks": runtime,
            "position_ticks": ticks,
        }

    # ---- 用户 ----
    def api_users_list(self):
        panel = self.server.panel
        emby = panel.emby()
        ttl = int(panel.capacity.get("users_cache_ttl") or 3)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="users") as pool:
            # 600+ 人的 /Users 响应可能几百 KB，短时缓存让「切页 / 编辑 / 刷新」不再重复拉全量
            users_f = pool.submit(panel.users_snapshot,
                                  lambda: emby.call("GET", "/Users", None, 8) or [], ttl)
            libs_f = pool.submit(self._libraries_raw)
            users = users_f.result() or []
            libs = libs_f.result()
        # Older Emby-compatible servers may omit Policy from /Users; fetch details only when needed.
        missing_policy = [u for u in users if not isinstance(u.get("Policy"), dict)
                          or "IsAdministrator" not in u.get("Policy", {})]
        details = {}
        # 保护：老版本 Emby 若整表缺 Policy，逐个补全 600 次会把面板拖死，宁可退回列表字段
        if missing_policy and len(missing_policy) <= 60:
            with ThreadPoolExecutor(max_workers=min(8, len(missing_policy)), thread_name_prefix="user-detail") as pool:
                futures = {pool.submit(emby.call, "GET", "%s/%s" % (USERS, u.get("Id", "")), None, 8): u
                           for u in missing_policy if u.get("Id")}
                for future in as_completed(futures):
                    user = futures[future]
                    try:
                        details[str(user.get("Id", ""))] = future.result() or {}
                    except Exception:
                        pass
        meta = panel.state["users_meta"]
        today_map = panel.today_totals()
        items = []
        now = now_ts()
        for u in users:
            uid = str(u.get("Id", ""))
            m = meta.get(uid) or {}
            list_policy = u.get("Policy") if isinstance(u.get("Policy"), dict) else {}
            detail = details.get(uid) or {}
            detail_policy = detail.get("Policy") if isinstance(detail.get("Policy"), dict) else {}
            policy = dict(detail_policy)
            policy.update(list_policy)
            admin_value = policy.get("IsAdministrator")
            if admin_value is None:
                admin_value = u.get("IsAdministrator")
            if admin_value is None:
                admin_value = detail_policy.get("IsAdministrator", detail.get("IsAdministrator", False))
            is_admin = bool(admin_value)
            policy["IsAdministrator"] = is_admin
            is_whitelisted = bool(m.get("whitelist", False))
            quota_minutes = max(0, int(m.get("quota_minutes") or 0))
            expire_at = max(0, int(m.get("expire_at") or 0))
            is_expired = bool(expire_at and expire_at <= now)
            has_duration = bool(quota_minutes or expire_at)
            priority = 0 if is_admin else (1 if is_whitelisted else (2 if has_duration else 3))
            items.append({
                "id": uid,
                "name": u.get("Name", ""),
                "policy": policy,
                "is_admin": is_admin,
                "is_whitelisted": is_whitelisted,
                "has_duration": has_duration,
                "is_expired": is_expired,
                "priority": priority,
                "last_login": u.get("LastLoginDate"),
                "last_activity": u.get("LastActivityDate"),
                "is_disabled": bool(policy.get("IsDisabled")),
                "max_concurrent": max(0, int(m.get("max_concurrent") or 0)),
                "meta": {
                    "invite": m.get("invite", ""),
                    "quota_minutes": quota_minutes,
                    "expire_at": expire_at,
                    "note": m.get("note", ""),
                    "created_at": m.get("created_at", 0),
                    "whitelist": is_whitelisted,
                },
                "today_minutes": today_map.get(uid, 0.0),
            })
        active = panel.state.get("active", {})
        active_counts = {}
        for info in active.values():
            uid = str(info.get("user_id") or "")
            if uid: active_counts[uid] = active_counts.get(uid, 0) + 1
        for item in items:
            item["active_sessions"] = active_counts.get(item["id"], 0)
        items.sort(key=lambda item: (item["priority"], str(item.get("name", "")).casefold()))
        return self.send_json({"items": items, "libraries": libs})

    def api_user_create(self, body: dict):
        panel = self.server.panel
        name = str(body.get("name") or "").strip()
        password = str(body.get("password") or "")
        if not name:
            raise ApiError(400, "用户名不能为空")
        if len(name) > 32:
            raise ApiError(400, "用户名过长")
        if password and len(password) < 6:
            raise ApiError(400, "密码至少 6 位")
        if panel.user_by_name(name):
            raise ApiError(409, "用户名已存在")
        max_concurrent = bounded_int(body.get("max_concurrent"), 0, 0, 50, "并发上限")
        toggles = body.get("toggles") or {}
        user = panel.create_user(name, password, toggles)
        uid = str(user.get("Id", ""))
        meta = panel.state["users_meta"]
        meta[uid] = {
            "invite": "管理员创建",
            "quota_minutes": int(body.get("quota_minutes") or 0),
            "expire_at": int(body.get("expire_at") or 0),
            "max_concurrent": max_concurrent,
            "whitelist": bool(body.get("whitelist", False)),
            "note": str(body.get("note") or ""),
            "created_at": now_ts(),
        }
        panel.save_state()
        panel.audit("user_create", [uid], changed_fields=["user", "quota_minutes", "expire_at"])
        return self.send_json({"ok": True, "user": {"id": uid, "name": user.get("Name", name)}})

    def api_user_patch(self, uid: str, body: dict):
        panel = self.server.panel
        uid = urllib.parse.unquote(uid)
        with panel.user_lock(uid):
            return self._user_patch(uid, body)

    def _user_patch(self, uid: str, body: dict):
        panel = self.server.panel
        if body.get("toggles"):
            panel.apply_policy(uid, body["toggles"])
        meta = panel.state["users_meta"].setdefault(uid, {})
        if "disabled" in (body.get("toggles") or {}):
            meta.pop("disabled_by_expiry", None)
        if "quota_minutes" in body:
            meta["quota_minutes"] = max(0, int(body.get("quota_minutes") or 0))
        if "max_concurrent" in body:
            meta["max_concurrent"] = max(0, min(50, int(body.get("max_concurrent") or 0)))
        if "expire_at" in body:
            try:
                meta["expire_at"] = max(0, int(body.get("expire_at") or 0))
            except Exception:
                meta["expire_at"] = 0
            meta.pop("expired_handled", None)
        if "note" in body:
            meta["note"] = str(body.get("note") or "")
        if "whitelist" in body:
            meta["whitelist"] = bool(body.get("whitelist"))
        panel.save_state()
        panel.audit("user_update", [uid], changed_fields=list(body.keys()))
        return self.send_json({"ok": True})

    def api_user_password(self, uid: str, body: dict):
        panel = self.server.panel
        uid = urllib.parse.unquote(uid)
        if body.get("generate"):
            alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%"
            password = "".join(secrets.choice(alphabet) for _ in range(18))
            panel.set_password(uid, password)
            panel.audit("user_password_reset", [uid], changed_fields=["password"], detail="随机密码生成；未保存明文")
            return self.send_json({"ok": True, "password": password, "show_once": True})
        password = str(body.get("password") or "")
        if len(password) < 6:
            raise ApiError(400, "密码至少 6 位")
        panel.set_password(uid, password)
        panel.audit("user_password_reset", [uid], changed_fields=["password"], detail="管理员设置新密码")
        return self.send_json({"ok": True})

    def api_user_delete(self, uid: str):
        panel = self.server.panel
        uid = urllib.parse.unquote(uid)
        panel.emby().call("DELETE", "%s/%s" % (USERS, uid))
        panel.state["users_meta"].pop(uid, None)
        panel.save_state()
        panel.audit("user_delete", [uid], changed_fields=["user"])
        return self.send_json({"ok": True})

    # ---- 公开用户账号中心（独立于管理员登录） ----
    def account_cookie(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == "account_sid": return value
        return ""

    def account_identity(self):
        panel = self.server.panel
        rec = panel.account_sessions.get(self.account_cookie())
        if not rec: raise ApiError(401, "请先登录 Emby 账号")
        uid, username, expires = rec
        if expires <= now_ts():
            panel.account_sessions.pop(self.account_cookie(), None)
            raise ApiError(401, "账号登录已过期，请重新登录")
        return str(uid), str(username)

    def account_profile(self, uid, username):
        panel = self.server.panel
        meta = panel.state["users_meta"].get(str(uid), {})
        expiry = int(meta.get("expire_at") or 0)
        left = expiry - now_ts() if expiry else 0
        notice_days = int(panel.config.get("notifications", {}).get("expiry_notice_days", 3) or 0)
        notice = ""
        if expiry and left <= 0: notice = "账号已到期，请联系管理员处理。"
        elif expiry and left <= notice_days * 86400:
            notice = "账号将在 %d 天内到期，请联系管理员续期。" % max(1, (left + 86399) // 86400)
        return {"user": {"id": str(uid), "name": username}, "expire_at": expiry,
                "quota_minutes": int(meta.get("quota_minutes") or 0),
                "quota_used": panel.today_minutes(str(uid)),
                "max_concurrent": int(meta.get("max_concurrent") or 0), "notice": notice}

    def api_account_login(self, body):
        panel = self.server.panel
        ip = self.client_address[0]
        attempts = [t for t in panel.account_login_attempts.get(ip, []) if t > now_ts() - 300]
        if len(attempts) >= 12: raise ApiError(429, "登录尝试过多，请 5 分钟后重试")
        username, password = str(body.get("username") or "").strip(), str(body.get("password") or "")
        if not username or not password: raise ApiError(400, "请输入 Emby 用户名和密码")
        auth_header = {'X-Emby-Authorization': 'MediaBrowser Client="EmbyPanel", Device="Browser", DeviceId="emby-panel-account", Version="%s"' % VERSION}
        try:
            auth = panel.emby().call("POST", "/Users/AuthenticateByName", {"Username": username, "Pw": password}, 8, extra_headers=auth_header)
        except EmbyError:
            attempts.append(now_ts()); panel.account_login_attempts[ip] = attempts
            raise ApiError(401, "Emby 用户名或密码错误，或当前服务器不支持账号中心登录")
        user = auth.get("User") or {}; uid = str(user.get("Id") or "")
        if not uid: raise ApiError(502, "Emby 未返回用户信息")
        panel.account_login_attempts.pop(ip, None)
        sid = secrets.token_urlsafe(32); name = str(user.get("Name") or username)
        panel.account_sessions[sid] = (uid, name, now_ts() + 43200)
        return self.send_json(self.account_profile(uid, name), headers={"Set-Cookie": "account_sid=%s; Path=/; Max-Age=43200; HttpOnly; SameSite=Lax" % sid})

    def api_account_get(self):
        uid, username = self.account_identity()
        return self.send_json(self.account_profile(uid, username))

    def api_account_logout(self):
        self.server.panel.account_sessions.pop(self.account_cookie(), None)
        return self.send_json({"ok": True}, headers={"Set-Cookie": "account_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"})

    def api_account_password(self, body):
        uid, username = self.account_identity()
        old, new = str(body.get("old_password") or ""), str(body.get("new_password") or "")
        if len(new) < 6: raise ApiError(400, "新密码至少 6 位")
        panel = self.server.panel
        auth_header = {'X-Emby-Authorization': 'MediaBrowser Client="EmbyPanel", Device="Browser", DeviceId="emby-panel-account", Version="%s"' % VERSION}
        try:
            auth = panel.emby().call("POST", "/Users/AuthenticateByName", {"Username": username, "Pw": old}, 8, extra_headers=auth_header)
            if str((auth.get("User") or {}).get("Id") or "") != uid: raise ApiError(403, "认证账号不匹配")
            panel.emby().call("POST", "%s/%s/Password" % (USERS, urllib.parse.quote(uid)), {"CurrentPw": old, "NewPw": new}, 8)
        except EmbyError: raise ApiError(400, "原密码错误或 Emby 不支持自助修改密码")
        panel.audit("self_password_change", [uid], changed_fields=["password"], detail="用户自助修改密码")
        return self.send_json({"ok": True, "message": "密码已修改；面板不会保存明文密码"})

    # ---- 用户续期码 ----
    def _renewal(self, code):
        panel = self.server.panel
        code = str(code or "").strip().upper()
        return next((r for r in panel.state.setdefault("renewal_codes", []) if r.get("code") == code), None)

    def _renewal_status(self, rec):
        if rec.get("revoked"): return "revoked"
        if rec.get("expires_at") and int(rec["expires_at"]) <= now_ts(): return "expired"
        if rec.get("used_at"): return "used"
        return "active"

    def api_renewals_list(self):
        items = []
        for rec in self.server.panel.state.setdefault("renewal_codes", []):
            item = dict(rec); item["status"] = self._renewal_status(rec); items.append(item)
        return self.send_json({"items": items})

    def api_renewal_create(self, body):
        panel = self.server.panel
        count = bounded_int(body.get("count"), 1, 1, 50, "续期码数量")
        days = bounded_int(body.get("days"), 30, 1, 3650, "续期天数")
        expires_days = bounded_int(body.get("expires_in_days"), 30, 0, 3650, "续期码有效期")
        username = str(body.get("username") or "").strip()
        if username and not panel.user_by_name(username): raise ApiError(404, "绑定的 Emby 用户不存在")
        codes = []; now = now_ts()
        for _ in range(count):
            code = "REN-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
            panel.state.setdefault("renewal_codes", []).append({"code":code,"days":days,"username":username,
                "created_at":now,"expires_at":now+expires_days*86400 if expires_days else 0,
                "used_at":0,"used_by":"","revoked":False})
            codes.append(code)
        panel.save_state(); panel.audit("renewal_create", detail="创建 %d 个续期码" % len(codes))
        return self.send_json({"ok":True,"codes":codes})

    def api_renewal_revoke(self, code):
        panel = self.server.panel
        with panel.renewal_lock, panel.state_store.lock:
            rec = self._renewal(urllib.parse.unquote(code))
            if not rec: raise ApiError(404, "续期码不存在")
            rec["revoked"] = True
            panel.save_state()
        panel.audit("renewal_revoke", detail="作废续期码")
        return self.send_json({"ok":True})

    def api_renewal_check(self, query):
        rec = self._renewal((query.get("code") or [""])[0])
        if not rec: return self.send_json({"valid":False,"message":"续期码无效"})
        status = self._renewal_status(rec)
        if status != "active":
            msg = {"revoked":"续期码已作废","expired":"续期码已过期","used":"续期码已使用"}.get(status,"续期码不可用")
            return self.send_json({"valid":False,"message":msg})
        return self.send_json({"valid":True,"days":int(rec.get("days") or 0),"username":rec.get("username") or ""})

    def api_renewal_redeem(self, body):
        panel = self.server.panel
        code = str(body.get("code") or "").strip().upper()
        username = str(body.get("username") or "").strip()
        if not username: raise ApiError(400, "请输入 Emby 用户名")
        user = panel.user_by_name(username)
        if not user: raise ApiError(404, "Emby 用户不存在")
        uid = str(user.get("Id") or "")
        with panel.renewal_lock, panel.user_lock(uid):
            with panel.state_store.lock:
                rec = self._renewal(code)
                if not rec or self._renewal_status(rec) != "active": raise ApiError(400, "续期码无效、已过期或已使用")
                bound = str(rec.get("username") or "")
                if bound and bound.casefold() != username.casefold(): raise ApiError(403, "该续期码绑定了其他账号")
                days = int(rec.get("days") or 0)
                meta_before = dict(panel.state["users_meta"].get(uid) or {})
                old_expiry = int(meta_before.get("expire_at") or 0)
                reenable = bool(meta_before.get("disabled_by_expiry"))
            now = now_ts()
            expiry = max(now, old_expiry) + days * 86400
            if reenable:
                policy = panel.get_policy(uid)
                if policy.get("IsDisabled"):
                    policy["IsDisabled"] = False
                    panel.emby().call("POST", "%s/%s/Policy" % (USERS, uid), policy)
            # Only after all Emby calls succeed do we consume the code and persist
            # the new expiry. The renewal lock prevents concurrent redemptions.
            with panel.state_store.lock:
                rec = self._renewal(code)
                if not rec or self._renewal_status(rec) != "active": raise ApiError(409, "续期码已被其他请求使用，请重新检查")
                meta = panel.state["users_meta"].setdefault(uid, {})
                meta["expire_at"] = expiry
                meta.pop("expired_handled", None)
                if reenable:
                    meta.pop("disabled_by_expiry", None)
                rec["used_at"] = now
                rec["used_by"] = username
                panel.save_state()
        panel.audit("renewal_redeem", [uid], changed_fields=["expire_at"], detail="用户兑换续期码")
        return self.send_json({"ok":True,"expire_at":expiry,"message":"账号已成功续期"})

    def api_user_renew(self, uid, body):
        panel = self.server.panel; uid = urllib.parse.unquote(uid)
        days = bounded_int(body.get("days"), 30, 1, 3650, "续期天数")
        with panel.renewal_lock, panel.user_lock(uid):
            user = panel.emby().call("GET", "%s/%s" % (USERS, urllib.parse.quote(uid, safe="")), timeout=8)
            with panel.state_store.lock:
                meta_before = dict(panel.state["users_meta"].get(uid) or {})
                old = int(meta_before.get("expire_at") or 0)
                reenable = bool(meta_before.get("disabled_by_expiry"))
            expiry = max(now_ts(), old) + days * 86400
            if reenable:
                policy = user.get("Policy") or panel.get_policy(uid)
                if policy.get("IsDisabled"):
                    policy["IsDisabled"] = False
                    panel.emby().call("POST", "%s/%s/Policy" % (USERS, uid), policy)
            with panel.state_store.lock:
                meta = panel.state["users_meta"].setdefault(uid, {})
                meta["expire_at"] = expiry
                meta.pop("expired_handled", None)
                if reenable:
                    meta.pop("disabled_by_expiry", None)
                panel.save_state()
        panel.audit("user_renew", [uid], changed_fields=["expire_at"], detail="管理员续期 %d 天" % days)
        return self.send_json({"ok":True,"expire_at":expiry})

    # ---- 邀请码 ----
    def api_invites_list(self):
        panel = self.server.panel
        items = []
        for inv in panel.state["invites"]:
            items.append({
                **inv,
                "status": panel.invite_status(inv),
                "remaining": max(0, int(inv.get("max_uses", 1)) - len(inv.get("uses", []))),
            })
        return self.send_json({"items": items, "registration_enabled": panel.config.get("registration", {}).get("enabled", True)})

    def api_invite_create(self, body: dict):
        panel = self.server.panel
        count = bounded_int(body.get("count"), 1, 1, 50, "邀请码数量")
        max_uses = bounded_int(body.get("max_uses"), 1, 1, 100, "邀请码可用次数")
        expires_in_days = bounded_int(body.get("expires_in_days"), 7, 0, 3650, "邀请码有效期")
        user_expire_days = bounded_int(body.get("user_expire_days"), 0, 0, 3650, "账号有效期")
        preset = body.get("preset") or {}
        if not isinstance(preset, dict):
            raise ApiError(400, "邀请码默认策略格式无效")
        note = str(body.get("note") or "")
        server_address = str(body.get("server_address") or "").strip()
        if server_address and not re.match(r"^https?://[^\s/]+", server_address, re.I):
            raise ApiError(400, "Emby 地址必须使用 HTTP(S)")
        raw_links = body.get("client_links") or []
        if not isinstance(raw_links, list):
            raise ApiError(400, "客户端链接必须是列表")
        client_links = [str(x).strip()[:500] for x in raw_links if isinstance(x, str) and str(x).strip()][:20]
        if any(not re.match(r"^https?://[^\s/]+", link, re.I) for link in client_links):
            raise ApiError(400, "客户端链接必须使用 HTTP(S)")
        now = now_ts()
        codes = []
        for _ in range(count):
            code = "EMB-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            inv = {
                "code": code,
                "created_at": now,
                "expires_at": now + expires_in_days * 86400 if expires_in_days > 0 else 0,
                "max_uses": max_uses,
                "uses": [],
                "note": note,
                "welcome_message": str(body.get("welcome_message") or "")[:1000],
                "server_address": server_address[:500],
                "client_links": client_links,
                "user_expire_days": max(0, user_expire_days),
                "preset": preset,
                "revoked": False,
            }
            panel.state["invites"].append(inv)
            codes.append(code)
        panel.save_state()
        panel.audit("invite_create", detail="创建 %d 个邀请码" % len(codes))
        return self.send_json({"ok": True, "codes": codes})

    def api_invite_action(self, code: str, action: str):
        panel = self.server.panel
        inv = panel.find_invite(code)
        if not inv:
            raise ApiError(404, "邀请码不存在")
        if action == "revoke":
            inv["revoked"] = True
        else:
            panel.state["invites"] = [i for i in panel.state["invites"] if i is not inv]
        panel.save_state()
        panel.audit("invite_" + action, detail="邀请码操作")
        return self.send_json({"ok": True})

    def _preset_toggles(self, preset: dict) -> dict:
        toggles = {
            "admin": False,
            "allow_media_playback": True,
            "allow_remote": True,
            "allow_download": bool(preset.get("allow_download", False)),
            "allow_video_transcode": preset.get("allow_transcoding", True),
            "allow_audio_transcode": preset.get("allow_transcoding", True),
            "allow_live_tv": bool(preset.get("allow_live_tv", False)),
        }
        if preset.get("folders") == "all" or not preset.get("folders"):
            toggles["all_folders"] = True
        else:
            toggles["all_folders"] = False
            toggles["folders"] = list(preset.get("folders") or [])
        if preset.get("devices"):
            toggles["all_devices"] = False
            toggles["devices"] = list(preset["devices"])
        else:
            toggles["all_devices"] = True
        return toggles

    def api_register_check(self, query: dict):
        panel = self.server.panel
        code = (query.get("code", [""])[0] or "").strip()
        inv = panel.find_invite(code)
        if not inv:
            return self.send_json({"valid": False, "message": "邀请码不存在"})
        status = panel.invite_status(inv)
        if status != "active":
            message = {"revoked": "邀请码已作废", "expired": "邀请码已过期", "used": "邀请码已用完"}[status]
            return self.send_json({"valid": False, "message": message})
        return self.send_json({
            "valid": True,
            "remaining": int(inv.get("max_uses", 1)) - len(inv.get("uses", [])),
            "note": inv.get("note", ""),
            "welcome_message": inv.get("welcome_message", ""),
            "server_address": inv.get("server_address", ""),
            "client_links": inv.get("client_links", []),
        })

    def api_register(self, body: dict):
        with self.server.panel.invite_lock:
            return self._api_register_locked(body)

    def _api_register_locked(self, body: dict):
        panel = self.server.panel
        if not panel.config.get("registration", {}).get("enabled", True):
            raise ApiError(403, "注册通道已关闭")
        if not panel.emby_ready():
            raise ApiError(503, "服务器尚未就绪，请联系管理员")
        inv = panel.find_invite(str(body.get("code") or ""))
        if not inv:
            raise ApiError(400, "邀请码不存在")
        if panel.invite_status(inv) != "active":
            raise ApiError(400, "邀请码无效或已被使用")
        name = str(body.get("name") or "").strip()
        password = str(body.get("password") or "")
        if not re.match(r"^[^\s/\\]{2,32}$", name):
            raise ApiError(400, "用户名需为 2-32 个字符，不能包含空格和斜杠")
        if len(password) < 6:
            raise ApiError(400, "密码至少 6 位")
        if panel.user_by_name(name):
            raise ApiError(409, "用户名已被占用")
        toggles = self._preset_toggles(inv.get("preset") or {})
        user = panel.create_user(name, password, toggles)
        uid = str(user.get("Id", ""))
        days = int(inv.get("user_expire_days") or 0)
        meta = panel.state["users_meta"].setdefault(uid, {})
        meta.update({
            "invite": inv["code"],
            "quota_minutes": 0,
            "expire_at": now_ts() + days * 86400 if days > 0 else 0,
            "note": inv.get("note", ""),
            "created_at": now_ts(),
        })
        inv.setdefault("uses", []).append({"name": name, "at": now_ts()})
        panel.save_state()
        return self.send_json({"ok": True, "name": name, "welcome_message": inv.get("welcome_message", ""),
                               "server_address": inv.get("server_address", ""), "client_links": inv.get("client_links", [])})

    # ---- 媒体库 ----
    def _libraries_raw(self) -> list:
        panel = self.server.panel

        def fetch():
            libs = panel.emby().call("GET", "/Library/VirtualFolders", timeout=8) or []
            out = []
            for lib in libs:
                out.append({
                    "id": lib.get("ItemId") or lib.get("Guid") or lib.get("Name"),
                    "name": lib.get("Name", ""),
                    "type": lib.get("CollectionType") or lib.get("LibraryOptions", {}).get("Type") or "mixed",
                    "paths": lib.get("Locations") or [],
                })
            return out

        try:
            return panel.cached("libraries_processed", 60, fetch)
        except EmbyError:
            return []

    def api_libraries(self):
        return self.send_json({"items": self._libraries_raw()})

    def api_library_scan(self, body: dict):
        panel = self.server.panel
        emby = panel.emby()
        lib_id = str(body.get("id") or "").strip()
        if lib_id:
            emby.call("POST", "/Items/%s/Refresh?Recursive=true&MetadataRefreshMode=Default&ImageRefreshMode=Default&ReplaceAllMetadata=false" % urllib.parse.quote(lib_id))
            return self.send_json({"ok": True, "message": "已触发该媒体库刷新"})
        emby.call("POST", "/Library/Refresh")
        return self.send_json({"ok": True, "message": "已触发全库扫描"})

    # ---- 会话 ----
    def api_sessions(self):
        panel = self.server.panel
        sessions = panel.emby().call("GET", "/Sessions", timeout=8) or []
        active = [self._session_item(s) for s in sessions if s.get("NowPlayingItem")]
        user_limits = {str(uid): max(0, int(meta.get("max_concurrent") or 0)) for uid, meta in panel.state.get("users_meta", {}).items()}
        active_counts = {}
        for session in sessions:
            if session.get("NowPlayingItem") and session.get("UserId"):
                uid = str(session.get("UserId")); active_counts[uid] = active_counts.get(uid, 0) + 1
        for item in active:
            item["max_concurrent"] = user_limits.get(str(item.get("user_id") or ""), 0)
            item["active_sessions"] = active_counts.get(str(item.get("user_id") or ""), 0)
        all_sessions = []
        for s in sessions:
            all_sessions.append({
                "id": s.get("Id"),
                "user": s.get("UserName", ""),
                "client": s.get("Client", ""),
                "device": s.get("DeviceName", ""),
                "app_version": s.get("ApplicationVersion", ""),
                "remote": s.get("RemoteEndPoint", ""),
                "last_activity": s.get("LastActivityDate", ""),
                "playing": bool(s.get("NowPlayingItem")),
                "user_id": str(s.get("UserId") or ""),
                "max_concurrent": user_limits.get(str(s.get("UserId") or ""), 0),
            })
        return self.send_json({"items": active, "all": all_sessions})

    def api_session_stop(self, sid: str):
        panel = self.server.panel
        sid = urllib.parse.unquote(sid)
        panel.emby().call("POST", "/Sessions/%s/Playing/Stop" % urllib.parse.quote(sid))
        return self.send_json({"ok": True})

    def api_session_message(self, sid, body):
        panel = self.server.panel
        sid = urllib.parse.unquote(sid)
        header = str(body.get("header") or "面板通知")[:80]
        text = str(body.get("text") or "").strip()[:500]
        if not text: raise ApiError(400, "消息内容不能为空")
        panel.emby().call("POST", "/Sessions/%s/Message" % urllib.parse.quote(sid),
                          {"Header": header, "Text": text, "TimeoutMs": 8000})
        panel.audit("session_message", detail="发送会话消息")
        return self.send_json({"ok": True})

    def api_stats(self, query: dict):
        panel = self.server.panel
        days = int((query.get("days") or ["7"])[0] or 7)
        return self.send_json(panel.stats(days))

    def api_activity(self, query: dict):
        panel = self.server.panel
        days = max(1, min(30, int((query.get("days") or ["3"])[0] or 3)))
        limit = max(1, min(500, int((query.get("limit") or ["100"])[0] or 100)))
        since = _dt.datetime.fromtimestamp(now_ts() - days * 86400, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        data = panel.emby().call("GET", "/System/ActivityLog/Entries?Limit=%d&MinDate=%s" % (limit, urllib.parse.quote(since)), timeout=8) or {}
        items = [self._activity_item(a) for a in (data.get("Items") or [])]
        return self.send_json({"items": items, "total": data.get("TotalRecordCount", len(items))})

    # ---- 设备 ----
    def api_devices(self):
        panel = self.server.panel
        devices = panel.emby().call("GET", "/Devices", timeout=8) or []
        items = []
        for d in devices:
            items.append({
                "id": d.get("Id"),
                "name": d.get("Name", ""),
                "app": d.get("AppName", ""),
                "version": d.get("AppVersion", ""),
                "last_user": d.get("LastUserName", ""),
                "last_activity": d.get("DateLastActivity") or d.get("LastActivityDate"),
                "reported": d.get("DateLastActivity"),
            })
        return self.send_json({"items": items})

    def api_device_delete(self, did: str):
        panel = self.server.panel
        did = urllib.parse.unquote(did)
        panel.emby().call("DELETE", "/Devices/%s" % urllib.parse.quote(did))
        return self.send_json({"ok": True})

    # ---- 黑白名单 ----
    def api_enforce_get(self):
        panel = self.server.panel
        return self.send_json({
            "settings": panel.config.get("enforcement", {}),
            "violations": list(reversed(panel.state["violations"]))[:100],
        })

    def api_enforce_put(self, body: dict):
        panel = self.server.panel
        enf = panel.config.setdefault("enforcement", {})
        if "enabled" in body:
            enf["enabled"] = bool(body.get("enabled"))
        if "mode" in body and body.get("mode") in ("blacklist", "whitelist"):
            enf["mode"] = body["mode"]
        if "list" in body and isinstance(body.get("list"), list):
            enf["list"] = [str(x).strip() for x in body["list"] if str(x).strip()]
        if "interval" in body:
            try:
                enf["interval"] = max(5, min(600, int(body["interval"])))
            except Exception:
                pass
        panel.save_config()
        return self.send_json({"ok": True, "settings": enf})

    # ---- 任务 / 服务器 ----
    def api_tasks(self):
        panel = self.server.panel
        tasks = panel.emby().call("GET", "/ScheduledTasks", timeout=8) or []
        items = []
        for t in tasks:
            last = t.get("LastExecutionResult") or {}
            items.append({
                "id": t.get("Id"),
                "name": t.get("Name", ""),
                "state": t.get("State", ""),
                "description": t.get("Description", ""),
                "category": t.get("Category", ""),
                "last_status": last.get("Status", ""),
                "last_start": last.get("StartTimeUtc"),
                "last_end": last.get("EndTimeUtc"),
                "last_error": last.get("ErrorMessage", ""),
            })
        return self.send_json({"items": items})

    def api_task_run(self, tid: str):
        panel = self.server.panel
        tid = urllib.parse.unquote(tid)
        panel.emby().call("POST", "/ScheduledTasks/%s/Running" % urllib.parse.quote(tid))
        return self.send_json({"ok": True})

    def api_logs(self):
        panel = self.server.panel
        logs = panel.emby().call("GET", "/System/Logs", timeout=8) or []
        items = []
        for log in logs:
            items.append({
                "name": log.get("Name", ""),
                "size": log.get("Size", 0),
                "modified": log.get("DateModified"),
            })
        return self.send_json({"items": items})

    def api_log_file(self, query: dict):
        panel = self.server.panel
        name = (query.get("name") or [""])[0]
        if not name:
            raise ApiError(400, "缺少日志文件名")
        raw, ctype = panel.emby().call(
            "GET", "/System/Logs/Log?name=%s" % urllib.parse.quote(name), raw=True, timeout=60
        )
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if len(text) > 800_000:
            text = text[-800_000:]
        self.send_json({"name": name, "content": text})

    def api_restart(self):
        self.server.panel.emby().call("POST", "/System/Restart")
        return self.send_json({"ok": True, "message": "重启指令已发送"})

    def api_shutdown(self):
        self.server.panel.emby().call("POST", "/System/Shutdown")
        return self.send_json({"ok": True, "message": "关闭指令已发送"})

    def api_cache_clean(self):
        panel = self.server.panel
        tasks = panel.emby().call("GET", "/ScheduledTasks") or []
        target = None
        for t in tasks:
            name = str(t.get("Name", "")).lower()
            if "cache" in name or "缓存" in str(t.get("Name", "")):
                target = t
                break
        if not target:
            raise ApiError(404, "未找到缓存清理任务，可在「服务器任务」里手动运行")
        panel.emby().call("POST", "/ScheduledTasks/%s/Running" % urllib.parse.quote(str(target.get("Id"))))
        return self.send_json({"ok": True, "task": target.get("Name")})


# ---------------------------------------------------------------------------
# 启动 / 停止
# ---------------------------------------------------------------------------

def start(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, data_dir: Path | None = None) -> dict:
    """启动面板服务，返回运行时对象（可重复调用实现热重启）。"""
    rt = getattr(builtins, RUNTIME_KEY, None)
    if rt:
        stop_runtime(rt)
    panel = Panel(data_dir=data_dir, host=host, port=port)
    # 合并写盘模式下，进程退出前兜底刷一次，避免丢最近几秒的播放记录
    atexit.register(panel.state_store.flush)
    atexit.register(panel.billing_store.flush)
    server = PanelServer((host, port), panel)
    thread = threading.Thread(target=server.serve_forever, name="emby-panel-http", daemon=True)
    thread.start()
    panel.start_monitor()
    runtime = {"server": server, "panel": panel, "thread": thread, "url": "http://%s:%d" % (host, port)}
    setattr(builtins, RUNTIME_KEY, runtime)
    data_path = data_dir or (BASE_DIR / "data")
    lan = bool(host in ("", "0.0.0.0", "::"))
    if lan:
        urls = ["http://%s:%d" % (ip, port) for ip in local_ip_addresses()]
        runtime["urls"] = urls or ["http://<本机局域网IP>:%d" % port]
        print("[EmbyPanel] 已启动，监听 0.0.0.0:%d（所有设备可访问）" % port)
        print("    本机访问：http://127.0.0.1:%d" % port)
        for u in runtime["urls"]:
            print("    局域网访问：%s" % u)
    else:
        runtime["urls"] = [runtime["url"]]
        print("[EmbyPanel] 已启动：%s（仅本机可访问）" % runtime["url"])
    print("[EmbyPanel] 数据目录：%s" % data_path)
    return runtime


def stop_runtime(rt: dict) -> None:
    try:
        rt["panel"].stop_monitor()
    except Exception:
        pass
    try:
        rt["panel"].state_store.flush()
        rt["panel"].billing_store.flush()
    except Exception:
        pass
    try:
        rt["server"].shutdown()
        rt["server"].server_close()
    except Exception:
        pass


def stop() -> None:
    rt = getattr(builtins, RUNTIME_KEY, None)
    if rt:
        stop_runtime(rt)
        setattr(builtins, RUNTIME_KEY, None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Emby 管理面板")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", default="")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir) if args.data_dir else None
    rt = start(args.host, args.port, data_dir)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop_runtime(rt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
