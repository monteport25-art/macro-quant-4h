#!/usr/bin/env python3
"""
Wall Street Macro + Crypto + Binance bStocks Quantitative Extensions
--------------------------------------------------------------------
Provides:
1. BinanceSpotClient (US-runner-safe via data-api.binance.vision + strict close_time < now zero-repaint)
2. Local Incremental 4H Confirmed-Candle Cache (.cache/candles_4h/) for OKX & Binance
3. VIX Fear Gauge Snapshot + US Equity Earnings Blackout (-12h to +4h) via yfinance
4. Weekday-Normalized Bollinger Squeeze & Volume Ratio for 24/7 Tokenized Stocks (bStocks)
5. Full-Month Multi-Source Interactive Chinese Financial & Earnings Calendar (with Actual / Forecast / Previous + Meta-Explanations)
6. Traditional Chinese UI Localization & Plain-Language Quant Encyclopedia ("資訊背後的資訊")
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
from email.utils import parsedate_to_datetime
import html
import hashlib
import io
import json
import logging
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

logger = logging.getLogger("macro_quant")

TW_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc
NY_TZ_NAME = "America/New_York"

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache" / "candles_4h"

BINANCE_BASE_URLS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
]

# Spot execution parameters for Binance bStocks
SPOT_FEE = 0.0010                  # 0.10% Binance standard Spot fee (0.075% with BNB)
SPOT_MAX_LEVERAGE = 1.0            # 1.0x unlevered Spot cash cap (no margin borrowing required)
VIX_EXTREME_PANIC_LEVEL = 28.0     # VIX >= 28 blocks opening new Spot US equity longs
EARNINGS_BEFORE_HOURS = 12.0       # Block new Spot stock entries 12h before earnings release
EARNINGS_AFTER_HOURS = 4.0         # Block new Spot stock entries 4h after earnings release


# ==============================================================================
# 1. Local Incremental Confirmed 4H Candle Cache + Binance Spot API Client
# ==============================================================================

def load_or_fetch_cached_4h(
    cache_key: str,
    target_bars: int,
    fetch_fn: Callable[[int], pd.DataFrame],
) -> pd.DataFrame:
    """
    Incremental local cache for confirmed 4H bars (`confirm == '1'`).
    On cache hit (with recent bars within 18 days), fetches only tail 260 bars and merges by `ts_ms`,
    cutting 15-page historical downloads down to 1 request per symbol.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", cache_key)
    cpath = CACHE_DIR / f"{safe_name}.csv"

    cached_df: Optional[pd.DataFrame] = None
    if cpath.exists():
        try:
            raw = pd.read_csv(cpath)
            if {"ts_ms", "open", "high", "low", "close", "volume"}.issubset(raw.columns) and len(raw) >= min(280, target_bars):
                raw["ts_ms"] = raw["ts_ms"].astype("int64")
                last_ts = int(raw["ts_ms"].max())
                age_days = (time.time() * 1000.0 - last_ts) / 86_400_000.0
                if age_days <= 16.0:
                    cached_df = raw
        except Exception as exc:
            logger.debug("Cache read skipped for %s: %s", cache_key, exc)

    if cached_df is not None and len(cached_df) >= int(target_bars * 0.85):
        tail_df = fetch_fn(min(280, target_bars))
        merged_rows: Dict[int, Dict[str, Any]] = {}
        for r in cached_df.to_dict("records"):
            ts = int(r["ts_ms"])
            open_utc = datetime.fromtimestamp(ts / 1000.0, tz=UTC_TZ)
            merged_rows[ts] = {
                "ts_ms": ts,
                "open_time_utc": open_utc,
                "close_time_utc": open_utc + timedelta(hours=4),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"]),
                "confirm": "1",
            }
        for r in tail_df.to_dict("records"):
            ts = int(r["ts_ms"])
            open_utc = datetime.fromtimestamp(ts / 1000.0, tz=UTC_TZ)
            merged_rows[ts] = {
                "ts_ms": ts,
                "open_time_utc": open_utc,
                "close_time_utc": open_utc + timedelta(hours=4),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"]),
                "confirm": "1",
            }
        sorted_ts = sorted(merged_rows.keys())[-target_bars:]
        df_out = pd.DataFrame([merged_rows[t] for t in sorted_ts])
    else:
        df_out = fetch_fn(target_bars)

    try:
        df_out[["ts_ms", "open", "high", "low", "close", "volume"]].to_csv(cpath, index=False)
    except Exception as exc:
        logger.debug("Cache write skipped for %s: %s", cache_key, exc)

    return df_out


class BinanceSpotClient:
    """
    Public Market-Data Client for Binance Spot Tokenized Equities (`bStocks`).
    Uses `data-api.binance.vision` first so US GitHub Actions runners never hit HTTP 451.
    Enforces strict Zero-Repaint (`kline_close_ms < now_ms`).
    """

    def __init__(self, session: requests.Session) -> None:
        self.session = session
        self._ticker_24h_cache: Optional[Dict[str, Dict[str, Any]]] = None

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        last_err: Optional[Exception] = None
        for base in BINANCE_BASE_URLS:
            for attempt in range(1, 4):
                try:
                    resp = self.session.get(f"{base}{path}", params=params, timeout=15)
                    if resp.status_code in (451, 403):
                        break  # Immediately try next mirror host
                    if resp.status_code == 429:
                        time.sleep(0.8 * attempt)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.4 * attempt)
        raise RuntimeError(f"Binance Spot API failed for {path} ({params}): {last_err}")

    def resolve_instrument(self, candidate_ids: Tuple[str, ...], symbol: str) -> str:
        for inst_id in candidate_ids:
            try:
                data = self._get("/api/v3/klines", {"symbol": inst_id, "interval": "4h", "limit": 3})
                if isinstance(data, list) and len(data) > 0:
                    return inst_id
            except Exception:
                continue
        raise RuntimeError(f"No available Binance Spot symbol for {symbol}: {candidate_ids}")

    def fetch_confirmed_4h_candles(self, inst_id: str, target_bars: int = 1500) -> pd.DataFrame:
        def _raw_fetch(limit_bars: int) -> pd.DataFrame:
            now_ms = int(time.time() * 1000)
            rows_by_ts: Dict[int, List[Any]] = {}
            end_time: Optional[int] = None
            max_pages = max(1, int(math.ceil((limit_bars + 5) / 990.0)))

            for _ in range(max_pages + 1):
                req_limit = min(1000, max(50, limit_bars + 10))
                params: Dict[str, Any] = {"symbol": inst_id, "interval": "4h", "limit": req_limit}
                if end_time is not None:
                    params["endTime"] = end_time
                data = self._get("/api/v3/klines", params)
                if not isinstance(data, list) or not data:
                    break
                oldest_ts: Optional[int] = None
                for k in data:
                    open_ms = int(k[0])
                    close_ms = int(k[6])
                    if oldest_ts is None or open_ms < oldest_ts:
                        oldest_ts = open_ms
                    # STRICT ZERO-REPAINT: only accept klines whose close_time has already passed
                    if close_ms < now_ms:
                        rows_by_ts[open_ms] = k
                if len(rows_by_ts) >= limit_bars or len(data) < req_limit or oldest_ts is None:
                    break
                end_time = oldest_ts - 1
                time.sleep(0.06)

            sorted_ts = sorted(rows_by_ts.keys())[-limit_bars:]
            recs = []
            for ts_ms in sorted_ts:
                b = rows_by_ts[ts_ms]
                open_utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC_TZ)
                close_utc = open_utc + timedelta(hours=4)
                recs.append({
                    "ts_ms": ts_ms,
                    "open_time_utc": open_utc,
                    "close_time_utc": close_utc,
                    "open": float(b[1]),
                    "high": float(b[2]),
                    "low": float(b[3]),
                    "close": float(b[4]),
                    "volume": float(b[5]),
                    "confirm": "1",
                })
            df = pd.DataFrame(recs)
            assert (df["confirm"] == "1").all(), f"Zero-repaint violation on Binance {inst_id}"
            return df

        return load_or_fetch_cached_4h(f"BINANCE_{inst_id}", target_bars, _raw_fetch)

    def fetch_active_4h_candle(self, inst_id: str) -> Optional[Dict[str, Any]]:
        """Fetch currently open (unconfirmed) 4H candle on Binance Spot for intraday stop-loss patrol."""
        try:
            now_ms = int(time.time() * 1000)
            data = self._get("/api/v3/klines", {"symbol": inst_id, "interval": "4h", "limit": 2})
            if isinstance(data, list):
                for b in reversed(data):
                    if int(b[6]) >= now_ms:
                        ts_ms = int(b[0])
                        return {
                            "ts_ms": ts_ms,
                            "open_time_utc": datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC_TZ),
                            "open": float(b[1]),
                            "high": float(b[2]),
                            "low": float(b[3]),
                            "close": float(b[4]),
                            "confirm": "0",
                        }
        except Exception as exc:
            logger.warning("Binance active 4H candle unavailable for %s: %s", inst_id, exc)
        return None

    def fetch_24h_quote_volume_and_spread(self, inst_id: str) -> Tuple[Optional[float], Optional[float]]:
        """Return (24h USDT quoteVolume, bid-ask spread in bps) for a Binance Spot symbol."""
        try:
            if self._ticker_24h_cache is None:
                payload = self._get("/api/v3/ticker/24hr")
                if isinstance(payload, list):
                    self._ticker_24h_cache = {str(x.get("symbol", "")): x for x in payload}
                else:
                    self._ticker_24h_cache = {}
            item = self._ticker_24h_cache.get(inst_id)
            if not item:
                item = self._get("/api/v3/ticker/24hr", {"symbol": inst_id})
            if isinstance(item, dict):
                qv = float(item.get("quoteVolume") or 0.0)
                last = float(item.get("lastPrice") or 0.0)
                bid = float(item.get("bidPrice") or 0.0)
                ask = float(item.get("askPrice") or 0.0)
                sp_bps = ((ask - bid) / last * 10_000.0) if (last > 0 and ask >= bid > 0) else None
                return qv, sp_bps
        except Exception as exc:
            logger.warning("Binance 24h stats unavailable for %s: %s", inst_id, exc)
        return None, None


def apply_bstock_weekday_normalization(df: pd.DataFrame) -> pd.DataFrame:
    """
    Normalize Bollinger Band squeeze quantile (Q25) and 20-bar volume ratio strictly against
    US weekday bars (`day_of_week < 5`) so weekend thin liquidity (9%~30% of weekday volume)
    never triggers fake Monday VolSqueeze breakouts or inflated confidence scores.
    """
    out = df.copy()
    dow = out["open_time_utc"].dt.day_of_week
    is_wknd = dow >= 5
    out["is_weekend"] = is_wknd

    wkdy_bw = out["bb_width"].where(~is_wknd, np.nan)
    q25_wkdy = wkdy_bw.dropna().rolling(45, min_periods=25).quantile(0.25)
    out["bb_width_q25_prev"] = q25_wkdy.reindex(out.index).ffill().shift(1)

    wkdy_vol = out["volume"].where(~is_wknd, np.nan)
    vma_wkdy = wkdy_vol.dropna().rolling(20, min_periods=5).mean().reindex(out.index).ffill()
    out["vol_ratio"] = out["volume"] / vma_wkdy.replace(0.0, np.nan)
    return out


def apply_gold_comex_normalization(df: pd.DataFrame) -> pd.DataFrame:
    """
    COMEX / LBMA Active-Session Normalization for 24/7 Gold Perpetuals (Zero-Repaint):
    COMEX Gold (`GC=F`) closes Friday 17:00 America/New_York and reopens Sunday 18:00 America/New_York.
    A 4H bar is pure dead-tape ONLY when BOTH its open and close fall inside [Fri 17:00 ET, Sun 18:00 ET]
    (preserving the Sunday 18:00 ET / Monday 08:00 UTC+8 COMEX Weekly Open bar as active).
    Computes 20-active-bar Bollinger Bands, 60-active-bar Q25 Squeeze threshold, 20-active-bar
    Donchian High/Low (`shift(1)`), and 20-active-bar Volume Ratio strictly over COMEX-participating
    bars so 11 dead weekend bars never:
      1) fabricate fake Monday Bollinger squeezes (previously 48.6% of Mondays vs 9.0% of Wednesdays),
      2) prematurely push Thursday/Friday structural support/resistance out of the 20-bar Donchian window, or
      3) inflate Monday volume ratios 5x into fake S-grade confidence scores.
    Native 4H EMAs, RSI14, and ATR14 remain continuous for Chandelier trailing & position sizing.
    """
    out = df.copy()
    ny_open = out["open_time_utc"].dt.tz_convert(NY_TZ_NAME)
    ny_close = out["close_time_utc"].dt.tz_convert(NY_TZ_NAME)
    o_dow, o_hr = ny_open.dt.day_of_week, ny_open.dt.hour
    c_dow, c_hr = ny_close.dt.day_of_week, ny_close.dt.hour
    dead_wknd = (
        (((o_dow == 4) & (o_hr >= 17)) | (o_dow == 5) | ((o_dow == 6) & (o_hr < 18)))
        & (((c_dow == 4) & (c_hr > 17)) | (c_dow == 5) | ((c_dow == 6) & (c_hr <= 18)))
    )
    out["is_gold_dead_weekend"] = dead_wknd

    act = out.loc[~dead_wknd]
    if len(act) >= 65:
        act_close = act["close"]
        act_mid = act_close.rolling(20, min_periods=20).mean()
        act_std = act_close.rolling(20, min_periods=20).std(ddof=0)
        act_bu = act_mid + 2.0 * act_std
        act_bl = act_mid - 2.0 * act_std
        act_bw = (act_bu - act_bl) / act_mid.replace(0.0, np.nan)
        act_q25 = act_bw.rolling(60, min_periods=45).quantile(0.25)

        out["bb_mid20"] = act_mid.reindex(out.index).ffill()
        out["bb_u20"] = act_bu.reindex(out.index).ffill()
        out["bb_l20"] = act_bl.reindex(out.index).ffill()
        out["bb_width"] = act_bw.reindex(out.index).ffill()
        out["prev_bb_width"] = out["bb_width"].shift(1)
        out["bb_width_q25_prev"] = act_q25.reindex(out.index).ffill().shift(1)

        act_dch20 = act["high"].rolling(20, min_periods=20).max().shift(1)
        act_dcl20 = act["low"].rolling(20, min_periods=20).min().shift(1)
        out["dc_high20"] = act_dch20.reindex(out.index).ffill()
        out["dc_low20"] = act_dcl20.reindex(out.index).ffill()

        act_vma = act["volume"].rolling(20, min_periods=5).mean().reindex(out.index).ffill()
        out["vol_ratio"] = out["volume"] / act_vma.replace(0.0, np.nan)

    # Gold EMA100 Bull Reclaim Release & High-Tight Gear Cap (zero look-ahead on confirmed 4H bar):
    # - Locks `gold_bf_long = False` while price stays below EMA100 under high-CPI / high-real-yield / strong-DXY.
    # - Releases Big-Fish trend long once price reclaims EMA100 with EMA21 > EMA50 and not in priced-in top.
    if {"gold_bf_long", "close", "ema21", "ema50", "ema100"}.issubset(out.columns):
        ptop = (
            out["gold_priced_top_lag1"].fillna(False).to_numpy(dtype=bool)
            if "gold_priced_top_lag1" in out.columns
            else np.zeros(len(out), dtype=bool)
        )
        ht_cap = (
            out["gold_high_tight_cap_lag1"].fillna(False).to_numpy(dtype=bool)
            if "gold_high_tight_cap_lag1" in out.columns
            else np.zeros(len(out), dtype=bool)
        )
        c_arr = out["close"].to_numpy(dtype=float)
        e100_arr = out["ema100"].to_numpy(dtype=float)
        below_ema100 = c_arr < e100_arr
        reclaim_bull = (
            (c_arr > e100_arr)
            & (out["ema21"].to_numpy(dtype=float) > out["ema50"].to_numpy(dtype=float))
            & (~ptop)
        )
        base_bfl = out["gold_bf_long"].fillna(True).to_numpy(dtype=bool)
        out["gold_bf_long"] = (base_bfl & (~(ht_cap & below_ema100))) | reclaim_bull
    return out


# ==============================================================================
# 2. Live VIX Fear Gauge & Stock Earnings Blackout Engine
# ==============================================================================

@dataclass
class VixSnapshot:
    date_str: str
    close: float
    ma20: float
    roc5_pct: float
    level_zh: str
    badge_cls: str
    plain_guide: str
    blocks_spot_long: bool
    pos120: float = 0.5
    prev5_close: float = 0.0
    recent_vals: List[float] = field(default_factory=list)
    recent_dates: List[str] = field(default_factory=list)


def fetch_vix_snapshot(now_utc: datetime) -> Optional[VixSnapshot]:
    """Fetch CBOE Volatility Index (^VIX) strict NY-settled daily close for risk telemetry & Spot stock panic guard."""
    try:
        ts_ny = pd.Timestamp(now_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)
        eff_ny_date = pd.Timestamp(ts_ny.date())
        raw = yf.download("^VIX", period="1y", interval="1d", progress=False, auto_adjust=False, threads=False)
        if raw is None or raw.empty:
            return None
        if isinstance(raw.columns, pd.MultiIndex):
            s = raw[("Close", "^VIX")] if ("Close", "^VIX") in raw.columns else raw["Close"].iloc[:, 0]
        else:
            s = raw["Close"]
        s = pd.to_numeric(s, errors="coerce").dropna()
        idx = pd.to_datetime(s.index)
        if idx.tz is not None:
            idx = idx.tz_convert(NY_TZ_NAME).tz_localize(None)
        s.index = idx.normalize()
        s = s[~s.index.duplicated(keep="last")].sort_index()
        settled = s[s.index < eff_ny_date]
        if len(settled) >= 25:
            s = settled
        if len(s) < 22:
            return None
        c_val = float(s.iloc[-1])
        ma20 = float(s.rolling(20, min_periods=20).mean().iloc[-1])
        roc5 = float(s.pct_change(5).iloc[-1] * 100.0)
        prev5_val = float(s.iloc[-6]) if len(s) >= 6 else c_val
        s120 = s.tail(120)
        lo120, hi120 = float(s120.min()), float(s120.max())
        vix_pos120 = max(0.0, min(1.0, (c_val - lo120) / (hi120 - lo120))) if hi120 > lo120 else 0.5
        s7 = s.tail(7)
        vix_recent_vals = [round(float(v), 2) for v in s7.values]
        vix_recent_dates = [d.strftime("%m/%d") for d in s7.index]
        d_str = s.index[-1].strftime("%Y-%m-%d")
        blocks = c_val >= VIX_EXTREME_PANIC_LEVEL

        if c_val >= VIX_EXTREME_PANIC_LEVEL:
            lvl, cls = "極度恐慌（禁買美股現貨）", "badge-red"
            guide = f"VIX 高達 {c_val:.1f}（≥28 恐慌紅線），美股正處劇烈拋售期，系統自動暫停幣安美股現貨開新多單。"
        elif c_val >= 22.0:
            lvl, cls = "波動升溫（謹慎控倉）", "badge-amber"
            guide = f"VIX 處於 {c_val:.1f}（22～28 警戒區），華爾街避險情緒升溫，進場僅挑 S/A 級高信心訊號。"
        elif c_val >= 15.0:
            lvl, cls = "情緒正常（健康波動）", "badge-blue"
            guide = f"VIX 處於 {c_val:.1f}（15～22 常態區），美股與風險資產波動結構健康，按趨勢訊號正常操作。"
        else:
            lvl, cls = "極低恐慌（多頭順風）", "badge-green"
            guide = f"VIX 低於 15（目前 {c_val:.1f}），華爾街風險偏好穩定，有利美股現貨與多頭趨勢延續。"

        return VixSnapshot(
            date_str=d_str,
            close=c_val,
            ma20=ma20,
            roc5_pct=roc5,
            level_zh=lvl,
            badge_cls=cls,
            plain_guide=guide,
            blocks_spot_long=blocks,
            pos120=vix_pos120,
            prev5_close=prev5_val,
            recent_vals=vix_recent_vals,
            recent_dates=vix_recent_dates,
        )
    except Exception as exc:
        logger.warning("VIX telemetry fetch skipped: %s", exc)
        return None


# Underlying US equity mapping for Binance bStocks & Major Tech Watchlist
UNDERLYING_STOCK_INFO: Dict[str, Dict[str, str]] = {
    "NVDA":  {"bstock": "NVDAB",  "name_zh": "輝達 NVIDIA",      "sector_zh": "AI 算力晶片龍頭"},
    "MU":    {"bstock": "MUB",    "name_zh": "美光科技 Micron",   "sector_zh": "HBM 記憶體晶片巨頭"},
    "TSLA":  {"bstock": "TSLAB",  "name_zh": "特斯拉 Tesla",     "sector_zh": "電動車與自駕機器人"},
    "GOOGL": {"bstock": "GOOGLB", "name_zh": "Alphabet (Google)", "sector_zh": "雲端與 AI 搜尋巨頭"},
    "AMD":   {"bstock": "AMDB",   "name_zh": "超微半導體 AMD",    "sector_zh": "資料中心與 AI 處理器"},
    "TSM":   {"bstock": "TSMB",   "name_zh": "台積電 TSMC ADR",   "sector_zh": "全球先進晶圓代工龍頭"},
    "AAPL":  {"bstock": "AAPLB",  "name_zh": "蘋果 Apple",       "sector_zh": "消費電子與終端 AI 權值王"},
    "MSFT":  {"bstock": "MSFTB",  "name_zh": "微軟 Microsoft",   "sector_zh": "企業雲端與 OpenAI 生態龍頭"},
}


@dataclass
class CalendarItem:
    event_id: str
    event_utc: datetime
    category: str             # "macro" | "fed" | "earnings" | "market"
    importance: int           # 3 = 紅標重磅, 2 = 黃標重要, 1 = 一般觀察
    title_zh: str
    title_en: str
    previous_str: str
    forecast_str: str
    actual_str: str
    verdict_zh: str           # e.g., "通膨高於預期（偏鷹・短空風險資產）"
    verdict_cls: str          # "badge-green" | "badge-red" | "badge-amber" | "badge-slate"
    triggers_blackout: bool
    related_symbol: str       # e.g. "USD" or "NVDAB" / "MUB" / "BTC/ETH"
    what_is_it: str           # 這是什麼？
    impact_guide: str         # 怎麼影響幣圈/黃金/美股？
    quant_rule: str           # 系統自動化應對規則

    @property
    def event_tw(self) -> datetime:
        return self.event_utc.astimezone(TW_TZ)

    @property
    def date_tw_str(self) -> str:
        return self.event_tw.strftime("%Y-%m-%d")

    @property
    def time_tw_str(self) -> str:
        return self.event_tw.strftime("%H:%M")

    @property
    def datetime_tw_str(self) -> str:
        return self.event_tw.strftime("%Y-%m-%d %H:%M UTC+8")


def fetch_stock_earnings_items(now_utc: datetime) -> Tuple[List[CalendarItem], Dict[str, CalendarItem]]:
    """
    Fetch recent & upcoming earnings dates, EPS estimates, actuals, and surprises via yfinance.
    Returns:
      - calendar_items: list of CalendarItem within [-25 days, +75 days]
      - active_blackout_by_bstock: { "MUB": CalendarItem, ... } if now_utc is within [-12h, +4h] of release!
    """
    items: List[CalendarItem] = []
    active_blackout: Dict[str, CalendarItem] = {}
    win_start = now_utc - timedelta(days=25)
    win_end = now_utc + timedelta(days=75)
    pre_delta = timedelta(hours=EARNINGS_BEFORE_HOURS)
    post_delta = timedelta(hours=EARNINGS_AFTER_HOURS)

    def _pull_one(tk: str) -> List[Tuple[str, datetime, Optional[float], Optional[float], Optional[float]]]:
        out = []
        try:
            ed = yf.Ticker(tk).earnings_dates
            if ed is None or ed.empty:
                return out
            for idx_ts, row in ed.head(6).iterrows():
                ts = pd.Timestamp(idx_ts)
                if ts.tzinfo is None:
                    ts = ts.tz_localize(NY_TZ_NAME)
                dt_u = ts.tz_convert("UTC").to_pydatetime()
                if not (win_start <= dt_u <= win_end):
                    continue
                est = float(row["EPS Estimate"]) if pd.notna(row.get("EPS Estimate")) else None
                act = float(row["Reported EPS"]) if pd.notna(row.get("Reported EPS")) else None
                surp = float(row["Surprise(%)"]) if pd.notna(row.get("Surprise(%)")) else None
                out.append((tk, dt_u, est, act, surp))
        except Exception as exc:
            logger.debug("Earnings fetch skipped for %s: %s", tk, exc)
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(_pull_one, tk) for tk in UNDERLYING_STOCK_INFO]
        for f in concurrent.futures.as_completed(futs):
            for tk, dt_u, est, act, surp in f.result():
                meta = UNDERLYING_STOCK_INFO[tk]
                bsym = meta["bstock"]
                est_s = f"EPS ${est:.2f}" if est is not None else "待定"
                act_s = f"EPS ${act:.2f}" if act is not None else "尚未公布"
                if act is not None and surp is not None:
                    if surp >= 2.0:
                        v_zh, v_cls = f"🔥 財報優於預期 ({surp:+.1f}%)", "badge-green"
                    elif surp <= -2.0:
                        v_zh, v_cls = f"⚠️ 財報低於預期 ({surp:+.1f}%)", "badge-red"
                    else:
                        v_zh, v_cls = f"⚖️ 符合市場預期 ({surp:+.1f}%)", "badge-amber"
                elif act is not None:
                    v_zh, v_cls = "✅ 已公布財報", "badge-blue"
                else:
                    v_zh, v_cls = "⏳ 待盤後/盤前揭曉", "badge-slate"

                ci = CalendarItem(
                    event_id=f"EARN_{tk}_{int(dt_u.timestamp())}",
                    event_utc=dt_u,
                    category="earnings",
                    importance=3 if bsym in ("NVDAB", "MUB", "TSLAB", "GOOGLB", "AMDB") else 2,
                    title_zh=f"{meta['name_zh']} ({bsym}) 季度財報發布",
                    title_en=f"{tk} Quarterly Earnings Release",
                    previous_str="—",
                    forecast_str=est_s,
                    actual_str=act_s,
                    verdict_zh=v_zh,
                    verdict_cls=v_cls,
                    triggers_blackout=True,
                    related_symbol=bsym,
                    what_is_it=f"{meta['name_zh']}（{meta['sector_zh']}）每季公布營收、每股盈餘 (EPS) 與下一季財測指引。",
                    impact_guide="美股科技巨頭財報公布瞬間常出現 ±8%～18% 盤後跳空，並直接連動那斯達克 (QQQB) 與 AI 概念幣種情緒。",
                    quant_rule=f"防跳空保護：財報發布前 {int(EARNINGS_BEFORE_HOURS)} 小時至後 {int(EARNINGS_AFTER_HOURS)} 小時，系統自動禁止 {bsym} 開新多單。",
                )
                items.append(ci)
                if dt_u - pre_delta <= now_utc <= dt_u + post_delta:
                    active_blackout[bsym] = ci

    return items, active_blackout


# ==============================================================================
# 3. Full-Month Chinese Macro & Market Structure Calendar Engine
# ==============================================================================

# Pattern-based Traditional Chinese translator + meta-guide for US Economic Indicators
ECON_TRANSLATION_RULES: List[Tuple[re.Pattern[str], str, str, str, str, str]] = [
    # (regex, title_zh, category, polarity, what_is_it, impact_guide)
    # polarity: "INFLATION" (higher = hawkish/bearish risk), "GROWTH" (higher = strong economy),
    #           "UNEMP" (higher = weak labor/dovish), "RATE" (higher = hawkish), "NEUTRAL"
    (
        re.compile(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", re.I),
        "聯準會 (FOMC) 利率決議",
        "fed", "RATE",
        "美國聯準會決定基準聯邦基金利率區間，是全球資金成本與流動性的最高總開關。",
        "降息或釋放鴿派點陣圖 → 美元走弱，利多比特幣、黃金與美股科技股；升息或鷹派延後降息 → 短線劇烈震盪偏空。",
    ),
    (
        re.compile(r"FOMC Press Conference|Fed Chair|Warsh Speaks|Powell Speaks", re.I),
        "聯準會主席記者會／談話",
        "fed", "NEUTRAL",
        "聯準會主席親自說明對未來通膨、就業與升降息路徑的最新態度，市場往往在談話與問答環節出現劇烈反轉。",
        "談話強調「通膨受控、關注就業」偏鴿利多；若強調「不急於降息、通膨黏著或升息選項」則美債殖利率彈升、壓抑風險資產。",
    ),
    (
        re.compile(r"FOMC Member .* Speaks|Fed Vice Chair|Fed .* Speaks", re.I),
        "聯準會官員公開談話",
        "fed", "NEUTRAL",
        "聯準會理事或地區聯準銀行總裁就利率路徑、通膨與經濟前景發表公開演說（紐約聯準總裁 Williams 與副主席具永久投票權）。",
        "若官員口風轉鷹（強調通膨黏著、延後降息或支持升息）→ 推升美元與美債殖利率、壓抑幣圈與黃金；若口風轉鴿 → 利多風險資產。",
    ),
    (
        re.compile(r"FOMC Minutes|Meeting Minutes", re.I),
        "聯準會 FOMC 會議紀要公布",
        "fed", "NEUTRAL",
        "揭露三週前利率決策會議內部委員們的多空辯論細節與政策傾向。",
        "若紀要顯示多數委員支持放寬貨幣政策，利好科技股與幣圈；若內部擔憂通膨反彈則短線偏鷹。",
    ),
    (
        re.compile(r"Beige Book", re.I),
        "聯準會褐皮書經濟報告 (Beige Book)",
        "fed", "NEUTRAL",
        "聯準會 12 家地區分行在利率決策前 2 週彙整的企業物價、就業與消費景氣報告。",
        "若內容強調通膨黏著或薪資升溫 → 偏鷹壓抑 BTC；若強調景氣放緩或物價降溫 → 偏鴿支撐風險資產。",
    ),
    (
        re.compile(r"Jackson Hole|Monetary Policy Report|Testifies|Testimony", re.I),
        "聯準會重磅國會聽證／傑克遜霍爾年會談話",
        "fed", "NEUTRAL",
        "聯準會主席或核心高層在國會聽證或全球央行年會發表關鍵政策定調，常成為整季行情轉折點。",
        "談話若暗示轉向寬鬆或停止緊縮 → 美元跳水、BTC 強彈；若堅持抗通膨高利率 → 壓抑風險資產。",
    ),
    (
        re.compile(r"Trump|White House|Treasury Secretary|Bessent|Tariff|SEC Chair", re.I),
        "美國重要政經人物談話／政策公告",
        "fed", "NEUTRAL",
        "美國總統、財長、白宮或監管高層就關稅、財政、加密監管或聯準會政策發表重要聲明。",
        "若涉及加徵關稅或監管收緊 → 推升通膨預期與避險美元（偏空 BTC）；若釋放減稅／監管友善／降息施壓訊號 → 短線易急拉。",
    ),
    (
        re.compile(r"10-Year Note Auction|30-Year Bond Auction", re.I),
        "美國 10Y／30Y 長天期公債標售",
        "macro", "RATE",
        "觀察華爾街與外國機構對美債的實際承接意願（得標殖利率 vs 發行前水準與投標倍數）。",
        "標售需求疲弱（尾差大）→ 推升長端殖利率、抽乾流動性（偏空 BTC）；標售強勁 → 殖利率回落（偏多 BTC）。",
    ),
    (
        re.compile(r"\bECB\b|Lagarde|\bBOJ\b|Bank of Japan|\bUeda\b", re.I),
        "全球主要央行利率決策／總裁談話（ECB／BOJ）",
        "fed", "NEUTRAL",
        "歐洲央行 (ECB) 或日本央行 (BOJ) 利率決議與談話；特別是日銀升息可能引發日圓套利平倉 (Carry Trade Unwind)。",
        "BOJ 意外偏鷹升息 → 易引發全球風險資產短線連鎖拋售（利空 BTC）；ECB/BOJ 偏鴿寬鬆 → 挹注全球流動性（偏多 BTC）。",
    ),
    (
        re.compile(r"Core CPI.*(y/y|YoY)|Core Inflation Rate YoY", re.I),
        "美國核心 CPI 通膨年增率（不含食品能源）",
        "macro", "INFLATION",
        "扣除波動大的食品與能源後之消費者物價年增率，是聯準會評估真實通膨黏著度的關鍵指標。",
        "高於預期 → 降息預期降溫、美元與美債殖利率急升，短線利空幣圈與美股；低於預期 → 通膨降溫，強力利多風險資產！",
    ),
    (
        re.compile(r"Core CPI.*(m/m|MoM)|Core Inflation Rate MoM", re.I),
        "美國核心 CPI 通膨月增率",
        "macro", "INFLATION",
        "衡量近一個月美國核心物價環比漲幅，對短期通膨轉折最敏感。",
        "月增率若 ≥0.3% 且高於預期屬偏熱（短空）；若 ≤0.2% 且低於預期代表通膨受控（利多美股、黃金與加密貨幣）。",
    ),
    (
        re.compile(r"\bCPI\b.*(y/y|YoY)|Inflation Rate YoY|Consumer Price Index YoY", re.I),
        "美國 CPI 消費者物價指數年增率",
        "macro", "INFLATION",
        "衡量美國一般家庭購買商品與服務價格的年度通膨率，每月最受華爾街矚目的通膨成績單。",
        "高於預期 → 市場擔憂高利率維持更久（短空）；低於預期 → 資金湧入科技股與比特幣（利多）。",
    ),
    (
        re.compile(r"\bCPI\b.*(m/m|MoM)|Inflation Rate MoM|Consumer Price Index", re.I),
        "美國 CPI 消費者物價指數月增率",
        "macro", "INFLATION",
        "衡量美國整體物價單月變動幅度（含油價與食品價格影響）。",
        "高於預期推升美元、壓抑風險資產；低於預期有助風險偏好開啟 (Risk-On)。",
    ),
    (
        re.compile(r"Core PCE.*(y/y|YoY)", re.I),
        "美國核心 PCE 物價指數年增率（聯準會最愛通膨指標）",
        "macro", "INFLATION",
        "聯準會官方設定 2% 通膨目標所直接採用的個人消費支出核心物價年增率。",
        "低於預期 → 強化聯準會寬鬆底氣（利多美股、黃金、幣圈）；高於預期 → 殖利率走高（偏空）。",
    ),
    (
        re.compile(r"Core PCE|PCE Price Index", re.I),
        "美國核心 PCE 個人消費支出物價月增率",
        "macro", "INFLATION",
        "反映消費者實際替代行為後的單月核心通膨變化。",
        "低於預期代表通膨壓力緩解（偏多）；高於預期代表通膨頑固（偏空）。",
    ),
    (
        re.compile(r"Non-?Farm Payrolls|Non Farm Payrolls|\bNFP\b|Non-?Farm Employment", re.I),
        "美國非農就業新增人數 (NFP)",
        "macro", "GROWTH",
        "每月第一個週五公布，統計美國非農業部門新增就業人口，是美國景氣冷熱的頭號指標。",
        "溫和成長為「金髮女孩經濟」（最利多美股與幣圈）；過熱會壓抑降息預期，若意外大幅轉負則引發衰退避險恐慌（利多黃金、短空股市）。",
    ),
    (
        re.compile(r"Unemployment Rate", re.I),
        "美國失業率",
        "macro", "UNEMP",
        "與非農同刻公布，衡量美國勞動力市場閒置與衰退風險（薩姆規則觀察指標）。",
        "小幅上升或符合預期有利聯準會維持寬鬆；若急升超預期會觸發經濟衰退擔憂，若意外驟降則偏鷹派。",
    ),
    (
        re.compile(r"Average Hourly Earnings", re.I),
        "美國平均每小時薪資增速",
        "macro", "INFLATION",
        "衡量薪資通膨螺旋壓力，決定服務業通膨能否順利降溫。",
        "高於預期 → 薪資通膨偏熱（偏鷹短空）；低於預期 → 通膨降溫順暢（偏鴿利多）。",
    ),
    (
        re.compile(r"Initial Jobless Claims|Unemployment Claims", re.I),
        "美國當週初領失業救濟金人數",
        "macro", "UNEMP",
        "每週四公布的高頻就業體檢表，第一時間反映企業裁員潮是否升溫。",
        "維持 20～23 萬人屬就業穩健；若飆破 25 萬且大幅高於預期，市場將交易景氣放緩與降息預期。",
    ),
    (
        re.compile(r"Continuing Jobless Claims", re.I),
        "美國續領失業救濟金人數",
        "macro", "UNEMP",
        "反映失業者重新找到工作的難易度。",
        "持續攀升代表勞動市場降溫，有助壓低美債殖利率。",
    ),
    (
        re.compile(r"ADP.*Employment", re.I),
        "美國 ADP「小非農」民間就業人數",
        "macro", "GROWTH",
        "民間薪資機構統計之私部門新增就業，常作為週五官方非農數據的前哨站。",
        "溫和符合預期最穩；極端爆冷或過熱會引發盤前波動。",
    ),
    (
        re.compile(r"JOLTS Job Openings", re.I),
        "美國 JOLTS 職位空缺數",
        "macro", "GROWTH",
        "聯準會高度重視的企業徵才需求指標，反映每名失業者對應多少職缺。",
        "職缺大幅高於預期代表勞動市場過熱（偏鷹）；溫和回落有利通膨降溫。",
    ),
    (
        re.compile(r"Core PPI", re.I),
        "美國核心 PPI 生產者物價指數",
        "macro", "INFLATION",
        "衡量出廠端批發成本（不含食品能源），領先消費者 CPI 通膨約 1～2 個月。",
        "高於預期預警上游成本漲價（短空）；低於預期代表供應鏈通膨舒緩（利多）。",
    ),
    (
        re.compile(r"\bPPI\b|Producer Price", re.I),
        "美國 PPI 生產者物價指數",
        "macro", "INFLATION",
        "衡量企業生產端原物料與批發價格變動，並直接提供核心 PCE 部分細項。",
        "低於預期有利債市與科技股反彈；高於預期短線壓抑估值。",
    ),
    (
        re.compile(r"ISM Manufacturing PMI", re.I),
        "美國 ISM 製造業採購經理人指數 (PMI)",
        "macro", "GROWTH",
        "每月月初第一個重磅景氣指標，50 為製造業擴張與萎縮榮枯線。",
        "站上 50 溫和擴張利好美股週期與科技硬體股；若跌破 47 且大幅低於預期易引發避險情緒。",
    ),
    (
        re.compile(r"ISM (Services|Non-Manufacturing|N-Mfg) PMI", re.I),
        "美國 ISM 服務業採購經理人指數 (PMI)",
        "macro", "GROWTH",
        "服務業佔美國 GDP 逾七成，此指標直接決定美國經濟是否軟著陸（50 為榮枯線）。",
        "維持 51～55 代表美國內需韌性強勁；若價格分項過熱則須留意外溢通膨壓力。",
    ),
    (
        re.compile(r"S&P Global.*PMI|Flash.*PMI", re.I),
        "美國標普全球 PMI 景氣初值／終值",
        "macro", "GROWTH",
        "調查跨國與中大型民間企業訂單與產出動能的領先景氣指標。",
        "高於 50 代表商業活動擴張；大幅不及預期時美元與美債殖利率通常回落。",
    ),
    (
        re.compile(r"\bGDP\b", re.I),
        "美國實質 GDP 經濟成長率（季增年率）",
        "macro", "GROWTH",
        "衡量美國整體經濟產出成長速度的總成績單。",
        "維持 2%～3% 穩健成長最利好風險資產；負成長或嚴重失速會觸發避險防禦 (Risk-Off)。",
    ),
    (
        re.compile(r"Core Retail Sales", re.I),
        "美國核心零售銷售月增率（恐怖數據）",
        "macro", "GROWTH",
        "扣除汽車後之全美實體與電商消費力道；因常引發匯市與股市劇烈波動，華爾街俗稱「恐怖數據」。",
        "穩健正成長消除衰退疑慮（利多美股）；大幅衰退代表消費熄火（短空股市、利多黃金）。",
    ),
    (
        re.compile(r"Retail Sales", re.I),
        "美國零售銷售月增率（恐怖數據）",
        "macro", "GROWTH",
        "直接反映佔美國經濟 70% 的民間消費動能強弱。",
        "優於預期支撐企業獲利前景；若過熱伴隨高通膨則美債殖利率易短線跳升。",
    ),
    (
        re.compile(r"Michigan Consumer Sentiment|UoM Consumer Sentiment|U Mich Sentiment", re.I),
        "美國密西根大學消費者信心指數",
        "macro", "GROWTH",
        "調查美國民眾對個人財務、景氣前景與未來 1 年／5 年通膨預期的關鍵報告。",
        "信心回升且通膨預期下滑最利多股市與幣圈；若消費者通膨預期跳升則偏利空。",
    ),
    (
        re.compile(r"CB Consumer Confidence|Consumer Confidence", re.I),
        "美國經濟諮商局消費者信心指數",
        "macro", "GROWTH",
        "聚焦家庭對就業市場現況與未來半年收入預期的信心調查。",
        "高於預期代表內需與就業體感穩健；驟降則預警消費縮手。",
    ),
    (
        re.compile(r"Durable Goods", re.I),
        "美國耐久財訂單月增率",
        "macro", "GROWTH",
        "衡量企業對飛機、機械、電腦晶片等三年以上壽命設備的資本支出意願。",
        "優於預期利好工業與半導體設備股；大幅萎縮反映企業投資趨守。",
    ),
    (
        re.compile(r"Existing Home Sales|New Home Sales|Pending Home Sales", re.I),
        "美國成屋／新屋銷售數據",
        "macro", "GROWTH",
        "衡量高房貸利率環境下美國房地產成交景氣與家庭換屋需求。",
        "回溫代表實體經濟消化利率能力佳；持續探底則強化降息呼聲。",
    ),
    (
        re.compile(r"Building Permits|Housing Starts", re.I),
        "美國營建許可／新屋開工數",
        "macro", "GROWTH",
        "房市與營建供應鏈的領先指標，反映建商對未來房市景氣看法。",
        "溫和成長利好內需景氣評估。",
    ),
    (
        re.compile(r"Crude Oil Inventories|EIA Crude", re.I),
        "美國 EIA 原油庫存變動",
        "macro", "NEUTRAL",
        "每週公布美國商業原油庫存增減，直接影響西德州原油 (WTI) 與通膨預期（總經評分佔 ±1 分）。",
        "庫存大減推升油價（若油價過熱會扣總經分數）；庫存增加壓抑油價，有助緩解通膨壓力。",
    ),
]


def _translate_and_enrich_usd_event(title_en: str, indicator_en: str = "") -> Tuple[str, str, str, str, str]:
    """Return (title_zh, category, polarity, what_is_it, impact_guide)."""
    combined = f"{title_en} {indicator_en}".strip()
    for pat, t_zh, cat, pol, what, guide in ECON_TRANSLATION_RULES:
        if pat.search(combined):
            if t_zh == "聯準會官員公開談話":
                m_who = re.search(r"(?:FOMC Member|Fed Vice Chair|Fed)\s+([A-Za-z-]+)\s+Speaks", combined, re.I)
                if m_who:
                    who = m_who.group(1).strip()
                    role_note = "（紐約聯準總裁・永久票委）" if who.lower() == "williams" else (
                        "（聯準會理事・永久票委）" if who.lower() in ("bowman", "waller", "jefferson", "barr", "cook") else ""
                    )
                    t_zh = f"聯準會官員 {who} 談話{role_note}"
            elif t_zh == "聯準會主席記者會／談話":
                if re.search(r"Warsh", combined, re.I):
                    t_zh = "聯準會主席 Warsh 記者會／談話"
                elif re.search(r"Powell", combined, re.I):
                    t_zh = "聯準會主席 Powell 記者會／談話"
            return t_zh, cat, pol, what, guide
    return (
        f"美國經濟指標：{title_en}",
        "macro",
        "NEUTRAL",
        "美國官方或權威機構定期發布之宏觀經濟統計數據。",
        "實際公布值若與市場預期落差過大，將牽動美元指數與美債殖利率短線波動。",
    )


def _fmt_econ_val(val: Any, unit: Optional[str], scale: Optional[str]) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, str):
        return val.strip()
    try:
        fv = float(val)
        sc = (scale or "").strip()
        un = (unit or "").strip()
        if abs(fv - round(fv)) < 1e-6 and abs(fv) >= 10:
            num_s = f"{int(round(fv)):,}"
        else:
            num_s = f"{fv:,.2f}".rstrip("0").rstrip(".")
        return f"{num_s}{sc}{un}"
    except Exception:
        return str(val)


def _parse_numeric_prefix(s: str) -> Optional[float]:
    if not s:
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s.replace(",", ""))
    return float(m.group(0)) if m else None


def _assess_macro_structural_level(
    title_en: str,
    title_zh: str,
    polarity: str,
    val_num: Optional[float],
    raw_str: str = "",
) -> Tuple[str, str]:
    """
    Evaluate whether a macro indicator's ABSOLUTE level sits in a structurally extreme/restrictive zone
    (Layer 2 of "短線預期差 × 結構絕對位階"). Strictly guards `%` thresholds with `has_pct` so counts
    (e.g. 215K Jobless Claims) or index levels (e.g. 315.2) are never misclassified.
    """
    if val_num is None or "%" not in (raw_str or ""):
        return ("NORMAL", "")
    combo = f"{title_en} {title_zh}"
    if polarity == "INFLATION":
        is_mom = bool(re.search(r"m/m|MoM|月增", combo, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo, re.I))
        is_wage = bool(re.search(r"Hourly Earnings|薪資", combo, re.I))
        if is_mom:
            if val_num >= 0.30:
                return ("HIGH_RESTRICTIVE", "單月年化≥3.6%偏熱高位")
        elif is_wage:
            if val_num >= 4.0:
                return ("HIGH_RESTRICTIVE", "薪資通膨高位≥4.0%")
        else:
            if val_num >= 3.0:
                return ("HIGH_RESTRICTIVE", "遠高於Fed 2%目標的通膨高位")
    elif polarity == "RATE":
        if val_num >= 4.0:
            return ("HIGH_RESTRICTIVE", "高利率緊縮區≥4.0%")
    elif polarity == "UNEMP" and not re.search(r"Claims|申請失業", combo, re.I):
        if val_num <= 4.0:
            return ("TIGHT_LABOR", "低失業偏緊區≤4.0%")
        if val_num >= 4.8:
            return ("RECESSION_STRESS", "衰退警戒高失業區≥4.8%")
    elif polarity == "GROWTH" and re.search(r"\bGDP\b|國內生產", combo, re.I):
        if val_num < 0.0:
            return ("CONTRACTION", "負成長衰退警戒")
        if val_num >= 3.0:
            return ("HOT_GROWTH", "高增速過熱區≥3.0%")
    return ("NORMAL", "")


def _compute_macro_verdict(
    actual_str: str,
    forecast_str: str,
    previous_str: str,
    polarity: str,
    event_utc: datetime,
    now_utc: datetime,
    title_en: str = "",
    title_zh: str = "",
) -> Tuple[str, str]:
    act_v = _parse_numeric_prefix(actual_str)
    fc_v = _parse_numeric_prefix(forecast_str)
    prev_v = _parse_numeric_prefix(previous_str)

    if act_v is None:
        if event_utc > now_utc:
            return ("⏳ 待公布", "badge-slate")
        return ("📌 已發布／談話事件", "badge-blue")

    ref_v = fc_v if fc_v is not None else prev_v
    ref_lbl = "預期" if fc_v is not None else "前值"
    if ref_v is None:
        return (f"已公布：{actual_str}", "badge-blue")

    struct_code, _ = _assess_macro_structural_level(title_en, title_zh, polarity, act_v, actual_str)
    diff = act_v - ref_v
    tol = max(0.02, abs(ref_v) * 0.015)
    if abs(diff) <= tol:
        if polarity == "INFLATION" and struct_code == "HIGH_RESTRICTIVE":
            return (f"⚠️ 符合{ref_lbl}・但仍在通膨高位（難轉鴿・僅防短線洗盤，中線仍偏緊）", "badge-amber")
        if polarity == "RATE" and struct_code == "HIGH_RESTRICTIVE":
            return (f"⚠️ 符合{ref_lbl}・維持高利率緊縮（高資金成本壓力仍在）", "badge-amber")
        if polarity == "UNEMP" and struct_code == "TIGHT_LABOR":
            return (f"⚖️ 符合{ref_lbl}・就業仍在低失業偏緊區（支撐 Fed 鷹派立場）", "badge-amber")
        if polarity == "UNEMP" and struct_code == "RECESSION_STRESS":
            return (f"🚨 符合{ref_lbl}・但失業處衰退警戒高位（黃金避險／防幣股殺估值）", "badge-red")
        return (f"⚖️ 符合{ref_lbl}", "badge-amber")

    if polarity == "INFLATION":
        if diff > 0:
            if struct_code == "HIGH_RESTRICTIVE":
                return (f"🚨 高於{ref_lbl}＋通膨高位惡化（強化緊縮・幣股與黃金雙承壓）", "badge-red")
            return (f"⚠️ 高於{ref_lbl}（通膨偏熱・幣股短空／黃金看實質利率）", "badge-red")
        if struct_code == "HIGH_RESTRICTIVE":
            return (f"⚡ 低於{ref_lbl}（短線利空出盡反抽・但絕對值仍在高位，非結構轉多）", "badge-cyan")
        return (f"✅ 低於{ref_lbl}（通膨降溫・降息預期利多幣股與黃金）", "badge-green")
    if polarity == "UNEMP":
        if diff > 0:
            if struct_code == "TIGHT_LABOR":
                return (f"📉 高於{ref_lbl}（邊際鬆動・但仍處低失業偏緊區，難立刻大幅降息）", "badge-amber")
            if struct_code == "RECESSION_STRESS":
                return (f"🚨 高於{ref_lbl}＋高失業衰退警戒（黃金避險利多・幣股防衰退重挫）", "badge-red")
            return (f"📉 高於{ref_lbl}（就業降溫・利多黃金降息避險／幣股觀望）", "badge-amber")
        return (f"📈 低於{ref_lbl}（就業強勁・幣股韌性／實質利率壓抑黃金）", "badge-blue")
    if polarity == "RATE":
        if diff > 0:
            return (f"⚠️ 高於{ref_lbl}（偏鷹緊縮・壓抑幣股與零息黃金）", "badge-red")
        if struct_code == "HIGH_RESTRICTIVE":
            return (f"✅ 低於{ref_lbl}（邊際轉鴿反彈・但絕對利率仍在高檔，看後續路徑）", "badge-cyan")
        return (f"✅ 低於{ref_lbl}（偏鴿寬鬆・幣股與黃金雙重順風）", "badge-green")
    if polarity == "GROWTH":
        if act_v < 0 <= ref_v:
            return (f"🚨 意外轉負（衰退警戒・幣股短空／黃金避險利多）", "badge-red")
        if diff > 0:
            if struct_code == "HOT_GROWTH":
                return (f"📈 優於{ref_lbl}・景氣過熱高位（美股韌性但恐延後降息・壓抑黃金與高估值幣）", "badge-amber")
            return (f"📈 優於{ref_lbl}（景氣強勁・利多美股幣圈／資金棄金入股）", "badge-green")
        return (f"📉 低於{ref_lbl}（景氣放緩・降息與避險預期支撐黃金）", "badge-amber")

    return (f"高於{ref_lbl}" if diff > 0 else f"低於{ref_lbl}", "badge-blue")


def _build_structural_market_events(center_utc: datetime) -> List[CalendarItem]:
    """
    Generate deterministic institutional desk calendar events across [month-1, month, month+1]:
    1) Quadruple Witching (美股四巫日: 3rd Friday of Mar/Jun/Sep/Dec, 16:00 ET)
    2) Crypto BTC/ETH Monthly Options Expiry (Deribit 月度期權大交割: Last Friday of every month, 08:00 UTC / 16:00 UTC+8)
    3) Major NYSE / Nasdaq Holidays & Early Closes (美股休市與提前收盤日 — critical for Binance bStocks liquidity!)
    """
    out: List[CalendarItem] = []
    seen_ym = set()
    for offset_days in (-28, 0, 28, 56):
        d = (center_utc + timedelta(days=offset_days)).date()
        ym = (d.year, d.month)
        if ym in seen_ym:
            continue
        seen_ym.add(ym)
        yr, mo = ym

        # Find all Fridays in (yr, mo)
        first_day = dt.date(yr, mo, 1)
        next_mo = dt.date(yr + 1, 1, 1) if mo == 12 else dt.date(yr, mo + 1, 1)
        fridays: List[dt.date] = []
        cur = first_day
        while cur < next_mo:
            if cur.weekday() == 4:
                fridays.append(cur)
            cur += dt.timedelta(days=1)

        # 1) Quadruple Witching (Mar, Jun, Sep, Dec 3rd Friday @ 20:00/21:00 UTC)
        if mo in (3, 6, 9, 12) and len(fridays) >= 3:
            qw_date = fridays[2]
            qw_ts = pd.Timestamp(f"{qw_date.isoformat()} 16:00:00", tz=NY_TZ_NAME).tz_convert("UTC").to_pydatetime()
            out.append(CalendarItem(
                event_id=f"MKT_QW_{qw_date.isoformat()}",
                event_utc=qw_ts,
                category="market",
                importance=3,
                title_zh="⚡ 美股「四巫日」季度期權期貨大結算",
                title_en="US Quadruple Witching Derivatives Expiration",
                previous_str="—",
                forecast_str="季度大規模換倉",
                actual_str="定時結算",
                verdict_zh="⚡ 尾盤爆量高波動窗口",
                verdict_cls="badge-amber",
                triggers_blackout=False,
                related_symbol="QQQB / 美股池",
                what_is_it="每年 3、6、9、12 月第三個週五，美股指數期貨、指數選擇權、個股期貨與個股選擇權四大衍生品同時到期結算。",
                impact_guide="美股收盤前最後一小時（台灣時間凌晨 03:00～05:00）成交量通常暴增 2～3 倍，易出現莊家釘價與結算後方向突破。",
                quant_rule="系統僅在收盤確認後進場，不追逐盤中結算假插針；既有持倉維持 2.5x ATR 止損保護。",
            ))

        # 2) Deribit Monthly BTC / ETH Options Expiry (Last Friday of every month @ 08:00 UTC = 16:00 UTC+8)
        if fridays:
            exp_date = fridays[-1]
            exp_ts = datetime(exp_date.year, exp_date.month, exp_date.day, 8, 0, tzinfo=UTC_TZ)
            is_qtr = mo in (3, 6, 9, 12)
            lbl_q = "季度＋月度" if is_qtr else "月度"
            out.append(CalendarItem(
                event_id=f"MKT_DERIBIT_{exp_date.isoformat()}",
                event_utc=exp_ts,
                category="market",
                importance=3 if is_qtr else 2,
                title_zh=f"🪙 幣圈 BTC／ETH {lbl_q}選擇權大交割 (16:00)",
                title_en=f"Crypto {lbl_q} Options Expiry (08:00 UTC)",
                previous_str="—",
                forecast_str="最大痛點磁吸解鎖",
                actual_str="16:00 交割",
                verdict_zh="🪙 交割後易出新趨勢",
                verdict_cls="badge-amber",
                triggers_blackout=False,
                related_symbol="BTC / ETH / SOL",
                what_is_it="全球最大加密期權市場每月最後一個週五下午 4 點（台灣時間）結算數十億至上百億美元的 BTC 與 ETH 選擇權部位。",
                impact_guide="交割前 24 小時價格常受「最大痛點 (Max Pain)」壓制震盪；下午 4 點交割完成、做市商解除對沖後，常走出真正單邊趨勢。",
                quant_rule="下午 16:00 恰為 4H K 線收盤整點，系統會自動依收盤確認與信心分數篩選交割後的真突破訊號。",
            ))

    # 3) Key NYSE / Nasdaq Market Holidays & Early Closes (2026 Q4 – 2027)
    us_holidays = [
        ("2026-11-26", "🏛️ 美股感恩節休市（全日休市）", "Thanksgiving Day (NYSE Closed)"),
        ("2026-12-24", "🏛️ 平安夜美股提前 3 小時收盤（02:00 收盤）", "Christmas Eve (NYSE Early Close 13:00 ET)"),
        ("2026-12-25", "🏛️ 聖誕節美股休市（全日休市・留意 bStocks 點差）", "Christmas Day (NYSE Closed)"),
        ("2027-01-01", "🏛️ 元旦新年美股休市（全日休市・留意 bStocks 點差）", "New Year's Day (NYSE Closed)"),
        ("2027-01-18", "🏛️ 馬丁路德金恩紀念日美股休市", "MLK Jr. Day (NYSE Closed)"),
        ("2027-02-15", "🏛️ 華盛頓誕辰（總統日）美股休市", "Presidents' Day (NYSE Closed)"),
        ("2027-03-26", "🏛️ 耶穌受難日美股休市", "Good Friday (NYSE Closed)"),
    ]
    for d_iso, zh_t, en_t in us_holidays:
        h_ts = pd.Timestamp(f"{d_iso} 09:30:00", tz=NY_TZ_NAME).tz_convert("UTC").to_pydatetime()
        if abs((h_ts - center_utc).days) <= 60:
            out.append(CalendarItem(
                event_id=f"MKT_HOL_{d_iso}",
                event_utc=h_ts,
                category="market",
                importance=2,
                title_zh=zh_t,
                title_en=en_t,
                previous_str="—",
                forecast_str="底層美股休市",
                actual_str="休市保護",
                verdict_zh="🏛️ 造市流動性偏薄",
                verdict_cls="badge-slate",
                triggers_blackout=False,
                related_symbol="bStocks 美股現貨",
                what_is_it="紐約證交所與那斯達克官方休市日；幣安 bStocks 雖仍可 24/7 買賣，但造市商無法在美股現貨市場即時對沖。",
                impact_guide="休市期間美股現貨代幣成交量通常降至平日 15%～25%，買賣點差略微擴大，加密貨幣亦常呈現低量盤整。",
                quant_rule="休市當日美股現貨建議不追低量假突破，等待下一個美股正常開盤日放量確認。",
            ))

    return out


def fetch_full_chinese_calendar(
    session: requests.Session,
    now_utc: datetime,
    high_risk_pattern: re.Pattern[str],
    fallback_events: List[Dict[str, str]],
    stock_earnings_items: Optional[List[CalendarItem]] = None,
) -> List[CalendarItem]:
    """
    Build a unified, deduplicated, 100% Traditional Chinese interactive financial calendar spanning
    ~[-14 days, +42 days] around `now_utc`, combining:
      1. TradingView Economic Calendar API (primary: has `actual`, `forecast`, `previous`, full month range!)
      2. ForexFactory thisweek feed (secondary supplement)
      3. Built-in fallback USD high-impact calendar (offline guarantee)
      4. US Core Tech Stock Earnings (`NVDA`, `MU`, `TSLA`, `GOOGL`, `AMD`, `TSM`, `AAPL`, `MSFT`)
      5. Market Structure Dates (Quadruple Witching, Crypto Monthly Options Expiry, NYSE Holidays)
    """
    start_dt = (now_utc - timedelta(days=14)).replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = (now_utc + timedelta(days=45)).replace(hour=23, minute=59, second=59, microsecond=0)

    macro_items: List[CalendarItem] = []
    seen_buckets: Dict[Tuple[str, int], CalendarItem] = {}

    vip_kw_pat = re.compile(
        r"Beige Book|Jackson Hole|Testifies|Testimony|Monetary Policy Report|"
        r"Trump|White House|Treasury Secretary|Bessent|Tariff|SEC Chair|"
        r"10-Year Note Auction|30-Year Bond Auction|ECB|Lagarde|BOJ|Bank of Japan|Ueda|"
        r"Fed .*Speaks|FOMC Member|FOMC Minutes",
        re.I,
    )

    # 1) Primary: TradingView US Economic Calendar (includes actual, forecast, previous across entire month!)
    try:
        tv_url = (
            "https://economic-calendar.tradingview.com/events"
            f"?from={start_dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
            f"&to={end_dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')}&countries=US"
        )
        resp = session.get(
            tv_url,
            headers={
                "Origin": "https://www.tradingview.com",
                "Referer": "https://www.tradingview.com/",
            },
            timeout=12,
        )
        if resp.status_code == 200:
            payload = resp.json()
            for row in payload.get("result", []) or []:
                raw_imp = int(row.get("importance", -1))
                title_en = str(row.get("title") or "").strip()
                ind_en = str(row.get("indicator") or "").strip()
                combo_en = f"{title_en} {ind_en}"
                is_kw = bool(high_risk_pattern.search(combo_en))
                is_vip = bool(vip_kw_pat.search(combo_en))
                if raw_imp < 0 and not (is_kw or is_vip):
                    continue
                date_s = str(row.get("date") or "")
                try:
                    ev_utc = datetime.fromisoformat(date_s.replace("Z", "+00:00")).astimezone(UTC_TZ)
                except Exception:
                    continue

                t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, ind_en)
                # Keep only recognized meaningful indicators or high-importance events (filters out obscure 3m/6m bill auctions)
                if raw_imp == 0 and t_zh.startswith("美國經濟指標：") and not (is_kw or is_vip):
                    continue

                unit = row.get("unit")
                scale = row.get("scale")
                prev_s = _fmt_econ_val(row.get("previous"), unit, scale)
                fc_s = _fmt_econ_val(row.get("forecast"), unit, scale)
                act_s = _fmt_econ_val(row.get("actual"), unit, scale)

                is_red_blackout = (raw_imp >= 1 and is_kw) or (cat == "fed" and raw_imp >= 1) or (
                    bool(re.search(r"\b(CPI|Core CPI|Non-?Farm|NFP|FOMC|Core PCE|ISM|Retail Sales|GDP|PPI)\b", f"{title_en} {ind_en}", re.I))
                )
                imp_level = 3 if (raw_imp >= 1 or is_red_blackout) else 2
                v_zh, v_cls = _compute_macro_verdict(act_s, fc_s, prev_s, pol, ev_utc, now_utc, title_en=title_en, title_zh=t_zh)
                q_rule = (
                    "🚨 自動鎖倉熔斷事件：公布前 2 小時至公布後 1 小時，全系統自動暫停開新單；既有持倉之 2.5x ATR 止損單照常保護。"
                    if is_red_blackout
                    else "一般觀察事件：不觸發強制鎖倉，系統依 4H 收盤確認與總經分數正常濾網。"
                )

                # Deduplicate identical translated title within same 10-minute bucket
                bkey = (t_zh, int(ev_utc.timestamp()) // 600)
                existing = seen_buckets.get(bkey)
                ci = CalendarItem(
                    event_id=f"TV_{row.get('id') or int(ev_utc.timestamp())}",
                    event_utc=ev_utc,
                    category=cat,
                    importance=imp_level,
                    title_zh=t_zh,
                    title_en=title_en,
                    previous_str=prev_s or "—",
                    forecast_str=fc_s or "—",
                    actual_str=act_s or ("尚未公布" if ev_utc > now_utc else "—"),
                    verdict_zh=v_zh,
                    verdict_cls=v_cls,
                    triggers_blackout=is_red_blackout,
                    related_symbol="全市場 (USD)",
                    what_is_it=what,
                    impact_guide=guide,
                    quant_rule=q_rule,
                )
                if existing is None or (ci.actual_str not in ("—", "尚未公布") and existing.actual_str in ("—", "尚未公布")):
                    seen_buckets[bkey] = ci
    except Exception as exc:
        logger.warning("TradingView calendar fetch warning: %s", exc)

    # 2) Secondary supplement: ForexFactory thisweek JSON
    try:
        resp_ff = session.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=10)
        if resp_ff.status_code == 200 and isinstance(resp_ff.json(), list):
            for item in resp_ff.json():
                if str(item.get("country", "")).upper() != "USD":
                    continue
                title_en = str(item.get("title", "")).strip()
                impact = str(item.get("impact", "")).strip()
                is_high = impact.lower() == "high"
                is_med = impact.lower() == "medium"
                is_kw = bool(high_risk_pattern.search(title_en))
                is_fed_chair = bool(re.search(r"Fed Chair|Warsh|Powell|FOMC Press Conference", title_en, re.I))
                is_fed_speech = is_fed_chair or bool(re.search(r"FOMC Member .* Speaks|Fed Vice Chair|Fed .* Speaks", title_en, re.I))
                if not (is_high or is_med or is_kw or is_fed_speech):
                    continue
                try:
                    ev_utc = datetime.fromisoformat(str(item.get("date", "")).replace("Z", "+00:00")).astimezone(UTC_TZ)
                except Exception:
                    continue
                t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, "")
                bkey = (t_zh, int(ev_utc.timestamp()) // 600)
                if bkey in seen_buckets:
                    # Fill missing forecast/previous if TV omitted it
                    ex = seen_buckets[bkey]
                    if ex.forecast_str == "—" and item.get("forecast"):
                        ex.forecast_str = str(item["forecast"])
                    if ex.previous_str == "—" and item.get("previous"):
                        ex.previous_str = str(item["previous"])
                    if is_high or is_fed_chair:
                        ex.triggers_blackout = True
                        ex.importance = 3
                    continue

                is_red = is_high or is_fed_chair or (is_kw and impact.lower() != "low")
                is_senior_fed = is_fed_chair or bool(re.search(r"\b(Williams|Vice Chair|Jefferson|Waller|Bowman)\b", title_en, re.I))
                imp_lvl = 3 if (is_red or is_senior_fed) else 2
                prev_s = str(item.get("previous") or "").strip()
                fc_s = str(item.get("forecast") or "").strip()
                v_zh, v_cls = _compute_macro_verdict("", fc_s, prev_s, pol, ev_utc, now_utc, title_en=title_en, title_zh=t_zh)
                seen_buckets[bkey] = CalendarItem(
                    event_id=f"FF_{int(ev_utc.timestamp())}_{len(seen_buckets)}",
                    event_utc=ev_utc,
                    category=cat,
                    importance=imp_lvl,
                    title_zh=t_zh,
                    title_en=title_en,
                    previous_str=prev_s or "—",
                    forecast_str=fc_s or "—",
                    actual_str="尚未公布" if ev_utc > now_utc else "已發布",
                    verdict_zh=v_zh,
                    verdict_cls=v_cls,
                    triggers_blackout=is_red,
                    related_symbol="全市場 (USD)",
                    what_is_it=what,
                    impact_guide=guide,
                    quant_rule=(
                        "🚨 自動鎖倉熔斷事件：公布前 2 小時至公布後 1 小時，全系統自動暫停開新單。"
                        if is_red else (
                            "🎙️ 聯準會重要談話觀察：談話後每小時排程自動抓取 Fed 官方演說/新聞解讀鷹鴿立場並更新戰情室。"
                            if is_fed_speech else "重要觀察數據：留意短線美元與美債殖利率波動。"
                        )
                    ),
                )
    except Exception as exc:
        logger.debug("ForexFactory supplement skipped: %s", exc)

    # 3) Fallback safety net if live feeds both failed
    if not seen_buckets:
        for fb in fallback_events:
            try:
                ev_utc = datetime.fromisoformat(fb["utc"].replace("Z", "+00:00")).astimezone(UTC_TZ)
            except Exception:
                continue
            if not (start_dt <= ev_utc <= end_dt):
                continue
            title_en = fb["title"]
            t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, "")
            bkey = (t_zh, int(ev_utc.timestamp()) // 600)
            seen_buckets[bkey] = CalendarItem(
                event_id=f"FB_{int(ev_utc.timestamp())}",
                event_utc=ev_utc,
                category=cat,
                importance=3,
                title_zh=t_zh,
                title_en=title_en,
                previous_str="—",
                forecast_str="—",
                actual_str="尚未公布" if ev_utc > now_utc else "已發布",
                verdict_zh="⏳ 待公布" if ev_utc > now_utc else "📌 已發布",
                verdict_cls="badge-slate",
                triggers_blackout=True,
                related_symbol="全市場 (USD)",
                what_is_it=what,
                impact_guide=guide,
                quant_rule="🚨 自動鎖倉熔斷事件：公布前 2 小時至公布後 1 小時，全系統自動暫停開新單。",
            )

    macro_items.extend(seen_buckets.values())
    if stock_earnings_items:
        macro_items.extend(stock_earnings_items)
    macro_items.extend(_build_structural_market_events(now_utc))

    macro_items.sort(key=lambda x: (x.event_utc, -x.importance))
    return macro_items


# ==============================================================================
# 4. Chinese UI Localization Helpers & Interactive Calendar / Encyclopedia HTML
# ==============================================================================

def regime_zh_short(regime: str) -> str:
    if regime == "RISK_ON":
        return "風險開啟（偏多）"
    if regime == "RISK_OFF":
        return "避險防禦（偏空）"
    if regime == "GOLD_BULL":
        return "黃金多頭順風（禁逆勢空）"
    if regime == "GOLD_BEAR":
        return "黃金空頭壓制（禁逆勢多）"
    if regime == "GOLD_NEUTRAL":
        return "黃金中性雙向（含預期鈍化）"
    return "中性震盪（雙向）"


def strategy_zh_name(strategy: str) -> str:
    if strategy == "A_Donchian":
        return "唐奇安突破(20)"
    if strategy == "B_RightPullback":
        return "右側均線回踩(21)"
    if strategy == "C_VolSqueeze":
        return "低波布林壓縮起爆"
    if strategy == "H_DC20_SQZ":
        return "COMEX有效盤突破(20)+蓄力防追高雙引擎"
    if strategy == "D_BB_TrendPB":
        return "順勢布林外軌深回踩"
    if strategy == "D_EMA50_DeepPB":
        return "順勢 EMA50 深回踩"
    if strategy == "D_GoldFloorBounce":
        return "黃金地板超賣觸下軌快多(0.48R)"
    if strategy == "E_LeadInflect":
        return "領先拐點前瞻(EMA21+跨資產斜率)"
    if strategy == "E_MacroChain":
        return "大局因果鏈前瞻(油價→通膨→就業→美債×美元×位階)"
    if strategy == "WATCH_ONLY":
        return "大盤風向觀察"
    return strategy


def action_zh_label(action: str, direction_hint: str = "") -> str:
    if action == "LONG":
        return "新單做多"
    if action == "SHORT":
        return "新單做空"
    if action == "HOLDING":
        d_zh = "做多" if direction_hint == "LONG" else ("做空" if direction_hint == "SHORT" else "")
        return f"持倉續抱 · {d_zh}" if d_zh else "持倉續抱"
    if action == "WATCH_ONLY":
        return "大盤觀察"
    return "空手觀望"


def translate_reason_zh(reason: str) -> str:
    """Translate internal signal/ledger reason codes into crystal-clear Traditional Chinese."""
    if not reason:
        return "無觸發訊號，持續觀望"
    suffix_tags: List[str] = []
    if "CONF_C_HALF_RISK" in reason:
        suffix_tags.append("⚠️C級信心降半倉")
    if "THIN_BOOK_HALF_RISK" in reason:
        suffix_tags.append("⚠️薄盤口降半倉")
    if "OVERLAP_WITH_MAIN" in reason:
        suffix_tags.append("⚠️與主帳本同向重疊(實盤勿重複加碼)")
    suffix_zh = ("｜" + " · ".join(suffix_tags)) if suffix_tags else ""

    base = reason
    if "EARNINGS_BLACKOUT" in reason:
        base = "🏢 個股財報防跳空熔斷中（財報前 12H ～ 後 4H 暫停開新多單）"
    elif "GOLD_WEEKEND_COMEX_CLOSED" in reason:
        base = "🏛️ 週末 COMEX 黃金期貨休市死魚盤保護（過濾假壓縮與低量雜訊，既有持倉止損照常運作）"
    elif "WEEKEND_LOW_LIQ" in reason:
        base = "🏛️ 週末美股休市低流動性保護（暫停開新單，既有持倉止損照常運作）"
    elif "VIX_EXTREME_PANIC" in reason:
        base = "🚨 華爾街 VIX 恐慌指數飆破 28，暫停美股現貨追多"
    elif "SPOT_LONG_ONLY_NO_SHORT" in reason:
        base = "💵 現貨僅做多保護（目前為空頭跌破訊號，現貨空手抱 USDT 避險）"
    elif "INTRADAY_SL_SETTLED" in reason:
        base = "🛡️ 盤中已觸發移動止損自動結算，等待下一根 4H 收盤重新評估"
    elif "STALE_4H_BAR_PATROL_ONLY" in reason:
        base = "⏱️ 已過 4H 收盤 45 分鐘開倉時效窗（每小時巡檢僅負責止損，不追舊價補單）"
    elif "INTRABAR_SL_ALREADY_BREACHED" in reason:
        base = "🛡️ 盤中價格已跌破初始止損位，系統自動取消失效訊號不追單"
    elif "MAX_SAME_DIR_CAP" in reason:
        base = "⚖️ 同方向持倉已達風控上限，優先保留最高信心分數標的"
    elif "MAX_PORTFOLIO_LEVERAGE_CAP" in reason:
        base = "💵 帳戶可用本金／總槓桿已達風控上限，暫停新增部位"
    elif "EVENT_BLACKOUT" in reason:
        base = "🚨 重大美元經濟數據熔斷期（前 2H ～ 後 1H），暫停開新單"
    elif "MACRO_CHAIN_TOP_SHORT_UNLOCK" in reason:
        base = "🧭 5環大局因果鏈觸發高位築頂提前放空解鎖"
    elif "MACRO_CHAIN_BOTTOM_LONG_UNLOCK" in reason:
        base = "🧭 5環大局因果鏈觸發低位築底提前做多解鎖"
    elif "BEAR_FLOOR_BOUNCE_LONG_UNLOCK" in reason:
        base = "🟢 底部極端超賣快打多單解鎖（BTC低位≤25%·RSI≤32·0.80R快收）"
    elif "NO_ENTRY_TRIGGER" in reason:
        base = "⏸️ 尚未出現突破或回踩確認訊號，空手耐心等待"
    elif "FUNDING_CROWDED_LONG" in reason:
        base = "🔥 多方資金費率過熱擁擠（≥+0.05%/8H），防追高暫不進場做多"
    elif "FUNDING_CROWDED_SHORT" in reason:
        base = "❄️ 空方資金費率過度擁擠（≤-0.03%/8H），防軋空暫不進場做空"
    elif "GOLD_MACRO_BEAR_NO_LONG" in reason:
        base = "🥇 黃金專屬雷達處於「強美元／實質利率空頭壓制期」，自動攔截接刀多單"
    elif "GOLD_MACRO_BULL_NO_SHORT" in reason:
        base = "🥇 黃金專屬雷達處於「實質利率下行／避險多頭順風期」，自動攔截逆勢空單"
    elif "MACRO_RISK_OFF_NO_LONG" in reason:
        base = "🛡️ 華爾街總經處於「避險防禦期」，自動攔截做多訊號保護本金"
    elif "MACRO_RISK_ON_NO_SHORT" in reason:
        base = "🚀 華爾街總經處於「風險開啟期」，自動攔截逆勢做空訊號"
    elif "GOLD_TACTICAL_STALL_TP" in reason:
        base = "🐟 黃金戰術空單收割：急跌浮盈後橫盤 4 根止跌，防央行買盤 V 轉自動平倉鎖利"
    elif "CHOP_STALL_TAKE_PROFIT" in reason:
        base = "🐟 震盪收割檔：浮盈衝高後橫盤 6 根推不動，趁帳面獲利自動平倉落袋"
    elif "DYNAMIC_CLIMAX_TP2" in reason or "INTRADAY_DYNAMIC_CLIMAX_TP2" in reason:
        base = "🎯 觸發動態極值高潮止盈（100% 限價全平落袋）"
    elif "CHANDELIER_2.5ATR_TRAIL_STOP" in reason or "DYNAMIC_TRAIL_STOP" in reason:
        base = "觸發動態追蹤止損自動結算"
    elif "CHANDELIER_2.5ATR_CLOSE_BREACH" in reason or "DYNAMIC_CLOSE_BREACH" in reason:
        base = "4H 收盤跌破／突破最新動態追蹤止損線自動結算"
    elif "INTRADAY_2.5ATR_TRAIL_STOP" in reason or "INTRADAY_DYNAMIC_TRAIL_STOP" in reason:
        base = "盤中每小時巡檢觸及動態移動止損即時結算"
    elif "H_DC20_SQZ_LONG" in reason:
        base = "黃金 COMEX 有效盤突破／真蓄力起爆（未達過熱極值、非長上影誘多且順 EMA100 做多）"
    elif "H_DC20_SQZ_SHORT" in reason:
        base = "黃金 COMEX 有效盤破位／真蓄力破位（未達超賣極值、避開前低支撐牆且順 EMA100 做空）"
    elif "A_Donchian_LONG" in reason:
        base = "突破前 20 根高點且站上 EMA100 長期均線（順勢做多）"
    elif "A_Donchian_SHORT" in reason:
        base = "跌破前 20 根低點且低於 EMA100 長期均線（順勢做空）"
    elif "B_RightPullback_LONG" in reason:
        base = "多頭回踩 EMA21 支撐不破並收陽線確認轉強（右側做多）"
    elif "B_RightPullback_SHORT" in reason:
        base = "空頭反彈觸及 EMA21 壓力不過並收陰線確認轉弱（右側做空）"
    elif "C_VolSqueeze_LONG" in reason:
        base = "布林通道極度壓縮蓄力後放量向上突破上軌（起爆做多）"
    elif "C_VolSqueeze_SHORT" in reason:
        base = "布林通道極度壓縮蓄力後向下跌破下軌（起爆做空）"
    elif "D_BB_TrendPB_LONG" in reason:
        base = "順大勢(EMA50>EMA100)深回踩布林下軌並站回 EMA50 確認收陽（震盪高勝率低接做多）"
    elif "D_BB_TrendPB_SHORT" in reason:
        base = "順大勢(EMA50<EMA100)反彈觸布林上軌並收於 EMA50 下方確認收陰（震盪高空不追跌）"
    elif "D_EMA50_DeepPB_LONG" in reason:
        base = "順大勢(EMA50>EMA100)深回踩 EMA50 強收陽確認（震盪低接做多）"
    elif "D_EMA50_DeepPB_SHORT" in reason:
        base = "順大勢(EMA50<EMA100)反彈觸 EMA50 強收陰確認（震盪高空不追跌）"
    elif "D_GoldFloorBounce_LONG" in reason:
        base = "黃金熊市末期底部超賣強陽反彈快多（0.48R戰術收割）"
    else:
        return reason
    return base + suffix_zh


def explain_macro_component_zh(ticker: str, close_val: float, ma20_val: float, roc5_pct: float, score: float) -> Tuple[str, str]:
    """Return (one_line_status_zh, meta_guide_zh) for each Wall Street macro card."""
    above = close_val > ma20_val
    if ticker == "NQ=F":
        st = "站上月線・科技股多頭領漲" if score > 0 else ("跌破均線・科技股承壓轉弱" if score < 0 else "均線附近拉鋸整理")
        gd = "那斯達克 100 期貨代表華爾街科技股風險偏好（權重最高 ±3 分）：上漲且站上 20/50 日均線時，對比特幣與美股現貨是最大順風。"
        return st, gd
    if ticker == "DX-Y.NYB":
        st = "美元走弱・資金流向風險資產" if score > 0 else ("美元強勢吸血・壓抑幣圈與非美資產" if score < 0 else "美元橫盤中性")
        gd = "美元指數 (權重 ±2 分) 與加密貨幣／黃金呈反向關係：美元跌破 20 日均線代表全球流動性寬鬆（加分）；美元急升代表資金回流避險（扣分）。"
        return st, gd
    if ticker == "^TNX":
        st = "殖利率回落・估值壓力減輕" if score > 0 else ("殖利率攀升・無風險利率壓抑估值" if score < 0 else "殖利率持平震盪")
        gd = "美國 10 年期公債殖利率 (權重 ±2 分) 是全球資產定價之錨：殖利率下行有利高成長科技股、黃金與比特幣（加分）；突破均線創高則壓抑估值（扣分）。"
        return st, gd
    if ticker == "CL=F":
        if score <= -1.0:
            st = "油價急漲過熱・輸入型通膨警戒"
        elif score < 0:
            st = ("油價崩跌・景氣需求衰退疑慮" if roc5_pct < -5 else "油價偏高・溫和通膨壓力")
        else:
            st = "油價溫和偏低・通膨環境友善"
        gd = "西德州原油 (權重 -1～+1 分) 反映能源通膨與實體需求：溫和回落最利於聯準會降息（+1 分）；短期暴漲 >5% 引發通膨擔憂或暴跌 >15% 暗示衰退皆會扣分。"
        return st, gd
    return ("觀察中", "")


def merge_live_speeches_into_calendar(
    calendar_items: List[CalendarItem],
    radar: Optional[SpatiotemporalRadarSnapshot],
    now_utc: datetime,
) -> List[CalendarItem]:
    """Merge live Fed Chair/Governor/FOMC speech headlines into the unified calendar."""
    out = list(calendar_items)
    fs = getattr(radar, "fed_speak", None) if radar is not None else None
    if fs is None or not getattr(fs, "items", None):
        return out

    existing_fed = [it for it in out if it.category == "fed"]
    for idx, fi in enumerate(fs.items[:6]):
        # Deduplicate against existing calendar speech items within +-2 hours & similar speaker/title
        sp_low = (fi.speaker or "").lower()
        t_low = (fi.title or "").lower()[:24]
        is_dup = False
        for ex in existing_fed:
            dt_s = abs((ex.event_utc - fi.published_utc).total_seconds())
            ex_blob = f"{ex.title_zh} {ex.title_en}".lower()
            if dt_s <= 7200 and ((sp_low and sp_low.split()[-1] in ex_blob) or (t_low and t_low[:12] in ex_blob)):
                is_dup = True
                break
        if is_dup:
            continue

        tag_zh = _tag_fed_headline_zh(fi.title)
        tone_score = float(fi.tone_score)
        if tone_score >= 0.75:
            imp_lvl = 3
            guide = "已偵測為偏鷹談話：強化高利率與升息預期，推升美元與美債殖利率，對 BTC 箱頂做空有利、壓抑反彈。"
        elif tone_score <= -0.75:
            imp_lvl = 3
            guide = "已偵測為偏鴿談話：舒緩緊縮壓力，壓低美債殖利率與美元，有利 BTC 空頭回補與箱底支撐。"
        else:
            imp_lvl = 2
            guide = "談話立場相對中性，市場回歸既有利率路徑與技術箱體結構。"

        ci = CalendarItem(
            event_id=f"FEDSPEAK_{int(fi.published_utc.timestamp())}_{idx}",
            event_utc=fi.published_utc,
            category="fed",
            importance=imp_lvl,
            title_zh=f"🎙️ {fi.speaker}（{tag_zh}）：{fi.title[:72]}",
            title_en=fi.title,
            previous_str="—",
            forecast_str="鷹鴿語氣監測",
            actual_str=fi.tone_label_zh,
            verdict_zh=f"{fi.tone_label_zh} ({tone_score:+.1f})",
            verdict_cls=fi.tone_cls,
            triggers_blackout=False,
            related_symbol="BTC / 聯準會談話",
            what_is_it=f"來源：{fi.source}（{fi.published_tw_str} UTC+8）。系統每小時自動抓取聯準會官網演說、聲明與華爾街快訊並評定鷹鴿分數。",
            impact_guide=guide,
            quant_rule="談話語氣已即時納入「前瞻預期偏向鎖（Fed 官員談話語氣）」權重計算。",
        )
        out.append(ci)
        existing_fed.append(ci)

    out.sort(key=lambda x: (x.event_utc, -x.importance))
    return out


def build_event_scenario_analysis(
    it: CalendarItem,
    now_utc: datetime,
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
) -> Dict[str, str]:
    """Build explicit pre-event forecast + Bullish / In-Line / Bearish BTC scenario analysis for every calendar item."""
    combo = f"{it.title_en} {it.title_zh}"
    fc_s = (it.forecast_str or "—").strip()
    prev_s = (it.previous_str or "—").strip()
    act_s = (it.actual_str or "—").strip()
    fc_has = fc_s not in ("", "—", "待定", "鷹鴿語氣監測")
    is_released = act_s not in ("", "—", "尚未公布") and it.event_utc <= now_utc

    fc_num = _parse_numeric_prefix(fc_s)
    prev_num = _parse_numeric_prefix(prev_s)
    oil_px = float(radar.wti_oil_usd) if radar is not None else None
    dxy_px = float(radar.dxy_close) if radar is not None else None
    r10 = float(radar.us10y_real_yield) if radar is not None else None
    fw = getattr(radar, "fed_watch", None) if radar is not None else None
    fs = getattr(radar, "fed_speak", None) if radar is not None else None
    btc_pos = float(radar.btc_pos120 * 100.0) if radar is not None else None

    ctx_tag = ""
    if radar is not None:
        bits = [f"DXY {dxy_px:.1f}", f"10Y實質 {r10:.2f}%"]
        if btc_pos is not None:
            bits.append(f"BTC位階 {btc_pos:.0f}%")
        ctx_tag = f"（現況：{'｜'.join(bits)}）"

    # Classify event kind
    if it.event_id.startswith("FEDSPEAK_") or (
        it.category == "fed" and not re.search(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", combo, re.I)
    ):
        ev_kind = "FED_SPEECH"
    elif re.search(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", combo, re.I):
        ev_kind = "FOMC_RATE"
    elif re.search(r"Core PCE|PCE Price|Core CPI|\bCPI\b|Inflation Rate|Core PPI|\bPPI\b|Average Hourly Earnings", combo, re.I):
        ev_kind = "INFLATION"
    elif re.search(r"Unemployment Rate|Jobless Claims|Initial Jobless|Continuing Jobless", combo, re.I):
        ev_kind = "UNEMP"
    elif re.search(r"Non-?Farm|\bNFP\b|ADP.*Employment|JOLTS", combo, re.I):
        ev_kind = "NFP"
    elif re.search(r"Crude Oil|EIA Crude", combo, re.I):
        ev_kind = "OIL"
    elif it.category == "earnings":
        ev_kind = "EARNINGS"
    elif it.category == "market":
        ev_kind = "MARKET"
    elif re.search(r"Auction", combo, re.I):
        ev_kind = "AUCTION"
    elif re.search(r"\bGDP\b|Retail Sales|ISM|PMI|Consumer Sentiment|Consumer Confidence|Durable Goods|Home Sales|Building Permits|Housing Starts", combo, re.I):
        ev_kind = "GROWTH"
    else:
        ev_kind = "GENERIC"

    pre_badge = "⏳ 盤前預判"
    pre_cls = "badge-amber"
    pre_text = ""
    bull_cond = f"優於預期"
    bull_text = ""
    neu_cond = f"符合預期"
    neu_text = ""
    bear_cond = f"不及預期"
    bear_text = ""

    if ev_kind == "INFLATION":
        is_mom = bool(re.search(r"m/m|MoM|月增", combo, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo, re.I))
        high_infl = (fc_num is not None and "%" in fc_s and ((fc_num >= 0.30) if is_mom else (fc_num >= 3.0)))
        infl_est = compute_inflation_event_preestimate(it.title_zh, it.title_en, fc_s, prev_s, radar=radar)
        if is_released:
            pre_badge = "📌 已公布解讀"
            pre_cls = it.verdict_cls
            pre_text = f"實際 {act_s}（預期 {fc_s} / 前值 {prev_s}）→ {it.verdict_zh}。{ctx_tag}"
        elif infl_est is not None:
            pre_badge = infl_est["lean_lbl"].split("（")[0]
            pre_cls = infl_est["lean_cls"]
            pre_text = f"油價×核心CPI 模型預估落點 {infl_est['range_str']}（市場預期 {fc_s} / 前值 {prev_s}）。{infl_est['verdict_zh']}"
        else:
            oil_note = f"目前 WTI 油價 ${oil_px:.1f}（{'高位推升通膨黏性，須防爆表' if oil_px >= 78 else '暫無失控能源外溢'}）。" if oil_px is not None else ""
            if fc_num is not None and prev_num is not None and fc_num > prev_num + 0.01:
                pre_badge, pre_cls = "🔴 預期升溫偏空", "badge-red"
                pre_text = f"市場預期 {fc_s} 較前值 {prev_s} 墊高，公布前易先炒緊縮預期；{oil_note}"
            elif fc_num is not None and prev_num is not None and fc_num < prev_num - 0.01:
                pre_badge, pre_cls = "🟢 預期降溫偏溫和", "badge-green"
                pre_text = f"市場預期 {fc_s} 較前值 {prev_s} 回落，但須確認是否仍處高通膨區；{oil_note}"
            else:
                pre_badge, pre_cls = "🟡 關注預期差", "badge-amber"
                pre_text = f"預期 {fc_s}（前值 {prev_s}），通膨數據直接牽動 Fed 升降息定價；{oil_note}"

        bull_cond = f"< {fc_s}" if fc_has else "低於預期"
        neu_cond = f"= {fc_s}" if fc_has else "符合預期"
        bear_cond = f"> {fc_s}" if fc_has else "高於預期"
        if high_infl:
            bull_text = "短線「沒爆表」引發空頭回補急彈，但絕對值仍高於 Fed 2% 目標，非中線轉多；BTC 反彈到箱頂仍防壓制。"
            neu_text = f"符合預期但絕對值 {fc_s} 仍處通膨高位，高利率壓力仍在；公布瞬間易上下插針，維持偏空警戒。"
            bear_text = "高位通膨再惡化！強化升息預期、推升 DXY 與實質利率，BTC 易破箱底加速下探，嚴禁接刀。"
        else:
            bull_text = "通膨確認降溫 → 壓低美債殖利率與 DXY，強化降息預期，對 BTC 屬明確利多（留意箱底支撐與突破）。"
            neu_text = "預期多已提前消化，短線防雙向掃止損插針，回歸動態箱體結構操作。"
            bear_text = "通膨黏性超預期 → 強化偏鷹升息定價，抽乾市場流動性，BTC 承壓回測甚至跌破箱底。"

    elif ev_kind == "FOMC_RATE":
        if is_released:
            pre_badge, pre_cls = "📌 已公布解讀", it.verdict_cls
            pre_text = f"利率結果 {act_s}（預期 {fc_s}）→ {it.verdict_zh}。{ctx_tag}"
        elif fw is not None:
            if fw.next_hike_prob_pct >= 50:
                pre_badge, pre_cls = f"🔴 市場押注升息 {fw.next_hike_prob_pct:.0f}%", "badge-red"
            elif fw.next_cut_prob_pct >= 50:
                pre_badge, pre_cls = f"🟢 市場押注降息 {fw.next_cut_prob_pct:.0f}%", "badge-green"
            else:
                pre_badge, pre_cls = "🟡 市場觀望按兵不動", "badge-amber"
            pre_text = f"CME FedWatch 定價：{fw.label_zh}（半年累計 {fw.six_m_hikes_priced:+.2f} 碼）；重點在於主席記者會與點陣圖是否比預期更鷹。"
        else:
            pre_badge, pre_cls = "🔴 最高級別決策", "badge-red"
            pre_text = f"聯準會利率決議（預期 {fc_s} / 前值 {prev_s}），前 2H～後 1H 系統強制鎖倉防極端插針。"
        bull_cond = "意外降息／點陣圖轉鴿"
        bull_text = "流動性預期大轉向 → DXY 與殖利率急跳水，BTC 強勢突破箱頂開啟大魚多單。"
        neu_cond = "按兵不動＋中性聲明"
        neu_text = "記者會 Q&A 極易反轉掃單，待 4H 收盤確認方向後再跟隨，不賭數據瞬間。"
        bear_cond = "升息／更鷹派點陣圖"
        bear_text = "資金成本飆升壓抑風險資產估值，BTC 易跌破箱底走單邊空頭，順勢空單長抱。"

    elif ev_kind == "FED_SPEECH":
        if is_released:
            pre_badge = it.verdict_zh
            pre_cls = it.verdict_cls
            pre_text = f"談話已捕捉並量化立場：{it.verdict_zh}；{it.impact_guide}"
        elif fs is not None:
            if fs.stance_score >= 0.4:
                pre_badge, pre_cls = "🔴 預判偏鷹風險高", "badge-red"
                pre_text = f"近期聯準會整體語氣偏鷹（{fs.stance_score:+.2f}，鷹 {fs.hawk_hits} / 鴿 {fs.dove_hits}）" + (f"，搭配 CME {fw.label_zh}" if fw else "") + "；高機率延續抗通膨鷹派基調。"
            elif fs.stance_score <= -0.4:
                pre_badge, pre_cls = "🟢 預判偏鴿機率高", "badge-green"
                pre_text = f"近期聯準會整體語氣偏鴿（{fs.stance_score:+.2f}，鷹 {fs.hawk_hits} / 鴿 {fs.dove_hits}），有望安撫市場情緒。"
            else:
                pre_badge, pre_cls = "🟡 語氣中性觀察", "badge-amber"
                pre_text = f"近期官員談話分歧中性（{fs.stance_score:+.2f}），重點關注是否首度鬆口通膨降溫或暗示升息。"
        else:
            pre_badge, pre_cls = "🎙️ 談話風向觀察", "badge-amber"
            pre_text = "重要人物／官員公開發言，常在公布前帶動利率預期搶跑，留意 BTC 箱緣假突破。"
        bull_cond = "釋放鴿派／淡化升息"
        bull_text = "降息預期回溫、壓低美債殖利率，BTC 易於箱底止跌並引發空頭回補急拉。"
        neu_cond = "重申依賴數據"
        neu_text = "無新政策訊號，BTC 維持原本動態箱體區間震盪，等待下一項硬數據。"
        bear_cond = "強調抗通膨／偏鷹"
        bear_text = "推升 DXY 與殖利率，對 BTC 箱頂構成強壓甚至促發破底，配合前瞻偏空鎖箱頂卡位。"

    elif ev_kind in ("NFP", "UNEMP"):
        is_claims = bool(re.search(r"Claims|申請失業", combo, re.I))
        is_unemp = ev_kind == "UNEMP" and not is_claims
        if is_released:
            pre_badge, pre_cls = "📌 已公布解讀", it.verdict_cls
            pre_text = f"實際 {act_s}（預期 {fc_s} / 前值 {prev_s}）→ {it.verdict_zh}。"
        elif radar is not None:
            pre_badge, pre_cls = (
                ("🟡 就業偏緊撐鷹派", "badge-amber") if radar.unrate_pct <= 4.1
                else ("🟢 就業放緩利鴿派", "badge-cyan")
            )
            pre_text = f"目前失業率 {radar.unrate_pct:.1f}%、近 3 月非農均增 {radar.nfp_3m_avg_k:.0f}K；預期 {fc_s}（前值 {prev_s}）。就業過熱反而讓 Fed 更有底氣偏鷹！"
        else:
            pre_badge, pre_cls = "🟡 就業關鍵數據", "badge-amber"
            pre_text = f"市場預期 {fc_s}（前值 {prev_s}），直接決定聯準會能否轉鴿。"

        if is_unemp:
            bull_cond = f"略高於 {fc_s}（溫和鬆動）" if fc_has else "溫和小升"
            bull_text = "勞動市場溫和降溫、緩解薪資通膨壓力 → 美債殖利率回落，BTC 短線偏利多。"
            neu_cond = f"= {fc_s}" if fc_has else "符合預期"
            neu_text = "利率定價變動不大，防瞬間插針後回到箱體結構與 Fed 語氣主導。"
            bear_cond = "驟降過熱 或 飆高衰退"
            bear_text = "失業驟降→強化升息鷹派（壓抑 BTC）；失業失控飆高→引發衰退避險拋售（短空 BTC）。"
        elif is_claims:
            bull_cond = f"> {fc_s}（微升降溫）" if fc_has else "高於預期"
            bull_text = "裁員緩步增加暗示就業降溫，有利舒緩高利率壓力，短線溫和偏多 BTC。"
            neu_cond = f"= {fc_s}" if fc_has else "符合預期"
            neu_text = "高頻例行數據符合預期，對大趨勢影響有限，依箱體位階操作。"
            bear_cond = f"< {fc_s}（過熱強勁）" if fc_has else "低於預期"
            bear_text = "就業過強代表經濟扛得住高息，支撐 Fed 維持偏鷹立場，略壓抑 BTC 反彈。"
        else:
            bull_cond = "溫和符合～略低預期"
            bull_text = "「不太熱又不衰退」的軟著陸區間 → 殖利率下滑、降低升息壓力，利多 BTC。"
            neu_cond = f"= {fc_s}" if fc_has else "符合預期"
            neu_text = "符合預期通常先雙向洗盤掃槓桿，接著回歸原大魚／前瞻預期方向。"
            bear_cond = "大幅過熱 或 意外負成長"
            bear_text = "遠超預期逼升美債殖利率（偏空 BTC）；大幅負成長恐慌賣出風險資產（短空 BTC）。"

    elif ev_kind == "GROWTH":
        if is_released:
            pre_badge, pre_cls = "📌 已公布解讀", it.verdict_cls
            pre_text = f"實際 {act_s}（預期 {fc_s} / 前值 {prev_s}）→ {it.verdict_zh}。"
        elif fc_num is not None and prev_num is not None:
            if fc_num > prev_num * 1.01 + 0.05:
                pre_badge, pre_cls = "🟡 預期景氣回溫", "badge-cyan"
                pre_text = f"預期 {fc_s} 優於前值 {prev_s}，若同時伴隨物價分項偏熱須防殖利率彈升。"
            elif fc_num < prev_num * 0.99 - 0.05:
                pre_badge, pre_cls = "🟡 預期動能放緩", "badge-amber"
                pre_text = f"預期 {fc_s} 低於前值 {prev_s}，留意是否加重景氣降溫或降息預期。"
            else:
                pre_badge, pre_cls = "⚪ 預期與前值持平", "badge-slate"
                pre_text = f"預期 {fc_s}（前值 {prev_s}），觀察實際值是否出現明顯預期差。"
        else:
            pre_badge, pre_cls = "🟡 總經景氣觀察", "badge-amber"
            pre_text = f"預期 {fc_s}（前值 {prev_s}），重點看對軟著陸與美債殖利率的牽動。"
        bull_cond = f"溫和優於 {fc_s}" if fc_has else "溫和優於預期"
        bull_text = "消除衰退疑慮且不至於過熱逼鷹，支撐美股與 BTC 風險偏好。"
        neu_cond = f"= {fc_s}" if fc_has else "符合預期"
        neu_text = "對總經結構影響溫和，BTC 延續動態箱體邊緣交易邏輯。"
        bear_cond = "大幅不及預期（失速）"
        bear_text = "引發需求萎縮與避險情緒升溫，資金轉往美元現金，BTC 短線承壓。"

    elif ev_kind == "OIL":
        oil_lvl = f"${oil_px:.1f}" if oil_px is not None else "目前水位"
        pre_badge, pre_cls = ("🔴 高油價通膨警戒" if (oil_px and oil_px >= 80) else "🟡 關注油價傳導"), ("badge-red" if (oil_px and oil_px >= 80) else "badge-amber")
        pre_text = f"WTI 原油現處 {oil_lvl}，庫存數據直接影響未來 1～2 月 CPI 通膨預期與 Fed 態度。"
        bull_cond = "庫存大增（壓低油價）"
        bull_text = "壓抑能源通膨預期 → 美債殖利率回落，間接利多 BTC。"
        neu_cond = "符合預期"
        neu_text = "油價橫盤區間內波動，對 BTC 方向影響中性。"
        bear_cond = "庫存大減（推升油價）"
        bear_text = "油價急升推高通膨黏性，強化偏鷹定價並扣總經分數，壓抑 BTC。"

    elif ev_kind == "AUCTION":
        pre_badge, pre_cls = "🟡 債市流動性指標", "badge-amber"
        pre_text = f"長端美債標售檢驗全球資金承接力；目前 10Y 實質利率 {r10:.2f}%。" if r10 is not None else "長端美債標售檢驗全球資金承接力。"
        bull_cond = "標售強勁（殖利率回落）"
        bull_text = "買氣踴躍壓低美債殖利率，紓緩 BTC 估值地心引力，偏短多。"
        neu_cond = "標售平穩"
        neu_text = "債市無意外波動，對 BTC 影響有限。"
        bear_cond = "標售流拍/尾差偏大"
        bear_text = "殖利率急飆抽乾風險資金，BTC 易遭同步拋售壓回。"

    elif ev_kind == "EARNINGS":
        sym = it.related_symbol or "科技巨頭"
        pre_badge, pre_cls = "🏢 科技股連動 BTC", "badge-cyan"
        pre_text = f"{sym} 財報直接牽動那斯達克 (NQ100) 與 AI 科技風險情緒（預期 {fc_s}），間接外溢至 BTC。"
        bull_cond = "EPS＋財測雙優於預期"
        bull_text = "帶動美股科技股大漲、開啟 Risk-On 情緒，順風拉抬 BTC。"
        neu_cond = "符合預期"
        neu_text = "留意高位「利多出盡」回吐，BTC 維持原本總經與箱體結構。"
        bear_cond = "EPS 或財測不如預期"
        bear_text = "科技股盤後重挫引發風險偏好收縮，BTC 常跟跌測支撐。"

    elif ev_kind == "MARKET":
        pre_badge, pre_cls = "⚡ 結構流動性窗口", "badge-amber"
        pre_text = "非經濟數據事件，但結算對沖解鎖或美股休市會顯著改變 BTC 的流動性與假突破機率。"
        bull_cond = "交割完成後放量突破"
        bull_text = "最大痛點磁吸解除，若收盤放量站上箱頂且總經配合，有望啟動真趨勢。"
        neu_cond = "交割前／休市期間"
        neu_text = "盤口薄、易釘價或假突破；系統對聖誕／元旦休市自動暫停開新單。"
        bear_cond = "結算尾盤爆量跌破"
        bear_text = "若順應偏鷹總經跌破箱底，往往確認真破位加速，切忌逆勢接刀。"

    else:
        if is_released:
            pre_badge, pre_cls = "📌 已公布解讀", it.verdict_cls
            pre_text = f"實際 {act_s}（預期 {fc_s} / 前值 {prev_s}）→ {it.verdict_zh}。"
        else:
            pre_badge, pre_cls = "📊 關注預期差", "badge-slate"
            pre_text = f"市場預期 {fc_s}（前值 {prev_s}），重點觀察是否大幅偏離預期並牽動 DXY 與美債殖利率。"
        bull_cond = f"結果偏鴿／風險友善"
        bull_text = it.impact_guide or "若壓低美元與殖利率，對 BTC 偏短多。"
        neu_cond = f"符合預期（{fc_s}）" if fc_has else "符合市場預期"
        neu_text = "市場提前消化，短線防插針洗盤，回歸 BTC 動態箱體規則操作。"
        bear_cond = f"結果偏鷹／避險升溫"
        bear_text = "若推升美元指數與美債殖利率，BTC 易承壓回測箱體下緣。"

    return {
        "preBadge": pre_badge,
        "preCls": pre_cls,
        "preText": pre_text,
        "bullCond": bull_cond,
        "bullText": bull_text,
        "neuCond": neu_cond,
        "neuText": neu_text,
        "bearCond": bear_cond,
        "bearText": bear_text,
    }


def render_interactive_calendar_html(
    calendar_items: List[CalendarItem],
    now_utc: datetime,
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
) -> str:
    """
    Render the Interactive Monthly & Daily Financial / Speeches / Earnings / Derivatives Calendar,
    complete with Actual / Forecast / Previous / Verdict, per-event forecast & Bullish/Bearish BTC
    scenario analysis, and collapsible "資訊的資訊" explanations.
    """
    today_tw_str = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d")
    payload = []
    sc_cache: Dict[str, Dict[str, str]] = {}
    for it in calendar_items:
        sc = build_event_scenario_analysis(it, now_utc, radar=radar)
        sc_cache[it.event_id] = sc
        payload.append({
            "id": it.event_id,
            "dateTw": it.date_tw_str,
            "timeTw": it.time_tw_str,
            "tsMs": int(it.event_utc.timestamp() * 1000),
            "cat": it.category,
            "imp": it.importance,
            "titleZh": it.title_zh,
            "titleEn": it.title_en,
            "prev": it.previous_str,
            "fc": it.forecast_str,
            "act": it.actual_str,
            "verdict": it.verdict_zh,
            "verdictCls": it.verdict_cls,
            "blackout": it.triggers_blackout,
            "sym": it.related_symbol,
            "what": it.what_is_it,
            "guide": it.impact_guide,
            "rule": it.quant_rule,
            "preBadge": sc["preBadge"],
            "preCls": sc["preCls"],
            "preText": sc["preText"],
            "bullCond": sc["bullCond"],
            "bullText": sc["bullText"],
            "neuCond": sc["neuCond"],
            "neuText": sc["neuText"],
            "bearCond": sc["bearCond"],
            "bearText": sc["bearText"],
        })

    cal_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    # Highlight next upcoming red-flag / speech / earnings cards for the 7-day top strip
    upcoming_focus = [
        x for x in calendar_items
        if now_utc - timedelta(hours=2) <= x.event_utc <= now_utc + timedelta(days=10)
        and (x.importance >= 3 or x.category in ("fed", "earnings", "market"))
    ][:4]

    focus_cards_html = []
    for uf in upcoming_focus:
        sc_u = sc_cache.get(uf.event_id, {})
        cat_badge = {
            "fed": '<span class="badge badge-red">🎙️ 聯準會／人物談話</span>',
            "macro": '<span class="badge badge-amber">🇺🇸 重磅總經</span>',
            "earnings": f'<span class="badge badge-cyan">🏢 美股財報 · {html.escape(uf.related_symbol)}</span>',
            "market": '<span class="badge badge-slate">⚡ 結算／休市</span>',
        }.get(uf.category, '<span class="badge badge-slate">財經事件</span>')
        bo_badge = ' <span class="badge badge-red">自動鎖倉保護</span>' if uf.triggers_blackout else ""
        pre_b = f' <span class="badge {html.escape(sc_u.get("preCls", "badge-slate"))}" style="font-size:0.65rem;">{html.escape(sc_u.get("preBadge", ""))}</span>' if sc_u.get("preBadge") else ""
        focus_cards_html.append(f"""
        <div class="card" style="padding:11px 13px;cursor:pointer;" onclick="selectCalendarDate('{uf.date_tw_str}')">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px;">
            <div>{cat_badge}{bo_badge}{pre_b}</div>
            <span class="cyan" style="font-size:0.76rem;font-weight:700;">{html.escape(uf.datetime_tw_str)}</span>
          </div>
          <div style="font-weight:800;font-size:0.93rem;margin-bottom:4px;">{html.escape(uf.title_zh)}</div>
          <div class="muted" style="font-size:0.74rem;">前值 <b>{html.escape(uf.previous_str)}</b> ｜ 預期 <b>{html.escape(uf.forecast_str)}</b> ｜ 公布 <b class="cyan">{html.escape(uf.actual_str)}</b></div>
        </div>
        """)

    focus_strip = (
        f'<div style="margin-bottom:12px;"><div class="muted" style="margin-bottom:6px;">🔥 <b>未來 10 日最關鍵事件・談話・會議速覽（點擊卡片直接跳至當日詳情）：</b></div>'
        f'<div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr));">{"".join(focus_cards_html)}</div></div>'
        if focus_cards_html else ""
    )

    return f"""
    <div class="sec-head">
      <div>
        <h2>📅 完整財經日曆・重要人物談話・會議與利多／利空預測（全台灣時間 UTC+8）</h2>
        <div class="muted">每筆事件皆自動附上「預測判讀」與「利多／符合預期／利空 BTC 劇本分析」，預設直接顯示未來 14 天所有重點訊息</div>
      </div>
      <div class="filter-btns">
        <button class="btn active" id="cal-flt-ALL" onclick="setCalendarFilter('ALL')">全部事件</button>
        <button class="btn" id="cal-flt-HIGH" onclick="setCalendarFilter('HIGH')">🔴 重磅與鎖倉熔斷</button>
        <button class="btn" id="cal-flt-SPEECH" onclick="setCalendarFilter('SPEECH')">🎙️ 人物談話／聯準會</button>
        <button class="btn" id="cal-flt-EARN" onclick="setCalendarFilter('EARN')">🏢 美股科技財報</button>
        <button class="btn" id="cal-flt-MKT" onclick="setCalendarFilter('MKT')">⚡ 期權交割／休市</button>
        <button class="btn" id="cal-flt-DONE" onclick="setCalendarFilter('DONE')">✅ 已公布看結果</button>
      </div>
    </div>

    <details class="guide-drawer" style="margin-bottom:12px;">
      <summary>💡 怎麼善用這份日曆提早卡位「預期差」？自動鎖倉怎麼運作？（點擊展開白話說明）</summary>
      <div class="guide-body">
        <div><b>1. 市場永遠交易「預期差（實際公布 vs 市場預期）」：</b>每張事件卡都已幫你寫好三種劇本（<b>🟢 利多 BTC</b>、<b>🟡 符合預期</b>、<b>🔴 利空 BTC</b>），不用等到數據出來才慌張追單。</div>
        <div><b>2. 系統自動防插針鎖倉機制：</b>標有 <span class="badge badge-red">自動鎖倉保護</span> 的重磅總經數據（CPI、非農、FOMC 利率決議等）在<b>公布前 2 小時至後 1 小時</b>，全系統自動暫停開新單以避開亂插針；既有持倉之箱外止損照常保護。</div>
        <div><b>3. 整合所有影響 BTC 的關鍵事件：</b>涵蓋美國官方數據（CPI/PCE/PPI/NFP/GDP/ISM/零售銷售）、聯準會官員與重要人物談話（每小時即時抓取鷹鴿分數）、美股科技巨頭財報、以及美股四巫日／幣圈期權交割／美股休市日。</div>
      </div>
    </details>

    {focus_strip}

    <div class="cal-layout">
      <div class="card cal-month-box">
        <div class="cal-nav">
          <button class="btn" onclick="shiftCalendarMonth(-1)">‹ 上個月</button>
          <strong id="cal-month-title" style="font-size:1.02rem;">載入月份中...</strong>
          <div style="display:flex;gap:6px;">
            <button class="btn" onclick="selectCalendarDate('{today_tw_str}')">回到今天</button>
            <button class="btn" onclick="shiftCalendarMonth(1)">下個月 ›</button>
          </div>
        </div>
        <div class="cal-weekdays">
          <span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span>
        </div>
        <div class="cal-grid" id="cal-grid-cells"></div>
        <div class="cal-legend muted">
          <span><i class="dot-red"></i> 紅標總經／聯準會・談話</span>
          <span><i class="dot-cyan"></i> 美股財報</span>
          <span><i class="dot-amber"></i> 期權交割／重要數據</span>
        </div>
      </div>

      <div class="card cal-day-box">
        <div class="sec-head" style="margin-bottom:10px;">
          <div>
            <h2 id="cal-day-heading">未來 14 天重要事件時間軸</h2>
            <div class="muted" id="cal-day-sub">點選左側日期或切換檢視範圍</div>
          </div>
          <button class="btn" id="cal-view-toggle" onclick="toggleCalendarListMode()">📋 切換本月全部事件</button>
        </div>
        <div id="cal-events-list" class="cal-event-list"></div>
      </div>
    </div>
    <script>
      window.__QUANT_CALENDAR_DATA__ = {cal_json};
      window.__QUANT_TODAY_TW__ = "{today_tw_str}";
    </script>
    """


def render_system_guide_html() -> str:
    """Render the dedicated Plain-Language Quant Encyclopedia & Execution SOP tab ('資訊的資訊')."""
    return """
    <div class="sec-head">
      <div>
        <h2>📖 量化系統白話百科與實戰操作指南（看懂每個數字背後的意義）</h2>
        <div class="muted">把華爾街與機構量化的專業指標，翻譯成你每天下單 30 秒就能判斷的白話行動指南</div>
      </div>
    </div>

    <div class="grid-3" style="margin-bottom:14px;">
      <div class="card">
        <div style="font-weight:800;font-size:0.98rem;margin-bottom:8px;color:var(--cyan);">① 每天怎麼照著戰情室操作？</div>
        <div class="guide-list">
          <div><b>步驟 1（看頂部三格燈號）：</b>確認是否為「🟢 可正常交易」且非數據熔斷期；看總經是偏多（風險開啟）還是偏空（避險防禦）。</div>
          <div><b>步驟 2（只挑高信心訊號）：</b>每 4 小時收盤（00/04/08/12/16/20 點）若有新單，看「🏆 本輪開倉優先挑選排行」，<b>優先挑 S 級（≥82分）或 A 級（68～81分）</b>下單，不必每筆都買。</div>
          <div><b>步驟 3（動態掛單：移動止損 ＋ 雙階動態止盈）：</b>照卡片上的「建議倉位」買入後，立刻掛上「必掛初始止損」與「動態分批止盈 TP1／極值全平 TP2」。之後每 4 小時收盤，系統會依最新均線與波幅自動推升止損與止盈目標（橫盤滿 18 根自動收緊止損砍死單、急噴過熱先減倉鎖利、健康趨勢則一路上推不封頂），跟著卡片更新交易所掛單即可！</div>
        </div>
      </div>

      <div class="card">
        <div style="font-weight:800;font-size:0.98rem;margin-bottom:8px;color:var(--green);">② 三大自動進場策略是什麼原理？</div>
        <div class="guide-list">
          <div><b>🚀 唐奇安突破 (Donchian 20 + EMA100)：</b>價格站上長期生命線 (EMA100) 且收盤突破過去 20 根 4H 最高價才順勢追多（反之破低做空）。專門捕捉大單邊暴漲暴跌主升段。</div>
          <div><b>🎯 右側均線回踩 (EMA21 回踩確認)：</b>不在急漲最高點追價，而是等趨勢中回檔觸碰 21 均線支撐、且下一根 4H 重新收陽線站回均線之上才進場，止損近、盈虧比高。</div>
          <div><b>⚡ 低波布林壓縮起爆 (VolSqueeze)：</b>當布林通道寬度壓縮到近 10 天最窄的 25%（代表多空籌碼極度沉澱蓄力），一旦放量突破上軌才出手，絕不在高波動亂晃時追高。</div>
        </div>
      </div>

      <div class="card">
        <div style="font-weight:800;font-size:0.98rem;margin-bottom:8px;color:var(--amber);">③ 幣安美股現貨 (bStocks) 特別保護機制</div>
        <div class="guide-list">
          <div><b>💵 純現貨做多（1x 不開槓桿、不爆倉）：</b>在幣安現貨區用 USDT 直接買入 <code>NVDAB</code>（輝達）、<code>MUB</code>（美光）、<code>TSLAB</code>（特斯拉）等代幣，無資金費率磨損；遇到總經空頭（避險防禦）時自動空手抱 USDT 避險。</div>
          <div><b>🏢 財報日與週末假突破雙重防護：</b>系統自動抓取美股季報時間，財報前 12H～後 4H 禁開新單防跳空；並過濾週末美股休市低量期，只用平日真實成交量評估突破強度。</div>
          <div><b>🛡️ VIX 恐慌紅線：</b>當華爾街 VIX 恐慌指數 ≥ 28 時，自動暫停買入美股現貨。</div>
        </div>
      </div>
    </div>

    <div class="card">
      <div style="font-weight:800;font-size:0.98rem;margin-bottom:10px;">④ 戰報與回測常見指標白話速查表（這些數字多少才算好？）</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>指標名稱</th>
              <th>白話意思（這是什麼？）</th>
              <th>健康／優秀標準</th>
              <th>對你實際開單的意義</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>信心指數 (0～100分)</strong></td>
              <td>綜合「突破成交量倍數 + 是否離均線太遠追高 + 總經與資金費率是否順風」的即時體檢分</td>
              <td><span class="badge badge-green">S級 ≥82分</span> <span class="badge badge-blue">A級 68~81分</span></td>
              <td>資金有限時只挑 S / A 級做；盲測證實 S 級歷史獲利因子高達 4.25、C 級 (&lt;55分) 僅 0.96 宜略過。</td>
            </tr>
            <tr>
              <td><strong>樣本外盲測 (OOS 30%)</strong></td>
              <td>把過去 2 年前 70% 當題庫選策略，拿最後「從未偷看過的 30% 最新行情」做真實模擬考</td>
              <td>OOS 報酬 &gt; 0% 且獲利因子 ≥ 1.30</td>
              <td>防止「看圖說故事過擬合」！只有樣本外盲測依然賺錢的策略，才具備未來實盤獲利能力。</td>
            </tr>
            <tr>
              <td><strong>獲利因子 (PF)</strong></td>
              <td>「所有賺錢交易總金額 ÷ 所有賠錢交易總金額」</td>
              <td>≥ 1.30 合格 ｜ ≥ 1.60 優秀 ｜ ≥ 2.0 頂尖</td>
              <td>PF 1.55 代表每承擔 $1 虧損能換回 $1.55 獲利；趨勢策略不靠高勝率，而是靠大賺小賠拉高 PF。</td>
            </tr>
            <tr>
              <td><strong>盈虧比 (Payoff / R)</strong></td>
              <td>「平均每筆贏多少倍風險 (R) ÷ 平均每筆輸多少倍風險 (R)」，1R 就是你單筆設定的最大止損金額（如 $6）</td>
              <td>趨勢策略通常 ≥ 1.8 ～ 3.0+</td>
              <td>只要盈虧比達 2.2 倍，就算勝率只有 40%，長期期望值依然穩步正成長！千萬別隨便提早手動止盈砍斷大趨勢。</td>
            </tr>
            <tr>
              <td><strong>最大回撤 (MDD)</strong></td>
              <td>歷史帳戶淨值從最高峰跌到最低谷的「最慘連續縮水百分比」</td>
              <td>控制在 -15% 以內極穩（紅線 &gt; -20%）</td>
              <td>決定你抱不抱得住單！多幣種＋黃金＋美股低相關分散，就是為了把組合回撤壓低。</td>
            </tr>
            <tr>
              <td><strong>時空雙檔「開倉＋止盈」自適應引擎</strong></td>
              <td>依「四維去重傳導 × 交叉制衡否決 × 預期斜率鈍化（防利多/利空出盡） × BTC 位階蓄積」自動切換【🐟 震盪收割檔】與【🐋 大魚獵殺檔】（支援手動開關覆蓋）；雙檔標的於震盪期同步將開倉從突破／追單切換為順勢深回踩（布林外軌 / EMA50 高空低接）</td>
              <td>震盪開倉與出場：順大勢高空低接不追區間破位；0.80R 先減半鎖定整筆必賺（同步標示 0.65R 快收價）＋ 1.60R 尾倉限價全平 ＋ 衝高橫盤 6 根自動收割；大魚檔：追突破/右側回踩＋2.5x ATR 寬吊燈長抱（6.5R 極值全平）</td>
              <td>市場先炒預期：緊縮／寬鬆預期加速期追趨勢吃大魚；一旦預期見頂鈍化或偷跑後債市背離（Priced-in 賣事實），立刻切回震盪檔改高空低接並落袋為安。</td>
            </tr>
            <tr>
              <td><strong>8H 等效資金費率</strong></td>
              <td>永續合約多空雙方每 8 小時互付的利息（正數＝多軍付給空軍；負數＝空軍付給多軍）</td>
              <td>-0.02% ～ +0.03% 為健康常態</td>
              <td>費率 ≥ +0.05% 代表散戶瘋狂追多擁擠，系統自動禁開多單防插針清算；美股現貨無資金費率。</td>
            </tr>
            <tr>
              <td><strong>未平倉量 (OI) / 24H 成交額</strong></td>
              <td>市場上尚未平倉的真金白銀合約總值（美股現貨則看 24H USDT 成交額）</td>
              <td>OI &gt; $1,500萬 或 現貨日成交 &gt; $300萬</td>
              <td>代表盤口深度！深度越厚，大額市價進出越不會被滑價吃掉利潤。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    """


# ==============================================================================
# 5. Zero-Lookahead Spatiotemporal Big-Fish Radar (FRED Macro + BTC Accumulation)
# ==============================================================================

FRED_CACHE_DIR = BASE_DIR / ".cache" / "fred"
CANDLE_1D_CACHE_DIR = BASE_DIR / ".cache" / "candles_1d"

FRED_SERIES_IDS: Tuple[str, ...] = (
    "DFF",           # Effective Federal Funds Rate (Daily)
    "DGS2",          # 2-Year Treasury Yield (Daily Fed Hike/Cut Pricing)
    "DGS10",         # 10-Year Treasury Yield (Daily)
    "DFII10",        # 10-Year TIPS Constant Maturity Real Yield (Daily)
    "T10Y2Y",        # 10Y-2Y Treasury Yield Curve Spread (Daily)
    "T5YIE",         # 5-Year Breakeven Inflation Expectation (Daily Forward Pricing)
    "T10YIE",        # 10-Year Breakeven Inflation Expectation (Daily)
    "BAMLH0A0HYM2",  # ICE BofA US High Yield Credit Spread OAS (Daily)
    "DCOILWTICO",    # WTI Crude Oil Spot (Daily)
    "CPIAUCSL",      # Headline CPI Index (Monthly)
    "CPILFESL",      # Core CPI Index (Monthly)
    "PAYEMS",        # Nonfarm Payrolls Total Thousands (Monthly)
    "UNRATE",        # Unemployment Rate % (Monthly)
)

VALID_GEAR_OVERRIDES = ("AUTO", "CHOP_HARVEST", "BIG_FISH", "BIG_FISH_LONG", "BIG_FISH_SHORT")


def normalize_exit_gear_override(raw_val: Optional[str] = None) -> str:
    val = (raw_val if raw_val is not None else os.getenv("EXIT_GEAR_OVERRIDE", "AUTO")).strip().upper()
    alias_map = {
        "": "AUTO",
        "AUTO": "AUTO",
        "CHOP": "CHOP_HARVEST",
        "HARVEST": "CHOP_HARVEST",
        "RANGE": "CHOP_HARVEST",
        "CHOP_HARVEST": "CHOP_HARVEST",
        "BIG_FISH": "BIG_FISH",
        "BIGFISH": "BIG_FISH",
        "TREND": "BIG_FISH",
        "BIG_FISH_LONG": "BIG_FISH_LONG",
        "BIG_FISH_SHORT": "BIG_FISH_SHORT",
    }
    return alias_map.get(val, "AUTO")


def normalize_gold_exit_gear_override(raw_val: Optional[str] = None) -> str:
    """Gold-independent gear override via `GOLD_EXIT_GEAR_OVERRIDE` (decoupled from Crypto)."""
    val = raw_val if raw_val is not None else os.getenv("GOLD_EXIT_GEAR_OVERRIDE", "AUTO")
    return normalize_exit_gear_override(val)


@dataclass
class FedSpeakItem:
    published_utc: datetime
    published_tw_str: str
    speaker: str
    title: str
    source: str
    url: str
    tone_score: float       # >0 hawkish, <0 dovish
    tone_label_zh: str      # 🦅 偏鷹 | 🕊️ 偏鴿 | ⚪ 中性
    tone_cls: str           # badge-red | badge-green | badge-slate


@dataclass
class FedSpeakSnapshot:
    stance_score: float     # -3.0 (very dovish) .. +3.0 (very hawkish)
    stance_code: str        # HAWKISH | SLIGHT_HAWK | NEUTRAL | SLIGHT_DOVE | DOVISH
    stance_label_zh: str
    badge_cls: str
    summary_zh: str
    recent_48h_count: int
    hawk_hits: int
    dove_hits: int
    items: List[FedSpeakItem] = field(default_factory=list)
    fetched_source: str = "live"


_FED_SPEAKER_PATTERNS: List[Tuple[str, str]] = [
    (r"\bwarsh\b", "Chair Warsh"),
    (r"\bpowell\b", "Chair Powell"),
    (r"\bwaller\b", "Gov. Waller"),
    (r"\bcook\b", "Gov. Cook"),
    (r"\bbowman\b", "Gov. Bowman"),
    (r"\bjefferson\b", "Vice Chair Jefferson"),
    (r"\bbarr\b", "Gov. Barr"),
    (r"\bwilliams\b", "NY Fed Williams"),
    (r"\bkashkari\b", "Kashkari"),
    (r"\bbostic\b", "Bostic"),
    (r"\bgoolsbee\b", "Goolsbee"),
    (r"\bdaly\b", "Daly"),
    (r"\bbarkin\b", "Barkin"),
    (r"\bhammack\b", "Hammack"),
    (r"\bmusalem\b", "Musalem"),
    (r"\bschmid\b", "Schmid"),
    (r"\bfomc\b", "FOMC 委員會"),
    (r"\bfederal reserve\b|\bfed\b", "Federal Reserve"),
]

_HAWKISH_KW: List[Tuple[str, float]] = [
    ("hawkish", 1.8),
    ("rate hike", 1.8),
    ("raises interest rate", 2.0),
    ("raise interest rate", 1.7),
    ("raises rate", 1.8),
    ("further hike", 1.6),
    ("more hike", 1.5),
    ("higher for longer", 1.6),
    ("combat inflation", 1.4),
    ("inflation remains elevated", 1.5),
    ("inflation persistent", 1.4),
    ("sticky inflation", 1.4),
    ("upside inflation", 1.3),
    ("tighten", 1.2),
    ("tightening", 1.2),
    ("restrictive", 1.0),
    ("no rush to cut", 1.3),
    ("delay rate cut", 1.3),
    ("dot plot", 0.6),
]

_DOVISH_KW: List[Tuple[str, float]] = [
    ("dovish", -1.8),
    ("rate cut", -1.6),
    ("cuts interest rate", -2.0),
    ("lower interest rate", -1.5),
    ("lower rate", -1.2),
    ("easing", -1.2),
    ("accommodative", -1.2),
    ("disinflation", -1.2),
    ("cooling inflation", -1.3),
    ("inflation cooling", -1.3),
    ("labor market cooling", -1.2),
    ("slowing growth", -1.0),
    ("recession risk", -1.2),
    ("pause hike", -1.3),
    ("end tightening", -1.4),
]


def _tag_fed_headline_zh(title: str) -> str:
    low = title.lower()
    tags: List[str] = []
    if "raise" in low or "rate hike" in low:
        tags.append("升息")
    elif "rate cut" in low or "lower rate" in low:
        tags.append("降息")
    if "hawkish" in low:
        tags.append("偏鷹意外")
    elif "dovish" in low:
        tags.append("偏鴿安撫")
    if "dot plot" in low or "projections" in low:
        tags.append("點陣圖")
    if "inflation" in low or "cpi" in low or "buying power" in low:
        tags.append("抗通膨")
    if "fomc" in low or "statement" in low or "meeting" in low:
        tags.append("FOMC決議")
    if "financial stability" in low or "supervision" in low:
        tags.append("金融監管")
    if "2027" in low or "headed" in low or "path" in low or "outlook" in low:
        tags.append("利率路徑")
    if not tags:
        tags.append("官員談話")
    return "·".join(tags[:2])


def _score_fed_headline(title: str, desc: str = "") -> Tuple[float, str, str, str]:
    blob = f"{title} {desc}".lower()
    score = 0.0
    for kw, w in _HAWKISH_KW:
        if kw in blob:
            score += w
    for kw, w in _DOVISH_KW:
        if kw in blob:
            score += w
    # Ignore pure political noise demanding cuts unless Fed itself is acting
    if ("trump" in blob or "aide" in blob or "senator" in blob) and "fomc" not in blob and "raises" not in blob:
        score *= 0.25
    score = max(-3.0, min(3.0, score))

    speaker = "Federal Reserve"
    for pat, label in _FED_SPEAKER_PATTERNS:
        if re.search(pat, blob):
            speaker = label
            break

    if score >= 0.75:
        return score, speaker, "🦅 偏鷹", "badge-red"
    if score <= -0.75:
        return score, speaker, "🕊️ 偏鴿", "badge-green"
    return score, speaker, "⚪ 中性", "badge-slate"


def fetch_fed_speak_radar(
    session: Optional[requests.Session],
    now_utc: datetime,
) -> FedSpeakSnapshot:
    """
    Live Federal Reserve Officials Speech & FOMC Hawkish/Dovish Tone Radar.
    Aggregates official Federal Reserve RSS (speeches + monetary press) and Google News RSS
    over the last 7 days with local JSON fallback cache. Purely live telemetry (zero backtest lookahead).
    """
    cache_path = BASE_DIR / ".cache" / "fred" / "fed_speak_cache.json"
    sess = session or requests.Session()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MacroQuantBot/2.4)"}
    feeds = [
        ("Fed 官網演說", "https://www.federalreserve.gov/feeds/speeches.xml", 1.25),
        ("FOMC 政策聲明", "https://www.federalreserve.gov/feeds/press_monetary.xml", 1.45),
        (
            "華爾街財經快訊",
            "https://news.google.com/rss/search?q=%22Federal+Reserve%22+OR+%22Fed+Chair%22+OR+%22Fed+official%22+OR+%22FOMC%22+hawkish+OR+dovish+OR+speech+OR+%22rate+hike%22+OR+%22rate+cut%22+when:7d&hl=en-US&gl=US&ceid=US:en",
            1.0,
        ),
    ]

    raw_entries: List[Dict[str, Any]] = []
    seen_keys: set = set()
    cutoff_utc = now_utc - timedelta(days=10)

    for src_name, url, src_weight in feeds:
        try:
            resp = sess.get(url, timeout=8, headers=headers)
            if resp.status_code != 200 or not resp.text:
                continue
            txt = resp.content.decode("utf-8-sig", errors="ignore").strip()
            root = ET.fromstring(txt)
            for it in root.findall(".//item")[:14]:
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                desc = re.sub(r"<[^>]+>", " ", (it.findtext("description") or "")).strip()
                pub_raw = (it.findtext("pubDate") or "").strip()
                if not title:
                    continue
                try:
                    pub_dt = parsedate_to_datetime(pub_raw)
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=UTC_TZ)
                    else:
                        pub_dt = pub_dt.astimezone(UTC_TZ)
                except Exception:
                    pub_dt = now_utc
                if pub_dt < cutoff_utc:
                    continue
                dedup = re.sub(r"[^a-z0-9]", "", title.lower())[:42]
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)
                raw_entries.append({
                    "published_iso": pub_dt.isoformat(),
                    "title": title,
                    "desc": desc[:260],
                    "url": link,
                    "source": src_name,
                    "weight": src_weight,
                })
        except Exception as exc:
            logger.debug("Fed speak RSS fetch skipped (%s): %s", src_name, exc)

    fetched_source = "live"
    live_scored = sum(
        1 for e in raw_entries
        if abs(_score_fed_headline(e["title"], e.get("desc", ""))[0]) >= 0.4
    )
    if raw_entries and live_scored > 0:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"fetched_at": now_utc.isoformat(), "entries": raw_entries}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
    elif cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached_entries = cached.get("entries", []) or []
            cached_scored = sum(
                1 for e in cached_entries
                if abs(_score_fed_headline(e["title"], e.get("desc", ""))[0]) >= 0.4
            )
            cache_fresh = True
            if cached.get("fetched_at"):
                try:
                    c_dt = datetime.fromisoformat(str(cached["fetched_at"])).astimezone(UTC_TZ)
                    cache_fresh = ((now_utc - c_dt).total_seconds() / 3600.0) <= 36.0
                except Exception:
                    cache_fresh = True
            if cached_entries and cached_scored > 0 and (cache_fresh or not raw_entries):
                raw_entries = cached_entries
                fetched_source = "cache_fallback"
                logger.info("Fed Speak RSS returned %d scored hits -> keeping %d cached scored entries (cache_fallback).", live_scored, cached_scored)
            elif not raw_entries and cached_entries:
                raw_entries = cached_entries
                fetched_source = "cache"
            elif raw_entries:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps({"fetched_at": now_utc.isoformat(), "entries": raw_entries}, ensure_ascii=False),
                    encoding="utf-8",
                )
        except Exception:
            if not raw_entries:
                raw_entries = []
    elif raw_entries:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"fetched_at": now_utc.isoformat(), "entries": raw_entries}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    items: List[FedSpeakItem] = []
    weighted_sum = 0.0
    weight_total = 0.0
    recent_48h = 0
    hawk_hits = 0
    dove_hits = 0

    for entry in raw_entries:
        try:
            pub_dt = datetime.fromisoformat(entry["published_iso"]).astimezone(UTC_TZ)
        except Exception:
            pub_dt = now_utc
        age_h = max(0.0, (now_utc - pub_dt).total_seconds() / 3600.0)
        if age_h <= 48.0:
            recent_48h += 1
        recency_w = 1.5 if age_h <= 48.0 else (1.1 if age_h <= 120.0 else 0.75)

        t_score, speaker, tone_lbl, tone_cls = _score_fed_headline(entry["title"], entry.get("desc", ""))
        if t_score >= 0.75:
            hawk_hits += 1
        elif t_score <= -0.75:
            dove_hits += 1

        if abs(t_score) >= 0.4:
            w = recency_w * float(entry.get("weight", 1.0))
            weighted_sum += t_score * w
            weight_total += w

        pub_tw = pub_dt.astimezone(TW_TZ).strftime("%m-%d %H:%M")
        items.append(FedSpeakItem(
            published_utc=pub_dt,
            published_tw_str=pub_tw,
            speaker=speaker,
            title=entry["title"],
            source=entry["source"],
            url=entry["url"],
            tone_score=t_score,
            tone_label_zh=tone_lbl,
            tone_cls=tone_cls,
        ))

    # Sort: prioritize high-signal tone + recency
    items.sort(key=lambda x: (abs(x.tone_score) >= 0.75, x.published_utc), reverse=True)
    top_items = items[:5]

    stance_score = round(max(-3.0, min(3.0, weighted_sum / weight_total)), 2) if weight_total > 0 else 0.0
    if stance_score >= 1.15:
        stance_code, stance_lbl, b_cls = "HAWKISH", "🦅 聯準會明顯偏鷹（緊縮施壓）", "badge-red"
    elif stance_score >= 0.40:
        stance_code, stance_lbl, b_cls = "SLIGHT_HAWK", "🦅 聯準會略偏鷹派（防利率預期抬頭）", "badge-amber"
    elif stance_score <= -1.15:
        stance_code, stance_lbl, b_cls = "DOVISH", "🕊️ 聯準會明顯偏鴿（寬鬆降息預期）", "badge-green"
    elif stance_score <= -0.40:
        stance_code, stance_lbl, b_cls = "SLIGHT_DOVE", "🕊️ 聯準會略偏鴿派（安撫市場）", "badge-cyan"
    else:
        stance_code, stance_lbl, b_cls = "NEUTRAL", "⚖️ 聯準會官員語氣中性／觀望", "badge-slate"

    if top_items:
        lead = top_items[0]
        summary_zh = (
            f"近 7 日偵測 {len(items)} 則聯準會動態（偏鷹 {hawk_hits} / 偏鴿 {dove_hits}），"
            f"焦點：{lead.speaker}（{lead.published_tw_str} UTC+8）「{lead.title[:68]}」"
        )
    else:
        summary_zh = "近 7 日無新增聯準會官員談話或政策聲明（目前以債市 2Y 利率預期斜率為主導）。"

    logger.info(
        "Fed Speak Radar (%s): %s (score=%+.2f | hawk=%d dove=%d | 48h=%d)",
        fetched_source, stance_code, stance_score, hawk_hits, dove_hits, recent_48h,
    )
    return FedSpeakSnapshot(
        stance_score=stance_score,
        stance_code=stance_code,
        stance_label_zh=stance_lbl,
        badge_cls=b_cls,
        summary_zh=summary_zh,
        recent_48h_count=recent_48h,
        hawk_hits=hawk_hits,
        dove_hits=dove_hits,
        items=top_items,
        fetched_source=fetched_source,
    )


@dataclass
class FedWatchSnapshot:
    current_ffr: float
    next_fomc_implied: float
    next_fomc_delta_bps: float
    next_hike_prob_pct: float       # 0..100 probability of >= +25bps hike at next meeting
    next_cut_prob_pct: float        # 0..100 probability of >= -25bps cut at next meeting
    six_m_implied: float
    six_m_hikes_priced: float       # e.g. +2.04 means +2.04 quarter-point hikes priced in 6M
    five_d_chg_bps: float           # 5-day change in 6M implied rate (bps)
    curve_summary_zh: str           # e.g. "27-02: 4.35% → 27-04: 4.52% → 27-06: 4.65%"
    label_zh: str                   # e.g. "加息機率 84% · 半年 +2.0碼"
    source: str = "CME ZQ Futures"


_CME_MONTH_CODES = {
    1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M",
    7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z",
}


def fetch_cme_fedwatch_futures(
    now_utc: datetime,
    current_ffr: float,
) -> Optional[FedWatchSnapshot]:
    """
    Derive live CME FedWatch implied rate-hike/cut probabilities directly from
    CBOT/CME 30-Day Federal Funds Futures (ZQ*.CBT) via yfinance (100 - price = implied FFR).
    Purely live display & expectation telemetry (zero backtest lookahead).
    """
    cache_path = BASE_DIR / ".cache" / "fred" / "fedwatch_zq_cache.json"
    # Build contract months: +2M (clean post-next-FOMC full month), +4M, +6M
    offsets = [2, 4, 6]
    targets: List[Tuple[int, str, str]] = []
    for off in offsets:
        m_total = (now_utc.year * 12 + (now_utc.month - 1)) + off
        yy = m_total // 12
        mm = (m_total % 12) + 1
        code = _CME_MONTH_CODES[mm]
        ticker = f"ZQ{code}{str(yy)[-2:]}.CBT"
        ym_lbl = f"{str(yy)[-2:]}-{mm:02d}"
        targets.append((off, ticker, ym_lbl))

    results: Dict[int, Dict[str, Any]] = {}
    for off, ticker, ym_lbl in targets:
        try:
            df = yf.Ticker(ticker).history(period="12d", auto_adjust=False)
            if df is not None and not df.empty and "Close" in df.columns:
                closes = df["Close"].dropna()
                if len(closes) >= 1:
                    last_px = float(closes.iloc[-1])
                    prev5_px = float(closes.iloc[max(0, len(closes) - 6)])
                    implied = round(100.0 - last_px, 3)
                    chg5_bps = round(((100.0 - last_px) - (100.0 - prev5_px)) * 100.0, 1)
                    results[off] = {
                        "ticker": ticker,
                        "ym": ym_lbl,
                        "implied": implied,
                        "chg5_bps": chg5_bps,
                    }
        except Exception as exc:
            logger.debug("CME ZQ fetch skipped (%s): %s", ticker, exc)

    src_lbl = "CME ZQ Futures (live)"
    if 2 in results and 6 in results:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"fetched_at": now_utc.isoformat(), "results": results}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    elif cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            results = {int(k): v for k, v in cached.get("results", {}).items()}
            src_lbl = "CME ZQ Futures (cache)"
        except Exception:
            results = {}

    if 2 not in results:
        return None

    r2 = results[2]
    r6 = results.get(6, r2)
    next_imp = float(r2["implied"])
    six_imp = float(r6["implied"])
    delta_next_bps = round((next_imp - current_ffr) * 100.0, 1)
    delta_6m_bps = round((six_imp - current_ffr) * 100.0, 1)

    next_hike_prob = round(max(0.0, min(100.0, (delta_next_bps / 25.0) * 100.0)), 0)
    next_cut_prob = round(max(0.0, min(100.0, (-delta_next_bps / 25.0) * 100.0)), 0)
    six_m_hikes = round(delta_6m_bps / 25.0, 2)
    chg5_bps = float(r6.get("chg5_bps", 0.0))

    curve_parts = [f"{results[o]['ym']}: {results[o]['implied']:.2f}%" for o in offsets if o in results]
    curve_zh = " → ".join(curve_parts)

    if next_hike_prob >= 15:
        lbl_zh = f"加息機率 {next_hike_prob:.0f}% · 半年 {six_m_hikes:+.1f}碼"
    elif next_cut_prob >= 15:
        lbl_zh = f"降息機率 {next_cut_prob:.0f}% · 半年 {six_m_hikes:+.1f}碼"
    else:
        lbl_zh = f"按兵不動 · 半年 {six_m_hikes:+.1f}碼"

    logger.info(
        "CME FedWatch (%s): FFR=%.2f%% | Next=%+.1fbps (Hike %.0f%% / Cut %.0f%%) | 6M=%+.2f hikes (5d=%+.1fbps) | %s",
        src_lbl, current_ffr, delta_next_bps, next_hike_prob, next_cut_prob, six_m_hikes, chg5_bps, curve_zh,
    )
    return FedWatchSnapshot(
        current_ffr=round(current_ffr, 2),
        next_fomc_implied=round(next_imp, 2),
        next_fomc_delta_bps=delta_next_bps,
        next_hike_prob_pct=next_hike_prob,
        next_cut_prob_pct=next_cut_prob,
        six_m_implied=round(six_imp, 2),
        six_m_hikes_priced=six_m_hikes,
        five_d_chg_bps=chg5_bps,
        curve_summary_zh=curve_zh,
        label_zh=lbl_zh,
        source=src_lbl,
    )


@dataclass
class SpatiotemporalRadarSnapshot:
    daily_df: pd.DataFrame
    ref_date_str: str
    override_mode: str              # AUTO | CHOP_HARVEST | BIG_FISH | BIG_FISH_LONG | BIG_FISH_SHORT
    auto_big_fish_long: bool
    auto_big_fish_short: bool
    eff_big_fish_long: bool
    eff_big_fish_short: bool
    bear_macro_pts: float
    bull_macro_pts: float
    net_macro_pts: float
    fed_funds_rate: float
    us2y_yield: float
    fed_hike_spread: float
    cpi_yoy_pct: float
    core_cpi_yoy_pct: float
    cpi_cooling: bool
    nfp_3m_avg_k: float
    unrate_pct: float
    wti_oil_usd: float
    oil_pct252: float
    btc_close_lag1: float
    btc_pos120: float
    btc_range14_pct: float
    btc_hi_days21: int
    btc_lo_days21: int
    btc_ret20_pct: float
    btc_hi_coiled: bool
    btc_lo_coiled: bool
    short_exhausted: bool
    long_exhausted: bool
    active_gear_code: str           # CHOP_HARVEST | BIG_FISH_LONG | BIG_FISH_SHORT | BIG_FISH_BOTH
    active_gear_label_zh: str
    verdict_reason_zh: str
    us10y_real_yield: float = 2.0
    us10y_2y_spread: float = 0.0
    dxy_close: float = 103.0
    dxy_pos120: float = 0.5
    hy_credit_spread: float = 3.2
    hy_vs_ma60: float = 0.0
    veto_long_active: bool = False
    veto_short_active: bool = False
    stagflation_tug_active: bool = False
    t5yie_pct: float = 2.25
    t5yie_chg20: float = 0.0
    hike_spd_chg15: float = 0.0
    hike_spd_peak_delta25: float = 0.0
    dgs2_chg5: float = 0.0
    real10_chg5: float = 0.0
    hawk_priced_in_rollover: bool = False
    dove_priced_in_rollover: bool = False
    sell_news_long_active: bool = False
    sell_news_short_active: bool = False
    expectation_phase_zh: str = ""
    calendar_surprise_zh: str = ""
    fed_speak: Optional[FedSpeakSnapshot] = None
    fed_watch: Optional[FedWatchSnapshot] = None

    def resolve_live_big_fish(self, direction: int) -> bool:
        return self.eff_big_fish_long if direction == 1 else self.eff_big_fish_short


def summarize_calendar_expectation_context(
    calendar_items: Optional[List[CalendarItem]],
    now_utc: datetime,
    btc_ret20_pct: float = 0.0,
    btc_pos120: float = 0.5,
) -> str:
    """
    Summarize live (-72h released Actual vs Forecast surprise + next 72h consensus & front-run warning)
    for War Room & Discord expectation telemetry. Purely live display context; never alters historical backtests.
    """
    if not calendar_items:
        return "近 72H 無重磅美元預期差事件（由債市 2Y 利率預期斜率與 5Y 通膨預期主導定價）"

    recent_released: List[CalendarItem] = []
    upcoming_catalysts: List[CalendarItem] = []
    for it in calendar_items:
        if it.category not in ("fed", "macro"):
            continue
        dt_diff_h = (it.event_utc - now_utc).total_seconds() / 3600.0
        if -72.0 <= dt_diff_h <= 0.0 and it.importance >= 2:
            if _parse_numeric_prefix(it.actual_str) is not None and (
                _parse_numeric_prefix(it.forecast_str) is not None or _parse_numeric_prefix(it.previous_str) is not None
            ):
                recent_released.append(it)
        elif 0.0 < dt_diff_h <= 72.0 and (it.triggers_blackout or it.importance >= 3):
            upcoming_catalysts.append(it)

    parts: List[str] = []
    if recent_released:
        recent_released.sort(key=lambda x: (x.importance, x.event_utc), reverse=True)
        r0 = recent_released[0]
        fc_lbl = f"預期 {r0.forecast_str}" if r0.forecast_str and r0.forecast_str != "—" else f"前值 {r0.previous_str}"
        priced_note = ""
        if "符合" in r0.verdict_zh and abs(btc_ret20_pct) >= 10.0:
            priced_note = f"（大盤近20日已提前偷跑 {btc_ret20_pct:+.1f}%，防 Priced-in 賣事實）"
        parts.append(f"📌 近72H預期差：{r0.title_zh} 公布 {r0.actual_str} vs {fc_lbl} ➔ {r0.verdict_zh}{priced_note}")

    if upcoming_catalysts:
        upcoming_catalysts.sort(key=lambda x: (x.event_utc, -x.importance))
        u0 = upcoming_catalysts[0]
        fc_u = f"預期 {u0.forecast_str}" if u0.forecast_str and u0.forecast_str != "—" else f"前值 {u0.previous_str}"
        front_warn = ""
        if btc_ret20_pct >= 11.0 and btc_pos120 >= 0.78:
            front_warn = " ⚠️ 多頭已提前搶跑，慎防公布後利多出盡"
        elif btc_ret20_pct <= -11.0 and btc_pos120 <= 0.25:
            front_warn = " ⚠️ 空頭已提前宣洩，慎防公布後利空出盡反抽"
        parts.append(f"⏳ 前瞻催化：{u0.date_tw_str[5:]} {u0.time_tw_str} {u0.title_zh}（{fc_u}）{front_warn}")

    if not parts:
        return "近 72H 無重磅美元預期差事件（由債市 2Y 利率預期斜率與 5Y 通膨預期主導定價）"
    return " ｜ ".join(parts)


def _fetch_single_fred_series(series_id: str, max_cache_age_hours: float = 8.0) -> pd.Series:
    FRED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = FRED_CACHE_DIR / f"{series_id}.csv"

    if cpath.exists():
        try:
            age_h = (time.time() - cpath.stat().st_mtime) / 3600.0
            if age_h <= max_cache_age_hours:
                cdf = pd.read_csv(cpath)
                if len(cdf) >= 24:
                    dt_idx = pd.to_datetime(cdf.iloc[:, 0], errors="coerce").dt.normalize()
                    vals = pd.to_numeric(cdf.iloc[:, 1], errors="coerce")
                    s = pd.Series(vals.values, index=dt_idx, name=series_id).dropna()
                    return s[~s.index.duplicated(keep="last")].sort_index()
        except Exception as exc:
            logger.debug("FRED cache read skipped for %s: %s", series_id, exc)

    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    last_err: Optional[Exception] = None
    for attempt in range(1, 3):
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "WallStreetMacroQuant/2.2"},
                timeout=12,
            )
            resp.raise_for_status()
            raw_df = pd.read_csv(io.StringIO(resp.text))
            d_col, v_col = raw_df.columns[0], raw_df.columns[1]
            raw_df[d_col] = pd.to_datetime(raw_df[d_col], errors="coerce").dt.normalize()
            raw_df[v_col] = pd.to_numeric(raw_df[v_col], errors="coerce")
            clean = raw_df.dropna(subset=[d_col, v_col]).sort_values(d_col)
            clean = clean[clean[d_col] >= pd.Timestamp("2021-01-01")]
            if len(clean) >= 20:
                try:
                    clean.to_csv(cpath, index=False)
                except Exception:
                    pass
                s = pd.Series(clean[v_col].values, index=clean[d_col], name=series_id)
                return s[~s.index.duplicated(keep="last")].sort_index()
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * attempt)

    if cpath.exists():
        logger.warning(
            "operation=fetch_fred_series series_id=%s status=fallback_cache err=%s",
            series_id, last_err,
        )
        cdf = pd.read_csv(cpath)
        dt_idx = pd.to_datetime(cdf.iloc[:, 0], errors="coerce").dt.normalize()
        vals = pd.to_numeric(cdf.iloc[:, 1], errors="coerce")
        s = pd.Series(vals.values, index=dt_idx, name=series_id).dropna()
        return s[~s.index.duplicated(keep="last")].sort_index()

    logger.warning(
        "operation=fetch_fred_series series_id=%s status=unavailable err=%s",
        series_id, last_err,
    )
    return pd.Series(dtype=float, name=series_id)


def fetch_okx_btc_daily_3yr(
    session: requests.Session,
    okx_base_urls: List[str],
    inst_id: str = "BTC-USDT-SWAP",
    target_days: int = 1120,
) -> pd.DataFrame:
    """
    Fetch ~3 years of confirmed daily (`bar='1D'`, `confirm=='1'`) BTC-USDT-SWAP candles
    with incremental local cache (`.cache/candles_1d/OKX_BTC-USDT-SWAP_1D.csv`).
    """
    CANDLE_1D_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = CANDLE_1D_CACHE_DIR / f"OKX_{re.sub(r'[^A-Za-z0-9_.-]', '_', inst_id)}_1D.csv"

    def _okx_1d_pull(limit_days: int) -> pd.DataFrame:
        rows_by_ts: Dict[int, List[str]] = {}
        after: Optional[str] = None
        max_pages = max(1, int(math.ceil(limit_days / 95.0)) + 1)
        for page in range(min(15, max_pages)):
            endpoint = "/api/v5/market/candles" if page == 0 else "/api/v5/market/history-candles"
            params: Dict[str, str] = {"instId": inst_id, "bar": "1D", "limit": "300"}
            if after is not None:
                params["after"] = after
            payload = None
            for base in okx_base_urls:
                try:
                    r = session.get(f"{base}{endpoint}", params=params, timeout=12)
                    if r.status_code == 429:
                        time.sleep(0.6)
                        continue
                    r.raise_for_status()
                    payload = r.json()
                    if payload.get("code") == "0":
                        break
                except Exception:
                    continue
            if not payload or payload.get("code") != "0" or not payload.get("data"):
                break
            oldest_ts: Optional[int] = None
            for b in payload["data"]:
                ts_ms = int(b[0])
                if oldest_ts is None or ts_ms < oldest_ts:
                    oldest_ts = ts_ms
                if len(b) >= 9 and str(b[8]) == "1":
                    rows_by_ts[ts_ms] = b
            if len(rows_by_ts) >= limit_days or oldest_ts is None or str(oldest_ts) == after:
                break
            after = str(oldest_ts)
            time.sleep(0.05)

        recs = []
        for ts_ms in sorted(rows_by_ts.keys())[-limit_days:]:
            b = rows_by_ts[ts_ms]
            recs.append({
                "ts_ms": ts_ms,
                "open": float(b[1]),
                "high": float(b[2]),
                "low": float(b[3]),
                "close": float(b[4]),
                "volume": float(b[5]),
            })
        return pd.DataFrame(recs)

    cached_df: Optional[pd.DataFrame] = None
    if cpath.exists():
        try:
            raw_c = pd.read_csv(cpath)
            if {"ts_ms", "high", "low", "close"}.issubset(raw_c.columns) and len(raw_c) >= 600:
                raw_c["ts_ms"] = raw_c["ts_ms"].astype("int64")
                age_d = (time.time() * 1000.0 - float(raw_c["ts_ms"].max())) / 86_400_000.0
                if age_d <= 30.0:
                    cached_df = raw_c
        except Exception:
            cached_df = None

    if cached_df is not None:
        tail = _okx_1d_pull(90)
        merged = {int(r["ts_ms"]): r for r in cached_df.to_dict("records")}
        for r in tail.to_dict("records"):
            merged[int(r["ts_ms"])] = r
        out_df = pd.DataFrame([merged[k] for k in sorted(merged.keys())[-target_days:]])
    else:
        out_df = _okx_1d_pull(target_days)

    if not out_df.empty:
        try:
            out_df.to_csv(cpath, index=False)
        except Exception:
            pass
    return out_df


def fetch_spatiotemporal_radar(
    now_utc: datetime,
    macro_daily_df: pd.DataFrame,
    session: requests.Session,
    okx_base_urls: List[str],
    btc_inst_id: str = "BTC-USDT-SWAP",
    override_raw: Optional[str] = None,
    calendar_items: Optional[List[CalendarItem]] = None,
) -> SpatiotemporalRadarSnapshot:
    """
    Build Zero-Lookahead Spatiotemporal Big-Fish Radar combining:
      1) FRED Fundamental Macro Pressure (monthly CPI / Core CPI / NFP / UNRATE shifted +1m+14d
         to actual release date; daily Fed Funds / 2Y Yield / 10Y Breakeven / WTI shifted +1d).
      2) Wall Street Cross-Asset Macro Score (`score_lag1` from `macro_daily_df`).
      3) BTC 120-Day Macro Position & Multi-Week Tight-Box Accumulation (`shift(1)` daily),
         with causal Wave-Latch & Exhaustion-Reset state machine.
      4) Manual gear override support via `EXIT_GEAR_OVERRIDE`.
    """
    override_mode = normalize_exit_gear_override(override_raw)
    eff_ny_date = pd.Timestamp(
        (pd.Timestamp(now_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)).date()
    )

    fred_map: Dict[str, pd.Series] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(_fetch_single_fred_series, sid): sid for sid in FRED_SERIES_IDS}
        for f in concurrent.futures.as_completed(futs):
            sid = futs[f]
            try:
                fred_map[sid] = f.result()
            except Exception as exc:
                logger.warning("FRED series %s unavailable: %s", sid, exc)
                fred_map[sid] = pd.Series(dtype=float, name=sid)

    btc_1d = fetch_okx_btc_daily_3yr(session, okx_base_urls, inst_id=btc_inst_id, target_days=1120)

    start_cal = min(pd.Timestamp("2023-01-01"), macro_daily_df.index.min())
    end_cal = max(eff_ny_date, macro_daily_df.index.max())
    cal = pd.date_range(start=start_cal, end=end_cal, freq="D")
    d_df = pd.DataFrame(index=cal)

    # Monthly FRED series reindexed to true calendar Month-Start ('MS') BEFORE shift(12)
    # so any missing FRED observation (e.g. Oct 2025) never shifts YoY into a 13-month diff.
    # Publication lag: +1 month +11 days (~12th of next month, matching BLS CPI/NFP release).
    def _to_monthly_ms(s: pd.Series) -> pd.Series:
        s = s.dropna()
        if s.empty:
            return s
        s = s[~s.index.duplicated(keep="last")].sort_index()
        return s.asfreq("MS")

    cpi = _to_monthly_ms(fred_map.get("CPIAUCSL", pd.Series(dtype=float)))
    core_cpi = _to_monthly_ms(fred_map.get("CPILFESL", pd.Series(dtype=float)))
    payems = _to_monthly_ms(fred_map.get("PAYEMS", pd.Series(dtype=float)))
    unrate = _to_monthly_ms(fred_map.get("UNRATE", pd.Series(dtype=float)))

    m_parts: Dict[str, pd.Series] = {}
    if len(cpi.dropna()) >= 15:
        cpi_yoy = (cpi / cpi.shift(12) - 1.0) * 100.0
        m_parts["cpi_yoy"] = cpi_yoy
        m_parts["cpi_yoy_chg3"] = cpi_yoy - cpi_yoy.shift(3)
    if len(core_cpi.dropna()) >= 15:
        m_parts["core_yoy"] = (core_cpi / core_cpi.shift(12) - 1.0) * 100.0
    if len(payems.dropna()) >= 6:
        m_parts["nfp_3m"] = payems.diff(3) / 3.0
    if len(unrate.dropna()) >= 12:
        m_parts["unrate"] = unrate
        m_parts["sahm_gap"] = unrate - unrate.rolling(12, min_periods=6).min()

    if m_parts:
        m_df = pd.DataFrame(m_parts).dropna(how="all")
        m_df.index = pd.DatetimeIndex(
            [d + pd.DateOffset(months=1) + pd.Timedelta(days=11) for d in m_df.index]
        )
        m_df = m_df[~m_df.index.duplicated(keep="last")].sort_index()
        d_df = d_df.join(m_df, how="left")
        for col in m_df.columns:
            d_df[col] = d_df[col].ffill()

    for col, fallback in [
        ("cpi_yoy", 3.0),
        ("cpi_yoy_chg3", 0.0),
        ("core_yoy", 3.0),
        ("nfp_3m", 100.0),
        ("unrate", 4.1),
        ("sahm_gap", 0.1),
    ]:
        if col not in d_df.columns:
            d_df[col] = fallback
        else:
            d_df[col] = d_df[col].ffill().fillna(fallback)

    # Daily FRED series (with fallback to macro_daily_df WTI / 10Y / DXY if FRED missing)
    for sid in ("DFF", "DGS2", "DGS10", "DFII10", "T10Y2Y", "T5YIE", "T10YIE", "BAMLH0A0HYM2", "DCOILWTICO"):
        s_f = fred_map.get(sid, pd.Series(dtype=float))
        if not s_f.empty:
            d_df[sid] = s_f.reindex(cal).ffill()
        else:
            d_df[sid] = np.nan

    if "CL=F" in macro_daily_df.columns:
        d_df["DCOILWTICO"] = d_df["DCOILWTICO"].fillna(macro_daily_df["CL=F"].reindex(cal).ffill())
    if "^TNX" in macro_daily_df.columns:
        d_df["DGS10"] = d_df["DGS10"].fillna(macro_daily_df["^TNX"].reindex(cal).ffill())
    if "DX-Y.NYB" in macro_daily_df.columns:
        d_df["dxy"] = macro_daily_df["DX-Y.NYB"].reindex(cal).ffill().fillna(103.0)
    else:
        d_df["dxy"] = 103.0
    if "NQ=F" in macro_daily_df.columns:
        d_df["nq_close"] = macro_daily_df["NQ=F"].reindex(cal).ffill()
        d_df["nq_roc5"] = (d_df["nq_close"].pct_change(5) * 100.0).fillna(0.0)
    else:
        d_df["nq_roc5"] = 0.0

    d_df["DGS10"] = d_df["DGS10"].ffill().fillna(4.35)
    d_df["DGS2"] = d_df["DGS2"].fillna(d_df["DGS10"]).ffill().fillna(4.25)
    d_df["DFF"] = d_df["DFF"].ffill().fillna(4.00)
    d_df["T10YIE"] = d_df["T10YIE"].ffill().fillna(2.25)
    d_df["T5YIE"] = d_df["T5YIE"].fillna(d_df["T10YIE"]).ffill().fillna(2.25)
    d_df["DFII10"] = d_df["DFII10"].fillna(d_df["DGS10"] - d_df["T10YIE"]).ffill().fillna(2.00)
    d_df["T10Y2Y"] = d_df["T10Y2Y"].fillna(d_df["DGS10"] - d_df["DGS2"]).ffill().fillna(0.0)
    d_df["BAMLH0A0HYM2"] = d_df["BAMLH0A0HYM2"].ffill().fillna(3.25)
    d_df["DCOILWTICO"] = d_df["DCOILWTICO"].ffill().fillna(75.0)
    d_df["dxy_roc5"] = (d_df["dxy"].pct_change(5) * 100.0).fillna(0.0)
    d_df["oil_roc5"] = (d_df["DCOILWTICO"].pct_change(5) * 100.0).fillna(0.0)

    d_df["fed_hike_spread"] = d_df["DGS2"] - d_df["DFF"]
    d_df["hike_spd_chg15"] = (d_df["fed_hike_spread"] - d_df["fed_hike_spread"].shift(15)).fillna(0.0)
    d_df["hike_spd_max25"] = d_df["fed_hike_spread"].rolling(25, min_periods=5).max().fillna(d_df["fed_hike_spread"])
    d_df["hike_spd_min25"] = d_df["fed_hike_spread"].rolling(25, min_periods=5).min().fillna(d_df["fed_hike_spread"])
    d_df["dgs2_chg5"] = (d_df["DGS2"] - d_df["DGS2"].shift(5)).fillna(0.0)
    d_df["real10_chg5"] = (d_df["DFII10"] - d_df["DFII10"].shift(5)).fillna(0.0)
    oil_min252 = d_df["DCOILWTICO"].rolling(252, min_periods=60).min()
    oil_max252 = d_df["DCOILWTICO"].rolling(252, min_periods=60).max()
    d_df["oil_pct252"] = (
        (d_df["DCOILWTICO"] - oil_min252) / (oil_max252 - oil_min252).replace(0.0, np.nan)
    ).fillna(0.5)
    d_df["t5yie_chg20"] = (d_df["T5YIE"] - d_df["T5YIE"].shift(20)).fillna(0.0)
    d_df["t10yie_chg20"] = (d_df["T10YIE"] - d_df["T10YIE"].shift(20)).fillna(0.0)
    d_df["real10_chg20"] = (d_df["DFII10"] - d_df["DFII10"].shift(20)).fillna(0.0)
    d_df["t10y2y_chg20"] = (d_df["T10Y2Y"] - d_df["T10Y2Y"].shift(20)).fillna(0.0)

    dxy_min120 = d_df["dxy"].rolling(120, min_periods=40).min()
    dxy_max120 = d_df["dxy"].rolling(120, min_periods=40).max()
    d_df["dxy_pos120"] = (
        (d_df["dxy"] - dxy_min120) / (dxy_max120 - dxy_min120).replace(0.0, np.nan)
    ).fillna(0.5)
    d_df["dxy_roc20"] = (d_df["dxy"].pct_change(20) * 100.0).fillna(0.0)

    hy_ma60 = d_df["BAMLH0A0HYM2"].rolling(60, min_periods=20).mean()
    d_df["hy_vs_ma60"] = (d_df["BAMLH0A0HYM2"] - hy_ma60).fillna(0.0)
    d_df["hy_chg20"] = (d_df["BAMLH0A0HYM2"] - d_df["BAMLH0A0HYM2"].shift(20)).fillna(0.0)

    # STRICT shift(1) on daily FRED & cross-asset macro variables so day T never peeks at day T close
    d_lag = d_df.shift(1).ffill()

    # BTC daily spatiotemporal structure (strictly shift(1) by settled UTC/NY day)
    if not btc_1d.empty:
        b_df = btc_1d.copy()
        b_df["close_date"] = (
            (pd.to_datetime(b_df["ts_ms"], unit="ms", utc=True) + pd.Timedelta(days=1))
            .dt.tz_convert(NY_TZ_NAME)
            .dt.tz_localize(None)
            .dt.normalize()
        )
        b_daily = (
            b_df.groupby("close_date")
            .agg({"high": "max", "low": "min", "close": "last"})
            .reindex(cal)
            .ffill()
        )
    else:
        b_daily = pd.DataFrame({"high": 70000.0, "low": 70000.0, "close": 70000.0}, index=cal)

    h120 = b_daily["high"].rolling(120, min_periods=40).max()
    l120 = b_daily["low"].rolling(120, min_periods=40).min()
    b_daily["pos120"] = ((b_daily["close"] - l120) / (h120 - l120).replace(0.0, np.nan)).fillna(0.5)
    b_daily["range14_pct"] = (
        (b_daily["high"].rolling(14, min_periods=7).max() - b_daily["low"].rolling(14, min_periods=7).min())
        / b_daily["close"].replace(0.0, np.nan)
        * 100.0
    ).fillna(15.0)
    b_daily["days_high21"] = (b_daily["pos120"] >= 0.65).astype(float).rolling(21, min_periods=7).sum().fillna(0.0)
    b_daily["days_low21"] = (b_daily["pos120"] <= 0.35).astype(float).rolling(21, min_periods=7).sum().fillna(0.0)
    b_daily["btc_ret20"] = ((b_daily["close"] / b_daily["close"].shift(20) - 1.0) * 100.0).fillna(0.0)
    b_daily["hi_coiled"] = (
        (b_daily["days_high21"].rolling(12, min_periods=1).max() >= 10)
        & (b_daily["range14_pct"].rolling(12, min_periods=1).min() <= 13.5)
    )
    b_daily["lo_coiled"] = (
        (b_daily["days_low21"].rolling(12, min_periods=1).max() >= 12)
        & (b_daily["range14_pct"].rolling(12, min_periods=1).min() <= 12.5)
    )
    b_lag = b_daily[["close", "pos120", "range14_pct", "days_high21", "days_low21", "btc_ret20", "hi_coiled", "lo_coiled"]].shift(1).ffill()

    st = d_lag.join(b_lag)
    st["score_lag1"] = macro_daily_df["score_lag1"].reindex(cal).ffill().fillna(0.0)
    st["dff_chg60"] = (st["DFF"] - st["DFF"].shift(60)).fillna(0.0)
    st["cpi_cooling"] = (st["cpi_yoy"] < st["cpi_yoy"].shift(35)) | (st["t10yie_chg20"] <= -0.05)

    # Strictly zero-lookahead Leading Inflection Series (computed on shift(1)-lagged `st`)
    rate_lead = np.where(
        (st["hike_spd_chg15"] <= -0.10) | ((st["fed_hike_spread"] - st["hike_spd_max25"]) <= -0.15),
        1.5,
        np.where((st["hike_spd_chg15"] >= 0.10) | (st["dgs2_chg5"] >= 0.10), -1.5, 0.0),
    )
    real_lead = np.where(st["real10_chg5"] <= -0.05, 1.0, np.where(st["real10_chg5"] >= 0.05, -1.0, 0.0))
    nq_lead = np.where(st["nq_roc5"] >= 2.0, 1.2, np.where(st["nq_roc5"] <= -2.0, -1.2, 0.0))
    dxy_lead = np.where(st["dxy_roc5"] <= -0.5, 1.0, np.where(st["dxy_roc5"] >= 0.5, -1.0, 0.0))
    oil_lead = np.where(
        st["oil_roc5"] <= -3.0,
        0.8,
        np.where((st["oil_roc5"] >= 3.0) | (st["DCOILWTICO"] >= 80.0), -0.8, 0.0),
    )
    st["lead_inflect_score_lag1"] = rate_lead + real_lead + nq_lead + dxy_lead + oil_lead
    st["lead_bull_inflect_lag1"] = (st["lead_inflect_score_lag1"] >= 1.2) & (st["hy_vs_ma60"] < 0.35)
    st["lead_bear_inflect_lag1"] = st["lead_inflect_score_lag1"] <= -1.2

    # Strictly zero-lookahead 5-Link Structural Macro Causal Chain flags (on shift(1)-lagged `st`)
    oil_hi60 = st["DCOILWTICO"].rolling(60, min_periods=20).max()
    oil_lo60 = st["DCOILWTICO"].rolling(60, min_periods=20).min()
    st["oil_from_hi60_pct"] = ((st["DCOILWTICO"] / oil_hi60.replace(0.0, np.nan) - 1.0) * 100.0).fillna(0.0)
    st["oil_from_lo60_pct"] = ((st["DCOILWTICO"] / oil_lo60.replace(0.0, np.nan) - 1.0) * 100.0).fillna(0.0)

    infl_hot = (st["oil_from_lo60_pct"] >= 15.0) | (st["DCOILWTICO"] >= 85.0) | ((st["cpi_yoy"] >= 3.4) & (st["T5YIE"] >= 2.30))
    infl_cool = (st["oil_from_hi60_pct"] <= -12.0) | (st["DCOILWTICO"] <= 72.0) | (st["T5YIE"] <= 2.25)
    jobs_firm = (st["unrate"] <= 4.3) & (st["nfp_3m"] >= 35.0)
    fed_tight = (st["fed_hike_spread"] >= 0.15) | (st["DFII10"] >= 2.25)
    fed_ease = (st["fed_hike_spread"] <= -0.15) | (st["real10_chg20"] <= -0.12)

    st["chain_top_short_lag1"] = infl_hot & jobs_firm & fed_tight & (st["pos120"] >= 0.50)
    st["chain_bot_long_lag1"] = infl_cool & fed_ease & (st["pos120"] <= 0.55) & (st["hy_vs_ma60"] < 0.35)
    st["chain_late_bear_lag1"] = infl_cool & fed_tight & (st["pos120"] <= 0.25)

    # ==========================================================================
    # 4-Dimensional De-Duplicated Transmission + Cross-Counterbalance Veto
    # + Forward Expectation Acceleration vs. Priced-In Exhaustion ("Buy Rumor, Sell News")
    # ==========================================================================
    cpi_yoy_a = st["cpi_yoy"].to_numpy()
    cpi_chg3_a = st["cpi_yoy_chg3"].to_numpy()
    oil_a = st["DCOILWTICO"].to_numpy()
    oil_pct_a = st["oil_pct252"].to_numpy()
    hike_spd_a = st["fed_hike_spread"].to_numpy()
    hike_chg15_a = st["hike_spd_chg15"].to_numpy()
    hike_max25_a = st["hike_spd_max25"].to_numpy()
    hike_min25_a = st["hike_spd_min25"].to_numpy()
    dgs2_chg5_a = st["dgs2_chg5"].to_numpy()
    real_chg5_a = st["real10_chg5"].to_numpy()
    dff_chg60_a = st["dff_chg60"].to_numpy()
    dfii10_a = st["DFII10"].to_numpy()
    real_chg20_a = st["real10_chg20"].to_numpy()
    t10y2y_chg20_a = st["t10y2y_chg20"].to_numpy()
    nfp3_a = st["nfp_3m"].to_numpy()
    unr_a = st["unrate"].to_numpy()
    sahm_a = st["sahm_gap"].to_numpy()
    dxy_pos_a = st["dxy_pos120"].to_numpy()
    dxy_roc_a = st["dxy_roc20"].to_numpy()
    hy_oas_a = st["BAMLH0A0HYM2"].to_numpy()
    hy_vs_ma_a = st["hy_vs_ma60"].to_numpy()
    hy_chg_a = st["hy_chg20"].to_numpy()

    jobs_strong = (unr_a <= 4.3) & (nfp3_a >= 40.0)
    jobs_cracking = (nfp3_a < 0.0) | (sahm_a >= 0.40) | ((t10y2y_chg20_a >= 0.20) & (nfp3_a < 35.0))

    # Dim 1: De-duplicated Inflation -> Forward Rate Expectation Slope & Rollover (max 2.0 pts)
    bear_pts = np.zeros(len(st))
    bull_pts = np.zeros(len(st))

    infl_hot = (cpi_yoy_a >= 3.15) | (cpi_chg3_a >= 0.30) | (oil_a >= 82.0) | (oil_pct_a >= 0.72)
    infl_sticky = (cpi_yoy_a >= 2.95) | (oil_a >= 78.0)

    # Priced-In Peak/Trough Rollover: market already front-ran hikes/cuts and 2Y yield is reversing!
    hawk_rollover = (hike_max25_a >= 0.30) & ((hike_spd_a - hike_max25_a) <= -0.16) & (dgs2_chg5_a <= -0.05)
    dove_rollover = (hike_min25_a <= -0.35) & ((hike_spd_a - hike_min25_a) >= 0.18) & (dgs2_chg5_a >= 0.06)

    rate_hawkish_static = (hike_spd_a >= 0.15) | ((dfii10_a >= 2.15) & (real_chg20_a >= 0.08))
    rate_hawkish = (rate_hawkish_static & (~hawk_rollover)) | (hike_chg15_a >= 0.16)
    rate_extreme_hawk = (hike_spd_a >= 0.45) | (dfii10_a >= 2.40)

    bear_pts += np.where(infl_hot, 0.75, np.where(infl_sticky, 0.35, 0.0))
    bear_pts += np.where(rate_hawkish, 0.75, np.where(hike_spd_a >= -0.20, 0.25, 0.0))
    bear_pts += np.where(infl_hot & rate_extreme_hawk & (~hawk_rollover), 0.50, 0.0)

    infl_benign = ((cpi_yoy_a <= 2.80) & (cpi_chg3_a <= 0.15)) | ((oil_a <= 72.0) & (cpi_yoy_a <= 3.00))
    rate_dovish_static = (~jobs_cracking) & ((hike_spd_a <= -0.30) | (dff_chg60_a <= -0.20) | (real_chg20_a <= -0.12) | (dfii10_a <= 1.80))
    rate_dovish = (rate_dovish_static & (~dove_rollover)) | ((~jobs_cracking) & (hike_chg15_a <= -0.16))
    rate_strong_dove = (~jobs_cracking) & ((hike_spd_a <= -0.50) | (dff_chg60_a <= -0.20))

    bull_pts += np.where(infl_benign, 0.85, 0.0)
    bull_pts += np.where(rate_dovish, 0.85, 0.0)
    bull_pts += np.where(infl_benign & rate_strong_dove & (~dove_rollover), 0.45, 0.0)

    # Dim 2: Labor x Inflation Cross-Counterbalance Matrix
    bear_pts += np.where(infl_hot & jobs_strong, 0.85, 0.0)
    bear_pts += np.where(jobs_cracking, 0.90, 0.0)
    bull_pts += np.where(infl_benign & jobs_strong & (~jobs_cracking), 0.75, 0.0)
    stagflation_tug = (cpi_yoy_a >= 3.15) & (~jobs_strong) & (~jobs_cracking) & (hike_spd_a < 0.35)
    bear_pts -= np.where(stagflation_tug, 0.40, 0.0)
    bull_pts -= np.where(stagflation_tug, 0.40, 0.0)

    # Dim 3: DXY & High-Yield Credit Spread Orthogonal Gates + One-Vote Vetoes
    bear_pts += np.where((dxy_pos_a >= 0.72) | (dxy_roc_a >= 1.8), 0.75, 0.0)
    bull_pts += np.where((dxy_pos_a <= 0.30) | (dxy_roc_a <= -1.5), 0.75, 0.0)
    bear_pts += np.where((hy_vs_ma_a >= 0.25) | (hy_chg_a >= 0.30) | (hy_oas_a >= 3.65), 0.75, 0.0)
    bull_pts += np.where((hy_vs_ma_a <= -0.08) & (hy_chg_a <= 0.10), 0.60, 0.0)

    veto_long = (hy_chg_a >= 0.38) | (hy_vs_ma_a >= 0.35) | ((dxy_pos_a >= 0.85) & (dxy_roc_a >= 1.5))
    veto_short = (hy_vs_ma_a <= -0.20) & (dxy_pos_a <= 0.20)

    pos_arr = st["pos120"].to_numpy()
    ret20_arr = st["btc_ret20"].to_numpy()

    # "Buy the Rumor, Sell the News" Priced-In Divergence Brake (BTC front-ran while 2Y & 10Y Real Yields reverse)
    sell_news_long = (pos_arr >= 0.78) & (ret20_arr >= 11.0) & (dgs2_chg5_a >= 0.08) & (real_chg5_a >= 0.06)
    sell_news_short = (pos_arr <= 0.25) & (ret20_arr <= -11.0) & (dgs2_chg5_a <= -0.08) & (real_chg5_a <= -0.06)

    st["bear_macro_pts"] = bear_pts
    st["bull_macro_pts"] = bull_pts
    st["net_macro"] = st["bull_macro_pts"] - st["bear_macro_pts"]
    st["veto_long"] = veto_long
    st["veto_short"] = veto_short
    st["stagflation_tug"] = stagflation_tug
    st["hawk_rollover"] = hawk_rollover
    st["dove_rollover"] = dove_rollover
    st["sell_news_long"] = sell_news_long
    st["sell_news_short"] = sell_news_short

    # Dim 4: Causal forward Wave-Latch state machine (strictly sequential, zero look-ahead)
    bf_short = np.zeros(len(st), dtype=bool)
    bf_long = np.zeros(len(st), dtype=bool)
    s_exh_arr = np.zeros(len(st), dtype=bool)
    l_exh_arr = np.zeros(len(st), dtype=bool)
    s_latch = 0
    l_latch = 0

    bear_arr = st["bear_macro_pts"].to_numpy()
    bull_arr = st["bull_macro_pts"].to_numpy()
    net_arr = st["net_macro"].to_numpy()
    sc_arr = st["score_lag1"].to_numpy()
    hi_c_arr = st["hi_coiled"].fillna(False).to_numpy()
    lo_c_arr = st["lo_coiled"].fillna(False).to_numpy()
    cool_arr = st["cpi_cooling"].fillna(False).to_numpy()

    for idx in range(len(st)):
        pos_v = pos_arr[idx]
        ret20_v = ret20_arr[idx]
        if math.isnan(pos_v) or math.isnan(bear_arr[idx]):
            continue

        s_exh = ((pos_v <= 0.18) and (ret20_v <= -18.0)) or bool(sell_news_short[idx]) or bool(hawk_rollover[idx] and pos_v <= 0.35)
        s_exh_arr[idx] = s_exh
        s_trig = (not veto_short[idx]) and (not s_exh) and (bear_arr[idx] >= 2.5) and (net_arr[idx] <= -1.0) and bool(hi_c_arr[idx])
        if s_exh or sc_arr[idx] >= 4.0 or veto_short[idx]:
            s_latch = 0
        elif s_trig:
            s_latch = 28
        elif s_latch > 0:
            s_latch -= 1
        bf_short[idx] = s_latch > 0

        l_exh = ((pos_v >= 0.90) and (ret20_v >= 24.0)) or bool(sell_news_long[idx]) or bool(dove_rollover[idx] and pos_v >= 0.70)
        l_exh_arr[idx] = l_exh
        l_trig_bull = (not veto_long[idx]) and (not l_exh) and (bull_arr[idx] >= 2.5) and (net_arr[idx] >= 1.2) and bool(hi_c_arr[idx])
        marginal_relief = bool(cool_arr[idx]) or (real_chg20_a[idx] <= -0.08) or (dxy_roc_a[idx] <= -1.0)
        l_trig_bottom = (not veto_long[idx]) and (not l_exh) and bool(lo_c_arr[idx]) and marginal_relief and (sc_arr[idx] >= 2.0)
        if l_exh or sc_arr[idx] <= -4.0 or veto_long[idx]:
            l_latch = 0
        elif l_trig_bull or l_trig_bottom:
            l_latch = 28
        elif l_latch > 0:
            l_latch -= 1
        bf_long[idx] = l_latch > 0

    st["big_fish_short_lag1"] = bf_short
    st["big_fish_long_lag1"] = bf_long
    st["short_exhausted"] = s_exh_arr
    st["long_exhausted"] = l_exh_arr

    ref_row = st.loc[eff_ny_date] if eff_ny_date in st.index else st.iloc[-1]
    ref_dt = eff_ny_date if eff_ny_date in st.index else st.index[-1]

    auto_l = bool(ref_row["big_fish_long_lag1"])
    auto_s = bool(ref_row["big_fish_short_lag1"])
    if override_mode == "CHOP_HARVEST":
        eff_l, eff_s = False, False
    elif override_mode == "BIG_FISH":
        eff_l, eff_s = True, True
    elif override_mode == "BIG_FISH_LONG":
        eff_l, eff_s = True, False
    elif override_mode == "BIG_FISH_SHORT":
        eff_l, eff_s = False, True
    else:
        eff_l, eff_s = auto_l, auto_s

    if eff_l and eff_s:
        gear_code = "BIG_FISH_BOTH"
        gear_lbl = "🐋 大魚獵殺檔（多空雙向爆發警戒）"
    elif eff_l:
        gear_code = "BIG_FISH_LONG"
        gear_lbl = "🐋 大魚獵殺檔（多頭大魚時空亮燈・做多長抱）"
    elif eff_s:
        gear_code = "BIG_FISH_SHORT"
        gear_lbl = "🐋 大魚獵殺檔（空頭大魚時空亮燈・做空長抱）"
    else:
        gear_code = "CHOP_HARVEST"
        gear_lbl = "🐟 震盪收割檔（非大魚時空・0.80R 有賺先收／不放到虧損）"

    bear_v = float(ref_row["bear_macro_pts"])
    bull_v = float(ref_row["bull_macro_pts"])
    pos_pct = float(ref_row["pos120"]) * 100.0
    ret20_p = float(ref_row["btc_ret20"])
    spd_v = float(ref_row["fed_hike_spread"])
    real10_v = float(ref_row["DFII10"])
    dxy_v = float(ref_row["dxy"])
    dxy_p_v = float(ref_row["dxy_pos120"])
    hy_v = float(ref_row["BAMLH0A0HYM2"])
    hy_ma_v = float(ref_row["hy_vs_ma60"])
    veto_l_b = bool(ref_row["veto_long"])
    veto_s_b = bool(ref_row["veto_short"])
    stag_b = bool(ref_row["stagflation_tug"])
    t5yie_v = float(ref_row["T5YIE"])
    t5yie_chg20_v = float(ref_row["t5yie_chg20"])
    hike_chg15_v = float(ref_row["hike_spd_chg15"])
    hike_max25_v = float(ref_row["hike_spd_max25"])
    hike_min25_v = float(ref_row["hike_spd_min25"])
    dgs2_chg5_v = float(ref_row["dgs2_chg5"])
    real10_chg5_v = float(ref_row["real10_chg5"])
    hawk_roll_b = bool(ref_row["hawk_rollover"])
    dove_roll_b = bool(ref_row["dove_rollover"])
    sn_long_b = bool(ref_row["sell_news_long"])
    sn_short_b = bool(ref_row["sell_news_short"])
    peak_delta25_v = (spd_v - hike_max25_v) if spd_v >= 0.0 else (spd_v - hike_min25_v)

    if sn_long_b:
        exp_phase_zh = "⚠️ 多頭偷跑後美債殖利率反彈（防利多出盡／賣事實煞車）"
    elif sn_short_b:
        exp_phase_zh = "⚠️ 空頭提前宣洩後美債殖利率回落（防利空出盡煞車）"
    elif hawk_roll_b:
        exp_phase_zh = f"📉 鷹派加息預期見頂鈍化（2Y利差自25日高點回落 {spd_v - hike_max25_v:+.2f}%，緊縮已 Priced-in）"
    elif dove_roll_b:
        exp_phase_zh = f"📈 鴿派降息預期見底反彈（2Y利差自25日低點回升 {spd_v - hike_min25_v:+.2f}%，降息已 Priced-in）"
    elif hike_chg15_v >= 0.16:
        exp_phase_zh = f"🔥 華爾街提前炒作鷹派緊縮（15日利率預期急升 {hike_chg15_v:+.2f}%）"
    elif hike_chg15_v <= -0.16:
        exp_phase_zh = f"🕊️ 華爾街提前搶跑降息寬鬆（15日利率預期急降 {hike_chg15_v:+.2f}%）"
    elif (spd_v - hike_max25_v) <= -0.15 and spd_v >= 0.15:
        exp_phase_zh = f"⚖️ 靜態利率仍偏鷹，但預期已自25日高點回落 {spd_v - hike_max25_v:+.2f}%（邊際鈍化）"
    else:
        exp_phase_zh = "⚖️ 利率與通膨預期斜率平穩（無極端偷跑背離）"

    cal_surprise_zh = summarize_calendar_expectation_context(
        calendar_items, now_utc, btc_ret20_pct=ret20_p, btc_pos120=float(ref_row["pos120"])
    )

    veto_note = ""
    if veto_l_b:
        veto_note = f"｜🛡️ 制衡煞車生效：強美元(DXY {dxy_v:.1f}·{dxy_p_v*100:.0f}%位階)或信用利差擴大(HY {hy_v:.2f}%)一票否決多頭大魚"
    elif stag_b:
        veto_note = "｜⚖️ 通膨與就業互相制衡拉鋸（聯準會按兵觀望期），強制壓回震盪收割"

    if override_mode != "AUTO":
        reason_zh = f"手動覆蓋開關已啟用（EXIT_GEAR_OVERRIDE={override_mode}）｜自動雷達原判讀：多頭大魚={'亮燈' if auto_l else '熄燈'}、空頭大魚={'亮燈' if auto_s else '熄燈'}。"
    elif eff_s and not eff_l:
        reason_zh = (
            f"四維緊縮共振＋預期未鈍化（空頭壓力 {bear_v:.1f} 分：2Y利差 {spd_v:+.2f}%[15日{hike_chg15_v:+.2f}%] · 10Y實質 {real10_v:.2f}% · 5Y通膨預期 {t5yie_v:.2f}% · DXY {dxy_v:.1f} · HY利差 {hy_v:.2f}%）"
            f"＋ BTC 高位橫盤蓄積破位（120日位階 {pos_pct:.0f}%）➔ 做空單自動啟用 2.5x ATR 大魚長抱，做多單維持震盪快收。"
        )
    elif eff_l and not eff_s:
        reason_zh = (
            f"大盤蓄力完成（120日位階 {pos_pct:.0f}% · 14日振幅 {float(ref_row['range14_pct']):.1f}%）＋ 寬鬆預期順風且信用利差平穩（多頭推力 {bull_v:.1f} 分 · 2Y利差15日 {hike_chg15_v:+.2f}% · HY利差 {hy_v:.2f}%）"
            f"➔ 做多單自動啟用 2.5x ATR 大魚長抱，做空單維持震盪快收。"
        )
    elif bool(ref_row["short_exhausted"]):
        exh_tag = (
            "空頭提前偷跑後美債殖利率已回落（利空出盡煞車）"
            if sn_short_b
            else ("鷹派加息預期已見頂鈍化（Priced-in 回落）" if hawk_roll_b else f"BTC 已跌入 120 日底部區（{pos_pct:.0f}% 分位、20日已宣洩 {ret20_p:+.1f}%）")
        )
        reason_zh = (
            f"雖然靜態總經仍偏緊縮（空頭壓力 {bear_v:.1f} 分：10Y實質 {real10_v:.2f}% · DXY {dxy_v:.1f} · HY利差 {hy_v:.2f}%），"
            f"但{exh_tag}，主跌大魚預期已充分定價進入震盪期{veto_note} ➔ 自動熄燈切回【震盪收割檔】，有盈利先落袋！"
        )
    elif bool(ref_row["long_exhausted"]):
        exh_l_tag = (
            "多頭偷跑後美債殖利率逆勢反彈（防利多出盡／賣事實煞車）"
            if sn_long_b
            else ("鴿派降息預期已見底鈍化（Priced-in 反彈）" if dove_roll_b else f"BTC 已急漲至 120 日極高位區（{pos_pct:.0f}% 分位、20日已噴發 {ret20_p:+.1f}%）")
        )
        reason_zh = (
            f"{exh_l_tag}，主升大魚預期已提前定價完畢進入高檔震盪期 ➔ 自動熄燈切回【震盪收割檔】，有盈利先落袋！"
        )
    else:
        reason_zh = (
            f"四維交叉制衡＋預期斜率判讀為非單邊大魚期（空頭壓力 {bear_v:.1f} 分 vs 多頭推力 {bull_v:.1f} 分｜{exp_phase_zh}｜BTC 120日位階 {pos_pct:.0f}%）{veto_note}"
            f" ➔ 預設執行【震盪收割檔】：0.80R 自動減半鎖定整筆必賺（同步提供 0.65R 快收價）＋衝高橫盤 6 根自動平倉。"
        )

    logger.info(
        "Spatiotemporal Big-Fish Radar v2.3 (%s, override=%s): %s | Bear=%.2f Bull=%.2f | HikeSpd=%+.2f%%(15d=%+.2f%%) T5YIE=%.2f%% DXY=%.2f(%.0f%%) HY=%.2f%% | BTC=$%.0f (pos120=%.0f%%, ret20=%+.1f%%)",
        ref_dt.strftime("%Y-%m-%d"), override_mode, gear_code, bear_v, bull_v,
        spd_v, hike_chg15_v, t5yie_v, dxy_v, dxy_p_v * 100.0, hy_v, float(ref_row["close"]), pos_pct, ret20_p,
    )

    fed_speak_snap = fetch_fed_speak_radar(session=session, now_utc=now_utc)
    fed_watch_snap = fetch_cme_fedwatch_futures(now_utc=now_utc, current_ffr=float(ref_row["DFF"]))

    return SpatiotemporalRadarSnapshot(
        daily_df=st,
        ref_date_str=ref_dt.strftime("%Y-%m-%d"),
        override_mode=override_mode,
        auto_big_fish_long=auto_l,
        auto_big_fish_short=auto_s,
        eff_big_fish_long=eff_l,
        eff_big_fish_short=eff_s,
        bear_macro_pts=bear_v,
        bull_macro_pts=bull_v,
        net_macro_pts=float(ref_row["net_macro"]),
        fed_funds_rate=float(ref_row["DFF"]),
        us2y_yield=float(ref_row["DGS2"]),
        fed_hike_spread=spd_v,
        cpi_yoy_pct=float(ref_row["cpi_yoy"]),
        core_cpi_yoy_pct=float(ref_row["core_yoy"]),
        cpi_cooling=bool(ref_row["cpi_cooling"]),
        nfp_3m_avg_k=float(ref_row["nfp_3m"]),
        unrate_pct=float(ref_row["unrate"]),
        wti_oil_usd=float(ref_row["DCOILWTICO"]),
        oil_pct252=float(ref_row["oil_pct252"]),
        btc_close_lag1=float(ref_row["close"]),
        btc_pos120=float(ref_row["pos120"]),
        btc_range14_pct=float(ref_row["range14_pct"]),
        btc_hi_days21=int(round(float(ref_row["days_high21"]))),
        btc_lo_days21=int(round(float(ref_row["days_low21"]))),
        btc_ret20_pct=ret20_p,
        btc_hi_coiled=bool(ref_row["hi_coiled"]),
        btc_lo_coiled=bool(ref_row["lo_coiled"]),
        short_exhausted=bool(ref_row["short_exhausted"]),
        long_exhausted=bool(ref_row["long_exhausted"]),
        active_gear_code=gear_code,
        active_gear_label_zh=gear_lbl,
        verdict_reason_zh=reason_zh,
        us10y_real_yield=real10_v,
        us10y_2y_spread=float(ref_row["T10Y2Y"]),
        dxy_close=dxy_v,
        dxy_pos120=dxy_p_v,
        hy_credit_spread=hy_v,
        hy_vs_ma60=hy_ma_v,
        veto_long_active=veto_l_b,
        veto_short_active=veto_s_b,
        stagflation_tug_active=stag_b,
        t5yie_pct=t5yie_v,
        t5yie_chg20=t5yie_chg20_v,
        hike_spd_chg15=hike_chg15_v,
        hike_spd_peak_delta25=peak_delta25_v,
        dgs2_chg5=dgs2_chg5_v,
        real10_chg5=real10_chg5_v,
        hawk_priced_in_rollover=hawk_roll_b,
        dove_priced_in_rollover=dove_roll_b,
        sell_news_long_active=sn_long_b,
        sell_news_short_active=sn_short_b,
        expectation_phase_zh=exp_phase_zh,
        calendar_surprise_zh=cal_surprise_zh,
        fed_speak=fed_speak_snap,
        fed_watch=fed_watch_snap,
    )


def _short_bar_label(bar_str: str) -> str:
    """Shorten '2026-12-21 12:00 UTC+8' -> '12-21 12:00' for compact UI labels."""
    s = (bar_str or "").strip().replace(" UTC+8", "")
    m = re.match(r"^\d{4}-(\d{2}-\d{2}\s+\d{2}:\d{2})", s)
    return m.group(1) if m else s


MACRO_HISTORY_MAX_BARS = 180
_MACRO_HISTORY_FIELDS = (
    "bias_score",
    "macro_score",
    "gold_score",
    "wti_oil",
    "real10",
    "dxy",
    "hy_oas",
    "vix",
    "fw_hike_prob",
    "fed_speak",
    "btc_pos120",
)


def _canonical_4h_ts(bar_close_tw: Optional[str], updated_tw: Optional[str]) -> str:
    """Normalize a 4H bar or legacy timestamp into canonical 'YYYY-MM-DD HH:MM' (UTC+8)."""
    s = str(bar_close_tw or "").strip().replace(" UTC+8", "")
    m = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}):(\d{2})", s)
    if m:
        h_floor = (int(m.group(2)) // 4) * 4
        return f"{m.group(1)} {h_floor:02d}:00"
    s2 = str(updated_tw or "").strip().replace(" UTC+8", "")
    m2 = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}):(\d{2})", s2)
    if m2:
        h_floor = (int(m2.group(2)) // 4) * 4
        return f"{m2.group(1)} {h_floor:02d}:00"
    return ""


def _clean_num(val: Any, ndigits: int = 2) -> Optional[float]:
    """Return a finite rounded float or None (prevents NaN/Infinity in JSON)."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, ndigits)


def _snapshot_to_history_row(st: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract normalized trend fields from a macro state snapshot dict."""
    if not isinstance(st, dict):
        return None
    ts = _canonical_4h_ts(st.get("bar_close_tw"), st.get("updated_tw"))
    if not ts:
        return None
    row: Dict[str, Any] = {
        "ts": ts,
        "bar_close_tw": f"{ts} UTC+8",
    }
    for k in _MACRO_HISTORY_FIELDS:
        row[k] = _clean_num(st.get(k), 2)
    return row


def _update_macro_history(
    curr_state: Dict[str, Any],
    prev_state: Optional[Dict[str, Any]],
    persist: bool = True,
) -> List[Dict[str, Any]]:
    """
    Maintain rolling 4H macro snapshot history in docs/macro_history.json.
    Updates in-place per canonical 4H bar; never writes when persist=False.
    """
    hist_path = BASE_DIR / "docs" / "macro_history.json"
    by_ts: Dict[str, Dict[str, Any]] = {}

    if hist_path.exists():
        try:
            raw_list = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(raw_list, list):
                for item in raw_list:
                    norm = _snapshot_to_history_row(item) if isinstance(item, dict) else None
                    if norm is None:
                        continue
                    prev_entry = by_ts.get(norm["ts"], {})
                    for k in _MACRO_HISTORY_FIELDS:
                        if norm[k] is None and k in prev_entry:
                            norm[k] = prev_entry[k]
                    by_ts[norm["ts"]] = norm
        except Exception as exc:
            logger.debug("macro_history.json read skipped: %s", exc)

    if not by_ts and isinstance(prev_state, dict):
        p_row = _snapshot_to_history_row(prev_state)
        if p_row is not None:
            by_ts[p_row["ts"]] = p_row

    c_row = _snapshot_to_history_row(curr_state)
    if c_row is not None:
        existing = by_ts.get(c_row["ts"], {})
        for k in _MACRO_HISTORY_FIELDS:
            if c_row[k] is None and k in existing:
                c_row[k] = existing[k]
        by_ts[c_row["ts"]] = c_row

    rows = sorted(by_ts.values(), key=lambda r: r["ts"])[-MACRO_HISTORY_MAX_BARS:]
    if persist:
        try:
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            hist_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("macro_history.json write skipped: %s", exc)
    return rows


def _compute_macro_bias_and_delta(
    radar: SpatiotemporalRadarSnapshot,
    macro_snap: Any,
    vix_snap: Any,
    persist: bool = True,
    bar_key: Optional[str] = None,
    gold_radar: Any = None,
) -> Dict[str, Any]:
    """
    Compute an at-a-glance Bullish/Bearish verdict and compare against the previous
    4H-anchored snapshot (docs/last_macro_state.json) so reruns within the same 4H bar
    never wipe out the comparison baseline.
    """
    state_path = BASE_DIR / "docs" / "last_macro_state.json"
    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    oil_comp = comps.get("CL=F", {}) if isinstance(comps, dict) else {}
    oil_roc5 = float(oil_comp.get("roc5_pct", 0.0)) if isinstance(oil_comp, dict) else 0.0
    fs_score = float(radar.fed_speak.stance_score) if radar.fed_speak else 0.0
    fw_hike = float(radar.fed_watch.next_hike_prob_pct) if radar.fed_watch else 0.0
    fw_6m = float(radar.fed_watch.six_m_hikes_priced) if radar.fed_watch else (radar.fed_hike_spread / 0.25)
    fw_5d_bps = float(radar.fed_watch.five_d_chg_bps) if radar.fed_watch else 0.0
    vix_val = float(getattr(vix_snap, "close", 18.0)) if vix_snap is not None else 18.0
    gold_score: Optional[float] = (
        round(float(gold_radar.gold_score_lag1), 2) if gold_radar is not None else None
    )

    # Unified signed bias score: negative = 利空 (bearish), positive = 利多 (bullish), range -10..+10
    radar_net = float(radar.bull_macro_pts - radar.bear_macro_pts)  # e.g. 0.85 - 4.35 = -3.50
    unified_bias = round(
        max(-10.0, min(10.0, macro_score * 0.55 + radar_net * 0.95 - fs_score * 0.55 - fw_6m * 0.45)),
        2,
    )

    norm_bar_key = (bar_key or "").strip()
    curr_state: Dict[str, Any] = {
        "bar_close_tw": norm_bar_key,
        "updated_tw": datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M"),
        "bias_score": unified_bias,
        "macro_score": round(macro_score, 1),
        "bear_pts": round(radar.bear_macro_pts, 2),
        "bull_pts": round(radar.bull_macro_pts, 2),
        "wti_oil": round(float(radar.wti_oil_usd), 2),
        "cpi": round(radar.cpi_yoy_pct, 2),
        "fed_speak": round(fs_score, 2),
        "fw_hike_prob": round(fw_hike, 0),
        "fw_6m_hikes": round(fw_6m, 2),
        "real10": round(radar.us10y_real_yield, 2),
        "dxy": round(radar.dxy_close, 2),
        "hy_oas": round(radar.hy_credit_spread, 2),
        "vix": round(vix_val, 2),
        "btc_pos120": round(radar.btc_pos120 * 100.0, 1),
        "gold_score": gold_score,
    }

    loaded: Optional[Dict[str, Any]] = None
    if state_path.exists():
        try:
            raw_loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw_loaded, dict):
                loaded = raw_loaded
        except Exception:
            loaded = None

    # 4H-bar-anchored baseline selection: same 4H bar keeps prev_4h_snapshot frozen
    prev_state: Optional[Dict[str, Any]] = None
    if loaded is not None:
        nested_prev = loaded.get("prev_4h_snapshot")
        curr_4h = _canonical_4h_ts(norm_bar_key, None) if norm_bar_key else ""
        loaded_4h = _canonical_4h_ts(loaded.get("bar_close_tw"), loaded.get("updated_tw"))
        if norm_bar_key:
            if loaded.get("bar_close_tw") == norm_bar_key or (curr_4h and loaded_4h == curr_4h):
                if isinstance(nested_prev, dict) and "bias_score" in nested_prev:
                    nested_4h = _canonical_4h_ts(nested_prev.get("bar_close_tw"), nested_prev.get("updated_tw"))
                    if not curr_4h or nested_4h != curr_4h:
                        prev_state = dict(nested_prev)
                    else:
                        # Self-heal if an earlier 15m run overwrote nested_prev with the same 4H bucket
                        healed: Optional[Dict[str, Any]] = None
                        hist_path = BASE_DIR / "docs" / "macro_history.json"
                        if hist_path.exists():
                            try:
                                raw_hist = json.loads(hist_path.read_text(encoding="utf-8"))
                                if isinstance(raw_hist, list):
                                    cand_rows: List[Dict[str, Any]] = []
                                    for item in raw_hist:
                                        norm = _snapshot_to_history_row(item) if isinstance(item, dict) else None
                                        if norm is not None and norm["ts"] < curr_4h and norm.get("bias_score") is not None:
                                            cand_rows.append(norm)
                                    if cand_rows:
                                        cand_rows.sort(key=lambda r: r["ts"])
                                        healed = dict(cand_rows[-1])
                            except Exception:
                                healed = None
                        prev_state = healed if healed is not None else dict(nested_prev)
            elif "bias_score" in loaded:
                prev_state = {k: v for k, v in loaded.items() if k != "prev_4h_snapshot"}
        else:
            if isinstance(nested_prev, dict) and "bias_score" in nested_prev:
                prev_state = dict(nested_prev)
            elif "bias_score" in loaded:
                prev_state = {k: v for k, v in loaded.items() if k != "prev_4h_snapshot"}

    if prev_state is not None and prev_state.get("bar_close_tw"):
        p4 = _canonical_4h_ts(prev_state.get("bar_close_tw"), prev_state.get("updated_tw"))
        if p4:
            prev_state = dict(prev_state)
            prev_state["bar_close_tw"] = f"{p4} UTC+8"

    if persist:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            to_save = dict(curr_state)
            if prev_state is not None:
                to_save["prev_4h_snapshot"] = prev_state
                to_save["prev_updated_tw"] = prev_state.get("bar_close_tw") or prev_state.get("updated_tw")
            state_path.write_text(json.dumps(to_save, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    history_4h = _update_macro_history(curr_state, prev_state, persist=persist)

    # Determine overall direction (利空 / 利多 / 中性)
    if unified_bias <= -1.5:
        dir_code, dir_lbl, dir_cls = "BEAR", "🔴 偏空（利空主導）", "badge-red"
    elif unified_bias >= 1.5:
        dir_code, dir_lbl, dir_cls = "BULL", "🟢 偏多（利多主導）", "badge-green"
    else:
        dir_code, dir_lbl, dir_cls = "NEUTRAL", "🟡 中性拉鋸（多空互抵）", "badge-amber"

    # Compute vs-last-4H-bar delta (fallback to 5d/15d momentum if no prior snapshot exists)
    used_prev = False
    delta_bias = 0.0
    prev_label_ref = "近 5~15 日動能"
    if prev_state is not None:
        delta_bias = round(unified_bias - float(prev_state.get("bias_score", unified_bias)), 2)
        if prev_state.get("bar_close_tw"):
            prev_label_ref = f"上根 4H ({_short_bar_label(str(prev_state.get('bar_close_tw')))})"
        elif prev_state.get("updated_tw"):
            prev_label_ref = f"上次基準 ({prev_state.get('updated_tw')})"
        used_prev = True

    if not used_prev:
        mom_delta = -(fw_5d_bps / 25.0) * 0.5 - radar.hike_spd_chg15 * 1.2 - (float(getattr(vix_snap, "roc5_pct", 0.0)) / 20.0 if vix_snap else 0.0)
        delta_bias = round(mom_delta, 2)

    if dir_code == "BEAR":
        if delta_bias <= -0.20:
            trend_lbl, trend_cls = f"⬇️ 比{prev_label_ref}更空（壓力擴大）", "badge-red"
        elif delta_bias >= 0.20:
            trend_lbl, trend_cls = f"↗️ 仍是利空，但比{prev_label_ref}緩和", "badge-cyan"
        else:
            trend_lbl, trend_cls = f"➡️ 與{prev_label_ref}持平（維持偏空）", "badge-amber"
    elif dir_code == "BULL":
        if delta_bias >= 0.20:
            trend_lbl, trend_cls = f"⬆️ 比{prev_label_ref}更利多（順風增強）", "badge-green"
        elif delta_bias <= -0.20:
            trend_lbl, trend_cls = f"↘️ 仍是利多，但比{prev_label_ref}轉弱", "badge-amber"
        else:
            trend_lbl, trend_cls = f"➡️ 與{prev_label_ref}持平（維持偏多）", "badge-cyan"
    else:
        if delta_bias <= -0.20:
            trend_lbl, trend_cls = f"⬇️ 較{prev_label_ref}轉偏空", "badge-red"
        elif delta_bias >= 0.20:
            trend_lbl, trend_cls = f"⬆️ 較{prev_label_ref}轉偏多", "badge-green"
        else:
            trend_lbl, trend_cls = f"➡️ 與{prev_label_ref}持平", "badge-slate"

    def _tag_delta(curr_v: float, prev_v: Optional[float], higher_is_bear: bool, eps: float = 0.05) -> str:
        if prev_v is None:
            return "＝持平"
        d = curr_v - float(prev_v)
        if abs(d) < eps:
            return "＝持平"
        more_bear = (d > 0) if higher_is_bear else (d < 0)
        return "▲更空" if more_bear else "↘緩和"

    p = prev_state or {}
    node_deltas = {
        "cpi": _tag_delta(curr_state["cpi"], p.get("cpi"), True, 0.05),
        "fedspeak": _tag_delta(curr_state["fed_speak"], p.get("fed_speak"), True, 0.15) if prev_state else ("▲偏鷹" if fs_score >= 0.75 else ("↘偏鴿" if fs_score <= -0.75 else "＝持平")),
        "rate_exp": _tag_delta(curr_state["fw_hike_prob"], p.get("fw_hike_prob"), True, 3.0) if prev_state else ("▲升溫" if fw_5d_bps >= 3 else ("↘降溫" if fw_5d_bps <= -3 else "＝持平")),
        "real10": _tag_delta(curr_state["real10"], p.get("real10"), True, 0.03) if prev_state else ("▲走高" if radar.real10_chg5 >= 0.05 else ("↘回落" if radar.real10_chg5 <= -0.05 else "＝持平")),
        "dxy": _tag_delta(curr_state["dxy"], p.get("dxy"), True, 0.2),
        "credit": _tag_delta(curr_state["vix"], p.get("vix"), True, 0.5) if prev_state else ("▲恐慌升" if (vix_snap and vix_snap.roc5_pct >= 5) else "＝持平"),
        "nq": _tag_delta(curr_state["macro_score"], p.get("macro_score"), False, 0.5),
    }

    def _fmt_metric_val(v: float, unit: str, key: str) -> str:
        if unit == "$":
            return f"${v:.2f}"
        if key == "fw_hike_prob":
            return f"{v:.0f}%"
        return f"{v:.2f}{unit}"

    def _fmt_metric_delta(d: float, unit: str, key: str) -> str:
        if unit == "$":
            return f"{d:+.2f}"
        if key == "fw_hike_prob":
            return f"{d:+.0f}%"
        return f"{d:+.2f}{unit}"

    factor_specs: List[Tuple[str, str, Optional[float], Optional[float], str, bool, float, str, str]] = [
        ("wti_oil", "🛢️ WTI 原油（油價）", curr_state["wti_oil"], p.get("wti_oil"), "$", True, 0.30, "通膨成本升溫", "通膨成本舒緩"),
        ("cpi", "CPI 通膨年增率", curr_state["cpi"], p.get("cpi"), "%", True, 0.05, "通膨壓力上升", "通膨降溫"),
        ("real10", "10Y 實質利率", curr_state["real10"], p.get("real10"), "%", True, 0.03, "壓抑風險資產與黃金", "估值壓力緩解"),
        ("fw_hike_prob", "CME 加息機率", curr_state["fw_hike_prob"], p.get("fw_hike_prob"), "%", True, 2.0, "緊縮預期升溫", "加息壓力緩和"),
        ("hy_oas", "高收益債 HY 利差", curr_state["hy_oas"], p.get("hy_oas"), "%", True, 0.08, "信用避險升溫", "信用風險回穩"),
        ("dxy", "美元指數 DXY", curr_state["dxy"], p.get("dxy"), "", True, 0.20, "強美元吸血承壓", "美元轉弱順風"),
        ("vix", "VIX 恐慌指數", curr_state["vix"], p.get("vix"), "", True, 0.50, "市場恐慌升高", "恐慌回落"),
        ("fed_speak", "Fed 官員語氣", curr_state["fed_speak"], p.get("fed_speak"), "", True, 0.15, "官員口風轉鷹", "官員口風轉鴿"),
    ]
    if gold_score is not None:
        factor_specs.append(
            ("gold_score", "🥇 黃金總經分數", curr_state["gold_score"], p.get("gold_score"), "分", False, 0.25, "黃金壓力擴大", "黃金環境轉強")
        )

    diff_rows: List[Dict[str, Any]] = []
    changed_rows: List[Dict[str, Any]] = []
    unchanged_rows: List[Dict[str, Any]] = []
    diff_chips: List[str] = []

    for key, lbl, cv_opt, pv_opt, unit, hi_bear, eps, bear_note, bull_note in factor_specs:
        if cv_opt is None:
            continue
        cv = float(cv_opt)
        pv_f = float(pv_opt) if pv_opt is not None else None
        curr_str = _fmt_metric_val(cv, unit, key)
        if pv_f is not None:
            d = cv - pv_f
            prev_str = _fmt_metric_val(pv_f, unit, key)
            changed = abs(d) >= eps
            if changed:
                more_bear = (d > 0) == hi_bear
                imp_cls = "neg" if more_bear else "pos"
                imp_zh = f"🔴 更空（{bear_note}）" if more_bear else f"🟢 緩和（{bull_note}）"
                delta_str = _fmt_metric_delta(d, unit, key)
                diff_chips.append(f'{lbl.replace("🛢️ ", "").replace("🥇 ", "")} <b class="{imp_cls}">{delta_str}</b>')
            else:
                imp_cls = "muted"
                imp_zh = "持平"
                delta_str = "0"
        else:
            prev_str = "—"
            changed = False
            imp_cls = "muted"
            imp_zh = "尚無前期基準"
            delta_str = "—"

        row_obj = {
            "key": key,
            "label": lbl,
            "prev_val": pv_f,
            "curr_val": cv,
            "prev_str": prev_str,
            "curr_str": curr_str,
            "delta_str": delta_str,
            "changed": changed,
            "impact_cls": imp_cls,
            "impact_zh": imp_zh,
        }
        diff_rows.append(row_obj)
        if changed:
            changed_rows.append(row_obj)
        else:
            unchanged_rows.append(row_obj)

    if not diff_chips:
        diff_chips = [
            f'WTI原油 <b>${radar.wti_oil_usd:.2f}</b> (5日 <b class="{"neg" if oil_roc5 > 0 else "pos"}">{oil_roc5:+.1f}%</b>)',
            f'CME 5日 <b class="{"neg" if fw_5d_bps > 0 else "pos"}">{fw_5d_bps:+.1f}bps</b>',
            f'2Y利差 15日 <b class="{"neg" if radar.hike_spd_chg15 > 0 else "pos"}">{radar.hike_spd_chg15:+.2f}%</b>',
        ]

    return {
        "bias_score": unified_bias,
        "delta_bias": delta_bias,
        "dir_code": dir_code,
        "dir_lbl": dir_lbl,
        "dir_cls": dir_cls,
        "trend_lbl": trend_lbl,
        "trend_cls": trend_cls,
        "diff_summary_html": " ｜ ".join(diff_chips),
        "node_deltas": node_deltas,
        "used_prev": used_prev,
        "curr_state": curr_state,
        "prev_state": prev_state,
        "prev_label_ref": prev_label_ref,
        "diff_rows": diff_rows,
        "changed_rows": changed_rows,
        "unchanged_rows": unchanged_rows,
        "oil_roc5": oil_roc5,
        "history_4h": history_4h,
    }


def _us_trading_day_mask(df: pd.DataFrame) -> pd.Series:
    """
    Identify true US market trading days in a calendar-indexed (.ffill()) DataFrame.
    Filters out weekends AND US market holidays (e.g. Christmas 12/25) where all
    tracked market series stay flat vs the preceding day.
    """
    idx = pd.to_datetime(df.index)
    is_weekday = pd.Series(idx.dayofweek < 5, index=df.index)
    mkt_cols = [c for c in ("DGS10", "T5YIE", "dxy", "nq_close", "BAMLH0A0HYM2", "DCOILWTICO") if c in df.columns]
    if not mkt_cols:
        return is_weekday
    any_chg = pd.Series(False, index=df.index)
    for c in mkt_cols:
        col_s = pd.to_numeric(df[c], errors="coerce")
        changed = col_s.diff().abs() > 1e-9
        any_chg = any_chg | changed.fillna(False)
    if len(df) > 0:
        any_chg.iloc[0] = True
    return is_weekday & any_chg


def _extract_series_change_and_pos(
    df: Optional[pd.DataFrame],
    col: str,
    *,
    is_monthly: bool = False,
    is_crypto: bool = False,
    lookback_obs: int = 5,
    pos_window_days: int = 180,
) -> Dict[str, Any]:
    """
    Trading-day-aware & plateau-safe change, percentile, and trajectory extractor
    for calendar-indexed (.ffill()) macro DataFrames.
    """
    empty: Dict[str, Any] = {
        "curr": None,
        "prev": None,
        "delta": None,
        "delta_pct": None,
        "pos_pct": None,
        "latest_date": "",
        "trail_vals": [],
        "trail_dates": [],
        "checkpoints": [None, None, None, None],
        "cp_dates": ["", "", "", ""],
    }
    if df is None or df.empty or col not in df.columns:
        return empty
    s_raw = pd.to_numeric(df[col], errors="coerce").dropna()
    if s_raw.empty:
        return empty

    curr = float(s_raw.iloc[-1])
    if not math.isfinite(curr):
        return empty

    if is_monthly:
        # Walk backward collecting up to 3 distinct monthly release observations
        n = len(s_raw)
        segs: List[Tuple[float, pd.Timestamp]] = []
        idx = n - 1
        while idx >= 0 and len(segs) < 3:
            val = float(s_raw.iloc[idx])
            seg_end_dt = pd.Timestamp(s_raw.index[idx])
            seg_start = idx
            while seg_start > 0:
                p_val = float(s_raw.iloc[seg_start - 1])
                if abs(p_val - val) >= 1e-6:
                    break
                if (seg_end_dt - pd.Timestamp(s_raw.index[seg_start - 1])).days > 36:
                    break
                seg_start -= 1
            segs.append((val, pd.Timestamp(s_raw.index[seg_start])))
            idx = seg_start - 1
        segs.reverse()  # oldest -> newest
        trail_vals = [v for v, _ in segs]
        trail_dates = [d.strftime("%m/%d") for _, d in segs]
        latest_val, latest_dt = segs[-1]
        if len(segs) >= 2:
            prev_val, prev_dt = segs[-2]
        else:
            prev_val, prev_dt = latest_val, latest_dt
        if len(segs) >= 3:
            m2_val, m2_dt = segs[-3]
            checkpoints: List[Optional[float]] = [m2_val, prev_val, None, latest_val]
            cp_dates = [m2_dt.strftime("%m/%d"), prev_dt.strftime("%m/%d"), "", latest_dt.strftime("%m/%d")]
        elif len(segs) == 2:
            checkpoints = [None, prev_val, None, latest_val]
            cp_dates = ["", prev_dt.strftime("%m/%d"), "", latest_dt.strftime("%m/%d")]
        else:
            checkpoints = [None, None, None, latest_val]
            cp_dates = ["", "", "", latest_dt.strftime("%m/%d")]
        delta = latest_val - prev_val
        delta_pct = (latest_val / prev_val - 1.0) * 100.0 if abs(prev_val) > 1e-9 else 0.0
        return {
            "curr": latest_val,
            "prev": prev_val,
            "delta": delta if math.isfinite(delta) else 0.0,
            "delta_pct": delta_pct if math.isfinite(delta_pct) else 0.0,
            "pos_pct": None,
            "latest_date": latest_dt.strftime("%m/%d"),
            "trail_vals": trail_vals,
            "trail_dates": trail_dates,
            "checkpoints": checkpoints,
            "cp_dates": cp_dates,
        }

    # Daily / trading-day series
    if not is_crypto:
        td_mask = _us_trading_day_mask(df)
        td_df = df.loc[td_mask]
        s = pd.to_numeric(td_df[col], errors="coerce").dropna() if len(td_df) >= 10 else s_raw
        if len(s) < 6:
            s = s_raw
    else:
        s = s_raw

    n = len(s)
    end_idx = n - 1
    steps = 0
    # Walk back past trailing release-lag plateau (e.g. FRED WTI lagging ~5 trading days)
    while end_idx > 0 and steps < 10 and abs(float(s.iloc[end_idx - 1]) - float(s.iloc[end_idx])) < 1e-9:
        end_idx -= 1
        steps += 1

    latest_dt = pd.Timestamp(s.index[end_idx])
    latest_val = float(s.iloc[end_idx])
    prev_idx = max(0, end_idx - lookback_obs)
    mid_idx = max(0, end_idx - max(2, lookback_obs // 2))
    yest_idx = max(0, end_idx - 1)
    prev_val = float(s.iloc[prev_idx])

    trail_slice = s.iloc[max(0, end_idx - 6) : end_idx + 1]
    trail_vals = [float(v) for v in trail_slice.values if math.isfinite(float(v))]
    trail_dates = [pd.Timestamp(d).strftime("%m/%d") for d in trail_slice.index]

    checkpoints = [
        float(s.iloc[prev_idx]),
        float(s.iloc[mid_idx]),
        float(s.iloc[yest_idx]),
        latest_val,
    ]
    cp_dates = [
        pd.Timestamp(s.index[prev_idx]).strftime("%m/%d"),
        pd.Timestamp(s.index[mid_idx]).strftime("%m/%d"),
        pd.Timestamp(s.index[yest_idx]).strftime("%m/%d"),
        latest_dt.strftime("%m/%d"),
    ]

    # Percentile computed on original calendar series ending at latest_dt
    s_pos = s_raw.loc[:latest_dt].tail(pos_window_days)
    lo = float(s_pos.min()) if not s_pos.empty else latest_val
    hi = float(s_pos.max()) if not s_pos.empty else latest_val
    pos_pct = max(0.0, min(100.0, (latest_val - lo) / (hi - lo) * 100.0)) if hi > lo else 50.0

    if not math.isfinite(prev_val):
        prev_val = latest_val
    delta = latest_val - prev_val
    delta_pct = (latest_val / prev_val - 1.0) * 100.0 if abs(prev_val) > 1e-9 else 0.0
    if not math.isfinite(delta):
        delta = 0.0
    if not math.isfinite(delta_pct):
        delta_pct = 0.0
    return {
        "curr": latest_val,
        "prev": prev_val,
        "delta": delta,
        "delta_pct": delta_pct,
        "pos_pct": pos_pct,
        "latest_date": latest_dt.strftime("%m/%d"),
        "trail_vals": trail_vals,
        "trail_dates": trail_dates,
        "checkpoints": checkpoints,
        "cp_dates": cp_dates,
    }


def _render_mini_sparkline_svg(vals: Optional[List[float]], color: str, width: int = 120, height: int = 26) -> str:
    """Render a clean responsive area sparkline SVG with start and end markers."""
    clean = [float(v) for v in (vals or []) if v is not None and math.isfinite(float(v))]
    if len(clean) < 2:
        return ""
    lo, hi = min(clean), max(clean)
    span = hi - lo
    px_pad, py_top, py_bot = 3.0, 3.5, 3.0
    iw = width - 2 * px_pad
    ih = height - py_top - py_bot
    base_y = height - py_bot
    pts: List[str] = []
    n = len(clean)
    for i, v in enumerate(clean):
        x = px_pad + (i / (n - 1)) * iw
        y = (py_top + ih / 2.0) if span <= 1e-9 else (py_top + (1.0 - (v - lo) / span) * ih)
        pts.append(f"{x:.1f},{y:.1f}")
    fx, fy = pts[0].split(",")
    lx, ly = pts[-1].split(",")
    area_pts = f"{fx},{base_y:.1f} " + " ".join(pts) + f" {lx},{base_y:.1f}"
    return (
        f'<svg class="cs-spark" viewBox="0 0 {width} {height}" preserveAspectRatio="none" aria-hidden="true">'
        f'<polygon fill="{color}" fill-opacity="0.14" points="{area_pts}" />'
        f'<polyline fill="none" stroke="{color}" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" points="{" ".join(pts)}" />'
        f'<circle cx="{fx}" cy="{fy}" r="1.6" fill="{color}" fill-opacity="0.55" />'
        f'<circle cx="{lx}" cy="{ly}" r="2.8" fill="{color}" stroke="#080c14" stroke-width="0.8" />'
        f'</svg>'
    )


def _fmt_trail_chain(vals: List[float], fmt_fn, max_pts: int = 4) -> str:
    """Format up to 4 evenly-sampled trajectory values as 'a→b→c→d'."""
    clean = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if len(clean) < 2:
        return ""
    if len(clean) <= max_pts:
        picked = clean
    else:
        idxs = sorted({round(i * (len(clean) - 1) / (max_pts - 1)) for i in range(max_pts)})
        picked = [clean[i] for i in idxs]
    return "→".join(fmt_fn(v) for v in picked)


def _short_delta_label(delta_str: str) -> str:
    """Compact delta text (e.g. '5日 ▲+7.5(+9.4%)' -> '▲+9.4%')."""
    s = (delta_str or "").strip()
    if s.startswith("5日 "):
        s = s[3:].strip()
    elif s.startswith("前月 "):
        s = s[3:].strip()
    m_pct = re.search(r"([▲▼])\s*[+\-]?\d+(?:\.\d+)?\(([+\-]?\d+(?:\.\d+)?%)\)", s)
    if m_pct:
        return f"{m_pct.group(1)}{m_pct.group(2)}"
    return s.replace("bps", "bp")


def _extract_pos_pct(pos_label: str) -> Optional[int]:
    """Extract clamped 0..100 integer percentile from pos_label if present."""
    m = re.search(r"(\d+)\s*%", pos_label or "")
    if not m:
        return None
    return max(0, min(100, int(m.group(1))))


def _build_causal_metric_item(
    name: str,
    val_str: str,
    pos_label: str,
    pos_cls: str,
    delta_str: str,
    delta_cls: str,
    state_imp_label: str,
    imp_cls: str,
    impact_sign: int,
    mover_summary: str,
    mover_weight: float,
    *,
    trail_str: str = "",
    spark_vals: Optional[List[float]] = None,
    daily_row: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Render one clean 2-row visual telemetry tile (value + unified change pill, sparkline + position bar)."""
    tone_map = {
        "imp-bull": "is-bull",
        "imp-bear": "is-bear",
        "imp-warn": "is-warn",
        "imp-flat": "is-flat",
    }
    spark_col_map = {
        "imp-bull": "#34d399",
        "imp-bear": "#f87171",
        "imp-warn": "#fbbf24",
        "imp-flat": "#94a3b8",
    }
    tone_cls = tone_map.get(imp_cls, "is-flat")
    short_delta = _short_delta_label(delta_str)
    pos_pct = _extract_pos_pct(pos_label)
    spark_svg = _render_mini_sparkline_svg(spark_vals, spark_col_map.get(imp_cls, "#94a3b8")) if spark_vals else ""

    tooltip_parts = [f"{name} {val_str}", delta_str, pos_label, state_imp_label]
    if trail_str:
        tooltip_parts.append(f"軌跡 {trail_str}")
    full_tip = " · ".join(p for p in tooltip_parts if p)

    if pos_pct is not None:
        meter_html = (
            f'<div class="cs-m-meter">'
            f'<div class="cs-meter-track"><div class="cs-meter-fill {pos_cls}" style="width:{max(4, pos_pct)}%"></div></div>'
            f'<span class="cs-meter-lbl {pos_cls}">{html.escape(pos_label)}</span>'
            f'</div>'
        )
    else:
        meter_html = (
            f'<div class="cs-m-meter">'
            f'<span class="cs-meter-tag {pos_cls}">{html.escape(pos_label)}</span>'
            f'<span class="cs-meter-hint">{html.escape(state_imp_label)}</span>'
            f'</div>'
        )

    vis_html = f'<div class="cs-m-vis">{spark_svg}{meter_html}</div>'
    item_html = (
        f'<div class="cs-m-item {tone_cls}" title="{html.escape(full_tip)}">'
        f'<div class="cs-m-head">'
        f'<div class="cs-m-id">'
        f'<span class="cs-m-name">{html.escape(name)}</span>'
        f'<b class="cs-m-val">{html.escape(val_str)}</b>'
        f'</div>'
        f'<span class="cs-chg-pill {imp_cls}" title="{html.escape(delta_str + " · " + state_imp_label)}">{html.escape(short_delta)}</span>'
        f'</div>'
        f'{vis_html}'
        f'</div>'
    )
    return {
        "html": item_html,
        "impact_sign": impact_sign,
        "mover_summary": mover_summary,
        "mover_weight": float(mover_weight),
        "imp_cls": imp_cls,
        "name": name,
        "daily_row": daily_row,
    }


def _summarize_causal_link_margin(items: List[Dict[str, Any]]) -> Tuple[str, str, str, int, int, int]:
    """Compute per-link marginal badge, CSS tone, and bull/bear/flat counts."""
    bull_n = sum(1 for it in items if it["impact_sign"] > 0)
    bear_n = sum(1 for it in items if it["impact_sign"] < 0)
    flat_n = sum(1 for it in items if it["impact_sign"] == 0)
    net = bull_n - bear_n
    if bull_n > 0 and bear_n == 0:
        return "🟢 邊際緩和·利多", "badge-green", "step-bull", bull_n, bear_n, flat_n
    if bear_n > 0 and bull_n == 0:
        return "🔴 邊際劣化·利空", "badge-red", "step-bear", bull_n, bear_n, flat_n
    if net >= 2:
        return "🟢 邊際緩和·利多", "badge-green", "step-bull", bull_n, bear_n, flat_n
    if net <= -2:
        return "🔴 邊際劣化·利空", "badge-red", "step-bear", bull_n, bear_n, flat_n
    if bull_n > 0 and bear_n > 0:
        return "🟡 多空拉鋸·分化", "badge-amber", "step-mix", bull_n, bear_n, flat_n
    return "⚪ 近期持平", "badge-slate", "step-flat", bull_n, bear_n, flat_n


def compute_macro_causal_cycle_forecast(
    radar: Optional[SpatiotemporalRadarSnapshot],
    gold_radar: Optional[GoldMacroRadarSnapshot] = None,
    macro_snap: Any = None,
    vix_snap: Any = None,
) -> Dict[str, Any]:
    """
    5-Link Structural Macro Causal Chain Engine (1-3 month cycle view):
      1. Source Inflation (WTI 60d swing + 5Y Breakeven) -> next 1-2m CPI direction
      2. Labor & Curve (NFP 3m avg + UNRATE + 10Y-2Y) -> Fed hike headroom vs cut pressure
      3. Treasury Yields (2Y-FF + 10Y nominal + 10Y REAL yield + CME) -> discount-rate gravity
      4. Dollar DXY x Credit/VIX (DXY + HY OAS + VIX) -> global liquidity faucet
      5. Asset Positioning (BTC 120d + NQ + Gold 120d) -> cycle playbook & next-turn puzzle
    """
    if radar is None:
        return {
            "stage_code": "TRANSITION_CYCLE",
            "stage_label_zh": "⚖️ 劇本：大局資料載入中",
            "stage_badge_cls": "badge-slate",
            "links": [],
            "narrative_zh": "尚無完整跨資產總經資料。",
            "puzzle_title_zh": "下一輪大拐點觀察拼圖",
            "puzzle_pills": [],
            "front_run_note_zh": "待大局因果鏈載入後顯示公布前推演。",
            "delta_overview_html": "",
            "daily_table_html": "",
        }

    st_df = radar.daily_df
    last_r = st_df.iloc[-1] if (st_df is not None and not st_df.empty) else {}
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}

    wti_oil = float(radar.wti_oil_usd)
    oil_from_hi60 = float(last_r.get("oil_from_hi60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    oil_from_lo60 = float(last_r.get("oil_from_lo60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    cpi_yoy = float(radar.cpi_yoy_pct)
    t5yie = float(radar.t5yie_pct)
    nfp_3m = float(radar.nfp_3m_avg_k)
    unrate = float(radar.unrate_pct)
    t10y2y = float(radar.us10y_2y_spread)
    dff = float(radar.fed_funds_rate)
    us2y = float(radar.us2y_yield)
    hike_spd = float(radar.fed_hike_spread)
    tnx_10y = (
        float(comps.get("^TNX", {}).get("close"))
        if isinstance(comps, dict) and comps.get("^TNX", {}).get("close") is not None
        else (us2y + t10y2y)
    )
    real10 = float(radar.us10y_real_yield)
    real10_chg20 = float(last_r.get("real10_chg20", 0.0)) if hasattr(last_r, "get") else 0.0
    fw_6m = float(radar.fed_watch.six_m_hikes_priced) if radar.fed_watch else (hike_spd / 0.25)

    dxy = float(radar.dxy_close)
    dxy_pos120 = float(radar.dxy_pos120)
    dxy_ma50 = float(gold_radar.dxy_ma50) if gold_radar is not None else round(dxy * 0.975, 2)
    hy_oas = float(radar.hy_credit_spread)
    hy_vs_ma60 = float(radar.hy_vs_ma60)
    vix_close = float(getattr(vix_snap, "close", 18.0)) if vix_snap is not None else 18.0

    btc_close = float(radar.btc_close_lag1)
    btc_pos120 = float(radar.btc_pos120)
    btc_ret20 = float(radar.btc_ret20_pct)
    gold_pos120 = float(gold_radar.gold_pos120) if gold_radar is not None else 0.50

    # --- Link 1: Source Inflation -> Future CPI ---
    infl_hot = (oil_from_lo60 >= 15.0) or (wti_oil >= 85.0) or (cpi_yoy >= 3.4 and t5yie >= 2.30)
    infl_cool = (oil_from_hi60 <= -12.0) or (wti_oil <= 72.0) or (t5yie <= 2.20)
    if infl_hot and not (oil_from_hi60 <= -12.0):
        l1_cls, l1_st = "badge-red", "🔴 源頭偏熱"
        l1_ded = f"油價自60日低點漲 {oil_from_lo60:+.1f}%（${wti_oil:.1f}），預告未來 1~2 月 CPI 能源壓力再起"
    elif infl_cool:
        l1_cls, l1_st = "badge-green", "🟢 源頭已降溫"
        l1_ded = f"WTI 自60日高點跌 {oil_from_hi60:.1f}% 至 ${wti_oil:.1f}、5Y通膨壓回 {t5yie:.2f}%，預告未來 1~2 月 CPI 退潮"
    else:
        l1_cls, l1_st = "badge-amber", "🟡 源頭拉鋸"
        l1_ded = f"油價 ${wti_oil:.1f} 與通膨預期 {t5yie:.2f}% 處中段，留意是否突破 $80 再燃通膨"

    # --- Link 2: Labor & Yield Curve -> Fed Headroom ---
    jobs_firm = (unrate <= 4.3) and (nfp_3m >= 35.0)
    if nfp_3m >= 80.0 and unrate <= 4.2:
        l2_cls, l2_st = "badge-red", "🔴 過熱撐升息"
        l2_ded = f"非農3月均 {nfp_3m:+.0f}k、失業率 {unrate:.1f}%，強勁就業給足 Fed 升息底氣"
    elif nfp_3m < 10.0 or unrate >= 4.4:
        l2_cls, l2_st = "badge-green", "🟢 轉弱逼降息"
        l2_ded = f"非農降至 {nfp_3m:+.0f}k／失業率 {unrate:.1f}%，景氣降溫將迫使 Fed 轉鴿護盤"
    else:
        l2_cls, l2_st = "badge-amber", "🟡 降溫但仍穩"
        l2_ded = f"非農 {nfp_3m:+.0f}k（已離過熱）、失業率 {unrate:.1f}% 穩健，暫無衰退迫降壓力"

    # --- Link 3: Treasury Yields -> Discount-Rate Gravity ---
    fed_tight = (hike_spd >= 0.15) or (real10 >= 2.25)
    fed_ease = (hike_spd <= -0.15) or (real10_chg20 <= -0.12)
    if hike_spd >= 0.15 or real10 >= 2.35:
        l3_cls, l3_st = "badge-red", "🔴 高息壓估值"
        l3_ded = f"10Y實質 {real10:.2f}%＋2Y-FF {hike_spd:+.2f}% 高企，大幅墊高無息資產（BTC/黃金）持有成本"
    elif fed_ease:
        l3_cls, l3_st = "badge-green", "🟢 殖利率轉鬆"
        l3_ded = f"2Y-FF {hike_spd:+.2f}% 邁向降息定價、實質利率走低，資金地心引力轉為順風"
    else:
        l3_cls, l3_st = "badge-amber", "🟡 利率觀望"
        l3_ded = "美債殖利率處過渡區，等待下波通膨與非農給出方向"

    # --- Link 4: Dollar DXY x Credit / VIX -> Liquidity Faucet ---
    if dxy_pos120 >= 0.72 or hy_vs_ma60 >= 0.15 or vix_close >= 24.0:
        l4_cls, l4_st = "badge-red", "🔴 強美元吸血"
        l4_ded = f"高美債利差吸金推升 DXY ({dxy:.1f})，疊加 HY 利差 {hy_oas:.2f}% 偏緊，壓抑風險資產反彈"
    elif dxy_pos120 <= 0.35 and hy_vs_ma60 <= 0.0 and vix_close < 20.0:
        l4_cls, l4_st = "badge-green", "🟢 流動性順風"
        l4_ded = f"弱美元 ({dxy:.1f})＋信用利差平穩，熱錢回流股市、黃金與幣圈"
    else:
        l4_cls, l4_st = "badge-amber", "🟡 流動性中性"
        l4_ded = f"DXY 位階 {dxy_pos120*100:.0f}%、VIX {vix_close:.1f}，尚無極端失血或放水"

    # --- Link 5: Asset Positioning -> Structural Cycle Playbook ---
    if infl_hot and jobs_firm and fed_tight and btc_pos120 >= 0.50:
        stage_code = "TOP_SHORT_CYCLE"
        stage_label_zh = "🟥 劇本：高位築頂・提前佈局大空"
        stage_badge_cls = "badge-red"
        l5_cls, l5_st = "badge-red", "🔴 高位風險區"
        l5_ded = f"BTC 高位 {btc_pos120*100:.0f}% 遇上「油價漲→通膨→強就業→升息」共振，大空頭賠率極佳"
        narrative_zh = (
            f"典型的「緊縮築頂劇本」：油價推升通膨預期、就業仍強撐住 Fed 升息底氣，"
            f"推高 10Y 實質利率 ({real10:.2f}%) 與美元 ({dxy:.1f})；此時 BTC 在高位 ({btc_pos120*100:.0f}%)，應提前鎖定順勢做空機會。"
        )
        puzzle_title_zh = "大空頭確認與防反轉觀察"
        puzzle_pills = [
            (f"🔥 1. 源頭高熱（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-red"),
            (f"🔥 2. 強就業撐升息（非農 {nfp_3m:+.0f}k · 2Y-FF {hike_spd:+.2f}%）", "badge-red"),
            (f"👀 3. 反轉信號：等油價跌破高點12%或 10Y實質轉跌", "badge-slate"),
        ]
        front_run_note_zh = (
            "目前處於「高位緊縮築頂」大週期：市場對通膨重燃高度敏感，"
            "事件前大資金傾向先避險壓低風險資產；若數據再超預期將引爆主跌段。"
        )
    elif infl_cool and fed_tight and btc_pos120 <= 0.30:
        stage_code = "LATE_BEAR_COOLING"
        stage_label_zh = "🟧 劇本：緊縮主跌末段・源頭已先降溫"
        stage_badge_cls = "badge-amber"
        l5_cls, l5_st = "badge-cyan", "🟠 地板待反轉"
        l5_ded = f"BTC 已宣洩至地板區 ({btc_pos120*100:.0f}%、20日 {btc_ret20:+.1f}%)；債市仍在反映舊通膨，先盯反轉拼圖"
        narrative_zh = (
            f"源頭油價已自 60 日高點大跌 {oil_from_hi60:.1f}% 至 ${wti_oil:.1f}（預告未來 1~2 月通膨降溫），"
            f"但美債 10Y 實質利率 ({real10:.2f}%) 與強美元 DXY ({dxy:.1f}) 仍在滯後收水。此時在地板區追空勝率遞減，重點盯緊下面 3 塊「反轉大底拼圖」何時湊齊！"
        )
        puzzle_title_zh = "下一輪大底反轉 3 塊拼圖進度"
        puzzle_pills = [
            (f"✅ 1. 源頭已降溫（WTI 距高點 {oil_from_hi60:.0f}% · T5Y {t5yie:.2f}%）", "badge-green"),
            (f"🟡 2. 就業臨界（非農 {nfp_3m:+.0f}k · 看失業率 >4.2%）", "badge-amber"),
            (f"⏳ 3. 等債市與美元放手（10Y實質 <2.50% · 2Y-FF <+0.35% · DXY <{dxy_ma50:.1f}）", "badge-slate"),
        ]
        front_run_note_zh = (
            f"大局已進入「緊縮主跌末段」（WTI 距高點 {oil_from_hi60:.0f}%、BTC 已跌至 {btc_pos120*100:.0f}% 地板）；"
            "市場對高通膨已高度定價，若本次數據未超預期惡化，配合能源降溫預期將加速醞釀空頭回補與築底。"
        )
    elif infl_cool and fed_ease and btc_pos120 <= 0.55:
        stage_code = "BOTTOM_LONG_CYCLE"
        stage_label_zh = "🟩 劇本：低位築底・提前佈局大多"
        stage_badge_cls = "badge-green"
        l5_cls, l5_st = "badge-green", "🟢 底部順風區"
        l5_ded = f"BTC 位階 {btc_pos120*100:.0f}% 搭配「油價退→利率降→流動性回暖」，有利大波段多頭啟動"
        narrative_zh = (
            f"通膨源頭降溫且美債進入寬鬆定價（2Y-FF {hike_spd:+.2f}%、10Y實質 {real10:.2f}%），"
            f"BTC 尚在中低位階 ({btc_pos120*100:.0f}%)，是歷史上勝率較佳的大週期佈局多單窗口。"
        )
        puzzle_title_zh = "大波段多頭健康檢查"
        puzzle_pills = [
            (f"✅ 1. 通膨源頭受控（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-green"),
            (f"✅ 2. 債市進入寬鬆（2Y-FF {hike_spd:+.2f}%）", "badge-green"),
            (f"👀 3. 確認 DXY <{dxy_ma50:.1f} & HY 利差平穩 ({hy_oas:.2f}%)", "badge-cyan"),
        ]
        front_run_note_zh = (
            "大局處於「降溫寬鬆築底期」：事件前大資金傾向逢回承接，若數據符合或低於預期，易加速突破均線壓力。"
        )
    elif infl_hot and btc_pos120 >= 0.70:
        stage_code = "LATE_BULL_WARNING"
        stage_label_zh = "🟨 劇本：牛市高檔・防通膨回馬槍見頂"
        stage_badge_cls = "badge-amber"
        l5_cls, l5_st = "badge-amber", "🟡 高檔警覺區"
        l5_ded = f"BTC 高位 {btc_pos120*100:.0f}% 但油價/通膨源頭再起，慎防債市轉鷹觸發急殺"
        narrative_zh = (
            f"資產已漲至高位 ({btc_pos120*100:.0f}%)，但油價 (${wti_oil:.1f}) 與通膨預期 ({t5yie:.2f}%) 有重燃跡象。"
            "若美債殖利率與 DXY 同步轉強，容易出現高檔見頂回調，建議收緊多單止損、別追高。"
        )
        puzzle_title_zh = "見頂風險警戒拼圖"
        puzzle_pills = [
            (f"⚠️ 1. 源頭偏熱（WTI ${wti_oil:.1f} · 距低點 {oil_from_lo60:+.0f}%）", "badge-amber"),
            (f"👀 2. 緊盯 2Y-FF 是否翻正 (+0.15%) 確認轉鷹", "badge-slate"),
            (f"👀 3. 緊盯 DXY 轉強破 MA50 ({dxy_ma50:.1f})", "badge-slate"),
        ]
        front_run_note_zh = (
            "高檔遇通膨隱憂，事件前市場容易提前獲利了結，若數據僅符合預期也可能利多出盡。"
        )
    else:
        stage_code = "TRANSITION_CYCLE"
        stage_label_zh = "⚖️ 劇本：大週期過渡平衡期"
        stage_badge_cls = "badge-slate"
        l5_cls, l5_st = "badge-slate", "⚪ 中段觀望"
        l5_ded = f"BTC 位階 {btc_pos120*100:.0f}% · 黃金位階 {gold_pos120*100:.0f}%，宏觀未形成單邊極端共振"
        narrative_zh = (
            "目前通膨源頭、就業與美債定價尚未形成單邊大週期極端共振，"
            "操作上維持嚴格紀律、以 4H 技術結構與震盪收割檔應對，靜待 3 塊關鍵拼圖表態。"
        )
        puzzle_title_zh = "下個單邊大週期觸發拼圖"
        puzzle_pills = [
            (f"① 源頭：WTI ${wti_oil:.1f}（破 $85 轉熱／<$72 降溫）", "badge-slate"),
            (f"② 美債：10Y實質 {real10:.2f}%（<$2.25 寬鬆）", "badge-slate"),
            (f"③ 美元：DXY {dxy:.1f} vs MA50 ({dxy_ma50:.1f})", "badge-slate"),
        ]
        front_run_note_zh = (
            "目前大局處於週期過渡期，市場在重大數據前傾向壓縮波動等待新方向。"
        )

    # --- Build per-metric telemetry (change vs prev days, easing/worsening, high/mid/low, bull/bear) ---
    def _pos_pill_from_pct(pct: Optional[float], *, hi_cls: str = "pos-hi", lo_cls: str = "pos-lo", hi_th: float = 70.0, lo_th: float = 30.0) -> Tuple[str, str]:
        if pct is None or not math.isfinite(pct):
            return "中位", "pos-mid"
        if pct >= hi_th:
            return f"高位 {pct:.0f}%", hi_cls
        if pct <= lo_th:
            return f"低位 {pct:.0f}%", lo_cls
        return f"中位 {pct:.0f}%", "pos-mid"

    def _arrow_str(prefix: str, delta: Optional[float], fmt_fn, eps: float) -> Tuple[str, str]:
        if delta is None or not math.isfinite(delta) or abs(delta) < eps:
            return f"{prefix} 持平", "muted"
        arrow = "▲" if delta > 0 else "▼"
        return f"{prefix} {arrow}{fmt_fn(delta)}", ("up" if delta > 0 else "dn")

    def _mk_daily_row(
        step_tag: str,
        name: str,
        s_info: Dict[str, Any],
        fmt_fn,
        delta_str: str,
        delta_cls: str,
        pos_label: str,
        pos_cls: str,
        imp_label: str,
        imp_cls: str,
        *,
        note_extra: str = "",
    ) -> Dict[str, Any]:
        cps = s_info.get("checkpoints", [None, None, None, None])
        cpd = s_info.get("cp_dates", ["", "", "", ""])
        return {
            "step_tag": step_tag,
            "name": name,
            "cps": [fmt_fn(v) if (v is not None and math.isfinite(float(v))) else "—" for v in cps],
            "cp_dates": list(cpd),
            "delta_str": delta_str,
            "delta_cls": delta_cls,
            "pos_label": pos_label,
            "pos_cls": pos_cls,
            "imp_label": imp_label,
            "imp_cls": imp_cls,
            "note_extra": note_extra,
        }

    # Link 1 metrics: WTI, CPI, T5YIE
    wti_s = _extract_series_change_and_pos(st_df, "DCOILWTICO", lookback_obs=5, pos_window_days=180)
    oil_pct252_v = float(radar.oil_pct252) * 100.0
    wti_pos_lbl, wti_pos_cls = _pos_pill_from_pct(oil_pct252_v, hi_cls="pos-hi", lo_cls="pos-lo")
    wti_d = wti_s["delta"]
    wti_dp = wti_s["delta_pct"] if wti_s["delta_pct"] is not None else 0.0
    if wti_d is not None and abs(wti_dp) >= 0.4:
        wti_d_str = f"5日 {'▲' if wti_d > 0 else '▼'}{wti_d:+.1f}({wti_dp:+.1f}%)"
    else:
        wti_d_str = "5日 持平"
    if wti_dp >= 2.0:
        wti_d_cls, wti_imp_lbl, wti_imp_cls, wti_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif wti_dp <= -2.0:
        wti_d_cls, wti_imp_lbl, wti_imp_cls, wti_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        wti_d_cls, wti_imp_lbl, wti_imp_cls, wti_sgn = "muted", "持平·中性", "imp-flat", 0
    cl_fut_note = ""
    cl_comp = comps.get("CL=F", {}) if isinstance(comps, dict) else {}
    if cl_comp.get("close") is not None:
        cl_c = float(cl_comp["close"])
        cl_r5 = float(cl_comp.get("roc5_pct", 0.0))
        if abs(cl_c - wti_oil) >= 0.5:
            cl_fut_note = f"最新期貨 CL=F ${cl_c:.1f} (5日 {cl_r5:+.1f}%)"
    m_wti = _build_causal_metric_item(
        "WTI原油", f"${wti_oil:.1f}", wti_pos_lbl, wti_pos_cls,
        wti_d_str, wti_d_cls, wti_imp_lbl, wti_imp_cls, wti_sgn,
        f"WTI {wti_dp:+.1f}%", abs(wti_dp),
        trail_str=_fmt_trail_chain(wti_s["trail_vals"], lambda v: f"{v:.1f}"),
        spark_vals=wti_s["trail_vals"],
        daily_row=_mk_daily_row("①", "WTI原油(FRED)", wti_s, lambda v: f"${v:.2f}", wti_d_str, wti_d_cls, wti_pos_lbl, wti_pos_cls, wti_imp_lbl, wti_imp_cls, note_extra=cl_fut_note),
    )

    cpi_s = _extract_series_change_and_pos(st_df, "cpi_yoy", is_monthly=True)
    if cpi_yoy >= 3.2:
        cpi_pos_lbl, cpi_pos_cls = "高位", "pos-hi"
    elif cpi_yoy <= 2.4:
        cpi_pos_lbl, cpi_pos_cls = "低位", "pos-lo"
    else:
        cpi_pos_lbl, cpi_pos_cls = "中位", "pos-mid"
    cpi_d = cpi_s["delta"] if cpi_s["delta"] is not None else 0.0
    cpi_d_str, _ = _arrow_str("前月", cpi_d, lambda x: f"{x:+.2f}%", 0.01)
    if cpi_d >= 0.05:
        cpi_d_cls, cpi_imp_lbl, cpi_imp_cls, cpi_sgn = "neg", "升溫·利空", "imp-bear", -1
    elif cpi_d <= -0.05:
        cpi_d_cls, cpi_imp_lbl, cpi_imp_cls, cpi_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        cpi_d_cls, cpi_imp_lbl, cpi_imp_cls, cpi_sgn = "muted", "持平·中性", "imp-flat", 0
    m_cpi = _build_causal_metric_item(
        "CPI年增", f"{cpi_yoy:.2f}%", cpi_pos_lbl, cpi_pos_cls,
        cpi_d_str, cpi_d_cls, cpi_imp_lbl, cpi_imp_cls, cpi_sgn,
        f"CPI {cpi_d:+.2f}%", abs(cpi_d) * 20.0,
        trail_str=_fmt_trail_chain(cpi_s["trail_vals"], lambda v: f"{v:.2f}%", max_pts=3),
        spark_vals=cpi_s["trail_vals"],
        daily_row=_mk_daily_row("①", "CPI年增(月)", cpi_s, lambda v: f"{v:.2f}%", cpi_d_str, cpi_d_cls, cpi_pos_lbl, cpi_pos_cls, cpi_imp_lbl, cpi_imp_cls),
    )

    t5_s = _extract_series_change_and_pos(st_df, "T5YIE", lookback_obs=5, pos_window_days=180)
    t5_pos_lbl, t5_pos_cls = _pos_pill_from_pct(t5_s["pos_pct"], hi_cls="pos-hi", lo_cls="pos-lo")
    t5_d = t5_s["delta"] if t5_s["delta"] is not None else 0.0
    t5_d_str, _ = _arrow_str("5日", t5_d, lambda x: f"{x:+.2f}%", 0.005)
    if t5_d >= 0.03:
        t5_d_cls, t5_imp_lbl, t5_imp_cls, t5_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif t5_d <= -0.03:
        t5_d_cls, t5_imp_lbl, t5_imp_cls, t5_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        t5_d_cls, t5_imp_lbl, t5_imp_cls, t5_sgn = "muted", "持平·中性", "imp-flat", 0
    m_t5y = _build_causal_metric_item(
        "5Y通膨", f"{t5yie:.2f}%", t5_pos_lbl, t5_pos_cls,
        t5_d_str, t5_d_cls, t5_imp_lbl, t5_imp_cls, t5_sgn,
        f"5Y通膨 {t5_d:+.2f}%", abs(t5_d) * 120.0,
        trail_str=_fmt_trail_chain(t5_s["trail_vals"], lambda v: f"{v:.2f}"),
        spark_vals=t5_s["trail_vals"],
        daily_row=_mk_daily_row("①", "5Y通膨預期", t5_s, lambda v: f"{v:.2f}%", t5_d_str, t5_d_cls, t5_pos_lbl, t5_pos_cls, t5_imp_lbl, t5_imp_cls),
    )
    l1_items = [m_wti, m_cpi, m_t5y]

    # Link 2 metrics: NFP 3m avg, UNRATE, 10Y-2Y
    nfp_s = _extract_series_change_and_pos(st_df, "nfp_3m", is_monthly=True)
    if nfp_3m >= 150.0:
        nfp_pos_lbl, nfp_pos_cls = "過熱高位", "pos-hi"
    elif nfp_3m < 0.0:
        nfp_pos_lbl, nfp_pos_cls = "衰退低位", "pos-warn"
    elif nfp_3m < 50.0:
        nfp_pos_lbl, nfp_pos_cls = "偏低降溫", "pos-lo"
    else:
        nfp_pos_lbl, nfp_pos_cls = "中位", "pos-mid"
    nfp_d = nfp_s["delta"] if nfp_s["delta"] is not None else 0.0
    nfp_d_str, _ = _arrow_str("前月", nfp_d, lambda x: f"{x:+.0f}k", 1.0)
    if nfp_d >= 15.0:
        nfp_d_cls, nfp_imp_lbl, nfp_imp_cls, nfp_sgn = "neg", "轉熱·利空", "imp-bear", -1
    elif nfp_d <= -15.0:
        if nfp_3m < 0.0:
            nfp_d_cls, nfp_imp_lbl, nfp_imp_cls, nfp_sgn = "neu", "急冷·防衰退", "imp-warn", 0
        else:
            nfp_d_cls, nfp_imp_lbl, nfp_imp_cls, nfp_sgn = "pos", "降溫·利多", "imp-bull", 1
    else:
        nfp_d_cls, nfp_imp_lbl, nfp_imp_cls, nfp_sgn = "muted", "持平·中性", "imp-flat", 0
    m_nfp = _build_causal_metric_item(
        "非農3均", f"{nfp_3m:+.0f}k", nfp_pos_lbl, nfp_pos_cls,
        nfp_d_str, nfp_d_cls, nfp_imp_lbl, nfp_imp_cls, nfp_sgn,
        f"非農 {nfp_d:+.0f}k", abs(nfp_d) * 0.12,
        trail_str=_fmt_trail_chain(nfp_s["trail_vals"], lambda v: f"{v:+.0f}k", max_pts=3),
        spark_vals=nfp_s["trail_vals"],
        daily_row=_mk_daily_row("②", "非農3月均(月)", nfp_s, lambda v: f"{v:+.0f}k", nfp_d_str, nfp_d_cls, nfp_pos_lbl, nfp_pos_cls, nfp_imp_lbl, nfp_imp_cls),
    )

    unr_s = _extract_series_change_and_pos(st_df, "unrate", is_monthly=True)
    if unrate <= 4.0:
        unr_pos_lbl, unr_pos_cls = "低位緊俏", "pos-hi"
    elif unrate >= 4.8:
        unr_pos_lbl, unr_pos_cls = "衰退高位", "pos-warn"
    elif unrate >= 4.4:
        unr_pos_lbl, unr_pos_cls = "高位偏鬆", "pos-lo"
    else:
        unr_pos_lbl, unr_pos_cls = "中位", "pos-mid"
    unr_d = unr_s["delta"] if unr_s["delta"] is not None else 0.0
    unr_d_str, _ = _arrow_str("前月", unr_d, lambda x: f"{x:+.1f}%", 0.02)
    if unr_d <= -0.08:
        unr_d_cls, unr_imp_lbl, unr_imp_cls, unr_sgn = "neg", "轉緊·利空", "imp-bear", -1
    elif unr_d >= 0.08:
        if unrate >= 4.8:
            unr_d_cls, unr_imp_lbl, unr_imp_cls, unr_sgn = "neu", "惡化·防衰退", "imp-warn", 0
        else:
            unr_d_cls, unr_imp_lbl, unr_imp_cls, unr_sgn = "pos", "轉鬆·利多", "imp-bull", 1
    else:
        unr_d_cls, unr_imp_lbl, unr_imp_cls, unr_sgn = "muted", "持平·中性", "imp-flat", 0
    m_unr = _build_causal_metric_item(
        "失業率", f"{unrate:.1f}%", unr_pos_lbl, unr_pos_cls,
        unr_d_str, unr_d_cls, unr_imp_lbl, unr_imp_cls, unr_sgn,
        f"失業率 {unr_d:+.1f}%", abs(unr_d) * 35.0,
        trail_str=_fmt_trail_chain(unr_s["trail_vals"], lambda v: f"{v:.1f}%", max_pts=3),
        spark_vals=unr_s["trail_vals"],
        daily_row=_mk_daily_row("②", "失業率(月)", unr_s, lambda v: f"{v:.1f}%", unr_d_str, unr_d_cls, unr_pos_lbl, unr_pos_cls, unr_imp_lbl, unr_imp_cls),
    )

    dgs2_s = _extract_series_change_and_pos(st_df, "DGS2", lookback_obs=5, pos_window_days=180)
    dgs10_s = _extract_series_change_and_pos(st_df, "DGS10", lookback_obs=5, pos_window_days=180)
    y2_d = dgs2_s["delta"] if dgs2_s["delta"] is not None else 0.0
    y10_d = dgs10_s["delta"] if dgs10_s["delta"] is not None else 0.0

    yc_s = _extract_series_change_and_pos(st_df, "T10Y2Y", lookback_obs=5, pos_window_days=180)
    if t10y2y < 0.0:
        yc_pos_lbl, yc_pos_cls = "倒掛低位", "pos-warn"
    else:
        yc_pos_lbl, yc_pos_cls = _pos_pill_from_pct(yc_s["pos_pct"], hi_cls="pos-lo", lo_cls="pos-hi")
    yc_d = yc_s["delta"] if yc_s["delta"] is not None else 0.0
    yc_d_str, _ = _arrow_str("5日", yc_d, lambda x: f"{x:+.2f}%", 0.005)
    if yc_d >= 0.04:
        if y2_d < -0.02:
            yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn = "pos", "牛陡·利多", "imp-bull", 1
        elif y10_d > 0.03:
            yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn = "neg", "熊陡·偏空", "imp-bear", -1
        else:
            yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn = "neu", "走陡·中性", "imp-warn", 0
    elif yc_d <= -0.04:
        yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn = "neg", "趨平·偏緊", "imp-bear", -1
    else:
        yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn = "muted", "持平·中性", "imp-flat", 0
    m_yc = _build_causal_metric_item(
        "10Y-2Y", f"{t10y2y:+.2f}%", yc_pos_lbl, yc_pos_cls,
        yc_d_str, yc_d_cls, yc_imp_lbl, yc_imp_cls, yc_sgn,
        f"10Y-2Y {yc_d:+.2f}%", abs(yc_d) * 90.0,
        trail_str=_fmt_trail_chain(yc_s["trail_vals"], lambda v: f"{v:+.2f}"),
        spark_vals=yc_s["trail_vals"],
        daily_row=_mk_daily_row("②", "10Y-2Y利差", yc_s, lambda v: f"{v:+.2f}%", yc_d_str, yc_d_cls, yc_pos_lbl, yc_pos_cls, yc_imp_lbl, yc_imp_cls),
    )
    l2_items = [m_nfp, m_unr, m_yc]

    # Link 3 metrics: 2Y-FF, 10Y nominal, 10Y real, CME 6m
    hspd_s = _extract_series_change_and_pos(st_df, "fed_hike_spread", lookback_obs=5, pos_window_days=180)
    hspd_pos_lbl, hspd_pos_cls = _pos_pill_from_pct(hspd_s["pos_pct"], hi_cls="pos-hi", lo_cls="pos-lo")
    hspd_d = hspd_s["delta"] if hspd_s["delta"] is not None else 0.0
    hspd_d_str, _ = _arrow_str("5日", hspd_d, lambda x: f"{x:+.2f}%", 0.005)
    if hspd_d >= 0.03:
        hspd_d_cls, hspd_imp_lbl, hspd_imp_cls, hspd_sgn = "neg", "轉鷹·利空", "imp-bear", -1
    elif hspd_d <= -0.03:
        hspd_d_cls, hspd_imp_lbl, hspd_imp_cls, hspd_sgn = "pos", "轉鴿·利多", "imp-bull", 1
    else:
        hspd_d_cls, hspd_imp_lbl, hspd_imp_cls, hspd_sgn = "muted", "持平·中性", "imp-flat", 0
    m_hspd = _build_causal_metric_item(
        "2Y-FF", f"{hike_spd:+.2f}%", hspd_pos_lbl, hspd_pos_cls,
        hspd_d_str, hspd_d_cls, hspd_imp_lbl, hspd_imp_cls, hspd_sgn,
        f"2Y-FF {hspd_d:+.2f}%", abs(hspd_d) * 110.0,
        trail_str=_fmt_trail_chain(hspd_s["trail_vals"], lambda v: f"{v:+.2f}"),
        spark_vals=hspd_s["trail_vals"],
        daily_row=_mk_daily_row("③", "2Y-FF利差", hspd_s, lambda v: f"{v:+.2f}%", hspd_d_str, hspd_d_cls, hspd_pos_lbl, hspd_pos_cls, hspd_imp_lbl, hspd_imp_cls),
    )

    y10_pos_lbl, y10_pos_cls = _pos_pill_from_pct(dgs10_s["pos_pct"], hi_cls="pos-hi", lo_cls="pos-lo")
    y10_d_str, _ = _arrow_str("5日", y10_d, lambda x: f"{x:+.2f}%", 0.005)
    if y10_d >= 0.04:
        y10_d_cls, y10_imp_lbl, y10_imp_cls, y10_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif y10_d <= -0.04:
        y10_d_cls, y10_imp_lbl, y10_imp_cls, y10_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        y10_d_cls, y10_imp_lbl, y10_imp_cls, y10_sgn = "muted", "持平·中性", "imp-flat", 0
    m_y10 = _build_causal_metric_item(
        "10Y名目", f"{tnx_10y:.2f}%", y10_pos_lbl, y10_pos_cls,
        y10_d_str, y10_d_cls, y10_imp_lbl, y10_imp_cls, y10_sgn,
        f"10Y {y10_d:+.2f}%", abs(y10_d) * 100.0,
        trail_str=_fmt_trail_chain(dgs10_s["trail_vals"], lambda v: f"{v:.2f}"),
        spark_vals=dgs10_s["trail_vals"],
        daily_row=_mk_daily_row("③", "10Y名目利率", dgs10_s, lambda v: f"{v:.2f}%", y10_d_str, y10_d_cls, y10_pos_lbl, y10_pos_cls, y10_imp_lbl, y10_imp_cls),
    )

    r10_s = _extract_series_change_and_pos(st_df, "DFII10", lookback_obs=5, pos_window_days=180)
    r10_pos_pct = r10_s["pos_pct"] if r10_s["pos_pct"] is not None else 50.0
    r10_pos_lbl, r10_pos_cls = _pos_pill_from_pct(r10_s["pos_pct"], hi_cls="pos-hi", lo_cls="pos-lo")
    r10_d = r10_s["delta"] if r10_s["delta"] is not None else 0.0
    r10_d_str, _ = _arrow_str("5日", r10_d, lambda x: f"{x:+.2f}%", 0.005)
    if r10_d >= 0.03:
        r10_d_cls, r10_imp_lbl, r10_imp_cls, r10_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif r10_d <= -0.03:
        r10_d_cls, r10_imp_lbl, r10_imp_cls, r10_sgn = "pos", "緩和·利多", "imp-bull", 1
    elif r10_pos_pct >= 75.0:
        r10_d_cls, r10_imp_lbl, r10_imp_cls, r10_sgn = "neu", "高檔僵持·偏空", "imp-warn", -1
    else:
        r10_d_cls, r10_imp_lbl, r10_imp_cls, r10_sgn = "muted", "持平·中性", "imp-flat", 0
    m_r10 = _build_causal_metric_item(
        "10Y實質", f"{real10:.2f}%", r10_pos_lbl, r10_pos_cls,
        r10_d_str, r10_d_cls, r10_imp_lbl, r10_imp_cls, r10_sgn,
        f"10Y實質 {r10_d:+.2f}%", abs(r10_d) * 140.0 + (2.0 if r10_pos_pct >= 75.0 and abs(r10_d) < 0.03 else 0.0),
        trail_str=_fmt_trail_chain(r10_s["trail_vals"], lambda v: f"{v:.2f}"),
        spark_vals=r10_s["trail_vals"],
        daily_row=_mk_daily_row("③", "10Y實質利率", r10_s, lambda v: f"{v:.2f}%", r10_d_str, r10_d_cls, r10_pos_lbl, r10_pos_cls, r10_imp_lbl, r10_imp_cls),
    )

    if fw_6m >= 0.5:
        cme_pos_lbl, cme_pos_cls = "鷹派高位", "pos-hi"
    elif fw_6m <= -0.5:
        cme_pos_lbl, cme_pos_cls = "降息低位", "pos-lo"
    else:
        cme_pos_lbl, cme_pos_cls = "觀望中位", "pos-mid"
    cme_d_bps = float(radar.fed_watch.five_d_chg_bps) if (radar.fed_watch is not None and radar.fed_watch.five_d_chg_bps is not None) else 0.0
    if radar.fed_watch is not None and abs(cme_d_bps) >= 0.5:
        cme_d_str = f"5日 {'▲' if cme_d_bps > 0 else '▼'}{cme_d_bps:+.1f}bps"
    elif radar.fed_watch is not None:
        cme_d_str = "5日 持平"
    else:
        cme_d_str = "無期貨報價"
    if cme_d_bps >= 3.0:
        cme_d_cls, cme_imp_lbl, cme_imp_cls, cme_sgn = "neg", "轉鷹·利空", "imp-bear", -1
    elif cme_d_bps <= -3.0:
        cme_d_cls, cme_imp_lbl, cme_imp_cls, cme_sgn = "pos", "轉鴿·利多", "imp-bull", 1
    else:
        cme_d_cls, cme_imp_lbl, cme_imp_cls, cme_sgn = "muted", "持平·中性", "imp-flat", 0
    cme_prev_6m = fw_6m - (cme_d_bps / 25.0)
    cme_s_info = {
        "checkpoints": [cme_prev_6m if radar.fed_watch is not None else None, None, None, fw_6m],
        "cp_dates": ["5日前", "", "", "即時"],
    }
    m_cme = _build_causal_metric_item(
        "CME半年", f"{fw_6m:+.1f}碼", cme_pos_lbl, cme_pos_cls,
        cme_d_str, cme_d_cls, cme_imp_lbl, cme_imp_cls, cme_sgn,
        f"CME {cme_d_bps:+.1f}bps", abs(cme_d_bps) * 0.6,
        trail_str=(f"{cme_prev_6m:+.2f}→{fw_6m:+.2f}碼" if radar.fed_watch is not None else ""),
        spark_vals=([cme_prev_6m, fw_6m] if radar.fed_watch is not None else None),
        daily_row=_mk_daily_row("③", "CME半年定價", cme_s_info, lambda v: f"{v:+.2f}碼", cme_d_str, cme_d_cls, cme_pos_lbl, cme_pos_cls, cme_imp_lbl, cme_imp_cls),
    )
    l3_items = [m_hspd, m_y10, m_r10, m_cme]

    # Link 4 metrics: DXY, HY OAS, VIX
    dxy_s = _extract_series_change_and_pos(st_df, "dxy", lookback_obs=5, pos_window_days=180)
    dxy_pos_lbl, dxy_pos_cls = _pos_pill_from_pct(dxy_pos120 * 100.0, hi_cls="pos-hi", lo_cls="pos-lo")
    dxy_d = dxy_s["delta"]
    dxy_dp = dxy_s["delta_pct"] if dxy_s["delta_pct"] is not None else 0.0
    if dxy_d is not None and abs(dxy_d) >= 0.05:
        dxy_d_str = f"5日 {'▲' if dxy_d > 0 else '▼'}{dxy_d:+.2f}({dxy_dp:+.1f}%)"
    else:
        dxy_d_str = "5日 持平"
    if dxy_dp >= 0.35:
        dxy_d_cls, dxy_imp_lbl, dxy_imp_cls, dxy_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif dxy_dp <= -0.35:
        dxy_d_cls, dxy_imp_lbl, dxy_imp_cls, dxy_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        dxy_d_cls, dxy_imp_lbl, dxy_imp_cls, dxy_sgn = "muted", "持平·中性", "imp-flat", 0
    m_dxy = _build_causal_metric_item(
        "美元DXY", f"{dxy:.1f}", dxy_pos_lbl, dxy_pos_cls,
        dxy_d_str, dxy_d_cls, dxy_imp_lbl, dxy_imp_cls, dxy_sgn,
        f"DXY {dxy_dp:+.1f}%", abs(dxy_dp) * 5.0,
        trail_str=_fmt_trail_chain(dxy_s["trail_vals"], lambda v: f"{v:.1f}"),
        spark_vals=dxy_s["trail_vals"],
        daily_row=_mk_daily_row("④", "美元指數 DXY", dxy_s, lambda v: f"{v:.2f}", dxy_d_str, dxy_d_cls, dxy_pos_lbl, dxy_pos_cls, dxy_imp_lbl, dxy_imp_cls),
    )

    hy_s = _extract_series_change_and_pos(st_df, "BAMLH0A0HYM2", lookback_obs=5, pos_window_days=180)
    hy_pos_lbl, hy_pos_cls = _pos_pill_from_pct(hy_s["pos_pct"], hi_cls="pos-hi", lo_cls="pos-lo")
    hy_d = hy_s["delta"] if hy_s["delta"] is not None else 0.0
    hy_d_str, _ = _arrow_str("5日", hy_d, lambda x: f"{x:+.2f}%", 0.005)
    if hy_d >= 0.06:
        hy_d_cls, hy_imp_lbl, hy_imp_cls, hy_sgn = "neg", "劣化·利空", "imp-bear", -1
    elif hy_d <= -0.06:
        hy_d_cls, hy_imp_lbl, hy_imp_cls, hy_sgn = "pos", "緩和·利多", "imp-bull", 1
    else:
        hy_d_cls, hy_imp_lbl, hy_imp_cls, hy_sgn = "muted", "持平·中性", "imp-flat", 0
    m_hy = _build_causal_metric_item(
        "HY利差", f"{hy_oas:.2f}%", hy_pos_lbl, hy_pos_cls,
        hy_d_str, hy_d_cls, hy_imp_lbl, hy_imp_cls, hy_sgn,
        f"HY利差 {hy_d:+.2f}%", abs(hy_d) * 45.0,
        trail_str=_fmt_trail_chain(hy_s["trail_vals"], lambda v: f"{v:.2f}"),
        spark_vals=hy_s["trail_vals"],
        daily_row=_mk_daily_row("④", "HY信用利差", hy_s, lambda v: f"{v:.2f}%", hy_d_str, hy_d_cls, hy_pos_lbl, hy_pos_cls, hy_imp_lbl, hy_imp_cls),
    )

    vix_pos_pct = float(getattr(vix_snap, "pos120", 0.5)) * 100.0 if vix_snap is not None else 50.0
    if vix_close >= 24.0 or vix_pos_pct >= 70.0:
        vix_pos_lbl, vix_pos_cls = f"高位 {vix_pos_pct:.0f}%", "pos-hi"
    elif vix_close < 18.0 and vix_pos_pct <= 35.0:
        vix_pos_lbl, vix_pos_cls = f"低位 {vix_pos_pct:.0f}%", "pos-lo"
    else:
        vix_pos_lbl, vix_pos_cls = f"中位 {vix_pos_pct:.0f}%", "pos-mid"
    vix_prev5 = float(getattr(vix_snap, "prev5_close", 0.0)) if vix_snap is not None else 0.0
    vix_roc5 = float(getattr(vix_snap, "roc5_pct", 0.0)) if vix_snap is not None else 0.0
    vix_d = (vix_close - vix_prev5) if (vix_snap is not None and vix_prev5 > 0.0) else 0.0
    if vix_snap is not None and (abs(vix_d) >= 0.05 or abs(vix_roc5) >= 0.5):
        vix_d_str = f"5日 {'▲' if vix_d > 0 else '▼'}{vix_d:+.1f}({vix_roc5:+.1f}%)"
    else:
        vix_d_str = "5日 持平"
    if vix_roc5 >= 6.0 or vix_d >= 1.2:
        vix_d_cls, vix_imp_lbl, vix_imp_cls, vix_sgn = "neg", "升溫·利空", "imp-bear", -1
    elif vix_roc5 <= -6.0 or vix_d <= -1.2:
        vix_d_cls, vix_imp_lbl, vix_imp_cls, vix_sgn = "pos", "回落·利多", "imp-bull", 1
    else:
        vix_d_cls, vix_imp_lbl, vix_imp_cls, vix_sgn = "muted", "持平·中性", "imp-flat", 0
    vix_rv = list(getattr(vix_snap, "recent_vals", []) or []) if vix_snap is not None else []
    vix_rd = list(getattr(vix_snap, "recent_dates", []) or []) if vix_snap is not None else []
    if len(vix_rv) >= 2:
        vn = len(vix_rv)
        p_i = max(0, vn - 6)
        m_i = max(0, vn - 3)
        y_i = max(0, vn - 2)
        vix_s_info = {
            "checkpoints": [vix_rv[p_i], vix_rv[m_i], vix_rv[y_i], vix_rv[-1]],
            "cp_dates": [vix_rd[p_i], vix_rd[m_i], vix_rd[y_i], vix_rd[-1]],
        }
    else:
        vix_s_info = {"checkpoints": [vix_prev5 or None, None, None, vix_close], "cp_dates": ["5日前", "", "", "最新"]}
    m_vix = _build_causal_metric_item(
        "恐慌VIX", f"{vix_close:.1f}", vix_pos_lbl, vix_pos_cls,
        vix_d_str, vix_d_cls, vix_imp_lbl, vix_imp_cls, vix_sgn,
        f"VIX {vix_roc5:+.1f}%", abs(vix_roc5) * 0.6,
        trail_str=_fmt_trail_chain(vix_rv, lambda v: f"{v:.1f}"),
        spark_vals=vix_rv,
        daily_row=_mk_daily_row("④", "恐慌指數 VIX", vix_s_info, lambda v: f"{v:.2f}", vix_d_str, vix_d_cls, vix_pos_lbl, vix_pos_cls, vix_imp_lbl, vix_imp_cls),
    )
    l4_items = [m_dxy, m_hy, m_vix]

    # Link 5 metrics: BTC, NQ=F, Gold
    btc_s = _extract_series_change_and_pos(st_df, "close", is_crypto=True, lookback_obs=5, pos_window_days=120)
    btc_pos_lbl, btc_pos_cls = _pos_pill_from_pct(btc_pos120 * 100.0, hi_cls="pos-warn", lo_cls="pos-lo")
    btc_dp = btc_s["delta_pct"] if btc_s["delta_pct"] is not None else 0.0
    if btc_s["delta"] is not None and abs(btc_dp) >= 0.15:
        btc_d_str = f"5日 {'▲' if btc_dp > 0 else '▼'}{btc_dp:+.1f}%"
    else:
        btc_d_str = "5日 持平"
    if btc_dp >= 2.5:
        btc_d_cls, btc_imp_lbl, btc_imp_cls, btc_sgn = "pos", ("築底反彈·偏多" if btc_pos120 <= 0.35 else "轉強·偏多"), "imp-bull", 1
    elif btc_dp <= -2.5:
        btc_d_cls, btc_imp_lbl, btc_imp_cls, btc_sgn = "neg", "走弱·偏空", "imp-bear", -1
    else:
        btc_d_cls, btc_imp_lbl, btc_imp_cls, btc_sgn = "muted", "震盪·觀望", "imp-flat", 0
    m_btc = _build_causal_metric_item(
        "BTC", f"${btc_close:,.0f}", btc_pos_lbl, btc_pos_cls,
        btc_d_str, btc_d_cls, btc_imp_lbl, btc_imp_cls, btc_sgn,
        f"BTC {btc_dp:+.1f}%", abs(btc_dp) * 0.9,
        trail_str=_fmt_trail_chain(btc_s["trail_vals"], lambda v: f"{v/1000.0:.1f}k"),
        spark_vals=btc_s["trail_vals"],
        daily_row=_mk_daily_row("⑤", "BTC現價", btc_s, lambda v: f"${v:,.0f}", btc_d_str, btc_d_cls, btc_pos_lbl, btc_pos_cls, btc_imp_lbl, btc_imp_cls),
    )
    l5_items = [m_btc]

    nq_s = _extract_series_change_and_pos(st_df, "nq_close", lookback_obs=5, pos_window_days=180)
    nq_val = nq_s["curr"]
    if nq_val is None and isinstance(comps, dict) and comps.get("NQ=F", {}).get("close") is not None:
        nq_val = float(comps["NQ=F"]["close"])
    if nq_val is not None:
        nq_pos_lbl, nq_pos_cls = _pos_pill_from_pct(nq_s["pos_pct"], hi_cls="pos-warn", lo_cls="pos-lo")
        nq_dp = nq_s["delta_pct"] if nq_s["delta_pct"] is not None else 0.0
        if nq_s["delta"] is not None and abs(nq_dp) >= 0.15:
            nq_d_str = f"5日 {'▲' if nq_dp > 0 else '▼'}{nq_dp:+.1f}%"
        else:
            nq_d_str = "5日 持平"
        if nq_dp >= 1.2:
            nq_d_cls, nq_imp_lbl, nq_imp_cls, nq_sgn = "pos", "轉強·利多", "imp-bull", 1
        elif nq_dp <= -1.2:
            nq_d_cls, nq_imp_lbl, nq_imp_cls, nq_sgn = "neg", "走弱·利空", "imp-bear", -1
        else:
            nq_d_cls, nq_imp_lbl, nq_imp_cls, nq_sgn = "muted", "盤整·中性", "imp-flat", 0
        l5_items.append(
            _build_causal_metric_item(
                "納指NQ", f"{nq_val:,.0f}", nq_pos_lbl, nq_pos_cls,
                nq_d_str, nq_d_cls, nq_imp_lbl, nq_imp_cls, nq_sgn,
                f"NQ {nq_dp:+.1f}%", abs(nq_dp) * 1.4,
                trail_str=_fmt_trail_chain(nq_s["trail_vals"], lambda v: f"{v/1000.0:.1f}k"),
                spark_vals=nq_s["trail_vals"],
                daily_row=_mk_daily_row("⑤", "納指 NQ=F", nq_s, lambda v: f"{v:,.0f}", nq_d_str, nq_d_cls, nq_pos_lbl, nq_pos_cls, nq_imp_lbl, nq_imp_cls),
            )
        )

    if gold_radar is not None:
        gc_val = float(gold_radar.gold_close_lag1)
        g_df = gold_radar.daily_df
        gc_s = _extract_series_change_and_pos(g_df, "gc_lag1", lookback_obs=5, pos_window_days=120)
        gc_pos_lbl, gc_pos_cls = _pos_pill_from_pct(gold_pos120 * 100.0, hi_cls="pos-warn", lo_cls="pos-lo")
        gc_dp = gc_s["delta_pct"] if gc_s["delta_pct"] is not None else 0.0
        if gc_s["delta"] is not None and abs(gc_dp) >= 0.15:
            gc_d_str = f"5日 {'▲' if gc_dp > 0 else '▼'}{gc_dp:+.1f}%"
        else:
            gc_d_str = "5日 持平"
        if gc_dp >= 1.5:
            gc_d_cls, gc_imp_lbl, gc_imp_cls, gc_sgn = "pos", "走強·偏多", "imp-bull", 1
        elif gc_dp <= -1.5:
            gc_d_cls, gc_imp_lbl, gc_imp_cls, gc_sgn = "neg", "承壓·偏空", "imp-bear", -1
        else:
            gc_d_cls, gc_imp_lbl, gc_imp_cls, gc_sgn = "muted", "盤整·中性", "imp-flat", 0
        l5_items.append(
            _build_causal_metric_item(
                "黃金", f"${gc_val:,.0f}", gc_pos_lbl, gc_pos_cls,
                gc_d_str, gc_d_cls, gc_imp_lbl, gc_imp_cls, gc_sgn,
                f"黃金 {gc_dp:+.1f}%", abs(gc_dp) * 1.1,
                trail_str=_fmt_trail_chain(gc_s["trail_vals"], lambda v: f"{v:,.0f}"),
                spark_vals=gc_s["trail_vals"],
                daily_row=_mk_daily_row("⑤", "黃金 GC=F", gc_s, lambda v: f"${v:,.0f}", gc_d_str, gc_d_cls, gc_pos_lbl, gc_pos_cls, gc_imp_lbl, gc_imp_cls),
            )
        )

    def _mk_link(step_title: str, badge_cls: str, status_zh: str, items: List[Dict[str, Any]], ded_zh: str) -> Dict[str, Any]:
        t_lbl, t_cls, tone_cls, b_n, r_n, f_n = _summarize_causal_link_margin(items)
        if b_n > 0 and r_n == 0:
            imp_tail = "【近況】多數指標緩和，短期偏利多。"
        elif r_n > 0 and b_n == 0:
            imp_tail = "【近況】指標邊際劣化，短期偏利空。"
        elif b_n > 0 and r_n > 0:
            imp_tail = f"【近況】{b_n}項緩和 vs {r_n}項劣化，多空拉鋸。"
        else:
            imp_tail = "【近況】指標多數持平，影響中性。"
        return {
            "step": step_title,
            "badge_cls": badge_cls,
            "status_zh": status_zh,
            "trend_badge_zh": t_lbl,
            "trend_badge_cls": t_cls,
            "step_tone_cls": tone_cls,
            "metrics_html": f'<div class="cs-m-list">{"".join(it["html"] for it in items)}</div>',
            "deduction_zh": f"{ded_zh} {imp_tail}",
        }

    links = [
        _mk_link("① 源頭物價", l1_cls, l1_st, l1_items, l1_ded),
        _mk_link("② 就業景氣", l2_cls, l2_st, l2_items, l2_ded),
        _mk_link("③ 美債利率", l3_cls, l3_st, l3_items, l3_ded),
        _mk_link("④ 美元流動性", l4_cls, l4_st, l4_items, l4_ded),
        _mk_link("⑤ 資產位階", l5_cls, l5_st, l5_items, l5_ded),
    ]

    all_items = l1_items + l2_items + l3_items + l4_items + l5_items
    tot_bull = sum(1 for it in all_items if it["impact_sign"] > 0)
    tot_bear = sum(1 for it in all_items if it["impact_sign"] < 0)
    tot_flat = sum(1 for it in all_items if it["impact_sign"] == 0)
    tot_n = max(1, tot_bull + tot_bear + tot_flat)
    bull_w = tot_bull / tot_n * 100.0
    flat_w = tot_flat / tot_n * 100.0
    bear_w = max(0.0, 100.0 - bull_w - flat_w)

    if tot_bull - tot_bear >= 2:
        ov_cls, ov_txt = "badge-green", "🟢 邊際緩和・偏利多"
    elif tot_bear - tot_bull >= 2:
        ov_cls, ov_txt = "badge-red", "🔴 邊際劣化・偏利空"
    else:
        ov_cls, ov_txt = "badge-amber", "🟡 多空拉鋸・分化"

    bull_movers = sorted(
        [it for it in all_items if it["impact_sign"] > 0],
        key=lambda x: x["mover_weight"],
        reverse=True,
    )[:3]
    bear_movers = sorted(
        [it for it in all_items if it["impact_sign"] < 0],
        key=lambda x: x["mover_weight"],
        reverse=True,
    )[:3]

    bull_chips = " ".join(f'<span class="cdb-chip is-bull">{html.escape(it["mover_summary"])}</span>' for it in bull_movers)
    bear_chips = " ".join(f'<span class="cdb-chip is-bear">{html.escape(it["mover_summary"])}</span>' for it in bear_movers)

    mover_parts: List[str] = []
    if bull_chips:
        mover_parts.append(f'<span class="cdb-grp"><b class="pos">緩和</b> {bull_chips}</span>')
    if bear_chips:
        mover_parts.append(f'<span class="cdb-grp"><b class="neg">劣化</b> {bear_chips}</span>')
    movers_html = f'<div class="cdb-movers">{" ".join(mover_parts)}</div>' if mover_parts else ""

    delta_overview_html = (
        f'<div class="chain-delta-bar">'
        f'<div class="cdb-top">'
        f'<span class="badge {ov_cls}" style="font-size:0.71rem;padding:2px 8px;">{ov_txt}</span>'
        f'<div class="cdb-split-bar" title="緩和 {tot_bull} / 持平 {tot_flat} / 劣化 {tot_bear}">'
        f'<span class="cdb-seg-bull" style="width:{bull_w:.1f}%"></span>'
        f'<span class="cdb-seg-flat" style="width:{flat_w:.1f}%"></span>'
        f'<span class="cdb-seg-bear" style="width:{bear_w:.1f}%"></span>'
        f'</div>'
        f'<span class="cdb-counts">'
        f'<span class="pos">🟢 緩和 <b>{tot_bull}</b></span>'
        f'<span class="muted">·</span>'
        f'<span class="neg">🔴 劣化 <b>{tot_bear}</b></span>'
        f'<span class="muted">·</span>'
        f'<span class="muted">⚪ 持平 <b>{tot_flat}</b></span>'
        f'</span>'
        f'</div>'
        f'{movers_html}'
        f'</div>'
    )

    # Build open-by-default 5-trading-day comparison table across all 16 indicators
    tone_row_map = {"imp-bull": "is-bull", "imp-bear": "is-bear", "imp-warn": "is-warn", "imp-flat": "is-flat"}
    dt_rows_html: List[str] = []
    for it in all_items:
        dr = it.get("daily_row")
        if not dr:
            continue
        r_cls = tone_row_map.get(dr["imp_cls"], "is-flat")
        def _cp_cell(val_s: str, dt_s: str, lbl: str) -> str:
            if val_s == "—":
                return f'<td class="cdt-cp muted" data-label="{lbl}">—</td>'
            dt_part = f'<span class="cdt-dt">{html.escape(dt_s)}</span>' if dt_s else ""
            return f'<td class="cdt-cp" data-label="{lbl}"><span class="cdt-val">{html.escape(val_s)}</span>{dt_part}</td>'
        note_html = f'<div class="cdt-note">{html.escape(dr["note_extra"])}</div>' if dr.get("note_extra") else ""
        dt_rows_html.append(
            f'<tr class="{r_cls}">'
            f'<td class="cdt-name span-2" data-label="環節 / 指標"><span class="cdt-step">{html.escape(dr["step_tag"])}</span>{html.escape(dr["name"])}</td>'
            f'{_cp_cell(dr["cps"][0], dr["cp_dates"][0], "5日前 / 2月前")}'
            f'{_cp_cell(dr["cps"][1], dr["cp_dates"][1], "2~3日前 / 前月")}'
            f'{_cp_cell(dr["cps"][2], dr["cp_dates"][2], "前1日")}'
            f'{_cp_cell(dr["cps"][3], dr["cp_dates"][3], "最新 (日期)")}'
            f'<td class="cdt-delta {dr["delta_cls"]}" data-label="近幾日漲跌">{html.escape(dr["delta_str"])}</td>'
            f'<td class="cdt-pos" data-label="位階"><span class="cs-pos-pill {dr["pos_cls"]}">{html.escape(dr["pos_label"])}</span></td>'
            f'<td class="cdt-imp span-2" data-label="狀態與影響"><span class="cs-imp {dr["imp_cls"]}">{html.escape(dr["imp_label"])}</span>{note_html}</td>'
            f'</tr>'
        )
    daily_table_html = (
        f'<details class="chain-daily-drawer">'
        f'<summary>📅 展開 {len(dt_rows_html)} 項指標近 5 日完整數字對照表（點擊展開明細）</summary>'
        f'<div class="chain-daily-table-wrap">'
        f'<table class="chain-daily-table">'
        f'<thead><tr>'
        f'<th>環節 / 指標</th>'
        f'<th>5日前 / 2月前</th>'
        f'<th>2~3日前 / 前月</th>'
        f'<th>前1日</th>'
        f'<th>最新 (日期)</th>'
        f'<th>近幾日漲跌</th>'
        f'<th>位階</th>'
        f'<th>狀態與影響 (利多/利空)</th>'
        f'</tr></thead>'
        f'<tbody>{"".join(dt_rows_html)}</tbody>'
        f'</table>'
        f'</div>'
        f'</details>'
    ) if dt_rows_html else ""

    return {
        "stage_code": stage_code,
        "stage_label_zh": stage_label_zh,
        "stage_badge_cls": stage_badge_cls,
        "links": links,
        "narrative_zh": narrative_zh,
        "puzzle_title_zh": puzzle_title_zh,
        "puzzle_pills": puzzle_pills,
        "front_run_note_zh": front_run_note_zh,
        "delta_overview_html": delta_overview_html,
        "daily_table_html": daily_table_html,
    }


def compute_gold_macro_causal_cycle_forecast(
    radar: Optional[SpatiotemporalRadarSnapshot],
    gold_radar: Optional[GoldMacroRadarSnapshot],
    macro_snap: Any = None,
    vix_snap: Any = None,
) -> Dict[str, Any]:
    """
    Gold-Native Decoupled 5-Link Macro Causal Chain Engine (1-3 month cycle view, ZERO BTC dependency):
      1. Source Inflation (WTI 60d swing + CPI + T5YIE) -> inflation hedge vs Fed rate pressure
      2. Labor & Yield Curve (NFP 3m avg + UNRATE + 10Y-2Y) -> rate-cut / recession safe-haven odds
      3. 10Y Real Yield DFII10 (Gold's core valuation anchor vs MA20/MA60) + 2Y-FF + CME
      4. US Dollar DXY x Safe-Haven / USD-Drain dual channel (decouples Gold from Crypto/NQ100)
      5. Gold GC=F 120-day positioning -> Gold's own cycle playbook & 3-puzzle tracker
    """
    if gold_radar is None:
        return {
            "stage_code": "GOLD_TRANSITION_CYCLE",
            "stage_label_zh": "⚖️ 劇本：黃金大局資料載入中",
            "stage_badge_cls": "badge-slate",
            "links": [],
            "narrative_zh": "尚無黃金專屬總經資料。",
            "puzzle_title_zh": "黃金下一輪大拐點拼圖",
            "puzzle_pills": [],
            "front_run_note_zh": "待黃金大局因果鏈載入後顯示公布前推演。",
        }

    st_df = radar.daily_df if (radar is not None and radar.daily_df is not None and not radar.daily_df.empty) else None
    last_r = st_df.iloc[-1] if st_df is not None else {}

    wti_oil = float(radar.wti_oil_usd) if radar is not None else 75.0
    oil_from_hi60 = float(last_r.get("oil_from_hi60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    oil_from_lo60 = float(last_r.get("oil_from_lo60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    cpi_yoy = float(radar.cpi_yoy_pct) if radar is not None else 3.0
    t5yie = float(gold_radar.t5yie_pct)
    nfp_3m = float(radar.nfp_3m_avg_k) if radar is not None else 100.0
    unrate = float(radar.unrate_pct) if radar is not None else 4.0
    t10y2y = float(radar.us10y_2y_spread) if radar is not None else 0.0
    hike_spd = float(radar.fed_hike_spread) if radar is not None else 0.0
    fw_6m = float(radar.fed_watch.six_m_hikes_priced) if (radar is not None and radar.fed_watch) else (hike_spd / 0.25)

    real10 = float(gold_radar.real_yield_10y)
    real10_ma20 = float(gold_radar.real_yield_ma20)
    real10_ma60 = float(gold_radar.real_yield_ma60)
    real10_diff5 = float(gold_radar.real_yield_diff5)
    real10_chg20 = float(last_r.get("real10_chg20", 0.0)) if hasattr(last_r, "get") else 0.0

    dxy = float(gold_radar.dxy_close)
    dxy_ma20 = float(gold_radar.dxy_ma20)
    dxy_ma50 = float(gold_radar.dxy_ma50)
    dxy_strong = (dxy > dxy_ma20) and (dxy > dxy_ma50)
    hy_oas = float(gold_radar.hy_spread)
    vix_close = float(getattr(vix_snap, "close", gold_radar.vix_close)) if vix_snap is not None else float(gold_radar.vix_close)

    g_px = float(gold_radar.gold_close_lag1)
    g_pos120 = float(gold_radar.gold_pos120)
    g_ret20 = float(gold_radar.gold_ret20_pct)
    g_reg = str(gold_radar.gold_regime_lag1)
    f_code = str(gold_radar.flow_channel_code)
    safe_haven = f_code == "SAFE_HAVEN_BULL"
    usd_drain = f_code == "USD_LIQUIDITY_DRAIN"

    # --- Link 1: Source Inflation -> Hedge vs Rate Pressure ---
    infl_hot = (oil_from_lo60 >= 15.0) or (wti_oil >= 85.0) or (cpi_yoy >= 3.4 and t5yie >= 2.30)
    infl_cool = (oil_from_hi60 <= -12.0) or (wti_oil <= 72.0) or (t5yie <= 2.25)
    if infl_hot and not (oil_from_hi60 <= -12.0):
        l1_cls, l1_st = "badge-red", "🔴 源頭偏熱"
        l1_ded = f"油價自60日低點漲 {oil_from_lo60:+.1f}%（${wti_oil:.1f}），恐推升 CPI 與聯準會升息壓力（壓抑無息黃金）"
    elif infl_cool:
        l1_cls, l1_st = "badge-green", "🟢 源頭已降溫"
        l1_ded = f"WTI 距60高點 {oil_from_hi60:.1f}%（${wti_oil:.1f}）、T5Y {t5yie:.2f}%，預告未來 1~2 月通膨壓力降溫，利好利率鬆綁預期"
    else:
        l1_cls, l1_st = "badge-amber", "🟡 源頭拉鋸"
        l1_ded = f"油價 ${wti_oil:.1f} 與通膨預期 {t5yie:.2f}% 處中段，關注對實質利率的邊際牽引"

    # --- Link 2: Labor & Yield Curve -> Rate-Cut / Recession Safe-Haven ---
    jobs_firm = (unrate <= 4.3) and (nfp_3m >= 35.0)
    if nfp_3m >= 80.0 and unrate <= 4.2:
        l2_cls, l2_st = "badge-red", "🔴 過熱撐升息"
        l2_ded = f"非農3均 {nfp_3m:+.0f}k、失業 {unrate:.1f}%，強就業撐住高利率，削弱降息與避險買金動能"
    elif nfp_3m < 10.0 or unrate >= 4.4:
        l2_cls, l2_st = "badge-green", "🟢 轉弱催避險"
        l2_ded = f"非農降至 {nfp_3m:+.0f}k／失業 {unrate:.1f}%，景氣降溫逼迫 Fed 轉鴿並激發黃金避險需求"
    else:
        l2_cls, l2_st = "badge-amber", "🟡 降溫但仍穩"
        l2_ded = f"非農 {nfp_3m:+.0f}k、失業率 {unrate:.1f}%，尚無衰退避險潮，黃金仍由實質利率主導"

    # --- Link 3: 10Y Real Yield -> Gold Core Anchor ---
    real_tight = (hike_spd >= 0.15) or (real10 >= 2.25 and real10 >= real10_ma20)
    real_ease = (hike_spd <= -0.15) or (real10_chg20 <= -0.12)
    if real_tight:
        l3_cls, l3_st = "badge-red", "🔴 實質高息壓金"
        l3_ded = f"10Y實質 {real10:.2f}%（高於MA20 {real10_ma20:.2f}%）大幅拉高黃金無息持有成本"
    elif real_ease:
        l3_cls, l3_st = "badge-green", "🟢 實質利率鬆綁"
        l3_ded = f"10Y實質 20日變動 {real10_chg20:+.2f}%、2Y-FF {hike_spd:+.2f}%，機會成本下降利多黃金"
    else:
        l3_cls, l3_st = "badge-amber", "🟡 實質利率拉鋸"
        l3_ded = f"10Y實質 {real10:.2f}%（MA20 {real10_ma20:.2f}% / MA60 {real10_ma60:.2f}%）處轉折觀察區"

    # --- Link 4: Dollar DXY x Safe-Haven / USD-Drain Dual Channel ---
    if safe_haven:
        l4_cls, l4_st = "badge-green", "🛡️ 純避險買金"
        l4_ded = f"美股承壓＋VIX {vix_close:.1f}／HY {hy_oas:.2f}% 升溫且非強美元軋空，避險資金脫鉤幣圈湧入黃金"
    elif usd_drain or dxy_strong:
        l4_cls, l4_st = "badge-red", "🔴 強美元吸血"
        l4_ded = f"DXY {dxy:.1f} 站穩 MA20/MA50 ({dxy_ma50:.1f}) 吸金，美元計價黃金承受流動性抽乾壓力"
    elif f_code == "LIQUIDITY_EXPANSION":
        l4_cls, l4_st = "badge-green", "🟢 流動性擴張"
        l4_ded = f"全球風險偏好回溫（DXY {dxy:.1f} · HY {hy_oas:.2f}%），流動性環境有利黃金溫和支撐"
    else:
        l4_cls, l4_st = "badge-amber", "🟡 輪動過渡"
        l4_ded = f"DXY {dxy:.1f}（MA50 {dxy_ma50:.1f}）、VIX {vix_close:.1f}，跨資產尚未出現極端避險或美元軋空"

    # --- Link 5: Gold 120d Positioning -> Gold-Native Cycle Playbook ---
    if safe_haven and not gold_radar.priced_in_top:
        stage_code = "GOLD_SAFE_HAVEN_BREAKOUT"
        stage_label_zh = "🛡️ 劇本：純避險買金・與幣圈脫鉤走強"
        stage_badge_cls = "badge-green"
        l5_cls, l5_st = "badge-green", "🟢 避險脫鉤順風"
        l5_ded = f"黃金位階 {g_pos120*100:.0f}%（20日 {g_ret20:+.1f}%）獲純避險買盤推升，與幣圈同步脫鉤"
        narrative_zh = (
            f"當前已觸發「純避險買金」通道：風險資產承壓且無強美元軋空，資金轉進黃金避險。"
            f"此時即便幣圈總經偏空，黃金仍解鎖順勢多單機會，重點留意黃金是否衝至高檔買預期賣事實區（≥75%位階）。"
        )
        puzzle_title_zh = "黃金避險多頭延續確認"
        puzzle_pills = [
            (f"✅ 1. 純避險分流生效（VIX {vix_close:.1f} · HY {hy_oas:.2f}%）", "badge-green"),
            (f"👀 2. 觀察 10Y實質 ({real10:.2f}%) 不得急升破 MA20 ({real10_ma20:.2f}%)", "badge-amber"),
            (f"👀 3. 觀察 DXY ({dxy:.1f}) 不轉強站穩 MA50 ({dxy_ma50:.1f})", "badge-slate"),
        ]
        front_run_note_zh = (
            f"黃金處「純避險脫鉤」劇本（位階 {g_pos120*100:.0f}%）：若數據偏弱引發股市波動但未推升實質利率，避險買盤將續撐黃金。"
        )
    elif infl_hot and jobs_firm and real_tight and dxy_strong and g_pos120 >= 0.65:
        stage_code = "GOLD_TOP_SHORT_CYCLE"
        stage_label_zh = "🟥 劇本：黃金高檔緊縮見頂・提前佈局空單"
        stage_badge_cls = "badge-red"
        l5_cls, l5_st = "badge-red", "🔴 高位緊縮風險"
        l5_ded = f"黃金高位 {g_pos120*100:.0f}% 遇上「實質利率飆＋強美元吸血」，見頂回檔賠率極高"
        narrative_zh = (
            f"通膨偏熱疊加強就業支撐 10Y 實質利率 ({real10:.2f}%) 與強美元 ({dxy:.1f})，"
            f"且黃金自身已處 120 日高位 ({g_pos120*100:.0f}%)，是黃金典型的緊縮見頂佈局空單窗口。"
        )
        puzzle_title_zh = "黃金見頂空頭確認與防反轉"
        puzzle_pills = [
            (f"🔥 1. 源頭偏熱（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-red"),
            (f"🔥 2. 實質高息×強美元（DFII10 {real10:.2f}% · DXY {dxy:.1f}）", "badge-red"),
            (f"👀 3. 防反轉：盯實質利率 5日轉負或純避險升溫", "badge-slate"),
        ]
        front_run_note_zh = (
            f"黃金處「高檔緊縮見頂」劇本（位階 {g_pos120*100:.0f}%）：對通膨超預期極敏感，宜提前鎖定高檔承壓轉空訊號。"
        )
    elif infl_cool and real_tight and g_reg == "GOLD_BEAR" and g_pos120 <= 0.25:
        stage_code = "GOLD_LATE_BEAR_FLOOR"
        stage_label_zh = "🟧 劇本：黃金緊縮主跌末段・低位雙向震盪築底"
        stage_badge_cls = "badge-amber"
        l5_cls, l5_st = "badge-cyan", "🟠 地板雙向震盪"
        l5_ded = f"黃金自身已跌至 {g_pos120*100:.0f}% 地板（20日 {g_ret20:+.1f}%）；債市滯後收水，停用追空改雙向收割"
        narrative_zh = (
            f"源頭油價已自 60 日高點大跌 {oil_from_hi60:.1f}% 至 ${wti_oil:.1f}，但 10Y 實質利率 ({real10:.2f}%) 與 DXY ({dxy:.1f}) 仍在滯後壓盤。"
            f"黃金自身 120 日位階已到 {g_pos120*100:.0f}% 地板區，系統自動切換為「雙向區間震盪」："
            f"底部超賣觸下軌收陽快多（0.48R收割）＋ 反彈 EMA50 高空（0.48R收割），停用低位追破底空！"
        )
        puzzle_title_zh = "黃金下一輪大底反轉 3 塊拼圖"
        puzzle_pills = [
            (f"✅ 1. 源頭已降溫（WTI 距60高 {oil_from_hi60:.0f}% · T5Y {t5yie:.2f}%）", "badge-green"),
            (f"🟡 2. 實質利率5日拐點（目前 {real10:.2f}% · 5日 {real10_diff5:+.2f}% · 看跌破 MA20 {real10_ma20:.2f}%）", "badge-amber"),
            (f"⏳ 3. 等美元鬆手或避險接力（DXY <{dxy_ma50:.1f} 或 VIX/HY 激發純避險買金）", "badge-slate"),
        ]
        front_run_note_zh = (
            f"黃金已處「主跌末段地板區」（位階 {g_pos120*100:.0f}%）：重大通膨數據前傾向雙向區間震盪，"
            "低位追空勝率遞減；若數據未超預期惡化且實質利率轉跌，易觸發空頭回補快反彈。"
        )
    elif infl_cool and real_ease and not gold_radar.priced_in_top:
        stage_code = "GOLD_BOTTOM_LONG_CYCLE"
        stage_label_zh = "🟩 劇本：實質利率鬆綁・黃金大波段多頭啟動"
        stage_badge_cls = "badge-green"
        l5_cls, l5_st = "badge-green", "🟢 黃金多頭順風"
        l5_ded = f"黃金位階 {g_pos120*100:.0f}% 搭配實質利率走低與通膨退潮，大波段多頭結構有利"
        narrative_zh = (
            f"通膨源頭受控且 10Y 實質利率轉鬆（20日 {real10_chg20:+.2f}%、2Y-FF {hike_spd:+.2f}%），"
            f"無息資產持有成本下降，有利黃金開啟大波段多頭（大魚檔長抱）。"
        )
        puzzle_title_zh = "黃金多頭健康檢查"
        puzzle_pills = [
            (f"✅ 1. 源頭受控（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-green"),
            (f"✅ 2. 實質利率鬆綁（DFII10 20日 {real10_chg20:+.2f}%）", "badge-green"),
            (f"👀 3. 警戒位階 ≥75% 防買預期賣事實（目前 {g_pos120*100:.0f}%）", "badge-cyan"),
        ]
        front_run_note_zh = (
            f"黃金處「實質利率鬆綁」多頭週期（位階 {g_pos120*100:.0f}%）：逢回承接勝率較佳，數據若符合或低於預期易推升突破。"
        )
    elif infl_hot and g_pos120 >= 0.75:
        stage_code = "GOLD_LATE_BULL_WARNING"
        stage_label_zh = "🟨 劇本：黃金高檔警戒・防實質利率回馬槍"
        stage_badge_cls = "badge-amber"
        l5_cls, l5_st = "badge-amber", "🟡 高檔警戒區"
        l5_ded = f"黃金位階已達 {g_pos120*100:.0f}%，若通膨重燃推高實質利率易出現高檔回調"
        narrative_zh = (
            f"黃金已處 120 日高檔 ({g_pos120*100:.0f}%)，但油價 (${wti_oil:.1f}) 與通膨預期偏熱。"
            "需提防實質利率與 DXY 同步反彈引發「買預期賣事實」回調，不盲目追高。"
        )
        puzzle_title_zh = "黃金高檔警戒拼圖"
        puzzle_pills = [
            (f"⚠️ 1. 源頭偏熱（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-amber"),
            (f"👀 2. 緊盯 10Y實質 ({real10:.2f}%) 是否拐頭上穿 MA20 ({real10_ma20:.2f}%)", "badge-slate"),
            (f"👀 3. 緊盯 DXY ({dxy:.1f}) 是否站上 MA50 ({dxy_ma50:.1f})", "badge-slate"),
        ]
        front_run_note_zh = (
            f"黃金高檔 ({g_pos120*100:.0f}%) 遇通膨隱憂：數據前易出現獲利了結震盪，慎防利多出盡。"
        )
    else:
        stage_code = "GOLD_TRANSITION_CYCLE"
        stage_label_zh = "⚖️ 劇本：黃金大週期過渡震盪期"
        stage_badge_cls = "badge-slate"
        l5_cls, l5_st = "badge-slate", "⚪ 中段震盪"
        l5_ded = f"黃金位階 {g_pos120*100:.0f}%（20日 {g_ret20:+.1f}%），實質利率與避險分流未形成單邊共振"
        narrative_zh = (
            "黃金目前未處於單邊極端宏觀共振（既非純避險爆發也非高位緊縮見頂），"
            "維持紀律以 4H 結構與 0.48R 戰術收割檔應對，靜待實質利率與美元表態。"
        )
        puzzle_title_zh = "黃金下個單邊大週期觸發拼圖"
        puzzle_pills = [
            (f"① 實質利率：DFII10 {real10:.2f}% vs MA20 ({real10_ma20:.2f}%)", "badge-slate"),
            (f"② 美元結構：DXY {dxy:.1f} vs MA50 ({dxy_ma50:.1f})", "badge-slate"),
            (f"③ 位階與避險：黃金 {g_pos120*100:.0f}% · VIX {vix_close:.1f}", "badge-slate"),
        ]
        front_run_note_zh = (
            f"黃金處「大週期過渡震盪期」（位階 {g_pos120*100:.0f}%）：重大數據前易壓縮區間，等待實質利率與 DXY 給出突破方向。"
        )

    links = [
        {
            "step": "① 源頭通膨 → 利率預期",
            "badge_cls": l1_cls,
            "status_zh": l1_st,
            "metrics_html": f"WTI <b>${wti_oil:.1f}</b> ({oil_from_hi60:+.0f}%距60高)<br>CPI <b>{cpi_yoy:.2f}%</b> · T5Y <b>{t5yie:.2f}%</b>",
            "deduction_zh": l1_ded,
        },
        {
            "step": "② 就業景氣 → 避險/降息",
            "badge_cls": l2_cls,
            "status_zh": l2_st,
            "metrics_html": f"非農3均 <b>{nfp_3m:+.0f}k</b> · 失業 <b>{unrate:.1f}%</b><br>10Y-2Y曲線 <b>{t10y2y:+.2f}%</b>",
            "deduction_zh": l2_ded,
        },
        {
            "step": "③ 10Y實質利率 → 黃金核心錨",
            "badge_cls": l3_cls,
            "status_zh": l3_st,
            "metrics_html": f"<b>DFII10 {real10:.2f}%</b> (MA20 {real10_ma20:.2f}%)<br>2Y-FF <b>{hike_spd:+.2f}%</b> · CME {fw_6m:+.1f}碼",
            "deduction_zh": l3_ded,
        },
        {
            "step": "④ 美元×避險分流 → 吸血/買金",
            "badge_cls": l4_cls,
            "status_zh": l4_st,
            "metrics_html": f"<b>DXY {dxy:.1f}</b> (MA50 {dxy_ma50:.1f})<br>VIX <b>{vix_close:.1f}</b> · HY <b>{hy_oas:.2f}%</b>",
            "deduction_zh": l4_ded,
        },
        {
            "step": "⑤ 黃金位階 → 大局戰略",
            "badge_cls": l5_cls,
            "status_zh": l5_st,
            "metrics_html": f"GC=F <b>${g_px:,.0f}</b> (<b>{g_pos120*100:.0f}%</b>位階)<br>20日漲跌 <b>{g_ret20:+.1f}%</b>",
            "deduction_zh": l5_ded,
        },
    ]

    return {
        "stage_code": stage_code,
        "stage_label_zh": stage_label_zh,
        "stage_badge_cls": stage_badge_cls,
        "links": links,
        "narrative_zh": narrative_zh,
        "puzzle_title_zh": puzzle_title_zh,
        "puzzle_pills": puzzle_pills,
        "front_run_note_zh": front_run_note_zh,
    }


def compute_forward_leading_forecast(
    radar: Optional[SpatiotemporalRadarSnapshot],
    gold_radar: Optional[GoldMacroRadarSnapshot] = None,
    macro_snap: Any = None,
    vix_snap: Any = None,
    bias_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Synthesize live cross-asset leading slopes (2Y spread, CME futures, 10Y real yield,
    NQ100, DXY, WTI oil, VIX, HY credit) vs lagging price positioning to infer the
    next 24H-72H inflection risk & pre-event front-run behavior.
    """
    if radar is None:
        return {
            "code": "CONSOLIDATION_TUG",
            "label_zh": "⚖️ 領先指標載入中",
            "badge_cls": "badge-slate",
            "net_score": 0.0,
            "bull_drivers": [],
            "bear_drivers": [],
            "forecast_24_72h_zh": "尚無完整跨資產領先資料。",
            "front_run_note_zh": "待領先指標更新後顯示公布前偷跑推斷。",
            "bull_trigger_zh": "—",
            "bear_trigger_zh": "—",
        }

    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    nq_roc5 = float(comps.get("NQ=F", {}).get("roc5_pct", 0.0)) if isinstance(comps, dict) else 0.0
    dxy_roc5 = float(comps.get("DX-Y.NYB", {}).get("roc5_pct", 0.0)) if isinstance(comps, dict) else 0.0
    oil_roc5 = float(comps.get("CL=F", {}).get("roc5_pct", 0.0)) if isinstance(comps, dict) else 0.0
    vix_roc5 = float(getattr(vix_snap, "roc5_pct", 0.0)) if vix_snap is not None else 0.0
    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0

    hike_chg15 = float(radar.hike_spd_chg15)
    peak_delta25 = float(radar.hike_spd_peak_delta25)
    dgs2_chg5 = float(radar.dgs2_chg5)
    real10 = float(radar.us10y_real_yield)
    real10_chg5 = float(radar.real10_chg5)
    dxy_close = float(radar.dxy_close)
    dxy_pos120 = float(radar.dxy_pos120)
    wti_oil = float(radar.wti_oil_usd)
    hy_oas = float(radar.hy_credit_spread)
    hy_vs_ma60 = float(radar.hy_vs_ma60)
    btc_pos120 = float(radar.btc_pos120)
    btc_ret20 = float(radar.btc_ret20_pct)
    fw_5d_bps = float(radar.fed_watch.five_d_chg_bps) if radar.fed_watch else 0.0

    fw_hike_dropped = False
    bias_score = macro_score
    if isinstance(bias_info, dict):
        bias_score = float(bias_info.get("bias_score", macro_score))
        prev_st = bias_info.get("prev_state") or {}
        curr_st = bias_info.get("curr_state") or {}
        if prev_st.get("fw_hike_prob") is not None and curr_st.get("fw_hike_prob") is not None:
            if float(curr_st["fw_hike_prob"]) - float(prev_st["fw_hike_prob"]) <= -5.0:
                fw_hike_dropped = True

    bull_pts = 0.0
    bear_pts = 0.0
    bull_drivers: List[str] = []
    bear_drivers: List[str] = []

    # Bullish leading / easing signals
    if hike_chg15 <= -0.10 or peak_delta25 <= -0.15:
        bull_pts += 1.5
        bull_drivers.append(f"2Y利差15日 {hike_chg15:+.2f}%")
    if fw_5d_bps <= -3.0 or fw_hike_dropped:
        bull_pts += 1.0
        bull_drivers.append("CME加息預期退溫")
    if nq_roc5 >= 2.0:
        bull_pts += 1.5
        bull_drivers.append(f"NQ100 5日 {nq_roc5:+.1f}%")
    if vix_roc5 <= -10.0:
        bull_pts += 1.0
        bull_drivers.append(f"VIX 5日 {vix_roc5:+.1f}%")
    if real10_chg5 <= -0.05:
        bull_pts += 1.0
        bull_drivers.append(f"10Y實質5日 {real10_chg5:+.2f}%")
    if dxy_roc5 <= -0.5:
        bull_pts += 1.0
        bull_drivers.append(f"DXY 5日 {dxy_roc5:+.1f}%")
    if oil_roc5 <= -3.0:
        bull_pts += 0.8
        bull_drivers.append(f"WTI油價5日 {oil_roc5:+.1f}%")

    # Bearish leading / tightening signals
    if hike_chg15 >= 0.10 or dgs2_chg5 >= 0.10:
        bear_pts += 1.5
        bear_drivers.append(f"2Y利率跳升 {dgs2_chg5:+.2f}%")
    if fw_5d_bps >= 3.0:
        bear_pts += 1.0
        bear_drivers.append(f"CME 5日 {fw_5d_bps:+.1f}bps")
    if nq_roc5 <= -2.0:
        bear_pts += 1.5
        bear_drivers.append(f"NQ100 5日 {nq_roc5:+.1f}%")
    if vix_roc5 >= 12.0:
        bear_pts += 1.0
        bear_drivers.append(f"VIX 5日 {vix_roc5:+.1f}%")
    if real10_chg5 >= 0.05:
        bear_pts += 1.0
        bear_drivers.append(f"10Y實質5日 {real10_chg5:+.2f}%")
    if dxy_roc5 >= 0.5 or dxy_pos120 >= 0.85:
        bear_pts += 1.0
        bear_drivers.append(f"強美元 DXY {dxy_close:.1f}")
    if oil_roc5 >= 3.0 or wti_oil >= 80.0:
        bear_pts += 1.0
        bear_drivers.append(f"WTI油價 ${wti_oil:.1f} (5日{oil_roc5:+.1f}%)")
    if hy_vs_ma60 >= 0.15:
        bear_pts += 1.0
        bear_drivers.append(f"HY利差 {hy_oas:.2f}%")

    net_score = round(bull_pts - bear_pts, 1)
    static_bear = (macro_score <= -1.0) or (bias_score <= -1.5)
    static_bull = (macro_score >= 1.0) or (bias_score >= 1.5)

    if static_bear and btc_pos120 <= 0.35 and (net_score >= 0.5 or len(bull_drivers) >= 3):
        code = "SHORT_EXHAUST_FRONT_RUN"
        label_zh = "⚡ 空頭鈍化・反彈拐點偷跑中"
        badge_cls = "badge-cyan"
        forecast_24_72h_zh = (
            f"靜態總經仍偏空，但已有 {len(bull_drivers)} 項領先指標提前轉暖（BTC 位於低位 {btc_pos120*100:.0f}%、20日 {btc_ret20:+.1f}%）。"
            f"未來 24H~72H 高機率出現「空頭回補急反抽或築底震盪」；追空勝率下降，反彈靠近均線壓力時仍防高空阻力。"
        )
        front_run_note_zh = (
            "公布前空頭動能已鈍化、風險偏好（美股/VIX/利率斜率）搶先修復；"
            "市場偏向押注「數據不比預期更差」，事件前易回測支撐後震盪偏強墊高，慎防提前軋空。"
        )
    elif static_bull and btc_pos120 >= 0.65 and (net_score <= -0.5 or len(bear_drivers) >= 3):
        code = "LONG_EXHAUST_FRONT_RUN"
        label_zh = "⚠️ 多頭鈍化・高檔見頂回調警報"
        badge_cls = "badge-amber"
        forecast_24_72h_zh = (
            f"盤面看似強勢，但已有 {len(bear_drivers)} 項領先因子提前轉緊（BTC 高位 {btc_pos120*100:.0f}%、20日 {btc_ret20:+.1f}%）。"
            f"未來 24H~72H 易高檔震盪派發並預防獲利回吐，建議收緊多單止損、切忌追高。"
        )
        front_run_note_zh = (
            "公布前多頭已提前搶跑，但債市/美元/油價等領先資金出現背離訊號；"
            "事件前高檔震盪、一旦數據僅「符合預期」極易出現利多出盡急殺。"
        )
    elif net_score <= -1.5:
        code = "BEAR_ACCEL_FRONT_RUN"
        label_zh = "🔥 領先指標緊縮加速・提前破底警報"
        badge_cls = "badge-red"
        forecast_24_72h_zh = (
            "跨資產領先指標（利率/美元/油價/美股期貨）同步轉緊，資金正不等數據提前撤出風險資產。"
            "未來 24H~72H 續探前低機率偏高，順勢空單續抱追蹤止損、嚴禁接刀。"
        )
        front_run_note_zh = (
            "大資金已在事件前搶先定價偏空劇本（提前拋售避險）；"
            "公布前走勢偏弱承壓，除非數據大幅低於預期反轉，否則反彈皆易遭逢高壓制。"
        )
    elif net_score >= 1.5 and not radar.veto_long_active:
        code = "BULL_ACCEL_FRONT_RUN"
        label_zh = "🚀 領先指標寬鬆共振・主升提前啟動"
        badge_cls = "badge-green"
        forecast_24_72h_zh = (
            "利率回落、美元降溫與美股期貨走強形成共振，未來 24H~72H 有望領先突破上方區間。"
            "順勢留意突破與回踩 EMA21 的低風險做多機會。"
        )
        front_run_note_zh = (
            "寬鬆預期與風險資產已同步搶跑偏多；公布前易呈回踩有撐、緩步推升格局。"
        )
    else:
        code = "CONSOLIDATION_TUG"
        label_zh = "⚖️ 領先多空互抵・事件前區間壓縮"
        badge_cls = "badge-slate"
        forecast_24_72h_zh = (
            "領先寬鬆訊號與緊縮阻力暫時拉鋸，大資金傾向等待關鍵催化定價。"
            "未來 24H~72H 以箱型壓縮洗盤為主，適合嚴守紀律、不追假突破。"
        )
        front_run_note_zh = (
            "多空領先指標互有消長，市場在事件前傾向觀望壓縮波動、等待實際值給出方向。"
        )

    dxy_ma20 = float(gold_radar.dxy_ma20) if gold_radar is not None else round(dxy_close * 0.99, 2)
    real10_trig = max(1.80, round(real10 - 0.08, 2))
    bull_trigger_zh = (
        f"DXY 跌破 MA20 ({dxy_ma20:.2f}) 或 10Y 實質利率回落 < {real10_trig:.2f}% ➔ 幣圈與黃金將不等數據搶先上攻"
    )
    bear_trigger_zh = (
        "WTI 油價站上 $80.00 且 2Y 利率斜率翻紅 ➔ 提前計價通膨失控，慎防破底加速"
        if wti_oil < 80.0
        else f"WTI 油價續飆 (${wti_oil:.1f} 已破 $80) 且 VIX 轉升 ➔ 通膨二次升溫警報，嚴防下殺加速"
    )

    return {
        "code": code,
        "label_zh": label_zh,
        "badge_cls": badge_cls,
        "net_score": net_score,
        "bull_drivers": bull_drivers,
        "bear_drivers": bear_drivers,
        "forecast_24_72h_zh": forecast_24_72h_zh,
        "front_run_note_zh": front_run_note_zh,
        "bull_trigger_zh": bull_trigger_zh,
        "bear_trigger_zh": bear_trigger_zh,
    }


def _compute_bear_exhaustion_status(
    *,
    bias_score: Optional[float] = None,
    pos120: Optional[float] = None,
    btc_price: Optional[float] = None,
    btc_ema20: Optional[float] = None,
    btc_ret20: Optional[float] = None,
    dgs2: Optional[float] = None,
    dgs2_ma20: Optional[float] = None,
    dgs2_chg20: Optional[float] = None,
    real10: Optional[float] = None,
    real10_ma20: Optional[float] = None,
    real10_chg20: Optional[float] = None,
    wti_oil: Optional[float] = None,
    oil_ma20: Optional[float] = None,
    hy_vs_ma60: Optional[float] = None,
    hy_oas: Optional[float] = None,
    vix: Optional[float] = None,
) -> Dict[str, Any]:
    """
    3-Year backtest-calibrated Bear-Exhaustion (利空出盡) detector using 5 trend-confirmed gates.
    Prevents catching falling knives during crashes (zero false alarms Nov 15 – Dec 24).
    """
    p120 = pos120
    if p120 is not None and p120 > 1.5:
        p120 = p120 / 100.0

    checks: List[Dict[str, Any]] = []

    # ① 跌深進入低位區 (low_zone)
    if p120 is not None and p120 <= 0.30:
        c1_st, c1_pts, c1_note = "pass", 1.0, "已跌入 120日低位區，具備反轉條件"
    elif p120 is not None and p120 <= 0.40:
        c1_st, c1_pts, c1_note = "partial", 0.5, "進入偏低區，但尚未深跌到底部帶"
    else:
        c1_st, c1_pts, c1_note = "wait", 0.0, "位階尚未跌深，不適用抄底反轉訊號"
    c1_m_parts = []
    if p120 is not None:
        c1_m_parts.append(f"BTC 120日位階 {p120*100:.0f}%")
    if btc_ret20 is not None:
        c1_m_parts.append(f"20日 {btc_ret20:+.1f}%")
    checks.append({
        "key": "low_zone",
        "title": "① 跌深進入低位區",
        "metric_zh": " · ".join(c1_m_parts) if c1_m_parts else "資料累積中",
        "state": c1_st,
        "pts": c1_pts,
        "status_zh": c1_note,
        "is_key": False,
        "key_label": "",
    })

    # ② 幣價止跌站回 20 日均線 (price_reclaim - 防接刀關鍵)
    if btc_price is not None and btc_ema20 is not None and btc_price > btc_ema20:
        c2_st, c2_pts, c2_note = "pass", 1.0, "幣價已站上日線 EMA20，確認不再單邊破底"
    elif btc_price is not None and btc_ema20 is not None and btc_price >= btc_ema20 * 0.97:
        c2_st, c2_pts, c2_note = "partial", 0.5, "貼近 20日均線測試壓力，看能否站穩"
    else:
        c2_st, c2_pts, c2_note = "wait", 0.0, "仍在 20日均線下方，屬空頭慣性切勿接刀"
    c2_m = (
        f"BTC ${btc_price:,.0f} vs 20日線 ${btc_ema20:,.0f}"
        if (btc_price is not None and btc_ema20 is not None)
        else "資料累積中"
    )
    checks.append({
        "key": "price_reclaim",
        "title": "② 幣價止跌站回 20 日均線",
        "metric_zh": c2_m,
        "state": c2_st,
        "pts": c2_pts,
        "status_zh": c2_note,
        "is_key": True,
        "key_label": "防接刀關鍵",
    })

    # ③ 2Y 美債利率轉跌趨勢 (dgs2_turn - 債市領先)
    if (
        dgs2 is not None and dgs2_ma20 is not None and dgs2_chg20 is not None
        and dgs2 < dgs2_ma20 and dgs2_chg20 <= -0.05
    ):
        c3_st, c3_pts, c3_note = "pass", 1.0, "2Y 跌破 20均且月線下行，緊縮預期真正反轉"
    elif dgs2 is not None and dgs2_ma20 is not None and dgs2 < dgs2_ma20:
        c3_st, c3_pts, c3_note = "partial", 0.5, "2Y 剛跌破 20均，待 20日斜率確認轉負"
    else:
        c3_st, c3_pts, c3_note = "wait", 0.0, "2Y 仍在均線上或高檔盤旋，未見降息轉折"
    if dgs2 is not None and dgs2_ma20 is not None:
        d2_c = f" · 20日 {dgs2_chg20:+.2f}%" if dgs2_chg20 is not None else ""
        c3_m = f"2Y {dgs2:.2f}% (20均 {dgs2_ma20:.2f}%{d2_c})"
    else:
        c3_m = "資料累積中"
    checks.append({
        "key": "dgs2_turn",
        "title": "③ 2Y 美債利率轉跌趨勢",
        "metric_zh": c3_m,
        "state": c3_st,
        "pts": c3_pts,
        "status_zh": c3_note,
        "is_key": True,
        "key_label": "債市領先",
    })

    # ④ 10Y 實質利率轉跌趨勢 (real10_turn - 資金鬆手)
    if (
        real10 is not None and real10_ma20 is not None and real10_chg20 is not None
        and real10 < real10_ma20 and real10_chg20 <= -0.08
    ):
        c4_st, c4_pts, c4_note = "pass", 1.0, "10Y實質利率趨勢轉跌（3年回測 14日勝率 72%），估值壓抑解除"
    elif real10 is not None and real10_ma20 is not None and real10 < real10_ma20:
        c4_st, c4_pts, c4_note = "partial", 0.5, "剛回落 20均下方，尚未形成明確下降波段"
    else:
        c4_st, c4_pts, c4_note = "wait", 0.0, "實質利率仍在高檔強勢，資金地心引力未鬆手"
    if real10 is not None and real10_ma20 is not None:
        r_c = f" · 20日 {real10_chg20:+.2f}%" if real10_chg20 is not None else ""
        c4_m = f"10Y實質 {real10:.2f}% (20均 {real10_ma20:.2f}%{r_c})"
    else:
        c4_m = "資料累積中"
    checks.append({
        "key": "real10_turn",
        "title": "④ 10Y 實質利率轉跌趨勢",
        "metric_zh": c4_m,
        "state": c4_st,
        "pts": c4_pts,
        "status_zh": c4_note,
        "is_key": True,
        "key_label": "資金鬆手",
    })

    # ⑤ 油價回落且恐慌受控 (oil_panic_ok)
    oil_ok = (wti_oil is not None and ((oil_ma20 is not None and wti_oil < oil_ma20) or wti_oil <= 75.0))
    panic_ok = (vix is None or vix < 22.0) and (hy_vs_ma60 is None or hy_vs_ma60 <= 0.25)
    if oil_ok and panic_ok:
        c5_st, c5_pts, c5_note = "pass", 1.0, "油價低於月均且無信用恐慌，沒有第二波通膨炸彈"
    elif oil_ok or panic_ok:
        c5_st, c5_pts, c5_note = "partial", 0.5, "僅部分受控（留意油價反彈或恐慌升溫）"
    else:
        c5_st, c5_pts, c5_note = "wait", 0.0, "油價高檔強勢且市場偏緊，仍有二次利空風險"
    c5_m_parts = []
    if wti_oil is not None:
        o_ma = f" (20均 ${oil_ma20:.1f})" if oil_ma20 is not None else ""
        c5_m_parts.append(f"WTI ${wti_oil:.1f}{o_ma}")
    if vix is not None:
        c5_m_parts.append(f"VIX {vix:.1f}")
    if hy_vs_ma60 is not None:
        c5_m_parts.append(f"HY離60均 {hy_vs_ma60:+.2f}%")
    checks.append({
        "key": "oil_panic_ok",
        "title": "⑤ 油價回落且恐慌受控",
        "metric_zh": " · ".join(c5_m_parts) if c5_m_parts else "資料累積中",
        "state": c5_st,
        "pts": c5_pts,
        "status_zh": c5_note,
        "is_key": False,
        "key_label": "",
    })

    score = round(sum(float(c["pts"]) for c in checks), 1)
    yield_broken = (c3_st == "pass") or (c4_st == "pass")
    confirmed = (c1_st == "pass") and (c2_st == "pass") and yield_broken and (score >= 4.0)

    if bias_score is not None and bias_score >= 1.5:
        stage_code = "ALREADY_BULL"
        stage_zh = "🟢 目前屬利多順風（非利空區）"
        badge_cls = "badge-green"
        action_zh = "大局已屬偏多順風，無須等利空出盡，改留意高檔是否出現「利多出盡」。"
    elif confirmed:
        stage_code = "EXHAUSTED"
        stage_zh = "🟢 確認利空出盡（幣價站穩＋美債利率轉跌）"
        badge_cls = "badge-green"
        action_zh = "跌深低位＋幣價站回 20日線＋美債利率月趨勢轉跌（3年回測 4關以上 14日勝率 76%），停止追空、轉向佈局反轉多。"
    elif score >= 3.0:
        stage_code = "NEAR_EXHAUSTED"
        stage_zh = "🩵 接近利空出盡（差最後確認關）"
        badge_cls = "badge-cyan"
        action_zh = "多數條件已到位；若第 ② 關（站回20日線）或第 ③④ 關（美債利率轉跌）尚未全過，先防反覆打底。"
    elif score >= 2.0:
        stage_code = "DULLING"
        stage_zh = "🟠 僅屬超跌反抽／打底初期（尚未出盡）"
        badge_cls = "badge-amber"
        action_zh = "雖然跌深或短線反彈，但美債 2Y/10Y 實質利率月趨勢尚未轉跌（歷史 1~2 關 14日平均仍偏弱），切勿當成大底重倉抄底。"
    else:
        stage_code = "ACTIVE_BEAR"
        stage_zh = "🔴 利空主跌段（切勿接刀）"
        badge_cls = "badge-red"
        action_zh = "幣價仍在均線下方且利率高檔壓制，高機率續跌或破底，以順勢防守／觀望為主。"

    return {
        "score": score,
        "max_score": 5.0,
        "stage_code": stage_code,
        "stage_zh": stage_zh,
        "badge_cls": badge_cls,
        "action_zh": action_zh,
        "confirmed_exhausted": confirmed,
        "checks": checks,
    }


def _interpret_period_diff(
    curr_row: Dict[str, Any],
    prev_row: Optional[Dict[str, Any]],
    confirmed_exhausted: bool = False,
    step_unit_zh: str = "上根 4H",
) -> Dict[str, Any]:
    """
    Translate a period-over-period macro snapshot diff into plain-Chinese market interpretation
    using the exact same factor polarity and thresholds as _compute_macro_bias_and_delta.
    """
    specs = (
        ("wti_oil", "WTI原油", "$", True, 0.30, "通膨升溫", "通膨降溫"),
        ("real10", "10Y實質", "%", True, 0.03, "壓抑資產", "估值舒緩"),
        ("fw_hike_prob", "CME加息", "%", True, 2.0, "緊縮升溫", "加息緩和"),
        ("hy_oas", "HY利差", "%", True, 0.08, "信用避險", "風險回穩"),
        ("dxy", "DXY", "", True, 0.20, "強美元壓制", "美元轉弱"),
        ("vix", "VIX", "", True, 0.50, "恐慌升溫", "恐慌回落"),
        ("fed_speak", "Fed語氣", "", True, 0.15, "口風轉鷹", "口風轉鴿"),
        ("gold_score", "黃金總經", "分", False, 0.25, "黃金轉弱", "黃金轉強"),
        ("macro_score", "幣股總經", "分", False, 0.50, "總經轉弱", "總經轉強"),
    )

    def _fmt_d(d: float, unit: str, key: str) -> str:
        if unit == "$":
            return f"{d:+.2f}".replace("+", "+$").replace("-", "-$")
        if key == "fw_hike_prob":
            return f"{d:+.0f}%"
        if key == "macro_score":
            return f"{d:+.1f}分"
        return f"{d:+.2f}{unit}"

    curr_bias = _clean_num(curr_row.get("bias_score"), 2)
    prev_bias = _clean_num(prev_row.get("bias_score"), 2) if prev_row is not None else None
    delta_bias = round(curr_bias - prev_bias, 2) if (curr_bias is not None and prev_bias is not None) else None

    bear_hits: List[str] = []
    bull_hits: List[str] = []
    if prev_row is not None:
        for key, lbl, unit, hi_bear, eps, bear_note, bull_note in specs:
            cv = _clean_num(curr_row.get(key), 4)
            pv = _clean_num(prev_row.get(key), 4)
            if cv is None or pv is None:
                continue
            d = cv - pv
            if abs(d) < eps:
                continue
            more_bear = (d > 0) == hi_bear
            ds = _fmt_d(d, unit, key)
            if more_bear:
                bear_hits.append(f"{lbl} {ds}({bear_note})")
            else:
                bull_hits.append(f"{lbl} {ds}({bull_note})")

    bear_cnt = len(bear_hits)
    bull_cnt = len(bull_hits)
    net_interp = bull_cnt - bear_cnt

    b_val = curr_bias if curr_bias is not None else 0.0
    if b_val <= -1.5:
        if confirmed_exhausted:
            verdict_zh, verdict_cls = "🟢 利空出盡訊號", "badge-green"
        elif (delta_bias is not None and delta_bias <= -0.20) or net_interp < 0:
            verdict_zh, verdict_cls = "🔴 偏空・壓力擴大", "badge-red"
        elif (delta_bias is not None and delta_bias >= 0.20) or net_interp > 0:
            verdict_zh, verdict_cls = "🩵 仍偏空・但開始緩和", "badge-cyan"
        else:
            verdict_zh, verdict_cls = "🟠 維持偏空・持平", "badge-amber"
    elif b_val >= 1.5:
        if (delta_bias is not None and delta_bias >= 0.20) or net_interp > 0:
            verdict_zh, verdict_cls = "🟢 偏多・順風增強", "badge-green"
        elif (delta_bias is not None and delta_bias <= -0.20) or net_interp < 0:
            verdict_zh, verdict_cls = "🟡 仍偏多・動能轉弱", "badge-amber"
        else:
            verdict_zh, verdict_cls = "🟢 維持偏多・持平", "badge-green"
    else:
        if (delta_bias is not None and delta_bias <= -0.20) or net_interp < 0:
            verdict_zh, verdict_cls = "🟠 拉鋸・轉偏空", "badge-red"
        elif (delta_bias is not None and delta_bias >= 0.20) or net_interp > 0:
            verdict_zh, verdict_cls = "🩵 拉鋸・轉緩和", "badge-cyan"
        else:
            verdict_zh, verdict_cls = "🟡 多空拉鋸・持平", "badge-slate"

    if prev_row is None:
        detail_zh = "初期基準點（下一期起開始對比變動原因）"
    elif not bear_hits and not bull_hits:
        detail_zh = f"各項總經因子較{step_unit_zh}持平，無新增衝擊"
    else:
        parts: List[str] = []
        if bear_hits:
            parts.append("🔴更空：" + "、".join(bear_hits[:3]))
        if bull_hits:
            parts.append("🟢緩和：" + "、".join(bull_hits[:3]))
        detail_zh = " ｜ ".join(parts)

    return {
        "bear_hits": bear_hits,
        "bull_hits": bull_hits,
        "bear_cnt": bear_cnt,
        "bull_cnt": bull_cnt,
        "net_interp": net_interp,
        "delta_bias": delta_bias,
        "verdict_zh": verdict_zh,
        "verdict_cls": verdict_cls,
        "detail_zh": detail_zh,
    }


def _load_btc_price_maps(
    btc_4h_df: Optional[pd.DataFrame],
    radar: Optional[SpatiotemporalRadarSnapshot],
) -> Tuple[Dict[str, float], List[Tuple[str, float]], Dict[str, float]]:
    """
    Build BTC price lookups aligned to Taiwan (UTC+8) timestamps:
      - map_4h: {'YYYY-MM-DD HH:MM': close} keyed by 4H bar CLOSE time
      - sorted_4h: sorted list of (ts_str, close) for asof fallback
      - map_1d: {'YYYY-MM-DD': close}
    """
    map_4h: Dict[str, float] = {}
    df4 = btc_4h_df if (btc_4h_df is not None and not btc_4h_df.empty) else None
    if df4 is None:
        c4_path = BASE_DIR / ".cache" / "candles_4h" / "OKX_BTC-USDT-SWAP.csv"
        if c4_path.exists():
            try:
                df4 = pd.read_csv(c4_path)
            except Exception as exc:
                logger.debug("BTC 4H cache read skipped: %s", exc)
    if df4 is not None and "ts_ms" in df4.columns and "close" in df4.columns:
        try:
            dt_tw = pd.to_datetime(df4["ts_ms"], unit="ms", utc=True).dt.tz_convert(TW_TZ) + pd.Timedelta(hours=4)
            keys = dt_tw.dt.strftime("%Y-%m-%d %H:%M")
            closes = pd.to_numeric(df4["close"], errors="coerce")
            for k, v in zip(keys, closes):
                cv = _clean_num(v, 2)
                if cv is not None and cv > 0:
                    map_4h[str(k)] = cv
        except Exception as exc:
            logger.debug("BTC 4H alignment skipped: %s", exc)
    sorted_4h = sorted(map_4h.items(), key=lambda x: x[0])

    map_1d: Dict[str, float] = {}
    c1_path = BASE_DIR / ".cache" / "candles_1d" / "OKX_BTC-USDT-SWAP_1D.csv"
    if c1_path.exists():
        try:
            df1 = pd.read_csv(c1_path)
            if "ts_ms" in df1.columns and "close" in df1.columns:
                dt_tw1 = pd.to_datetime(df1["ts_ms"], unit="ms", utc=True).dt.tz_convert(TW_TZ)
                keys1 = dt_tw1.dt.strftime("%Y-%m-%d")
                closes1 = pd.to_numeric(df1["close"], errors="coerce")
                for k, v in zip(keys1, closes1):
                    cv = _clean_num(v, 2)
                    if cv is not None and cv > 0:
                        map_1d[str(k)] = cv
        except Exception as exc:
            logger.debug("BTC 1D cache read skipped: %s", exc)
    if not map_1d and radar is not None and radar.daily_df is not None and "close" in radar.daily_df.columns:
        try:
            for dt_idx, v in radar.daily_df["close"].items():
                cv = _clean_num(v, 2)
                if cv is not None and cv > 0:
                    map_1d[pd.Timestamp(dt_idx).strftime("%Y-%m-%d")] = cv
        except Exception:
            pass
    return map_4h, sorted_4h, map_1d


def _asof_ts_price(ts_str: str, exact_map: Dict[str, float], sorted_items: List[Tuple[str, float]]) -> Optional[float]:
    if not ts_str:
        return None
    if ts_str in exact_map:
        return exact_map[ts_str]
    best: Optional[float] = None
    for k, v in sorted_items:
        if k <= ts_str:
            best = v
        else:
            break
    return best


def _classify_lamp_and_divergence(
    row: Dict[str, Any],
    prev_rows: List[Dict[str, Any]],
    is_4h: bool,
) -> Dict[str, Any]:
    """
    Map plain-Chinese market verdict to a traffic-light brick color code and detect
    BTC price vs macro sentiment divergence (e.g. 總經偏空但幣價硬撐).
    """
    v_cls = str(row.get("verdict_cls") or "")
    if v_cls == "badge-green":
        lamp_code = "bull"
    elif v_cls == "badge-cyan":
        lamp_code = "ease"
    elif v_cls == "badge-red":
        lamp_code = "bear_more"
    elif v_cls == "badge-amber":
        lamp_code = "bear_flat"
    else:
        lamp_code = "neutral"

    curr_px = _clean_num(row.get("btc_price"), 2)
    prev_px = _clean_num(prev_rows[-1].get("btc_price"), 2) if prev_rows else None
    p3_px = _clean_num(prev_rows[-3].get("btc_price"), 2) if len(prev_rows) >= 3 else (
        _clean_num(prev_rows[0].get("btc_price"), 2) if prev_rows else None
    )

    btc_step_pct = round((curr_px / prev_px - 1.0) * 100.0, 2) if (curr_px and prev_px and prev_px > 0) else None
    btc_ret3_pct = round((curr_px / p3_px - 1.0) * 100.0, 2) if (curr_px and p3_px and p3_px > 0) else None

    bias = _clean_num(row.get("bias_score"), 2)
    ret_thresh = 1.5 if is_4h else 3.0
    step_shock = 0.8 if is_4h else 1.8

    if bias is not None and bias <= -1.5:
        if (btc_ret3_pct is not None and btc_ret3_pct >= ret_thresh) or (
            btc_step_pct is not None and btc_step_pct >= step_shock and int(row.get("net_interp") or 0) < 0
        ):
            div_code, div_zh, div_cls = "BEAR_DIV", "⚡ 背離：總經偏空但幣價硬撐（利空鈍化）", "badge-cyan"
        elif btc_ret3_pct is not None and btc_ret3_pct <= -1.0:
            div_code, div_zh, div_cls = "SYNC_BEAR", "📉 同步偏空（總經壓制生效）", "badge-slate"
        else:
            div_code, div_zh, div_cls = "NONE", "— 正常震盪", "badge-slate"
    elif bias is not None and bias >= 1.5:
        if btc_ret3_pct is not None and btc_ret3_pct <= -ret_thresh:
            div_code, div_zh, div_cls = "BULL_DIV", "⚠️ 背離：總經偏多但幣價轉弱（防利多出盡）", "badge-amber"
        elif btc_ret3_pct is not None and btc_ret3_pct >= 1.0:
            div_code, div_zh, div_cls = "SYNC_BULL", "📈 同步偏多（總經順風生效）", "badge-green"
        else:
            div_code, div_zh, div_cls = "NONE", "— 正常震盪", "badge-slate"
    else:
        div_code, div_zh, div_cls = "NONE", "— 多空拉鋸震盪", "badge-slate"

    return {
        "lamp_code": lamp_code,
        "btc_step_pct": btc_step_pct,
        "btc_ret3_pct": btc_ret3_pct,
        "div_code": div_code,
        "div_zh": div_zh,
        "div_cls": div_cls,
    }


def _build_macro_trend_payload(
    history_4h: List[Dict[str, Any]],
    curr_state: Dict[str, Any],
    prev_state: Optional[Dict[str, Any]],
    radar: Optional[SpatiotemporalRadarSnapshot],
    gold_radar: Optional[GoldMacroRadarSnapshot],
    macro_snap: Any,
    vix_snap: Any,
    btc_4h_df: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """
    Build JSON-safe payload for the Market Interpretation Trend Chart + Bear-Exhaustion Radar
    inside the top 總經變動快報 card.
    """
    m_df = getattr(macro_snap, "daily_df", None) if macro_snap is not None else None
    g_df = getattr(gold_radar, "daily_df", None) if gold_radar is not None else None
    r_df_raw = getattr(radar, "daily_df", None) if radar is not None else None
    r_df = None
    if r_df_raw is not None and not r_df_raw.empty:
        r_df = r_df_raw.copy()
        if "close" in r_df.columns:
            r_df["_btc_ema20"] = pd.to_numeric(r_df["close"], errors="coerce").ewm(span=20, adjust=False).mean()
        if "DGS2" in r_df.columns:
            _d2 = pd.to_numeric(r_df["DGS2"], errors="coerce")
            r_df["_dgs2_ma20"] = _d2.rolling(20, min_periods=5).mean()
            r_df["_dgs2_chg20"] = _d2.diff(20)
        if "DFII10" in r_df.columns:
            _r10 = pd.to_numeric(r_df["DFII10"], errors="coerce")
            r_df["_real10_ma20"] = _r10.rolling(20, min_periods=5).mean()
            if "real10_chg20" not in r_df.columns:
                r_df["real10_chg20"] = _r10.diff(20)
        if "DCOILWTICO" in r_df.columns:
            r_df["_oil_ma20"] = pd.to_numeric(r_df["DCOILWTICO"], errors="coerce").rolling(20, min_periods=5).mean()

    btc_map_4h, btc_sorted_4h, btc_map_1d = _load_btc_price_maps(btc_4h_df, radar)
    btc_sorted_1d = sorted(btc_map_1d.items(), key=lambda x: x[0])

    def _asof_row(df: Any, date_str: str) -> Any:
        if df is None or df.empty or not date_str:
            return None
        try:
            target = pd.Timestamp(date_str)
            sub = df.loc[df.index <= target]
            if not sub.empty:
                return sub.iloc[-1]
            return df.iloc[0]
        except Exception:
            return None

    def _row_exhaust_score_from_daily(r_row: Any, g_row: Any, overrides: Dict[str, Any]) -> Dict[str, Any]:
        def _g(row_obj: Any, col: str) -> Optional[float]:
            if row_obj is None:
                return None
            try:
                return _clean_num(row_obj.get(col), 4)
            except Exception:
                return None

        btc_px_ov = overrides.get("btc_price")
        return _compute_bear_exhaustion_status(
            bias_score=overrides.get("bias_score"),
            pos120=overrides.get("btc_pos120") if overrides.get("btc_pos120") is not None else _g(r_row, "pos120"),
            btc_price=btc_px_ov if btc_px_ov is not None else _g(r_row, "close"),
            btc_ema20=_g(r_row, "_btc_ema20"),
            btc_ret20=_g(r_row, "btc_ret20"),
            dgs2=_g(r_row, "DGS2"),
            dgs2_ma20=_g(r_row, "_dgs2_ma20"),
            dgs2_chg20=_g(r_row, "_dgs2_chg20"),
            real10=overrides.get("real10") if overrides.get("real10") is not None else _g(r_row, "DFII10"),
            real10_ma20=_g(r_row, "_real10_ma20"),
            real10_chg20=_g(r_row, "real10_chg20"),
            wti_oil=overrides.get("wti_oil") if overrides.get("wti_oil") is not None else _g(r_row, "DCOILWTICO"),
            oil_ma20=_g(r_row, "_oil_ma20"),
            hy_vs_ma60=_g(r_row, "hy_vs_ma60"),
            hy_oas=overrides.get("hy_oas") if overrides.get("hy_oas") is not None else _g(r_row, "BAMLH0A0HYM2"),
            vix=overrides.get("vix") if overrides.get("vix") is not None else _g(g_row, "vix_lag1"),
        )

    # 1) 4H series (latest 60 bars ~ 10 days)
    raw_4h: List[Dict[str, Any]] = []
    for row in (history_4h or [])[-60:]:
        ts = str(row.get("ts") or "")
        if not ts:
            continue
        item: Dict[str, Any] = {
            "ts": ts,
            "label": ts[5:] if len(ts) >= 16 else ts,
        }
        for k in _MACRO_HISTORY_FIELDS:
            item[k] = _clean_num(row.get(k), 2)
        raw_4h.append(item)

    series_4h: List[Dict[str, Any]] = []
    for idx, row in enumerate(raw_4h):
        prev_r = raw_4h[idx - 1] if idx > 0 else None
        r_daily = _asof_row(r_df, row["ts"][:10])
        g_daily = _asof_row(g_df, row["ts"][:10])
        btc_px_4h = _asof_ts_price(row["ts"], btc_map_4h, btc_sorted_4h)
        ex = _row_exhaust_score_from_daily(
            r_daily,
            g_daily,
            {
                "bias_score": row.get("bias_score"),
                "btc_pos120": row.get("btc_pos120"),
                "btc_price": btc_px_4h,
                "wti_oil": row.get("wti_oil"),
                "real10": row.get("real10"),
                "hy_oas": row.get("hy_oas"),
                "vix": row.get("vix"),
            },
        )
        interp = _interpret_period_diff(row, prev_r, bool(ex["confirmed_exhausted"]), "上根 4H")
        series_4h.append({
            "ts": row["ts"],
            "label": row["label"],
            "bias_score": row.get("bias_score"),
            "macro_score": row.get("macro_score"),
            "gold_score": row.get("gold_score"),
            "exhaust_score": ex["score"],
            "confirmed_exhausted": bool(ex["confirmed_exhausted"]),
            "bear_cnt": interp["bear_cnt"],
            "bull_cnt": interp["bull_cnt"],
            "net_interp": interp["net_interp"],
            "verdict_zh": interp["verdict_zh"],
            "verdict_cls": interp["verdict_cls"],
            "detail_zh": interp["detail_zh"],
            "delta_bias": interp["delta_bias"],
            "btc_price": btc_px_4h,
        })

    # Map date -> latest recorded 4H row (so recent daily bars align with 4H records)
    daily_recorded_bias: Dict[str, float] = {}
    for row in (history_4h or []):
        ts = str(row.get("ts") or "")
        bs = _clean_num(row.get("bias_score"), 2)
        if len(ts) >= 10 and bs is not None:
            daily_recorded_bias[ts[:10]] = bs

    # 2) Daily series (latest 90 calendar days from radar.daily_df)
    raw_1d: List[Dict[str, Any]] = []
    if r_df is not None and not r_df.empty:
        tail_df = r_df.tail(90)
        for dt_idx in tail_df.index:
            d_str = pd.Timestamp(dt_idx).strftime("%Y-%m-%d")
            r_row = tail_df.loc[dt_idx]

            m_sc = None
            if m_df is not None and not m_df.empty and dt_idx in m_df.index and "score_lag1" in m_df.columns:
                m_sc = _clean_num(m_df.loc[dt_idx, "score_lag1"], 2)
            elif "score_lag1" in r_df.columns:
                m_sc = _clean_num(r_row.get("score_lag1"), 2)

            g_sc = None
            vix_v = None
            if g_df is not None and not g_df.empty and dt_idx in g_df.index:
                if "gold_macro_score_lag1" in g_df.columns:
                    g_sc = _clean_num(g_df.loc[dt_idx, "gold_macro_score_lag1"], 2)
                if "vix_lag1" in g_df.columns:
                    vix_v = _clean_num(g_df.loc[dt_idx, "vix_lag1"], 2)

            wti_v = _clean_num(r_row.get("DCOILWTICO"), 2)
            real10_v = _clean_num(r_row.get("DFII10"), 2)
            dxy_v = _clean_num(r_row.get("dxy"), 2)
            hy_v = _clean_num(r_row.get("BAMLH0A0HYM2"), 2)
            p120_v = _clean_num(r_row.get("pos120"), 4)

            if d_str in daily_recorded_bias:
                b_sc = daily_recorded_bias[d_str]
            else:
                m_base = m_sc if m_sc is not None else 0.0
                net_m = _clean_num(r_row.get("net_macro"), 4)
                net_m_val = net_m if net_m is not None else 0.0
                h_spd = _clean_num(r_row.get("fed_hike_spread"), 4)
                h_spd_val = h_spd if h_spd is not None else 0.0
                proxy = max(-10.0, min(10.0, m_base * 0.55 + net_m_val * 0.95 - (h_spd_val / 0.25) * 0.45))
                b_sc = _clean_num(proxy, 2)

            raw_1d.append({
                "ts": d_str,
                "label": d_str[5:],
                "bias_score": b_sc,
                "macro_score": m_sc,
                "gold_score": g_sc,
                "wti_oil": wti_v,
                "real10": real10_v,
                "dxy": dxy_v,
                "hy_oas": hy_v,
                "vix": vix_v,
                "fw_hike_prob": None,
                "fed_speak": None,
                "btc_pos120": p120_v,
            })

    # Sync rightmost daily bar with curr_state so daily chart matches headline KPI tiles
    curr_ts = _canonical_4h_ts(curr_state.get("bar_close_tw"), curr_state.get("updated_tw"))
    curr_date = curr_ts[:10] if len(curr_ts) >= 10 else ""
    if curr_date:
        synced_fields = {k: _clean_num(curr_state.get(k), 2) for k in _MACRO_HISTORY_FIELDS}
        if synced_fields.get("vix") is None and vix_snap is not None:
            synced_fields["vix"] = _clean_num(getattr(vix_snap, "close", None), 2)
        if raw_1d and raw_1d[-1]["ts"] == curr_date:
            for k, val in synced_fields.items():
                if val is not None:
                    raw_1d[-1][k] = val
        elif (not raw_1d) or (curr_date > raw_1d[-1]["ts"]):
            row_new: Dict[str, Any] = {"ts": curr_date, "label": curr_date[5:]}
            row_new.update(synced_fields)
            raw_1d.append(row_new)

    latest_btc_live = btc_sorted_4h[-1][1] if btc_sorted_4h else (btc_sorted_1d[-1][1] if btc_sorted_1d else None)
    series_1d: List[Dict[str, Any]] = []
    for idx, row in enumerate(raw_1d):
        prev_r = raw_1d[idx - 1] if idx > 0 else None
        r_daily = _asof_row(r_df, row["ts"])
        g_daily = _asof_row(g_df, row["ts"])
        px_1d = _asof_ts_price(row["ts"], btc_map_1d, btc_sorted_1d)
        if idx == len(raw_1d) - 1 and latest_btc_live is not None:
            px_1d = latest_btc_live
        ex = _row_exhaust_score_from_daily(
            r_daily,
            g_daily,
            {
                "bias_score": row.get("bias_score"),
                "btc_pos120": row.get("btc_pos120"),
                "btc_price": px_1d,
                "wti_oil": row.get("wti_oil"),
                "real10": row.get("real10"),
                "hy_oas": row.get("hy_oas"),
                "vix": row.get("vix"),
            },
        )
        interp = _interpret_period_diff(row, prev_r, bool(ex["confirmed_exhausted"]), "前一日")
        series_1d.append({
            "ts": row["ts"],
            "label": row["label"],
            "bias_score": row.get("bias_score"),
            "macro_score": row.get("macro_score"),
            "gold_score": row.get("gold_score"),
            "exhaust_score": ex["score"],
            "confirmed_exhausted": bool(ex["confirmed_exhausted"]),
            "bear_cnt": interp["bear_cnt"],
            "bull_cnt": interp["bull_cnt"],
            "net_interp": interp["net_interp"],
            "verdict_zh": interp["verdict_zh"],
            "verdict_cls": interp["verdict_cls"],
            "detail_zh": interp["detail_zh"],
            "delta_bias": interp["delta_bias"],
            "btc_price": px_1d,
        })

    # Live exhaustion snapshot directly from calibrated 20-day trend columns + live BTC price
    last_r_daily = r_df.iloc[-1] if (r_df is not None and not r_df.empty) else None
    last_g_daily = g_df.iloc[-1] if (g_df is not None and not g_df.empty) else None
    exhaustion_live = _row_exhaust_score_from_daily(
        last_r_daily,
        last_g_daily,
        {
            "bias_score": _clean_num(curr_state.get("bias_score"), 2),
            "btc_pos120": _clean_num(radar.btc_pos120, 4) if radar is not None else _clean_num(curr_state.get("btc_pos120"), 2),
            "btc_price": latest_btc_live,
            "wti_oil": _clean_num(curr_state.get("wti_oil"), 2) or (_clean_num(radar.wti_oil_usd, 2) if radar is not None else None),
            "real10": _clean_num(curr_state.get("real10"), 2) or (_clean_num(radar.us10y_real_yield, 2) if radar is not None else None),
            "hy_oas": _clean_num(curr_state.get("hy_oas"), 2) or (_clean_num(radar.hy_credit_spread, 2) if radar is not None else None),
            "vix": _clean_num(curr_state.get("vix"), 2) or (_clean_num(getattr(vix_snap, "close", None), 2) if vix_snap is not None else None),
        },
    )

    # Ensure rightmost 4H & 1D points match live exhaustion score 1-to-1
    if series_4h:
        series_4h[-1]["exhaust_score"] = exhaustion_live["score"]
        series_4h[-1]["confirmed_exhausted"] = bool(exhaustion_live["confirmed_exhausted"])
        if (curr_state.get("bias_score") or 0) <= -1.5 and exhaustion_live["confirmed_exhausted"]:
            series_4h[-1]["verdict_zh"] = "🟢 利空出盡訊號"
            series_4h[-1]["verdict_cls"] = "badge-green"
    if series_1d:
        series_1d[-1]["exhaust_score"] = exhaustion_live["score"]
        series_1d[-1]["confirmed_exhausted"] = bool(exhaustion_live["confirmed_exhausted"])
        if (curr_state.get("bias_score") or 0) <= -1.5 and exhaustion_live["confirmed_exhausted"]:
            series_1d[-1]["verdict_zh"] = "🟢 利空出盡訊號"
            series_1d[-1]["verdict_cls"] = "badge-green"

    for i, item in enumerate(series_4h):
        item.update(_classify_lamp_and_divergence(item, series_4h[:i], is_4h=True))
    for i, item in enumerate(series_1d):
        item.update(_classify_lamp_and_divergence(item, series_1d[:i], is_4h=False))

    return {
        "series_4h": series_4h,
        "series_1d": series_1d,
        "exhaustion_live": exhaustion_live,
    }


def _render_macro_trend_chart_html(payload: Dict[str, Any]) -> str:
    """Render BTC real price + traffic-light sentiment bricks + Bear-Exhaustion Radar."""
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    ex = payload.get("exhaustion_live") or _compute_bear_exhaustion_status()

    check_cards_html = []
    for chk in ex.get("checks", []):
        st = chk.get("state", "wait")
        icon = "✅" if st == "pass" else ("🟡" if st == "partial" else "⏳")
        cls = "is-pass" if st == "pass" else ("is-partial" if st == "partial" else "is-wait")
        key_tag = (
            f'<span class="mtc-key-tag">{html.escape(str(chk.get("key_label") or "關鍵確認"))}</span>'
            if chk.get("is_key") else ""
        )
        check_cards_html.append(
            f'<div class="mtc-check-card {cls}">'
            f'<div class="mtc-chk-top"><span class="mtc-chk-title">{icon} {html.escape(str(chk["title"]))}</span>{key_tag}</div>'
            f'<div class="mtc-chk-metric">{html.escape(str(chk["metric_zh"]))}</div>'
            f'<div class="mtc-chk-note">{html.escape(str(chk["status_zh"]))}</div>'
            f'</div>'
        )
    checks_grid_html = "".join(check_cards_html)

    js_template = """    <script>
    (function initMacroTrendChart() {
      const box = document.getElementById('macro-trend-chart-box');
      if (!box || box.dataset.mtcInit === '1') return;
      box.dataset.mtcInit = '1';

      const DATA = __MTC_PAYLOAD__;
      const svg = box.querySelector('.mtc-svg');
      const svgWrap = box.querySelector('.mtc-svg-wrap');
      const logWrap = box.querySelector('.mtc-log-wrap');
      const readoutEl = box.querySelector('.mtc-readout');
      const legendEl = box.querySelector('.mtc-legend');
      const tfBtns = Array.from(box.querySelectorAll('.mtc-seg-btn'));
      const modeBtns = Array.from(box.querySelectorAll('.mtc-mode-btn'));

      const series4h = Array.isArray(DATA.series_4h) ? DATA.series_4h : [];
      const series1d = Array.isArray(DATA.series_1d) ? DATA.series_1d : [];

      let currentTf = series4h.length >= 2 ? '4h' : '1d30';
      let currentMode = 'chart';
      let hoverIdx = null;

      const LAMP_COL = {
        bull: '#10b981',
        ease: '#38bdf8',
        bear_more: '#ef4444',
        bear_flat: '#f97316',
        neutral: '#64748b',
      };
      const LAMP_BG = {
        bull: 'rgba(16, 185, 129, 0.10)',
        ease: 'rgba(56, 189, 248, 0.09)',
        bear_more: 'rgba(239, 68, 68, 0.10)',
        bear_flat: 'rgba(249, 115, 22, 0.06)',
        neutral: 'rgba(148, 163, 184, 0.02)',
      };

      function getRows() {
        if (currentTf === '4h') return series4h;
        if (currentTf === '1d30') return series1d.slice(-30);
        return series1d.slice(-90);
      }

      function tfStepLabel() {
        return currentTf === '4h' ? '較上根 4H' : '較前一日';
      }

      function isNum(v) {
        return typeof v === 'number' && Number.isFinite(v);
      }

      function fmtUsd(v) {
        if (!isNum(v)) return '—';
        return '$' + Math.round(v).toLocaleString('en-US');
      }

      function fmtUsdShort(v) {
        if (!isNum(v)) return '—';
        if (v >= 1000) return '$' + (v / 1000).toFixed(v >= 100000 ? 0 : 1) + 'k';
        return '$' + Math.round(v);
      }

      function esc(s) {
        return String(s === null || s === undefined ? '' : s)
          .replace(/&/g, '&amp;')
          .replace(/</g, '&lt;')
          .replace(/>/g, '&gt;')
          .replace(/"/g, '&quot;');
      }

      function svgEl(tag, attrs, text) {
        const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
        if (attrs) {
          Object.keys(attrs).forEach((k) => el.setAttribute(k, String(attrs[k])));
        }
        if (text !== undefined && text !== null) el.textContent = String(text);
        return el;
      }

      function renderReadout(rows, idx) {
        if (!readoutEl) return;
        if (!rows.length) {
          readoutEl.innerHTML = '<span class="muted">尚無足夠歷史資料。</span>';
          return;
        }
        const safeIdx = Math.max(0, Math.min(rows.length - 1, idx));
        const r = rows[safeIdx];
        const tag = safeIdx === rows.length - 1 ? '最新' : '歷史';
        let chgHtml = '';
        if (isNum(r.btc_step_pct)) {
          const cCls = r.btc_step_pct > 0 ? 'pos' : (r.btc_step_pct < 0 ? 'neg' : 'muted');
          const cStr = (r.btc_step_pct > 0 ? '+' : '') + r.btc_step_pct.toFixed(2) + '%';
          chgHtml = ` <span class="${cCls}" style="font-weight:700;">(${tfStepLabel()} ${cStr})</span>`;
        }
        const divBadge = (r.div_code && r.div_code !== 'NONE')
          ? `<span class="badge ${esc(r.div_cls || 'badge-slate')}" style="font-size:0.69rem;padding:1px 7px;">${esc(r.div_zh || '')}</span>`
          : '';
        readoutEl.innerHTML =
          `<div class="mtc-readout-top">` +
            `<span class="mtc-ro-ts"><span class="muted">[${tag}]</span> <strong>${esc(r.label || r.ts)}</strong></span>` +
            `<span style="color:#fbbf24;"><b>₿ BTC ${fmtUsd(r.btc_price)}</b>${chgHtml}</span>` +
            `<span class="badge ${esc(r.verdict_cls || 'badge-slate')}" style="font-size:0.70rem;padding:1px 8px;">${esc(r.verdict_zh || '—')}</span>` +
            divBadge +
          `</div>` +
          `<div class="mtc-readout-detail"><span class="muted">本期原因：</span>${esc(r.detail_zh || '—')}</div>`;
      }

      function renderLog(rows) {
        if (!logWrap) return;
        const recent = rows.slice(-12).reverse();
        if (!recent.length) {
          logWrap.innerHTML = '<div class="muted" style="padding:10px;font-size:0.76rem;">尚無紀錄。</div>';
          return;
        }
        const body = recent.map((r) => {
          const chg = isNum(r.btc_step_pct)
            ? ` <span class="${r.btc_step_pct > 0 ? 'pos' : (r.btc_step_pct < 0 ? 'neg' : 'muted')}" style="font-size:0.68rem;">${r.btc_step_pct > 0 ? '+' : ''}${r.btc_step_pct.toFixed(1)}%</span>`
            : '';
          const divTxt = (r.div_code && r.div_code !== 'NONE')
            ? `<span class="badge ${esc(r.div_cls || 'badge-slate')}" style="font-size:0.66rem;padding:1px 6px;">${esc((r.div_zh || '').split('（')[0])}</span>`
            : '<span class="muted">—</span>';
          return `<tr>` +
            `<td style="white-space:nowrap;"><strong>${esc(r.label || r.ts)}</strong></td>` +
            `<td style="white-space:nowrap;color:#fbbf24;"><b>${fmtUsd(r.btc_price)}</b>${chg}</td>` +
            `<td style="white-space:nowrap;"><span class="badge ${esc(r.verdict_cls || 'badge-slate')}" style="font-size:0.68rem;padding:1px 6px;">${esc(r.verdict_zh || '—')}</span></td>` +
            `<td style="white-space:nowrap;">${divTxt}</td>` +
            `<td style="font-size:0.72rem;color:#cbd5e1;">${esc(r.detail_zh || '—')}</td>` +
          `</tr>`;
        }).join('');
        logWrap.innerHTML =
          `<table class="mtc-log-table">` +
            `<thead><tr><th>時間</th><th>BTC 幣價</th><th>市場解讀燈號</th><th>背離對照</th><th>本期變動原因</th></tr></thead>` +
            `<tbody>${body}</tbody>` +
          `</table>`;
      }

      function renderChart(rows, activeIdx) {
        if (!svg) return;
        while (svg.firstChild) svg.removeChild(svg.firstChild);

        const W = 860, H = 256;
        const PL = 60, PR = 18, PT = 16, PB_PRICE = 166;
        const plotW = W - PL - PR;
        const plotH = PB_PRICE - PT;
        const LAMP_Y = 180, LAMP_H = 24;
        const DIV_Y = 210, DIV_H = 14;

        const defs = svgEl('defs');
        const grad = svgEl('linearGradient', { id: 'mtc-btc-grad', x1: '0', y1: '0', x2: '0', y2: '1' });
        grad.appendChild(svgEl('stop', { offset: '0%', 'stop-color': '#fbbf24', 'stop-opacity': '0.26' }));
        grad.appendChild(svgEl('stop', { offset: '100%', 'stop-color': '#fbbf24', 'stop-opacity': '0.02' }));
        defs.appendChild(grad);
        svg.appendChild(defs);

        if (!rows.length) {
          svg.appendChild(svgEl('text', {
            x: W / 2, y: (PT + PB_PRICE) / 2, 'text-anchor': 'middle', fill: '#94a3b8', 'font-size': '13',
          }, '尚無歷史數據'));
          return;
        }

        const pVals = rows.map((r) => r.btc_price).filter(isNum);
        if (!pVals.length) {
          svg.appendChild(svgEl('text', {
            x: W / 2, y: (PT + PB_PRICE) / 2, 'text-anchor': 'middle', fill: '#94a3b8', 'font-size': '13',
          }, '尚無 BTC 價格資料'));
          return;
        }

        let minP = Math.min.apply(null, pVals);
        let maxP = Math.max.apply(null, pVals);
        const span = maxP - minP;
        const pad = span > 0 ? span * 0.14 : maxP * 0.03;
        minP -= pad;
        maxP += pad;
        const pSpan = (maxP - minP) || 1;

        const stepW = plotW / Math.max(1, rows.length);
        const xOf = (i) => rows.length <= 1 ? (PL + plotW / 2) : (PL + (i / (rows.length - 1)) * plotW);
        const yOf = (v) => PT + (1 - (v - minP) / pSpan) * plotH;

        // Soft vertical weather tint behind BTC price matching each bar's market lamp
        rows.forEach((r, i) => {
          const cx = xOf(i);
          const bx = Math.max(PL, cx - stepW / 2);
          const bw = Math.min(W - PR - bx, stepW + 0.5);
          const bg = LAMP_BG[r.lamp_code] || LAMP_BG.neutral;
          svg.appendChild(svgEl('rect', {
            x: bx.toFixed(1), y: PT, width: Math.max(1, bw).toFixed(1), height: plotH, fill: bg,
          }));
        });

        // Horizontal Y grid & dollar labels
        [0, 0.5, 1].forEach((f) => {
          const val = maxP - f * pSpan;
          const y = PT + f * plotH;
          svg.appendChild(svgEl('line', {
            x1: PL, y1: y.toFixed(1), x2: W - PR, y2: y.toFixed(1),
            stroke: 'rgba(148, 163, 184, 0.16)', 'stroke-width': '1',
          }));
          svg.appendChild(svgEl('text', {
            x: PL - 7, y: (y + 3.5).toFixed(1), 'text-anchor': 'end', fill: '#cbd5e1', 'font-size': '10',
          }, fmtUsdShort(val)));
        });

        // BTC price curve (single clean gold line + subtle area)
        let segs = [], cur = [];
        for (let i = 0; i < rows.length; i++) {
          if (isNum(rows[i].btc_price)) cur.push({ i, x: xOf(i), y: yOf(rows[i].btc_price) });
          else if (cur.length) { segs.push(cur); cur = []; }
        }
        if (cur.length) segs.push(cur);
        segs.forEach((seg) => {
          if (seg.length >= 2) {
            const dArea = `M ${seg[0].x.toFixed(1)} ${PB_PRICE} ` +
              seg.map((p) => `L ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ') +
              ` L ${seg[seg.length - 1].x.toFixed(1)} ${PB_PRICE} Z`;
            svg.appendChild(svgEl('path', { d: dArea, fill: 'url(#mtc-btc-grad)' }));
            const dLine = seg.map((p, k) => `${k === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ');
            svg.appendChild(svgEl('path', {
              d: dLine, fill: 'none', stroke: '#fbbf24',
              'stroke-width': '2.4', 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
            }));
          }
        });

        // Sparse divergence / confirmed-exhaustion dots on BTC line
        let lastTagX = -999;
        for (let i = 0; i < rows.length; i++) {
          const r = rows[i];
          if (!isNum(r.btc_price)) continue;
          const mx = xOf(i), my = yOf(r.btc_price);
          if (r.confirmed_exhausted === true) {
            svg.appendChild(svgEl('circle', {
              cx: mx.toFixed(1), cy: my.toFixed(1), r: '4.2',
              fill: '#10b981', stroke: '#0f172a', 'stroke-width': '1.4',
            }));
            if (mx - lastTagX >= 44) {
              svg.appendChild(svgEl('text', {
                x: mx.toFixed(1), y: Math.max(PT + 10, my - 7).toFixed(1), 'text-anchor': 'middle',
                fill: '#34d399', 'font-size': '9.5', 'font-weight': '700',
              }, '出盡'));
              lastTagX = mx;
            }
          } else if (r.div_code === 'BEAR_DIV' && (i === rows.length - 1 || mx - lastTagX >= 44)) {
            svg.appendChild(svgEl('circle', {
              cx: mx.toFixed(1), cy: my.toFixed(1), r: '3.6',
              fill: '#22d3ee', stroke: '#0f172a', 'stroke-width': '1.3',
            }));
            if (i === rows.length - 1) {
              svg.appendChild(svgEl('text', {
                x: (mx - 6).toFixed(1), y: Math.max(PT + 10, my - 8).toFixed(1), 'text-anchor': 'end',
                fill: '#22d3ee', 'font-size': '9.5', 'font-weight': '700',
              }, '⚡硬撐'));
            }
            lastTagX = mx;
          }
        }

        // Strip 1: Traffic-light market lamp bricks
        svg.appendChild(svgEl('text', {
          x: PL - 7, y: LAMP_Y + LAMP_H / 2 + 3.5, 'text-anchor': 'end', fill: '#cbd5e1', 'font-size': '10', 'font-weight': '700',
        }, '市場燈號'));
        // Strip 2: Divergence bricks
        svg.appendChild(svgEl('text', {
          x: PL - 7, y: DIV_Y + DIV_H / 2 + 3.5, 'text-anchor': 'end', fill: '#94a3b8', 'font-size': '9.5',
        }, '背離訊號'));

        const brickW = Math.max(2, stepW - (rows.length > 45 ? 1.0 : 1.6));
        rows.forEach((r, i) => {
          const cx = xOf(i);
          const bx = Math.max(PL, cx - brickW / 2);
          const isAct = i === activeIdx;
          svg.appendChild(svgEl('rect', {
            x: bx.toFixed(1), y: LAMP_Y, width: brickW.toFixed(1), height: LAMP_H, rx: '2',
            fill: LAMP_COL[r.lamp_code] || LAMP_COL.neutral,
            opacity: isAct ? '1' : '0.84',
            stroke: isAct ? '#f8fafc' : 'none',
            'stroke-width': isAct ? '1.6' : '0',
          }));

          const divFill = r.div_code === 'BEAR_DIV'
            ? '#22d3ee'
            : (r.div_code === 'BULL_DIV' ? '#fb923c' : 'rgba(148, 163, 184, 0.16)');
          svg.appendChild(svgEl('rect', {
            x: bx.toFixed(1), y: DIV_Y, width: brickW.toFixed(1), height: DIV_H, rx: '2',
            fill: divFill,
            opacity: isAct ? '1' : '0.88',
            stroke: isAct ? '#f8fafc' : 'none',
            'stroke-width': isAct ? '1.2' : '0',
          }));
        });

        // X-axis ticks
        const maxTicks = rows.length <= 6 ? rows.length : 6;
        const tickIdxs = new Set();
        if (rows.length === 1) tickIdxs.add(0);
        else {
          for (let t = 0; t < maxTicks; t++) {
            tickIdxs.add(Math.round((t / (maxTicks - 1)) * (rows.length - 1)));
          }
        }
        tickIdxs.forEach((i) => {
          const anchor = i === 0 ? 'start' : (i === rows.length - 1 ? 'end' : 'middle');
          svg.appendChild(svgEl('text', {
            x: xOf(i).toFixed(1), y: H - 10, 'text-anchor': anchor, fill: '#94a3b8', 'font-size': '10',
          }, rows[i].label || rows[i].ts));
        });

        // Active vertical crosshair + BTC price ring
        const ax = xOf(activeIdx);
        svg.appendChild(svgEl('line', {
          x1: ax.toFixed(1), y1: PT, x2: ax.toFixed(1), y2: DIV_Y + DIV_H,
          stroke: 'rgba(248, 250, 252, 0.40)', 'stroke-width': '1', 'stroke-dasharray': '3 3',
        }));
        if (isNum(rows[activeIdx].btc_price)) {
          svg.appendChild(svgEl('circle', {
            cx: ax.toFixed(1), cy: yOf(rows[activeIdx].btc_price).toFixed(1), r: '5',
            fill: '#0f172a', stroke: '#fbbf24', 'stroke-width': '2.5',
          }));
        }

        // Scrub hit overlay
        const hit = svgEl('rect', {
          x: PL, y: PT, width: plotW, height: (DIV_Y + DIV_H) - PT,
          fill: 'transparent', style: 'cursor:crosshair;',
        });
        const pickIndex = (clientX) => {
          const rect = svg.getBoundingClientRect();
          if (!rect.width) return;
          const svgX = ((clientX - rect.left) / rect.width) * W;
          const ratio = Math.max(0, Math.min(1, (svgX - PL) / plotW));
          const idx = rows.length <= 1 ? 0 : Math.round(ratio * (rows.length - 1));
          if (idx !== hoverIdx) {
            hoverIdx = idx;
            render();
          }
        };
        hit.addEventListener('mousemove', (e) => pickIndex(e.clientX));
        hit.addEventListener('click', (e) => pickIndex(e.clientX));
        hit.addEventListener('touchstart', (e) => {
          if (e.touches && e.touches[0]) pickIndex(e.touches[0].clientX);
        }, { passive: true });
        hit.addEventListener('touchmove', (e) => {
          if (e.touches && e.touches[0]) pickIndex(e.touches[0].clientX);
        }, { passive: true });
        hit.addEventListener('mouseleave', () => {
          if (hoverIdx !== null) { hoverIdx = null; render(); }
        });
        svg.appendChild(hit);
      }

      function render() {
        const rows = getRows();
        tfBtns.forEach((b) => b.classList.toggle('active', b.dataset.tf === currentTf));
        modeBtns.forEach((b) => b.classList.toggle('active', b.dataset.mode === currentMode));

        const activeIdx = (hoverIdx !== null && hoverIdx >= 0 && hoverIdx < rows.length)
          ? hoverIdx
          : Math.max(0, rows.length - 1);
        renderReadout(rows, activeIdx);

        if (currentMode === 'log') {
          if (svgWrap) svgWrap.style.display = 'none';
          if (logWrap) logWrap.style.display = 'block';
          renderLog(rows);
        } else {
          if (svgWrap) svgWrap.style.display = 'block';
          if (logWrap) logWrap.style.display = 'none';
          renderChart(rows, activeIdx);
        }

        if (legendEl) {
          legendEl.innerHTML =
            `<div class="mtc-legend-items">` +
              `<span><i style="background:#fbbf24;"></i>BTC 真實幣價</span>` +
              `<span><i style="background:#ef4444;height:7px;"></i>偏空擴大</span>` +
              `<span><i style="background:#f97316;height:7px;"></i>偏空持平</span>` +
              `<span><i style="background:#38bdf8;height:7px;"></i>開始緩和</span>` +
              `<span><i style="background:#10b981;height:7px;"></i>利多／確認出盡</span>` +
              `<span><i style="background:#22d3ee;height:7px;"></i>⚡背離：總經空但幣價硬撐</span>` +
            `</div>` +
            `<div class="mtc-legend-note">滑過或點擊方塊看當時幣價與原因</div>`;
        }
      }

      tfBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
          const tf = btn.dataset.tf;
          if (!tf || tf === currentTf) return;
          currentTf = tf;
          hoverIdx = null;
          render();
        });
      });
      modeBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
          const m = btn.dataset.mode;
          if (!m || m === currentMode) return;
          currentMode = m;
          render();
        });
      });

      render();
    })();
    </script>"""

    js_html = js_template.replace("__MTC_PAYLOAD__", payload_json)
    return f"""
      <div class="macro-trend-box" id="macro-trend-chart-box">
        <div class="mtc-head">
          <div class="mtc-title-wrap">
            <strong>₿ BTC 幣價 × 市場解讀紅綠燈</strong>
            <span class="badge {html.escape(str(ex['badge_cls']))}" style="font-size:0.71rem;padding:2px 8px;">{html.escape(str(ex['stage_zh']))}（{ex['score']:.1f}/5 關）</span>
          </div>
          <div class="mtc-seg-group" role="tablist" aria-label="時間週期切換">
            <button type="button" class="mtc-seg-btn" data-tf="4h">每 4 小時</button>
            <button type="button" class="mtc-seg-btn" data-tf="1d30">每日 (30日)</button>
            <button type="button" class="mtc-seg-btn" data-tf="1d90">每日 (90日)</button>
          </div>
        </div>
        <div class="mtc-mode-bar">
          <div class="mtc-pills" role="group" aria-label="檢視模式" style="margin-bottom:0;">
            <button type="button" class="mtc-pill mtc-mode-btn active" data-mode="chart">📊 幣價＋紅綠燈對照</button>
            <button type="button" class="mtc-pill mtc-mode-btn" data-mode="log">📋 逐筆解讀紀錄</button>
          </div>
        </div>
        <div class="mtc-readout"></div>
        <div class="mtc-svg-wrap">
          <svg class="mtc-svg" viewBox="0 0 860 256" role="img" aria-label="BTC 幣價與市場解讀紅綠燈對照圖"></svg>
        </div>
        <div class="mtc-log-wrap" style="display:none;"></div>
        <div class="mtc-legend"></div>

        <div class="mtc-exhaust-box" id="bear-exhaustion-radar">
          <div class="mtc-exhaust-head">
            <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <strong>🔍 現在利空出盡了嗎？（5 大條件即時檢核）</strong>
              <span class="badge {html.escape(str(ex['badge_cls']))}" style="font-size:0.71rem;padding:2px 8px;">{ex['score']:.1f} / 5 關 · {html.escape(str(ex['stage_zh']))}</span>
            </div>
          </div>
          <div class="mtc-exhaust-action">{html.escape(str(ex['action_zh']))}</div>
          <div class="mtc-check-grid">{checks_grid_html}</div>
          <details class="mtc-exhaust-guide">
            <summary>💡 實測近 3 年回測：為什麼以前會誤判？現在怎麼看才真的跟幣價正相關？</summary>
            <div class="guide-body" style="margin-top:6px;">
              <div><b>① 舊公式誤判原因：</b>先前用 5 天短波動（雜訊太大）＋沒有要求「幣價站回 20日線」，導致 11~12 月主跌段 BTC 跌破均線 10% 時誤亮綠燈（接飛刀）。</div>
              <div><b>② 新版 5 關實測近 3 年低位區（位階 ≤40%）BTC 表現：</b>1～2 關 14日平均報酬 <b>-1.4%</b>（常是下跌中繼假反彈）➔ 3 關轉正 <b>+3.0%</b>（勝率 62%）➔ <b>≥4 關（且過 ②＋③/④）14日平均 +3.9%（勝率 76%）／30日勝率 83%</b>。</div>
              <div><b>③ 一句話口訣：</b><b>沒站回 20日均線（②）＋美債 2Y/10Y 實質利率月趨勢沒轉跌（③④），都只是超跌反抽，不是真・利空出盡！</b></div>
            </div>
          </details>
        </div>
      </div>
      {js_html}
    """


def render_top_macro_diff_card_html(
    radar: Optional[SpatiotemporalRadarSnapshot],
    gold_radar: Optional[GoldMacroRadarSnapshot] = None,
    macro_snap: Any = None,
    vix_snap: Any = None,
    bar_key: Optional[str] = None,
    persist: bool = True,
    btc_4h_df: Optional[pd.DataFrame] = None,
    include_trend_chart: bool = True,
) -> str:
    """
    Homepage Block 1: Clean 4H-anchored Macro Diff Summary + WTI Oil highlight
    (replaces the cluttered bubble SVG at the top of the page).
    """
    if radar is None:
        return ""

    bias_info = _compute_macro_bias_and_delta(
        radar,
        macro_snap,
        vix_snap,
        persist=persist,
        bar_key=bar_key,
        gold_radar=gold_radar,
    )
    prev_st = bias_info["prev_state"] or {}
    curr_st = bias_info["curr_state"]
    prev_ref = bias_info["prev_label_ref"]
    changed_rows = bias_info["changed_rows"]
    unchanged_rows = bias_info["unchanged_rows"]

    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0
    macro_reg = str(getattr(macro_snap, "lag1_regime", "NEUTRAL")) if macro_snap is not None else "NEUTRAL"
    macro_date = str(getattr(macro_snap, "lag1_date_str", "")) if macro_snap is not None else ""
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    oil_comp = comps.get("CL=F", {}) if isinstance(comps, dict) else {}
    oil_score = float(oil_comp.get("score", 0.0)) if isinstance(oil_comp, dict) else 0.0
    oil_roc5 = float(bias_info["oil_roc5"])

    # Tile 1: Crypto / US Macro Summary
    prev_bias_opt = prev_st.get("bias_score")
    if prev_bias_opt is not None:
        pb = float(prev_bias_opt)
        db = float(bias_info["delta_bias"])
        db_cls = "neg" if db <= -0.20 else ("pos" if db >= 0.20 else "muted")
        bias_pair_html = (
            f'<span class="muted" style="font-size:0.86rem;">{pb:+.2f}</span>'
            f' <span class="muted">→</span> '
            f'<strong class="{ "neg" if bias_info["bias_score"] < 0 else ("pos" if bias_info["bias_score"] > 0 else "neu") }" style="font-size:1.18rem;">{bias_info["bias_score"]:+.2f}</strong>'
            f' <span class="{db_cls}" style="font-size:0.78rem;font-weight:700;">({db:+.2f})</span>'
        )
    else:
        bias_pair_html = (
            f'<strong class="cyan" style="font-size:1.18rem;">{bias_info["bias_score"]:+.2f}</strong>'
            f' <span class="muted" style="font-size:0.75rem;">/ ±10</span>'
        )
    reg_filter_zh = (
        "禁逆勢空" if macro_reg == "RISK_ON"
        else ("禁追多・美股抱現金" if macro_reg == "RISK_OFF" else "多空雙向")
    )
    is_bf = radar.active_gear_code != "CHOP_HARVEST"
    gear_cls = "badge-amber" if radar.active_gear_code == "BIG_FISH_SHORT" else ("badge-green" if is_bf else "badge-cyan")

    # Tile 2: WTI Oil highlight
    oil_px = float(radar.wti_oil_usd)
    oil_pct = float(radar.oil_pct252) * 100.0
    if oil_px >= 80.0:
        oil_cls, oil_tone = "neg", "高油價推升通膨・偏空"
    elif oil_px <= 72.0:
        oil_cls, oil_tone = "pos", "油價溫和・舒緩通膨利多"
    else:
        oil_cls, oil_tone = "neu", "偏高觀察・留意通膨黏性"
    prev_oil_opt = prev_st.get("wti_oil")
    if prev_oil_opt is not None:
        doil = oil_px - float(prev_oil_opt)
        if abs(doil) >= 0.30:
            doil_cls = "neg" if doil > 0 else "pos"
            oil_delta_html = f'<span class="{doil_cls}" style="font-size:0.76rem;font-weight:700;">上根 ${float(prev_oil_opt):.2f} → {doil:+.2f}</span>'
        else:
            oil_delta_html = f'<span class="muted" style="font-size:0.75rem;">4H 持平 · 近5日 <b class="{"neg" if oil_roc5 > 0 else "pos"}">{oil_roc5:+.1f}%</b></span>'
    else:
        oil_delta_html = f'<span class="muted" style="font-size:0.75rem;">近5日 <b class="{"neg" if oil_roc5 > 0 else "pos"}">{oil_roc5:+.1f}%</b></span>'

    # Tile 3: Gold Dedicated Macro Summary
    if gold_radar is not None:
        g_reg = gold_radar.gold_regime_lag1
        g_cls = "badge-green" if g_reg == "GOLD_BULL" else ("badge-red" if g_reg == "GOLD_BEAR" else "badge-amber")
        g_reg_zh = regime_zh_short(g_reg)
        prev_g_opt = prev_st.get("gold_score")
        if prev_g_opt is not None and abs(float(gold_radar.gold_score_lag1) - float(prev_g_opt)) >= 0.25:
            dg = float(gold_radar.gold_score_lag1) - float(prev_g_opt)
            dg_cls = "pos" if dg > 0 else "neg"
            g_delta_html = f' <span class="{dg_cls}" style="font-size:0.75rem;font-weight:700;">({float(prev_g_opt):+.1f} → {gold_radar.gold_score_lag1:+.1f})</span>'
        else:
            g_delta_html = ""
        if getattr(gold_radar, "active_gear_code", "") == "GOLD_CHOP_RANGE":
            g_gear_zh = "🐟 黃金震盪區間 0.48R"
            g_gear_cls = "badge-cyan"
        elif getattr(gold_radar, "floor_guard_active", False):
            g_gear_zh = "🛡️ 震盪雙向 0.48R"
            g_gear_cls = "badge-cyan"
        elif getattr(gold_radar, "active_gear_code", "") == "GOLD_BIG_FISH_BOTH":
            g_gear_zh = "🐋 黃金雙向大魚檔"
            g_gear_cls = "badge-amber"
        elif getattr(gold_radar, "active_gear_code", "") == "GOLD_BIG_FISH_LONG":
            g_gear_zh = "⚖️ 多大魚 / 空0.48R"
            g_gear_cls = "badge-amber"
        elif getattr(gold_radar, "active_gear_code", "") == "GOLD_BIG_FISH_SHORT":
            g_gear_zh = "⚖️ 空大魚 / 多0.48R"
            g_gear_cls = "badge-amber"
        elif gold_radar.short_harvest_active:
            g_gear_zh = "🐟 戰術空 0.48R"
            g_gear_cls = "badge-cyan"
        else:
            g_gear_zh = "🐋 深空頭大魚檔"
            g_gear_cls = "badge-amber"
        gold_tile_html = f"""
        <div class="macro-mini-tile" style="border-top-color:#eab308;">
          <div class="mm-head"><span>🥇 黃金專屬總經</span><span class="badge {g_gear_cls}" style="font-size:0.65rem;padding:1px 6px;">{g_gear_zh}</span></div>
          <div class="mm-main"><span class="badge {g_cls}" style="font-size:0.76rem;padding:2px 8px;">{html.escape(g_reg_zh)}</span> <strong>{gold_radar.gold_score_lag1:+.2f}</strong><span class="muted" style="font-size:0.73rem;">/±8</span>{g_delta_html}</div>
          <div class="mm-sub">10Y實質 <b>{gold_radar.real_yield_10y:.2f}%</b> · DXY <b>{gold_radar.dxy_close:.1f}</b> · 位階 <b>{gold_radar.gold_pos120*100:.0f}%</b></div>
        </div>
        """
    else:
        gold_tile_html = ""

    # Diff Table (only changed rows!)
    if changed_rows:
        tr_parts = []
        for r in changed_rows:
            tr_parts.append(
                f'<tr>'
                f'<td class="span-2" data-label="有變動的指標"><strong>{html.escape(r["label"])}</strong></td>'
                f'<td class="muted" data-label="{html.escape(prev_ref)}">{html.escape(r["prev_str"])}</td>'
                f'<td data-label="本次 4H"><strong>{html.escape(r["curr_str"])}</strong></td>'
                f'<td data-label="變化"><strong class="{r["impact_cls"]}">{html.escape(r["delta_str"])}</strong></td>'
                f'<td class="{r["impact_cls"]} span-2" data-label="市場解讀" style="font-size:0.76rem;">{html.escape(r["impact_zh"])}</td>'
                f'</tr>'
            )
        diff_body_html = f"""
        <div class="table-wrap" style="margin-top:10px;">
          <table class="compact-diff-table">
            <thead>
              <tr><th>本根 4H 有變動的指標</th><th>{html.escape(prev_ref)}</th><th>本次 4H</th><th>變化</th><th>市場解讀</th></tr>
            </thead>
            <tbody>{''.join(tr_parts)}</tbody>
          </table>
        </div>
        """
    else:
        no_chg_msg = (
            f"✅ 本根 4H 各項核心總經指標與 {html.escape(prev_ref)} 持平（無新增突發變動）"
            if bias_info["used_prev"]
            else "ℹ️ 已建立本根 4H 總經基準快照；下根 4H 收盤更新時將自動列出前後變化。"
        )
        diff_body_html = f'<div class="diff-flat-note">{no_chg_msg}</div>'

    if unchanged_rows:
        flat_chips = [
            f'<span>{html.escape(r["label"].replace("🛢️ ", "").replace("🥇 ", ""))} <b>{html.escape(r["curr_str"])}</b></span>'
            for r in unchanged_rows
        ]
        unchanged_html = f'<div class="diff-unchanged-line"><span class="muted">無變動：</span>{" · ".join(flat_chips)}</div>'
    else:
        unchanged_html = ""

    chain = compute_macro_causal_cycle_forecast(
        radar,
        gold_radar=gold_radar,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
    )
    chain_steps_html = "".join(
        f"""
        <div class="chain-step {html.escape(lk.get('step_tone_cls', ''))}">
          <div class="cs-top">
            <span class="cs-title">{html.escape(lk['step'])}</span>
            <span class="badge {lk['badge_cls']}" style="font-size:0.62rem;padding:1px 6px;">{html.escape(lk['status_zh'])}</span>
          </div>
          <div class="cs-metrics">{lk['metrics_html']}</div>
        </div>
        """
        for lk in chain["links"]
    )
    chain_ded_detail_html = "".join(
        f'<div><b>{html.escape(lk["step"])}：</b>{html.escape(lk["deduction_zh"])}</div>'
        for lk in chain["links"]
    )
    puzzle_pills_html = "".join(
        f'<span class="badge {p_cls}" style="font-size:0.71rem;padding:2px 8px;">{html.escape(p_txt)}</span>'
        for p_txt, p_cls in chain["puzzle_pills"]
    )
    g_chain_box_html = ""
    if gold_radar is not None:
        g_chain = compute_gold_macro_causal_cycle_forecast(
            radar,
            gold_radar=gold_radar,
            macro_snap=macro_snap,
            vix_snap=vix_snap,
        )
        g_steps_html = "".join(
            f"""
        <div class="chain-step">
          <div class="cs-top">
            <span class="cs-title">{html.escape(lk['step'])}</span>
            <span class="badge {lk['badge_cls']}" style="font-size:0.64rem;padding:1px 6px;">{html.escape(lk['status_zh'])}</span>
          </div>
          <div class="cs-metrics">{lk['metrics_html']}</div>
          <div class="cs-ded">{html.escape(lk['deduction_zh'])}</div>
        </div>
        """
            for lk in g_chain["links"]
        )
        g_pills_html = "".join(
            f'<span class="badge {p_cls}" style="font-size:0.71rem;padding:2px 8px;">{html.escape(p_txt)}</span>'
            for p_txt, p_cls in g_chain["puzzle_pills"]
        )
        g_chain_box_html = f"""
      <div class="macro-causal-chain-box" id="gold-macro-causal-chain-box" style="margin-top:10px;border-left:3px solid #eab308;border-color:rgba(234,179,8,0.34);background:rgba(234,179,8,0.035);">
        <div class="fwd-head">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>🥇 黃金專屬 5 步大局因果推演（1~3 個月宏觀週期・與幣圈脫鉤）</strong>
            <span class="badge {g_chain['stage_badge_cls']}" style="font-size:0.73rem;padding:2px 9px;">{html.escape(g_chain['stage_label_zh'])}</span>
          </div>
          <span class="muted" style="font-size:0.72rem;">油價/通膨 → 就業 → 10Y實質利率 → 美元/避險分流 → 黃金位階</span>
        </div>
        <div class="chain-5-grid">{g_steps_html}</div>
        <div class="fwd-body" style="margin-top:7px;">{html.escape(g_chain['narrative_zh'])}</div>
        <div class="chain-puzzle-row">
          <span class="muted" style="font-size:0.73rem;font-weight:700;">🧩 {html.escape(g_chain['puzzle_title_zh'])}：</span>
          {g_pills_html}
        </div>
        <details class="chain-guide">
          <summary>📖 白話秒懂：為什麼黃金有時跟幣圈一起跌，有時卻脫鉤大漲？</summary>
          <div class="guide-body" style="margin-top:6px;">
            <div><b>① 強美元吸血（同跌）：</b>美股下跌時若美元指數 DXY 同時飆高（站穩 MA20/MA50），全球大資金換回美元現金，黃金與幣圈會同步被抽乾下跌。</div>
            <div><b>② 純避險買金（脫鉤漲）：</b>美股下跌＋VIX/HY 恐慌上升、但美元沒軋空且 10Y 實質利率未急升時，避險資金會湧入黃金，此時黃金專屬因果鏈會自動解鎖多單（不受幣圈禁多限制）。</div>
            <div><b>③ 黃金核心錨（10Y 實質利率 DFII10）：</b>黃金不配息，實質利率越高持有成本越高；當油價降溫但債市滯後高息、且<b>黃金自身 120 日位階 ≤25%</b> 時，就會啟動「主跌末段地板保護」：停用低位追破底空，改跑底部超賣快多(0.48R)＋反彈 EMA50 高空(0.48R)。</div>
          </div>
        </details>
      </div>
        """

    fwd_box_html = f"""
      <div class="macro-causal-chain-box" id="macro-causal-chain-box">
        <div class="fwd-head">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>🧭 幣圈・美股 5 步大局因果推演</strong>
            <span class="badge {chain['stage_badge_cls']}" style="font-size:0.73rem;padding:2px 9px;">{html.escape(chain['stage_label_zh'])}</span>
          </div>
          <span class="muted" style="font-size:0.71rem;">綠＝利多緩和 ｜ 紅＝利空劣化 ｜ 灰＝持平（曲線＝近5日走勢）</span>
        </div>
        {chain.get('delta_overview_html', '')}
        <div class="chain-5-grid">{chain_steps_html}</div>
        <div class="fwd-body" style="margin-top:8px;">{html.escape(chain['narrative_zh'])}</div>
        <div class="chain-puzzle-row">
          <span class="muted" style="font-size:0.73rem;font-weight:700;">🧩 {html.escape(chain['puzzle_title_zh'])}：</span>
          {puzzle_pills_html}
        </div>
        {chain.get('daily_table_html', '')}
        <details class="chain-guide">
          <summary>📖 展開：本次 5 步詳細文字推演 ＆ 因果鏈白話說明</summary>
          <div class="guide-body" style="margin-top:6px;">
            <div style="padding:7px 9px;border-radius:7px;background:rgba(15,23,42,0.72);border:1px solid rgba(148,163,184,0.18);display:flex;flex-direction:column;gap:4px;margin-bottom:4px;">
              <b style="color:#f8fafc;">📌 本次 5 步數據推演摘要</b>
              {chain_ded_detail_html}
            </div>
            <div><b>① 油價 ➔ 未來 1~2 月 CPI：</b>原油是運費與製造業總成本，漲價通常領先官方通膨 CPI 約 1~2 個月；油價大跌時 CPI 則會晚一步才退潮。</div>
            <div><b>② 非農／失業率 ➔ Fed 敢不敢升息：</b>就業強（失業率低）代表經濟扛得住高利率，Fed 才敢放手抗通膨升息；一旦就業惡化，Fed 就得被迫轉鴿降息救經濟。</div>
            <div><b>③ 美債收益率（2Y / 10Y / 10Y實質利率）：</b><b>2Y</b> 是華爾街提前押注 Fed 未來半年會升還是降的雷達（看 2Y−基準利率）；<b>10Y 實質利率</b>（扣除通膨後的真實報酬）是全球資產地心引力——越飆高，把錢存美債領無風險利息越香，沒配息的 <b>BTC 與黃金</b> 就越被壓著打。</div>
            <div><b>④ 美元指數 (DXY)：</b>全球買美債、還美元債都要換美元。美債殖利率飆高會吸引全球熱錢湧入美國買美債 ➔ 推升美元指數 ➔ 抽乾其他市場流動性，幣圈、黃金與新興市場同步失血承壓。</div>
            <div><b>⑤ 額外關鍵護盾（HY 信用利差・10Y-2Y 曲線・VIX）：</b><b>HY 高收益債利差</b>反映企業會不會倒債（飆高代表大資金真恐慌，假反彈別信）；<b>10Y-2Y 曲線</b>反映衰退風險；<b>VIX</b> 是美股恐慌溫度計。這三者能幫你分辨「是真的轉多」還是「死貓跳」。</div>
          </div>
        </details>
      </div>
      {g_chain_box_html}
    """

    if include_trend_chart:
        trend_payload = _build_macro_trend_payload(
            bias_info.get("history_4h", []),
            curr_st,
            bias_info.get("prev_state"),
            radar,
            gold_radar,
            macro_snap,
            vix_snap,
            btc_4h_df=btc_4h_df,
        )
        trend_chart_html = _render_macro_trend_chart_html(trend_payload)
    else:
        trend_chart_html = ""

    border_col = "rgba(239, 68, 68, 0.42)" if bias_info["dir_code"] == "BEAR" else ("rgba(16, 185, 129, 0.42)" if bias_info["dir_code"] == "BULL" else "rgba(56, 189, 248, 0.38)")
    return f"""
    <section class="card top-macro-diff-card" id="top-macro-diff-card" style="margin-bottom:12px;border-left:3px solid {border_col};">
      <div class="sec-head" style="margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h2>📊 總經變動快報（對比上根 4H 收盤）</h2>
          <span class="pill" style="font-size:0.72rem;padding:2px 9px;">對比：<strong>{html.escape(prev_ref)}</strong></span>
          <span class="badge {bias_info['trend_cls']}" style="font-size:0.72rem;padding:2px 8px;">{html.escape(bias_info['trend_lbl'])}</span>
        </div>
        <button type="button" class="btn" onclick="switchTab('macro', true)">看完整總經與泡泡圖 ›</button>
      </div>
      <div class="grid-3 macro-mini-grid">
        <div class="macro-mini-tile" style="border-top-color:{'var(--red)' if bias_info['dir_code'] == 'BEAR' else ('var(--green)' if bias_info['dir_code'] == 'BULL' else 'var(--amber)')};">
          <div class="mm-head"><span>🌐 幣圈／美股總經</span><span class="badge {gear_cls}" style="font-size:0.65rem;padding:1px 6px;">{html.escape(radar.active_gear_label_zh.split('（')[0])}</span></div>
          <div class="mm-main"><span class="badge {bias_info['dir_cls']}" style="font-size:0.76rem;padding:2px 8px;">{html.escape(bias_info['dir_lbl'].split('（')[0])}</span> {bias_pair_html}</div>
          <div class="mm-sub">總經評分 <b>{macro_score:+.1f}/±8</b>（{html.escape(reg_filter_zh)}）· VIX <b>{float(curr_st['vix']):.1f}</b>{f' · {html.escape(macro_date)}' if macro_date else ''}</div>
        </div>
        <div class="macro-mini-tile" style="border-top-color:{'var(--red)' if oil_cls == 'neg' else ('var(--green)' if oil_cls == 'pos' else 'var(--amber)')};">
          <div class="mm-head"><span>🛢️ WTI 原油（油價先行錨）</span><span class="score-pill {oil_cls}" style="font-size:0.65rem;padding:1px 6px;">貢獻 {oil_score:+.1f}分</span></div>
          <div class="mm-main"><strong class="{oil_cls}" style="font-size:1.30rem;">${oil_px:.2f}</strong> {oil_delta_html}</div>
          <div class="mm-sub"><b class="{oil_cls}">{oil_tone}</b> · 年內位階 <b>{oil_pct:.0f}%</b></div>
        </div>
        {gold_tile_html}
      </div>
      {diff_body_html}
      {unchanged_html}
      {trend_chart_html}
      {fwd_box_html}
    </section>
    """


def compute_inflation_event_preestimate(
    ev_title_zh: str,
    ev_title_en: str,
    ev_forecast: str,
    ev_previous: str,
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
) -> Optional[Dict[str, Any]]:
    """
    Oil x Core CPI -> Inflation Event Pre-Estimate Engine (Core PCE / PCE / Core CPI / CPI).
    Uses local cached FRED monthly series (CPILFESL, CPIAUCSL, DCOILWTICO) with zero Pandas-3
    in-place index assignment issues. Clearly distinguishes lagged indirect oil pass-through
    (Core) vs direct oil pass-through (Headline).
    """
    combo = f"{ev_title_en} {ev_title_zh}"
    if not re.search(r"Core PCE|PCE Price|Core CPI|\bCPI\b|Inflation Rate", combo, re.I):
        return None

    fc_val = _parse_numeric_prefix(ev_forecast)
    prev_val = _parse_numeric_prefix(ev_previous)
    if prev_val is None and fc_val is None:
        return None

    def _load_fred_cached(name: str) -> pd.Series:
        p = FRED_CACHE_DIR / f"{name}.csv"
        if not p.exists():
            return pd.Series(dtype=float)
        df = pd.read_csv(p)
        idx = pd.to_datetime(df.iloc[:, 0], errors="coerce")
        vals = pd.to_numeric(df.iloc[:, 1], errors="coerce")
        return pd.Series(vals.values, index=idx, name=name).dropna().sort_index()

    try:
        core_s = _load_fred_cached("CPILFESL")
        cpi_s = _load_fred_cached("CPIAUCSL")
        oil_s = _load_fred_cached("DCOILWTICO")
        if core_s.empty or cpi_s.empty or oil_s.empty:
            return None

        core_yoy = (core_s.pct_change(12) * 100.0).dropna()
        core_mom = (core_s.pct_change(1) * 100.0).dropna()
        cpi_yoy = (cpi_s.pct_change(12) * 100.0).dropna()
        cpi_mom = (cpi_s.pct_change(1) * 100.0).dropna()
        oil_m = oil_s.resample("MS").mean().dropna()
        if len(core_yoy) < 3 or len(cpi_yoy) < 3 or len(oil_m) < 3:
            return None
    except Exception as exc:
        logger.debug("Inflation pre-estimate skipped: %s", exc)
        return None

    is_core = bool(re.search(r"Core PCE|Core CPI|核心 PCE|核心 CPI", combo, re.I))
    is_pce = bool(re.search(r"PCE", combo, re.I))
    is_mom = bool(re.search(r"m/m|MoM|月增", combo, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo, re.I))

    c_y_now, c_y_prev = float(core_yoy.iloc[-1]), float(core_yoy.iloc[-2])
    c_m_now, c_m_prev = float(core_mom.iloc[-1]), float(core_mom.iloc[-2])
    h_y_now, h_y_prev = float(cpi_yoy.iloc[-1]), float(cpi_yoy.iloc[-2])
    h_m_now = float(cpi_mom.iloc[-1])
    data_m = core_yoy.index[-1]
    data_month_zh = f"{data_m.month} 月"

    # Align oil monthly averages against the released data month (and current month live spot)
    oil_data_m = float(oil_m.loc[data_m]) if data_m in oil_m.index else float(oil_m.iloc[-2])
    prev_m_ts = data_m - pd.DateOffset(months=1)
    prev2_m_ts = data_m - pd.DateOffset(months=2)
    oil_prev_m = float(oil_m.loc[prev_m_ts]) if prev_m_ts in oil_m.index else float(oil_m.iloc[-3])
    oil_prev2_m = float(oil_m.loc[prev2_m_ts]) if prev2_m_ts in oil_m.index else oil_prev_m
    oil_m_chg = ((oil_data_m / oil_prev_m - 1.0) * 100.0) if oil_prev_m > 0 else 0.0
    oil_live = float(radar.wti_oil_usd) if radar is not None else float(oil_s.iloc[-1])

    base_prev = prev_val if prev_val is not None else (fc_val or 0.0)
    base_fc = fc_val if fc_val is not None else base_prev

    if is_core and is_pce and not is_mom:
        core_delta = c_y_now - c_y_prev
        oil_adj = -0.02 if (oil_m_chg <= -8.0 and c_m_now < c_m_prev) else (0.03 if (oil_m_chg >= 8.0 and c_m_now > c_m_prev) else 0.0)
        est_val = base_prev + core_delta + oil_adj
        lo_r, hi_r = round(est_val - 0.05, 1), round(est_val + 0.05, 1)
        if lo_r == hi_r:
            hi_r = round(lo_r + 0.1, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:.2f}%"
        title_zh = f"🛢️ 油價 × 核心CPI 量化落點預估（{data_month_zh}核心 PCE 年增）"
        oil_link_zh = (
            f"核心 PCE 剔除直接油價，且本份為 {data_month_zh} 數據（近期 WTI 跌至 ${oil_live:.1f} 尚未計入，要下個月才會反映）；"
            f"前 1~2 月油價曾升至 ${oil_prev2_m:.0f}～${oil_prev_m:.0f} 透過運費／機票間接推升 {data_month_zh}核心 CPI 年增至 {c_y_now:.2f}% ({core_delta:+.2f}%)，"
            f"但當月核心月增已放緩至 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%），月均油價亦自 ${oil_prev_m:.1f} 回落至 ${oil_data_m:.1f} ({oil_m_chg:+.1f}%)，二次惡化壓力收斂。"
        )
        tail_note = f"爆表 ≥{base_fc + 0.1:.1f}% 的尾部風險約 20~25%（須防醫療／金融服務細項意外跳升）。"
    elif is_core and is_pce and is_mom:
        est_val = max(0.0, c_m_now * 0.85)
        lo_r, hi_r = round(max(0.0, est_val - 0.05), 1), round(est_val + 0.05, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:.2f}%"
        title_zh = f"🛢️ 油價 × 核心CPI 量化落點預估（{data_month_zh}核心 PCE 月增）"
        oil_link_zh = (
            f"參考 {data_month_zh} 核心 CPI 月增 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%）及當月 WTI 月均 {oil_m_chg:+.1f}% 變化，"
            f"核心 PCE 波幅通常略小於核心 CPI（排除部分權重差異），當前動能偏向溫和。"
        )
        tail_note = "須防服務類細項（醫療／機票／資產管理費）單月異常跳升。"
    elif (not is_core) and (not is_mom):
        # Headline YoY (direct oil impact)
        h_delta = h_y_now - h_y_prev
        oil_dir_adj = 0.10 if oil_m_chg >= 8.0 else (-0.10 if oil_m_chg <= -8.0 else 0.0)
        est_val = base_prev + (h_delta * 0.6) + oil_dir_adj
        lo_r, hi_r = round(est_val - 0.1, 1), round(est_val + 0.1, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:.2f}%"
        title_zh = "🛢️ 油價傳導量化落點預估（整體通膨年增）"
        oil_link_zh = (
            f"整體通膨直接計入能源：對照 WTI 月均由 ${oil_prev_m:.1f} → ${oil_data_m:.1f}（{oil_m_chg:+.1f}%）、"
            f"最新整體 CPI 年增 {h_y_now:.2f}%（月增 {h_m_now:+.2f}%），油價走勢直接牽動本次結果。"
        )
        tail_note = "能源價格單月波動大，實際公布可能出現 ±0.1% 意外差。"
    elif (not is_core) and is_mom:
        oil_m_est = 0.015 * oil_m_chg
        est_val = h_m_now * 0.5 + oil_m_est
        lo_r, hi_r = round(est_val - 0.1, 1), round(est_val + 0.1, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:+.2f}%"
        title_zh = "🛢️ 油價傳導量化落點預估（整體通膨月增）"
        oil_link_zh = (
            f"整體月增直接反映當月油價變動：WTI 月均變化 {oil_m_chg:+.1f}%，疊加近期整體月增 {h_m_now:+.2f}%。"
        )
        tail_note = "汽油與食品單月波動可能造成短線跳針。"
    elif is_core and not is_mom:
        est_val = c_y_now + (0.05 if (oil_m_chg >= 8.0 and c_m_now > c_m_prev) else (-0.05 if (oil_m_chg <= -8.0 and c_m_now < c_m_prev) else 0.0))
        lo_r, hi_r = round(est_val - 0.05, 1), round(est_val + 0.05, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:.2f}%"
        title_zh = "🛢️ 油價 × 趨勢量化落點預估（核心 CPI 年增）"
        oil_link_zh = (
            f"核心 CPI 不含直接油價，但受 1~2 月前油價（${oil_prev_m:.1f} → ${oil_data_m:.1f}, {oil_m_chg:+.1f}%）間接影響運費與機票；"
            f"目前核心月增 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%）。"
        )
        tail_note = "房租與核心服務黏性仍是最大變數。"
    else:
        est_val = c_m_now
        lo_r, hi_r = round(max(0.0, est_val - 0.05), 1), round(est_val + 0.05, 1)
        range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
        est_str = f"{est_val:+.2f}%"
        title_zh = "🛢️ 油價 × 趨勢量化落點預估（核心 CPI 月增）"
        oil_link_zh = f"近期核心月增 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%），WTI 月均變化 {oil_m_chg:+.1f}%。"
        tail_note = "單月細項噪音大，公布後仍以 4H 收盤確認方向。"

    diff = est_val - base_fc
    is_struct_high = (est_val >= 0.30 or base_fc >= 0.30) if is_mom else (est_val >= 3.0 or base_fc >= 3.0)
    is_rising_vs_prev = (base_fc > base_prev + 0.01) if (prev_val is not None and fc_val is not None) else False
    if is_struct_high:
        if diff <= -0.08:
            lean_lbl, lean_cls = "🟡 傾向低於預期（短線反抽・但絕對值仍處高位偏緊）", "badge-cyan"
            lean_short = f"低於預期 {base_fc:.1f}%・但仍處高位"
        elif diff <= -0.02:
            lean_lbl, lean_cls = "🟡 符合～略低於預期（僅限短線反抽・絕對值仍處通膨高位）", "badge-amber"
            lean_short = f"符合 {base_fc:.1f}% ～ 略低・但仍處高位"
        elif diff >= 0.08:
            lean_lbl, lean_cls = "🔴 傾向高於預期＋高位再惡化（幣金股偏空警戒）", "badge-red"
            lean_short = f"高於預期 {base_fc:.1f}%＋高位惡化"
        elif diff >= 0.02:
            lean_lbl, lean_cls = "🔴 傾向符合～略高於預期（高位偏熱・緊縮延續）", "badge-red"
            lean_short = f"符合 {base_fc:.1f}% ～ 略高・高位偏熱"
        else:
            lean_lbl, lean_cls = "🟡 緊貼市場預期・但仍處高通膨壓制區（難轉鴿）", "badge-amber"
            lean_short = f"緊貼預期 {base_fc:.1f}%・高位難轉鴿"
        rise_note = f"（預期較前值 {ev_previous} 再墊高）" if is_rising_vs_prev else ""
        struct_warn = (
            f" ⚠️ 結構提醒{rise_note}：即便符合或略低於預期，絕對水準仍遠高於 Fed 2% 目標（屬高通膨壓制區），"
            f"最多觸發短線「沒爆表」空頭回補反抽，不代表中線轉多（幣圈與黃金反彈至均線仍須防壓制）。"
        )
    else:
        if diff <= -0.08:
            lean_lbl, lean_cls = "🟢 傾向低於預期（偏利多）", "badge-green"
            lean_short = f"低於預期 {base_fc:.1f}%"
        elif diff <= -0.02:
            lean_lbl, lean_cls = "🟢 傾向符合～略低於預期（偏溫和利多）", "badge-cyan"
            lean_short = f"符合 {base_fc:.1f}% ～ 略低"
        elif diff >= 0.08:
            lean_lbl, lean_cls = "🔴 傾向高於預期（偏利空）", "badge-red"
            lean_short = f"高於預期 {base_fc:.1f}%"
        elif diff >= 0.02:
            lean_lbl, lean_cls = "🟡 傾向符合～略高於預期（防偏熱）", "badge-amber"
            lean_short = f"符合 {base_fc:.1f}% ～ 略高"
        else:
            lean_lbl, lean_cls = "🟡 傾向緊貼市場預期", "badge-amber"
            lean_short = f"緊貼預期 {base_fc:.1f}%"
        struct_warn = ""

    verdict_zh = (
        f"模型量化推估落點約 {est_str}（區間 {range_str}），對比市場預期 {ev_forecast}（前值 {ev_previous}），"
        f"整體偏向「{lean_short}」；{tail_note}{struct_warn}"
    )

    return {
        "title_zh": title_zh,
        "range_str": range_str,
        "est_str": est_str,
        "lean_lbl": lean_lbl,
        "lean_cls": lean_cls,
        "oil_link_zh": oil_link_zh,
        "verdict_zh": verdict_zh,
    }


def render_next_event_forecast_card_html(
    blackout: Any,
    now_utc: datetime,
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
    gold_radar: Optional[GoldMacroRadarSnapshot] = None,
    macro_snap: Any = None,
    vix_snap: Any = None,
) -> str:
    """
    Homepage Block 2: Next Major Event Analysis + Bullish / In-Line / Bearish Scenario Forecast.
    """
    cal_items: List[CalendarItem] = list(getattr(blackout, "calendar_items", []) or [])

    target_ev: Any = None
    is_active_bo = bool(getattr(blackout, "is_blackout", False) and getattr(blackout, "active_event", None))
    if is_active_bo:
        target_ev = blackout.active_event
    else:
        target_ev = getattr(blackout, "next_event", None) or getattr(blackout, "next_watch_event", None)
        if target_ev is None and cal_items:
            future_hi = [
                it for it in cal_items
                if it.category in ("macro", "fed") and it.event_utc > now_utc and it.importance >= 3
            ]
            if not future_hi:
                future_hi = [
                    it for it in cal_items
                    if it.category in ("macro", "fed") and it.event_utc > now_utc and it.importance >= 2
                ]
            if future_hi:
                future_hi.sort(key=lambda x: (x.event_utc, -x.importance))
                target_ev = future_hi[0]

    if target_ev is None:
        return """
        <section class="card next-event-forecast-card" id="next-event-forecast-card" style="margin-bottom:12px;">
          <div class="sec-head" style="margin-bottom:0;">
            <h2>⏳ 下一個重要財經事件：近期無待公布重磅美元數據</h2>
            <button type="button" class="btn" onclick="switchTab('calendar', true)">查看完整月曆 ›</button>
          </div>
        </section>
        """

    # Extract normalized fields from either MacroEvent or CalendarItem
    ev_utc: datetime = target_ev.event_utc
    ev_title_zh: str = (
        getattr(target_ev, "display_title", None)
        or getattr(target_ev, "title_zh", None)
        or getattr(target_ev, "title", "重要經濟數據")
    )
    ev_title_en: str = str(getattr(target_ev, "title_en", None) or getattr(target_ev, "title", "") or "")
    ev_forecast: str = str(getattr(target_ev, "forecast", None) or getattr(target_ev, "forecast_str", "") or "—")
    ev_previous: str = str(getattr(target_ev, "previous", None) or getattr(target_ev, "previous_str", "") or "—")
    ev_what = ""
    ev_guide = ""
    ev_cat = str(getattr(target_ev, "category", "") or "")

    # Enrich by matching against full CalendarItem list (within 30 min)
    matched_ci: Optional[CalendarItem] = None
    for ci in cal_items:
        if abs((ci.event_utc - ev_utc).total_seconds()) <= 1800:
            if (
                ev_title_zh in ci.title_zh
                or ci.title_zh in ev_title_zh
                or (ev_title_en and ev_title_en.lower()[:12] in ci.title_en.lower())
            ):
                matched_ci = ci
                break
    if matched_ci is None:
        for ci in cal_items:
            if abs((ci.event_utc - ev_utc).total_seconds()) <= 900 and ci.category in ("macro", "fed") and ci.importance >= 3:
                matched_ci = ci
                break
    if matched_ci is not None:
        ev_title_en = ev_title_en or matched_ci.title_en
        ev_title_zh = matched_ci.title_zh or ev_title_zh
        if ev_forecast in ("", "—"):
            ev_forecast = matched_ci.forecast_str or "—"
        if ev_previous in ("", "—"):
            ev_previous = matched_ci.previous_str or "—"
        ev_what = matched_ci.what_is_it
        ev_guide = matched_ci.impact_guide
        ev_cat = matched_ci.category

    # Second upcoming distinct major event preview
    next2_html = ""
    cand_next2 = [
        ci for ci in cal_items
        if ci.category in ("macro", "fed")
        and ci.importance >= 3
        and ci.event_utc > ev_utc + timedelta(hours=1)
        and ci.event_utc <= now_utc + timedelta(days=10)
    ]
    if cand_next2:
        cand_next2.sort(key=lambda x: (x.event_utc, -x.importance))
        c2 = cand_next2[0]
        w_names = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")
        c2_tw = c2.event_tw
        next2_html = (
            f'<div class="ne-footer-preview">'
            f'⏭️ 再下一個：{w_names[c2_tw.weekday()]} {c2_tw.strftime("%m-%d %H:%M")} '
            f'<strong>{html.escape(c2.title_zh)}</strong>（預期 {html.escape(c2.forecast_str)} · 前值 {html.escape(c2.previous_str)}）'
            f'</div>'
        )

    # Traditional Chinese weekday + countdown
    weekdays_zh = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")
    ev_tw = ev_utc.astimezone(TW_TZ)
    ev_time_label = f"{weekdays_zh[ev_tw.weekday()]} {ev_tw.strftime('%Y-%m-%d %H:%M')} UTC+8"
    diff_sec = int((ev_utc - now_utc).total_seconds())
    if diff_sec <= 0:
        cd_init_txt = "已公布／解讀中"
    else:
        d_rem = diff_sec // 86400
        h_rem = (diff_sec % 86400) // 3600
        m_rem = (diff_sec % 3600) // 60
        cd_init_txt = f"{d_rem}天 {h_rem}小時 {m_rem}分" if d_rem > 0 else f"{h_rem}小時 {m_rem}分"
    target_ms = int(ev_utc.timestamp() * 1000)

    # Classify event type for tailored scenario forecasts
    combo_txt = f"{ev_title_en} {ev_title_zh}"
    fc_has_val = ev_forecast not in ("", "—", "待定")
    if re.search(r"Core PCE|PCE Price|Core CPI|\bCPI\b|Inflation Rate|Core PPI|\bPPI\b|Average Hourly Earnings", combo_txt, re.I):
        ev_kind = "INFLATION"
    elif re.search(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", combo_txt, re.I):
        ev_kind = "FOMC_RATE"
    elif ev_cat == "fed" or re.search(r"Fed .*Speaks|Powell|Warsh|FOMC Minutes|Press Conference|Meeting Minutes", combo_txt, re.I):
        ev_kind = "FED_SPEECH"
    elif re.search(r"Unemployment Rate|Jobless Claims", combo_txt, re.I):
        ev_kind = "UNEMP"
    elif re.search(r"Non-?Farm|\bNFP\b|\bGDP\b|Retail Sales|PMI|Consumer Sentiment|Consumer Confidence|Durable Goods", combo_txt, re.I):
        ev_kind = "NFP_GROWTH"
    elif re.search(r"Crude Oil|EIA Crude", combo_txt, re.I):
        ev_kind = "OIL"
    elif ev_cat == "earnings":
        ev_kind = "EARNINGS"
    else:
        ev_kind = "GENERIC"

    # Build live market context analysis
    ctx_bits: List[str] = []
    pos_diag = ""
    if radar is not None:
        btc_pos = radar.btc_pos120 * 100.0
        btc_ret = radar.btc_ret20_pct
        ctx_bits.append(f"BTC 120日位階 <b>{btc_pos:.0f}%</b>（20日 <b>{btc_ret:+.1f}%</b>）")
        if radar.fed_watch:
            ctx_bits.append(f"CME 加息機率 <b>{radar.fed_watch.next_hike_prob_pct:.0f}%</b>")
        ctx_bits.append(f"DXY <b>{radar.dxy_close:.1f}</b>")
        ctx_bits.append(f"10Y實質 <b>{radar.us10y_real_yield:.2f}%</b>")
        if ev_kind in ("INFLATION", "OIL"):
            ctx_bits.append(f"🛢️ WTI油價 <b>${radar.wti_oil_usd:.2f}</b>")
        if btc_pos <= 25.0 and btc_ret <= -10.0:
            pos_diag = "空頭已提前大幅宣洩（低位擁擠），一旦數據<b>低於預期或未惡化</b>，容易引爆空頭回補急彈；但若高於預期仍會破底加速。"
        elif btc_pos >= 75.0 and btc_ret >= 10.0:
            pos_diag = "多頭已提前搶跑（高位擁擠），慎防「利多出盡」賣事實；除非數據明顯優於預期，否則公布後易回吐。"
        else:
            pos_diag = "目前大盤位階相對均衡，公布後走勢將主要跟隨「實際值 vs 預期值」的預期差方向擴散。"
    if gold_radar is not None:
        ctx_bits.append(f"黃金位階 <b>{gold_radar.gold_pos120*100:.0f}%</b>")

    fc_num_ev = _parse_numeric_prefix(ev_forecast)
    prev_num_ev = _parse_numeric_prefix(ev_previous)
    if ev_kind == "INFLATION":
        fc_lt = f"< {ev_forecast}" if fc_has_val else "低於市場預期"
        fc_eq = f"= {ev_forecast}" if fc_has_val else "符合市場預期"
        fc_gt = f"> {ev_forecast}" if fc_has_val else "高於市場預期"
        is_mom_ev = bool(re.search(r"m/m|MoM|月增", combo_txt, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo_txt, re.I))
        high_infl_ev = (fc_num_ev is not None) and ("%" in ev_forecast) and ((fc_num_ev >= 0.30) if is_mom_ev else (fc_num_ev >= 3.0))
        oil_watch = (
            f"（搭配目前油價 ${radar.wti_oil_usd:.1f}，{'油價偏高需防能源外溢推升黏性' if radar.wti_oil_usd >= 78 else '油價暫未失控'}）"
            if radar is not None else ""
        )
        if high_infl_ev:
            rise_ev_txt = f"且較前值 {ev_previous} 續升" if (prev_num_ev is not None and fc_num_ev > prev_num_ev + 0.01) else ""
            bull_cond = fc_lt
            bull_body = f"低於預期但絕對水準仍處通膨高位{oil_watch} → <b>短線「沒爆表」空頭回補急彈</b>（幣圈與黃金反抽），<b>並非中線結構轉多</b>。操作：有賺分批鎖盈，等 4H 收盤站穩均線確認再評估，不追瞬間長紅。"
            neu_cond = fc_eq
            neu_body = f"符合預期但 <b>{ev_forecast} 仍處高通膨壓制區</b>{rise_ev_txt} → Fed 難轉鴿、高利率與實質利率壓力仍在 → 公布瞬間易雙向插針洗盤，短線震盪後中線仍偏壓制。操作：維持震盪收割檔，反彈至均線防承壓。"
            bear_cond = fc_gt
            bear_body = "高於預期＋<b>高位再惡化</b> → 強化聯準會偏鷹／加息預期 → DXY 與 10Y 實質利率續衝 → <b>幣圈承壓續探前低</b>、<b>黃金延續空頭壓制</b>、<b>美股現貨抱 USDT 避險</b>。操作：空單續抱追蹤止損，嚴禁逆勢抄底。"
        else:
            bull_cond, bull_body = fc_lt, f"通膨確定降溫{oil_watch} → 10Y 實質利率與 DXY 回落 → <b>幣圈強勢空頭回補急彈</b>、<b>黃金止跌反抽</b>、<b>美股科技股轉強</b>。操作：收緊空單止損保護，等 4H 收盤確認再順勢接多，不追瞬間長紅。"
            neu_cond, neu_body = fc_eq, "數據無意外 → 公布瞬間易上下插針雙殺槓桿；因高利率壓力仍在但部分利空已 Priced-in，短線區間震盪洗盤為主。操作：維持震盪收割檔，有賺分批落袋。"
            bear_cond, bear_body = fc_gt, "通膨黏性超預期 → 強化聯準會偏鷹／加息預期 → DXY 與 10Y 實質利率續衝 → <b>幣圈承壓續探前低</b>、<b>黃金延續空頭壓制</b>、<b>美股現貨抱 USDT 避險</b>。操作：空單續抱追蹤止損，嚴禁逆勢抄底。"
    elif ev_kind == "FOMC_RATE":
        bull_cond, bull_body = "降息／轉鴿點陣圖", "資金成本下修、流動性預期打開 → DXY 急貶 → <b>幣圈、黃金、美股同步大漲</b>。等 4H 收盤確立趨勢突破再進場。"
        if fc_num_ev is not None and "%" in ev_forecast and fc_num_ev >= 4.0:
            neu_cond, neu_body = "按兵不動（高利率區≥4.0%）", f"維持 {ev_forecast} 高利率緊縮水位，資金成本與流動性壓力仍在；記者會易來回掃單，建議空手觀望。"
        else:
            neu_cond, neu_body = "按兵不動＋中性聲明", "市場回到既有趨勢與經濟數據驅動，記者會問答環節易來回掃單，建議空手觀望。"
        bear_cond, bear_body = "升息／鷹派點陣圖", "緊縮超出預期 → 風險資產估值重壓 → <b>幣圈與美股破位下殺</b>、<b>黃金受實質利率壓制</b>，保留現金防禦。"
    elif ev_kind == "FED_SPEECH":
        bull_cond, bull_body = "口風偏鴿（淡化通膨）", "市場下調加息預期 → 美債殖利率回落 → <b>幣圈與黃金反彈修復</b>，留意空單追蹤止損。"
        neu_cond, neu_body = "重申依賴數據", "缺乏明確方向指引 → 維持目前技術面結構與總經檔位，區間震盪為主。"
        bear_cond, bear_body = "口風偏鷹（抗通膨優先）", "推升 DXY 與殖利率 → <b>風險資產承壓走弱</b>，順勢空單續抱，避免搶短反彈。"
    elif ev_kind == "UNEMP":
        bull_cond, bull_body = "溫和小升（略鬆）", "勞動市場溫和降溫 → 舒緩緊縮壓力 → <b>美股、黃金、幣圈偏多反應</b>。"
        if fc_num_ev is not None and "%" in ev_forecast and fc_num_ev <= 4.0:
            neu_cond, neu_body = "符合預期（低失業偏緊區≤4.0%）", f"失業率維持 {ev_forecast} 偏緊低位，支撐 Fed 鷹派抗通膨立場、難立刻轉鴿；短震後回歸原趨勢。"
        else:
            neu_cond, neu_body = "符合預期", "未改變利率定價路徑 → 公布後短震回歸原趨勢。"
        bear_cond, bear_body = "驟降過熱 或 失控飆升", "過熱推升鷹派加息風險；失控飆升則引爆衰退恐慌（風險資產重挫、唯黃金具避險買盤）。"
    elif ev_kind == "NFP_GROWTH":
        bull_cond, bull_body = "溫和略優於預期", "符合「軟著陸」劇本（景氣穩、又不逼 Fed 轉鷹）→ <b>美股科技股與幣圈偏多</b>。"
        neu_cond, neu_body = "符合預期", "預期已提前消化 → 短線雙向洗盤後回歸技術面支撐壓力。"
        bear_cond, bear_body = "過熱大超 或 明顯失速", "過熱推高殖利率壓抑幣股；明顯失速引發衰退擔憂（風險資產承壓，黃金避險分流）。"
    elif ev_kind == "OIL":
        bull_cond, bull_body = "庫存大增（壓低油價）", "緩解未來通膨預期 → 舒緩美債殖利率壓力 → <b>對幣圈與美股偏利多</b>。"
        neu_cond, neu_body = "符合預期", "油價維持區間波動 → 總經通膨分數不變。"
        bear_cond, bear_body = "庫存大減（推升油價）", "WTI 走高推升通膨黏性 → 若突破 $80 將進一步扣總經分數，<b>壓抑風險資產</b>。"
    else:
        bull_cond = f"優於預期（{ev_forecast}）" if fc_has_val else "優於市場預期"
        neu_cond = f"符合預期（{ev_forecast}）" if fc_has_val else "符合市場預期"
        bear_cond = f"低於預期（{ev_forecast}）" if fc_has_val else "低於市場預期"
        bull_body = html.escape(ev_guide) if ev_guide else "市場風險偏好回溫，關注 4H 收盤能否放量突破壓力區。"
        neu_body = "多數預期已提前反映，公布瞬間防插針洗盤，以既有追蹤止損與技術結構為主。"
        bear_body = "預期差轉空將放大波動，嚴守止損紀律、等 4H 收盤確認後再動作。"

    border_col = "rgba(239, 68, 68, 0.58)" if is_active_bo else "rgba(245, 158, 11, 0.48)"
    lock_pill_html = (
        '<span class="badge badge-red">🚨 熔斷鎖倉生效中</span>'
        if is_active_bo
        else '<span class="badge badge-green">🟢 目前可交易（公布前2H～後1H鎖倉）</span>'
    )
    what_html = f'<div class="muted" style="font-size:0.75rem;margin-top:4px;">📌 {html.escape(ev_what)}</div>' if ev_what else ""
    ctx_html = (
        f'<div class="ne-context">'
        f'<strong>盤面脈絡：</strong>{" · ".join(ctx_bits)}'
        + (f'<br><span style="color:#e2e8f0;">{pos_diag}</span>' if pos_diag else "")
        + f'</div>'
    ) if ctx_bits else ""

    chain_ev = compute_macro_causal_cycle_forecast(
        radar,
        gold_radar=gold_radar,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
    )
    g_chain_ev = compute_gold_macro_causal_cycle_forecast(
        radar,
        gold_radar=gold_radar,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
    ) if gold_radar is not None else None
    g_front_run_html = (
        f'<br><strong>🥇 黃金大局視角：</strong>{html.escape(g_chain_ev["front_run_note_zh"])}'
        if g_chain_ev is not None else ""
    )
    front_run_bar_html = (
        f'<div class="ne-frontrun-bar"><strong>⚡ 大局週期視角 × 公布前偷跑推斷：</strong>'
        f'{html.escape(chain_ev["front_run_note_zh"])}{g_front_run_html}</div>'
        if radar is not None else ""
    )

    infl_est = compute_inflation_event_preestimate(
        ev_title_zh=ev_title_zh,
        ev_title_en=ev_title_en,
        ev_forecast=ev_forecast,
        ev_previous=ev_previous,
        radar=radar,
    )
    if infl_est is not None:
        preest_box_html = f"""
      <div class="ne-preest-box" id="event-inflation-preestimate">
        <div class="ne-preest-head">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>{html.escape(infl_est['title_zh'])}</strong>
            <span class="badge {infl_est['lean_cls']}" style="font-size:0.71rem;padding:2px 8px;">{html.escape(infl_est['lean_lbl'])}</span>
          </div>
          <span class="ne-preest-range">推估落點 <strong class="cyan">{html.escape(infl_est['range_str'])}</strong></span>
        </div>
        <div class="ne-preest-body">{html.escape(infl_est['oil_link_zh'])}</div>
        <div class="ne-preest-verdict">{html.escape(infl_est['verdict_zh'])}</div>
      </div>
        """
    else:
        preest_box_html = ""

    return f"""
    <section class="card next-event-forecast-card" id="next-event-forecast-card" style="margin-bottom:12px;border-left:3px solid {border_col};">
      <div class="sec-head" style="margin-bottom:6px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h2>🎯 下一個重要事件分析與走勢預測</h2>
          {lock_pill_html}
        </div>
        <button type="button" class="btn" onclick="switchTab('calendar', true)">查看完整日曆 ›</button>
      </div>
      <div class="ne-event-bar">
        <div class="ne-event-title-wrap">
          <div class="ne-title">{html.escape(ev_title_zh)}</div>
          <div class="ne-time">{html.escape(ev_time_label)} ｜ 倒數 <strong id="next-event-countdown" class="amber-txt" data-target-ms="{target_ms}">{html.escape(cd_init_txt)}</strong></div>
          {what_html}
        </div>
        <div class="ne-nums">
          <div class="ne-num-item"><span>市場預期</span><strong class="cyan">{html.escape(ev_forecast)}</strong></div>
          <div class="ne-num-item"><span>前值</span><strong>{html.escape(ev_previous)}</strong></div>
        </div>
      </div>
      {ctx_html}
      {front_run_bar_html}
      {preest_box_html}
      <div class="scenario-grid">
        <div class="sc-card sc-bull">
          <div class="sc-head">🟢 利多情境 <span>{html.escape(bull_cond)}</span></div>
          <div class="sc-body">{bull_body}</div>
        </div>
        <div class="sc-card sc-neu">
          <div class="sc-head">🟡 符合預期 <span>{html.escape(neu_cond)}</span></div>
          <div class="sc-body">{neu_body}</div>
        </div>
        <div class="sc-card sc-bear">
          <div class="sc-head">🔴 利空情境 <span>{html.escape(bear_cond)}</span></div>
          <div class="sc-body">{bear_body}</div>
        </div>
      </div>
      {next2_html}
    </section>
    """


def render_spatiotemporal_radar_banner_html(
    radar: Optional[SpatiotemporalRadarSnapshot],
    macro_snap: Any = None,
    vix_snap: Any = None,
    bar_key: Optional[str] = None,
    persist: bool = True,
    gold_radar: Any = None,
) -> str:
    if radar is None:
        return ""
    is_bf = radar.active_gear_code != "CHOP_HARVEST"
    badge_cls = "badge-amber" if radar.active_gear_code == "BIG_FISH_SHORT" else ("badge-green" if is_bf else "badge-cyan")
    border_col = "rgba(245, 158, 11, 0.45)" if is_bf else "rgba(56, 189, 248, 0.35)"
    bg_col = "rgba(245, 158, 11, 0.05)" if is_bf else "rgba(56, 189, 248, 0.04)"

    ov_badge = (
        '<span class="badge badge-slate" style="font-size:0.68rem;">自動雷達 AUTO</span>'
        if radar.override_mode == "AUTO"
        else f'<span class="badge badge-amber" style="font-size:0.68rem;">手動開關 {html.escape(radar.override_mode)}</span>'
    )
    spd = radar.fed_hike_spread
    fed_cls = "neg" if spd >= 0.15 else ("pos" if spd <= -0.30 else "neu")

    cpi_cls = "neg" if radar.cpi_yoy_pct >= 3.2 else ("pos" if radar.cpi_yoy_pct <= 2.75 else "neu")
    cpi_tag = "高通膨壓力" if radar.cpi_yoy_pct >= 3.2 else ("通膨溫和" if radar.cpi_yoy_pct <= 2.75 else "邊際回落" if radar.cpi_cooling else "黏性觀察")

    nfp_cls = "neg" if radar.nfp_3m_avg_k < 0 else ("pos" if radar.unrate_pct <= 4.3 else "neu")
    oil_cls = "neg" if radar.wti_oil_usd >= 80.0 else ("pos" if radar.wti_oil_usd <= 72.0 else "neu")

    pos_pct = radar.btc_pos120 * 100.0
    if pos_pct >= 65.0:
        btc_zone = f"高位區 {pos_pct:.0f}%（近21日高位 {radar.btc_hi_days21}天）"
        btc_short_lbl = f"高位 {pos_pct:.0f}%"
    elif pos_pct <= 35.0:
        btc_zone = f"低位區 {pos_pct:.0f}%（近21日低位 {radar.btc_lo_days21}天）"
        btc_short_lbl = f"低位 {pos_pct:.0f}%"
    else:
        btc_zone = f"中段區 {pos_pct:.0f}%（無極值蓄積）"
        btc_short_lbl = f"中段 {pos_pct:.0f}%"

    dxy_p = radar.dxy_pos120 * 100.0
    dxy_cls = "neg" if dxy_p >= 72.0 else ("pos" if dxy_p <= 30.0 else "neu")
    dxy_tag = "強勢吸血高壓" if dxy_p >= 72.0 else ("弱勢美元順風" if dxy_p <= 30.0 else "中段拉鋸")

    hy_cls = "neg" if (radar.hy_vs_ma60 >= 0.25 or radar.hy_credit_spread >= 3.65) else ("pos" if radar.hy_vs_ma60 <= -0.08 else "neu")
    hy_tag = "利差擴大警戒" if hy_cls == "neg" else ("信用寬鬆平穩" if hy_cls == "pos" else "常態區間")

    veto_pill = (
        '<span class="badge badge-red" style="font-size:0.68rem;">🛡️ 多頭大魚一票否決中</span>'
        if radar.veto_long_active
        else (
            '<span class="badge badge-green" style="font-size:0.68rem;">🛡️ 空頭大魚否決中</span>'
            if radar.veto_short_active
            else ('<span class="badge badge-amber" style="font-size:0.68rem;">⚖️ 滯脹制衡拉鋸</span>' if radar.stagflation_tug_active else "")
        )
    )

    priced_pill = ""
    if radar.sell_news_long_active or radar.sell_news_short_active:
        priced_pill = '<span class="badge badge-amber" style="font-size:0.68rem;">⚡ 偷跑背離・防利多/利空出盡</span>'
    elif radar.hawk_priced_in_rollover or radar.dove_priced_in_rollover:
        priced_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">📉 利率預期見頂/見底鈍化 (Priced-In)</span>'
    elif abs(radar.hike_spd_chg15) >= 0.16:
        priced_pill = '<span class="badge badge-amber" style="font-size:0.68rem;">🔥 華爾街正提前搶跑利率預期</span>'

    exp_cls = (
        "amber"
        if (radar.sell_news_long_active or radar.sell_news_short_active or radar.hawk_priced_in_rollover or radar.dove_priced_in_rollover)
        else ("neg" if radar.hike_spd_chg15 >= 0.16 else ("pos" if radar.hike_spd_chg15 <= -0.16 else "cyan"))
    )

    # Fed Speak & CME FedWatch Telemetry
    fs = radar.fed_speak
    fs_score = float(fs.stance_score) if fs else 0.0
    fw = radar.fed_watch
    fw_badge_html = (
        f'<span class="badge {"badge-red" if fw.six_m_hikes_priced >= 0.5 else ("badge-green" if fw.six_m_hikes_priced <= -0.5 else "badge-amber")}" style="font-size:0.68rem;">📊 CME FedWatch：{html.escape(fw.label_zh)}</span>'
        if fw else ""
    )
    fs_badge_html = (
        f'<span class="badge {fs.badge_cls}" style="font-size:0.68rem;">{html.escape(fs.stance_label_zh)}</span>'
        if fs else ""
    )
    fs_items_html = ""
    if fs and fs.items:
        rows = []
        for it in fs.items[:4]:
            link_open = f'<a href="{html.escape(it.url)}" target="_blank" rel="noopener noreferrer" style="color:#e2e8f0;text-decoration:none;">' if it.url else ""
            link_close = "</a>" if it.url else ""
            zh_tag = _tag_fed_headline_zh(it.title)
            rows.append(
                f'<div style="display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:4px 8px;padding:5px 0;border-bottom:1px dashed rgba(148,163,184,0.14);font-size:0.74rem;">'
                f'<div style="min-width:0;flex:1 1 220px;white-space:normal;word-break:break-word;line-height:1.45;">'
                f'<span class="badge {it.tone_cls}" style="font-size:0.65rem;padding:1px 6px;margin-right:5px;">{html.escape(it.tone_label_zh)}</span>'
                f'<span class="badge badge-cyan" style="font-size:0.64rem;padding:1px 5px;margin-right:5px;">{html.escape(zh_tag)}</span>'
                f'<b style="color:#38bdf8;margin-right:5px;">{html.escape(it.speaker)}</b>'
                f'{link_open}{html.escape(it.title)}{link_close}'
                f'</div>'
                f'<span class="muted" style="font-size:0.70rem;white-space:nowrap;">{html.escape(it.published_tw_str)} · {html.escape(it.source)}</span>'
                f'</div>'
            )
        fs_items_html = (
            '<div style="margin-top:8px;padding:8px 11px;border-radius:9px;background:var(--panel-2);border:1px solid var(--border);">'
            '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px;font-size:0.75rem;">'
            f'<span>🗣️ <b>聯準會官員談話與政策語氣雷達</b>（近 7 日偏鷹 <b class="neg">{fs.hawk_hits}</b> / 偏鴿 <b class="pos">{fs.dove_hits}</b> · 語氣分數 <b>{fs_score:+.2f}</b>）</span>'
            '<span class="muted" style="font-size:0.70rem;">來源：Fed 官網演說 / FOMC 聲明 / 華爾街快訊</span>'
            '</div>'
            + "".join(rows)
            + '</div>'
        )

    cal_strip_html = (
        f'<div style="margin-top:7px;padding:6px 10px;border-radius:7px;background:var(--panel-2);border:1px dashed var(--border);font-size:0.74rem;color:#cbd5e1;">'
        f'📡 <b>預期差與事件前瞻（Actual vs Forecast）：</b>{html.escape(radar.calendar_surprise_zh)}</div>'
        if radar.calendar_surprise_zh
        else ""
    )

    # Extract cross-asset snapshot for the causal bubble map
    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    nq_comp = comps.get("NQ=F", {})
    tnx_comp = comps.get("^TNX", {})
    oil_comp = comps.get("CL=F", {})
    nq_score = float(nq_comp.get("score", 0.0))
    nq_roc5 = float(nq_comp.get("roc5_pct", 0.0))
    tnx_close = float(tnx_comp.get("close", radar.us2y_yield + radar.us10y_2y_spread))
    tnx_roc5 = float(tnx_comp.get("roc5_pct", 0.0))
    oil_roc5 = float(oil_comp.get("roc5_pct", 0.0))
    vix_close = float(getattr(vix_snap, "close", 18.0)) if vix_snap is not None else 18.0
    vix_roc5 = float(getattr(vix_snap, "roc5_pct", 0.0)) if vix_snap is not None else 0.0
    bias_info = _compute_macro_bias_and_delta(
        radar,
        macro_snap,
        vix_snap,
        persist=persist,
        bar_key=bar_key,
        gold_radar=gold_radar,
    )
    bias_banner_border = "rgba(239, 68, 68, 0.45)" if bias_info["dir_code"] == "BEAR" else ("rgba(16, 185, 129, 0.45)" if bias_info["dir_code"] == "BULL" else "rgba(245, 158, 11, 0.45)")
    bias_banner_bg = "rgba(239, 68, 68, 0.10)" if bias_info["dir_code"] == "BEAR" else ("rgba(16, 185, 129, 0.10)" if bias_info["dir_code"] == "BULL" else "rgba(245, 158, 11, 0.08)")

    # Build live JSON payload for the Interactive Expectation Causal Bubble Map
    map_payload = {
        "cpi": round(radar.cpi_yoy_pct, 2),
        "coreCpi": round(radar.core_cpi_yoy_pct, 2),
        "cpiCooling": bool(radar.cpi_cooling),
        "fedSpeakScore": round(fs_score, 2),
        "fedSpeakLabel": fs.stance_label_zh if fs else "語氣中性",
        "fedSpeakSummary": fs.summary_zh if fs else "近 7 日無新增聯準會官員談話。",
        "fwNextHikeProb": round(fw.next_hike_prob_pct, 0) if fw else None,
        "fwNextCutProb": round(fw.next_cut_prob_pct, 0) if fw else None,
        "fwSixMHikes": round(fw.six_m_hikes_priced, 2) if fw else None,
        "fwFiveDChgBps": round(fw.five_d_chg_bps, 1) if fw else 0.0,
        "fwCurve": fw.curve_summary_zh if fw else "",
        "fwCurrentFfr": round(fw.current_ffr, 2) if fw else round(radar.fed_funds_rate, 2),
        "oilUsd": round(radar.wti_oil_usd, 1),
        "oilRoc5": round(oil_roc5, 2),
        "nfp3m": round(radar.nfp_3m_avg_k, 0),
        "unrate": round(radar.unrate_pct, 1),
        "hikeSpread": round(radar.fed_hike_spread, 2),
        "hikeChg15": round(radar.hike_spd_chg15, 2),
        "hikePeakDelta": round(radar.hike_spd_peak_delta25, 2),
        "t5yie": round(radar.t5yie_pct, 2),
        "t5yieChg20": round(radar.t5yie_chg20, 2),
        "real10": round(radar.us10y_real_yield, 2),
        "tnx": round(tnx_close, 2),
        "tnxRoc5": round(tnx_roc5, 2),
        "dxy": round(radar.dxy_close, 2),
        "dxyPos120": round(dxy_p, 1),
        "hyOas": round(radar.hy_credit_spread, 2),
        "hyVsMa60": round(radar.hy_vs_ma60, 2),
        "vix": round(vix_close, 2),
        "vixRoc5": round(vix_roc5, 2),
        "nqScore": round(nq_score, 1),
        "nqRoc5": round(nq_roc5, 2),
        "btcPos120": round(pos_pct, 1),
        "btcRet20": round(radar.btc_ret20_pct, 1),
        "btcShortLbl": btc_short_lbl,
        "macroScore": round(macro_score, 1),
        "bearPts": round(radar.bear_macro_pts, 1),
        "bullPts": round(radar.bull_macro_pts, 1),
        "gearCode": radar.active_gear_code,
        "gearLabel": radar.active_gear_label_zh,
        "verdict": radar.verdict_reason_zh,
        "shortExhausted": bool(radar.short_exhausted),
        "longExhausted": bool(radar.long_exhausted),
        "vetoLong": bool(radar.veto_long_active),
        "vetoShort": bool(radar.veto_short_active),
        "hawkRollover": bool(radar.hawk_priced_in_rollover),
        "doveRollover": bool(radar.dove_priced_in_rollover),
        "nodeDeltas": bias_info["node_deltas"],
    }
    payload_json = json.dumps(map_payload, ensure_ascii=False).replace("</", "<\\/")

    return f"""
    <style>
      @keyframes mqFlowDash {{ from {{ stroke-dashoffset: 28; }} to {{ stroke-dashoffset: 0; }} }}
      .mq-flow {{ stroke-dasharray: 6 6; animation: mqFlowDash 1.2s linear infinite; transition: stroke 0.25s, stroke-width 0.25s, opacity 0.25s; }}
      .mq-brake {{ stroke-dasharray: 4 5; animation: mqFlowDash 1.6s linear infinite; transition: stroke 0.25s, opacity 0.25s; }}
      .mq-node {{ cursor: pointer; transition: opacity 0.2s ease; }}
      .mq-bubble {{ transition: r 0.3s cubic-bezier(0.34, 1.56, 0.64, 1), fill-opacity 0.25s ease, stroke 0.25s ease, stroke-width 0.25s ease; }}
      .mq-sim-bar {{ display:none; margin-top:8px; padding:9px 12px; border-radius:9px; background:rgba(15,23,42,0.85); border:1px solid rgba(56,189,248,0.32); }}
      .mq-sim-bar.open {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:10px; align-items:center; }}
      .mq-sim-item {{ display:flex; flex-direction:column; gap:3px; font-size:0.74rem; color:#cbd5e1; }}
      .mq-sim-item input[type="range"] {{ width:100%; accent-color:#38bdf8; cursor:pointer; }}
    </style>

    <div class="card mq-causal-widget" style="margin-bottom:14px;border-left:3px solid {'var(--amber)' if is_bf else 'var(--cyan)'};border-color:{border_col};background:{bg_col};">
      <div class="sec-head" style="margin-bottom:6px;">
        <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
          <h2 style="font-size:1.0rem;">🫧 華爾街預期傳導泡泡圖（先炒預期 × 聯準會鷹鴿語氣 × 資金制衡 × 大魚檔位）</h2>
          <span class="badge {badge_cls}">{html.escape(radar.active_gear_label_zh)}</span>
          {fw_badge_html}
          {fs_badge_html}
          {ov_badge}
          {veto_pill}
          {priced_pill}
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn active mq-btn-live">📡 實盤現況</button>
          <button type="button" class="btn mq-btn-sim">🧪 預期情境推演</button>
        </div>
      </div>

      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-top:6px;padding:9px 12px;border-radius:10px;background:{bias_banner_bg};border:1px solid {bias_banner_border};">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="badge {bias_info['dir_cls']}" style="font-size:0.86rem;padding:4px 10px;">{html.escape(bias_info['dir_lbl'])}</span>
          <span class="badge {bias_info['trend_cls']}" style="font-size:0.78rem;padding:3px 9px;">{html.escape(bias_info['trend_lbl'])}</span>
          <span style="font-size:0.78rem;color:#e2e8f0;">綜合力道 <b class="cyan">{bias_info['bias_score']:+.1f}</b> <span class="muted">/ ±10</span></span>
        </div>
        <div style="font-size:0.74rem;color:#cbd5e1;">
          變動追蹤：{bias_info['diff_summary_html']}
        </div>
      </div>

      <div class="mq-sim-bar">
        <div class="mq-sim-item">
          <div style="display:flex;justify-content:space-between;"><span>🌡️ CPI 通膨意外衝擊</span><b class="cyan mq-sim-cpi-val">0.0%</b></div>
          <input class="mq-sim-cpi" type="range" min="-1.2" max="1.2" step="0.1" value="0" />
        </div>
        <div class="mq-sim-item">
          <div style="display:flex;justify-content:space-between;"><span>🗣️ Fed 官員鷹鴿語氣</span><b class="cyan mq-sim-fed-val">實盤</b></div>
          <input class="mq-sim-fed" type="range" min="-2.5" max="2.5" step="0.25" value="0" />
        </div>
        <div class="mq-sim-item">
          <div style="display:flex;justify-content:space-between;"><span>₿ BTC 120日位階</span><b class="cyan mq-sim-btc-val">{pos_pct:.0f}%</b></div>
          <input class="mq-sim-btc" type="range" min="5" max="95" step="5" value="{int(round(pos_pct / 5.0) * 5)}" />
        </div>
        <div style="display:flex;justify-content:flex-end;align-items:center;gap:6px;">
          <button type="button" class="btn mq-btn-reset">↺ 還原實盤</button>
        </div>
      </div>

      <div style="width:100%;overflow:hidden;margin-top:8px;background:rgba(8,12,20,0.62);border:1px solid var(--border);border-radius:11px;padding:8px 6px 4px;">
        <svg class="mq-causal-svg" viewBox="0 0 980 415" style="width:100%;height:auto;display:block;user-select:none;" role="img" aria-label="華爾街總經預期因果傳導泡泡圖">
          <g fill="#94a3b8" font-size="12" font-weight="700" text-anchor="middle">
            <text x="115" y="20">1. 催化源頭（數據 &amp; 官員）</text>
            <text x="360" y="20">2. 華爾街先炒預期</text>
            <text x="615" y="20">3. 資金定價與制衡煞車</text>
            <text x="860" y="20">4. 量化系統決策</text>
          </g>
          <g stroke="#1e293b" stroke-width="1" stroke-dasharray="3 4" opacity="0.8">
            <line x1="235" y1="30" x2="235" y2="404" />
            <line x1="485" y1="30" x2="485" y2="404" />
            <line x1="740" y1="30" x2="740" y2="404" />
          </g>
          <g class="mq-edges"></g>
          <g class="mq-edge-labels"></g>
          <g class="mq-nodes"></g>
        </svg>
      </div>

      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-top:8px;padding:8px 11px;border-radius:9px;background:var(--panel-2);border:1px solid var(--border);font-size:0.79rem;">
        <div class="mq-insight-line" style="color:#e2e8f0;line-height:1.5;flex:1;min-width:240px;">{html.escape(radar.verdict_reason_zh)}</div>
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;font-size:0.72rem;color:var(--muted);">
          <span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#ef4444;margin-right:4px;"></span>偏鷹／緊縮壓力</span>
          <span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#10b981;margin-right:4px;"></span>偏鴿／寬鬆順風</span>
          <span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#38bdf8;margin-right:4px;"></span>Priced-In／煞車</span>
          <span>👆 點泡泡鎖定傳導鏈</span>
        </div>
      </div>

      {fs_items_html}
      {cal_strip_html}

      <details class="guide-drawer" style="margin-top:9px;">
        <summary>📊 展開大魚雷達六維原始數值明細（手動覆蓋：GitHub Actions <code>exit_gear</code>）</summary>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:7px;font-size:0.75rem;margin-top:8px;">
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">① 通膨→利率傳導鏈 (去重計分)</span><br>
            <strong class="{fed_cls}">2Y利差 {spd:+.2f}% · 10Y實質 {radar.us10y_real_yield:.2f}%</strong><br>
            <span class="muted">CPI <b class="{cpi_cls}">{radar.cpi_yoy_pct:.2f}%</b> ({cpi_tag}) · WTI <b class="{oil_cls}">${radar.wti_oil_usd:.1f}</b></span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">② 先炒預期斜率 vs Priced-In 鈍化</span><br>
            <strong class="{exp_cls}">2Y利差15日 {radar.hike_spd_chg15:+.2f}% · 離極值 {radar.hike_spd_peak_delta25:+.2f}%</strong><br>
            <span class="muted">5Y通膨預期 <b>{radar.t5yie_pct:.2f}%</b> (20日 <b>{radar.t5yie_chg20:+.2f}%</b>)</span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">③ 就業 × 通膨交叉制衡</span><br>
            <strong class="{nfp_cls}">非農3月均 {radar.nfp_3m_avg_k:+.0f}k · 失業率 {radar.unrate_pct:.1f}%</strong><br>
            <span class="muted">10Y-2Y 殖利率曲線 <b>{radar.us10y_2y_spread:+.2f}%</b></span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">④ 美元指數 DXY 獨立制衡</span><br>
            <strong class="{dxy_cls}">{radar.dxy_close:.2f} ({dxy_tag})</strong><br>
            <span class="muted">120日位階 <b>{dxy_p:.0f}%</b>（≥85% 急升否決多頭大魚）</span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">⑤ 華爾街高收益債信用利差</span><br>
            <strong class="{hy_cls}">HY OAS {radar.hy_credit_spread:.2f}% ({hy_tag})</strong><br>
            <span class="muted">離60日均線 <b>{radar.hy_vs_ma60:+.2f}%</b>（飆升一票否決假反彈）</span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">⑥ BTC 位階與防利多／利空出盡</span><br>
            <strong class="cyan">{html.escape(btc_zone)}</strong><br>
            <span class="muted">14日振幅 <b>{radar.btc_range14_pct:.1f}%</b> · 20日漲跌 <b>{radar.btc_ret20_pct:+.1f}%</b></span>
          </div>
        </div>
      </details>
    </div>

    <script>
    (function initAllMacroCausalBubbleMaps() {{
      const LIVE = {payload_json};
      document.querySelectorAll('.mq-causal-widget').forEach((root) => {{
        if (root.dataset.mqInit === '1') return;
        root.dataset.mqInit = '1';
        const svg = root.querySelector('.mq-causal-svg');
        if (!svg) return;
        const edgesLayer = root.querySelector('.mq-edges');
        const labelsLayer = root.querySelector('.mq-edge-labels');
        const nodesLayer = root.querySelector('.mq-nodes');
        const insightEl = root.querySelector('.mq-insight-line');
        const simBar = root.querySelector('.mq-sim-bar');
        const slCpi = root.querySelector('.mq-sim-cpi');
        const slFed = root.querySelector('.mq-sim-fed');
        const slBtc = root.querySelector('.mq-sim-btc');
        const lbCpi = root.querySelector('.mq-sim-cpi-val');
        const lbFed = root.querySelector('.mq-sim-fed-val');
        const lbBtc = root.querySelector('.mq-sim-btc-val');
        const btnLive = root.querySelector('.mq-btn-live');
        const btnSim = root.querySelector('.mq-btn-sim');
        const btnReset = root.querySelector('.mq-btn-reset');

      let simMode = false;
      let selectedId = null;

      const BASE_NODES = [
        {{ id: 'cpi',       x: 115, y: 88,  title: 'CPI 通膨' }},
        {{ id: 'fedspeak',  x: 115, y: 196, title: '🗣️ Fed 官員' }},
        {{ id: 'oil',       x: 115, y: 292, title: 'WTI 原油' }},
        {{ id: 'jobs',      x: 115, y: 364, title: '就業 / 非農' }},

        {{ id: 'rate_exp',  x: 360, y: 108, title: 'CME 加息預期' }},
        {{ id: 'real10',    x: 360, y: 230, title: '10Y 實質利率' }},
        {{ id: 't5yie',     x: 360, y: 344, title: '5Y 通膨預期' }},

        {{ id: 'dxy',       x: 615, y: 88,  title: '美元 DXY' }},
        {{ id: 'credit',    x: 615, y: 192, title: 'HY利差 / VIX' }},
        {{ id: 'nq',        x: 615, y: 282, title: '那指 NQ=F' }},
        {{ id: 'btc_brake', x: 615, y: 362, title: 'BTC 位階煞車' }},

        {{ id: 'macro_gate', x: 860, y: 146, title: '總經濾網' }},
        {{ id: 'fish_gear',  x: 860, y: 292, title: '大魚雷達' }}
      ];

      const EDGES = [
        {{ from: 'cpi',      to: 'rate_exp',  kind: 'flow',  lbl: '推升預期' }},
        {{ from: 'cpi',      to: 't5yie',     kind: 'flow',  lbl: '' }},
        {{ from: 'fedspeak', to: 'rate_exp',  kind: 'flow',  lbl: '鷹鴿定價' }},
        {{ from: 'fedspeak', to: 'real10',    kind: 'flow',  lbl: '' }},
        {{ from: 'oil',      to: 't5yie',     kind: 'flow',  lbl: '' }},
        {{ from: 'jobs',     to: 'rate_exp',  kind: 'flow',  lbl: '' }},

        {{ from: 'rate_exp', to: 'dxy',       kind: 'flow',  lbl: '利差吸金' }},
        {{ from: 'real10',   to: 'nq',        kind: 'flow',  lbl: '估值折現' }},
        {{ from: 'real10',   to: 'credit',    kind: 'flow',  lbl: '' }},
        {{ from: 't5yie',    to: 'real10',    kind: 'flow',  lbl: '' }},

        {{ from: 'dxy',       to: 'macro_gate', kind: 'flow',  lbl: '' }},
        {{ from: 'nq',        to: 'macro_gate', kind: 'flow',  lbl: '' }},
        {{ from: 'credit',    to: 'fish_gear',  kind: 'flow',  lbl: '否決/加壓' }},
        {{ from: 'dxy',       to: 'fish_gear',  kind: 'flow',  lbl: '' }},
        {{ from: 'btc_brake', to: 'fish_gear',  kind: 'brake', lbl: 'Priced-In 煞車' }}
      ];

      const nodePos = Object.fromEntries(BASE_NODES.map(n => [n.id, n]));
      function mkEl(tag, attrs) {{
        const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [k, v] of Object.entries(attrs || {{}})) el.setAttribute(k, v);
        return el;
      }}

      const edgeRefs = EDGES.map(e => {{
        const a = nodePos[e.from], b = nodePos[e.to];
        const mx = (a.x + b.x) / 2;
        const d = `M ${{a.x}} ${{a.y}} C ${{mx}} ${{a.y}}, ${{mx}} ${{b.y}}, ${{b.x}} ${{b.y}}`;
        const path = mkEl('path', {{ d, fill: 'none', class: e.kind === 'brake' ? 'mq-brake' : 'mq-flow', 'stroke-linecap': 'round' }});
        edgesLayer.appendChild(path);
        let txt = null;
        if (e.lbl) {{
          txt = mkEl('text', {{ x: mx, y: (a.y + b.y) / 2 - 7, 'text-anchor': 'middle', 'font-size': '11', fill: '#94a3b8' }});
          txt.textContent = e.lbl;
          labelsLayer.appendChild(txt);
        }}
        return {{ e, path, txt }};
      }});

      const nodeRefs = BASE_NODES.map(n => {{
        const g = mkEl('g', {{ class: 'mq-node' }});
        const ring = mkEl('circle', {{ cx: n.x, cy: n.y, r: 34, fill: 'none', 'stroke-width': '1.6', opacity: '0' }});
        const circle = mkEl('circle', {{ cx: n.x, cy: n.y, r: 28, class: 'mq-bubble', 'stroke-width': '2' }});
        const t1 = mkEl('text', {{ x: n.x, y: n.y - 6, 'text-anchor': 'middle', 'font-size': '12', 'font-weight': '700', fill: '#f8fafc' }});
        t1.textContent = n.title;
        const t2 = mkEl('text', {{ x: n.x, y: n.y + 10, 'text-anchor': 'middle', 'font-size': '12', 'font-weight': '700', 'font-family': 'ui-monospace,monospace' }});
        const t3 = mkEl('text', {{ x: n.x, y: n.y + 23, 'text-anchor': 'middle', 'font-size': '10', fill: '#94a3b8' }});
        g.appendChild(ring); g.appendChild(circle); g.appendChild(t1); g.appendChild(t2); g.appendChild(t3);
        g.addEventListener('click', (ev) => {{
          ev.stopPropagation();
          selectedId = (selectedId === n.id) ? null : n.id;
          render();
        }});
        nodesLayer.appendChild(g);
        return {{ n, g, ring, circle, t1, t2, t3 }};
      }});

      svg.addEventListener('click', () => {{
        if (selectedId) {{ selectedId = null; render(); }}
      }});

      function toneColor(tone) {{
        if (tone === 'bear') return '#ef4444';
        if (tone === 'bull') return '#10b981';
        if (tone === 'warn') return '#f59e0b';
        return '#38bdf8';
      }}

      function computeState() {{
        const dCpi = simMode ? parseFloat(slCpi.value) : 0;
        const dFed = simMode ? parseFloat(slFed.value) : 0;
        const btcPos = simMode ? parseFloat(slBtc.value) : LIVE.btcPos120;

        const cpi = Math.max(0.5, LIVE.cpi + dCpi);
        const fedSpeak = simMode ? Math.max(-3, Math.min(3, dFed)) : LIVE.fedSpeakScore;
        const shock = dCpi * 0.55 + (simMode ? (dFed - LIVE.fedSpeakScore) * 0.18 : 0);

        const hikeSpread = LIVE.hikeSpread + shock * 0.65;
        const hikeChg15 = LIVE.hikeChg15 + shock * 0.45;
        const t5yie = LIVE.t5yie + dCpi * 0.35;
        const real10 = LIVE.real10 + shock * 0.50;
        const dxy = LIVE.dxy + shock * 2.4;
        const dxyPos = Math.max(0, Math.min(100, LIVE.dxyPos120 + shock * 18));
        const hyOas = Math.max(2.2, LIVE.hyOas + shock * 0.35);
        const vix = Math.max(11, LIVE.vix + shock * 4.0);
        const nqScore = Math.max(-3, Math.min(3, LIVE.nqScore - shock * 1.8));
        const macroScore = Math.max(-8, Math.min(8, LIVE.macroScore - shock * 3.5));

        const bearPts = Math.max(0, LIVE.bearPts + Math.max(0, shock * 2.4) - Math.max(0, -shock * 2.0));
        const bullPts = Math.max(0, LIVE.bullPts + Math.max(0, -shock * 2.4) - Math.max(0, shock * 2.0));
        const shortExh = simMode ? (btcPos <= 22) : LIVE.shortExhausted;
        const longExh = simMode ? (btcPos >= 78) : LIVE.longExhausted;

        let gearShort = '震盪收割檔';
        let gearTone = 'cyan';
        let gearSub = '有賺先收・防雙巴';
        if (!simMode) {{
          if (LIVE.gearCode === 'BIG_FISH_SHORT') {{ gearShort = '空頭大魚檔'; gearTone = 'bear'; gearSub = '順勢抱空・高壓趨勢'; }}
          else if (LIVE.gearCode === 'BIG_FISH_LONG') {{ gearShort = '多頭大魚檔'; gearTone = 'bull'; gearSub = '寬鬆順風・抱多波段'; }}
          else {{ gearShort = '震盪收割檔'; gearTone = 'cyan'; gearSub = shortExh ? 'BTC低位煞車熄燈' : '多空拉鋸・0.8R先收'; }}
        }} else {{
          if (bearPts >= 3.2 && !shortExh && btcPos >= 35) {{ gearShort = '空頭大魚檔'; gearTone = 'bear'; gearSub = '模擬觸發：空頭趨勢'; }}
          else if (bullPts >= 3.2 && !longExh && btcPos <= 65 && dxyPos < 85) {{ gearShort = '多頭大魚檔'; gearTone = 'bull'; gearSub = '模擬觸發：多頭趨勢'; }}
          else {{ gearShort = '震盪收割檔'; gearTone = 'cyan'; gearSub = shortExh ? 'BTC低位煞車擋住' : '未達大魚開燈門檻'; }}
        }}

        const gateTone = macroScore <= -2 ? 'bear' : (macroScore >= 2 ? 'bull' : 'warn');
        const gateSub = macroScore <= -2 ? '避險防禦・禁追多' : (macroScore >= 2 ? '風險開啟・禁逆空' : '中性震盪・雙向可');

        const cpiTone = cpi >= 3.2 ? 'bear' : (cpi <= 2.6 ? 'bull' : 'warn');
        const fsTone = fedSpeak >= 0.75 ? 'bear' : (fedSpeak <= -0.75 ? 'bull' : (Math.abs(fedSpeak) >= 0.35 ? 'warn' : 'cyan'));
        const oilTone = LIVE.oilUsd >= 80 ? 'bear' : (LIVE.oilUsd <= 72 ? 'bull' : 'cyan');
        const jobsTone = LIVE.nfp3m < 0 ? 'bear' : (LIVE.unrate <= 4.3 ? 'bull' : 'warn');
        const rateTone = hikeSpread >= 0.15 ? 'bear' : (hikeSpread <= -0.30 ? 'bull' : 'warn');
        const t5Tone = t5yie >= 2.45 ? 'bear' : (t5yie <= 2.15 ? 'bull' : 'cyan');
        const r10Tone = real10 >= 2.1 ? 'bear' : (real10 <= 1.5 ? 'bull' : 'warn');
        const dxyTone = dxyPos >= 75 ? 'bear' : (dxyPos <= 30 ? 'bull' : 'warn');
        const credTone = (hyOas >= 3.65 || vix >= 22) ? 'bear' : (hyOas <= 3.1 && vix < 17 ? 'bull' : 'warn');
        const nqTone = nqScore <= -1 ? 'bear' : (nqScore >= 1 ? 'bull' : 'warn');
        const btcTone = (shortExh || longExh) ? 'cyan' : (btcPos >= 70 ? 'warn' : 'cyan');

        const impactR = (imp) => 14 + Math.pow(Math.max(0, Math.min(1, imp)), 1.35) * 38;
        const cpiImp = Math.max(0, Math.min(1, (Math.abs(cpi - 2.3) - 0.1) / 1.8));
        const fsImp = Math.max(0, Math.min(1, Math.abs(fedSpeak) / 1.9));
        const oilImp = Math.max(0, Math.min(1, Math.abs(LIVE.oilUsd - 76) / 22));
        const jobsImp = LIVE.nfp3m < 0 ? 0.85 : Math.max(0.05, Math.min(0.45, Math.abs(LIVE.unrate - 4.0) / 1.5));
        const hasFw = LIVE.fwSixMHikes !== null && LIVE.fwSixMHikes !== undefined;
        const simSixMHikes = hasFw ? (LIVE.fwSixMHikes + shock * 2.2) : (hikeSpread / 0.25);
        const simNextHikeProb = hasFw ? Math.max(0, Math.min(100, Math.round(LIVE.fwNextHikeProb + shock * 65))) : Math.max(0, Math.min(100, Math.round((hikeSpread / 0.25) * 100)));
        const simNextCutProb = hasFw ? Math.max(0, Math.min(100, Math.round(LIVE.fwNextCutProb - shock * 65))) : Math.max(0, Math.min(100, Math.round((-hikeSpread / 0.25) * 100)));
        const rateValStr = simNextHikeProb >= 15 ? `升息 ${{simNextHikeProb}}%` : (simNextCutProb >= 15 ? `降息 ${{simNextCutProb}}%` : `${{hikeSpread >= 0 ? '+' : ''}}${{hikeSpread.toFixed(2)}}%`);
        const rateSubStr = `半年 ${{simSixMHikes >= 0 ? '+' : ''}}${{simSixMHikes.toFixed(1)}}碼`;
        const rateImp = Math.max(0, Math.min(1, Math.max(Math.abs(hikeSpread) / 0.72, Math.abs(simSixMHikes) / 2.2)));
        const t5Imp = Math.max(0, Math.min(1, Math.abs(t5yie - 2.15) / 0.75));
        const r10Imp = Math.max(0, Math.min(1, Math.max(0, real10 - 1.3) / 1.55));
        const dxyImp = Math.max(0, Math.min(1, Math.abs(dxyPos - 50) / 48));
        const credImp = Math.max(0, Math.min(1, Math.max((hyOas - 3.0) / 1.2, (vix - 15) / 15)));
        const nqImp = Math.max(0, Math.min(1, Math.abs(nqScore) / 3.2));
        const btcImp = (shortExh || longExh) ? 0.72 : 0.18;
        const gateImp = Math.max(0.35, Math.min(1, Math.abs(macroScore) / 4.0));
        const gearImp = gearShort === '震盪收割檔' ? 0.68 : 0.95;

        const nd = LIVE.nodeDeltas || {{}};
        return {{
          cpi: {{ val: `${{cpi.toFixed(2)}}%`, sub: `${{cpi >= 3.2 ? '利空' : (cpi <= 2.6 ? '利多' : '中性')}} ${{nd.cpi || ''}}`, tone: cpiTone, r: impactR(cpiImp), imp: cpiImp, pulse: cpiImp >= 0.7, desc: `CPI 年增率 ${{cpi.toFixed(2)}}%（核心 ${{LIVE.coreCpi.toFixed(2)}}%）。通膨高於 3.2% 時泡泡膨脹，直接把 CME 加息預期與美聯儲鷹派壓力往上推。` }},
          fedspeak: {{ val: `${{fedSpeak >= 0 ? '+' : ''}}${{fedSpeak.toFixed(1)}}`, sub: `${{fedSpeak >= 0.75 ? '利空' : (fedSpeak <= -0.75 ? '利多' : '中性')}} ${{nd.fedspeak || ''}}`, tone: fsTone, r: impactR(fsImp), imp: fsImp, pulse: fsImp >= 0.65, desc: `聯準會官員語氣分數 ${{fedSpeak >= 0 ? '+' : ''}}${{fedSpeak.toFixed(2)}}。${{simMode ? '（推演模式：官員放鷹會立刻拉升 CME 加息機率與美元，壓抑科技股與幣圈）' : LIVE.fedSpeakSummary}}` }},
          oil: {{ val: `$${{LIVE.oilUsd.toFixed(1)}}`, sub: `5日 ${{LIVE.oilRoc5 >= 0 ? '+' : ''}}${{LIVE.oilRoc5.toFixed(1)}}%`, tone: oilTone, r: impactR(oilImp), imp: oilImp, pulse: oilImp >= 0.75, desc: `WTI 原油 $${{LIVE.oilUsd.toFixed(1)}}（5日 ${{LIVE.oilRoc5 >= 0 ? '+' : ''}}${{LIVE.oilRoc5.toFixed(1)}}%）。油價溫和回落有助壓低 5Y 通膨預期；急漲會重新點燃二次通膨擔憂。` }},
          jobs: {{ val: `${{LIVE.nfp3m >= 0 ? '+' : ''}}${{LIVE.nfp3m}}k`, sub: `失業 ${{LIVE.unrate.toFixed(1)}}%`, tone: jobsTone, r: impactR(jobsImp), imp: jobsImp, pulse: jobsImp >= 0.75, desc: `非農近3月均 ${{LIVE.nfp3m >= 0 ? '+' : ''}}${{LIVE.nfp3m}}k、失業率 ${{LIVE.unrate.toFixed(1)}}%。就業強勁＋高通膨讓聯準會更有底氣維持高利率；若就業轉負則會迫使市場提前定價降息。` }},

          rate_exp: {{ val: rateValStr, sub: `${{rateSubStr}} ${{nd.rate_exp || ''}}`, tone: rateTone, r: impactR(rateImp), imp: rateImp, pulse: rateImp >= 0.65, desc: `CME 30日聯邦基金期貨 (FedWatch 原理)：基準利率 ${{LIVE.fwCurrentFfr.toFixed(2)}}%，下次會議升息機率 ${{simNextHikeProb}}% / 降息 ${{simNextCutProb}}%，未來半年已定價 ${{simSixMHikes >= 0 ? '+' : ''}}${{simSixMHikes.toFixed(1)}} 碼（近5日變動 ${{LIVE.fwFiveDChgBps >= 0 ? '+' : ''}}${{LIVE.fwFiveDChgBps}} bps）。期貨利率路徑：${{LIVE.fwCurve || '2Y利差代理'}}；搭配 2Y利差 15日斜率 ${{hikeChg15 >= 0 ? '+' : ''}}${{hikeChg15.toFixed(2)}}%。` }},
          t5yie: {{ val: `${{t5yie.toFixed(2)}}%`, sub: `20日 ${{LIVE.t5yieChg20 >= 0 ? '+' : ''}}${{LIVE.t5yieChg20.toFixed(2)}}%`, tone: t5Tone, r: impactR(t5Imp), imp: t5Imp, pulse: t5Imp >= 0.7, desc: `債市 5 年期損益兩平通膨預期 ${{t5yie.toFixed(2)}}%（20日變動 ${{LIVE.t5yieChg20 >= 0 ? '+' : ''}}${{LIVE.t5yieChg20.toFixed(2)}}%）。反映華爾街真金白銀對未來通膨的定價，比官方 CPI 更早反映轉折。` }},
          real10: {{ val: `${{real10.toFixed(2)}}%`, sub: `${{real10 >= 2.1 ? '利空' : '友善'}} ${{nd.real10 || ''}}`, tone: r10Tone, r: impactR(r10Imp), imp: r10Imp, pulse: r10Imp >= 0.7, desc: `10Y 實質利率 ${{real10.toFixed(2)}}%（名目殖利率 ${{LIVE.tnx.toFixed(2)}}%）。全球風險資產的折現率之錨，超過 2.1% 會持續抽乾高估值科技股與加密貨幣流動性。` }},

          dxy: {{ val: `${{dxy.toFixed(1)}}`, sub: `位階${{dxyPos.toFixed(0)}}% ${{nd.dxy || ''}}`, tone: dxyTone, r: impactR(dxyImp), imp: dxyImp, pulse: dxyPos >= 85, desc: `美元指數 DXY ${{dxy.toFixed(2)}}（120日位階 ${{dxyPos.toFixed(0)}}%）。位階 ≥ 85% 代表美元強勢吸血，系統自動啟動「多頭大魚一票否決」防假反彈。` }},
          credit: {{ val: `${{hyOas.toFixed(2)}}%`, sub: `VIX${{vix.toFixed(0)}} ${{nd.credit || ''}}`, tone: credTone, r: impactR(credImp), imp: credImp, pulse: credImp >= 0.65, desc: `高收益債信用利差 HY OAS ${{hyOas.toFixed(2)}}%（離60日均線 ${{LIVE.hyVsMa60 >= 0 ? '+' : ''}}${{LIVE.hyVsMa60.toFixed(2)}}%）與 VIX 恐慌指數 ${{vix.toFixed(1)}}。利差擴大代表華爾街機構正在撤出風險資產。` }},
          nq: {{ val: `${{nqScore >= 0 ? '+' : ''}}${{nqScore.toFixed(1)}}分`, sub: `${{nqScore <= -1 ? '利空' : '偏多'}} ${{nd.nq || ''}}`, tone: nqTone, r: impactR(nqImp), imp: nqImp, pulse: nqImp >= 0.75, desc: `那斯達克期貨 NQ=F 貢獻 ${{nqScore >= 0 ? '+' : ''}}${{nqScore.toFixed(1)}} / ±3 分（5日 ${{LIVE.nqRoc5 >= 0 ? '+' : ''}}${{LIVE.nqRoc5.toFixed(2)}}%）。科技股風險偏好的最直接體溫計，權重最高。` }},
          btc_brake: {{ val: `${{btcPos.toFixed(0)}}%位階`, sub: shortExh ? '低位煞車啟動' : (longExh ? '高位防追高' : '中段蓄積'), tone: btcTone, r: impactR(btcImp), imp: btcImp, pulse: shortExh || longExh, desc: `BTC 位於 120 日區間 ${{btcPos.toFixed(0)}}% 分位（近20日漲跌 ${{LIVE.btcRet20 >= 0 ? '+' : ''}}${{LIVE.btcRet20.toFixed(1)}}%）。當跌到低位區（≤22%）代表利空已提前宣洩，自動踩煞車防止追空被軋！` }},

          macro_gate: {{ val: `${{macroScore >= 0 ? '+' : ''}}${{macroScore.toFixed(1)}}分`, sub: gateSub, tone: gateTone, r: impactR(gateImp), imp: gateImp, pulse: Math.abs(macroScore) >= 2, desc: `總經綜合濾網 ${{macroScore >= 0 ? '+' : ''}}${{macroScore.toFixed(1)}} / ±8 分（${{gateSub}}）。≥ +2 分禁逆勢空；≤ -2 分禁追多單，保護全策略池不逆勢硬扛。` }},
          fish_gear: {{ val: gearShort, sub: gearSub, tone: gearTone, r: impactR(gearImp), imp: gearImp, pulse: true, desc: simMode ? `【推演結果】空頭總經壓力 ${{bearPts.toFixed(1)}} 分 vs 多頭 ${{bullPts.toFixed(1)}} 分，搭配 BTC 位階 ${{btcPos.toFixed(0)}}% ➔ 系統判定：【${{gearShort}}】（${{gearSub}}）。` : LIVE.verdict }}
        }};
      }}

      function getConnected(id) {{
        if (!id) return null;
        const s = new Set([id]);
        EDGES.forEach(e => {{
          if (e.from === id) s.add(e.to);
          if (e.to === id) s.add(e.from);
        }});
        return s;
      }}

      function render() {{
        const st = computeState();
        const conn = getConnected(selectedId);

        if (simMode) {{
          const dc = parseFloat(slCpi.value);
          const df = parseFloat(slFed.value);
          lbCpi.textContent = `${{dc >= 0 ? '+' : ''}}${{dc.toFixed(1)}}%`;
          lbFed.textContent = df >= 0.5 ? `🦅 偏鷹 (${{df.toFixed(1)}})` : (df <= -0.5 ? `🕊️ 偏鴿 (${{df.toFixed(1)}})` : `⚖️ 中性 (${{df.toFixed(1)}})`);
          lbBtc.textContent = `${{slBtc.value}}%`;
        }}

        edgeRefs.forEach(({{ e, path, txt }}) => {{
          const active = !selectedId || e.from === selectedId || e.to === selectedId;
          const srcSt = st[e.from];
          const col = e.kind === 'brake' ? '#38bdf8' : toneColor(srcSt.tone);
          const hot = e.kind === 'brake' ? st.btc_brake.pulse : srcSt.imp >= 0.65;
          const sw = hot ? 3.8 : (srcSt.imp >= 0.35 ? 2.0 : 1.1);
          path.setAttribute('stroke', col);
          path.setAttribute('stroke-width', sw.toFixed(1));
          path.setAttribute('opacity', active ? (hot ? '0.92' : (srcSt.imp >= 0.35 ? '0.45' : '0.18')) : '0.10');
          if (txt) txt.setAttribute('opacity', active ? (hot ? '0.95' : '0.45') : '0.12');
        }});

        nodeRefs.forEach(({{ n, g, ring, circle, t1, t2, t3 }}) => {{
          const ns = st[n.id];
          const col = toneColor(ns.tone);
          const focused = !conn || conn.has(n.id);
          const isSmall = ns.r < 32;
          const baseOp = ns.imp < 0.35 && !selectedId ? 0.62 : 1.0;
          g.setAttribute('opacity', focused ? String(baseOp) : '0.18');
          circle.setAttribute('r', ns.r.toFixed(1));
          circle.setAttribute('fill', col);
          circle.setAttribute('fill-opacity', ns.pulse ? '0.30' : (isSmall ? '0.16' : '0.20'));
          circle.setAttribute('stroke', col);
          circle.setAttribute('stroke-width', selectedId === n.id ? '3.5' : (ns.pulse ? '2.8' : '1.6'));
          ring.setAttribute('r', (ns.r + 7).toFixed(1));
          ring.setAttribute('stroke', col);
          ring.setAttribute('opacity', ns.pulse && focused ? '0.52' : '0');

          if (isSmall) {{
            t1.setAttribute('y', (n.y + ns.r + 14).toFixed(1));
            t1.setAttribute('font-size', '11');
            t2.setAttribute('y', (n.y + ns.r + 27).toFixed(1));
            t2.setAttribute('font-size', '11');
            t2.textContent = ns.val;
            t2.setAttribute('fill', col);
            t3.textContent = '';
          }} else {{
            t1.setAttribute('y', (n.y - 11).toFixed(1));
            t1.setAttribute('font-size', ns.r >= 44 ? '13' : '12');
            t2.setAttribute('y', (n.y + 8).toFixed(1));
            t2.setAttribute('font-size', ns.r >= 44 ? '16' : '13');
            t2.textContent = ns.val;
            t2.setAttribute('fill', col);
            t3.setAttribute('y', (n.y + 23).toFixed(1));
            t3.textContent = ns.sub;
          }}
        }});

        if (selectedId && st[selectedId]) {{
          const title = nodePos[selectedId].title;
          insightEl.innerHTML = `<strong style="color:${{toneColor(st[selectedId].tone)}}">${{title}}：</strong>${{st[selectedId].desc}}`;
        }} else {{
          insightEl.innerHTML = `<strong style="color:${{toneColor(st.fish_gear.tone)}}">${{simMode ? '🧪 預期情境推演' : '📡 實盤因果總結'}}：</strong>${{st.fish_gear.desc}}`;
        }}
      }}

      const setSimMode = function(on) {{
        simMode = !!on;
        simBar.classList.toggle('open', simMode);
        if (btnLive) btnLive.classList.toggle('active', !simMode);
        if (btnSim) btnSim.classList.toggle('active', simMode);
        if (simMode && parseFloat(slFed.value) === 0 && LIVE.fedSpeakScore !== 0) {{
          slFed.value = Math.max(-2.5, Math.min(2.5, Math.round(LIVE.fedSpeakScore * 4) / 4));
        }}
        render();
      }};
      const resetSim = function() {{
        slCpi.value = 0;
        slFed.value = Math.max(-2.5, Math.min(2.5, Math.round(LIVE.fedSpeakScore * 4) / 4));
        slBtc.value = Math.max(5, Math.min(95, Math.round(LIVE.btcPos120 / 5) * 5));
        selectedId = null;
        render();
      }};
      if (btnLive) btnLive.addEventListener('click', () => setSimMode(false));
      if (btnSim) btnSim.addEventListener('click', () => setSimMode(true));
      if (btnReset) btnReset.addEventListener('click', resetSim);

      [slCpi, slFed, slBtc].forEach(el => el.addEventListener('input', render));
      render();
      }});
    }})();
    </script>
    """


# ==============================================================================
# 6. Dedicated Gold Dual-Channel Macro & Expectation Radar (M7_GOLD_DUAL_CH)
# ==============================================================================

@dataclass
class GoldMacroRadarSnapshot:
    daily_df: pd.DataFrame
    ref_date_str: str
    gold_score_lag1: float
    gold_regime_lag1: str             # GOLD_BULL | GOLD_NEUTRAL | GOLD_BEAR
    crypto_regime_lag1: str           # RISK_ON | NEUTRAL | RISK_OFF (for decoupling contrast)
    real_yield_10y: float             # DFII10 (%)
    real_yield_ma20: float
    real_yield_ma60: float
    real_yield_diff5: float
    real_pts: float                   # [-2.5, +2.5]
    dxy_close: float
    dxy_ma20: float
    dxy_ma50: float
    dxy_roc5_pct: float
    dxy_pts: float                    # [-2.5, +2.5]
    t5yie_pct: float
    t5yie_ma20: float
    infl_pts: float                   # [-1.0, +1.0]
    vix_close: float
    hy_spread: float
    flow_channel_code: str            # SAFE_HAVEN_BULL | USD_LIQUIDITY_DRAIN | LIQUIDITY_EXPANSION | NEUTRAL_ROTATION
    flow_channel_zh: str
    flow_pts: float                   # [-2.0, +2.0]
    gold_close_lag1: float
    gold_pos120: float
    gold_ret20_pct: float
    priced_in_top: bool
    priced_in_bottom: bool
    short_harvest_active: bool        # True when gold_score_lag1 > -4.5 or late-bear floor guard forces rebound-high short + 0.48R harvest
    expectation_summary_zh: str
    calendar_gold_note_zh: str
    floor_guard_active: bool = False  # True when late-bear cooling + gold_pos120 <= 25% forces rebound-high short + 0.48R harvest
    gold_bf_long_auto: bool = True
    gold_bf_short_auto: bool = False
    gold_bf_long_live: bool = True
    gold_bf_short_live: bool = False
    override_mode: str = "AUTO"
    active_gear_code: str = "GOLD_CHOP_RANGE"       # GOLD_CHOP_RANGE | GOLD_BIG_FISH_LONG | GOLD_BIG_FISH_SHORT | GOLD_BIG_FISH_BOTH
    active_gear_label_zh: str = "🐟 黃金震盪區間檔"
    gear_reason_zh: str = ""
    yield_surge_brake_active: bool = False
    high_tight_cap_active: bool = False


def _fetch_yf_daily_cached(ticker: str, eff_ny_date: pd.Timestamp, max_cache_hours: float = 8.0) -> pd.Series:
    """Fetch 3-year settled NY daily series from yfinance with local `.cache/candles_1d/` resilience."""
    CANDLE_1D_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_tk = re.sub(r"[^A-Za-z0-9_.-]", "_", ticker)
    cpath = CANDLE_1D_CACHE_DIR / f"YF_{safe_tk}_1D.csv"

    if cpath.exists():
        try:
            age_h = (time.time() - cpath.stat().st_mtime) / 3600.0
            if age_h <= max_cache_hours:
                cdf = pd.read_csv(cpath)
                if len(cdf) >= 350:
                    idx = pd.to_datetime(cdf.iloc[:, 0], errors="coerce").dt.normalize()
                    vals = pd.to_numeric(cdf.iloc[:, 1], errors="coerce")
                    s = pd.Series(vals.values, index=idx, name=ticker).dropna()
                    s = s[~s.index.duplicated(keep="last")].sort_index()
                    settled = s[s.index < eff_ny_date]
                    return settled if len(settled) >= 300 else s
        except Exception as exc:
            logger.debug("YF 1D cache read skipped for %s: %s", ticker, exc)

    last_err: Optional[Exception] = None
    for attempt in range(1, 3):
        try:
            raw = yf.download(ticker, period="3y", interval="1d", progress=False, auto_adjust=False, threads=False)
            if raw is not None and not raw.empty:
                if isinstance(raw.columns, pd.MultiIndex):
                    s = raw[("Close", ticker)] if ("Close", ticker) in raw.columns else raw["Close"].iloc[:, 0]
                else:
                    s = raw["Close"]
                s = pd.to_numeric(s, errors="coerce").dropna()
                idx = pd.to_datetime(s.index)
                if idx.tz is not None:
                    idx = idx.tz_convert(NY_TZ_NAME).tz_localize(None)
                s.index = idx.normalize()
                s = s[~s.index.duplicated(keep="last")].sort_index()
                if len(s) >= 300:
                    try:
                        pd.DataFrame({"date": s.index, "close": s.values}).to_csv(cpath, index=False)
                    except Exception:
                        pass
                    settled = s[s.index < eff_ny_date]
                    return settled if len(settled) >= 250 else s
        except Exception as exc:
            last_err = exc
            time.sleep(0.6 * attempt)

    if cpath.exists():
        logger.warning("operation=fetch_yf_daily_cached ticker=%s status=fallback_cache err=%s", ticker, last_err)
        cdf = pd.read_csv(cpath)
        idx = pd.to_datetime(cdf.iloc[:, 0], errors="coerce").dt.normalize()
        vals = pd.to_numeric(cdf.iloc[:, 1], errors="coerce")
        s = pd.Series(vals.values, index=idx, name=ticker).dropna()
        return s[~s.index.duplicated(keep="last")].sort_index()

    logger.warning("operation=fetch_yf_daily_cached ticker=%s status=unavailable err=%s", ticker, last_err)
    return pd.Series(dtype=float, name=ticker)


def summarize_gold_calendar_expectation(
    calendar_items: Optional[List[CalendarItem]],
    now_utc: datetime,
    gold_ret20_pct: float = 0.0,
    gold_pos120: float = 0.5,
) -> str:
    """Build Gold-specific (-72h actual vs forecast + next 72h catalyst) expectation interpretation."""
    if not calendar_items:
        return "近 72H 無重磅美元事件（黃金由 10Y 實質殖利率 DFII10 與美元 DXY 雙錨主導定價）"

    recent_rel: List[CalendarItem] = []
    upcoming_cat: List[CalendarItem] = []
    for it in calendar_items:
        if it.category not in ("fed", "macro"):
            continue
        dt_h = (it.event_utc - now_utc).total_seconds() / 3600.0
        if -72.0 <= dt_h <= 0.0 and it.importance >= 2:
            if _parse_numeric_prefix(it.actual_str) is not None and (
                _parse_numeric_prefix(it.forecast_str) is not None or _parse_numeric_prefix(it.previous_str) is not None
            ):
                recent_rel.append(it)
        elif 0.0 < dt_h <= 72.0 and (it.triggers_blackout or it.importance >= 3):
            upcoming_cat.append(it)

    parts: List[str] = []
    if recent_rel:
        recent_rel.sort(key=lambda x: (x.importance, x.event_utc), reverse=True)
        r0 = recent_rel[0]
        act_v = _parse_numeric_prefix(r0.actual_str)
        ref_v = _parse_numeric_prefix(r0.forecast_str)
        if ref_v is None:
            ref_v = _parse_numeric_prefix(r0.previous_str)
        _, _, pol, _, _ = _translate_and_enrich_usd_event(r0.title_en, "")
        gold_angle = "中性觀察實質利率反應"
        if act_v is not None and ref_v is not None:
            g_struct_code, _ = _assess_macro_structural_level(r0.title_en, r0.title_zh, pol, act_v, r0.actual_str)
            diff = act_v - ref_v
            tol = max(0.02, abs(ref_v) * 0.015)
            if abs(diff) <= tol:
                if pol == "INFLATION" and g_struct_code == "HIGH_RESTRICTIVE":
                    gold_angle = "符合預期但絕對值仍處通膨高位（Fed 難轉鴿・短線洗盤後實質利率壓力仍在）"
                else:
                    gold_angle = "符合預期（留意黃金是否已提前偷跑 Priced-in）"
            elif pol == "INFLATION":
                if diff > 0:
                    gold_angle = "通膨高於預期（若聯準會轉鷹推升實質利率則壓抑金價；若實質利率不升反為抗通膨支撐）"
                elif g_struct_code == "HIGH_RESTRICTIVE":
                    gold_angle = "低於預期但仍處高通膨高位（僅看短線實質利率回落反抽・非結構性轉寬鬆）"
                else:
                    gold_angle = "通膨降溫（壓低實質殖利率與美元・利多黃金）"
            elif pol == "UNEMP":
                gold_angle = "失業率高於預期（衰退避險＋降息預期・雙重利多黃金）" if diff > 0 else "就業偏緊（降息預期降溫・短線壓抑零息黃金）"
            elif pol == "GROWTH":
                gold_angle = "景氣不及預期（避險買盤＋美債殖利率回落・利多黃金）" if diff < 0 else "景氣強勁超預期（資金棄金入股＋實質利率偏強・壓抑黃金）"
            elif pol == "RATE":
                gold_angle = "利率偏鷹（持有零息黃金機會成本上升・偏空）" if diff > 0 else "利率偏鴿（實質利率下行・強力利多黃金）"
        parts.append(f"🥇 近72H黃金預期差：{r0.title_zh} 公布 {r0.actual_str} ➔ {gold_angle}")

    if upcoming_cat:
        upcoming_cat.sort(key=lambda x: (x.event_utc, -x.importance))
        u0 = upcoming_cat[0]
        fc_u = f"預期 {u0.forecast_str}" if u0.forecast_str and u0.forecast_str != "—" else f"前值 {u0.previous_str}"
        warn = ""
        if gold_pos120 >= 0.78 and gold_ret20_pct >= 4.5:
            warn = " ⚠️ 黃金近20日已提前搶跑創高，慎防公布後實質利率反彈「買預期賣事實」"
        elif gold_pos120 <= 0.25 and gold_ret20_pct <= -3.5:
            warn = " ⚠️ 黃金近20日已提前回檔宣洩，留意利空出盡避險反抽"
        parts.append(f"⏳ 黃金前瞻催化：{u0.date_tw_str[5:]} {u0.time_tw_str} {u0.title_zh}（{fc_u}）{warn}")

    return " ｜ ".join(parts) if parts else "近 72H 無重磅美元事件（黃金由 10Y 實質殖利率 DFII10 與美元 DXY 雙錨主導定價）"


def fetch_gold_macro_radar(
    now_utc: datetime,
    macro_daily_df: pd.DataFrame,
    calendar_items: Optional[List[CalendarItem]] = None,
    spatiotemporal_daily_df: Optional[pd.DataFrame] = None,
    override_raw: Optional[str] = None,
) -> GoldMacroRadarSnapshot:
    """
    Build Zero-Lookahead Gold Dual-Channel Macro & Expectation Engine (`M7_GOLD_DUAL_CH`):
      1) 10Y Real Yield `DFII10` Structural & Tactical Anchor (`MA20` + `MA60` + 5d slope: ±2.5 pts)
      2) US Dollar `DXY` Structural & Tactical Anchor (`MA20` + `MA50` + 5d momentum: ±2.5 pts)
      3) 5Y Breakeven Inflation `T5YIE` & Commodity Hedge (±1.0 pt)
      4) Cross-Asset Dual-Channel Flow (-2.0 to +2.0 pts, decoupling Gold from Crypto/NQ100):
         - Safe-Haven Flight (`+2.0`): Equities falling + VIX/HY fear rising + Real Yields not spiking & NOT a strong-USD squeeze
         - Strong-USD Liquidity Drain (`-2.0`): Equities falling + Strong DXY (> MA20 & > MA50) -> cash dash sells Gold & Stocks
         - Global Liquidity Expansion (`+1.5`): Equities above MA20 & MA50
      5) Gold `GC=F` 120-Day Position Priced-In Divergence ("Buy Rumor, Sell News") & Asymmetric Short-Harvest Gear.
    All columns merged onto 4H bars are STRICTLY `shift(1)` by NY-settled date (`01:00 ET` rollover).
    """
    eff_ny_date = pd.Timestamp(
        (pd.Timestamp(now_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)).date()
    )
    cal = macro_daily_df.index

    gc_s = _fetch_yf_daily_cached("GC=F", eff_ny_date)
    vix_s = _fetch_yf_daily_cached("^VIX", eff_ny_date)

    fred_map: Dict[str, pd.Series] = {}
    for sid in ("DFII10", "DGS2", "T5YIE", "T10YIE", "BAMLH0A0HYM2"):
        fred_map[sid] = _fetch_single_fred_series(sid)

    # Compute ticker-native rolling series on trading days before calendar union
    gc_df = pd.DataFrame({"gc": gc_s}) if not gc_s.empty else pd.DataFrame(columns=["gc"])
    if not gc_df.empty:
        gh120 = gc_s.rolling(120, min_periods=40).max()
        gl120 = gc_s.rolling(120, min_periods=40).min()
        gc_df["gold_pos120"] = ((gc_s - gl120) / (gh120 - gl120).replace(0.0, np.nan)).fillna(0.5)
        gc_df["gold_ret20"] = (gc_s.pct_change(20) * 100.0).fillna(0.0)
    else:
        gc_df["gold_pos120"] = pd.Series(dtype=float)
        gc_df["gold_ret20"] = pd.Series(dtype=float)

    vix_df = pd.DataFrame({"vix": vix_s}) if not vix_s.empty else pd.DataFrame(columns=["vix"])
    if not vix_df.empty:
        vix_df["vix_ma20"] = vix_s.rolling(20, min_periods=10).mean()

    d = macro_daily_df[[
        "NQ=F", "NQ=F_ma20", "NQ=F_ma50",
        "DX-Y.NYB", "DX-Y.NYB_ma20", "DX-Y.NYB_ma50", "DX-Y.NYB_roc5",
        "^TNX", "CL=F", "CL=F_ma20", "macro_regime",
    ]].copy()
    d = d.join(gc_df, how="left").join(vix_df, how="left")
    for sid, ser in fred_map.items():
        d[sid] = ser.reindex(cal) if not ser.empty else np.nan
    d = d.ffill()

    d["T10YIE"] = d["T10YIE"].fillna(2.25)
    d["T5YIE"] = d["T5YIE"].fillna(d["T10YIE"]).fillna(2.25)
    d["DFII10"] = d["DFII10"].fillna(d["^TNX"] - d["T10YIE"]).fillna(2.0)
    d["DGS2"] = d["DGS2"].fillna(d["^TNX"]).fillna(4.2)
    d["BAMLH0A0HYM2"] = d["BAMLH0A0HYM2"].fillna(3.2)
    d["vix"] = d["vix"].fillna(18.0)
    d["vix_ma20"] = d["vix_ma20"].fillna(d["vix"].rolling(20, min_periods=5).mean()).fillna(18.0)
    d["gc"] = d["gc"].fillna(3500.0)
    d["gold_pos120"] = d["gold_pos120"].fillna(0.5)
    d["gold_ret20"] = d["gold_ret20"].fillna(0.0)

    d["dfii10_ma20"] = d["DFII10"].rolling(20, min_periods=10).mean().bfill()
    d["dfii10_ma60"] = d["DFII10"].rolling(60, min_periods=20).mean().bfill()
    d["dfii10_diff5"] = d["DFII10"].diff(5).fillna(0.0)
    d["t5yie_ma20"] = d["T5YIE"].rolling(20, min_periods=10).mean().bfill()
    d["hy_ma60"] = d["BAMLH0A0HYM2"].rolling(60, min_periods=20).mean().bfill()

    # 1) 10Y Real Yield DFII10 (±2.5)
    real_pts = (
        np.where(d["DFII10"] < d["dfii10_ma20"], 1.0, -1.0)
        + np.where(d["DFII10"] < d["dfii10_ma60"], 0.75, -0.75)
        + np.where(d["dfii10_diff5"] <= 0.0, 0.75, -0.75)
    )
    # 2) US Dollar DXY (±2.5)
    dxy_pts = (
        np.where(d["DX-Y.NYB"] < d["DX-Y.NYB_ma20"], 1.0, -1.0)
        + np.where(d["DX-Y.NYB"] < d["DX-Y.NYB_ma50"], 0.75, -0.75)
        + np.where(d["DX-Y.NYB_roc5"] <= 0.0, 0.75, -0.75)
    )
    # 3) Inflation Expectation & Commodity Tailwind (±1.0)
    infl_pts = np.where(
        (d["T5YIE"] >= d["t5yie_ma20"]) & (d["dfii10_diff5"] <= 0.04),
        1.0,
        np.where((d["T5YIE"] < d["t5yie_ma20"]) & (d["CL=F"] < d["CL=F_ma20"]), -1.0, 0.0),
    )
    # 4) Cross-Asset Dual-Channel Flow (-2.0 to +2.0)
    eq_bull = (d["NQ=F"] > d["NQ=F_ma20"]) & (d["NQ=F"] > d["NQ=F_ma50"])
    eq_bear = d["NQ=F"] < d["NQ=F_ma20"]
    dxy_strong = (d["DX-Y.NYB"] > d["DX-Y.NYB_ma20"]) & (d["DX-Y.NYB"] > d["DX-Y.NYB_ma50"])
    safe_haven_flight = (
        eq_bear
        & ((d["vix"] > d["vix_ma20"]) | ((d["BAMLH0A0HYM2"] - d["hy_ma60"]) >= 0.15))
        & (~dxy_strong)
        & (d["dfii10_diff5"] <= 0.02)
    )
    usd_liquidity_drain = eq_bear & dxy_strong
    flow_pts = np.where(
        safe_haven_flight,
        2.0,
        np.where(usd_liquidity_drain, -2.0, np.where(eq_bull, 1.5, -0.5)),
    )
    flow_code_arr = np.where(
        safe_haven_flight,
        "SAFE_HAVEN_BULL",
        np.where(usd_liquidity_drain, "USD_LIQUIDITY_DRAIN", np.where(eq_bull, "LIQUIDITY_EXPANSION", "NEUTRAL_ROTATION")),
    )

    gold_score = real_pts + dxy_pts + infl_pts + flow_pts
    priced_top = ((d["gold_pos120"] >= 0.75) | (d["gold_ret20"] >= 4.5)) & (d["dfii10_diff5"] >= 0.05) & (d["DX-Y.NYB_roc5"] > 0.0)
    priced_bot = ((d["gold_pos120"] <= 0.25) | (d["gold_ret20"] <= -3.5)) & (d["dfii10_diff5"] <= -0.05) & (d["DX-Y.NYB_roc5"] < 0.0)

    gold_reg = np.where(gold_score >= 2.0, "GOLD_BULL", np.where(gold_score <= -2.0, "GOLD_BEAR", "GOLD_NEUTRAL"))
    gold_reg = np.where((gold_reg == "GOLD_BULL") & priced_top, "GOLD_NEUTRAL", gold_reg)
    gold_reg = np.where((gold_reg == "GOLD_BEAR") & priced_bot, "GOLD_NEUTRAL", gold_reg)

    d["real_pts"] = real_pts
    d["dxy_pts"] = dxy_pts
    d["infl_pts"] = infl_pts
    d["flow_pts"] = flow_pts
    d["flow_code"] = flow_code_arr
    d["gold_score"] = gold_score
    d["gold_regime"] = gold_reg
    d["priced_top"] = priced_top
    d["priced_bot"] = priced_bot

    # STRICT ANTI-LOOKAHEAD: shift(1) every daily column!
    # Gold-Native Decoupled 5-Link Macro Causal Chain (ZERO dependency on BTC pos120!)
    st_aligned = (
        spatiotemporal_daily_df.reindex(cal).ffill()
        if spatiotemporal_daily_df is not None and not spatiotemporal_daily_df.empty
        else None
    )
    if st_aligned is not None and "oil_from_hi60_pct" in st_aligned.columns:
        oil_hi60_l1 = st_aligned["oil_from_hi60_pct"].fillna(0.0)
        oil_lo60_l1 = st_aligned["oil_from_lo60_pct"].fillna(0.0)
        wti_l1 = st_aligned["DCOILWTICO"].fillna(75.0)
        cpi_l1 = st_aligned["cpi_yoy"].fillna(3.0)
        unr_l1 = st_aligned["unrate"].fillna(4.0)
        nfp_l1 = st_aligned["nfp_3m"].fillna(100.0)
        hspd_l1 = st_aligned["fed_hike_spread"].fillna(0.0)
        real10_chg20_l1 = st_aligned["real10_chg20"].fillna(0.0)
    else:
        cl_hi60 = d["CL=F"].rolling(60, min_periods=20).max()
        cl_lo60 = d["CL=F"].rolling(60, min_periods=20).min()
        oil_hi60_l1 = ((d["CL=F"] / cl_hi60.replace(0.0, np.nan) - 1.0) * 100.0).shift(1).fillna(0.0)
        oil_lo60_l1 = ((d["CL=F"] / cl_lo60.replace(0.0, np.nan) - 1.0) * 100.0).shift(1).fillna(0.0)
        wti_l1 = d["CL=F"].shift(1).fillna(75.0)
        cpi_l1 = pd.Series(3.0, index=cal, dtype=float)
        unr_l1 = pd.Series(4.0, index=cal, dtype=float)
        nfp_l1 = pd.Series(100.0, index=cal, dtype=float)
        hspd_l1 = pd.Series(0.0, index=cal, dtype=float)
        real10_chg20_l1 = d["DFII10"].diff(20).shift(1).fillna(0.0)

    t5y_l1 = d["T5YIE"].shift(1).ffill().bfill()
    real10_l1 = d["DFII10"].shift(1).ffill().bfill()
    real10_ma20_l1 = d["dfii10_ma20"].shift(1).ffill().bfill()
    dxy_l1 = d["DX-Y.NYB"].shift(1).ffill().bfill()
    dxy_ma20_l1 = d["DX-Y.NYB_ma20"].shift(1).ffill().bfill()
    dxy_ma50_l1 = d["DX-Y.NYB_ma50"].shift(1).ffill().bfill()
    dxy_strong_l1 = (dxy_l1 > dxy_ma20_l1) & (dxy_l1 > dxy_ma50_l1)
    safe_haven_l1 = d["flow_code"].shift(1).fillna("NEUTRAL_ROTATION") == "SAFE_HAVEN_BULL"

    gold_score_lag1 = d["gold_score"].shift(1).fillna(0.0)
    gold_reg_lag1 = d["gold_regime"].shift(1).fillna("GOLD_NEUTRAL")
    gold_ptop_lag1 = d["priced_top"].shift(1).fillna(False).astype(bool)
    gold_pos120_lag1 = d["gold_pos120"].shift(1).fillna(0.5)
    dfii10_diff5_l1 = d["dfii10_diff5"].shift(1).fillna(0.0)
    gold_yield_surge_brake_lag1 = (
        (np.round(dfii10_diff5_l1, 4) >= 0.05) & dxy_strong_l1
    ).astype(bool)

    g_infl_hot_l1 = (oil_lo60_l1 >= 15.0) | (wti_l1 >= 85.0) | ((cpi_l1 >= 3.4) & (t5y_l1 >= 2.30))
    g_infl_cool_l1 = (oil_hi60_l1 <= -12.0) | (wti_l1 <= 72.0) | (t5y_l1 <= 2.25)
    g_jobs_firm_l1 = (unr_l1 <= 4.3) & (nfp_l1 >= 35.0)
    g_real_tight_l1 = (hspd_l1 >= 0.15) | ((real10_l1 >= 2.25) & (real10_l1 >= real10_ma20_l1))
    g_real_ease_l1 = (hspd_l1 <= -0.15) | (real10_chg20_l1 <= -0.12)

    gold_chain_top_short_lag1 = (
        g_infl_hot_l1 & g_jobs_firm_l1 & g_real_tight_l1 & dxy_strong_l1 & (gold_pos120_lag1 >= 0.65)
    ).astype(bool)
    gold_chain_bot_long_lag1 = (
        ((g_infl_cool_l1 & g_real_ease_l1) | safe_haven_l1) & (~gold_ptop_lag1)
    ).astype(bool)
    gold_floor_guard_lag1 = (
        g_infl_cool_l1 & g_real_tight_l1 & (gold_reg_lag1 == "GOLD_BEAR") & (gold_pos120_lag1 <= 0.25)
    ).astype(bool)
    gold_high_tight_cap_lag1 = (
        (cpi_l1 >= 3.0) & (real10_l1 >= 2.25) & dxy_strong_l1
    ).astype(bool)

    gold_override = normalize_gold_exit_gear_override(override_raw)
    gold_pbot_lag1 = d["priced_bot"].shift(1).fillna(False).astype(bool)
    gold_bf_long_lag1 = (
        ((gold_score_lag1 > -2.0) | safe_haven_l1 | gold_chain_bot_long_lag1)
        & (~gold_ptop_lag1)
        & (~gold_floor_guard_lag1)
    ).astype(bool)
    gold_bf_short_lag1 = (
        ((gold_score_lag1 <= -4.5) | gold_chain_top_short_lag1)
        & (~gold_floor_guard_lag1)
        & (~gold_pbot_lag1)
    ).astype(bool)

    lag_df = pd.DataFrame({
        "gold_macro_score_lag1": gold_score_lag1,
        "gold_macro_regime_lag1": gold_reg_lag1,
        "gold_bf_long_lag1": gold_bf_long_lag1,
        "gold_bf_short_lag1": gold_bf_short_lag1,
        "gold_short_harvest_lag1": ~gold_bf_short_lag1,
        "gold_floor_guard_lag1": gold_floor_guard_lag1,
        "gold_yield_surge_brake_lag1": gold_yield_surge_brake_lag1,
        "gold_high_tight_cap_lag1": gold_high_tight_cap_lag1,
        "gold_chain_top_short_lag1": gold_chain_top_short_lag1,
        "gold_chain_bot_long_lag1": gold_chain_bot_long_lag1,
        "gold_priced_top_lag1": gold_ptop_lag1,
        "gold_priced_bot_lag1": d["priced_bot"].shift(1).fillna(False).astype(bool),
        "real_pts_lag1": d["real_pts"].shift(1).fillna(0.0),
        "dxy_pts_lag1": d["dxy_pts"].shift(1).fillna(0.0),
        "infl_pts_lag1": d["infl_pts"].shift(1).fillna(0.0),
        "flow_pts_lag1": d["flow_pts"].shift(1).fillna(0.0),
        "flow_code_lag1": d["flow_code"].shift(1).fillna("NEUTRAL_ROTATION"),
        "dfii10_lag1": d["DFII10"].shift(1).ffill().bfill(),
        "dfii10_ma20_lag1": d["dfii10_ma20"].shift(1).ffill().bfill(),
        "dfii10_ma60_lag1": d["dfii10_ma60"].shift(1).ffill().bfill(),
        "dfii10_diff5_lag1": d["dfii10_diff5"].shift(1).fillna(0.0),
        "dxy_lag1": d["DX-Y.NYB"].shift(1).ffill().bfill(),
        "dxy_ma20_lag1": d["DX-Y.NYB_ma20"].shift(1).ffill().bfill(),
        "dxy_ma50_lag1": d["DX-Y.NYB_ma50"].shift(1).ffill().bfill(),
        "dxy_roc5_lag1": (d["DX-Y.NYB_roc5"].shift(1).fillna(0.0) * 100.0),
        "t5yie_lag1": d["T5YIE"].shift(1).ffill().bfill(),
        "t5yie_ma20_lag1": d["t5yie_ma20"].shift(1).ffill().bfill(),
        "vix_lag1": d["vix"].shift(1).ffill().bfill(),
        "hy_lag1": d["BAMLH0A0HYM2"].shift(1).ffill().bfill(),
        "gc_lag1": d["gc"].shift(1).ffill().bfill(),
        "gold_pos120_lag1": gold_pos120_lag1,
        "gold_ret20_lag1": d["gold_ret20"].shift(1).fillna(0.0),
        "crypto_regime_lag1": d["macro_regime"].shift(1).fillna("NEUTRAL"),
    }, index=cal)

    ref_dt = eff_ny_date if eff_ny_date in lag_df.index else lag_df.index[-1]
    r = lag_df.loc[ref_dt]

    f_code = str(r["flow_code_lag1"])
    f_zh_map = {
        "SAFE_HAVEN_BULL": "🛡️ 純避險跌股買金（美股承壓＋VIX/利差升＋非強美元軋空 ➔ 與幣圈脫鉤翻多 +2.0分）",
        "USD_LIQUIDITY_DRAIN": "💵 強美元抽乾流動性（美股下跌＋DXY站上MA20/MA50吸血 ➔ 股金齊殺換美元 -2.0分）",
        "LIQUIDITY_EXPANSION": "🌊 全球流動性擴張順風（風險資產站穩均線＋法幣寬鬆 +1.5分）",
        "NEUTRAL_ROTATION": "⚖️ 跨資產資金輪動過渡（無極端避險或美元軋空 -0.5分）",
    }
    f_zh = f_zh_map.get(f_code, f_zh_map["NEUTRAL_ROTATION"])

    g_sc = float(r["gold_macro_score_lag1"])
    g_reg = str(r["gold_macro_regime_lag1"])
    c_reg = str(r["crypto_regime_lag1"])
    p_top_b = bool(r["gold_priced_top_lag1"])
    p_bot_b = bool(r["gold_priced_bot_lag1"])
    sh_harv_b = bool(r["gold_short_harvest_lag1"])
    fg_b = bool(r["gold_floor_guard_lag1"])
    ys_brake_b = bool(r["gold_yield_surge_brake_lag1"])
    auto_l = bool(r["gold_bf_long_lag1"])
    auto_s = bool(r["gold_bf_short_lag1"])

    if gold_override == "CHOP_HARVEST":
        live_l, live_s = False, False
    elif gold_override == "BIG_FISH":
        live_l, live_s = True, True
    elif gold_override == "BIG_FISH_LONG":
        live_l, live_s = True, False
    elif gold_override == "BIG_FISH_SHORT":
        live_l, live_s = False, True
    else:
        live_l, live_s = auto_l, auto_s

    if live_l and live_s:
        active_gear_code = "GOLD_BIG_FISH_BOTH"
        active_gear_label_zh = "🐋 黃金雙向大魚檔（趨勢長抱）"
    elif live_l and not live_s:
        active_gear_code = "GOLD_BIG_FISH_LONG"
        active_gear_label_zh = "⚖️ 黃金多頭大魚 ／ 空單震盪 0.48R"
    elif live_s and not live_l:
        active_gear_code = "GOLD_BIG_FISH_SHORT"
        active_gear_label_zh = "⚖️ 黃金空頭大魚 ／ 多單震盪 0.48R"
    else:
        active_gear_code = "GOLD_CHOP_RANGE"
        active_gear_label_zh = "🐟 黃金震盪區間檔（雙向 0.48R 收割）"

    if gold_override != "AUTO":
        gear_reason_zh = (
            f"黃金獨立手動開關生效中（GOLD_EXIT_GEAR_OVERRIDE={gold_override}）｜"
            f"自動雷達原判讀：多頭大魚={'亮燈' if auto_l else '熄燈'}、空頭大魚={'亮燈' if auto_s else '熄燈'}。"
        )
    elif fg_b:
        if ys_brake_b:
            gear_reason_zh = (
                f"主跌末段地板護盾啟動（黃金位階 {float(r['gold_pos120_lag1'])*100:.0f}% ≤ 25% 且源頭已降溫），"
                f"但 10Y 實質利率 5 日急升（{float(r['dfii10_diff5_lag1']):+.2f}% ≥ +0.05%）疊加強美元 ➔ "
                f"暫停低位抄底快多，僅保留反彈 EMA50 高空（0.48R 戰術收割）。"
            )
        else:
            gear_reason_zh = (
                f"主跌末段地板護盾啟動（黃金位階 {float(r['gold_pos120_lag1'])*100:.0f}% ≤ 25% 且源頭已降溫），"
                f"多空大魚開關雙熄燈 ➔ 切換為黃金震盪區間檔（底部超賣強陽快多 ≥0.55ATR·≥0.75x ＋ 反彈 EMA50 高空，雙向 0.48R 戰術收割）。"
            )
    elif live_l and live_s:
        gear_reason_zh = f"黃金多空結構開放（評分 {g_sc:+.1f}），雙向突破可走 2.5x ATR 大魚長抱。"
    elif live_l and not live_s:
        gear_reason_zh = (
            f"黃金評分 {g_sc:+.1f}（{'避險買金/因果解鎖' if g_sc <= -2.0 else '未達深空門檻'}）："
            f"多單享大魚長抱；空單屬戰術回檔，強制走 0.48R 收割防央行買盤 V 轉。"
        )
    elif live_s and not live_l:
        gear_reason_zh = (
            f"極端宏觀緊縮壓制黃金（評分 {g_sc:+.1f} ≤ -4.5 且非地板區）："
            f"空頭大魚開關亮燈放寬長抱，多單維持震盪低接 0.48R 快收。"
        )
    else:
        gear_reason_zh = (
            f"黃金宏觀分歧／位階鈍化（評分 {g_sc:+.1f} · 位階 {float(r['gold_pos120_lag1'])*100:.0f}%），"
            f"雙向皆以震盪區間檔（0.48R 減半鎖盈）操作。"
        )

    decouple_note = ""
    if c_reg == "RISK_OFF" and g_reg != "GOLD_BEAR":
        decouple_note = "⚡ 幣金脫鉤生效中：幣圈處於避險防禦禁多，但黃金受實質利率回落／避險支撐「不封鎖多單」！"
    elif c_reg == "RISK_ON" and g_reg != "GOLD_BULL":
        decouple_note = "⚡ 幣金脫鉤生效中：幣圈處於風險開啟禁空，但黃金受實質利率／強美元壓制「不封鎖空單」！"

    if p_top_b:
        exp_sum = f"⚠️ 高檔買預期賣事實警戒（黃金120日位階 {float(r['gold_pos120_lag1'])*100:.0f}% 且實質利率/美元5日拐頭向上 ➔ 自動解鎖空單並防追高）"
    elif p_bot_b:
        exp_sum = f"🕊️ 低檔利空出盡鈍化（黃金120日位階 {float(r['gold_pos120_lag1'])*100:.0f}% 且實質利率/美元5日回落 ➔ 自動解鎖多單）"
    elif fg_b:
        if ys_brake_b:
            exp_sum = (
                f"🛡️ 主跌末段地板護盾＋🛑 實質利率急升煞車（DFII10 5日 {float(r['dfii10_diff5_lag1']):+.2f}% ≥ +0.05% 且強美元）"
                f"➔ 暫停低位抄底快多防破底，僅保留反彈 EMA50 高空（0.48R收割），停用低位追破底空！"
            )
        else:
            exp_sum = (
                f"🛡️ 主跌末段地板護盾啟動（黃金120日位階 {float(r['gold_pos120_lag1'])*100:.0f}% ≤ 25% 且源頭通膨已降溫）"
                f"➔ 雙向區間震盪模式：低位觸下軌超賣強陽快多（≥0.55ATR·≥0.75x·0.48R收割）＋ 反彈 EMA50 高空（0.48R收割），停用低位追破底空！"
            )
    elif sh_harv_b:
        exp_sum = "🎯 多空非對稱檔位：多單享 2.5x ATR 大魚長抱；空單屬戰術回檔，啟用「0.48R 減半鎖盈＋4根停滯收割」防央行買盤 V 轉！"
    else:
        exp_sum = f"🐋 極端宏觀緊縮共振（黃金評分 {g_sc:+.1f} ≤ -4.5）➔ 空頭大魚檔啟動，空單亦放寬 2.5x ATR 長抱主跌段！"

    if decouple_note:
        exp_sum = f"{decouple_note} ｜ {exp_sum}"

    cal_gold_zh = summarize_gold_calendar_expectation(
        calendar_items, now_utc, gold_ret20_pct=float(r["gold_ret20_lag1"]), gold_pos120=float(r["gold_pos120_lag1"])
    )

    logger.info(
        "Gold Dual-Channel Macro Radar (%s): %s (score %+.2f vs Crypto %s) | DFII10=%.2f%%(%+.2f) DXY=%.2f(%+.2f) T5YIE=%.2f%%(%+.1f) Flow=%s(%+.1f) | ShortHarvest=%s | FloorGuard=%s | YieldBrake=%s | BF_L=%s BF_S=%s Override=%s",
        ref_dt.strftime("%Y-%m-%d"), g_reg, g_sc, c_reg,
        float(r["dfii10_lag1"]), float(r["real_pts_lag1"]),
        float(r["dxy_lag1"]), float(r["dxy_pts_lag1"]),
        float(r["t5yie_lag1"]), float(r["infl_pts_lag1"]),
        f_code, float(r["flow_pts_lag1"]), sh_harv_b, fg_b, ys_brake_b,
        live_l, live_s, gold_override,
    )

    return GoldMacroRadarSnapshot(
        daily_df=lag_df,
        ref_date_str=ref_dt.strftime("%Y-%m-%d"),
        gold_score_lag1=g_sc,
        gold_regime_lag1=g_reg,
        crypto_regime_lag1=c_reg,
        real_yield_10y=float(r["dfii10_lag1"]),
        real_yield_ma20=float(r["dfii10_ma20_lag1"]),
        real_yield_ma60=float(r["dfii10_ma60_lag1"]),
        real_yield_diff5=float(r["dfii10_diff5_lag1"]),
        real_pts=float(r["real_pts_lag1"]),
        dxy_close=float(r["dxy_lag1"]),
        dxy_ma20=float(r["dxy_ma20_lag1"]),
        dxy_ma50=float(r["dxy_ma50_lag1"]),
        dxy_roc5_pct=float(r["dxy_roc5_lag1"]),
        dxy_pts=float(r["dxy_pts_lag1"]),
        t5yie_pct=float(r["t5yie_lag1"]),
        t5yie_ma20=float(r["t5yie_ma20_lag1"]),
        infl_pts=float(r["infl_pts_lag1"]),
        vix_close=float(r["vix_lag1"]),
        hy_spread=float(r["hy_lag1"]),
        flow_channel_code=f_code,
        flow_channel_zh=f_zh,
        flow_pts=float(r["flow_pts_lag1"]),
        gold_close_lag1=float(r["gc_lag1"]),
        gold_pos120=float(r["gold_pos120_lag1"]),
        gold_ret20_pct=float(r["gold_ret20_lag1"]),
        priced_in_top=p_top_b,
        priced_in_bottom=p_bot_b,
        short_harvest_active=sh_harv_b,
        expectation_summary_zh=exp_sum,
        calendar_gold_note_zh=cal_gold_zh,
        floor_guard_active=fg_b,
        gold_bf_long_auto=auto_l,
        gold_bf_short_auto=auto_s,
        gold_bf_long_live=live_l,
        gold_bf_short_live=live_s,
        override_mode=gold_override,
        active_gear_code=active_gear_code,
        active_gear_label_zh=active_gear_label_zh,
        gear_reason_zh=gear_reason_zh,
        yield_surge_brake_active=ys_brake_b,
        high_tight_cap_active=bool(r["gold_high_tight_cap_lag1"]),
    )


def sync_gold_radar_live_ema100_gear(
    g_radar: Optional[GoldMacroRadarSnapshot],
    df_gold: Optional[pd.DataFrame],
) -> None:
    """
    Sync live GoldMacroRadarSnapshot display fields with the confirmed 4H EMA100-aware
    High-Tight Gear Cap (computed in `apply_gold_comex_normalization`). Only modifies
    AUTO mode so manual `GOLD_EXIT_GEAR_OVERRIDE` always wins.
    """
    if g_radar is None or df_gold is None or df_gold.empty:
        return
    if getattr(g_radar, "override_mode", "AUTO") != "AUTO":
        return
    if not {"close", "ema100", "gold_high_tight_cap_lag1", "gold_bf_long"}.issubset(df_gold.columns):
        return
    lat = df_gold.iloc[-1]
    ht_cap = bool(lat.get("gold_high_tight_cap_lag1", False))
    c_val = float(lat["close"])
    e100_val = float(lat["ema100"])
    lat_bfl = bool(lat.get("gold_bf_long", True))
    if g_radar.gold_bf_long_live and ht_cap and (c_val < e100_val) and (not lat_bfl):
        g_radar.gold_bf_long_auto = False
        g_radar.gold_bf_long_live = False
        if g_radar.gold_bf_short_live:
            g_radar.active_gear_code = "GOLD_BIG_FISH_SHORT"
            g_radar.active_gear_label_zh = "⚖️ 黃金空頭大魚 ／ 多單震盪 0.48R"
        else:
            g_radar.active_gear_code = "GOLD_CHOP_RANGE"
            g_radar.active_gear_label_zh = "🐟 黃金震盪區間檔（雙向 0.48R 收割）"
        g_radar.gear_reason_zh = (
            f"高通膨＋高實質利率（DFII10 {g_radar.real_yield_10y:.2f}% ≥ 2.25%）＋強美元（DXY {g_radar.dxy_close:.2f}）"
            f"且金價仍在 EMA100（${e100_val:,.1f}）之下 ➔ 多頭大魚開關鎖定熄燈（強制 0.48R 震盪收割），待站回 EMA100 才釋放趨勢長抱。"
        )
        logger.info(
            "Gold EMA100 High-Tight Cap synced: BF_L locked OFF below EMA100 ($%.2f < $%.2f) -> %s",
            c_val, e100_val, g_radar.active_gear_code,
        )


def render_gold_macro_radar_banner_html(g_radar: Optional[GoldMacroRadarSnapshot]) -> str:
    """Render dedicated Gold Dual-Channel Macro & Expectation Radar card in the War Room."""
    if g_radar is None:
        return ""
    reg = g_radar.gold_regime_lag1
    reg_cls = "badge-green" if reg == "GOLD_BULL" else ("badge-red" if reg == "GOLD_BEAR" else "badge-amber")
    reg_zh = regime_zh_short(reg)
    c_zh = regime_zh_short(g_radar.crypto_regime_lag1)

    r_cls = "pos" if g_radar.real_pts > 0 else ("neg" if g_radar.real_pts < 0 else "neu")
    u_cls = "pos" if g_radar.dxy_pts > 0 else ("neg" if g_radar.dxy_pts < 0 else "neu")
    i_cls = "pos" if g_radar.infl_pts > 0 else ("neg" if g_radar.infl_pts < 0 else "neu")
    f_cls = "pos" if g_radar.flow_pts > 0 else ("neg" if g_radar.flow_pts < 0 else "neu")

    g_ys_brake = bool(getattr(g_radar, "yield_surge_brake_active", False))
    if getattr(g_radar, "active_gear_code", "") == "GOLD_CHOP_RANGE":
        if g_ys_brake:
            gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">🐟 黃金震盪檔｜🛑 實質利率急升暫停抄底多 ／ 保留反彈 EMA50 高空(0.48R)</span>'
        else:
            gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">🐟 黃金震盪區間檔：底部強陽快多(≥0.55ATR·≥0.75x·0.48R) ／ 反彈 EMA50 高空(0.48R)</span>'
    elif getattr(g_radar, "floor_guard_active", False):
        if g_ys_brake:
            gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">🛡️ 主跌末段地板｜🛑 實質利率急升暫停抄底多 ／ 保留反彈 EMA50 高空(0.48R)</span>'
        else:
            gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">🛡️ 主跌末段地板震盪：低位強陽快多(≥0.55ATR·≥0.75x·0.48R) ／ 反彈 EMA50 高空(0.48R)</span>'
    elif getattr(g_radar, "active_gear_code", "") == "GOLD_BIG_FISH_BOTH":
        gear_pill = '<span class="badge badge-amber" style="font-size:0.68rem;">🐋 黃金雙向大魚檔（趨勢長抱 1.4R / 3.2R）</span>'
    elif getattr(g_radar, "active_gear_code", "") == "GOLD_BIG_FISH_LONG":
        gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">⚖️ 多單🐋大魚長抱 ／ 空單🐟戰術 0.48R 收割</span>'
    elif getattr(g_radar, "active_gear_code", "") == "GOLD_BIG_FISH_SHORT":
        gear_pill = '<span class="badge badge-amber" style="font-size:0.68rem;">⚖️ 空單🐋破位大魚 ／ 多單🐟震盪 0.48R 收割</span>'
    elif g_radar.short_harvest_active:
        gear_pill = '<span class="badge badge-cyan" style="font-size:0.68rem;">🐟 戰術空單 0.48R 鎖盈檔｜🐋 多單大魚長抱</span>'
    else:
        gear_pill = '<span class="badge badge-amber" style="font-size:0.68rem;">🐋 深空頭大魚獵殺檔（空單放寬 2.5x ATR 長抱）</span>'

    g_bfl_live = bool(getattr(g_radar, "gold_bf_long_live", True))
    g_bfs_live = bool(getattr(g_radar, "gold_bf_short_live", False))
    g_ov_mode = str(getattr(g_radar, "override_mode", "AUTO"))
    g_reason_zh = str(getattr(g_radar, "gear_reason_zh", ""))
    chop_active = (not g_bfl_live) or (not g_bfs_live)
    bf_active = g_bfl_live or g_bfs_live
    chop_border = "1.5px solid rgba(56,189,248,0.62)" if (not g_bfl_live and not g_bfs_live) else ("1px solid rgba(56,189,248,0.35)" if chop_active else "1px solid var(--border)")
    bf_border = "1.5px solid rgba(245,158,11,0.62)" if (g_bfl_live and g_bfs_live) else ("1px solid rgba(245,158,11,0.35)" if bf_active else "1px solid var(--border)")
    chop_badge = '<span class="badge badge-cyan" style="font-size:0.63rem;padding:1px 6px;">✅ 目前生效</span>' if (not g_bfl_live and not g_bfs_live) else ('<span class="badge badge-cyan" style="font-size:0.63rem;padding:1px 6px;">部分生效</span>' if chop_active else '<span class="badge badge-slate" style="font-size:0.63rem;padding:1px 6px;">待命</span>')
    bf_badge = '<span class="badge badge-amber" style="font-size:0.63rem;padding:1px 6px;">✅ 目前生效</span>' if (g_bfl_live and g_bfs_live) else ('<span class="badge badge-amber" style="font-size:0.63rem;padding:1px 6px;">部分生效</span>' if bf_active else '<span class="badge badge-slate" style="font-size:0.63rem;padding:1px 6px;">待命</span>')
    bfl_pill = '<span class="badge badge-green" style="font-size:0.67rem;padding:2px 7px;">🟢 亮燈（突破長抱）</span>' if g_bfl_live else '<span class="badge badge-slate" style="font-size:0.67rem;padding:2px 7px;">⚪ 熄燈（震盪低接）</span>'
    bfs_pill = '<span class="badge badge-red" style="font-size:0.67rem;padding:2px 7px;">🔴 亮燈（破位長抱）</span>' if g_bfs_live else '<span class="badge badge-slate" style="font-size:0.67rem;padding:2px 7px;">⚪ 熄燈（反彈高空）</span>'
    gold_switch_panel_html = f"""
      <div id="gold-dual-gear-switch-panel" style="background:rgba(15,23,42,0.72);border:1px solid rgba(234,179,8,0.28);border-radius:10px;padding:9px 11px;margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:0.78rem;">
            <strong>🥇 黃金獨立大魚開關 × 震盪區間「開倉 / 止盈 / 止損」雙檔面板</strong>
            <span>多頭大魚 {bfl_pill}</span>
            <span>空頭大魚 {bfs_pill}</span>
          </div>
          <span class="badge badge-slate" style="font-size:0.65rem;padding:2px 7px;">GOLD_EXIT_GEAR_OVERRIDE={html.escape(g_ov_mode)}（獨立於幣圈）</span>
        </div>
        <div class="muted" style="font-size:0.74rem;line-height:1.45;margin-bottom:7px;">{html.escape(g_reason_zh)}</div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:8px;font-size:0.74rem;line-height:1.5;">
          <div style="background:var(--panel-2);border:{chop_border};border-radius:8px;padding:8px 10px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
              <strong class="cyan">🐟 黃金震盪區間檔</strong>{chop_badge}
            </div>
            <div><b>開倉：</b>底部超賣觸下軌收陽快多（<code>D_GoldFloorBounce</code>, RSI≤35）＋ 順勢反彈 EMA50 高空／回踩低接（<code>D_EMA50_DeepPB</code>），禁低位追破底空</div>
            <div><b>止損：</b>初始 <b>2.5x ATR</b>｜減半後追蹤收緊 <b>1.75x ATR</b>，剩餘半倉保底 <b>-0.10R</b>（整筆嚴格淨賺）</div>
            <div><b>止盈：</b>快收參考 <b>+0.35R</b>｜<b>TP1 減半 50% @ +0.48R</b>｜<b>TP2 全平 @ +1.45R</b>｜<b>4 根（16H）停滯自動收割</b></div>
          </div>
          <div style="background:var(--panel-2);border:{bf_border};border-radius:8px;padding:8px 10px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
              <strong class="amber-txt">🐋 黃金大魚趨勢檔</strong>{bf_badge}
            </div>
            <div><b>開倉：</b><code>H_DC20_SQZ</code>（COMEX 有效盤 20 根突破 ＋ 低波布林蓄力防追高雙引擎；站回 EMA100 且 EMA21&gt;EMA50 自動釋放多頭大魚）</div>
            <div><b>止損：</b>初始 <b>2.5x ATR</b> 吊燈｜減倉後上移保本 <b>+0.15R</b>｜過熱反轉（≥2.0R 且偏離 ≥3.2ATR）收緊 <b>1.35x ATR</b></div>
            <div><b>止盈：</b><b>TP1 減倉 35% @ max(1.4R, EMA21±3.0ATR)</b>｜<b>TP2 全平 @ max(3.2R, EMA21±5.2ATR)</b></div>
          </div>
        </div>
      </div>
    """
    decouple_pill = (
        f'<span class="badge badge-slate" style="font-size:0.68rem;">對照幣圈總經：{html.escape(c_zh)}</span>'
    )

    def _gold_b_style(pts: float, max_abs: float) -> Tuple[str, float]:
        col = "#10b981" if pts > 0.25 else ("#ef4444" if pts < -0.25 else "#f59e0b")
        imp = min(1.0, abs(pts) / max(0.5, max_abs))
        r = round(18.0 + (imp ** 1.2) * 20.0, 1)
        return col, r

    c_real, r_real = _gold_b_style(g_radar.real_pts, 2.5)
    c_dxy, r_dxy = _gold_b_style(g_radar.dxy_pts, 2.5)
    c_infl, r_infl = _gold_b_style(g_radar.infl_pts, 1.0)
    c_flow, r_flow = _gold_b_style(g_radar.flow_pts, 2.0)
    c_out = "#10b981" if reg == "GOLD_BULL" else ("#ef4444" if reg == "GOLD_BEAR" else "#f59e0b")

    return f"""
    <div class="card" style="margin-bottom:14px;border-left:3px solid #eab308;border-color:rgba(234,179,8,0.38);background:rgba(234,179,8,0.045);">
      <div class="sec-head" style="margin-bottom:6px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h2 style="font-size:0.96rem;">🥇 黃金專屬雙通道宏觀預期雷達（10Y實質利率 × 美元結構 × 避險/抽乾流動性分流）</h2>
          <span class="badge {reg_cls}">{html.escape(reg_zh)} ({g_radar.gold_score_lag1:+.2f} / ±8.0)</span>
          {gear_pill}
          {decouple_pill}
        </div>
        <span class="muted" style="font-size:0.72rem;">已與加密貨幣 NQ100/BTC 雷達脫鉤（生效日線 {html.escape(g_radar.ref_date_str)}）</span>
      </div>
      <div style="width:100%;overflow:hidden;background:rgba(8,12,20,0.55);border:1px solid var(--border);border-radius:10px;padding:6px 4px;margin-bottom:8px;">
        <svg viewBox="0 0 920 112" style="width:100%;height:auto;display:block;" role="img" aria-label="黃金專屬四因子泡泡傳導條">
          <path d="M 110 56 L 790 56" stroke="#334155" stroke-width="1.5" stroke-dasharray="5 5" opacity="0.7" />
          <g>
            <circle cx="110" cy="56" r="{r_real}" fill="{c_real}" fill-opacity="0.22" stroke="{c_real}" stroke-width="2.2" />
            <text x="110" y="50" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">10Y實質</text>
            <text x="110" y="65" text-anchor="middle" font-size="12" font-weight="800" fill="{c_real}">{g_radar.real_yield_10y:.2f}%</text>
            <text x="110" y="103" text-anchor="middle" font-size="11" fill="#94a3b8">貢獻 {g_radar.real_pts:+.2f}</text>
          </g>
          <g>
            <circle cx="290" cy="56" r="{r_dxy}" fill="{c_dxy}" fill-opacity="0.22" stroke="{c_dxy}" stroke-width="2.2" />
            <text x="290" y="50" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">美元 DXY</text>
            <text x="290" y="65" text-anchor="middle" font-size="12" font-weight="800" fill="{c_dxy}">{g_radar.dxy_close:.1f}</text>
            <text x="290" y="103" text-anchor="middle" font-size="11" fill="#94a3b8">貢獻 {g_radar.dxy_pts:+.2f}</text>
          </g>
          <g>
            <circle cx="465" cy="56" r="{r_infl}" fill="{c_infl}" fill-opacity="0.22" stroke="{c_infl}" stroke-width="2.2" />
            <text x="465" y="50" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">5Y通膨</text>
            <text x="465" y="65" text-anchor="middle" font-size="12" font-weight="800" fill="{c_infl}">{g_radar.t5yie_pct:.2f}%</text>
            <text x="465" y="103" text-anchor="middle" font-size="11" fill="#94a3b8">貢獻 {g_radar.infl_pts:+.1f}</text>
          </g>
          <g>
            <circle cx="630" cy="56" r="{r_flow}" fill="{c_flow}" fill-opacity="0.22" stroke="{c_flow}" stroke-width="2.2" />
            <text x="630" y="50" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">避險/抽乾</text>
            <text x="630" y="65" text-anchor="middle" font-size="12" font-weight="800" fill="{c_flow}">{g_radar.flow_pts:+.1f}分</text>
            <text x="630" y="103" text-anchor="middle" font-size="11" fill="#94a3b8">VIX {g_radar.vix_close:.1f} · 黃金位階 {g_radar.gold_pos120*100:.0f}%</text>
          </g>
          <g>
            <circle cx="815" cy="56" r="40" fill="{c_out}" fill-opacity="0.28" stroke="{c_out}" stroke-width="2.8" />
            <text x="815" y="49" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">🥇 黃金決策</text>
            <text x="815" y="66" text-anchor="middle" font-size="15" font-weight="800" fill="{c_out}">{g_radar.gold_score_lag1:+.1f}分</text>
            <text x="815" y="80" text-anchor="middle" font-size="10" fill="#e2e8f0">{html.escape(reg_zh[:6])}</text>
          </g>
        </svg>
      </div>
      <div style="font-size:0.79rem;color:#e2e8f0;line-height:1.48;margin-bottom:6px;">
        {html.escape(g_radar.flow_channel_zh)} ｜ <span style="color:#fde68a;">{html.escape(g_radar.expectation_summary_zh)}</span>
      </div>
      {gold_switch_panel_html}
      <details class="guide-drawer">
        <summary>📊 展開黃金四維原始數值明細與事件預期差</summary>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(195px,1fr));gap:7px;font-size:0.75rem;margin-top:7px;">
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">① 10Y 實質殖利率 DFII10 (機會成本錨)</span><br>
            <strong class="{r_cls}">{g_radar.real_yield_10y:.2f}%（貢獻 {g_radar.real_pts:+.2f} / ±2.5）</strong><br>
            <span class="muted">MA20 <b>{g_radar.real_yield_ma20:.2f}%</b> · MA60 <b>{g_radar.real_yield_ma60:.2f}%</b> · 5日 <b>{g_radar.real_yield_diff5:+.2f}%</b></span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">② 美元指數 DXY 長短結構</span><br>
            <strong class="{u_cls}">{g_radar.dxy_close:.2f}（貢獻 {g_radar.dxy_pts:+.2f} / ±2.5）</strong><br>
            <span class="muted">MA20 <b>{g_radar.dxy_ma20:.2f}</b> · MA50 <b>{g_radar.dxy_ma50:.2f}</b> · 5日 <b>{g_radar.dxy_roc5_pct:+.2f}%</b></span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">③ 5Y 通膨預期 T5YIE (抗通膨順風)</span><br>
            <strong class="{i_cls}">{g_radar.t5yie_pct:.2f}%（貢獻 {g_radar.infl_pts:+.1f} / ±1.0）</strong><br>
            <span class="muted">20日均 <b>{g_radar.t5yie_ma20:.2f}%</b>（通膨黏著且實質利率不升＝利多黃金）</span>
          </div>
          <div style="background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:6px 9px;">
            <span class="muted">④ 跨資產避險 vs 美元流動性抽乾</span><br>
            <strong class="{f_cls}">VIX {g_radar.vix_close:.1f} · HY利差 {g_radar.hy_spread:.2f}%（{g_radar.flow_pts:+.1f}分）</strong><br>
            <span class="muted">黃金120日位階 <b>{g_radar.gold_pos120*100:.0f}%</b> · 20日漲跌 <b>{g_radar.gold_ret20_pct:+.1f}%</b></span>
          </div>
        </div>
        <div style="margin-top:7px;padding:6px 10px;border-radius:7px;background:var(--panel-2);border:1px dashed rgba(234,179,8,0.35);font-size:0.74rem;color:#cbd5e1;">
          📡 <b>黃金專屬事件預期差：</b>{html.escape(g_radar.calendar_gold_note_zh)}
        </div>
      </details>
    </div>
    """


# ==============================================================================
# 8. Per-Coin Catalyst & Tokenomics Event Radar (Live Google News RSS + Cache)
# ==============================================================================

@dataclass(frozen=True)
class CoinCatalystItem:
    symbol: str
    published_utc: datetime
    published_tw_str: str
    title: str
    source: str
    url: str
    category: str          # PROTOCOL_CONSENSUS | SECURITY_SQUEEZE | SECURITY_REG | UNLOCK_DILUTION | BUYBACK_BURN | UPGRADE_ETF | REGULATION_POLICY | MACRO_GEOPOLITICS | GOVERNANCE_OTHER
    category_zh: str
    impact: str            # BULLISH | BEARISH | NEUTRAL
    impact_zh: str
    impact_cls: str
    age_hours: float
    severity: str = "MEDIUM"   # "HIGH" | "MEDIUM" | "LOW"
    pillar_zh: str = ""
    item_id: str = ""
    title_zh: str = ""


@dataclass(frozen=True)
class CoinCatalystProfile:
    symbol: str
    name_zh: str
    tokenomics_note_zh: str
    items: List[CoinCatalystItem]
    net_bias: str          # BULLISH | BEARISH | MIXED | NEUTRAL
    net_bias_zh: str
    net_bias_cls: str
    headline_summary_zh: str
    has_urgent_72h: bool


@dataclass(frozen=True)
class CoinCatalystRadarSnapshot:
    fetched_at_utc: datetime
    source: str            # "live" | "cache" | "fallback"
    profiles: Dict[str, CoinCatalystProfile]
    total_hits: int
    urgent_count: int
    breaking_24h: List[CoinCatalystItem] = field(default_factory=list)


_CATALYST_KW_QUERY = (
    "(buyback OR burn OR \"fee switch\" OR \"token unlock\" OR unlock OR vesting OR emission "
    "OR upgrade OR mainnet OR halving OR ETF OR hack OR exploit OR breach OR SEC OR lawsuit "
    "OR delist OR partnership OR governance) when:14d"
)

COIN_CATALYST_CONFIGS: Dict[str, Dict[str, Any]] = {
    "BTC": {
        "name_zh": "比特幣 Bitcoin",
        "query": f"(\"Bitcoin\" OR \"BTC ETF\") {_CATALYST_KW_QUERY}",
        "queries": [
            "(\"Bitcoin\" OR \"BTC\") (quantum OR \"post-quantum\" OR BIP OR \"soft fork\" OR Waystone OR Hashstone OR \"Bitcoin Core\" OR Taproot OR vulnerability OR bug) when:4d",
            "(\"Bitcoin\" OR \"BTC\") (\"ETF inflow\" OR \"ETF outflow\" OR \"spot ETF\" OR BlackRock OR MicroStrategy OR Strategy OR MSTR OR \"strategic reserve\" OR sovereign OR \"Mt. Gox\" OR \"government\" sell OR liquidation OR \"short squeeze\") when:4d",
        ],
        "extra_rss": [
            ("Delving Bitcoin [一級]", "https://delvingbitcoin.org/latest.rss", r"\b(quantum|post-quantum|waystone|hashstone|p2mr|bip|soft\s*fork|consensus|covenant|op_cat|vulnerability|sha-?256)\b"),
            ("GitHub BIPs [一級]", "https://github.com/bitcoin/bips/commits/master.atom", r"\b(quantum|post-quantum|p2mr|waystone|hashstone|bip-?36[03]|taproot|soft\s*fork|consensus|add\s+bip|new\s+bip)\b"),
            ("Bitcoin Core [一級]", "https://github.com/bitcoin/bitcoin/releases.atom", r"\b(bitcoin\s+core\s+\d+\.\d+(?!.*rc)|security|vulnerability|critical)\b"),
            ("Bitcoin Optech", "https://bitcoinops.org/feed.xml", r"\b(quantum|post-quantum|bip|soft\s*fork|vulnerability|consensus|security)\b"),
        ],
        "match_terms": ("bitcoin", "btc", "ibit", "fbtc", "bip-", "bip ", "waystone", "hashstone", "taproot", "satoshi", "optech"),
        "tokenomics_note_zh": "總量上限 2,100 萬枚・6 大追蹤催化：協議/抗量子共識、現貨 ETF 與主權/企業儲備、政府/巨鯨拋壓、監管法案、爆倉軋空、地緣突發",
    },
    "ETH": {
        "name_zh": "以太坊 Ethereum",
        "query": f"(\"Ethereum\" OR \"ETH ETF\") {_CATALYST_KW_QUERY}",
        "queries": [
            "(\"Ethereum\" OR \"ETH\") (upgrade OR quantum OR EIP OR Pectra OR Fusaka OR Hegota OR Vitalik OR Buterin OR staking OR Lido OR slashing OR consensus) when:4d",
            "(\"Ethereum\" OR \"ETH\") (\"ETF inflow\" OR \"ETF outflow\" OR \"spot ETF\" OR BlackRock OR SEC OR hack OR exploit OR liquidation OR \"short squeeze\") when:4d",
        ],
        "extra_rss": [
            ("Ethereum Blog [一級]", "https://blog.ethereum.org/feed.xml", r"\b(upgrade|mainnet|quantum|post-quantum|hegota|fusaka|pectra|glamsterdam|consensus|slashing|eip-\d+|security|vulnerability|hard\s*fork)\b"),
            ("EthMagicians [一級]", "https://ethereum-magicians.org/latest.rss", r"\b(upgrade|mainnet|quantum|post-quantum|hegota|fusaka|pectra|glamsterdam|consensus|slashing|eip-\d+|hard\s*fork)\b"),
        ],
        "match_terms": ("ethereum", "eth", "ether", "pectra", "fusaka", "hegota", "vitalik", "buterin", "eip-", "lido"),
        "tokenomics_note_zh": "EIP-1559 銷毀機制・6 大追蹤催化：主網/抗量子升級、現貨 ETF 申贖、質押/Lido 異動、監管動態、DeFi/安全事故、爆倉擠壓",
    },
    "MARKET": {
        "name_zh": "加密全市場突發（監管 / 清算 / 安全 / 地緣）",
        "query": "(crypto OR Bitcoin OR Ethereum) (SEC OR CFTC OR Congress OR \"crypto bill\" OR \"Clarity Act\" OR stablecoin OR tariff OR war OR ceasefire OR \"oil surge\" OR hack OR exploit OR bankrupt OR insolvent OR \"short squeeze\" OR liquidation) when:3d",
        "queries": [
            "(crypto OR Bitcoin OR Ethereum) (SEC OR CFTC OR Congress OR \"crypto bill\" OR \"Clarity Act\" OR stablecoin OR tariff OR war OR ceasefire OR \"oil surge\" OR hack OR exploit OR bankrupt OR insolvent OR \"short squeeze\" OR liquidation) when:3d",
        ],
        "extra_rss": [
            ("SEC 官網 [一級]", "https://www.sec.gov/news/pressreleases.rss", r"\b(crypto|bitcoin|btc|ethereum|eth|digital\s+asset|etf|stablecoin|binance|coinbase|kraken|ripple|blockchain|defi)\b"),
            ("Fed 官網 [一級]", "https://www.federalreserve.gov/feeds/press_all.xml", r"\b(fomc|minutes|federal\s+funds|interest\s+rate|emergency|liquidity|balance\s+sheet|bank\s+failure)\b"),
            ("Cointelegraph", "https://cointelegraph.com/rss", None),
            ("Decrypt", "https://decrypt.co/feed", None),
        ],
        "match_terms": ("bitcoin", "btc", "ethereum", "eth", "crypto", "digital asset", "stablecoin", "clarity act", "etf", "tether", "usdc", "binance", "coinbase", "okx", "fomc", "federal reserve", "interest rate", "tariff"),
        "tokenomics_note_zh": "涵蓋全市場重大突發：美國加密立法/監管、大型交易所/協議安全事故、全網大額爆倉軋空、關稅/地緣/油價衝擊",
    },
    "SOL": {
        "name_zh": "Solana",
        "query": f"(\"Solana\" OR \"SOL ETF\" OR \"SIMD\") {_CATALYST_KW_QUERY}",
        "match_terms": ("solana", "sol ", "sol)", "simd", "firedancer"),
        "tokenomics_note_zh": "高吞吐銷毀部分手續費 + 動態通膨遞減｜核心催化：SIMD 通膨減量投票、Firedancer 升級、ETF 審查",
    },
    "DOGE": {
        "name_zh": "狗狗幣 DOGE",
        "query": f"(\"Dogecoin\" OR \"DOGE\" OR \"DOGE ETF\") {_CATALYST_KW_QUERY}",
        "match_terms": ("dogecoin", "doge ", "(doge)", "doge etf"),
        "tokenomics_note_zh": "每年固定增發約 50 億枚（隨總量稀釋通膨率緩降）｜核心催化：ETF 審查進度、支付整合話題、資金費率擁擠度",
    },
    "XRP": {
        "name_zh": "瑞波 XRP",
        "query": f"(\"XRP\" OR \"Ripple\") {_CATALYST_KW_QUERY}",
        "match_terms": ("xrp", "ripple", "rlusd"),
        "tokenomics_note_zh": "每月固定託管解鎖（多數重新鎖回）+ 轉帳微量銷毀｜核心催化：託管釋出變化、監管訴訟、ETF 進度",
    },
    "ZEC": {
        "name_zh": "Zcash",
        "query": f"(\"Zcash\" OR \"ZEC\") {_CATALYST_KW_QUERY}",
        "match_terms": ("zcash", "zec", "electric coin", "zashi"),
        "tokenomics_note_zh": "總量 2,100 萬枚・減半週期與 BTC 同步｜核心催化：隱私合規與監管/下架風險、開發基金治理升級",
    },
    "NEAR": {
        "name_zh": "NEAR Protocol",
        "query": f"(\"NEAR Protocol\" OR \"NEAR token\") {_CATALYST_KW_QUERY}",
        "match_terms": ("near protocol", "near token", "near ", "(near)", "chain abstraction"),
        "tokenomics_note_zh": "手續費 70% 銷毀 + 鏈上通膨增發機制｜核心催化：AI/鏈抽象升級、ETF 資金流、安全事件與 OI 劇變",
    },
    "STRK": {
        "name_zh": "Starknet",
        "query": f"(\"Starknet\" OR \"STRK token\") {_CATALYST_KW_QUERY}",
        "match_terms": ("starknet", "strk", "starkware"),
        "tokenomics_note_zh": "⚠️ 高關注定期代幣解鎖（團隊/投資人線性釋放）｜核心催化：月度解鎖賣壓、STRK 質押機制與生態激勵",
    },
    "AERO": {
        "name_zh": "Aerodrome",
        "query": f"(\"Aerodrome\" AND (crypto OR Base OR AERO)) {_CATALYST_KW_QUERY}",
        "match_terms": ("aerodrome", "aero", "veaero", "base"),
        "tokenomics_note_zh": "Base 鏈龍頭 DEX・veAERO 鎖倉與公開市場回購｜核心催化：大規模回購公告 vs 每週 Emission 增發速率",
    },
    "ZK": {
        "name_zh": "ZKsync",
        "query": f"(\"ZKsync\" OR \"ZK token\") {_CATALYST_KW_QUERY}",
        "match_terms": ("zksync", "zk token", "matter labs", "elastic chain"),
        "tokenomics_note_zh": "⚠️ 高關注定期代幣解鎖（投資人/團隊懸崖釋放）｜核心催化：大額解鎖時點、Elastic Chain 升級與費率分配",
    },
    "WIF": {
        "name_zh": "dogwifhat",
        "query": f"(\"dogwifhat\" OR \"WIF token\" OR \"WIF coin\") {_CATALYST_KW_QUERY}",
        "match_terms": ("dogwifhat", "wif"),
        "tokenomics_note_zh": "全流通迷因幣（無回購銷毀與團隊解鎖）｜核心催化：交易所上/下架、大戶鯨魚流向、社群情緒脈衝",
    },
    "ENA": {
        "name_zh": "Ethena",
        "query": f"(\"Ethena\" OR \"ENA token\" OR \"sENA\") {_CATALYST_KW_QUERY}",
        "match_terms": ("ethena", "ena", "usde", "sena", "fee switch"),
        "tokenomics_note_zh": "⚠️ 定期代幣解鎖 + Fee Switch（費用開關/回購）預期｜核心催化：官方回購啟動或延後、USDe 規模與合作",
    },
}

_NEG_BUYBACK_RE = re.compile(
    r"\b("
    r"without\s+(?:any\s+)?buybacks?|no\s+(?:more\s+)?buybacks?|ends?\s+buybacks?|halts?\s+buybacks?|"
    r"pauses?\s+buybacks?|cancels?\s+buybacks?|stops?\s+buybacks?|suspends?\s+buybacks?|"
    r"delays?\s+buybacks?|lacks?\s+buybacks?|without\s+(?:a\s+)?burn|no\s+burn|delays?\s+fee\s+switch"
    r")\b",
    re.I,
)
_SECURITY_REG_RE = re.compile(
    r"\b("
    r"hack|hacked|exploit|exploited|breach|security\s+breach|vulnerability|stolen|drained|rug\s*pull|"
    r"delist|delisting|delisted|lawsuit|sued|indicted|subpoena|enforcement|wells\s+notice|"
    r"sec\s+(?:sues|sued|charges|probes|investigates|cracks)|doj\s+(?:charges|probes)|bankrupt|insolvent|outage|halt"
    r")\b",
    re.I,
)
_UNLOCK_DILUTION_RE = re.compile(
    r"\b("
    r"token\s+unlock|cliff\s+unlock|massive\s+unlock|major\s+unlock|unlocks?\s+\$|\$\d[\d.,]*\s*[mkb]?\s+(?:token\s+)?unlock|"
    r"upcoming\s+unlock|looms?\s+.*\bunlock|vesting\s+release|escrow\s+release|emission\s+hike|inflation\s+hike|"
    r"new\s+supply|dilution|dump(?:s|ing)?\s+tokens?|releases?\s+\d[\d.,]*\s*[mkb]?\s+tokens?"
    r")\b",
    re.I,
)
_BUYBACK_BURN_RE = re.compile(
    r"\b("
    r"buyback|buybacks|buy\s*back|token\s+burn|burn\s+program|burned|burning|burns|"
    r"fee\s+switch|supply\s+cut|deflationary|inflation\s+cut|inflation\s+reduction|revenue\s+share|repurchase"
    r")\b",
    re.I,
)
_ETF_OUTFLOW_RE = re.compile(
    r"\b(etf\s+(?:suffers?\s+)?(?:record\s+)?(?:\$[\d.,]+[mkb]?\s+)?outflows?|outflows?\s+hit|record\s+outflows?|bleeds?\s+\$)\b",
    re.I,
)
_UPGRADE_ETF_RE = re.compile(
    r"\b("
    r"etf\s+inflows?|etf\s+approval|approves?\s+etf|etf\s+launch|etf\s+filing|spot\s+etf|"
    r"mainnet\s+launch|network\s+upgrade|hard\s+fork|upgrade\s+live|protocol\s+upgrade|"
    r"halving|partnership|partners\s+with|integrates?\s+with|launches?\s+vault|opens?\s+.*\busers|"
    r"sec\s+(?:approves|drops|ends|dismisses)|listing\s+on|listed\s+on"
    r")\b",
    re.I,
)
_GOV_OTHER_RE = re.compile(
    r"\b(governance|proposal|vote|voting|simd|foundation|roadmap|unlock|emission|treasury|staking)\b",
    re.I,
)
_NOISE_HEADLINE_RE = re.compile(
    r"\b("
    r"price\s+prediction|could\s+hit\s+\$|top\s+\d+\s+cryptos?|here'?s\s+why\s+you\s+should|"
    r"peter\s+schiff|jim\s+cramer|recap\s+podcast|what\s+happened\s+in\s+crypto\s+today|"
    r"research,\s*news\s*&\s*fundraising|year-in-review|crystal\s+ball|motley\s+fool"
    r")\b",
    re.I,
)
_RELEVANCE_CHECK_RE = re.compile(
    r"\b("
    r"quantum|post-quantum|waystone|hashstone|p2mr|bip|eip|soft\s*fork|hard\s*fork|consensus|taproot|"
    r"hegota|fusaka|pectra|slashing|short\s*squeeze|liquidation|liquidated|strategic\s*reserve|sovereign|"
    r"mt\.?\s*gox|seized|clarity\s*act|crypto\s*bill|stablecoin\s*bill|cftc|tariff|trade\s*war|ceasefire|"
    r"oil\s*surge|bank\s*crisis|treasury\s*yield|strategy|microstrategy|blackrock|ibit|lido|vitalik|buterin|"
    r"vulnerability|critical\s*bug|"
    r"buyback|buybacks|buy\s*back|burn|burned|burns|burning|fee\s*switch|unlock|unlocks|unlocked|vesting|escrow|"
    r"emission|emissions|inflation|deflation|halving|upgrade|mainnet|etf|hack|hacked|exploit|breach|"
    r"sec|lawsuit|sued|delist|delisting|partnership|partners|governance|proposal|staking|vault|repurchase|outflow|inflow|simd|"
    r"bankrupt|insolvent|outage|halt"
    r")\b",
    re.I,
)

_QUANTUM_PROTO_RE = re.compile(
    r"\b(quantum|post-quantum|waystone|hashstone|p2mr|bip-?36[03]|bip-?\d+|eip-?\d+|hegota|fusaka|pectra|soft\s*fork|hard\s*fork|protocol\s*upgrade|signature\s*scheme|shrincs)\b",
    re.I,
)
_PROTO_POS_RE = re.compile(
    r"\b(consensus|compromise|agreement|breakthrough|rally|boost|surge|protection|resistance|upgrade|roadmap|signature\s*scheme|draft|solution|approv\w*|live|launch\w*|speed\s*up|quantum[- ]safe|quantum[- ]resistant)\b",
    re.I,
)
_PROTO_NEG_RE = re.compile(
    r"\b(threat|crack\w*|break\w*|risk\w*|panic|fear\w*|vulnerable|vulnerability|delay\w*|split|conflict)\b",
    re.I,
)
_SLASH_BUG_RE = re.compile(
    r"\b(slashing|validator.*without\s*rewards|consensus\s*bug|critical\s*bug)\b",
    re.I,
)
_SHORT_SQUEEZE_RE = re.compile(
    r"\b(short\s*squeeze|shorts?\s+liquidated|bears?\s+liquidated)\b",
    re.I,
)
_LONG_LIQ_RE = re.compile(
    r"\b(longs?\s+liquidated|liquidation\s+cascade|liquidations?\s+(?:hit|top|exceed)|wiped\s+out)\b",
    re.I,
)
_ETF_BULL_RE = re.compile(
    r"\b(etf\s+inflows?|approves?\s+etf|spot\s+etf|strategic\s+reserve|sovereign.*bitcoin|acquires?\s+.*bitcoin|buys?\s+\$[\d.,]+[mb]?\s+.*(?:bitcoin|btc|eth))\b",
    re.I,
)
_ETF_BEAR_EXTRA_RE = re.compile(
    r"\b(forced\s+share|sells?\s+bitcoin|dumps?\s+bitcoin)\b",
    re.I,
)
_GOV_SUPPLY_RE = re.compile(
    r"\b(mt\.?\s*gox|government\s+(?:sells?|transfers?|moves?)|doj\s+sells?|seized\s+bitcoin|silk\s+road)\b",
    re.I,
)
_REG_BULL_RE = re.compile(
    r"\b((?:sec|cftc|congress).*(?:approves?|passes?|signs?|drops?|dismisses?)|(?<!will congress ever )(?:clarity\s*act|stablecoin\s*bill|crypto\s*bill)\s+(?:has\s+)?(?:pass(?:es|ed)|sign(?:s|ed)|approv(?:es|ed)))\b",
    re.I,
)
_REG_BEAR_RE = re.compile(
    r"\b((?:sec|cftc).*(?:rejects?|delays?|blocks?|sues|charges|bans?))\b",
    re.I,
)
_REG_NEU_RE = re.compile(
    r"\b(clarity\s*act|crypto\s*bill|stablecoin\s*bill|congress|sec|cftc)\b",
    re.I,
)
_MACRO_GEO_BEAR_RE = re.compile(
    r"\b(tariff|trade\s*war|war\s+escalat\w*|oil\s+surge\w*|oil\s+shock|treasury\s+yields?\s+top|bank\s+crisis)\b",
    re.I,
)
_MACRO_GEO_BULL_RE = re.compile(
    r"\b(ceasefire|tariff\s+pause|trade\s+deal|emergency\s+cut)\b",
    re.I,
)
_STOPWORDS = frozenset(("the", "a", "an", "in", "on", "of", "to", "for", "and", "or", "as", "at", "by", "with", "is", "are", "from", "over", "into", "after", "its", "their"))


def _make_catalyst_item_id(title: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()[:80]
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _headline_tokens(title: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]{2,}", (title or "").lower()) if w not in _STOPWORDS}


def _is_duplicate_headline(title: str, seen_prefixes: set, seen_token_sets: List[set]) -> bool:
    pref = re.sub(r"[^a-z0-9]", "", (title or "").lower())[:44]
    if pref and pref in seen_prefixes:
        return True
    toks = _headline_tokens(title)
    if len(toks) >= 4:
        for st in seen_token_sets:
            if not st:
                continue
            inter = len(toks & st)
            union = len(toks | st)
            if union > 0 and (inter / union) >= 0.60:
                return True
    return False


_ROUNDUP_RE = re.compile(
    r"(?:\btop\s*\d+\s+(?:news|stories|events|hacks|moments|headlines)\b"
    r"|\byear\s+in\s+review\b|\bannual\s+review\b"
    r"|\bweekly\s+(?:recap|roundup)\b|\bmonthly\s+(?:recap|roundup)\b"
    r"|\blook\s+back\s+at\s+20\d{2}\b"
    r"|十大新聞|年度回顧|年度十大)",
    re.I,
)


def _classify_coin_catalyst_v2(title: str, desc: str) -> Tuple[str, str, str, str, str, str, str]:
    """
    Classify a headline across the 6 BTC/ETH/Market price-moving pillars:
    returns (category, category_zh, impact, impact_zh, impact_cls, severity, pillar_zh).
    """
    # Use title primarily to avoid Google News desc boilerplate / outlet names triggering false matches
    title_s = (title or "").strip()
    text = f"{title_s} {(desc or '')[:120]}".strip()

    # 0) Retrospective roundups / recaps should never trigger HIGH breaking alerts
    if _ROUNDUP_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "📰 年度/盤點回顧", "NEUTRAL", "中性回顧", "badge-slate", "LOW", "🌍 總經/地緣突發")

    # 1) Protocol / Quantum Consensus (checked before generic security/vulnerability)
    if _QUANTUM_PROTO_RE.search(title_s) or _QUANTUM_PROTO_RE.search(text):
        has_pos = bool(_PROTO_POS_RE.search(title_s))
        has_neg = bool(_PROTO_NEG_RE.search(title_s))
        if has_pos and (not has_neg or re.search(r"\b(consensus|compromise|agreement|breakthrough|rally|surge|quantum[- ]safe|quantum[- ]resistant|waystone|hashstone|protection|speed\s*up|devnet|upgrade\s+drafts?)\b", title_s, re.I)):
            sev = "HIGH" if re.search(r"\b(consensus|breakthrough|rally|surge|live|approv\w*|agreement|waystone|hashstone|hegota|devnet|tops?\s+\$)\b", title_s, re.I) else "MEDIUM"
            return ("PROTOCOL_CONSENSUS", "🧬 協議/抗量子共識", "BULLISH", "偏多催化", "badge-green", sev, "🧬 協議共識")
        if _SLASH_BUG_RE.search(title_s):
            return ("PROTOCOL_CONSENSUS", "🧬 協議升級風險", "BEARISH", "偏空風險", "badge-red", "MEDIUM", "🧬 協議共識")
        if has_neg and not re.search(r"\b(long\s+way\s+off|explains?\s+his\s+plan|weigh\s+quantum)\b", title_s, re.I):
            sev = "HIGH" if re.search(r"\b(crack\w*|break\w*|panic|vulnerable|vulnerability)\b", title_s, re.I) else "MEDIUM"
            return ("PROTOCOL_CONSENSUS", "🧬 協議/量子風險", "BEARISH", "偏空風險", "badge-red", sev, "🧬 協議共識")
    if _SLASH_BUG_RE.search(title_s):
        return ("PROTOCOL_CONSENSUS", "🧬 協議升級風險", "BEARISH", "偏空風險", "badge-red", "MEDIUM", "🧬 協議共識")

    # 2) Short Squeeze / Liquidation Cascade
    if _SHORT_SQUEEZE_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(million|billion|surge\w*|rally|bursts?)\b", title_s, re.I) else "MEDIUM"
        return ("SECURITY_SQUEEZE", "⚡ 空單軋空", "BULLISH", "偏多軋空", "badge-green", sev, "🚨 安全/清算擠壓")
    if _LONG_LIQ_RE.search(title_s):
        return ("SECURITY_SQUEEZE", "💥 多單連鎖清算", "BEARISH", "偏空清算", "badge-red", "HIGH", "🚨 安全/清算擠壓")

    # 3) Negated Buybacks & Security Hacks / Insolvency
    if _NEG_BUYBACK_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "⚠️ 未啟動/暫停回購", "BEARISH", "偏空疑慮", "badge-red", "MEDIUM", "🐋 供給/巨鯨拋壓")
    if _SECURITY_REG_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(billion|\$\d{2,}m|bitcoin|ethereum|binance|coinbase|okx|tether|usdc|lido|record|bankrupt|insolvent|outage|halt|sec\s+(?:sues|charges))\b", title_s, re.I) else "MEDIUM"
        return ("SECURITY_REG", "🚨 安全/監管風險", "BEARISH", "偏空風險", "badge-red", sev, "🚨 安全/清算擠壓")

    # 4) Supply / Gov / Whale Selling & Token Unlocks
    if _GOV_SUPPLY_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(mt\.?\s*gox|government|doj|seized|billion)\b", title_s, re.I) else "MEDIUM"
        return ("UNLOCK_DILUTION", "🐋 政府/巨鯨拋壓", "BEARISH", "偏空供給", "badge-red", sev, "🐋 供給/巨鯨拋壓")
    if _UNLOCK_DILUTION_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(billion|\$\d{2,}m|massive|major)\b", title_s, re.I) else "MEDIUM"
        return ("UNLOCK_DILUTION", "🔓 解鎖/增發拋壓", "BEARISH", "偏空供給", "badge-red", sev, "🐋 供給/巨鯨拋壓")

    # 5) ETF / Institutional / Sovereign Flows
    if _ETF_OUTFLOW_RE.search(title_s) or _ETF_BEAR_EXTRA_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(record|billion|massive|surges?|plunges?)\b", title_s, re.I) else "MEDIUM"
        return ("UPGRADE_ETF", "📉 ETF/機構流出拋壓", "BEARISH", "偏空拋壓", "badge-red", sev, "🏦 ETF/機構籌碼")
    if _ETF_BULL_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(record|billion|approv\w*|strategic\s+reserve|sovereign)\b", title_s, re.I) else "MEDIUM"
        return ("UPGRADE_ETF", "🏦 ETF/機構/主權買盤", "BULLISH", "偏多籌碼", "badge-green", sev, "🏦 ETF/機構籌碼")

    # 6) Macro / Geopolitical Shocks
    if _MACRO_GEO_BEAR_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(tariff|war|oil\s+surge\w*|crisis|top\s*5%)\b", title_s, re.I) else "MEDIUM"
        return ("MACRO_GEOPOLITICS", "🌍 總經/地緣利空", "BEARISH", "偏空衝擊", "badge-red", sev, "🌍 總經/地緣突發")
    if _MACRO_GEO_BULL_RE.search(title_s):
        return ("MACRO_GEOPOLITICS", "🌍 總經/地緣緩解", "BULLISH", "偏多緩解", "badge-green", "HIGH", "🌍 總經/地緣突發")

    # 7) Regulation / Policy Legislation
    if _REG_BULL_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/立法利多", "BULLISH", "偏多政策", "badge-green", "HIGH", "⚖️ 監管立法")
    if _REG_BEAR_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/執法逆風", "BEARISH", "偏空監管", "badge-red", "HIGH", "⚖️ 監管立法")
    if _REG_NEU_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/立法動態", "NEUTRAL", "中性觀察", "badge-slate", "LOW", "⚖️ 監管立法")

    # Legacy fallbacks
    if _BUYBACK_BURN_RE.search(title_s):
        return ("BUYBACK_BURN", "🔥 回購/銷毀/通縮", "BULLISH", "偏多催化", "badge-green", "MEDIUM", "🏦 ETF/機構籌碼")
    if _UPGRADE_ETF_RE.search(title_s):
        if re.search(r"\b(etf\s+outflow|sec\s+sues|sec\s+charges|rejects?\s+etf|delays?\s+etf)\b", title_s, re.I):
            return ("UPGRADE_ETF", "📉 ETF/監管逆風", "BEARISH", "偏空逆風", "badge-red", "MEDIUM", "🏦 ETF/機構籌碼")
        return ("UPGRADE_ETF", "⚡ 升級/ETF/合作", "BULLISH", "偏多利好", "badge-green", "MEDIUM", "🏦 ETF/機構籌碼")
    if _GOV_OTHER_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "🗳️ 治理/焦點動態", "NEUTRAL", "中性觀察", "badge-amber", "LOW", "🧬 協議共識")
    return ("GOVERNANCE_OTHER", "📰 個別幣焦點", "NEUTRAL", "中性觀察", "badge-slate", "LOW", "🌍 總經/地緣突發")


def _catalyst_verdict_badge(impact: str, severity: str = "MEDIUM") -> Tuple[str, str]:
    """Return explicit Traditional Chinese bullish/bearish verdict badge (label, css_class)."""
    if impact == "BULLISH":
        return ("🟢 重大利多", "badge-green") if severity == "HIGH" else ("🟢 利多", "badge-green")
    if impact == "BEARISH":
        return ("🔴 重大利空", "badge-red") if severity == "HIGH" else ("🔴 利空", "badge-red")
    return ("⚪ 中性", "badge-slate")


def _translate_headlines_zh_tw(
    titles: Sequence[str],
    session: Optional[requests.Session] = None,
) -> Dict[str, str]:
    """
    Translate English catalyst headlines to Traditional Chinese (zh-TW) using Google Translate GTX
    with a local JSON cache (capped at 500 entries) and graceful original-text fallback.
    """
    cache_path = BASE_DIR / ".cache" / "fred" / "zh_trans_cache.json"
    cache: Dict[str, str] = {}
    if cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = {str(k): str(v) for k, v in loaded.items() if k and v}
        except Exception:
            cache = {}

    result: Dict[str, str] = {}
    to_fetch: List[str] = []
    seen_req: set = set()
    for raw in titles:
        t = str(raw or "").strip()
        if not t:
            continue
        if re.search(r"[\u4e00-\u9fff]", t):
            result[t] = t
            continue
        if t in cache and re.search(r"[\u4e00-\u9fff]", cache[t]):
            result[t] = cache[t]
            continue
        if t not in seen_req:
            seen_req.add(t)
            to_fetch.append(t)

    def _tr_one(text: str) -> Tuple[str, str]:
        try:
            sess_loc = requests.Session() if session is None else session
            resp = sess_loc.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "en", "tl": "zh-TW", "dt": "t", "q": text},
                timeout=5,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and data and isinstance(data[0], list):
                    zh = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
                    if zh:
                        return text, zh
        except Exception as exc:
            logger.debug("zh-TW headline translation skipped: %s", exc)
        return text, text

    dirty = False
    if to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for orig, zh in pool.map(_tr_one, to_fetch):
                result[orig] = zh
                if zh != orig and re.search(r"[\u4e00-\u9fff]", zh):
                    cache[orig] = zh
                    dirty = True

    if dirty:
        if len(cache) > 500:
            keys_keep = list(cache.keys())[-500:]
            cache = {k: cache[k] for k in keys_keep}
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    return result


def _classify_coin_catalyst(title: str, desc: str) -> Tuple[str, str, str, str, str]:
    """Backwards-compatible 5-tuple wrapper for _classify_coin_catalyst_v2."""
    cat, cat_zh, imp, imp_zh, imp_cls, _, _ = _classify_coin_catalyst_v2(title, desc)
    return (cat, cat_zh, imp, imp_zh, imp_cls)


def _clean_rss_source_title(raw_title: str, source_el: Optional[ET.Element]) -> Tuple[str, str]:
    title = (raw_title or "").strip()
    src = (source_el.text or "").strip() if source_el is not None else ""
    if " - " in title:
        parts = title.rsplit(" - ", 1)
        if not src and len(parts[1]) <= 40:
            src = parts[1].strip()
        if src and parts[1].strip().lower() == src.lower():
            title = parts[0].strip()
    return title, (src or "Crypto News")


def _build_coin_catalyst_profile(
    sym: str,
    cfg: Dict[str, Any],
    items: List[CoinCatalystItem],
) -> CoinCatalystProfile:
    bull = sum(1 for it in items if it.impact == "BULLISH")
    bear = sum(1 for it in items if it.impact == "BEARISH")
    has_urgent = any(it.age_hours <= 72.0 and it.impact in ("BULLISH", "BEARISH") for it in items)

    if bull > 0 and bear > 0:
        net_bias, net_bias_zh, net_bias_cls = "MIXED", "⚖️ 多空交錯", "badge-amber"
    elif bull > 0:
        net_bias, net_bias_zh, net_bias_cls = "BULLISH", "🔥 近期偏多催化", "badge-green"
    elif bear > 0:
        net_bias, net_bias_zh, net_bias_cls = "BEARISH", "🚨 近期偏空風險", "badge-red"
    else:
        net_bias, net_bias_zh, net_bias_cls = "NEUTRAL", "⚪ 近期平靜", "badge-slate"

    if items:
        top = items[0]
        urg_tag = "【72H焦點】" if top.age_hours <= 72.0 else ""
        v_lbl, _ = _catalyst_verdict_badge(top.impact, top.severity)
        disp_t = top.title_zh or top.title
        headline_summary = f"{urg_tag}[{v_lbl}] {top.category_zh}：{disp_t[:68]}"
    else:
        headline_summary = "近 14 日無重大回購／銷毀／解鎖或安全異常快訊"

    return CoinCatalystProfile(
        symbol=sym,
        name_zh=str(cfg.get("name_zh", sym)),
        tokenomics_note_zh=str(cfg.get("tokenomics_note_zh", "")),
        items=items,
        net_bias=net_bias,
        net_bias_zh=net_bias_zh,
        net_bias_cls=net_bias_cls,
        headline_summary_zh=headline_summary,
        has_urgent_72h=has_urgent,
    )


def _parse_feed_xml(xml_bytes: bytes, default_source: str, now_utc: datetime) -> List[Dict[str, Any]]:
    """Parse both RSS 2.0 <item> and Atom <entry> XML feeds into normalized dict records."""
    txt = xml_bytes.decode("utf-8-sig", errors="ignore").strip()
    root = ET.fromstring(txt)
    atom_ns = "{http://www.w3.org/2005/Atom}"
    out: List[Dict[str, Any]] = []

    rss_items = root.findall(".//item")
    if rss_items:
        for it in rss_items[:30]:
            raw_title = it.findtext("title") or ""
            title, src_name = _clean_rss_source_title(raw_title, it.find("source"))
            if src_name == "Crypto News" and default_source:
                src_name = default_source
            link = (it.findtext("link") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", (it.findtext("description") or "")).strip()
            pub_raw = (it.findtext("pubDate") or "").strip()
            if not title:
                continue
            try:
                pub_dt = parsedate_to_datetime(pub_raw)
                pub_dt = pub_dt.replace(tzinfo=UTC_TZ) if pub_dt.tzinfo is None else pub_dt.astimezone(UTC_TZ)
            except Exception:
                pub_dt = now_utc
            out.append({
                "pub_dt": pub_dt,
                "title": html.unescape(title)[:180],
                "desc": html.unescape(desc)[:260],
                "source": src_name[:40],
                "url": link,
            })
        return out

    atom_entries = root.findall(f".//{atom_ns}entry")
    for en in atom_entries[:25]:
        raw_title = (en.findtext(f"{atom_ns}title") or "").strip()
        if not raw_title:
            continue
        link_el = en.find(f"{atom_ns}link")
        link = (link_el.get("href") if link_el is not None else "") or (en.findtext(f"{atom_ns}id") or "")
        desc_raw = en.findtext(f"{atom_ns}summary") or en.findtext(f"{atom_ns}content") or ""
        desc = re.sub(r"<[^>]+>", " ", desc_raw).strip()
        pub_raw = (en.findtext(f"{atom_ns}published") or en.findtext(f"{atom_ns}updated") or "").strip()
        try:
            pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
            pub_dt = pub_dt.replace(tzinfo=UTC_TZ) if pub_dt.tzinfo is None else pub_dt.astimezone(UTC_TZ)
        except Exception:
            pub_dt = now_utc
        out.append({
            "pub_dt": pub_dt,
            "title": html.unescape(raw_title)[:180],
            "desc": html.unescape(desc)[:260],
            "source": (default_source or "Feed")[:40],
            "url": link.strip(),
        })
    return out


def fetch_coin_catalysts_radar(
    session: Optional[requests.Session],
    now_utc: datetime,
    symbols: Optional[Sequence[str]] = None,
) -> CoinCatalystRadarSnapshot:
    """
    Live zero-API-key BTC/ETH/Market 6-Pillar Catalyst & Breaking News Radar.
    Concurrently pulls targeted Google News RSS queries + verified direct crypto RSS
    (Cointelegraph, Decrypt, Bitcoin Optech) with noise filtering, cross-outlet dedup,
    and severity scoring. Caches raw headlines locally with graceful fallback.
    """
    target_syms = [s for s in (symbols or list(COIN_CATALYST_CONFIGS.keys())) if s in COIN_CATALYST_CONFIGS]
    cache_path = BASE_DIR / ".cache" / "fred" / "coin_catalysts_cache.json"
    headers = {"User-Agent": "MacroQuantBot/3.0 (research@example.com)"}
    cutoff_utc = now_utc - timedelta(days=14)

    def _fetch_feed(sym: str, src_label: str, url: str, req_re: Optional[str] = None) -> Tuple[str, List[Dict[str, Any]], bool]:
        try:
            sess_loc = requests.Session() if session is None else session
            resp = sess_loc.get(url, timeout=7, headers=headers)
            if resp.status_code != 200 or not resp.content:
                return sym, [], False
            parsed = _parse_feed_xml(resp.content, src_label, now_utc)
            if req_re:
                rx = re.compile(req_re, re.I)
                parsed = [e for e in parsed if rx.search(f"{e.get('title', '')} {e.get('desc', '')}")]
            return sym, parsed, True
        except Exception as exc:
            logger.debug("Catalyst feed skipped (%s / %s): %s", sym, src_label, exc)
            return sym, [], False

    jobs: List[Tuple[str, str, str, Optional[str]]] = []
    for sym in target_syms:
        cfg = COIN_CATALYST_CONFIGS[sym]
        q_list = list(cfg.get("queries") or ([cfg["query"]] if cfg.get("query") else []))
        for q_str in q_list:
            q_enc = requests.utils.quote(str(q_str), safe="")
            jobs.append((sym, "", f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en", None))
        for item in cfg.get("extra_rss", []):
            if len(item) == 3:
                src_label, rss_url, req_pat = item
                jobs.append((sym, str(src_label), str(rss_url), str(req_pat) if req_pat else None))
            else:
                src_label, rss_url = item[0], item[1]
                jobs.append((sym, str(src_label), str(rss_url), None))

    raw_pool_by_sym: Dict[str, List[Dict[str, Any]]] = {s: [] for s in target_syms}
    ok_by_sym: Dict[str, bool] = {s: False for s in target_syms}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_fetch_feed, s, lbl, u, rpat) for s, lbl, u, rpat in jobs]
        for fut in concurrent.futures.as_completed(futs):
            sym, entries, ok = fut.result()
            if ok:
                ok_by_sym[sym] = True
                raw_pool_by_sym[sym].extend(entries)

    raw_by_sym: Dict[str, List[Dict[str, str]]] = {}
    ok_count = sum(1 for v in ok_by_sym.values() if v)
    for sym in target_syms:
        if not ok_by_sym[sym]:
            continue
        cfg = COIN_CATALYST_CONFIGS[sym]
        match_terms = tuple(str(t).lower() for t in cfg.get("match_terms", (sym.lower(),)))
        pool_sorted = sorted(raw_pool_by_sym[sym], key=lambda x: x["pub_dt"], reverse=True)
        rows: List[Dict[str, str]] = []
        seen_prefixes: set = set()
        seen_token_sets: List[set] = []
        for entry in pool_sorted:
            title = str(entry["title"]).strip()
            desc = str(entry["desc"]).strip()
            pub_dt = entry["pub_dt"]
            if not title or pub_dt < cutoff_utc:
                continue
            if _NOISE_HEADLINE_RE.search(title) or _NOISE_HEADLINE_RE.search(str(entry.get("source", ""))):
                continue
            hay = f" {title.lower()} {desc.lower()} "
            if not any(term in hay for term in match_terms):
                continue
            if not _RELEVANCE_CHECK_RE.search(hay):
                continue
            if _is_duplicate_headline(title, seen_prefixes, seen_token_sets):
                continue
            seen_prefixes.add(re.sub(r"[^a-z0-9]", "", title.lower())[:44])
            seen_token_sets.append(_headline_tokens(title))
            rows.append({
                "published_iso": pub_dt.isoformat(),
                "title": title[:160],
                "desc": desc[:240],
                "source": str(entry.get("source", "Crypto News"))[:40],
                "url": str(entry.get("url", "")),
            })
        # Prefer <=24h stories first, then newest
        rows.sort(
            key=lambda r: (
                (now_utc - datetime.fromisoformat(r["published_iso"]).astimezone(UTC_TZ)).total_seconds() <= 86400.0,
                r["published_iso"],
            ),
            reverse=True,
        )
        raw_by_sym[sym] = rows[:6]

    source_mode = "live"
    if ok_count > 0:
        merged_cache: Dict[str, List[Dict[str, str]]] = {}
        if cache_path.exists():
            try:
                old = json.loads(cache_path.read_text(encoding="utf-8"))
                old_map = old.get("coins", {})
                if isinstance(old_map, dict):
                    merged_cache.update(old_map)
            except Exception:
                pass
        for s in target_syms:
            if s in raw_by_sym:
                merged_cache[s] = raw_by_sym[s]
            elif s in merged_cache:
                raw_by_sym[s] = merged_cache[s]
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"fetched_at": now_utc.isoformat(), "coins": merged_cache}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
    elif cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            old_map = cached.get("coins", {})
            if isinstance(old_map, dict):
                raw_by_sym = {s: old_map.get(s, []) for s in target_syms}
                source_mode = "cache"
            else:
                source_mode = "fallback"
        except Exception:
            source_mode = "fallback"
    else:
        source_mode = "fallback"

    unique_titles: List[str] = []
    seen_t: set = set()
    for sym in target_syms:
        for entry in raw_by_sym.get(sym, []):
            ts_en = str(entry.get("title", "")).strip()
            if ts_en and ts_en not in seen_t:
                seen_t.add(ts_en)
                unique_titles.append(ts_en)
    trans_map = _translate_headlines_zh_tw(unique_titles, session=session)

    if ok_count > 0:
        for sym in target_syms:
            for entry in raw_by_sym.get(sym, []):
                ts_en = str(entry.get("title", "")).strip()
                if ts_en and ts_en in trans_map and trans_map[ts_en] != ts_en:
                    entry["title_zh"] = trans_map[ts_en]
        try:
            if cache_path.exists():
                cur_cache = json.loads(cache_path.read_text(encoding="utf-8"))
                cur_coins = cur_cache.get("coins", {}) if isinstance(cur_cache, dict) else {}
                for sym in target_syms:
                    if sym in raw_by_sym:
                        cur_coins[sym] = raw_by_sym[sym]
                cache_path.write_text(
                    json.dumps({"fetched_at": now_utc.isoformat(), "coins": cur_coins}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except Exception:
            pass

    profiles: Dict[str, CoinCatalystProfile] = {}
    total_hits = 0
    urgent_count = 0
    for sym in target_syms:
        cfg = COIN_CATALYST_CONFIGS[sym]
        items: List[CoinCatalystItem] = []
        for entry in raw_by_sym.get(sym, []):
            try:
                pub_dt = datetime.fromisoformat(str(entry["published_iso"])).astimezone(UTC_TZ)
            except Exception:
                pub_dt = now_utc
            if pub_dt < cutoff_utc:
                continue
            age_h = max(0.0, (now_utc - pub_dt).total_seconds() / 3600.0)
            title_s = str(entry.get("title", ""))
            title_zh_s = str(trans_map.get(title_s) or entry.get("title_zh") or title_s)
            cat, cat_zh, imp, imp_zh, imp_cls, sev, pillar_zh = _classify_coin_catalyst_v2(
                title_s, str(entry.get("desc", ""))
            )
            items.append(CoinCatalystItem(
                symbol=sym,
                published_utc=pub_dt,
                published_tw_str=pub_dt.astimezone(TW_TZ).strftime("%m-%d %H:%M"),
                title=title_s,
                source=str(entry.get("source", "News")),
                url=str(entry.get("url", "")),
                category=cat,
                category_zh=cat_zh,
                impact=imp,
                impact_zh=imp_zh,
                impact_cls=imp_cls,
                age_hours=age_h,
                severity=sev,
                pillar_zh=pillar_zh,
                item_id=_make_catalyst_item_id(title_s),
                title_zh=title_zh_s,
            ))
        items.sort(key=lambda x: (x.age_hours <= 24.0, x.severity == "HIGH", x.published_utc), reverse=True)
        items = items[:6]
        prof = _build_coin_catalyst_profile(sym, cfg, items)
        profiles[sym] = prof
        total_hits += len(items)
        if prof.has_urgent_72h:
            urgent_count += 1

    # Cross-profile deduplicated 24H breaking list (prefer specific BTC/ETH over MARKET)
    sym_priority = {"BTC": 0, "ETH": 1, "MARKET": 2}
    ordered_syms = sorted(profiles.keys(), key=lambda s: sym_priority.get(s, 3))
    br_candidates: List[CoinCatalystItem] = []
    for s in ordered_syms:
        for it in profiles[s].items:
            if it.age_hours <= 24.0 and (it.severity == "HIGH" or it.impact in ("BULLISH", "BEARISH")):
                br_candidates.append(it)

    br_candidates.sort(key=lambda x: (sym_priority.get(x.symbol, 3), 0 if x.severity == "HIGH" else 1, -x.published_utc.timestamp()))
    br_dedup: List[CoinCatalystItem] = []
    br_prefixes: set = set()
    br_toks: List[set] = []
    for it in br_candidates:
        if _is_duplicate_headline(it.title, br_prefixes, br_toks):
            continue
        br_prefixes.add(re.sub(r"[^a-z0-9]", "", it.title.lower())[:44])
        br_toks.append(_headline_tokens(it.title))
        br_dedup.append(it)
    br_dedup.sort(key=lambda x: (x.severity == "HIGH", x.published_utc), reverse=True)
    breaking_24h = br_dedup[:6]

    logger.info(
        "Coin Catalyst Radar (%s): %d feeds (%d buckets ok), %d headlines, %d breaking(24h).",
        source_mode, len(jobs), ok_count, total_hits, len(breaking_24h),
    )
    return CoinCatalystRadarSnapshot(
        fetched_at_utc=now_utc,
        source=source_mode,
        profiles=profiles,
        total_hits=total_hits,
        urgent_count=urgent_count,
        breaking_24h=breaking_24h,
    )


def _find_catalyst_conflict(prof: CoinCatalystProfile, signal_dir: str) -> Optional[CoinCatalystItem]:
    """Return the newest catalyst conflicting with `signal_dir` ('LONG' vs BEARISH, 'SHORT' vs BULLISH)."""
    if signal_dir == "SHORT":
        for it in prof.items:
            if it.impact == "BULLISH":
                return it
    elif signal_dir == "LONG":
        for it in prof.items:
            if it.impact == "BEARISH":
                return it
    return None


def render_coin_catalyst_inline_html(
    symbol: str,
    radar: Optional[CoinCatalystRadarSnapshot],
    signal_dir: str = "",
) -> str:
    """Compact per-coin catalyst & tokenomics block rendered inside each coin card."""
    if radar is None or symbol not in radar.profiles:
        return ""
    prof = radar.profiles[symbol]
    conflict_it = _find_catalyst_conflict(prof, signal_dir)
    warn_html = ""
    if conflict_it is not None:
        dir_zh = "做空" if signal_dir == "SHORT" else "做多"
        c_v_lbl, _ = _catalyst_verdict_badge(conflict_it.impact, conflict_it.severity)
        c_t = conflict_it.title_zh or conflict_it.title
        warn_html = (
            f'<div class="cat-warn">⚠️ <b>反向催化警示（{html.escape(c_v_lbl)}）</b>：目前偏<b>{dir_zh}</b>訊號，'
            f'但近期偵測到「<b>{html.escape(conflict_it.category_zh)}</b>」：{html.escape(c_t[:60])}'
            f'（{html.escape(conflict_it.published_tw_str)}），請留意逆勢軋空／拋壓！</div>'
        )
    if prof.items:
        top = prof.items[0]
        v_lbl, v_cls = _catalyst_verdict_badge(top.impact, top.severity)
        urg_pill = '<span class="badge badge-amber" style="font-size:0.62rem;padding:1px 5px;margin-right:4px;">72H</span>' if top.age_hours <= 72.0 else ""
        disp_t = top.title_zh or top.title
        t_esc = html.escape(disp_t[:84] + ("…" if len(disp_t) > 84 else ""))
        en_tip = html.escape(top.title, quote=True)
        url_esc = html.escape(top.url, quote=True)
        link_html = (
            f'<a href="{url_esc}" target="_blank" rel="noopener noreferrer" class="cat-link" title="{en_tip}">{t_esc}</a>'
            if top.url else f'<span title="{en_tip}">{t_esc}</span>'
        )
        news_row = (
            f'<div class="cat-news-row">'
            f'<span class="badge {v_cls}" style="font-size:0.63rem;padding:1px 5px;">{html.escape(v_lbl)}</span> '
            f'<span class="badge badge-slate" style="font-size:0.63rem;padding:1px 5px;">{html.escape(top.category_zh)}</span> '
            f'{urg_pill}{link_html}'
            f'<span class="muted" style="font-size:0.68rem;"> · {html.escape(top.published_tw_str)}</span>'
            f'</div>'
        )
    else:
        news_row = '<div class="cat-news-row muted">近 14 日無重大回購／銷毀／解鎖或安全事件快訊</div>'

    return (
        f'<div class="cat-inline">'
        f'{warn_html}'
        f'{news_row}'
        f'<div class="cat-memo muted">📌 {html.escape(prof.tokenomics_note_zh)}</div>'
        f'</div>'
    )


def render_breaking_catalysts_strip_html(
    radar: Optional[CoinCatalystRadarSnapshot],
    btc_snap: Any = None,
    eth_snap: Any = None,
) -> str:
    """Compact high-visibility Top-of-Page 24H breaking catalyst strip for BTC/ETH/Market."""
    if radar is None or not radar.breaking_24h:
        return (
            '<section class="card" id="breaking-catalysts-strip" style="margin-bottom:12px;padding:10px 14px;'
            'border-color:rgba(148,163,184,0.28);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">'
            '<div style="font-size:0.80rem;color:#cbd5e1;">'
            '<strong>⚡ 近 24H 影響幣價突發消息雷達：</strong>'
            '<span class="muted">6 大催化監控中（協議/抗量子共識・ETF/機構・巨鯨拋壓・監管立法・安全/清算・地緣突發），目前無重大突發。</span>'
            '</div>'
            '<button type="button" class="btn" onclick="switchTab(\'catalysts\', true)">查看完整催化雷達 ›</button>'
            '</section>'
        )

    sym_zh_map = {"BTC": ("BTC", "badge-amber"), "ETH": ("ETH", "badge-cyan"), "MARKET": ("全市場", "badge-slate")}
    rows_html: List[str] = []
    for it in radar.breaking_24h[:5]:
        s_lbl, s_cls = sym_zh_map.get(it.symbol, (it.symbol, "badge-slate"))
        v_lbl, v_cls = _catalyst_verdict_badge(it.impact, it.severity)
        tier1_pill = '<span class="badge badge-cyan" style="font-size:0.62rem;padding:1px 5px;">🏛️ 一級源</span>' if "[一級]" in it.source else ""
        disp_t = it.title_zh or it.title
        t_esc = html.escape(disp_t[:105] + ("…" if len(disp_t) > 105 else ""))
        en_tip = html.escape(it.title, quote=True)
        url_esc = html.escape(it.url, quote=True)
        link_html = (
            f'<a href="{url_esc}" target="_blank" rel="noopener noreferrer" class="cat-link" title="{en_tip}">{t_esc}</a>'
            if it.url else f'<span title="{en_tip}">{t_esc}</span>'
        )
        rows_html.append(
            f'<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:6px 0;border-top:1px dashed rgba(148,163,184,0.18);font-size:0.79rem;">'
            f'<span class="badge {s_cls}" style="font-size:0.63rem;padding:1px 6px;">{html.escape(s_lbl)}</span>'
            f'<span class="badge {v_cls}" style="font-size:0.63rem;padding:1px 6px;">{html.escape(v_lbl)}</span>'
            f'{tier1_pill}'
            f'<span class="badge badge-slate" style="font-size:0.63rem;padding:1px 6px;">{html.escape(it.category_zh)}</span>'
            f'<span style="flex:1;min-width:200px;">{link_html}</span>'
            f'<span class="muted num-nw" style="font-size:0.70rem;">{html.escape(it.published_tw_str)} · {html.escape(it.source)}</span>'
            f'</div>'
        )

    high_cnt = sum(1 for it in radar.breaking_24h if it.severity == "HIGH")
    bd_col = "rgba(239,68,68,0.45)" if high_cnt > 0 else "rgba(56,189,248,0.40)"
    return (
        f'<section class="card" id="breaking-catalysts-strip" style="margin-bottom:12px;padding:12px 14px;border-color:{bd_col};">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:6px;">'
        f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">'
        f'<strong>⚡ 近 24H 影響幣價突發消息雷達（BTC / ETH / 全市場 6 大催化）</strong>'
        f'<span class="badge {"badge-red" if high_cnt > 0 else "badge-blue"}" style="font-size:0.67rem;">{len(radar.breaking_24h)} 則（高衝擊 {high_cnt}）</span>'
        f'</div>'
        f'<button type="button" class="btn" onclick="switchTab(\'catalysts\', true)">查看完整催化雷達 ›</button>'
        f'</div>'
        f'{"".join(rows_html)}'
        f'</section>'
    )


def render_coin_catalysts_section_html(
    radar: Optional[CoinCatalystRadarSnapshot],
    active_directions: Optional[Dict[str, str]] = None,
) -> str:
    """Dedicated dashboard tab panel showing all 11 crypto coins' catalyst & tokenomics radar."""
    if radar is None or not radar.profiles:
        return (
            '<div class="card"><div class="muted">'
            '個別幣催化劑雷達暫無資料，將於下次排程自動抓取（回購 / 銷毀 / 解鎖 / 升級 / ETF / 風險事件）。'
            '</div></div>'
        )

    act_dirs = active_directions or {}
    src_zh = "即時 RSS" if radar.source == "live" else ("本機快取" if radar.source == "cache" else "備援基準")
    fetched_tw = radar.fetched_at_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")

    conflict_alerts: List[str] = []
    cards_data: List[Tuple[int, str, CoinCatalystProfile, Optional[CoinCatalystItem]]] = []
    for sym, prof in radar.profiles.items():
        sig_d = act_dirs.get(sym, "")
        c_it = _find_catalyst_conflict(prof, sig_d)
        if c_it is not None:
            d_zh = "做空" if sig_d == "SHORT" else "做多"
            cv_lbl, _ = _catalyst_verdict_badge(c_it.impact, c_it.severity)
            c_disp = c_it.title_zh or c_it.title
            conflict_alerts.append(
                f'<b>{html.escape(sym)}</b>（{d_zh} vs {html.escape(cv_lbl)} {html.escape(c_it.category_zh)}：{html.escape(c_disp[:52])}）'
            )
        rank = 0 if c_it is not None else (1 if prof.has_urgent_72h else (2 if prof.items else 3))
        cards_data.append((rank, sym, prof, c_it))

    cards_data.sort(key=lambda x: (x[0], -(len(x[2].items)), x[1]))

    alert_strip = ""
    if conflict_alerts:
        alert_strip = (
            f'<div class="callout callout-danger" style="margin-bottom:12px;">'
            f'⚠️ <strong>偵測到持倉／新訊號反向催化衝突：</strong>{" ｜ ".join(conflict_alerts)}'
            f'</div>'
        )
    elif radar.urgent_count > 0:
        alert_strip = (
            f'<div class="callout callout-hold" style="margin-bottom:12px;">'
            f'🔥 <strong>近 72 小時內共有 {radar.urgent_count} 檔加密貨幣出現高關注催化事件</strong>（僅供人工複核與倉位風險提醒，不破壞純量化回測一致性）。'
            f'</div>'
        )

    cards_html: List[str] = []
    for _, sym, prof, c_it in cards_data:
        sig_d = act_dirs.get(sym, "")
        sig_pill = ""
        if sig_d == "LONG":
            sig_pill = '<span class="badge badge-green" style="font-size:0.65rem;padding:1px 6px;">訊號：做多</span>'
        elif sig_d == "SHORT":
            sig_pill = '<span class="badge badge-red" style="font-size:0.65rem;padding:1px 6px;">訊號：做空</span>'

        conflict_box = ""
        if c_it is not None:
            d_zh = "做空" if sig_d == "SHORT" else "做多"
            cv_lbl, _ = _catalyst_verdict_badge(c_it.impact, c_it.severity)
            conflict_box = (
                f'<div class="cat-warn" style="margin-bottom:6px;">'
                f'⚠️ <b>反向催化警示（{html.escape(cv_lbl)}）</b>：{html.escape(sym)} 目前為<b>{d_zh}</b>，'
                f'但近期有「{html.escape(c_it.category_zh)}」訊號！</div>'
            )

        if prof.items:
            li_parts = []
            for it in prof.items:
                v_lbl, v_cls = _catalyst_verdict_badge(it.impact, it.severity)
                urg = '<span class="badge badge-amber" style="font-size:0.60rem;padding:1px 4px;">72H</span> ' if it.age_hours <= 72.0 else ""
                url_esc = html.escape(it.url, quote=True)
                disp_t = it.title_zh or it.title
                t_esc = html.escape(disp_t)
                en_tip = html.escape(it.title, quote=True)
                link_t = f'<a href="{url_esc}" target="_blank" rel="noopener noreferrer" class="cat-link" title="{en_tip}">{t_esc}</a>' if it.url else f'<span title="{en_tip}">{t_esc}</span>'
                orig_line = (
                    f'<div class="muted" style="font-size:0.68rem;margin-top:2px;line-height:1.3;">原文：{html.escape(it.title)}</div>'
                    if (it.title_zh and it.title_zh.strip() != it.title.strip())
                    else ""
                )
                li_parts.append(
                    f'<div class="cat-item">'
                    f'<div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:2px;">'
                    f'<span class="badge {v_cls}" style="font-size:0.62rem;padding:1px 6px;">{html.escape(v_lbl)}</span>'
                    f'<span class="badge badge-slate" style="font-size:0.62rem;padding:1px 5px;">{html.escape(it.category_zh)}</span>'
                    f'{urg}<span class="muted" style="font-size:0.69rem;">{html.escape(it.published_tw_str)} · {html.escape(it.source)}</span>'
                    f'</div>'
                    f'<div style="font-size:0.80rem;font-weight:600;line-height:1.45;">{link_t}</div>'
                    f'{orig_line}'
                    f'</div>'
                )
            items_html = "".join(li_parts)
        else:
            items_html = '<div class="muted" style="font-size:0.77rem;padding:6px 0;">近 14 日無符合關鍵字（回購／銷毀／解鎖／升級／ETF／安全事件）的焦點新聞。</div>'

        card_border = "border-color:rgba(245,158,11,0.55);" if c_it is not None else ("border-color:rgba(56,189,248,0.38);" if prof.has_urgent_72h else "")
        cards_html.append(f"""
        <div class="card" style="{card_border}">
          <div class="card-top" style="margin-bottom:6px;flex-wrap:wrap;gap:6px;">
            <div>
              <strong style="font-size:0.96rem;">{html.escape(sym)}</strong>
              <span class="muted" style="font-size:0.76rem;margin-left:4px;">{html.escape(prof.name_zh)}</span>
              {sig_pill}
            </div>
            <span class="badge {prof.net_bias_cls}" style="font-size:0.69rem;padding:2px 7px;">{html.escape(prof.net_bias_zh)}</span>
          </div>
          {conflict_box}
          <div class="cat-memo-box">📌 <b>代幣經濟基準：</b>{html.escape(prof.tokenomics_note_zh)}</div>
          <div style="margin-top:6px;">{items_html}</div>
        </div>
        """)

    return f"""
    <div class="sec-head">
      <div>
        <h2>⚡ 幣價突發消息與 6 大催化雷達（協議共識 / ETF 籌碼 / 巨鯨拋壓 / 監管 / 清算 / 地緣）</h2>
        <div class="muted">聚焦 {len(radar.profiles)} 大核心標的（BTC / ETH / 全市場）｜資料來源：{html.escape(src_zh)}（一級官方：Delving Bitcoin / GitHub BIPs / EthBlog / EthMagicians / SEC・Fed 官網 ＋ Google News / Cointelegraph / Decrypt）｜更新：{html.escape(fetched_tw)}</div>
      </div>
    </div>
    <div class="kpi-row">
      <div class="kpi"><div class="k-lbl">監控面向</div><div class="k-val cyan">{len(radar.profiles)}</div></div>
      <div class="kpi"><div class="k-lbl">近 24H 突發焦點</div><div class="k-val {'neu' if radar.breaking_24h else ''}">{len(radar.breaking_24h)}</div></div>
      <div class="kpi"><div class="k-lbl">14日命中催化快訊</div><div class="k-val">{radar.total_hits}</div></div>
      <div class="kpi"><div class="k-lbl">反向催化衝突警示</div><div class="k-val {'neg' if conflict_alerts else 'pos'}">{len(conflict_alerts)}</div></div>
    </div>
    {alert_strip}
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:12px;">
      {''.join(cards_html)}
    </div>
    """


# ==============================================================================
# 9. Tier-2 Real-Time Price / Volume / Box-Breach / OKX OI Shock Detector
# ==============================================================================

@dataclass(frozen=True)
class SymbolDerivativesTelemetry:
    symbol: str
    price: float
    ret_15m_pct: float
    ret_1h_pct: float
    vol_ratio_15m: float
    oi_usd: Optional[float]
    oi_chg_15m_pct: Optional[float]
    oi_chg_1h_pct: Optional[float]
    funding_pct: Optional[float]
    long_short_ratio: Optional[float]
    flow_label_zh: str
    flow_cls: str


@dataclass(frozen=True)
class MarketShockAlert:
    shock_id: str
    symbol: str
    kind: str            # "BOX_BREACH" | "PRICE_VOL_SHOCK" | "OI_SQUEEZE" | "FUNDING_EXTREME"
    direction: str       # "UP" | "DN"
    verdict_zh: str
    verdict_cls: str
    title_zh: str
    detail_zh: str


@dataclass(frozen=True)
class MarketShockSnapshot:
    fetched_at_utc: datetime
    telemetry: Dict[str, SymbolDerivativesTelemetry]
    alerts: List[MarketShockAlert]


def _okx_get_json_with_fallback(
    sess: requests.Session,
    path: str,
    params: Dict[str, Any],
    okx_base_urls: Sequence[str],
    timeout: int = 6,
) -> Optional[Dict[str, Any]]:
    for host in okx_base_urls:
        try:
            url = host.rstrip("/") + path
            r = sess.get(url, params=params, timeout=timeout, headers={"User-Agent": "MacroQuantBot/3.0"})
            if r.status_code == 200:
                j = r.json()
                if isinstance(j, dict) and str(j.get("code", "")) == "0":
                    return j
        except Exception:
            continue
    return None


def _parse_break_time_age_min(time_tw_str: str, now_utc: datetime) -> Optional[float]:
    m = re.match(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})", str(time_tw_str or "").strip())
    if not m:
        return None
    try:
        dt_tw = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=TW_TZ)
        return (now_utc - dt_tw.astimezone(UTC_TZ)).total_seconds() / 60.0
    except Exception:
        return None


def detect_market_microstructure_shocks(
    session: Optional[requests.Session],
    btc_15m: pd.DataFrame,
    eth_15m: pd.DataFrame,
    btc_snap: Any,
    eth_snap: Any,
    now_utc: datetime,
    okx_base_urls: Sequence[str] = ("https://www.okx.com", "https://aws.okx.com"),
) -> MarketShockSnapshot:
    """
    Zero-news-lag Tier-2 physical market-microstructure detector using Binance Spot 15m
    + OKX public derivatives APIs (5m OI, funding rate, long/short account ratio).
    """
    syms = (("BTC", btc_15m, btc_snap), ("ETH", eth_15m, eth_snap))
    raw_okx: Dict[str, Dict[str, Any]] = {"BTC": {}, "ETH": {}}

    def _fetch_one(sym: str, field_name: str, path: str, params: Dict[str, Any]) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        sess_loc = requests.Session() if session is None else session
        return sym, field_name, _okx_get_json_with_fallback(sess_loc, path, params, okx_base_urls, timeout=6)

    jobs: List[Tuple[str, str, str, Dict[str, Any]]] = []
    for sym, _, _ in syms:
        jobs.append((sym, "oi", "/api/v5/rubik/stat/contracts/open-interest-volume", {"ccy": sym, "period": "5m"}))
        jobs.append((sym, "funding", "/api/v5/public/funding-rate", {"instId": f"{sym}-USDT-SWAP"}))
        jobs.append((sym, "lsr", "/api/v5/rubik/stat/contracts/long-short-account-ratio", {"ccy": sym, "period": "5m"}))

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_fetch_one, s, fn, p, pm) for s, fn, p, pm in jobs]
        for fut in concurrent.futures.as_completed(futs):
            s, fn, data = fut.result()
            if data is not None:
                raw_okx[s][fn] = data

    telemetry: Dict[str, SymbolDerivativesTelemetry] = {}
    alerts: List[MarketShockAlert] = []
    hour_bucket = now_utc.strftime("%Y%m%d_%H")

    for sym, df15, snap in syms:
        live_px = float(getattr(snap, "live_price", 0.0) or 0.0)
        ret_15m_pct = 0.0
        ret_1h_pct = 0.0
        vol_ratio_15m = 1.0
        if df15 is not None and len(df15) >= 1:
            o_arr = df15["open"].to_numpy(dtype=np.float64)
            c_arr = df15["close"].to_numpy(dtype=np.float64)
            v_arr = df15["volume"].to_numpy(dtype=np.float64)
            if live_px <= 0.0:
                live_px = float(c_arr[-1])
            ret_settled = (float(c_arr[-1]) - float(o_arr[-1])) / max(float(o_arr[-1]), 1e-9) * 100.0
            ret_live = (live_px - float(c_arr[-1])) / max(float(c_arr[-1]), 1e-9) * 100.0
            ret_15m_pct = ret_live if abs(ret_live) > abs(ret_settled) else ret_settled
            if len(c_arr) >= 5:
                ret_1h_pct = (live_px - float(c_arr[-5])) / max(float(c_arr[-5]), 1e-9) * 100.0
            if len(v_arr) >= 21:
                avg_v = float(np.mean(v_arr[-21:-1]))
                if avg_v > 0.0:
                    vol_ratio_15m = float(v_arr[-1]) / avg_v

        # Parse OKX OI (sort ascending by timestamp since OKX returns newest-first)
        oi_usd: Optional[float] = None
        oi_chg_15m_pct: Optional[float] = None
        oi_chg_1h_pct: Optional[float] = None
        oi_j = raw_okx[sym].get("oi")
        if oi_j and isinstance(oi_j.get("data"), list):
            pts: List[Tuple[int, float]] = []
            for row in oi_j["data"]:
                if isinstance(row, list) and len(row) >= 2:
                    try:
                        pts.append((int(row[0]), float(row[1])))
                    except Exception:
                        continue
            pts.sort(key=lambda x: x[0])
            if pts:
                oi_usd = pts[-1][1]
                if len(pts) >= 4 and pts[-4][1] > 0.0:
                    oi_chg_15m_pct = (oi_usd - pts[-4][1]) / pts[-4][1] * 100.0
                if len(pts) >= 13 and pts[-13][1] > 0.0:
                    oi_chg_1h_pct = (oi_usd - pts[-13][1]) / pts[-13][1] * 100.0

        funding_pct: Optional[float] = None
        f_j = raw_okx[sym].get("funding")
        if f_j and isinstance(f_j.get("data"), list) and f_j["data"]:
            try:
                funding_pct = float(f_j["data"][0]["fundingRate"]) * 100.0
            except Exception:
                funding_pct = None

        lsr: Optional[float] = None
        l_j = raw_okx[sym].get("lsr")
        if l_j and isinstance(l_j.get("data"), list):
            l_pts: List[Tuple[int, float]] = []
            for row in l_j["data"]:
                if isinstance(row, list) and len(row) >= 2:
                    try:
                        l_pts.append((int(row[0]), float(row[1])))
                    except Exception:
                        continue
            if l_pts:
                l_pts.sort(key=lambda x: x[0])
                lsr = l_pts[-1][1]

        # Physical flow / OI attribution
        flow_label_zh, flow_cls = "⚖️ 盤口資金平穩", "badge-slate"
        if oi_chg_1h_pct is not None and ret_1h_pct >= 0.8 and oi_chg_1h_pct <= -1.2:
            flow_label_zh, flow_cls = "⚡ 空單軋空爆倉", "badge-green"
        elif oi_chg_1h_pct is not None and ret_1h_pct >= 0.8 and oi_chg_1h_pct >= 1.5:
            flow_label_zh, flow_cls = "🐋 大資金突襲建多", "badge-green"
        elif oi_chg_1h_pct is not None and ret_1h_pct <= -0.8 and oi_chg_1h_pct <= -1.2:
            flow_label_zh, flow_cls = "💥 多單連鎖清算", "badge-red"
        elif oi_chg_1h_pct is not None and ret_1h_pct <= -0.8 and oi_chg_1h_pct >= 1.5:
            flow_label_zh, flow_cls = "🐻 主力突襲開空", "badge-red"
        elif funding_pct is not None and funding_pct >= 0.05:
            flow_label_zh, flow_cls = "⚠️ 資金費率過熱（多頭擁擠）", "badge-amber"
        elif funding_pct is not None and funding_pct <= -0.03:
            flow_label_zh, flow_cls = "⚡ 負費率（空頭擁擠易軋空）", "badge-cyan"

        telemetry[sym] = SymbolDerivativesTelemetry(
            symbol=sym,
            price=live_px,
            ret_15m_pct=ret_15m_pct,
            ret_1h_pct=ret_1h_pct,
            vol_ratio_15m=vol_ratio_15m,
            oi_usd=oi_usd,
            oi_chg_15m_pct=oi_chg_15m_pct,
            oi_chg_1h_pct=oi_chg_1h_pct,
            funding_pct=funding_pct,
            long_short_ratio=lsr,
            flow_label_zh=flow_label_zh,
            flow_cls=flow_cls,
        )

        # Rule 1: BTC Box Breach (live threshold breach OR fresh 4H invalidation <= 65 min ago)
        if sym == "BTC" and snap is not None:
            b_act = bool(getattr(snap, "box_active", False))
            b_hi = getattr(snap, "box_hi", None)
            b_lo = getattr(snap, "box_lo", None)
            b_id = int(getattr(snap, "box_id", -1))
            if b_act and b_hi and live_px > float(b_hi) * 1.008:
                alerts.append(MarketShockAlert(
                    shock_id=f"SHOCK_BTC_BOX_BREACH_UP_{hour_bucket}",
                    symbol="BTC", kind="BOX_BREACH", direction="UP",
                    verdict_zh="⚡ 破箱向上", verdict_cls="badge-green",
                    title_zh=f"BTC 盤中衝破 Box #{b_id} 箱頂門檻（現價 ${live_px:,.1f} > ${float(b_hi)*1.008:,.1f}）",
                    detail_zh=f"15m {ret_15m_pct:+.2f}% / 1H {ret_1h_pct:+.2f}% / 量能 {vol_ratio_15m:.1f}x｜{flow_label_zh}",
                ))
            elif b_act and b_lo and live_px < float(b_lo) * 0.992:
                alerts.append(MarketShockAlert(
                    shock_id=f"SHOCK_BTC_BOX_BREACH_DN_{hour_bucket}",
                    symbol="BTC", kind="BOX_BREACH", direction="DN",
                    verdict_zh="⚡ 破箱向下", verdict_cls="badge-red",
                    title_zh=f"BTC 盤中跌破 Box #{b_id} 箱底門檻（現價 ${live_px:,.1f} < ${float(b_lo)*0.992:,.1f}）",
                    detail_zh=f"15m {ret_15m_pct:+.2f}% / 1H {ret_1h_pct:+.2f}% / 量能 {vol_ratio_15m:.1f}x｜{flow_label_zh}",
                ))
            else:
                ib_dir = str(getattr(snap, "intraday_break_dir", "") or "")
                ib_tw = str(getattr(snap, "intraday_break_time_tw", "") or "")
                ib_age = _parse_break_time_age_min(ib_tw, now_utc)
                if ib_dir in ("UP", "DN") and ib_age is not None and 0.0 <= ib_age <= 65.0:
                    ib_id = int(getattr(snap, "intraday_break_box_id", -1))
                    ib_px = float(getattr(snap, "intraday_break_price", 0.0) or 0.0)
                    alerts.append(MarketShockAlert(
                        shock_id=f"SHOCK_BTC_BOX_BREACH_{ib_dir}_{ib_id}",
                        symbol="BTC", kind="BOX_BREACH", direction=ib_dir,
                        verdict_zh="⚡ 破箱向上" if ib_dir == "UP" else "⚡ 破箱向下",
                        verdict_cls="badge-green" if ib_dir == "UP" else "badge-red",
                        title_zh=f"BTC 舊箱體 Box #{ib_id} 剛於 4H 收盤{'向上突破' if ib_dir=='UP' else '向下跌破'}作廢（${ib_px:,.1f}）",
                        detail_zh=f"1H {ret_1h_pct:+.2f}% / 量能 {vol_ratio_15m:.1f}x｜{flow_label_zh}",
                    ))

        # Rule 2: 15m/1H Price + Volume Shock
        p15_thr = 1.5 if sym == "BTC" else 2.0
        p1h_thr = 2.5 if sym == "BTC" else 3.2
        pv_triggered = abs(ret_15m_pct) >= p15_thr or (abs(ret_1h_pct) >= p1h_thr and vol_ratio_15m >= 2.5)
        if pv_triggered:
            dir_s = "UP" if (ret_15m_pct if abs(ret_15m_pct) >= p15_thr else ret_1h_pct) >= 0 else "DN"
            oi_txt = f"OI 1H {oi_chg_1h_pct:+.2f}%" if oi_chg_1h_pct is not None else "OI 暫缺"
            alerts.append(MarketShockAlert(
                shock_id=f"SHOCK_{sym}_PRICE_VOL_SHOCK_{dir_s}_{hour_bucket}",
                symbol=sym, kind="PRICE_VOL_SHOCK", direction=dir_s,
                verdict_zh="🟢 急漲異動" if dir_s == "UP" else "🔴 急殺異動",
                verdict_cls="badge-green" if dir_s == "UP" else "badge-red",
                title_zh=f"{sym} 盤中急{'漲' if dir_s=='UP' else '殺'}（15m {ret_15m_pct:+.2f}%｜1H {ret_1h_pct:+.2f}%｜量 {vol_ratio_15m:.1f}x）",
                detail_zh=f"{oi_txt}｜{flow_label_zh}（不等媒體出稿即時偵測）",
            ))
        # Rule 3: Pure OI Squeeze / Big Build
        elif oi_chg_1h_pct is not None and abs(oi_chg_1h_pct) >= 3.5 and abs(ret_1h_pct) >= 1.0:
            dir_s = "UP" if ret_1h_pct >= 0 else "DN"
            alerts.append(MarketShockAlert(
                shock_id=f"SHOCK_{sym}_OI_SQUEEZE_{dir_s}_{hour_bucket}",
                symbol=sym, kind="OI_SQUEEZE", direction=dir_s,
                verdict_zh="🟢 籌碼劇變" if dir_s == "UP" else "🔴 籌碼劇變",
                verdict_cls="badge-green" if dir_s == "UP" else "badge-red",
                title_zh=f"{sym} OKX 合約未平倉量 1H 驟變 {oi_chg_1h_pct:+.2f}%（價格 {ret_1h_pct:+.2f}%）",
                detail_zh=f"{flow_label_zh}｜量能 {vol_ratio_15m:.1f}x",
            ))

    logger.info(
        "Tier-2 Microstructure Radar: BTC(15m=%+.2f%% OI1H=%s) ETH(15m=%+.2f%% OI1H=%s) alerts=%d",
        telemetry["BTC"].ret_15m_pct,
        f"{telemetry['BTC'].oi_chg_1h_pct:+.2f}%" if telemetry["BTC"].oi_chg_1h_pct is not None else "n/a",
        telemetry["ETH"].ret_15m_pct,
        f"{telemetry['ETH'].oi_chg_1h_pct:+.2f}%" if telemetry["ETH"].oi_chg_1h_pct is not None else "n/a",
        len(alerts),
    )
    return MarketShockSnapshot(fetched_at_utc=now_utc, telemetry=telemetry, alerts=alerts)


def render_market_microstructure_strip_html(shock_snap: Optional[MarketShockSnapshot]) -> str:
    """Compact real-time Tier-2 price/volume/OKX-OI telemetry strip & zero-lag shock banner."""
    if shock_snap is None or not shock_snap.telemetry:
        return ""

    pills_html: List[str] = []
    for sym in ("BTC", "ETH"):
        t = shock_snap.telemetry.get(sym)
        if t is None:
            continue
        r15_cls = "pos" if t.ret_15m_pct > 0 else ("neg" if t.ret_15m_pct < 0 else "muted")
        r1h_cls = "pos" if t.ret_1h_pct > 0 else ("neg" if t.ret_1h_pct < 0 else "muted")
        oi_s = f"{t.oi_chg_1h_pct:+.2f}%" if t.oi_chg_1h_pct is not None else "—"
        oi_b_s = f" (${t.oi_usd/1e9:.2f}B)" if (t.oi_usd is not None and t.oi_usd > 0) else ""
        fd_s = f"{t.funding_pct:+.4f}%" if t.funding_pct is not None else "—"
        lsr_s = f"{t.long_short_ratio:.2f}" if t.long_short_ratio is not None else "—"
        pills_html.append(
            f'<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:6px 9px;'
            f'border-radius:8px;background:rgba(15,23,42,0.75);border:1px solid rgba(148,163,184,0.20);font-size:0.74rem;flex:1;min-width:250px;">'
            f'<strong>{"₿" if sym=="BTC" else "Ξ"} {sym}</strong>'
            f'<span>15m <b class="{r15_cls}">{t.ret_15m_pct:+.2f}%</b></span>'
            f'<span>1H <b class="{r1h_cls}">{t.ret_1h_pct:+.2f}%</b></span>'
            f'<span>量 <b>{t.vol_ratio_15m:.1f}x</b></span>'
            f'<span>OI(1H) <b>{oi_s}</b><span class="muted">{oi_b_s}</span></span>'
            f'<span>費率 <b>{fd_s}</b></span>'
            f'<span>多空比 <b>{lsr_s}</b></span>'
            f'<span class="badge {t.flow_cls}" style="font-size:0.62rem;padding:1px 6px;">{html.escape(t.flow_label_zh)}</span>'
            f'</div>'
        )

    alert_rows = "".join(
        f'<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:6px 8px;margin-top:6px;'
        f'border-radius:8px;background:rgba(239,68,68,0.12);border:1px solid rgba(239,68,68,0.40);font-size:0.79rem;">'
        f'<span class="badge {a.verdict_cls}" style="font-size:0.64rem;padding:1px 6px;">{html.escape(a.verdict_zh)}</span>'
        f'<strong>{html.escape(a.title_zh)}</strong>'
        f'<span class="muted" style="font-size:0.72rem;">{html.escape(a.detail_zh)}</span>'
        f'</div>'
        for a in shock_snap.alerts
    )

    bd_col = "rgba(239,68,68,0.55)" if shock_snap.alerts else "rgba(56,189,248,0.32)"
    head_badge = (
        f'<span class="badge badge-red" style="font-size:0.66rem;">🚨 {len(shock_snap.alerts)} 則盤中異動</span>'
        if shock_snap.alerts
        else '<span class="badge badge-green" style="font-size:0.66rem;">✅ 盤口正常</span>'
    )
    return (
        f'<section class="card" id="microstructure-shock-strip" style="margin-bottom:12px;padding:10px 14px;border-color:{bd_col};">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px;">'
        f'<strong style="font-size:0.84rem;">📡 二級即時資金指紋（幣安 15m 價量 ＋ OKX 5m OI / 費率 / 多空比・0 延遲不等新聞）</strong>'
        f'{head_badge}'
        f'</div>'
        f'<div style="display:flex;flex-wrap:wrap;gap:8px;">{"".join(pills_html)}</div>'
        f'{alert_rows}'
        f'</section>'
    )



