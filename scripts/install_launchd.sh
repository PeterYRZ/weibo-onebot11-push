#!/usr/bin/env bash
# 安装/卸载 macOS launchd 定时任务(开发机调度,见 development/02-architecture.md §7.1)
#
# 用法:
#   scripts/install_launchd.sh                    # 安装,间隔 600s
#   scripts/install_launchd.sh --interval 300     # 安装,间隔 300s
#   scripts/install_launchd.sh --uninstall        # 卸载
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
PLIST_TEMPLATE="$PROJECT_DIR/launchd/com.weibo.qq-webhook.plist"
PLIST_GENERATED="$PROJECT_DIR/launchd/com.weibo.qq-webhook.generated.plist"
TARGET="$HOME/Library/LaunchAgents/com.weibo.qq-webhook.plist"
LABEL="com.weibo.qq-webhook"
INTERVAL=600

while [[ $# -gt 0 ]]; do
  case "$1" in
    --uninstall)
      launchctl unload "$TARGET" 2>/dev/null || true
      rm -f "$TARGET"
      echo "已卸载 $LABEL"
      exit 0
      ;;
    --interval)
      INTERVAL="$2"
      shift 2
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 1
      ;;
  esac
done

if [[ ! -x "$PYTHON" ]]; then
  echo "未找到 $PYTHON,请先执行 uv sync" >&2
  exit 1
fi

mkdir -p "$PROJECT_DIR/logs" "$HOME/Library/LaunchAgents"
sed -e "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
    -e "s|__PYTHON__|$PYTHON|g" \
    -e "s|__INTERVAL__|$INTERVAL|g" \
    "$PLIST_TEMPLATE" > "$PLIST_GENERATED"
cp "$PLIST_GENERATED" "$TARGET"
launchctl unload "$TARGET" 2>/dev/null || true  # 覆盖旧任务前先卸载
launchctl load "$TARGET"
echo "已安装 $LABEL(间隔 ${INTERVAL}s)。"
echo "立即手动触发: launchctl kickstart -k gui/\$(id -u)/$LABEL"
