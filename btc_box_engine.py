"""BTC-ONLY Dynamic Shifting Box + Big Fish Radar live signal & ledger engine.

Matches the verified B-version Golden Main architecture:
  - Dynamic Shifting Box (1D settled): >=5 days, width 3.5%~10.0%, daily close >0.8% kills old box.
  - Big Fish Radar direction gate + 1D EMA20 anti-falling-knife guard for BIG_FISH_LONG.
  - Chop Box Entry (Method C: 48h 15m MACD/RSI(60/40) div + 4H 2B/1-2-3): SL outside box by 0.25x 1D ATR,
    TP at opposite box edge (10% inside), R:R >= 1.2, risk 2% (CHOP_RISK_PCT).
  - Big Fish Entry (4H S/R + 15m MACD div + vol>=1.2x + rejection wick>=50%, raw SL<=1.2%): if inside active box,
    SL placed 0.5% outside box & BE/trail held off until box breaks; uncapped 100% runner
    (+2R BE + 3.5x 1D ATR trail + RADAR_FLIP exit), risk 6% (BF_RISK_PCT).
  - Risk-preserving sizing: qty = min(equity * risk_pct / stop_dist, equity * max_lev / entry).
"""

from __future__ import annotations

import csv
import logging
import math
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

import quant_extras as qx
from trader_vic import (
    CausalPivotTracker,
    Pivot,
    SignalEvent,
    StrategyMode,
    TraderVicConfig,
    TraderVicStrategy,
    compute_ema,
    compute_rolling_sma,
    compute_wilder_atr,
)

logger = logging.getLogger("btc_box_engine")

UTC_TZ = timezone.utc
TW_TZ = timezone(timedelta(hours=8))
NY_TZ_NAME = "America/New_York"

SYMBOL = "BTCUSDT"
ETH_SYMBOL = "ETHUSDT"
BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache" / "candles_btc"
ETH_CACHE_DIR = BASE_DIR / ".cache" / "candles_eth"

# Portfolio independent sub-account allocation (50% BTC / 50% ETH)
BTC_ALLOC_PCT = float(os.getenv("BTC_ALLOC_PCT", "0.50"))
ETH_ALLOC_PCT = float(os.getenv("ETH_ALLOC_PCT", "0.50"))

# Verified BTC B-version Golden Main parameters
CHOP_RISK_PCT = float(os.getenv("CHOP_RISK_PCT", "0.02"))
BF_RISK_PCT = float(os.getenv("BF_RISK_PCT", "0.06"))

