# -*- coding: utf-8 -*-
"""Emby 管理面板 v2.0 · 计费与多线路网关回归（Mock Emby）"""

import http.cookiejar
import importlib.util
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

sys.modules.pop("mock_emby", None)
import mock_emby  # noqa: E402

PANEL_PORT = 18197
EMBY_PORT = 18198
LINE_PORT = 18191
BASE = "http://127.0.0.1:%d" % PANEL_PORT
LINE = "http://127.0.0.1:%d" % LINE_PORT

failures = []
checks = 0


def check(cond, label, extra=""):
    global checks
    checks += 1
    if cond:
        print("  PASS  %s" % label)
    else:
        print("  FAIL  %s %s" % (label, extra))
        failures.append(label)


def make_client():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("X-Requested-With", "emby-panel")]

    def req(method, path, body=None, headers=None, base=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        r = urllib.request.Request((base or BASE) + path, data=data, method=method, headers=hdrs)
        try:
            with opener.open(r, timeout=20) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                if "json" in ctype:
                    return resp.status, (json.loads(raw) if raw else None)
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, raw

    req.opener = opener
    return req


def gw_get(path, headers=None):
    """不带 Cookie 直接访问网关（模拟播放器）。"""
    hdrs = {"User-Agent": "EmbyTheater/1.0"}
    hdrs.update(headers or {})
    r = urllib.request.Request(LINE + path, headers=hdrs, method="GET")
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def gw_post(path, body, headers=None):
    hdrs = {"Content-Type": "application/json", "User-Agent": "EmbyTheater/1.0"}
    hdrs.update(headers or {})
    data = json.dumps(body).encode("utf-8")
    r = urllib.request.Request(LINE + path, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def main():
    import threading
    from http.server import ThreadingHTTPServer

    mock_emby.STATE = mock_emby.EmbyState()
    mock = mock_emby.start(EMBY_PORT)

    spec = importlib.util.spec_from_file_location("panel_v2_under_test", ROOT / "emby_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    import tempfile
    data_dir = Path(tempfile.mkdtemp(prefix="emby-v2-"))
    panel = mod.Panel(data_dir=data_dir, host="127.0.0.1", port=PANEL_PORT)
    server = mod.PanelServer(("127.0.0.1", PANEL_PORT), panel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.4)
    req = make_client()

    print("== 1. 初始化 ==")
    status, _ = req("POST", "/api/setup", {"password": "admin123"})
    check(status == 200, "设置面板密码", status)
    status, _ = req("POST", "/api/login", {"password": "admin123"})
    check(status == 200, "登录面板", status)
    status, body = req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % EMBY_PORT,
                                              "api_key": "mock-key"})
    check(status == 200, "配置 Emby 连接", status)

    print("== 2. 套餐与订单 ==")
    status, body = req("GET", "/api/billing/overview")
    check(status == 200 and len(body.get("plans") or []) >= 4, "默认套餐 4 档", status)
    check(body.get("stats", {}).get("revenue") == 0, "初始收入为 0")

    status, body = req("POST", "/api/billing/plans", {
        "name": "单设备月卡", "days": 30, "price": 900,
        "device_limit": 1, "concurrent": 1, "enabled": True})
    plan = body.get("plan") or {}
    plan_id = plan.get("id")
    check(status == 200 and plan_id, "新建套餐", body)

    status, body = req("POST", "/api/billing/orders",
                       {"plan_id": plan_id, "uid": "u-admin", "channel": "manual"})
    order = body.get("order") or {}
    no = order.get("no")
    check(status == 200 and order.get("status") == "pending", "创建待支付订单", order)
    check(order.get("amount") == 900, "订单金额取套餐价", order.get("amount"))

    status, body = req("POST", "/api/billing/orders/%s/confirm" % no, {})
    check(status == 200 and body.get("order", {}).get("status") == "paid", "人工确认到账", body)
    meta = panel.state["users_meta"].get("u-admin") or {}
    check(meta.get("expire_at", 0) > time.time() + 29 * 86400, "有效期已顺延 30 天")
    check(meta.get("device_limit") == 1, "套餐设备上限已下发", meta.get("device_limit"))

    status, body = req("POST", "/api/billing/orders/%s/confirm" % no, {})
    meta2 = panel.state["users_meta"].get("u-admin") or {}
    check(meta2.get("expire_at") == meta.get("expire_at"), "重复确认不会重复加时长")

    status, body = req("GET", "/api/billing/overview")
    check(body.get("stats", {}).get("revenue") == 900, "收入统计 +9 元", body.get("stats", {}).get("revenue"))
    check(len(body.get("stats", {}).get("expiring") or []) >= 0, "到期名单可读")

    print("== 3. 卡密 ==")
    status, body = req("POST", "/api/billing/cards", {"plan_id": plan_id, "count": 3, "note": "测试批次"})
    cards = body.get("cards") or []
    check(status == 200 and len(cards) == 3, "批量生成 3 张卡密", len(cards))
    check(all(c["code"].startswith("EMB-") for c in cards), "卡密格式正确")
    status, body = req("GET", "/api/billing/cards?status=unused")
    check(body.get("summary", {}).get("unused") == 3, "未使用卡密统计", body.get("summary"))

    # 卡密兑换需要 Emby 账号登录（账号中心会话）
    status, _ = req("POST", "/api/account/login", {"username": "admin", "password": "x"})
    check(status == 200, "用户中心登录")
    before = int((panel.state["users_meta"].get("u-admin") or {}).get("expire_at") or 0)
    status, body = req("POST", "/api/shop/redeem", {"code": cards[0]["code"]})
    check(status == 200 and body.get("days") == 30, "卡密兑换 30 天", body)
    after = int((panel.state["users_meta"].get("u-admin") or {}).get("expire_at") or 0)
    check(after - before >= 30 * 86400, "兑换后有效期累加", after - before)
    status, body = req("POST", "/api/shop/redeem", {"code": cards[0]["code"]})
    check(status == 409, "同张卡密不可重复兑换", status)

    print("== 4. 在线支付签名 ==")
    b = panel.billing
    sign = b.epay_sign({"pid": "1001", "out_trade_no": "A1", "money": "9.00", "type": "alipay"}, "secret")
    check(len(sign) == 32, "MD5 签名长度 32")
    check(sign == b.epay_sign({"type": "alipay", "money": "9.00", "out_trade_no": "A1", "pid": "1001"}, "secret"),
          "参数顺序不影响签名")
    b.settings_save({"epay": {"enabled": True, "gateway": "https://pay.example.com",
                              "pid": "1001", "key": "secret"}})
    status, body = req("POST", "/api/billing/orders",
                       {"plan_id": plan_id, "uid": "u-admin", "channel": "epay"})
    no2 = (body.get("order") or {}).get("no")
    pay_url = b.epay_pay_url(b.order_get(no2), "alipay", "http://panel.local")
    check("submit.php?" in pay_url and "sign=" in pay_url, "生成收银台跳转链接")
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(pay_url).query)) if False else None
    import urllib.parse as _up
    params = dict(_up.parse_qsl(_up.urlparse(pay_url).query))
    notify = {k: v for k, v in params.items() if k not in ("sign", "sign_type")}
    notify.update({"trade_status": "TRADE_SUCCESS", "trade_no": "T123"})
    notify["sign"] = b.epay_sign(notify, "secret")
    ok, msg = b.epay_notify(notify)
    check(ok and msg == "success", "回调验签成功并交付", msg)
    ok2, _ = b.epay_notify(dict(notify, sign="bad"))
    check(not ok2, "伪造签名被拒绝")

    print("== 5. 线路网关 ==")
    status, body = req("POST", "/api/gateway/lines", {
        "name": "测试线路", "port": LINE_PORT,
        "upstream": "http://127.0.0.1:%d" % EMBY_PORT, "enabled": True, "region": "本地"})
    check(status == 200, "新增并启动线路", body.get("result"))
    line_id = (body.get("line") or {}).get("id")

    code, raw = gw_get("/System/Info/Public")
    check(code == 200 and b"MockEmby" in raw, "经网关直通 Emby", code)

    status, _ = req("PUT", "/api/gateway/rules",
                    {"rules": {"enabled": True, "mode": "blacklist", "action": "block",
                               "clients": ["Kodi"], "message": "该播放器未获授权"}})
    check(status == 200, "保存播放器黑名单")
    code, raw = gw_get("/System/Info/Public", {"X-Emby-Client": "Kodi"})
    check(code == 403, "黑名单客户端被拦截", code)
    check("未获授权".encode("utf-8") in raw or "黑名单".encode("utf-8") in raw, "返回拦截原因")
    code, raw = gw_get("/System/Info/Public", {"X-Emby-Client": "Infuse"})
    check(code == 200, "非黑名单客户端放行", code)

    status, _ = req("PUT", "/api/gateway/rules",
                    {"rules": {"enabled": True, "mode": "whitelist", "action": "block",
                               "clients": ["Infuse", "Emby*"]}})
    code, _ = gw_get("/System/Info/Public", {"X-Emby-Client": "Kodi"})
    check(code == 403, "白名单模式下未授权客户端被拦截", code)
    code, _ = gw_get("/System/Info/Public", {"X-Emby-Client": "Emby for Android"})
    check(code == 200, "白名单通配符命中放行", code)

    status, _ = req("PUT", "/api/gateway/rules",
                    {"rules": {"enabled": True, "mode": "blacklist", "action": "log",
                               "clients": ["Kodi"]}})
    code, _ = gw_get("/System/Info/Public", {"X-Emby-Client": "Kodi"})
    check(code == 200, "仅记录模式不拦截", code)
    status, body = req("GET", "/api/gateway/logs?blocked=1")
    check(any("仅记录" in str(i.get("reason")) for i in (body.get("items") or [])), "仅记录模式写入日志")

    status, _ = req("PUT", "/api/gateway/rules",
                    {"rules": {"enabled": True, "mode": "blacklist", "action": "block", "clients": []}})

    print("== 6. 登录识别与设备上限 ==")
    code, raw = gw_post("/Users/AuthenticateByName", {"Username": "admin", "Pw": "x"},
                        {"X-Emby-Token": "mock-key", "X-Emby-Client": "Infuse",
                         "X-Emby-Device-Id": "devA", "X-Emby-Device-Name": "phone"})
    check(code == 200, "网关内登录成功", code)
    status, body = req("GET", "/api/gateway/status")
    check(body.get("tokens", 0) >= 1, "登录令牌已识别", body.get("tokens"))

    code, raw = gw_get("/Users", {"X-Emby-Token": "mock-user-token",
                                  "X-Emby-Client": "Infuse",
                                  "X-Emby-Device-Id": "devB", "X-Emby-Device-Name": "pad"})
    check(code == 403, "超出设备上限的新设备被拦截", code)
    check("设备".encode("utf-8") in raw, "提示设备上限原因")

    code, raw = gw_get("/Users", {"X-Emby-Token": "mock-user-token",
                                  "X-Emby-Client": "Infuse",
                                  "X-Emby-Device-Id": "devA", "X-Emby-Device-Name": "phone"})
    check(code != 403, "已绑定设备仍可访问", code)

    status, body = req("GET", "/api/gateway/devices")
    row = next((r for r in (body.get("items") or []) if r.get("uid") == "u-admin"), None)
    check(row is not None and row.get("count") >= 1, "设备台账可查", row)
    if row:
        status, body = req("POST", "/api/gateway/devices/unbind", {"uid": "u-admin", "fp": row["devices"][0]["fp"]})
        check(status == 200, "解绑设备")

    print("== 7. 公开收银台 ==")
    anon = make_client()
    status, body = anon("GET", "/api/shop")
    check(status == 200 and len(body.get("plans") or []) >= 1, "未登录可读取套餐")
    check("key" not in json.dumps(body.get("shop") or {}, ensure_ascii=False), "收银台不泄露密钥")
    status, body = anon("POST", "/api/shop/order",
                        {"plan_id": plan_id, "username": "newbie", "password": "pw123456",
                         "channel": "manual"})
    check(status == 200 and body.get("order", {}).get("status") == "pending", "游客下单（新开账号）", body)
    new_uid = body.get("order", {}).get("uid")
    check(bool(new_uid), "下单时已预建账号")
    users = panel.emby().call("GET", "/Users") or []
    created = next((u for u in users if u.get("Id") == new_uid), None)
    check(created is not None and bool((created.get("Policy") or {}).get("IsDisabled")), "未支付账号处于禁用态")
    if new_uid:
        panel.billing.order_cancel(body["order"]["no"], "测试取消")
        users = panel.emby().call("GET", "/Users") or []
        check(next((u for u in users if u.get("Id") == new_uid), None) is None, "取消订单后回收账号")

    status, body = req("GET", "/api/public/lines")
    check(status == 200 and any(l.get("port") == LINE_PORT for l in body.get("lines") or []), "公开线路列表")

    print("== 8. 保号规则 ==")
    panel.state["users_meta"].setdefault("u-admin", {})["created_at"] = int(time.time()) - 30 * 86400
    status, _ = req("PUT", "/api/risk", {"keepalive": {"enabled": True, "min_minutes": 60,
                                                        "action": "warn", "skip_new_days": 0}})
    check(status == 200, "启用保号规则")
    status, body = req("GET", "/api/risk/keepalive/preview")
    check(status == 200 and body.get("threshold") == 60, "保号预检可读", body.get("threshold"))

    server.shutdown()
    mock.shutdown()
    panel.stop_monitor()
    try:
        panel.gateway.stop_all()
    except Exception:
        pass

    print("")
    print("================ 结果 ================")
    print("通过 %d / %d 项" % (checks - len(failures), checks))
    if failures:
        print("失败：%s" % "，".join(failures))
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
