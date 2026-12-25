#!/usr/bin/env python3
"""Fast walk-forward backtest for Wrangler BTC unified predictor & reversal detector."""
from __future__ import annotations
import collections
import datetime
import json
import math
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import MODEL_CFG, REVERSAL_CFG
from model import RollingVol, predict_tick, compute_settlement_physics
from reversal import ReversalTracker

PHX = ZoneInfo("America/Phoenix")
EVAL_MINS = (1, 3, 5, 7, 9, 10, 12, 13, 14)


def load_boss_windows_and_ticks():
    con = sqlite3.connect("file:/workspace/boss/data/boss.sqlite?mode=ro", uri=True)
    windows = {}
    for tk, open_ts, close_ts, strike, res in con.execute(
        "SELECT ticker, open_ts, close_ts, strike, result FROM windows "
        "WHERE result IN ('YES', 'NO') AND strike IS NOT NULL ORDER BY close_ts"
    ):
        dt_str = datetime.datetime.fromtimestamp(close_ts, PHX).strftime("%Y-%m-%d")
        windows[tk] = {
            "ticker": tk, "open_ts": float(open_ts), "close_ts": float(close_ts),
            "strike": float(strike), "y": 1 if res == "YES" else 0, "day": dt_str,
        }

    ticks = collections.defaultdict(list)
    for tk, ts, brti, sl, yb, ya, py in con.execute(
        "SELECT ticker, ts, brti, secs_left, yes_bid, yes_ask, p_yes FROM ticks ORDER BY ts"
    ):
        if tk not in windows or brti is None:
            continue
        w = windows[tk]
        if sl is None:
            sl = w["close_ts"] - ts
        if sl <= 0 or sl > 905:
            continue
        boss_p = (float(py) / 100.0) if py is not None else None
        ticks[tk].append((float(ts), float(brti), float(sl), yb, ya, boss_p))
    con.close()
    return windows, ticks


def precompute_features(windows, ticks, model_cfg):
    """Single causal pass to attach O(1) RollingVol and final-60s running sum/count to every tick."""
    ordered = sorted(windows.keys(), key=lambda tk: windows[tk]["close_ts"])
    rv = RollingVol(model_cfg, is_sma60=True)
    enriched = {}
    for tk in ordered:
        rows = ticks.get(tk)
        if not rows:
            continue
        f60_sum = 0.0
        f60_n = 0
        last_sec = -1
        out = []
        for ts, brti, sl, yb, ya, boss_p in rows:
            vol_bps = rv.update(ts, brti)
            if sl <= 60.0:
                sec_i = int(ts)
                if sec_i != last_sec:
                    f60_sum += brti
                    f60_n += 1
                    last_sec = sec_i
            out.append((ts, brti, sl, yb, ya, boss_p, vol_bps, 0.0, 0))
        enriched[tk] = out
    return enriched


def load_btc15_v3_snaps():
    res = collections.defaultdict(dict)
    p = Path("/workspace/btc15-screener-data/predict_predictions_v3.jsonl")
    if not p.exists():
        return res
    for line in p.open():
        try:
            r = json.loads(line)
        except Exception:
            continue
        tk = r.get("ticker"); el = r.get("elapsed_min"); pu = r.get("p_up")
        if tk is None or el is None or pu is None:
            continue
        for m in EVAL_MINS:
            if m <= el < m + 0.5 and m not in res[tk]:
                res[tk][m] = float(pu)
                break
    return res


def simulate_direction(windows, enriched, model_cfg, tickers_subset):
    snaps = {}
    late_snaps = {}
    for tk in tickers_subset:
        rows = enriched.get(tk)
        if not rows:
            continue
        strike = windows[tk]["strike"]
        tk_snaps = {}
        tk_late = {}
        for ts, brti, sl, yb, ya, boss_p, vol_bps, f60_sum, f60_n in rows:
            el_m = (900.0 - sl) / 60.0
            need_m = None
            for m in EVAL_MINS:
                if m <= el_m < m + 0.5 and m not in tk_snaps:
                    need_m = m
                    break
            need_l = None
            for L in (30, 15):
                if L - 3 <= sl <= L + 3 and L not in tk_late:
                    need_l = L
                    break
            if need_m is None and need_l is None:
                continue
            pred = predict_tick(
                price=brti, strike=strike, secs_left=sl, vol_bps=vol_bps,
                yes_bid=yb, yes_ask=ya,
                final60_sum=f60_sum if f60_n > 0 else None, final60_n=f60_n,
                cfg=model_cfg,
            )
            pred["boss_p"] = boss_p
            if need_m is not None:
                tk_snaps[need_m] = pred
            if need_l is not None:
                tk_late[need_l] = pred
        snaps[tk] = tk_snaps
        late_snaps[tk] = tk_late
    return snaps, late_snaps


