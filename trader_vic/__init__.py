"""Vendored minimal Trader Vic core modules for BTC-only dynamic box engine."""

from .config import StrategyMode, TraderVicConfig
from .detector import CausalPivotTracker, TraderVicStrategy
from .indicators import compute_ema, compute_rolling_sma, compute_wilder_atr
from .types import Pivot, SignalEvent

__all__ = [
    "StrategyMode",
    "TraderVicConfig",
    "TraderVicStrategy",
    "CausalPivotTracker",
    "compute_ema",
    "compute_rolling_sma",
    "compute_wilder_atr",
    "Pivot",
    "SignalEvent",
]