# Verified BTC Option 1 upgrade (BF: M0_AND_Wick | CHOP: M0_OR_S2_RSI, 5Y +709.6% / -23.8% / Cal 29.88)
BTC_BF_WICK_ENABLED = os.getenv("BTC_BF_WICK_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
BTC_BF_WICK_MIN_REJ = float(os.getenv("BTC_BF_WICK_MIN_REJ", "0.50"))
BTC_CHOP_RSI_ENABLED = os.getenv("BTC_CHOP_RSI_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
BTC_CHOP_RSI_PERIOD = int(os.getenv("BTC_CHOP_RSI_PERIOD", "14"))
BTC_CHOP_RSI_HIGH_THR = float(os.getenv("BTC_CHOP_RSI_HIGH_THR", "60.0"))
BTC_CHOP_RSI_LOW_THR = float(os.getenv("BTC_CHOP_RSI_LOW_THR", "40.0"))
BTC_CHOP_RSI_PULLBACK = float(os.getenv("BTC_CHOP_RSI_PULLBACK", "5.0"))
BTC_CHOP_RSI_DIV_MIN = float(os.getenv("BTC_CHOP_RSI_DIV_MIN", "3.0"))
M15_DIV_SIGNAL_TYPES = ("MTF_15M_DIV", "MTF_15M_RSI_DIV")

# Verified ETH Old V1 parameters (Tight A <=1.2% + Chop C 3R + EMA20 anti-falling-knife)
# + Verified 48h box-edge upgrade: inside ETH's own 1D dynamic box (d5_w15) outer 20%, allow
#   peak-bar volume >=1.5x for 15m MACD divergence paired with 4H 2B/1-2-3 (2Y +429.4% / 5Y +844.0%).
ETH_CHOP_RISK_PCT = float(os.getenv("ETH_CHOP_RISK_PCT", "0.02"))
ETH_BF_RISK_PCT = float(os.getenv("ETH_BF_RISK_PCT", "0.03"))
ETH_EXP_RISK_PCT = float(os.getenv("ETH_EXP_RISK_PCT", "0.025"))
ETH_CHOP_TP_R = 3.0
ETH_EDGE_PEAK_VOL_ENABLED = os.getenv("ETH_EDGE_PEAK_VOL_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
ETH_BOX_MAX_WIDTH_PCT = float(os.getenv("ETH_BOX_MAX_WIDTH_PCT", "15.0"))
ETH_EDGE_ZONE = float(os.getenv("ETH_EDGE_ZONE", "0.20"))
ETH_EDGE_PEAK_VOL_MULT = float(os.getenv("ETH_EDGE_PEAK_VOL_MULT", "1.5"))

MAX_LEVERAGE = float(os.getenv("MAX_LEVERAGE", "20.0"))
MAKER_FEE = 0.0002          # 0.02% limit TP
TAKER_FEE = 0.0005          # 0.05% market / SL
SLIPPAGE_PCT = 0.0001       # 0.01% adverse slippage

BOX_MIN_DAYS = int(os.getenv("BOX_MIN_DAYS", "5"))
BOX_MAX_WIDTH_PCT = float(os.getenv("BOX_MAX_WIDTH_PCT", "10.0"))
BOX_MIN_WIDTH_PCT = 3.5
BOX_BREAK_BUF_PCT = 0.8
BOX_INTRADAY_4H_BREAK = os.getenv("BOX_INTRADAY_4H_BREAK", "1").strip().lower() not in ("0", "false", "no", "off")
BOX_IMPULSE_BODY_PCT = 4.5
BOX_CHOP_SL_ATR_BUF = 0.25
BOX_CHOP_TP_INSET = 0.10
BOX_CHOP_MIN_RR = 1.2
BOX_FAST15M_EDGE_ZONE = float(os.getenv("BOX_FAST15M_EDGE_ZONE", "0.20"))
CHOP_SPLIT_TP_ENABLED = os.getenv("CHOP_SPLIT_TP_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
CHOP_SPLIT_TP_RATIO = float(os.getenv("CHOP_SPLIT_TP_RATIO", "0.50"))
CHOP_SPLIT_MACRO_ALIGNED = os.getenv("CHOP_SPLIT_MACRO_ALIGNED", "1").strip().lower() not in ("0", "false", "no", "off")
CHOP_RUNNER_TRAIL_ATR_MULT = float(os.getenv("CHOP_RUNNER_TRAIL_ATR_MULT", "3.5"))
BF_BOX_SL_PCT_BUF = 0.005   # 0.5% outside dynamic box
BF_MAX_RAW_SL_PCT = 0.012   # 1.2% raw 15m stop cap for BF_A12
BF_BE_R = 2.0
BF_TRAIL_ATR_MULT = 3.5
EXP_RISK_PCT = float(os.getenv("EXP_RISK_PCT", "0.04"))   # 4% risk for expectation-aligned box-edge runners
EXP_BOX_EDGE_ZONE = 0.35    # top 35% (bearish) / bottom 35% (bullish) of dynamic box
EXPECTATION_BIAS_OVERRIDE = os.getenv("EXPECTATION_BIAS_OVERRIDE", "AUTO").strip().upper()
ARM_WINDOW_15M_BARS = 192   # 48h dual-confirmation window
MAX_ENTRY_BAR_AGE_MIN = float(os.getenv("MAX_ENTRY_BAR_AGE_MIN", "45.0"))
ENTRY_CATCHUP_BARS = max(1, int(os.getenv("ENTRY_CATCHUP_BARS", "3")))
ENTRY_CATCHUP_MAX_ADVERSE_PCT = float(os.getenv("ENTRY_CATCHUP_MAX_ADVERSE_PCT", "0.005"))

LEDGER_COLUMNS = [
    "signal_id",
    "recorded_at_tw",
    "entry_time_tw",
    "entry_ts_ms",
    "symbol",
    "gear",
    "strategy",
    "direction",
    "status",
    "entry_box_id",
    "entry_price",
    "initial_sl",
    "current_sl",
    "take_profit",
    "extreme_price",
    "be_done",
    "qty",
    "notional_usd",
    "leverage",
    "risk_pct",
    "risk_usd",
    "exit_time_tw",
    "exit_price",
    "fee_usd",
    "realized_pnl_usd",
    "realized_r",
    "cum_pnl_usd",
    "last_updated_tw",
    "tp_done",
    "partial_ts_ms",
    "partial_pnl_usd",
    "partial_fee_usd",
    "last_reconciled_ts_ms",
    "notes",
]


def fmt_tw(dt_utc: datetime) -> str:
    return dt_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


def is_us_holiday_thin_liquidity(dt_utc: datetime) -> bool:
    ny = pd.Timestamp(dt_utc).tz_convert(NY_TZ_NAME)
    return bool((ny.month == 12 and ny.day in (24, 25, 26, 31)) or (ny.month == 1 and ny.day == 1))


def holiday_unlock_utc(dt_utc: datetime) -> Optional[datetime]:
    """Return the UTC timestamp when the current US holiday thin-liquidity pause ends."""
    if not is_us_holiday_thin_liquidity(dt_utc):
        return None
    ny = pd.Timestamp(dt_utc).tz_convert(NY_TZ_NAME)
    cand = ny.normalize() + pd.Timedelta(days=1)
    for _ in range(7):
        cand_utc = cand.tz_convert("UTC").to_pydatetime()
        if not is_us_holiday_thin_liquidity(cand_utc):
            return cand_utc
        cand = cand + pd.Timedelta(days=1)
    return None


def _summarize_48h_signal_side(
    events: List[SignalEvent],
    direction: int,
    lookback: int,
    t_last: int,
    df_15m: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
) -> Tuple[bool, Optional[float], bool]:
    """Display-only summary: (has_signal, age_hours_of_latest, orig_sl_already_breached)."""
    cands = [e for e in events if e.bar_index >= lookback and e.direction == direction]
    if not cands:
        return False, None, False
    ev = max(cands, key=lambda e: e.bar_index)
    age_h = max(0.0, (t_last - ev.bar_index) * 0.25)
    sl = float(ev.stop_loss)
    breached = False
    if ev.bar_index < t_last:
        if direction == 1:
            breached = bool(float(df_15m["low"].iloc[ev.bar_index + 1 : t_last + 1].min()) <= sl)
        else:
            breached = bool(float(df_15m["high"].iloc[ev.bar_index + 1 : t_last + 1].max()) >= sl)
    if not breached and active_15m is not None:
        if direction == 1:
            breached = bool(float(active_15m["low"]) <= sl)
        else:
            breached = bool(float(active_15m["high"]) >= sl)
    return True, age_h, breached


# ==============================================================================
# 1. US-Runner-Safe Incremental Binance Spot Fetcher (data-api.binance.vision)
# ==============================================================================

def _fetch_binance_klines_paginated(
    binance: qx.BinanceSpotClient,
    interval: str,
    target_bars: int,
    bar_ms: int,
    cache_name: str,
    symbol: str = SYMBOL,
    cache_dir: Path = CACHE_DIR,
) -> pd.DataFrame:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{symbol}_{cache_name}.csv"
    now_ms = int(time.time() * 1000)

    cached_rows: Dict[int, Tuple[float, float, float, float, float]] = {}
    if cache_path.exists():
        try:
            cdf = pd.read_csv(cache_path)
            for _, r in cdf.iterrows():
                ts_i = int(r["open_time_ms"])
                if ts_i + bar_ms <= now_ms:
                    cached_rows[ts_i] = (
                        float(r["open"]), float(r["high"]), float(r["low"]),
                        float(r["close"]), float(r["volume"]),
                    )
        except Exception:
            cached_rows = {}

    have_enough = len(cached_rows) >= target_bars
    if have_enough:
        latest_cached = max(cached_rows.keys())
        gap_bars = int(max(0, (now_ms - latest_cached) // bar_ms)) + 5
        req_bars = min(target_bars, max(10, gap_bars))
    else:
        req_bars = target_bars

    fetched: Dict[int, Tuple[float, float, float, float, float]] = {}
    end_time: Optional[int] = None
    max_pages = max(1, int(math.ceil((req_bars + 5) / 990.0)))

    try:
        for _ in range(max_pages):
            limit = min(1000, max(20, req_bars - len(fetched) + 5))
            params: Dict[str, Any] = {"symbol": symbol, "interval": interval, "limit": limit}
            if end_time is not None:
                params["endTime"] = end_time
            data = binance._get("/api/v3/klines", params)
            if not isinstance(data, list) or not data:
                break
            oldest: Optional[int] = None
            for k in data:
                open_ms = int(k[0])
                close_ms = int(k[6])
                if oldest is None or open_ms < oldest:
                    oldest = open_ms
                if close_ms < now_ms:  # STRICT ZERO-REPAINT
                    fetched[open_ms] = (float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]))
            if len(fetched) >= req_bars or len(data) < limit or oldest is None:
                break
            end_time = oldest - 1
            time.sleep(0.05)
    except Exception as exc:
        if not cached_rows:
            raise
        logger.warning(
            "Binance %s %s fetch failed; falling back to local cache (%d bars): %s",
            symbol, interval, len(cached_rows), exc,
        )

    merged = {**cached_rows, **fetched}
    if not merged:
        raise RuntimeError(f"No settled {interval} klines available for {symbol}")

    keep_ts = sorted(merged.keys())[-max(target_bars, len(merged) if len(merged) <= target_bars + 500 else target_bars + 500):]
    recs = [
        {
            "open_time_ms": ts_i,
            "open": merged[ts_i][0],
            "high": merged[ts_i][1],
            "low": merged[ts_i][2],
            "close": merged[ts_i][3],
            "volume": merged[ts_i][4],
        }
        for ts_i in keep_ts
    ]
    out_raw = pd.DataFrame(recs)
    out_raw.to_csv(cache_path, index=False, encoding="utf-8")

    out = out_raw.copy()
    out.index = pd.to_datetime(out["open_time_ms"], unit="ms", utc=True)
    out = out[["open", "high", "low", "close", "volume"]].astype(np.float64)
    return out


def fetch_spot_frames(
    binance: qx.BinanceSpotClient,
    symbol: str = SYMBOL,
    cache_dir: Path = CACHE_DIR,
    n_15m: int = 2500,
    n_4h: int = 1200,
    n_1d: int = 400,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, Optional[Dict[str, Any]]]:
    """Fetch strictly settled Spot 15m/4H/1D frames + live active 15m bar for any Binance Spot symbol."""
    df_15m = _fetch_binance_klines_paginated(binance, "15m", n_15m, 15 * 60 * 1000, "15m", symbol=symbol, cache_dir=cache_dir)
    df_4h = _fetch_binance_klines_paginated(binance, "4h", n_4h, 4 * 3600 * 1000, "4h", symbol=symbol, cache_dir=cache_dir)
    df_1d = _fetch_binance_klines_paginated(binance, "1d", n_1d, 24 * 3600 * 1000, "1d", symbol=symbol, cache_dir=cache_dir)

    active_15m: Optional[Dict[str, Any]] = None
    try:
        now_ms = int(time.time() * 1000)
        data = binance._get("/api/v3/klines", {"symbol": symbol, "interval": "15m", "limit": 2})
        if isinstance(data, list):
            for b in reversed(data):
                if int(b[6]) >= now_ms:
                    active_15m = {
                        "open_time_ms": int(b[0]),
                        "open": float(b[1]),
                        "high": float(b[2]),
                        "low": float(b[3]),
                        "close": float(b[4]),
                        "volume": float(b[5]),
                    }
                    break
    except Exception:
        active_15m = None

    return df_15m, df_4h, df_1d, active_15m


def fetch_btc_spot_frames(
    binance: qx.BinanceSpotClient,
    n_15m: int = 2500,
    n_4h: int = 1200,
    n_1d: int = 400,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, Optional[Dict[str, Any]]]:
    return fetch_spot_frames(binance, symbol=SYMBOL, cache_dir=CACHE_DIR, n_15m=n_15m, n_4h=n_4h, n_1d=n_1d)


def fetch_eth_spot_frames(
    binance: qx.BinanceSpotClient,
    n_15m: int = 2500,
    n_4h: int = 1200,
    n_1d: int = 400,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, Optional[Dict[str, Any]]]:
    return fetch_spot_frames(binance, symbol=ETH_SYMBOL, cache_dir=ETH_CACHE_DIR, n_15m=n_15m, n_4h=n_4h, n_1d=n_1d)


# ==============================================================================
# 2. Dynamic Shifting Box State Machine & Indicators (Exact Backtest Parity)
# ==============================================================================

def detect_shifting_boxes_1d(
    df1d: pd.DataFrame,
    min_days: int = BOX_MIN_DAYS,
    max_width_pct: float = BOX_MAX_WIDTH_PCT,
    min_width_pct: float = BOX_MIN_WIDTH_PCT,
    break_buf_pct: float = BOX_BREAK_BUF_PCT,
    impulse_body_pct: float = BOX_IMPULSE_BODY_PCT,
    df_4h: Optional[pd.DataFrame] = None,
    intraday_4h_break: bool = BOX_INTRADAY_4H_BREAK,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    """Strictly causal 1D dynamic shifting-box state machine with deterministic date-based IDs
    and permanent 4H-close break invalidation (preventing midnight resurrection)."""
    n = len(df1d)
    o = df1d["open"].to_numpy(dtype=np.float64)
    h = df1d["high"].to_numpy(dtype=np.float64)
    l = df1d["low"].to_numpy(dtype=np.float64)
    c = df1d["close"].to_numpy(dtype=np.float64)
    idx = df1d.index

    use_4h = bool(intraday_4h_break and df_4h is not None and len(df_4h) > 0)
    o4_ns = df_4h.index.as_unit("ns").asi8 if use_4h else np.array([], dtype=np.int64)
    c4_ns = (df_4h.index + pd.Timedelta(hours=4)).as_unit("ns").asi8 if use_4h else np.array([], dtype=np.int64)
    close4 = df_4h["close"].to_numpy(dtype=np.float64) if use_4h else np.array([], dtype=np.float64)
    d1_start_ns = idx.as_unit("ns").asi8
    d1_end_ns = (idx + pd.Timedelta(hours=24)).as_unit("ns").asi8

    active = np.zeros(n, dtype=bool)
    b_hi = np.full(n, np.nan, dtype=np.float64)
    b_lo = np.full(n, np.nan, dtype=np.float64)
    b_id = np.full(n, -1, dtype=np.int64)

    cur_id = -1
    in_box = False
    cur_hi = np.nan
    cur_lo = np.nan
    cand_start = 0
    box_open_i = -1
    boxes_log: List[Dict[str, Any]] = []

    for i in range(n):
        body_pct = abs(c[i] - o[i]) / max(o[i], 1e-9) * 100.0
        if in_box:
            brk_4h = None
            if use_4h:
                brk_4h = _find_first_4h_box_break(
                    o4_ns=o4_ns,
                    c4_ns=c4_ns,
                    close4=close4,
                    day_start_ns=int(d1_start_ns[i]),
                    day_end_ns=int(d1_end_ns[i]),
                    max_close_ns=int(d1_end_ns[i]),
                    box_hi=float(cur_hi),
                    box_lo=float(cur_lo),
                    break_buf_pct=break_buf_pct,
                )
            broke_up = c[i] > cur_hi * (1.0 + break_buf_pct / 100.0)
            broke_dn = c[i] < cur_lo * (1.0 - break_buf_pct / 100.0)
            if brk_4h is not None or broke_up or broke_dn:
                if brk_4h is not None:
                    bdir_str = "UP_4H" if brk_4h[1] == "UP" else "DN_4H"
                else:
                    bdir_str = "UP" if broke_up else "DN"
                boxes_log.append({
                    "id": cur_id,
                    "start": idx[box_open_i].strftime("%Y-%m-%d"),
                    "end": idx[i - 1].strftime("%Y-%m-%d"),
                    "days": i - box_open_i,
                    "lo": float(cur_lo),
                    "hi": float(cur_hi),
                    "width_pct": float((cur_hi / cur_lo - 1.0) * 100.0),
                    "break_dir": bdir_str,
                })
                in_box = False
                cur_hi = np.nan
                cur_lo = np.nan
                cand_start = i + 1
                continue
            new_hi = max(cur_hi, h[i])
            new_lo = min(cur_lo, l[i])
            if (new_hi / new_lo - 1.0) * 100.0 <= max_width_pct:
                cur_hi, cur_lo = new_hi, new_lo
            active[i] = True
            b_hi[i] = cur_hi
            b_lo[i] = cur_lo
            b_id[i] = cur_id
        else:
            if body_pct >= impulse_body_pct:
                cand_start = i + 1
                continue
            if i - cand_start + 1 >= min_days:
                s0 = max(cand_start, i - min_days + 1)
                w_hi = float(np.max(h[s0 : i + 1]))
                w_lo = float(np.min(l[s0 : i + 1]))
                w_pct = (w_hi / w_lo - 1.0) * 100.0
                net_drift = abs(c[i] - o[s0]) / max(w_hi - w_lo, 1e-9)
                has_up = bool(np.any(c[s0 : i + 1] > o[s0 : i + 1]))
                has_dn = bool(np.any(c[s0 : i + 1] < o[s0 : i + 1]))
                if min_width_pct <= w_pct <= max_width_pct and net_drift <= 0.65 and has_up and has_dn:
                    cur_id = int(idx[s0].strftime("%Y%m%d"))
                    in_box = True
                    cur_hi = w_hi
                    cur_lo = w_lo
                    box_open_i = s0
                    active[i] = True
                    b_hi[i] = cur_hi
                    b_lo[i] = cur_lo
                    b_id[i] = cur_id

    if in_box:
        boxes_log.append({
            "id": cur_id,
            "start": idx[box_open_i].strftime("%Y-%m-%d"),
            "end": idx[n - 1].strftime("%Y-%m-%d"),
            "days": n - box_open_i,
            "lo": float(cur_lo),
            "hi": float(cur_hi),
            "width_pct": float((cur_hi / cur_lo - 1.0) * 100.0),
            "break_dir": "ACTIVE",
        })
    return active, b_hi, b_lo, b_id, boxes_log


def _find_first_4h_box_break(
    o4_ns: np.ndarray,
    c4_ns: np.ndarray,
    close4: np.ndarray,
    day_start_ns: int,
    day_end_ns: Optional[int],
    max_close_ns: int,
    box_hi: float,
    box_lo: float,
    break_buf_pct: float = BOX_BREAK_BUF_PCT,
) -> Optional[Tuple[int, str, float, float]]:
    """Return the first settled 4H close beyond +-break_buf_pct of the active box within the UTC day."""
    up_lvl = box_hi * (1.0 + break_buf_pct / 100.0)
    dn_lvl = box_lo * (1.0 - break_buf_pct / 100.0)
    j = int(np.searchsorted(o4_ns, day_start_ns, side="left"))
    n4 = len(o4_ns)
    while j < n4:
        if day_end_ns is not None and int(o4_ns[j]) >= day_end_ns:
            break
        c_ts = int(c4_ns[j])
        if c_ts > max_close_ns:
            break
        c_val = float(close4[j])
        if c_val > up_lvl:
            return (c_ts, "UP", c_val, float(up_lvl))
        if c_val < dn_lvl:
            return (c_ts, "DN", c_val, float(dn_lvl))
        j += 1
    return None


def align_dynamic_boxes_to_15m(
    bar_idx_15m: pd.DatetimeIndex,
    df_1d: pd.DataFrame,
    active_1d: np.ndarray,
    hi_1d: np.ndarray,
    lo_1d: np.ndarray,
    id_1d: np.ndarray,
    df_4h: Optional[pd.DataFrame] = None,
    break_buf_pct: float = BOX_BREAK_BUF_PCT,
    intraday_4h_break: bool = BOX_INTRADAY_4H_BREAK,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, Optional[Tuple[int, str, float, float, int, float, float]]]:
    c1_ns = (df_1d.index + pd.Timedelta(hours=24)).as_unit("ns").asi8
    cb_ns = (bar_idx_15m + pd.Timedelta(minutes=15)).as_unit("ns").asi8
    pos = np.searchsorted(c1_ns, cb_ns, side="right") - 1
    n = len(bar_idx_15m)
    out_act = np.zeros(n, dtype=bool)
    out_hi = np.full(n, np.nan, dtype=np.float64)
    out_lo = np.full(n, np.nan, dtype=np.float64)
    out_id = np.full(n, -1, dtype=np.int64)
    v = pos >= 0
    out_act[v] = active_1d[pos[v]]
    out_hi[v] = hi_1d[pos[v]]
    out_lo[v] = lo_1d[pos[v]]
    out_id[v] = id_1d[pos[v]]

    last_day_break: Optional[Tuple[int, str, float, float, int, float, float]] = None
    if intraday_4h_break and df_4h is not None and len(df_4h) > 0 and n > 0 and np.any(v):
        o4_ns = df_4h.index.as_unit("ns").asi8
        c4_ns = (df_4h.index + pd.Timedelta(hours=4)).as_unit("ns").asi8
        close4 = df_4h["close"].to_numpy(dtype=np.float64)
        max_cb_ns = int(cb_ns[-1])
        last_pos_idx = int(len(df_1d) - 1)
        for p_raw in np.unique(pos[v]):
            p = int(p_raw)
            if not active_1d[p]:
                continue
            day_start_ns = int(c1_ns[p])
            day_end_ns = int(c1_ns[p + 1]) if (p + 1) < len(c1_ns) else None
            brk = _find_first_4h_box_break(
                o4_ns=o4_ns,
                c4_ns=c4_ns,
                close4=close4,
                day_start_ns=day_start_ns,
                day_end_ns=day_end_ns,
                max_close_ns=max_cb_ns,
                box_hi=float(hi_1d[p]),
                box_lo=float(lo_1d[p]),
                break_buf_pct=break_buf_pct,
            )
            if brk is not None:
                brk_ts_ns, brk_dir, brk_px, brk_lvl = brk
                brk_mask = (pos == p) & (cb_ns >= brk_ts_ns)
                out_act[brk_mask] = False
                out_hi[brk_mask] = np.nan
                out_lo[brk_mask] = np.nan
                out_id[brk_mask] = -1
                if p == last_pos_idx:
                    last_day_break = (
                        int(brk_ts_ns),
                        brk_dir,
                        float(brk_px),
                        float(brk_lvl),
                        int(id_1d[p]),
                        float(lo_1d[p]),
                        float(hi_1d[p]),
                    )

    return out_act, out_hi, out_lo, out_id, last_day_break


def align_radar_to_index(
    bar_index_utc: pd.DatetimeIndex,
    bar_duration: pd.Timedelta,
    radar_daily: pd.DataFrame,
    override_mode: str = "AUTO",
) -> Tuple[np.ndarray, np.ndarray]:
    """Strictly causal alignment of Big Fish Radar daily state (respecting EXIT_GEAR_OVERRIDE)."""
    n = len(bar_index_utc)
    if override_mode == "CHOP_HARVEST":
        return np.zeros(n, dtype=bool), np.zeros(n, dtype=bool)
    if override_mode == "BIG_FISH_LONG":
        return np.ones(n, dtype=bool), np.zeros(n, dtype=bool)
    if override_mode == "BIG_FISH_SHORT":
        return np.zeros(n, dtype=bool), np.ones(n, dtype=bool)
    if override_mode == "BIG_FISH":
        return np.ones(n, dtype=bool), np.ones(n, dtype=bool)

    eff_ny_date = (
        (bar_index_utc + bar_duration).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)
    ).tz_localize(None).normalize()
    radar_ns = pd.DatetimeIndex(radar_daily.index).as_unit("ns").asi8
    eff_ns = pd.DatetimeIndex(eff_ny_date).as_unit("ns").asi8
    pos = np.searchsorted(radar_ns, eff_ns, side="right") - 1
    bfl = np.zeros(n, dtype=bool)
    bfs = np.zeros(n, dtype=bool)
    valid = pos >= 0
    if "big_fish_long_lag1" in radar_daily.columns:
        bfl[valid] = radar_daily["big_fish_long_lag1"].to_numpy(dtype=bool)[pos[valid]]
    if "big_fish_short_lag1" in radar_daily.columns:
        bfs[valid] = radar_daily["big_fish_short_lag1"].to_numpy(dtype=bool)[pos[valid]]
    return bfl, bfs


def align_macro_regime_to_15m(
    bar_index_utc: pd.DatetimeIndex,
    macro_daily: Optional[pd.DataFrame],
) -> np.ndarray:
    """Strictly causal alignment of effective (lag-1) macro regime to 15m bars via NY trading date."""
    n = len(bar_index_utc)
    out = np.full(n, "NEUTRAL", dtype=object)
    if n == 0 or macro_daily is None or len(macro_daily) == 0:
        return out
    col = "regime_lag1" if "regime_lag1" in macro_daily.columns else ("macro_regime" if "macro_regime" in macro_daily.columns else "")
    if not col:
        return out

    idx_m = pd.DatetimeIndex(macro_daily.index)
    if idx_m.tz is not None:
        idx_m = idx_m.tz_convert(NY_TZ_NAME).tz_localize(None)
    idx_m = idx_m.normalize()
    order = np.argsort(idx_m.as_unit("ns").asi8)
    mac_ns = idx_m.as_unit("ns").asi8[order]
    vals_raw = macro_daily[col].to_numpy()[order]

    eff_ny_date = (
        (bar_index_utc + pd.Timedelta(minutes=15)).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)
    ).tz_localize(None).normalize()
    eff_ns = pd.DatetimeIndex(eff_ny_date).as_unit("ns").asi8
    pos = np.searchsorted(mac_ns, eff_ns, side="right") - 1
    for i in range(n):
        p = int(pos[i])
        if p >= 0:
            v = vals_raw[p]
            if v is not None and not (isinstance(v, float) and math.isnan(v)):
                s = str(v).strip().upper()
                if s in ("RISK_ON", "RISK_OFF", "NEUTRAL"):
                    out[i] = s
    return out


def should_split_chop_tp(direction: int, macro_regime: str) -> bool:
    """Return True if a BTC CHOP_BOX TP hit should bank partial profit and trail the runner."""
    if not CHOP_SPLIT_TP_ENABLED or not (0.0 < CHOP_SPLIT_TP_RATIO < 1.0):
        return False
    if not CHOP_SPLIT_MACRO_ALIGNED:
        return True
    reg = (macro_regime or "NEUTRAL").strip().upper()
    if (direction == 1 and reg == "RISK_OFF") or (direction == -1 and reg == "RISK_ON"):
        return False
    return True


def align_daily_atr_to_bars(bar_idx: pd.DatetimeIndex, bar_dur: pd.Timedelta, df_1d: pd.DataFrame) -> np.ndarray:
    a1 = compute_wilder_atr(
        df_1d["high"].to_numpy(dtype=np.float64),
        df_1d["low"].to_numpy(dtype=np.float64),
        df_1d["close"].to_numpy(dtype=np.float64),
        14,
    )
    c1_ns = (df_1d.index + pd.Timedelta(hours=24)).as_unit("ns").asi8
    cb_ns = (bar_idx + bar_dur).as_unit("ns").asi8
    pos = np.searchsorted(c1_ns, cb_ns, side="right") - 1
    out = np.full(len(bar_idx), np.nan, dtype=np.float64)
    v = pos >= 0
    out[v] = a1[pos[v]]
    return out


def align_1d_above_ema(
    bar_idx: pd.DatetimeIndex,
    bar_dur: pd.Timedelta,
    df_1d: pd.DataFrame,
    period: int = 20,
    ema_arr: Optional[np.ndarray] = None,
) -> np.ndarray:
    c1 = df_1d["close"].to_numpy(dtype=np.float64)
    e1 = ema_arr if ema_arr is not None else compute_ema(c1, period)
    ok1 = np.isfinite(e1) & (c1 >= e1)
    c1_ns = (df_1d.index + pd.Timedelta(hours=24)).as_unit("ns").asi8
    cb_ns = (bar_idx + bar_dur).as_unit("ns").asi8
    pos = np.searchsorted(c1_ns, cb_ns, side="right") - 1
    out = np.ones(len(bar_idx), dtype=bool)
    v = pos >= 0
    out[v] = ok1[pos[v]]
    return out


def compute_causal_macd(closes: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Strictly causal MACD(12, 26, 9): returns (dif, hist)."""
    n = len(closes)
    ema12 = compute_ema(closes, 12)
    ema26 = compute_ema(closes, 26)
    dif = ema12 - ema26
    dea = np.full(n, np.nan, dtype=np.float64)
    first_valid = 25
    if n >= first_valid + 9:
        dea[first_valid:] = compute_ema(dif[first_valid:], 9)
    hist = dif - dea
    return dif, hist


def _compute_4h_struct_sr(df_4h: pd.DataFrame) -> Tuple[np.ndarray, List[Tuple[float, ...]], List[Tuple[float, ...]]]:
    """Strictly causal 4H structural resistance/support levels shared by 15m generators."""
    h4 = df_4h["high"].to_numpy(dtype=np.float64)
    l4 = df_4h["low"].to_numpy(dtype=np.float64)
    c4 = df_4h["close"].to_numpy(dtype=np.float64)
    atr4 = compute_wilder_atr(h4, l4, c4, 14)

    n4 = len(df_4h)
    tr4 = CausalPivotTracker(pivot_left=3, pivot_right=2, min_pivot_swing_atr=0.5)
    struct_res_4h: List[Tuple[float, ...]] = [()] * n4
    struct_sup_4h: List[Tuple[float, ...]] = [()] * n4

    def _keep_unique(cands: List[float], tol: float, max_k: int = 6) -> Tuple[float, ...]:
        out: List[float] = []
        for px in reversed(cands):
            if all(abs(px - ex) > tol for ex in out):
                out.append(px)
                if len(out) >= max_k:
                    break
        return tuple(out)

    for j in range(n4):
        cur_a4 = float(atr4[j])
        tr4.update(j, h4, l4, cur_a4)
        if not (math.isfinite(cur_a4) and cur_a4 > 0.0):
            continue
        r_list = [
            p.price for p in tr4.major_highs
            if (j - p.index) <= 120 and p.price >= float(np.max(h4[max(0, p.index - 20) : p.index + 1])) - 1e-12
        ]
        s_list = [
            p.price for p in tr4.major_lows
            if (j - p.index) <= 120 and p.price <= float(np.min(l4[max(0, p.index - 20) : p.index + 1])) + 1e-12
        ]
        struct_res_4h[j] = _keep_unique(r_list, 0.25 * cur_a4, 6)
        struct_sup_4h[j] = _keep_unique(s_list, 0.25 * cur_a4, 6)
    return atr4, struct_res_4h, struct_sup_4h


def compute_causal_wilder_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Strictly causal Wilder RSI(period)."""
    n = len(closes)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out
    deltas = np.diff(closes)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)
    avg_g = float(np.mean(gains[:period]))
    avg_l = float(np.mean(losses[:period]))
    out[period] = 100.0 if avg_l == 0.0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    inv_p = 1.0 / period
    for i in range(period, len(deltas)):
        avg_g = (avg_g * (period - 1) + gains[i]) * inv_p
        avg_l = (avg_l * (period - 1) + losses[i]) * inv_p
        out[i + 1] = 100.0 if avg_l == 0.0 else (0.0 if avg_g == 0.0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l))
    return out


def generate_mtf_15m_div_events(
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    vol_mult: float = 1.2,
    dif_ratio: float = 0.92,
    min_stop_pct: float = 0.006,
    peak_vol_mult: Optional[float] = None,
    peak_vol_long_mask: Optional[np.ndarray] = None,
    peak_vol_short_mask: Optional[np.ndarray] = None,
) -> List[SignalEvent]:
    """Strictly causal 4H S/R + 15m MACD DIF divergence + volume surge generator.

    Optional ``peak_vol_long_mask`` / ``peak_vol_short_mask`` restrict peak-bar volume
    eligibility strictly inside the loop so non-eligible bars never contaminate
    ``used_p1`` or the 8-bar cooldown.
    """
    atr4, struct_res_4h, struct_sup_4h = _compute_4h_struct_sr(df_4h)

    close_4h_ns = (df_4h.index + pd.Timedelta(hours=4)).as_unit("ns").asi8
    close_15m_ns = (df_15m.index + pd.Timedelta(minutes=15)).as_unit("ns").asi8
    map_4h = np.searchsorted(close_4h_ns, close_15m_ns, side="right") - 1

    h15 = df_15m["high"].to_numpy(dtype=np.float64)
    l15 = df_15m["low"].to_numpy(dtype=np.float64)
    c15 = df_15m["close"].to_numpy(dtype=np.float64)
    v15 = df_15m["volume"].to_numpy(dtype=np.float64)
    atr15 = compute_wilder_atr(h15, l15, c15, 14)
    vol_sma15 = compute_rolling_sma(v15, 20)
    dif, hist = compute_causal_macd(c15)

    tr15 = CausalPivotTracker(pivot_left=3, pivot_right=2, min_pivot_swing_atr=0.3)
    for t in range(len(df_15m)):
        tr15.update(t, h15, l15, float(atr15[t]))

    ph_list: List[Pivot] = tr15.major_highs
    pl_list: List[Pivot] = tr15.major_lows
    hi_end = hi_start = lo_end = lo_start = 0
    used_p1_h: set[int] = set()
    used_p1_l: set[int] = set()
    last_s = last_l = -1000
    events: List[SignalEvent] = []
    index = df_15m.index

    for t in range(40, len(c15)):
        while hi_end < len(ph_list) and ph_list[hi_end].confirm_index <= t:
            hi_end += 1
        while hi_start < hi_end and (t - ph_list[hi_start].index) > 60:
            hi_start += 1
        while lo_end < len(pl_list) and pl_list[lo_end].confirm_index <= t:
            lo_end += 1
        while lo_start < lo_end and (t - pl_list[lo_start].index) > 60:
            lo_start += 1

        j = int(map_4h[t])
        if j < 0:
            continue
        a15, a4 = float(atr15[t]), float(atr4[j])
        cd, ch, ph = float(dif[t]), float(hist[t]), float(hist[t - 1])
        if not (math.isfinite(a15) and a15 > 0.0 and math.isfinite(a4) and a4 > 0.0):
            continue
        if not (math.isfinite(cd) and math.isfinite(ch) and math.isfinite(ph)):
            continue

        is_dc = ch < 0.0 and ph >= 0.0
        is_gc = ch > 0.0 and ph <= 0.0
        chk_s = is_dc and (t - last_s) >= 8 and (hi_end > hi_start)
        chk_l = is_gc and (t - last_l) >= 8 and (lo_end > lo_start)
        if not chk_s and not chk_l:
            continue

        close_t = float(c15[t])
        ev_s: Optional[SignalEvent] = None
        ev_l: Optional[SignalEvent] = None

        if chk_s and struct_res_4h[j]:
            for ip in range(hi_end - 1, hi_start - 1, -1):
                p1 = ph_list[ip]
                if p1.index in used_p1_h or (t - p1.index) < 6 or t <= p1.index + 1:
                    continue
                dif_p1 = float(np.max(dif[max(0, p1.index - 2) : p1.confirm_index + 1]))
                hist_p1 = float(np.max(hist[max(0, p1.index - 2) : p1.index + 1]))
                mid_min = float(np.min(hist[p1.index + 1 : t]))
                if not (math.isfinite(dif_p1) and dif_p1 > 0.0 and math.isfinite(hist_p1) and math.isfinite(mid_min) and mid_min < hist_p1 * 0.5):
                    continue
                ws = max(p1.confirm_index + 1, t - 8)
                if ws > t:
                    continue
                p2_idx = ws + int(np.argmax(h15[ws : t + 1]))
                p2_h = float(h15[p2_idx])
                if p2_h <= p1.price:
                    continue
                dif_p2 = float(np.max(dif[ws : t + 1]))
                if not (math.isfinite(dif_p2) and dif_p2 < dif_p1 * dif_ratio):
                    continue
                matched = next((R for R in struct_res_4h[j] if R <= p2_h <= R + 2.5 * a4), None)
                if matched is None:
                    continue
                vs = float(vol_sma15[t])
                cross_vol_ok = bool(math.isfinite(vs) and vs > 0.0 and v15[t] >= vol_mult * vs)
                peak_vol_ok = False
                allow_pk_s = (peak_vol_mult is not None) and (
                    peak_vol_short_mask is None or (t < len(peak_vol_short_mask) and bool(peak_vol_short_mask[t]))
                )
                if (not cross_vol_ok) and allow_pk_s:
                    vs_p = float(vol_sma15[p2_idx])
                    peak_vol_ok = bool(math.isfinite(vs_p) and vs_p > 0.0 and v15[p2_idx] >= peak_vol_mult * vs_p)
                if not (cross_vol_ok or peak_vol_ok):
                    continue
                sl = p2_h + 0.15 * a15
                risk = sl - close_t
                if not (0.2 * a15 <= risk <= 6.0 * a15 and min_stop_pct <= risk / close_t <= 0.05):
                    continue
                used_p1_h.add(p1.index)
                last_s = t
                rej_ratio = (float(h15[t]) - close_t) / max(float(h15[t]) - float(l15[t]), 1e-9)
                ev_s = SignalEvent(
                    bar_index=t, timestamp=index[t], direction=-1, signal_type="MTF_15M_DIV",
                    action="ENTRY_FULL", weight=1.0, entry_price=close_t, stop_loss=sl,
                    take_profit=close_t - 3.0 * risk, risk_dist=risk, atr=a15,
                    meta={"sr_level": matched, "vol_src": "CROSS" if cross_vol_ok else "PEAK", "rej_ratio": round(rej_ratio, 4)},
                )
                break

        if chk_l and struct_sup_4h[j]:
            for ip in range(lo_end - 1, lo_start - 1, -1):
                p1 = pl_list[ip]
                if p1.index in used_p1_l or (t - p1.index) < 6 or t <= p1.index + 1:
                    continue
                dif_p1 = float(np.min(dif[max(0, p1.index - 2) : p1.confirm_index + 1]))
                hist_p1 = float(np.min(hist[max(0, p1.index - 2) : p1.index + 1]))
                mid_max = float(np.max(hist[p1.index + 1 : t]))
                if not (math.isfinite(dif_p1) and dif_p1 < 0.0 and math.isfinite(hist_p1) and math.isfinite(mid_max) and mid_max > hist_p1 * 0.5):
                    continue
                ws = max(p1.confirm_index + 1, t - 8)
                if ws > t:
                    continue
                p2_idx = ws + int(np.argmin(l15[ws : t + 1]))
                p2_l = float(l15[p2_idx])
                if p2_l >= p1.price:
                    continue
                dif_p2 = float(np.min(dif[ws : t + 1]))
                if not (math.isfinite(dif_p2) and dif_p2 > dif_p1 * dif_ratio):
                    continue
                matched = next((S for S in struct_sup_4h[j] if S - 2.5 * a4 <= p2_l <= S), None)
                if matched is None:
                    continue
                vs = float(vol_sma15[t])
                cross_vol_ok = bool(math.isfinite(vs) and vs > 0.0 and v15[t] >= vol_mult * vs)
                peak_vol_ok = False
                allow_pk_l = (peak_vol_mult is not None) and (
                    peak_vol_long_mask is None or (t < len(peak_vol_long_mask) and bool(peak_vol_long_mask[t]))
                )
                if (not cross_vol_ok) and allow_pk_l:
                    vs_p = float(vol_sma15[p2_idx])
                    peak_vol_ok = bool(math.isfinite(vs_p) and vs_p > 0.0 and v15[p2_idx] >= peak_vol_mult * vs_p)
                if not (cross_vol_ok or peak_vol_ok):
                    continue
                sl = p2_l - 0.15 * a15
                risk = close_t - sl
                if not (0.2 * a15 <= risk <= 6.0 * a15 and min_stop_pct <= risk / close_t <= 0.05):
                    continue
                used_p1_l.add(p1.index)
                last_l = t
                rej_ratio = (close_t - float(l15[t])) / max(float(h15[t]) - float(l15[t]), 1e-9)
                ev_l = SignalEvent(
                    bar_index=t, timestamp=index[t], direction=1, signal_type="MTF_15M_DIV",
                    action="ENTRY_FULL", weight=1.0, entry_price=close_t, stop_loss=sl,
                    take_profit=close_t + 3.0 * risk, risk_dist=risk, atr=a15,
                    meta={"sr_level": matched, "vol_src": "CROSS" if cross_vol_ok else "PEAK", "rej_ratio": round(rej_ratio, 4)},
                )
                break

        chosen = ev_s or ev_l
        if chosen is not None:
            events.append(chosen)

    return events


def generate_mtf_15m_rsi_div_events(
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    period: int = BTC_CHOP_RSI_PERIOD,
    high_thr: float = BTC_CHOP_RSI_HIGH_THR,
    low_thr: float = BTC_CHOP_RSI_LOW_THR,
    pullback_min: float = BTC_CHOP_RSI_PULLBACK,
    div_min: float = BTC_CHOP_RSI_DIV_MIN,
    vol_mult: float = 1.2,
    min_stop_pct: float = 0.006,
) -> List[SignalEvent]:
    """Strictly causal 4H S/R + 15m Wilder RSI divergence + volume surge generator."""
    atr4, struct_res_4h, struct_sup_4h = _compute_4h_struct_sr(df_4h)

    close_4h_ns = (df_4h.index + pd.Timedelta(hours=4)).as_unit("ns").asi8
    close_15m_ns = (df_15m.index + pd.Timedelta(minutes=15)).as_unit("ns").asi8
    map_4h = np.searchsorted(close_4h_ns, close_15m_ns, side="right") - 1

    o15 = df_15m["open"].to_numpy(dtype=np.float64)
    h15 = df_15m["high"].to_numpy(dtype=np.float64)
    l15 = df_15m["low"].to_numpy(dtype=np.float64)
    c15 = df_15m["close"].to_numpy(dtype=np.float64)
    v15 = df_15m["volume"].to_numpy(dtype=np.float64)
    atr15 = compute_wilder_atr(h15, l15, c15, 14)
    vol_sma15 = compute_rolling_sma(v15, 20)
    osc = compute_causal_wilder_rsi(c15, period)

    tr15 = CausalPivotTracker(pivot_left=3, pivot_right=2, min_pivot_swing_atr=0.3)
    for t in range(len(df_15m)):
        tr15.update(t, h15, l15, float(atr15[t]))

    ph_list: List[Pivot] = tr15.major_highs
    pl_list: List[Pivot] = tr15.major_lows
    hi_end = hi_start = lo_end = lo_start = 0
    used_h: set[int] = set()
    used_l: set[int] = set()
    last_s = last_l = -1000
    events: List[SignalEvent] = []
    index = df_15m.index

    for t in range(40, len(c15)):
        while hi_end < len(ph_list) and ph_list[hi_end].confirm_index <= t:
            hi_end += 1
        while hi_start < hi_end and (t - ph_list[hi_start].index) > 60:
            hi_start += 1
        while lo_end < len(pl_list) and pl_list[lo_end].confirm_index <= t:
            lo_end += 1
        while lo_start < lo_end and (t - pl_list[lo_start].index) > 60:
            lo_start += 1

        j = int(map_4h[t])
        if j < 0:
            continue
        a15, a4, vs = float(atr15[t]), float(atr4[j]), float(vol_sma15[t])
        ot, op = float(osc[t]), float(osc[t - 1])
        if not (math.isfinite(a15) and a15 > 0.0 and math.isfinite(a4) and a4 > 0.0 and math.isfinite(vs) and vs > 0.0):
            continue
        if not (math.isfinite(ot) and math.isfinite(op)):
            continue
        if v15[t] < vol_mult * vs:
            continue
        close_t, open_t = float(c15[t]), float(o15[t])
        ev: Optional[SignalEvent] = None

        chk_s = (ot < op) and (close_t < open_t) and (t - last_s) >= 8 and (hi_end > hi_start) and bool(struct_res_4h[j])
        chk_l = (ot > op) and (close_t > open_t) and (t - last_l) >= 8 and (lo_end > lo_start) and bool(struct_sup_4h[j])

        if chk_s:
            for ip in range(hi_end - 1, hi_start - 1, -1):
                p1 = ph_list[ip]
                if p1.index in used_h or (t - p1.index) < 6 or t <= p1.index + 1:
                    continue
                seg1 = osc[max(0, p1.index - 2) : p1.confirm_index + 1]
                if not np.any(np.isfinite(seg1)):
                    continue
                osc_p1 = float(np.nanmax(seg1))
                if osc_p1 < high_thr:
                    continue
                mid = osc[p1.index + 1 : t]
                if not np.any(np.isfinite(mid)) or float(np.nanmin(mid)) >= osc_p1 - pullback_min:
                    continue
                ws = max(p1.confirm_index + 1, t - 8)
                if ws > t:
                    continue
                p2_idx = ws + int(np.argmax(h15[ws : t + 1]))
                p2_h = float(h15[p2_idx])
                if p2_h <= p1.price:
                    continue
                seg2 = osc[ws : t + 1]
                if not np.any(np.isfinite(seg2)):
                    continue
                osc_p2 = float(np.nanmax(seg2))
                if osc_p2 > osc_p1 - div_min:
                    continue
                matched = next((R for R in struct_res_4h[j] if R <= p2_h <= R + 2.5 * a4), None)
                if matched is None:
                    continue
                sl = p2_h + 0.15 * a15
                risk = sl - close_t
                if 0.2 * a15 <= risk <= 6.0 * a15 and min_stop_pct <= risk / close_t <= 0.05:
                    used_h.add(p1.index)
                    last_s = t
                    ev = SignalEvent(
                        bar_index=t, timestamp=index[t], direction=-1, signal_type="MTF_15M_RSI_DIV",
                        action="ENTRY_FULL", weight=1.0, entry_price=close_t, stop_loss=sl,
                        take_profit=close_t - 3.0 * risk, risk_dist=risk, atr=a15,
                        meta={"sr_level": matched, "vol_src": "CROSS", "rsi_div": round(osc_p1 - osc_p2, 2)},
                    )
                    break

        if ev is None and chk_l:
            for ip in range(lo_end - 1, lo_start - 1, -1):
                p1 = pl_list[ip]
                if p1.index in used_l or (t - p1.index) < 6 or t <= p1.index + 1:
                    continue
                seg1 = osc[max(0, p1.index - 2) : p1.confirm_index + 1]
                if not np.any(np.isfinite(seg1)):
                    continue
                osc_p1 = float(np.nanmin(seg1))
                if osc_p1 > low_thr:
                    continue
                mid = osc[p1.index + 1 : t]
                if not np.any(np.isfinite(mid)) or float(np.nanmax(mid)) <= osc_p1 + pullback_min:
                    continue
                ws = max(p1.confirm_index + 1, t - 8)
                if ws > t:
                    continue
                p2_idx = ws + int(np.argmin(l15[ws : t + 1]))
                p2_l = float(l15[p2_idx])
                if p2_l >= p1.price:
                    continue
                seg2 = osc[ws : t + 1]
                if not np.any(np.isfinite(seg2)):
                    continue
                osc_p2 = float(np.nanmin(seg2))
                if osc_p2 < osc_p1 + div_min:
                    continue
                matched = next((S for S in struct_sup_4h[j] if S - 2.5 * a4 <= p2_l <= S), None)
                if matched is None:
                    continue
                sl = p2_l - 0.15 * a15
                risk = close_t - sl
                if 0.2 * a15 <= risk <= 6.0 * a15 and min_stop_pct <= risk / close_t <= 0.05:
                    used_l.add(p1.index)
                    last_l = t
                    ev = SignalEvent(
                        bar_index=t, timestamp=index[t], direction=1, signal_type="MTF_15M_RSI_DIV",
                        action="ENTRY_FULL", weight=1.0, entry_price=close_t, stop_loss=sl,
                        take_profit=close_t + 3.0 * risk, risk_dist=risk, atr=a15,
                        meta={"sr_level": matched, "vol_src": "CROSS", "rsi_div": round(osc_p2 - osc_p1, 2)},
                    )
                    break

        if ev is not None:
            events.append(ev)

    return events


def _merge_15m_signals_or(
    primary: List[SignalEvent],
    secondary: List[SignalEvent],
    cooldown: int = 8,
) -> List[SignalEvent]:
    """Causal OR-union prioritizing ``primary`` on same-bar collisions with per-direction cooldown."""
    by_bar: Dict[int, List[Tuple[int, SignalEvent]]] = {}
    for src_prio, evs in ((0, primary), (1, secondary)):
        for e in evs:
            by_bar.setdefault(e.bar_index, []).append((src_prio, e))
    out: List[SignalEvent] = []
    last_bar = {1: -1000, -1: -1000}
    for t in sorted(by_bar.keys()):
        cands = sorted(by_bar[t], key=lambda x: x[0])
        for _, e in cands:
            if (t - last_bar[e.direction]) >= cooldown:
                last_bar[e.direction] = t
                out.append(e)
                break
    return out


def generate_4h_vic_events(df_4h: pd.DataFrame, mode: StrategyMode) -> List[SignalEvent]:
    df_in = df_4h.copy()
    if mode == StrategyMode.ONLY_2B:
        cfg = TraderVicConfig(
            mode=StrategyMode.ONLY_2B,
            two_b_structural_lookback=20,
            two_b_probe_min_atr=0.20,
            trend_ext_ema_period=0,
            min_trend_ext_atr=0.0,
            min_trend_ext_quantile=0.0,
            vol_ma_period=20,
            min_2b_vol_ratio=1.3,
            min_2b_wick_ratio=0.45,
            min_stop_pct=0.012,
            use_macro_regime_gate=False,
        )
    else:
        cfg = TraderVicConfig(
            mode=StrategyMode.ONLY_123,
            min_stop_pct=0.012,
            use_macro_regime_gate=False,
        )
    return list(TraderVicStrategy(cfg).generate_signals(df_in).events)


def map_4h_events_to_15m(
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    events_4h: List[SignalEvent],
    tag: str,
) -> List[SignalEvent]:
    close_15m_ns = (df_15m.index + pd.Timedelta(minutes=15)).as_unit("ns").asi8
    close_4h_ns = (df_4h.index + pd.Timedelta(hours=4)).as_unit("ns").asi8
    mapped: List[SignalEvent] = []
    for ev in events_4h:
        c4_ns = int(close_4h_ns[ev.bar_index])
        idx15 = int(np.searchsorted(close_15m_ns, c4_ns, side="left"))
        if idx15 >= len(close_15m_ns) or int(close_15m_ns[idx15]) != c4_ns:
            continue
        mapped.append(
            SignalEvent(
                bar_index=idx15, timestamp=df_15m.index[idx15], direction=ev.direction,
                signal_type=tag, action="ENTRY_FULL", weight=1.0,
                entry_price=float(df_15m["close"].iloc[idx15]),
                stop_loss=ev.stop_loss, take_profit=ev.take_profit,
                risk_dist=ev.risk_dist, atr=ev.atr, meta=dict(ev.meta),
            )
        )
    return mapped


# ==============================================================================
# 3. Live BTC State Snapshot & Signal Evaluator
# ==============================================================================

@dataclass
class PendingEntry:
    signal_id: str
    entry_ts_ms: int
    entry_time_utc: datetime
    gear: str                # "BIG_FISH" | "CHOP_BOX" | "EXP_RUNNER" | "ETH_V1_CHOP"
    strategy: str            # "BF_A12" | "CHOP_METHOD_C" | "ETH_V1_BF_A12" | "ETH_V1_CHOP_C3R"
    direction: str           # "LONG" | "SHORT"
    entry_box_id: int        # >= 0 if entered inside dynamic box, else -1
    entry_price: float
    initial_sl: float
    take_profit: Optional[float]
    risk_pct: float
    qty: float
    notional_usd: float
    leverage: float
    risk_usd: float
    rr_ratio: Optional[float]
    sl_note: str
    symbol: str = SYMBOL
    replaces_open_reason: str = ""


@dataclass
class BTCStateSnapshot:
    last_bar_open_utc: datetime
    last_bar_close_utc: datetime
    last_close: float
    live_price: float
    last_1d_close: float
    ema20_1d: float
    above_ema20_1d: bool
    atr_1d: float
    gear_code: str           # "BIG_FISH_LONG" | "BIG_FISH_SHORT" | "CHOP_HARVEST"
    in_bf_regime: bool
    bf_dir: int
    radar_override: str
    box_active: bool
    box_id: int
    box_lo: Optional[float]
    box_hi: Optional[float]
    box_width_pct: Optional[float]
    box_pos_pct: Optional[float]
    days_since_last_box: int
    last_box_end: str
    recent_boxes: List[Dict[str, Any]]
    action: str              # "LONG" | "SHORT" | "WAIT" | "HOLD" | "BLACKOUT" | "HOLIDAY"
    action_reason: str
    pending_entry: Optional[PendingEntry]
    recent_signals: List[Dict[str, Any]] = field(default_factory=list)
    bfl_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=bool))
    bfs_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=bool))
    box_act_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=bool))
    box_id_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=np.int64))
    atr_1d_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=np.float64))
    macro_regime_15m: np.ndarray = field(default_factory=lambda: np.array([], dtype=object))
    macro_regime: str = "NEUTRAL"
    expectation_bias: str = "NEUTRAL"        # "BEARISH" | "BULLISH" | "NEUTRAL"
    expectation_votes: str = ""
    expectation_mode_label: str = ""
    expectation_reason: str = ""
    expectation_signals: List[Dict[str, str]] = field(default_factory=list)
    symbol: str = SYMBOL
    engine_name: str = "BTC 動態平移箱體 × 大魚雷達"
    entry_checklist: Dict[str, Any] = field(default_factory=dict)
    intraday_break_dir: str = ""
    intraday_break_box_id: int = -1
    intraday_break_price: Optional[float] = None
    intraday_break_level: Optional[float] = None
    intraday_break_time_tw: str = ""
    intraday_break_box_lo: Optional[float] = None
    intraday_break_box_hi: Optional[float] = None


