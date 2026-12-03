#!/usr/bin/env python3
"""
2-Year Out-of-Sample Quantitative Strategy Tournament
-----------------------------------------------------
Independent research harness (does NOT modify macro_quant.py).

Features:
1. Data & Anti-Overfitting Split:
   - Fetches 2 years (~4,380 confirmed 4H bars, confirm == "1") from OKX Public V5 API
     for BTC-USDT-SWAP, ETH-USDT-SWAP, SOL-USDT-SWAP, and GOLD (auto-resolves XAU-USDT-SWAP;
     captures full available listing history if < 2 years and prints exact start date).
   - Fetches ~3 years (>= 2.5 years + warmup) of daily Wall Street cross-asset macro data
     (NQ=F, DX-Y.NYB, ^TNX, CL=F) via yfinance, strictly shift(1) aligned (zero look-ahead).
   - Splits each asset's active sample into First 70% In-Sample (IS) and Last 30% Out-of-Sample (OOS).
   - Winner per coin is selected STRICTLY by IS performance (never peeks at OOS!).

2. Institutional Exit Structures (eliminating 1.0R partial-close skew inversion):
   - Exit 1 (Trail_2.5ATR): Chandelier 2.5x ATR trailing stop, uncapped upside.
   - Exit 2 (Fixed_2.2R_BE1.2R): Full-size single TP at 2.2R, SL at 1.0R, move SL to BE at +1.2R.
   - Exit C-Native (BB_Mid_Target): For Strategy C (Mean Reversion), target dynamic BB(20) middle band.

3. Three Classic Wall Street 4H Strategies (each tested Macro OFF vs Macro ON):
   - Strategy A (Donchian Breakout): Close breaks 20-bar Donchian High/Low aligned with EMA100.
   - Strategy B (Right-Side Pullback): Wait for prior 4H pullback touch of EMA21, enter only when
     next 4H candle closes back above EMA21 (Long) / below EMA21 (Short) with directional confirmation.
   - Strategy C (Regime Mean Reversion): Active ONLY when ADX(14) < 20; outer BB(20, 2.2) touch
     + RSI extreme -> counter-trend entry targeting BB middle band (plus Exit 2 comparison).

4. Live Admission Red Line (strictly checked on OOS):
   - OOS Trades >= 15
   - OOS Profit Factor >= 1.30
   - OOS Total Return > 0%
   - OOS Max Drawdown > -20%
"""

from __future__ import annotations

import csv
import logging
import math
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

# ==============================================================================
# Configuration & Constants
# ==============================================================================

UTC_TZ = timezone.utc
TW_TZ = timezone(timedelta(hours=8))

BASE_DIR = Path(__file__).resolve().parent
RESULTS_CSV = BASE_DIR / "tournament_results.csv"

TARGET_4H_BARS = 4380          # ~2 years (365 * 2 * 6 = 4,380 4H bars)
WARMUP_BARS = 110              # Warmup for EMA100 / ADX14 / BB20 / Donchian20
IS_RATIO = 0.70                # First 70% IS, Last 30% OOS

# Risk & Execution Friction (strict conservative rules)
INITIAL_EQUITY = 300.0
RISK_PER_TRADE = 0.04          # 4% equity risk per trade
MAX_LEVERAGE = 10.0            # Realistic futures margin cap
MAKER_FEE = 0.0002             # 0.02% limit TP exit
TAKER_FEE = 0.0005             # 0.05% market entry & stop exits
SLIPPAGE_PCT = 0.0002          # 0.02% adverse slippage on market entries & stops
TP_PENETRATION_PCT = 0.0005    # 0.05% penetration required for limit TP fill

# Live Admission Red Line (OOS)
OOS_MIN_TRADES = 15
OOS_MIN_PF = 1.30
OOS_MIN_RETURN_PCT = 0.0
OOS_MAX_DRAWDOWN_LIMIT = -20.0  # Must be strictly greater than -20.0% (e.g., -14.2%)

OKX_BASE_URLS = ["https://www.okx.com", "https://aws.okx.com"]
MACRO_TICKERS = ("NQ=F", "DX-Y.NYB", "^TNX", "CL=F")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("tournament")


# ==============================================================================
# Data Models
# ==============================================================================

@dataclass(frozen=True)
class AssetSpec:
    symbol: str
    requested_inst_id: str
    candidates: Tuple[str, ...]
    atr_sl_mult: float
    is_gold: bool


ASSETS: List[AssetSpec] = [
    AssetSpec("BTC", "BTC-USDT-SWAP", ("BTC-USDT-SWAP",), 1.8, False),
    AssetSpec("ETH", "ETH-USDT-SWAP", ("ETH-USDT-SWAP",), 2.2, False),
    AssetSpec("SOL", "SOL-USDT-SWAP", ("SOL-USDT-SWAP",), 2.2, False),
    AssetSpec("GOLD", "XAUT-USDT-SWAP", ("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"), 1.6, True),
]


@dataclass
class SplitMetrics:
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    payoff_ratio: float        # AvgWin_R / abs(AvgLoss_R) (compounding-invariant!)
    avg_win_r: float
    avg_loss_r: float
    profit_factor: float
    total_return_pct: float
    max_drawdown_pct: float
    final_equity: float
    blocked_signals: int


@dataclass
class ComboResult:
    symbol: str
    inst_id: str
    strategy: str
    exit_mode: str
    macro_filter: bool
    is_metrics: SplitMetrics
    oos_metrics: SplitMetrics
    oos_pass: bool
    oos_fail_reasons: List[str]


