#!/usr/bin/env python3
"""Comprehensive walk-forward evaluation:
1. Matched-baseline reversal evaluation (Targets: (a) strike cross, (b) settlement flip)
   - Current Wrangler v1
   - BOSS cross-warning (cw_level >= 2, cw_level >= 3) standalone & gated by established leader / time
   - BTC15 flow confirmed signals (standalone & combined)
   - BTC15 box REVERSAL WATCH (matched baseline at checkpoints)
2. 50-day 1s BRTI lake validation (4,476 windows) of native Spot-vs-60s-Avg cross-warning vs matched baseline
3. Direction speed check: time to first 70% / 80% confidence & error rate vs Kalshi Mid
"""
from __future__ import annotations
import bisect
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

def dist_bucket(d: float) -> str:
    if d < 15: return "0-15"
    if d < 35: return "15-35"
    if d < 70: return "35-70"
    if d < 150: return "70-150"
    return "150+"

def tl_bucket(sl: float) -> str:
    if sl < 180: return "60-180s"
    if sl < 360: return "180-360s"
    if sl < 540: return "360-540s"
    if sl < 720: return "540-720s"
    return "720-840s"

def prob_bucket(p: float) -> str:
    if p < 0.60: return "50-60"
    if p < 0.70: return "60-70"
    if p < 0.80: return "70-80"
    if p < 0.90: return "80-90"
    return "90+"

def load_all_boss_data():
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
    cw_map = collections.defaultdict(list)
    for tk, ts, sl, brti, cw, cwd in con.execute(
        "SELECT ticker, ts, secs_left, brti, cw_level, cw_dir FROM minute_log ORDER BY ts"
    ):
        if tk in windows and cw is not None:
            cw_map[tk].append((float(ts), int(cw), int(cwd or 0)))
    con.close()
    return windows, ticks, cw_map

def load_flow_confirmed():
    p = Path("/workspace/btc15-screener-data/flow_signals.jsonl")
    if not p.exists():
        return {}
    det_by_id = {}
    conf_events = collections.defaultdict(list)
    for line in p.open():
        try: r = json.loads(line)
        except Exception: continue
        t = r.get("type")
        if t == "detected":
            sid = r.get("signal_id")
            if sid: det_by_id[sid] = r
        elif t == "confirmed":
            sid = r.get("signal_id")
            d = det_by_id.get(sid)
            if not d: continue
            tk = d.get("ticker"); pat = d.get("pattern")
            if pat not in ("bull_rev", "bear_rev", "short_squeeze", "long_liq"): continue
            cts = float(r.get("t") or d.get("t") or 0)
            dir_up = (d.get("direction") == "up")
            if tk and cts > 0:
                conf_events[tk].append((cts, pat, dir_up))
    for tk in conf_events:
        conf_events[tk].sort(key=lambda x: x[0])
    return conf_events

def precompute(windows, ticks, cw_map):
    ordered = sorted(windows.keys(), key=lambda tk: windows[tk]["close_ts"])
    rv = RollingVol(MODEL_CFG, is_sma60=True)
    enriched = {}
    for tk in ordered:
        rows = ticks.get(tk)
        if not rows: continue
        strike = windows[tk]["strike"]
        y = windows[tk]["y"]
        cws = cw_map.get(tk) or []
        cw_ts = [c[0] for c in cws]
        n = len(rows)
        sides = [1 if r[1] >= strike else 0 for r in rows]
        next_cross_ts = [None] * n
        last_0 = None; last_1 = None
        for i in range(n - 1, -1, -1):
            if sides[i] == 1:
                next_cross_ts[i] = last_0; last_1 = rows[i][0]
            else:
                next_cross_ts[i] = last_1; last_0 = rows[i][0]
        out = []
        for i, (ts, brti, sl, yb, ya, boss_p) in enumerate(rows):
            vol_bps = rv.update(ts, brti)
            pred = predict_tick(price=brti, strike=strike, secs_left=sl, vol_bps=vol_bps, yes_bid=yb, yes_ask=ya, cfg=MODEL_CFG)
            cw_lv = 0; cw_dir = 0
            if cw_ts:
                j = bisect.bisect_right(cw_ts, ts) - 1
                if j >= 0 and (ts - cw_ts[j]) <= 20.0:
                    cw_lv = cws[j][1]; cw_dir = cws[j][2]
            side = sides[i]
            p_lead = pred["p_up"] if side == 1 else (1.0 - pred["p_up"])
            out.append({
                "ts": ts, "brti": brti, "sl": sl, "yb": yb, "ya": ya,
                "boss_p": boss_p, "vol_bps": vol_bps,
                "p_up": pred["p_up"], "p_phys": pred["p_phys"], "p_mkt": pred["p_mkt"],
                "side": side, "p_lead": p_lead, "dist": abs(brti - strike),
                "cw_lv": cw_lv, "cw_dir": cw_dir,
                "next_cross_ts": next_cross_ts[i],
                "leader_lost": int(side != y),
            })
        enriched[tk] = out
    return enriched