def score_snaps(windows, snaps, tickers, v3_snaps=None, label=""):
    print(f"\n=== DIRECTION SCORES: {label} (n_windows={len(tickers)}) ===", flush=True)
    header = (
        f"{'Min':>3} | {'n':>4} | {'Wrangler acc/brier':>18} | {'PhysOnly acc/brier':>18} | "
        f"{'KalshiMid acc/brier':>19} | {'BOSS acc/brier':>16} | {'BTC15v3 (paired)':>18}"
    )
    print(header)
    print("-" * len(header))
    for m in EVAL_MINS:
        rows = []
        v3_rows = []
        for tk in tickers:
            s = snaps.get(tk, {}).get(m)
            if not s or s["p_mkt"] is None or s["boss_p"] is None:
                continue
            y = windows[tk]["y"]
            rows.append((s["p_up"], s["p_phys"], s["p_mkt"], s["boss_p"], y))
            if v3_snaps and m in v3_snaps.get(tk, {}):
                v3_rows.append((v3_snaps[tk][m], y))
        if not rows:
            continue
        n = len(rows)
        def met(idx):
            acc = sum(((r[idx] >= 0.5) == (r[4] == 1)) for r in rows) / n * 100.0
            br = sum((r[idx] - r[4]) ** 2 for r in rows) / n
            return f"{acc:5.1f}% / {br:.4f}"
        v3_str = "n/a"
        if v3_rows:
            vn = len(v3_rows)
            vacc = sum(((r[0] >= 0.5) == (r[1] == 1)) for r in v3_rows) / vn * 100.0
            vbr = sum((r[0] - r[1]) ** 2 for r in v3_rows) / vn
            v3_str = f"{vacc:5.1f}%/{vbr:.4f}(n{vn})"
        print(f"{m:2d}m | {n:4d} | {met(0):>18} | {met(1):>18} | {met(2):>19} | {met(3):>16} | {v3_str:>18}")

    all_w, all_p, all_m, all_b, all_y = [], [], [], [], []
    for tk in tickers:
        y = windows[tk]["y"]
        for m in EVAL_MINS:
            s = snaps.get(tk, {}).get(m)
            if not s or s["p_mkt"] is None or s["boss_p"] is None:
                continue
            all_w.append(s["p_up"]); all_p.append(s["p_phys"]); all_m.append(s["p_mkt"]); all_b.append(s["boss_p"]); all_y.append(y)
    if all_y:
        n_all = len(all_y)
        def tot(arr):
            acc = sum(((p >= 0.5) == (y == 1)) for p, y in zip(arr, all_y)) / n_all * 100.0
            br = sum((p - y) ** 2 for p, y in zip(arr, all_y)) / n_all
            return acc, br
        aw, bw = tot(all_w); ap, bp = tot(all_p); am, bm = tot(all_m); ab, bb = tot(all_b)
        print(f"ALL | {n_all:4d} | Wrangler {aw:.2f}%/{bw:.5f} | Phys {ap:.2f}%/{bp:.5f} | "
              f"Mid {am:.2f}%/{bm:.5f} | BOSS {ab:.2f}%/{bb:.5f} | delta(Wrangler-Mid)={bw-bm:+.5f}", flush=True)


