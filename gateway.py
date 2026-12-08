#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Emby 管理面板 · 多线路网关
====================================================
每条线路是一个独立端口的反向代理，直通 Emby；在 HTTP 层完成：

  · 播放器黑白名单（按 客户端名 / 设备名 / UA 匹配，支持 * 通配）
  · 设备数上限（按套餐下发的 device_limit，统计窗口内去重设备）
  · 用户线路授权（只允许走被授权的线路）
  · IP 黑白名单（支持单 IP 与 CIDR）
  · 线路健康巡检（可用率、延迟）、流量与拦截统计

相比「轮询会话再踢掉」的做法，网关层拦截在请求入口就返回 403，
不会先建立播放再被中断，体验和准确性都更好；轮询仍保留作为兜底。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
}

BLOCK_HTML = (
    "<!doctype html><meta charset='utf-8'><title>访问受限</title>"
    "<div style='font-family:system-ui;max-width:520px;margin:12vh auto;padding:0 24px;color:#222'>"
    "<h2 style='margin:0 0 12px'>播放器未获授权</h2><p style='color:#666;line-height:1.7'>{msg}</p>"
    "<p style='color:#999;font-size:13px'>线路：{line} · 时间：{time}</p></div>"
)


def now_ts() -> int:
    return int(time.time())


def day_str(ts: int = 0) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts or now_ts()))


def wildcard_match(pattern: str, text: str) -> bool:
    pat = str(pattern or "").strip().lower()
    if not pat:
        return False
    text = str(text or "").lower()
    if "*" in pat or "?" in pat:
        regex = "^" + re.escape(pat).replace(r"\*", ".*").replace(r"\?", ".") + "$"
        try:
            return re.search(regex, text) is not None
        except re.error:
            return False
    return pat in text


def ip_in_cidr(ip: str, cidr: str) -> bool:
    try:
        if "/" not in cidr:
            return ip == cidr
        net, bits = cidr.split("/", 1)
        bits = int(bits)
        if ":" in ip or ":" in net:
            return False
        to_int = lambda a: (int(a.split(".")[0]) << 24) + (int(a.split(".")[1]) << 16) + \
                           (int(a.split(".")[2]) << 8) + int(a.split(".")[3])
        mask = (0xFFFFFFFF << (32 - bits)) & 0xFFFFFFFF if bits else 0
        return (to_int(ip) & mask) == (to_int(net) & mask)
    except Exception:
        return False


def default_gateway() -> dict:
    return {
        "enabled": False,
        "lines": [],
        "rules": {
            "enabled": True,
            "mode": "blacklist",
            "clients": [],
            "devices": [],
            "user_agents": [],
            "action": "block",
            "message": "该播放器未获授权，请使用站点公告里的官方客户端。",
            "ip_blacklist": [],
            "ip_whitelist": [],
        },
        "device_limit": {"enforce": True, "window_days": 7, "overflow_action": "block"},
        "log_size": 1200,
        "health_interval": 60,
    }


def default_line(index: int = 1) -> dict:
    return {
        "id": "line%d" % index,
        "name": "线路 %d" % index,
        "port": 8090 + index,
        "upstream": "",
        "enabled": False,
        "region": "",
        "note": "",
        "max_sessions": 0,
    }


# ---------------------------------------------------------------------------
# 规则引擎（独立可测）
# ---------------------------------------------------------------------------

def evaluate(rules: dict, client: str, device: str, ua: str, ip: str) -> tuple:
    """返回 (是否命中规则, 原因)。是否真的拦截由 rules.action 决定。"""
    if not rules or not rules.get("enabled", True):
        return False, ""
    message = rules.get("message") or "该播放器未获授权。"

    blacklist = rules.get("ip_blacklist") or []
    for entry in blacklist:
        if entry and ip_in_cidr(ip, str(entry).strip()):
            return True, "IP 已被限制访问（%s）。" % entry

    whitelist = rules.get("ip_whitelist") or []
    if whitelist and ip:
        if not any(ip_in_cidr(ip, str(e).strip()) for e in whitelist if str(e).strip()):
            return True, "当前网络不在允许访问的范围内。"

    fields = [
        ("clients", client),
        ("devices", device),
        ("user_agents", ua),
    ]
    if rules.get("mode") == "whitelist":
        patterns = []
        for key, _ in fields:
            patterns.extend(rules.get(key) or [])
        if not patterns:
            return False, ""
        for key, value in fields:
            for pat in rules.get(key) or []:
                if wildcard_match(pat, value):
                    return False, ""
        return True, message

    for key, value in fields:
        for pat in rules.get(key) or []:
            if wildcard_match(pat, value):
                label = {"clients": "客户端", "devices": "设备", "user_agents": "User-Agent"}[key]
                return True, "%s「%s」被列入黑名单。" % (label, pat)
    return False, ""


