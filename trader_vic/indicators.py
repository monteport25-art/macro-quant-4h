"""OHLCV validation, causal Wilder ATR, and causal swing pivot tracking."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from trader_vic.types import Pivot

_REQUIRED_COLS = ("open", "high", "low", "close")
_TOL = 1e-12


def validate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Validate and return a normalized OHLC(V) DataFrame without mutating input.

    Raises:
        ValueError: If input is not a non-empty DataFrame, misses required
            columns, has duplicate normalized OHLC columns, contains NaN/Inf,
            or violates basic OHLC geometry.
    """
    if not isinstance(df, pd.DataFrame):
        raise ValueError(f"Expected pandas DataFrame, got {type(df).__name__}")
    if df.empty:
        raise ValueError("OHLCV DataFrame must not be empty")

    col_map: dict[str, list[str]] = {}
    for col in df.columns:
        key = str(col).strip().lower()
        col_map.setdefault(key, []).append(col)

    missing = [c for c in _REQUIRED_COLS if c not in col_map]
    if missing:
        raise ValueError(
            f"OHLCV DataFrame missing required columns: {missing}. "
            f"Available columns: {list(df.columns)}"
        )

    dupes = [c for c in _REQUIRED_COLS if len(col_map[c]) > 1]
    if dupes:
        raise ValueError(f"OHLCV DataFrame has duplicate case-insensitive columns: {dupes}")

    out_cols: dict[str, np.ndarray] = {}
    for col in _REQUIRED_COLS:
        raw = df[col_map[col][0]]
        try:
            arr = raw.to_numpy(dtype=np.float64, copy=True)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Column '{col}' must be numeric") from exc
        if not np.all(np.isfinite(arr)):
            bad_count = int(np.sum(~np.isfinite(arr)))
            raise ValueError(f"Column '{col}' contains {bad_count} NaN/Inf value(s)")
        out_cols[col] = arr

    o = out_cols["open"]
    h = out_cols["high"]
    lo = out_cols["low"]
    c = out_cols["close"]

    if np.any(h < lo - _TOL):
        idx = int(np.flatnonzero(h < lo - _TOL)[0])
        raise ValueError(f"OHLC invariant violated at bar {idx}: high ({h[idx]}) < low ({lo[idx]})")

    body_max = np.maximum(o, c)
    if np.any(h < body_max - _TOL):
        idx = int(np.flatnonzero(h < body_max - _TOL)[0])
        raise ValueError(
            f"OHLC invariant violated at bar {idx}: high ({h[idx]}) < max(open, close) ({body_max[idx]})"
        )

    body_min = np.minimum(o, c)
    if np.any(lo > body_min + _TOL):
        idx = int(np.flatnonzero(lo > body_min + _TOL)[0])
        raise ValueError(
            f"OHLC invariant violated at bar {idx}: low ({lo[idx]}) > min(open, close) ({body_min[idx]})"
        )

    result = pd.DataFrame(out_cols, index=df.index.copy())
    if "volume" in col_map and len(col_map["volume"]) == 1:
        try:
            result["volume"] = df[col_map["volume"][0]].to_numpy(dtype=np.float64, copy=True)
        except (TypeError, ValueError) as exc:
            raise ValueError("Column 'volume' must be numeric") from exc
    if "macro_regime" in col_map and len(col_map["macro_regime"]) == 1:
        raw_reg = df[col_map["macro_regime"][0]].fillna("").astype(str).str.strip().str.upper()
        result["macro_regime"] = raw_reg.to_numpy(dtype=object, copy=True)
    if "macro_score" in col_map and len(col_map["macro_score"]) == 1:
        try:
            result["macro_score"] = df[col_map["macro_score"][0]].to_numpy(dtype=np.float64, copy=True)
        except (TypeError, ValueError) as exc:
            raise ValueError("Column 'macro_score' must be numeric") from exc
    return result


def compute_wilder_atr(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    period: int,
) -> np.ndarray:
    """Compute strictly causal Wilder ATR.

    Indices ``0 .. period - 2`` are ``np.nan``. Index ``period - 1`` is the SMA
    of the first ``period`` True Range values, and subsequent indices apply
    Wilder recursive smoothing ``(atr[t-1] * (period - 1) + tr[t]) / period``.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")

    n = len(high)
    if len(low) != n or len(close) != n:
        raise ValueError("high, low, close arrays must have identical length")

    atr = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or n < period:
        return atr

    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    if n > 1:
        prev_close = close[:-1]
        tr[1:] = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - prev_close), np.abs(low[1:] - prev_close)),
        )

    atr[period - 1] = float(np.mean(tr[:period]))
    alpha = (period - 1.0) / float(period)
    inv_period = 1.0 / float(period)
    for t in range(period, n):
        atr[t] = atr[t - 1] * alpha + tr[t] * inv_period

    return atr


def compute_ema(values: np.ndarray, period: int) -> np.ndarray:
    """Compute strictly causal Exponential Moving Average seeded by initial SMA."""
    if period < 2:
        raise ValueError(f"period must be >= 2, got {period!r}")
    n = len(values)
    ema = np.full(n, np.nan, dtype=np.float64)
    if n < period:
        return ema

    ema[period - 1] = float(np.mean(values[:period]))
    alpha = 2.0 / (float(period) + 1.0)
    one_minus_alpha = 1.0 - alpha
    for t in range(period, n):
        ema[t] = alpha * float(values[t]) + one_minus_alpha * ema[t - 1]
    return ema


def compute_rolling_sma(values: np.ndarray, period: int) -> np.ndarray:
    """Compute strictly causal trailing Simple Moving Average (NaN-safe)."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    sma = np.full(n, np.nan, dtype=np.float64)
    if n < period:
        return sma

    valid = np.isfinite(arr)
    csum_val = np.cumsum(np.where(valid, arr, 0.0), dtype=np.float64)
    csum_cnt = np.cumsum(valid.astype(np.int64))

    end_vals = csum_val[period - 1 :]
    end_cnts = csum_cnt[period - 1 :]
    prev_vals = np.concatenate(([0.0], csum_val[: n - period]))
    prev_cnts = np.concatenate(([0], csum_cnt[: n - period]))
    win_cnt = end_cnts - prev_cnts
    full_mask = win_cnt == period
    out_slice = np.full(n - period + 1, np.nan, dtype=np.float64)
    out_slice[full_mask] = (end_vals[full_mask] - prev_vals[full_mask]) / float(period)
    sma[period - 1 :] = out_slice
    return sma