def score_late_60s(windows, late_snaps, tickers, label=""):
    print(f"\n=== FINAL 60s LOCK-IN ({label}) ===", flush=True)
    for L in (30, 15):
        rows = []
        for tk in tickers:
            s = late_snaps.get(tk, {}).get(L)
            if not s or s["p_mkt"] is None:
                continue
            rows.append((s["p_up"], s["p_phys"], s["p_mkt"], s["boss_p"], windows[tk]["y"]))
        if not rows:
            continue
        n = len(rows)
        def met(idx):
            valid = [(r[idx], r[4]) for r in rows if r[idx] is not None]
            acc = sum(((p >= 0.5) == (y == 1)) for p, y in valid) / len(valid) * 100.0
            br = sum((p - y) ** 2 for p, y in valid) / len(valid)
            return f"{acc:5.1f}% / {br:.4f}"
        print(f"  {L:2d}s left (n={n:3d}): Wrangler {met(0)} | PhysOnly {met(1)} | KalshiMid {met(2)} | BOSS {met(3)}", flush=True)


def eval_reversals(windows, enriched, model_cfg, rev_cfg, tickers_subset):
    alerts = []
    n_win = 0
    for tk in tickers_subset:
        rows = enriched.get(tk)
        if not rows:
            continue
        n_win += 1
        w = windows[tk]
        strike = w["strike"]
        y = w["y"]
        tracker = ReversalTracker(ticker=tk, cfg=dict(rev_cfg))
        for idx, (ts, brti, sl, yb, ya, boss_p, vol_bps, f60_sum, f60_n) in enumerate(rows):
            pred = predict_tick(
                price=brti, strike=strike, secs_left=sl, vol_bps=vol_bps,
                yes_bid=yb, yes_ask=ya,
                final60_sum=f60_sum if f60_n > 0 else None, final60_n=f60_n,
                cfg=model_cfg,
            )
            al = tracker.update(
                ts=ts, price=brti, strike=strike, secs_left=sl,
                p_up=pred["p_up"], p_mkt=pred["p_mkt"], vol_bps=vol_bps,
            )
            if al is not None:
                lead_side = al["leader_side"]
                leader_y = 1 if lead_side == "UP" else 0
                leader_lost = int(leader_y != y)
                crossed = False
                lead_s = None
                for ts2, brti2, sl2, *_ in rows[idx + 1:]:
                    cur_side2 = "UP" if brti2 >= strike else "DOWN"
                    if cur_side2 != lead_side:
                        crossed = True
                        lead_s = ts2 - ts
                        break
                al["leader_lost"] = leader_lost
                al["crossed_later"] = crossed
                al["lead_to_cross_s"] = lead_s
                alerts.append(al)

    n_al = len(alerts)
    if n_al == 0:
        return {"n_win": n_win, "n_al": 0}
    n_cross = sum(1 for a in alerts if a["crossed_later"])
    n_lost = sum(1 for a in alerts if a["leader_lost"])
    leads = [a["lead_to_cross_s"] for a in alerts if a["lead_to_cross_s"] is not None]
    sls = [a["secs_left"] for a in alerts]
    base_avg = sum(a["p_rev_baseline"] for a in alerts) / n_al
    return {
        "n_win": n_win, "n_al": n_al, "alerts_per_win": n_al / n_win,
        "cross_prec": n_cross / n_al * 100.0, "cross_fa": (1.0 - n_cross / n_al) * 100.0,
        "settle_flip_prec": n_lost / n_al * 100.0, "settle_fa": (1.0 - n_lost / n_al) * 100.0,
        "avg_base_rev_p": base_avg * 100.0, "lift_over_base_pp": (n_lost / n_al - base_avg) * 100.0,
        "med_lead_to_cross_s": statistics.median(leads) if leads else None,
        "med_secs_left": statistics.median(sls),
    }