def parse_emby_auth(header: str) -> dict:
    """解析 MediaBrowser Client="x", Device="y", DeviceId="z", Version="v"。"""
    out = {}
    if not header:
        return out
    for key in ("Client", "Device", "DeviceId", "Version", "Token"):
        m = re.search(r'%s\s*=\s*"([^"]*)"' % key, header, re.I)
        if m:
            out[key.lower()] = m.group(1)
    return out


def device_fingerprint(client: str, device: str, device_id: str, ua: str) -> str:
    if device_id:
        return device_id[:64]
    raw = "|".join([client or "", device or "", ua or ""]).lower()
    return "fp_" + hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 代理处理器
# ---------------------------------------------------------------------------

class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "EmbyLine/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_HEAD(self):
        self.handle_any("HEAD")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")

    def do_OPTIONS(self):
        self.handle_any("OPTIONS")

    # -- 请求体--
    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length:
            try:
                n = int(length)
            except Exception:
                n = 0
            if n <= 0:
                return b""
            if n > 8 * 1024 * 1024:
                return b""
            return self.rfile.read(n)
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65536).strip()
                try:
                    size = int(line.split(b";")[0], 16)
                except Exception:
                    break
                if size == 0:
                    self.rfile.readline(65536)
                    break
                total += size
                if total > 8 * 1024 * 1024:
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline(65536)
            return b"".join(chunks)
        return b""

    # -- 拒绝--
    def _deny(self, reason: str, line: dict):
        gw = self.server.manager
        gw.record_block(line, self.client_address[0], self.headers.get("User-Agent", ""), reason,
                        self.path, getattr(self, "_who", {}))
        msg = reason
        accept = (self.headers.get("Accept") or "").lower()
        body = None
        ctype = "text/plain; charset=utf-8"
        if "text/html" in accept:
            body = BLOCK_HTML.format(msg=msg, line=line.get("name", ""),
                                     time=time.strftime("%Y-%m-%d %H:%M:%S")).encode("utf-8")
            ctype = "text/html; charset=utf-8"
        else:
            body = json.dumps({"error": msg, "code": "gateway_blocked",
                               "line": line.get("name", "")}, ensure_ascii=False).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        self.send_response(403)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    # -- 主流程 --
    def handle_any(self, method: str):
        line = self.server.line
        gw = self.server.manager
        started = time.time()
        self._who = {}
        try:
            body = self._read_body() if method in ("POST", "PUT", "DELETE") else b""
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path or "/"

            token = (self.headers.get("X-Emby-Token") or self.headers.get("X-MediaBrowser-Token")
                     or self.headers.get("X-Emby-Authorization-Token") or "")
            if not token:
                qs = urllib.parse.parse_qs(parsed.query)
                token = (qs.get("api_key") or qs.get("ApiKey") or qs.get("X-Emby-Token") or [""])[0]
            auth = parse_emby_auth(self.headers.get("X-Emby-Authorization") or "")
            client = self.headers.get("X-Emby-Client") or auth.get("client") or ""
            device = self.headers.get("X-Emby-Device-Name") or auth.get("device") or ""
            device_id = self.headers.get("X-Emby-Device-Id") or auth.get("deviceid") or ""
            ua = self.headers.get("User-Agent") or ""
            ip = self.client_address[0]

            identity = gw.identify(token) if token else None
            if identity:
                client = client or identity.get("client", "")
                device = device or identity.get("device", "")
                device_id = device_id or identity.get("device_id", "")
            who = {
                "uid": identity.get("uid") if identity else "",
                "username": identity.get("name") if identity else "",
                "client": client, "device": device, "ua": ua, "ip": ip,
                "device_id": device_id,
            }
            self._who = who

            # 1) 播放器 / IP 规则
            hit, reason = evaluate(gw.rules(), client, device, ua, ip)
            if hit:
                if (gw.rules().get("action") or "block") == "block":
                    return self._deny(reason, line)
                gw.record_block(line, ip, ua, "[仅记录] " + reason, path, who)

            # 2) 线路授权 + 设备数（需要识别到用户）
            if identity:
                uid = identity.get("uid")
                if uid and not gw.line_allowed(uid, line.get("id")):
                    return self._deny("当前账号未授权使用该线路，请在用户中心查看可用线路。", line)
                allowed, why = gw.check_device_limit(uid, device_fingerprint(client, device, device_id, ua),
                                                    client, device, ua, line, ip)
                if not allowed:
                    return self._deny(why, line)

            # 3) 转发（登录请求需要读回响应体以提取令牌）
            is_login = "/Users/AuthenticateByName" in path
            status, up_headers, length, resp_body = self._forward(method, line, path, parsed.query, body, is_login)

            # 4) 回写登录令牌
            if is_login and status < 400 and resp_body:
                gw.capture_login(resp_body, up_headers, who)

            gw.record_request(line, ip, who, method, path, status, time.time() - started, length)

        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                gw.record_error(line, "%s" % exc)
                payload = json.dumps({"error": "线路转发失败", "detail": str(exc)[:200]},
                                     ensure_ascii=False).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
            except Exception:
                pass

    def _forward(self, method: str, line: dict, path: str, query: str, body: bytes, want_body: bool = False):
        upstream = str(line.get("upstream") or "").strip()
        if not upstream:
            raise RuntimeError("线路未配置上游地址")
        parsed = urllib.parse.urlparse(upstream)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        base = parsed.path.rstrip("/")
        target = base + path + (("?" + query) if query else "")

        if parsed.scheme == "https":
            ctx = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection(host, port, timeout=600, context=ctx)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=600)

        headers = {}
        for key, value in self.headers.items():
            if key.lower() in HOP_HEADERS:
                continue
            headers[key] = value
        headers["Host"] = parsed.netloc
        if body:
            headers["Content-Length"] = str(len(body))

        conn.request(method, target, body=body if body else None, headers=headers)
        resp = conn.getresponse()

        out_headers = []
        for key, value in resp.getheaders():
            if key.lower() in HOP_HEADERS:
                continue
            out_headers.append((key, value))

        length = resp.getheader("Content-Length")
        chunked = (resp.getheader("Transfer-Encoding") or "").lower() == "chunked"

        self.send_response(resp.status)
        for key, value in out_headers:
            self.send_header(key, value)
        if not length and not chunked:
            self.send_header("Connection", "close")
            self.close_connection = True
        elif chunked:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

        sent = 0
        captured = []
        if method != "HEAD":
            try:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if want_body and sum(len(c) for c in captured) < 65536:
                        captured.append(chunk)
                    self.wfile.write(chunk)
                    sent += len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
        try:
            conn.close()
        except Exception:
            pass
        return resp.status, dict(out_headers), sent, b"".join(captured)


class LineServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256   # 600+ 人同时拉流/上报进度，默认 5 的排队深度不够

    def __init__(self, addr, handler, line: dict, manager):
        super().__init__(addr, handler)
        self.line = line
        self.manager = manager


# ---------------------------------------------------------------------------
# 管理器
# ---------------------------------------------------------------------------

class GatewayManager:
    def __init__(self, panel):
        self.panel = panel
        self.lock = threading.RLock()
        self.servers = {}          # line_id -> LineServer
        self.threads = {}          # line_id -> Thread
        self.errors = {}           # line_id -> str
        self.health = {}           # line_id -> {"ok","ms","at","uptime","samples"}
        self.stats = {}            # line_id -> {"bytes","requests","blocked","day"}
        self.tokens = {}           # token -> identity
        self.devices = {}          # uid -> {fp: {...}}
        self.logs = []             # 访问/拦截日志（内存环）
        self.devices_dirty = False
        self.stop_event = threading.Event()
        self.health_thread = None

    # -- 配置 --
    def cfg(self) -> dict:
        gw = self.panel.config.setdefault("gateway", default_gateway())
        for key, value in default_gateway().items():
            gw.setdefault(key, value)
        return gw

    def rules(self) -> dict:
        return self.cfg().get("rules") or {}

    def lines(self) -> list:
        return [l for l in (self.cfg().get("lines") or []) if isinstance(l, dict)]

    def line_get(self, line_id: str):
        for l in self.lines():
            if l.get("id") == line_id:
                return l
        return None

    def save(self) -> None:
        self.panel.save_config()

    # -- 生命周期 --
    def apply(self) -> dict:
        """按配置增删/重启线路监听。返回每线状态。"""
        result = {}
        with self.lock:
            configs = {l.get("id"): l for l in self.lines() if l.get("id")}
            for line_id in list(self.servers.keys()):
                if line_id not in configs:
                    self._stop(line_id)
            for line_id, line in configs.items():
                want = bool(line.get("enabled"))
                running = line_id in self.servers
                need_restart = False
                if running:
                    current = self.servers[line_id].line
                    need_restart = (int(current.get("port") or 0) != int(line.get("port") or 0)
                                    or str(current.get("upstream")) != str(line.get("upstream")))
                if not want:
                    if running:
                        self._stop(line_id)
                    result[line_id] = "stopped"
                    continue
                if running and not need_restart:
                    self.servers[line_id].line = line
                    result[line_id] = "running"
                    continue
                if running:
                    self._stop(line_id)
                ok, message = self._start(line)
                result[line_id] = "running" if ok else message
            self.panel.save_config()
        return result

    def _start(self, line: dict):
        line_id = line.get("id")
        port = int(line.get("port") or 0)
        if not port or port < 1024 or port > 65535:
            self.errors[line_id] = "端口不合法（需 1024—65535）"
            return False, self.errors[line_id]
        if not line.get("upstream"):
            self.errors[line_id] = "未配置上游 Emby 地址"
            return False, self.errors[line_id]
        try:
            server = LineServer(("0.0.0.0", port), GatewayHandler, line, self)
        except OSError as exc:
            self.errors[line_id] = "端口 %d 无法监听：%s" % (port, exc)
            return False, self.errors[line_id]
        thread = threading.Thread(target=server.serve_forever, name="line-" + str(line_id), daemon=True)
        thread.start()
        self.servers[line_id] = server
        self.threads[line_id] = thread
        self.errors.pop(line_id, None)
        self.stats.setdefault(line_id, {"bytes": 0, "requests": 0, "blocked": 0, "day": day_str()})
        return True, "running"

    def _stop(self, line_id: str):
        server = self.servers.pop(line_id, None)
        if server:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        self.threads.pop(line_id, None)

    def stop_all(self):
        self.stop_event.set()
        with self.lock:
            for line_id in list(self.servers.keys()):
                self._stop(line_id)

    # -- 身份 --
    def remember(self, token: str, identity: dict) -> None:
        if not token:
            return
        with self.lock:
            self.tokens[token] = dict(identity, at=now_ts())
            if len(self.tokens) > 5000:
                trim = sorted(self.tokens.items(), key=lambda kv: kv[1].get("at", 0))[:1000]
                for k, _ in trim:
                    self.tokens.pop(k, None)

    def identify(self, token: str):
        if not token:
            return None
        with self.lock:
            return self.tokens.get(token)

    def capture_login(self, body: bytes, headers: dict, who: dict) -> None:
        data = None
        for key, value in (headers or {}).items():
            if key.lower() == "content-type" and "json" not in str(value).lower():
                return
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            return
        token = data.get("AccessToken") or (data.get("SessionInfo") or {}).get("AccessToken")
        user = data.get("User") or {}
        uid = user.get("Id") or ""
        name = user.get("Name") or who.get("username") or ""
        if not token or not uid:
            return
        self.remember(token, {
            "uid": uid, "name": name,
            "client": who.get("client", ""), "device": who.get("device", ""),
            "device_id": who.get("device_id", ""),
        })
        self.touch_device(uid, device_fingerprint(who.get("client", ""), who.get("device", ""),
                                                 who.get("device_id", ""), who.get("ua", "")),
                          who.get("client", ""), who.get("device", ""), who.get("ua", ""),
                          who.get("ip", ""))

    # -- 设备台账 --
    def touch_device(self, uid: str, fp: str, client: str, device: str, ua: str, ip: str) -> None:
        if not uid or not fp:
            return
        with self.lock:
            bucket = self.devices.setdefault(uid, {})
            rec = bucket.get(fp) or {"first": now_ts(), "sessions": 0}
            rec.update({"last": now_ts(), "client": client[:60], "device": device[:60],
                        "ua": ua[:120], "ip": ip})
            rec["sessions"] = int(rec.get("sessions") or 0) + 1
            bucket[fp] = rec
            self.devices_dirty = True

    def user_devices(self, uid: str, window_days: int = 7) -> list:
        cutoff = now_ts() - window_days * 86400
        with self.lock:
            bucket = self.devices.get(str(uid)) or {}
            return [dict(rec, fp=fp) for fp, rec in bucket.items() if int(rec.get("last") or 0) >= cutoff]

    def check_device_limit(self, uid: str, fp: str, client: str, device: str, ua: str, line: dict, ip: str = ""):
        cfg = self.panel.config.get("gateway", {}).get("device_limit") or {}
        if not cfg.get("enforce", True):
            self.touch_device(uid, fp, client, device, ua, ip)
            return True, ""
        meta = self.panel.user_meta(uid)
        limit = int(meta.get("device_limit") or 0)
        window = int(cfg.get("window_days") or 7)
        active = self.user_devices(uid, window)
        known = {d.get("fp") for d in active}
        if limit > 0 and fp not in known and len(known) >= limit:
            reason = "当前账号最多绑定 %d 台设备，已达上限。可在用户中心解绑旧设备后再试。" % limit
            if cfg.get("overflow_action") == "log":
                self.record_block(line, ip, ua, "[仅记录] " + reason, "device-limit", {"uid": uid})
                self.touch_device(uid, fp, client, device, ua, ip)
                return True, ""
            return False, reason
        self.touch_device(uid, fp, client, device, ua, ip)
        return True, ""

    # -- 线路授权 --
    def line_allowed(self, uid: str, line_id: str) -> bool:
        meta = self.panel.user_meta(uid)
        allowed = meta.get("lines") or []
        if not allowed:
            return True
        return line_id in allowed

    # -- 统计 --
    def _stat(self, line: dict) -> dict:
        line_id = line.get("id")
        today = day_str()
        st = self.stats.setdefault(line_id, {"bytes": 0, "requests": 0, "blocked": 0, "day": today})
        if st.get("day") != today:
            st.update({"bytes": 0, "requests": 0, "blocked": 0, "day": today})
        return st

    def record_request(self, line: dict, ip: str, who: dict, method: str, path: str,
                       status: int, cost: float, length: int) -> None:
        st = self._stat(line)
        st["requests"] += 1
        st["bytes"] += max(0, length)
        if len(self.logs) < 4000:
            self.logs.append({
                "at": now_ts(), "line": line.get("id"), "line_name": line.get("name", ""),
                "ip": ip, "uid": who.get("uid", ""), "user": who.get("username", ""),
                "client": who.get("client", ""), "device": who.get("device", ""),
                "method": method, "path": path[:120], "status": status,
                "ms": int(cost * 1000), "bytes": length, "blocked": False,
            })
        elif len(self.logs) > 4500:
            del self.logs[:-3500]

    def record_block(self, line: dict, ip: str, ua: str, reason: str, path: str, who: dict = None) -> None:
        who = who or {}
        st = self._stat(line)
        st["blocked"] += 1
        self.logs.append({
            "at": now_ts(), "line": line.get("id"), "line_name": line.get("name", ""),
            "ip": ip, "uid": who.get("uid", ""), "user": who.get("username", ""),
            "client": who.get("client", ""), "device": who.get("device", ""), "ua": ua[:120],
            "method": "", "path": path[:120], "status": 403, "ms": 0, "bytes": 0, "blocked": True,
            "reason": reason,
        })
        if len(self.logs) > 4500:
            del self.logs[:-3500]
        try:
            self.panel.add_violation("网关拦截：" + reason, who.get("username", "") or "-",
                                     who.get("client", "") or "-", who.get("device", "") or "-", path[:80])
            # 拦截可能高频发生（扫描、暴力尝试），不逐条同步写盘，交给合并写
            self.panel.state_store.save_soon(3.0)
        except Exception:
            pass

    def record_error(self, line: dict, message: str) -> None:
        self.errors[line.get("id")] = message[:200]

    # -- 健康巡检 --
    def start_health(self) -> None:
        if self.health_thread and self.health_thread.is_alive():
            return
        self.stop_event.clear()

        def loop():
            while not self.stop_event.is_set():
                try:
                    self.check_all()
                except Exception:
                    pass
                interval = int(self.cfg().get("health_interval") or 60)
                self.stop_event.wait(max(20, min(600, interval)))

        self.health_thread = threading.Thread(target=loop, name="line-health", daemon=True)
        self.health_thread.start()

    def check_all(self) -> dict:
        for line in self.lines():
            self.check_line(line)
        return self.health

    def check_line(self, line: dict) -> dict:
        line_id = line.get("id")
        upstream = str(line.get("upstream") or "").strip()
        rec = self.health.setdefault(line_id, {"ok": False, "ms": 0, "at": 0,
                                               "samples": [], "uptime": 0, "version": ""})
        if not upstream:
            rec.update({"ok": False, "ms": 0, "at": now_ts(), "error": "未配置上游"})
            return rec
        parsed = urllib.parse.urlparse(upstream)
        base = "%s://%s" % (parsed.scheme or "http", parsed.netloc)
        started = time.time()
        try:
            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=6,
                                                   context=ssl._create_unverified_context())
            else:
                conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=6)
            conn.request("GET", "/System/Info/Public", headers={"User-Agent": "EmbyPanel-Health"})
            resp = conn.getresponse()
            data = resp.read(4000)
            info = {}
            try:
                info = json.loads(data.decode("utf-8"))
            except Exception:
                info = {}
            conn.close()
            ms = int((time.time() - started) * 1000)
            ok = resp.status == 200
            rec.update({"ok": ok, "ms": ms, "at": now_ts(), "error": "" if ok else "HTTP %d" % resp.status,
                        "version": str(info.get("Version") or "")[:40],
                        "server_name": str(info.get("ServerName") or "")[:40]})
        except Exception as exc:
            rec.update({"ok": False, "ms": 0, "at": now_ts(), "error": str(exc)[:160]})
        samples = rec.setdefault("samples", [])
        samples.append({"at": rec["at"], "ok": bool(rec["ok"]), "ms": rec.get("ms") or 0})
        del samples[:-288]
        if samples:
            rec["uptime"] = round(sum(1 for s in samples if s.get("ok")) * 100.0 / len(samples), 1)
        return rec

    def status(self) -> dict:
        out = []
        for line in self.lines():
            line_id = line.get("id")
            st = self.stats.get(line_id) or {"bytes": 0, "requests": 0, "blocked": 0}
            h = self.health.get(line_id) or {}
            out.append({
                "line": line,
                "running": line_id in self.servers,
                "error": self.errors.get(line_id, ""),
                "health": h,
                "stats": st,
            })
        return {"lines": out, "tokens": len(self.tokens),
                "devices": sum(len(v) for v in self.devices.values())}

    def flush_devices(self) -> None:
        if not self.devices_dirty:
            return
        with self.lock:
            snapshot = {}
            cutoff = now_ts() - 30 * 86400
            for uid, bucket in self.devices.items():
                keep = {fp: rec for fp, rec in bucket.items() if int(rec.get("last") or 0) >= cutoff}
                if keep:
                    snapshot[uid] = keep
            self.panel.state["gw_devices"] = snapshot
            self.devices_dirty = False
        try:
            self.panel.state_store.save_soon(2.0)
        except Exception:
            pass

    def load_devices(self) -> None:
        stored = self.panel.state.get("gw_devices") or {}
        if isinstance(stored, dict):
            with self.lock:
                self.devices = {k: dict(v) for k, v in stored.items() if isinstance(v, dict)}

    def recent_logs(self, limit: int = 200, only_blocked: bool = False, keyword: str = "") -> list:
        items = list(reversed(self.logs))
        if only_blocked:
            items = [i for i in items if i.get("blocked")]
        keyword = (keyword or "").strip().lower()
        if keyword:
            items = [i for i in items if keyword in json.dumps(i, ensure_ascii=False).lower()]
        return items[:max(1, min(1000, limit))]