def compute_forward_expectation_bias(
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot],
    above_ema20_1d: bool,
    override: str = EXPECTATION_BIAS_OVERRIDE,
    is_eth: bool = False,
) -> Dict[str, Any]:
    """Option 2: Automatic Forward Expectation Bias Gate.

    Combines 3 live forward-looking signals already fetched by the War Room:
      1) CME FedWatch implied rate pricing (fallback: 2Y-FFR spread)
      2) Fed Speak Radar hawk/dove stance score
      3) Big Fish Radar macro pressure (bear_macro_pts vs bull_macro_pts)
    When all 3 align, dynamic-box chop trading locks to the expectation-aligned edge
    and promotes winning box breakouts into uncapped runners.
    """
    ov = (override or "AUTO").strip().upper()
    signals: List[Dict[str, str]] = []
    bear_cnt = 0
    bull_cnt = 0

    if radar_snap is None:
        if is_eth:
            return {
                "bias": "NEUTRAL",
                "votes": "無雷達資料",
                "mode_label": "中性（維持 ETH V1 震盪雙向 3R 規則）",
                "reason": "尚未取得前瞻總經雷達數據，維持 ETH V1 震盪雙向（Method C 固定 3R）規則。",
                "signals": signals,
            }
        return {
            "bias": "NEUTRAL",
            "votes": "無雷達資料",
            "mode_label": "中性（維持原動態箱體雙向規則）",
            "reason": "尚未取得前瞻總經雷達數據，維持原動態平移箱體雙向規則。",
            "signals": signals,
        }

    # 1) CME FedWatch (fallback: fed_hike_spread)
    fw = getattr(radar_snap, "fed_watch", None)
    if fw is not None:
        hike_p = float(fw.next_hike_prob_pct)
        cut_p = float(fw.next_cut_prob_pct)
        h6m = float(fw.six_m_hikes_priced)
        fw_val = f"升息 {hike_p:.0f}% / 降息 {cut_p:.0f}% · 半年 {h6m:+.2f} 碼"
        if hike_p >= 50.0 or h6m >= 0.50:
            bear_cnt += 1
            fw_tone, fw_cls = "偏空（偏鷹定價）", "badge-red"
        elif cut_p >= 50.0 or h6m <= -0.50:
            bull_cnt += 1
            fw_tone, fw_cls = "偏多（降息預期）", "badge-green"
        else:
            fw_tone, fw_cls = "中性", "badge-slate"
    else:
        spd = float(getattr(radar_snap, "fed_hike_spread", 0.0))
        fw_val = f"2Y−FFR 利差 {spd:+.2f}%"
        if spd >= 0.15:
            bear_cnt += 1
            fw_tone, fw_cls = "偏空（債市定價升息）", "badge-red"
        elif spd <= -0.25:
            bull_cnt += 1
            fw_tone, fw_cls = "偏多（債市定價降息）", "badge-green"
        else:
            fw_tone, fw_cls = "中性", "badge-slate"
    signals.append({"name": "CME FedWatch 利率定價", "value": fw_val, "tone_zh": fw_tone, "badge_cls": fw_cls})

    # 2) Fed Speak Radar stance score
    fs = getattr(radar_snap, "fed_speak", None)
    if fs is not None:
        fs_sc = float(fs.stance_score)
        fs_val = f"語氣 {fs_sc:+.2f}（鷹 {fs.hawk_hits} / 鴿 {fs.dove_hits}）"
        if fs_sc >= 0.35:
            bear_cnt += 1
            fs_tone, fs_cls = "偏空（聯準會偏鷹）", "badge-red"
        elif fs_sc <= -0.35:
            bull_cnt += 1
            fs_tone, fs_cls = "偏多（聯準會偏鴿）", "badge-green"
        else:
            fs_tone, fs_cls = "中性", "badge-slate"
    else:
        fs_val = "暫無最新官員談話"
        fs_tone, fs_cls = "中性", "badge-slate"
    signals.append({"name": "Fed 官員談話語氣", "value": fs_val, "tone_zh": fs_tone, "badge_cls": fs_cls})

    # 3) Big Fish Radar macro pressure points (skipped if FRED degraded)
    if bool(getattr(radar_snap, "fred_degraded", False)):
        miss_s = ", ".join(list(getattr(radar_snap, "fred_missing_series", []) or [])[:4])
        mp_val = f"FRED 部分降級{f' ({miss_s})' if miss_s else ''}・暫停計票"
        mp_tone, mp_cls = "中性（數據降級）", "badge-amber"
    else:
        b_pts = float(getattr(radar_snap, "bear_macro_pts", 0.0))
        l_pts = float(getattr(radar_snap, "bull_macro_pts", 0.0))
        mp_val = f"偏空 {b_pts:.2f} 分 vs 偏多 {l_pts:.2f} 分"
        if b_pts >= 2.5 and l_pts <= 0.5:
            bear_cnt += 1
            mp_tone, mp_cls = "偏空（總經高壓）", "badge-red"
        elif l_pts >= 2.5 and b_pts <= 0.5:
            bull_cnt += 1
            mp_tone, mp_cls = "偏多（總經順風）", "badge-green"
        else:
            mp_tone, mp_cls = "中性", "badge-slate"
    signals.append({"name": "大魚雷達總經壓力", "value": mp_val, "tone_zh": mp_tone, "badge_cls": mp_cls})

    if ov == "OFF":
        if is_eth:
            return {
                "bias": "NEUTRAL",
                "votes": "手動關閉 OFF",
                "mode_label": "中性（前瞻預期偏向鎖已手動關閉）",
                "reason": "EXPECTATION_BIAS_OVERRIDE=OFF，維持 ETH V1 震盪雙向（Method C 固定 3R）規則。",
                "signals": signals,
            }
        return {
            "bias": "NEUTRAL",
            "votes": "手動關閉 OFF",
            "mode_label": "中性（前瞻預期偏向鎖已手動關閉）",
            "reason": "EXPECTATION_BIAS_OVERRIDE=OFF，維持原動態平移箱體雙向規則。",
            "signals": signals,
        }
    if ov == "BEARISH":
        if is_eth:
            return {
                "bias": "BEARISH",
                "votes": "手動鎖定 BEARISH",
                "mode_label": "偏空（ETH V1 只做空・封鎖做多・長抱不設止盈）",
                "reason": "手動開啟前瞻偏空鎖：ETH V1 只抓 4H 壓力位緊貼 15m 背離（止損 ≤ 1.2%）或 48h 雙重確認做空，不設止盈長抱。",
                "signals": signals,
            }
        return {
            "bias": "BEARISH",
            "votes": "手動鎖定 BEARISH",
            "mode_label": "偏空（箱頂做空模式・封鎖做多・破箱轉長抱）",
            "reason": f"手動開啟前瞻偏空鎖：箱體內只抓上緣做空（風險 {EXP_RISK_PCT*100:.0f}%），止損放箱外 0.5%，跌破箱底直接轉大魚長抱。",
            "signals": signals,
        }
    if ov == "BULLISH":
        if not above_ema20_1d:
            return {
                "bias": "NEUTRAL",
                "votes": "手動偏多但被 EMA20 攔截",
                "mode_label": "中性（日線未站上 EMA20 防接飛刀）",
                "reason": f"雖手動指定偏多鎖，但 {'ETH' if is_eth else 'BTC'} 日線收盤仍在 EMA20 下方，防接飛刀保護暫緩鎖多。",
                "signals": signals,
            }
        if is_eth:
            return {
                "bias": "BULLISH",
                "votes": "手動鎖定 BULLISH",
                "mode_label": "偏多（ETH V1 只做多・封鎖做空・長抱不設止盈）",
                "reason": "手動開啟前瞻偏多鎖：ETH V1 只抓 4H 支撐位緊貼 15m 背離（止損 ≤ 1.2%）或 48h 雙重確認做多，不設止盈長抱。",
                "signals": signals,
            }
        return {
            "bias": "BULLISH",
            "votes": "手動鎖定 BULLISH",
            "mode_label": "偏多（箱底做多模式・封鎖做空・破箱轉長抱）",
            "reason": f"手動開啟前瞻偏多鎖：箱體內只抓下緣做多（風險 {EXP_RISK_PCT*100:.0f}%），止損放箱外 0.5%，突破箱頂直接轉大魚長抱。",
            "signals": signals,
        }

    # AUTO mode: require 3/3 forward expectation alignment
    if bear_cnt == 3:
        if is_eth:
            return {
                "bias": "BEARISH",
                "votes": "3/3 偏空共振",
                "mode_label": "偏空（ETH V1 只做空・封鎖做多・長抱不設止盈）",
                "reason": (
                    f"三大前瞻預期指標 3/3 同步偏空（{signals[0]['value']}｜{signals[1]['value']}｜{signals[2]['value']}），"
                    "自動封鎖做多，ETH V1 只等 4H 壓力位出現緊貼 15m 背離（止損 ≤ 1.2%）或 48h 雙重確認做空，不設止盈長抱。"
                ),
                "signals": signals,
            }
        return {
            "bias": "BEARISH",
            "votes": "3/3 偏空共振",
            "mode_label": "偏空（箱頂做空模式・封鎖做多・破箱轉長抱）",
            "reason": (
                f"三大前瞻預期指標 3/3 同步偏空（{signals[0]['value']}｜{signals[1]['value']}｜{signals[2]['value']}），"
                "即使 BTC 處低位尚未亮大魚空燈，仍自動封鎖箱底做多，只等反彈至箱體上緣 35% 提前做空卡位；跌破箱底後不設止盈轉大魚長抱。"
            ),
            "signals": signals,
        }
    if bull_cnt == 3:
        if above_ema20_1d:
            if is_eth:
                return {
                    "bias": "BULLISH",
                    "votes": "3/3 偏多共振",
                    "mode_label": "偏多（ETH V1 只做多・封鎖做空・長抱不設止盈）",
                    "reason": (
                        f"三大前瞻預期指標 3/3 同步偏多且 ETH 日線站上 EMA20（{signals[0]['value']}｜{signals[1]['value']}｜{signals[2]['value']}），"
                        "自動封鎖做空，ETH V1 只等 4H 支撐位出現緊貼 15m 背離（止損 ≤ 1.2%）或 48h 雙重確認做多，不設止盈長抱。"
                    ),
                    "signals": signals,
                }
            return {
                "bias": "BULLISH",
                "votes": "3/3 偏多共振",
                "mode_label": "偏多（箱底做多模式・封鎖做空・破箱轉長抱）",
                "reason": (
                    f"三大前瞻預期指標 3/3 同步偏多且日線站上 EMA20（{signals[0]['value']}｜{signals[1]['value']}｜{signals[2]['value']}），"
                    "自動封鎖箱頂做空，只等回踩至箱體下緣 35% 提前做多卡位；突破箱頂後不設止盈轉大魚長抱。"
                ),
                "signals": signals,
            }
        return {
            "bias": "NEUTRAL",
            "votes": "3/3 偏多（EMA20 保護暫緩）",
            "mode_label": "中性（防接飛刀・等待站回日線 EMA20）",
            "reason": f"三大前瞻指標偏多，但 {'ETH' if is_eth else 'BTC'} 日線收盤仍在 EMA20 下方，為防止接飛刀暫維持{'ETH V1 震盪雙向 3R 規則' if is_eth else '雙向謹慎規則'}。",
            "signals": signals,
        }

    if is_eth:
        return {
            "bias": "NEUTRAL",
            "votes": f"偏空 {bear_cnt}/3 · 偏多 {bull_cnt}/3",
            "mode_label": "中性（維持 ETH V1 震盪雙向 3R 規則）",
            "reason": "三大前瞻預期尚未達成 3/3 同向共振，維持 ETH V1 震盪雙向（Method C 固定 3R）規則。",
            "signals": signals,
        }
    return {
        "bias": "NEUTRAL",
        "votes": f"偏空 {bear_cnt}/3 · 偏多 {bull_cnt}/3",
        "mode_label": "中性（維持原動態箱體雙向規則）",
        "reason": "三大前瞻預期尚未達成 3/3 同向共振，維持原動態平移箱體雙向（Method C）規則。",
        "signals": signals,
    }