def eval_boss2_lake():
    import duckdb
    con = duckdb.connect(":memory:")
    mkts = con.execute("""
        SELECT ticker, open_ts_ms/1000.0 AS open_ts, close_ts_ms/1000.0 AS close_ts,
               strike, lower(result) AS res
        FROM read_parquet('/workspace/boss/research/boss2/phase02/lake/kalshi_markets/**/*.parquet', hive_partitioning=true)
        WHERE ticker LIKE 'KXBTC15M%'
          AND strike IS NOT NULL AND strike > 10000
          AND lower(result) IN ('yes', 'no')
          AND close_ts_ms >= 1793318400000 AND close_ts_ms <= 1797638400000
        QUALIFY row_number() OVER (PARTITION BY ticker ORDER BY exchange_ts_ms DESC) = 1
        ORDER BY close_ts
    """).fetchall()
    if not mkts:
        print("\n=== BOSS2 LAKE: no matched markets with strike ===")
        return
    print(f"\n=== BOSS2 50-DAY 1s BRTI LAKE VALIDATION ({len(mkts)} settled KXBTC15M windows) ===", flush=True)
    brti_rows = con.execute("""
        SELECT CAST(exchange_ts_ms/1000 AS BIGINT) AS ts, brti
        FROM read_parquet('/workspace/boss/research/boss2/phase02/lake/brti_1s/**/*.parquet', hive_partitioning=true)
        WHERE brti IS NOT NULL AND brti > 10000
    """).fetchall()
    con.close()
    brti_map = {t: float(p) for t, p in brti_rows}
    print(f"Loaded {len(brti_map):,} 1s BRTI points.", flush=True)

    checkpoints = (60, 300, 600, 780, 840, 870)
    stats_phys = {c: [0, 0, 0.0] for c in checkpoints}
    stats_naive = {c: [0, 0, 0.0] for c in checkpoints}
    matched_w = 0

    for tk, open_ts, close_ts, strike, res in mkts:
        c_ts = int(round(close_ts))
        o_ts = c_ts - 900
        if (o_ts + 300) not in brti_map:
            continue
        y = 1 if res == "yes" else 0
        matched_w += 1
        # Fast RollingVol across window [o_ts-300, c_ts]
        rv = RollingVol(MODEL_CFG)
        for tt in range(o_ts - 300, o_ts):
            p0 = brti_map.get(tt)
            if p0 is not None:
                rv.update(float(tt), p0)
        f60_sum = 0.0
        f60_n = 0
        for el in range(0, 871):
            tt = o_ts + el
            p = brti_map.get(tt)
            if p is None:
                continue
            vol_bps = rv.update(float(tt), p)
            sl = 900 - el
            if sl <= 60:
                f60_sum += p
                f60_n += 1
            if el not in stats_phys:
                continue
            ph = compute_settlement_physics(
                p, float(strike), sl, vol_bps,
                final60_sum=f60_sum if sl <= 60 else None, final60_n=f60_n if sl <= 60 else 0,
                z_scale=MODEL_CFG["z_scale"],
            )
            pp = ph["p_phys"]
            sd_naive = max(0.05, p * (vol_bps * 1e-4) * math.sqrt(sl))
            z_naive = (p - float(strike)) / (sd_naive * MODEL_CFG["z_scale"])
            pn = max(0.005, min(0.995, 0.5 * math.erfc(-z_naive / math.sqrt(2.0))))
            stats_phys[el][0] += 1; stats_phys[el][1] += int((pp >= 0.5) == (y == 1)); stats_phys[el][2] += (pp - y) ** 2
            stats_naive[el][0] += 1; stats_naive[el][1] += int((pn >= 0.5) == (y == 1)); stats_naive[el][2] += (pn - y) ** 2

    print(f"Matched windows with 1s BRTI: {matched_w}", flush=True)
    for el in checkpoints:
        n, hit, br = stats_phys[el]
        _, nhit, nbr = stats_naive[el]
        if not n:
            continue
        lbl = f"{el//60}m{el%60:02d}s"
        print(f"  elapsed {lbl:>6s} (n={n:4d}): SettlePhys {hit/n*100:5.2f}% / Brier {br/n:.5f} | "
              f"NaiveBM {nhit/n*100:5.2f}% / Brier {nbr/n:.5f} | delta={((br-nbr)/n):+.5f}", flush=True)


