"""Strict Trader Vic trendline construction (lower/upper convex hull edge)."""

from __future__ import annotations

import numpy as np

from trader_vic.types import StrictTrendline

_TIE_TOL = 1e-12


def compute_strict_uptrend_line(
    lows: np.ndarray,
    anchor_idx: int,
    peak_idx: int,
    min_span: int = 2,
) -> StrictTrendline | None:
    """Build the strict rising trendline from ``anchor_idx`` before ``peak_idx``.

    The selected line minimizes slope among all intermediate lows
    ``anchor_idx < i < peak_idx``, guaranteeing it never pierces any low in
    ``[anchor_idx, peak_idx - 1]``. Tie-breaks toward the largest ``i`` so the
    trendline is as tight as possible.
    """
    if anchor_idx < 0 or peak_idx >= len(lows):
        return None
    if peak_idx - anchor_idx < max(2, min_span):
        return None

    l0 = float(lows[anchor_idx])
    best_i = -1
    best_slope = float("inf")

    for i in range(anchor_idx + 1, peak_idx):
        slope = (float(lows[i]) - l0) / float(i - anchor_idx)
        if slope < best_slope - _TIE_TOL or (
            abs(slope - best_slope) <= _TIE_TOL and i > best_i
        ):
            best_slope = slope
            best_i = i

    if best_i == -1 or best_slope <= 0.0:
        return None

    return StrictTrendline(
        kind="UP",
        start_idx=anchor_idx,
        start_price=l0,
        second_idx=best_i,
        second_price=float(lows[best_i]),
        peak_or_trough_idx=peak_idx,
        slope=best_slope,
    )


def compute_strict_downtrend_line(
    highs: np.ndarray,
    anchor_idx: int,
    trough_idx: int,
    min_span: int = 2,
) -> StrictTrendline | None:
    """Build the strict falling trendline from ``anchor_idx`` before ``trough_idx``.

    The selected line maximizes slope among all intermediate highs
    ``anchor_idx < i < trough_idx``, guaranteeing it never pierces any high in
    ``[anchor_idx, trough_idx - 1]``. Tie-breaks toward the largest ``i`` so the
    trendline is as tight as possible.
    """
    if anchor_idx < 0 or trough_idx >= len(highs):
        return None
    if trough_idx - anchor_idx < max(2, min_span):
        return None

    h0 = float(highs[anchor_idx])
    best_i = -1
    best_slope = float("-inf")

    for i in range(anchor_idx + 1, trough_idx):
        slope = (float(highs[i]) - h0) / float(i - anchor_idx)
        if slope > best_slope + _TIE_TOL or (
            abs(slope - best_slope) <= _TIE_TOL and i > best_i
        ):
            best_slope = slope
            best_i = i

    if best_i == -1 or best_slope >= 0.0:
        return None

    return StrictTrendline(
        kind="DOWN",
        start_idx=anchor_idx,
        start_price=h0,
        second_idx=best_i,
        second_price=float(highs[best_i]),
        peak_or_trough_idx=trough_idx,
        slope=best_slope,
    )