def calc_position_size(equity: float, risk_pct: float, entry: float, sl: float, max_lev: float = MAX_LEVERAGE) -> Tuple[float, float, float, float]:
    sd = abs(entry - sl)
    if sd <= 0.0 or equity <= 0.0 or entry <= 0.0:
        return 0.0, 0.0, 0.0, 0.0
    qty = min((equity * risk_pct) / sd, (equity * max_lev) / entry)
    notional = qty * entry
    eff_lev = notional / equity
    risk_usd = qty * sd
    return qty, notional, eff_lev, risk_usd


def _check_catchup_eligible(
    ev: SignalEvent,
    t_last: int,
    df_15m: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
    live_price: float,
    sl: float,
    tp: Optional[float],
    max_adverse_pct: float = ENTRY_CATCHUP_MAX_ADVERSE_PCT,
) -> Tuple[bool, str, float]:
    """Validate whether a missed signal from [t_last - ENTRY_CATCHUP_BARS + 1 .. t_last] is eligible for entry."""
    if ev.bar_index == t_last:
        return True, "", 0.0

    d = ev.direction
    for k in range(ev.bar_index + 1, t_last + 1):
        bar_hi = float(df_15m["high"].iloc[k])
        bar_lo = float(df_15m["low"].iloc[k])
        if (d == 1 and bar_lo <= sl) or (d == -1 and bar_hi >= sl):
            return False, "止損已觸發", 0.0
        if tp is not None and ((d == 1 and bar_hi >= tp) or (d == -1 and bar_lo <= tp)):
            return False, "止盈已達標", 0.0

    if active_15m is not None:
        a_hi = float(active_15m["high"])
        a_lo = float(active_15m["low"])
        if (d == 1 and a_lo <= sl) or (d == -1 and a_hi >= sl):
            return False, "止損已觸發", 0.0
        if tp is not None and ((d == 1 and a_hi >= tp) or (d == -1 and a_lo <= tp)):
            return False, "止盈已達標", 0.0

    if (d == 1 and live_price <= sl) or (d == -1 and live_price >= sl):
        return False, "現價已破止損", 0.0

    adverse_pct = d * (live_price - ev.entry_price) / ev.entry_price if ev.entry_price > 0.0 else 0.0
    if adverse_pct > max_adverse_pct:
        return False, f"價格已偏離 {adverse_pct*100:+.2f}% > {max_adverse_pct*100:.1f}%", adverse_pct

    return True, "", adverse_pct


# ==============================================================================
# 3b. Shared Single-Pass Context, Helpers & Entry Evaluator (BTC + ETH)
# ==============================================================================

def _resolve_gear(cur_bfl: bool, cur_bfs: bool) -> Tuple[str, bool, int]:
    """Resolve Big Fish Radar gear supporting BIG_FISH_BOTH (EXIT_GEAR_OVERRIDE=BIG_FISH)."""
    if cur_bfl and cur_bfs:
        return "BIG_FISH_BOTH", True, 0
    if cur_bfl:
        return "BIG_FISH_LONG", True, 1
    if cur_bfs:
        return "BIG_FISH_SHORT", True, -1
    return "CHOP_HARVEST", False, 0


def _match_method_c(
    b: int,
    m6_events: List[SignalEvent],
    htf_events: List[SignalEvent],
    allow_dir: Optional[int] = None,
) -> Optional[SignalEvent]:
    """Symmetric 48h Method C matcher (4H 2B/1-2-3 <-> 15m MACD divergence).

    Checks BOTH orders cleanly without `if/elif` shadowing an opposite unpaired 4H bar:
      1) Unambiguous `htf_at_b` paired with any same-direction `m6` in [b-192 .. b].
      2) `m6_at_b` paired with any same-direction `htf` in [b-192 .. b].
    """
    w_lo_b = max(0, b - ARM_WINDOW_15M_BARS)
    m6_recent_dirs = {e.direction for e in m6_events if w_lo_b <= e.bar_index <= b}

    htf_at_b = [
        e for e in htf_events
        if e.bar_index == b and (allow_dir is None or e.direction == allow_dir)
    ]
    cand: Optional[SignalEvent] = None
    if htf_at_b and len({e.direction for e in htf_at_b}) == 1:
        e_h = next((e for e in htf_at_b if "2B" in e.signal_type), htf_at_b[0])
        if e_h.direction in m6_recent_dirs:
            cand = e_h

    if cand is None:
        m6_at_b = [
            e for e in m6_events
            if e.bar_index == b and (allow_dir is None or e.direction == allow_dir)
        ]
        if m6_at_b:
            for e_m in reversed(m6_at_b):
                if any(h.direction == e_m.direction for h in htf_events if w_lo_b <= h.bar_index <= b):
                    cand = e_m
                    break
    return cand


@dataclass
class SymbolContext:
    symbol: str
    is_eth: bool
    df_15m: pd.DataFrame
    df_4h: pd.DataFrame
    df_1d: pd.DataFrame
    active_15m: Optional[Dict[str, Any]]
    override_mode: str
    t_last: int
    last_bar_open: datetime
    last_bar_close: datetime
    last_close: float
    live_price: float
    last_1d_close: float
    ema20_1d: float
    above_ema20_1d: bool
    last_a1d: float
    bfl_15m: np.ndarray
    bfs_15m: np.ndarray
    ab15: np.ndarray
    atr_1d_15m: np.ndarray
    macro_regime_15m: np.ndarray
    macro_regime: str
    gear_code: str
    in_bf: bool
    bf_dir: int
    box_act_15m: np.ndarray
    box_hi_15m: np.ndarray
    box_lo_15m: np.ndarray
    box_id_15m: np.ndarray
    box_logs: List[Dict[str, Any]]
    last_day_break: Optional[Tuple[int, str, float, float, int, float, float]]
    all_m6: List[SignalEvent]
    m2b: List[SignalEvent]
    m123: List[SignalEvent]
    bf_a12: List[SignalEvent]
    strict_chop_m6: List[SignalEvent]
    chop_m6: List[SignalEvent]
    chop_htf: List[SignalEvent]
    all_raw_events: List[SignalEvent]


def prepare_symbol_context(
    symbol: str,
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    df_1d: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
    radar_daily: pd.DataFrame,
    macro_daily: Optional[pd.DataFrame] = None,
    override_mode: str = "AUTO",
) -> SymbolContext:
    """Compute all strictly causal alignments, dynamic boxes, and signals ONCE per symbol."""
    sym_u = symbol.strip().upper()
    is_eth = sym_u == ETH_SYMBOL
    idx15 = df_15m.index

    bfl15, bfs15 = align_radar_to_index(idx15, pd.Timedelta(minutes=15), radar_daily, override_mode)
    c1_arr = df_1d["close"].to_numpy(dtype=np.float64)
    ema20_arr = compute_ema(c1_arr, 20)
    ab15 = align_1d_above_ema(idx15, pd.Timedelta(minutes=15), df_1d, 20, ema_arr=ema20_arr)
    atr1d_15 = align_daily_atr_to_bars(idx15, pd.Timedelta(minutes=15), df_1d)
    mac_reg_15m = align_macro_regime_to_15m(idx15, macro_daily)

    t_last = len(df_15m) - 1
    last_bar_open = idx15[t_last].to_pydatetime()
    last_bar_close = last_bar_open + timedelta(minutes=15)
    last_close = float(df_15m["close"].iloc[t_last])
    live_price = float(active_15m["close"]) if active_15m else last_close
    fallback_atr_pct = 0.05 if is_eth else 0.04
    last_a1d = float(atr1d_15[t_last]) if math.isfinite(atr1d_15[t_last]) else float(last_close * fallback_atr_pct)
    cur_mac_reg = str(mac_reg_15m[t_last]) if len(mac_reg_15m) > 0 else "NEUTRAL"

    last_1d_close = float(c1_arr[-1])
    ema20_1d = float(ema20_arr[-1]) if np.isfinite(ema20_arr[-1]) else last_1d_close
    above_ema20 = bool(ab15[t_last]) if len(ab15) > 0 else (last_1d_close >= ema20_1d)

    gear_code, in_bf, bf_dir = _resolve_gear(bool(bfl15[t_last]), bool(bfs15[t_last]))

    if is_eth:
        act1d, hi1d, lo1d, id1d, raw_box_logs = detect_shifting_boxes_1d(
            df_1d,
            min_days=BOX_MIN_DAYS,
            max_width_pct=ETH_BOX_MAX_WIDTH_PCT,
            df_4h=None,
            intraday_4h_break=False,
        )
        act15, bhi15, blo15, bid15, last_day_break = align_dynamic_boxes_to_15m(
            idx15, df_1d, act1d, hi1d, lo1d, id1d, df_4h=None, intraday_4h_break=False
        )
        box_logs = [dict(b) for b in raw_box_logs]
        if ETH_EDGE_PEAK_VOL_ENABLED:
            c15_arr = df_15m["close"].to_numpy(dtype=np.float64)
            bw15 = bhi15 - blo15
            valid_box = act15 & np.isfinite(bhi15) & np.isfinite(blo15) & (bw15 > 0.0) & (~(bfl15 | bfs15))
            frac15 = np.where(valid_box, (c15_arr - blo15) / np.where(valid_box, bw15, 1.0), -1.0)
            pk_long_mask = valid_box & (frac15 >= 0.0) & (frac15 <= ETH_EDGE_ZONE)
            pk_short_mask = valid_box & (frac15 >= (1.0 - ETH_EDGE_ZONE)) & (frac15 <= 1.0)
            all_m6 = generate_mtf_15m_div_events(
                df_15m,
                df_4h,
                vol_mult=1.2,
                dif_ratio=0.92,
                min_stop_pct=0.006,
                peak_vol_mult=ETH_EDGE_PEAK_VOL_MULT,
                peak_vol_long_mask=pk_long_mask,
                peak_vol_short_mask=pk_short_mask,
            )
        else:
            all_m6 = generate_mtf_15m_div_events(df_15m, df_4h, vol_mult=1.2, dif_ratio=0.92, min_stop_pct=0.006)
    else:
        act1d, hi1d, lo1d, id1d, raw_box_logs = detect_shifting_boxes_1d(
            df_1d,
            df_4h=df_4h,
            intraday_4h_break=BOX_INTRADAY_4H_BREAK,
        )
        act15, bhi15, blo15, bid15, last_day_break = align_dynamic_boxes_to_15m(
            idx15, df_1d, act1d, hi1d, lo1d, id1d, df_4h=df_4h, intraday_4h_break=BOX_INTRADAY_4H_BREAK
        )
        box_logs = [dict(b) for b in raw_box_logs]
        if last_day_break is not None and box_logs and int(box_logs[-1]["id"]) == int(last_day_break[4]):
            box_logs[-1]["break_dir"] = "UP_4H" if last_day_break[1] == "UP" else "DN_4H"
        all_macd = generate_mtf_15m_div_events(df_15m, df_4h, vol_mult=1.2, dif_ratio=0.92, min_stop_pct=0.006)
        if BTC_CHOP_RSI_ENABLED:
            all_rsi = generate_mtf_15m_rsi_div_events(
                df_15m,
                df_4h,
                period=BTC_CHOP_RSI_PERIOD,
                high_thr=BTC_CHOP_RSI_HIGH_THR,
                low_thr=BTC_CHOP_RSI_LOW_THR,
                pullback_min=BTC_CHOP_RSI_PULLBACK,
                div_min=BTC_CHOP_RSI_DIV_MIN,
                vol_mult=1.2,
                min_stop_pct=0.006,
            )
            all_m6 = _merge_15m_signals_or(all_macd, all_rsi, cooldown=8)
        else:
            all_m6 = all_macd

    e4_2b = generate_4h_vic_events(df_4h, StrategyMode.ONLY_2B)
    e4_123 = generate_4h_vic_events(df_4h, StrategyMode.ONLY_123)
    m2b = map_4h_events_to_15m(df_15m, df_4h, e4_2b, "HTF_4H_2B")
    m123 = map_4h_events_to_15m(df_15m, df_4h, e4_123, "HTF_4H_123")

    def _bf_ok(e: SignalEvent) -> bool:
        i = e.bar_index
        if e.direction == 1 and bool(bfl15[i]):
            return bool(ab15[i])
        if e.direction == -1 and bool(bfs15[i]):
            return True
        return False

    bf_src_events = all_m6 if is_eth else all_macd
    bf_a12 = [
        e for e in bf_src_events
        if e.meta.get("vol_src", "CROSS") == "CROSS"
        and _bf_ok(e)
        and (e.risk_dist / max(e.entry_price, 1e-9) <= BF_MAX_RAW_SL_PCT)
        and (is_eth or (not BTC_BF_WICK_ENABLED) or float(e.meta.get("rej_ratio", 0.0)) >= BTC_BF_WICK_MIN_REJ)
    ]
    chop_m6 = [e for e in all_m6 if not bool(bfl15[e.bar_index] or bfs15[e.bar_index])]
    strict_chop_m6 = [e for e in chop_m6 if e.meta.get("vol_src", "CROSS") == "CROSS"]
    chop_htf = [e for e in (m2b + m123) if not bool(bfl15[e.bar_index] or bfs15[e.bar_index])]
    all_raw_events = (
        all_m6 + m2b + m123
        if is_eth
        else [e for e in all_macd if bool(bfl15[e.bar_index] or bfs15[e.bar_index])] + chop_m6 + m2b + m123
    )

    return SymbolContext(
        symbol=sym_u,
        is_eth=is_eth,
        df_15m=df_15m,
        df_4h=df_4h,
        df_1d=df_1d,
        active_15m=active_15m,
        override_mode=override_mode,
        t_last=t_last,
        last_bar_open=last_bar_open,
        last_bar_close=last_bar_close,
        last_close=last_close,
        live_price=live_price,
        last_1d_close=last_1d_close,
        ema20_1d=ema20_1d,
        above_ema20_1d=above_ema20,
        last_a1d=last_a1d,
        bfl_15m=bfl15,
        bfs_15m=bfs15,
        ab15=ab15,
        atr_1d_15m=atr1d_15,
        macro_regime_15m=mac_reg_15m,
        macro_regime=cur_mac_reg,
        gear_code=gear_code,
        in_bf=in_bf,
        bf_dir=bf_dir,
        box_act_15m=act15,
        box_hi_15m=bhi15,
        box_lo_15m=blo15,
        box_id_15m=bid15,
        box_logs=box_logs,
        last_day_break=last_day_break,
        all_m6=all_m6,
        m2b=m2b,
        m123=m123,
        bf_a12=bf_a12,
        strict_chop_m6=strict_chop_m6,
        chop_m6=chop_m6,
        chop_htf=chop_htf,
        all_raw_events=all_raw_events,
    )


