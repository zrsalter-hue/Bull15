# Wrangler BTC 15-Min Unified Predictor — Progress & Results (v2)

Updated: 2026-12-23 15:04 MST (America/Phoenix)

## 1. Reversal Detector v2 — Matched-Baseline Walk-Forward Results
Evaluated against an exact matched baseline stratified by `(distance-to-strike bucket, time-left bucket, leader-probability bucket)`, with two separate targets: **(a) price crosses the strike before close** and **(b) leader at alert time loses at official settlement**. All rules capped at <= 1 alert/window.

### Held-Out OOS (Dec 21–23, n=253 windows)
| Rule (max 1/win) | Alerts/win | (a) Strike Cross vs Matched Base (Lift) | Med Lead | (b) Settlement Flip vs Matched Base (Lift) |
|---|---|---|---|---|
| Wrangler v1 (erosion only) | 0.24 (60) | 55.0% vs 47.9% (+7.1pp) | 118s | 31.7% vs 32.0% (-0.4pp) |
| BOSS `cw_level>=2` (1–14m) | 0.83 (210) | 82.9% vs 73.7% (+9.1pp) | 44s | 52.4% vs 45.6% (+6.8pp) |
| BOSS `cw>=2` + est>=75% | 0.17 (43) | 76.7% vs 69.2% (+7.5pp) | 44s | 44.2% vs 44.4% (-0.2pp) |
| BTC15 Flow Confirmed (against leader) | 0.34 (86) | 60.5% vs 50.0% (+10.5pp) | 53s | 38.4% vs 31.9% (+6.4pp) |
| **Flow Confirmed (45s) + BOSS `cw>=2`** | **0.17 (44)** | **93.2% vs 73.3% (+19.9pp)** | **32s** | **61.4% vs 45.6% (+15.7pp)** |
| Flow Confirmed (20s) + BOSS `cw>=2` | 0.15 (38) | 94.7% vs 74.2% (+20.5pp) | 32s | 57.9% vs 45.9% (+12.0pp) |
| BTC15 Box `REVERSAL WATCH` (92 cp) | 0.06 | n/a | n/a | 30.4% vs 29.3% (+1.2pp) — dropped |

*Train (Dec 13–20, n=707 windows) for `Flow Confirmed (45s) + BOSS cw>=2`: 0.17/win (121), Cross 94.2% vs 77.3% (+16.9pp, 31s lead), Flip 58.7% vs 47.1% (+11.6pp).*

### 50-Day 1s BRTI Lake Validation (Oct 30–Dec 18, n=4,476 windows)
Because Kalshi settles on the rolling 60s BRTI average (~30s trailing lag behind raw 1s spot), our native `NATIVE_SPOT_ACROSS` trigger (established leader >=70% held >=10s, 60s avg still >=$5 on leader's side, raw 1s spot already across strike) achieved:
- **Alerts/win:** 0.33 (1,455 / 4,476)
- **(a) Strike Cross:** **83.0%** vs 41.6% matched baseline (**+41.4pp lift**), **39s median lead**
- **(b) Settlement Flip:** **56.8%** vs 29.1% matched baseline (**+27.7pp lift**)

## 2. Direction Speed Check (Held-Out OOS Dec 21–23, n=253 windows)
- **>= 70% confidence:**
  - KalshiMid: med **180.0s** elapsed, **77.5%** acc (22.5% err)
  - Wrangler (w=0.90): med **190.0s** (+1.0s med vs Mid), **77.5%** acc (22.5% err)
  - Wrangler (w=0.65): med **221.0s** (+14.0s vs Mid), **80.6%** acc (19.4% err)
  - BOSS: med **136.0s** (-12.0s vs Mid), **70.4%** acc (29.6% err — 7.1pp worse due to early overconfidence)
- **>= 80% confidence:**
  - KalshiMid: med **362.5s** elapsed, **84.5%** acc (15.5% err)
  - Wrangler (w=0.90): med **380.0s** (+1.0s med vs Mid), **85.3%** acc (14.7% err)
  - BOSS: med **266.5s** (-19.0s vs Mid), **81.0%** acc (19.0% err)
- **Conclusion:** No blend calls meaningfully earlier than Kalshi Mid *at equal accuracy*. Wrangler (w=0.90) matches Kalshi Mid's speed (+1s median) and matches/edges its accuracy.

## 3. Deployed v2 Shadow Engine
- Upgraded `config.py`, `feeds.py`, `reversal.py`, `engine.py` to run **Reversal Detector v2** (`FLOW_CW_CONFLUENCE` via strictly read-only BOSS sqlite + BTC15 `flow_signals.jsonl`, plus pure public-feed `NATIVE_SPOT_ACROSS` with rolling 5m spot-BRTI basis adjustment; max 1 alert/window).
- Restarted only our own process via `stop.sh` / `start.sh` (PID `972488`, Telegram **OFF**).
