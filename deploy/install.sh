#!/bin/sh
# Emby 管理面板 · 一键部署脚本（Linux / NAS / 软路由 / 小主机）
#
# 用法：
#   把整个 emby-panel 目录拷到小主机，然后：
#   sudo sh deploy/install.sh
#
# 可选环境变量：
#   APP_DIR=/opt/emby-panel   安装目录
#   PORT=8097                 监听端口
set -e

APP_DIR="${APP_DIR:-/opt/emby-panel}"
PORT="${PORT:-8097}"
SERVICE_NAME="emby-panel"
SRC_DIR="$(CDPATH= cd "$(dirname "$0")/.." && pwd -P)"

fail() { echo "错误：$*" >&2; exit 1; }

if [ "$(id -u)" != "0" ]; then
  echo "请用 root 运行：sudo sh deploy/install.sh" >&2
  exit 1
fi

PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  echo "未找到 python3。请先安装：" >&2
  echo "   Debian/Ubuntu : apt install -y python3" >&2
  echo "   OpenWrt       : opkg update && opkg install python3" >&2
  exit 1
fi
PY_VER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
echo "使用 Python $PY_VER（$PY）"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else "需要 Python 3.8 或更高版本")'
case "$PORT" in ''|*[!0-9]*) fail "PORT 必须是 1–65535 的整数" ;; esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || fail "PORT 必须是 1–65535 的整数"

if ! command -v systemctl >/dev/null 2>&1; then
  echo "未找到 systemd，本脚本只支持 systemd 系统。可手动运行："
  echo "  cd $APP_DIR && $PY emby_panel.py --host 0.0.0.0 --port $PORT"
  exit 1
fi

mkdir -p "$APP_DIR"
APP_DIR="$(CDPATH= cd "$APP_DIR" && pwd -P)"
[ "$APP_DIR" != / ] || fail "安装目录不能是根目录"
case "$SRC_DIR/" in "$APP_DIR/"*) fail "源目录不能等于或位于安装目录中，请从独立目录安装" ;; esac
case "$APP_DIR/" in "$SRC_DIR/"*) fail "安装目录不能位于源目录中" ;; esac
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md public/index.html public/app.js public/views.js public/views_v2.js public/admin_features.js public/style.css; do
  [ -f "$SRC_DIR/$item" ] && [ -r "$SRC_DIR/$item" ] || fail "新版文件缺失或不可读：$item"
done
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md; do
  [ ! -d "$APP_DIR/$item" ] || fail "目标程序路径是目录：$APP_DIR/$item"
done
"$PY" -c 'import ast,pathlib,sys; root=pathlib.Path(sys.argv[1]); [ast.parse((root/name).read_text(encoding="utf-8"), filename=name) for name in ("emby_panel.py", "admin_features.py", "billing.py", "gateway.py", "panel_v2.py", "run_panel.py")]' "$SRC_DIR"

STAGE_DIR="$(mktemp -d "$APP_DIR/.emby-deploy.XXXXXX")"
cleanup() {
  status=$?
  if [ -e "$STAGE_DIR/public.previous" ] || [ -L "$STAGE_DIR/public.previous" ]; then
    if [ ! -e "$APP_DIR/public" ] && [ ! -L "$APP_DIR/public" ]; then
      if ! mv "$STAGE_DIR/public.previous" "$APP_DIR/public"; then
        echo "恢复旧页面失败；请保留并检查 $STAGE_DIR" >&2
        return "$status"
      fi
    fi
  fi
  rm -rf "${STAGE_DIR:?}" || echo "请手动清理临时目录：$STAGE_DIR" >&2
  return "$status"
}
trap cleanup 0
trap 'exit 1' HUP INT TERM
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md public; do
  cp -R "$SRC_DIR/$item" "$STAGE_DIR/" || fail "暂存新版失败：$item；现有程序未替换"
done

echo "安装到 $APP_DIR（保留 data/）"
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md; do
  mv -f "$STAGE_DIR/$item" "$APP_DIR/$item" || fail "替换程序失败：$item"
done
if [ -e "$APP_DIR/public" ] || [ -L "$APP_DIR/public" ]; then
  mv "$APP_DIR/public" "$STAGE_DIR/public.previous" || fail "暂存旧页面失败"
fi
mv "$STAGE_DIR/public" "$APP_DIR/public" || fail "替换页面失败，将恢复旧页面"

cat > "/etc/systemd/system/$SERVICE_NAME.service" <<EOF
[Unit]
Description=Emby Management Panel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory="$APP_DIR"
ExecStart="$PY" "$APP_DIR/emby_panel.py" --host 0.0.0.0 --port $PORT
Restart=always
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload || fail "重新加载 systemd 配置失败"
systemctl enable "$SERVICE_NAME" || fail "设置开机启动失败"
systemctl restart "$SERVICE_NAME" || fail "启动失败，请查看 journalctl -u $SERVICE_NAME -n 50"
sleep 1
systemctl is-active --quiet "$SERVICE_NAME" || fail "服务未保持运行，请查看 journalctl -u $SERVICE_NAME -n 50"

IP="$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}' || true)"
if [ -z "$IP" ]; then
  IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
fi

echo
echo "✅ 已安装并启动 emby-panel"
echo "   本机访问：  http://127.0.0.1:$PORT"
[ -n "$IP" ] && echo "   局域网访问：http://$IP:$PORT"
echo
echo "接下来："
echo "  1) 打开面板 → 设置面板登录密码（公网暴露前必须设置）"
echo "  2) 设置页填写 Emby 地址（同机就是 http://127.0.0.1:8096）+ API Key → 测试连接 → 保存"
echo "  3) 路由器把外网端口映射到本机 $PORT（建议映射成 28097 这类高位端口）"
echo
echo "常用命令："
echo "  systemctl status $SERVICE_NAME"
echo "  journalctl -u $SERVICE_NAME -f"
echo "  systemctl restart $SERVICE_NAME"
