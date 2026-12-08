# -*- coding: utf-8 -*-
"""面板性能/快速失败自测：Emby 连接被拒、连接卡死、正常三种情况。"""

import http.cookiejar
import importlib.util
import json
import socket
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

sys.modules.pop("mock_emby", None)  # DSH embedded Python keeps modules across tool calls.
import mock_emby  # noqa: E402

PANEL_PORT = 18096
REFUSED_PORT = 18095      # 没有服务监听
BLACKHOLE_PORT = 18094    # 接受连接但永不响应
EMBY_PORT = 18093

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
    spec = importlib.util.spec_from_file_location("emby_panel_perf", ROOT / "emby_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Blackhole:
    """接受连接但从不回数据，模拟“连上了但 Emby 卡死”。"""

    def __init__(self, port):
        self.port = port
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(16)
        self.conns = []
        self.stop = False
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
                self.conns.append(conn)
            except Exception:
                return

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except Exception:
            pass
        for c in self.conns:
            try:
                c.close()
            except Exception:
                pass


def make_client(base):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(base + path, data=data, method=method,
                                   headers={"X-Requested-With": "emby-panel", "Content-Type": "application/json"})
        try:
            with opener.open(r, timeout=60) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, raw

    return req


def main():
    mock_emby.STATE = mock_emby.EmbyState()
    mod = load_panel_module()
    tmpdir = tempfile.mkdtemp(prefix="emby-panel-perf-")
    blackhole = Blackhole(BLACKHOLE_PORT)
    emby_server = mock_emby.start(EMBY_PORT)

    panel = mod.Panel(data_dir=Path(tmpdir), host="127.0.0.1", port=PANEL_PORT)
    server = mod.PanelServer(("127.0.0.1", PANEL_PORT), panel)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % PANEL_PORT
    req = make_client(base)
    req("GET", "/api/session")
    req("POST", "/api/setup", {"password": "pass1234"})

    print("\n== 1. Emby 全部失败时要快速失败 ==")
    # 1a. 连接被拒（端口没人监听）
    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % REFUSED_PORT, "api_key": "mock-key"})
    t0 = time.monotonic()
    status, data = req("GET", "/api/overview")
    cost = time.monotonic() - t0
    check(cost < 5, "连接被拒时概览在 5 秒内返回", "(%.1fs)" % cost)
    check(status == 502, "连接被拒返回 502 而不是 200")
    check("拒绝连接" in (data or {}).get("error", "") or "无法连接" in (data or {}).get("error", ""),
          "错误信息可读", str((data or {}).get("error"))[:60])

    # 1b. 连接卡死（接受但不响应）
    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % BLACKHOLE_PORT, "api_key": "mock-key"})
    t0 = time.monotonic()
    status, data = req("GET", "/api/overview")
    cost = time.monotonic() - t0
    check(cost < 15, "Emby 卡死时概览 15 秒内返回（并行+8秒超时）", "(%.1fs)" % cost)
    check(status == 502 and "超时" in (data or {}).get("error", ""), "超时错误信息明确",
          str((data or {}).get("error"))[:60])

    t0 = time.monotonic()
    status, data = req("GET", "/api/users")
    cost = time.monotonic() - t0
    check(cost < 15, "Emby 卡死时用户列表也能快速返回", "(%.1fs)" % cost)

    print("\n== 2. 连接正常时的速度 ==")
    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % EMBY_PORT, "api_key": "mock-key"})
    for path in ["/api/overview", "/api/users", "/api/sessions", "/api/devices", "/api/tasks", "/api/logs"]:
        t0 = time.monotonic()
        status, data = req("GET", path)
        cost = time.monotonic() - t0
        check(status == 200 and cost < 3, "%s 在 3 秒内返回" % path, "(%.2fs)" % cost)

    # 概览第二次命中缓存应更快
    t0 = time.monotonic()
    req("GET", "/api/overview")
    check(time.monotonic() - t0 < 2, "概览二次请求（命中缓存）更快", "(%.2fs)" % (time.monotonic() - t0))

    print("\n== 3. 诊断接口 ==")
    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % REFUSED_PORT})
    status, data = req("GET", "/api/diagnose")
    check(status == 200 and data.get("ok") is False, "诊断能报告连接失败")
    check(any(not s.get("ok") for s in data.get("steps", [])), "诊断步骤包含失败项")

    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % EMBY_PORT})
    status, data = req("GET", "/api/diagnose")
    check(status == 200 and data.get("ok") is True, "诊断对正常 Emby 全部通过")

    print("\n== 4. 并发不互相阻塞 ==")
    req("PUT", "/api/config", {"emby_url": "http://127.0.0.1:%d" % BLACKHOLE_PORT})
    results = {}

    def call(path):
        t = time.monotonic()
        req("GET", path)
        results[path] = time.monotonic() - t

    th1 = threading.Thread(target=call, args=("/api/overview",))
    th2 = threading.Thread(target=call, args=("/api/tasks",))
    th1.start(); th2.start()
    th1.join(); th2.join()
    check(max(results.values()) < 15, "慢请求并行时其它请求不被拖死",
          "overview=%.1fs tasks=%.1fs" % (results.get("/api/overview", 0), results.get("/api/tasks", 0)))

    try:
        panel.stop_monitor()
        server.shutdown(); server.server_close()
    except Exception:
        pass
    blackhole.close()
    try:
        emby_server.shutdown(); emby_server.server_close()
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
    sys.exit(main())
