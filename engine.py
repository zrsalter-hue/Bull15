#!/usr/bin/env python3
"""Wrangler BTC 15-minute live shadow/paper prediction & reversal engine (v2).

- Strictly read-only toward all other bots and external APIs (never places orders).
- Outputs every second: P(BTC > strike), direction call (UP/DOWN), tier, and v2 reversal alerts.
- Logs every tick and reversal alert to SQLite (data/wrangler_btc.sqlite)
  and JSONL (data/predictions.jsonl), plus data/latest.json, relative to the repository root.
- Telegram notifications are DISABLED BY DEFAULT (pass --telegram or WRANGLER_TG_ENABLED=1 to enable).
"""
from __future__ import annotations
import argparse
import datetime
import os
import signal
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DATA_DIR, MODEL_CFG, PHX, PID_FILE, REVERSAL_CFG
from feeds import (
    fetch_active_market,
    fetch_kalshi_live_brti,
    fetch_settled_result,
    fetch_spot_btc,
    read_boss_cw_ro,
    read_flow_confirmed_ro,
    read_screener_brti_ro,
)
from model import RollingVol, predict_tick
from reversal import ReversalTracker
from storage import Storage
from tg_notify import TelegramNotifier

RUNNING = True


def _sig_handler(signum, frame):
    global RUNNING
    RUNNING = False


def log(msg: str) -> None:
    ts = datetime.datetime.now(PHX).strftime("%Y-%m-%d %H:%M:%S MST")
    print(f"[wrangler {ts}] {msg}", flush=True)


