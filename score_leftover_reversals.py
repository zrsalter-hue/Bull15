#!/usr/bin/env python3
"""Score leftover reversal signals:
1. BTC15 box REVERSAL WATCH (box_outcomes.jsonl)
2. BTC15 predict v2 p_reversal (predict_predictions_v2.jsonl)
3. BOSS terminal_settlement p_term_reversal (terminal_settlement.sqlite)
"""
import json, sqlite3, collections, statistics, sys
sys.path.insert(0, '/workspace/wrangler-btc-inventory')
import common

OUT = common.OUT
boss_p = {tk: common.Path(rows) for tk, rows in common.boss_paths().items()}

def summarize_first_trigger(events, label):
    """events: list of (ticker, ts, secs_left, leader_lost, crossed_later, lead_to_cross)"""
    n = len(events)
    if not n:
        print(f"  {label}: n=0")
        return
    lost = sum(1 for e in events if e[3])
    fa = n - lost
    crosses = [e for e in events if e[4] is not None]
    crossed = sum(1 for e in crosses if e[4])
    leads = [e[5] for e in events if e[5] is not None]
    sl_med = statistics.median([e[2] for e in events if e[2] is not None]) if any(e[2] is not None for e in events) else None
    lead_med = statistics.median(leads) if leads else None
    print(f"  {label}: fired_windows={n} | leader_lost={lost}/{n} ({lost/n*100:.1f}%) | false_alarm={fa/n*100:.1f}% | "
          f"med_secs_left={sl_med:.0f}s" + (f" | crossed_later={crossed}/{len(crosses)} ({crossed/len(crosses)*100:.1f}%) med_lead={lead_med:.0f}s" if crosses else ""))

# ==============================================================================
# 1. BTC15 box REVERSAL WATCH
# ==============================================================================
print("=== 1. BTC15 BOX REVERSAL WATCH ===")
box_path = '/workspace/btc15-screener-data/box_outcomes.jsonl'
box_sessions = 0
state_counts = collections.Counter()
cp_stats = collections.defaultdict(lambda: [0, 0, 0, 0])  # rw_n, rw_lost, other_n, other_lost
first_rw = []
for line in open(box_path):
    try:
        r = json.loads(line)
    except Exception:
        continue
    off = r.get('official')
    if off not in ('YES', 'NO'):
        continue
    y = 1 if off == 'YES' else 0
    box_sessions += 1
    cps = r.get('checkpoints') or {}
    # checkpoints are keyed by elapsed seconds (e.g., '300', '420', ...)
    found_rw = False
    for k in sorted(cps.keys(), key=lambda x: int(x)):
        v = cps[k]
        st = v.get('state') or 'NONE'
        state_counts[st] += 1
        if st == 'DATA INVALID':
            continue
        # leader determined by p_cal >= 0.5 (or yes_mid >= 0.5 if p_cal missing)
        p = v.get('p_cal') if v.get('p_cal') is not None else v.get('yes_mid')
        if p is None:
            continue
        leader = 1 if p >= 0.5 else 0
        lost = int(leader != y)
        el = int(k)
        if 'REVERSAL' in st.upper():
            cp_stats[el][0] += 1
            cp_stats[el][1] += lost
            if not found_rw:
                found_rw = True
                first_rw.append((r.get('session_id'), r.get('close_t'), 900 - el, lost, None, None))
        else:
            cp_stats[el][2] += 1
            cp_stats[el][3] += lost

print(f"Box sessions with official outcome: {box_sessions}")
print(f"Checkpoint states: {state_counts.most_common(12)}")
summarize_first_trigger(first_rw, "First REVERSAL WATCH checkpoint per window")
for el in sorted(cp_stats):
    rn, rl, on, ol = cp_stats[el]
    r_pct = f"{rl/rn*100:.1f}%" if rn else "n/a"
    o_pct = f"{ol/on*100:.1f}%" if on else "n/a"
    print(f"  elapsed {el//60:2d}m: RW={rn:4d} (leader_lost {r_pct:>6s}) vs non-RW={on:4d} (leader_lost {o_pct:>6s})")

# ==============================================================================
# 2. BTC15 predict v2 p_reversal
# ==============================================================================
print("\n=== 2. BTC15 PREDICT V2 p_reversal ===")
v2_path = '/workspace/btc15-screener-data/predict_predictions_v2.jsonl'
v2_out = {}
for line in open('/workspace/btc15-screener-data/predict_outcomes.jsonl'):
    try:
        r = json.loads(line)
    except Exception:
        continue
    if r.get('official') in ('yes', 'no'):
        v2_out[r['ticker']] = 1 if r['official'] == 'yes' else 0

