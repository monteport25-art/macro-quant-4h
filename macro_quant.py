#!/usr/bin/env python3
"""
Wall Street Macro & BTC+ETH Dual-Engine Quant War Room (v3)
-----------------------------------------------------------
Clean 3-layer architecture:
  - Layer 1 (Top Action Zone): Compact Header + Unified Decision Hero (Context Ribbon +
    conditional Alert Drawer + BTC/ETH live slots with real-time uPnL) + Single Shared Gate Bar
  - Layer 2 (Engine Details): Side-by-side compact BTC Dynamic Box & ETH V1 cards
    (collapsible boxes & 48h raw signal drawers)
  - Layer 3 (5 Tabs): Ledger | Macro & Causal Chain | Calendar & Scenarios |
    Catalysts & Microstructure | v3 Dual-Engine Guide

Single-pass pipeline:
  fetch Binance frames -> fetch macro/calendar/radar/catalysts -> build_macro_context + persist ->
  prepare_symbol_context (BTC & ETH once!) -> forward-only reconcile_btc_ledger ->
  evaluate_entry_state (BTC & ETH once!) -> handle replacements -> save ledger ->
  detect_market_microstructure_shocks -> generate HTML -> send notifications.
"""

from __future__ import annotations

import html
import json
import logging
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np
import pandas as pd
import requests
import yfinance as yf

import btc_box_engine as bbe
import quant_extras as qx
from warroom_ui import ORIGINAL_CSS, ORIGINAL_LIVE_SCRIPT

# ==============================================================================
# Configuration & Constants
# ==============================================================================

TW_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc
NY_TZ_NAME = "America/New_York"

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
CSV_PATH = DOCS_DIR / "live_signals.csv"
HTML_PATH = DOCS_DIR / "index.html"
NOTIFY_STATE_PATH = DOCS_DIR / "last_notify.json"

BASE_CAPITAL_USD = float(os.getenv("BASE_CAPITAL_USD", "300.0"))
CHOP_RISK_PCT = bbe.CHOP_RISK_PCT
BF_RISK_PCT = bbe.BF_RISK_PCT

BLACKOUT_BEFORE_HOURS = 2.0
BLACKOUT_AFTER_HOURS = 1.0
RED_FLAG_LOOKAHEAD_HOURS = 72.0
OKX_BASE_URLS = ["https://www.okx.com", "https://aws.okx.com"]

HIGH_RISK_EVENT_PATTERN = re.compile(
    r"\b(CPI|Core CPI|Consumer Price|NFP|Non-?Farm|FOMC|Federal Funds|"
    r"Fed Chair|Warsh|Powell|FOMC Member|Fed Vice Chair|Fed(?:'s|’s)?\s+.*Speaks|"
    r"Williams|Bowman|Waller|Jefferson|Barr|Cook|Beige Book|Jackson Hole|"
    r"PCE|Core PCE|PPI|Core PPI|Producer Price|GDP|"
    r"ISM|Unemployment Rate|Retail Sales|Monetary Policy|Interest Rate)\b",
    re.IGNORECASE,
)

# Extended through 2027-12 (zero stale Powell hardcode)
FALLBACK_USD_EVENTS: List[Dict[str, str]] = [
    {"title": "ISM Manufacturing PMI (Fallback)", "utc": "2027-01-04T15:00:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2027-01-08T13:30:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2027-01-13T13:30:00+00:00", "impact": "High"},
    {"title": "US PPI m/m (Fallback)", "utc": "2027-01-14T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-01-27T19:00:00+00:00", "impact": "High"},
    {"title": "US Core PCE Price Index (Fallback)", "utc": "2027-01-29T13:30:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2027-02-05T13:30:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2027-02-10T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-03-17T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-04-28T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-06-09T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-07-28T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-09-15T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-10-27T18:00:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Fed Chair Press Conf (Fallback)", "utc": "2027-12-08T19:00:00+00:00", "impact": "High"},
]

MACRO_TICKERS: Dict[str, Dict[str, str]] = {
    "NQ=F": {"label": "那斯達克期貨", "short": "NQ100", "unit": "pts"},
    "DX-Y.NYB": {"label": "美元指數", "short": "DXY", "unit": ""},
    "^TNX": {"label": "美債10年殖利率", "short": "US10Y", "unit": "%"},
    "CL=F": {"label": "WTI原油期貨", "short": "WTI", "unit": "$"},
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("btc_box_quant")


@dataclass
class MacroEvent:
    title: str
    event_utc: datetime
    impact: str
    forecast: str = ""
    previous: str = ""
    source: str = ""
    title_zh: str = ""
    actual: str = ""
    verdict_zh: str = ""

    @property
    def display_title(self) -> str:
        return self.title_zh or self.title

    @property
    def event_tw_str(self) -> str:
        return self.event_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


@dataclass
class BlackoutStatus:
    is_blackout: bool
    source: str
    active_event: Optional[MacroEvent]
    minutes_to_unlock: Optional[int]
    next_event: Optional[MacroEvent]
    upcoming_72h_events: List[MacroEvent]
    upcoming_week_events: List[MacroEvent] = field(default_factory=list)
    calendar_items: List[qx.CalendarItem] = field(default_factory=list)
    next_watch_event: Optional[MacroEvent] = None
    latest_released_event: Optional[MacroEvent] = None


@dataclass
class MacroSnapshot:
    daily_df: pd.DataFrame
    latest_date_str: str
    latest_score: float
    latest_regime: str
    lag1_date_str: str
    lag1_score: float
    lag1_regime: str
    components: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def fmt_tw(dt_utc: datetime) -> str:
    return dt_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


def create_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "BTCBoxQuant/3.0"})
    return s


def _effective_ny_date_ts(dt_utc: datetime) -> pd.Timestamp:
    ts_ny = pd.Timestamp(dt_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)
    return pd.Timestamp(ts_ny.date())


def _extract_close_series(df: pd.DataFrame, ticker: str) -> pd.Series:
    if df is None or df.empty:
        return pd.Series(dtype=float)
    if isinstance(df.columns, pd.MultiIndex):
        if ("Close", ticker) in df.columns:
            s = df[("Close", ticker)]
        elif "Close" in df.columns.get_level_values(0):
            s = df["Close"].iloc[:, 0]
        else:
            return pd.Series(dtype=float)
    elif "Close" in df.columns:
        s = df["Close"]
    else:
        return pd.Series(dtype=float)
    s = pd.to_numeric(s, errors="coerce").dropna()
    idx = pd.to_datetime(s.index)
    if idx.tz is not None:
        idx = idx.tz_convert(NY_TZ_NAME).tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def fetch_macro_data(now_utc: datetime) -> MacroSnapshot:
    logger.info("Fetching 3-year Wall Street daily macro data via yfinance...")
    eff_ny_date = _effective_ny_date_ts(now_utc)
    per_ticker_frames: List[pd.DataFrame] = []
    for ticker in MACRO_TICKERS:
        last_err: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                raw = yf.download(ticker, period="3y", interval="1d", progress=False, auto_adjust=False, threads=False)
                s_all = _extract_close_series(raw, ticker)
                s_settled = s_all[s_all.index < eff_ny_date]
                s = s_settled if len(s_settled) >= 500 else s_all
                if len(s) < 500:
                    raise RuntimeError(f"Insufficient history for {ticker}: {len(s)}")
                d_t = pd.DataFrame({ticker: s})
                d_t[f"{ticker}_ma20"] = s.rolling(20, min_periods=20).mean()
                d_t[f"{ticker}_ma50"] = s.rolling(50, min_periods=50).mean()
                d_t[f"{ticker}_roc5"] = s.pct_change(5)
                d_t[f"{ticker}_roc10"] = s.pct_change(10)
                d_t[f"{ticker}_roc20"] = s.pct_change(20)
                d_t[f"{ticker}_diff5"] = s.diff(5)
                per_ticker_frames.append(d_t)
                break
            except Exception as exc:
                last_err = exc
                logger.warning("  Attempt %d failed for %s: %s", attempt, ticker, exc)
                time.sleep(1.0 * attempt)
        else:
            raise RuntimeError(f"Failed fetching macro ticker {ticker}: {last_err}")

    df = pd.concat(per_ticker_frames, axis=1, sort=True).sort_index().ffill().dropna()
    df["nq_score"] = np.where(df["NQ=F"] > df["NQ=F_ma20"], 1.0, -1.0) + np.where(df["NQ=F"] > df["NQ=F_ma50"], 1.0, -1.0) + np.where(df["NQ=F_roc5"] > 0.0, 1.0, -1.0)
    df["dxy_score"] = np.where(df["DX-Y.NYB"] < df["DX-Y.NYB_ma20"], 1.0, -1.0) + np.where(df["DX-Y.NYB_roc5"] < 0.0, 1.0, -1.0)
    df["tnx_score"] = np.where(df["^TNX"] < df["^TNX_ma20"], 1.0, -1.0) + np.where(df["^TNX_diff5"] < 0.0, 1.0, -1.0)
    df["wti_score"] = np.where((df["CL=F"] > df["CL=F_ma20"]) & (df["CL=F_roc10"] > 0.05), -1.0, np.where(df["CL=F"] > df["CL=F_ma20"], -0.5, np.where(df["CL=F_roc20"] < -0.15, -0.5, 1.0)))
    df["macro_score"] = df["nq_score"] + df["dxy_score"] + df["tnx_score"] + df["wti_score"]
    df = df.dropna(subset=["NQ=F_ma50", "DX-Y.NYB_ma20", "^TNX_ma20", "CL=F_ma20"]).copy()
    df["macro_regime"] = np.where(df["macro_score"] >= 2.0, "RISK_ON", np.where(df["macro_score"] <= -2.0, "RISK_OFF", "NEUTRAL"))

    full_cal = pd.date_range(start=df.index.min(), end=max(eff_ny_date, df.index.max()), freq="D")
    daily_cal = df.reindex(full_cal).ffill()
    daily_cal["score_lag1"] = daily_cal["macro_score"].shift(1)
    daily_cal["regime_lag1"] = daily_cal["macro_regime"].shift(1)
    daily_cal["source_date_lag1"] = pd.Series(daily_cal.index, index=daily_cal.index).shift(1)

    latest_raw_row = df.iloc[-1]
    latest_raw_date = df.index[-1]
    live_ref_row = daily_cal.loc[eff_ny_date]
    ref_date = pd.Timestamp(live_ref_row["source_date_lag1"])
    comp_row = daily_cal.loc[ref_date]

    score_col_map = {"NQ=F": ("nq_score", 3.0), "DX-Y.NYB": ("dxy_score", 2.0), "^TNX": ("tnx_score", 2.0), "CL=F": ("wti_score", 1.0)}
    components: Dict[str, Dict[str, Any]] = {}
    for ticker, meta in MACRO_TICKERS.items():
        sc_col, max_abs = score_col_map[ticker]
        c_val = float(comp_row[ticker])
        m20 = float(comp_row[f"{ticker}_ma20"])
        components[ticker] = {
            "label": meta["label"], "short": meta["short"], "unit": meta["unit"],
            "close": c_val, "ma20": m20, "roc5_pct": float(comp_row[f"{ticker}_roc5"] * 100.0),
            "score": float(comp_row[sc_col]), "max_abs": max_abs,
            "vs_ma20_pct": (c_val / m20 - 1.0) * 100.0 if m20 else 0.0,
        }

    return MacroSnapshot(
        daily_df=daily_cal, latest_date_str=latest_raw_date.strftime("%Y-%m-%d"),
        latest_score=float(latest_raw_row["macro_score"]), latest_regime=str(latest_raw_row["macro_regime"]),
        lag1_date_str=ref_date.strftime("%Y-%m-%d"), lag1_score=float(live_ref_row["score_lag1"]),
        lag1_regime=str(live_ref_row["regime_lag1"]), components=components,
    )


