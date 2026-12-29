"""Configuration types and invariant validation for the Trader Vic strategy."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math


class StrategyMode(str, Enum):
    """Execution mode controlling which Trader Vic signals are emitted."""

    ONLY_2B = "only_2b"
    ONLY_123 = "only_123"
    COMBINED = "combined"


def _require_finite_non_negative(name: str, value: float) -> None:
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value!r}")


def _require_finite_positive(name: str, value: float) -> None:
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {value!r}")


def _require_int_ge(name: str, value: int, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")


@dataclass(frozen=True)
class TraderVicConfig:
    """Immutable configuration for causal Strict Trendline + 2B + 1-2-3 detection.

    All distances expressed in ``*_atr`` are multiples of Wilder ATR at the
    signal or evaluation bar ``t``.
    """

    mode: StrategyMode = StrategyMode.COMBINED

    # Indicator & causal swing pivot parameters
    atr_period: int = 14
    pivot_left: int = 3
    pivot_right: int = 2
    min_pivot_swing_atr: float = 0.5

    # Strict trendline parameters
    trend_lookback_bars: int = 120
    min_trend_bars: int = 5
    tl_break_buffer_atr: float = 0.05

    # 2B false-breakout parameters
    two_b_reclaim_bars: int = 3
    two_b_probe_min_atr: float = 0.05
    two_b_probe_max_atr: float = 2.0
    two_b_max_pivot_age: int = 80

    # 1-2-3 reversal state-machine parameters
    cond3_break_buffer_atr: float = 0.0
    invalidation_buffer_atr: float = 0.1
    max_123_bars: int = 60

    # Stop-loss & take-profit parameters
    sl_buffer_atr: float = 0.15
    min_stop_atr: float = 0.2
    max_stop_atr: float = 6.0
    tp_rr_ratio: float = 3.0

    # Position scaling weights (used in COMBINED mode)
    probe_weight: float = 0.5
    confirm_weight: float = 0.5
    allow_standalone_123_in_combined: bool = True

    # Optional Filter A: cost protection & structural extreme
    min_stop_pct: float = 0.0
    two_b_structural_lookback: int = 0

    # Optional Filter B: Trader Vic trend extension / life-expectancy
    trend_ext_ema_period: int = 0
    min_trend_ext_atr: float = 0.0
    trend_ext_lookback: int = 200
    min_trend_ext_quantile: float = 0.0

    # Optional Filter C: 2B volume spike & rejection wick
    vol_ma_period: int = 20
    min_2b_vol_ratio: float = 0.0
    min_2b_wick_ratio: float = 0.0

    # Optional Filter D: macro regime EMA alignment
    regime_ema_period: int = 0

    # Optional Filter E: external Wall Street cross-asset macro gate
    use_macro_regime_gate: bool = False
    macro_block_neutral: bool = False

    # Optional Video-Faithful V2 rules (all default disabled for backward compatibility)
    min_structural_rr: float = 0.0
    two_b_max_reentries: int = 0
    one_two_three_early_entry: bool = False
    max_2b_vol_ratio: float = 0.0
    breakeven_r: float = 0.0
    partial_tp_r: float = 0.0
    partial_tp_fraction: float = 0.5
    runner_trail_atr: float = 0.0

    # Standalone evaluator risk & execution cost parameters
    risk_per_trade: float = 0.01
    max_leverage: float = 3.0
    fee_bps: float = 5.0
    slippage_bps: float = 3.0

    def __post_init__(self) -> None:
        if not isinstance(self.mode, StrategyMode):
            try:
                coerced = StrategyMode(self.mode)
            except ValueError as exc:
                valid = [m.value for m in StrategyMode]
                raise ValueError(
                    f"mode must be a StrategyMode in {valid}, got {self.mode!r}"
                ) from exc
            object.__setattr__(self, "mode", coerced)

        _require_int_ge("atr_period", self.atr_period, 1)
        _require_int_ge("pivot_left", self.pivot_left, 1)
        _require_int_ge("pivot_right", self.pivot_right, 1)
        _require_finite_non_negative("min_pivot_swing_atr", self.min_pivot_swing_atr)

        _require_int_ge("trend_lookback_bars", self.trend_lookback_bars, 2)
        _require_int_ge("min_trend_bars", self.min_trend_bars, 2)
        if self.min_trend_bars > self.trend_lookback_bars:
            raise ValueError(
                f"min_trend_bars ({self.min_trend_bars}) must be <= "
                f"trend_lookback_bars ({self.trend_lookback_bars})"
            )
        _require_finite_non_negative("tl_break_buffer_atr", self.tl_break_buffer_atr)

        _require_int_ge("two_b_reclaim_bars", self.two_b_reclaim_bars, 0)
        _require_finite_non_negative("two_b_probe_min_atr", self.two_b_probe_min_atr)
        _require_finite_positive("two_b_probe_max_atr", self.two_b_probe_max_atr)
        if self.two_b_probe_min_atr > self.two_b_probe_max_atr:
            raise ValueError(
                f"two_b_probe_min_atr ({self.two_b_probe_min_atr}) must be <= "
                f"two_b_probe_max_atr ({self.two_b_probe_max_atr})"
            )
        _require_int_ge("two_b_max_pivot_age", self.two_b_max_pivot_age, 1)

        _require_finite_non_negative("cond3_break_buffer_atr", self.cond3_break_buffer_atr)
        _require_finite_non_negative("invalidation_buffer_atr", self.invalidation_buffer_atr)
        _require_int_ge("max_123_bars", self.max_123_bars, 1)

        _require_finite_non_negative("sl_buffer_atr", self.sl_buffer_atr)
        _require_finite_positive("min_stop_atr", self.min_stop_atr)
        _require_finite_positive("max_stop_atr", self.max_stop_atr)
        if self.min_stop_atr > self.max_stop_atr:
            raise ValueError(
                f"min_stop_atr ({self.min_stop_atr}) must be <= "
                f"max_stop_atr ({self.max_stop_atr})"
            )
        _require_finite_positive("tp_rr_ratio", self.tp_rr_ratio)

        _require_finite_positive("probe_weight", self.probe_weight)
        _require_finite_positive("confirm_weight", self.confirm_weight)
        if self.probe_weight > 1.0:
            raise ValueError(f"probe_weight must be <= 1.0, got {self.probe_weight!r}")
        if self.confirm_weight > 1.0:
            raise ValueError(f"confirm_weight must be <= 1.0, got {self.confirm_weight!r}")
        if self.probe_weight + self.confirm_weight > 1.0 + 1e-12:
            raise ValueError(
                f"probe_weight + confirm_weight ({self.probe_weight + self.confirm_weight}) "
                f"must be <= 1.0"
            )

        if not isinstance(self.allow_standalone_123_in_combined, bool):
            raise ValueError(
                "allow_standalone_123_in_combined must be bool, "
                f"got {self.allow_standalone_123_in_combined!r}"
            )

        _require_finite_positive("risk_per_trade", self.risk_per_trade)
        if self.risk_per_trade > 1.0:
            raise ValueError(f"risk_per_trade must be <= 1.0, got {self.risk_per_trade!r}")
        _require_finite_positive("max_leverage", self.max_leverage)
        _require_finite_non_negative("fee_bps", self.fee_bps)
        _require_finite_non_negative("slippage_bps", self.slippage_bps)

        # Optional Filter A validation
        _require_finite_non_negative("min_stop_pct", self.min_stop_pct)
        if self.min_stop_pct >= 0.5:
            raise ValueError(f"min_stop_pct must be < 0.5, got {self.min_stop_pct!r}")
        _require_int_ge("two_b_structural_lookback", self.two_b_structural_lookback, 0)

        # Optional Filter B validation
        _require_int_ge("trend_ext_ema_period", self.trend_ext_ema_period, 0)
        if self.trend_ext_ema_period == 1:
            raise ValueError("trend_ext_ema_period must be 0 (disabled) or >= 2")
        _require_finite_non_negative("min_trend_ext_atr", self.min_trend_ext_atr)
        _require_int_ge("trend_ext_lookback", self.trend_ext_lookback, 10)
        _require_finite_non_negative("min_trend_ext_quantile", self.min_trend_ext_quantile)
        if self.min_trend_ext_quantile >= 1.0:
            raise ValueError(
                f"min_trend_ext_quantile must be in [0.0, 1.0), got {self.min_trend_ext_quantile!r}"
            )
        if (
            self.min_trend_ext_atr > 0.0 or self.min_trend_ext_quantile > 0.0
        ) and self.trend_ext_ema_period < 2:
            raise ValueError(
                "trend_ext_ema_period must be >= 2 when min_trend_ext_atr or "
                "min_trend_ext_quantile is enabled"
            )

        # Optional Filter C validation
        _require_int_ge("vol_ma_period", self.vol_ma_period, 2)
        _require_finite_non_negative("min_2b_vol_ratio", self.min_2b_vol_ratio)
        _require_finite_non_negative("min_2b_wick_ratio", self.min_2b_wick_ratio)
        if self.min_2b_wick_ratio > 1.0:
            raise ValueError(
                f"min_2b_wick_ratio must be in [0.0, 1.0], got {self.min_2b_wick_ratio!r}"
            )

        # Optional Filter D validation
        _require_int_ge("regime_ema_period", self.regime_ema_period, 0)
        if self.regime_ema_period == 1:
            raise ValueError("regime_ema_period must be 0 (disabled) or >= 2")

        # Optional Filter E validation
        if not isinstance(self.use_macro_regime_gate, bool):
            raise ValueError(
                f"use_macro_regime_gate must be bool, got {self.use_macro_regime_gate!r}"
            )
        if not isinstance(self.macro_block_neutral, bool):
            raise ValueError(
                f"macro_block_neutral must be bool, got {self.macro_block_neutral!r}"
            )
        if self.macro_block_neutral and not self.use_macro_regime_gate:
            raise ValueError(
                "macro_block_neutral=True requires use_macro_regime_gate=True"
            )

        # Optional Video-Faithful V2 validation
        _require_finite_non_negative("min_structural_rr", self.min_structural_rr)
        _require_int_ge("two_b_max_reentries", self.two_b_max_reentries, 0)
        if not isinstance(self.one_two_three_early_entry, bool):
            raise ValueError(
                "one_two_three_early_entry must be bool, "
                f"got {self.one_two_three_early_entry!r}"
            )
        _require_finite_non_negative("max_2b_vol_ratio", self.max_2b_vol_ratio)
        if (
            self.min_2b_vol_ratio > 0.0
            and self.max_2b_vol_ratio > 0.0
            and self.min_2b_vol_ratio > self.max_2b_vol_ratio
        ):
            raise ValueError(
                f"min_2b_vol_ratio ({self.min_2b_vol_ratio}) must be <= "
                f"max_2b_vol_ratio ({self.max_2b_vol_ratio})"
            )
        _require_finite_non_negative("breakeven_r", self.breakeven_r)
        _require_finite_non_negative("partial_tp_r", self.partial_tp_r)
        _require_finite_positive("partial_tp_fraction", self.partial_tp_fraction)
        if self.partial_tp_fraction >= 1.0:
            raise ValueError(
                f"partial_tp_fraction must be in (0.0, 1.0), got {self.partial_tp_fraction!r}"
            )
        _require_finite_non_negative("runner_trail_atr", self.runner_trail_atr)
