#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Emby 管理面板 · v2 接口层
====================================================
以 Mixin 形式挂到 PanelHandler 上，负责：

  · 计费中心：套餐 / 订单 / 卡密 / 收款设置 / 收入看板
  · 多线路网关：线路增删改启停、健康巡检、访问与拦截日志、设备台账
  · 风控：播放器规则、设备上限、保号规则
  · 公开收银台：下单、在线支付回调、卡密兑换、用户可用线路

设计约束：本模块不 import emby_panel，避免循环依赖；只依赖 handler 已有的
send_json / read_json / require_auth / account_identity 等能力。
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
import ssl

from billing import BillError, ORDER_STATUS_LABEL


def now_ts() -> int:
    return int(time.time())


def default_risk() -> dict:
    return {
        "keepalive": {
            "enabled": False,
            "min_minutes": 60,
            "action": "warn",        # warn | disable
            "skip_new_days": 7,
        },
        "notify_before_days": 3,
    }


class PanelV2:
    # ------------------------------------------------------------------
    # 公共工具
    # ------------------------------------------------------------------
    @property
    def panel(self):
        return self.server.panel

    @property
    def billing(self):
        return self.server.panel.billing

    @property
    def gateway(self):
        return self.server.panel.gateway

    def base_url(self) -> str:
        host = self.headers.get("Host") or ("127.0.0.1:%d" % getattr(self.panel, "port", 8097))
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        return "%s://%s" % (proto.split(",")[0].strip(), host)

    def read_form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "json" in ctype:
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
        parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
        return {k: (v[0] if len(v) == 1 else v) for k, v in parsed.items()}

    def risk_cfg(self) -> dict:
        cfg = self.panel.config.setdefault("risk", default_risk())
        for key, value in default_risk().items():
            cfg.setdefault(key, value)
        cfg.setdefault("keepalive", {}).setdefault("enabled", False)
        return cfg

    # ------------------------------------------------------------------
    # 公开路由（无需面板登录）
    # ------------------------------------------------------------------
    def route_public(self, method: str, path: str, query: dict, body: dict) -> bool:
        if path == "/api/shop" and method == "GET":
            self.api_shop_get()
            return True
        if path == "/api/shop/order" and method == "POST":
            self.api_shop_order(body)
            return True
        if path == "/api/shop/redeem" and method == "POST":
            self.api_shop_redeem(body)
            return True
        if path == "/api/pay/notify" and method in ("POST", "GET"):
            self.api_pay_notify()
            return True
        if path == "/api/pay/return" and method == "GET":
            order = (query.get("out_trade_no") or [""])[0]
            target = "/#/shop" + (("?order=" + order) if order else "")
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        if path == "/api/public/lines" and method == "GET":
            self.api_public_lines()
            return True
        if path == "/api/account/shop" and method == "GET":
            self.api_account_shop()
            return True
        return False

    # ------------------------------------------------------------------
    # 收银台
    # ------------------------------------------------------------------
    def api_shop_get(self):
        shop = self.billing.settings_public()
        plans = self.billing.plans(only_enabled=True)
        return self.send_json({"shop": shop, "plans": plans})

    def api_shop_order(self, body: dict):
        panel = self.panel
        plan_id = str(body.get("plan_id") or "")
        channel = str(body.get("channel") or "epay")
        uid = str(body.get("uid") or "").strip()

        # 续费必须绑定当前登录的 Emby 账号，防止给别人下单
        if uid:
            try:
                real_uid, _name = self.account_identity()
                uid = real_uid
            except Exception:
                raise self._err(401, "请先用 Emby 账号登录后再续费")
        elif self.billing.settings().get("allow_self_register", True):
            pass

        order = self.billing.order_create({
            "plan_id": plan_id,
            "uid": uid,
            "username": body.get("username"),
            "password": body.get("password"),
            "channel": channel,
            "contact": body.get("contact"),
            "note": body.get("note"),
        }, actor="user")

        payload = {"ok": True, "order": order, "channel": channel}
        if channel == "epay":
            try:
                payload["pay_url"] = self.billing.epay_pay_url(order, self._epay_type(body), self.base_url())
            except BillError as exc:
                raise self._err(exc.status, exc.message)
        elif channel == "manual":
            manual = self.billing.settings().get("manual") or {}
            payload["manual"] = {"qrcode": manual.get("qrcode") or "", "note": manual.get("note") or ""}
        return self.send_json(payload)

    def _epay_type(self, body: dict) -> str:
        want = str(body.get("pay_type") or "alipay")
        allowed = (self.billing.settings().get("epay") or {}).get("types") or ["alipay"]
        return want if want in allowed else allowed[0]

    def api_shop_redeem(self, body: dict):
        uid, _name = self.account_identity()
        code = str(body.get("code") or "").strip()
        if not code:
            raise self._err(400, "请输入卡密")
        try:
            result = self.billing.card_redeem(code, uid)
        except BillError as exc:
            raise self._err(exc.status, exc.message)
        return self.send_json({"ok": True, **result})

    def api_pay_notify(self):
        params = self.read_form()
        ok, message = self.billing.epay_notify(params)
        body = (message if ok else "fail").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def api_public_lines(self):
        lines = []
        for line in self.gateway.lines():
            if not line.get("enabled"):
                continue
            health = self.gateway.health.get(line.get("id")) or {}
            lines.append({
                "id": line.get("id"),
                "name": line.get("name"),
                "region": line.get("region") or "",
                "note": line.get("note") or "",
                "port": line.get("port"),
                "online": bool(health.get("ok")),
                "latency": health.get("ms") or 0,
            })
        return self.send_json({"lines": lines})

    def api_account_shop(self):
        uid, name = self.account_identity()
        meta = self.panel.user_meta(uid)
        orders = [o for o in self.billing.data.get("orders", []) if str(o.get("uid")) == uid]
        orders.sort(key=lambda o: int(o.get("created") or 0), reverse=True)
        lines = []
        allowed = meta.get("lines") or []
        for line in self.gateway.lines():
            if not line.get("enabled"):
                continue
            if allowed and line.get("id") not in allowed:
                continue
            lines.append({"id": line.get("id"), "name": line.get("name"),
                          "port": line.get("port"), "region": line.get("region") or ""})
        devices = self.gateway.user_devices(uid, 7)
        return self.send_json({
            "user": {"id": uid, "name": name},
            "expire_at": int(meta.get("expire_at") or 0),
            "plan": meta.get("plan_name") or "",
            "device_limit": int(meta.get("device_limit") or 0),
            "devices": devices,
            "lines": lines,
            "orders": [{k: o.get(k) for k in ("no", "plan_name", "amount", "days", "status",
                                              "created", "paid_at", "channel")} for o in orders[:20]],
            "plans": self.billing.plans(only_enabled=True),
            "shop": self.billing.settings_public(),
        })

    # ------------------------------------------------------------------
    # 计费后台
    # ------------------------------------------------------------------
    def route_billing(self, method: str, path: str, query: dict, body: dict) -> bool:
        b = self.billing
        if path == "/api/billing/overview" and method == "GET":
            return self.send_json({
                "stats": b.stats(int((query.get("days") or ["30"])[0] or 30)),
                "plans": b.plans(),
                "settings": b.settings_masked(),
                "shop": b.settings_public(),
                "status_label": ORDER_STATUS_LABEL,
            })
        if path == "/api/billing/plans" and method == "POST":
            try:
                plan = b.plan_save(body)
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True, "plan": plan})
        if path == "/api/billing/orders" and method == "GET":
            status = (query.get("status") or [""])[0]
            keyword = (query.get("q") or [""])[0]
            page = int((query.get("page") or ["1"])[0] or 1)
            data = b.orders_page(status, keyword, page)
            data["status_label"] = ORDER_STATUS_LABEL
            return self.send_json(data)
        if path == "/api/billing/orders" and method == "POST":
            try:
                order = b.order_create(body, actor="admin")
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True, "order": order})
        if path == "/api/billing/cards" and method == "GET":
            return self.send_json(b.cards_page((query.get("status") or [""])[0],
                                               (query.get("plan") or [""])[0],
                                               (query.get("q") or [""])[0]))
        if path == "/api/billing/cards" and method == "POST":
            try:
                made = b.cards_generate(str(body.get("plan_id") or ""),
                                        int(body.get("count") or 1),
                                        str(body.get("note") or ""),
                                        int(body.get("days") or 0))
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True, "cards": made, "text": b.export_cards(made)})
        if path == "/api/billing/settings" and method == "GET":
            return self.send_json({"settings": b.settings_masked(), "shop": b.settings_public(),
                                   "base_url": self.base_url()})
        if path == "/api/billing/settings" and method in ("PUT", "PATCH"):
            return self.send_json({"ok": True, "settings": b.settings_save(body)})
        if path == "/api/billing/epay/test" and method == "POST":
            return self.api_epay_test()

        m = self._match(path, r"^/api/billing/plans/([^/]+)$")
        if m and method == "DELETE":
            try:
                b.plan_delete(m.group(1))
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True})
        m = self._match(path, r"^/api/billing/cards/([^/]+)/void$")
        if m and method == "POST":
            try:
                card = b.card_void(m.group(1))
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True, "card": card})
        m = self._match(path, r"^/api/billing/orders/([^/]+)/(confirm|cancel|refund)$")
        if m and method == "POST":
            action = m.group(2)
            try:
                order = b.order_get(m.group(1))
                if not order:
                    raise BillError(404, "订单不存在")
                if action == "confirm":
                    order = b.order_mark_paid(order, channel=order.get("channel") or "manual", operator="admin")
                elif action == "cancel":
                    order = b.order_cancel(m.group(1), str(body.get("reason") or ""), "admin")
                else:
                    order = b.order_refund(m.group(1), "admin")
            except BillError as exc:
                raise self._err(exc.status, exc.message)
            return self.send_json({"ok": True, "order": order})
        return False

    def api_epay_test(self):
        cfg = self.billing.settings().get("epay") or {}
        gateway = str(cfg.get("gateway") or "").rstrip("/")
        if not gateway:
            raise self._err(400, "请先填写易支付网关地址")
        if not gateway.startswith("http"):
            raise self._err(400, "网关地址需以 http:// 或 https:// 开头")
        started = time.time()
        try:
            req = urllib.request.Request(gateway + "/submit.php", headers={"User-Agent": "EmbyPanel/2.0"})
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
                resp.read(2048)
            ms = int((time.time() - started) * 1000)
        except Exception as exc:
            raise self._err(502, "网关不可达：%s" % str(exc)[:160])
        return self.send_json({"ok": True, "ms": ms,
                               "notify_url": (cfg.get("notify_url") or (self.base_url() + "/api/pay/notify")),
                               "return_url": (cfg.get("return_url") or (self.base_url() + "/#/shop"))})

    # ------------------------------------------------------------------
    # 网关后台
    # ------------------------------------------------------------------
    def route_gateway(self, method: str, path: str, query: dict, body: dict) -> bool:
        gw = self.gateway
        if path == "/api/gateway/status" and method == "GET":
            data = gw.status()
            data["config"] = {
                "enabled": gw.cfg().get("enabled", False),
                "rules": gw.rules(),
                "device_limit": gw.cfg().get("device_limit"),
                "log_size": gw.cfg().get("log_size"),
                "health_interval": gw.cfg().get("health_interval"),
            }
            data["lines"] = [dict(item, health=item["health"], stats=item["stats"]) for item in data["lines"]]
            return self.send_json(data)
        if path == "/api/gateway/apply" and method == "POST":
            result = gw.apply()
            return self.send_json({"ok": True, "result": result, "status": gw.status()})
        if path == "/api/gateway/lines" and method == "POST":
            return self.api_line_save(body)
        if path == "/api/gateway/rules" and method == "GET":
            return self.send_json({"rules": gw.rules(), "device_limit": gw.cfg().get("device_limit")})
        if path == "/api/gateway/rules" and method in ("PUT", "PATCH"):
            return self.api_rules_save(body)
        if path == "/api/gateway/logs" and method == "GET":
            limit = int((query.get("limit") or ["200"])[0] or 200)
            only = (query.get("blocked") or ["0"])[0] in ("1", "true")
            keyword = (query.get("q") or [""])[0]
            return self.send_json({"items": gw.recent_logs(limit, only, keyword)})
        if path == "/api/gateway/devices" and method == "GET":
            return self.api_devices_list(query)
        if path == "/api/gateway/devices/unbind" and method == "POST":
            return self.api_device_unbind(body)

        m = self._match(path, r"^/api/gateway/lines/([^/]+)$")
        if m and method in ("PUT", "PATCH"):
            body = dict(body, id=m.group(1))
            return self.api_line_save(body)
        if m and method == "DELETE":
            return self.api_line_delete(m.group(1))
        m = self._match(path, r"^/api/gateway/lines/([^/]+)/(toggle|test)$")
        if m and method == "POST":
            line = gw.line_get(m.group(1))
            if not line:
                raise self._err(404, "线路不存在")
            if m.group(2) == "toggle":
                line["enabled"] = not bool(line.get("enabled"))
                gw.save()
                gw.apply()
                return self.send_json({"ok": True, "line": line, "status": gw.status()})
            health = gw.check_line(line)
            return self.send_json({"ok": True, "health": health})
        return False

    def api_line_save(self, body: dict):
        gw = self.gateway
        cfg = gw.cfg()
        line_id = str(body.get("id") or "").strip()
        name = str(body.get("name") or "").strip()
        upstream = str(body.get("upstream") or "").strip()
        try:
            port = int(body.get("port") or 0)
        except Exception:
            raise self._err(400, "端口必须是整数")
        if not name:
            raise self._err(400, "线路名称不能为空")
        if upstream and not upstream.startswith("http"):
            raise self._err(400, "上游地址需以 http:// 或 https:// 开头")
        if not (1024 <= port <= 65535):
            raise self._err(400, "端口需在 1024—65535 之间")
        lines = cfg.setdefault("lines", [])
        for other in lines:
            if other.get("id") != line_id and int(other.get("port") or 0) == port:
                raise self._err(409, "端口 %d 已被「%s」占用" % (port, other.get("name")))
        if not line_id:
            line_id = "line" + str(int(time.time()) % 100000)
        line = None
        for item in lines:
            if item.get("id") == line_id:
                line = item
                break
        if line is None:
            line = {"id": line_id}
            lines.append(line)
        line.update({
            "name": name[:40],
            "port": port,
            "upstream": upstream.rstrip("/"),
            "enabled": bool(body.get("enabled", True)),
            "region": str(body.get("region") or "")[:30],
            "note": str(body.get("note") or "")[:120],
            "max_sessions": max(0, int(body.get("max_sessions") or 0)),
        })
        gw.save()
        result = gw.apply()
        return self.send_json({"ok": True, "line": line, "result": result, "status": gw.status()})

    def api_line_delete(self, line_id: str):
        gw = self.gateway
        lines = gw.cfg().setdefault("lines", [])
        for i, line in enumerate(lines):
            if line.get("id") == line_id:
                del lines[i]
                gw.save()
                gw.apply()
                return self.send_json({"ok": True, "status": gw.status()})
        raise self._err(404, "线路不存在")

    def api_rules_save(self, body: dict):
        gw = self.gateway
        rules = gw.cfg().setdefault("rules", {})
        src = body.get("rules") if isinstance(body.get("rules"), dict) else body
        for key in ("enabled",):
            if key in src:
                rules[key] = bool(src[key])
        if "mode" in src and src["mode"] in ("blacklist", "whitelist"):
            rules["mode"] = src["mode"]
        if "action" in src and src["action"] in ("block", "log"):
            rules["action"] = src["action"]
        for key in ("clients", "devices", "user_agents", "ip_blacklist", "ip_whitelist"):
            if key in src and isinstance(src[key], list):
                rules[key] = [str(x).strip() for x in src[key] if str(x).strip()][:200]
        if "message" in src:
            rules["message"] = str(src["message"])[:300]
        if isinstance(body.get("device_limit"), dict):
            dl = gw.cfg().setdefault("device_limit", {})
            src_dl = body["device_limit"]
            if "enforce" in src_dl:
                dl["enforce"] = bool(src_dl["enforce"])
            if "window_days" in src_dl:
                dl["window_days"] = max(1, min(90, int(src_dl["window_days"] or 7)))
            if "overflow_action" in src_dl and src_dl["overflow_action"] in ("block", "log"):
                dl["overflow_action"] = src_dl["overflow_action"]
        gw.save()
        return self.send_json({"ok": True, "rules": rules, "device_limit": gw.cfg().get("device_limit")})

    def api_devices_list(self, query: dict):
        gw = self.gateway
        try:
            users = self.panel.emby().call("GET", "/Users", timeout=8) or []
        except Exception:
            users = []
        names = {str(u.get("Id")): u.get("Name", "") for u in users}
        rows = []
        for uid, bucket in list(gw.devices.items()):
            if not bucket:
                continue
            meta = self.panel.user_meta(uid)
            rows.append({
                "uid": uid,
                "name": names.get(uid) or meta.get("name") or uid,
                "plan": meta.get("plan_name") or "",
                "device_limit": int(meta.get("device_limit") or 0),
                "count": len(bucket),
                "devices": sorted(
                    [dict(rec, fp=fp) for fp, rec in bucket.items()],
                    key=lambda d: int(d.get("last") or 0), reverse=True),
            })
        rows.sort(key=lambda r: r["count"], reverse=True)
        keyword = (query.get("q") or [""])[0].strip().lower()
        if keyword:
            rows = [r for r in rows if keyword in str(r["name"]).lower()]
        return self.send_json({"items": rows[:300]})

    def api_device_unbind(self, body: dict):
        uid = str(body.get("uid") or "")
        fp = str(body.get("fp") or "")
        if not uid or not fp:
            raise self._err(400, "缺少参数")
        gw = self.gateway
        removed = False
        with gw.lock:
            bucket = gw.devices.get(uid) or {}
            if fp in bucket:
                del bucket[fp]
                removed = True
                gw.devices_dirty = True
            if not bucket:
                gw.devices.pop(uid, None)
        gw.flush_devices()
        try:
            self.panel.audit("gateway.unbind_device", [uid], detail="解绑设备 %s" % fp)
        except Exception:
            pass
        return self.send_json({"ok": True, "removed": removed})

    # ------------------------------------------------------------------
    # 风控
    # ------------------------------------------------------------------
    def route_risk(self, method: str, path: str, query: dict, body: dict) -> bool:
        if path == "/api/risk" and method == "GET":
            return self.send_json({"risk": self.risk_cfg()})
        if path == "/api/risk" and method in ("PUT", "PATCH"):
            cfg = self.risk_cfg()
            ka = cfg.setdefault("keepalive", {})
            src = body.get("keepalive") if isinstance(body.get("keepalive"), dict) else body
            if "enabled" in src:
                ka["enabled"] = bool(src["enabled"])
            if "min_minutes" in src:
                ka["min_minutes"] = max(0, min(100000, int(src["min_minutes"] or 0)))
            if "action" in src and src["action"] in ("warn", "disable"):
                ka["action"] = src["action"]
            if "skip_new_days" in src:
                ka["skip_new_days"] = max(0, min(90, int(src["skip_new_days"] or 0)))
            if "notify_before_days" in body:
                cfg["notify_before_days"] = max(0, min(30, int(body["notify_before_days"] or 0)))
            self.panel.save_config()
            return self.send_json({"ok": True, "risk": cfg})
        if path == "/api/risk/keepalive/preview" and method == "GET":
            return self.send_json(preview_keepalive(self.panel))
        if path == "/api/risk/keepalive/run" and method == "POST":
            result = enforce_keepalive(self.panel, dry_run=False)
            return self.send_json({"ok": True, **result})
        return False

    # ------------------------------------------------------------------
    def _match(self, path: str, pattern: str):
        import re
        return re.match(pattern, path)

    def _err(self, status: int, message: str):
        # 取当前处理器所在模块的 ApiError：先看同类方法的全局命名空间，
        # 再回落到 sys.modules，避免循环导入与重复模块实例导致类型不匹配
        import sys as _sys
        fn = getattr(self.__class__, "api_login", None)
        exc_cls = getattr(fn, "__globals__", {}).get("ApiError") if fn else None
        if exc_cls is None:
            mod = _sys.modules.get(self.__class__.__module__)
            exc_cls = getattr(mod, "ApiError", None)
        if exc_cls is None:
            raise RuntimeError(message)
        return exc_cls(status, message)