def build_matched_baseline(enriched, tickers):
    table = collections.defaultdict(lambda: [0, 0, 0])
    fallback = collections.defaultdict(lambda: [0, 0, 0])
    for tk in tickers:
        rows = enriched.get(tk) or []
        for r in rows[::5]:
            if r["sl"] < 60 or r["sl"] > 840: continue
            k = (dist_bucket(r["dist"]), tl_bucket(r["sl"]), prob_bucket(r["p_lead"]))
            kf = (tl_bucket(r["sl"]), prob_bucket(r["p_lead"]))
            cr = 1 if r["next_cross_ts"] is not None else 0
            fl = r["leader_lost"]
            table[k][0] += 1; table[k][1] += cr; table[k][2] += fl
            fallback[kf][0] += 1; fallback[kf][1] += cr; fallback[kf][2] += fl
    return table, fallback

def lookup_baseline(table, fallback, r):
    k = (dist_bucket(r["dist"]), tl_bucket(r["sl"]), prob_bucket(r["p_lead"]))
    v = table.get(k)
    if v and v[0] >= 15:
        return v[1] / v[0], v[2] / v[0]
    kf = (tl_bucket(r["sl"]), prob_bucket(r["p_lead"]))
    vf = fallback.get(kf)
    if vf and vf[0] > 0:
        return vf[1] / vf[0], vf[2] / vf[0]
    return 0.5, 0.35

def score_rule(name, alerts, n_windows, base_tbl, base_fb):
    n = len(alerts)
    if n == 0:
        print(f"  {name:42s} |   0/{n_windows} (0.00/w)")
        return
    cr_hits = sum(1 for r in alerts if r["next_cross_ts"] is not None)
    fl_hits = sum(1 for r in alerts if r["leader_lost"] == 1)
    leads = [r["next_cross_ts"] - r["ts"] for r in alerts if r["next_cross_ts"] is not None]
    med_lead = statistics.median(leads) if leads else 0.0
    med_el = statistics.median([900.0 - r["sl"] for r in alerts]) / 60.0
    b_cr = 0.0; b_fl = 0.0
    for r in alerts:
        bc, bf = lookup_baseline(base_tbl, base_fb, r)
        b_cr += bc; b_fl += bf
    b_cr /= n; b_fl /= n
    cr_p = cr_hits / n * 100.0
    fl_p = fl_hits / n * 100.0
    print(
        f"  {name:42s} | {n:3d}/{n_windows} ({n/n_windows:.2f}/w) | "
        f"CROSS {cr_p:5.1f}% vs {b_cr*100:4.1f}% ({cr_p - b_cr*100:+5.1f}pp) lead {med_lead:3.0f}s | "
        f"FLIP {fl_p:5.1f}% vs {b_fl*100:4.1f}% ({fl_p - b_fl*100:+5.1f}pp) | el {med_el:4.1f}m"
    )