def fetch_economic_calendar(session: requests.Session, now_utc: datetime) -> BlackoutStatus:
    """Unified USD economic calendar (NO bStocks earnings requests)."""
    cal_items = qx.fetch_full_chinese_calendar(
        session=session, now_utc=now_utc,
        high_risk_pattern=HIGH_RISK_EVENT_PATTERN,
        fallback_events=FALLBACK_USD_EVENTS,
    )
    has_tv = any(it.event_id.startswith("TV_") for it in cal_items)
    has_ff = any(it.event_id.startswith("FF_") for it in cal_items)
    source_used = "TradingView + ForexFactory" if (has_tv and has_ff) else ("TradingView" if has_tv else ("ForexFactory" if has_ff else "內建保底日曆"))

    events: List[MacroEvent] = []
    watch_events: List[MacroEvent] = []
    for it in cal_items:
        if it.category in ("macro", "fed") and (it.triggers_blackout or (it.category == "fed" and it.importance >= 2)):
            mev = MacroEvent(
                title=it.title_en, title_zh=it.title_zh, event_utc=it.event_utc,
                impact="重磅鎖倉" if it.triggers_blackout else ("聯準會談話" if it.category == "fed" else "重要觀察"),
                forecast=it.forecast_str, previous=it.previous_str, actual=it.actual_str,
                verdict_zh=it.verdict_zh, source=source_used,
            )
            watch_events.append(mev)
            if it.triggers_blackout:
                events.append(mev)
    events.sort(key=lambda e: e.event_utc)
    watch_events.sort(key=lambda e: e.event_utc)

    active_ev: Optional[MacroEvent] = None
    mins_left: Optional[int] = None
    b_dt, a_dt = timedelta(hours=BLACKOUT_BEFORE_HOURS), timedelta(hours=BLACKOUT_AFTER_HOURS)
    for ev in events:
        if ev.event_utc - b_dt <= now_utc <= ev.event_utc + a_dt:
            active_ev = ev
            mins_left = max(1, int(math.ceil(((ev.event_utc + a_dt) - now_utc).total_seconds() / 60.0)))
    future_evs = [e for e in events if e.event_utc >= now_utc]
    future_watch = [e for e in watch_events if e.event_utc >= now_utc]
    recent_rel = [e for e in watch_events if (now_utc - timedelta(hours=36)) <= e.event_utc <= now_utc]
    return BlackoutStatus(
        is_blackout=active_ev is not None, source=source_used,
        active_event=active_ev, minutes_to_unlock=mins_left,
        next_event=future_evs[0] if future_evs else None,
        upcoming_72h_events=[e for e in watch_events if now_utc - a_dt <= e.event_utc <= now_utc + timedelta(hours=RED_FLAG_LOOKAHEAD_HOURS)][:8],
        upcoming_week_events=[e for e in watch_events if e.event_utc >= now_utc - timedelta(hours=6)][:16],
        calendar_items=cal_items,
        next_watch_event=future_watch[0] if future_watch else (future_evs[0] if future_evs else None),
        latest_released_event=recent_rel[-1] if recent_rel else None,
    )


def _gear_zh(code: str) -> Tuple[str, str]:
    if code == "BIG_FISH_BOTH":
        return "大魚多空雙燈（雙向爆發長抱）", "badge-amber"
    if code == "BIG_FISH_LONG":
        return "大魚多燈（只准做多）", "badge-green"
    if code == "BIG_FISH_SHORT":
        return "大魚空燈（只准做空）", "badge-red"
    return "震盪燈（動態箱體成型時做）", "badge-amber"


def _eth_gear_zh(code: str) -> Tuple[str, str]:
    if code == "BIG_FISH_BOTH":
        return "共用 BTC：大魚多空雙燈（緊貼 ≤1.2%）", "badge-amber"
    if code == "BIG_FISH_LONG":
        return "共用 BTC：大魚多燈（只准做多）", "badge-green"
    if code == "BIG_FISH_SHORT":
        return "共用 BTC：大魚空燈（只准做空）", "badge-red"
    return "共用 BTC 大魚雷達：震盪模式（雙重確認 3R・箱緣20%支援插針爆量）", "badge-amber"


# ==============================================================================
# Playbook & 3-Layer HTML Dashboard Rendering
# ==============================================================================

def _build_macro_news_playbook(
    macro_snap: MacroSnapshot,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
    market_shocks: Optional[qx.MarketShockSnapshot],
) -> Dict[str, str]:
    macro_reg = (macro_snap.lag1_regime or "NEUTRAL").strip().upper()
    score = float(macro_snap.lag1_score)
    bull_cnt = bear_cnt = 0
    has_bull_shock = has_bear_shock = False

    if market_shocks is not None and market_shocks.alerts:
        for a in market_shocks.alerts:
            blob = f"{a.verdict_zh} {a.title_zh}"
            if any(k in blob for k in ("利多", "向上", "軋空", "急拉")):
                bull_cnt += 1; has_bull_shock = True
            elif any(k in blob for k in ("利空", "向下", "急殺", "多殺多")):
                bear_cnt += 1; has_bear_shock = True
    if coin_catalysts is not None and coin_catalysts.breaking_24h:
        for it in coin_catalysts.breaking_24h:
            if it.severity == "HIGH" and it.symbol in ("BTC", "ETH", "MARKET"):
                if it.impact == "BULLISH":
                    bull_cnt += 1
                elif it.impact == "BEARISH":
                    bear_cnt += 1

    if bull_cnt > 0 and bear_cnt == 0:
        impulse = "BULLISH"
    elif bear_cnt > 0 and bull_cnt == 0:
        impulse = "BEARISH"
    elif bull_cnt > 0 and bear_cnt > 0:
        impulse = "BULLISH" if (bull_cnt > bear_cnt and (has_bull_shock or bull_cnt - bear_cnt >= 2)) else ("BEARISH" if (bear_cnt > bull_cnt and (has_bear_shock or bear_cnt - bull_cnt >= 2)) else "MIXED")
    else:
        impulse = "QUIET"

    if impulse == "MIXED":
        d = {"badge_txt": "🔀 多空消息混戰（防雙向插針）", "badge_cls": "badge-amber", "action_guide": "嚴守箱體邊界與止損，逆大環境單達目標即落袋。"}
    elif macro_reg == "RISK_OFF" and impulse == "BULLISH":
        d = {"badge_txt": "⚠️ 短線軋空劇本（撐不久）", "badge_cls": "badge-amber", "action_guide": "不盲目追多；BTC 箱體多單到對邊 100% 全平落袋。"}
    elif macro_reg == "RISK_OFF" and impulse == "BEARISH":
        d = {"badge_txt": "🔥 順勢殺盤劇本（能走遠）", "badge_cls": "badge-red", "action_guide": "BTC 箱體空單到對邊採 50/50 拆單留尾倉。"}
    elif macro_reg == "RISK_ON" and impulse == "BEARISH":
        d = {"badge_txt": "⚠️ 牛市洗盤劇本（撐不久）", "badge_cls": "badge-amber", "action_guide": "不盲目追空；BTC 箱體空單到對邊 100% 全平落袋。"}
    elif macro_reg == "RISK_ON" and impulse == "BULLISH":
        d = {"badge_txt": "🔥 順勢主升劇本（能走遠）", "badge_cls": "badge-green", "action_guide": "BTC 箱體多單到對邊採 50/50 拆單留尾倉。"}
    elif macro_reg == "RISK_ON":
        d = {"badge_txt": f"🐂 總經偏多 ({score:+.1f})・無突發干擾", "badge_cls": "badge-green", "action_guide": "BTC 多單 50/50 拆單 ｜ 空單 100% 全平。"}
    elif macro_reg == "RISK_OFF":
        d = {"badge_txt": f"🐻 總經偏空 ({score:+.1f})・無突發干擾", "badge_cls": "badge-red", "action_guide": "BTC 空單 50/50 拆單 ｜ 多單 100% 全平。"}
    else:
        d = {"badge_txt": f"⚖️ 總經中性 ({score:+.1f})・無突發干擾", "badge_cls": "badge-slate", "action_guide": "BTC 箱體維持 50/50 拆單。"}
    d["push_line"] = f"🧭 劇本速判：**{d['badge_txt']}** — {d['action_guide']}"
    return d


def _render_shared_gate_bar_html(
    snap: bbe.BTCStateSnapshot,
    eth_snap: bbe.BTCStateSnapshot,
    macro_snap: MacroSnapshot,
    radar_snap: qx.SpatiotemporalRadarSnapshot,
    esc_fn,
) -> str:
    """Single shared bar replacing the two duplicate expectation-bias panels."""
    cls_map = {"BEARISH": ("bias-bear", "badge-red", "🐻"), "BULLISH": ("bias-bull", "badge-green", "🐂"), "NEUTRAL": ("", "badge-slate", "⚖️")}
    p_cls, b_cls, icon = cls_map.get(snap.expectation_bias, ("", "badge-slate", "⚖️"))
    gear_txt, gear_cls = _gear_zh(snap.gear_code)
    votes_txt = snap.expectation_votes if snap.expectation_votes == eth_snap.expectation_votes else f"BTC:{snap.expectation_votes} / ETH:{eth_snap.expectation_votes}"
    chips = "".join(
        f'<span class="exp-sig-chip"><span class="badge {esc_fn(s["badge_cls"])}" style="font-size:0.64rem;padding:1px 6px;">{esc_fn(s["tone_zh"])}</span>'
        f'<strong>{esc_fn(s["name"])}</strong> <span class="muted">{esc_fn(s["value"])}</span></span>'
        for s in snap.expectation_signals
    )
    reg_rule = (
        f"BTC 空單 50/50・多單 100% 全平" if macro_snap.lag1_regime == "RISK_OFF"
        else (f"BTC 多單 50/50・空單 100% 全平" if macro_snap.lag1_regime == "RISK_ON" else "BTC 多空皆 50/50 拆單")
    )
    fred_tag = '<span class="badge badge-amber">⚠️ FRED 降級</span>' if getattr(radar_snap, "fred_degraded", False) else ""
    return f"""
    <section class="shared-gate-bar {p_cls}" id="shared-macro-gate-bar">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:7px;">
        <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
          <strong>🎯 共用前瞻預期鎖 × 大魚雷達：</strong>
          <span class="badge {gear_cls}">{esc_fn(gear_txt)}</span>
          <span class="badge {b_cls}">{icon} {esc_fn(snap.expectation_mode_label or snap.expectation_bias)}</span>
          {fred_tag}
        </div>
        <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
          <span class="pill" style="font-size:0.69rem;padding:2px 8px;">{esc_fn(votes_txt)}</span>
          <span class="muted" style="font-size:0.71rem;">總經 <b>{macro_snap.lag1_score:+.1f}</b>（{esc_fn(reg_rule)}）</span>
        </div>
      </div>
      <div class="exp-sig-chips">{chips}</div>
    </section>"""


