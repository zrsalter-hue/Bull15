"""Settlement-aware BTC 15-minute probability model + Kalshi mid anchor.

Physics:
- Kalshi KXBTC15M settles on the arithmetic mean of the final 60 1-second CF Benchmarks BRTI prints:
    S_T = (1/60) * sum_{k=0}^{59} P_{T-k}
- When secs_left > 60:
    Effective variance time of the 60s arithmetic average under BM is:
      tau_eff = (secs_left - 60) + (60 * 61 * 121) / (6 * 60^2) = secs_left - 39.8306 s
- When 0 < secs_left <= 60:
    n_obs = 60 - m prints are already locked into the average (sum = S_obs), with m = secs_left remaining.
    Expected final average: E[S_T | F_t] = (S_obs + m * P_t) / 60
    Exact remaining variance: Var(S_T | F_t) = sigma_usd^2 * m*(m+1)*(2*m+1) / (6 * 3600)
"""
from __future__ import annotations
from collections import deque
import math
from typing import Sequence

from config import MODEL_CFG


def _norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def _clamp(p: float, eps: float = 0.005) -> float:
    if p < eps:
        return eps
    if p > 1.0 - eps:
        return 1.0 - eps
    return p


def _logit(p: float, eps: float = 0.005) -> float:
    p = _clamp(p, eps)
    return math.log(p / (1.0 - p))


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


class RollingVol:
    """Multi-scale realized volatility estimator in bps/sqrt(s).

    Uses 15s-bar log returns over a fast (3m) and slow (15m) window, so it is immune to
    1s microstructure bounce, duplicate ticks, or 2s polling cadence.
    If is_sma60=True (e.g., Kalshi live_data 60s BRTI average), uses 60s-bar returns
    with the exact Bartlett variance factor sqrt(3/2) for a 60s moving average.
    """

    def __init__(self, cfg: dict | None = None, is_sma60: bool = False):
        c = cfg or MODEL_CFG
        self.is_sma60 = is_sma60
        self.bar_s = 60.0 if is_sma60 else 15.0
        self.sma_scale = math.sqrt(1.5) if is_sma60 else 1.0
        self.fast_bars = 5 if is_sma60 else 12      # 5m (sma60) or 3m (raw)
        self.slow_bars = 20 if is_sma60 else 60     # 20m (sma60) or 15m (raw)
        self.w_fast = float(c["vol_fast_weight"])
        self.floor_v = max(0.65, float(c["vol_floor_bps_sqrt_s"]))
        self.cap_v = float(c["vol_cap_bps_sqrt_s"])
        self._last_bar_t: float | None = None
        self._last_bar_p: float | None = None
        self._rets: deque[tuple[float, float]] = deque(maxlen=self.slow_bars)  # (sq_bps, dt)
        self._cached = 1.20

    def update(self, ts: float, price: float) -> float:
        if price <= 0:
            return self._cached
        if self._last_bar_t is None or self._last_bar_p is None:
            self._last_bar_t = ts
            self._last_bar_p = price
            return self._cached
        dt = ts - self._last_bar_t
        if dt < 0:
            self._last_bar_t = ts
            self._last_bar_p = price
            return self._cached
        if dt < self.bar_s:
            return self._cached

        if dt <= self.bar_s * 6.0:
            r_bps = math.log(price / self._last_bar_p) * 1e4
            lim = 60.0 * math.sqrt(dt)
            if r_bps > lim:
                r_bps = lim
            elif r_bps < -lim:
                r_bps = -lim
            self._rets.append((r_bps * r_bps, dt))
            self._recompute()
        self._last_bar_t = ts
        self._last_bar_p = price
        return self._cached

    def _recompute(self) -> None:
        if not self._rets:
            self._cached = 1.20
            return
        slow_sq = sum(x[0] for x in self._rets)
        slow_dt = sum(x[1] for x in self._rets)
        v_slow = math.sqrt(slow_sq / slow_dt) * self.sma_scale if slow_dt > 0 else 1.20

        n_fast = min(len(self._rets), self.fast_bars)
        fast_slice = list(self._rets)[-n_fast:]
        fast_sq = sum(x[0] for x in fast_slice)
        fast_dt = sum(x[1] for x in fast_slice)
        v_fast = math.sqrt(fast_sq / fast_dt) * self.sma_scale if fast_dt > 0 else v_slow

        # Shrink early warm-up toward prior 1.20 bps/sqrt(s)
        n_obs = len(self._rets)
        prior_w = max(0.0, 1.0 - n_obs / float(self.fast_bars))
        raw_v = self.w_fast * v_fast + (1.0 - self.w_fast) * v_slow
        vol = (1.0 - prior_w) * raw_v + prior_w * 1.20
        self._cached = max(self.floor_v, min(self.cap_v, vol))

    def value(self) -> float:
        return self._cached


