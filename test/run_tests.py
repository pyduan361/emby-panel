# -*- coding: utf-8 -*-
"""Emby 管理面板 · 全流程自测（Mock Emby）"""

import http.cookiejar
import importlib.util
import json
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    HERE = Path(__file__).resolve().parent
except NameError:  # 在 DSH 内嵌 Python 里以 file 模式运行时没有 __file__
    HERE = Path("<面板所在目录>/test")
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

sys.modules.pop("mock_emby", None)  # DSH embedded Python keeps modules across tool calls.
import mock_emby  # noqa: E402

PANEL_PORT = 18097
EMBY_PORT = 18098
BASE = "http://127.0.0.1:%d" % PANEL_PORT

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


def load_panel_module():
    spec = importlib.util.spec_from_file_location("emby_panel_under_test", ROOT / "emby_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_client():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("X-Requested-With", "emby-panel")]

    def req(method, path, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        r = urllib.request.Request(BASE + path, data=data, method=method, headers=hdrs)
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


def wait_until(fn, timeout=15.0, interval=0.4):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def main():
    mock_emby.STATE = mock_emby.EmbyState()
    mod = load_panel_module()
    tmpdir = tempfile.mkdtemp(prefix="emby-panel-test-")
    print("数据目录：", tmpdir)

    emby_server = mock_emby.start(EMBY_PORT)

    panel = mod.Panel(data_dir=Path(tmpdir), host="127.0.0.1", port=PANEL_PORT)
    server = mod.PanelServer(("127.0.0.1", PANEL_PORT), panel)
    server.daemon_threads = True
    server_thread = __import__("threading").Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    req = make_client()
    print("\n== 1. 面板初始化与登录 ==")
    status, data = req("GET", "/api/session")
    check(status == 200 and data.get("needs_setup") is True, "首次启动需要初始化")

    status, data = req("POST", "/api/setup", {"password": "pass1234"})
    check(status == 200 and data.get("ok"), "设置面板密码")

    status, data = req("GET", "/api/session")
    check(status == 200 and data.get("authed") is True, "初始化后自动登录")

    status, data = req("GET", "/api/config")
    check(status == 200 and data.get("emby_configured") is False, "读取配置（未连接 Emby）")

    print("\n== 2. 连接 Emby ==")
    status, data = req("PUT", "/api/config", {
        "emby_url": "http://127.0.0.1:%d" % EMBY_PORT,
        "api_key": "mock-key",
    })
    check(status == 200 and data.get("emby_configured") is True, "保存 Emby 地址与 API Key")

    status, data = req("POST", "/api/config/test")
    check(status == 200 and data.get("server", {}).get("name") == "MockEmby", "测试连接成功")

    status, data = req("GET", "/api/overview")
    check(status == 200 and data.get("users") == 1, "概览返回用户数")
    check(status == 200 and data.get("counts", {}).get("movies") == 120, "概览返回媒体数量")

    print("\n== 3. 邀请码注册 ==")
    status, data = req("POST", "/api/invites", {
        "count": 2, "max_uses": 1, "expires_in_days": 7,
        "user_expire_days": 30, "note": "测试",
        "preset": {"allow_download": False, "allow_transcoding": True},
    })
    codes = data.get("codes") or []
    check(status == 200 and len(codes) == 2, "生成 2 个邀请码", str(data))
    code = codes[0]

    status, data = req("GET", "/api/register/check?code=" + code)
    check(status == 200 and data.get("valid") is True and data.get("remaining") == 1, "邀请码校验有效")

    status, data = req("POST", "/api/register", {"code": code, "name": "alice", "password": "alice1234"})
    check(status == 200 and data.get("ok"), "邀请码注册成功", str(data))

    status, data = req("GET", "/api/users")
    alice = next((u for u in data.get("items", []) if u["name"] == "alice"), None)
    check(alice is not None, "注册用户出现在用户列表")
    check(alice and alice["meta"]["invite"] == code, "用户记录了邀请码来源")
    check(alice and alice["policy"].get("EnableContentDownloading") is False, "注册套用预设策略（禁止下载）")
    check(alice and alice["meta"]["expire_at"] > 0, "注册套用账号有效期")

    status, data = req("GET", "/api/register/check?code=" + code)
    check(status == 200 and data.get("valid") is False, "邀请码用完后失效")

    status, data = req("POST", "/api/register", {"code": code, "name": "alice2", "password": "alice1234"})
    check(status == 400, "用尽邀请码再次注册被拒绝")

    print("\n== 4. 用户管理 ==")
    status, data = req("POST", "/api/users", {
        "name": "bob", "password": "bob12345",
        "toggles": {"allow_download": True, "allow_live_tv": False},
        "quota_minutes": 90,
    })
    check(status == 200 and data.get("user", {}).get("name") == "bob", "管理员新建用户")
    bob_id = data["user"]["id"]

    status, data = req("GET", "/api/users")
    bob = next((u for u in data.get("items", []) if u["name"] == "bob"), None)
    check(bob is not None and bob["meta"]["quota_minutes"] == 90, "新用户配额已保存")
    status, data = req("POST", "/api/policy-templates", {"name":"测试模板", "source_user_id": "u-admin"})
    template_id = (data.get("item") or {}).get("id")
    check(status == 200 and template_id and "IsAdministrator" not in (data.get("item", {}).get("policy") or {}), "权限模板复制时不包含管理员权")
    status, templates = req("GET", "/api/policy-templates")
    check(status == 200 and any(x.get("id") == template_id for x in templates.get("items", [])), "权限模板保存并可读取")
    status, preview = req("POST", "/api/users/batch/preview", {"user_ids":[bob_id],"action":"template","template_id":template_id})
    check(status == 200 and preview.get("token") and preview.get("items", [{}])[0].get("allowed"), "批量权限变更先生成预览")
    status, applied = req("POST", "/api/users/batch/apply", {"token":preview.get("token")})
    check(status == 200 and applied.get("succeeded") == 1, "确认后执行批量权限变更")
    status, replay = req("POST", "/api/users/batch/apply", {"token":preview.get("token")})
    check(status == 409, "批量预览令牌只能执行一次")
    status, audit = req("GET", "/api/audit")
    check(status == 200 and len(audit.get("items", [])) > 0, "操作审计列表可读取")

    status, reset = req("POST", "/api/users/" + bob_id + "/password", {"generate": True})
    generated = reset.get("password")
    check(status == 200 and generated and len(generated) >= 16 and reset.get("show_once"), "管理员生成随机密码并仅返回一次")
    state_text = (panel.state_store.path).read_text("utf-8")
    check(generated not in state_text, "生成密码未落入面板状态文件")
    anonymous = make_client()
    status, account = anonymous("POST", "/api/account/login", {"username":"bob", "password":generated})
    check(status == 200 and "expire_at" in account and account.get("user",{}).get("name") == "bob", "用户可用 Emby 账号登录独立账号中心")
    status, profile = anonymous("GET", "/api/account")
    check(status == 200 and profile.get("user",{}).get("name") == "bob", "账号中心独立会话可读")
    status, changed = anonymous("POST", "/api/account/password", {"old_password":generated,"new_password":"newbob123"})
    check(status == 200, "账号可自行修改密码")
    status, _ = anonymous("POST", "/api/account/logout", {})
    check(status == 200, "账号中心登出")

    status, data = req("PATCH", "/api/users/" + bob_id, {"whitelist": True, "max_concurrent": 2})
    status, users = req("GET", "/api/users")
    order = [u["name"] for u in users.get("items", [])]
    admin = next((u for u in users.get("items", []) if u["id"] == "u-admin"), None)
    bob = next((u for u in users.get("items", []) if u["id"] == bob_id), None)
    check(status == 200 and admin and admin["is_admin"] is True and admin["policy"].get("IsAdministrator") is True and admin["priority"] == 0,
          "列表字段缺省时仍通过 Emby 用户详情识别管理员")
    check(bob and bob["is_whitelisted"] is True and bob["priority"] == 1,
          "用户白名单状态可保存并取得第二优先级")
    check(order.index("admin") < order.index("bob") < order.index("alice"),
          "用户按管理员、白名单、有时长顺序排列", str(order))
    status, rcodes = req("POST", "/api/renewals", {"count":1,"days":14,"expires_in_days":3,"username":"bob"})
    rcode = (rcodes.get("codes") or [None])[0]
    check(status == 200 and rcode, "生成绑定用户的续期码")
    status, valid = req("GET", "/api/renewals/check?code=" + str(rcode))
    check(status == 200 and valid.get("valid") and valid.get("username") == "bob", "公开续期码校验返回绑定信息")
    status, wrong = req("POST", "/api/renewals/redeem", {"code":rcode,"username":"alice"})
    check(status == 403, "绑定续期码拒绝其他用户名")
    status, redeemed = req("POST", "/api/renewals/redeem", {"code":rcode,"username":"bob"})
    check(status == 200 and redeemed.get("expire_at"), "续期码成功延长用户有效期")
    status, repeat = req("POST", "/api/renewals/redeem", {"code":rcode,"username":"bob"})
    check(status == 400, "续期码只能兑换一次")

    status, data = req("PATCH", "/api/users/" + alice["id"], {
        "toggles": {"allow_download": True}, "quota_minutes": 30, "note": "改过"
    })
    check(status == 200, "修改用户策略")

    status, data = req("POST", "/api/users/" + bob_id + "/password", {"password": "newpass123"})
    check(status == 200, "修改用户密码")

    status, data = req("PATCH", "/api/users/" + bob_id, {"toggles": {"disabled": True}})
    status, users = req("GET", "/api/users")
    bob = next((u for u in users.get("items", []) if u["name"] == "bob"), None)
    check(status == 200 and bob["is_disabled"] is True, "禁用用户")

    print("\n== 5. 会话 / 黑白名单 / 到期禁用 ==")
    mock_emby.STATE.add_playing_session()
    status, data = req("GET", "/api/sessions")
    check(status == 200 and len(data.get("items", [])) == 1, "读取到 1 个播放会话")
    check(data["items"][0]["client"] == "Kodi", "会话客户端名称为 Kodi")

    status, data = req("PUT", "/api/enforce", {
        "enabled": True, "mode": "blacklist", "list": ["kodi"], "interval": 5
    })
    check(status == 200 and data.get("settings", {}).get("enabled") is True, "启用黑名单拦截")

    status, data = req("PATCH", "/api/users/" + alice["id"],
                       {"expire_at": int(time.time()) - 60})
    check(status == 200, "设置 alice 到期时间为过去")

    panel.start_monitor()
    stopped = wait_until(lambda: "s1" in mock_emby.STATE.stops, timeout=20)
    check(stopped, "黑名单命中后自动停止播放", str(mock_emby.STATE.stops))

    status, data = req("GET", "/api/enforce")
    check(status == 200 and len(data.get("violations", [])) >= 1, "产生拦截记录")

    disabled = wait_until(lambda: (mock_emby.STATE.user(alice["id"]) or {}).get("Policy", {}).get("IsDisabled") is True,
                          timeout=20)
    check(disabled, "到期用户被自动禁用")

    print("\n== 6. 统计 ==")
    status, data = req("GET", "/api/stats?days=7")
    check(status == 200 and "per_user" in data, "播放统计接口正常")
    status, data = req("GET", "/api/activity?days=7")
    check(status == 200 and len(data.get("items", [])) >= 1, "活动日志接口正常")

    print("\n== 7. 媒体库 / 设备 / 任务 / 日志 ==")
    status, data = req("GET", "/api/libraries")
    check(status == 200 and len(data.get("items", [])) == 2, "读取媒体库列表")

    status, data = req("POST", "/api/libraries/scan", {})
    check(status == 200 and mock_emby.STATE.library_refreshes == 1, "触发全库扫描")

    status, data = req("POST", "/api/libraries/scan", {"id": "lib-movies"})
    check(status == 200 and mock_emby.STATE.item_refreshes == 1, "触发单库刷新")

    status, data = req("GET", "/api/devices")
    check(status == 200 and len(data.get("items", [])) == 1, "读取设备列表")
    status, data = req("DELETE", "/api/devices/dev1")
    check(status == 200 and mock_emby.STATE.devices == [], "移除设备")

    status, data = req("GET", "/api/tasks")
    check(status == 200 and len(data.get("items", [])) == 2, "读取计划任务")
    status, data = req("POST", "/api/tasks/task-scan/run")
    check(status == 200 and "task-scan" in mock_emby.STATE.task_runs, "运行计划任务")

    status, data = req("POST", "/api/server/cache-clean")
    check(status == 200 and "task-cache" in mock_emby.STATE.task_runs, "清理缓存任务")

    status, data = req("GET", "/api/logs")
    check(status == 200 and len(data.get("items", [])) == 1, "读取日志列表")
    status, data = req("GET", "/api/logs/file?name=embyserver.txt")
    check(status == 200 and "mock log content" in (data.get("content") or ""), "读取日志内容")

    status, data = req("POST", "/api/server/restart")
    check(status == 200 and mock_emby.STATE.restarts == 1, "重启 Emby")

    print("\n== 8. Emby 代理 / 权限 / 静态资源 ==")
    status, data = req("GET", "/emby/System/Info/Public")
    check(status == 200 and isinstance(data, dict) and data.get("ServerName") == "MockEmby", "Emby API 代理正常")

    anonymous = make_client()
    status, data = anonymous("GET", "/api/users")
    check(status == 401, "未登录访问被拒绝")

    status, body = req("GET", "/")
    check(status == 200 and b"Emby" in body, "首页静态资源正常")
    status, body = req("GET", "/style.css")
    check(status == 200 and b"--accent" in body, "样式文件正常")
    status, body = req("GET", "/views.js")
    check(status == 200 and b"views.overview" in body, "前端脚本正常")

    status, data = req("DELETE", "/api/users/" + bob_id)
    check(status == 200, "删除用户")

    print("\n== 9. 面板密码与登出 ==")
    status, data = req("POST", "/api/password", {"old_password": "pass1234", "new_password": "newpass99"})
    check(status == 200, "修改面板密码")
    status, data = req("POST", "/api/logout")
    check(status == 200, "登出")
    status, data = req("GET", "/api/users")
    check(status == 401, "登出后访问被拒绝")
    status, data = req("POST", "/api/login", {"password": "newpass99"})
    check(status == 200, "用新密码登录")

    # 清理
    try:
        panel.stop_monitor()
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    try:
        emby_server.shutdown()
        emby_server.server_close()
    except Exception:
        pass

    print("\n================ 结果 ================")
    print("通过 %d / %d 项" % (checks - len(failures), checks))
    if failures:
        print("失败项：")
        for f in failures:
            print("  -", f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