def compute_causal_percentile_rank(values: np.ndarray, lookback: int) -> np.ndarray:
    """Compute strictly causal rolling empirical percentile rank in ``(0, 1]``.

    At index ``t``, compares ``values[t]`` solely against finite values within
    ``[max(0, t - lookback + 1), t]``. Returns ``np.nan`` until at least
    ``min(20, lookback)`` finite observations exist in the causal window.
    """
    if lookback < 1:
        raise ValueError(f"lookback must be >= 1, got {lookback!r}")
    n = len(values)
    ranks = np.full(n, np.nan, dtype=np.float64)
    min_count = min(20, lookback)
    for t in range(n):
        val = float(values[t])
        if not math.isfinite(val):
            continue
        start = max(0, t - lookback + 1)
        window = values[start : t + 1]
        finite_w = window[np.isfinite(window)]
        count = len(finite_w)
        if count < min_count:
            continue
        ranks[t] = float(np.sum(finite_w <= val)) / float(count)
    return ranks


class CausalPivotTracker:
    """Incremental bar-by-bar swing pivot tracker with zero lookahead.

    At bar ``t``, only candidate ``p = t - pivot_right`` is inspected using
    data up to and including index ``t``.
    """

    def __init__(
        self,
        pivot_left: int,
        pivot_right: int,
        min_pivot_swing_atr: float = 0.0,
    ) -> None:
        if pivot_left < 1 or pivot_right < 1:
            raise ValueError("pivot_left and pivot_right must be >= 1")
        if min_pivot_swing_atr < 0.0 or not math.isfinite(min_pivot_swing_atr):
            raise ValueError("min_pivot_swing_atr must be finite and >= 0")

        self.pivot_left = pivot_left
        self.pivot_right = pivot_right
        self.min_pivot_swing_atr = min_pivot_swing_atr

        self.confirmed_highs: list[Pivot] = []
        self.confirmed_lows: list[Pivot] = []
        self.major_highs: list[Pivot] = []
        self.major_lows: list[Pivot] = []

    def update(
        self,
        t: int,
        highs: np.ndarray,
        lows: np.ndarray,
        atr_t: float,
    ) -> list[Pivot]:
        """Inspect candidate pivot ``t - pivot_right`` using only bars ``<= t``.

        Returns the list of newly confirmed *major* pivots (passing
        ``min_pivot_swing_atr``) discovered on bar ``t``.
        """
        p = t - self.pivot_right
        if p < self.pivot_left:
            return []

        left_start = p - self.pivot_left
        new_major: list[Pivot] = []
        use_swing_filter = self.min_pivot_swing_atr > 0.0
        atr_valid = math.isfinite(atr_t) and atr_t > 0.0
        prev_major_high = self.major_highs[-1] if self.major_highs else None
        prev_major_low = self.major_lows[-1] if self.major_lows else None

        cand_h = float(highs[p])
        is_high = (
            cand_h >= float(np.max(highs[left_start:p]))
            and cand_h > float(np.max(highs[p + 1 : t + 1]))
        )
        if is_high:
            hp = Pivot(index=p, confirm_index=t, price=cand_h, kind="HIGH")
            self.confirmed_highs.append(hp)
            if not use_swing_filter:
                self.major_highs.append(hp)
                new_major.append(hp)
            elif atr_valid:
                last_opp = prev_major_low
                if last_opp is None or (cand_h - last_opp.price) >= self.min_pivot_swing_atr * atr_t:
                    self.major_highs.append(hp)
                    new_major.append(hp)

        cand_l = float(lows[p])
        is_low = (
            cand_l <= float(np.min(lows[left_start:p]))
            and cand_l < float(np.min(lows[p + 1 : t + 1]))
        )
        if is_low:
            lp = Pivot(index=p, confirm_index=t, price=cand_l, kind="LOW")
            self.confirmed_lows.append(lp)
            if not use_swing_filter:
                self.major_lows.append(lp)
                new_major.append(lp)
            elif atr_valid:
                last_opp = prev_major_high
                if last_opp is None or (last_opp.price - cand_l) >= self.min_pivot_swing_atr * atr_t:
                    self.major_lows.append(lp)
                    new_major.append(lp)

        return new_major
