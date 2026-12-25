"""Configuration for Wrangler BTC 15-min unified predictor & reversal detector (v2)."""
from __future__ import annotations
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path("/workspace/wrangler-btc")
DATA_DIR = ROOT / "data"
LOGS_DIR = ROOT / "logs"
DB_PATH = DATA_DIR / "wrangler_btc.sqlite"
PRED_JSONL = DATA_DIR / "predictions.jsonl"
LATEST_JSON = DATA_DIR / "latest.json"
PID_FILE = DATA_DIR / "engine.pid"

PHX = ZoneInfo("America/Phoenix")

# External public APIs (read-only)
KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_SERIES = "KXBTC15M"
COINBASE_TICKER_URL = "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
BINANCE_TICKER_URL = "https://data-api.binance.vision/api/v3/ticker/bookTicker?symbol=BTCUSDT"

# Strictly read-only paths to sibling bots' logs (never written; graceful fallback if absent/stale)
SCREENER_CHART_RO = Path("/workspace/btc15-screener-data/chart.json")
FLOW_SIGNALS_RO = Path("/workspace/btc15-screener-data/flow_signals.jsonl")
BOSS_DB_RO = Path("/workspace/boss/data/boss.sqlite")

# Model defaults (walk-forward validated on Dec 13-20 train, Dec 21-23 OOS, and 50-day BRTI lake)
MODEL_CFG = {
    "vol_fast_s": 60,
    "vol_slow_s": 300,
    "vol_fast_weight": 0.45,
    "vol_floor_bps_sqrt_s": 0.70,
    "vol_cap_bps_sqrt_s": 8.0,
    "z_scale": 1.05,
    "mkt_weight_tight": 0.90,
    "mkt_weight_wide": 0.50,
    "mkt_weight_very_wide": 0.15,
    "mkt_weight_final_60s": 0.80,
    "prob_clip": 0.005,
}

# Reversal detector v2 defaults (matched-baseline validated OOS Dec 21-23 + 50-day 1s BRTI lake)
REVERSAL_CFG = {
    "min_secs_left": 60.0,
    "max_secs_left": 840.0,
    "cw_min_level": 2,               # BOSS cross-warning level >= 2
    "flow_lookback_s": 45.0,         # confirmed BTC15 flow reversal/squeeze within 45s
    "est_prob_min": 0.70,            # established leader threshold for native spot_across trigger
    "est_hold_s": 10.0,              # hold duration for established leader
    "min_avg_dist_usd": 5.0,         # 60s BRTI average must still be >= $5 on leader's side
    "max_alerts_per_window": 1,      # strictly <= 1 alert per 15-min window
    "cooldown_s": 120.0,
}

# Telegram notifications — DISABLED BY DEFAULT. Set WRANGLER_TG_ENABLED=1 to enable.
TG_CFG = {
    "enabled": os.environ.get("WRANGLER_TG_ENABLED", "0") == "1",
    "chats_path": "/workspace/idle-bot/data/tg_chats.json",
    "state_path": str(DATA_DIR / "tg_state.json"),
    "max_dir_alerts_per_window": 1,
    "max_rev_alerts_per_window": 1,
    "cooldown_s": 120.0,
}