def evaluate_entry_state(
    ctx: SymbolContext,
    is_blackout: bool,
    now_utc: datetime,
    sizing_equity: float,
    has_open_pos: bool,
    open_pos_dir: str = "",
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    existing_signal_ids: Optional[Set[str]] = None,
    open_pos_gear: str = "",
    open_pos_tp_done: bool = False,
    open_pos_be_done: bool = False,
) -> BTCStateSnapshot:
    """Evaluate entry/hold decision and UI checklist from precomputed SymbolContext."""
    is_eth = ctx.is_eth
    sym_lbl = "ETH" if is_eth else "BTC"
    df_15m, df_4h, df_1d, active_15m = ctx.df_15m, ctx.df_4h, ctx.df_1d, ctx.active_15m
    idx15 = df_15m.index
    t_last = ctx.t_last
    live_price = ctx.live_price
    last_close = ctx.last_close
    last_a1d = ctx.last_a1d
    above_ema20 = ctx.above_ema20_1d
    gear_code, in_bf, bf_dir = ctx.gear_code, ctx.in_bf, ctx.bf_dir

    act15, bhi15, blo15, bid15 = ctx.box_act_15m, ctx.box_hi_15m, ctx.box_lo_15m, ctx.box_id_15m
    cur_act = bool(act15[t_last])
    cur_bid = int(bid15[t_last])
    cur_hi = float(bhi15[t_last]) if (cur_act and math.isfinite(bhi15[t_last])) else None
    cur_lo = float(blo15[t_last]) if (cur_act and math.isfinite(blo15[t_last])) else None
    box_w_pct = ((cur_hi / cur_lo - 1.0) * 100.0) if (cur_hi and cur_lo) else None
    settled_box_pos_pct = ((last_close - cur_lo) / (cur_hi - cur_lo) * 100.0) if (cur_hi and cur_lo and cur_hi > cur_lo) else None
    box_pos_pct = ((live_price - cur_lo) / (cur_hi - cur_lo) * 100.0) if (cur_hi and cur_lo and cur_hi > cur_lo) else None
    last_box_end = ctx.box_logs[-1]["end"] if ctx.box_logs else "—"
    days_since = (df_1d.index[-1] - pd.Timestamp(last_box_end, tz="UTC")).days if (ctx.box_logs and not is_eth) else -1

    intraday_break_dir = ""
    intraday_break_box_id = -1
    intraday_break_price: Optional[float] = None
    intraday_break_level: Optional[float] = None
    intraday_break_time_tw = ""
    intraday_break_box_lo: Optional[float] = None
    intraday_break_box_hi: Optional[float] = None
    if (not is_eth) and (not cur_act) and ctx.last_day_break is not None:
        brk_ns, brk_dir, brk_px, brk_lvl, brk_bid, brk_blo, brk_bhi = ctx.last_day_break
        intraday_break_dir = brk_dir
        intraday_break_box_id = int(brk_bid)
        intraday_break_price = float(brk_px)
        intraday_break_level = float(brk_lvl)
        intraday_break_time_tw = fmt_tw(datetime.fromtimestamp(brk_ns / 1e9, tz=UTC_TZ))
        intraday_break_box_lo = float(brk_blo)
        intraday_break_box_hi = float(brk_bhi)

    exp_info = compute_forward_expectation_bias(radar_snap, above_ema20, is_eth=is_eth)
    exp_bias = str(exp_info["bias"])

    is_locked_runner = bool(has_open_pos and open_pos_gear in ("BIG_FISH", "EXP_RUNNER") and open_pos_be_done)
    is_chop_runner_open = bool((not is_eth) and has_open_pos and open_pos_gear == "CHOP_BOX" and open_pos_tp_done)
    can_reverse_open = bool(has_open_pos and (not is_locked_runner) and (not is_chop_runner_open))

    # Multi-timeframe freshness gate (15m + 4H + 1D)
    bar_age_min = (now_utc - ctx.last_bar_close).total_seconds() / 60.0
    age_4h_min = (now_utc - (df_4h.index[-1].to_pydatetime() + timedelta(hours=4))).total_seconds() / 60.0 if len(df_4h) > 0 else 9999.0
    age_1d_min = (now_utc - (df_1d.index[-1].to_pydatetime() + timedelta(hours=24))).total_seconds() / 60.0 if len(df_1d) > 0 else 9999.0
    is_fresh_15m = bar_age_min <= MAX_ENTRY_BAR_AGE_MIN
    is_fresh_4h = age_4h_min <= (270.0 + MAX_ENTRY_BAR_AGE_MIN)
    is_fresh_1d = age_1d_min <= (1470.0 + MAX_ENTRY_BAR_AGE_MIN)
    is_fresh_bar = is_fresh_15m and is_fresh_4h and is_fresh_1d
    stale_detail = ""
    if not is_fresh_15m:
        stale_detail = f"最新 15m K 線距今 {bar_age_min:.0f} 分鐘（超過 {MAX_ENTRY_BAR_AGE_MIN:.0f} 分鐘新鮮度）"
    elif not is_fresh_4h:
        stale_detail = f"最新 4H K 線距今 {age_4h_min/60:.1f} 小時（可能使用過期快取）"
    elif not is_fresh_1d:
        stale_detail = f"最新 1D K 線距今 {age_1d_min/60:.1f} 小時（可能使用過期快取）"

    is_hol = is_us_holiday_thin_liquidity(now_utc)
    used_ids: Set[str] = set(existing_signal_ids) if existing_signal_ids else set()
    catchup_lo = max(0, t_last - ENTRY_CATCHUP_BARS + 1)
    pending_sig_bar_idx: Optional[int] = None
    catchup_reject_reasons: Dict[int, str] = {}

    pending: Optional[PendingEntry] = None
    action = "WAIT"
    reason = ""
    paused_state = False

    def _bar_box(b_idx: int) -> Tuple[bool, int, Optional[float], Optional[float], float]:
        b_act = bool(act15[b_idx])
        b_bid = int(bid15[b_idx])
        b_hi = float(bhi15[b_idx]) if (b_act and math.isfinite(bhi15[b_idx])) else None
        b_lo = float(blo15[b_idx]) if (b_act and math.isfinite(blo15[b_idx])) else None
        b_a1d = float(ctx.atr_1d_15m[b_idx]) if math.isfinite(ctx.atr_1d_15m[b_idx]) else last_a1d
        return b_act, b_bid, b_hi, b_lo, b_a1d

    if is_locked_runner:
        action = "HOLD"
        paused_state = True
        trail_lbl = "3.5x 日ATR 追蹤" if is_eth else "移動止損"
        reason = f"目前持有 {sym_lbl} {'做多' if open_pos_dir == 'LONG' else '做空'} 保本長抱單（已鎖定不反手），嚴格依照 {trail_lbl}／雷達翻轉管理中。"
    elif is_blackout:
        paused_state = True
        action = "HOLD" if has_open_pos else "BLACKOUT"
        reason = f"重磅美元數據鎖倉中（公布前 2 小時～後 1 小時），{sym_lbl} 暫停開新單以避開亂插針。"
    elif is_hol:
        paused_state = True
        action = "HOLD" if has_open_pos else "HOLIDAY"
        reason = f"聖誕／元旦美股休市低流動性期間，{sym_lbl} 暫停開新單以避開假突破。"
    elif not is_fresh_bar:
        paused_state = True
        action = "HOLD" if has_open_pos else "WAIT"
        reason = f"{stale_detail}，僅供參考不追單。"
    elif in_bf:
        bf_cands = [e for e in ctx.bf_a12 if catchup_lo <= e.bar_index <= t_last]
        for cand_bf in reversed(bf_cands):
            d = cand_bf.direction
            d_str = "LONG" if d == 1 else "SHORT"
            # Pre-TP BTC CHOP_BOX CAN yield to same-direction 6% BIG_FISH!
            is_btc_pre_chop = (not is_eth) and has_open_pos and open_pos_gear == "CHOP_BOX"
            if has_open_pos and (not is_chop_runner_open) and (not is_btc_pre_chop) and d_str == open_pos_dir:
                continue
            is_catchup = cand_bf.bar_index < t_last
            sig_ts_ms = int(idx15[cand_bf.bar_index].to_pydatetime().timestamp() * 1000)
            sig_id = f"{sym_lbl}_{sig_ts_ms}_{'V1BF' if is_eth else 'BF'}_{d_str}"
            if sig_id in used_ids:
                if is_catchup:
                    catchup_reject_reasons[cand_bf.bar_index] = "已進場過"
                continue

            raw_px = live_price if is_catchup else cand_bf.entry_price
            orig_sl = cand_bf.stop_loss
            if not is_eth:
                b_act, b_bid, b_hi, b_lo, _ = _bar_box(cand_bf.bar_index)
                if b_act and b_hi is not None and b_lo is not None:
                    box_sl = (b_lo * (1.0 - BF_BOX_SL_PCT_BUF)) if d == 1 else (b_hi * (1.0 + BF_BOX_SL_PCT_BUF))
                    sl = min(orig_sl, box_sl) if d == 1 else max(orig_sl, box_sl)
                    if abs(raw_px - sl) / max(raw_px, 1e-9) > 0.08:
                        sl = orig_sl
                        sl_note = "15m 原始窄停損（箱體過寬安全保護）"
                        ebid = -1
                    else:
                        sl_note = f"箱體外 0.5%（Box #{b_bid}，破箱後才拉保本）"
                        ebid = b_bid
                else:
                    sl = orig_sl
                    sl_note = "15m 原始窄停損（非箱體內）"
                    ebid = -1
            else:
                sl = orig_sl
                sl_note = "ETH V1 緊貼壓力/支撐窄停損（≤1.2%，+2R保本＋3.5x日ATR長抱）"
                ebid = -1

            ok, rej_rsn, adv_pct = _check_catchup_eligible(
                cand_bf, t_last, df_15m, active_15m, live_price, sl, None
            )
            if not ok:
                if is_catchup:
                    catchup_reject_reasons[cand_bf.bar_index] = rej_rsn
                continue

            entry = raw_px * (1.0 + d * SLIPPAGE_PCT)
            rp = ETH_BF_RISK_PCT if is_eth else BF_RISK_PCT
            qty, notional, eff_lev, risk_usd = calc_position_size(sizing_equity, rp, entry, sl)
            if qty > 0.0:
                ts_ms = int(ctx.last_bar_open.timestamp() * 1000)
                cu_suffix = f"（安全網補抓：距原訊號 {(t_last - cand_bf.bar_index) * 15}m，偏離 {adv_pct*100:+.2f}%）" if is_catchup else ""
                yielding_chop = (not is_eth) and has_open_pos and open_pos_gear == "CHOP_BOX" and d_str == open_pos_dir
                if yielding_chop:
                    rep_rsn = "YIELD_BF"
                    rev_suffix = f"（原 BTC 箱體震盪單自動讓位給 {BF_RISK_PCT*100:.0f}% 大魚）"
                elif is_chop_runner_open:
                    rep_rsn = "YIELD_BF"
                    rev_suffix = f"（順勢尾倉自動讓位給 {BF_RISK_PCT*100:.0f}% 大魚）"
                elif can_reverse_open:
                    rep_rsn = "REVERSE"
                    rev_suffix = f"（平舊倉反手切換 {rp*100:.0f}% 大魚）"
                else:
                    rep_rsn = ""
                    rev_suffix = ""
                action = d_str
                if is_eth:
                    reason = f"ETH V1 觸發大魚 {d_str}（緊貼 15m 壓力/支撐，停損 {abs(entry-sl)/entry*100:.2f}% ≤ 1.2%），100% 長抱不設止盈。{rev_suffix}{cu_suffix}"
                    strat_c = "ETH_V1_BF_A12"
                else:
                    wick_txt = f"＋收盤影線拒絕≥{int(round(BTC_BF_WICK_MIN_REJ*100))}%" if BTC_BF_WICK_ENABLED else ""
                    reason = f"觸發大魚 {d_str} 訊號（4H 壓力/支撐＋15m MACD 背離＋放量≥1.2x{wick_txt}），100% 長抱不設止盈。{rev_suffix}{cu_suffix}"
                    strat_c = "BF_A12"
                pending_sig_bar_idx = cand_bf.bar_index
                pending = PendingEntry(
                    signal_id=sig_id,
                    entry_ts_ms=ts_ms,
                    entry_time_utc=ctx.last_bar_close,
                    gear="BIG_FISH",
                    strategy=strat_c,
                    direction=d_str,
                    entry_box_id=ebid,
                    entry_price=entry,
                    initial_sl=sl,
                    take_profit=None,
                    risk_pct=rp,
                    qty=qty,
                    notional_usd=notional,
                    leverage=eff_lev,
                    risk_usd=risk_usd,
                    rr_ratio=None,
                    sl_note=f"{sl_note}{rev_suffix}{cu_suffix}",
                    symbol=ctx.symbol,
                    replaces_open_reason=rep_rsn,
                )
                break

        if pending is None:
            if bf_dir == 1 and not above_ema20:
                reason = f"{'共用 BTC ' if is_eth else ''}大魚多燈亮起，但 {sym_lbl} 日線收盤仍在 EMA20 下方（防接飛刀啟動，暫不開多）。"
            elif bf_dir == 0:
                wick_wait = f"＋收盤影線≥{int(round(BTC_BF_WICK_MIN_REJ*100))}%" if ((not is_eth) and BTC_BF_WICK_ENABLED) else ""
                if not above_ema20:
                    reason = f"{'共用 BTC ' if is_eth else ''}大魚多空雙燈亮起（{sym_lbl} 日線在 EMA20 下方，僅准空單），等待 4H 壓力出現緊貼 15m MACD 背離＋放量{wick_wait}。"
                else:
                    reason = f"{'共用 BTC ' if is_eth else ''}大魚多空雙燈亮起，等待 4H 關鍵位出現 15m MACD 背離＋放量{wick_wait}（原始止損 ≤ 1.2%）。"
            else:
                wick_wait = f"＋收盤影線≥{int(round(BTC_BF_WICK_MIN_REJ*100))}%" if ((not is_eth) and BTC_BF_WICK_ENABLED) else ""
                reason = f"{'共用 BTC ' if is_eth else ''}大魚 {'多' if bf_dir == 1 else '空'} 燈亮起，{sym_lbl} 等待 4H 壓力/支撐位出現緊貼 15m 背離{wick_wait}（原始止損 ≤ 1.2%）。"

    elif (not is_eth) and cur_act and cur_hi is not None and cur_lo is not None:
        bw = cur_hi - cur_lo
        if exp_bias in ("BEARISH", "BULLISH"):
            want_d = -1 if exp_bias == "BEARISH" else 1
            d_str = "SHORT" if want_d == -1 else "LONG"
            edge_lo_pct = (1.0 - EXP_BOX_EDGE_ZONE) * 100.0 if want_d == -1 else 0.0
            edge_hi_pct = 100.0 if want_d == -1 else EXP_BOX_EDGE_ZONE * 100.0
            zone_lo_px = cur_lo + (1.0 - EXP_BOX_EDGE_ZONE) * bw if want_d == -1 else cur_lo
            zone_hi_px = cur_hi if want_d == -1 else cur_lo + EXP_BOX_EDGE_ZONE * bw
            exp_sl_ref = (cur_hi * (1.0 + BF_BOX_SL_PCT_BUF)) if want_d == -1 else (cur_lo * (1.0 - BF_BOX_SL_PCT_BUF))

            for b in range(t_last, catchup_lo - 1, -1):
                if (is_chop_runner_open or can_reverse_open) and d_str == open_pos_dir:
                    break
                b_act, b_bid, b_hi, b_lo, _ = _bar_box(b)
                if not b_act or b_hi is None or b_lo is None or b_hi <= b_lo:
                    continue
                bw_b = b_hi - b_lo

                # Symmetric 48h Method C first (any SL), then tight 15m M6 (<=1.2%)
                cand_exp = _match_method_c(b, ctx.chop_m6, ctx.chop_htf, allow_dir=want_d)
                if cand_exp is None:
                    m6_tight = [
                        e for e in ctx.chop_m6
                        if e.bar_index == b and e.direction == want_d
                        and (e.risk_dist / max(e.entry_price, 1e-9) <= BF_MAX_RAW_SL_PCT)
                    ]
                    if m6_tight:
                        cand_exp = m6_tight[-1]
                if cand_exp is None:
                    continue

                sig_pos_pct = (cand_exp.entry_price - b_lo) / bw_b * 100.0
                if not (edge_lo_pct <= sig_pos_pct <= edge_hi_pct):
                    continue

                is_catchup = b < t_last
                sig_ts_ms = int(idx15[b].to_pydatetime().timestamp() * 1000)
                sig_id = f"BTC_{sig_ts_ms}_EXP_{d_str}"
                if sig_id in used_ids:
                    if is_catchup:
                        catchup_reject_reasons[b] = "已進場過"
                    continue

                raw_px = live_price if is_catchup else cand_exp.entry_price
                orig_sl = cand_exp.stop_loss
                b_sl_ref = (b_hi * (1.0 + BF_BOX_SL_PCT_BUF)) if want_d == -1 else (b_lo * (1.0 - BF_BOX_SL_PCT_BUF))
                sl = max(orig_sl, b_sl_ref) if want_d == -1 else min(orig_sl, b_sl_ref)
                if abs(raw_px - sl) / max(raw_px, 1e-9) > 0.08:
                    sl = orig_sl
                    sl_note = f"前瞻{'偏空箱頂做空' if want_d==-1 else '偏多箱底做多'}（箱體過寬，改用 {cand_exp.signal_type} 原始止損）"
                    ebid = -1
                else:
                    sl_note = (
                        f"前瞻{'偏空箱頂做空' if want_d==-1 else '偏多箱底做多'}・止損放箱外 0.5%"
                        f"（Box #{b_bid}，破箱後啟動 +2R 保本與 3.5x 日ATR 長抱）"
                    )
                    ebid = b_bid

                ok, rej_rsn, adv_pct = _check_catchup_eligible(
                    cand_exp, t_last, df_15m, active_15m, live_price, sl, None
                )
                if not ok:
                    if is_catchup:
                        catchup_reject_reasons[b] = rej_rsn
                    continue

                entry = raw_px * (1.0 + want_d * SLIPPAGE_PCT)
                qty, notional, eff_lev, risk_usd = calc_position_size(sizing_equity, EXP_RISK_PCT, entry, sl)
                if qty > 0.0:
                    ts_ms = int(ctx.last_bar_open.timestamp() * 1000)
                    cu_suffix = f"（安全網補抓：距原訊號 {(t_last - b) * 15}m，偏離 {adv_pct*100:+.2f}%）" if is_catchup else ""
                    rev_suffix = "（順勢尾倉反手讓位）" if is_chop_runner_open else ("（平舊倉反手）" if can_reverse_open else "")
                    action = d_str
                    strat_code = "EXP_BEAR_BOX_TOP" if want_d == -1 else "EXP_BULL_BOX_BOT"
                    reason = (
                        f"前瞻預期鎖觸發 Box #{b_bid} {'箱頂做空' if want_d==-1 else '箱底做多'} "
                        f"({cand_exp.signal_type}，箱內 {sig_pos_pct:.0f}% 處)，破箱轉不設止盈大魚長抱。{rev_suffix}{cu_suffix}"
                    )
                    pending_sig_bar_idx = b
                    pending = PendingEntry(
                        signal_id=sig_id,
                        entry_ts_ms=ts_ms,
                        entry_time_utc=ctx.last_bar_close,
                        gear="EXP_RUNNER",
                        strategy=strat_code,
                        direction=d_str,
                        entry_box_id=ebid,
                        entry_price=entry,
                        initial_sl=sl,
                        take_profit=None,
                        risk_pct=EXP_RISK_PCT,
                        qty=qty,
                        notional_usd=notional,
                        leverage=eff_lev,
                        risk_usd=risk_usd,
                        rr_ratio=None,
                        sl_note=f"{sl_note}{rev_suffix}{cu_suffix}",
                        replaces_open_reason="REVERSE" if (is_chop_runner_open or can_reverse_open) else "",
                    )
                    break

            if pending is None:
                mode_zh = "箱頂做空" if want_d == -1 else "箱底做多"
                block_zh = "已封鎖箱底做多" if want_d == -1 else "已封鎖箱頂做空"
                if box_pos_pct is not None and box_pos_pct > 100.0:
                    exp_pos_txt = f"已暫時突破箱頂（{box_pos_pct:.0f}%，待 4H/日線確認）"
                elif box_pos_pct is not None and box_pos_pct < 0.0:
                    exp_pos_txt = f"已暫時跌破箱底（{box_pos_pct:.0f}%，待 4H/日線確認）"
                else:
                    exp_pos_txt = f"目前位於箱內 {(box_pos_pct or 0.0):.0f}% 處"
                reason = (
                    f"🎯 前瞻預期鎖【{mode_zh}】生效中（{block_zh}）｜Box #{cur_bid} {exp_pos_txt}；"
                    f"等待進入{'上緣 35%' if want_d==-1 else '下緣 35%'}（${zone_lo_px:,.0f}～${zone_hi_px:,.0f}）出現背離/2B/1-2-3 確認進場，"
                    f"箱外止損預計 ${exp_sl_ref:,.0f}。"
                )
        else:
            last_chop_rr_skip: Optional[float] = None
            for b in range(t_last, catchup_lo - 1, -1):
                b_act, b_bid, b_hi, b_lo, b_a1d = _bar_box(b)
                if not b_act or b_hi is None or b_lo is None or b_hi <= b_lo:
                    continue
                bw_b = b_hi - b_lo
                cand = _match_method_c(b, ctx.chop_m6, ctx.chop_htf)
                is_fast_edge = False
                if cand is None and BOX_FAST15M_EDGE_ZONE > 0.0:
                    m6_at_b = [e for e in ctx.chop_m6 if e.bar_index == b]
                    if m6_at_b:
                        m6_c = m6_at_b[-1]
                        if (m6_c.risk_dist / max(m6_c.entry_price, 1e-9)) <= BF_MAX_RAW_SL_PCT:
                            sig_pos_frac = (m6_c.entry_price - b_lo) / bw_b
                            in_fast_edge = (
                                (m6_c.direction == -1 and (1.0 - BOX_FAST15M_EDGE_ZONE) <= sig_pos_frac <= 1.0)
                                or (m6_c.direction == 1 and 0.0 <= sig_pos_frac <= BOX_FAST15M_EDGE_ZONE)
                            )
                            if in_fast_edge:
                                cand = m6_c
                                is_fast_edge = True
                if cand is None:
                    continue

                d = cand.direction
                d_str = "LONG" if d == 1 else "SHORT"
                if (is_chop_runner_open or can_reverse_open) and d_str == open_pos_dir:
                    continue
                is_catchup = b < t_last
                sig_ts_ms = int(idx15[b].to_pydatetime().timestamp() * 1000)
                sig_id = f"BTC_{sig_ts_ms}_BOXFAST_{d_str}" if is_fast_edge else f"BTC_{sig_ts_ms}_BOX_{d_str}"
                if sig_id in used_ids:
                    if is_catchup:
                        catchup_reject_reasons[b] = "已進場過"
                    continue

                if cand.entry_price > b_hi * (1.0 + BOX_BREAK_BUF_PCT / 100.0) or cand.entry_price < b_lo * (1.0 - BOX_BREAK_BUF_PCT / 100.0):
                    if is_catchup:
                        catchup_reject_reasons[b] = "價格已突破箱體邊界"
                    continue

                buf = BOX_CHOP_SL_ATR_BUF * b_a1d
                sl = (b_lo - buf) if d == 1 else (b_hi + buf)
                tp = (b_hi - BOX_CHOP_TP_INSET * bw_b) if d == 1 else (b_lo + BOX_CHOP_TP_INSET * bw_b)
                ok, rej_rsn, adv_pct = _check_catchup_eligible(
                    cand, t_last, df_15m, active_15m, live_price, sl, tp
                )
                if not ok:
                    if is_catchup:
                        catchup_reject_reasons[b] = rej_rsn
                    continue

                raw_px = live_price if is_catchup else cand.entry_price
                entry = raw_px * (1.0 + d * SLIPPAGE_PCT)
                sd = abs(entry - sl)
                rr = d * (tp - entry) / sd if (sd > 0.0 and ((d == 1 and sl < entry) or (d == -1 and sl > entry))) else 0.0
                if rr >= BOX_CHOP_MIN_RR:
                    qty, notional, eff_lev, risk_usd = calc_position_size(sizing_equity, CHOP_RISK_PCT, entry, sl)
                    if qty > 0.0:
                        ts_ms = int(ctx.last_bar_open.timestamp() * 1000)
                        cu_suffix = f"（安全網補抓：距原訊號 {(t_last - b) * 15}m，偏離 {adv_pct*100:+.2f}%）" if is_catchup else ""
                        rev_suffix = "（順勢尾倉反手讓位）" if is_chop_runner_open else ("（平舊倉反手）" if can_reverse_open else "")
                        tp_rule_hint = (
                            f"｜順大環境/中性：到對邊先鎖{int(round(CHOP_SPLIT_TP_RATIO*100))}%留尾倉追趨勢"
                            if should_split_chop_tp(d, ctx.macro_regime)
                            else "｜逆大環境：到對邊100%全平落袋防撐不久"
                        )
                        action = d_str
                        edge_pct_i = int(round(BOX_FAST15M_EDGE_ZONE * 100.0))
                        if is_fast_edge:
                            sig_lbl = "RSI" if cand.signal_type == "MTF_15M_RSI_DIV" else "MACD"
                            strat_name = "CHOP_EDGE20_15M"
                            reason = f"動態箱體 Box #{b_bid} 箱緣 {edge_pct_i}% 快攻觸發 {d_str}（15m {sig_lbl} 緊貼背離 ≤1.2% 免等 4H・賺賠比 {rr:.2f}R ≥ {BOX_CHOP_MIN_RR:.1f}R）。{rev_suffix}{cu_suffix}"
                            sl_note_s = f"箱緣 {edge_pct_i}% 快攻・箱體外 0.25×日ATR（Box #{b_bid}）{tp_rule_hint}{rev_suffix}{cu_suffix}"
                        else:
                            strat_name = "CHOP_METHOD_C"
                            reason = f"動態箱體 Box #{b_bid} 觸發雙重確認 {d_str}（賺賠比 {rr:.2f}R ≥ {BOX_CHOP_MIN_RR:.1f}R）。{rev_suffix}{cu_suffix}"
                            sl_note_s = f"箱體外 0.25×日ATR（Box #{b_bid}）{tp_rule_hint}{rev_suffix}{cu_suffix}"
                        pending_sig_bar_idx = b
                        pending = PendingEntry(
                            signal_id=sig_id,
                            entry_ts_ms=ts_ms,
                            entry_time_utc=ctx.last_bar_close,
                            gear="CHOP_BOX",
                            strategy=strat_name,
                            direction=d_str,
                            entry_box_id=b_bid,
                            entry_price=entry,
                            initial_sl=sl,
                            take_profit=tp,
                            risk_pct=CHOP_RISK_PCT,
                            qty=qty,
                            notional_usd=notional,
                            leverage=eff_lev,
                            risk_usd=risk_usd,
                            rr_ratio=rr,
                            sl_note=sl_note_s,
                            replaces_open_reason="REVERSE" if (is_chop_runner_open or can_reverse_open) else "",
                        )
                        break
                else:
                    if is_catchup:
                        catchup_reject_reasons[b] = f"補單賠率 {rr:.2f}R < {BOX_CHOP_MIN_RR:.1f}R"
                    else:
                        last_chop_rr_skip = rr

            if pending is None:
                if last_chop_rr_skip is not None:
                    reason = f"箱體訊號賠率僅 {last_chop_rr_skip:.2f}R < {BOX_CHOP_MIN_RR:.1f}R（進場位置太靠近箱子中間），自動跳過。"
                else:
                    edge_pct_i = int(round(BOX_FAST15M_EDGE_ZONE * 100.0))
                    div_lbl = "15m MACD/RSI 背離" if BTC_CHOP_RSI_ENABLED else "15m MACD 背離"
                    reason = (
                        f"動態箱體 Box #{cur_bid} 成型中，等待 48h 內同時出現 {div_lbl}＋4H 2B/1-2-3 雙重確認"
                        f"（或箱體上下緣 {edge_pct_i}% 內出現緊貼 {div_lbl} ≤1.2% 免等 4H 快攻）。"
                    )

    elif is_eth and exp_bias in ("BEARISH", "BULLISH"):
        want_d = -1 if exp_bias == "BEARISH" else 1
        d_str = "SHORT" if want_d == -1 else "LONG"
        for b in range(t_last, catchup_lo - 1, -1):
            if can_reverse_open and d_str == open_pos_dir:
                break
            # Symmetric Method C using strict_chop_m6 (matching ETH checklist during EXP lock)
            cand_exp = _match_method_c(b, ctx.strict_chop_m6, ctx.chop_htf, allow_dir=want_d)
            if cand_exp is None:
                m6_tight = [
                    e for e in ctx.strict_chop_m6
                    if e.bar_index == b and e.direction == want_d
                    and (e.risk_dist / max(e.entry_price, 1e-9) <= BF_MAX_RAW_SL_PCT)
                ]
                if m6_tight:
                    cand_exp = m6_tight[-1]
            if cand_exp is None:
                continue

            is_catchup = b < t_last
            sig_ts_ms = int(idx15[b].to_pydatetime().timestamp() * 1000)
            sig_id = f"ETH_{sig_ts_ms}_EXP_{d_str}"
            if sig_id in used_ids:
                if is_catchup:
                    catchup_reject_reasons[b] = "已進場過"
                continue

            sl = cand_exp.stop_loss
            ok, rej_rsn, adv_pct = _check_catchup_eligible(
                cand_exp, t_last, df_15m, active_15m, live_price, sl, None
            )
            if not ok:
                if is_catchup:
                    catchup_reject_reasons[b] = rej_rsn
                continue

            raw_px = live_price if is_catchup else cand_exp.entry_price
            entry = raw_px * (1.0 + want_d * SLIPPAGE_PCT)
            qty, notional, eff_lev, risk_usd = calc_position_size(sizing_equity, ETH_EXP_RISK_PCT, entry, sl)
            if qty > 0.0:
                ts_ms = int(ctx.last_bar_open.timestamp() * 1000)
                cu_suffix = f"（安全網補抓：距原訊號 {(t_last - b) * 15}m，偏離 {adv_pct*100:+.2f}%）" if is_catchup else ""
                rev_suffix = "（平舊倉反手）" if can_reverse_open else ""
                action = d_str
                strat_code = "ETH_EXP_BEAR_A12" if want_d == -1 else "ETH_EXP_BULL_A12"
                reason = f"前瞻預期鎖觸發 ETH V1 {d_str}（{cand_exp.signal_type}，緊貼止損 {abs(entry-sl)/entry*100:.2f}%），不設止盈長抱。{rev_suffix}{cu_suffix}"
                pending_sig_bar_idx = b
                pending = PendingEntry(
                    signal_id=sig_id,
                    entry_ts_ms=ts_ms,
                    entry_time_utc=ctx.last_bar_close,
                    gear="EXP_RUNNER",
                    strategy=strat_code,
                    direction=d_str,
                    entry_box_id=-1,
                    entry_price=entry,
                    initial_sl=sl,
                    take_profit=None,
                    risk_pct=ETH_EXP_RISK_PCT,
                    qty=qty,
                    notional_usd=notional,
                    leverage=eff_lev,
                    risk_usd=risk_usd,
                    rr_ratio=None,
                    sl_note=f"ETH 前瞻預期鎖緊貼窄停損（+2R保本＋3.5x日ATR長抱）{rev_suffix}{cu_suffix}",
                    symbol=ETH_SYMBOL,
                    replaces_open_reason="REVERSE" if can_reverse_open else "",
                )
                break
        if pending is None:
            block_zh = "已封鎖做多" if want_d == -1 else "已封鎖做空"
            reason = (
                f"🎯 ETH 前瞻預期鎖【只准{'做空' if want_d==-1 else '做多'}】生效中（{block_zh}）｜"
                f"等待 4H 壓力/支撐出現緊貼 15m MACD 背離（止損 ≤ 1.2%）或 48h 雙重確認（Method C）進場。"
            )

    elif is_eth:
        for b in range(t_last, catchup_lo - 1, -1):
            cand = _match_method_c(b, ctx.chop_m6, ctx.chop_htf)
            if cand is None:
                continue
            d = cand.direction
            d_str = "LONG" if d == 1 else "SHORT"
            if can_reverse_open and d_str == open_pos_dir:
                continue
            is_catchup = b < t_last
            sig_ts_ms = int(idx15[b].to_pydatetime().timestamp() * 1000)
            sig_id = f"ETH_{sig_ts_ms}_V1CHOP_{d_str}"
            if sig_id in used_ids:
                if is_catchup:
                    catchup_reject_reasons[b] = "已進場過"
                continue

            sl = cand.stop_loss
            ref_tp = cand.entry_price + d * ETH_CHOP_TP_R * abs(cand.entry_price - sl)
            ok, rej_rsn, adv_pct = _check_catchup_eligible(
                cand, t_last, df_15m, active_15m, live_price, sl, ref_tp
            )
            if not ok:
                if is_catchup:
                    catchup_reject_reasons[b] = rej_rsn
                continue

            raw_px = live_price if is_catchup else cand.entry_price
            entry = raw_px * (1.0 + d * SLIPPAGE_PCT)
            sd = abs(entry - sl)
            tp = entry + d * ETH_CHOP_TP_R * sd
            if sd > 0.0 and ((d == 1 and sl < entry) or (d == -1 and sl > entry)):
                qty, notional, eff_lev, risk_usd = calc_position_size(sizing_equity, ETH_CHOP_RISK_PCT, entry, sl)
                if qty > 0.0:
                    ts_ms = int(ctx.last_bar_open.timestamp() * 1000)
                    cu_suffix = f"（安全網補抓：距原訊號 {(t_last - b) * 15}m，偏離 {adv_pct*100:+.2f}%）" if is_catchup else ""
                    rev_suffix = "（平舊倉反手）" if can_reverse_open else ""
                    action = d_str
                    reason = f"ETH V1 震盪觸發雙重確認 {d_str}（固定 3R 止盈 ${tp:,.2f}）。{rev_suffix}{cu_suffix}"
                    pending_sig_bar_idx = b
                    pending = PendingEntry(
                        signal_id=sig_id,
                        entry_ts_ms=ts_ms,
                        entry_time_utc=ctx.last_bar_close,
                        gear="ETH_V1_CHOP",
                        strategy="ETH_V1_CHOP_C3R",
                        direction=d_str,
                        entry_box_id=-1,
                        entry_price=entry,
                        initial_sl=sl,
                        take_profit=tp,
                        risk_pct=ETH_CHOP_RISK_PCT,
                        qty=qty,
                        notional_usd=notional,
                        leverage=eff_lev,
                        risk_usd=risk_usd,
                        rr_ratio=ETH_CHOP_TP_R,
                        sl_note=f"ETH V1 緊貼原始停損・3R 限價止盈{rev_suffix}{cu_suffix}",
                        symbol=ETH_SYMBOL,
                        replaces_open_reason="REVERSE" if can_reverse_open else "",
                    )
                    break
        if pending is None:
            reason = "ETH V1 震盪待機中，等待 48h 內同時出現 15m MACD 背離＋4H 2B/1-2-3 雙重確認（固定 3R）。"

    else:
        if intraday_break_dir:
            brk_zh = "向上突破" if intraday_break_dir == "UP" else "向下跌破"
            brk_px_s = f"${intraday_break_price:,.1f}" if intraday_break_price is not None else "—"
            brk_lvl_s = f"${intraday_break_level:,.1f}" if intraday_break_level is not None else "—"
            if exp_bias == "BEARISH":
                reason = (
                    f"⚡ 舊箱體 Box #{intraday_break_box_id} 已於 {intraday_break_time_tw} 4H 收盤{brk_zh}"
                    f"（{brk_px_s} vs 門檻 {brk_lvl_s}）永久作廢；前瞻預期鎖【偏空・箱頂做空模式】已就緒（封鎖做多），"
                    f"等待重新橫盤 ≥ {BOX_MIN_DAYS} 天（寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體。"
                )
            elif exp_bias == "BULLISH":
                reason = (
                    f"⚡ 舊箱體 Box #{intraday_break_box_id} 已於 {intraday_break_time_tw} 4H 收盤{brk_zh}"
                    f"（{brk_px_s} vs 門檻 {brk_lvl_s}）永久作廢；前瞻預期鎖【偏多・箱底做多模式】已就緒（封鎖做空），"
                    f"等待重新橫盤 ≥ {BOX_MIN_DAYS} 天（寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體。"
                )
            else:
                reason = (
                    f"⚡ 舊箱體 Box #{intraday_break_box_id} 已於 {intraday_break_time_tw} 4H 收盤{brk_zh}"
                    f"（{brk_px_s} vs 門檻 {brk_lvl_s}）永久作廢；等待重新橫盤 ≥ {BOX_MIN_DAYS} 天"
                    f"（寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體，或等待大魚雷達亮燈。"
                )
        elif exp_bias == "BEARISH":
            reason = (
                "🎯 前瞻預期鎖【偏空・箱頂做空模式】已就緒（封鎖做多），但目前尚無乾淨動態平移箱體"
                f"（需橫盤 ≥ {BOX_MIN_DAYS} 天、寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}%），等待新箱體成型後於上緣提前做空。"
            )
        elif exp_bias == "BULLISH":
            reason = (
                "🎯 前瞻預期鎖【偏多・箱底做多模式】已就緒（封鎖做空），但目前尚無乾淨動態平移箱體"
                f"（需橫盤 ≥ {BOX_MIN_DAYS} 天、寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}%），等待新箱體成型後於下緣提前做多。"
            )
        else:
            reason = f"大魚雷達未亮燈，且目前沒有乾淨動態平移箱體（寬度 ≤ {BOX_MAX_WIDTH_PCT:.0f}% 橫盤 ≥ {BOX_MIN_DAYS} 天），空手休息。"

    # Hold reason update (NEVER overwrite blackout/holiday/stale pause reasons!)
    if has_open_pos and pending is None:
        action = "HOLD"
        if paused_state:
            if not is_locked_runner:
                reason = f"{reason} 目前持有 {sym_lbl} {'做多' if open_pos_dir == 'LONG' else '做空'} 倉位（暫停自動反手）。"
        elif is_chop_runner_open:
            reason = (
                f"目前持有 BTC {'做多' if open_pos_dir == 'LONG' else '做空'} 順勢尾倉"
                f"（已鎖定 {int(round(CHOP_SPLIT_TP_RATIO * 100))}% 利潤，剩餘移保本＋{CHOP_RUNNER_TRAIL_ATR_MULT:.1f}×日ATR 追蹤中；"
                "若出現大魚或反向訊號將自動讓位）。"
            )
        elif can_reverse_open:
            tail_txt = "反向大魚或反向箱體訊號" if not is_eth else "反向大魚或反向雙重確認訊號"
            reason = (
                f"目前持有 {sym_lbl} {'做多' if open_pos_dir == 'LONG' else '做空'} 倉位管理中"
                f"（尚未進入保本長抱，若出現{tail_txt}將自動平倉反手）。"
            )

    # Build consistent 48h confirmation pills & unfiltered recent_evs annotations
    lookback = max(0, t_last - ARM_WINDOW_15M_BARS)
    checklist_m6 = ctx.strict_chop_m6 if (is_eth and exp_bias in ("BEARISH", "BULLISH")) else ctx.chop_m6
    m6_l, m6_l_age, m6_l_b = _summarize_48h_signal_side(checklist_m6, 1, lookback, t_last, df_15m, active_15m)
    m6_s, m6_s_age, m6_s_b = _summarize_48h_signal_side(checklist_m6, -1, lookback, t_last, df_15m, active_15m)
    htf_l, htf_l_age, htf_l_b = _summarize_48h_signal_side(ctx.chop_htf, 1, lookback, t_last, df_15m, active_15m)
    htf_s, htf_s_age, htf_s_b = _summarize_48h_signal_side(ctx.chop_htf, -1, lookback, t_last, df_15m, active_15m)

    recent_evs = sorted(
        [x for x in ctx.all_raw_events if x.bar_index >= lookback],
        key=lambda x: x.bar_index,
        reverse=True,
    )[:8]
    recent_list: List[Dict[str, Any]] = []
    px_dec = 2 if is_eth else 1
    for e in recent_evs:
        ts_c = idx15[e.bar_index].to_pydatetime() + timedelta(minutes=15)
        d_e = e.direction
        d_str_e = "LONG" if d_e == 1 else "SHORT"
        sl_pct_e = (e.risk_dist / e.entry_price * 100.0) if e.entry_price > 0 else 0.0
        is_peak_src = (e.signal_type == "MTF_15M_DIV" and e.meta.get("vol_src") == "PEAK")
        status_txt = "未進場：等待條件確認"
        status_cls = "badge-slate"

        if pending is not None and pending_sig_bar_idx == e.bar_index and d_str_e == pending.direction:
            status_txt = "✅ 已補抓開單" if pending_sig_bar_idx < t_last else "✅ 已觸發開單"
            status_cls = "badge-green"
        elif e.bar_index in catchup_reject_reasons:
            status_txt = f"未補單：{catchup_reject_reasons[e.bar_index]}"
            status_cls = "badge-amber"
        elif is_blackout:
            status_txt = "⏸ 鎖倉暫停開單"
            status_cls = "badge-red"
        elif is_hol:
            status_txt = "⏸ 休市暫停開單"
            status_cls = "badge-amber"
        elif not is_fresh_bar:
            status_txt = "⏸ 數據過期暫停"
            status_cls = "badge-amber"
        elif has_open_pos and (
            is_locked_runner
            or (is_chop_runner_open and not in_bf and d_str_e == open_pos_dir)
            or (not is_chop_runner_open and d_str_e == open_pos_dir and not (not is_eth and in_bf and open_pos_gear == "CHOP_BOX"))
        ):
            status_txt = "⏸ 已有持倉（未開新單）"
            status_cls = "badge-slate"
        elif in_bf:
            reasons_e: List[str] = []
            if bf_dir != 0 and d_e != bf_dir:
                reasons_e.append("與大魚燈方向相反")
            if d_e == 1 and not above_ema20:
                reasons_e.append("EMA20 防接飛刀")
            if e.signal_type != "MTF_15M_DIV":
                reasons_e.append("大魚檔僅取 15m MACD 背離")
            elif is_peak_src:
                reasons_e.append("大魚檔需收盤放量（不含插針量）")
            elif (not is_eth) and BTC_BF_WICK_ENABLED and float(e.meta.get("rej_ratio", 1.0)) < BTC_BF_WICK_MIN_REJ:
                reasons_e.append(f"收盤影線拒絕 {float(e.meta.get('rej_ratio', 0.0))*100:.0f}% < {BTC_BF_WICK_MIN_REJ*100:.0f}%")
            if e.risk_dist / max(e.entry_price, 1e-9) > BF_MAX_RAW_SL_PCT:
                reasons_e.append("原始止損 > 1.2%")
            if reasons_e:
                status_txt = "未進場：" + "・".join(reasons_e)
                status_cls = "badge-amber"
            elif e.bar_index < t_last:
                status_txt = "歷史參考訊號"
                status_cls = "badge-slate"
        elif (not is_eth) and cur_act and cur_hi is not None and cur_lo is not None and cur_hi > cur_lo:
            bw_e = cur_hi - cur_lo
            if exp_bias in ("BEARISH", "BULLISH"):
                want_d_e = -1 if exp_bias == "BEARISH" else 1
                if d_e != want_d_e:
                    status_txt = "未進場：前瞻鎖封鎖逆勢"
                    status_cls = "badge-red"
                else:
                    pos_e = (e.entry_price - cur_lo) / bw_e * 100.0
                    edge_lo_e = (1.0 - EXP_BOX_EDGE_ZONE) * 100.0 if want_d_e == -1 else 0.0
                    edge_hi_e = 100.0 if want_d_e == -1 else EXP_BOX_EDGE_ZONE * 100.0
                    if not (edge_lo_e <= pos_e <= edge_hi_e):
                        status_txt = f"未進場：箱內 {pos_e:.0f}% 非{'上緣' if want_d_e==-1 else '下緣'}35%"
                        status_cls = "badge-amber"
                    elif e.signal_type in M15_DIV_SIGNAL_TYPES and (e.risk_dist / max(e.entry_price, 1e-9) > BF_MAX_RAW_SL_PCT):
                        w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
                        if not any(h.direction == d_e and w_lo <= h.bar_index <= e.bar_index for h in ctx.chop_htf):
                            status_txt = "未進場：止損 > 1.2% 且缺4H確認"
                            status_cls = "badge-amber"
                        elif e.bar_index < t_last:
                            status_txt = "歷史參考訊號"
                            status_cls = "badge-slate"
                    elif e.signal_type not in M15_DIV_SIGNAL_TYPES:
                        w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
                        if not any(m.direction == d_e and w_lo <= m.bar_index <= e.bar_index for m in ctx.chop_m6):
                            status_txt = "未進場：缺15m背離配對"
                            status_cls = "badge-amber"
                        elif e.bar_index < t_last:
                            status_txt = "歷史參考訊號"
                            status_cls = "badge-slate"
                    elif e.bar_index < t_last:
                        status_txt = "歷史參考訊號"
                        status_cls = "badge-slate"
            else:
                reasons_e = []
                w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
                if e.signal_type in M15_DIV_SIGNAL_TYPES:
                    has_pair = any(h.direction == d_e and w_lo <= h.bar_index <= e.bar_index for h in ctx.chop_htf)
                    if not has_pair:
                        pos_frac_e = (e.entry_price - cur_lo) / bw_e
                        fast_edge_ok = (
                            BOX_FAST15M_EDGE_ZONE > 0.0
                            and (e.risk_dist / max(e.entry_price, 1e-9)) <= BF_MAX_RAW_SL_PCT
                            and (
                                (d_e == -1 and (1.0 - BOX_FAST15M_EDGE_ZONE) <= pos_frac_e <= 1.0)
                                or (d_e == 1 and 0.0 <= pos_frac_e <= BOX_FAST15M_EDGE_ZONE)
                            )
                        )
                        if not fast_edge_ok:
                            reasons_e.append("缺4H確認")
                else:
                    has_pair = any(m.direction == d_e and w_lo <= m.bar_index <= e.bar_index for m in ctx.chop_m6)
                    if not has_pair:
                        reasons_e.append("缺15m背離")
                buf_e = BOX_CHOP_SL_ATR_BUF * last_a1d
                sl_e = (cur_lo - buf_e) if d_e == 1 else (cur_hi + buf_e)
                tp_e = (cur_hi - BOX_CHOP_TP_INSET * bw_e) if d_e == 1 else (cur_lo + BOX_CHOP_TP_INSET * bw_e)
                sd_e = abs(e.entry_price - sl_e)
                rr_e = (d_e * (tp_e - e.entry_price) / sd_e) if (sd_e > 0.0 and ((d_e == 1 and sl_e < e.entry_price) or (d_e == -1 and sl_e > e.entry_price))) else 0.0
                if rr_e < BOX_CHOP_MIN_RR:
                    reasons_e.append(f"賠率 {rr_e:.2f}R < {BOX_CHOP_MIN_RR:.1f}R")
                if reasons_e:
                    suffix = "（太靠箱中）" if (len(reasons_e) == 1 and reasons_e[0].startswith("賠率")) else ""
                    status_txt = "未進場：" + "・".join(reasons_e) + suffix
                    status_cls = "badge-amber"
                elif e.bar_index < t_last:
                    status_txt = "歷史參考訊號"
                    status_cls = "badge-slate"
        elif is_eth and exp_bias in ("BEARISH", "BULLISH"):
            want_d_e = -1 if exp_bias == "BEARISH" else 1
            if d_e != want_d_e:
                status_txt = "未進場：前瞻鎖封鎖逆勢"
                status_cls = "badge-red"
            elif is_peak_src:
                status_txt = "未進場：插針量僅限震盪中性雙重確認"
                status_cls = "badge-amber"
            elif e.signal_type == "MTF_15M_DIV" and (e.risk_dist / max(e.entry_price, 1e-9) > BF_MAX_RAW_SL_PCT):
                w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
                if not any(h.direction == d_e and w_lo <= h.bar_index <= e.bar_index for h in ctx.chop_htf):
                    status_txt = "未進場：止損 > 1.2% 且缺4H確認"
                    status_cls = "badge-amber"
                elif e.bar_index < t_last:
                    status_txt = "歷史參考訊號"
                    status_cls = "badge-slate"
            elif e.signal_type != "MTF_15M_DIV":
                w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
                if not any(m.direction == d_e and w_lo <= m.bar_index <= e.bar_index for m in ctx.strict_chop_m6):
                    status_txt = "未進場：缺15m背離配對"
                    status_cls = "badge-amber"
                elif e.bar_index < t_last:
                    status_txt = "歷史參考訊號"
                    status_cls = "badge-slate"
            elif e.bar_index < t_last:
                status_txt = "歷史參考訊號"
                status_cls = "badge-slate"
        elif is_eth:
            w_lo = max(0, e.bar_index - ARM_WINDOW_15M_BARS)
            if e.signal_type == "MTF_15M_DIV":
                if not any(h.direction == d_e and w_lo <= h.bar_index <= e.bar_index for h in ctx.chop_htf):
                    status_txt = "未進場：缺4H確認"
                    status_cls = "badge-amber"
                elif e.bar_index < t_last:
                    status_txt = "歷史參考訊號"
                    status_cls = "badge-slate"
            else:
                if not any(m.direction == d_e and w_lo <= m.bar_index <= e.bar_index for m in ctx.chop_m6):
                    status_txt = "未進場：缺15m背離"
                    status_cls = "badge-amber"
                elif e.bar_index < t_last:
                    status_txt = "歷史參考訊號"
                    status_cls = "badge-slate"
        else:
            status_txt = (
                f"未進場：舊箱體已於盤中 4H {'突破' if intraday_break_dir == 'UP' else '跌破'}作廢"
                if intraday_break_dir
                else "未進場：目前無成型箱體"
            )
            status_cls = "badge-slate"

        sig_type_disp = (
            "MTF_15M_DIV(箱緣插針量)" if is_peak_src
            else ("MTF_15M_RSI_DIV" if e.signal_type == "MTF_15M_RSI_DIV" else e.signal_type)
        )
        recent_list.append({
            "time_tw": fmt_tw(ts_c),
            "type": sig_type_disp,
            "dir": d_str_e,
            "price": round(e.entry_price, px_dec),
            "orig_sl": round(e.stop_loss, px_dec),
            "sl_pct": round(sl_pct_e, 2),
            "status": status_txt,
            "status_cls": status_cls,
        })

    checklist: Dict[str, Any] = {
        "m6_long_48h": m6_l,
        "m6_long_age_h": m6_l_age,
        "m6_long_sl_breached": m6_l_b,
        "m6_short_48h": m6_s,
        "m6_short_age_h": m6_s_age,
        "m6_short_sl_breached": m6_s_b,
        "htf_long_48h": htf_l,
        "htf_long_age_h": htf_l_age,
        "htf_long_sl_breached": htf_l_b,
        "htf_short_48h": htf_s,
        "htf_short_age_h": htf_s_age,
        "htf_short_sl_breached": htf_s_b,
        "has_box": bool(cur_act and cur_hi is not None and cur_lo is not None and cur_hi > cur_lo),
    }
    if (not is_eth) and cur_act and cur_hi is not None and cur_lo is not None and cur_hi > cur_lo and math.isfinite(last_a1d):
        bw_c = cur_hi - cur_lo
        buf_c = BOX_CHOP_SL_ATR_BUF * last_a1d
        short_sl = cur_hi + buf_c
        short_tp = cur_lo + BOX_CHOP_TP_INSET * bw_c
        short_min_px = (short_tp + BOX_CHOP_MIN_RR * short_sl) / (1.0 + BOX_CHOP_MIN_RR)
        long_sl = cur_lo - buf_c
        long_tp = cur_hi - BOX_CHOP_TP_INSET * bw_c
        long_max_px = (long_tp + BOX_CHOP_MIN_RR * long_sl) / (1.0 + BOX_CHOP_MIN_RR)
        checklist.update({
            "short_sl": float(short_sl),
            "short_tp": float(short_tp),
            "short_min_px": float(short_min_px),
            "long_sl": float(long_sl),
            "long_tp": float(long_tp),
            "long_max_px": float(long_max_px),
            "break_lo": float(cur_lo * (1.0 - BOX_BREAK_BUF_PCT / 100.0)),
            "break_hi": float(cur_hi * (1.0 + BOX_BREAK_BUF_PCT / 100.0)),
            "exp_bear_zone_lo": float(cur_lo + (1.0 - EXP_BOX_EDGE_ZONE) * bw_c),
            "exp_bear_zone_hi": float(cur_hi),
            "exp_bear_sl": float(cur_hi * (1.0 + BF_BOX_SL_PCT_BUF)),
            "exp_bull_zone_lo": float(cur_lo),
            "exp_bull_zone_hi": float(cur_lo + EXP_BOX_EDGE_ZONE * bw_c),
            "exp_bull_sl": float(cur_lo * (1.0 - BF_BOX_SL_PCT_BUF)),
            "fast_short_px": float(cur_lo + (1.0 - BOX_FAST15M_EDGE_ZONE) * bw_c),
            "fast_long_px": float(cur_lo + BOX_FAST15M_EDGE_ZONE * bw_c),
            "fast_edge_pct": float(BOX_FAST15M_EDGE_ZONE * 100.0),
        })
    elif is_eth and cur_act and cur_hi is not None and cur_lo is not None and cur_hi > cur_lo:
        bw_c = cur_hi - cur_lo
        checklist.update({
            "eth_edge_short_px": float(cur_lo + (1.0 - ETH_EDGE_ZONE) * bw_c),
            "eth_edge_long_px": float(cur_lo + ETH_EDGE_ZONE * bw_c),
            "eth_edge_pct": float(ETH_EDGE_ZONE * 100.0),
        })

    return BTCStateSnapshot(
        last_bar_open_utc=ctx.last_bar_open,
        last_bar_close_utc=ctx.last_bar_close,
        last_close=last_close,
        live_price=live_price,
        last_1d_close=ctx.last_1d_close,
        ema20_1d=ctx.ema20_1d,
        above_ema20_1d=above_ema20,
        atr_1d=last_a1d,
        gear_code=gear_code,
        in_bf_regime=in_bf,
        bf_dir=bf_dir,
        radar_override=ctx.override_mode,
        box_active=cur_act,
        box_id=cur_bid,
        box_lo=cur_lo,
        box_hi=cur_hi,
        box_width_pct=box_w_pct,
        box_pos_pct=box_pos_pct,
        days_since_last_box=days_since,
        last_box_end=last_box_end,
        recent_boxes=ctx.box_logs[-6:] if not is_eth else ctx.box_logs[-3:],
        action=action,
        action_reason=reason,
        pending_entry=pending,
        recent_signals=recent_list,
        bfl_15m=ctx.bfl_15m,
        bfs_15m=ctx.bfs_15m,
        box_act_15m=act15 if not is_eth else np.zeros(len(df_15m), dtype=bool),
        box_id_15m=bid15 if not is_eth else np.full(len(df_15m), -1, dtype=np.int64),
        atr_1d_15m=ctx.atr_1d_15m,
        macro_regime_15m=ctx.macro_regime_15m,
        macro_regime=ctx.macro_regime,
        expectation_bias=exp_bias,
        expectation_votes=str(exp_info["votes"]),
        expectation_mode_label=str(exp_info["mode_label"]),
        expectation_reason=str(exp_info["reason"]),
        expectation_signals=list(exp_info["signals"]),
        symbol=ctx.symbol,
        engine_name="ETH 舊版 V1（緊貼A + 震盪C 3R + 箱緣20%插針爆量）" if is_eth else "BTC 動態平移箱體 × 大魚雷達",
        entry_checklist=checklist,
        intraday_break_dir=intraday_break_dir,
        intraday_break_box_id=intraday_break_box_id,
        intraday_break_price=intraday_break_price,
        intraday_break_level=intraday_break_level,
        intraday_break_time_tw=intraday_break_time_tw,
        intraday_break_box_lo=intraday_break_box_lo,
        intraday_break_box_hi=intraday_break_box_hi,
    )


