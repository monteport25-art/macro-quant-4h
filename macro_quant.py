#!/usr/bin/env python3
"""
Wall Street Macro & BTC Dynamic Box Quant War Room (v3)
-------------------------------------------------------
All non-entry intelligence, UI, CSS, JS, radars, calendar, coin catalysts, and encyclopedia
are kept intact from the original v2 War Room.
ALL legacy non-BTC entry sleeves (GOLD, SOL, ETH, Squeeze, Deep Pullback, Lead Inflect,
Expansion 8, bStocks, 14 Arena Portfolios) have been removed and replaced by a single
verified entry engine: **BTCUSDT Dynamic Shifting Box + Big Fish Radar (B-version: 2% / 6%)**.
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
from typing import Any, Dict, List, Optional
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
MAX_LEVERAGE = bbe.MAX_LEVERAGE

BLACKOUT_BEFORE_HOURS = 2.0
BLACKOUT_AFTER_HOURS = 1.0
RED_FLAG_LOOKAHEAD_HOURS = 72.0

OKX_BASE_URLS = ["https://www.okx.com", "https://aws.okx.com"]

HIGH_RISK_EVENT_PATTERN = re.compile(
    r"\b(CPI|Core CPI|Consumer Price|NFP|Non-?Farm|FOMC|Federal Funds|"
    r"Fed Chair|Warsh|Powell|FOMC Member|Fed Vice Chair|Fed .* Speaks|"
    r"Williams|Bowman|Waller|Jefferson|Barr|Cook|Beige Book|Jackson Hole|"
    r"PCE|Core PCE|PPI|Core PPI|Producer Price|GDP|"
    r"ISM|Unemployment Rate|Retail Sales|Monetary Policy|Interest Rate)\b",
    re.IGNORECASE,
)

FALLBACK_USD_EVENTS: List[Dict[str, str]] = [
    {"title": "ISM Manufacturing PMI (Fallback)", "utc": "2027-01-04T15:00:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2027-01-08T13:30:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2027-01-13T13:30:00+00:00", "impact": "High"},
    {"title": "US PPI m/m (Fallback)", "utc": "2027-01-14T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Powell Press Conf (Fallback)", "utc": "2027-01-27T19:00:00+00:00", "impact": "High"},
    {"title": "US Core PCE Price Index (Fallback)", "utc": "2027-01-29T13:30:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2027-02-05T13:30:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2027-02-10T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Powell Press Conf (Fallback)", "utc": "2027-03-17T18:00:00+00:00", "impact": "High"},
]

MACRO_TICKERS: Dict[str, Dict[str, str]] = {
    "NQ=F": {"label": "那斯達克期貨", "short": "NQ100", "unit": "pts"},
    "DX-Y.NYB": {"label": "美元指數", "short": "DXY", "unit": ""},
    "^TNX": {"label": "美債10年殖利率", "short": "US10Y", "unit": "%"},
    "CL=F": {"label": "WTI原油期貨", "short": "WTI", "unit": "$"},
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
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
    else:
        if "Close" not in df.columns:
            return pd.Series(dtype=float)
        s = df["Close"]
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
    df["nq_score"] = (
        np.where(df["NQ=F"] > df["NQ=F_ma20"], 1.0, -1.0)
        + np.where(df["NQ=F"] > df["NQ=F_ma50"], 1.0, -1.0)
        + np.where(df["NQ=F_roc5"] > 0.0, 1.0, -1.0)
    )
    df["dxy_score"] = (
        np.where(df["DX-Y.NYB"] < df["DX-Y.NYB_ma20"], 1.0, -1.0)
        + np.where(df["DX-Y.NYB_roc5"] < 0.0, 1.0, -1.0)
    )
    df["tnx_score"] = (
        np.where(df["^TNX"] < df["^TNX_ma20"], 1.0, -1.0)
        + np.where(df["^TNX_diff5"] < 0.0, 1.0, -1.0)
    )
    df["wti_score"] = np.where(
        (df["CL=F"] > df["CL=F_ma20"]) & (df["CL=F_roc10"] > 0.05),
        -1.0,
        np.where(df["CL=F"] > df["CL=F_ma20"], -0.5, np.where(df["CL=F_roc20"] < -0.15, -0.5, 1.0)),
    )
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
        daily_df=daily_cal,
        latest_date_str=latest_raw_date.strftime("%Y-%m-%d"),
        latest_score=float(latest_raw_row["macro_score"]),
        latest_regime=str(latest_raw_row["macro_regime"]),
        lag1_date_str=ref_date.strftime("%Y-%m-%d"),
        lag1_score=float(live_ref_row["score_lag1"]),
        lag1_regime=str(live_ref_row["regime_lag1"]),
        components=components,
    )


def fetch_economic_calendar(session: requests.Session, now_utc: datetime) -> BlackoutStatus:
    """Keep full original Chinese calendar including tech earnings & market structure dates (zero bStocks orders)."""
    earnings_items, _ = qx.fetch_stock_earnings_items(now_utc)
    cal_items = qx.fetch_full_chinese_calendar(
        session=session,
        now_utc=now_utc,
        high_risk_pattern=HIGH_RISK_EVENT_PATTERN,
        fallback_events=FALLBACK_USD_EVENTS,
        stock_earnings_items=earnings_items,
    )
    has_tv = any(it.event_id.startswith("TV_") for it in cal_items)
    has_ff = any(it.event_id.startswith("FF_") for it in cal_items)
    source_used = "TradingView + ForexFactory + 美股財報即時日曆" if (has_tv and has_ff) else ("TradingView + 美股財報即時日曆" if has_tv else ("ForexFactory + 美股財報即時日曆" if has_ff else "內建保底日曆 + 美股財報日曆"))

    events: List[MacroEvent] = []
    watch_events: List[MacroEvent] = []
    for it in cal_items:
        is_important_fed = it.category == "fed" and it.importance >= 2
        if it.category in ("macro", "fed") and (it.triggers_blackout or is_important_fed):
            mev = MacroEvent(
                title=it.title_en, title_zh=it.title_zh, event_utc=it.event_utc,
                impact="重磅鎖倉" if it.triggers_blackout else ("聯準會重磅談話" if it.category == "fed" else "重要觀察"),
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
    b_dt = timedelta(hours=BLACKOUT_BEFORE_HOURS)
    a_dt = timedelta(hours=BLACKOUT_AFTER_HOURS)
    h72 = now_utc + timedelta(hours=RED_FLAG_LOOKAHEAD_HOURS)
    upcoming_72h = [e for e in watch_events if now_utc - a_dt <= e.event_utc <= h72]
    upcoming_week = [e for e in watch_events if e.event_utc >= now_utc - timedelta(hours=6)]
    for ev in events:
        if ev.event_utc - b_dt <= now_utc <= ev.event_utc + a_dt:
            active_ev = ev
            mins_left = max(1, int(math.ceil(((ev.event_utc + a_dt) - now_utc).total_seconds() / 60.0)))
    future_evs = [e for e in events if e.event_utc >= now_utc]
    future_watch = [e for e in watch_events if e.event_utc >= now_utc]
    recent_rel = [e for e in watch_events if (now_utc - timedelta(hours=36)) <= e.event_utc <= now_utc]

    return BlackoutStatus(
        is_blackout=active_ev is not None,
        source=source_used,
        active_event=active_ev,
        minutes_to_unlock=mins_left,
        next_event=future_evs[0] if future_evs else None,
        upcoming_72h_events=upcoming_72h[:8],
        upcoming_week_events=upcoming_week[:16],
        calendar_items=cal_items,
        next_watch_event=future_watch[0] if future_watch else (future_evs[0] if future_evs else None),
        latest_released_event=recent_rel[-1] if recent_rel else None,
    )


def _gear_zh(code: str) -> tuple[str, str]:
    if code == "BIG_FISH_LONG":
        return "大魚多燈（只准做多）", "badge-green"
    if code == "BIG_FISH_SHORT":
        return "大魚空燈（只准做空）", "badge-red"
    return "震盪燈（只在動態箱體成型時做）", "badge-amber"


def _eth_gear_zh(code: str) -> tuple[str, str]:
    if code == "BIG_FISH_LONG":
        return "共用 BTC：大魚多燈（只准做多）", "badge-green"
    if code == "BIG_FISH_SHORT":
        return "共用 BTC：大魚空燈（只准做空）", "badge-red"
    return "共用 BTC 大魚雷達：震盪模式（雙重確認 3R・不限箱體）", "badge-amber"


# ==============================================================================
# Full Original War Room HTML Dashboard (BTC-ONLY Entries + All Original Panels)
# ==============================================================================

def _render_expectation_panel_html(snap: bbe.BTCStateSnapshot, panel_id: str, esc_fn) -> str:
    exp_cls_map = {"BEARISH": ("bias-bear", "badge-red", "🐻"), "BULLISH": ("bias-bull", "badge-green", "🐂"), "NEUTRAL": ("", "badge-slate", "⚖️")}
    eb_panel_cls, eb_badge_cls, eb_icon = exp_cls_map.get(snap.expectation_bias, ("", "badge-slate", "⚖️"))
    exp_chips_html = "".join(
        f'<span class="exp-sig-chip"><span class="badge {esc_fn(s["badge_cls"])}" style="font-size:0.65rem;padding:1px 6px;">{esc_fn(s["tone_zh"])}</span>'
        f'<strong>{esc_fn(s["name"])}</strong> <span class="muted">{esc_fn(s["value"])}</span></span>'
        for s in snap.expectation_signals
    )
    return f"""
      <div class="exp-bias-panel {eb_panel_cls}" id="{esc_fn(panel_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>🎯 前瞻預期偏向鎖：</strong>
            <span class="badge {eb_badge_cls}">{eb_icon} {esc_fn(snap.expectation_mode_label or snap.expectation_bias)}</span>
          </div>
          <span class="pill" style="font-size:0.70rem;padding:2px 8px;">{esc_fn(snap.expectation_votes)}</span>
        </div>
        <div style="font-size:0.78rem;color:#e2e8f0;margin-top:6px;line-height:1.5;">{esc_fn(snap.expectation_reason)}</div>
        <div class="exp-sig-chips">{exp_chips_html}</div>
      </div>"""


def _render_pos_detail_html(
    sym_short: str,
    op: Optional[Dict[str, Any]],
    pe: Optional[bbe.PendingEntry],
    dec: int,
    esc_fn,
    macro_regime: str = "NEUTRAL",
) -> str:
    fmt = (lambda v: f"${v:,.2f}") if dec == 2 else (lambda v: f"${v:,.1f}")
    if op is not None:
        d_zh = "做多 LONG" if op["direction"] == "LONG" else "做空 SHORT"
        is_runner = op.get("tp_done") == "1"
        is_btc_chop = sym_short == "BTC" and op.get("gear") == "CHOP_BOX"
        if is_runner:
            pct_i = int(round(bbe.CHOP_SPLIT_TP_RATIO * 100))
            tp_s = f"已鎖定 {pct_i}% 利潤（尾倉不設上限）"
            be_note = f"止損已移保本＋{bbe.CHOP_RUNNER_TRAIL_ATR_MULT:.1f}×日ATR 移動止損（遇大魚/反手自動讓位）"
            pnl_sub = f"{op['upnl_r']:+.2f}R ｜ 已鎖 ${float(op.get('partial_pnl_usd_num', 0.0)):+.2f} ＋ 尾倉 ${float(op.get('rem_upnl_usd', 0.0)):+.2f}"
        else:
            tp_s = fmt(float(op["take_profit"])) if op.get("take_profit") else "不設上限（長抱）"
            if is_btc_chop:
                d_int = 1 if op["direction"] == "LONG" else -1
                if bbe.should_split_chop_tp(d_int, macro_regime):
                    be_note = f"順大環境/中性：到對邊先鎖 {int(round(bbe.CHOP_SPLIT_TP_RATIO*100))}% 留尾倉追趨勢"
                else:
                    be_note = "逆大環境：到對邊 100% 全平落袋不戀戰"
            else:
                be_note = "已拉保本/移動止損" if op.get("be_done") == "1" else ("破箱後 +2R 保本" if sym_short == "BTC" else "+2R 保本 / 3.5x 日ATR")
            pnl_sub = f"{op['upnl_r']:+.2f}R ｜ {float(op['qty']):.5f} {sym_short}"
        return f"""
        <div class="kpi-row" style="margin-top:10px;">
          <div class="kpi"><div class="k-lbl">{sym_short} 持倉方向</div><div class="k-val cyan">{d_zh}</div><div class="muted">{esc_fn(op['strategy'])}</div></div>
          <div class="kpi"><div class="k-lbl">進場價 / 當前止損</div><div class="k-val">{fmt(float(op['entry_price']))}</div><div class="muted">止損 {fmt(float(op['current_sl']))}</div></div>
          <div class="kpi"><div class="k-lbl">止盈目標</div><div class="k-val">{tp_s}</div><div class="muted">{be_note}</div></div>
          <div class="kpi"><div class="k-lbl">即時浮動損益</div><div class="k-val {'pos' if op['upnl_usd']>=0 else 'neg'}">${op['upnl_usd']:+.2f}</div><div class="muted">{pnl_sub}</div></div>
        </div>"""
    if pe is not None:
        return f"""
        <div class="kpi-row" style="margin-top:10px;">
          <div class="kpi"><div class="k-lbl">{sym_short} 新開倉方向</div><div class="k-val {'pos' if pe.direction=='LONG' else 'neg'}">{'做多' if pe.direction=='LONG' else '做空'}</div><div class="muted">{esc_fn(pe.strategy)}</div></div>
          <div class="kpi"><div class="k-lbl">進場 / 初始止損</div><div class="k-val">{fmt(pe.entry_price)}</div><div class="muted">止損 {fmt(pe.initial_sl)}</div></div>
          <div class="kpi"><div class="k-lbl">止盈目標</div><div class="k-val">{fmt(pe.take_profit) if pe.take_profit else '不設上限長抱'}</div><div class="muted">{esc_fn(pe.sl_note)}</div></div>
          <div class="kpi"><div class="k-lbl">建議倉位</div><div class="k-val cyan">{pe.qty:.5f} {sym_short}</div><div class="muted">風險 {pe.risk_pct*100:.1f}% (${pe.risk_usd:,.2f})</div></div>
        </div>"""
    return ""


def _build_macro_news_playbook(
    macro_snap: MacroSnapshot,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
    market_shocks: Optional[qx.MarketShockSnapshot],
) -> Dict[str, str]:
    """Synthesize '大環境 × 突發消息/盤口異動' into a plain-Chinese 4-quadrant playbook."""
    macro_reg = (macro_snap.lag1_regime or "NEUTRAL").strip().upper()
    score = float(macro_snap.lag1_score)

    bull_cnt = 0
    bear_cnt = 0
    has_bull_shock = False
    has_bear_shock = False
    ev_parts: List[str] = []

    if market_shocks is not None and market_shocks.alerts:
        for a in market_shocks.alerts:
            blob = f"{a.verdict_zh} {a.title_zh}"
            if any(k in blob for k in ("利多", "向上", "軋空", "急拉")):
                bull_cnt += 1
                has_bull_shock = True
            elif any(k in blob for k in ("利空", "向下", "急殺", "多殺多")):
                bear_cnt += 1
                has_bear_shock = True
            if len(ev_parts) < 2:
                ev_parts.append(f"盤口：{a.symbol} {a.title_zh[:32]}")

    if coin_catalysts is not None and coin_catalysts.breaking_24h:
        for it in coin_catalysts.breaking_24h:
            if it.severity != "HIGH" or it.symbol not in ("BTC", "ETH", "MARKET"):
                continue
            if it.impact == "BULLISH":
                bull_cnt += 1
            elif it.impact == "BEARISH":
                bear_cnt += 1
            else:
                continue
            if len(ev_parts) < 3:
                t_s = (it.title_zh or it.title)[:34]
                ev_parts.append(f"{'利多' if it.impact=='BULLISH' else '利空'}：{t_s}")

    if bull_cnt > 0 and bear_cnt == 0:
        impulse = "BULLISH"
    elif bear_cnt > 0 and bull_cnt == 0:
        impulse = "BEARISH"
    elif bull_cnt > 0 and bear_cnt > 0:
        if bull_cnt > bear_cnt and (has_bull_shock or (bull_cnt - bear_cnt) >= 2):
            impulse = "BULLISH"
        elif bear_cnt > bull_cnt and (has_bear_shock or (bear_cnt - bull_cnt) >= 2):
            impulse = "BEARISH"
        else:
            impulse = "MIXED"
    else:
        impulse = "QUIET"

    if impulse == "MIXED":
        d = {
            "quadrant_id": "MIXED",
            "badge_txt": "🔀 多空消息混戰（提防雙向洗盤）",
            "badge_cls": "badge-amber",
            "border_col": "rgba(245,158,11,0.52)",
            "bg_col": "rgba(245,158,11,0.08)",
            "headline": f"高衝擊利多（{bull_cnt}）與利空（{bear_cnt}）同時出現，短線易上下插針",
            "summary": f"目前總經評分 {score:+.1f} 分，但消息面多空互相抵消，價格容易假突破又急拉回。",
            "action_guide": "嚴守箱體邊界與止損，不追高殺低；逆大環境單達目標即落袋。",
        }
    elif macro_reg == "RISK_OFF" and impulse == "BULLISH":
        d = {
            "quadrant_id": "BEAR_BULL_SQUEEZE",
            "badge_txt": "⚠️ 短線軋空反彈劇本（撐不久）",
            "badge_cls": "badge-amber",
            "border_col": "rgba(245,158,11,0.55)",
            "bg_col": "rgba(245,158,11,0.10)",
            "headline": "大環境偏空 × 突發利多／急拉 → 小心空軍踩踏後沒人接盤",
            "summary": f"總經大環境仍偏空（{score:+.1f} 分），突發利多容易點火軋空，但大資金保守、常常衝一波就撐不住跌回。",
            "action_guide": "不盲目追多！BTC 箱體多單打到對邊直接 100% 全平落袋，絕不留尾倉。",
        }
    elif macro_reg == "RISK_OFF" and impulse == "BEARISH":
        d = {
            "quadrant_id": "BEAR_BEAR_TREND",
            "badge_txt": "🔥 順勢加速殺盤劇本（能走遠）",
            "badge_cls": "badge-red",
            "border_col": "rgba(239,68,68,0.55)",
            "bg_col": "rgba(239,68,68,0.10)",
            "headline": "大環境偏空 × 突發利空／賣壓共振 → 下跌較有延續力",
            "summary": f"總經大環境偏空（{score:+.1f} 分）再疊加利空點火，大資金與消息同方向，跌破箱底容易走波段。",
            "action_guide": "順勢空單不急著全跑！BTC 箱體空單到對邊採 50/50 拆單（先鎖一半、留一半追崩盤）。",
        }
    elif macro_reg == "RISK_ON" and impulse == "BEARISH":
        d = {
            "quadrant_id": "BULL_BEAR_FLUSH",
            "badge_txt": "⚠️ 牛市洗盤急殺劇本（撐不久）",
            "badge_cls": "badge-amber",
            "border_col": "rgba(245,158,11,0.55)",
            "bg_col": "rgba(245,158,11,0.10)",
            "headline": "大環境偏多 × 突發利空／急殺 → 小心短線插針洗盤後又拉回",
            "summary": f"總經大環境偏多（{score:+.1f} 分），突發利空砸盤常是多單止損踩踏，洗完通常容易被大資金接回來。",
            "action_guide": "不盲目追空！BTC 箱體空單打到對邊直接 100% 全平落袋，絕不留尾倉。",
        }
    elif macro_reg == "RISK_ON" and impulse == "BULLISH":
        d = {
            "quadrant_id": "BULL_BULL_TREND",
            "badge_txt": "🔥 順勢主升段劇本（能走遠）",
            "badge_cls": "badge-green",
            "border_col": "rgba(16,185,129,0.55)",
            "bg_col": "rgba(16,185,129,0.10)",
            "headline": "大環境偏多 × 突發利多／買盤共振 → 上漲較有延續力",
            "summary": f"總經大環境偏多（{score:+.1f} 分）再疊加利多點火，大資金與消息同方向，突破箱頂容易走主升段。",
            "action_guide": "順勢多單不急著全跑！BTC 箱體多單到對邊採 50/50 拆單（先鎖一半、留一半追大漲）。",
        }
    elif macro_reg == "NEUTRAL" and impulse in ("BULLISH", "BEARISH"):
        imp_zh = "利多" if impulse == "BULLISH" else "利空"
        d = {
            "quadrant_id": f"NEUTRAL_{impulse}",
            "badge_txt": "⚖️ 中性震盪＋單邊催化",
            "badge_cls": "badge-cyan",
            "border_col": "rgba(56,189,248,0.45)",
            "bg_col": "rgba(56,189,248,0.08)",
            "headline": f"大環境中性（{score:+.1f} 分），短線出現偏{imp_zh}催化",
            "summary": "目前大資金尚未明確選邊，觀察 4H 收盤是否真的突破箱體邊界再確認方向。",
            "action_guide": "BTC 箱體單打到對邊維持 50/50 拆單，遇大魚或反向訊號自動讓位。",
        }
    elif macro_reg == "RISK_ON":
        d = {
            "quadrant_id": "QUIET_BULL",
            "badge_txt": "🐂 大環境偏多・暫無突發干擾",
            "badge_cls": "badge-green",
            "border_col": "rgba(16,185,129,0.38)",
            "bg_col": "rgba(16,185,129,0.06)",
            "headline": f"總經評分 {score:+.1f} 分（偏多），近 24H 無高衝擊突發消息",
            "summary": "盤面照原本節奏走：順大環境的多單更有延續力，逆勢空單見好就收。",
            "action_guide": "BTC 箱體預設：多單 50/50 順勢拆單 ｜ 空單 100% 全平落袋。",
        }
    elif macro_reg == "RISK_OFF":
        d = {
            "quadrant_id": "QUIET_BEAR",
            "badge_txt": "🐻 大環境偏空・暫無突發干擾",
            "badge_cls": "badge-red",
            "border_col": "rgba(239,68,68,0.38)",
            "bg_col": "rgba(239,68,68,0.06)",
            "headline": f"總經評分 {score:+.1f} 分（偏空），近 24H 無高衝擊突發消息",
            "summary": "盤面照原本節奏走：順大環境的空單更有延續力，逆勢多單見好就收。",
            "action_guide": "BTC 箱體預設：空單 50/50 順勢拆單 ｜ 多單 100% 全平落袋。",
        }
    else:
        d = {
            "quadrant_id": "QUIET_NEUTRAL",
            "badge_txt": "⚖️ 大環境中性・暫無突發干擾",
            "badge_cls": "badge-slate",
            "border_col": "rgba(148,163,184,0.35)",
            "bg_col": "rgba(15,23,42,0.72)",
            "headline": f"總經評分 {score:+.1f} 分（中性），近 24H 無高衝擊突發消息",
            "summary": "目前無明顯大環境壓力或消息面衝突，嚴格照箱體邊界與確認訊號操作。",
            "action_guide": "BTC 箱體預設：到對邊維持 50/50 拆單。",
        }

    d["evidence_txt"] = " ｜ ".join(ev_parts) if ev_parts else "依據：隔日生效總經評分 ＋ 近 24H 高衝擊消息 ＋ 即時盤口異動雷達"
    d["push_line"] = f"🧭 劇本速判：**{d['badge_txt']}** — {d['action_guide']}"
    return d


def _render_macro_news_playbook_strip_html(playbook: Dict[str, str], esc_fn) -> str:
    return (
        f'<section class="card" id="macro-news-playbook-strip" '
        f'style="margin-bottom:12px;padding:10px 14px;border-color:{playbook["border_col"]};background:{playbook["bg_col"]};">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:5px;">'
        f'<strong style="font-size:0.84rem;">🧭 1 秒看懂今天是什麼局（大環境 × 突發消息 4 劇本速判）</strong>'
        f'<span class="badge {playbook["badge_cls"]}" style="font-size:0.70rem;padding:2px 8px;">{esc_fn(playbook["badge_txt"])}</span>'
        f'</div>'
        f'<div style="font-size:0.88rem;font-weight:700;color:#f8fafc;margin-bottom:3px;">{esc_fn(playbook["headline"])}</div>'
        f'<div style="font-size:0.78rem;color:#e2e8f0;line-height:1.5;">{esc_fn(playbook["summary"])} <strong>👉 應對：</strong>{esc_fn(playbook["action_guide"])}</div>'
        f'<div class="muted" style="font-size:0.71rem;margin-top:5px;">{esc_fn(playbook["evidence_txt"])}</div>'
        f'</section>'
    )


def _render_top_entry_hero_html(
    snap: bbe.BTCStateSnapshot,
    eth_snap: bbe.BTCStateSnapshot,
    btc_stats: Dict[str, Any],
    eth_stats: Dict[str, Any],
    blackout: BlackoutStatus,
    esc_fn,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    macro_regime: str = "NEUTRAL",
    now_utc: Optional[datetime] = None,
) -> str:
    """Prominent top-of-page Entry Decision Box showing WHEN BTC/ETH will open trades."""
    btc_op = btc_stats.get("open_pos")
    eth_op = eth_stats.get("open_pos")
    new_entries = [p for p in (snap.pending_entry, eth_snap.pending_entry) if p is not None]
    open_items = [(s, o, d) for s, o, d in (("BTC", btc_op, 1), ("ETH", eth_op, 2)) if o is not None]

    if blackout.is_blackout and blackout.active_event:
        ev = blackout.active_event
        unlock_ts_ms = int((ev.event_utc + timedelta(hours=BLACKOUT_AFTER_HOURS)).timestamp() * 1000)
        hero_cls = "state-blackout"
        hero_title = "🚨 重磅美元數據鎖倉中・暫停開新單"
        hero_sub = (
            f"{esc_fn(ev.display_title)}（{esc_fn(ev.event_tw_str)}）— "
            f"預計 <strong id=\"blackout-countdown\" data-unlock-ms=\"{unlock_ts_ms}\">{blackout.minutes_to_unlock} 分鐘</strong>後解除。"
        )
    elif new_entries:
        if all(p.direction == "SHORT" for p in new_entries):
            hero_cls = "state-entry-short"
        else:
            hero_cls = "state-entry"
        parts = []
        for pe in new_entries:
            s_lbl = "ETH" if pe.symbol == bbe.ETH_SYMBOL else "BTC"
            d_zh = "做多" if pe.direction == "LONG" else "做空"
            dec = 2 if s_lbl == "ETH" else 1
            parts.append(f"{s_lbl} {d_zh} @ ${pe.entry_price:,.{dec}f}")
        hero_title = "🔥 立刻開單訊號觸發！"
        hero_sub = " ｜ ".join(parts) + " — 請依下方進場價、止損與倉位執行。"
    elif open_items:
        hero_cls = "state-hold"
        parts = []
        for s_lbl, o, dec in open_items:
            d_zh = "做多" if o["direction"] == "LONG" else "做空"
            parts.append(f"{s_lbl} {d_zh}（浮動 ${o['upnl_usd']:+.2f} / {o['upnl_r']:+.2f}R）")
        hero_title = "📌 目前持倉管理中（不重複開新單）"
        hero_sub = " ｜ ".join(parts)
    elif snap.action == "HOLIDAY" or eth_snap.action == "HOLIDAY":
        hero_cls = "state-blackout"
        hero_title = "⏸️ 美股節日休市低流動性・暫停開新單"
        unlock_utc = bbe.holiday_unlock_utc(now_utc) if now_utc is not None else None
        if unlock_utc is not None and now_utc is not None:
            unlock_ms = int(unlock_utc.timestamp() * 1000)
            rem_min = max(1, int((unlock_utc - now_utc).total_seconds() // 60))
            rem_txt = f"{rem_min // 60} 小時 {rem_min % 60} 分" if rem_min >= 60 else f"{rem_min} 分鐘"
            hero_sub = (
                f"聖誕／元旦美股休市低流動性期間暫停開新單（防假突破）— "
                f"預計 <strong>{esc_fn(fmt_tw(unlock_utc))}</strong>（約 "
                f"<strong id=\"holiday-countdown\" data-unlock-ms=\"{unlock_ms}\">{rem_txt}</strong> 後）"
                f"恢復正常開單；下方門檻與訊號僅供提前預覽。"
            )
        else:
            hero_sub = "聖誕／元旦美股休市低流動性期間暫停開新單（防假突破），下方門檻與訊號僅供提前預覽。"
    else:
        hero_cls = "state-wait"
        hero_title = "⏸️ 目前不開單・空手待機"
        hero_sub = "BTC 與 ETH 皆未達進場門檻，下方直接列出「價格到哪裡 / 還缺哪個訊號」才會開單。"

    def _fmt_pill_meta(age_h: Any, sl_breached: bool) -> str:
        tags: List[str] = []
        if age_h is not None:
            try:
                ah = float(age_h)
                if ah >= 1.0:
                    tags.append(f"{ah:.0f}h前")
                elif ah >= 0.25:
                    tags.append(f"{int(round(ah * 60))}m前")
                else:
                    tags.append("剛出現")
            except (TypeError, ValueError):
                pass
        if sl_breached:
            tags.append("原止損已破")
        return f"（{'·'.join(tags)}）" if tags else ""

    def _dual_confirm_pills(chk: Dict[str, Any]) -> str:
        m6_l = bool(chk.get("m6_long_48h"))
        m6_s = bool(chk.get("m6_short_48h"))
        ht_l = bool(chk.get("htf_long_48h"))
        ht_s = bool(chk.get("htf_short_48h"))
        m6_l_b = bool(chk.get("m6_long_sl_breached"))
        m6_s_b = bool(chk.get("m6_short_sl_breached"))
        ht_l_b = bool(chk.get("htf_long_sl_breached"))
        ht_s_b = bool(chk.get("htf_short_sl_breached"))
        warn_style = ' style="border-color:rgba(245,158,11,0.65);background:rgba(245,158,11,0.14);color:#fcd34d;"'
        m6_style = ""
        if m6_l and m6_s:
            m6_txt, m6_cls = "✅ 有多＋空", "is-ok"
            if m6_l_b and m6_s_b:
                m6_txt = "⚠️ 有多＋空（原止損已破）"
                m6_cls, m6_style = "is-miss", warn_style
        elif m6_s:
            meta = _fmt_pill_meta(chk.get("m6_short_age_h"), m6_s_b)
            m6_txt = f"{'⚠️' if m6_s_b else '✅'} 有空{meta}"
            m6_cls = "is-miss" if m6_s_b else "is-short-ok"
            m6_style = warn_style if m6_s_b else ""
        elif m6_l:
            meta = _fmt_pill_meta(chk.get("m6_long_age_h"), m6_l_b)
            m6_txt = f"{'⚠️' if m6_l_b else '✅'} 有多{meta}"
            m6_cls = "is-miss" if m6_l_b else "is-ok"
            m6_style = warn_style if m6_l_b else ""
        else:
            m6_txt, m6_cls = "⏳ 無", "is-miss"

        ht_style = ""
        if ht_l and ht_s:
            ht_txt, ht_cls = "✅ 有多＋空", "is-ok"
            if ht_l_b and ht_s_b:
                ht_txt = "⚠️ 有多＋空（原止損已破）"
                ht_cls, ht_style = "is-miss", warn_style
        elif ht_s:
            meta = _fmt_pill_meta(chk.get("htf_short_age_h"), ht_s_b)
            ht_txt = f"{'⚠️' if ht_s_b else '✅'} 有空{meta}"
            ht_cls = "is-miss" if ht_s_b else "is-short-ok"
            ht_style = warn_style if ht_s_b else ""
        elif ht_l:
            meta = _fmt_pill_meta(chk.get("htf_long_age_h"), ht_l_b)
            ht_txt = f"{'⚠️' if ht_l_b else '✅'} 有多{meta}"
            ht_cls = "is-miss" if ht_l_b else "is-ok"
            ht_style = warn_style if ht_l_b else ""
        else:
            ht_txt, ht_cls = "⏳ 無", "is-miss"
        return (
            f'<span class="entry-zone-chip {m6_cls}"{m6_style}>15m MACD 背離：{m6_txt}</span>'
            f'<span class="entry-zone-chip {ht_cls}"{ht_style}>4H 2B/1-2-3：{ht_txt}</span>'
        )

    def _slot_card(sym: str, s: bbe.BTCStateSnapshot, op: Optional[Dict[str, Any]], dec: int) -> str:
        icon = "₿" if sym == "BTC" else "Ξ"
        fmt = (lambda v: f"${v:,.2f}") if dec == 2 else (lambda v: f"${v:,.0f}")
        fmt_px = (lambda v: f"${v:,.2f}") if dec == 2 else (lambda v: f"${v:,.1f}")
        pe = s.pending_entry
        chk = s.entry_checklist or {}

        if op is not None:
            is_runner = op.get("tp_done") == "1"
            is_btc_chop = sym == "BTC" and op.get("gear") == "CHOP_BOX"
            pct_i = int(round(bbe.CHOP_SPLIT_TP_RATIO * 100))
            slot_cls = "slot-hold"
            pill_cls = "pill-hold"
            pill_txt = f"🏃 尾倉長抱中 (已鎖{pct_i}%)" if is_runner else f"📌 持倉中 ({'多' if op['direction']=='LONG' else '空'})"
            if is_runner:
                tp_s = f"已鎖 {pct_i}% 利潤（尾倉不設上限）"
                foot_txt = (
                    f"已鎖 ${float(op.get('partial_pnl_usd_num', 0.0)):+.2f} ＋ 尾倉 ${float(op.get('rem_upnl_usd', 0.0)):+.2f} ｜ "
                    f"止損已移保本＋{bbe.CHOP_RUNNER_TRAIL_ATR_MULT:.1f}×日ATR 移動止損（遇大魚/反手自動讓位）。"
                )
            else:
                tp_s = fmt_px(float(op["take_profit"])) if op.get("take_profit") else "長抱不設上限"
                if is_btc_chop:
                    d_int = 1 if op["direction"] == "LONG" else -1
                    split_hint = (
                        f"順大環境/中性：到對邊先鎖 {pct_i}% 留尾倉追趨勢"
                        if bbe.should_split_chop_tp(d_int, s.macro_regime)
                        else "逆大環境：到對邊 100% 全平落袋不戀戰"
                    )
                    foot_txt = f"止盈目標：{tp_s} ｜ {split_hint}。"
                else:
                    foot_txt = f"止盈目標：{tp_s} ｜ 已持倉中不重複開新單。"
            body = f"""
            <div class="entry-mini-grid">
              <div class="entry-mini-kv"><span>方向 / 策略</span><strong>{'做多' if op['direction']=='LONG' else '做空'} · {esc_fn(op['strategy'])}</strong></div>
              <div class="entry-mini-kv"><span>進場價</span><strong>{fmt_px(float(op['entry_price']))}</strong></div>
              <div class="entry-mini-kv"><span>當前止損</span><strong>{fmt_px(float(op['current_sl']))}</strong></div>
              <div class="entry-mini-kv"><span>止盈 / 浮動損益</span><strong class="{'pos' if op['upnl_usd']>=0 else 'neg'}">{op['upnl_usd']:+.2f}$ ({op['upnl_r']:+.2f}R)</strong></div>
            </div>
            <div class="muted" style="font-size:0.72rem;">{foot_txt}</div>"""
        elif pe is not None:
            is_l = pe.direction == "LONG"
            slot_cls = "slot-long" if is_l else "slot-short"
            pill_cls = "pill-go-long" if is_l else "pill-go-short"
            pill_txt = "🔥 立刻做多" if is_l else "🔥 立刻做空"
            tp_s = fmt_px(pe.take_profit) if pe.take_profit else "不設上限長抱"
            body = f"""
            <div class="entry-mini-grid">
              <div class="entry-mini-kv"><span>進場價 / 策略</span><strong>{fmt_px(pe.entry_price)} ({esc_fn(pe.strategy)})</strong></div>
              <div class="entry-mini-kv"><span>初始止損</span><strong class="neg">{fmt_px(pe.initial_sl)}</strong></div>
              <div class="entry-mini-kv"><span>止盈目標</span><strong class="pos">{tp_s}</strong></div>
              <div class="entry-mini-kv"><span>建議倉位 / 風險</span><strong class="cyan">{pe.qty:.5f} {sym} (${pe.risk_usd:,.2f})</strong></div>
            </div>
            <div class="muted" style="font-size:0.72rem;">{esc_fn(pe.sl_note)}</div>"""
        else:
            slot_cls = ""
            if s.action == "BLACKOUT":
                pill_cls, pill_txt = "pill-stop", "🚨 鎖倉暫停開單"
            elif s.action == "HOLIDAY":
                pill_cls, pill_txt = "pill-stop", "⏸ 休市暫停開單"
            else:
                pill_cls, pill_txt = "pill-wait", "⏸ 目前不開單"

            # Row 1: Mode & Position
            if sym == "BTC":
                if s.in_bf_regime:
                    mode_txt = f"大魚{'多' if s.bf_dir==1 else '空'}燈模式"
                    if s.bf_dir == 1 and not s.above_ema20_1d:
                        mode_txt += "（日線在 EMA20 下方，防接飛刀禁開多）"
                elif s.box_active and s.box_lo is not None and s.box_hi is not None:
                    bp = s.box_pos_pct if s.box_pos_pct is not None else 0.0
                    if bp > 100.0:
                        pos_inner = f'已暫時突破箱頂（<strong class="pos">{bp:.0f}%</strong>，待 4H/日線收盤確認破箱）'
                    elif bp < 0.0:
                        pos_inner = f'已暫時跌破箱底（<strong class="neg">{bp:.0f}%</strong>，待 4H/日線收盤確認破箱）'
                    else:
                        pos_inner = f'目前在箱內 <strong class="cyan">{bp:.0f}%</strong> 處'
                    pos_html = f'<span data-btc-box-pos data-box-lo="{s.box_lo:.2f}" data-box-hi="{s.box_hi:.2f}">{pos_inner}</span>'
                    mode_txt = (
                        f"動態箱體 <b>Box #{s.box_id}</b>（{fmt(s.box_lo)} ～ {fmt(s.box_hi)}，寬 {s.box_width_pct:.1f}%）"
                        f"｜{pos_html}"
                    )
                    if s.expectation_bias == "BEARISH":
                        mode_txt += '｜前瞻鎖：<b class="neg num-nw">只做空</b>'
                    elif s.expectation_bias == "BULLISH":
                        mode_txt += '｜前瞻鎖：<b class="pos num-nw">只做多</b>'
                elif s.intraday_break_dir and s.intraday_break_box_lo is not None and s.intraday_break_box_hi is not None:
                    brk_cls = "pos" if s.intraday_break_dir == "UP" else "neg"
                    brk_zh = "向上突破" if s.intraday_break_dir == "UP" else "向下跌破"
                    brk_px_s = fmt_px(s.intraday_break_price) if s.intraday_break_price is not None else "—"
                    mode_txt = (
                        f"⚡ 舊箱體 <b>Box #{s.intraday_break_box_id}</b>（{fmt(s.intraday_break_box_lo)} ～ {fmt(s.intraday_break_box_hi)}）"
                        f"已於今日 4H 收盤<b class=\"{brk_cls}\">{brk_zh}</b>（{brk_px_s}）｜舊箱體即時作廢"
                    )
                else:
                    mode_txt = f"震盪待機・目前無成型箱體（上次破箱已過 {s.days_since_last_box} 天）"
            else:
                if s.in_bf_regime:
                    mode_txt = f"ETH V1 大魚{'多' if s.bf_dir==1 else '空'}燈（緊貼止損 ≤ 1.2%）"
                    if s.bf_dir == 1 and not s.above_ema20_1d:
                        mode_txt += "｜日線破 EMA20 禁開多"
                elif s.expectation_bias == "BEARISH":
                    mode_txt = "ETH V1 前瞻偏空鎖（只做空・已封鎖做多）"
                elif s.expectation_bias == "BULLISH":
                    mode_txt = "ETH V1 前瞻偏多鎖（只做多・已封鎖做空）"
                else:
                    mode_txt = "ETH V1 震盪雙向模式（固定 3R 止盈・緊貼止損・箱緣20%支援插針爆量）"

            # Row 2: Trigger price / condition gate
            if sym == "BTC":
                if s.in_bf_regime:
                    if s.bf_dir == 1 and not s.above_ema20_1d:
                        trig_txt = f"等待日線收盤站回 EMA20（<b>{fmt(s.ema20_1d)}</b>）後，再於 4H 支撐抓 15m 背離＋放量做多。"
                    else:
                        trig_txt = f"大魚{'多' if s.bf_dir==1 else '空'}燈：等待 4H {'支撐' if s.bf_dir==1 else '壓力'}位出現 <b>15m MACD 背離＋放量 ≥ 1.2x</b>（原始止損 ≤ 1.2%）。"
                elif s.box_active and s.box_lo is not None and s.box_hi is not None:
                    cur_px = s.live_price
                    if s.expectation_bias == "BEARISH" and chk.get("exp_bear_zone_lo") is not None:
                        zlo = float(chk["exp_bear_zone_lo"])
                        zhi = float(chk["exp_bear_zone_hi"])
                        xsl = float(chk["exp_bear_sl"])
                        diff = zlo - cur_px
                        dist_s = f"還需漲 <b>+{fmt(diff)} (+{diff/max(cur_px,1)*100:.1f}%)</b>" if diff > 0 else "<b>已在做空區，等訊號確認</b>"
                        trig_txt = f"<span class=\"neg\"><b>做空門檻</b></span>：價格進入上緣 35%（<b>{fmt(zlo)} ～ {fmt(zhi)}</b>）｜{dist_s}｜箱外止損預估 {fmt(xsl)}（已封鎖做多）"
                    elif s.expectation_bias == "BULLISH" and chk.get("exp_bull_zone_hi") is not None:
                        zlo = float(chk["exp_bull_zone_lo"])
                        zhi = float(chk["exp_bull_zone_hi"])
                        xsl = float(chk["exp_bull_sl"])
                        diff = cur_px - zhi
                        dist_s = f"還需跌 <b>-{fmt(diff)} (-{diff/max(cur_px,1)*100:.1f}%)</b>" if diff > 0 else "<b>已在做多區，等訊號確認</b>"
                        trig_txt = f"<span class=\"pos\"><b>做多門檻</b></span>：價格進入下緣 35%（<b>{fmt(zlo)} ～ {fmt(zhi)}</b>）｜{dist_s}｜箱外止損預估 {fmt(xsl)}（已封鎖做空）"
                    elif chk.get("short_min_px") is not None and chk.get("long_max_px") is not None:
                        s_min = float(chk["short_min_px"])
                        l_max = float(chk["long_max_px"])
                        s_sl = float(chk["short_sl"])
                        l_sl = float(chk["long_sl"])
                        break_lo = float(chk.get("break_lo", s.box_lo * (1.0 - bbe.BOX_BREAK_BUF_PCT / 100.0)))
                        break_hi = float(chk.get("break_hi", s.box_hi * (1.0 + bbe.BOX_BREAK_BUF_PCT / 100.0)))
                        if s_min > s.box_hi:
                            s_line = f"<span class=\"neg\">做空 ≥1.2R</span>：目前日ATR過寬，箱頂 {fmt(s.box_hi)} 仍不足 1.2R（需 > {fmt(s_min)}）"
                        else:
                            if cur_px > break_hi:
                                ds_s = "已超出破箱上限（待確認破箱，禁開箱內空單）"
                            elif cur_px > s.box_hi:
                                ds_s = "已暫破箱頂（僅剩緩衝區，慎防破箱）"
                            elif cur_px >= s_min:
                                ds_s = "已達做空價區"
                            else:
                                ds = s_min - cur_px
                                ds_s = f"還差 +{fmt(ds)} (+{ds/max(cur_px,1)*100:.1f}%)"
                            s_line = (
                                f"<span class=\"neg\"><b>做空門檻</b></span>：價格需在 <b>{fmt(s_min)} ～ {fmt(break_hi)}</b>"
                                f"（<span data-btc-short-dist data-smin=\"{s_min:.2f}\" data-box-hi=\"{s.box_hi:.2f}\" data-break-hi=\"{break_hi:.2f}\">{ds_s}</span>"
                                f"｜箱外止損 {fmt(s_sl)}）"
                            )
                        if l_max < s.box_lo:
                            l_line = f"<span class=\"pos\">做多 ≥1.2R</span>：目前日ATR過寬，箱底 {fmt(s.box_lo)} 仍不足 1.2R（需 < {fmt(l_max)}）"
                        else:
                            if cur_px < break_lo:
                                dl_s = "已跌破破箱下限（待確認破箱，禁開箱內多單）"
                            elif cur_px < s.box_lo:
                                dl_s = "已暫破箱底（僅剩緩衝區，慎防破箱）"
                            elif cur_px <= l_max:
                                dl_s = "已達做多價區"
                            else:
                                dl = cur_px - l_max
                                dl_s = f"還差 -{fmt(dl)} (-{dl/max(cur_px,1)*100:.1f}%)"
                            l_line = (
                                f"<span class=\"pos\"><b>做多門檻</b></span>：價格需在 <b>{fmt(break_lo)} ～ {fmt(l_max)}</b>"
                                f"（<span data-btc-long-dist data-lmax=\"{l_max:.2f}\" data-box-lo=\"{s.box_lo:.2f}\" data-break-lo=\"{break_lo:.2f}\">{dl_s}</span>"
                                f"｜箱外止損 {fmt(l_sl)}）"
                            )
                        fast_line = ""
                        if chk.get("fast_short_px") is not None and chk.get("fast_long_px") is not None and chk.get("fast_edge_pct"):
                            fe_pct = int(round(float(chk["fast_edge_pct"])))
                            fs_px = float(chk["fast_short_px"])
                            fl_px = float(chk["fast_long_px"])
                            fast_out_note = "（目前在箱外，不觸發快攻）" if (cur_px < s.box_lo or cur_px > s.box_hi) else ""
                            fast_line = (
                                f'<div class="muted" style="margin-top:4px;font-size:0.75rem;">'
                                f'⚡ 箱緣 {fe_pct}% 快攻（須在箱內、免等 4H、需 15m 緊貼背離 ≤1.2%）：'
                                f'空 <b>{fmt(fs_px)} ～ {fmt(s.box_hi)}</b> ｜ 多 <b>{fmt(s.box_lo)} ～ {fmt(fl_px)}</b>'
                                f'<span data-btc-fast-note data-box-lo="{s.box_lo:.2f}" data-box-hi="{s.box_hi:.2f}">{fast_out_note}</span></div>'
                            )
                        trig_txt = f"<div>{s_line}</div><div style=\"margin-top:3px;\">{l_line}</div>{fast_line}"
                    else:
                        trig_txt = "等待價格來到箱體上下緣並出現 48h 雙重確認。"
                elif s.intraday_break_dir:
                    trig_txt = (
                        f"舊箱體已破箱作廢，等待日線收盤確認並重新橫盤 ≥ {bbe.BOX_MIN_DAYS} 天"
                        f"（寬度 {bbe.BOX_MIN_WIDTH_PCT:.1f}%～{bbe.BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體，或等待大魚雷達亮燈。"
                    )
                else:
                    trig_txt = f"等待日線橫盤 ≥ {bbe.BOX_MIN_DAYS} 天（寬度 {bbe.BOX_MIN_WIDTH_PCT:.1f}%～{bbe.BOX_MAX_WIDTH_PCT:.0f}%）成型新箱體，或大魚雷達亮燈。"
            else:
                if s.in_bf_regime:
                    if s.bf_dir == 1 and not s.above_ema20_1d:
                        trig_txt = f"等待 ETH 日線收盤站回 EMA20（<b>{fmt(s.ema20_1d)}</b>）後，再於 4H 支撐抓緊貼 15m 背離做多。"
                    else:
                        trig_txt = f"等待 ETH 4H {'支撐' if s.bf_dir==1 else '壓力'}出現 <b>15m MACD 背離＋放量</b>（原始止損 ≤ 1.2%）。"
                elif s.expectation_bias in ("BEARISH", "BULLISH"):
                    side_zh = "做空" if s.expectation_bias == "BEARISH" else "做多"
                    trig_txt = f"等待 ETH 4H 關鍵位出現 <b>{side_zh}方向緊貼 15m 背離（止損 ≤ 1.2%）</b>或 48h 雙重確認。"
                else:
                    trig_txt = "等待 48h 內同時出現 <b>15m MACD 背離 ＋ 4H 2B/1-2-3</b> 雙重確認（固定 3R）。"

            # Row 3: 48h confirmation lights (when not in Big Fish mode)
            if not s.in_bf_regime and (sym == "ETH" or s.box_active):
                if s.expectation_bias in ("BEARISH", "BULLISH"):
                    confirm_lbl = "③ 48 小時訊號進度（偏鎖中：緊貼 15m 背離或雙重確認皆可）"
                elif sym == "BTC" and s.box_active and chk.get("fast_edge_pct"):
                    confirm_lbl = f"③ 48 小時確認進度（箱內須雙重確認；上下緣 {int(round(float(chk['fast_edge_pct'])))}% 緊貼 15m 背離免等 4H）"
                else:
                    confirm_lbl = "③ 48 小時雙重確認進度（兩個都要亮同方向才開單）"
                confirm_row = f"""
                <div class="entry-cond-row">
                  <span class="entry-cond-lbl">{confirm_lbl}</span>
                  <div>{_dual_confirm_pills(chk)}</div>
                </div>"""
            else:
                confirm_row = ""

            body = f"""
            <div class="entry-cond-list">
              <div class="entry-cond-row"><span class="entry-cond-lbl">① 目前模式與位置</span>{mode_txt}</div>
              <div class="entry-cond-row"><span class="entry-cond-lbl">② 什麼時候才開單？（觸發門檻）</span>{trig_txt}</div>
              {confirm_row}
            </div>"""

        conflict_warn_html = ""
        if coin_catalysts is not None and coin_catalysts.breaking_24h:
            bp_val = s.box_pos_pct
            in_box_top = bool(sym == "BTC" and s.box_active and bp_val is not None and 65.0 <= bp_val <= 100.0)
            in_box_bot = bool(sym == "BTC" and s.box_active and bp_val is not None and 0.0 <= bp_val <= 35.0)
            is_short_pos = (op is not None and op["direction"] == "SHORT") or (pe is not None and pe.direction == "SHORT")
            is_long_pos = (op is not None and op["direction"] == "LONG") or (pe is not None and pe.direction == "LONG")
            bearish_exp = is_short_pos or s.expectation_bias == "BEARISH" or in_box_top
            bullish_exp = is_long_pos or s.expectation_bias == "BULLISH" or in_box_bot
            rel_high = [it for it in coin_catalysts.breaking_24h if it.severity == "HIGH" and it.symbol == sym]
            rel_high.extend([it for it in coin_catalysts.breaking_24h if it.severity == "HIGH" and it.symbol == "MARKET"])
            bear_hit = next((it for it in rel_high if it.impact == "BEARISH"), None)
            bull_hit = next((it for it in rel_high if it.impact == "BULLISH"), None)
            macro_reg = (macro_regime or "NEUTRAL").strip().upper()

            if bear_hit is not None:
                v_lbl, _ = qx._catalyst_verdict_badge(bear_hit.impact, bear_hit.severity)
                h_t = bear_hit.title_zh or bear_hit.title
                if macro_reg == "RISK_OFF":
                    if not is_short_pos:
                        conflict_warn_html = (
                            f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>順勢利空警示（{esc_fn(v_lbl)}）</b>：'
                            f'{esc_fn(bear_hit.category_zh)} — {esc_fn(h_t[:68])}（大環境偏空與利空共振：下跌較有延續力，切勿盲目接飛刀；逆勢多單達目標即落袋）</div>'
                        )
                elif macro_reg == "RISK_ON":
                    conflict_warn_html = (
                        f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>反向警示（{esc_fn(v_lbl)}）</b>：'
                        f'{esc_fn(bear_hit.category_zh)} — {esc_fn(h_t[:68])}（大環境偏多與利空衝突：提防短線洗盤急殺撐不久，逆勢空單達目標即落袋）</div>'
                    )
                elif bullish_exp:
                    conflict_warn_html = (
                        f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>利空警示（{esc_fn(v_lbl)}）</b>：'
                        f'{esc_fn(bear_hit.category_zh)} — {esc_fn(h_t[:68])}（短線出現重大利空，低位接多留意破箱與止損風險）</div>'
                    )

            if not conflict_warn_html and bull_hit is not None:
                v_lbl, _ = qx._catalyst_verdict_badge(bull_hit.impact, bull_hit.severity)
                h_t = bull_hit.title_zh or bull_hit.title
                if macro_reg == "RISK_ON":
                    if not is_long_pos:
                        conflict_warn_html = (
                            f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>順勢利多警示（{esc_fn(v_lbl)}）</b>：'
                            f'{esc_fn(bull_hit.category_zh)} — {esc_fn(h_t[:68])}（大環境偏多與利多共振：上漲較有延續力，切勿盲目摸頂做空；逆勢空單達目標即落袋）</div>'
                        )
                elif macro_reg == "RISK_OFF":
                    conflict_warn_html = (
                        f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>反向警示（{esc_fn(v_lbl)}）</b>：'
                        f'{esc_fn(bull_hit.category_zh)} — {esc_fn(h_t[:68])}（大環境偏空與利多衝突：提防短線軋空撐不久，逆勢多單達目標即落袋）</div>'
                    )
                elif bearish_exp:
                    conflict_warn_html = (
                        f'<div class="cat-warn" style="margin-top:8px;">⚠️ <b>利多警示（{esc_fn(v_lbl)}）</b>：'
                        f'{esc_fn(bull_hit.category_zh)} — {esc_fn(h_t[:68])}（短線出現重大利多，高位放空留意突破與止損風險）</div>'
                    )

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
          {conflict_warn_html}
        </div>"""

    btc_slot = _slot_card("BTC", snap, btc_op, 1)
    eth_slot = _slot_card("ETH", eth_snap, eth_op, 2)

    return f"""
    <section class="entry-hero {hero_cls}" id="top-entry-hero" aria-label="即時開單決策雷達">
      <div class="entry-hero-head">
        <div>
          <div class="entry-hero-title">{hero_title}</div>
          <div class="entry-hero-sub">{hero_sub}</div>
        </div>
        <div class="entry-quick-links">
          <a class="btn" href="#sig-card-BTC">↓ BTC 箱體細節</a>
          <a class="btn" href="#sig-card-ETH">↓ ETH 引擎細節</a>
          <button type="button" class="btn" onclick="switchTab('ledger', true)">↓ 實盤帳本</button>
        </div>
      </div>
      <div class="entry-hero-grid">
        {btc_slot}
        {eth_slot}
      </div>
    </section>
    """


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
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot],
    vix_snap: Optional[qx.VixSnapshot],
    blackout: BlackoutStatus,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot],
    btc_4h_df: pd.DataFrame,
    market_shocks: Optional[qx.MarketShockSnapshot] = None,
) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    esc = html.escape
    updated_tw = fmt_tw(now_utc)
    latest_bar_tw = fmt_tw(snap.last_bar_close_utc)
    bar_4h_close_utc = snap.last_bar_close_utc.replace(
        minute=0, second=0, microsecond=0, hour=(snap.last_bar_close_utc.hour // 4) * 4
    )
    bar_4h_tw = fmt_tw(bar_4h_close_utc)
    eth_latest_bar_tw = fmt_tw(eth_snap.last_bar_close_utc)
    gear_txt, gear_cls = _gear_zh(snap.gear_code)
    eth_gear_txt, eth_gear_cls = _eth_gear_zh(eth_snap.gear_code)

    # Top Entry Decision Box (replaces single-line callout)
    btc_op = btc_stats["open_pos"]
    eth_op = eth_stats["open_pos"]
    top_entry_hero_html = _render_top_entry_hero_html(
        snap, eth_snap, btc_stats, eth_stats, blackout, esc,
        coin_catalysts=coin_catalysts, macro_regime=macro_snap.lag1_regime, now_utc=now_utc,
    )
    playbook = _build_macro_news_playbook(macro_snap, coin_catalysts, market_shocks)
    playbook_strip_html = _render_macro_news_playbook_strip_html(playbook, esc)
    market_shocks_html = qx.render_market_microstructure_strip_html(market_shocks)
    breaking_catalysts_html = qx.render_breaking_catalysts_strip_html(coin_catalysts, snap, eth_snap)

    # Original top macro diff & next event forecast cards (red/green BTC light chart removed as requested)
    top_macro_diff_html = qx.render_top_macro_diff_card_html(
        radar_snap,
        gold_radar=gold_radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
        bar_key=bar_4h_tw,
        persist=True,
        btc_4h_df=None,
        include_trend_chart=False,
    )
    next_event_forecast_html = qx.render_next_event_forecast_card_html(
        blackout=blackout,
        now_utc=now_utc,
        radar=radar_snap,
        gold_radar=gold_radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
    )

    # Original spatiotemporal & gold macro radar banners (telemetry only — zero GOLD orders!)
    radar_banner_html = qx.render_spatiotemporal_radar_banner_html(
        radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
        bar_key=bar_4h_tw,
        persist=False,
        gold_radar=gold_radar_snap,
    )
    gold_radar_banner_html = qx.render_gold_macro_radar_banner_html(gold_radar_snap)

    # Original Calendar Digest (latest released event + next event + Fed Speak hourly headlines)
    rel_ev = blackout.latest_released_event
    next_disp_ev = blackout.next_watch_event or blackout.next_event
    digest_rows_html: List[str] = []
    if rel_ev:
        digest_rows_html.append(
            f'<div style="margin-bottom:6px;">📌 <strong>最新已公布重磅：</strong>{esc(rel_ev.display_title)}'
            f'（{esc(rel_ev.event_tw_str)}）｜實際 <strong>{esc(rel_ev.actual)}</strong>'
            f' · 預期 {esc(rel_ev.forecast)} · 前值 {esc(rel_ev.previous)}'
            f' → <span class="cyan">{esc(rel_ev.verdict_zh)}</span></div>'
        )
    if next_disp_ev:
        digest_rows_html.append(
            f'<div style="margin-bottom:6px;">⏰ <strong>下一個重要事件：</strong>{esc(next_disp_ev.display_title)}'
            f'（{esc(next_disp_ev.event_tw_str)}｜{esc(next_disp_ev.impact)}）'
            f'｜預期 {esc(next_disp_ev.forecast)} · 前值 {esc(next_disp_ev.previous)}</div>'
        )
    fs_snap = radar_snap.fed_speak if (radar_snap is not None and radar_snap.fed_speak is not None) else None
    if fs_snap is not None:
        fs_headlines = ""
        if fs_snap.items:
            top_items = [
                f'<span style="display:inline-block;margin:2px 8px 2px 0;font-size:0.74rem;color:#cbd5e1;">'
                f'<span class="badge {fi.tone_cls}" style="font-size:0.66rem;">{esc(fi.tone_label_zh)}</span> '
                f'{esc(fi.speaker)}：{esc(fi.title[:70])}（{esc(fi.published_tw_str)}）</span>'
                for fi in fs_snap.items[:3]
            ]
            fs_headlines = '<div style="margin-top:4px;">' + "".join(top_items) + "</div>"
        digest_rows_html.append(
            f'<div>🎙️ <strong>聯準會談話即時解讀（每小時自動抓取更新）：</strong>'
            f'<span class="badge {fs_snap.badge_cls}">{esc(fs_snap.stance_label_zh)}</span> '
            f'{esc(fs_snap.summary_zh)}{fs_headlines}</div>'
        )
    calendar_digest_html = (
        f'<div class="card" style="margin-bottom:12px;border-color:rgba(56,189,248,0.35);background:rgba(15,23,42,0.85);">'
        f'<div class="sec-head" style="margin-bottom:8px;"><h2>📰 重要事件與聯準會談話即時解讀（每小時自動更新）</h2></div>'
        f'<div style="font-size:0.82rem;line-height:1.6;">{"".join(digest_rows_html)}</div></div>'
        if digest_rows_html else ""
    )

    # Original Wall Street Macro cards + VIX card (verbatim format)
    macro_cards: List[str] = []
    for ticker, comp in macro_snap.components.items():
        sc = comp["score"]
        sc_cls = "pos" if sc > 0 else ("neg" if sc < 0 else "muted")
        roc5_cls = "pos" if comp["roc5_pct"] >= 0 else "neg"
        val_str = f"{comp['close']:,.2f} {comp['unit']}".strip()
        st_zh, gd_zh = qx.explain_macro_component_zh(ticker, comp["close"], comp["ma20"], comp["roc5_pct"], sc)
        macro_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <div><div class="ticker-name">{esc(comp['label'])}</div><div class="ticker-code">代號 {esc(ticker)}</div></div>
            <span class="score-pill {sc_cls}">貢獻 {sc:+.1f} / ±{comp['max_abs']:.0f} 分</span>
          </div>
          <div class="macro-price">{val_str}</div>
          <div style="margin-bottom:6px;"><span class="badge {'badge-green' if sc > 0 else ('badge-red' if sc < 0 else 'badge-amber')}">{esc(st_zh)}</span></div>
          <div class="macro-meta">
            <span>5日漲跌 <strong class="{roc5_cls}">{comp['roc5_pct']:+.2f}%</strong></span>
            <span>離20日均線 <strong>{comp['vs_ma20_pct']:+.2f}%</strong></span>
          </div>
          <div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {esc(gd_zh)}</div>
        </div>
        """)
    if vix_snap is not None:
        v_roc_cls = "neg" if vix_snap.roc5_pct > 0 else "pos"
        v_vs_ma = ((vix_snap.close / vix_snap.ma20 - 1.0) * 100.0) if vix_snap.ma20 else 0.0
        macro_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <div><div class="ticker-name">華爾街 VIX 恐慌指數</div><div class="ticker-code">代號 ^VIX</div></div>
            <span class="badge {vix_snap.badge_cls}">{esc(vix_snap.level_zh)}</span>
          </div>
          <div class="macro-price">{vix_snap.close:.2f}</div>
          <div class="macro-meta">
            <span>5日變動 <strong class="{v_roc_cls}">{vix_snap.roc5_pct:+.2f}%</strong></span>
            <span>離20日均線 <strong>{v_vs_ma:+.2f}%</strong></span>
          </div>
          <div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {esc(vix_snap.plain_guide)}</div>
        </div>
        """)

    regime_label = qx.regime_zh_short(macro_snap.lag1_regime)
    regime_cls = "badge-green" if macro_snap.lag1_regime == "RISK_ON" else ("badge-red" if macro_snap.lag1_regime == "RISK_OFF" else "badge-amber")
    score_pct = max(0.0, min(100.0, (macro_snap.lag1_score + 8.0) / 16.0 * 100.0))

    # Original interactive calendar (now promoted onto homepage with per-event scenarios)
    interactive_calendar_html = qx.render_interactive_calendar_html(blackout.calendar_items, now_utc, radar=radar_snap)
    active_dir_map: Dict[str, str] = {}
    if btc_op is not None:
        active_dir_map["BTC"] = btc_op["direction"]
    if eth_op is not None:
        active_dir_map["ETH"] = eth_op["direction"]
    coin_catalysts_section_html = qx.render_coin_catalysts_section_html(coin_catalysts, active_dir_map)
    cat_tab_cnt = len(coin_catalysts.breaking_24h) if coin_catalysts else 0
    btc_cat_inline = qx.render_coin_catalyst_inline_html("BTC", coin_catalysts, active_dir_map.get("BTC", ""))
    eth_cat_inline = qx.render_coin_catalyst_inline_html("ETH", coin_catalysts, active_dir_map.get("ETH", ""))
    system_guide_html = qx.render_system_guide_html()

    # BTC-ONLY Main Entry & Dynamic Shifting Box Card (replaces old GOLD/SOL/ETH/bStocks cards)
    if snap.box_active and snap.box_lo is not None and snap.box_hi is not None:
        raw_bp = snap.box_pos_pct if snap.box_pos_pct is not None else 50.0
        bp = max(0.0, min(100.0, raw_bp))
        if raw_bp > 100.0:
            box_badge_cls, box_badge_txt = "badge-amber", f"⚠️ 暫時突破箱頂 ({raw_bp:.0f}%，待 4H/日線確認)"
        elif raw_bp < 0.0:
            box_badge_cls, box_badge_txt = "badge-amber", f"⚠️ 暫時跌破箱底 ({raw_bp:.0f}%，待 4H/日線確認)"
        else:
            box_badge_cls, box_badge_txt = "badge-green", f"寬度 {snap.box_width_pct:.1f}% ｜ 箱內 {bp:.0f}% 處"
        box_block = f"""
        <div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:rgba(16,185,129,0.08);border:1px solid rgba(16,185,129,0.35);">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
            <strong>✅ 動態平移箱體成型中（Box #{snap.box_id}）</strong>
            <span class="badge {box_badge_cls}">{box_badge_txt}</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.84rem;margin:8px 0 4px;">
            <span>下緣 <b>${snap.box_lo:,.1f}</b></span>
            <span>上緣 <b>${snap.box_hi:,.1f}</b></span>
          </div>
          <div class="gauge-wrap" style="margin:6px 0;"><div class="gauge-pin" style="left:{bp:.1f}%;background:var(--cyan);"></div></div>
          <div class="muted" style="font-size:0.74rem;">4H 或日線收盤若突破 <b>${snap.box_hi*1.008:,.1f}</b> 或跌破 <b>${snap.box_lo*0.992:,.1f}</b>，舊箱體立刻作廢重畫。</div>
        </div>"""
    elif snap.intraday_break_dir and snap.intraday_break_box_lo is not None and snap.intraday_break_box_hi is not None:
        is_up = snap.intraday_break_dir == "UP"
        brk_zh = "向上突破" if is_up else "向下跌破"
        brk_badge_cls = "badge-blue" if is_up else "badge-red"
        brk_bg = "rgba(56,189,248,0.10)" if is_up else "rgba(239,68,68,0.10)"
        brk_bd = "rgba(56,189,248,0.40)" if is_up else "rgba(239,68,68,0.40)"
        brk_px_s = f"${snap.intraday_break_price:,.1f}" if snap.intraday_break_price is not None else "—"
        brk_lvl_s = f"${snap.intraday_break_level:,.1f}" if snap.intraday_break_level is not None else "—"
        box_block = f"""
        <div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:{brk_bg};border:1px solid {brk_bd};">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
            <strong>⚡ 盤中 4H 已{brk_zh}舊箱體（Box #{snap.intraday_break_box_id} 即時作廢）</strong>
            <span class="badge {brk_badge_cls}">4H {brk_zh}</span>
          </div>
          <div style="font-size:0.82rem;margin:6px 0 4px;">
            原區間 <b>${snap.intraday_break_box_lo:,.0f} ～ ${snap.intraday_break_box_hi:,.0f}</b>
            ｜觸發 K 線：<b>{esc(snap.intraday_break_time_tw)}</b> 4H 收盤 <b>{brk_px_s}</b>（門檻 {brk_lvl_s}）
          </div>
          <div class="muted" style="font-size:0.74rem;">舊箱體已作廢並停止箱內交易；待日線收盤確認並重新橫盤 ≥ {bbe.BOX_MIN_DAYS} 天（寬度 {bbe.BOX_MIN_WIDTH_PCT:.1f}%～{bbe.BOX_MAX_WIDTH_PCT:.0f}%）才會成型新箱體。</div>
        </div>"""
    else:
        box_block = f"""
        <div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:rgba(148,163,184,0.08);border:1px solid rgba(148,163,184,0.28);">
          <strong>⏸ 目前無乾淨動態箱體</strong>
          <span class="muted" style="font-size:0.78rem;margin-left:8px;">上次破箱日：{esc(snap.last_box_end)}（已過 {snap.days_since_last_box} 天；需橫盤 ≥ {bbe.BOX_MIN_DAYS} 天、寬度 ≤ {bbe.BOX_MAX_WIDTH_PCT:.0f}%）</span>
        </div>"""

    _box_status_map = {
        "ACTIVE": ("badge-green", "進行中"),
        "UP": ("badge-blue", "向上突破"),
        "DN": ("badge-red", "向下跌破"),
        "UP_4H": ("badge-blue", "4H 向上突破"),
        "DN_4H": ("badge-red", "4H 向下跌破"),
    }
    recent_boxes_rows = "".join(
        f"<tr>"
        f"<td data-label=\"編號\"><strong>Box #{b['id']}</strong></td>"
        f"<td data-label=\"起訖日\" class=\"num-nw\">{esc(b['start'])} ～ {esc(b['end'])}</td>"
        f"<td data-label=\"天數\">{b['days']} 天</td>"
        f"<td data-label=\"下緣～上緣\" class=\"num-nw\">${b['lo']:,.0f} ～ ${b['hi']:,.0f}</td>"
        f"<td data-label=\"寬度\">{b['width_pct']:.1f}%</td>"
        f"<td data-label=\"狀態\"><span class=\"badge {_box_status_map.get(b['break_dir'], ('badge-red', '向下跌破'))[0]}\">{_box_status_map.get(b['break_dir'], ('badge-red', '向下跌破'))[1]}</span></td>"
        f"</tr>"
        for b in reversed(snap.recent_boxes)
    )
    recent_sig_rows = "".join(
        f"<tr>"
        f"<td data-label=\"時間 (UTC+8)\" class=\"num-nw\">{esc(s['time_tw'])}</td>"
        f"<td data-label=\"類型\">{esc(s['type'])}</td>"
        f"<td data-label=\"方向\"><span class=\"badge {'badge-green' if s['dir']=='LONG' else 'badge-red'}\">{'做多' if s['dir']=='LONG' else '做空'}</span></td>"
        f"<td data-label=\"價格\" class=\"num-nw\">${s['price']:,.1f}</td>"
        f"<td data-label=\"原始15m止損\" class=\"num-nw\">${s['orig_sl']:,.1f} ({s['sl_pct']:.2f}%)</td>"
        f"<td data-label=\"過濾結果（是否開單）\" class=\"span-2\"><span class=\"badge {esc(s.get('status_cls', 'badge-slate'))}\">{esc(s.get('status', '未進場：參考訊號'))}</span></td>"
        f"</tr>"
        for s in snap.recent_signals
    ) or '<tr><td colspan="6" class="muted" style="text-align:center;">近 48 小時無訊號</td></tr>'

    # Position detail & Forward expectation bias panels
    pos_detail = _render_pos_detail_html("BTC", btc_op, snap.pending_entry, 1, esc, macro_regime=snap.macro_regime)
    expectation_panel_html = _render_expectation_panel_html(snap, "btc-expectation-bias-panel", esc)

    ema_cls = "pos" if snap.above_ema20_1d else "neg"
    ema_txt = f"昨日收盤 ${snap.last_1d_close:,.0f} 站上 EMA20（可開 BF_LONG）" if snap.above_ema20_1d else f"昨日收盤 ${snap.last_1d_close:,.0f} 跌破 EMA20（防接飛刀，禁開 BF_LONG）"
    btc_main_card_html = f"""
    <div class="card" id="sig-card-BTC" data-symbol="BTC" data-inst="BTCUSDT" style="margin-bottom:14px;border-color:rgba(56,189,248,0.4);">
      <div class="card-top" style="flex-wrap:wrap;gap:8px;">
        <div>
          <div class="ticker-name" style="font-size:1.12rem;">BTCUSDT 動態平移箱體 × 大魚雷達 <span class="badge badge-blue" style="margin-left:6px;">子帳本 {bbe.BTC_ALLOC_PCT*100:.0f}% (${btc_stats['base_capital']:,.0f})</span></div>
          <div class="ticker-code">新版動態箱體主戰：震盪 {CHOP_RISK_PCT*100:.0f}% (50/50 順勢拆單) / 前瞻偏鎖 {bbe.EXP_RISK_PCT*100:.0f}% / 大魚 {BF_RISK_PCT*100:.0f}% ｜ 2年 +232.5% (-13.1%) ・ 5年 +535.9% (-15.9%)</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <span class="badge {gear_cls}">{gear_txt}</span>
          <span class="macro-price" id="live-px-BTC" style="margin:0;font-size:1.25rem;">${snap.live_price:,.1f}</span>
          <span class="live-chg muted" id="live-chg-BTC">15m 收盤</span>
        </div>
      </div>
      <div class="macro-meta" style="margin-top:6px;flex-wrap:wrap;gap:12px;">
        <span>日線 20 日均線：<b>${snap.ema20_1d:,.0f}</b> <strong class="{ema_cls}">({ema_txt})</strong></span>
        <span>日線 14 日波動 (ATR)：<b>${snap.atr_1d:,.0f}</b> ({snap.atr_1d/snap.last_close*100:.2f}%)</span>
        <span>子帳本淨值：<b>${btc_stats['mtm_equity']:,.2f}</b> ｜ 最新 15m：<b>{esc(latest_bar_tw)}</b></span>
      </div>
      {expectation_panel_html}
      {pos_detail}
      {box_block}
      {f'<div style="margin-top:8px;">{btc_cat_inline}</div>' if btc_cat_inline else ''}
      <div style="display:flex;flex-direction:column;gap:12px;margin-top:12px;">
        <div class="table-wrap">
          <div class="muted" style="font-size:0.78rem;margin-bottom:6px;padding:8px 10px 0;"><strong>最近 6 個動態平移箱體紀錄</strong></div>
          <table class="resp-table">
            <thead><tr><th>編號</th><th>起訖日</th><th>天數</th><th>下緣～上緣</th><th>寬度</th><th>狀態</th></tr></thead>
            <tbody>{recent_boxes_rows}</tbody>
          </table>
        </div>
        <div class="table-wrap">
          <div class="muted" style="font-size:0.78rem;margin-bottom:6px;padding:8px 10px 0;"><strong>近 48 小時 BTC 原始技術訊號（未過濾原料・不代表實際開單）</strong></div>
          <table class="resp-table">
            <thead><tr><th>時間 (UTC+8)</th><th>類型</th><th>方向</th><th>價格</th><th>原始15m止損</th><th>過濾結果（是否開單）</th></tr></thead>
            <tbody>{recent_sig_rows}</tbody>
          </table>
        </div>
      </div>
    </div>
    """

    # ETHUSDT Old V1 Champion Card (Shares BTC Big Fish Radar + Forward Expectation Bias Gate)
    eth_pos_detail = _render_pos_detail_html("ETH", eth_op, eth_snap.pending_entry, 2, esc)
    eth_exp_panel_html = _render_expectation_panel_html(eth_snap, "eth-expectation-bias-panel", esc)
    eth_ema_cls = "pos" if eth_snap.above_ema20_1d else "neg"
    eth_ema_txt = f"昨日收盤 ${eth_snap.last_1d_close:,.1f} 站上 EMA20（可開 BF_LONG）" if eth_snap.above_ema20_1d else f"昨日收盤 ${eth_snap.last_1d_close:,.1f} 跌破 EMA20（防接飛刀，禁開 BF_LONG）"
    eth_sig_rows = "".join(
        f"<tr>"
        f"<td data-label=\"時間 (UTC+8)\" class=\"num-nw\">{esc(s['time_tw'])}</td>"
        f"<td data-label=\"類型\">{esc(s['type'])}</td>"
        f"<td data-label=\"方向\"><span class=\"badge {'badge-green' if s['dir']=='LONG' else 'badge-red'}\">{'做多' if s['dir']=='LONG' else '做空'}</span></td>"
        f"<td data-label=\"價格\" class=\"num-nw\">${s['price']:,.2f}</td>"
        f"<td data-label=\"原始15m止損\" class=\"num-nw\">${s['orig_sl']:,.2f} ({s['sl_pct']:.2f}%)</td>"
        f"<td data-label=\"過濾結果（是否開單）\" class=\"span-2\"><span class=\"badge {esc(s.get('status_cls', 'badge-slate'))}\">{esc(s.get('status', '未進場：參考訊號'))}</span></td>"
        f"</tr>"
        for s in eth_snap.recent_signals
    ) or '<tr><td colspan="6" class="muted" style="text-align:center;">近 48 小時無訊號</td></tr>'
    eth_main_card_html = f"""
    <div class="card" id="sig-card-ETH" data-symbol="ETH" data-inst="ETHUSDT" style="margin-bottom:14px;border-color:rgba(167,139,250,0.45);">
      <div class="card-top" style="flex-wrap:wrap;gap:8px;">
        <div>
          <div class="ticker-name" style="font-size:1.12rem;">ETHUSDT 舊版 V1 專精引擎（緊貼 A ＋ 震盪 C 3R）<span class="badge badge-cyan" style="margin-left:6px;">子帳本 {bbe.ETH_ALLOC_PCT*100:.0f}% (${eth_stats['base_capital']:,.0f})</span></div>
          <div class="ticker-code">共用 BTC 大魚雷達：震盪 {bbe.ETH_CHOP_RISK_PCT*100:.0f}% (3R) / 前瞻偏鎖 {bbe.ETH_EXP_RISK_PCT*100:.1f}% / 大魚 {bbe.ETH_BF_RISK_PCT*100:.0f}% (止損 ≤1.2%) ｜ 2年 +429.4% (-13.7%) ・ 5年 +844.0% (-20.0%)（箱緣20%插針爆量≥1.5x）</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <span class="badge {eth_gear_cls}">{eth_gear_txt}</span>
          <span class="macro-price" id="live-px-ETH" style="margin:0;font-size:1.25rem;">${eth_snap.live_price:,.2f}</span>
          <span class="live-chg muted" id="live-chg-ETH">15m 收盤</span>
        </div>
      </div>
      <div class="macro-meta" style="margin-top:6px;flex-wrap:wrap;gap:12px;">
        <span>ETH 日線 20 日均線：<b>${eth_snap.ema20_1d:,.1f}</b> <strong class="{eth_ema_cls}">({eth_ema_txt})</strong></span>
        <span>ETH 日線 14 日波動 (ATR)：<b>${eth_snap.atr_1d:,.1f}</b> ({eth_snap.atr_1d/eth_snap.last_close*100:.2f}%)</span>
        <span>子帳本淨值：<b>${eth_stats['mtm_equity']:,.2f}</b> ｜ 最新 15m：<b>{esc(eth_latest_bar_tw)}</b></span>
      </div>
      {eth_exp_panel_html}
      {eth_pos_detail}
      <div style="margin-top:10px;padding:9px 12px;border-radius:10px;background:rgba(167,139,250,0.08);border:1px solid rgba(167,139,250,0.32);font-size:0.78rem;line-height:1.5;">
        <strong>💡 為什麼 ETH 用舊版 V1 而不用箱體外寬止損？</strong> ETH 箱體寬達 10%～15%，拉寬止損會把倉位縮成 1/5（2026-10 大空單只剩 +8.59R）；維持舊版 V1 緊貼 15m 壓力/支撐（≤1.2%），同一段暴跌直接吃 <b>+42.32R</b>。搭配 BTC 新版箱體（50/50 順勢拆單）50/50 混搭：2年 <b>+331.1%</b>、5年 <b>+714.2%</b>（ETH 箱緣20%插針爆量≥1.5x 升級）。
      </div>
      {f'<div style="margin-top:8px;">{eth_cat_inline}</div>' if eth_cat_inline else ''}
      <div class="table-wrap" style="margin-top:12px;">
        <div class="muted" style="font-size:0.78rem;margin-bottom:6px;padding:8px 10px 0;"><strong>近 48 小時 ETH 原始技術訊號（未過濾原料・不代表實際開單）</strong></div>
        <table class="resp-table">
          <thead><tr><th>時間 (UTC+8)</th><th>類型</th><th>方向</th><th>價格</th><th>原始15m止損</th><th>過濾結果（是否開單）</th></tr></thead>
          <tbody>{eth_sig_rows}</tbody>
        </table>
      </div>
    </div>
    """

    # Ledger table rows (BTCUSDT + ETHUSDT independent sub-accounts)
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
            st_cls = "badge-green"
            st_txt = f"尾倉長抱 (已鎖{int(round(bbe.CHOP_SPLIT_TP_RATIO*100))}%)"
            p_val = float(r.get("partial_pnl_usd") or 0.0)
            pnl_html = f'<span class="{"pos" if p_val>=0 else "neg"}">已鎖 ${p_val:+.2f}</span> <span class="muted">尾倉持倉中</span>'
        else:
            st_cls = "badge-blue" if st == "OPEN" else "badge-slate"
            st_txt = "持倉中" if st == "OPEN" else "已結算"
            pnl_html = f'<span class="{"pos" if float(r["realized_pnl_usd"])>=0 else "neg"}">${float(r["realized_pnl_usd"]):+.2f} ({r["realized_r"]}R)</span>' if r.get("realized_pnl_usd") else '<span class="muted">持倉中</span>'
        tp_s = f"${float(r['take_profit']):,.{dec}f}" if r.get("take_profit") else "長抱"
        ex_px_s = f"${float(r['exit_price']):,.{dec}f}" if r.get("exit_price") else "—"
        fee_s = f"${float(r['fee_usd']):.2f}" if r.get("fee_usd") else "—"
        cum_s = f"${float(r['cum_pnl_usd']):+.2f}" if r.get("cum_pnl_usd") else "—"
        ledger_body_parts.append(
            f'<tr data-status="{esc(st)}">'
            f'<td data-label="狀態"><span class="badge {st_cls}">{st_txt}</span></td>'
            f'<td data-label="幣種 / 方向" class="span-2"><strong>{esc(row_sym)}</strong> <span class="badge {d_cls}">{d_zh}</span> <span class="muted">{esc(r.get("gear",""))}</span></td>'
            f'<td data-label="進場時間 (UTC+8)" class="num-nw">{esc(r.get("entry_time_tw",""))}</td>'
            f'<td data-label="進場價" class="num-nw">${float(r.get("entry_price") or 0):,.{dec}f}</td>'
            f'<td data-label="當前止損 (止盈)" class="num-nw">${float(r.get("current_sl") or 0):,.{dec}f} <span class="muted">({tp_s})</span></td>'
            f'<td data-label="出場時間 (UTC+8)" class="num-nw">{esc(r.get("exit_time_tw","") or "—")}</td>'
            f'<td data-label="出場價" class="num-nw">{ex_px_s}</td>'
            f'<td data-label="手續費" class="num-nw">{fee_s}</td>'
            f'<td data-label="單筆淨損益 (R)" class="num-nw">{pnl_html}</td>'
            f'<td data-label="累計淨損益" class="num-nw">{cum_s}</td>'
            f'</tr>'
        )
    ledger_body = "\n".join(ledger_body_parts) or '<tr><td colspan="10" class="muted" style="text-align:center;padding:18px;">尚無 BTC / ETH 新開倉紀錄（獨立 50/50 子帳本：BTC 動態平移箱體 ＋ ETH 舊版 V1）</td></tr>'

    # Live WebSocket ticker payload (BTCUSDT + ETHUSDT on Binance data-stream.binance.vision)
    live_assets_payload = [
        {
            "symbol": "BTC",
            "domKey": "BTC",
            "venue": "BINANCE_SPOT",
            "isPrimary": True,
            "instId": "BTCUSDT",
            "decimals": 1,
            "close4h": float(snap.last_close),
            "holding": btc_op is not None,
        },
        {
            "symbol": "ETH",
            "domKey": "ETH",
            "venue": "BINANCE_SPOT",
            "isPrimary": True,
            "instId": "ETHUSDT",
            "decimals": 2,
            "close4h": float(eth_snap.last_close),
            "holding": eth_op is not None,
        },
    ]
    live_assets_json = json.dumps(live_assets_payload, ensure_ascii=False).replace("</", "<\\/")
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
        <h1>📊 華爾街總經 × BTC＋ETH 雙引擎量化戰報 v3</h1>
        <div class="sub">
          <strong>50/50 獨立帳本</strong>：<strong>BTC</strong> 動態平移箱體 ({CHOP_RISK_PCT*100:.0f}% / {BF_RISK_PCT*100:.0f}%) ＋ <strong>ETH</strong> 舊版 V1 專精 ({bbe.ETH_CHOP_RISK_PCT*100:.0f}% / {bbe.ETH_BF_RISK_PCT*100:.0f}%)｜2年 <strong>+331.1%</strong> ・ 5年 <strong>+714.2%</strong>
        </div>
      </div>
      <div class="head-pills">
        <span class="pill" id="live-feed-pill"><span class="live-dot" id="live-dot"></span><strong id="live-feed-status">即時報價連線中...</strong></span>
        <span class="pill">下次 4H 收盤 <strong id="next-4h-countdown" class="cyan">--:--:--</strong></span>
        <span class="pill">15m 確認基準 <strong>{esc(latest_bar_tw)}</strong></span>
        <span class="pill" style="cursor:pointer;border-color:rgba(56,189,248,0.45);color:var(--cyan);" onclick="switchTab('guide', true)">📖 新手／指標白話百科 ›</span>
      </div>
    </header>

    {top_entry_hero_html}

    {playbook_strip_html}

    {market_shocks_html}

    {breaking_catalysts_html}

    {top_macro_diff_html}

    {next_event_forecast_html}

    {btc_main_card_html}

    {eth_main_card_html}

    <section id="home-calendar-section" style="margin-bottom:14px;">
      {calendar_digest_html}
      {interactive_calendar_html}
    </section>

    <div class="tab-bar">
      <button class="tab-btn active" id="tab-ledger" onclick="switchTab('ledger')">📒 BTC＋ETH 實盤帳本 (持倉 {len(open_rows)})</button>
      <button class="tab-btn" onclick="scrollToCalendar()">📅 跳至財經日曆 ({len(blackout.calendar_items)})</button>
      <button class="tab-btn" id="tab-macro" onclick="switchTab('macro')">🌐 總經與恐慌指標 ({macro_snap.lag1_score:+.1f}分)</button>
      <button class="tab-btn" id="tab-catalysts" onclick="switchTab('catalysts')">⚡ 幣價突發消息雷達 (24H:{cat_tab_cnt})</button>
      <button class="tab-btn" id="tab-guide" onclick="switchTab('guide')">📖 指標白話百科與指南</button>
    </div>

    <div class="tab-panel active" id="panel-ledger">
      <div class="sec-head">
        <h2>BTC＋ETH 雙引擎自動追蹤止損與結算帳本（docs/live_signals.csv）</h2>
        <div class="filter-btns">
          <button class="btn active" id="btn-all" onclick="filterLedger('ALL')">全部</button>
          <button class="btn" id="btn-open" onclick="filterLedger('OPEN')">持倉中</button>
          <button class="btn" id="btn-closed" onclick="filterLedger('CLOSED')">已結算</button>
          <a class="btn" href="live_signals.csv" download>下載 CSV</a>
        </div>
      </div>
      <details class="guide-drawer" style="margin-bottom:12px;">
        <summary>💡 BTC 新箱體 ＋ ETH 舊版 V1 混搭雙引擎規則（點擊展開）</summary>
        <div class="guide-body">
          <div><b>① 50/50 獨立子帳本（不互相救濟）：</b>BTC 配置 <b>${btc_stats['base_capital']:,.0f}</b>、ETH 配置 <b>${eth_stats['base_capital']:,.0f}</b>（合計 <b>${port_stats['base_capital']:,.0f}</b>），各自複利與控風險。</div>
          <div><b>② BTC（動態平移箱體 × 箱外止損 × 50/50 順勢拆單）：</b>日線橫盤 ≥ 5 天、寬度 3.5%～10%；震盪 <b>{CHOP_RISK_PCT*100:.0f}%</b>（止損箱外 0.25×日ATR、對側箱邊止盈 ≥1.2R；<b>逆大環境</b>直接 100% 全平落袋防軋空／牛市洗盤撐不久，<b>順大環境／中性</b>先鎖 50%、剩餘 50% 移保本＋3.5×日ATR 追蹤，遇 6% 大魚或反向訊號立即讓位）；大魚 <b>{BF_RISK_PCT*100:.0f}%</b>（箱內放箱外 0.5%、破箱後啟動 +2R 保本＋3.5×日ATR 長抱）。非保本長抱單遇反向大魚／反向訊號自動平倉反手。</div>
          <div><b>③ ETH（舊版 V1 緊貼 A ＋ 震盪 C 3R）：</b>共用 BTC 大魚雷達與自身日線 EMA20 防接飛刀；大魚 <b>{bbe.ETH_BF_RISK_PCT*100:.0f}%</b>（緊貼 15m 壓力/支撐 ≤1.2% 不放箱外，+2R 保本＋3.5×日ATR 長抱）；震盪中性 <b>{bbe.ETH_CHOP_RISK_PCT*100:.0f}%</b>（固定 3R 全平；實測拆單反而不如 100% 3R）。非保本長抱單遇反向大魚／反向雙重確認自動平倉反手。</div>
          <div><b>④ 前瞻預期偏向鎖（共用）：</b>CME FedWatch ＋ Fed 官員語氣 ＋ 總經壓力 3/3 共振時，自動鎖定順勢邊（BTC 箱頂/箱底 4%、ETH 緊貼 A12/C 2.5%，皆破箱/順勢長抱）。</div>
        </div>
      </details>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">組合總淨值（BTC+ETH）</div><div class="k-val cyan">${port_stats['mtm_equity']:,.2f}</div><div class="muted">BTC ${btc_stats['mtm_equity']:,.2f} ｜ ETH ${eth_stats['mtm_equity']:,.2f}</div></div>
        <div class="kpi"><div class="k-lbl">持倉中部位</div><div class="k-val cyan">{len(open_rows)}</div><div class="muted">BTC {1 if btc_op else 0} ｜ ETH {1 if eth_op else 0}</div></div>
        <div class="kpi"><div class="k-lbl">已結算筆數 / 勝率</div><div class="k-val">{len(closed_rows)} / {port_stats['win_rate']:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">組合累計淨損益（本金 ${port_stats['base_capital']:,.0f}）</div><div class="k-val {'pos' if port_stats['realized_pnl'] >= 0 else 'neg'}">${port_stats['realized_pnl']:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table id="ledger-table">
          <thead>
            <tr>
              <th>狀態</th>
              <th>幣種 / 方向</th>
              <th>進場時間 (UTC+8)</th>
              <th>進場價</th>
              <th>當前止損 (止盈)</th>
              <th>出場時間 (UTC+8)</th>
              <th>出場價</th>
              <th>手續費</th>
              <th>單筆淨損益 (R)</th>
              <th>累計淨損益</th>
            </tr>
          </thead>
          <tbody>{ledger_body}</tbody>
        </table>
      </div>
    </div>

    <div class="tab-panel" id="panel-macro">
      {radar_banner_html}
      {gold_radar_banner_html}
      <div class="sec-head">
        <h2>🌐 華爾街跨資產總經環境與 VIX 恐慌指標（嚴格隔日生效・零未來函數）</h2>
        <span class="muted">生效日線基準：{esc(macro_snap.lag1_date_str)} ｜ 最新美股收盤日：{esc(macro_snap.latest_date_str)}</span>
      </div>
      <details class="guide-drawer" style="margin-bottom:12px;">
        <summary>💡 總經綜合評分（-8 ～ +8 分）是怎麼算出來的？（點擊展開白話說明）</summary>
        <div class="guide-body">
          <div><b>計分規則：</b>每日美股收盤結算後，綜合<b>那斯達克期貨 (±3分)</b>、<b>美元指數 (±2分)</b>、<b>10年美債殖利率 (±2分)</b> 與<b>西德州原油 (-1~+1分)</b> 四大跨資產資金流向得出總分。</div>
        </div>
      </details>
      <div class="card" style="margin-bottom:12px;">
        <div class="regime-box">
          <span class="badge {regime_cls}" style="font-size:0.86rem;padding:4px 11px;">{esc(regime_label)}</span>
          <div style="font-size:1.02rem;font-weight:700;">
            總經綜合評分：<span class="cyan">{macro_snap.lag1_score:+.1f}</span> <span class="muted">/ ±8.0 分（≥ +2 風險開啟偏多 ｜ ≤ -2 避險防禦偏空）</span>
          </div>
        </div>
        <div class="gauge-wrap"><div class="gauge-pin" style="left:{score_pct:.1f}%;"></div></div>
      </div>
      <div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(220px,1fr));">{''.join(macro_cards)}</div>
    </div>

    <div class="tab-panel" id="panel-catalysts">
      {coin_catalysts_section_html}
    </div>

    <div class="tab-panel" id="panel-guide">
      {system_guide_html}
    </div>

    <footer>
      戰報更新 {esc(updated_tw)} ｜ 華爾街總經 × BTC+ETH 雙引擎戰情室 v3 ｜ 50/50 獨立帳本：BTC 新箱體 ({CHOP_RISK_PCT*100:.0f}%/{BF_RISK_PCT*100:.0f}%) ＋ ETH 舊版 V1 ({bbe.ETH_CHOP_RISK_PCT*100:.0f}%/{bbe.ETH_BF_RISK_PCT*100:.0f}%) ｜ 數據源：Yahoo Finance・FRED・Binance Spot・TradingView 財經日曆
    </footer>
  </div>
  <script>
{live_script}
  </script>
