# -*- coding: utf-8 -*-
"""规模压力自测：1200 个账号 + 8 万条播放历史下的面板响应速度。

用法：python3 test/test_scale.py [账号数] [历史条数]
默认 1200 / 80000（按「先 600 人、一个月后继续加人」留一倍余量）。
"""

import http.cookiejar
import importlib.util
import json
import statistics
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    HERE = Path(__file__).resolve().parent
except NameError:
    HERE = Path("<面板所在目录>/test")
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

sys.modules.pop("mock_emby", None)
import mock_emby  # noqa: E402

PANEL_PORT = 18092
EMBY_PORT = 18091

failures = []
checks = 0


def check(cond, label, extra=""):
    global checks
    checks += 1
    if cond:
        print("  PASS  %s %s" % (label, extra))
    else:
        print("  FAIL  %s %s" % (label, extra))
        failures.append(label)


def load_panel_module():
    spec = importlib.util.spec_from_file_location("emby_panel_scale", ROOT / "emby_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_client(base, jar=None):
    if jar is None:
        jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def req(method, path, body=None, gzip_ok=False):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Requested-With": "emby-panel", "Content-Type": "application/json"}
        if gzip_ok:
            headers["Accept-Encoding"] = "gzip"
        r = urllib.request.Request(base + path, data=data, method=method, headers=headers)
        with opener.open(r, timeout=60) as resp:
            raw = resp.read()
            return resp.status, resp.headers, raw

    return req


def seed_users(state, count):
    for i in range(count):
        uid = "u-%05d" % i
        state.users.append({
            "Id": uid,
            "Name": "user%05d" % i,
            "Policy": {
                "IsAdministrator": False, "IsDisabled": i % 17 == 0, "EnableAllFolders": True,
                "EnableAllDevices": True, "EnableContentDownloading": i % 3 == 0,
                "EnableVideoPlaybackTranscoding": True,
            },
            "LastLoginDate": "2026-12-01T10:00:00.0000000Z",
        })


def seed_history(panel, users, rows):
    now = panel_now()
    history = []
    for i in range(rows):
        uid, name = users[i % len(users)]
        history.append({
            "user_id": uid, "user": name,
            "start": now - (i % 86400) * 3,
            "end": now, "duration": 1200 + (i % 3600),
            "item": "测试影片 %d" % (i % 120), "item_id": "item-%d" % (i % 120),
            "client": "Emby for Android", "device": "手机",
        })
    panel.state["history"] = history
    panel._rewrite_history_sync(history)
    panel.state["users_meta"] = {
        uid: {"quota_minutes": 120, "expire_at": now + 86400 * 20, "max_concurrent": 2,
              "invite": "INV%03d" % (i % 50), "note": "", "created_at": now - 86400 * 30}
        for i, (uid, _name) in enumerate(users)
    }
    panel.save_state()


def panel_now():
    return int(time.time())


def main(argv):
    user_count = int(argv[1]) if len(argv) > 1 else 1200
    history_rows = int(argv[2]) if len(argv) > 2 else 80000
    print("规模：%d 个账号 / %d 条播放历史" % (user_count, history_rows))

    mock_emby.STATE = mock_emby.EmbyState()
    seed_users(mock_emby.STATE, user_count)
    mod = load_panel_module()
    tmpdir = tempfile.mkdtemp(prefix="emby-panel-scale-")
    emby_server = mock_emby.start(EMBY_PORT)

    panel = mod.Panel(data_dir=Path(tmpdir), host="127.0.0.1", port=PANEL_PORT)
    panel.config_store.data.update({"emby_url": "http://127.0.0.1:%d" % EMBY_PORT, "api_key": "mock-key"})
    panel.config_store.save()

    users = [(u["Id"], u["Name"]) for u in mock_emby.STATE.users[1:]]
    t0 = time.monotonic()
    seed_history(panel, users, history_rows)
    print("  造数据耗时 %.1fs，state.json = %.2f MB，history.ndjson = %.1f MB" % (
        time.monotonic() - t0,
        panel.state_store.path.stat().st_size / 1048576.0,
        panel.history_path.stat().st_size / 1048576.0))

    server = mod.PanelServer(("127.0.0.1", PANEL_PORT), panel)
    threading.Thread(target=server.serve_forever, name="scale-http", daemon=True).start()
    base = "http://127.0.0.1:%d" % PANEL_PORT
    jar = http.cookiejar.CookieJar()
    req = make_client(base, jar)
    req("GET", "/api/session")
    req("POST", "/api/setup", {"password": "pass1234"})

    print("\n== 1. 用户列表（首屏最关键接口） ==")
    t0 = time.monotonic()
    status, headers, raw = req("GET", "/api/users")
    first = time.monotonic() - t0
    check(status == 200, "用户列表返回 200")
    check(first < 1.5, "首次加载 %.0f 个账号" % (user_count + 1), "(%.2fs, %.0f KB)" % (first, len(raw) / 1024))
    t0 = time.monotonic()
    status, headers, raw = req("GET", "/api/users")
    second = time.monotonic() - t0
    check(second < 0.5, "二次加载（命中快照缓存）", "(%.3fs)" % second)

    print("\n== 2. gzip 与缓存协商 ==")
    status, headers, gz_raw = req("GET", "/api/users", gzip_ok=True)
    encoding = (headers.get("Content-Encoding") or "").lower()
    check(encoding == "gzip", "JSON 响应自动 gzip", encoding or "无")
    check(len(gz_raw) < len(raw) * 0.5, "压缩后体积下降一半以上",
          "%.0f KB → %.0f KB" % (len(raw) / 1024, len(gz_raw) / 1024))

    t0 = time.monotonic()
    status, _, body = req("GET", "/style.css")
    css_cost = time.monotonic() - t0
    etag = (body, status)
    status_css, hdrs, css_raw = req("GET", "/style.css")
    check(status_css == 200 and hdrs.get("ETag"), "静态资源带 ETag", str(hdrs.get("ETag")))
    etag_value = hdrs.get("ETag")
    r = urllib.request.Request(base + "/style.css", headers={"If-None-Match": etag_value})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            not_modified = resp.status == 304 and not resp.read()
    except urllib.error.HTTPError as exc:
        not_modified = exc.code == 304
    check(not_modified, "带 ETag 复访返回 304（零传输）")

    print("\n== 3. 统计与概览 ==")
    panel._totals_cache = (0, {})
    t0 = time.monotonic()
    panel.today_totals()
    totals_first = time.monotonic() - t0
    t0 = time.monotonic()
    panel.today_totals()
    totals_cached = time.monotonic() - t0
    check(totals_first < 1.2, "今日统计一次遍历 %d 条历史" % history_rows, "(%.2fs)" % totals_first)
    check(totals_cached < 0.05, "今日统计命中缓存", "(%.4fs)" % totals_cached)

    t0 = time.monotonic()
    status, _, raw_ov = req("GET", "/api/overview")
    check(status == 200 and time.monotonic() - t0 < 3, "概览加载",
          "(%.2fs)" % (time.monotonic() - t0))

    print("\n== 4. 并发访问（30 人同时刷新） ==")
    costs = []
    errors = []
    lock = threading.Lock()

    def worker():
        try:
            local = make_client(base, jar)
            local("GET", "/api/users")
            for _ in range(3):
                t = time.monotonic()
                local("GET", "/api/users")
                with lock:
                    costs.append(time.monotonic() - t)
        except Exception as exc:
            with lock:
                errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(30)]
    t0 = time.monotonic()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    wall = time.monotonic() - t0
    if errors:
        print("  并发错误：", errors[:3])
    costs.sort()
    p95 = costs[int(len(costs) * 0.95) - 1] if costs else 0
    check(p95 < 3, "并发 P95 响应", "(P95 %.2fs / 总 %.1fs / %d 次)" % (p95, wall, len(costs)))

    print("\n== 5. 落盘不再阻塞接口 ==")
    stop = threading.Event()
    hits = []
    lock2 = threading.Lock()

    def hammer():
        local = make_client(base, jar)
        while not stop.is_set():
            t = time.monotonic()
            local("GET", "/api/session")
            with lock2:
                hits.append(time.monotonic() - t)
            time.sleep(0.005)

    worker_thread = threading.Thread(target=hammer, daemon=True)
    worker_thread.start()
    time.sleep(0.2)
    t0 = time.monotonic()
    panel.state_store.save()
    save_cost = time.monotonic() - t0
    time.sleep(0.3)
    stop.set()
    worker_thread.join(timeout=5)
    worst = max(hits) if hits else 0
    check(save_cost < 0.1, "state.json 不含历史后，整份落盘 < 100ms", "(%.3fs)" % save_cost)
    check(worst < 1.0, "落盘期间接口最慢响应", "(接口最慢 %.3fs / %d 次)" % (worst, len(hits)))

    t0 = time.monotonic()
    panel.state_store.save_soon(0.2)
    soon_cost = time.monotonic() - t0
    check(soon_cost < 0.05, "合并写盘调用立即返回", "(%.4fs)" % soon_cost)

    t0 = time.monotonic()
    panel.append_history([{"user_id": "u-00001", "user": "user00001", "start": panel_now(),
                           "end": panel_now(), "duration": 600, "item": "追加测试"}])
    append_cost = time.monotonic() - t0
    check(append_cost < 0.05, "新增一条播放记录只追加写入", "(%.4fs)" % append_cost)
    tail = panel.history_path.read_text("utf-8").splitlines()[-1]
    check("追加测试" in tail, "追加内容已落到 history.ndjson")
    check("history" not in json.dumps(panel.state_store.data)[:200], "state.json 不再包含播放历史")

    try:
        panel.stop_monitor()
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    try:
        panel.state_store.flush()
        panel.billing_store.flush()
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
        for f in failures:
            print("  -", f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
