#!/bin/sh
set -eu

CONFIG_PATH="${CONFIG_PATH:-/app/config.toml}"
INTERVAL="${POLL_INTERVAL:-600}"

# 传入参数时单次执行(如: docker compose run --rm weibo-qq-webhook --dry-run)
if [ "$#" -gt 0 ]; then
    exec python -m weibo_qq_webhook --config "$CONFIG_PATH" "$@"
fi

stop=0
sleep_pid=""
handle_stop() {
    stop=1
    if [ -n "$sleep_pid" ]; then
        kill "$sleep_pid" 2>/dev/null || true
    fi
}
trap handle_stop INT TERM

while [ "$stop" -eq 0 ]; do
    python -m weibo_qq_webhook --config "$CONFIG_PATH" \
        || echo "[entrypoint] 本轮运行异常退出(status=$?),将在 ${INTERVAL}s 后重试" >&2
    [ "$stop" -eq 0 ] || break
    sleep "$INTERVAL" &
    sleep_pid=$!
    wait "$sleep_pid" || true
    sleep_pid=""
done
