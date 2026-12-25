#!/usr/bin/env bash
set -euo pipefail
PID_FILE="/workspace/wrangler-btc/data/engine.pid"
if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    echo "sent SIGTERM to wrangler-btc pid=$PID"
  else
    rm -f "$PID_FILE"
    echo "stale pid file removed"
  fi
else
  echo "wrangler-btc not running"
fi
