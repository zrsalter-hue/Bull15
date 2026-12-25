"""Configuration for Wrangler BTC 15-min unified predictor & reversal detector (v2)."""
from __future__ import annotations
import os
from pathlib import Path
from zoneinfo import ZoneInfo

# Repository root, resolved from this file so the project runs from any clone location.
ROOT = Path(__file__).resolve().parent
# Runtime output directory (override with WRANGLER_DATA_DIR).
DATA_DIR = Path(os.environ.get("WRANGLER_DATA_DIR") or (ROOT / "data")).expanduser()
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

# Strictly read-only paths to optional sibling-bot logs (never written; graceful no-op if absent/stale).
# Each can be overridden with an environment variable. Without an override, the original local
# default is used only if it exists on this machine; otherwise the path points inside DATA_DIR,
# where it will not exist, so the optional feed is simply skipped.
def _optional_ro(env_name: str, local_default: str) -> Path:
    override = os.environ.get(env_name)
    if override:
        return Path(override).expanduser()
    p = Path(local_default)
    return p if p.exists() else DATA_DIR / "optional" / p.name

SCREENER_CHART_RO = _optional_ro("SCREENER_CHART_RO", "/workspace/btc15-screener-data/chart.json")
FLOW_SIGNALS_RO = _optional_ro("FLOW_SIGNALS_RO", "/workspace/btc15-screener-data/flow_signals.jsonl")
BOSS_DB_RO = _optional_ro("BOSS_DB_RO", "/workspace/boss/data/boss.sqlite")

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
    # JSON object whose keys are Telegram chat IDs. Override with WRANGLER_TG_CHATS_PATH.
    "chats_path": os.environ.get("WRANGLER_TG_CHATS_PATH")
    or ("/workspace/idle-bot/data/tg_chats.json" if Path("/workspace/idle-bot/data/tg_chats.json").exists()
        else str(DATA_DIR / "tg_chats.json")),
    "state_path": str(DATA_DIR / "tg_state.json"),
    "max_dir_alerts_per_window": 1,
    "max_rev_alerts_per_window": 1,
    "cooldown_s": 120.0,
}