# ==============================================================================
# 1. Data Fetching (OKX 2-Year 4H + yfinance 3-Year Macro with shift(1))
# ==============================================================================

def create_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "MacroQuantTournament/1.0", "Accept": "application/json"})
    return s


def okx_get(session: requests.Session, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    last_err: Optional[Exception] = None
    for base in OKX_BASE_URLS:
        for attempt in range(1, 5):
            try:
                r = session.get(f"{base}{path}", params=params, timeout=15)
                if r.status_code == 429:
                    time.sleep(0.8 * attempt)
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as exc:
                last_err = exc
                time.sleep(0.6 * attempt)
    raise RuntimeError(f"OKX request failed for {path} ({params}): {last_err}")


def resolve_okx_inst(session: requests.Session, asset: AssetSpec) -> str:
    for inst in asset.candidates:
        payload = okx_get(session, "/api/v5/market/candles", {"instId": inst, "bar": "4H", "limit": "5"})
        if payload.get("code") == "0" and payload.get("data"):
            if inst != asset.requested_inst_id:
                logger.info("  %s: '%s' unavailable -> resolved '%s'", asset.symbol, asset.requested_inst_id, inst)
            return inst
    raise RuntimeError(f"No valid OKX instrument found for {asset.symbol}")


def fetch_okx_2yr_4h(session: requests.Session, inst_id: str, target_bars: int = TARGET_4H_BARS) -> pd.DataFrame:
    """Paginate OKX public candles + history-candles up to target_bars (or full listing history)."""
    rows: Dict[int, List[str]] = {}
    after: Optional[str] = None

    for page in range(30):
        endpoint = "/api/v5/market/candles" if page == 0 else "/api/v5/market/history-candles"
        params: Dict[str, Any] = {"instId": inst_id, "bar": "4H", "limit": "300"}
        if after is not None:
            params["after"] = after

        payload = okx_get(session, endpoint, params)
        if payload.get("code") != "0":
            raise RuntimeError(f"OKX API error on {inst_id}: {payload}")

        data = payload.get("data", [])
        if not data:
            break

        oldest_ts: Optional[int] = None
        for b in data:
            ts = int(b[0])
            if oldest_ts is None or ts < oldest_ts:
                oldest_ts = ts
            if len(b) >= 9 and str(b[8]) == "1":
                rows[ts] = b

        if len(rows) >= target_bars:
            break
        if oldest_ts is None or str(oldest_ts) == after:
            break
        after = str(oldest_ts)
        time.sleep(0.09)

    sorted_ts = sorted(rows.keys())
    if len(sorted_ts) > target_bars:
        sorted_ts = sorted_ts[-target_bars:]

    recs = []
    for ts in sorted_ts:
        b = rows[ts]
        open_utc = datetime.fromtimestamp(ts / 1000.0, tz=UTC_TZ)
        close_utc = open_utc + timedelta(hours=4)
        recs.append({
            "ts_ms": ts,
            "open_time_utc": open_utc,
            "close_time_utc": close_utc,
            "open": float(b[1]),
            "high": float(b[2]),
            "low": float(b[3]),
            "close": float(b[4]),
            "volume": float(b[5]),
            "confirm": str(b[8]),
        })

    df = pd.DataFrame(recs)
    assert (df["confirm"] == "1").all(), f"Zero-repaint violation on {inst_id}"
    return df


def _extract_close(raw: pd.DataFrame, ticker: str) -> pd.Series:
    if isinstance(raw.columns, pd.MultiIndex):
        s = raw[("Close", ticker)] if ("Close", ticker) in raw.columns else raw["Close"].iloc[:, 0]
    else:
        s = raw["Close"]
    s = pd.to_numeric(s, errors="coerce").dropna()
    idx = pd.to_datetime(s.index)
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def fetch_macro_daily_3yr(now_utc: datetime) -> pd.DataFrame:
    """
    Fetch ~3 years (>= 2.5 years + warmup) daily macro data from yfinance and
    compute strict shift(1) lagged daily regime/score (ZERO look-ahead).
    """
    logger.info("Fetching 3-year Wall Street daily macro series (NQ=F, DX-Y.NYB, ^TNX, CL=F)...")
    smap: Dict[str, pd.Series] = {}
    for t in MACRO_TICKERS:
        for attempt in range(1, 4):
            try:
                raw = yf.download(t, period="3y", interval="1d", progress=False, auto_adjust=False, threads=False)
                s = _extract_close(raw, t)
                if len(s) < 550:
                    raise RuntimeError(f"Insufficient macro bars for {t}: {len(s)}")
                smap[t] = s
                logger.info("  %-10s -> %d daily bars (%s -> %s)", t, len(s), s.index[0].strftime("%Y-%m-%d"), s.index[-1].strftime("%Y-%m-%d"))
                break
            except Exception as exc:
                logger.warning("  Retry %d for %s: %s", attempt, t, exc)
                time.sleep(1.0 * attempt)
        else:
            raise RuntimeError(f"Failed fetching {t}")

    df = pd.DataFrame(smap).sort_index().ffill().dropna()

    for t in MACRO_TICKERS:
        df[f"{t}_ma20"] = df[t].rolling(20, min_periods=20).mean()
        df[f"{t}_ma50"] = df[t].rolling(50, min_periods=50).mean()
        df[f"{t}_roc5"] = df[t].pct_change(5)
        df[f"{t}_roc10"] = df[t].pct_change(10)
        df[f"{t}_roc20"] = df[t].pct_change(20)
        df[f"{t}_diff5"] = df[t].diff(5)

    nq_score = (
        np.where(df["NQ=F"] > df["NQ=F_ma20"], 1.0, -1.0)
        + np.where(df["NQ=F"] > df["NQ=F_ma50"], 1.0, -1.0)
        + np.where(df["NQ=F_roc5"] > 0.0, 1.0, -1.0)
    )
    dxy_score = (
        np.where(df["DX-Y.NYB"] < df["DX-Y.NYB_ma20"], 1.0, -1.0)
        + np.where(df["DX-Y.NYB_roc5"] < 0.0, 1.0, -1.0)
    )
    tnx_score = (
        np.where(df["^TNX"] < df["^TNX_ma20"], 1.0, -1.0)
        + np.where(df["^TNX_diff5"] < 0.0, 1.0, -1.0)
    )
    wti_score = np.where(
        (df["CL=F"] > df["CL=F_ma20"]) & (df["CL=F_roc10"] > 0.05),
        -1.0,
        np.where(
            df["CL=F"] > df["CL=F_ma20"],
            -0.5,
            np.where(df["CL=F_roc20"] < -0.15, -0.5, 1.0),
        ),
    )

    df["macro_score"] = nq_score + dxy_score + tnx_score + wti_score
    df = df.dropna(subset=["NQ=F_ma50", "DX-Y.NYB_ma20", "^TNX_ma20", "CL=F_ma20"]).copy()
    df["macro_regime"] = np.where(
        df["macro_score"] >= 2.0,
        "RISK_ON",
        np.where(df["macro_score"] <= -2.0, "RISK_OFF", "NEUTRAL"),
    )

    # Reindex to continuous calendar days and strictly shift(1)
    today_utc = pd.Timestamp(now_utc.date())
    full_cal = pd.date_range(start=df.index.min(), end=max(today_utc, df.index.max()), freq="D")
    cal = df[["macro_score", "macro_regime"]].reindex(full_cal).ffill()
    cal["score_lag1"] = cal["macro_score"].shift(1)
    cal["regime_lag1"] = cal["macro_regime"].shift(1)

    # Verify strict shift(1) invariant
    assert (cal["score_lag1"].iloc[1:].values == cal["macro_score"].iloc[:-1].values).all()
    return cal


def attach_indicators_and_macro(df_4h: pd.DataFrame, macro_cal: pd.DataFrame) -> pd.DataFrame:
    """Compute all strategy indicators strictly on closed 4H bars & align shift(1) macro."""
    df = df_4h.copy()
    close = df["close"]
    high = df["high"]
    low = df["low"]

    # EMAs
    df["ema21"] = close.ewm(span=21, adjust=False).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["ema100"] = close.ewm(span=100, adjust=False).mean()
    df["ema50_prev3"] = df["ema50"].shift(3)

    # Wilder ATR(14)
    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    # Wilder RSI(14)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    df["rsi14"] = (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)

    # Wilder ADX(14)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    atr_smooth = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean().replace(0.0, np.nan)
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean() / atr_smooth
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean() / atr_smooth
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    df["adx14"] = dx.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean().fillna(25.0)

    # Donchian(20) — strictly shifted by 1 so bar i compares against PRIOR 20 bars!
    df["dc_high20"] = high.rolling(20, min_periods=20).max().shift(1)
    df["dc_low20"] = low.rolling(20, min_periods=20).min().shift(1)

    # Bollinger Bands (20, 2.2)
    df["bb_mid"] = close.rolling(20, min_periods=20).mean()
    bb_std = close.rolling(20, min_periods=20).std(ddof=0)
    df["bb_upper"] = df["bb_mid"] + 2.2 * bb_std
    df["bb_lower"] = df["bb_mid"] - 2.2 * bb_std

    # Prior bar references for Strategy B (Right-Side Pullback)
    df["prev_low"] = low.shift(1)
    df["prev_high"] = high.shift(1)
    df["prev_close"] = close.shift(1)
    df["prev_ema21"] = df["ema21"].shift(1)
    df["prev_ema50"] = df["ema50"].shift(1)

    # Align shift(1) macro regime (Pandas 2.x & 3.x safe datetime64[ns])
    df["bar_utc_date"] = (
        df["close_time_utc"].dt.tz_convert("UTC").dt.tz_localize(None).dt.normalize().astype("datetime64[ns]")
    )
    ml = macro_cal[["score_lag1", "regime_lag1"]].reset_index()
    ml.columns = ["bar_utc_date", "macro_score_lag1", "macro_regime_lag1"]
    ml["bar_utc_date"] = pd.to_datetime(ml["bar_utc_date"]).astype("datetime64[ns]")

    df = pd.merge_asof(
        df.sort_values("bar_utc_date"),
        ml.sort_values("bar_utc_date"),
        on="bar_utc_date",
        direction="backward",
    )
    df = df.sort_values("ts_ms").reset_index(drop=True)
    df["macro_score_lag1"] = df["macro_score_lag1"].fillna(0.0)
    df["macro_regime_lag1"] = df["macro_regime_lag1"].fillna("NEUTRAL")
    return df


# ==============================================================================
# 2. Signal Generators (Strategies A, B, C) + Macro Filter
# ==============================================================================

def precompute_signals(df: pd.DataFrame, strategy: str) -> np.ndarray:
    """
    Vectorized signal array on bar i close (to be executed at bar i+1 Open).
    Values: +1 (LONG), -1 (SHORT), 0 (WAIT).
    """
    n = len(df)
    sig = np.zeros(n, dtype=np.int8)

    close = df["close"].to_numpy()
    open_ = df["open"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    ema21 = df["ema21"].to_numpy()
    ema50 = df["ema50"].to_numpy()
    ema100 = df["ema100"].to_numpy()
    rsi = df["rsi14"].to_numpy()
    adx = df["adx14"].to_numpy()

    if strategy == "A_Donchian":
        dc_h = df["dc_high20"].to_numpy()
        dc_l = df["dc_low20"].to_numpy()
        long_cond = (close > dc_h) & (close > ema100)
        short_cond = (close < dc_l) & (close < ema100)
        sig[long_cond] = 1
        sig[short_cond] = -1

    elif strategy == "B_RightPullback":
        p_low = df["prev_low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        p_close = df["prev_close"].to_numpy()
        p_ema21 = df["prev_ema21"].to_numpy()
        p_ema50 = df["prev_ema50"].to_numpy()
        ema50_p3 = df["ema50_prev3"].to_numpy()

        # Right-side confirmation:
        # Prior bar pulled back to touch EMA21 (without collapsing below EMA50),
        # Current bar closes back above EMA21 with bullish body & higher close.
        long_cond = (
            (ema21 > ema50)
            & (ema50 >= ema50_p3)
            & (p_low <= p_ema21 * 1.002)
            & (p_low > p_ema50 * 0.995)
            & (close > ema21)
            & (close > open_)
            & (close > p_close)
        )
        short_cond = (
            (ema21 < ema50)
            & (ema50 <= ema50_p3)
            & (p_high >= p_ema21 * 0.998)
            & (p_high < p_ema50 * 1.005)
            & (close < ema21)
            & (close < open_)
            & (close < p_close)
        )
        sig[long_cond] = 1
        sig[short_cond] = -1

    elif strategy == "C_MeanRev":
        bb_u = df["bb_upper"].to_numpy()
        bb_l = df["bb_lower"].to_numpy()
        # Only active in low-trend choppy regime ADX(14) < 20
        long_cond = (adx < 20.0) & (low <= bb_l) & (rsi <= 35.0)
        short_cond = (adx < 20.0) & (high >= bb_u) & (rsi >= 65.0)
        sig[long_cond] = 1
        sig[short_cond] = -1

    else:
        raise ValueError(f"Unknown strategy: {strategy}")

    return sig


def macro_allows(direction: int, macro_regime: str, is_gold: bool) -> bool:
    """
    Wall Street Macro Regime Filter (using strict shift(1) regime):
    - BTC/ETH/SOL: RISK_OFF blocks LONG; RISK_ON blocks SHORT; NEUTRAL allows both.
    - GOLD: Independent; NEVER blocks safe-haven LONG; blocks SHORT during RISK_OFF panic.
    """
    if is_gold:
        if direction == 1:
            return True
        return macro_regime != "RISK_OFF"
    if direction == 1 and macro_regime == "RISK_OFF":
        return False
    if direction == -1 and macro_regime == "RISK_ON":
        return False
    return True


# ==============================================================================
# 3. Standalone Backtest Engine (Strict Same-Bar SL-First & Realistic Friction)
# ==============================================================================

def simulate_segment(
    df: pd.DataFrame,
    signals: np.ndarray,
    asset: AssetSpec,
    exit_mode: str,
    use_macro_filter: bool,
    start_idx: int,
    end_idx: int,
) -> SplitMetrics:
    """
    Simulate strictly over bar indices [start_idx, end_idx).
    Starts completely flat with fresh INITIAL_EQUITY ($300) so OOS has ZERO state bleed from IS.
    Signals evaluated at bar i close -> executed at bar i+1 Open with Taker fee + slippage.
    Same-bar rule: ALWAYS check Stop-Loss FIRST before Take-Profit / Trailing update.
    """
    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    closes = df["close"].to_numpy()
    atrs = df["atr14"].to_numpy()
    bb_mids = df["bb_mid"].to_numpy()
    regimes = df["macro_regime_lag1"].to_numpy()

    equity = INITIAL_EQUITY
    peak_equity = equity
    max_dd_pct = 0.0

    trade_pnls: List[float] = []
    trade_rs: List[float] = []
    blocked_signals = 0

    # Active position state
    in_pos = False
    direction = 0          # +1 LONG, -1 SHORT
    entry_price = 0.0
    sl_price = 0.0
    tp_price = 0.0
    risk_dist = 0.0
    qty = 0.0
    risk_usd = 0.0
    entry_fee = 0.0
    be_moved = False
    extreme_price = 0.0    # Highest high (LONG) or lowest low (SHORT) for Chandelier trail

    pending_dir = 0        # Signal fired at bar i-1 close -> execute at bar i Open

    for i in range(start_idx, end_idx):
        o_i = opens[i]
        h_i = highs[i]
        l_i = lows[i]
        c_i = closes[i]
        atr_i = atrs[i]

        # --- Step 1: Execute Pending Entry at Bar i Open (zero look-ahead) ---
        if not in_pos and pending_dir != 0:
            prev_atr = atrs[i - 1]
            if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0:
                direction = pending_dir
                # Adverse market slippage on open entry
                entry_price = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)

                if exit_mode == "Exit1_Trail2.5ATR":
                    risk_dist = 2.5 * prev_atr
                else:
                    risk_dist = asset.atr_sl_mult * prev_atr

                sl_price = entry_price - risk_dist if direction == 1 else entry_price + risk_dist

                if exit_mode == "Exit2_2.2R_BE1.2R":
                    tp_price = entry_price + 2.2 * risk_dist if direction == 1 else entry_price - 2.2 * risk_dist
                elif exit_mode == "ExitC_BBMid":
                    # Initial sanity check: target BB mid must be on profitable side
                    target_mid = bb_mids[i - 1]
                    if (direction == 1 and target_mid <= entry_price) or (direction == -1 and target_mid >= entry_price):
                        pending_dir = 0
                        direction = 0
                        continue
                    tp_price = target_mid
                else:
                    tp_price = math.inf if direction == 1 else -math.inf

                # Position sizing (4% equity risk, capped at MAX_LEVERAGE)
                target_risk = equity * RISK_PER_TRADE
                raw_qty = target_risk / risk_dist
                max_qty = (equity * MAX_LEVERAGE) / entry_price
                qty = min(raw_qty, max_qty)
                risk_usd = qty * risk_dist

                if qty > 0 and risk_usd > 0 and sl_price > 0:
                    entry_fee = qty * entry_price * TAKER_FEE
                    in_pos = True
                    be_moved = False
                    extreme_price = entry_price

                    # Conservative same-bar SL check on the entry bar itself
                    sl_hit_entry = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
                    if sl_hit_entry:
                        fill_sl = sl_price * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_price * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                        exit_fee = qty * fill_sl * TAKER_FEE
                        net = gross - entry_fee - exit_fee
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / risk_usd)
                        if equity > peak_equity:
                            peak_equity = equity
                        dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
                        if dd < max_dd_pct:
                            max_dd_pct = dd
                        in_pos = False
                    elif exit_mode == "Exit1_Trail2.5ATR" and atr_i > 0 and not math.isnan(atr_i):
                        # Update Chandelier extreme at end of entry bar for next bar
                        if direction == 1:
                            extreme_price = max(extreme_price, h_i)
                            sl_price = max(sl_price, extreme_price - 2.5 * atr_i)
                        else:
                            extreme_price = min(extreme_price, l_i)
                            sl_price = min(sl_price, extreme_price + 2.5 * atr_i)

            pending_dir = 0
            # Skip exit management on entry bar (already checked entry-bar SL; never claim entry-bar TP)
            continue

        # --- Step 2: Manage Active Position (STRICT SL-FIRST) ---
        if in_pos:
            exited = False
            net_pnl = 0.0

            if exit_mode == "Exit1_Trail2.5ATR":
                # 1) Check existing Chandelier trailing SL FIRST
                sl_hit = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
                if sl_hit:
                    # Gap protection: if bar opens worse than SL, exit at Open
                    raw_exit = min(o_i, sl_price) if direction == 1 else max(o_i, sl_price)
                    fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                    exit_fee = qty * fill_sl * TAKER_FEE
                    net_pnl = gross - entry_fee - exit_fee
                    exited = True
                elif atr_i > 0 and not math.isnan(atr_i):
                    # 2) Ratchet Chandelier trailing stop at bar close for bar i+1
                    if direction == 1:
                        extreme_price = max(extreme_price, h_i)
                        sl_price = max(sl_price, extreme_price - 2.5 * atr_i)
                    else:
                        extreme_price = min(extreme_price, l_i)
                        sl_price = min(sl_price, extreme_price + 2.5 * atr_i)

            elif exit_mode == "Exit2_2.2R_BE1.2R":
                # 1) Check current SL FIRST (initial 1.0R or BE if already moved)
                sl_hit = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
                if sl_hit:
                    raw_exit = min(o_i, sl_price) if direction == 1 else max(o_i, sl_price)
                    fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                    exit_fee = qty * fill_sl * TAKER_FEE
                    net_pnl = gross - entry_fee - exit_fee
                    exited = True
                else:
                    # 2) Check BE trigger (+1.2R) before TP (+2.2R)
                    if not be_moved:
                        be_trigger = (
                            h_i >= entry_price + 1.2 * risk_dist
                            if direction == 1
                            else l_i <= entry_price - 1.2 * risk_dist
                        )
                        if be_trigger:
                            be_moved = True
                            sl_price = entry_price
                            # Ultra-conservative same-bar check: if bar touched +1.2R AND revisited entry, stop at BE
                            revisited_be = (l_i <= entry_price) if direction == 1 else (h_i >= entry_price)
                            if revisited_be:
                                fill_be = entry_price * (1.0 - SLIPPAGE_PCT) if direction == 1 else entry_price * (1.0 + SLIPPAGE_PCT)
                                gross = (fill_be - entry_price) * qty if direction == 1 else (entry_price - fill_be) * qty
                                exit_fee = qty * fill_be * TAKER_FEE
                                net_pnl = gross - entry_fee - exit_fee
                                exited = True

                    # 3) Check full 2.2R Take Profit (requires strict 0.05% penetration for Maker fill)
                    if not exited:
                        tp_hit = (
                            h_i >= tp_price * (1.0 + TP_PENETRATION_PCT)
                            if direction == 1
                            else l_i <= tp_price * (1.0 - TP_PENETRATION_PCT)
                        )
                        if tp_hit:
                            gross = (tp_price - entry_price) * qty if direction == 1 else (entry_price - tp_price) * qty
                            exit_fee = qty * tp_price * MAKER_FEE
                            net_pnl = gross - entry_fee - exit_fee
                            exited = True

            elif exit_mode == "ExitC_BBMid":
                # Dynamic Bollinger Middle Band target (uses prior bar's known BB_MID as limit order)
                cur_target = bb_mids[i - 1]
                # 1) Check SL FIRST
                sl_hit = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
                if sl_hit:
                    raw_exit = min(o_i, sl_price) if direction == 1 else max(o_i, sl_price)
                    fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                    exit_fee = qty * fill_sl * TAKER_FEE
                    net_pnl = gross - entry_fee - exit_fee
                    exited = True
                else:
                    # 2) Check dynamic BB_MID target (strict 0.05% penetration for Maker fill)
                    tp_hit = (
                        h_i >= cur_target * (1.0 + TP_PENETRATION_PCT)
                        if direction == 1
                        else l_i <= cur_target * (1.0 - TP_PENETRATION_PCT)
                    )
                    if tp_hit:
                        gross = (cur_target - entry_price) * qty if direction == 1 else (entry_price - cur_target) * qty
                        exit_fee = qty * cur_target * MAKER_FEE
                        net_pnl = gross - entry_fee - exit_fee
                        exited = True

            if exited:
                equity += net_pnl
                trade_pnls.append(net_pnl)
                trade_rs.append(net_pnl / risk_usd)
                if equity > peak_equity:
                    peak_equity = equity
                dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
                if dd < max_dd_pct:
                    max_dd_pct = dd
                in_pos = False

        # --- Step 3: Evaluate Signal on Bar i Close (for execution at bar i+1 Open) ---
        if not in_pos and i < end_idx - 1:
            raw_dir = int(signals[i])
            if raw_dir != 0:
                if use_macro_filter and not macro_allows(raw_dir, str(regimes[i]), asset.is_gold):
                    blocked_signals += 1
                else:
                    pending_dir = raw_dir

    # Force mark-to-market close at segment end if still holding (clean boundary between IS and OOS)
    if in_pos:
        last_close = closes[end_idx - 1]
        fill_c = last_close * (1.0 - SLIPPAGE_PCT) if direction == 1 else last_close * (1.0 + SLIPPAGE_PCT)
        gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
        exit_fee = qty * fill_c * TAKER_FEE
        net_pnl = gross - entry_fee - exit_fee
        equity += net_pnl
        trade_pnls.append(net_pnl)
        trade_rs.append(net_pnl / risk_usd)
        if equity > peak_equity:
            peak_equity = equity
        dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
        if dd < max_dd_pct:
            max_dd_pct = dd

    # Aggregate statistics
    total = len(trade_pnls)
    win_pnls = [p for p in trade_pnls if p > 0]
    loss_pnls = [p for p in trade_pnls if p <= 0]
    win_rs = [r for r in trade_rs if r > 0]
    loss_rs = [r for r in trade_rs if r <= 0]

    gross_win = sum(win_pnls)
    gross_loss = abs(sum(loss_pnls))
    if gross_loss > 0:
        pf = gross_win / gross_loss
    elif gross_win > 0:
        pf = float("inf")
    else:
        pf = 0.0

    avg_win_r = float(np.mean(win_rs)) if win_rs else 0.0
    avg_loss_r = abs(float(np.mean(loss_rs))) if loss_rs else 0.0
    if avg_loss_r > 0:
        payoff = avg_win_r / avg_loss_r
    elif avg_win_r > 0:
        payoff = float("inf")
    else:
        payoff = 0.0

    wr = (len(win_pnls) / total * 100.0) if total > 0 else 0.0
    ret_pct = (equity - INITIAL_EQUITY) / INITIAL_EQUITY * 100.0

    return SplitMetrics(
        trades=total,
        wins=len(win_pnls),
        losses=len(loss_pnls),
        win_rate_pct=wr,
        payoff_ratio=payoff,
        avg_win_r=avg_win_r,
        avg_loss_r=avg_loss_r,
        profit_factor=pf,
        total_return_pct=ret_pct,
        max_drawdown_pct=max_dd_pct,
        final_equity=equity,
        blocked_signals=blocked_signals,
    )


def check_oos_admission(oos: SplitMetrics) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    if oos.trades < OOS_MIN_TRADES:
        reasons.append(f"筆數={oos.trades}<{OOS_MIN_TRADES}")
    if oos.profit_factor < OOS_MIN_PF:
        reasons.append(f"PF={oos.profit_factor:.2f}<{OOS_MIN_PF:.2f}")
    if oos.total_return_pct <= OOS_MIN_RETURN_PCT:
        reasons.append(f"報酬={oos.total_return_pct:+.1f}%<=0%")
    if oos.max_drawdown_pct <= OOS_MAX_DRAWDOWN_LIMIT:
        reasons.append(f"MDD={oos.max_drawdown_pct:.1f}%<={OOS_MAX_DRAWDOWN_LIMIT:.0f}%")
    return (len(reasons) == 0, reasons)


def select_best_by_is_only(results: List[ComboResult]) -> ComboResult:
    """
    STRICT ANTI-OVERFITTING RULE:
    Select the winning combination for a coin using ONLY In-Sample (IS) metrics.
    Never inspects OOS metrics during selection!
    """
    eligible = [r for r in results if r.is_metrics.trades >= 15]
    pool = eligible if eligible else [r for r in results if r.is_metrics.trades >= 5] or results

    def is_rank_key(r: ComboResult) -> Tuple[float, float, float]:
        m = r.is_metrics
        pf_capped = 10.0 if math.isinf(m.profit_factor) else m.profit_factor
        # Prefer positive, risk-adjusted IS Profit Factor, then IS Return, then shallower IS MDD
        return (round(pf_capped, 4), m.total_return_pct, m.max_drawdown_pct)

    return max(pool, key=is_rank_key)


# ==============================================================================
# 4. Tournament Runner & Pretty Console Reporting
# ==============================================================================

def fmt_num(val: float) -> str:
    if math.isinf(val):
        return "INF"
    return f"{val:.2f}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    now_utc = datetime.now(tz=UTC_TZ)
    session = create_session()

    # 1. Fetch 3-year Wall Street Macro Data (strict shift(1))
    macro_cal = fetch_macro_daily_3yr(now_utc)

    # Strategy + Exit pairings to test (each tested with Macro OFF and Macro ON)
    # - Strategy A & B: Exit 1 (Trail 2.5x ATR) + Exit 2 (Fixed 2.2R + BE 1.2R)
    # - Strategy C (Mean Reversion): Native BB_Mid_Target + Exit 2 (Fixed 2.2R + BE 1.2R) + Exit 1
    STRATEGY_EXITS: List[Tuple[str, str]] = [
        ("A_Donchian", "Exit1_Trail2.5ATR"),
        ("A_Donchian", "Exit2_2.2R_BE1.2R"),
        ("B_RightPullback", "Exit1_Trail2.5ATR"),
        ("B_RightPullback", "Exit2_2.2R_BE1.2R"),
        ("C_MeanRev", "ExitC_BBMid"),
        ("C_MeanRev", "Exit2_2.2R_BE1.2R"),
        ("C_MeanRev", "Exit1_Trail2.5ATR"),
    ]

    all_results: List[ComboResult] = []
    best_by_coin: Dict[str, ComboResult] = {}
    coin_meta: Dict[str, Dict[str, Any]] = {}

    for asset in ASSETS:
        logger.info("Fetching 2-year confirmed 4H history for %s...", asset.symbol)
        inst_id = resolve_okx_inst(session, asset)
        df_raw = fetch_okx_2yr_4h(session, inst_id, target_bars=TARGET_4H_BARS)
        df = attach_indicators_and_macro(df_raw, macro_cal)

        total_bars = len(df)
        active_bars = total_bars - WARMUP_BARS
        split_idx = WARMUP_BARS + int(active_bars * IS_RATIO)

        start_str = df["open_time_utc"].iloc[0].strftime("%Y-%m-%d")
        is_start_str = df["open_time_utc"].iloc[WARMUP_BARS].strftime("%Y-%m-%d")
        split_str = df["open_time_utc"].iloc[split_idx].strftime("%Y-%m-%d")
        end_str = df["close_time_utc"].iloc[-1].strftime("%Y-%m-%d")

        coin_meta[asset.symbol] = {
            "inst_id": inst_id,
            "total_bars": total_bars,
            "start_str": start_str,
            "is_range": f"{is_start_str}~{split_str}",
            "oos_range": f"{split_str}~{end_str}",
            "is_bars": split_idx - WARMUP_BARS,
            "oos_bars": total_bars - split_idx,
            "short_listing": total_bars < TARGET_4H_BARS,
        }
        logger.info(
            "  %s [%s]: %d bars (%s -> %s) | IS: %d bars (%s) | OOS: %d bars (%s)",
            asset.symbol,
            inst_id,
            total_bars,
            start_str,
            end_str,
            split_idx - WARMUP_BARS,
            coin_meta[asset.symbol]["is_range"],
            total_bars - split_idx,
            coin_meta[asset.symbol]["oos_range"],
        )

        # Precompute signal vectors once per strategy
        sig_cache = {
            strat: precompute_signals(df, strat)
            for strat in ("A_Donchian", "B_RightPullback", "C_MeanRev")
        }

        coin_results: List[ComboResult] = []
        for strat, exit_mode in STRATEGY_EXITS:
            sigs = sig_cache[strat]
            for use_macro in (False, True):
                is_m = simulate_segment(df, sigs, asset, exit_mode, use_macro, WARMUP_BARS, split_idx)
                oos_m = simulate_segment(df, sigs, asset, exit_mode, use_macro, split_idx, total_bars)
                passed, reasons = check_oos_admission(oos_m)
                res = ComboResult(
                    symbol=asset.symbol,
                    inst_id=inst_id,
                    strategy=strat,
                    exit_mode=exit_mode,
                    macro_filter=use_macro,
                    is_metrics=is_m,
                    oos_metrics=oos_m,
                    oos_pass=passed,
                    oos_fail_reasons=reasons,
                )
                coin_results.append(res)
                all_results.append(res)

        best_by_coin[asset.symbol] = select_best_by_is_only(coin_results)

    # Save full tournament CSV for transparent audit
    with RESULTS_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "symbol", "inst_id", "strategy", "exit_mode", "macro_filter",
            "is_trades", "is_wr_pct", "is_payoff_r", "is_pf", "is_ret_pct", "is_mdd_pct",
            "oos_trades", "oos_wr_pct", "oos_payoff_r", "oos_pf", "oos_ret_pct", "oos_mdd_pct",
            "oos_admission_pass", "oos_fail_reasons",
        ])
        for r in all_results:
            writer.writerow([
                r.symbol, r.inst_id, r.strategy, r.exit_mode, "ON" if r.macro_filter else "OFF",
                r.is_metrics.trades, f"{r.is_metrics.win_rate_pct:.2f}", fmt_num(r.is_metrics.payoff_ratio),
                fmt_num(r.is_metrics.profit_factor), f"{r.is_metrics.total_return_pct:.2f}", f"{r.is_metrics.max_drawdown_pct:.2f}",
                r.oos_metrics.trades, f"{r.oos_metrics.win_rate_pct:.2f}", fmt_num(r.oos_metrics.payoff_ratio),
                fmt_num(r.oos_metrics.profit_factor), f"{r.oos_metrics.total_return_pct:.2f}", f"{r.oos_metrics.max_drawdown_pct:.2f}",
                "PASS" if r.oos_pass else "FAIL", "; ".join(r.oos_fail_reasons),
            ])

    # ==========================================================================
    # Print Terminal Reports
    # ==========================================================================
    print("\n" + "=" * 136)
    print(" 2 年樣本外策略錦標賽 (70% IS 盲選冠軍 -> 30% OOS 盲測驗收) — 零未來函數 / 嚴格 SL 優先")
    print("=" * 136)
    print("資料區間與上市完整度說明：")
    for asset in ASSETS:
        m = coin_meta[asset.symbol]
        note = f"（※ 上市不足 2 年，已抓滿自 {m['start_str']} 起完整歷史）" if m["short_listing"] else "（滿 2 年）"
        print(
            f"  - {asset.symbol:<4} [{m['inst_id']:<13}]: 共 {m['total_bars']:>4d} 根 4H {note} | "
            f"IS(70%): {m['is_range']} ({m['is_bars']}根) | OOS(30%): {m['oos_range']} ({m['oos_bars']}根)"
        )
    print("實盤准入紅線 (OOS): 筆數 >= 15 ｜ PF >= 1.30 ｜ 總報酬 > 0% ｜ MDD > -20%")
    print("選拔規則: 每個幣種僅依「樣本內 (IS) 筆數>=15 最高 PF」盲選最佳組合，完全不偷看 OOS。")
    print("-" * 136)

    # Table 1: Best Combo per Coin (Strictly IS-Selected)
    print("\n【一、各幣種 IS 盲選最佳組合 vs. OOS 樣本外實盤准入驗收】")
    header = (
        f"{'幣種':<4} {'IS盲選最佳策略 + 出場':<34} {'總經':<4} | "
        f"{'IS筆':>4} {'IS勝率':>6} {'IS盈虧比':>7} {'IS_PF':>6} {'IS報酬':>8} {'IS_MDD':>7} | "
        f"{'OOS筆':>5} {'OOS勝率':>7} {'OOS盈虧比':>8} {'OOS_PF':>6} {'OOS報酬':>8} {'OOS_MDD':>8} | {'准入判定'}"
    )
    print(header)
    print("-" * 136)

    for asset in ASSETS:
        r = best_by_coin[asset.symbol]
        im, om = r.is_metrics, r.oos_metrics
        combo_name = f"{r.strategy} + {r.exit_mode}"
        macro_s = "開" if r.macro_filter else "關"
        verdict = "✅ PASS" if r.oos_pass else f"❌ FAIL ({', '.join(r.oos_fail_reasons)})"
        print(
            f"{r.symbol:<4} {combo_name:<34} {macro_s:<4} | "
            f"{im.trades:>4d} {im.win_rate_pct:>5.1f}% {fmt_num(im.payoff_ratio):>7} {fmt_num(im.profit_factor):>6} "
            f"{im.total_return_pct:>+7.1f}% {im.max_drawdown_pct:>6.1f}% | "
            f"{om.trades:>5d} {om.win_rate_pct:>6.1f}% {fmt_num(om.payoff_ratio):>8} {fmt_num(om.profit_factor):>6} "
            f"{om.total_return_pct:>+7.1f}% {om.max_drawdown_pct:>7.1f}% | {verdict}"
        )
    print("-" * 136)

    # Table 2: Full Per-Coin Tournament Matrix (sorted by IS PF) so user sees ALL strategies & exits transparently
    print("\n【二、完整錦標賽對照表（依各幣種 IS PF 由高至低排列；標註 * 為 IS 盲選冠軍，✅ 為 OOS 過關組合）】")
    for asset in ASSETS:
        print(f"\n>>> {asset.symbol} ({coin_meta[asset.symbol]['inst_id']}) — IS: {coin_meta[asset.symbol]['is_range']} | OOS: {coin_meta[asset.symbol]['oos_range']}")
        print(header)
        print("-" * 136)
        sub = [r for r in all_results if r.symbol == asset.symbol]
        sub.sort(
            key=lambda x: (
                1 if x.is_metrics.trades >= 15 else 0,
                10.0 if math.isinf(x.is_metrics.profit_factor) else x.is_metrics.profit_factor,
                x.is_metrics.total_return_pct,
            ),
            reverse=True,
        )
        winner = best_by_coin[asset.symbol]
        for r in sub:
            im, om = r.is_metrics, r.oos_metrics
            star = "*" if (r.strategy == winner.strategy and r.exit_mode == winner.exit_mode and r.macro_filter == winner.macro_filter) else " "
            combo_name = f"{star}{r.strategy} + {r.exit_mode}"
            macro_s = "開" if r.macro_filter else "關"
            verdict = "✅ PASS" if r.oos_pass else f"❌ ({', '.join(r.oos_fail_reasons)})"
            print(
                f"{r.symbol:<4} {combo_name:<34} {macro_s:<4} | "
                f"{im.trades:>4d} {im.win_rate_pct:>5.1f}% {fmt_num(im.payoff_ratio):>7} {fmt_num(im.profit_factor):>6} "
                f"{im.total_return_pct:>+7.1f}% {im.max_drawdown_pct:>6.1f}% | "
                f"{om.trades:>5d} {om.win_rate_pct:>6.1f}% {fmt_num(om.payoff_ratio):>8} {fmt_num(om.profit_factor):>6} "
                f"{om.total_return_pct:>+7.1f}% {om.max_drawdown_pct:>7.1f}% | {verdict}"
            )

    print("\n" + "=" * 136)
    print(f"完整錦標賽數據已匯出至: {RESULTS_CSV}")
    print("=" * 136 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