def run_rules(windows, enriched, flow_conf, tickers, base_tbl, base_fb, label):
    print(f"\n=== MATCHED-BASELINE REVERSAL EVALUATION: {label} (n={len(tickers)} windows) ===", flush=True)
    r_v1 = []
    for tk in tickers:
        rows = enriched.get(tk) or []
        tr = ReversalTracker(ticker=tk, cfg=dict(REVERSAL_CFG))
        strike = windows[tk]["strike"]
        for r in rows:
            al = tr.update(r["ts"], r["brti"], strike, r["sl"], r["p_up"], r["p_mkt"], r["vol_bps"])
            if al is not None:
                r_v1.append(r); break
    score_rule("1. Wrangler v1 (erosion only)", r_v1, len(tickers), base_tbl, base_fb)

    r_cw2 = []
    for tk in tickers:
        for r in (enriched.get(tk) or []):
            if 60 <= r["sl"] <= 840 and r["cw_lv"] >= 2:
                r_cw2.append(r); break
    score_rule("2. BOSS cw_level>=2 (standalone 1-14m)", r_cw2, len(tickers), base_tbl, base_fb)

    r_cw2_mid = []
    for tk in tickers:
        for r in (enriched.get(tk) or []):
            if 60 <= r["sl"] <= 660 and r["cw_lv"] >= 2 and r["dist"] >= 10.0:
                r_cw2_mid.append(r); break
    score_rule("3. BOSS cw>=2 (el>=4m, dist>=$10)", r_cw2_mid, len(tickers), base_tbl, base_fb)

    for pk in (0.65, 0.70, 0.75, 0.80):
        res = []
        for tk in tickers:
            est_side = None; hold_t = None; established = False
            for r in (enriched.get(tk) or []):
                if r["p_lead"] >= pk:
                    if est_side != r["side"]:
                        est_side = r["side"]; hold_t = r["ts"]; established = False
                    elif hold_t is not None and (r["ts"] - hold_t) >= 10.0:
                        established = True
                elif not established:
                    hold_t = None
                if established and 60 <= r["sl"] <= 810 and r["side"] == est_side and r["cw_lv"] >= 2:
                    res.append(r); break
        score_rule(f"4. BOSS cw>=2 + est leader >= {int(pk*100)}%", res, len(tickers), base_tbl, base_fb)

    r_cw3 = []
    for tk in tickers:
        est_side = None; hold_t = None; established = False
        for r in (enriched.get(tk) or []):
            if r["p_lead"] >= 0.70:
                if est_side != r["side"]:
                    est_side = r["side"]; hold_t = r["ts"]; established = False
                elif hold_t is not None and (r["ts"] - hold_t) >= 10.0:
                    established = True
            elif not established:
                hold_t = None
            if established and 60 <= r["sl"] <= 810 and r["side"] == est_side and r["cw_lv"] >= 3:
                r_cw3.append(r); break
    score_rule("5. BOSS cw>=3 (CROSSING) + est >=70%", r_cw3, len(tickers), base_tbl, base_fb)

    r_combo = []
    for tk in tickers:
        est_side = None; hold_t = None; established = False; peak_p = 0.5
        for r in (enriched.get(tk) or []):
            if r["p_lead"] >= 0.70:
                if est_side != r["side"]:
                    est_side = r["side"]; hold_t = r["ts"]; established = False; peak_p = r["p_lead"]
                else:
                    if r["p_lead"] > peak_p: peak_p = r["p_lead"]
                    if hold_t is not None and (r["ts"] - hold_t) >= 10.0:
                        established = True
            elif not established:
                hold_t = None
            if established and 60 <= r["sl"] <= 810 and r["side"] == est_side:
                if r["cw_lv"] >= 2 and (peak_p - r["p_lead"]) >= 0.10:
                    r_combo.append(r); break
    score_rule("6. cw>=2 + est>=70% + drop>=10pp", r_combo, len(tickers), base_tbl, base_fb)

    r_flow = []; r_flow_cw = []
    for tk in tickers:
        rows = enriched.get(tk) or []
        confs = flow_conf.get(tk) or []
        if not rows or not confs: continue
        ts_arr = [r["ts"] for r in rows]
        fired_f = False; fired_fc = False
        for cts, pat, dir_up in confs:
            j = bisect.bisect_left(ts_arr, cts)
            if j >= len(rows): continue
            r = rows[j]
            if abs(r["ts"] - cts) > 10.0 or not (60 <= r["sl"] <= 840): continue
            against = (1 if dir_up else 0) != r["side"]
            if not against: continue
            if not fired_f:
                r_flow.append(r); fired_f = True
            if not fired_fc and r["cw_lv"] >= 2:
                r_flow_cw.append(r); fired_fc = True
    score_rule("7. BTC15 Flow Confirmed (against leader)", r_flow, len(tickers), base_tbl, base_fb)
    score_rule("8. Flow Confirmed + BOSS cw>=2", r_flow_cw, len(tickers), base_tbl, base_fb)

