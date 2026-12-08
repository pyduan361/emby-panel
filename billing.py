#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Emby 管理面板 · 计费中心
====================================================
套餐、订单、卡密、收款与续费。纯标准库，价格一律用「分」存储。

订单状态：pending（待支付）→ paid（已支付）/ cancelled（已取消）/ expired（超时关闭）/ refunded（已退款）
支付渠道：epay（易支付通用接口，支持支付宝/微信）、manual（人工确认）、card（卡密兑换）

关键约束：
  · 新开账号在「下单时」就建好并置为禁用，付款后启用并起算有效期，
    因此不需要保存用户密码明文；未支付订单超时后账号会被回收。
  · 交付（开通/续期）是幂等的：同一订单重复回调只生效一次。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import urllib.parse

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

ORDER_PENDING = "pending"
ORDER_PAID = "paid"
ORDER_CANCELLED = "cancelled"
ORDER_EXPIRED = "expired"
ORDER_REFUNDED = "refunded"

ORDER_STATUS_LABEL = {
    ORDER_PENDING: "待支付",
    ORDER_PAID: "已支付",
    ORDER_CANCELLED: "已取消",
    ORDER_EXPIRED: "已超时",
    ORDER_REFUNDED: "已退款",
}


def now_ts() -> int:
    return int(time.time())


def day_str(ts: int = 0) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts or now_ts()))


class BillError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def default_plans() -> list:
    """默认套餐：按 600 人站点常见的四档定价，管理员可随时改。"""
    return [
        {"id": "p_month", "name": "月卡", "days": 30, "price": 1500, "device_limit": 2,
         "concurrent": 2, "lines": [], "badge": "", "note": "适合先试用", "enabled": True, "sort": 10},
        {"id": "p_quarter", "name": "季卡", "days": 90, "price": 4000, "device_limit": 3,
         "concurrent": 2, "lines": [], "badge": "推荐", "note": "折合每月更省", "enabled": True, "sort": 20},
        {"id": "p_half", "name": "半年卡", "days": 180, "price": 7000, "device_limit": 3,
         "concurrent": 3, "lines": [], "badge": "", "note": "常用档位", "enabled": True, "sort": 30},
        {"id": "p_year", "name": "年卡", "days": 365, "price": 12000, "device_limit": 5,
         "concurrent": 3, "lines": [], "badge": "最超值", "note": "全年不折腾", "enabled": True, "sort": 40},
    ]


def default_billing() -> dict:
    return {
        "plans": default_plans(),
        "orders": [],
        "cards": [],
        "settings": {
            "shop_enabled": True,
            "shop_title": "开通 / 续费",
            "shop_notice": "付款后自动开通，如未到账请联系管理员。",
            "currency": "CNY",
            "order_timeout_minutes": 120,
            "allow_self_register": True,
            "trial_days": 0,
            "epay": {
                "enabled": False,
                "gateway": "",
                "pid": "",
                "key": "",
                "types": ["alipay", "wxpay"],
                "notify_url": "",
                "return_url": "",
                "site_name": "",
            },
            "manual": {
                "enabled": True,
                "qrcode": "",
                "note": "请转账后把订单号发给管理员，管理员确认后自动开通。",
            },
            "card_enabled": True,
            "refund_days_deduct": True,
        },
    }


