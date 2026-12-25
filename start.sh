#!/usr/bin/env bash
set -euo pipefail
cd /workspace/wrangler-btc
mkdir -p data logs
if [[ -f data/engine.pid ]] && kill -0 "$(cat data/engine.pid)" 2>/dev/null; then
  echo "wrangler-btc already running (pid $(cat data/engine.pid))"
  exit 0
fi
# Telegram is OFF by default. Pass --telegram or set WRANGLER_TG_ENABLED=1 to enable.
nohup python3 -u /workspace/wrangler-btc/engine.py "$@" >> /workspace/wrangler-btc/logs/engine.log 2>&1 &
sleep 1
echo "started wrangler-btc pid=$(cat data/engine.pid 2>/dev/null || echo $!)"