def eval_box_rw_matched():
    p = Path("/workspace/btc15-screener-data/box_outcomes.jsonl")
    if not p.exists(): return
    base = collections.defaultdict(lambda: [0, 0])
    rw_rows = []
    for line in p.open():
        try: r = json.loads(line)
        except Exception: continue
        off = r.get("official")
        if off not in ("YES", "NO"): continue
        y = 1 if off == "YES" else 0
        for k, v in (r.get("checkpoints") or {}).items():
            st = v.get("state") or ""
            if st == "DATA INVALID": continue
            pc = v.get("p_cal") if v.get("p_cal") is not None else v.get("yes_mid")
            if pc is None: continue
            side = 1 if pc >= 0.5 else 0
            p_lead = pc if side == 1 else (1.0 - pc)
            lost = int(side != y)
            key = (int(k), prob_bucket(p_lead))
            base[key][0] += 1; base[key][1] += lost
            if "REVERSAL" in st.upper():
                rw_rows.append((key, lost))
    if rw_rows:
        n = len(rw_rows)
        fl = sum(x[1] for x in rw_rows) / n * 100.0
        bfl = sum(base[x[0]][1] / base[x[0]][0] for x in rw_rows) / n * 100.0
        print(f"\n=== BTC15 BOX REVERSAL WATCH vs MATCHED BASELINE (n={n} checkpoints) ===")
        print(f"  REVERSAL WATCH: settlement flip {fl:.1f}% vs matched baseline {bfl:.1f}% ({fl - bfl:+.1f}pp)")

def eval_direction_speed(windows, enriched, tickers, label):
    print(f"\n=== DIRECTION SPEED CHECK: {label} (n={len(tickers)} windows) ===", flush=True)
    def get_p(r, kind):
        if kind == "KalshiMid": return r["p_mkt"]
        if kind == "Wrangler(w=0.90)": return r["p_up"]
        if kind == "PhysOnly": return r["p_phys"]
        if kind == "BOSS": return r["boss_p"]
        if kind == "Wrangler(w=0.65)":
            if r["p_mkt"] is None: return r["p_phys"]
            def lg(p):
                p = max(0.005, min(0.995, p))
                return math.log(p / (1.0 - p))
            x = 0.65 * lg(r["p_mkt"]) + 0.35 * lg(r["p_phys"])
            return 1.0 / (1.0 + math.exp(-x))
        return None
    kinds = ["KalshiMid", "Wrangler(w=0.90)", "Wrangler(w=0.65)", "PhysOnly", "BOSS"]
    for thresh in (0.70, 0.80):
        print(f"  --- Threshold >= {int(thresh*100)}% confidence ---")
        first_calls = {k: {} for k in kinds}
        for tk in tickers:
            y = windows[tk]["y"]
            for k in kinds:
                for r in (enriched.get(tk) or []):
                    if r["sl"] > 885 or r["sl"] < 10: continue
                    p = get_p(r, k)
                    if p is None: continue
                    conf = p if p >= 0.5 else (1.0 - p)
                    if conf >= thresh:
                        call_up = 1 if p >= 0.5 else 0
                        el_s = 900.0 - r["sl"]
                        first_calls[k][tk] = (el_s, int(call_up == y))
                        break
        for k in kinds:
            fc = first_calls[k]
            n = len(fc)
            if not n: continue
            med_el = statistics.median([v[0] for v in fc.values()])
            acc = sum(v[1] for v in fc.values()) / n * 100.0
            err = 100.0 - acc
            diffs = [fc[tk][0] - first_calls["KalshiMid"][tk][0] for tk in fc if tk in first_calls["KalshiMid"]]
            med_diff = statistics.median(diffs) if diffs else 0.0
            mean_diff = statistics.mean(diffs) if diffs else 0.0
            print(
                f"    {k:18s}: reached {n:3d}/{len(tickers)} ({n/len(tickers)*100:4.1f}%) | "
                f"med_elapsed={med_el:5.1f}s (vs Mid: med {med_diff:+5.1f}s, mean {mean_diff:+5.1f}s) | "
                f"acc={acc:5.1f}% (err {err:4.1f}%)"
            )