v2_by_tk = collections.defaultdict(list)
for line in open(v2_path):
    try:
        r = json.loads(line)
    except Exception:
        continue
    tk = r.get('ticker')
    if tk not in v2_out:
        continue
    pr = r.get('p_reversal')
    el = r.get('elapsed_min')
    px = r.get('price')
    st = r.get('strike')
    t = r.get('t')
    if None in (pr, el, px, st, t):
        continue
    v2_by_tk[tk].append((t, el, px, st, pr, r.get('p_up')))

print(f"Predict v2 windows with official outcome: {len(v2_by_tk)}")
for thresh in (0.20, 0.25, 0.30, 0.35, 0.40, 0.45):
    events = []
    for tk, rows in v2_by_tk.items():
        y = v2_out[tk]
        rows.sort(key=lambda x: x[0])
        for idx, (t, el, px, st, pr, pup) in enumerate(rows):
            if el < 1.0 or el > 14.0:
                continue
            if pr >= thresh:
                leader = 1 if px >= st else 0
                lost = int(leader != y)
                # check if price crossed strike later in v2 rows
                crossed = False
                lead = None
                for t2, el2, px2, st2, _, _ in rows[idx+1:]:
                    if (px2 >= st2) != (leader == 1):
                        crossed = True
                        lead = t2 - t
                        break
                events.append((tk, t, (15.0 - el) * 60.0, lost, crossed, lead))
                break
    summarize_first_trigger(events, f"v2 p_reversal >= {thresh:.2f} (1-14m)")

# Checkpoint comparison for v2 p_reversal >= 0.35
print("  v2 p_reversal >= 0.35 checkpoint comparison (on vs off):")
for m in (3, 5, 7, 9, 11, 13):
    on_n = on_l = off_n = off_l = 0
    for tk, rows in v2_by_tk.items():
        y = v2_out[tk]
        snap = None
        for r in rows:
            if m <= r[1] < m + 0.5:
                snap = r
                break
        if not snap:
            continue
        leader = 1 if snap[2] >= snap[3] else 0
        lost = int(leader != y)
        if snap[4] >= 0.35:
            on_n += 1; on_l += lost
        else:
            off_n += 1; off_l += lost
    if on_n and off_n:
        print(f"    {m:2d}m: on={on_n:3d} ({on_l/on_n*100:4.1f}%) vs off={off_n:3d} ({off_l/off_n*100:4.1f}%)")

# ==============================================================================
# 3. BOSS terminal_settlement p_term_reversal
# ==============================================================================
print("\n=== 3. BOSS TERMINAL_SETTLEMENT p_term_reversal ===")
c = sqlite3.connect('file:/workspace/boss/research/terminal_settlement/terminal_settlement.sqlite?mode=ro', uri=True)
ev = {t: y for t, y in c.execute("select ticker, y_up from session_evaluations where y_up is not null")}
ts_by_tk = collections.defaultdict(list)
for tk, ts, sl, brti, strike, ptr, p_mkt in c.execute(
    "select ticker, ts, secs_left, brti, strike, p_term_reversal, p_market from live_predictions order by ts"
):
    if tk not in ev or None in (sl, brti, strike, ptr):
        continue
    ts_by_tk[tk].append((ts, sl, brti, strike, ptr, p_mkt))

print(f"Terminal settlement windows with official outcome: {len(ts_by_tk)}")
for thresh in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40):
    events = []
    for tk, rows in ts_by_tk.items():
        y = ev[tk]
        for idx, (ts, sl, brti, strike, ptr, p_mkt) in enumerate(rows):
            if sl > 840 or sl < 60:
                continue
            if ptr >= thresh:
                leader = 1 if brti >= strike else 0
                lost = int(leader != y)
                crossed = False
                lead = None
                for ts2, sl2, b2, s2, _, _ in rows[idx+1:]:
                    if (b2 >= s2) != (leader == 1):
                        crossed = True
                        lead = ts2 - ts
                        break
                events.append((tk, ts, sl, lost, crossed, lead))
                break
    summarize_first_trigger(events, f"p_term_reversal >= {thresh:.2f} (1-14m)")

# Checkpoint comparison for p_term_reversal >= 0.30 and >= 0.35
for thresh in (0.30, 0.35):
    print(f"  p_term_reversal >= {thresh:.2f} checkpoint comparison (on vs off):")
    for m in (3, 5, 7, 9, 11, 13):
        target_sl = (15 - m) * 60
        on_n = on_l = off_n = off_l = 0
        for tk, rows in ts_by_tk.items():
            y = ev[tk]
            snap = None
            for r in rows:
                if target_sl - 30 < r[1] <= target_sl:
                    snap = r
                    break
            if not snap:
                continue
            leader = 1 if snap[2] >= snap[3] else 0
            lost = int(leader != y)
            if snap[4] >= thresh:
                on_n += 1; on_l += lost
            else:
                off_n += 1; off_l += lost
        if on_n and off_n:
            print(f"    {m:2d}m: on={on_n:3d} ({on_l/on_n*100:4.1f}%) vs off={off_n:3d} ({off_l/off_n*100:4.1f}%)")