class Billing:
    """计费中心。持有独立的 billing.json，与面板 state 解耦。"""

    def __init__(self, panel, store):
        self.panel = panel
        self.store = store
        self.lock = threading.RLock()
        self.pay_lock = threading.RLock()

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    @property
    def data(self) -> dict:
        return self.store.data

    def save(self) -> None:
        self.store.save()

    def settings(self) -> dict:
        return self.data.setdefault("settings", {})

    def _orders(self) -> list:
        return self.data.setdefault("orders", [])

    def _cards(self) -> list:
        return self.data.setdefault("cards", [])

    def _plans(self) -> list:
        return self.data.setdefault("plans", [])

    # ------------------------------------------------------------------
    # 套餐
    # ------------------------------------------------------------------
    def plans(self, only_enabled: bool = False) -> list:
        items = [p for p in self._plans() if isinstance(p, dict)]
        if only_enabled:
            items = [p for p in items if p.get("enabled", True)]
        return sorted(items, key=lambda p: (int(p.get("sort") or 0), str(p.get("name") or "")))

    def plan_get(self, plan_id: str):
        for p in self._plans():
            if p.get("id") == plan_id:
                return p
        return None

    def plan_save(self, body: dict) -> dict:
        plan_id = str(body.get("id") or "").strip()
        name = str(body.get("name") or "").strip()
        if not name:
            raise BillError(400, "套餐名称不能为空")
        try:
            days = int(body.get("days") or 0)
        except Exception:
            raise BillError(400, "有效天数必须是整数")
        if days < 1 or days > 3650:
            raise BillError(400, "有效天数需在 1—3650 天之间")
        try:
            price = int(body.get("price") or 0)
        except Exception:
            raise BillError(400, "价格必须是整数（单位：分）")
        if price < 0:
            raise BillError(400, "价格不能为负")
        if not plan_id:
            plan_id = "p_" + secrets.token_hex(4)
        plan = self.plan_get(plan_id)
        with self.lock:
            if plan is None:
                plan = {"id": plan_id}
                self._plans().append(plan)
            plan.update({
                "name": name[:40],
                "days": days,
                "price": price,
                "device_limit": max(0, min(50, int(body.get("device_limit") or 0))),
                "concurrent": max(0, min(50, int(body.get("concurrent") or 0))),
                "lines": [str(x) for x in (body.get("lines") or []) if str(x).strip()],
                "badge": str(body.get("badge") or "")[:12],
                "note": str(body.get("note") or "")[:120],
                "enabled": bool(body.get("enabled", True)),
                "sort": int(body.get("sort") or 0),
            })
            self.save()
        return plan

    def plan_delete(self, plan_id: str) -> None:
        with self.lock:
            plans = self._plans()
            for i, p in enumerate(plans):
                if p.get("id") == plan_id:
                    del plans[i]
                    self.save()
                    return
        raise BillError(404, "套餐不存在")

    # ------------------------------------------------------------------
    # 订单
    # ------------------------------------------------------------------
    def _new_order_no(self) -> str:
        return time.strftime("%Y%m%d") + secrets.token_hex(3).upper()

    def order_get(self, no: str):
        no = (no or "").strip().upper()
        for o in self._orders():
            if str(o.get("no", "")).upper() == no:
                return o
        return None

    def order_create(self, body: dict, actor: str = "admin") -> dict:
        """创建订单。uid 为空表示新开账号（需要 username/password）。"""
        if not self.settings().get("shop_enabled", True) and actor != "admin":
            raise BillError(403, "商店已关闭")
        plan = self.plan_get(str(body.get("plan_id") or ""))
        if not plan or not plan.get("enabled", True):
            raise BillError(400, "套餐不存在或已下架")
        uid = str(body.get("uid") or "").strip()
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        channel = str(body.get("channel") or "epay")
        if channel not in ("epay", "manual", "card"):
            raise BillError(400, "不支持的支付方式")

        if uid:
            user = self.panel.user_by_id(uid)
            if not user:
                raise BillError(404, "用户不存在")
            username = user.get("Name", username)
        else:
            if not self.settings().get("allow_self_register", True) and actor != "admin":
                raise BillError(403, "当前未开放自助注册，请联系管理员开通")
            if not username:
                raise BillError(400, "请填写要开通的用户名")
            if not password:
                raise BillError(400, "请设置账号密码")
            if len(password) < 6:
                raise BillError(400, "密码至少 6 位")
            if not re.match(r"^[\w\-.@]{2,32}$", username):
                raise BillError(400, "用户名只能用字母、数字、下划线、点、短横线，2—32 位")
            if self.panel.user_by_name(username):
                raise BillError(409, "用户名已存在，请换一个或直接续费")
            created = self.panel.create_user(username, password, {}, disabled=True)
            uid = str(created.get("Id", ""))

        amount = int(plan.get("price") or 0)
        override = body.get("amount")
        if actor == "admin" and override not in (None, ""):
            amount = max(0, int(override))
        days = int(plan.get("days") or 30)

        settings = self.settings()
        timeout = max(5, min(1440, int(settings.get("order_timeout_minutes") or 120)))
        order = {
            "no": self._new_order_no(),
            "uid": uid,
            "username": username,
            "plan_id": plan["id"],
            "plan_name": plan["name"],
            "days": days,
            "amount": amount,
            "status": ORDER_PENDING,
            "channel": channel,
            "created": now_ts(),
            "created_day": day_str(),
            "paid_at": 0,
            "paid_day": "",
            "expire_at": now_ts() + timeout * 60,
            "trade_no": "",
            "operator": actor,
            "note": str(body.get("note") or "")[:200],
            "contact": str(body.get("contact") or "")[:80],
            "delivered": False,
            "is_new_user": not bool(body.get("uid")),
            "source": "admin" if actor == "admin" else "shop",
        }
        with self.lock:
            self._orders().append(order)
            # 只保留最近 5000 单，避免文件无限膨胀
            if len(self._orders()) > 5000:
                del self._orders()[:-5000]
            self.save()
        return order

    def order_mark_paid(self, order: dict, trade_no: str = "", channel: str = "", operator: str = "system") -> dict:
        """幂等交付：已支付且已交付的订单直接返回。"""
        with self.pay_lock:
            if order.get("status") == ORDER_PAID and order.get("delivered"):
                return order
            plan = self.plan_get(order.get("plan_id", "")) or {}
            uid = str(order.get("uid") or "")
            if not uid:
                raise BillError(400, "订单缺少用户")
            days = int(order.get("days") or plan.get("days") or 30)
            try:
                self.panel.apply_plan(uid, plan, days, source="billing", enable=True)
            except Exception as exc:
                raise BillError(502, "开通失败：%s" % exc)
            order["status"] = ORDER_PAID
            order["paid_at"] = now_ts()
            order["paid_day"] = day_str()
            order["delivered"] = True
            if trade_no:
                order["trade_no"] = trade_no
            if channel:
                order["channel"] = channel
            order["operator"] = operator
            order.pop("error", None)
            with self.lock:
                self.save()
            try:
                self.panel.audit("billing.deliver", [uid], detail="订单 %s / %s / %s 分" % (
                    order["no"], order.get("plan_name", ""), order.get("amount")))
                self.panel.notify_paid(order)
            except Exception:
                pass
            return order

    def order_cancel(self, no: str, reason: str = "", operator: str = "admin") -> dict:
        order = self.order_get(no)
        if not order:
            raise BillError(404, "订单不存在")
        if order.get("status") == ORDER_PAID:
            raise BillError(409, "订单已支付，请走退款")
        self._close_pending(order, ORDER_CANCELLED, reason)
        return order

    def order_refund(self, no: str, operator: str = "admin") -> dict:
        order = self.order_get(no)
        if not order:
            raise BillError(404, "订单不存在")
        if order.get("status") != ORDER_PAID:
            raise BillError(409, "只有已支付订单可以退款")
        if self.settings().get("refund_days_deduct", True):
            try:
                self.panel.shrink_plan(str(order.get("uid")), int(order.get("days") or 0))
            except Exception:
                pass
        order["status"] = ORDER_REFUNDED
        order["refunded_at"] = now_ts()
        order["operator"] = operator
        with self.lock:
            self.save()
        try:
            self.panel.audit("billing.refund", [str(order.get("uid"))], detail="订单 %s 退款" % order["no"])
        except Exception:
            pass
        return order

    def _close_pending(self, order: dict, status: str, reason: str = "") -> None:
        order["status"] = status
        order["closed_at"] = now_ts()
        if reason:
            order["close_reason"] = str(reason)[:120]
        # 未支付的新开账号要回收，避免占坑
        if order.get("is_new_user") and not order.get("delivered"):
            uid = str(order.get("uid") or "")
            if uid:
                try:
                    self.panel.delete_user(uid, quiet=True)
                except Exception:
                    pass
                order["reclaimed"] = True
        with self.lock:
            self.save()

    def sweep_orders(self) -> int:
        """后台巡检：关闭超时未支付订单。"""
        now = now_ts()
        closed = 0
        for order in list(self._orders()):
            if order.get("status") == ORDER_PENDING and int(order.get("expire_at") or 0) < now:
                self._close_pending(order, ORDER_EXPIRED, "超时未支付")
                closed += 1
        return closed

    def orders_page(self, status: str = "", keyword: str = "", page: int = 1, size: int = 50) -> dict:
        items = self._orders()
        if status:
            items = [o for o in items if o.get("status") == status]
        keyword = (keyword or "").strip().lower()
        if keyword:
            items = [o for o in items if keyword in str(o.get("no", "")).lower()
                     or keyword in str(o.get("username", "")).lower()
                     or keyword in str(o.get("plan_name", "")).lower()]
        items = sorted(items, key=lambda o: int(o.get("created") or 0), reverse=True)
        total = len(items)
        page = max(1, int(page))
        size = max(10, min(200, int(size)))
        chunk = items[(page - 1) * size: page * size]
        return {"items": chunk, "total": total, "page": page, "size": size}

    # ------------------------------------------------------------------
    # 卡密
    # ------------------------------------------------------------------
    def cards_generate(self, plan_id: str, count: int, note: str = "", days: int = 0) -> list:
        plan = self.plan_get(plan_id)
        if not plan:
            raise BillError(400, "套餐不存在")
        count = max(1, min(500, int(count or 1)))
        made = []
        with self.lock:
            existing = {c.get("code") for c in self._cards()}
            for _ in range(count):
                code = "EMB-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) + "-" + \
                       "".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) + "-" + \
                       "".join(secrets.choice(CODE_ALPHABET) for _ in range(4))
                if code in existing:
                    continue
                existing.add(code)
                card = {
                    "code": code,
                    "plan_id": plan_id,
                    "plan_name": plan.get("name", ""),
                    "days": int(days or plan.get("days") or 30),
                    "status": "unused",
                    "created": now_ts(),
                    "used_by": "",
                    "used_at": 0,
                    "note": str(note or "")[:120],
                }
                self._cards().append(card)
                made.append(card)
            if len(self._cards()) > 20000:
                del self._cards()[:-20000]
            self.save()
        return made

    def card_get(self, code: str):
        code = (code or "").strip().upper()
        for c in self._cards():
            if str(c.get("code", "")).upper() == code:
                return c
        return None

    def card_void(self, code: str) -> dict:
        card = self.card_get(code)
        if not card:
            raise BillError(404, "卡密不存在")
        if card.get("status") == "used":
            raise BillError(409, "卡密已使用，不能作废")
        card["status"] = "void"
        with self.lock:
            self.save()
        return card

    def card_redeem(self, code: str, uid: str) -> dict:
        with self.pay_lock:
            card = self.card_get(code)
            if not card:
                raise BillError(404, "卡密不存在")
            if card.get("status") == "used":
                raise BillError(409, "卡密已被使用")
            if card.get("status") == "void":
                raise BillError(409, "卡密已作废")
            plan = self.plan_get(card.get("plan_id", "")) or {
                "id": card.get("plan_id"), "name": card.get("plan_name"), "days": card.get("days")}
            days = int(card.get("days") or plan.get("days") or 30)
            self.panel.apply_plan(uid, plan, days, source="card", enable=True)
            card["status"] = "used"
            card["used_by"] = uid
            card["used_at"] = now_ts()
            with self.lock:
                self.save()
            try:
                self.panel.audit("billing.card_redeem", [uid], detail="卡密 %s 兑换 %s 天" % (card["code"], days))
            except Exception:
                pass
            return {"card": card, "days": days, "plan": plan.get("name", "")}

    def cards_page(self, status: str = "", plan_id: str = "", keyword: str = "") -> dict:
        items = list(self._cards())
        if status:
            items = [c for c in items if c.get("status") == status]
        if plan_id:
            items = [c for c in items if c.get("plan_id") == plan_id]
        keyword = (keyword or "").strip().upper()
        if keyword:
            items = [c for c in items if keyword in str(c.get("code", "")).upper()]
        items = sorted(items, key=lambda c: int(c.get("created") or 0), reverse=True)
        summary = {
            "total": len(items),
            "unused": sum(1 for c in items if c.get("status") == "unused"),
            "used": sum(1 for c in items if c.get("status") == "used"),
            "void": sum(1 for c in items if c.get("status") == "void"),
        }
        return {"items": items[:500], "summary": summary}

    # ------------------------------------------------------------------
    # 易支付
    # ------------------------------------------------------------------
    def _epay_cfg(self) -> dict:
        return self.settings().setdefault("epay", {})

    @staticmethod
    def epay_sign(params: dict, key: str) -> str:
        pairs = [(k, v) for k, v in params.items()
                 if k not in ("sign", "sign_type") and v not in ("", None)]
        raw = "&".join("%s=%s" % (k, v) for k, v in sorted(pairs))
        return hashlib.md5((raw + key).encode("utf-8")).hexdigest()

    def epay_pay_url(self, order: dict, channel: str = "alipay", base_url: str = "") -> str:
        cfg = self._epay_cfg()
        if not cfg.get("enabled"):
            raise BillError(400, "未启用在线支付")
        gateway = str(cfg.get("gateway") or "").rstrip("/")
        pid = str(cfg.get("pid") or "")
        key = str(cfg.get("key") or "")
        if not gateway or not pid or not key:
            raise BillError(400, "在线支付参数未配置完整")
        notify = str(cfg.get("notify_url") or "").strip() or (base_url.rstrip("/") + "/api/pay/notify")
        back = str(cfg.get("return_url") or "").strip() or (base_url.rstrip("/") + "/#/shop?order=" + order["no"])
        params = {
            "pid": pid,
            "type": channel,
            "out_trade_no": order["no"],
            "notify_url": notify,
            "return_url": back,
            "name": "%s %s" % (cfg.get("site_name") or "Emby 会员", order.get("plan_name", "")),
            "money": "%.2f" % (int(order.get("amount") or 0) / 100.0),
        }
        params["sign"] = self.epay_sign(params, key)
        params["sign_type"] = "MD5"
        return gateway + "/submit.php?" + urllib.parse.urlencode(params)

    def epay_verify(self, params: dict) -> bool:
        cfg = self._epay_cfg()
        key = str(cfg.get("key") or "")
        if not key:
            return False
        sign = str(params.get("sign") or "").lower()
        if not sign:
            return False
        return secrets.compare_digest(self.epay_sign(params, key), sign)

    def epay_notify(self, params: dict) -> tuple:
        """处理异步回调，返回 (是否成功, 提示)。"""
        if not self.epay_verify(params):
            return False, "签名校验失败"
        no = str(params.get("out_trade_no") or "").strip().upper()
        order = self.order_get(no)
        if not order:
            return False, "订单不存在"
        status = str(params.get("trade_status") or "").upper()
        if status not in ("TRADE_SUCCESS", "TRADE_FINISHED"):
            return True, "ignored"
        money = str(params.get("money") or "")
        try:
            paid_cents = int(round(float(money) * 100))
        except Exception:
            paid_cents = -1
        if paid_cents >= 0 and paid_cents < int(order.get("amount") or 0):
            return False, "金额不符"
        try:
            self.order_mark_paid(order, trade_no=str(params.get("trade_no") or ""), channel="epay")
        except BillError as exc:
            return False, exc.message
        return True, "success"

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------
    def stats(self, days: int = 30) -> dict:
        days = max(1, min(365, int(days or 30)))
        now = now_ts()
        start = now - days * 86400
        paid = [o for o in self._orders() if o.get("status") == ORDER_PAID and int(o.get("paid_at") or 0) >= start]
        revenue = sum(int(o.get("amount") or 0) for o in paid)
        today = day_str()
        today_paid = [o for o in paid if o.get("paid_day") == today]
        buckets = {}
        for o in paid:
            d = o.get("paid_day") or day_str(int(o.get("paid_at") or now))
            buckets[d] = buckets.get(d, 0) + int(o.get("amount") or 0)
        series = []
        for i in range(days - 1, -1, -1):
            d = day_str(now - i * 86400)
            series.append({"day": d, "amount": buckets.get(d, 0)})
        pending = [o for o in self._orders() if o.get("status") == ORDER_PENDING]
        by_plan = {}
        for o in paid:
            key = str(o.get("plan_name") or "—")
            by_plan[key] = by_plan.get(key, 0) + int(o.get("amount") or 0)
        top_plans = sorted(by_plan.items(), key=lambda kv: kv[1], reverse=True)[:6]
        expiring = []
        try:
            expiring = self.panel.expiring_users(7)
        except Exception:
            expiring = []
        return {
            "days": days,
            "revenue": revenue,
            "revenue_today": sum(int(o.get("amount") or 0) for o in today_paid),
            "orders_today": len([o for o in self._orders() if o.get("created_day") == today]),
            "paid_count": len(paid),
            "pending_count": len(pending),
            "pending_amount": sum(int(o.get("amount") or 0) for o in pending),
            "avg_amount": int(revenue / len(paid)) if paid else 0,
            "series": series,
            "top_plans": [{"name": k, "amount": v} for k, v in top_plans],
            "expiring": expiring,
            "cards_unused": sum(1 for c in self._cards() if c.get("status") == "unused"),
        }

    # ------------------------------------------------------------------
    # 支付配置
    # ------------------------------------------------------------------
    def settings_public(self) -> dict:
        """给收银台用的配置：不含密钥。"""
        s = self.settings()
        epay = s.get("epay") or {}
        manual = s.get("manual") or {}
        return {
            "shop_enabled": bool(s.get("shop_enabled", True)),
            "shop_title": s.get("shop_title") or "开通 / 续费",
            "shop_notice": s.get("shop_notice") or "",
            "currency": s.get("currency") or "CNY",
            "trial_days": int(s.get("trial_days") or 0),
            "allow_self_register": bool(s.get("allow_self_register", True)),
            "epay_enabled": bool(epay.get("enabled")),
            "epay_types": [t for t in (epay.get("types") or ["alipay"]) if t in ("alipay", "wxpay")],
            "manual_enabled": bool(manual.get("enabled", True)),
            "manual_qrcode": manual.get("qrcode") or "",
            "manual_note": manual.get("note") or "",
            "card_enabled": bool(s.get("card_enabled", True)),
        }

    def settings_save(self, body: dict) -> dict:
        s = self.settings()
        with self.lock:
            for key in ("shop_enabled", "shop_title", "shop_notice", "currency",
                        "allow_self_register", "card_enabled", "refund_days_deduct"):
                if key in body:
                    s[key] = body[key] if key in ("shop_title", "shop_notice", "currency") else bool(body[key])
            if "order_timeout_minutes" in body:
                s["order_timeout_minutes"] = max(5, min(1440, int(body.get("order_timeout_minutes") or 120)))
            if "trial_days" in body:
                s["trial_days"] = max(0, min(365, int(body.get("trial_days") or 0)))
            if isinstance(body.get("epay"), dict):
                epay = s.setdefault("epay", {})
                src = body["epay"]
                for key in ("gateway", "pid", "site_name", "notify_url", "return_url"):
                    if key in src:
                        epay[key] = str(src.get(key) or "").strip()[:400]
                if src.get("key"):
                    epay["key"] = str(src["key"]).strip()
                if src.get("clear_key"):
                    epay["key"] = ""
                if "enabled" in src:
                    epay["enabled"] = bool(src["enabled"])
                if isinstance(src.get("types"), list):
                    epay["types"] = [t for t in src["types"] if t in ("alipay", "wxpay")]
            if isinstance(body.get("manual"), dict):
                manual = s.setdefault("manual", {})
                src = body["manual"]
                if "enabled" in src:
                    manual["enabled"] = bool(src["enabled"])
                for key in ("qrcode", "note"):
                    if key in src:
                        manual[key] = str(src.get(key) or "")[:600]
            self.save()
        return self.settings_masked()

    def settings_masked(self) -> dict:
        s = json.loads(json.dumps(self.settings()))
        epay = s.get("epay") or {}
        key = str(epay.get("key") or "")
        epay["key"] = ("*" * 8 + key[-4:]) if key else ""
        epay["has_key"] = bool(key)
        s["epay"] = epay
        return s

    def export_cards(self, codes: list) -> str:
        return "\n".join(c.get("code", "") for c in codes)