def eval_50day_lake_crosswarn():
    import duckdb
    con = duckdb.connect(":memory:")
    mkts = con.execute("""
        SELECT ticker, close_ts_ms/1000.0 AS close_ts, strike, lower(result) AS res
        FROM read_parquet('/workspace/boss/research/boss2/phase02/lake/kalshi_markets/**/*.parquet', hive_partitioning=true)
        WHERE ticker LIKE 'KXBTC15M%' AND strike IS NOT NULL AND strike > 10000
          AND lower(result) IN ('yes', 'no')
          AND close_ts_ms >= 1793318400000 AND close_ts_ms <= 1797638400000
        QUALIFY row_number() OVER (PARTITION BY ticker ORDER BY exchange_ts_ms DESC) = 1
        ORDER BY close_ts
    """).fetchall()
    brti_rows = con.execute("""
        SELECT CAST(exchange_ts_ms/1000 AS BIGINT) AS ts, brti
        FROM read_parquet('/workspace/boss/research/boss2/phase02/lake/brti_1s/**/*.parquet', hive_partitioning=true)
        WHERE brti IS NOT NULL AND brti > 10000
    """).fetchall()
    con.close()
    brti_map = {t: float(p) for t, p in brti_rows}
    print(f"\n=== 50-DAY 1s BRTI LAKE: NATIVE SPOT-AHEAD-OF-60s-AVG CROSS WARNING ({len(mkts)} mkts) ===", flush=True)
    base_tbl = collections.defaultdict(lambda: [0, 0, 0])
    base_fb = collections.defaultdict(lambda: [0, 0, 0])
    alerts_spot_across = []
    alerts_est70_spot_across = []
    alerts_est70_proj30 = []
    n_win = 0
    for tk, close_ts, strike, res in mkts:
        c_ts = int(round(close_ts)); o_ts = c_ts - 900
        if (o_ts + 300) not in brti_map or (o_ts - 60) not in brti_map: continue
        y = 1 if res == "yes" else 0; K = float(strike)
        arr = []; last_p = brti_map.get(o_ts - 60)
        if last_p is None: continue
        for tt in range(o_ts - 60, c_ts + 1):
            p = brti_map.get(tt)
            if p is None: p = last_p
            else: last_p = p
            arr.append(p)
        pref = [0.0] * (len(arr) + 1)
        for i, v in enumerate(arr): pref[i + 1] = pref[i] + v
        avg60 = [(pref[el + 61] - pref[el + 1]) / 60.0 for el in range(901)]
        sides = [1 if a >= K else 0 for a in avg60]
        nxt_cr = [None] * 901; l0 = l1 = None
        for el in range(900, -1, -1):
            if sides[el] == 1: nxt_cr[el] = l0; l1 = el
            else: nxt_cr[el] = l1; l0 = el
        sq = 0.0; cnt = 0
        for tt in range(o_ts - 300, o_ts, 15):
            p1, p2 = brti_map.get(tt), brti_map.get(tt + 15)
            if p1 and p2 and p1 > 0:
                r_bps = math.log(p2 / p1) * 1e4; sq += r_bps * r_bps; cnt += 15
        vol_bps = max(0.70, min(6.0, math.sqrt(sq / cnt))) if cnt >= 60 else 1.20
        n_win += 1
        fired_sa = False; fired_e70_sa = False; fired_e70_p30 = False
        est_side = None; hold_el = None; established = False
        for el in range(60, 841, 2):
            sl = 900 - el; a = avg60[el]; sp = arr[el + 60]; side = sides[el]; dist = abs(a - K)
            ph = compute_settlement_physics(a, K, sl, vol_bps, z_scale=1.05)
            p_lead = ph["p_phys"] if side == 1 else (1.0 - ph["p_phys"])
            if el % 10 == 0:
                k = (dist_bucket(dist), tl_bucket(sl), prob_bucket(p_lead))
                kf = (tl_bucket(sl), prob_bucket(p_lead))
                cr = 1 if nxt_cr[el] is not None else 0; fl = int(side != y)
                base_tbl[k][0] += 1; base_tbl[k][1] += cr; base_tbl[k][2] += fl
                base_fb[kf][0] += 1; base_fb[kf][1] += cr; base_fb[kf][2] += fl
            if p_lead >= 0.70:
                if est_side != side: est_side = side; hold_el = el; established = False
                elif hold_el is not None and (el - hold_el) >= 10: established = True
            elif not established: hold_el = None
            sum30 = pref[el + 61] - pref[el + 31]
            proj30 = (sum30 + 30.0 * sp) / 60.0
            spot_across = (dist >= 5.0) and ((sp < K) if side == 1 else (sp > K))
            sig_30 = max(2.0, sp * (vol_bps * 1e-4) * math.sqrt(30.0) * 0.5)
            proj_dist_signed = (proj30 - K) if side == 1 else (K - proj30)
            p30_cross = 0.5 * math.erfc(proj_dist_signed / (sig_30 * math.sqrt(2.0)))
            rec = {
                "ts": float(el), "sl": float(sl), "dist": dist, "p_lead": p_lead,
                "next_cross_ts": float(nxt_cr[el]) if nxt_cr[el] is not None else None,
                "leader_lost": int(side != y),
            }
            if not fired_sa and spot_across:
                alerts_spot_across.append(rec); fired_sa = True
            if established and side == est_side:
                if not fired_e70_sa and spot_across:
                    alerts_est70_spot_across.append(rec); fired_e70_sa = True
                if not fired_e70_p30 and dist >= 5.0 and p30_cross >= 0.25:
                    alerts_est70_proj30.append(rec); fired_e70_p30 = True
    print(f"Evaluated {n_win} windows with complete 1s BRTI paths:", flush=True)
    score_rule("Lake A: Native spot_across (1-14m)", alerts_spot_across, n_win, base_tbl, base_fb)
    score_rule("Lake B: Native spot_across + est>=70%", alerts_est70_spot_across, n_win, base_tbl, base_fb)
    score_rule("Lake C: Native proj30 p>=0.25 + est>=70%", alerts_est70_proj30, n_win, base_tbl, base_fb)