def run(enable_telegram: bool = False, max_ticks: int | None = None) -> None:
    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))

    store = Storage()
    # Telegram stays off unless --telegram is passed or WRANGLER_TG_ENABLED=1 is set.
    tg = TelegramNotifier(enabled=True if enable_telegram else None)
    rv_spot = RollingVol(MODEL_CFG, is_sma60=False)
    rv_brti = RollingVol(MODEL_CFG, is_sma60=True)

    cur_mkt: dict | None = None
    last_mkt_poll = 0.0
    last_brti_poll = 0.0
    last_settle_poll = 0.0
    seeded_ev: str | None = None

    latest_brti: float | None = None
    latest_brti_ts: float = 0.0
    tracker: ReversalTracker | None = None
    cur_ticker: str | None = None
    ticks_done = 0

    log(f"Started Wrangler BTC shadow engine v2 (pid={os.getpid()}, telegram_enabled={tg.enabled})")

    try:
        while RUNNING:
            loop_start = time.time()

            if cur_mkt is None or (loop_start - last_mkt_poll) >= 2.0 or loop_start >= (cur_mkt.get("close_ts") or 0):
                try:
                    m = fetch_active_market()
                    if m and m.get("ticker"):
                        cur_mkt = m
                        last_mkt_poll = loop_start
                        if m["ticker"] != cur_ticker:
                            cur_ticker = m["ticker"]
                            tracker = ReversalTracker(ticker=cur_ticker, cfg=dict(REVERSAL_CFG))
                            store.upsert_window(m)
                            log(f"New window: {cur_ticker} | strike={m.get('strike')} | close={datetime.datetime.fromtimestamp(m['close_ts'], PHX).strftime('%H:%M:%S MST')}")
                        else:
                            store.upsert_window(m)
                except Exception as e:
                    log(f"market poll err: {type(e).__name__}: {e}")

            if cur_mkt and cur_mkt.get("event_ticker") and (loop_start - last_brti_poll) >= 2.0:
                ev = cur_mkt["event_ticker"]
                b_val, b_ts, candles = fetch_kalshi_live_brti(ev)
                last_brti_poll = loop_start
                if b_val is not None:
                    latest_brti = b_val
                    latest_brti_ts = b_ts or loop_start
                    rv_brti.update(latest_brti_ts, latest_brti)
                if candles and seeded_ev != ev:
                    for ct, cv in candles[-30:]:
                        rv_spot.update(ct, cv)
                    seeded_ev = ev
                    log(f"Seeded {len(candles[-30:])} 1m candles from Kalshi live_data ({ev}), vol={rv_spot.value():.2f} bps/sqrt(s)")

            if latest_brti is None or (loop_start - latest_brti_ts) > 10.0:
                fb_val, fb_ts = read_screener_brti_ro()
                if fb_val is not None and fb_ts is not None and (loop_start - fb_ts) < 30.0:
                    latest_brti = fb_val
                    latest_brti_ts = fb_ts
                    rv_brti.update(latest_brti_ts, latest_brti)

            spot_px, spot_src = fetch_spot_btc()
            if spot_px is not None:
                rv_spot.update(loop_start, spot_px)

            if cur_mkt and cur_mkt.get("strike") is not None:
                secs_left = cur_mkt["close_ts"] - loop_start
                price = latest_brti if latest_brti is not None else spot_px
                if price is not None and 0.0 < secs_left <= 905.0:
                    vol_bps = rv_spot.value() if spot_px is not None else rv_brti.value()
                    pred = predict_tick(
                        price=price,
                        strike=float(cur_mkt["strike"]),
                        secs_left=secs_left,
                        vol_bps=vol_bps,
                        yes_bid=cur_mkt.get("yes_bid"),
                        yes_ask=cur_mkt.get("yes_ask"),
                        cfg=MODEL_CFG,
                    )
                    row = {
                        "ts": round(loop_start, 3),
                        "ticker": cur_mkt["ticker"],
                        "secs_left": round(secs_left, 2),
                        "strike": float(cur_mkt["strike"]),
                        "brti": latest_brti,
                        "spot": spot_px,
                        "spot_src": spot_src,
                        "yes_bid": cur_mkt.get("yes_bid"),
                        "yes_ask": cur_mkt.get("yes_ask"),
                        "p_mkt": pred["p_mkt"],
                        "p_phys": round(pred["p_phys"], 5),
                        "p_up": round(pred["p_up"], 5),
                        "z": round(pred["z"], 4),
                        "vol_bps": round(vol_bps, 4),
                        "call": pred["call"],
                        "tier": pred["tier"],
                        "in_final_60s": pred["in_final_60s"],
                        "n_locked_60s": pred["n_locked_60s"],
                    }
                    store.log_prediction(row)
                    ticks_done += 1

                    if ticks_done % 30 == 1:
                        mkt_s = f"{pred['p_mkt']*100:.1f}%" if pred["p_mkt"] is not None else "n/a"
                        log(
                            f"{cur_mkt['ticker']} | {int(secs_left)//60:02d}:{int(secs_left)%60:02d} left | "
                            f"px={price:.2f} vs K={cur_mkt['strike']:.2f} | "
                            f"P(UP)={pred['p_up']*100:.1f}% (mkt={mkt_s}, phys={pred['p_phys']*100:.1f}%) | "
                            f"{pred['call']} [{pred['tier']}] | vol={vol_bps:.2f}"
                        )

                    if tracker is not None:
                        cw_lv, _ = read_boss_cw_ro(cur_mkt["ticker"], loop_start)
                        flow_cf = read_flow_confirmed_ro(cur_mkt["ticker"], loop_start, REVERSAL_CFG["flow_lookback_s"])
                        alert = tracker.update(
                            ts=loop_start,
                            price=price,
                            strike=float(cur_mkt["strike"]),
                            secs_left=secs_left,
                            p_up=pred["p_up"],
                            p_mkt=pred["p_mkt"],
                            vol_bps=vol_bps,
                            spot=spot_px,
                            cw_level=cw_lv,
                            flow_conf=flow_cf,
                        )
                        if alert is not None:
                            store.log_reversal(alert)
                            log(f"REVERSAL ALERT ({alert['trigger_type']}): {alert['ticker']} | {alert['leader_side']}->{alert['threat_side']} | {alert['reason']}")
                            tg.notify_reversal(alert, p_mkt=pred["p_mkt"])

            if (loop_start - last_settle_poll) >= 30.0:
                last_settle_poll = loop_start
                for tk in store.unsettled_closed_tickers(loop_start):
                    res = fetch_settled_result(tk)
                    if res:
                        store.update_settlement(tk, res["result"], res.get("expiration_value"))
                        log(f"Settled {tk}: {res['result']} (exp={res.get('expiration_value')})")

            if max_ticks is not None and ticks_done >= max_ticks:
                break

            elapsed = time.time() - loop_start
            if elapsed < 1.0:
                time.sleep(1.0 - elapsed)
    finally:
        store.close()
        if PID_FILE.exists():
            try:
                PID_FILE.unlink()
            except Exception:
                pass
        log("Wrangler BTC engine stopped cleanly.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Wrangler BTC 15-min shadow prediction engine v2")
    ap.add_argument("--telegram", action="store_true", help="Enable live Telegram alerts (OFF by default)")
    ap.add_argument("--max-ticks", type=int, default=None, help="Optional tick limit for smoke testing")
    args = ap.parse_args()
    run(enable_telegram=args.telegram, max_ticks=args.max_ticks)
