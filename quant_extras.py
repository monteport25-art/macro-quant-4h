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
import html
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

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
        re.compile(r"FOMC Press Conference|Fed Chair Powell|Powell Speaks", re.I),
        "聯準會主席鮑爾記者會／談話",
        "fed", "NEUTRAL",
        "聯準會主席親自說明對未來通膨、就業與升降息路徑的最新態度，市場往往在問答環節出現反轉。",
        "談話強調「通膨受控、關注就業」偏鴿利多；若強調「不急於降息、通膨黏著」則美債殖利率彈升、壓抑風險資產。",
    ),
    (
        re.compile(r"FOMC Minutes|Meeting Minutes", re.I),
        "聯準會 FOMC 會議紀要公布",
        "fed", "NEUTRAL",
        "揭露三週前利率決策會議內部委員們的多空辯論細節與政策傾向。",
        "若紀要顯示多數委員支持放寬貨幣政策，利好科技股與幣圈；若內部擔憂通膨反彈則短線偏鷹。",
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


def _compute_macro_verdict(
    actual_str: str,
    forecast_str: str,
    previous_str: str,
    polarity: str,
    event_utc: datetime,
    now_utc: datetime,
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

    diff = act_v - ref_v
    tol = max(0.02, abs(ref_v) * 0.015)
    if abs(diff) <= tol:
        return (f"⚖️ 符合{ref_lbl}", "badge-amber")

    if polarity == "INFLATION":
        if diff > 0:
            return (f"⚠️ 高於{ref_lbl}（通膨偏熱・短空風險資產）", "badge-red")
        return (f"✅ 低於{ref_lbl}（通膨降溫・偏鴿利多）", "badge-green")
    if polarity == "UNEMP":
        if diff > 0:
            return (f"📉 高於{ref_lbl}（就業降溫・寬鬆預期升）", "badge-amber")
        return (f"📈 低於{ref_lbl}（就業強勁・偏鷹穩健）", "badge-blue")
    if polarity == "RATE":
        if diff > 0:
            return (f"⚠️ 高於{ref_lbl}（偏鷹緊縮）", "badge-red")
        return (f"✅ 低於{ref_lbl}（偏鴿寬鬆）", "badge-green")
    if polarity == "GROWTH":
        if act_v < 0 <= ref_v:
            return (f"🚨 意外轉負（衰退警戒・避險升溫）", "badge-red")
        if diff > 0:
            return (f"📈 優於{ref_lbl}（景氣韌性強）", "badge-green")
        return (f"📉 低於{ref_lbl}（景氣放緩）", "badge-amber")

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
                is_kw = bool(high_risk_pattern.search(f"{title_en} {ind_en}"))
                if raw_imp < 0 and not is_kw:
                    continue
                date_s = str(row.get("date") or "")
                try:
                    ev_utc = datetime.fromisoformat(date_s.replace("Z", "+00:00")).astimezone(UTC_TZ)
                except Exception:
                    continue

                t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, ind_en)
                # Keep only recognized meaningful indicators or high-importance events (filters out obscure 3m/6m bill auctions)
                if raw_imp == 0 and t_zh.startswith("美國經濟指標：") and not is_kw:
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
                v_zh, v_cls = _compute_macro_verdict(act_s, fc_s, prev_s, pol, ev_utc, now_utc)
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
                if not (is_high or is_med or is_kw):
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
                    if is_high:
                        ex.triggers_blackout = True
                        ex.importance = 3
                    continue

                is_red = is_high or (is_kw and impact.lower() != "low")
                prev_s = str(item.get("previous") or "").strip()
                fc_s = str(item.get("forecast") or "").strip()
                v_zh, v_cls = _compute_macro_verdict("", fc_s, prev_s, pol, ev_utc, now_utc)
                seen_buckets[bkey] = CalendarItem(
                    event_id=f"FF_{int(ev_utc.timestamp())}_{len(seen_buckets)}",
                    event_utc=ev_utc,
                    category=cat,
                    importance=3 if is_red else 2,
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
                        if is_red else "重要觀察數據：留意短線美元與美債殖利率波動。"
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
    return "中性震盪（雙向）"


def strategy_zh_name(strategy: str) -> str:
    if strategy == "A_Donchian":
        return "唐奇安突破(20)"
    if strategy == "B_RightPullback":
        return "右側均線回踩(21)"
    if strategy == "C_VolSqueeze":
        return "低波布林壓縮起爆"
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
    if "EARNINGS_BLACKOUT" in reason:
        return "🏢 個股財報防跳空熔斷中（財報前 12H ～ 後 4H 暫停開新多單）"
    if "WEEKEND_LOW_LIQ" in reason:
        return "🏛️ 週末美股休市低流動性保護（暫停開新單，既有持倉止損照常運作）"
    if "VIX_EXTREME_PANIC" in reason:
        return "🚨 華爾街 VIX 恐慌指數飆破 28，暫停美股現貨追多"
    if "SPOT_LONG_ONLY_NO_SHORT" in reason:
        return "💵 現貨僅做多保護（目前為空頭跌破訊號，現貨空手抱 USDT 避險）"
    if "INTRADAY_SL_SETTLED" in reason:
        return "🛡️ 盤中已觸發移動止損自動結算，等待下一根 4H 收盤重新評估"
    if "STALE_4H_BAR_PATROL_ONLY" in reason:
        return "⏱️ 已過 4H 收盤 45 分鐘開倉時效窗（每小時巡檢僅負責止損，不追舊價補單）"
    if "INTRABAR_SL_ALREADY_BREACHED" in reason:
        return "🛡️ 盤中價格已跌破初始止損位，系統自動取消失效訊號不追單"
    if "MAX_SAME_DIR_CAP" in reason:
        return "⚖️ 同方向持倉已達風控上限，優先保留最高信心分數標的"
    if "MAX_PORTFOLIO_LEVERAGE_CAP" in reason:
        return "💵 帳戶可用本金／總槓桿已達風控上限，暫停新增部位"
    if "EVENT_BLACKOUT" in reason:
        return "🚨 重大美元經濟數據熔斷期（前 2H ～ 後 1H），暫停開新單"
    if "NO_ENTRY_TRIGGER" in reason:
        return "⏸️ 尚未出現突破或回踩確認訊號，空手耐心等待"
    if "FUNDING_CROWDED_LONG" in reason:
        return "🔥 多方資金費率過熱擁擠（≥+0.05%/8H），防追高暫不進場做多"
    if "FUNDING_CROWDED_SHORT" in reason:
        return "❄️ 空方資金費率過度擁擠（≤-0.03%/8H），防軋空暫不進場做空"
    if "MACRO_RISK_OFF_NO_LONG" in reason:
        return "🛡️ 華爾街總經處於「避險防禦期」，自動攔截做多訊號保護本金"
    if "MACRO_RISK_ON_NO_SHORT" in reason:
        return "🚀 華爾街總經處於「風險開啟期」，自動攔截逆勢做空訊號"
    if "DYNAMIC_CLIMAX_TP2" in reason or "INTRADAY_DYNAMIC_CLIMAX_TP2" in reason:
        return "🎯 觸發動態極值高潮止盈（100% 限價全平落袋）"
    if "CHANDELIER_2.5ATR_TRAIL_STOP" in reason or "DYNAMIC_TRAIL_STOP" in reason:
        return "觸發動態追蹤止損自動結算"
    if "CHANDELIER_2.5ATR_CLOSE_BREACH" in reason or "DYNAMIC_CLOSE_BREACH" in reason:
        return "4H 收盤跌破／突破最新動態追蹤止損線自動結算"
    if "INTRADAY_2.5ATR_TRAIL_STOP" in reason or "INTRADAY_DYNAMIC_TRAIL_STOP" in reason:
        return "盤中每小時巡檢觸及動態移動止損即時結算"
    if "A_Donchian_LONG" in reason:
        return "突破前 20 根高點且站上 EMA100 長期均線（順勢做多）"
    if "A_Donchian_SHORT" in reason:
        return "跌破前 20 根低點且低於 EMA100 長期均線（順勢做空）"
    if "B_RightPullback_LONG" in reason:
        return "多頭回踩 EMA21 支撐不破並收陽線確認轉強（右側做多）"
    if "B_RightPullback_SHORT" in reason:
        return "空頭反彈觸及 EMA21 壓力不過並收陰線確認轉弱（右側做空）"
    if "C_VolSqueeze_LONG" in reason:
        return "布林通道極度壓縮蓄力後放量向上突破上軌（起爆做多）"
    if "C_VolSqueeze_SHORT" in reason:
        return "布林通道極度壓縮蓄力後向下跌破下軌（起爆做空）"
    return reason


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


def render_interactive_calendar_html(calendar_items: List[CalendarItem], now_utc: datetime) -> str:
    """
    Render the Interactive Monthly & Daily Financial / Earnings / Derivatives Calendar tab,
    complete with Actual / Forecast / Previous / Verdict and collapsible "資訊的資訊" explanations.
    """
    today_tw_str = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d")
    payload = []
    for it in calendar_items:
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
        })

    cal_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    # Highlight next upcoming red-flag / earnings cards for the 72h top strip
    upcoming_focus = [
        x for x in calendar_items
        if now_utc - timedelta(hours=2) <= x.event_utc <= now_utc + timedelta(days=7)
        and (x.importance >= 3 or x.category in ("fed", "earnings", "market"))
    ][:4]

    focus_cards_html = []
    for uf in upcoming_focus:
        cat_badge = {
            "fed": '<span class="badge badge-red">🏦 聯準會決策</span>',
            "macro": '<span class="badge badge-amber">🇺🇸 重磅總經</span>',
            "earnings": f'<span class="badge badge-cyan">🏢 美股財報 · {html.escape(uf.related_symbol)}</span>',
            "market": '<span class="badge badge-slate">⚡ 結算／休市</span>',
        }.get(uf.category, '<span class="badge badge-slate">財經事件</span>')
        bo_badge = ' <span class="badge badge-red">自動鎖倉保護</span>' if uf.triggers_blackout else ""
        focus_cards_html.append(f"""
        <div class="card" style="padding:11px 13px;cursor:pointer;" onclick="selectCalendarDate('{uf.date_tw_str}')">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px;">
            <div>{cat_badge}{bo_badge}</div>
            <span class="cyan" style="font-size:0.76rem;font-weight:700;">{html.escape(uf.datetime_tw_str)}</span>
          </div>
          <div style="font-weight:800;font-size:0.93rem;margin-bottom:4px;">{html.escape(uf.title_zh)}</div>
          <div class="muted" style="font-size:0.74rem;">前值 <b>{html.escape(uf.previous_str)}</b> ｜ 預期 <b>{html.escape(uf.forecast_str)}</b> ｜ 公布 <b class="cyan">{html.escape(uf.actual_str)}</b></div>
        </div>
        """)

    focus_strip = (
        f'<div style="margin-bottom:12px;"><div class="muted" style="margin-bottom:6px;">🔥 <b>近 7 日最關鍵市場大事速覽（點擊卡片直接跳至當日詳情）：</b></div>'
        f'<div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr));">{"".join(focus_cards_html)}</div></div>'
        if focus_cards_html else ""
    )

    return f"""
    <div class="sec-head">
      <div>
        <h2>📅 互動式每日財經、聯準會、美股財報與交割日曆（全台灣時間 UTC+8）</h2>
        <div class="muted">點擊月曆任一日期即可檢視當日「前值・市場預期・實際公布值・多空影響判讀」與白話指標百科</div>
      </div>
      <div class="filter-btns">
        <button class="btn active" id="cal-flt-ALL" onclick="setCalendarFilter('ALL')">全部事件</button>
        <button class="btn" id="cal-flt-HIGH" onclick="setCalendarFilter('HIGH')">🔴 重磅與鎖倉熔斷</button>
        <button class="btn" id="cal-flt-EARN" onclick="setCalendarFilter('EARN')">🏢 美股科技財報</button>
        <button class="btn" id="cal-flt-MKT" onclick="setCalendarFilter('MKT')">⚡ 期權交割／休市</button>
        <button class="btn" id="cal-flt-DONE" onclick="setCalendarFilter('DONE')">✅ 已公布看結果</button>
      </div>
    </div>

    <details class="guide-drawer" style="margin-bottom:12px;">
      <summary>💡 為什麼量化交易一定要看這份日曆？「預期值 vs 公布值」與自動鎖倉怎麼運作？（點擊展開白話說明）</summary>
      <div class="guide-body">
        <div><b>1. 市場永遠交易「預期差（實際公布 vs 市場預期）」，而不是單看數字高低：</b>例如市場預期 CPI 通膨為 <code>2.9%</code>，若實際公布 <code>2.7%</code>（低於預期），代表通膨降溫快於華爾街想像，美元與美債殖利率會瞬間跳水，比特幣、黃金與美股科技股往往大漲；反之若高於預期則易引發急殺插針。</div>
        <div><b>2. 系統自動防插針鎖倉機制：</b>標有 <span class="badge badge-red">自動鎖倉保護</span> 的重磅總經數據（CPI、非農、FOMC 利率決議等）在<b>公布前 2 小時至後 1 小時</b>，全系統自動禁止開新倉；美股個股財報則在<b>發布前 12 小時至後 4 小時</b>自動禁止該檔股票現貨追多，避開財報賭博跳空。既有持倉的止損單不受影響，持續保護本金。</div>
        <div><b>3. 額外整合三大機構交易日：</b>除了總經數據，本系統特別為你加上<b>「🏢 美股核心科技股財報日（含預期/公布 EPS）」</b>、<b>「⚡ 美股四巫日與幣圈月度期權大交割（下午 16:00 最大痛點解鎖）」</b>與<b>「🏛️ 美股休市日（提醒幣安 bStocks 底層休市點差擴大）」</b>。</div>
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
          <span><i class="dot-red"></i> 紅標總經／聯準會</span>
          <span><i class="dot-cyan"></i> 美股財報</span>
          <span><i class="dot-amber"></i> 期權交割／重要數據</span>
        </div>
      </div>

      <div class="card cal-day-box">
        <div class="sec-head" style="margin-bottom:10px;">
          <div>
            <h2 id="cal-day-heading">當日事件時間軸</h2>
            <div class="muted" id="cal-day-sub">點選左側日期或切換「顯示全月清單」</div>
          </div>
          <button class="btn" id="cal-view-toggle" onclick="toggleCalendarListMode()">📋 切換全月時間軸</button>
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
              <td><strong>動態止損 ＋ 雙階動態止盈</strong></td>
              <td>結合 2.5x ATR 吊燈追蹤、18 根停滯收緊 (1.65x)、過熱轉折鎖利，以及隨 EMA21 動態推升的 TP1 分批減倉／TP2 極值全平</td>
              <td>止損單向收緊不倒退；止盈隨趨勢每 4H 自動推遠不封頂</td>
              <td>解決「開倉固定死價位」與「暴漲暴跌後浮盈全數回吐」兩大痛點：插針高潮先分批落袋，主升段保留底倉吃滿大肥尾。</td>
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