def main():
    t0 = time.time()
    windows, ticks, cw_map = load_all_boss_data()
    flow_conf = load_flow_confirmed()
    days = sorted({w["day"] for w in windows.values()})
    train_days = set(days[:-3]); test_days = set(days[-3:])
    train_tks = [tk for tk, w in windows.items() if w["day"] in train_days]
    test_tks = [tk for tk, w in windows.items() if w["day"] in test_days]
    enriched = precompute(windows, ticks, cw_map)
    print(f"Loaded & enriched {len(enriched)} windows ({time.time()-t0:.1f}s)", flush=True)
    train_base, train_fb = build_matched_baseline(enriched, train_tks)
    test_base, test_fb = build_matched_baseline(enriched, test_tks)
    run_rules(windows, enriched, flow_conf, train_tks, train_base, train_fb, "TRAIN Dec 13-20")
    run_rules(windows, enriched, flow_conf, test_tks, test_base, test_fb, "HELD-OUT OOS Dec 21-23")
    eval_box_rw_matched()
    eval_direction_speed(windows, enriched, test_tks, "HELD-OUT OOS Dec 21-23")
    eval_50day_lake_crosswarn()
    print(f"\nTotal time: {time.time()-t0:.1f}s", flush=True)

if __name__ == "__main__":
    main()