def _render_top_entry_hero_html(
    snap: bbe.BTCStateSnapshot,
    eth_snap: bbe.BTCStateSnapshot,
    btc_stats: Dict[str, Any],
    eth_stats: Dict[str, Any],
    blackout: BlackoutStatus,
    playbook: Dict[str, str],
    market_shocks: Optional[qx.MarketShockSnapshot],
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
    radar_snap: qx.SpatiotemporalRadarSnapshot,
    esc_fn,
    macro_regime: str = "NEUTRAL",
    now_utc: Optional[datetime] = None,
) -> str:
    """Layer 1 Unified Decision Hero with Context Ribbon, conditional Alert Drawer & live BTC/ETH slots."""
    btc_op, eth_op = btc_stats.get("open_pos"), eth_stats.get("open_pos")
    new_entries = [p for p in (snap.pending_entry, eth_snap.pending_entry) if p is not None]
    open_items = [(s, o, d) for s, o, d in (("BTC", btc_op, 1), ("ETH", eth_op, 2)) if o is not None]

    if blackout.is_blackout and blackout.active_event:
        ev = blackout.active_event
        unlock_ms = int((ev.event_utc + timedelta(hours=BLACKOUT_AFTER_HOURS)).timestamp() * 1000)
        hero_cls, hero_title = "state-blackout", "🚨 重磅美元數據鎖倉中・暫停開新單"
        hero_sub = f"{esc_fn(ev.display_title)}（{esc_fn(ev.event_tw_str)}）— 預計 <strong id=\"blackout-countdown\" data-unlock-ms=\"{unlock_ms}\">{blackout.minutes_to_unlock} 分鐘</strong>後解除。"
    elif new_entries:
        hero_cls = "state-entry-short" if all(p.direction == "SHORT" for p in new_entries) else "state-entry"
        parts = [f"{'ETH' if pe.symbol == bbe.ETH_SYMBOL else 'BTC'} {'做多' if pe.direction == 'LONG' else '做空'} @ ${pe.entry_price:,.{2 if pe.symbol == bbe.ETH_SYMBOL else 1}f}" for pe in new_entries]
        hero_title = "🔥 立刻開單訊號觸發！"
        hero_sub = " ｜ ".join(parts) + " — 已同步寫入實盤帳本，請依下方進場價、止損與倉位執行。"
    elif open_items:
        hero_cls, hero_title = "state-hold", "📌 目前持倉管理中"
        hero_sub = " ｜ ".join(f"{s} {'做多' if o['direction']=='LONG' else '做空'}（浮動 ${o['upnl_usd']:+.2f} / {o['upnl_r']:+.2f}R）" for s, o, _ in open_items)
    elif snap.action == "HOLIDAY" or eth_snap.action == "HOLIDAY":
        hero_cls, hero_title = "state-blackout", "⏸️ 美股節日休市低流動性・暫停開新單"
        unlock_utc = bbe.holiday_unlock_utc(now_utc) if now_utc is not None else None
        if unlock_utc is not None and now_utc is not None:
            rem_min = max(1, int((unlock_utc - now_utc).total_seconds() // 60))
            rem_txt = f"{rem_min // 60} 小時 {rem_min % 60} 分" if rem_min >= 60 else f"{rem_min} 分鐘"
            hero_sub = (
                f"聖誕／元旦休市期間暫停開新單（防假突破）— 預計 <strong>{esc_fn(fmt_tw(unlock_utc))}</strong>"
                f"（約 <strong id=\"holiday-countdown\" data-unlock-ms=\"{int(unlock_utc.timestamp()*1000)}\">{rem_txt}</strong> 後）恢復。"
            )
        else:
            hero_sub = "聖誕／元旦美股休市低流動性期間暫停開新單（防假突破）。"
    else:
        hero_cls, hero_title = "state-wait", "⏸️ 目前不開單・空手待機"
        hero_sub = "BTC 與 ETH 皆未達進場門檻，下方直接列出價格區間與 48 小時訊號進度。"

    # Compact Context Ribbon (replaces 3 stacked full-width strips!)
    if market_shocks is not None and market_shocks.alerts:
        ms_badge = f'<span class="neg">🚨 {len(market_shocks.alerts)} 盤口異動</span>'
    elif market_shocks is not None and market_shocks.has_flow_warning:
        ms_badge = '<span class="amber-txt">⚠️ 盤口警戒（未達急殺）</span>'
    else:
        ms_badge = '<span class="pos">✅ 盤口正常</span>'

    next_ev = blackout.next_watch_event or blackout.next_event
    if next_ev is not None:
        ev_ms = int(next_ev.event_utc.timestamp() * 1000)
        diff_s = int((next_ev.event_utc - now_utc).total_seconds()) if now_utc else 0
        cd_s = "已公布" if diff_s <= 0 else (f"{diff_s//86400}天{(diff_s%86400)//3600}h" if diff_s >= 86400 else f"{diff_s//3600}h{(diff_s%3600)//60}m")
        ev_chip = f'<button type="button" class="ribbon-chip" onclick="switchTab(\'calendar\', true)">⏳ {esc_fn(next_ev.display_title[:18])} · <strong class="amber-txt js-event-countdown" data-target-ms="{ev_ms}">{cd_s}</strong></button>'
    else:
        ev_chip = '<button type="button" class="ribbon-chip" onclick="switchTab(\'calendar\', true)">📅 查看財經日曆</button>'

    hi_news = [it for it in (coin_catalysts.breaking_24h if coin_catalysts else []) if it.severity == "HIGH" and it.symbol in ("BTC", "ETH", "MARKET")]
    news_cnt = len(coin_catalysts.breaking_24h) if coin_catalysts else 0
    news_chip = f'<button type="button" class="ribbon-chip" onclick="switchTab(\'catalysts\', true)">⚡ 24H消息 <b>{news_cnt}</b>{f" (<span class=neg>高衝擊 {len(hi_news)}</span>)" if hi_news else ""}</button>'
    fred_chip = f'<button type="button" class="ribbon-chip" style="border-color:rgba(245,158,11,0.55);color:#fcd34d;" onclick="switchTab(\'macro\', true)">⚠️ FRED 降級</button>' if getattr(radar_snap, "fred_degraded", False) else ""

    context_ribbon = f"""
    <div class="context-ribbon">
      <button type="button" class="ribbon-chip" title="{esc_fn(playbook['action_guide'])}" onclick="switchTab('macro', true)">{esc_fn(playbook['badge_txt'])}</button>
      <button type="button" class="ribbon-chip" onclick="switchTab('catalysts', true)">{ms_badge}</button>
      {ev_chip}
      {news_chip}
      {fred_chip}
    </div>"""

    # Conditional Alert Drawer (ONLY shown when real shocks or HIGH breaking news exist!)
    alert_lines: List[str] = []
    if market_shocks is not None and market_shocks.alerts:
        for a in market_shocks.alerts[:2]:
            alert_lines.append(f'<div><span class="badge {a.verdict_cls}">{esc_fn(a.verdict_zh)}</span> <strong>{esc_fn(a.title_zh)}</strong> <span class="muted">{esc_fn(a.detail_zh)}</span></div>')
    for it in hi_news[:2]:
        v_lbl, v_cls = qx._catalyst_verdict_badge(it.impact, it.severity)
        alert_lines.append(f'<div><span class="badge {v_cls}">{esc_fn(v_lbl)}</span> <strong>[{esc_fn(it.symbol)}]</strong> {esc_fn((it.title_zh or it.title)[:78])}</div>')
    alert_drawer_html = f'<div class="hero-alert-drawer">{"".join(alert_lines)}</div>' if alert_lines else ""

    def _fmt_pill_meta(age_h: Any, sl_breached: bool) -> str:
        tags: List[str] = []
        if age_h is not None:
            try:
                ah = float(age_h)
                tags.append(f"{ah:.0f}h前" if ah >= 1.0 else (f"{int(round(ah*60))}m前" if ah >= 0.25 else "剛出現"))
            except (TypeError, ValueError):
                pass
        if sl_breached:
            tags.append("原止損已破")
        return f"（{'·'.join(tags)}）" if tags else ""

    def _dual_confirm_pills(chk: Dict[str, Any], sym: str = "BTC") -> str:
        def _one(lbl: str, l_on: bool, s_on: bool, l_age: Any, s_age: Any, l_b: bool, s_b: bool) -> str:
            warn_st = ' style="border-color:rgba(245,158,11,0.65);color:#fcd34d;"'
            if l_on and s_on:
                return f'<span class="entry-zone-chip {"is-miss" if (l_b and s_b) else "is-ok"}"{warn_st if (l_b and s_b) else ""}>{lbl}：{"⚠️ 多＋空（已破）" if (l_b and s_b) else "✅ 多＋空"}</span>'
            if s_on:
                return f'<span class="entry-zone-chip {"is-miss" if s_b else "is-short-ok"}"{warn_st if s_b else ""}>{lbl}：{"⚠️" if s_b else "✅"} 有空{_fmt_pill_meta(s_age, s_b)}</span>'
            if l_on:
                return f'<span class="entry-zone-chip {"is-miss" if l_b else "is-ok"}"{warn_st if l_b else ""}>{lbl}：{"⚠️" if l_b else "✅"} 有多{_fmt_pill_meta(l_age, l_b)}</span>'
            return f'<span class="entry-zone-chip is-miss">{lbl}：⏳ 無</span>'
        m15_lbl = "15m MACD/RSI 背離" if (sym == "BTC" and bbe.BTC_CHOP_RSI_ENABLED) else "15m MACD 背離"
        return (
            _one(m15_lbl, bool(chk.get("m6_long_48h")), bool(chk.get("m6_short_48h")), chk.get("m6_long_age_h"), chk.get("m6_short_age_h"), bool(chk.get("m6_long_sl_breached")), bool(chk.get("m6_short_sl_breached")))
            + _one("4H 2B/1-2-3", bool(chk.get("htf_long_48h")), bool(chk.get("htf_short_48h")), chk.get("htf_long_age_h"), chk.get("htf_short_age_h"), bool(chk.get("htf_long_sl_breached")), bool(chk.get("htf_short_sl_breached")))
        )

    def _slot_card(sym: str, s: bbe.BTCStateSnapshot, op: Optional[Dict[str, Any]], dec: int) -> str:
        icon = "₿" if sym == "BTC" else "Ξ"
        fmt = (lambda v: f"${v:,.2f}") if dec == 2 else (lambda v: f"${v:,.0f}")
        fmt_px = (lambda v: f"${v:,.2f}") if dec == 2 else (lambda v: f"${v:,.1f}")
        pe = s.pending_entry
        chk = s.entry_checklist or {}

        # FIX: Check newly opened `pe` BEFORE `op` so freshly triggered fills show entry card (not "已持倉不重複開單"!)
        if pe is not None:
            is_l = pe.direction == "LONG"
            slot_cls = "slot-long" if is_l else "slot-short"
            pill_cls = "pill-go-long" if is_l else "pill-go-short"
            pill_txt = "🔥 新開做多" if is_l else "🔥 新開做空"
            tp_s = fmt_px(pe.take_profit) if pe.take_profit else "不設上限長抱"
            body = f"""
            <div class="entry-mini-grid">
              <div class="entry-mini-kv"><span>進場價 / 策略</span><strong>{fmt_px(pe.entry_price)} · {esc_fn(pe.strategy)}</strong></div>
              <div class="entry-mini-kv"><span>初始止損</span><strong class="neg">{fmt_px(pe.initial_sl)}</strong></div>
              <div class="entry-mini-kv"><span>止盈目標</span><strong class="pos">{tp_s}</strong></div>
              <div class="entry-mini-kv"><span>建議倉位 / 風險</span><strong class="cyan">{pe.qty:.5f} {sym} (${pe.risk_usd:,.2f})</strong></div>
            </div>
            <div class="muted" style="font-size:0.72rem;">{esc_fn(pe.sl_note)}｜<span data-live-upnl="{sym}">$0.00 (0.00R)</span> · <span data-live-sl-dist="{sym}">距止損 {abs(pe.entry_price-pe.initial_sl)/max(pe.entry_price,1e-9)*100:.2f}%</span></div>"""
        elif op is not None:
            is_runner = op.get("tp_done") == "1"
            is_locked_be = op.get("gear") in ("BIG_FISH", "EXP_RUNNER") and op.get("be_done") == "1"
            slot_cls, pill_cls = "slot-hold", "pill-hold"
            pct_i = int(round(bbe.CHOP_SPLIT_TP_RATIO * 100))
            pill_txt = f"🏃 尾倉長抱中 (已鎖{pct_i}%)" if is_runner else f"📌 持倉中 ({'多' if op['direction']=='LONG' else '空'})"
            cur_sl_f = float(op["current_sl"])
            d_int = 1 if op["direction"] == "LONG" else -1
            sl_dist_pct = d_int * (s.live_price - cur_sl_f) / max(s.live_price, 1e-9) * 100.0
            rev_note = "已鎖定保本長抱（絕不反手）" if is_locked_be else ("遇大魚/反向訊號自動讓位" if is_runner else "未保本前遇反向訊號將自動反手")
            body = f"""
            <div class="entry-mini-grid">
              <div class="entry-mini-kv"><span>方向 / 策略</span><strong>{'做多' if op['direction']=='LONG' else '做空'} · {esc_fn(op['strategy'])}</strong></div>
              <div class="entry-mini-kv"><span>進場 / 當前止損</span><strong>{fmt_px(float(op['entry_price']))} / <span class="neg">{fmt_px(cur_sl_f)}</span></strong></div>
              <div class="entry-mini-kv"><span>止盈目標</span><strong>{fmt_px(float(op['take_profit'])) if op.get('take_profit') else '長抱不設上限'}</strong></div>
              <div class="entry-mini-kv"><span>即時浮動損益</span><strong class="{'pos' if op['upnl_usd']>=0 else 'neg'}" data-live-upnl="{sym}">${op['upnl_usd']:+.2f} ({op['upnl_r']:+.2f}R)</strong></div>
            </div>
            <div class="muted" style="font-size:0.72rem;"><span data-live-sl-dist="{sym}">距止損 {sl_dist_pct:.2f}%</span> ｜ {rev_note}</div>"""
        else:
            slot_cls = ""
            pill_cls, pill_txt = ("pill-stop", "🚨 鎖倉暫停") if s.action == "BLACKOUT" else (("pill-stop", "⏸ 休市暫停") if s.action == "HOLIDAY" else ("pill-wait", "⏸ 空手待機"))
            if sym == "BTC":
                if s.in_bf_regime:
                    mode_txt = "大魚多空雙燈" if s.bf_dir == 0 else f"大魚{'多' if s.bf_dir==1 else '空'}燈模式"
                    if s.bf_dir in (0, 1) and not s.above_ema20_1d:
                        mode_txt += "（日線 EMA20 下方禁開多）"
                elif s.box_active and s.box_lo is not None and s.box_hi is not None:
                    bp = s.box_pos_pct or 0.0
                    pos_inner = f'已暫時突破箱頂（<strong class="pos">{bp:.0f}%</strong>）' if bp > 100 else (f'已暫時跌破箱底（<strong class="neg">{bp:.0f}%</strong>）' if bp < 0 else f'目前在箱內 <strong class="cyan">{bp:.0f}%</strong> 處')
                    mode_txt = f"動態箱體 <b>Box #{s.box_id}</b>（{fmt(s.box_lo)}～{fmt(s.box_hi)}，寬 {s.box_width_pct:.1f}%）｜<span data-btc-box-pos data-box-lo=\"{s.box_lo:.2f}\" data-box-hi=\"{s.box_hi:.2f}\">{pos_inner}</span>"
                elif s.intraday_break_dir and s.intraday_break_box_lo is not None and s.intraday_break_box_hi is not None:
                    mode_txt = f"⚡ 舊箱體 <b>Box #{s.intraday_break_box_id}</b> 已於 4H {'突破' if s.intraday_break_dir=='UP' else '跌破'}永久作廢"
                else:
                    mode_txt = f"無成型箱體（距上次破箱 {s.days_since_last_box} 天）"
            else:
                if s.in_bf_regime:
                    mode_txt = f"ETH V1 {'大魚多空雙燈' if s.bf_dir==0 else ('大魚多燈' if s.bf_dir==1 else '大魚空燈')}（緊貼 ≤1.2%）"
                elif s.expectation_bias in ("BEARISH", "BULLISH"):
                    mode_txt = f"ETH V1 前瞻{'偏空鎖（只做空）' if s.expectation_bias=='BEARISH' else '偏多鎖（只做多）'}"
                elif s.box_active and s.box_lo is not None and s.box_hi is not None:
                    mode_txt = f"ETH V1 震盪 3R ｜ 箱體 {fmt(s.box_lo)}～{fmt(s.box_hi)}（外緣20%支援插針爆量）"
                else:
                    mode_txt = "ETH V1 震盪雙向 3R（目前無箱體，僅採標準放量背離）"

            if sym == "BTC":
                if s.in_bf_regime:
                    wick_txt = f"＋收盤影線 ≥{int(round(bbe.BTC_BF_WICK_MIN_REJ*100))}%" if bbe.BTC_BF_WICK_ENABLED else ""
                    trig_txt = f"等待 4H 關鍵位出現 <b>15m MACD 背離＋放量 ≥1.2x{wick_txt}</b>（原始止損 ≤1.2%）。"
                elif s.box_active and s.box_lo is not None and s.box_hi is not None:
                    cur_px = s.live_price
                    if s.expectation_bias == "BEARISH" and chk.get("exp_bear_zone_lo") is not None:
                        zlo, zhi = float(chk["exp_bear_zone_lo"]), float(chk["exp_bear_zone_hi"])
                        dist_s = "已超出箱頂（待破箱確認）" if cur_px > zhi else (f"還差 +{fmt(zlo-cur_px)}" if cur_px < zlo else "<b>已在做空區，等訊號確認</b>")
                        trig_txt = f"<span class=\"neg\"><b>做空區</b></span>：{fmt(zlo)}～{fmt(zhi)}（{dist_s}｜箱外止損 {fmt(float(chk['exp_bear_sl']))}）"
                    elif s.expectation_bias == "BULLISH" and chk.get("exp_bull_zone_hi") is not None:
                        zlo, zhi = float(chk["exp_bull_zone_lo"]), float(chk["exp_bull_zone_hi"])
                        dist_s = "已跌破箱底（待破箱確認）" if cur_px < zlo else (f"還差 -{fmt(cur_px-zhi)}" if cur_px > zhi else "<b>已在做多區，等訊號確認</b>")
                        trig_txt = f"<span class=\"pos\"><b>做多區</b></span>：{fmt(zlo)}～{fmt(zhi)}（{dist_s}｜箱外止損 {fmt(float(chk['exp_bull_sl']))}）"
                    elif chk.get("short_min_px") is not None and chk.get("long_max_px") is not None:
                        s_min, l_max = float(chk["short_min_px"]), float(chk["long_max_px"])
                        brk_lo, brk_hi = float(chk["break_lo"]), float(chk["break_hi"])
                        ds_s = "已超出破箱上限" if cur_px > brk_hi else ("已暫破箱頂" if cur_px > s.box_hi else ("已達做空區" if cur_px >= s_min else f"還差 +{fmt(s_min-cur_px)} (+{(s_min-cur_px)/max(cur_px,1)*100:.1f}%)"))
                        dl_s = "已跌破破箱下限" if cur_px < brk_lo else ("已暫破箱底" if cur_px < s.box_lo else ("已達做多區" if cur_px <= l_max else f"還差 -{fmt(cur_px-l_max)} (-{(cur_px-l_max)/max(cur_px,1)*100:.1f}%)"))
                        trig_txt = (
                            f'<div><span class="neg"><b>空</b></span> {fmt(s_min)}～{fmt(brk_hi)}（<span data-btc-short-dist data-smin="{s_min:.2f}" data-box-hi="{s.box_hi:.2f}" data-break-hi="{brk_hi:.2f}">{ds_s}</span>）</div>'
                            f'<div><span class="pos"><b>多</b></span> {fmt(brk_lo)}～{fmt(l_max)}（<span data-btc-long-dist data-lmax="{l_max:.2f}" data-box-lo="{s.box_lo:.2f}" data-break-lo="{brk_lo:.2f}">{dl_s}</span>）</div>'
                        )
                    else:
                        trig_txt = "等待箱體邊界出現 48h 雙重確認。"
                else:
                    trig_txt = f"等待重新橫盤 ≥ {bbe.BOX_MIN_DAYS} 天（寬 {bbe.BOX_MIN_WIDTH_PCT:.1f}%～{bbe.BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體或大魚亮燈。"
            else:
                if s.in_bf_regime:
                    trig_txt = "等待 ETH 4H 關鍵位出現 <b>15m MACD 背離＋放量</b>（原始止損 ≤1.2%）。"
                elif s.expectation_bias in ("BEARISH", "BULLISH"):
                    trig_txt = f"等待 ETH {'壓力位做空' if s.expectation_bias=='BEARISH' else '支撐位做多'} 緊貼 15m 背離（≤1.2%）或對稱 48h 雙重確認。"
                elif chk.get("eth_edge_short_px") is not None:
                    trig_txt = f"等待 48h 雙重確認（固定 3R）；箱緣20%：空 <b>{fmt(float(chk['eth_edge_short_px']))}+</b> / 多 <b>{fmt(float(chk['eth_edge_long_px']))}-</b> 開放插針爆量 ≥1.5x。"
                else:
                    trig_txt = "等待 48h 內同時出現 <b>15m MACD 背離 ＋ 4H 2B/1-2-3</b> 雙重確認（固定 3R）。"

            confirm_row = (
                f'<div class="entry-cond-row"><span class="entry-cond-lbl">③ 48 小時訊號進度</span><div>{_dual_confirm_pills(chk, sym)}</div></div>'
                if (not s.in_bf_regime and (sym == "ETH" or s.box_active)) else ""
            )
            body = f'<div class="entry-cond-list"><div class="entry-cond-row"><span class="entry-cond-lbl">① 模式與位置</span>{mode_txt}</div><div class="entry-cond-row"><span class="entry-cond-lbl">② 觸發門檻</span>{trig_txt}</div>{confirm_row}</div>'

        return f"""
        <div class="entry-slot {slot_cls}">
          <div class="entry-slot-top">
            <div class="entry-sym-line">
              <span class="entry-sym">{icon} {sym}</span>
              <span class="entry-live-px" data-live-px="{sym}">{fmt_px(s.live_price)}</span>
              <span class="live-chg muted" data-live-chg="{sym}">15m 收盤</span>
            </div>
            <span class="entry-action-pill {pill_cls}">{pill_txt}</span>
          </div>
          {body}
        </div>"""

    return f"""
    <section class="entry-hero {hero_cls}" id="top-entry-hero" aria-label="即時開單決策雷達">
      <div class="entry-hero-head">
        <div>
          <div class="entry-hero-title">{hero_title}</div>
          <div class="entry-hero-sub">{hero_sub}</div>
        </div>
        <div class="entry-quick-links">
          <button type="button" class="btn" onclick="switchTab('ledger', true)">📒 帳本</button>
          <button type="button" class="btn" onclick="switchTab('macro', true)">🌐 總經</button>
          <button type="button" class="btn" onclick="switchTab('calendar', true)">📅 日曆</button>
        </div>
      </div>
      {context_ribbon}
      {alert_drawer_html}
      <div class="entry-hero-grid">
        {_slot_card("BTC", snap, btc_op, 1)}
        {_slot_card("ETH", eth_snap, eth_op, 2)}
      </div>
    </section>"""


def generate_html_report(
    now_utc: datetime,
    snap: bbe.BTCStateSnapshot,
    eth_snap: bbe.BTCStateSnapshot,
    btc_stats: Dict[str, Any],
    eth_stats: Dict[str, Any],
    port_stats: Dict[str, Any],
    ledger_rows: List[Dict[str, str]],
    macro_snap: MacroSnapshot,
    radar_snap: qx.SpatiotemporalRadarSnapshot,
    vix_snap: Optional[qx.VixSnapshot],
    blackout: BlackoutStatus,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
    macro_ctx: Dict[str, Any],
    market_shocks: Optional[qx.MarketShockSnapshot] = None,
) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    esc = html.escape
    updated_tw = fmt_tw(now_utc)
    latest_bar_tw = fmt_tw(snap.last_bar_close_utc)
    btc_op, eth_op = btc_stats["open_pos"], eth_stats["open_pos"]
    playbook = _build_macro_news_playbook(macro_snap, coin_catalysts, market_shocks)
    is_hol = snap.action == "HOLIDAY" or eth_snap.action == "HOLIDAY"

    # Layer 1
    top_entry_hero_html = _render_top_entry_hero_html(
        snap, eth_snap, btc_stats, eth_stats, blackout, playbook, market_shocks, coin_catalysts, radar_snap, esc,
        macro_regime=macro_snap.lag1_regime, now_utc=now_utc,
    )
    shared_gate_html = _render_shared_gate_bar_html(snap, eth_snap, macro_snap, radar_snap, esc)

    # Layer 2: Compact Side-by-Side BTC & ETH Detail Cards (NO duplicated price/position/expectation/news!)
    buf_up = 1.0 + bbe.BOX_BREAK_BUF_PCT / 100.0
    buf_dn = 1.0 - bbe.BOX_BREAK_BUF_PCT / 100.0
    if snap.box_active and snap.box_lo is not None and snap.box_hi is not None:
        raw_bp = snap.box_pos_pct if snap.box_pos_pct is not None else 50.0
        bp = max(0.0, min(100.0, raw_bp))
        box_badge_cls = "badge-amber" if (raw_bp > 100 or raw_bp < 0) else "badge-green"
        box_badge_txt = f"箱外緩衝 {raw_bp:.0f}%" if (raw_bp > 100 or raw_bp < 0) else f"寬 {snap.box_width_pct:.1f}% · 箱內 {bp:.0f}%"
        btc_box_block = f"""
        <div style="margin-top:8px;padding:9px 11px;border-radius:9px;background:rgba(16,185,129,0.08);border:1px solid rgba(16,185,129,0.32);">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;font-size:0.80rem;">
            <strong>✅ 動態箱體 Box #{snap.box_id}</strong><span class="badge {box_badge_cls}">{box_badge_txt}</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.78rem;margin:6px 0 4px;">
            <span>下緣 <b>${snap.box_lo:,.0f}</b></span><span>上緣 <b>${snap.box_hi:,.0f}</b></span>
          </div>
          <div class="gauge-wrap" style="margin:5px 0;"><div class="gauge-pin" style="left:{bp:.1f}%;background:var(--cyan);"></div></div>
          <div class="muted" style="font-size:0.71rem;">4H/1D 收盤破 <b>${snap.box_hi*buf_up:,.0f}</b> 或 <b>${snap.box_lo*buf_dn:,.0f}</b> 即永久作廢。</div>
        </div>"""
    elif snap.intraday_break_dir and snap.intraday_break_box_lo is not None and snap.intraday_break_box_hi is not None:
        btc_box_block = f"""
        <div style="margin-top:8px;padding:9px 11px;border-radius:9px;background:rgba(56,189,248,0.08);border:1px solid rgba(56,189,248,0.35);font-size:0.78rem;">
          <strong>⚡ 舊箱體 Box #{snap.intraday_break_box_id} 已於 4H {'突破' if snap.intraday_break_dir=='UP' else '跌破'}永久作廢</strong>
          <div class="muted" style="margin-top:3px;font-size:0.72rem;">原區間 ${snap.intraday_break_box_lo:,.0f}～${snap.intraday_break_box_hi:,.0f}｜待橫盤 ≥ {bbe.BOX_MIN_DAYS} 天成型新箱體。</div>
        </div>"""
    else:
        btc_box_block = f'<div style="margin-top:8px;padding:8px 10px;border-radius:9px;background:rgba(148,163,184,0.08);font-size:0.77rem;"><strong>⏸ 目前無成型動態箱體</strong> <span class="muted">（距上次破箱 {snap.days_since_last_box} 天）</span></div>'

    _bs_map = {"ACTIVE": ("badge-green", "進行中"), "UP": ("badge-blue", "向上突破"), "DN": ("badge-red", "向下跌破"), "UP_4H": ("badge-blue", "4H向上突破"), "DN_4H": ("badge-red", "4H向下跌破")}
    recent_boxes_rows = "".join(
        f'<tr><td data-label="編號"><strong>#{b["id"]}</strong></td><td data-label="起訖日" class="num-nw">{esc(b["start"])}～{esc(b["end"])}</td>'
        f'<td data-label="天數">{b["days"]}天</td><td data-label="區間" class="num-nw">${b["lo"]:,.0f}～${b["hi"]:,.0f}</td>'
        f'<td data-label="寬度">{b["width_pct"]:.1f}%</td><td data-label="狀態"><span class="badge {_bs_map.get(b["break_dir"], ("badge-slate","已結束"))[0]}">{_bs_map.get(b["break_dir"], ("badge-slate","已結束"))[1]}</span></td></tr>'
        for b in reversed(snap.recent_boxes)
    )
    def _sig_rows_html(sigs: List[Dict[str, Any]], dec: int) -> str:
        return "".join(
            f'<tr><td data-label="時間" class="num-nw">{esc(s["time_tw"])}</td><td data-label="類型">{esc(s["type"])}</td>'
            f'<td data-label="方向"><span class="badge {"badge-green" if s["dir"]=="LONG" else "badge-red"}">{"多" if s["dir"]=="LONG" else "空"}</span></td>'
            f'<td data-label="價格" class="num-nw">${s["price"]:,.{dec}f}</td><td data-label="原始SL">{s["sl_pct"]:.2f}%</td>'
            f'<td data-label="結果"><span class="badge {esc(s.get("status_cls","badge-slate"))}">{esc(s.get("status",""))}</span></td></tr>'
            for s in sigs
        ) or '<tr><td colspan="6" class="muted" style="text-align:center;">近 48 小時無訊號</td></tr>'

    eth_box_block = ""
    if eth_snap.box_active and eth_snap.box_lo is not None and eth_snap.box_hi is not None:
        raw_ep = eth_snap.box_pos_pct if eth_snap.box_pos_pct is not None else 50.0
        ep_clamp = max(0.0, min(100.0, raw_ep))
        eth_box_block = f"""
        <div style="margin-top:8px;padding:9px 11px;border-radius:9px;background:rgba(167,139,250,0.08);border:1px solid rgba(167,139,250,0.32);">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;font-size:0.80rem;">
            <strong>ETH 動態箱體 #{eth_snap.box_id}（插針爆量區）</strong><span class="badge badge-cyan">寬 {eth_snap.box_width_pct:.1f}% · {raw_ep:.0f}%</span>
          </div>
          <div class="gauge-wrap" style="margin:5px 0;"><div class="gauge-pin" style="left:{ep_clamp:.1f}%;background:var(--purple);"></div></div>
          <div class="muted" style="font-size:0.71rem;">區間 ${eth_snap.box_lo:,.1f}～${eth_snap.box_hi:,.1f}｜上下緣 {int(round(bbe.ETH_EDGE_ZONE*100))}% 支援插針爆量 ≥{bbe.ETH_EDGE_PEAK_VOL_MULT:.1f}x</div>
        </div>"""

    btc_gear_txt, btc_gear_cls = _gear_zh(snap.gear_code)
    eth_gear_txt, eth_gear_cls = _eth_gear_zh(eth_snap.gear_code)
    btc_detail_card = f"""
    <div class="card" id="sig-card-BTC" style="border-color:rgba(56,189,248,0.35);">
      <div class="card-top">
        <div><div class="ticker-name">₿ BTC 動態平移箱體細節</div><div class="ticker-code">子帳本 {bbe.BTC_ALLOC_PCT*100:.0f}% (${btc_stats['base_capital']:,.0f}) · 淨值 ${btc_stats['mtm_equity']:,.2f}</div></div>
        <span class="badge {btc_gear_cls}">{esc(btc_gear_txt)}</span>
      </div>
      <div class="macro-meta" style="margin-top:6px;">
        <span>1D EMA20 <b>${snap.ema20_1d:,.0f}</b> (<strong class="{'pos' if snap.above_ema20_1d else 'neg'}">{'站上' if snap.above_ema20_1d else '跌破'}</strong>)</span>
        <span>1D ATR <b>${snap.atr_1d:,.0f}</b> ({snap.atr_1d/max(snap.last_close,1)*100:.2f}%)</span>
      </div>
      {btc_box_block}
      <details class="guide-drawer" style="margin-top:8px;">
        <summary>📦 最近 6 個動態箱體紀錄</summary>
        <div class="table-wrap" style="margin-top:6px;"><table class="resp-table"><thead><tr><th>編號</th><th>起訖日</th><th>天數</th><th>區間</th><th>寬度</th><th>狀態</th></tr></thead><tbody>{recent_boxes_rows}</tbody></table></div>
      </details>
      <details class="guide-drawer" style="margin-top:7px;">
        <summary>🔍 近 48H BTC 原始訊號（{len(snap.recent_signals)} 筆）</summary>
        <div class="table-wrap" style="margin-top:6px;"><table class="resp-table"><thead><tr><th>時間</th><th>類型</th><th>方向</th><th>價格</th><th>原始SL</th><th>結果</th></tr></thead><tbody>{_sig_rows_html(snap.recent_signals, 1)}</tbody></table></div>
      </details>
    </div>"""

    eth_detail_card = f"""
    <div class="card" id="sig-card-ETH" style="border-color:rgba(167,139,250,0.38);">
      <div class="card-top">
        <div><div class="ticker-name">Ξ ETH 舊版 V1 細節</div><div class="ticker-code">子帳本 {bbe.ETH_ALLOC_PCT*100:.0f}% (${eth_stats['base_capital']:,.0f}) · 淨值 ${eth_stats['mtm_equity']:,.2f}</div></div>
        <span class="badge {eth_gear_cls}">{esc(eth_gear_txt)}</span>
      </div>
      <div class="macro-meta" style="margin-top:6px;">
        <span>1D EMA20 <b>${eth_snap.ema20_1d:,.1f}</b> (<strong class="{'pos' if eth_snap.above_ema20_1d else 'neg'}">{'站上' if eth_snap.above_ema20_1d else '跌破'}</strong>)</span>
        <span>1D ATR <b>${eth_snap.atr_1d:,.1f}</b> ({eth_snap.atr_1d/max(eth_snap.last_close,1)*100:.2f}%)</span>
      </div>
      {eth_box_block}
      <details class="guide-drawer" style="margin-top:8px;">
        <summary>🔍 近 48H ETH 原始訊號（{len(eth_snap.recent_signals)} 筆）</summary>
        <div class="table-wrap" style="margin-top:6px;"><table class="resp-table"><thead><tr><th>時間</th><th>類型</th><th>方向</th><th>價格</th><th>原始SL</th><th>結果</th></tr></thead><tbody>{_sig_rows_html(eth_snap.recent_signals, 2)}</tbody></table></div>
      </details>
    </div>"""

    # Layer 3 Tabs
    open_rows = [r for r in ledger_rows if r.get("status") == "OPEN"]
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    ledger_body_parts: List[str] = []
    for r in reversed(ledger_rows[-100:]):
        st = r.get("status", "")
        row_sym = (r.get("symbol") or "BTCUSDT").strip().upper()
        dec = 2 if row_sym == "ETHUSDT" else 1
        d_zh = "做多" if r.get("direction") == "LONG" else "做空"
        d_cls = "badge-green" if r.get("direction") == "LONG" else "badge-red"
        is_runner_row = st == "OPEN" and r.get("tp_done") == "1"
        if is_runner_row:
            st_cls, st_txt = "badge-green", f"尾倉(鎖{int(round(bbe.CHOP_SPLIT_TP_RATIO*100))}%)"
            p_val = float(r.get("partial_pnl_usd") or 0.0)
            pnl_html = f'<span class="{"pos" if p_val>=0 else "neg"}">已鎖 ${p_val:+.2f}</span>'
        else:
            st_cls, st_txt = ("badge-blue", "持倉中") if st == "OPEN" else ("badge-slate", "已結算")
            pnl_html = f'<span class="{"pos" if float(r["realized_pnl_usd"])>=0 else "neg"}">${float(r["realized_pnl_usd"]):+.2f} ({r["realized_r"]}R)</span>' if r.get("realized_pnl_usd") else '<span class="muted">持倉中</span>'
        tp_s = f"${float(r['take_profit']):,.{dec}f}" if r.get("take_profit") else "長抱"
        ex_px_s = f"${float(r['exit_price']):,.{dec}f}" if r.get("exit_price") else "—"
        fee_s = f"${float(r['fee_usd']):.2f}" if r.get("fee_usd") else "—"
        cum_s = f"${float(r['cum_pnl_usd']):+.2f}" if r.get("cum_pnl_usd") else "—"
        ledger_body_parts.append(
            f'<tr data-status="{esc(st)}">'
            f'<td data-label="狀態"><span class="badge {st_cls}">{st_txt}</span></td>'
            f'<td data-label="幣種/方向"><strong>{esc(row_sym)}</strong> <span class="badge {d_cls}">{d_zh}</span> <span class="muted">{esc(r.get("gear",""))}</span></td>'
            f'<td data-label="進場時間" class="num-nw">{esc(r.get("entry_time_tw",""))}</td>'
            f'<td data-label="進場價" class="num-nw">${float(r.get("entry_price") or 0):,.{dec}f}</td>'
            f'<td data-label="止損(止盈)" class="num-nw">${float(r.get("current_sl") or 0):,.{dec}f} <span class="muted">({tp_s})</span></td>'
            f'<td data-label="出場時間" class="num-nw">{esc(r.get("exit_time_tw","") or "—")}</td>'
            f'<td data-label="出場價" class="num-nw">{ex_px_s}</td>'
            f'<td data-label="手續費" class="num-nw">{fee_s}</td>'
            f'<td data-label="淨損益(R)" class="num-nw">{pnl_html}</td>'
            f'<td data-label="累計損益" class="num-nw">{cum_s}</td></tr>'
        )
    ledger_body = "\n".join(ledger_body_parts) or '<tr><td colspan="10" class="muted" style="text-align:center;padding:18px;">尚無 BTC / ETH 新開倉紀錄</td></tr>'

    macro_tab_html = qx.render_macro_tab_html(macro_ctx, macro_snap, radar_snap, vix_snap)
    calendar_tab_html = qx.render_calendar_tab_html(blackout, now_utc, radar_snap, macro_ctx, is_holiday=is_hol)
    active_dir_map = {k: v["direction"] for k, v in (("BTC", btc_op), ("ETH", eth_op)) if v is not None}
    catalysts_tab_html = qx.render_catalysts_and_microstructure_tab_html(market_shocks, coin_catalysts, active_dir_map)
    system_guide_html = qx.render_system_guide_html()
    cat_tab_cnt = len(coin_catalysts.breaking_24h) if coin_catalysts else 0

    # Full holding fields in live WebSocket payload (fixes NaN uPnL bug!)
    def _asset_payload(sym: str, inst: str, dec: int, s: bbe.BTCStateSnapshot, op: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "symbol": sym, "domKey": sym, "instId": inst, "decimals": dec,
            "close4h": float(s.last_close), "holding": op is not None,
        }
        if op is not None:
            item.update({
                "direction": str(op.get("direction", "")),
                "entryPrice": float(op.get("entry_price") or 0.0),
                "qty": float(op.get("qty") or 0.0),
                "trailingSl": float(op.get("current_sl") or 0.0),
                "riskUsd": float(op.get("risk_usd") or 0.0),
                "partialPnlUsd": float(op.get("partial_pnl_usd_num") or 0.0),
            })
        return item

    live_assets_json = json.dumps([
        _asset_payload("BTC", "BTCUSDT", 1, snap, btc_op),
        _asset_payload("ETH", "ETHUSDT", 2, eth_snap, eth_op),
    ], ensure_ascii=False).replace("</", "<\\/")
    live_script = ORIGINAL_LIVE_SCRIPT.replace("__LIVE_ASSETS_JSON__", live_assets_json)

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>華爾街總經 × BTC+ETH 雙引擎戰情室 v3</title>
  <style>
{ORIGINAL_CSS}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>📊 BTC＋ETH 雙引擎量化戰情室 v3</h1>
        <div class="sub">50/50 獨立帳本：BTC 動態平移箱體 ({CHOP_RISK_PCT*100:.0f}%/{bbe.EXP_RISK_PCT*100:.0f}%/{BF_RISK_PCT*100:.0f}%) ＋ ETH 舊版 V1 ({bbe.ETH_CHOP_RISK_PCT*100:.0f}%/{bbe.ETH_EXP_RISK_PCT*100:.1f}%/{bbe.ETH_BF_RISK_PCT*100:.0f}%)</div>
      </div>
      <div class="head-pills">
        <span class="pill"><span class="live-dot" id="live-dot"></span><strong id="live-feed-status">連線中...</strong></span>
        <span class="pill">4H 收盤 <strong id="next-4h-countdown" class="cyan">--:--:--</strong></span>
        <span class="pill">15m 基準 <strong>{esc(latest_bar_tw)}</strong></span>
        <span class="pill" style="cursor:pointer;border-color:rgba(56,189,248,0.45);color:var(--cyan);" onclick="switchTab('guide', true)">📖 百科指南 ›</span>
      </div>
    </header>

    {top_entry_hero_html}

    {shared_gate_html}

    <div class="engine-detail-grid">
      {btc_detail_card}
      {eth_detail_card}
    </div>

    <div class="tab-bar">
      <button class="tab-btn active" id="tab-ledger" onclick="switchTab('ledger')">📒 實盤帳本 (持倉 {len(open_rows)})</button>
      <button class="tab-btn" id="tab-macro" onclick="switchTab('macro')">🌐 總經因果與指標 ({macro_snap.lag1_score:+.1f}分)</button>
      <button class="tab-btn" id="tab-calendar" onclick="switchTab('calendar')">📅 財經日曆與劇本 ({len(blackout.calendar_items)})</button>
      <button class="tab-btn" id="tab-catalysts" onclick="switchTab('catalysts')">⚡ 消息與盤口指紋 (24H:{cat_tab_cnt})</button>
      <button class="tab-btn" id="tab-guide" onclick="switchTab('guide')">📖 雙引擎規則與百科</button>
    </div>

    <div class="tab-panel active" id="panel-ledger">
      <div class="sec-head">
        <h2>BTC＋ETH 單向推進結算帳本（docs/live_signals.csv）</h2>
        <div class="filter-btns">
          <button class="btn active" id="btn-all" onclick="filterLedger('ALL')">全部</button>
          <button class="btn" id="btn-open" onclick="filterLedger('OPEN')">持倉中</button>
          <button class="btn" id="btn-closed" onclick="filterLedger('CLOSED')">已結算</button>
          <a class="btn" href="live_signals.csv" download>下載 CSV</a>
        </div>
      </div>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">組合總淨值（BTC+ETH）</div><div class="k-val cyan">${port_stats['mtm_equity']:,.2f}</div><div class="muted">BTC ${btc_stats['mtm_equity']:,.2f} ｜ ETH ${eth_stats['mtm_equity']:,.2f}</div></div>
        <div class="kpi"><div class="k-lbl">持倉中部位</div><div class="k-val cyan">{len(open_rows)}</div><div class="muted">BTC {1 if btc_op else 0} ｜ ETH {1 if eth_op else 0}</div></div>
        <div class="kpi"><div class="k-lbl">已結算 / 勝率</div><div class="k-val">{len(closed_rows)} / {port_stats['win_rate']:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">累計淨損益（本金 ${port_stats['base_capital']:,.0f}）</div><div class="k-val {'pos' if port_stats['realized_pnl'] >= 0 else 'neg'}">${port_stats['realized_pnl']:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table id="ledger-table">
          <thead><tr><th>狀態</th><th>幣種/方向</th><th>進場時間</th><th>進場價</th><th>止損(止盈)</th><th>出場時間</th><th>出場價</th><th>手續費</th><th>淨損益(R)</th><th>累計損益</th></tr></thead>
          <tbody>{ledger_body}</tbody>
        </table>
      </div>
    </div>

    <div class="tab-panel" id="panel-macro">{macro_tab_html}</div>
    <div class="tab-panel" id="panel-calendar">{calendar_tab_html}</div>
    <div class="tab-panel" id="panel-catalysts">{catalysts_tab_html}</div>
    <div class="tab-panel" id="panel-guide">{system_guide_html}</div>

    <footer>
      更新 {esc(updated_tw)} ｜ BTC＋ETH 雙引擎戰情室 v3 ｜ 數據源：Binance Spot・OKX Public・Yahoo Finance・FRED・TradingView 日曆
    </footer>
  </div>
  <script>
{live_script}
  </script>
</body>
</html>
"""
    HTML_PATH.write_text(html_doc, encoding="utf-8")
    logger.info("Streamlined 3-layer HTML written -> %s (%d bytes)", HTML_PATH, len(html_doc.encode("utf-8")))


# ==============================================================================
# Discord / Telegram Notifications (Uses Precomputed macro_ctx!)
# ==============================================================================

def _append_cache_bust_url(url: str, now_utc: datetime) -> str:
    if not url:
        return ""
    parts = urlsplit(url)
    q = dict(parse_qsl(parts.query))
    q["v"] = str(int(now_utc.timestamp()))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


def _load_notify_state() -> Dict[str, Any]:
    if not NOTIFY_STATE_PATH.exists():
        return {"last_bar": "", "notified_news_ids": []}
    try:
        raw = json.loads(NOTIFY_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            ids = raw.get("notified_news_ids")
            return {"last_bar": str(raw.get("last_bar", "")), "notified_news_ids": [str(x) for x in ids if x] if isinstance(ids, list) else []}
    except Exception:
        pass
    return {"last_bar": "", "notified_news_ids": []}


def _save_notify_state(bar_key: str, now_utc: datetime, event_name: str, notified_news_ids: List[str]) -> None:
    NOTIFY_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    dedup = list(dict.fromkeys(str(x) for x in notified_news_ids if x))[-50:]
    NOTIFY_STATE_PATH.write_text(
        json.dumps({"last_bar": bar_key, "updated_tw": fmt_tw(now_utc), "event": event_name, "notified_news_ids": dedup}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def send_notifications(
    session: requests.Session,
    snap: bbe.BTCStateSnapshot,
    eth_snap: bbe.BTCStateSnapshot,
    btc_stats: Dict[str, Any],
    eth_stats: Dict[str, Any],
    port_stats: Dict[str, Any],
    newly_opened: List[Dict[str, str]],
    newly_closed: List[Dict[str, str]],
    macro_snap: MacroSnapshot,
    radar_snap: qx.SpatiotemporalRadarSnapshot,
    blackout: BlackoutStatus,
    now_utc: datetime,
    macro_ctx: Dict[str, Any],
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    market_shocks: Optional[qx.MarketShockSnapshot] = None,
    newly_partial_tp: Optional[List[Dict[str, str]]] = None,
) -> bool:
    discord_webhook = os.getenv("DISCORD_WEBHOOK", "").strip()
    tg_token = os.getenv("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.getenv("TG_CHAT_ID", "").strip()
    if not discord_webhook and not (tg_token and tg_chat_id):
        logger.info("Notifications skipped (no webhook/TG configured).")
        return False

    event_name = os.getenv("EVENT_NAME", "local").strip() or "local"
    pages_url = _append_cache_bust_url(os.getenv("PAGES_URL", "").strip(), now_utc)
    force_notify = os.getenv("FORCE_NOTIFY", "").strip() == "1"
    notify_state = _load_notify_state()
    prev_last_bar = str(notify_state.get("last_bar", ""))
    seen_ids: List[str] = list(notify_state.get("notified_news_ids", []))
    seen_set = set(seen_ids)

    bar_4h_key = snap.last_bar_close_utc.replace(minute=0, second=0, microsecond=0, hour=(snap.last_bar_close_utc.hour // 4) * 4).strftime("%Y-%m-%d_%H")
    is_new_4h = bar_4h_key != prev_last_bar
    is_manual = event_name == "workflow_dispatch"
    has_trade = bool(newly_opened or newly_closed or newly_partial_tp)
    new_breaking = [it for it in (coin_catalysts.breaking_24h if coin_catalysts else []) if it.severity == "HIGH" and it.age_hours <= 12.0 and it.item_id and it.item_id not in seen_set][:3]
    new_shocks = [a for a in (market_shocks.alerts if market_shocks else []) if a.shock_id and a.shock_id not in seen_set][:3]

    if not (is_manual or is_new_4h or has_trade or new_breaking or new_shocks or force_notify):
        logger.info("Notifications skipped (same 4H bar %s, no new event).", bar_4h_key)
        return False

    tg_bias = macro_ctx["bias_info"]
    gear_txt, _ = _gear_zh(snap.gear_code)
    playbook = _build_macro_news_playbook(macro_snap, coin_catalysts, market_shocks)
    votes_str = snap.expectation_votes if snap.expectation_votes == eth_snap.expectation_votes else f"BTC {snap.expectation_votes} / ETH {eth_snap.expectation_votes}"
    box_txt = f"Box #{snap.box_id}｜${snap.box_lo:,.0f}～${snap.box_hi:,.0f}（寬 {snap.box_width_pct:.1f}%）" if (snap.box_active and snap.box_lo and snap.box_hi) else (f"Box #{snap.intraday_break_box_id} 4H {'突破' if snap.intraday_break_dir=='UP' else '跌破'}作廢" if snap.intraday_break_dir else f"未成型（{snap.days_since_last_box}天）")

    lines = [
        f"組合總淨值：**${port_stats['mtm_equity']:,.2f}**（BTC **${btc_stats['mtm_equity']:,.2f}** ｜ ETH **${eth_stats['mtm_equity']:,.2f}**）",
        f"BTC：**${snap.live_price:,.1f}** ｜ ETH：**${eth_snap.live_price:,.2f}**",
        f"🎯 多空速判：**{tg_bias.get('dir_lbl','')}** ｜ 總經分：**{macro_snap.lag1_score:+.1f}/±8.0**",
        playbook["push_line"],
        f"大魚雷達：**{gear_txt}** ｜ BTC 箱體：**{box_txt}**",
        f"前瞻預期鎖：BTC **{snap.expectation_bias}** / ETH **{eth_snap.expectation_bias}**（{votes_str}）",
        f"BTC 結論：{snap.action_reason}",
        f"ETH 結論：{eth_snap.action_reason}",
    ]
    if getattr(radar_snap, "fred_degraded", False):
        lines.append(f"⚠️ **FRED 數據部分降級**（缺：{', '.join(radar_snap.fred_missing_series[:4])}）— 第 3 票暫停計票。")
    for row in newly_opened:
        rs = row.get("symbol", "BTCUSDT"); dec = 2 if rs == "ETHUSDT" else 1
        lines.append(f"🔥 **新開倉**：{rs} {row['direction']} @ ${float(row['entry_price']):,.{dec}f} ｜ 止損 ${float(row['current_sl']):,.{dec}f} ｜ 風險 ${float(row['risk_usd']):,.2f}")
    for row in (newly_partial_tp or []):
        rs = row.get("symbol", "BTCUSDT"); dec = 2 if rs == "ETHUSDT" else 1
        lines.append(f"💰 **順勢分批止盈**：{rs} {row['direction']} 已鎖 **${float(row.get('partial_pnl_usd') or 0):+.2f}**，尾倉移保本追蹤。")
    for row in newly_closed:
        rs = row.get("symbol", "BTCUSDT"); dec = 2 if rs == "ETHUSDT" else 1
        lines.append(f"🧾 **結算**：{rs} {row['direction']} 出場 ${float(row['exit_price']):,.{dec}f} → **${float(row['realized_pnl_usd']):+.2f} ({row['realized_r']}R)**")
    if new_shocks:
        lines.append("🚨 **盤中即時異動**：" + "；".join(f"[{a.symbol}] {a.title_zh}" for a in new_shocks))
    if new_breaking:
        lines.append("⚡ **突發高衝擊消息**：" + "；".join(f"[{it.symbol}] {(it.title_zh or it.title)[:70]}" for it in new_breaking))
    if blackout.is_blackout and blackout.active_event:
        lines.append(f"🚨 數據鎖倉：{blackout.active_event.display_title}（約 {blackout.minutes_to_unlock}m 後解鎖）")

    sent = False
    if discord_webhook:
        embed: Dict[str, Any] = {"title": f"📊 BTC+ETH 雙引擎戰報 ({fmt_tw(now_utc)})", "description": "\n".join(lines), "color": 0x22C55E if newly_opened else (0xEF4444 if blackout.is_blackout else 0x38BDF8)}
        if pages_url:
            embed["url"] = pages_url
        try:
            r = session.post(discord_webhook, json={"embeds": [embed]}, timeout=12)
            sent = sent or (200 <= r.status_code < 300)
        except Exception as exc:
            logger.warning("Discord push failed: %s", exc)
    if tg_token and tg_chat_id:
        tg_text = "\n".join(ln.replace("**", "") for ln in lines) + (f"\n戰報：{pages_url}" if pages_url else "")
        try:
            r = session.post(f"https://api.telegram.org/bot{tg_token}/sendMessage", json={"chat_id": tg_chat_id, "text": tg_text}, timeout=12)
            sent = sent or (r.status_code == 200)
        except Exception as exc:
            logger.warning("Telegram push failed: %s", exc)

    if sent:
        _save_notify_state(
            bar_4h_key if (is_new_4h or is_manual or force_notify) else prev_last_bar,
            now_utc, event_name,
            seen_ids + [it.item_id for it in new_breaking if it.item_id] + [a.shock_id for a in new_shocks if a.shock_id],
        )
    return sent


# ==============================================================================
# Single-Pass Main Entrypoint
# ==============================================================================

def _reconcile_replacement_entry(
    ledger_rows: List[Dict[str, str]],
    snap: bbe.BTCStateSnapshot,
    alloc_usd: float,
    now_utc: datetime,
    closed_list: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    """Close existing position for replacement/yield and safely re-size pending entry."""
    pe = snap.pending_entry
    if pe is None or not pe.replaces_open_reason:
        return ledger_rows
    ledger_rows, replaced_row = bbe.close_open_position_for_replacement(
        ledger_rows, snap.symbol, snap.live_price, pe.replaces_open_reason, now_utc
    )
    if replaced_row is not None:
        closed_list.append(replaced_row)
        post_eq = bbe.compute_symbol_ledger_stats(ledger_rows, snap.symbol, alloc_usd, snap.live_price)["sizing_equity"]
        qty, notional, eff_lev, risk_usd = bbe.calc_position_size(post_eq, pe.risk_pct, pe.entry_price, pe.initial_sl)
        if qty <= 0.0:
            snap.pending_entry = None
        else:
            pe.qty, pe.notional_usd, pe.leverage, pe.risk_usd = qty, notional, eff_lev, risk_usd
    return ledger_rows


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    now_utc = datetime.now(tz=UTC_TZ)
    session = create_http_session()
    binance = qx.BinanceSpotClient(session)

    # Step A: Fetch Binance Spot BTC & ETH frames FIRST (reused by radar — zero OKX lag!)
    df_15m, df_4h, df_1d, active_15m = bbe.fetch_btc_spot_frames(binance)
    eth_15m, eth_4h, eth_1d, eth_active_15m = bbe.fetch_eth_spot_frames(binance)
    btc_live_px = float(active_15m["close"]) if active_15m else float(df_15m["close"].iloc[-1])
    eth_live_px = float(eth_active_15m["close"]) if eth_active_15m else float(eth_15m["close"].iloc[-1])

    # Step B: Macro, VIX, Calendar (NO bStocks earnings), Spatiotemporal Radar (NO Gold radar), Catalysts
    macro_snap = fetch_macro_data(now_utc)
    vix_snap = qx.fetch_vix_snapshot(now_utc)
    blackout = fetch_economic_calendar(session, now_utc)
    radar_snap = qx.fetch_spatiotemporal_radar(
        now_utc=now_utc,
        macro_daily_df=macro_snap.daily_df,
        session=session,
        override_raw=os.getenv("EXIT_GEAR_OVERRIDE", "AUTO"),
        calendar_items=blackout.calendar_items,
        calendar_surprise_fn=qx.summarize_calendar_expectation_context,
        btc_1d_df=df_1d,
        btc_live_price=btc_live_px,
    )
    blackout.calendar_items = qx.merge_live_speeches_into_calendar(blackout.calendar_items, radar_snap, now_utc)

    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None
    try:
        coin_catalysts = qx.fetch_coin_catalysts_radar(session=None, now_utc=now_utc, symbols=("BTC", "ETH", "MARKET"))
    except Exception as exc:
        logger.warning("Coin Catalyst Radar skipped: %s", exc)

    # Step C: Build single shared MacroContext & persist explicitly ONCE
    bar_4h_close_utc = (df_15m.index[-1].to_pydatetime() + timedelta(minutes=15)).replace(
        minute=0, second=0, microsecond=0, hour=((df_15m.index[-1].to_pydatetime() + timedelta(minutes=15)).hour // 4) * 4
    )
    bar_4h_tw = fmt_tw(bar_4h_close_utc)
    macro_ctx = qx.build_macro_context(now_utc, macro_snap, radar_snap, vix_snap, bar_4h_tw)
    qx.persist_macro_state(macro_ctx["bias_info"], fred_degraded=radar_snap.fred_degraded)

    # Step D: Prepare BTC & ETH SymbolContext ONCE each
    btc_ctx = bbe.prepare_symbol_context(bbe.SYMBOL, df_15m, df_4h, df_1d, active_15m, radar_snap.daily_df, macro_snap.daily_df, radar_snap.override_mode)
    eth_ctx = bbe.prepare_symbol_context(bbe.ETH_SYMBOL, eth_15m, eth_4h, eth_1d, eth_active_15m, radar_snap.daily_df, macro_snap.daily_df, radar_snap.override_mode)

    # Step E: Forward-only ledger reconciliation FIRST (guarantees up-to-date be_done / tp_done / closed!)
    btc_alloc = BASE_CAPITAL_USD * bbe.BTC_ALLOC_PCT
    eth_alloc = BASE_CAPITAL_USD * bbe.ETH_ALLOC_PCT
    ledger_rows = bbe.load_btc_ledger(CSV_PATH)
    newly_partial_tp: List[Dict[str, str]] = []
    ledger_rows, closed_btc = bbe.reconcile_btc_ledger(ledger_rows, df_15m, active_15m, btc_ctx, now_utc, target_symbol=bbe.SYMBOL, partial_tp_out=newly_partial_tp)
    ledger_rows, closed_eth = bbe.reconcile_btc_ledger(ledger_rows, eth_15m, eth_active_15m, eth_ctx, now_utc, target_symbol=bbe.ETH_SYMBOL)

    # Step F: Post-reconcile single-pass entry evaluation (fixes be_done reversal bug!)
    post_btc = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.SYMBOL, btc_alloc, btc_live_px)
    post_eth = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.ETH_SYMBOL, eth_alloc, eth_live_px)
    existing_ids = {r.get("signal_id", "") for r in ledger_rows if r.get("signal_id")}

    btc_op_pre, eth_op_pre = post_btc["open_pos"], post_eth["open_pos"]
    snap = bbe.evaluate_entry_state(
        btc_ctx, is_blackout=blackout.is_blackout, now_utc=now_utc,
        sizing_equity=post_btc["sizing_equity"], has_open_pos=btc_op_pre is not None,
        open_pos_dir=btc_op_pre["direction"] if btc_op_pre else "", radar_snap=radar_snap,
        existing_signal_ids=existing_ids, open_pos_gear=btc_op_pre["gear"] if btc_op_pre else "",
        open_pos_tp_done=(btc_op_pre.get("tp_done") == "1") if btc_op_pre else False,
        open_pos_be_done=(btc_op_pre.get("be_done") == "1") if btc_op_pre else False,
    )
    eth_snap = bbe.evaluate_entry_state(
        eth_ctx, is_blackout=blackout.is_blackout, now_utc=now_utc,
        sizing_equity=post_eth["sizing_equity"], has_open_pos=eth_op_pre is not None,
        open_pos_dir=eth_op_pre["direction"] if eth_op_pre else "", radar_snap=radar_snap,
        existing_signal_ids=existing_ids, open_pos_gear=eth_op_pre["gear"] if eth_op_pre else "",
        open_pos_be_done=(eth_op_pre.get("be_done") == "1") if eth_op_pre else False,
    )

    # Step G: Replacement / yield entries, append new entries & persist CSV
    ledger_rows = _reconcile_replacement_entry(ledger_rows, snap, btc_alloc, now_utc, closed_btc)
    ledger_rows = _reconcile_replacement_entry(ledger_rows, eth_snap, eth_alloc, now_utc, closed_eth)
    newly_closed = closed_btc + closed_eth
    btc_news_tag = bbe.format_entry_news_tag(bbe.SYMBOL, snap.pending_entry.direction, coin_catalysts) if snap.pending_entry else ""
    eth_news_tag = bbe.format_entry_news_tag(bbe.ETH_SYMBOL, eth_snap.pending_entry.direction, coin_catalysts) if eth_snap.pending_entry else ""
    ledger_rows, opened_btc = bbe.append_new_btc_entry(ledger_rows, snap.pending_entry, now_utc, news_tag=btc_news_tag)
    ledger_rows, opened_eth = bbe.append_new_btc_entry(ledger_rows, eth_snap.pending_entry, now_utc, news_tag=eth_news_tag)
    newly_opened = opened_btc + opened_eth
    bbe.save_btc_ledger(ledger_rows, CSV_PATH)

    btc_stats = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.SYMBOL, btc_alloc, snap.live_price)
    eth_stats = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.ETH_SYMBOL, eth_alloc, eth_snap.live_price)
    port_stats = bbe.compute_portfolio_stats(btc_stats, eth_stats)

    market_shocks: Optional[qx.MarketShockSnapshot] = None
    try:
        market_shocks = qx.detect_market_microstructure_shocks(
            session=None, btc_15m=df_15m, eth_15m=eth_15m, btc_snap=snap, eth_snap=eth_snap,
            now_utc=now_utc, okx_base_urls=OKX_BASE_URLS, break_buf_pct=bbe.BOX_BREAK_BUF_PCT,
        )
    except Exception as exc:
        logger.warning("Tier-2 microstructure shock radar skipped: %s", exc)

    # Step H: Render 3-layer dashboard & notify
    generate_html_report(
        now_utc=now_utc, snap=snap, eth_snap=eth_snap,
        btc_stats=btc_stats, eth_stats=eth_stats, port_stats=port_stats,
        ledger_rows=ledger_rows, macro_snap=macro_snap, radar_snap=radar_snap,
        vix_snap=vix_snap, blackout=blackout, coin_catalysts=coin_catalysts,
        macro_ctx=macro_ctx, market_shocks=market_shocks,
    )
    send_notifications(
        session=session, snap=snap, eth_snap=eth_snap,
        btc_stats=btc_stats, eth_stats=eth_stats, port_stats=port_stats,
        newly_opened=newly_opened, newly_closed=newly_closed,
        macro_snap=macro_snap, radar_snap=radar_snap, blackout=blackout,
        now_utc=now_utc, macro_ctx=macro_ctx, coin_catalysts=coin_catalysts,
        market_shocks=market_shocks, newly_partial_tp=newly_partial_tp,
    )

    print("=" * 72)
    print(f"BTC + ETH 雙引擎 v3 戰情摘要 ({fmt_tw(now_utc)})")
    print(f"  組合淨值: ${port_stats['mtm_equity']:,.2f} (BTC ${btc_stats['mtm_equity']:,.2f} + ETH ${eth_stats['mtm_equity']:,.2f}) | 結算: {port_stats['closed_count']} 筆")
    print(f"  大魚雷達: {snap.gear_code} | 總經分: {macro_snap.lag1_score:+.1f} | FRED降級: {radar_snap.fred_degraded}")
    print(f"  BTC: ${snap.live_price:,.1f} | [{snap.action}] {snap.action_reason}")
    print(f"  ETH: ${eth_snap.live_price:,.2f} | [{eth_snap.action}] {eth_snap.action_reason}")
    print(f"  新開倉: {len(newly_opened)} | 新結算: {len(newly_closed)}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
