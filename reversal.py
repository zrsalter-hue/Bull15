"""Early Reversal Detector v2 (matched-baseline validated).

Combines two out-of-sample validated triggers (capped at <= 1 alert per 15-min window):
1. FLOW_CW_CONFLUENCE: BOSS cross-warning (cw_level >= 2) + BTC15 confirmed flow reversal/squeeze
   against the current leader within 45s.
   - Held-out OOS (Dec 21-23): 0.17 alerts/win, 93.2% strike cross (+19.9pp vs matched baseline,
     32s median lead), 61.4% settlement flip (+15.7pp vs matched baseline).
2. NATIVE_SPOT_ACROSS: Pure public-feed physics — established leader (>= 70% held >= 10s),
   Kalshi 60s BRTI average still >= $5 on leader's side, AND basis-adjusted raw 1s spot has
   already crossed the strike against the leader (exploiting the ~30s trailing-average lag).
   - 50-day 1s BRTI lake (4,476 windows): 0.33 alerts/win, 83.0% strike cross (+41.4pp vs matched
     baseline, 39s median lead), 56.8% settlement flip (+27.7pp vs matched baseline).
"""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass, field
import statistics

from config import REVERSAL_CFG


@dataclass
class ReversalTracker:
    ticker: str
    cfg: dict = field(default_factory=lambda: dict(REVERSAL_CFG))
    # Established leader tracking
    peak_side: str | None = None
    peak_prob: float = 0.5
    hold_start_ts: float | None = None
    established: bool = False
    # Rolling (spot - brti) basis samples to align Coinbase/Binance spot to CF BRTI
    basis_q: deque = field(default_factory=lambda: deque(maxlen=180))
    # Alert state
    alerts_fired: int = 0
    last_alert_ts: float = -1e18

    def update(
        self,
        ts: float,
        price: float,
        strike: float,
        secs_left: float,
        p_up: float,
        p_mkt: float | None = None,
        vol_bps: float = 1.2,
        spot: float | None = None,
        cw_level: int = 0,
        flow_conf: dict | None = None,
    ) -> dict | None:
        """Evaluate one 1s tick. Returns alert dict if triggered (max 1/window), else None."""
        c = self.cfg
        if spot is not None and price > 0:
            self.basis_q.append(spot - price)

        cur_side = "UP" if price >= strike else "DOWN"
        cur_p_side = p_up if cur_side == "UP" else (1.0 - p_up)
        dist_usd = abs(price - strike)

        # Track established leader for Native Spot-Across trigger
        est_min = float(c.get("est_prob_min", 0.70))
        if cur_p_side >= est_min:
            if self.peak_side != cur_side:
                if not self.established or cur_p_side >= est_min + 0.05:
                    self.peak_side = cur_side
                    self.peak_prob = cur_p_side
                    self.hold_start_ts = ts
                    self.established = False
            else:
                if cur_p_side > self.peak_prob:
                    self.peak_prob = cur_p_side
                if self.hold_start_ts is not None and (ts - self.hold_start_ts) >= float(c.get("est_hold_s", 10.0)):
                    self.established = True
        else:
            if not self.established:
                self.hold_start_ts = None

        # Global gates
        if secs_left < float(c.get("min_secs_left", 60.0)) or secs_left > float(c.get("max_secs_left", 840.0)):
            return None
        if self.alerts_fired >= int(c.get("max_alerts_per_window", 1)):
            return None
        if (ts - self.last_alert_ts) < float(c.get("cooldown_s", 120.0)):
            return None

        threat_side = "DOWN" if cur_side == "UP" else "UP"
        trigger_type = None
        reason = None

        # Trigger 1: BOSS cw_level >= 2 + BTC15 Flow Confirmed against current leader
        if cw_level >= int(c.get("cw_min_level", 2)) and flow_conf is not None:
            flow_side = "UP" if flow_conf.get("dir_up") else "DOWN"
            if flow_side != cur_side:
                trigger_type = "FLOW_CW_CONFLUENCE"
                reason = (
                    f"[FLOW+CW] BOSS cw_level={cw_level} + confirmed {flow_conf.get('pattern')} "
                    f"against {cur_side} leader ({cur_p_side*100:.0f}%, dist ${dist_usd:.1f})"
                )

        # Trigger 2: Native Spot-Ahead-of-60s-BRTI-Average (requires established leader >= 70%)
        if trigger_type is None and self.established and self.peak_side == cur_side and spot is not None:
            if dist_usd >= float(c.get("min_avg_dist_usd", 5.0)) and len(self.basis_q) >= 15:
                basis = statistics.median(self.basis_q)
                spot_adj = spot - basis
                spot_across = (spot_adj < strike) if cur_side == "UP" else (spot_adj > strike)
                if spot_across:
                    trigger_type = "NATIVE_SPOT_ACROSS"
                    reason = (
                        f"[SPOT_ACROSS] Raw spot (adj ${spot_adj:.1f}) already crossed strike ${strike:.1f} "
                        f"while 60s BRTI avg lags ${dist_usd:.1f} on {cur_side} side (peak {self.peak_prob*100:.0f}%)"
                    )

        if trigger_type is None:
            return None

        self.alerts_fired += 1
        self.last_alert_ts = ts
        return {
            "ticker": self.ticker,
            "ts": ts,
            "secs_left": secs_left,
            "leader_side": cur_side,
            "threat_side": threat_side,
            "peak_prob": round(max(self.peak_prob, cur_p_side), 4),
            "cur_leader_prob": round(cur_p_side, 4),
            "prob_drop": round(max(0.0, self.peak_prob - cur_p_side), 4),
            "mkt_drop": None,
            "dist_usd": round(dist_usd, 2),
            "vel_toward_z": float(cw_level),
            "ttc_s": 30.0,
            "p_rev_baseline": round(1.0 - cur_p_side, 4),
            "trigger_type": trigger_type,
            "reason": reason,
        }
