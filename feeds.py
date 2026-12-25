"""Read-only live data feeds for Wrangler BTC 15-min predictor (v2).

Ingests:
- Kalshi public REST API: active KXBTC15M market (ticker, strike, close_ts, yes/no bid/ask),
  settled KXBTC15M results, and live_data BRTI + 1m candlesticks.
- Coinbase / Binance public REST ticker for 1s raw spot BTC-USD.
- Strictly read-only readers for BOSS cross-warning (cw_level) and BTC15 confirmed flow signals
  (graceful no-op if absent or stale).
"""
from __future__ import annotations
import datetime
import json
import sqlite3
import time
import urllib.request

from config import (
    BINANCE_TICKER_URL,
    BOSS_DB_RO,
    COINBASE_TICKER_URL,
    FLOW_SIGNALS_RO,
    KALSHI_API,
    KALSHI_SERIES,
    SCREENER_CHART_RO,
)

UA = "wrangler-btc/2.0 (read-only; public data)"
REV_PATTERNS = ("bull_rev", "bear_rev", "short_squeeze", "long_liq")


def _get_json(url: str, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _parse_iso(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _fnum(x) -> float | None:
    if x is None:
        return None
    try:
        return float(x)
    except Exception:
        return None


def _price_01(m: dict, dollars_key: str, cents_key: str) -> float | None:
    v = _fnum(m.get(dollars_key))
    if v is not None:
        return v
    v = _fnum(m.get(cents_key))
    if v is not None:
        return v / 100.0 if v > 1.0 else v
    return None


def fetch_active_market() -> dict | None:
    d = _get_json(f"{KALSHI_API}/markets?series_ticker={KALSHI_SERIES}&status=open&limit=10", timeout=6.0)
    mkts = d.get("markets") or []
    now = time.time()
    best = None
    best_close = 1e18
    for m in mkts:
        close_ts = _parse_iso(m.get("close_time") or m.get("expected_expiration_time"))
        open_ts = _parse_iso(m.get("open_time"))
        if close_ts is None or close_ts <= now:
            continue
        if open_ts is not None and open_ts > now + 5.0:
            continue
        if close_ts < best_close:
            best_close = close_ts
            best = m
    if best is None:
        return None
    strike = _fnum(best.get("floor_strike"))
    if strike is None:
        strike = _fnum(best.get("functional_strike"))
    return {
        "ticker": best.get("ticker"),
        "event_ticker": best.get("event_ticker"),
        "open_ts": _parse_iso(best.get("open_time")),
        "close_ts": best_close,
        "strike": strike,
        "yes_bid": _price_01(best, "yes_bid_dollars", "yes_bid"),
        "yes_ask": _price_01(best, "yes_ask_dollars", "yes_ask"),
        "no_bid": _price_01(best, "no_bid_dollars", "no_bid"),
        "no_ask": _price_01(best, "no_ask_dollars", "no_ask"),
        "last_price": _price_01(best, "last_price_dollars", "last_price"),
        "fetched_ts": time.time(),
    }


def fetch_settled_result(ticker: str) -> dict | None:
    try:
        d = _get_json(f"{KALSHI_API}/markets/{ticker}", timeout=6.0)
        m = d.get("market") or {}
        res = (m.get("result") or "").upper()
        if res in ("YES", "NO"):
            return {
                "ticker": ticker,
                "result": res,
                "expiration_value": _fnum(m.get("expiration_value")),
                "strike": _fnum(m.get("floor_strike")),
            }
    except Exception:
        pass
    return None


def fetch_kalshi_live_brti(event_ticker: str) -> tuple[float | None, float | None, list[tuple[float, float]]]:
    try:
        d = _get_json(f"{KALSHI_API}/live_data/events/{event_ticker}", timeout=5.0)
        det = (d.get("live_data") or {}).get("details") or {}
        ts_list = det.get("timeseries") or []
        latest_v, latest_t = None, None
        for p in ts_list:
            pt = _fnum(p.get("t"))
            pv = _fnum(p.get("v"))
            if pt and pv:
                if pt > 1e12:
                    pt /= 1000.0
                if latest_t is None or pt >= latest_t:
                    latest_t, latest_v = pt, pv
        candles = []
        for c in ((det.get("candlesticks") or {}).get("1M") or []):
            ct = _fnum(c.get("open_ts_ms") or c.get("open_ts"))
            cv = _fnum(c.get("close"))
            if ct and cv:
                if ct > 1e12:
                    ct /= 1000.0
                candles.append((ct, cv))
        candles.sort(key=lambda x: x[0])
        return latest_v, latest_t, candles
    except Exception:
        return None, None, []


def fetch_spot_btc() -> tuple[float | None, str]:
    try:
        d = _get_json(COINBASE_TICKER_URL, timeout=3.0)
        bid, ask = _fnum(d.get("bid")), _fnum(d.get("ask"))
        if bid and ask and bid > 1000:
            return 0.5 * (bid + ask), "coinbase"
        px = _fnum(d.get("price"))
        if px and px > 1000:
            return px, "coinbase"
    except Exception:
        pass
    try:
        d = _get_json(BINANCE_TICKER_URL, timeout=3.0)
        bid, ask = _fnum(d.get("bidPrice")), _fnum(d.get("askPrice"))
        if bid and ask and bid > 1000:
            return 0.5 * (bid + ask), "binance"
    except Exception:
        pass
    return None, "none"


def read_screener_brti_ro() -> tuple[float | None, float | None]:
    try:
        if not SCREENER_CHART_RO.exists():
            return None, None
        ch = json.loads(SCREENER_CHART_RO.read_text())
        ts = ch.get("t") or []
        br = ch.get("brti") or []
        if ts and br:
            return _fnum(br[-1]), _fnum(ts[-1])
    except Exception:
        pass
    return None, None


def read_boss_cw_ro(ticker: str, now: float, max_age_s: float = 20.0) -> tuple[int, int]:
    """Strictly read-only query of BOSS's latest cross-warning (cw_level, cw_dir)."""
    if not BOSS_DB_RO.exists():
        return 0, 0
    con = None
    try:
        con = sqlite3.connect(f"file:{BOSS_DB_RO}?mode=ro", uri=True, timeout=0.5)
        con.execute("PRAGMA query_only = ON")
        row = con.execute(
            "SELECT ts, cw_level, cw_dir FROM minute_log WHERE ticker=? ORDER BY ts DESC LIMIT 1",
            (ticker,),
        ).fetchone()
        if row and row[0] is not None and (now - float(row[0])) <= max_age_s:
            return int(row[1] or 0), int(row[2] or 0)
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return 0, 0


def read_flow_confirmed_ro(ticker: str, now: float, lookback_s: float = 45.0) -> dict | None:
    """Strictly read-only tail of BTC15 flow_signals.jsonl for recent confirmed reversal/squeeze."""
    if not FLOW_SIGNALS_RO.exists():
        return None
    try:
        size = FLOW_SIGNALS_RO.stat().st_size
        read_bytes = min(size, 65536)
        with FLOW_SIGNALS_RO.open("rb") as f:
            if size > read_bytes:
                f.seek(size - read_bytes)
            lines = f.read().decode("utf-8", errors="ignore").splitlines()
        det_by_id = {}
        latest = None
        for line in lines:
            if not line.startswith("{"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            t = r.get("type")
            if t == "detected":
                sid = r.get("signal_id")
                if sid:
                    det_by_id[sid] = r
            elif t == "confirmed":
                sid = r.get("signal_id")
                d = det_by_id.get(sid)
                if not d or d.get("ticker") != ticker:
                    continue
                pat = d.get("pattern")
                if pat not in REV_PATTERNS:
                    continue
                cts = _fnum(r.get("t")) or _fnum(d.get("t")) or 0.0
                if (now - cts) <= lookback_s:
                    latest = {
                        "ts": cts,
                        "pattern": pat,
                        "dir_up": (d.get("direction") == "up"),
                    }
        return latest
    except Exception:
        return None