def main():
    t0 = time.time()
    windows, ticks = load_boss_windows_and_ticks()
    days = sorted({w["day"] for w in windows.values()})
    print(f"Loaded {len(windows)} settled BOSS windows across {len(days)} days: {days[0]} .. {days[-1]} ({time.time()-t0:.1f}s)", flush=True)

    enriched = precompute_features(windows, ticks, MODEL_CFG)
    print(f"Precomputed O(1) RollingVol + final60s ({time.time()-t0:.1f}s)", flush=True)

    train_days = set(days[:-3])   # Dec 13-20
    test_days = set(days[-3:])    # Dec 21-23 (strict held-out OOS)
    train_tks = [tk for tk, w in windows.items() if w["day"] in train_days]
    test_tks = [tk for tk, w in windows.items() if w["day"] in test_days]
    print(f"Train ({sorted(train_days)}): {len(train_tks)}w | Held-out OOS ({sorted(test_days)}): {len(test_tks)}w", flush=True)

    v3_snaps = load_btc15_v3_snaps()

    snaps_train, late_train = simulate_direction(windows, enriched, MODEL_CFG, train_tks)
    score_snaps(windows, snaps_train, train_tks, v3_snaps=v3_snaps, label="TRAIN (Dec 13-20)")
    score_late_60s(windows, late_train, train_tks, label="TRAIN")

    snaps_test, late_test = simulate_direction(windows, enriched, MODEL_CFG, test_tks)
    score_snaps(windows, snaps_test, test_tks, v3_snaps=v3_snaps, label="HELD-OUT OOS (Dec 21-23)")
    score_late_60s(windows, late_test, test_tks, label="HELD-OUT OOS")

    print("\n=== BLEND WEIGHT CHECK ON TRAIN (overall Brier across 1..14m) ===", flush=True)
    for wt in (0.50, 0.70, 0.80, 0.90, 0.95, 1.00):
        cfg_t = dict(MODEL_CFG, mkt_weight_tight=wt, mkt_weight_wide=min(wt, 0.50))
        st, _ = simulate_direction(windows, enriched, cfg_t, train_tks)
        brs = [
            (st[tk][m]["p_up"] - windows[tk]["y"]) ** 2
            for tk in train_tks for m in EVAL_MINS
            if m in st.get(tk, {}) and st[tk][m]["p_mkt"] is not None
        ]
        print(f"  mkt_weight_tight={wt:.2f}: train Brier={sum(brs)/len(brs):.5f} (n={len(brs)})", flush=True)

    print("\n=== REVERSAL ALERT TUNING ON TRAIN (Dec 13-20) ===", flush=True)
    grid = [
        ("Early-Sensitive", dict(REVERSAL_CFG, peak_prob_min=0.68, prob_drop_min=0.10, mkt_drop_min=0.05, min_vel_toward_z=0.20)),
        ("Balanced (Default)", dict(REVERSAL_CFG)),
        ("High-Conviction", dict(REVERSAL_CFG, peak_prob_min=0.75, prob_drop_min=0.16, mkt_drop_min=0.08, min_vel_toward_z=0.30)),
        ("Strict-Flip", dict(REVERSAL_CFG, peak_prob_min=0.78, prob_drop_min=0.20, mkt_drop_min=0.10, min_vel_toward_z=0.35)),
    ]
    for name, rcfg in grid:
        r = eval_reversals(windows, enriched, MODEL_CFG, rcfg, train_tks)
        if r["n_al"] == 0:
            print(f"  {name:20s}: 0 alerts")
            continue
        print(
            f"  {name:20s}: alerts={r['n_al']:3d}/{r['n_win']} ({r['alerts_per_win']:.2f}/win) | "
            f"cross={r['cross_prec']:5.1f}% (FA {r['cross_fa']:4.1f}%, med_lead={r['med_lead_to_cross_s']:.0f}s) | "
            f"settle_flip={r['settle_flip_prec']:5.1f}% vs base {r['avg_base_rev_p']:4.1f}% ({r['lift_over_base_pp']:+5.1f}pp)",
            flush=True,
        )

    print("\n=== REVERSAL ALERT HELD-OUT OOS EVALUATION (Dec 21-23) ===", flush=True)
    for name, rcfg in grid:
        r = eval_reversals(windows, enriched, MODEL_CFG, rcfg, test_tks)
        if r["n_al"] == 0:
            print(f"  {name:20s}: 0 alerts")
            continue
        print(
            f"  {name:20s}: alerts={r['n_al']:3d}/{r['n_win']} ({r['alerts_per_win']:.2f}/win) | "
            f"cross={r['cross_prec']:5.1f}% (FA {r['cross_fa']:4.1f}%, med_lead={r['med_lead_to_cross_s']:.0f}s) | "
            f"settle_flip={r['settle_flip_prec']:5.1f}% vs base {r['avg_base_rev_p']:4.1f}% ({r['lift_over_base_pp']:+5.1f}pp)",
            flush=True,
        )

    eval_boss2_lake()
    print(f"\nDone in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
