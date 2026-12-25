#!/usr/bin/env python3
import bisect, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_reversal_and_speed as ev

windows, ticks, cw_map = ev.load_all_boss_data()
flow_conf = ev.load_flow_confirmed()
days = sorted({w["day"] for w in windows.values()})
train_tks = [tk for tk, w in windows.items() if w["day"] in set(days[:-3])]
test_tks = [tk for tk, w in windows.items() if w["day"] in set(days[-3:])]
enriched = ev.precompute(windows, ticks, cw_map)
train_base, train_fb = ev.build_matched_baseline(enriched, train_tks)
test_base, test_fb = ev.build_matched_baseline(enriched, test_tks)

def eval_combo(tickers, base_tbl, base_fb, label):
    print(f"\n=== WRANGLER V2 CANDIDATES: {label} (n={len(tickers)}w) ===")
    for lookback_s in (0, 20, 45):
        alerts = []
        for tk in tickers:
            rows = enriched.get(tk) or []
            confs = flow_conf.get(tk) or []
            if not rows or not confs: continue
            c_idx = 0
            recent_conf_dir = None
            recent_conf_ts = -1e18
            for r in rows:
                ts = r["ts"]
                while c_idx < len(confs) and confs[c_idx][0] <= ts:
                    recent_conf_ts = confs[c_idx][0]
                    recent_conf_dir = 1 if confs[c_idx][2] else 0
                    c_idx += 1
                if not (60 <= r["sl"] <= 840): continue
                if r["cw_lv"] >= 2 and (ts - recent_conf_ts) <= max(5.0, float(lookback_s)):
                    if recent_conf_dir is not None and recent_conf_dir != r["side"]:
                        alerts.append(r); break
        ev.score_rule(f"FlowConf(lb={lookback_s:2d}s) + BOSS cw>=2", alerts, len(tickers), base_tbl, base_fb)

    # Also test: FlowConf(lb=30s) + cw>=2  OR  cw>=3 + est>=70%
    alerts_u = []
    for tk in tickers:
        rows = enriched.get(tk) or []
        confs = flow_conf.get(tk) or []
        c_idx = 0; recent_conf_dir = None; recent_conf_ts = -1e18
        est_side = None; hold_t = None; established = False
        for r in rows:
            ts = r["ts"]
            while c_idx < len(confs) and confs[c_idx][0] <= ts:
                recent_conf_ts = confs[c_idx][0]
                recent_conf_dir = 1 if confs[c_idx][2] else 0
                c_idx += 1
            if r["p_lead"] >= 0.70:
                if est_side != r["side"]:
                    est_side = r["side"]; hold_t = ts; established = False
                elif hold_t is not None and (ts - hold_t) >= 10.0:
                    established = True
            elif not established:
                hold_t = None
            if not (60 <= r["sl"] <= 840): continue
            trig_a = (r["cw_lv"] >= 2 and (ts - recent_conf_ts) <= 30.0 and recent_conf_dir is not None and recent_conf_dir != r["side"])
            trig_b = (established and r["side"] == est_side and r["cw_lv"] >= 3)
            if trig_a or trig_b:
                alerts_u.append(r); break
    ev.score_rule("Union: (FlowConf30+cw>=2) OR (cw>=3+est70)", alerts_u, len(tickers), base_tbl, base_fb)

eval_combo(train_tks, train_base, train_fb, "TRAIN Dec 13-20")
eval_combo(test_tks, test_base, test_fb, "HELD-OUT OOS Dec 21-23")
