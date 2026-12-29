"""Strictly causal Trader Vic (Strict Trendline + 2B + 1-2-3) detector."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np
import pandas as pd

from trader_vic.config import StrategyMode, TraderVicConfig
from trader_vic.indicators import (
    CausalPivotTracker,
    compute_causal_percentile_rank,
    compute_ema,
    compute_rolling_sma,
    compute_wilder_atr,
    validate_ohlcv,
)
from trader_vic.trendline import (
    compute_strict_downtrend_line,
    compute_strict_uptrend_line,
)
from trader_vic.types import Pivot, SignalEvent, SignalOutput, StrictTrendline

_STATE_IDLE = 0
_STATE_BROKEN = 1
_STATE_TESTED = 2
_STATE_FIRED = 3


@dataclass
class _ReversalMachine:
    """Internal state for one direction of the 1-2-3 reversal state machine."""

    state: int = _STATE_IDLE
    extreme_idx: int = -1
    extreme_price: float = 0.0
    break_idx: int = -1
    counter_idx: int = -1
    counter_price: float = 0.0
    cond2_idx: int = -1
    cond2_price: float = 0.0
    cond3_level: float = 0.0

    def reset(self) -> None:
        self.state = _STATE_IDLE
        self.extreme_idx = -1
        self.extreme_price = 0.0
        self.break_idx = -1
        self.counter_idx = -1
        self.counter_price = 0.0
        self.cond2_idx = -1
        self.cond2_price = 0.0
        self.cond3_level = 0.0


@dataclass(frozen=True)
class _RawSignal:
    direction: int
    signal_type: str
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_dist: float
    meta: dict[str, Any]


class TraderVicStrategy:
    """Standalone, engine-agnostic Trader Vic strategy module.

    Guarantees strict causality (zero lookahead): bar ``t`` outputs depend
    exclusively on OHLC bars ``[0, t]``.
    """

    def __init__(self, config: TraderVicConfig | None = None) -> None:
        self.config = config if config is not None else TraderVicConfig()

    def generate_signals(self, df: pd.DataFrame) -> SignalOutput:
        """Run bar-by-bar causal detection and return aligned signals & events."""
        norm = validate_ohlcv(df)
        cfg = self.config

        highs = norm["high"].to_numpy(dtype=np.float64)
        lows = norm["low"].to_numpy(dtype=np.float64)
        closes = norm["close"].to_numpy(dtype=np.float64)
        index = norm.index
        n = len(norm)

        atr = compute_wilder_atr(highs, lows, closes, cfg.atr_period)

        # Optional Filter B: causal trend extension (EMA distance in ATR + causal quantile)
        up_ext_atr: np.ndarray | None = None
        dn_ext_atr: np.ndarray | None = None
        up_ext_q: np.ndarray | None = None
        dn_ext_q: np.ndarray | None = None
        if cfg.trend_ext_ema_period > 0:
            ext_ema = compute_ema(closes, cfg.trend_ext_ema_period)
            up_ext_atr = np.full(n, np.nan, dtype=np.float64)
            dn_ext_atr = np.full(n, np.nan, dtype=np.float64)
            valid_ext = np.isfinite(ext_ema) & np.isfinite(atr) & (atr > 0.0)
            up_ext_atr[valid_ext] = (highs[valid_ext] - ext_ema[valid_ext]) / atr[valid_ext]
            dn_ext_atr[valid_ext] = (ext_ema[valid_ext] - lows[valid_ext]) / atr[valid_ext]
            if cfg.min_trend_ext_quantile > 0.0:
                up_ext_q = compute_causal_percentile_rank(up_ext_atr, cfg.trend_ext_lookback)
                dn_ext_q = compute_causal_percentile_rank(dn_ext_atr, cfg.trend_ext_lookback)

        # Optional Filter C / V2: causal volume SMA for 2B volume check
        volumes: np.ndarray | None = None
        vol_sma: np.ndarray | None = None
        if cfg.min_2b_vol_ratio > 0.0 or cfg.max_2b_vol_ratio > 0.0:
            if "volume" not in norm.columns:
                raise ValueError(
                    "min_2b_vol_ratio/max_2b_vol_ratio > 0 requires a 'volume' column in OHLCV DataFrame"
                )
            volumes = norm["volume"].to_numpy(dtype=np.float64)
            if not np.all(np.isfinite(volumes)) or np.any(volumes < 0.0):
                raise ValueError(
                    "Column 'volume' must be finite and >= 0 when volume ratio filters are enabled"
                )
            vol_sma = compute_rolling_sma(volumes, cfg.vol_ma_period)

        # Optional Filter D: causal macro regime EMA
        regime_ema: np.ndarray | None = (
            compute_ema(closes, cfg.regime_ema_period) if cfg.regime_ema_period > 0 else None
        )

        # Optional Filter E: external Wall Street cross-asset macro gate
        macro_regimes: np.ndarray | None = None
        if cfg.use_macro_regime_gate:
            if "macro_regime" not in norm.columns:
                raise ValueError(
                    "use_macro_regime_gate=True requires a 'macro_regime' column in OHLCV DataFrame"
                )
            macro_regimes = norm["macro_regime"].to_numpy(dtype=object)
            valid_regs = {"RISK_ON", "RISK_OFF", "NEUTRAL"}
            bad_vals = {
                str(v) for v in np.unique(macro_regimes) if str(v) and str(v) not in valid_regs
            }
            if bad_vals:
                raise ValueError(
                    f"Invalid macro_regime value(s): {sorted(bad_vals)}; "
                    f"expected subset of {sorted(valid_regs)}"
                )

        tracker = CausalPivotTracker(
            pivot_left=cfg.pivot_left,
            pivot_right=cfg.pivot_right,
            min_pivot_swing_atr=cfg.min_pivot_swing_atr,
        )

        # Output arrays aligned with input index
        sig_dir = np.zeros(n, dtype=np.int8)
        sig_type = np.full(n, "", dtype=object)
        sig_action = np.full(n, "", dtype=object)
        sig_weight = np.zeros(n, dtype=np.float64)
        sig_sl = np.full(n, np.nan, dtype=np.float64)
        sig_tp = np.full(n, np.nan, dtype=np.float64)
        sig_risk = np.full(n, np.nan, dtype=np.float64)
        uptrend_tl_arr = np.full(n, np.nan, dtype=np.float64)
        downtrend_tl_arr = np.full(n, np.nan, dtype=np.float64)
        dist_up_arr = np.full(n, np.nan, dtype=np.float64)
        dist_down_arr = np.full(n, np.nan, dtype=np.float64)
        bear_state_arr = np.zeros(n, dtype=np.int8)
        bull_state_arr = np.zeros(n, dtype=np.int8)
        raw_2b_arr = np.zeros(n, dtype=np.int8)
        raw_123_arr = np.zeros(n, dtype=np.int8)

        events: list[SignalEvent] = []
        fire_count_2b_high: dict[int, int] = {}
        last_fire_2b_high: dict[int, int] = {}
        fire_count_2b_low: dict[int, int] = {}
        last_fire_2b_low: dict[int, int] = {}
        consumed_123_peaks: set[int] = set()
        consumed_123_troughs: set[int] = set()

        bear_m = _ReversalMachine()
        bull_m = _ReversalMachine()

        active_probe_dir = 0
        active_probe_bar = -1

        for t in range(n):
            cur_atr = float(atr[t])
            new_major = tracker.update(t, highs, lows, cur_atr)

            if not math.isfinite(cur_atr) or cur_atr <= 0.0:
                continue

            if active_probe_dir != 0 and (t - active_probe_bar) > cfg.max_123_bars:
                active_probe_dir = 0
                active_probe_bar = -1

            up_tl, down_tl = self._active_trendlines(t, highs, lows, tracker)
            if up_tl is not None:
                uv = up_tl.value_at(t)
                uptrend_tl_arr[t] = uv
                dist_up_arr[t] = (float(closes[t]) - uv) / cur_atr
            if down_tl is not None:
                dv = down_tl.value_at(t)
                downtrend_tl_arr[t] = dv
                dist_down_arr[t] = (float(closes[t]) - dv) / cur_atr

            new_highs = [p for p in new_major if p.kind == "HIGH"]
            new_lows = [p for p in new_major if p.kind == "LOW"]

            # 1) Raw 2B detection (bearish & bullish)
            bear_2b = self._detect_bearish_2b(
                t=t,
                highs=highs,
                lows=lows,
                closes=closes,
                cur_atr=cur_atr,
                tracker=tracker,
                fire_count=fire_count_2b_high,
                last_fire_bar=last_fire_2b_high,
                volumes=volumes,
                vol_sma=vol_sma,
                up_ext_atr=up_ext_atr,
                up_ext_q=up_ext_q,
                regime_ema=regime_ema,
                macro_regimes=macro_regimes,
            )
            bull_2b = self._detect_bullish_2b(
                t=t,
                highs=highs,
                lows=lows,
                closes=closes,
                cur_atr=cur_atr,
                tracker=tracker,
                fire_count=fire_count_2b_low,
                last_fire_bar=last_fire_2b_low,
                volumes=volumes,
                vol_sma=vol_sma,
                dn_ext_atr=dn_ext_atr,
                dn_ext_q=dn_ext_q,
                regime_ema=regime_ema,
                macro_regimes=macro_regimes,
            )

            # 2) Raw 1-2-3 state machines (bearish & bullish)
            bear_123, bear_fired = self._step_bearish_123(
                t=t,
                m=bear_m,
                highs=highs,
                lows=lows,
                closes=closes,
                cur_atr=cur_atr,
                up_tl=up_tl,
                new_highs=new_highs,
                consumed_peaks=consumed_123_peaks,
                tracker=tracker,
                up_ext_atr=up_ext_atr,
                up_ext_q=up_ext_q,
                regime_ema=regime_ema,
                macro_regimes=macro_regimes,
            )
            bull_123, bull_fired = self._step_bullish_123(
                t=t,
                m=bull_m,
                highs=highs,
                lows=lows,
                closes=closes,
                cur_atr=cur_atr,
                down_tl=down_tl,
                new_lows=new_lows,
                consumed_troughs=consumed_123_troughs,
                tracker=tracker,
                dn_ext_atr=dn_ext_atr,
                dn_ext_q=dn_ext_q,
                regime_ema=regime_ema,
                macro_regimes=macro_regimes,
            )

            bear_state_arr[t] = _STATE_FIRED if bear_fired else bear_m.state
            bull_state_arr[t] = _STATE_FIRED if bull_fired else bull_m.state

            # Record raw diagnostics (deterministic conflict note if both directions fire)
            if bear_2b is not None and bull_2b is None:
                raw_2b_arr[t] = -1
            elif bull_2b is not None and bear_2b is None:
                raw_2b_arr[t] = 1

            if bear_123 is not None and bull_123 is None:
                raw_123_arr[t] = -1
            elif bull_123 is not None and bear_123 is None:
                raw_123_arr[t] = 1

            # 3) Filter candidates by mode and resolve same-bar conflicts
            chosen = self._select_signal_for_mode(
                bear_2b=bear_2b,
                bull_2b=bull_2b,
                bear_123=bear_123,
                bull_123=bull_123,
            )
            if chosen is None:
                continue

            # 4) Map chosen signal to engine-agnostic action & weight
            action, weight, active_probe_dir, active_probe_bar = self._map_action(
                t=t,
                chosen=chosen,
                active_probe_dir=active_probe_dir,
                active_probe_bar=active_probe_bar,
            )
            if action is None or weight <= 0.0:
                continue

            ts = index[t]
            ev = SignalEvent(
                bar_index=t,
                timestamp=ts,
                direction=chosen.direction,
                signal_type=chosen.signal_type,
                action=action,
                weight=weight,
                entry_price=chosen.entry_price,
                stop_loss=chosen.stop_loss,
                take_profit=chosen.take_profit,
                risk_dist=chosen.risk_dist,
                atr=cur_atr,
                meta=chosen.meta,
            )
            events.append(ev)

            sig_dir[t] = chosen.direction
            sig_type[t] = chosen.signal_type
            sig_action[t] = action
            sig_weight[t] = weight
            sig_sl[t] = chosen.stop_loss
            sig_tp[t] = chosen.take_profit
            sig_risk[t] = chosen.risk_dist

        signals_df = pd.DataFrame(
            {
                "signal": sig_dir,
                "signal_type": sig_type,
                "action": sig_action,
                "weight": sig_weight,
                "stop_loss": sig_sl,
                "take_profit": sig_tp,
                "risk_dist": sig_risk,
                "atr": atr,
                "uptrend_tl": uptrend_tl_arr,
                "downtrend_tl": downtrend_tl_arr,
                "dist_uptrend_tl_atr": dist_up_arr,
                "dist_downtrend_tl_atr": dist_down_arr,
                "bear_123_state": bear_state_arr,
                "bull_123_state": bull_state_arr,
                "two_b_signal": raw_2b_arr,
                "one_two_three_signal": raw_123_arr,
            },
            index=index.copy(),
        )
        return SignalOutput(signals_df=signals_df, events=events, config=cfg)

    def _active_trendlines(
        self,
        t: int,
        highs: np.ndarray,
        lows: np.ndarray,
        tracker: CausalPivotTracker,
    ) -> tuple[StrictTrendline | None, StrictTrendline | None]:
        cfg = self.config
        up_tl: StrictTrendline | None = None
        down_tl: StrictTrendline | None = None

        if tracker.major_highs:
            peak = tracker.major_highs[-1]
            if t - peak.index <= cfg.trend_lookback_bars:
                start = max(0, peak.index - cfg.trend_lookback_bars)
                if peak.index - start >= cfg.min_trend_bars:
                    # Tie-break toward the rightmost minimum so flat starts do not force zero slope
                    anchor_idx = peak.index - 1 - int(np.argmin(lows[start : peak.index][::-1]))
                    if peak.index - anchor_idx >= cfg.min_trend_bars:
                        up_tl = compute_strict_uptrend_line(
                            lows, anchor_idx, peak.index, min_span=cfg.min_trend_bars
                        )

        if tracker.major_lows:
            trough = tracker.major_lows[-1]
            if t - trough.index <= cfg.trend_lookback_bars:
                start = max(0, trough.index - cfg.trend_lookback_bars)
                if trough.index - start >= cfg.min_trend_bars:
                    # Tie-break toward the rightmost maximum so flat starts do not force zero slope
                    anchor_idx = trough.index - 1 - int(np.argmax(highs[start : trough.index][::-1]))
                    if trough.index - anchor_idx >= cfg.min_trend_bars:
                        down_tl = compute_strict_downtrend_line(
                            highs, anchor_idx, trough.index, min_span=cfg.min_trend_bars
                        )

        return up_tl, down_tl

    def _passes_trend_extension(
        self,
        anchor_idx: int,
        ext_atr_arr: np.ndarray | None,
        ext_q_arr: np.ndarray | None,
    ) -> tuple[bool, dict[str, Any]]:
        if ext_atr_arr is None:
            return True, {}
        val = float(ext_atr_arr[anchor_idx])
        if not math.isfinite(val) or val < self.config.min_trend_ext_atr:
            return False, {}
        meta: dict[str, Any] = {"trend_ext_atr": val}
        if self.config.min_trend_ext_quantile > 0.0:
            if ext_q_arr is None:
                return False, {}
            qv = float(ext_q_arr[anchor_idx])
            if not math.isfinite(qv) or qv < self.config.min_trend_ext_quantile:
                return False, {}
            meta["trend_ext_quantile"] = qv
        return True, meta

    def _passes_regime(
        self,
        direction: int,
        t: int,
        close_t: float,
        regime_ema: np.ndarray | None,
    ) -> bool:
        if regime_ema is None:
            return True
        ema_t = float(regime_ema[t])
        if not math.isfinite(ema_t):
            return False
        if direction == 1:
            return close_t > ema_t
        return close_t < ema_t

    def _passes_macro_gate(
        self,
        direction: int,
        t: int,
        macro_regimes: np.ndarray | None,
    ) -> tuple[bool, dict[str, Any]]:
        if macro_regimes is None:
            return True, {}
        reg = str(macro_regimes[t])
        if not reg:
            reg = "NEUTRAL"
        if reg == "RISK_ON" and direction == -1:
            return False, {}
        if reg == "RISK_OFF" and direction == 1:
            return False, {}
        if reg == "NEUTRAL" and self.config.macro_block_neutral:
            return False, {}
        return True, {"macro_regime": reg}

    def _passes_structural_rr(
        self,
        direction: int,
        t: int,
        entry_price: float,
        risk_dist: float,
        tracker: CausalPivotTracker,
    ) -> tuple[bool, dict[str, Any]]:
        min_rr = self.config.min_structural_rr
        if min_rr <= 0.0:
            return True, {}
        if risk_dist <= 0.0:
            return False, {}

        max_age = self.config.trend_lookback_bars
        target_price: float | None = None
        if direction == -1:
            for p in reversed(tracker.major_lows):
                if t - p.index > max_age:
                    break
                if p.price < entry_price:
                    target_price = p.price
                    break
            if target_price is None:
                return False, {}
            s_rr = (entry_price - target_price) / risk_dist
        else:
            for p in reversed(tracker.major_highs):
                if t - p.index > max_age:
                    break
                if p.price > entry_price:
                    target_price = p.price
                    break
            if target_price is None:
                return False, {}
            s_rr = (target_price - entry_price) / risk_dist

        if s_rr < min_rr:
            return False, {}
        return True, {"structural_target": target_price, "structural_rr": s_rr}

    def _detect_bearish_2b(
        self,
        t: int,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        cur_atr: float,
        tracker: CausalPivotTracker,
        fire_count: dict[int, int],
        last_fire_bar: dict[int, int],
        volumes: np.ndarray | None = None,
        vol_sma: np.ndarray | None = None,
        up_ext_atr: np.ndarray | None = None,
        up_ext_q: np.ndarray | None = None,
        regime_ema: np.ndarray | None = None,
        macro_regimes: np.ndarray | None = None,
    ) -> _RawSignal | None:
        cfg = self.config
        close_t = float(closes[t])
        max_fires = 1 + cfg.two_b_max_reentries

        ref: Pivot | None = None
        for cand in reversed(tracker.major_highs):
            if t - cand.index > cfg.two_b_max_pivot_age:
                break
            if (
                fire_count.get(cand.index, 0) >= max_fires
                or cand.confirm_index > t
                or cand.index >= t
            ):
                continue
            if cfg.two_b_structural_lookback > 0:
                lb_start = max(0, cand.index - cfg.two_b_structural_lookback)
                if cand.price < float(np.max(highs[lb_start : cand.index + 1])) - 1e-12:
                    continue
            ref = cand
            break

        if ref is None or close_t >= ref.price:
            return None

        # Walk backward through the current contiguous excursion above ref.price
        b_start: int | None = None
        for b in range(t, ref.index, -1):
            if b < t and closes[b] < ref.price:
                break
            if highs[b] > ref.price:
                b_start = b

        if b_start is None or (t - b_start) > cfg.two_b_reclaim_bars:
            return None

        reentry_num = fire_count.get(ref.index, 0)
        if reentry_num > 0 and b_start <= last_fire_bar.get(ref.index, -1):
            return None

        extreme_high = float(np.max(highs[b_start : t + 1]))
        probe = extreme_high - ref.price
        if not (cfg.two_b_probe_min_atr * cur_atr <= probe <= cfg.two_b_probe_max_atr * cur_atr):
            return None

        sl = extreme_high + cfg.sl_buffer_atr * cur_atr
        risk = sl - close_t
        if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
            return None
        if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
            return None

        extra_meta: dict[str, Any] = {}
        if cfg.min_2b_vol_ratio > 0.0 or cfg.max_2b_vol_ratio > 0.0:
            if volumes is None or vol_sma is None:
                return None
            sma_t = float(vol_sma[t])
            if not math.isfinite(sma_t) or sma_t <= 0.0:
                return None
            peak_vol = float(np.max(volumes[b_start : t + 1]))
            vol_ratio = peak_vol / sma_t
            if cfg.min_2b_vol_ratio > 0.0 and vol_ratio < cfg.min_2b_vol_ratio:
                return None
            if cfg.max_2b_vol_ratio > 0.0 and vol_ratio > cfg.max_2b_vol_ratio:
                return None
            extra_meta["vol_ratio"] = vol_ratio

        if cfg.min_2b_wick_ratio > 0.0:
            exc_low = float(np.min(lows[b_start : t + 1]))
            exc_range = extreme_high - exc_low
            if exc_range <= 0.0:
                return None
            wick_ratio = (extreme_high - close_t) / exc_range
            if wick_ratio < cfg.min_2b_wick_ratio:
                return None
            extra_meta["wick_ratio"] = wick_ratio

        ext_ok, ext_meta = self._passes_trend_extension(ref.index, up_ext_atr, up_ext_q)
        if not ext_ok:
            return None
        extra_meta.update(ext_meta)

        if not self._passes_regime(-1, t, close_t, regime_ema):
            return None
        macro_ok, macro_meta = self._passes_macro_gate(-1, t, macro_regimes)
        if not macro_ok:
            return None
        extra_meta.update(macro_meta)

        srr_ok, srr_meta = self._passes_structural_rr(-1, t, close_t, risk, tracker)
        if not srr_ok:
            return None
        extra_meta.update(srr_meta)

        tp = close_t - cfg.tp_rr_ratio * risk
        fire_count[ref.index] = reentry_num + 1
        last_fire_bar[ref.index] = t
        meta: dict[str, Any] = {
            "ref_pivot_idx": ref.index,
            "ref_pivot_price": ref.price,
            "excursion_start_idx": b_start,
            "reclaim_bars": t - b_start,
            "extreme_price": extreme_high,
            "probe_atr": probe / cur_atr,
            "reentry_num": reentry_num,
        }
        meta.update(extra_meta)
        return _RawSignal(
            direction=-1,
            signal_type="2B",
            entry_price=close_t,
            stop_loss=sl,
            take_profit=tp,
            risk_dist=risk,
            meta=meta,
        )

    def _detect_bullish_2b(
        self,
        t: int,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        cur_atr: float,
        tracker: CausalPivotTracker,
        fire_count: dict[int, int],
        last_fire_bar: dict[int, int],
        volumes: np.ndarray | None = None,
        vol_sma: np.ndarray | None = None,
        dn_ext_atr: np.ndarray | None = None,
        dn_ext_q: np.ndarray | None = None,
        regime_ema: np.ndarray | None = None,
        macro_regimes: np.ndarray | None = None,
    ) -> _RawSignal | None:
        cfg = self.config
        close_t = float(closes[t])
        max_fires = 1 + cfg.two_b_max_reentries

        ref: Pivot | None = None
        for cand in reversed(tracker.major_lows):
            if t - cand.index > cfg.two_b_max_pivot_age:
                break
            if (
                fire_count.get(cand.index, 0) >= max_fires
                or cand.confirm_index > t
                or cand.index >= t
            ):
                continue
            if cfg.two_b_structural_lookback > 0:
                lb_start = max(0, cand.index - cfg.two_b_structural_lookback)
                if cand.price > float(np.min(lows[lb_start : cand.index + 1])) + 1e-12:
                    continue
            ref = cand
            break

        if ref is None or close_t <= ref.price:
            return None

        # Walk backward through the current contiguous excursion below ref.price
        b_start: int | None = None
        for b in range(t, ref.index, -1):
            if b < t and closes[b] > ref.price:
                break
            if lows[b] < ref.price:
                b_start = b

        if b_start is None or (t - b_start) > cfg.two_b_reclaim_bars:
            return None

        reentry_num = fire_count.get(ref.index, 0)
        if reentry_num > 0 and b_start <= last_fire_bar.get(ref.index, -1):
            return None

        extreme_low = float(np.min(lows[b_start : t + 1]))
        probe = ref.price - extreme_low
        if not (cfg.two_b_probe_min_atr * cur_atr <= probe <= cfg.two_b_probe_max_atr * cur_atr):
            return None

        sl = extreme_low - cfg.sl_buffer_atr * cur_atr
        risk = close_t - sl
        if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
            return None
        if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
            return None

        extra_meta: dict[str, Any] = {}
        if cfg.min_2b_vol_ratio > 0.0 or cfg.max_2b_vol_ratio > 0.0:
            if volumes is None or vol_sma is None:
                return None
            sma_t = float(vol_sma[t])
            if not math.isfinite(sma_t) or sma_t <= 0.0:
                return None
            peak_vol = float(np.max(volumes[b_start : t + 1]))
            vol_ratio = peak_vol / sma_t
            if cfg.min_2b_vol_ratio > 0.0 and vol_ratio < cfg.min_2b_vol_ratio:
                return None
            if cfg.max_2b_vol_ratio > 0.0 and vol_ratio > cfg.max_2b_vol_ratio:
                return None
            extra_meta["vol_ratio"] = vol_ratio

        if cfg.min_2b_wick_ratio > 0.0:
            exc_high = float(np.max(highs[b_start : t + 1]))
            exc_range = exc_high - extreme_low
            if exc_range <= 0.0:
                return None
            wick_ratio = (close_t - extreme_low) / exc_range
            if wick_ratio < cfg.min_2b_wick_ratio:
                return None
            extra_meta["wick_ratio"] = wick_ratio

        ext_ok, ext_meta = self._passes_trend_extension(ref.index, dn_ext_atr, dn_ext_q)
        if not ext_ok:
            return None
        extra_meta.update(ext_meta)

        if not self._passes_regime(1, t, close_t, regime_ema):
            return None
        macro_ok, macro_meta = self._passes_macro_gate(1, t, macro_regimes)
        if not macro_ok:
            return None
        extra_meta.update(macro_meta)

        srr_ok, srr_meta = self._passes_structural_rr(1, t, close_t, risk, tracker)
        if not srr_ok:
            return None
        extra_meta.update(srr_meta)

        tp = close_t + cfg.tp_rr_ratio * risk
        fire_count[ref.index] = reentry_num + 1
        last_fire_bar[ref.index] = t
        meta: dict[str, Any] = {
            "ref_pivot_idx": ref.index,
            "ref_pivot_price": ref.price,
            "excursion_start_idx": b_start,
            "reclaim_bars": t - b_start,
            "extreme_price": extreme_low,
            "probe_atr": probe / cur_atr,
            "reentry_num": reentry_num,
        }
        meta.update(extra_meta)
        return _RawSignal(
            direction=1,
            signal_type="2B",
            entry_price=close_t,
            stop_loss=sl,
            take_profit=tp,
            risk_dist=risk,
            meta=meta,
        )

    def _step_bearish_123(
        self,
        t: int,
        m: _ReversalMachine,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        cur_atr: float,
        up_tl: StrictTrendline | None,
        new_highs: list[Pivot],
        consumed_peaks: set[int],
        tracker: CausalPivotTracker,
        up_ext_atr: np.ndarray | None = None,
        up_ext_q: np.ndarray | None = None,
        regime_ema: np.ndarray | None = None,
        macro_regimes: np.ndarray | None = None,
    ) -> tuple[_RawSignal | None, bool]:
        cfg = self.config
        close_t = float(closes[t])

        if m.state == _STATE_IDLE:
            if (
                up_tl is not None
                and up_tl.peak_or_trough_idx not in consumed_peaks
                and t > up_tl.peak_or_trough_idx
                and close_t < up_tl.value_at(t) - cfg.tl_break_buffer_atr * cur_atr
            ):
                m.state = _STATE_BROKEN
                m.extreme_idx = up_tl.peak_or_trough_idx
                m.extreme_price = float(highs[m.extreme_idx])
                m.break_idx = t
                m.counter_idx = t
                m.counter_price = float(lows[t])
            return None, False

        # Invalidation check shared by BROKEN and TESTED
        if (
            close_t > m.extreme_price + cfg.invalidation_buffer_atr * cur_atr
            or (t - m.break_idx) > cfg.max_123_bars
        ):
            m.reset()
            return None, False

        if m.state == _STATE_BROKEN:
            valid_lh = [
                p for p in new_highs if p.index > m.counter_idx and p.price < m.extreme_price
            ]
            if valid_lh:
                p = valid_lh[-1]
                cond3_lvl = float(np.min(lows[m.break_idx : p.index]))
                if cfg.one_two_three_early_entry and close_t < p.price:
                    peak_idx = m.extreme_idx
                    peak_price = m.extreme_price
                    break_idx = m.break_idx
                    consumed_peaks.add(peak_idx)
                    m.reset()

                    sl = p.price + cfg.sl_buffer_atr * cur_atr
                    risk = sl - close_t
                    if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
                        return None, False
                    if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
                        return None, False
                    ext_ok, ext_meta = self._passes_trend_extension(peak_idx, up_ext_atr, up_ext_q)
                    if not ext_ok:
                        return None, False
                    if not self._passes_regime(-1, t, close_t, regime_ema):
                        return None, False
                    macro_ok, macro_meta = self._passes_macro_gate(-1, t, macro_regimes)
                    if not macro_ok:
                        return None, False
                    srr_ok, srr_meta = self._passes_structural_rr(-1, t, close_t, risk, tracker)
                    if not srr_ok:
                        return None, False

                    tp = close_t - cfg.tp_rr_ratio * risk
                    meta: dict[str, Any] = {
                        "entry_stage": "EARLY_COND2",
                        "peak_idx": peak_idx,
                        "peak_price": peak_price,
                        "cond1_break_idx": break_idx,
                        "cond2_idx": p.index,
                        "cond2_price": p.price,
                        "cond3_level": cond3_lvl,
                    }
                    meta.update(ext_meta)
                    meta.update(macro_meta)
                    meta.update(srr_meta)
                    return (
                        _RawSignal(
                            direction=-1,
                            signal_type="123",
                            entry_price=close_t,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_dist=risk,
                            meta=meta,
                        ),
                        True,
                    )

                m.cond2_idx = p.index
                m.cond2_price = p.price
                m.cond3_level = cond3_lvl
                m.state = _STATE_TESTED
            elif float(lows[t]) < m.counter_price:
                m.counter_price = float(lows[t])
                m.counter_idx = t
                return None, False
            else:
                return None, False

        # State is TESTED (also reachable via same-bar transition from BROKEN)
        valid_lh2 = [
            p for p in new_highs if p.index > m.cond2_idx and p.price < m.extreme_price
        ]
        if valid_lh2:
            p2 = valid_lh2[-1]
            m.cond2_idx = p2.index
            m.cond2_price = p2.price
            m.cond3_level = float(np.min(lows[m.break_idx : p2.index]))

        if close_t < m.cond3_level - cfg.cond3_break_buffer_atr * cur_atr:
            peak_idx = m.extreme_idx
            peak_price = m.extreme_price
            break_idx = m.break_idx
            cond2_idx = m.cond2_idx
            cond2_price = m.cond2_price
            cond3_level = m.cond3_level

            consumed_peaks.add(peak_idx)
            m.reset()

            sl = cond2_price + cfg.sl_buffer_atr * cur_atr
            risk = sl - close_t
            if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
                return None, False
            if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
                return None, False

            ext_ok, ext_meta = self._passes_trend_extension(peak_idx, up_ext_atr, up_ext_q)
            if not ext_ok:
                return None, False
            if not self._passes_regime(-1, t, close_t, regime_ema):
                return None, False
            macro_ok, macro_meta = self._passes_macro_gate(-1, t, macro_regimes)
            if not macro_ok:
                return None, False
            srr_ok, srr_meta = self._passes_structural_rr(-1, t, close_t, risk, tracker)
            if not srr_ok:
                return None, False

            tp = close_t - cfg.tp_rr_ratio * risk
            meta = {
                "entry_stage": "COND3",
                "peak_idx": peak_idx,
                "peak_price": peak_price,
                "cond1_break_idx": break_idx,
                "cond2_idx": cond2_idx,
                "cond2_price": cond2_price,
                "cond3_level": cond3_level,
            }
            meta.update(ext_meta)
            meta.update(macro_meta)
            meta.update(srr_meta)
            return (
                _RawSignal(
                    direction=-1,
                    signal_type="123",
                    entry_price=close_t,
                    stop_loss=sl,
                    take_profit=tp,
                    risk_dist=risk,
                    meta=meta,
                ),
                True,
            )

        return None, False

    def _step_bullish_123(
        self,
        t: int,
        m: _ReversalMachine,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        cur_atr: float,
        down_tl: StrictTrendline | None,
        new_lows: list[Pivot],
        consumed_troughs: set[int],
        tracker: CausalPivotTracker,
        dn_ext_atr: np.ndarray | None = None,
        dn_ext_q: np.ndarray | None = None,
        regime_ema: np.ndarray | None = None,
        macro_regimes: np.ndarray | None = None,
    ) -> tuple[_RawSignal | None, bool]:
        cfg = self.config
        close_t = float(closes[t])

        if m.state == _STATE_IDLE:
            if (
                down_tl is not None
                and down_tl.peak_or_trough_idx not in consumed_troughs
                and t > down_tl.peak_or_trough_idx
                and close_t > down_tl.value_at(t) + cfg.tl_break_buffer_atr * cur_atr
            ):
                m.state = _STATE_BROKEN
                m.extreme_idx = down_tl.peak_or_trough_idx
                m.extreme_price = float(lows[m.extreme_idx])
                m.break_idx = t
                m.counter_idx = t
                m.counter_price = float(highs[t])
            return None, False

        if (
            close_t < m.extreme_price - cfg.invalidation_buffer_atr * cur_atr
            or (t - m.break_idx) > cfg.max_123_bars
        ):
            m.reset()
            return None, False

        if m.state == _STATE_BROKEN:
            valid_hl = [
                p for p in new_lows if p.index > m.counter_idx and p.price > m.extreme_price
            ]
            if valid_hl:
                p = valid_hl[-1]
                cond3_lvl = float(np.max(highs[m.break_idx : p.index]))
                if cfg.one_two_three_early_entry and close_t > p.price:
                    trough_idx = m.extreme_idx
                    trough_price = m.extreme_price
                    break_idx = m.break_idx
                    consumed_troughs.add(trough_idx)
                    m.reset()

                    sl = p.price - cfg.sl_buffer_atr * cur_atr
                    risk = close_t - sl
                    if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
                        return None, False
                    if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
                        return None, False
                    ext_ok, ext_meta = self._passes_trend_extension(trough_idx, dn_ext_atr, dn_ext_q)
                    if not ext_ok:
                        return None, False
                    if not self._passes_regime(1, t, close_t, regime_ema):
                        return None, False
                    macro_ok, macro_meta = self._passes_macro_gate(1, t, macro_regimes)
                    if not macro_ok:
                        return None, False
                    srr_ok, srr_meta = self._passes_structural_rr(1, t, close_t, risk, tracker)
                    if not srr_ok:
                        return None, False

                    tp = close_t + cfg.tp_rr_ratio * risk
                    meta: dict[str, Any] = {
                        "entry_stage": "EARLY_COND2",
                        "trough_idx": trough_idx,
                        "trough_price": trough_price,
                        "cond1_break_idx": break_idx,
                        "cond2_idx": p.index,
                        "cond2_price": p.price,
                        "cond3_level": cond3_lvl,
                    }
                    meta.update(ext_meta)
                    meta.update(macro_meta)
                    meta.update(srr_meta)
                    return (
                        _RawSignal(
                            direction=1,
                            signal_type="123",
                            entry_price=close_t,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_dist=risk,
                            meta=meta,
                        ),
                        True,
                    )

                m.cond2_idx = p.index
                m.cond2_price = p.price
                m.cond3_level = cond3_lvl
                m.state = _STATE_TESTED
            elif float(highs[t]) > m.counter_price:
                m.counter_price = float(highs[t])
                m.counter_idx = t
                return None, False
            else:
                return None, False

        valid_hl2 = [
            p for p in new_lows if p.index > m.cond2_idx and p.price > m.extreme_price
        ]
        if valid_hl2:
            p2 = valid_hl2[-1]
            m.cond2_idx = p2.index
            m.cond2_price = p2.price
            m.cond3_level = float(np.max(highs[m.break_idx : p2.index]))

        if close_t > m.cond3_level + cfg.cond3_break_buffer_atr * cur_atr:
            trough_idx = m.extreme_idx
            trough_price = m.extreme_price
            break_idx = m.break_idx
            cond2_idx = m.cond2_idx
            cond2_price = m.cond2_price
            cond3_level = m.cond3_level

            consumed_troughs.add(trough_idx)
            m.reset()

            sl = cond2_price - cfg.sl_buffer_atr * cur_atr
            risk = close_t - sl
            if not (cfg.min_stop_atr * cur_atr <= risk <= cfg.max_stop_atr * cur_atr):
                return None, False
            if cfg.min_stop_pct > 0.0 and (close_t <= 0.0 or (risk / close_t) < cfg.min_stop_pct):
                return None, False

            ext_ok, ext_meta = self._passes_trend_extension(trough_idx, dn_ext_atr, dn_ext_q)
            if not ext_ok:
                return None, False
            if not self._passes_regime(1, t, close_t, regime_ema):
                return None, False
            macro_ok, macro_meta = self._passes_macro_gate(1, t, macro_regimes)
            if not macro_ok:
                return None, False
            srr_ok, srr_meta = self._passes_structural_rr(1, t, close_t, risk, tracker)
            if not srr_ok:
                return None, False

            tp = close_t + cfg.tp_rr_ratio * risk
            meta = {
                "entry_stage": "COND3",
                "trough_idx": trough_idx,
                "trough_price": trough_price,
                "cond1_break_idx": break_idx,
                "cond2_idx": cond2_idx,
                "cond2_price": cond2_price,
                "cond3_level": cond3_level,
            }
            meta.update(ext_meta)
            meta.update(macro_meta)
            meta.update(srr_meta)
            return (
                _RawSignal(
                    direction=1,
                    signal_type="123",
                    entry_price=close_t,
                    stop_loss=sl,
                    take_profit=tp,
                    risk_dist=risk,
                    meta=meta,
                ),
                True,
            )

        return None, False

    def _select_signal_for_mode(
        self,
        bear_2b: _RawSignal | None,
        bull_2b: _RawSignal | None,
        bear_123: _RawSignal | None,
        bull_123: _RawSignal | None,
    ) -> _RawSignal | None:
        mode = self.config.mode

        if mode == StrategyMode.ONLY_2B:
            if bear_2b is not None and bull_2b is not None:
                return None
            return bear_2b or bull_2b

        if mode == StrategyMode.ONLY_123:
            if bear_123 is not None and bull_123 is not None:
                return None
            return bear_123 or bull_123

        # COMBINED: prefer 1-2-3 over 2B; skip exact-tie opposite conflicts
        if bear_123 is not None and bull_123 is not None:
            return None
        if bear_123 is not None:
            return bear_123
        if bull_123 is not None:
            return bull_123
        if bear_2b is not None and bull_2b is not None:
            return None
        return bear_2b or bull_2b

    def _map_action(
        self,
        t: int,
        chosen: _RawSignal,
        active_probe_dir: int,
        active_probe_bar: int,
    ) -> tuple[str | None, float, int, int]:
        cfg = self.config

        if cfg.mode in (StrategyMode.ONLY_2B, StrategyMode.ONLY_123):
            return "ENTRY_FULL", 1.0, 0, -1

        if chosen.signal_type == "2B":
            return "ENTRY_PROBE", cfg.probe_weight, chosen.direction, t

        # chosen.signal_type == "123" in COMBINED mode
        if active_probe_dir == chosen.direction:
            return "ADD_CONFIRM", cfg.confirm_weight, 0, -1
        if cfg.allow_standalone_123_in_combined:
            return "ENTRY_FULL", 1.0, 0, -1
        return None, 0.0, 0, -1