def compute_settlement_physics(
    price: float,
    strike: float,
    secs_left: float,
    vol_bps: float,
    final60_sum: float | None = None,
    final60_n: int = 0,
    final60_prices: Sequence[float] | None = None,
    z_scale: float = 1.05,
    eps: float = 0.005,
) -> dict:
    """Exact settlement-aware probability P(S_T >= strike)."""
    sl = max(0.5, float(secs_left))
    sigma_usd = price * (vol_bps * 1e-4)  # $/sqrt(s)

    if sl <= 60.0 and (final60_n > 0 or final60_prices):
        if final60_sum is not None and final60_n > 0:
            n_obs = min(final60_n, 60)
            obs_sum = final60_sum
        else:
            n_obs = min(len(final60_prices), max(0, int(round(60.0 - sl))))
            obs_sum = sum(final60_prices[-n_obs:]) if n_obs > 0 else 0.0
        if n_obs > 0:
            m = max(0.0, 60.0 - n_obs)
            exp_avg = (obs_sum + m * price) / 60.0
            if m <= 0.5:
                z = 12.0 if exp_avg >= strike else -12.0
                rem_sd = 0.01
            else:
                var_mult = (m * (m + 1.0) * (2.0 * m + 1.0)) / (6.0 * 3600.0)
                rem_sd = max(0.05, sigma_usd * math.sqrt(var_mult))
                z = (exp_avg - strike) / (rem_sd * z_scale)
            return {
                "p_phys": _clamp(_norm_cdf(z), eps),
                "z": z,
                "exp_settle_avg": exp_avg,
                "rem_sd_usd": rem_sd,
                "in_final_60s": True,
                "n_locked_60s": n_obs,
            }

    if sl > 60.0:
        tau_eff = (sl - 60.0) + (60.0 * 61.0 * 121.0) / (6.0 * 3600.0)
    else:
        tau_eff = max(0.25, (sl * (sl + 1.0) * (2.0 * sl + 1.0)) / (6.0 * 3600.0))

    rem_sd = max(0.05, sigma_usd * math.sqrt(tau_eff))
    z = (price - strike) / (rem_sd * z_scale)
    return {
        "p_phys": _clamp(_norm_cdf(z), eps),
        "z": z,
        "exp_settle_avg": price,
        "rem_sd_usd": rem_sd,
        "in_final_60s": sl <= 60.0,
        "n_locked_60s": 0,
    }


def kalshi_mid_and_spread(yes_bid: float | None, yes_ask: float | None) -> tuple[float | None, float | None]:
    if yes_bid is None or yes_ask is None:
        return None, None
    yb, ya = float(yes_bid), float(yes_ask)
    if yb > 1.5 or ya > 1.5:
        yb /= 100.0
        ya /= 100.0
    if yb <= 0.0 or ya >= 1.0 or yb >= ya:
        return None, None
    return 0.5 * (yb + ya), (ya - yb)


def predict_tick(
    price: float,
    strike: float,
    secs_left: float,
    vol_bps: float,
    yes_bid: float | None = None,
    yes_ask: float | None = None,
    final60_sum: float | None = None,
    final60_n: int = 0,
    final60_prices: Sequence[float] | None = None,
    cfg: dict | None = None,
) -> dict:
    """Compute unified P(UP), call, confidence tier, and diagnostics for one tick."""
    c = cfg or MODEL_CFG
    eps = float(c["prob_clip"])
    phys = compute_settlement_physics(
        price=price,
        strike=strike,
        secs_left=secs_left,
        vol_bps=vol_bps,
        final60_sum=final60_sum,
        final60_n=final60_n,
        final60_prices=final60_prices,
        z_scale=float(c["z_scale"]),
        eps=eps,
    )
    p_phys = phys["p_phys"]
    p_mkt, spread = kalshi_mid_and_spread(yes_bid, yes_ask)

    if p_mkt is None or spread is None:
        w_mkt = 0.0
        p_unified = p_phys
    else:
        if secs_left <= 60.0:
            w_mkt = float(c["mkt_weight_final_60s"])
        elif spread <= 0.03:
            w_mkt = float(c["mkt_weight_tight"])
        elif spread <= 0.08:
            w_mkt = float(c["mkt_weight_wide"])
        else:
            w_mkt = float(c["mkt_weight_very_wide"])
        p_unified = _clamp(
            _sigmoid(w_mkt * _logit(p_mkt, eps) + (1.0 - w_mkt) * _logit(p_phys, eps)),
            eps,
        )

    call = "UP" if p_unified >= 0.5 else "DOWN"
    p_leader = p_unified if call == "UP" else (1.0 - p_unified)
    if p_leader >= 0.85:
        tier = "LOCK"
    elif p_leader >= 0.72:
        tier = "STRONG"
    elif p_leader >= 0.60:
        tier = "LEAN"
    else:
        tier = "COINFLIP"

    return {
        "p_up": p_unified,
        "p_phys": p_phys,
        "p_mkt": p_mkt,
        "spread": spread,
        "w_mkt": w_mkt,
        "z": phys["z"],
        "vol_bps": vol_bps,
        "exp_settle_avg": phys["exp_settle_avg"],
        "rem_sd_usd": phys["rem_sd_usd"],
        "in_final_60s": phys["in_final_60s"],
        "n_locked_60s": phys["n_locked_60s"],
        "call": call,
        "p_leader": p_leader,
        "tier": tier,
    }
