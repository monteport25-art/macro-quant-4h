"""Core immutable data models and report containers for Trader Vic."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

import pandas as pd

from trader_vic.config import TraderVicConfig


@dataclass(frozen=True)
class Pivot:
    """A causally confirmed swing high or swing low."""

    index: int
    confirm_index: int
    price: float
    kind: Literal["HIGH", "LOW"]


@dataclass(frozen=True)
class StrictTrendline:
    """Strict Trader Vic trendline guaranteed not to pierce intermediate bars."""

    kind: Literal["UP", "DOWN"]
    start_idx: int
    start_price: float
    second_idx: int
    second_price: float
    peak_or_trough_idx: int
    slope: float

    def value_at(self, bar_idx: int) -> float:
        """Evaluate the trendline price at ``bar_idx``."""
        return self.start_price + self.slope * (bar_idx - self.start_idx)


@dataclass(frozen=True)
class SignalEvent:
    """Engine-agnostic signal emitted on bar close."""

    bar_index: int
    timestamp: Any
    direction: int
    signal_type: str
    action: str
    weight: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_dist: float
    atr: float
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize event into a plain JSON-friendly dict."""
        return {
            "bar_index": self.bar_index,
            "timestamp": (
                self.timestamp.isoformat()
                if hasattr(self.timestamp, "isoformat")
                else self.timestamp
            ),
            "direction": self.direction,
            "signal_type": self.signal_type,
            "action": self.action,
            "weight": self.weight,
            "entry_price": self.entry_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "risk_dist": self.risk_dist,
            "atr": self.atr,
            "meta": dict(self.meta),
        }


@dataclass(frozen=True)
class SignalOutput:
    """Container pairing aligned bar-level signals with discrete events."""

    signals_df: pd.DataFrame
    events: list[SignalEvent]
    config: TraderVicConfig


@dataclass(frozen=True)
class TradeRecord:
    """Completed trade record produced by the standalone evaluator."""

    direction: int
    entry_index: int
    entry_timestamp: Any
    exit_index: int
    exit_timestamp: Any
    entry_price: float
    exit_price: float
    stop_loss: float
    take_profit: float
    qty: float
    max_weight: float
    scaled_in: bool
    entry_signal_types: tuple[str, ...]
    exit_reason: str
    gross_pnl: float
    fees: float
    net_pnl: float
    r_multiple: float


@dataclass(frozen=True)
class BacktestMetrics:
    """Summary performance metrics for a single strategy mode."""

    mode: str
    initial_equity: float
    final_equity: float
    total_return_pct: float
    max_drawdown_pct: float
    win_rate_pct: float
    profit_factor: float
    sharpe_ratio: float
    num_trades: int
    avg_r_multiple: float
    total_fees: float
    num_events: int
    num_scaled_trades: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "initial_equity": self.initial_equity,
            "final_equity": self.final_equity,
            "total_return_pct": self.total_return_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "win_rate_pct": self.win_rate_pct,
            "profit_factor": self.profit_factor,
            "sharpe_ratio": self.sharpe_ratio,
            "num_trades": self.num_trades,
            "avg_r_multiple": self.avg_r_multiple,
            "total_fees": self.total_fees,
            "num_events": self.num_events,
            "num_scaled_trades": self.num_scaled_trades,
        }


@dataclass(frozen=True)
class ComparisonReport:
    """Side-by-side comparison across ONLY_2B, ONLY_123, and COMBINED modes."""

    results: dict[str, BacktestMetrics]
    trades: dict[str, list[TradeRecord]]
    equity_curves: dict[str, pd.Series]

    def to_dataframe(self) -> pd.DataFrame:
        rows = [metrics.to_dict() for metrics in self.results.values()]
        return pd.DataFrame(rows).set_index("mode")

    def to_markdown(self) -> str:
        headers = [
            "Mode",
            "Return %",
            "Max DD %",
            "Win Rate %",
            "PF",
            "Sharpe",
            "Trades",
            "Scaled",
            "Avg R",
            "Fees",
        ]
        lines = [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(["---"] * len(headers)) + " |",
        ]
        for m in self.results.values():
            pf_str = "inf" if m.profit_factor == float("inf") else f"{m.profit_factor:.2f}"
            lines.append(
                f"| `{m.mode}` | {m.total_return_pct:+.2f}% | {m.max_drawdown_pct:.2f}% | "
                f"{m.win_rate_pct:.2f}% | {pf_str} | {m.sharpe_ratio:.2f} | "
                f"{m.num_trades} | {m.num_scaled_trades} | {m.avg_r_multiple:+.2f} | "
                f"{m.total_fees:.2f} |"
            )
        return "\n".join(lines)
