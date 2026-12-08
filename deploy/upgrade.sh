#!/bin/sh
# Emby 管理面板 · 一键升级脚本
#
# 用法（在新版 emby-panel 目录里执行）：
#   sudo sh deploy/upgrade.sh
#
# 做什么：
#   1. 备份现有程序（不含 data/）
#   2. 覆盖程序文件，保留 data/（配置、邀请码、统计都不丢）
#   3. 重启服务
set -e

APP_DIR="${APP_DIR:-/opt/emby-panel}"
SERVICE_NAME="emby-panel"
SRC_DIR="$(CDPATH= cd "$(dirname "$0")/.." && pwd -P)"
STAMP="$(date +%Y%m%d-%H%M%S)"

fail() { echo "错误：$*" >&2; exit 1; }

if [ "$(id -u)" != "0" ]; then
  echo "请用 root 运行：sudo sh deploy/upgrade.sh" >&2
  exit 1
fi

if [ ! -d "$APP_DIR" ]; then
  echo "$APP_DIR 不存在，看起来还没安装。请先运行：sudo sh deploy/install.sh" >&2
  exit 1
fi

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "未找到 python3" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else "需要 Python 3.8 或更高版本")'

APP_DIR="$(CDPATH= cd "$APP_DIR" && pwd -P)"
[ "$APP_DIR" != / ] || fail "安装目录不能是根目录"
case "$SRC_DIR/" in "$APP_DIR/"*) fail "源目录不能等于或位于安装目录中，请解压到独立目录后升级" ;; esac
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

BACKUP_DIR="$(mktemp -d "$APP_DIR.bak-$STAMP.XXXXXX")"
echo "==> 备份当前程序到 $BACKUP_DIR（不含 data/）"
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md public; do
  if [ -e "$APP_DIR/$item" ] || [ -L "$APP_DIR/$item" ]; then
    cp -R "$APP_DIR/$item" "$BACKUP_DIR/" || fail "备份失败：$item；现有程序未替换"
  fi
done

echo "==> 覆盖程序文件（保留 data/）"
for item in emby_panel.py admin_features.py billing.py gateway.py panel_v2.py run_panel.py start.sh README.md; do
  mv -f "$STAGE_DIR/$item" "$APP_DIR/$item" || fail "替换失败：$item；备份位于 $BACKUP_DIR"
done
if [ -e "$APP_DIR/public" ] || [ -L "$APP_DIR/public" ]; then
  mv "$APP_DIR/public" "$STAGE_DIR/public.previous" || fail "暂存旧页面失败；备份位于 $BACKUP_DIR"
fi
mv "$STAGE_DIR/public" "$APP_DIR/public" || fail "替换页面失败，将恢复旧页面；程序备份位于 $BACKUP_DIR"

VER="$("$PY" -c 'import re,sys;print(re.search(r"VERSION = \"([^\"]+)\"", open(sys.argv[1]).read()).group(1))' "$APP_DIR/emby_panel.py")"
echo "==> 已更新到 v$VER"

if command -v systemctl >/dev/null 2>&1 && systemctl cat "$SERVICE_NAME.service" >/dev/null 2>&1; then
  echo "==> 重启服务"
  systemctl restart "$SERVICE_NAME" || fail "重启失败，请查看 journalctl -u $SERVICE_NAME -n 50；备份位于 $BACKUP_DIR"
  sleep 1
  systemctl is-active --quiet "$SERVICE_NAME" && echo "   服务运行中 ✅" || {
    echo "   服务启动失败，查看日志：journalctl -u $SERVICE_NAME -n 50" >&2
    exit 1
  }
else
  echo "==> 程序已更新，但未检测到 systemd 服务；请手动重启并验证，尚未确认运行状态"
fi

echo
echo "程序文件更新完成。数据目录 $APP_DIR/data 未改动。"
echo "打开面板 → 设置 → 连接诊断，可确认 Emby 连接是否正常。"
echo "程序备份：$BACKUP_DIR"
echo "回滚：systemctl stop $SERVICE_NAME && cp -R \"$BACKUP_DIR/.\" \"$APP_DIR/\" && systemctl start $SERVICE_NAME"
