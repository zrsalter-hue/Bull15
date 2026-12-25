#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
DATA_DIR="${WRANGLER_DATA_DIR:-$SCRIPT_DIR/data}"
mkdir -p "$DATA_DIR" logs
if [[ -f "$DATA_DIR/engine.pid" ]] && kill -0 "$(cat "$DATA_DIR/engine.pid")" 2>/dev/null; then
  echo "wrangler-btc already running (pid $(cat "$DATA_DIR/engine.pid"))"
  exit 0
fi
# Telegram is OFF by default. Pass --telegram or set WRANGLER_TG_ENABLED=1 to enable.
nohup python3 -u "$SCRIPT_DIR/engine.py" "$@" >> "$SCRIPT_DIR/logs/engine.log" 2>&1 &
sleep 1
echo "started wrangler-btc pid=$(cat "$DATA_DIR/engine.pid" 2>/dev/null || echo $!)"
