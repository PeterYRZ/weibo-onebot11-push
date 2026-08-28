#!/usr/bin/env bash
# macOS 手动运行一次(可附加 --dry-run / --verbose 等参数)
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
exec uv run python -m weibo_qq_webhook --config "$PROJECT_DIR/config.toml" "$@"