# ---------------------------------------------------------------------------
# 保号规则
# ---------------------------------------------------------------------------

def month_minutes(panel, uid: str) -> int:
    """本月播放分钟数（单用户查询走缓存，批量场景请用 month_totals）。"""
    return int((panel.month_totals() or {}).get(str(uid), 0))


def preview_keepalive(panel) -> dict:
    cfg = panel.config.get("risk") or {}
    ka = cfg.get("keepalive") or {}
    threshold = int(ka.get("min_minutes") or 0)
    skip_days = int(ka.get("skip_new_days") or 0)
    now = now_ts()
    rows = []
    month_map = panel.month_totals()
    meta_all = panel.state.get("users_meta") or {}
    for uid, meta in meta_all.items():
        if uid == "admin":
            continue
        created = int(meta.get("created_at") or 0)
        if skip_days and created and now - created < skip_days * 86400:
            continue
        minutes = int(month_map.get(uid, 0))
        if minutes < threshold:
            rows.append({"uid": uid, "name": meta.get("name") or uid,
                         "minutes": minutes, "expire_at": int(meta.get("expire_at") or 0),
                         "short": threshold - minutes})
    rows.sort(key=lambda r: r["minutes"])
    return {"threshold": threshold, "count": len(rows), "items": rows[:200],
            "enabled": bool(ka.get("enabled")), "action": ka.get("action") or "warn"}


def enforce_keepalive(panel, dry_run: bool = True) -> dict:
    cfg = panel.config.get("risk") or {}
    ka = cfg.get("keepalive") or {}
    if not ka.get("enabled") and not dry_run:
        return {"skipped": True, "reason": "保号规则未启用"}
    preview = preview_keepalive(panel)
    if dry_run:
        return {"dry_run": True, **preview}
    handled = []
    for row in preview["items"]:
        uid = row["uid"]
        try:
            if (ka.get("action") or "warn") == "disable":
                panel.disable_user(uid, reason="保号规则未达标", by="system")
                handled.append({"uid": uid, "action": "disabled"})
            else:
                panel.warn_user(uid, "本月播放时长 %d 分钟，低于站点保号要求 %d 分钟，请尽快观看以免影响账号。" % (
                    row["minutes"], preview["threshold"]))
                handled.append({"uid": uid, "action": "warned"})
        except Exception as exc:
            handled.append({"uid": uid, "error": str(exc)[:120]})
    return {"ok": True, "threshold": preview["threshold"], "handled": handled}
