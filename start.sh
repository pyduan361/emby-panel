#!/bin/sh
# 在普通 Linux / NAS / 群晖 / 树莓派上启动 Emby 面板
# 用法： sh start.sh   或   PORT=9000 sh start.sh
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
exec "$PY" emby_panel.py --host "${HOST:-0.0.0.0}" --port "${PORT:-8097}"