def evaluate_btc_state(
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    df_1d: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
    radar_daily: pd.DataFrame,
    override_mode: str,
    is_blackout: bool,
    now_utc: datetime,
    sizing_equity: float,
    has_open_pos: bool,
    open_pos_dir: str = "",
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    existing_signal_ids: Optional[Set[str]] = None,
    open_pos_gear: str = "",
    open_pos_tp_done: bool = False,
    macro_daily: Optional[pd.DataFrame] = None,
    open_pos_be_done: bool = False,
) -> BTCStateSnapshot:
    ctx = prepare_symbol_context(
        symbol=SYMBOL, df_15m=df_15m, df_4h=df_4h, df_1d=df_1d,
        active_15m=active_15m, radar_daily=radar_daily,
        macro_daily=macro_daily, override_mode=override_mode,
    )
    return evaluate_entry_state(
        ctx=ctx, is_blackout=is_blackout, now_utc=now_utc,
        sizing_equity=sizing_equity, has_open_pos=has_open_pos,
        open_pos_dir=open_pos_dir, radar_snap=radar_snap,
        existing_signal_ids=existing_signal_ids,
        open_pos_gear=open_pos_gear, open_pos_tp_done=open_pos_tp_done,
        open_pos_be_done=open_pos_be_done,
    )