</body>
</html>
"""
    HTML_PATH.write_text(html_doc, encoding="utf-8")
    logger.info("Full War Room HTML (BTC+ETH dual-engine) generated -> %s (%d bytes)", HTML_PATH, len(html_doc.encode("utf-8")))


# ==============================================================================
# Discord / Telegram Notifications (Original Context + BTC-ONLY Trades)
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
        if not isinstance(raw, dict):
            return {"last_bar": "", "notified_news_ids": []}
        ids = raw.get("notified_news_ids")
        return {
            "last_bar": str(raw.get("last_bar", "")),
            "notified_news_ids": [str(x) for x in ids if x] if isinstance(ids, list) else [],
        }
    except Exception:
        return {"last_bar": "", "notified_news_ids": []}


def _save_notify_state(
    bar_key: str,
    now_utc: datetime,
    event_name: str,
    notified_news_ids: List[str],
) -> None:
    NOTIFY_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    dedup_ids: List[str] = []
    seen: set = set()
    for x in notified_news_ids:
        sx = str(x)
        if sx and sx not in seen:
            seen.add(sx)
            dedup_ids.append(sx)
    NOTIFY_STATE_PATH.write_text(
        json.dumps(
            {
                "last_bar": bar_key,
                "updated_tw": fmt_tw(now_utc),
                "event": event_name,
                "notified_news_ids": dedup_ids[-50:],
            },
            ensure_ascii=False,
            indent=2,
        ),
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
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot],
    vix_snap: Optional[qx.VixSnapshot],
    blackout: BlackoutStatus,
    now_utc: datetime,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    market_shocks: Optional[qx.MarketShockSnapshot] = None,
    newly_partial_tp: Optional[List[Dict[str, str]]] = None,
) -> bool:
    discord_webhook = os.getenv("DISCORD_WEBHOOK", "").strip()
    tg_token = os.getenv("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.getenv("TG_CHAT_ID", "").strip()
    event_name = os.getenv("EVENT_NAME", "local").strip() or "local"
    pages_url = _append_cache_bust_url(os.getenv("PAGES_URL", "").strip(), now_utc)
    force_notify = os.getenv("FORCE_NOTIFY", "").strip() == "1"

    notify_state = _load_notify_state()
    prev_last_bar = str(notify_state.get("last_bar", ""))
    seen_news_ids: List[str] = list(notify_state.get("notified_news_ids", []))
    seen_news_set = set(seen_news_ids)

    bar_4h_key = snap.last_bar_close_utc.replace(minute=0, second=0, microsecond=0, hour=(snap.last_bar_close_utc.hour // 4) * 4).strftime("%Y-%m-%d_%H")
    is_new_4h = bar_4h_key != prev_last_bar
    is_manual = event_name == "workflow_dispatch"
    has_trade = bool(newly_opened or newly_closed or newly_partial_tp)

    new_breaking: List[qx.CoinCatalystItem] = []
    if coin_catalysts is not None and coin_catalysts.breaking_24h:
        new_breaking = [
            it for it in coin_catalysts.breaking_24h
            if it.severity == "HIGH" and it.age_hours <= 12.0 and it.item_id and it.item_id not in seen_news_set
        ][:3]

    new_shocks: List[qx.MarketShockAlert] = []
    if market_shocks is not None and market_shocks.alerts:
        new_shocks = [
            a for a in market_shocks.alerts
            if a.shock_id and a.shock_id not in seen_news_set
        ][:3]

    if not discord_webhook and not (tg_token and tg_chat_id):
        logger.info("Notifications skipped (no webhook/TG configured).")
        return False
    if not (is_manual or is_new_4h or has_trade or bool(new_breaking) or bool(new_shocks) or force_notify):
        logger.info("Notifications skipped (same 4H bar %s and no new BTC/ETH trade, shock, or breaking news).", bar_4h_key)
        return False

    bar_4h_close_utc = snap.last_bar_close_utc.replace(minute=0, second=0, microsecond=0, hour=(snap.last_bar_close_utc.hour // 4) * 4)
    bar_4h_tw = fmt_tw(bar_4h_close_utc)
    tg_bias = qx._compute_macro_bias_and_delta(
        radar_snap, macro_snap, vix_snap, persist=False,
        bar_key=bar_4h_tw, gold_radar=gold_radar_snap,
    )
    gear_txt, _ = _gear_zh(snap.gear_code)
    if snap.box_active and snap.box_lo and snap.box_hi:
        box_txt = f"Box #{snap.box_id}｜${snap.box_lo:,.0f}～${snap.box_hi:,.0f}（寬 {snap.box_width_pct:.1f}%）"
    elif snap.intraday_break_dir and snap.intraday_break_price is not None:
        brk_zh = "向上突破" if snap.intraday_break_dir == "UP" else "向下跌破"
        box_txt = f"Box #{snap.intraday_break_box_id} 今日 4H {brk_zh}作廢（${snap.intraday_break_price:,.1f}，等待新箱體）"
    else:
        box_txt = f"未成型（距上次破箱 {snap.days_since_last_box} 天）"
    playbook = _build_macro_news_playbook(macro_snap, coin_catalysts, market_shocks)
    lines = [
        f"組合總淨值：**${port_stats['mtm_equity']:,.2f}**（BTC **${btc_stats['mtm_equity']:,.2f}** ｜ ETH **${eth_stats['mtm_equity']:,.2f}**）",
        f"BTC 即時：**${snap.live_price:,.1f}** ｜ ETH 即時：**${eth_snap.live_price:,.2f}**",
        f"🎯 多空速判：**{tg_bias.get('dir_lbl','')}** ｜ 總經分：**{macro_snap.lag1_score:+.1f}/±8.0**",
        playbook["push_line"],
        f"大魚雷達：**{gear_txt}** ｜ BTC 箱體：**{box_txt}**",
        f"前瞻預期鎖：BTC **{snap.expectation_bias}** / ETH **{eth_snap.expectation_bias}**（{snap.expectation_votes}）",
        f"BTC 結論：{snap.action_reason}",
        f"ETH 結論：{eth_snap.action_reason}",
    ]
    if radar_snap.fed_watch:
        lines.append(f"CME：{radar_snap.fed_watch.label_zh}")
    if radar_snap.fed_speak:
        lines.append(f"Fed 語氣：{radar_snap.fed_speak.stance_label_zh}")
    for row in newly_opened:
        rs = row.get("symbol", "BTCUSDT")
        dec = 2 if rs == "ETHUSDT" else 1
        lines.append(f"🔥 **新開倉**：{rs} {row['direction']} @ ${float(row['entry_price']):,.{dec}f} ｜ 止損 ${float(row['current_sl']):,.{dec}f} ｜ 風險 ${float(row['risk_usd']):,.2f}")
    for row in (newly_partial_tp or []):
        rs = row.get("symbol", "BTCUSDT")
        dec = 2 if rs == "ETHUSDT" else 1
        tp_px = float(row.get("take_profit") or 0.0)
        p_pnl = float(row.get("partial_pnl_usd") or 0.0)
        cur_sl_px = float(row.get("current_sl") or 0.0)
        pct_i = int(round(bbe.CHOP_SPLIT_TP_RATIO * 100))
        lines.append(
            f"💰 **順勢分批止盈 {pct_i}%**：{rs} {row['direction']} 觸及箱體對邊 ${tp_px:,.{dec}f}，"
            f"已落袋 **${p_pnl:+.2f}**；剩餘 {100-pct_i}% 尾倉止損已移至保本 ${cur_sl_px:,.{dec}f} ＋ {bbe.CHOP_RUNNER_TRAIL_ATR_MULT:.1f}×日線ATR 追蹤（遇大魚/反手自動讓位）"
        )
    for row in newly_closed:
        rs = row.get("symbol", "BTCUSDT")
        dec = 2 if rs == "ETHUSDT" else 1
        lines.append(f"🧾 **結算**：{rs} {row['direction']} 出場 ${float(row['exit_price']):,.{dec}f} → **${float(row['realized_pnl_usd']):+.2f} ({row['realized_r']}R)**")
    if new_shocks:
        lines.append("🚨 **盤中即時異動警報（0 延遲・價量／OI）**：")
        for a in new_shocks:
            lines.append(f"• [{a.symbol}｜{a.verdict_zh}] {a.title_zh}（{a.detail_zh}）")
    if market_shocks is not None and market_shocks.telemetry:
        t_parts = []
        for s_k in ("BTC", "ETH"):
            tm = market_shocks.telemetry.get(s_k)
            if tm is not None:
                oi_s = f"{tm.oi_chg_1h_pct:+.2f}%" if tm.oi_chg_1h_pct is not None else "—"
                fd_s = f"{tm.funding_pct:+.4f}%" if tm.funding_pct is not None else "—"
                t_parts.append(f"{s_k} 15m:{tm.ret_15m_pct:+.2f}% / OI1H:{oi_s} / 費率:{fd_s} ({tm.flow_label_zh})")
        if t_parts:
            lines.append("📡 盤口指紋：" + " ｜ ".join(t_parts))
    if new_breaking:
        lines.append("⚡ **突發高衝擊消息**：")
        for it in new_breaking:
            sym_lbl = "全市場" if it.symbol == "MARKET" else it.symbol
            v_lbl, _ = qx._catalyst_verdict_badge(it.impact, it.severity)
            t_zh = it.title_zh or it.title
            lines.append(f"• [{sym_lbl}｜{v_lbl}｜{it.category_zh}] {t_zh[:95]} ({it.published_tw_str})")
    elif coin_catalysts is not None and coin_catalysts.breaking_24h:
        parts_ref = []
        for it in coin_catalysts.breaking_24h[:2]:
            sym_lbl = "全市場" if it.symbol == "MARKET" else it.symbol
            v_lbl, _ = qx._catalyst_verdict_badge(it.impact, it.severity)
            t_zh = it.title_zh or it.title
            parts_ref.append(f"[{sym_lbl}｜{v_lbl}] {t_zh[:58]}")
        lines.append("📰 **近24H焦點消息**：" + "；".join(parts_ref))
    if blackout.is_blackout and blackout.active_event:
        lines.append(f"🚨 數據鎖倉：{blackout.active_event.display_title}（約 {blackout.minutes_to_unlock}m 後解鎖）")

    sent = False
    if discord_webhook:
        color = 0x22C55E if newly_opened else (0xEF4444 if blackout.is_blackout else 0x38BDF8)
        embed: Dict[str, Any] = {
            "title": f"📊 華爾街總經 × BTC+ETH 雙引擎戰報 ({fmt_tw(now_utc)})",
            "description": "\n".join(lines),
            "color": color,
        }
        if pages_url:
            embed["url"] = pages_url
            embed["footer"] = {"text": f"全中文戰報：{pages_url}"}
        try:
            r = session.post(discord_webhook, json={"embeds": [embed]}, timeout=12)
            sent = sent or (200 <= r.status_code < 300)
        except Exception as exc:
            logger.warning("Discord push failed: %s", exc)

    if tg_token and tg_chat_id:
        tg_text = "\n".join(ln.replace("**", "") for ln in lines)
        if pages_url:
            tg_text += f"\n全中文戰報：{pages_url}"
        try:
            r = session.post(f"https://api.telegram.org/bot{tg_token}/sendMessage", json={"chat_id": tg_chat_id, "text": tg_text}, timeout=12)
            sent = sent or (r.status_code == 200)
        except Exception as exc:
            logger.warning("Telegram push failed: %s", exc)

    if sent:
        saved_bar = bar_4h_key if (is_new_4h or is_manual or force_notify) else prev_last_bar
        updated_news_ids = (
            seen_news_ids
            + [it.item_id for it in new_breaking if it.item_id]
            + [a.shock_id for a in new_shocks if a.shock_id]
        )
        _save_notify_state(saved_bar, now_utc, event_name, updated_news_ids)
    return sent


# ==============================================================================
# Main Entrypoint
# ==============================================================================

def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    now_utc = datetime.now(tz=UTC_TZ)
    session = create_http_session()
    binance = qx.BinanceSpotClient(session)

    macro_snap = fetch_macro_data(now_utc)
    vix_snap = qx.fetch_vix_snapshot(now_utc)
    blackout = fetch_economic_calendar(session, now_utc)
    override_raw = os.getenv("EXIT_GEAR_OVERRIDE", "AUTO")
    radar_snap = qx.fetch_spatiotemporal_radar(
        now_utc=now_utc,
        macro_daily_df=macro_snap.daily_df,
        session=session,
        okx_base_urls=OKX_BASE_URLS,
        override_raw=override_raw,
        calendar_items=blackout.calendar_items,
    )
    blackout.calendar_items = qx.merge_live_speeches_into_calendar(blackout.calendar_items, radar_snap, now_utc)
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot] = None
    try:
        gold_radar_snap = qx.fetch_gold_macro_radar(
            now_utc=now_utc,
            macro_daily_df=macro_snap.daily_df,
            calendar_items=blackout.calendar_items,
            spatiotemporal_daily_df=radar_snap.daily_df,
        )
    except Exception as exc:
        logger.warning("Gold macro radar telemetry skipped: %s", exc)

    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None
    try:
        coin_catalysts = qx.fetch_coin_catalysts_radar(session=None, now_utc=now_utc, symbols=("BTC", "ETH", "MARKET"))
    except Exception as exc:
        logger.warning("Coin Catalyst Radar skipped: %s", exc)

    df_15m, df_4h, df_1d, active_15m = bbe.fetch_btc_spot_frames(binance)
    logger.info(
        "BTCUSDT Spot fetched: 15m=%d | 4H=%d | 1D=%d | latest settled 15m=%s (close=%.1f)",
        len(df_15m), len(df_4h), len(df_1d),
        fmt_tw(df_15m.index[-1].to_pydatetime() + timedelta(minutes=15)),
        float(df_15m["close"].iloc[-1]),
    )
    eth_15m, eth_4h, eth_1d, eth_active_15m = bbe.fetch_eth_spot_frames(binance)
    logger.info(
        "ETHUSDT Spot fetched: 15m=%d | 4H=%d | 1D=%d | latest settled 15m=%s (close=%.2f)",
        len(eth_15m), len(eth_4h), len(eth_1d),
        fmt_tw(eth_15m.index[-1].to_pydatetime() + timedelta(minutes=15)),
        float(eth_15m["close"].iloc[-1]),
    )

    btc_alloc = BASE_CAPITAL_USD * bbe.BTC_ALLOC_PCT
    eth_alloc = BASE_CAPITAL_USD * bbe.ETH_ALLOC_PCT

    ledger_rows = bbe.load_btc_ledger(CSV_PATH)
    btc_live_px = float(active_15m["close"]) if active_15m else float(df_15m["close"].iloc[-1])
    eth_live_px = float(eth_active_15m["close"]) if eth_active_15m else float(eth_15m["close"].iloc[-1])

    pre_btc = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.SYMBOL, btc_alloc, btc_live_px)
    pre_eth = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.ETH_SYMBOL, eth_alloc, eth_live_px)

    existing_ids = {r.get("signal_id", "") for r in ledger_rows if r.get("signal_id")}
    snap = bbe.evaluate_btc_state(
        df_15m=df_15m, df_4h=df_4h, df_1d=df_1d, active_15m=active_15m,
        radar_daily=radar_snap.daily_df, override_mode=radar_snap.override_mode,
        is_blackout=blackout.is_blackout, now_utc=now_utc,
        sizing_equity=pre_btc["sizing_equity"],
        has_open_pos=pre_btc["open_pos"] is not None,
        open_pos_dir=pre_btc["open_pos"]["direction"] if pre_btc["open_pos"] else "",
        radar_snap=radar_snap,
        existing_signal_ids=existing_ids,
        open_pos_gear=pre_btc["open_pos"]["gear"] if pre_btc["open_pos"] else "",
        open_pos_tp_done=(pre_btc["open_pos"].get("tp_done") == "1") if pre_btc["open_pos"] else False,
        macro_daily=macro_snap.daily_df,
        open_pos_be_done=(pre_btc["open_pos"].get("be_done") == "1") if pre_btc["open_pos"] else False,
    )
    eth_snap = bbe.evaluate_eth_v1_state(
        df_15m=eth_15m, df_4h=eth_4h, df_1d=eth_1d, active_15m=eth_active_15m,
        radar_daily=radar_snap.daily_df, override_mode=radar_snap.override_mode,
        is_blackout=blackout.is_blackout, now_utc=now_utc,
        sizing_equity=pre_eth["sizing_equity"],
        has_open_pos=pre_eth["open_pos"] is not None,
        open_pos_dir=pre_eth["open_pos"]["direction"] if pre_eth["open_pos"] else "",
        radar_snap=radar_snap,
        existing_signal_ids=existing_ids,
        open_pos_gear=pre_eth["open_pos"]["gear"] if pre_eth["open_pos"] else "",
        open_pos_be_done=(pre_eth["open_pos"].get("be_done") == "1") if pre_eth["open_pos"] else False,
    )

    newly_partial_tp: List[Dict[str, str]] = []
    ledger_rows, closed_btc = bbe.reconcile_btc_ledger(
        ledger_rows, df_15m, active_15m, snap, now_utc,
        target_symbol=bbe.SYMBOL, partial_tp_out=newly_partial_tp,
    )
    if closed_btc or newly_partial_tp:
        post_btc = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.SYMBOL, btc_alloc, snap.live_price)
        post_op = post_btc["open_pos"]
        snap = bbe.evaluate_btc_state(
            df_15m=df_15m, df_4h=df_4h, df_1d=df_1d, active_15m=active_15m,
            radar_daily=radar_snap.daily_df, override_mode=radar_snap.override_mode,
            is_blackout=blackout.is_blackout, now_utc=now_utc,
            sizing_equity=post_btc["sizing_equity"],
            has_open_pos=post_op is not None,
            open_pos_dir=post_op["direction"] if post_op else "",
            radar_snap=radar_snap,
            existing_signal_ids=existing_ids,
            open_pos_gear=post_op["gear"] if post_op else "",
            open_pos_tp_done=(post_op.get("tp_done") == "1") if post_op else False,
            macro_daily=macro_snap.daily_df,
            open_pos_be_done=(post_op.get("be_done") == "1") if post_op else False,
        )

    ledger_rows, closed_eth = bbe.reconcile_btc_ledger(ledger_rows, eth_15m, eth_active_15m, eth_snap, now_utc, target_symbol=bbe.ETH_SYMBOL)
    if closed_eth:
        post_eth = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.ETH_SYMBOL, eth_alloc, eth_snap.live_price)
        post_eth_op = post_eth["open_pos"]
        eth_snap = bbe.evaluate_eth_v1_state(
            df_15m=eth_15m, df_4h=eth_4h, df_1d=eth_1d, active_15m=eth_active_15m,
            radar_daily=radar_snap.daily_df, override_mode=radar_snap.override_mode,
            is_blackout=blackout.is_blackout, now_utc=now_utc,
            sizing_equity=post_eth["sizing_equity"],
            has_open_pos=post_eth_op is not None,
            open_pos_dir=post_eth_op["direction"] if post_eth_op else "",
            radar_snap=radar_snap,
            existing_signal_ids=existing_ids,
            open_pos_gear=post_eth_op["gear"] if post_eth_op else "",
            open_pos_be_done=(post_eth_op.get("be_done") == "1") if post_eth_op else False,
        )

    if snap.pending_entry is not None and snap.pending_entry.replaces_open_reason:
        ledger_rows, replaced_row = bbe.close_open_position_for_replacement(
            ledger_rows, bbe.SYMBOL, snap.live_price, snap.pending_entry.replaces_open_reason, now_utc
        )
        if replaced_row is not None:
            closed_btc.append(replaced_row)
            post_btc_eq = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.SYMBOL, btc_alloc, snap.live_price)["sizing_equity"]
            qty, notional, eff_lev, risk_usd = bbe.calc_position_size(
                post_btc_eq, snap.pending_entry.risk_pct, snap.pending_entry.entry_price, snap.pending_entry.initial_sl
            )
            snap.pending_entry.qty = qty
            snap.pending_entry.notional_usd = notional
            snap.pending_entry.leverage = eff_lev
            snap.pending_entry.risk_usd = risk_usd

    if eth_snap.pending_entry is not None and eth_snap.pending_entry.replaces_open_reason:
        ledger_rows, replaced_eth_row = bbe.close_open_position_for_replacement(
            ledger_rows, bbe.ETH_SYMBOL, eth_snap.live_price, eth_snap.pending_entry.replaces_open_reason, now_utc
        )
        if replaced_eth_row is not None:
            closed_eth.append(replaced_eth_row)
            post_eth_eq = bbe.compute_symbol_ledger_stats(ledger_rows, bbe.ETH_SYMBOL, eth_alloc, eth_snap.live_price)["sizing_equity"]
            qty, notional, eff_lev, risk_usd = bbe.calc_position_size(
                post_eth_eq, eth_snap.pending_entry.risk_pct, eth_snap.pending_entry.entry_price, eth_snap.pending_entry.initial_sl
            )
            eth_snap.pending_entry.qty = qty
            eth_snap.pending_entry.notional_usd = notional
            eth_snap.pending_entry.leverage = eff_lev
            eth_snap.pending_entry.risk_usd = risk_usd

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
            session=session,
            btc_15m=df_15m,
            eth_15m=eth_15m,
            btc_snap=snap,
            eth_snap=eth_snap,
            now_utc=now_utc,
            okx_base_urls=OKX_BASE_URLS,
        )
    except Exception as exc:
        logger.warning("Tier-2 microstructure shock radar skipped: %s", exc)

    generate_html_report(
        now_utc=now_utc, snap=snap, eth_snap=eth_snap,
        btc_stats=btc_stats, eth_stats=eth_stats, port_stats=port_stats,
        ledger_rows=ledger_rows, macro_snap=macro_snap, radar_snap=radar_snap,
        gold_radar_snap=gold_radar_snap, vix_snap=vix_snap, blackout=blackout,
        coin_catalysts=coin_catalysts, btc_4h_df=df_4h,
        market_shocks=market_shocks,
    )
    send_notifications(
        session=session, snap=snap, eth_snap=eth_snap,
        btc_stats=btc_stats, eth_stats=eth_stats, port_stats=port_stats,
        newly_opened=newly_opened, newly_closed=newly_closed,
        macro_snap=macro_snap, radar_snap=radar_snap, gold_radar_snap=gold_radar_snap,
        vix_snap=vix_snap, blackout=blackout, now_utc=now_utc,
        coin_catalysts=coin_catalysts,
        market_shocks=market_shocks,
        newly_partial_tp=newly_partial_tp,
    )

    print("=" * 72)
    print(f"BTC + ETH 雙引擎 v3 戰情摘要 ({fmt_tw(now_utc)})")
    print(f"  組合淨值: ${port_stats['mtm_equity']:,.2f} (BTC ${btc_stats['mtm_equity']:,.2f} + ETH ${eth_stats['mtm_equity']:,.2f}) | 結算: {port_stats['closed_count']} 筆")
    print(f"  大魚雷達: {snap.gear_code} | 總經分: {macro_snap.lag1_score:+.1f}")
    print(f"  BTC 價格: ${snap.live_price:,.1f} | EMA20: {'站上' if snap.above_ema20_1d else '跌破'} | 預期鎖: {snap.expectation_bias} ({snap.expectation_votes})")
    if snap.box_active and snap.box_lo and snap.box_hi:
        cli_box_txt = f"Box #{snap.box_id} (${snap.box_lo:,.0f}~${snap.box_hi:,.0f}, {snap.box_width_pct:.1f}%)"
    elif snap.intraday_break_dir and snap.intraday_break_price is not None:
        brk_zh = "向上突破" if snap.intraday_break_dir == "UP" else "向下跌破"
        cli_box_txt = f"Box #{snap.intraday_break_box_id} 今日 4H {brk_zh}作廢 (${snap.intraday_break_price:,.1f}，等待新箱體)"
    else:
        cli_box_txt = f"未成型 (距上次破箱 {snap.days_since_last_box} 天)"
    print(f"  BTC 箱體: {cli_box_txt}")
    print(f"  BTC 結論: [{snap.action}] {snap.action_reason}")
    print(f"  ETH 價格: ${eth_snap.live_price:,.2f} | EMA20: {'站上' if eth_snap.above_ema20_1d else '跌破'} | 預期鎖: {eth_snap.expectation_bias} ({eth_snap.expectation_votes})")
    print(f"  ETH 結論: [{eth_snap.action}] {eth_snap.action_reason}")
    print(f"  新開倉: {len(newly_opened)} (BTC {len(opened_btc)} / ETH {len(opened_eth)}) | 新結算: {len(newly_closed)}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
