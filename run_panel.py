#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在 DSH 内嵌 Python 里常驻启动 Emby 面板（也可用普通 python3 运行）。

用法：
    python3 run_panel.py            # 启动 / 热重启面板
    python3 run_panel.py --stop     # 停止面板
    python3 run_panel.py --port 8097 --host 127.0.0.1

在 DSH 的 python 工具里：
    exec(open("<面板所在目录>/run_panel.py").read())
"""

import sys
from pathlib import Path

try:
    BASE = Path(__file__).resolve().parent
except NameError:  # DSH 内嵌 python 的 exec 环境
    BASE = Path("<面板所在目录>")

sys.path.insert(0, str(BASE))


def main(argv):
    host = "0.0.0.0"
    port = 8097
    stop_only = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--stop":
            stop_only = True
        elif arg == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
            i += 1
        elif arg == "--host" and i + 1 < len(argv):
            host = argv[i + 1]
            i += 1
        i += 1

    # 删除旧模块，保证改动后热重启生效
    for name in list(sys.modules):
        if name in ("emby_panel", "admin_features"):
            del sys.modules[name]
    import emby_panel

    if stop_only:
        emby_panel.stop()
        print("[EmbyPanel] 已停止")
        return 0

    runtime = emby_panel.start(host, port)
    print("[EmbyPanel] 面板地址：%s" % "  ".join(runtime.get("urls") or [runtime["url"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