def evaluate_eth_v1_state(
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    df_1d: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
    radar_daily: pd.DataFrame,
    override_mode: str,
    is_blackout: bool,
    now_utc: datetime,
    sizing_equity: float,
    has_open_pos: bool,
    open_pos_dir: str = "",
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    existing_signal_ids: Optional[Set[str]] = None,
    open_pos_gear: str = "",
    open_pos_be_done: bool = False,
    macro_daily: Optional[pd.DataFrame] = None,
) -> BTCStateSnapshot:
    ctx = prepare_symbol_context(
        symbol=ETH_SYMBOL, df_15m=df_15m, df_4h=df_4h, df_1d=df_1d,
        active_15m=active_15m, radar_daily=radar_daily,
        macro_daily=macro_daily, override_mode=override_mode,
    )
    return evaluate_entry_state(
        ctx=ctx, is_blackout=is_blackout, now_utc=now_utc,
        sizing_equity=sizing_equity, has_open_pos=has_open_pos,
        open_pos_dir=open_pos_dir, radar_snap=radar_snap,
        existing_signal_ids=existing_signal_ids,
        open_pos_gear=open_pos_gear, open_pos_be_done=open_pos_be_done,
    )


# ==============================================================================
# 4. BTC & ETH Forward-Only Settlement Ledger & Real-Time Reconciliation
# ==============================================================================

def load_btc_ledger(csv_path: Path) -> List[Dict[str, str]]:
    if not csv_path.exists():
        return []
    rows: List[Dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append({col: str(r.get(col, "") or "") for col in LEDGER_COLUMNS})
    return rows


def save_btc_ledger(rows: List[Dict[str, str]], csv_path: Path) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LEDGER_COLUMNS)
        writer.writeheader()
        for r in rows:
            writer.writerow({col: r.get(col, "") for col in LEDGER_COLUMNS})


def _cum_realized(rows: List[Dict[str, str]]) -> float:
    tot = 0.0
    for r in rows:
        if r.get("status") == "CLOSED":
            try:
                tot += float(r["realized_pnl_usd"])
            except ValueError:
                pass
    return tot


def _price_fmt(val: float, symbol: str) -> str:
    return f"{val:.2f}" if symbol == ETH_SYMBOL else f"{val:.1f}"


def _apply_partial_tp(
    d: int,
    qty: float,
    entry_px: float,
    tp_val: float,
    partial_pnl: float,
    partial_fee: float,
) -> Tuple[float, float, float, float]:
    """Bank CHOP_SPLIT_TP_RATIO portion at limit TP; returns (qty_rem, net_tp, new_partial_pnl, new_partial_fee)."""
    q_tp = qty * CHOP_SPLIT_TP_RATIO
    qty_rem = qty - q_tp
    fee_tp = q_tp * entry_px * TAKER_FEE + q_tp * tp_val * MAKER_FEE
    gross_tp = d * (tp_val - entry_px) * q_tp
    net_tp = gross_tp - fee_tp
    return qty_rem, net_tp, partial_pnl + net_tp, partial_fee + fee_tp


def _finalize_closed_row(
    r: Dict[str, str],
    rows: List[Dict[str, str]],
    d: int,
    entry_px: float,
    qty: float,
    risk_usd: float,
    tp_done: bool,
    partial_pnl: float,
    partial_fee: float,
    raw_ex: float,
    ex_ts: datetime,
    rsn: str,
    is_maker: bool,
    now_tw: str,
) -> Dict[str, str]:
    row_sym = (r.get("symbol") or SYMBOL).strip().upper()
    exec_ex = raw_ex if is_maker else max(raw_ex * (1.0 - d * SLIPPAGE_PCT), 1e-9)
    rem_gross = d * (exec_ex - entry_px) * qty
    rem_fee = qty * entry_px * TAKER_FEE + qty * exec_ex * (MAKER_FEE if is_maker else TAKER_FEE)
    fee = partial_fee + rem_fee
    net = partial_pnl + (rem_gross - rem_fee)
    r_mult = (net / risk_usd) if risk_usd > 0.0 else 0.0
    final_rsn = f"SPLIT+{rsn}" if tp_done else rsn
    r["status"] = "CLOSED"
    r["exit_time_tw"] = fmt_tw(ex_ts)
    r["exit_price"] = _price_fmt(exec_ex, row_sym)
    r["fee_usd"] = f"{fee:.2f}"
    r["realized_pnl_usd"] = f"{net:.2f}"
    r["realized_r"] = f"{r_mult:+.2f}"
    r["cum_pnl_usd"] = f"{_cum_realized(rows):.2f}"
    r["last_updated_tw"] = now_tw
    news_m = re.search(r"\[NEWS_(?:CONFLICT|ALIGN|CLEAR|UNAVAILABLE)[^\]]*\]", r.get("notes", ""))
    r["notes"] = f"CLOSED: {final_rsn} | {news_m.group(0)}" if news_m else f"CLOSED: {final_rsn}"
    return dict(r)


def reconcile_btc_ledger(
    rows: List[Dict[str, str]],
    df_15m: pd.DataFrame,
    active_15m: Optional[Dict[str, Any]],
    snap: Any,  # BTCStateSnapshot or SymbolContext
    now_utc: datetime,
    target_symbol: str = SYMBOL,
    partial_tp_out: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Strictly forward-only bar reconciliation using persistent `last_reconciled_ts_ms` cursor.

    NEVER replays bars <= cursor_ms, eliminating time-travel self-stopouts on BE/trailing runners
    and retroactive override flips.
    """
    newly_closed: List[Dict[str, str]] = []
    open_ts_ns = df_15m.index.as_unit("ns").asi8
    opens = df_15m["open"].to_numpy(dtype=np.float64)
    highs = df_15m["high"].to_numpy(dtype=np.float64)
    lows = df_15m["low"].to_numpy(dtype=np.float64)
    closes = df_15m["close"].to_numpy(dtype=np.float64)
    now_tw = fmt_tw(now_utc)

    bfl_15m = snap.bfl_15m
    bfs_15m = snap.bfs_15m
    box_act_15m = getattr(snap, "box_act_15m", np.array([], dtype=bool))
    box_id_15m = getattr(snap, "box_id_15m", np.array([], dtype=np.int64))
    atr_1d_15m = snap.atr_1d_15m
    macro_reg_15m = snap.macro_regime_15m
    cur_macro_reg = snap.macro_regime

    for r in rows:
        if r.get("status") != "OPEN":
            continue
        row_sym = (r.get("symbol") or SYMBOL).strip().upper()
        if row_sym != target_symbol.upper():
            continue
        try:
            d = 1 if r["direction"] == "LONG" else -1
            entry_ms = int(float(r["entry_ts_ms"]))
            entry_px = float(r["entry_price"])
            cur_sl = float(r["current_sl"])
            tp_val = float(r["take_profit"]) if r.get("take_profit") else None
            best_px = float(r["extreme_price"] or entry_px)
            qty = float(r["qty"])
            risk_usd = float(r["risk_usd"])
            entry_bid = int(r["entry_box_id"] or "-1")
            be_done = r.get("be_done") == "1"
            tp_done = r.get("tp_done") == "1"
            partial_ts_ms = int(float(r.get("partial_ts_ms") or "0"))
            partial_pnl = float(r.get("partial_pnl_usd") or "0.0")
            partial_fee = float(r.get("partial_fee_usd") or "0.0")
            last_rec_ms = int(float(r.get("last_reconciled_ts_ms") or "0"))
            is_bf = r.get("gear") in ("BIG_FISH", "EXP_RUNNER")
            is_btc_chop = (row_sym == SYMBOL and r.get("gear") == "CHOP_BOX")
            stop_dist = abs(entry_px - float(r["initial_sl"]))
        except Exception as exc:
            logger.warning("Skipping unparseable OPEN ledger row %s (%s): %s", r.get("signal_id"), row_sym, exc)
            continue

        # Forward-only cursor: never re-evaluate settled bars already reconciled!
        cursor_ms = last_rec_ms if last_rec_ms > 0 else (partial_ts_ms if (tp_done and partial_ts_ms > 0) else entry_ms)
        start_bar = int(np.searchsorted(open_ts_ns, (cursor_ms + 1) * 1_000_000, side="left"))
        exit_info: Optional[Tuple[datetime, float, str, bool]] = None
        partial_tp_triggered = False

        for t in range(start_bar, len(df_15m)):
            bar_open_ms = int(df_15m.index[t].timestamp() * 1000)
            bar_op = float(opens[t])
            bar_hi = float(highs[t])
            bar_lo = float(lows[t])
            bar_cl = float(closes[t])
            bar_ts = df_15m.index[t].to_pydatetime() + timedelta(minutes=15)

            # Active-bar partial TP settlement handoff: skip SL/TP re-check on that bar,
            # DO update best_px & runner trailing stop from settled bar OHLC, advance cursor.
            if tp_done and partial_ts_ms > 0 and bar_open_ms == partial_ts_ms:
                best_px = max(best_px, bar_hi) if d == 1 else min(best_px, bar_lo)
                if is_btc_chop:
                    a1d_t = float(atr_1d_15m[t]) if t < len(atr_1d_15m) else np.nan
                    if math.isfinite(a1d_t) and a1d_t > 0.0:
                        lvl = min(best_px - CHOP_RUNNER_TRAIL_ATR_MULT * a1d_t, bar_cl) if d == 1 else max(best_px + CHOP_RUNNER_TRAIL_ATR_MULT * a1d_t, bar_cl)
                        cur_sl = max(cur_sl, entry_px, lvl) if d == 1 else min(cur_sl, entry_px, lvl)
                last_rec_ms = bar_open_ms
                continue

            # 1) SL / BE / TRAIL hit (gap-aware fill using bar open)
            if (d == 1 and bar_lo <= cur_sl) or (d == -1 and bar_hi >= cur_sl):
                if be_done and ((d == 1 and cur_sl > entry_px + 1e-6) or (d == -1 and cur_sl < entry_px - 1e-6)):
                    rsn = "TRAIL"
                elif be_done:
                    rsn = "BE"
                else:
                    rsn = "SL"
                fill_px = min(cur_sl, bar_op) if d == 1 else max(cur_sl, bar_op)
                exit_info = (bar_ts, fill_px, rsn, False)
                last_rec_ms = bar_open_ms
                break

            # 2) Opposite Big Fish Radar flip (for BF / EXP runners)
            if is_bf:
                bfl_t = bool(bfl_15m[t]) if t < len(bfl_15m) else False
                bfs_t = bool(bfs_15m[t]) if t < len(bfs_15m) else False
                if (d == 1 and bfs_t and not bfl_t) or (d == -1 and bfl_t and not bfs_t):
                    exit_info = (bar_ts, bar_cl, "RADAR_FLIP", False)
                    last_rec_ms = bar_open_ms
                    break

            # 3) Fixed TP hit (limit order: Chop Box TP or ETH V1 3R TP)
            if (not is_bf) and (not tp_done) and tp_val is not None:
                if (d == 1 and bar_hi >= tp_val) or (d == -1 and bar_lo <= tp_val):
                    reg_t = str(macro_reg_15m[t]) if t < len(macro_reg_15m) else cur_macro_reg
                    if is_btc_chop and should_split_chop_tp(d, reg_t):
                        qty, _, partial_pnl, partial_fee = _apply_partial_tp(d, qty, entry_px, tp_val, partial_pnl, partial_fee)
                        tp_done = True
                        be_done = True
                        partial_ts_ms = bar_open_ms
                        cur_sl = max(cur_sl, entry_px) if d == 1 else min(cur_sl, entry_px)
                        best_px = max(best_px, bar_hi) if d == 1 else min(best_px, bar_lo)
                        partial_tp_triggered = True
                        last_rec_ms = bar_open_ms
                        continue  # Do not trail on the exact bar split-TP fired
                    else:
                        exit_info = (bar_ts, tp_val, "TP", True)
                        last_rec_ms = bar_open_ms
                        break

            # 4) Update best extreme, +2R BE (immediately if box_id == -1 else after box break), & 3.5x 1D ATR trail
            if is_bf:
                best_px = max(best_px, bar_hi) if d == 1 else min(best_px, bar_lo)
                act_t = bool(box_act_15m[t]) if t < len(box_act_15m) else False
                bid_t = int(box_id_15m[t]) if t < len(box_id_15m) else -1
                still_in_box = (entry_bid >= 0) and act_t and (bid_t == entry_bid)
                if not still_in_box:
                    if not be_done:
                        trig = entry_px + d * BF_BE_R * stop_dist
                        if (d == 1 and bar_hi >= trig) or (d == -1 and bar_lo <= trig):
                            cur_sl = max(cur_sl, entry_px) if d == 1 else min(cur_sl, entry_px)
                            be_done = True
                    a1d_t = float(atr_1d_15m[t]) if t < len(atr_1d_15m) else np.nan
                    if be_done and math.isfinite(a1d_t) and a1d_t > 0.0:
                        lvl = min(best_px - BF_TRAIL_ATR_MULT * a1d_t, bar_cl) if d == 1 else max(best_px + BF_TRAIL_ATR_MULT * a1d_t, bar_cl)
                        cur_sl = max(cur_sl, entry_px, lvl) if d == 1 else min(cur_sl, entry_px, lvl)
            elif is_btc_chop and tp_done:
                best_px = max(best_px, bar_hi) if d == 1 else min(best_px, bar_lo)
                a1d_t = float(atr_1d_15m[t]) if t < len(atr_1d_15m) else np.nan
                if math.isfinite(a1d_t) and a1d_t > 0.0:
                    lvl = min(best_px - CHOP_RUNNER_TRAIL_ATR_MULT * a1d_t, bar_cl) if d == 1 else max(best_px + CHOP_RUNNER_TRAIL_ATR_MULT * a1d_t, bar_cl)
                    cur_sl = max(cur_sl, entry_px, lvl) if d == 1 else min(cur_sl, entry_px, lvl)

            last_rec_ms = bar_open_ms

        # Intraday live active 15m bar check (do NOT advance last_rec_ms on active bar)
        if exit_info is None and active_15m is not None:
            a_hi, a_lo = float(active_15m["high"]), float(active_15m["low"])
            active_open_ms = int(active_15m.get("open_time_ms") or 0)
            skip_intraday_sl = bool(tp_done and partial_ts_ms > 0 and active_open_ms <= partial_ts_ms)
            if (not skip_intraday_sl) and ((d == 1 and a_lo <= cur_sl) or (d == -1 and a_hi >= cur_sl)):
                rsn = "INTRADAY_TRAIL" if (be_done and ((d == 1 and cur_sl > entry_px + 1e-6) or (d == -1 and cur_sl < entry_px - 1e-6))) else ("INTRADAY_BE" if be_done else "INTRADAY_SL")
                exit_info = (now_utc, cur_sl, rsn, False)
            elif (not is_bf) and (not tp_done) and tp_val is not None and ((d == 1 and a_hi >= tp_val) or (d == -1 and a_lo <= tp_val)):
                if is_btc_chop and should_split_chop_tp(d, cur_macro_reg):
                    qty, _, partial_pnl, partial_fee = _apply_partial_tp(d, qty, entry_px, tp_val, partial_pnl, partial_fee)
                    tp_done = True
                    be_done = True
                    partial_ts_ms = active_open_ms if active_open_ms > 0 else int(now_utc.timestamp() * 1000)
                    cur_sl = max(cur_sl, entry_px) if d == 1 else min(cur_sl, entry_px)
                    best_px = max(best_px, a_hi) if d == 1 else min(best_px, a_lo)
                    partial_tp_triggered = True
                else:
                    exit_info = (now_utc, tp_val, "INTRADAY_TP", True)
            elif is_bf or (is_btc_chop and tp_done):
                best_px = max(best_px, a_hi) if d == 1 else min(best_px, a_lo)

        r["qty"] = f"{qty:.6f}"
        r["notional_usd"] = f"{qty * entry_px:.2f}"
        r["current_sl"] = _price_fmt(cur_sl, row_sym)
        r["extreme_price"] = _price_fmt(best_px, row_sym)
        r["be_done"] = "1" if be_done else "0"
        r["tp_done"] = "1" if tp_done else "0"
        r["partial_ts_ms"] = str(partial_ts_ms) if partial_ts_ms > 0 else ""
        r["partial_pnl_usd"] = f"{partial_pnl:.2f}" if tp_done else ""
        r["partial_fee_usd"] = f"{partial_fee:.2f}" if tp_done else ""
        r["last_reconciled_ts_ms"] = str(last_rec_ms) if last_rec_ms > 0 else ""
        r["last_updated_tw"] = now_tw

        if partial_tp_triggered and exit_info is None and partial_tp_out is not None:
            partial_tp_out.append(dict(r))

        if exit_info is not None:
            ex_ts, raw_ex, rsn, is_maker = exit_info
            closed_copy = _finalize_closed_row(
                r=r, rows=rows, d=d, entry_px=entry_px, qty=qty, risk_usd=risk_usd,
                tp_done=tp_done, partial_pnl=partial_pnl, partial_fee=partial_fee,
                raw_ex=raw_ex, ex_ts=ex_ts, rsn=rsn, is_maker=is_maker, now_tw=now_tw,
            )
            newly_closed.append(closed_copy)

    return rows, newly_closed


def close_open_position_for_replacement(
    rows: List[Dict[str, str]],
    target_symbol: str,
    raw_exit_price: float,
    reason: str,
    now_utc: datetime,
) -> Tuple[List[Dict[str, str]], Optional[Dict[str, str]]]:
    """Immediately close an open position (e.g. BTC chop yielding to Big Fish or reverse signal)."""
    sym_u = target_symbol.strip().upper()
    now_tw = fmt_tw(now_utc)
    for r in rows:
        if r.get("status") != "OPEN":
            continue
        row_sym = (r.get("symbol") or SYMBOL).strip().upper()
        if row_sym != sym_u:
            continue
        d = 1 if r["direction"] == "LONG" else -1
        entry_px = float(r["entry_price"])
        qty = float(r["qty"])
        risk_usd = float(r["risk_usd"])
        tp_done = r.get("tp_done") == "1"
        partial_pnl = float(r.get("partial_pnl_usd") or "0.0") if tp_done else 0.0
        partial_fee = float(r.get("partial_fee_usd") or "0.0") if tp_done else 0.0
        closed_copy = _finalize_closed_row(
            r=r, rows=rows, d=d, entry_px=entry_px, qty=qty, risk_usd=risk_usd,
            tp_done=tp_done, partial_pnl=partial_pnl, partial_fee=partial_fee,
            raw_ex=raw_exit_price, ex_ts=now_utc, rsn=reason, is_maker=False, now_tw=now_tw,
        )
        return rows, closed_copy
    return rows, None


def format_entry_news_tag(
    symbol: str,
    direction: str,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
) -> str:
    """Zero-lookahead entry-time breaking-news shadow tag stored in ledger notes."""
    if coin_catalysts is None:
        return "[NEWS_UNAVAILABLE]"
    sym_short = "ETH" if (symbol or "").strip().upper().startswith("ETH") else "BTC"
    rel_high = [
        it for it in (coin_catalysts.breaking_24h or [])
        if it.severity == "HIGH" and it.symbol in (sym_short, "MARKET")
    ]
    if not rel_high:
        return "[NEWS_CLEAR]"
    rel_high.sort(key=lambda it: (0 if it.symbol == sym_short else 1, -it.published_utc.timestamp()))

    def _clean(s: str) -> str:
        return str(s or "").replace("|", "/").replace("[", "(").replace("]", ")").strip()

    dir_u = (direction or "").strip().upper()
    for it in rel_high:
        if (dir_u == "SHORT" and it.impact == "BULLISH") or (dir_u == "LONG" and it.impact == "BEARISH"):
            t_txt = _clean(it.title_zh or it.title)[:36]
            return f"[NEWS_CONFLICT: {it.symbol}|{_clean(it.category_zh)}|{t_txt}]"
    for it in rel_high:
        if (dir_u == "LONG" and it.impact == "BULLISH") or (dir_u == "SHORT" and it.impact == "BEARISH"):
            t_txt = _clean(it.title_zh or it.title)[:36]
            return f"[NEWS_ALIGN: {it.symbol}|{_clean(it.category_zh)}|{t_txt}]"
    return "[NEWS_CLEAR]"


def append_new_btc_entry(
    rows: List[Dict[str, str]],
    pending: Optional[PendingEntry],
    now_utc: datetime,
    news_tag: str = "",
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    if pending is None or pending.qty <= 0.0:
        return rows, []
    p_sym = (pending.symbol or SYMBOL).strip().upper()
    if any(r.get("status") == "OPEN" and (r.get("symbol") or SYMBOL).strip().upper() == p_sym for r in rows):
        return rows, []
    if any(r.get("signal_id") == pending.signal_id for r in rows):
        return rows, []

    notes_val = f"{pending.sl_note} | {news_tag}" if news_tag else f"{pending.sl_note}"
    row = {
        "signal_id": pending.signal_id,
        "recorded_at_tw": fmt_tw(now_utc),
        "entry_time_tw": fmt_tw(pending.entry_time_utc),
        "entry_ts_ms": str(pending.entry_ts_ms),
        "symbol": p_sym,
        "gear": pending.gear,
        "strategy": pending.strategy,
        "direction": pending.direction,
        "status": "OPEN",
        "entry_box_id": str(pending.entry_box_id),
        "entry_price": _price_fmt(pending.entry_price, p_sym),
        "initial_sl": _price_fmt(pending.initial_sl, p_sym),
        "current_sl": _price_fmt(pending.initial_sl, p_sym),
        "take_profit": _price_fmt(pending.take_profit, p_sym) if pending.take_profit is not None else "",
        "extreme_price": _price_fmt(pending.entry_price, p_sym),
        "be_done": "0",
        "qty": f"{pending.qty:.6f}",
        "notional_usd": f"{pending.notional_usd:.2f}",
        "leverage": f"{pending.leverage:.2f}",
        "risk_pct": f"{pending.risk_pct:.4f}",
        "risk_usd": f"{pending.risk_usd:.2f}",
        "exit_time_tw": "",
        "exit_price": "",
        "fee_usd": "",
        "realized_pnl_usd": "",
        "realized_r": "",
        "cum_pnl_usd": "",
        "last_updated_tw": fmt_tw(now_utc),
        "tp_done": "0",
        "partial_ts_ms": "",
        "partial_pnl_usd": "",
        "partial_fee_usd": "",
        "last_reconciled_ts_ms": str(pending.entry_ts_ms),
        "notes": notes_val,
    }
    rows.append(row)
    return rows, [dict(row)]


def compute_symbol_ledger_stats(rows: List[Dict[str, str]], symbol: str, base_capital: float, live_price: float) -> Dict[str, Any]:
    sym_u = symbol.strip().upper()
    sym_rows = [r for r in rows if (r.get("symbol") or SYMBOL).strip().upper() == sym_u]
    closed = [r for r in sym_rows if r.get("status") == "CLOSED"]
    open_rows = [r for r in sym_rows if r.get("status") == "OPEN"]
    realized = _cum_realized(sym_rows)
    wins = sum(1 for r in closed if float(r.get("realized_pnl_usd") or 0.0) > 0.0)
    wr = (wins / len(closed) * 100.0) if closed else 0.0

    open_upnl = 0.0
    partial_banked = 0.0
    open_pos: Optional[Dict[str, Any]] = None
    if open_rows:
        orow = open_rows[-1]
        d = 1 if orow["direction"] == "LONG" else -1
        ep = float(orow["entry_price"])
        q = float(orow["qty"])
        r_usd = float(orow["risk_usd"])
        tp_done_s = orow.get("tp_done", "0")
        partial_banked = float(orow.get("partial_pnl_usd") or 0.0) if tp_done_s == "1" else 0.0
        rem_upnl = d * (live_price - ep) * q
        open_upnl = partial_banked + rem_upnl
        open_pos = {
            **orow,
            "tp_done": tp_done_s,
            "partial_pnl_usd_num": partial_banked,
            "rem_upnl_usd": rem_upnl,
            "upnl_usd": open_upnl,
            "upnl_r": (open_upnl / r_usd) if r_usd > 0 else 0.0,
        }

    closed_eq = max(0.0, base_capital + realized + partial_banked)
    mtm_eq = max(0.0, base_capital + realized + open_upnl)
    return {
        "symbol": sym_u,
        "base_capital": base_capital,
        "closed_equity": closed_eq,
        "mtm_equity": mtm_eq,
        "sizing_equity": min(closed_eq, mtm_eq),
        "realized_pnl": realized,
        "open_upnl": open_upnl,
        "closed_count": len(closed),
        "win_count": wins,
        "win_rate": wr,
        "open_pos": open_pos,
    }


def compute_portfolio_stats(btc_stats: Dict[str, Any], eth_stats: Dict[str, Any]) -> Dict[str, Any]:
    base_cap = float(btc_stats["base_capital"]) + float(eth_stats["base_capital"])
    realized = float(btc_stats["realized_pnl"]) + float(eth_stats["realized_pnl"])
    open_upnl = float(btc_stats["open_upnl"]) + float(eth_stats["open_upnl"])
    closed_cnt = int(btc_stats["closed_count"]) + int(eth_stats["closed_count"])
    win_cnt = int(btc_stats["win_count"]) + int(eth_stats["win_count"])
    wr = (win_cnt / closed_cnt * 100.0) if closed_cnt > 0 else 0.0
    return {
        "base_capital": base_cap,
        "closed_equity": float(btc_stats["closed_equity"]) + float(eth_stats["closed_equity"]),
        "mtm_equity": float(btc_stats["mtm_equity"]) + float(eth_stats["mtm_equity"]),
        "realized_pnl": realized,
        "open_upnl": open_upnl,
        "closed_count": closed_cnt,
        "win_count": win_cnt,
        "win_rate": wr,
        "open_count": int(btc_stats["open_pos"] is not None) + int(eth_stats["open_pos"] is not None),
    }
