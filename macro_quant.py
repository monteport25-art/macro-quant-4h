#!/usr/bin/env python3
"""
Wall Street Macro + Crypto 4H Quantitative Cloud System (v2 Frozen Production)
------------------------------------------------------------------------------
Frozen Production Architecture (based on 2-Year Blind IS/OOS Strategy Tournament):
- Default Risk per Trade: RISK_PCT = 0.02 (2% equity risk, configurable via env)
- Unified Execution & Exit: 4H Confirmed Close (confirm == "1", Zero-Repaint) +
  Market Confirmation Entry + 2.5x ATR Chandelier Trailing Stop (uncapped trend capture)
- Four-Asset Production Pool:
  1. GOLD (auto-resolved XAU-USDT-SWAP): ACTIVE | A_Donchian(20)+EMA100 + 2.5x ATR Trail | Macro Filter ON (RISK_OFF blocks LONG, RISK_ON blocks SHORT)
  2. SOL  (SOL-USDT-SWAP)              : ACTIVE | B_RightPullback(EMA21) + 2.5x ATR Trail | Macro + Funding Filter ON
  3. ETH  (ETH-USDT-SWAP)              : ACTIVE | A_Donchian(20)+EMA100 + 2.5x ATR Trail | Macro + Funding Filter ON
  4. BTC  (BTC-USDT-SWAP)              : WATCH_ONLY (market reference only, never generates trades or portfolio risk)
- High-Impact USD Economic Calendar Event Blackout (-2h to +1h blocks new entries) + 72h red-flag lookahead
- True 2-Year Combined 3-Coin Portfolio (GOLD + SOL + ETH) & Individual IS(70%) / OOS(30%) Backtests (strict shift(1) macro)
- Automated Open-Position Reconciliation & Settlement Ledger (docs/live_signals.csv, UTC+8)
- Mobile Dark Single-Page War Room Dashboard (docs/index.html) with Portfolio & Asset SVG Equity Curves
- Discord Rich Embed Push (color-coded + mandatory test card on workflow_dispatch + PAGES_URL) & optional Telegram
"""

from __future__ import annotations

import csv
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

# ==============================================================================
# Configuration & Constants
# ==============================================================================

TW_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
CSV_PATH = DOCS_DIR / "live_signals.csv"
SQUEEZE_CSV_PATH = DOCS_DIR / "squeeze_signals.csv"
EXPANSION_CSV_PATH = DOCS_DIR / "expansion_signals.csv"
HTML_PATH = DOCS_DIR / "index.html"
NOTIFY_STATE_PATH = DOCS_DIR / "last_notify.json"

# Risk & Trade Management Parameters (Frozen v2)
BASE_CAPITAL_USD = float(os.getenv("BASE_CAPITAL_USD", "300.0"))
RISK_PCT = float(os.getenv("RISK_PCT", "0.02"))   # 2% risk per trade ($6 at $300 base equity)
MAX_LEVERAGE = 10.0                               # Max single-position & total portfolio leverage cap
CHANDELIER_ATR_MULT = 2.5                         # 2.5x ATR initial SL & Chandelier Trailing Stop

# Realistic Execution Friction (matches 2-year tournament)
TAKER_FEE = 0.0005                                # 0.05% market entry & stop exit
SLIPPAGE_PCT = 0.0002                             # 0.02% adverse market slippage

# Data Depth & IS/OOS Split
TARGET_4H_BARS_ACTIVE = 4380                      # 2 full years of confirmed 4H bars
TARGET_4H_BARS_WATCH = 300                        # Enough for EMA100 + live indicators on WATCH_ONLY
WARMUP_BARS = 110                                 # Warmup for EMA100 / Donchian20 / ATR14
IS_RATIO = 0.70                                   # First 70% IS, Last 30% OOS

# Extreme Funding Rate Filter Thresholds (8h-equivalent scale; 1h/2h/4h swaps auto-normalized)
FUNDING_CROWDED_LONG = 0.0005                     # >= +0.05%/8h-equiv blocks LONG
FUNDING_CROWDED_SHORT = -0.0003                   # <= -0.03%/8h-equiv blocks SHORT

# Live Execution Freshness & Portfolio Concentration Guards
MAX_ENTRY_BAR_AGE_MINUTES = float(os.getenv("MAX_ENTRY_BAR_AGE_MINUTES", "45.0"))
MAX_SAME_DIR_POSITIONS = int(os.getenv("MAX_SAME_DIR_POSITIONS", "4"))
NY_TZ_NAME = "America/New_York"

# Event Blackout Window & Lookahead
BLACKOUT_BEFORE_HOURS = 2.0
BLACKOUT_AFTER_HOURS = 1.0
RED_FLAG_LOOKAHEAD_HOURS = 72.0

OKX_BASE_URLS = ["https://www.okx.com", "https://aws.okx.com"]
FF_CALENDAR_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
]

HIGH_RISK_EVENT_PATTERN = re.compile(
    r"\b(CPI|Core CPI|Consumer Price|NFP|Non-?Farm|FOMC|Federal Funds|"
    r"Fed Chair|Powell|PCE|Core PCE|PPI|Core PPI|Producer Price|GDP|"
    r"ISM|Unemployment Rate|Retail Sales|Monetary Policy|Interest Rate)\b",
    re.IGNORECASE,
)

# Built-in fallback USD red-flag calendar (UTC ISO) when live feed is unavailable/rate-limited
FALLBACK_USD_EVENTS: List[Dict[str, str]] = [
    {"title": "ISM Manufacturing PMI (Fallback)", "utc": "2026-12-01T15:00:00+00:00", "impact": "High"},
    {"title": "ISM Services PMI (Fallback)", "utc": "2026-12-03T15:00:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2026-12-04T13:30:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2026-12-10T13:30:00+00:00", "impact": "High"},
    {"title": "US PPI m/m (Fallback)", "utc": "2026-12-11T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Powell Press Conf (Fallback)", "utc": "2026-12-16T19:00:00+00:00", "impact": "High"},
    {"title": "US Final GDP q/q (Fallback)", "utc": "2026-12-23T13:30:00+00:00", "impact": "High"},
    {"title": "US Core PCE Price Index (Fallback)", "utc": "2026-12-23T15:00:00+00:00", "impact": "High"},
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
    "^TNX": {"label": "10Y 美債殖利率", "short": "US10Y", "unit": "%"},
    "CL=F": {"label": "WTI 原油", "short": "WTI", "unit": "$"},
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("macro_quant")


# ==============================================================================
# Data Models
# ==============================================================================

@dataclass(frozen=True)
class AssetConfig:
    symbol: str
    name: str
    requested_inst_id: str
    candidate_inst_ids: Tuple[str, ...]
    strategy: str                  # "A_Donchian", "B_RightPullback", or "WATCH_ONLY"
    strategy_label: str
    use_macro_filter: bool
    use_funding_filter: bool
    is_gold: bool
    watch_only: bool
    price_decimals: int


ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="GOLD",
        name="Gold Perpetual",
        requested_inst_id="XAUT-USDT-SWAP",
        candidate_inst_ids=("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)+EMA100｜2.5x ATR 追蹤｜總經濾網",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=True,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="SOL",
        name="Solana",
        requested_inst_id="SOL-USDT-SWAP",
        candidate_inst_ids=("SOL-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="右側 EMA21 回踩確認｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="BTC",
        name="Bitcoin (大盤觀察)",
        requested_inst_id="BTC-USDT-SWAP",
        candidate_inst_ids=("BTC-USDT-SWAP",),
        strategy="WATCH_ONLY",
        strategy_label="WATCH_ONLY（僅供大盤與費率參考，不進場）",
        use_macro_filter=False,
        use_funding_filter=False,
        is_gold=False,
        watch_only=True,
        price_decimals=1,
    ),
]

# Shadow VolSqueeze Strategy Sleeve (parallel live arena ledger: docs/squeeze_signals.csv)
SQUEEZE_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="GOLD",
        name="Gold Perpetual (低波蓄力)",
        requested_inst_id="XAUT-USDT-SWAP",
        candidate_inst_ids=("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜總經濾網",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=True,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="SOL",
        name="Solana (低波蓄力)",
        requested_inst_id="SOL-USDT-SWAP",
        candidate_inst_ids=("SOL-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum (低波蓄力)",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
    ),
]

# Shadow Expansion 8-Coin Sleeve (parallel live arena ledger: docs/expansion_signals.csv)
# Selected via Round 1 & Round 2 2-year blind IS(70%)/OOS(30%) + OKX cross-validation + portfolio synergy
EXPANSION_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="XRP",
        name="XRP (擴充低波蓄力)",
        requested_inst_id="XRP-USDT-SWAP",
        candidate_inst_ids=("XRP-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜費率濾網",
        use_macro_filter=False,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
    ),
    AssetConfig(
        symbol="ZEC",
        name="Zcash (擴充右側回踩)",
        requested_inst_id="ZEC-USDT-SWAP",
        candidate_inst_ids=("ZEC-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="右側 EMA21 回踩確認｜2.5x ATR 追蹤｜獨立行情+費率濾網",
        use_macro_filter=False,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="NEAR",
        name="NEAR (擴充低波蓄力)",
        requested_inst_id="NEAR-USDT-SWAP",
        candidate_inst_ids=("NEAR-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜費率濾網",
        use_macro_filter=False,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=3,
    ),
    AssetConfig(
        symbol="STRK",
        name="Starknet (擴充唐奇安突破)",
        requested_inst_id="STRK-USDT-SWAP",
        candidate_inst_ids=("STRK-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=5,
    ),
    AssetConfig(
        symbol="AERO",
        name="Aerodrome (擴充右側回踩)",
        requested_inst_id="AERO-USDT-SWAP",
        candidate_inst_ids=("AERO-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="右側 EMA21 回踩確認｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
    ),
    AssetConfig(
        symbol="ZK",
        name="ZKsync (擴充唐奇安突破)",
        requested_inst_id="ZK-USDT-SWAP",
        candidate_inst_ids=("ZK-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)+EMA100｜2.5x ATR 追蹤｜費率濾網",
        use_macro_filter=False,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=6,
    ),
    AssetConfig(
        symbol="WIF",
        name="dogwifhat (擴充低波蓄力)",
        requested_inst_id="WIF-USDT-SWAP",
        candidate_inst_ids=("WIF-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="低波布林蓄力(60Q25)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
    ),
    AssetConfig(
        symbol="ENA",
        name="Ethena (擴充唐奇安突破)",
        requested_inst_id="ENA-USDT-SWAP",
        candidate_inst_ids=("ENA-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)+EMA100｜2.5x ATR 追蹤｜總經+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
    ),
]

# Clear liquidity tier & strategy role labels shown on each Expansion card (verified via OKX L2 depth & OI)
EXPANSION_COIN_META: Dict[str, Dict[str, str]] = {
    "XRP":  {"tier": "大深度藍籌",     "tier_cls": "badge-blue",  "note": "支付主流 · 全視窗低偏誤"},
    "ZEC":  {"tier": "大深度低相關",   "tier_cls": "badge-blue",  "note": "相關性 0.46 · 獨立行情"},
    "NEAR": {"tier": "大深度主流",     "tier_cls": "badge-blue",  "note": "全視窗全勝 · 獨立訊號"},
    "STRK": {"tier": "⭐ 中大盤獨角獸", "tier_cls": "badge-blue",  "note": "全視窗全勝 · 單筆宜 ≤$10K"},
    "AERO": {"tier": "薄盤口高爆發",   "tier_cls": "badge-amber", "note": "OI $2.7M · 單筆限小額 <$2K"},
    "ZK":   {"tier": "薄盤口高滑價",   "tier_cls": "badge-amber", "note": "OI $1.6M · 單筆限小額 <$2K"},
    "WIF":  {"tier": "中盤迷因觀察",   "tier_cls": "badge-amber", "note": "高波迷因 · 留意週期回撤"},
    "ENA":  {"tier": "中盤 DeFi",      "tier_cls": "badge-amber", "note": "OI $8M · 單筆宜 ≤$10K"},
}

# Parallel Multi-Strategy Arena Portfolios (A ~ L live & 2-year OOS comparison)
ARENA_PORTFOLIOS: List[Dict[str, Any]] = [
    {
        "code": "A",
        "name": "方案 A｜現行趨勢組",
        "desc": "GOLD 唐奇安 + SOL 右側回踩 + ETH 唐奇安",
        "risk_pct": 0.02,
        "slots": [("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH")],
        "tag": "現行主帳本",
    },
    {
        "code": "B",
        "name": "方案 B｜純低波蓄力組",
        "desc": "GOLD / SOL / ETH 全面跑 VolSqueeze（絕不追高）",
        "risk_pct": 0.02,
        "slots": [("SQUEEZE", "GOLD"), ("SQUEEZE", "SOL"), ("SQUEEZE", "ETH")],
        "tag": "高勝率少出手",
    },
    {
        "code": "D",
        "name": "方案 D｜穩健雙策略",
        "desc": "現行 3 幣趨勢 + GOLD 低波蓄力（降單筆風險至 1.5%）",
        "risk_pct": 0.015,
        "slots": [("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"), ("SQUEEZE", "GOLD")],
        "tag": "3 幣雙策最穩",
    },
    {
        "code": "F",
        "name": "方案 F｜進階雙策略",
        "desc": "GOLD 雙策並跑 + SOL 右側回踩 + ETH 改跑低波蓄力",
        "risk_pct": 0.02,
        "slots": [("TREND", "GOLD"), ("TREND", "SOL"), ("SQUEEZE", "GOLD"), ("SQUEEZE", "ETH")],
        "tag": "高報酬混搭",
    },
    {
        "code": "G",
        "name": "方案 G｜6 幣穩健擴充",
        "desc": "現行 3 幣趨勢 + XRP(蓄力) + ZEC(回踩) + NEAR(蓄力)（單筆 1.5%）",
        "risk_pct": 0.015,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
        ],
        "tag": "6 幣控回撤",
    },
    {
        "code": "H",
        "name": "方案 H｜6 幣進階擴充",
        "desc": "現行 3 幣趨勢 + XRP(蓄力) + ZEC(回踩) + NEAR(蓄力)（單筆 2.0%）",
        "risk_pct": 0.02,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
        ],
        "tag": "6 幣高報酬",
    },
    {
        "code": "I",
        "name": "方案 I｜8 幣精華控回撤",
        "desc": "現行 6 幣 + STRK(突破) + AERO(回踩·中盤)（降單筆至 1.2%）",
        "risk_pct": 0.012,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
            ("EXPANSION", "STRK"), ("EXPANSION", "AERO"),
        ],
        "tag": "⭐ 精簡最強",
    },
    {
        "code": "J",
        "name": "方案 J｜7 幣大深度核心",
        "desc": "現行 6 幣 + STRK(突破)（剔除薄盤口 ZK/AERO/WIF 與短樣本 ENA，OI 皆 >$15M）",
        "risk_pct": 0.014,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
            ("EXPANSION", "STRK"),
        ],
        "tag": "大資金友善",
    },
    {
        "code": "K",
        "name": "方案 K｜10 幣終極分散",
        "desc": "現行 6 幣 + STRK + AERO(中盤) + ZK + WIF(中盤)（降單筆至 1.0%）",
        "risk_pct": 0.010,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
            ("EXPANSION", "STRK"), ("EXPANSION", "AERO"), ("EXPANSION", "ZK"), ("EXPANSION", "WIF"),
        ],
        "tag": "最高 PF / 低回撤",
    },
    {
        "code": "L",
        "name": "方案 L｜11 幣全明星池",
        "desc": "現行 3 幣趨勢 + 全部 8 檔擴充幣（大深度 6 檔 + 中盤 2 檔，單筆 1.0%）",
        "risk_pct": 0.010,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "XRP"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
            ("EXPANSION", "STRK"), ("EXPANSION", "AERO"), ("EXPANSION", "ZK"),
            ("EXPANSION", "WIF"), ("EXPANSION", "ENA"),
        ],
        "tag": "全池實盤對照",
    },
]


@dataclass
class MacroEvent:
    title: str
    event_utc: datetime
    impact: str
    forecast: str = ""
    previous: str = ""
    source: str = "ForexFactory Live"

    @property
    def event_tw(self) -> datetime:
        return self.event_utc.astimezone(TW_TZ)

    @property
    def event_tw_str(self) -> str:
        return self.event_tw.strftime("%Y-%m-%d %H:%M UTC+8")


@dataclass
class BlackoutStatus:
    is_blackout: bool
    source: str
    active_event: Optional[MacroEvent]
    minutes_to_unlock: Optional[int]
    next_event: Optional[MacroEvent]
    upcoming_72h_events: List[MacroEvent] = field(default_factory=list)
    upcoming_week_events: List[MacroEvent] = field(default_factory=list)


@dataclass
class MacroSnapshot:
    daily_df: pd.DataFrame          # Continuous daily calendar with strict score_lag1 / regime_lag1
    latest_date_str: str
    latest_score: float
    latest_regime: str
    lag1_date_str: str
    lag1_score: float
    lag1_regime: str
    components: Dict[str, Dict[str, Any]]


@dataclass
class BacktestMetrics:
    label: str
    period_str: str
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    payoff_ratio: float             # AvgWin_R / abs(AvgLoss_R)
    profit_factor: float
    total_return_pct: float
    max_drawdown_pct: float
    final_equity: float
    blocked_signals: int
    equity_curve: List[float]
    trade_breakdown: Dict[str, int] = field(default_factory=dict)


@dataclass
class AssetBacktestPair:
    symbol: str
    inst_id: str
    strategy_label: str
    total_bars: int
    start_str: str
    short_listing: bool
    is_metrics: BacktestMetrics
    oos_metrics: BacktestMetrics


@dataclass
class LiveSignal:
    symbol: str
    name: str
    requested_inst_id: str
    resolved_inst_id: str
    strategy: str
    strategy_label: str
    watch_only: bool
    candle_open_ts_ms: int
    candle_open_tw: str
    candle_close_tw: str
    close_price: float
    ema21: float
    ema50: float
    ema100: float
    rsi14: float
    atr14: float
    funding_rate: Optional[float]
    oi_usd: Optional[float]
    raw_tech_signal: str            # LONG / SHORT / WAIT / WATCH_ONLY
    action: str                     # LONG / SHORT / WAIT / HOLDING / WATCH_ONLY
    reason: str
    macro_regime: str
    macro_score: float
    event_blackout: bool
    entry_price: Optional[float]
    initial_sl: Optional[float]
    trailing_sl: Optional[float]
    position_qty: Optional[float]
    notional_usd: Optional[float]
    leverage: Optional[float]
    risk_usd: float
    price_decimals: int
    confirmed_bars_count: int
    open_position_info: Optional[Dict[str, str]] = None
    confidence_score: Optional[int] = None
    confidence_grade: str = ""
    confidence_summary: str = ""
    hist_oos_wr_pct: Optional[float] = None
    hist_oos_pf: Optional[float] = None
    hist_oos_payoff: Optional[float] = None


# ==============================================================================
# Helper Utilities
# ==============================================================================

def fmt_tw(dt_utc: datetime) -> str:
    return dt_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


def parse_tw_to_utc(tw_str: str) -> Optional[datetime]:
    s = (tw_str or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M UTC+8", "%Y-%m-%d %H:%M:%S UTC+8"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=TW_TZ)
            return dt.astimezone(UTC_TZ)
        except ValueError:
            continue
    return None


def fmt_price(val: Optional[float], decimals: int) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return "—"
    return f"{val:,.{decimals}f}"


def fmt_pf(pf: float) -> str:
    if math.isinf(pf):
        return "∞"
    return f"{pf:.2f}"


def fmt_oi_usd(oi_usd: Optional[float]) -> str:
    if oi_usd is None or math.isnan(oi_usd):
        return "N/A"
    if oi_usd >= 1e9:
        return f"${oi_usd / 1e9:.2f}B"
    if oi_usd >= 1e6:
        return f"${oi_usd / 1e6:.2f}M"
    if oi_usd >= 1e3:
        return f"${oi_usd / 1e3:.1f}K"
    return f"${oi_usd:.0f}"


def create_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": "WallStreetCryptoMacroQuant/2.0 (+https://github.com)",
        "Accept": "application/json",
    })
    return s


# ==============================================================================
# 1. Cross-Asset Wall Street Macro Engine (3-Year yfinance, strict shift(1))
# ==============================================================================

def _effective_ny_date_ts(dt_utc: datetime) -> pd.Timestamp:
    """
    Convert UTC timestamp to effective US macro session date using 01:00 AM America/New_York rollover.
    Guarantees prior US session (15:00 ET ^TNX, 17:00 ET CME Globex, 20:00 ET ICE DXY) is 100% settled
    and Yahoo Finance has rolled overnight Globex quotes to the new session (eliminating 00:00-05:00 UTC repaint).
    """
    ts_ny = pd.Timestamp(dt_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)
    return pd.Timestamp(ts_ny.date())


def _extract_close_series(df: pd.DataFrame, ticker: str) -> pd.Series:
    if df is None or df.empty:
        raise RuntimeError(f"yfinance returned empty DataFrame for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        if ("Close", ticker) in df.columns:
            s = df[("Close", ticker)]
        elif "Close" in df.columns.get_level_values(0):
            c = df["Close"]
            s = c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c
        else:
            raise RuntimeError(f"Close column missing in MultiIndex for {ticker}")
    else:
        s = df["Close"]
    s = pd.to_numeric(s, errors="coerce").dropna()
    idx = pd.to_datetime(s.index)
    if idx.tz is not None:
        idx = idx.tz_convert(NY_TZ_NAME).tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def fetch_macro_data(now_utc: datetime) -> MacroSnapshot:
    """
    Fetch ~3 years of daily WTI (CL=F), DXY (DX-Y.NYB), 10Y Yield (^TNX), and NQ=F.
    - Drops unfinalized intraday/overnight bars >= effective NY session date (01:00 ET rollover).
    - Computes rolling MA20/50, ROC5/10/20 & diff5 independently on each ticker's own trading days
      BEFORE calendar union & ffill (eliminating asynchronous US bond/futures holiday distortion).
    - Applies strict shift(1) on continuous daily calendar.
    """
    logger.info("Fetching 3-year Wall Street cross-asset daily macro data via yfinance...")
    eff_ny_date = _effective_ny_date_ts(now_utc)
    per_ticker_frames: List[pd.DataFrame] = []

    for ticker in MACRO_TICKERS:
        last_err: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                raw = yf.download(
                    ticker,
                    period="3y",
                    interval="1d",
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                )
                s_all = _extract_close_series(raw, ticker)
                s_settled = s_all[s_all.index < eff_ny_date]
                s = s_settled if len(s_settled) >= 500 else s_all
                if len(s) < 500:
                    raise RuntimeError(f"Insufficient daily history for {ticker}: {len(s)}")

                d_t = pd.DataFrame({ticker: s})
                d_t[f"{ticker}_ma20"] = s.rolling(20, min_periods=20).mean()
                d_t[f"{ticker}_ma50"] = s.rolling(50, min_periods=50).mean()
                d_t[f"{ticker}_roc5"] = s.pct_change(5)
                d_t[f"{ticker}_roc10"] = s.pct_change(10)
                d_t[f"{ticker}_roc20"] = s.pct_change(20)
                d_t[f"{ticker}_diff5"] = s.diff(5)
                per_ticker_frames.append(d_t)

                logger.info(
                    "  %-10s -> %d settled daily bars (%s -> %s, last=%.3f)",
                    ticker, len(s), s.index[0].strftime("%Y-%m-%d"), s.index[-1].strftime("%Y-%m-%d"), float(s.iloc[-1])
                )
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
        np.where(
            df["CL=F"] > df["CL=F_ma20"],
            -0.5,
            np.where(df["CL=F_roc20"] < -0.15, -0.5, 1.0),
        ),
    )
    df["macro_score"] = df["nq_score"] + df["dxy_score"] + df["tnx_score"] + df["wti_score"]
    df = df.dropna(subset=["NQ=F_ma50", "DX-Y.NYB_ma20", "^TNX_ma20", "CL=F_ma20"]).copy()

    df["macro_regime"] = np.where(
        df["macro_score"] >= 2.0,
        "RISK_ON",
        np.where(df["macro_score"] <= -2.0, "RISK_OFF", "NEUTRAL"),
    )

    full_cal = pd.date_range(start=df.index.min(), end=max(eff_ny_date, df.index.max()), freq="D")
    daily_cal = df.reindex(full_cal).ffill()

    # STRICT ANTI-LOOKAHEAD: shift(1) on continuous NY-settled daily calendar
    daily_cal["score_lag1"] = daily_cal["macro_score"].shift(1)
    daily_cal["regime_lag1"] = daily_cal["macro_regime"].shift(1)
    daily_cal["source_date_lag1"] = pd.Series(daily_cal.index, index=daily_cal.index).shift(1)

    assert (daily_cal["score_lag1"].iloc[1:].values == daily_cal["macro_score"].iloc[:-1].values).all()

    latest_raw_row = df.iloc[-1]
    latest_raw_date = df.index[-1]
    live_ref_row = daily_cal.loc[eff_ny_date]
    ref_date = pd.Timestamp(live_ref_row["source_date_lag1"])
    comp_row = daily_cal.loc[ref_date]

    score_col_map = {
        "NQ=F": ("nq_score", 3.0),
        "DX-Y.NYB": ("dxy_score", 2.0),
        "^TNX": ("tnx_score", 2.0),
        "CL=F": ("wti_score", 1.0),
    }
    components: Dict[str, Dict[str, Any]] = {}
    for ticker, meta in MACRO_TICKERS.items():
        sc_col, max_abs = score_col_map[ticker]
        close_val = float(comp_row[ticker])
        ma20_val = float(comp_row[f"{ticker}_ma20"])
        ma50_val = float(comp_row[f"{ticker}_ma50"])
        components[ticker] = {
            "label": meta["label"],
            "short": meta["short"],
            "unit": meta["unit"],
            "close": close_val,
            "ma20": ma20_val,
            "ma50": ma50_val,
            "roc5_pct": float(comp_row[f"{ticker}_roc5"] * 100.0),
            "score": float(comp_row[sc_col]),
            "max_abs": max_abs,
            "vs_ma20_pct": (close_val / ma20_val - 1.0) * 100.0 if ma20_val else 0.0,
        }

    logger.info(
        "Macro Regime (strict shift(1) ref %s): %s (score %+.1f / ±8.0)",
        ref_date.strftime("%Y-%m-%d"),
        str(live_ref_row["regime_lag1"]),
        float(live_ref_row["score_lag1"]),
    )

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


# ==============================================================================
# 2. High-Impact USD Economic Calendar & Event Blackout (-2h to +1h) + 72h Feed
# ==============================================================================

def _parse_iso_to_utc(ts_str: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC_TZ)
        return dt.astimezone(UTC_TZ)
    except Exception:
        return None


def fetch_economic_calendar(session: requests.Session, now_utc: datetime) -> BlackoutStatus:
    events: List[MacroEvent] = []
    seen_keys = set()
    source_used = "ForexFactory Live"

    for url in FF_CALENDAR_URLS:
        try:
            resp = session.get(url, timeout=10)
            if resp.status_code != 200:
                logger.warning("Calendar feed %s returned HTTP %d", url, resp.status_code)
                continue
            payload = resp.json()
            if not isinstance(payload, list):
                continue
            for item in payload:
                if str(item.get("country", "")).upper() != "USD":
                    continue
                title = str(item.get("title", "")).strip()
                impact = str(item.get("impact", "")).strip()
                is_high = impact.lower() == "high"
                is_kw = bool(HIGH_RISK_EVENT_PATTERN.search(title))
                if not (is_high or (is_kw and impact.lower() != "low")):
                    continue
                ev_utc = _parse_iso_to_utc(str(item.get("date", "")))
                if ev_utc is None:
                    continue
                key = (title.lower(), int(ev_utc.timestamp()))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                events.append(
                    MacroEvent(
                        title=title,
                        event_utc=ev_utc,
                        impact="High" if is_high else f"{impact} (Core Macro)",
                        forecast=str(item.get("forecast", "") or ""),
                        previous=str(item.get("previous", "") or ""),
                        source="ForexFactory Live",
                    )
                )
        except Exception as exc:
            logger.warning("Calendar fetch error (%s): %s", url, exc)

    if not events:
        source_used = "Built-in Fallback"
        logger.warning("Live calendar unavailable; switching to built-in USD fallback schedule.")
        for item in FALLBACK_USD_EVENTS:
            ev_utc = _parse_iso_to_utc(item["utc"])
            if ev_utc is not None:
                events.append(
                    MacroEvent(
                        title=item["title"],
                        event_utc=ev_utc,
                        impact=item["impact"],
                        source="Built-in Fallback",
                    )
                )

    events.sort(key=lambda e: e.event_utc)

    active_event: Optional[MacroEvent] = None
    minutes_to_unlock: Optional[int] = None
    before_delta = timedelta(hours=BLACKOUT_BEFORE_HOURS)
    after_delta = timedelta(hours=BLACKOUT_AFTER_HOURS)
    horizon_72h = now_utc + timedelta(hours=RED_FLAG_LOOKAHEAD_HOURS)

    upcoming_72h: List[MacroEvent] = []
    upcoming_week: List[MacroEvent] = []

    for ev in events:
        if ev.event_utc - before_delta <= now_utc <= ev.event_utc + after_delta:
            active_event = ev
            minutes_to_unlock = max(1, int(math.ceil(((ev.event_utc + after_delta) - now_utc).total_seconds() / 60.0)))
        if now_utc - after_delta <= ev.event_utc <= horizon_72h:
            upcoming_72h.append(ev)
        if ev.event_utc >= now_utc - timedelta(hours=6):
            upcoming_week.append(ev)

    future_events = [e for e in events if e.event_utc >= now_utc]
    next_event = future_events[0] if future_events else None

    if active_event:
        logger.warning(
            "EVENT BLACKOUT ACTIVE: %s @ %s (~%dm to unlock)",
            active_event.title, active_event.event_tw_str, minutes_to_unlock or 0
        )
    else:
        logger.info(
            "Event Blackout: CLEAR (%s) | Next 72h events: %d | Next: %s",
            source_used,
            len(upcoming_72h),
            f"{next_event.title} @ {next_event.event_tw_str}" if next_event else "None",
        )

    return BlackoutStatus(
        is_blackout=active_event is not None,
        source=source_used,
        active_event=active_event,
        minutes_to_unlock=minutes_to_unlock,
        next_event=next_event,
        upcoming_72h_events=upcoming_72h[:6],
        upcoming_week_events=upcoming_week[:10],
    )


# ==============================================================================
# 3. OKX Public V5 Perpetual API Client (Zero-Repaint confirm == "1")
# ==============================================================================

class OKXClient:
    def __init__(self, session: requests.Session) -> None:
        self.session = session

    def _get(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for base in OKX_BASE_URLS:
            for attempt in range(1, 5):
                try:
                    resp = self.session.get(f"{base}{path}", params=params, timeout=15)
                    if resp.status_code == 429:
                        time.sleep(0.8 * attempt)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.5 * attempt)
        raise RuntimeError(f"OKX request failed for {path} ({params}): {last_err}")

    def resolve_instrument(self, asset: AssetConfig) -> str:
        for inst_id in asset.candidate_inst_ids:
            payload = self._get("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "5"})
            if payload.get("code") == "0" and payload.get("data"):
                if inst_id != asset.requested_inst_id:
                    logger.info(
                        "  %s: requested '%s' unavailable on OKX -> auto-resolved '%s'",
                        asset.symbol, asset.requested_inst_id, inst_id
                    )
                return inst_id
        raise RuntimeError(f"No available OKX instrument for {asset.symbol}: {asset.candidate_inst_ids}")

    def fetch_confirmed_4h_candles(self, inst_id: str, target_bars: int) -> pd.DataFrame:
        rows_by_ts: Dict[int, List[str]] = {}
        after: Optional[str] = None
        max_pages = 30

        for page in range(max_pages):
            endpoint = "/api/v5/market/candles" if page == 0 else "/api/v5/market/history-candles"
            params: Dict[str, Any] = {"instId": inst_id, "bar": "4H", "limit": "300"}
            if after is not None:
                params["after"] = after

            payload = self._get(endpoint, params)
            if payload.get("code") != "0":
                raise RuntimeError(f"OKX error on {endpoint} for {inst_id}: {payload}")

            data = payload.get("data", [])
            if not data:
                break

            oldest_ts: Optional[int] = None
            for b in data:
                ts_ms = int(b[0])
                if oldest_ts is None or ts_ms < oldest_ts:
                    oldest_ts = ts_ms
                if len(b) >= 9 and str(b[8]) == "1":
                    rows_by_ts[ts_ms] = b

            if len(rows_by_ts) >= target_bars:
                break
            if oldest_ts is None or str(oldest_ts) == after:
                break
            after = str(oldest_ts)
            time.sleep(0.08)

        sorted_ts = sorted(rows_by_ts.keys())
        if len(sorted_ts) > target_bars:
            sorted_ts = sorted_ts[-target_bars:]

        records = []
        for ts_ms in sorted_ts:
            b = rows_by_ts[ts_ms]
            open_utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC_TZ)
            close_utc = open_utc + timedelta(hours=4)
            records.append({
                "ts_ms": ts_ms,
                "open_time_utc": open_utc,
                "close_time_utc": close_utc,
                "open": float(b[1]),
                "high": float(b[2]),
                "low": float(b[3]),
                "close": float(b[4]),
                "volume": float(b[5]),
                "confirm": str(b[8]),
            })

        df = pd.DataFrame(records)
        assert (df["confirm"] == "1").all(), f"Zero-repaint violation on {inst_id}"
        return df

    def fetch_active_4h_candle(self, inst_id: str) -> Optional[Dict[str, Any]]:
        """Fetch currently open (unconfirmed, confirm=='0') 4H bar for intraday stop-loss settlement only."""
        try:
            payload = self._get("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "2"})
            if payload.get("code") == "0":
                for b in payload.get("data", []):
                    if len(b) >= 9 and str(b[8]) == "0":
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
            logger.warning("Active 4H candle unavailable for %s: %s", inst_id, exc)
        return None

    def fetch_funding_rate(self, inst_id: str) -> Optional[float]:
        """Fetch live funding rate normalized to 8H-equivalent scale across 1H/2H/4H/8H swaps."""
        if not inst_id.endswith("-SWAP"):
            return None
        try:
            payload = self._get("/api/v5/public/funding-rate", {"instId": inst_id})
            if payload.get("code") == "0" and payload.get("data"):
                d0 = payload["data"][0]
                val = d0.get("fundingRate")
                if val in (None, ""):
                    return None
                raw_fr = float(val)
                ft = d0.get("fundingTime")
                nft = d0.get("nextFundingTime")
                interval_h = 8.0
                if ft not in (None, "") and nft not in (None, ""):
                    diff_h = abs(int(nft) - int(ft)) / 3_600_000.0
                    if 0.5 <= diff_h <= 24.0:
                        interval_h = max(1.0, float(round(diff_h)))
                return raw_fr * (8.0 / interval_h)
        except Exception as exc:
            logger.warning("Funding rate unavailable for %s: %s", inst_id, exc)
        return None

    def fetch_recent_funding_history(self, inst_id: str, limit: int = 100) -> List[Tuple[int, float]]:
        """Fetch recent realized funding settlements [(ts_ms, realized_rate), ...] sorted ascending."""
        if not inst_id.endswith("-SWAP"):
            return []
        try:
            payload = self._get("/api/v5/public/funding-rate-history", {"instId": inst_id, "limit": str(limit)})
            if payload.get("code") == "0" and payload.get("data"):
                out: Dict[int, float] = {}
                for item in payload["data"]:
                    ts_s = item.get("fundingTime")
                    rv = item.get("realizedRate")
                    if rv in (None, ""):
                        rv = item.get("fundingRate")
                    if ts_s not in (None, "") and rv not in (None, ""):
                        out[int(ts_s)] = float(rv)
                return sorted(out.items(), key=lambda x: x[0])
        except Exception as exc:
            logger.warning("Funding history unavailable for %s: %s", inst_id, exc)
        return []

    def fetch_open_interest_usd(self, inst_id: str) -> Optional[float]:
        if not inst_id.endswith("-SWAP"):
            return None
        try:
            payload = self._get("/api/v5/public/open-interest", {"instType": "SWAP", "instId": inst_id})
            if payload.get("code") == "0" and payload.get("data"):
                val = payload["data"][0].get("oiUsd")
                return float(val) if val not in (None, "") else None
        except Exception as exc:
            logger.warning("OI unavailable for %s: %s", inst_id, exc)
        return None


# ==============================================================================
# 4. Indicators, Signal Rules (Frozen v2) & Macro/Funding Filters
# ==============================================================================

def compute_indicators_and_align_macro(df_4h: pd.DataFrame, macro_snap: MacroSnapshot) -> pd.DataFrame:
    df = df_4h.copy()
    close = df["close"]
    high = df["high"]
    low = df["low"]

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

    # Donchian(20) strictly shifted by 1 (prior 20 bars only)
    df["dc_high20"] = high.rolling(20, min_periods=20).max().shift(1)
    df["dc_low20"] = low.rolling(20, min_periods=20).min().shift(1)

    # Bollinger Bands (20, 2.0) + 60-bar Low-Volatility Squeeze threshold (strictly shifted by 1)
    bb_mid = close.rolling(20, min_periods=20).mean()
    bb_std = close.rolling(20, min_periods=20).std(ddof=0)
    df["bb_mid20"] = bb_mid
    df["bb_u20"] = bb_mid + 2.0 * bb_std
    df["bb_l20"] = bb_mid - 2.0 * bb_std
    df["bb_width"] = (df["bb_u20"] - df["bb_l20"]) / bb_mid.replace(0.0, np.nan)
    df["prev_bb_width"] = df["bb_width"].shift(1)
    df["bb_width_q25_prev"] = df["bb_width"].rolling(60, min_periods=60).quantile(0.25).shift(1)

    # Prior bar references for B_RightPullback & Volume confirmation ratio
    df["prev_low"] = low.shift(1)
    df["prev_high"] = high.shift(1)
    df["prev_close"] = close.shift(1)
    df["prev_ema21"] = df["ema21"].shift(1)
    df["prev_ema50"] = df["ema50"].shift(1)
    vol_ma20 = df["volume"].rolling(20, min_periods=5).mean()
    df["vol_ratio"] = df["volume"] / vol_ma20.replace(0.0, np.nan)

    # Align strictly shift(1) NY-settled macro regime (01:00 ET rollover; Pandas 2.x & 3.x safe datetime64[ns])
    df["bar_ny_date"] = (
        (df["close_time_utc"].dt.tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1))
        .dt.tz_localize(None)
        .dt.normalize()
        .astype("datetime64[ns]")
    )
    ml = macro_snap.daily_df[["score_lag1", "regime_lag1"]].reset_index()
    ml.columns = ["bar_ny_date", "macro_score_lag1", "macro_regime_lag1"]
    ml["bar_ny_date"] = pd.to_datetime(ml["bar_ny_date"]).astype("datetime64[ns]")

    df = pd.merge_asof(
        df.sort_values("bar_ny_date"),
        ml.sort_values("bar_ny_date"),
        on="bar_ny_date",
        direction="backward",
    )
    df = df.sort_values("ts_ms").reset_index(drop=True)
    df["macro_score_lag1"] = df["macro_score_lag1"].fillna(0.0)
    df["macro_regime_lag1"] = df["macro_regime_lag1"].fillna("NEUTRAL")
    return df


def compute_strategy_signals(df: pd.DataFrame, strategy: str) -> np.ndarray:
    """
    Vectorized confirmed-bar signal array: +1 (LONG), -1 (SHORT), 0 (WAIT).
    Zero look-ahead: signal at bar i close executes on bar i+1 Open.
    """
    n = len(df)
    sig = np.zeros(n, dtype=np.int8)
    if strategy == "WATCH_ONLY":
        return sig

    close = df["close"].to_numpy()
    open_ = df["open"].to_numpy()
    ema21 = df["ema21"].to_numpy()
    ema50 = df["ema50"].to_numpy()
    ema100 = df["ema100"].to_numpy()

    if strategy == "A_Donchian":
        dc_h = df["dc_high20"].to_numpy()
        dc_l = df["dc_low20"].to_numpy()
        sig[(close > dc_h) & (close > ema100)] = 1
        sig[(close < dc_l) & (close < ema100)] = -1

    elif strategy == "B_RightPullback":
        p_low = df["prev_low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        p_close = df["prev_close"].to_numpy()
        p_ema21 = df["prev_ema21"].to_numpy()
        p_ema50 = df["prev_ema50"].to_numpy()
        ema50_p3 = df["ema50_prev3"].to_numpy()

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

    elif strategy == "C_VolSqueeze":
        pbw = df["prev_bb_width"].to_numpy()
        q25 = df["bb_width_q25_prev"].to_numpy()
        bu = df["bb_u20"].to_numpy()
        bl = df["bb_l20"].to_numpy()
        sq = pbw <= q25
        sig[sq & (close > bu) & (close > ema100)] = 1
        sig[sq & (close < bl) & (close < ema100)] = -1
    else:
        raise ValueError(f"Unsupported strategy: {strategy}")

    return sig


def check_macro_and_funding_gate(
    direction: int,
    asset: AssetConfig,
    macro_regime: str,
    funding_rate: Optional[float],
) -> Tuple[bool, str]:
    """
    Filter check:
    - GOLD: use_macro_filter=True (RISK_OFF blocks LONG; RISK_ON blocks SHORT), use_funding_filter=False.
    - SOL & ETH: RISK_OFF blocks LONG; RISK_ON blocks SHORT; extreme funding blocks crowded side.
    """
    if asset.use_macro_filter:
        if direction == 1 and macro_regime == "RISK_OFF":
            return (False, "BLOCKED: MACRO_RISK_OFF_NO_LONG")
        if direction == -1 and macro_regime == "RISK_ON":
            return (False, "BLOCKED: MACRO_RISK_ON_NO_SHORT")

    if asset.use_funding_filter and funding_rate is not None and not math.isnan(funding_rate):
        if direction == 1 and funding_rate >= FUNDING_CROWDED_LONG:
            return (False, f"BLOCKED: FUNDING_CROWDED_LONG ({funding_rate*100:+.3f}%)")
        if direction == -1 and funding_rate <= FUNDING_CROWDED_SHORT:
            return (False, f"BLOCKED: FUNDING_CROWDED_SHORT ({funding_rate*100:+.3f}%)")

    tag = f"MACRO_{macro_regime}_PASS" if asset.use_macro_filter else "INDEPENDENT_PASS"
    return (True, tag)


def compute_position_size(
    equity: float,
    entry_price: float,
    atr14: float,
    risk_pct: float = RISK_PCT,
    max_leverage: float = MAX_LEVERAGE,
) -> Tuple[float, float, float, float, float]:
    """
    2% equity risk sizing with 2.5x ATR initial stop distance.
    Returns (qty, notional_usd, leverage, effective_risk_usd, stop_dist).
    """
    stop_dist = CHANDELIER_ATR_MULT * atr14
    if stop_dist <= 0 or entry_price <= 0 or equity <= 0:
        return (0.0, 0.0, 0.0, 0.0, 0.0)
    raw_qty = (equity * risk_pct) / stop_dist
    max_qty = (equity * max_leverage) / entry_price
    qty = min(raw_qty, max_qty)
    notional = qty * entry_price
    leverage = notional / equity if equity > 0 else 0.0
    eff_risk = qty * stop_dist
    return (qty, notional, leverage, eff_risk, stop_dist)


# ==============================================================================
# 5. Individual Asset & True 3-Coin Combined Portfolio Backtest (IS / OOS)
# ==============================================================================

def _finalize_metrics(
    label: str,
    period_str: str,
    initial_equity: float,
    final_equity: float,
    trade_pnls: List[float],
    trade_rs: List[float],
    max_dd_pct: float,
    blocked_signals: int,
    equity_curve: List[float],
    trade_breakdown: Optional[Dict[str, int]] = None,
) -> BacktestMetrics:
    total = len(trade_pnls)
    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p <= 0]
    win_rs = [r for r in trade_rs if r > 0]
    loss_rs = [r for r in trade_rs if r <= 0]

    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)

    avg_win_r = float(np.mean(win_rs)) if win_rs else 0.0
    avg_loss_r = abs(float(np.mean(loss_rs))) if loss_rs else 0.0
    payoff = (avg_win_r / avg_loss_r) if avg_loss_r > 0 else (float("inf") if avg_win_r > 0 else 0.0)

    wr = (len(wins) / total * 100.0) if total > 0 else 0.0
    ret_pct = (final_equity - initial_equity) / initial_equity * 100.0

    return BacktestMetrics(
        label=label,
        period_str=period_str,
        trades=total,
        wins=len(wins),
        losses=len(losses),
        win_rate_pct=wr,
        payoff_ratio=payoff,
        profit_factor=pf,
        total_return_pct=ret_pct,
        max_drawdown_pct=max_dd_pct,
        final_equity=final_equity,
        blocked_signals=blocked_signals,
        equity_curve=equity_curve,
        trade_breakdown=trade_breakdown or {},
    )


def run_single_asset_segment(
    df: pd.DataFrame,
    signals: np.ndarray,
    asset: AssetConfig,
    start_idx: int,
    end_idx: int,
    label: str,
) -> BacktestMetrics:
    """Standalone single-asset 2.5x ATR Chandelier Trailing Stop backtest over [start_idx, end_idx)."""
    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    closes = df["close"].to_numpy()
    atrs = df["atr14"].to_numpy()
    regimes = df["macro_regime_lag1"].to_numpy()

    period_str = (
        f"{df['open_time_utc'].iloc[start_idx].strftime('%Y-%m-%d')}~"
        f"{df['close_time_utc'].iloc[end_idx - 1].strftime('%Y-%m-%d')}"
    )

    equity = BASE_CAPITAL_USD
    peak_equity = equity
    max_dd_pct = 0.0
    equity_curve: List[float] = [equity]

    trade_pnls: List[float] = []
    trade_rs: List[float] = []
    blocked = 0

    in_pos = False
    direction = 0
    entry_price = 0.0
    sl_price = 0.0
    extreme_price = 0.0
    qty = 0.0
    risk_usd = 0.0
    entry_fee = 0.0
    pending_dir = 0

    for i in range(start_idx, end_idx):
        o_i, h_i, l_i, c_i, atr_i = opens[i], highs[i], lows[i], closes[i], atrs[i]

        # 1) Execute pending market entry at bar i Open
        if not in_pos and pending_dir != 0:
            prev_atr = atrs[i - 1]
            if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0:
                direction = pending_dir
                entry_price = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)
                qty, _, _, risk_usd, stop_dist = compute_position_size(equity, entry_price, prev_atr)
                sl_price = entry_price - stop_dist if direction == 1 else entry_price + stop_dist
                if qty > 0 and risk_usd > 0 and sl_price > 0:
                    entry_fee = qty * entry_price * TAKER_FEE
                    in_pos = True
                    extreme_price = entry_price

                    # Conservative same-bar SL check on entry bar
                    if (direction == 1 and l_i <= sl_price) or (direction == -1 and h_i >= sl_price):
                        fill_sl = sl_price * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_price * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                        net = gross - entry_fee - qty * fill_sl * TAKER_FEE
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / risk_usd)
                        in_pos = False
                    elif atr_i > 0 and not math.isnan(atr_i):
                        if direction == 1:
                            extreme_price = max(extreme_price, h_i)
                            sl_price = max(sl_price, extreme_price - CHANDELIER_ATR_MULT * atr_i)
                        else:
                            extreme_price = min(extreme_price, l_i)
                            sl_price = min(sl_price, extreme_price + CHANDELIER_ATR_MULT * atr_i)
                        if (direction == 1 and c_i <= sl_price) or (direction == -1 and c_i >= sl_price):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
                            net = gross - entry_fee - qty * fill_c * TAKER_FEE
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / risk_usd)
                            in_pos = False
            pending_dir = 0
        # 2) Manage open position (STRICT SL-FIRST + Close-Breach Settlement)
        elif in_pos:
            sl_hit = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
            if sl_hit:
                raw_exit = min(o_i, sl_price) if direction == 1 else max(o_i, sl_price)
                fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                net = gross - entry_fee - qty * fill_sl * TAKER_FEE
                equity += net
                trade_pnls.append(net)
                trade_rs.append(net / risk_usd)
                in_pos = False
            elif atr_i > 0 and not math.isnan(atr_i):
                if direction == 1:
                    extreme_price = max(extreme_price, h_i)
                    sl_price = max(sl_price, extreme_price - CHANDELIER_ATR_MULT * atr_i)
                else:
                    extreme_price = min(extreme_price, l_i)
                    sl_price = min(sl_price, extreme_price + CHANDELIER_ATR_MULT * atr_i)
                if (direction == 1 and c_i <= sl_price) or (direction == -1 and c_i >= sl_price):
                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
                    net = gross - entry_fee - qty * fill_c * TAKER_FEE
                    equity += net
                    trade_pnls.append(net)
                    trade_rs.append(net / risk_usd)
                    in_pos = False

        # 3) Mark-to-market equity & drawdown tracking at every bar close
        unreal = 0.0
        if in_pos:
            unreal = ((c_i - entry_price) * qty if direction == 1 else (entry_price - c_i) * qty) - entry_fee
        mtm_eq = equity + unreal
        if mtm_eq > peak_equity:
            peak_equity = mtm_eq
        dd = (mtm_eq - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
        if dd < max_dd_pct:
            max_dd_pct = dd
        equity_curve.append(mtm_eq)

        # 4) Signal evaluation on closed bar i (for bar i+1 Open)
        if not in_pos and i < end_idx - 1:
            raw_dir = int(signals[i])
            if raw_dir != 0:
                allowed, _ = check_macro_and_funding_gate(raw_dir, asset, str(regimes[i]), None)
                if allowed:
                    pending_dir = raw_dir
                else:
                    blocked += 1

    # Force mark-to-market close at segment end for clean IS/OOS boundary
    if in_pos:
        c_last = closes[end_idx - 1]
        fill_c = c_last * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_last * (1.0 + SLIPPAGE_PCT)
        gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
        net = gross - entry_fee - qty * fill_c * TAKER_FEE
        equity += net
        trade_pnls.append(net)
        trade_rs.append(net / risk_usd)
        equity_curve[-1] = equity
        if equity > peak_equity:
            peak_equity = equity
        dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
        if dd < max_dd_pct:
            max_dd_pct = dd

    return _finalize_metrics(
        label=label,
        period_str=period_str,
        initial_equity=BASE_CAPITAL_USD,
        final_equity=equity,
        trade_pnls=trade_pnls,
        trade_rs=trade_rs,
        max_dd_pct=max_dd_pct,
        blocked_signals=blocked,
        equity_curve=equity_curve,
    )


def run_combined_portfolio_backtest(
    asset_frames: Dict[str, pd.DataFrame],
    asset_signals: Dict[str, np.ndarray],
    active_assets: List[AssetConfig],
) -> Tuple[BacktestMetrics, BacktestMetrics]:
    """
    TRUE Event-Driven 3-Coin Combined Portfolio Backtest (GOLD + SOL + ETH):
    - Shared equity pool starting at BASE_CAPITAL_USD ($300), RISK_PCT = 2% per trade.
    - Timeline spans the full 2-year active union (SOL + ETH active from Dec 2024;
      GOLD joins automatically after its 110-bar warmup following its Apr 2025 OKX listing).
    - Split 70% IS / 30% OOS (OOS starts fresh at $300 flat; all 3 coins active for 100% of OOS!).
    - Real-time bar-by-bar Mark-to-Market equity captures concurrent multi-asset drawdowns honestly.
    """
    # Build per-asset indexed bar lookup after each asset's own WARMUP_BARS
    valid_ts_set = set()
    bar_lookup: Dict[str, Dict[int, Dict[str, Any]]] = {}

    for asset in active_assets:
        df = asset_frames[asset.symbol]
        sigs = asset_signals[asset.symbol]
        lookup: Dict[int, Dict[str, Any]] = {}
        for idx in range(WARMUP_BARS, len(df)):
            ts = int(df["ts_ms"].iloc[idx])
            valid_ts_set.add(ts)
            lookup[ts] = {
                "open": float(df["open"].iloc[idx]),
                "high": float(df["high"].iloc[idx]),
                "low": float(df["low"].iloc[idx]),
                "close": float(df["close"].iloc[idx]),
                "atr": float(df["atr14"].iloc[idx]),
                "prev_atr": float(df["atr14"].iloc[idx - 1]),
                "regime": str(df["macro_regime_lag1"].iloc[idx]),
                "sig": int(sigs[idx]),
                "open_utc": df["open_time_utc"].iloc[idx],
                "close_utc": df["close_time_utc"].iloc[idx],
            }
        bar_lookup[asset.symbol] = lookup

    all_ts = sorted(valid_ts_set)
    split_pos = int(len(all_ts) * IS_RATIO)

    def _sim_portfolio_slice(ts_slice: List[int], seg_label: str) -> BacktestMetrics:
        start_dt = datetime.fromtimestamp(ts_slice[0] / 1000.0, tz=UTC_TZ)
        end_dt = datetime.fromtimestamp(ts_slice[-1] / 1000.0, tz=UTC_TZ) + timedelta(hours=4)
        period_str = f"{start_dt.strftime('%Y-%m-%d')}~{end_dt.strftime('%Y-%m-%d')}"

        equity = BASE_CAPITAL_USD
        peak_equity = equity
        max_dd_pct = 0.0
        equity_curve: List[float] = [equity]

        trade_pnls: List[float] = []
        trade_rs: List[float] = []
        breakdown: Dict[str, int] = {a.symbol: 0 for a in active_assets}
        blocked = 0

        positions: Dict[str, Optional[Dict[str, Any]]] = {a.symbol: None for a in active_assets}
        pending: Dict[str, int] = {a.symbol: 0 for a in active_assets}
        last_close_map: Dict[str, float] = {}

        n_ts = len(ts_slice)
        for step_i, ts in enumerate(ts_slice):
            # Step 1: Process entries & active positions for every asset present at timestamp ts
            for asset in active_assets:
                sym = asset.symbol
                bar = bar_lookup[sym].get(ts)
                if bar is None:
                    continue
                o_i, h_i, l_i, c_i, atr_i = bar["open"], bar["high"], bar["low"], bar["close"], bar["atr"]
                last_close_map[sym] = c_i
                pos = positions[sym]

                if pos is None and pending[sym] != 0:
                    prev_atr = bar["prev_atr"]
                    if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0 and equity > 0:
                        direction = pending[sym]
                        entry_p = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)

                        # Cap combined portfolio leverage across all open positions at MAX_LEVERAGE
                        used_notional = sum(
                            p["qty"] * last_close_map.get(s, p["entry"])
                            for s, p in positions.items()
                            if p is not None
                        )
                        avail_notional = max(0.0, equity * MAX_LEVERAGE - used_notional)
                        qty, notional, _, risk_usd, stop_dist = compute_position_size(equity, entry_p, prev_atr)
                        if notional > avail_notional and entry_p > 0:
                            qty = avail_notional / entry_p
                            risk_usd = qty * stop_dist

                        sl_p = entry_p - stop_dist if direction == 1 else entry_p + stop_dist
                        if qty > 0 and risk_usd > 0 and sl_p > 0:
                            entry_fee = qty * entry_p * TAKER_FEE
                            # Conservative entry-bar SL check
                            if (direction == 1 and l_i <= sl_p) or (direction == -1 and h_i >= sl_p):
                                fill_sl = sl_p * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_p * (1.0 + SLIPPAGE_PCT)
                                gross = (fill_sl - entry_p) * qty if direction == 1 else (entry_p - fill_sl) * qty
                                net = gross - entry_fee - qty * fill_sl * TAKER_FEE
                                equity += net
                                trade_pnls.append(net)
                                trade_rs.append(net / risk_usd)
                                breakdown[sym] += 1
                            else:
                                ext = entry_p
                                if atr_i > 0 and not math.isnan(atr_i):
                                    if direction == 1:
                                        ext = max(ext, h_i)
                                        sl_p = max(sl_p, ext - CHANDELIER_ATR_MULT * atr_i)
                                    else:
                                        ext = min(ext, l_i)
                                        sl_p = min(sl_p, ext + CHANDELIER_ATR_MULT * atr_i)
                                if (direction == 1 and c_i <= sl_p) or (direction == -1 and c_i >= sl_p):
                                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                                    gross = (fill_c - entry_p) * qty if direction == 1 else (entry_p - fill_c) * qty
                                    net = gross - entry_fee - qty * fill_c * TAKER_FEE
                                    equity += net
                                    trade_pnls.append(net)
                                    trade_rs.append(net / risk_usd)
                                    breakdown[sym] += 1
                                else:
                                    positions[sym] = {
                                        "dir": direction,
                                        "entry": entry_p,
                                        "sl": sl_p,
                                        "ext": ext,
                                        "qty": qty,
                                        "risk_usd": risk_usd,
                                        "entry_fee": entry_fee,
                                    }
                    pending[sym] = 0

                elif pos is not None:
                    direction = pos["dir"]
                    sl_p = pos["sl"]
                    sl_hit = (l_i <= sl_p) if direction == 1 else (h_i >= sl_p)
                    if sl_hit:
                        raw_exit = min(o_i, sl_p) if direction == 1 else max(o_i, sl_p)
                        fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - pos["entry"]) * pos["qty"] if direction == 1 else (pos["entry"] - fill_sl) * pos["qty"]
                        net = gross - pos["entry_fee"] - pos["qty"] * fill_sl * TAKER_FEE
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[sym] += 1
                        positions[sym] = None
                    elif atr_i > 0 and not math.isnan(atr_i):
                        if direction == 1:
                            pos["ext"] = max(pos["ext"], h_i)
                            pos["sl"] = max(pos["sl"], pos["ext"] - CHANDELIER_ATR_MULT * atr_i)
                        else:
                            pos["ext"] = min(pos["ext"], l_i)
                            pos["sl"] = min(pos["sl"], pos["ext"] + CHANDELIER_ATR_MULT * atr_i)
                        if (direction == 1 and c_i <= pos["sl"]) or (direction == -1 and c_i >= pos["sl"]):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - pos["entry"]) * pos["qty"] if direction == 1 else (pos["entry"] - fill_c) * pos["qty"]
                            net = gross - pos["entry_fee"] - pos["qty"] * fill_c * TAKER_FEE
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / pos["risk_usd"])
                            breakdown[sym] += 1
                            positions[sym] = None

                # Queue new signal on bar close for next bar Open
                if positions[sym] is None and step_i < n_ts - 1:
                    raw_dir = bar["sig"]
                    if raw_dir != 0:
                        allowed, _ = check_macro_and_funding_gate(raw_dir, asset, bar["regime"], None)
                        if allowed:
                            pending[sym] = raw_dir
                        else:
                            blocked += 1

            # Step 2: True combined Mark-to-Market portfolio equity & drawdown
            unreal_total = 0.0
            for sym, pos in positions.items():
                if pos is not None and sym in last_close_map:
                    c_cur = last_close_map[sym]
                    u = (c_cur - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - c_cur) * pos["qty"]
                    unreal_total += u - pos["entry_fee"]

            mtm_eq = equity + unreal_total
            if mtm_eq > peak_equity:
                peak_equity = mtm_eq
            dd = (mtm_eq - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
            if dd < max_dd_pct:
                max_dd_pct = dd
            equity_curve.append(mtm_eq)

        # Force close any open positions at slice boundary (clean IS/OOS separation)
        for sym, pos in positions.items():
            if pos is not None and sym in last_close_map:
                c_last = last_close_map[sym]
                fill_c = c_last * (1.0 - SLIPPAGE_PCT) if pos["dir"] == 1 else c_last * (1.0 + SLIPPAGE_PCT)
                gross = (fill_c - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - fill_c) * pos["qty"]
                net = gross - pos["entry_fee"] - pos["qty"] * fill_c * TAKER_FEE
                equity += net
                trade_pnls.append(net)
                trade_rs.append(net / pos["risk_usd"])
                breakdown[sym] += 1
        equity_curve[-1] = equity
        if equity > peak_equity:
            peak_equity = equity
        dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
        if dd < max_dd_pct:
            max_dd_pct = dd

        return _finalize_metrics(
            label=seg_label,
            period_str=period_str,
            initial_equity=BASE_CAPITAL_USD,
            final_equity=equity,
            trade_pnls=trade_pnls,
            trade_rs=trade_rs,
            max_dd_pct=max_dd_pct,
            blocked_signals=blocked,
            equity_curve=equity_curve,
            trade_breakdown=breakdown,
        )

    is_port = _sim_portfolio_slice(all_ts[:split_pos], "3-Coin Portfolio IS (70%)")
    oos_port = _sim_portfolio_slice(all_ts[split_pos:], "3-Coin Portfolio OOS (30%)")
    return is_port, oos_port


def run_arena_portfolio_backtest(
    asset_frames: Dict[str, pd.DataFrame],
    slot_specs: List[Tuple[str, AssetConfig, np.ndarray]],
    risk_pct: float,
    label_prefix: str,
) -> Tuple[BacktestMetrics, BacktestMetrics]:
    """
    Event-driven shared-capital backtest for any multi-strategy arena portfolio (A / B / D / F).
    Each slot (slot_id, asset_cfg, signals_arr) runs its own independent position while sharing
    BASE_CAPITAL_USD ($300) and total leverage cap MAX_LEVERAGE.
    """
    valid_ts_set = set()
    bar_lookup: Dict[str, Dict[int, Dict[str, Any]]] = {}

    for slot_id, asset, sigs in slot_specs:
        df = asset_frames[asset.symbol]
        lu: Dict[int, Dict[str, Any]] = {}
        for idx in range(WARMUP_BARS, len(df)):
            ts = int(df["ts_ms"].iloc[idx])
            valid_ts_set.add(ts)
            lu[ts] = {
                "open": float(df["open"].iloc[idx]),
                "high": float(df["high"].iloc[idx]),
                "low": float(df["low"].iloc[idx]),
                "close": float(df["close"].iloc[idx]),
                "atr": float(df["atr14"].iloc[idx]),
                "prev_atr": float(df["atr14"].iloc[idx - 1]),
                "regime": str(df["macro_regime_lag1"].iloc[idx]),
                "sig": int(sigs[idx]),
            }
        bar_lookup[slot_id] = lu

    all_ts = sorted(valid_ts_set)
    split_pos = int(len(all_ts) * IS_RATIO)

    def _sim(ts_slice: List[int], seg_label: str) -> BacktestMetrics:
        start_dt = datetime.fromtimestamp(ts_slice[0] / 1000.0, tz=UTC_TZ)
        end_dt = datetime.fromtimestamp(ts_slice[-1] / 1000.0, tz=UTC_TZ) + timedelta(hours=4)
        period_str = f"{start_dt.strftime('%Y-%m-%d')}~{end_dt.strftime('%Y-%m-%d')}"

        equity = BASE_CAPITAL_USD
        peak_equity = equity
        max_dd_pct = 0.0
        equity_curve: List[float] = [equity]
        trade_pnls: List[float] = []
        trade_rs: List[float] = []
        breakdown: Dict[str, int] = {slot_id: 0 for slot_id, _, _ in slot_specs}
        blocked = 0

        positions: Dict[str, Optional[Dict[str, Any]]] = {slot_id: None for slot_id, _, _ in slot_specs}
        pending: Dict[str, int] = {slot_id: 0 for slot_id, _, _ in slot_specs}
        last_close_map: Dict[str, float] = {}
        n_ts = len(ts_slice)

        for step_i, ts in enumerate(ts_slice):
            for slot_id, asset, _ in slot_specs:
                bar = bar_lookup[slot_id].get(ts)
                if bar is None:
                    continue
                o_i, h_i, l_i, c_i, atr_i = bar["open"], bar["high"], bar["low"], bar["close"], bar["atr"]
                last_close_map[slot_id] = c_i
                pos = positions[slot_id]

                if pos is None and pending[slot_id] != 0:
                    prev_atr = bar["prev_atr"]
                    if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0 and equity > 0:
                        direction = pending[slot_id]
                        entry_p = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)
                        used_notional = sum(
                            p["qty"] * last_close_map.get(s, p["entry"])
                            for s, p in positions.items()
                            if p is not None
                        )
                        avail_notional = max(0.0, equity * MAX_LEVERAGE - used_notional)
                        qty, notional, _, risk_usd, stop_dist = compute_position_size(
                            equity, entry_p, prev_atr, risk_pct=risk_pct
                        )
                        if notional > avail_notional and entry_p > 0:
                            qty = avail_notional / entry_p
                            risk_usd = qty * stop_dist
                        sl_p = entry_p - stop_dist if direction == 1 else entry_p + stop_dist
                        if qty > 0 and risk_usd > 0 and sl_p > 0:
                            entry_fee = qty * entry_p * TAKER_FEE
                            if (direction == 1 and l_i <= sl_p) or (direction == -1 and h_i >= sl_p):
                                fill_sl = sl_p * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_p * (1.0 + SLIPPAGE_PCT)
                                gross = (fill_sl - entry_p) * qty if direction == 1 else (entry_p - fill_sl) * qty
                                net = gross - entry_fee - qty * fill_sl * TAKER_FEE
                                equity += net
                                trade_pnls.append(net)
                                trade_rs.append(net / risk_usd)
                                breakdown[slot_id] += 1
                            else:
                                ext = entry_p
                                if atr_i > 0 and not math.isnan(atr_i):
                                    if direction == 1:
                                        ext = max(ext, h_i)
                                        sl_p = max(sl_p, ext - CHANDELIER_ATR_MULT * atr_i)
                                    else:
                                        ext = min(ext, l_i)
                                        sl_p = min(sl_p, ext + CHANDELIER_ATR_MULT * atr_i)
                                if (direction == 1 and c_i <= sl_p) or (direction == -1 and c_i >= sl_p):
                                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                                    gross = (fill_c - entry_p) * qty if direction == 1 else (entry_p - fill_c) * qty
                                    net = gross - entry_fee - qty * fill_c * TAKER_FEE
                                    equity += net
                                    trade_pnls.append(net)
                                    trade_rs.append(net / risk_usd)
                                    breakdown[slot_id] += 1
                                else:
                                    positions[slot_id] = {
                                        "dir": direction,
                                        "entry": entry_p,
                                        "sl": sl_p,
                                        "ext": ext,
                                        "qty": qty,
                                        "risk_usd": risk_usd,
                                        "entry_fee": entry_fee,
                                    }
                    pending[slot_id] = 0

                elif pos is not None:
                    d = pos["dir"]
                    sl_p = pos["sl"]
                    if (l_i <= sl_p) if d == 1 else (h_i >= sl_p):
                        raw_exit = min(o_i, sl_p) if d == 1 else max(o_i, sl_p)
                        fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if d == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - pos["entry"]) * pos["qty"] if d == 1 else (pos["entry"] - fill_sl) * pos["qty"]
                        net = gross - pos["entry_fee"] - pos["qty"] * fill_sl * TAKER_FEE
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[slot_id] += 1
                        positions[slot_id] = None
                    elif atr_i > 0 and not math.isnan(atr_i):
                        if d == 1:
                            pos["ext"] = max(pos["ext"], h_i)
                            pos["sl"] = max(pos["sl"], pos["ext"] - CHANDELIER_ATR_MULT * atr_i)
                        else:
                            pos["ext"] = min(pos["ext"], l_i)
                            pos["sl"] = min(pos["sl"], pos["ext"] + CHANDELIER_ATR_MULT * atr_i)
                        if (d == 1 and c_i <= pos["sl"]) or (d == -1 and c_i >= pos["sl"]):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if d == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - pos["entry"]) * pos["qty"] if d == 1 else (pos["entry"] - fill_c) * pos["qty"]
                            net = gross - pos["entry_fee"] - pos["qty"] * fill_c * TAKER_FEE
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / pos["risk_usd"])
                            breakdown[slot_id] += 1
                            positions[slot_id] = None

                if positions[slot_id] is None and step_i < n_ts - 1:
                    raw_dir = bar["sig"]
                    if raw_dir != 0:
                        allowed, _ = check_macro_and_funding_gate(raw_dir, asset, bar["regime"], None)
                        if allowed:
                            pending[slot_id] = raw_dir
                        else:
                            blocked += 1

            unreal_total = 0.0
            for slot_id, pos in positions.items():
                if pos is not None and slot_id in last_close_map:
                    c_cur = last_close_map[slot_id]
                    u = (c_cur - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - c_cur) * pos["qty"]
                    unreal_total += u - pos["entry_fee"]

            mtm_eq = equity + unreal_total
            if mtm_eq > peak_equity:
                peak_equity = mtm_eq
            dd = (mtm_eq - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
            if dd < max_dd_pct:
                max_dd_pct = dd
            equity_curve.append(mtm_eq)

        for slot_id, pos in positions.items():
            if pos is not None and slot_id in last_close_map:
                c_last = last_close_map[slot_id]
                fill_c = c_last * (1.0 - SLIPPAGE_PCT) if pos["dir"] == 1 else c_last * (1.0 + SLIPPAGE_PCT)
                gross = (fill_c - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - fill_c) * pos["qty"]
                net = gross - pos["entry_fee"] - pos["qty"] * fill_c * TAKER_FEE
                equity += net
                trade_pnls.append(net)
                trade_rs.append(net / pos["risk_usd"])
                breakdown[slot_id] += 1
        equity_curve[-1] = equity
        if equity > peak_equity:
            peak_equity = equity
        dd = (equity - peak_equity) / peak_equity * 100.0 if peak_equity > 0 else 0.0
        if dd < max_dd_pct:
            max_dd_pct = dd

        return _finalize_metrics(
            label=seg_label,
            period_str=period_str,
            initial_equity=BASE_CAPITAL_USD,
            final_equity=equity,
            trade_pnls=trade_pnls,
            trade_rs=trade_rs,
            max_dd_pct=max_dd_pct,
            blocked_signals=blocked,
            equity_curve=equity_curve,
            trade_breakdown=breakdown,
        )

    return _sim(all_ts[:split_pos], f"{label_prefix} IS"), _sim(all_ts[split_pos:], f"{label_prefix} OOS")


def compute_arena_live_stats(
    portfolio_cfg: Dict[str, Any],
    trend_rows: List[Dict[str, str]],
    squeeze_rows: List[Dict[str, str]],
    expansion_rows: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Aggregate real forward-test ledger metrics for an arena portfolio (scaling PnL by risk_pct / RISK_PCT)."""
    scale = (float(portfolio_cfg["risk_pct"]) / RISK_PCT) if RISK_PCT > 0 else 1.0
    member_slots = set(portfolio_cfg["slots"])

    closed_pnls: List[float] = []
    closed_rs: List[float] = []
    open_labels: List[str] = []
    open_long = 0
    open_short = 0

    for sleeve_tag, rows in (("TREND", trend_rows), ("SQUEEZE", squeeze_rows), ("EXPANSION", expansion_rows or [])):
        for r in rows:
            sym = r.get("symbol", "")
            if (sleeve_tag, sym) not in member_slots:
                continue
            if r.get("status") == "CLOSED" and r.get("realized_pnl_usd"):
                closed_pnls.append(float(r["realized_pnl_usd"]) * scale)
                if r.get("realized_r"):
                    closed_rs.append(float(r["realized_r"]))
            elif r.get("status") == "OPEN":
                if sleeve_tag == "SQUEEZE":
                    short_tag = "蓄力"
                elif sleeve_tag == "EXPANSION":
                    st_name = r.get("strategy", "")
                    if st_name == "C_VolSqueeze":
                        short_tag = "擴充蓄力"
                    elif st_name == "A_Donchian":
                        short_tag = "擴充突破"
                    else:
                        short_tag = "擴充回踩"
                else:
                    short_tag = "趨勢"
                dir_v = r.get("direction", "")
                if dir_v == "LONG":
                    open_long += 1
                elif dir_v == "SHORT":
                    open_short += 1
                open_labels.append(f"{sym}({short_tag} {dir_v})")

    n_closed = len(closed_pnls)
    wins = sum(1 for p in closed_pnls if p > 0)
    wr = (wins / n_closed * 100.0) if n_closed > 0 else 0.0
    return {
        "closed_trades": n_closed,
        "wins": wins,
        "win_rate_pct": wr,
        "realized_pnl_usd": sum(closed_pnls),
        "realized_r": sum(closed_rs),
        "open_count": len(open_labels),
        "open_long": open_long,
        "open_short": open_short,
        "max_same_dir": max(open_long, open_short),
        "open_labels": open_labels,
    }


# ==============================================================================
# 6. Automated Position Reconciliation & Settlement Ledger (docs/live_signals.csv)
# ==============================================================================

LEDGER_COLUMNS = [
    "signal_id",
    "recorded_at_tw",
    "entry_time_tw",
    "entry_ts_ms",
    "symbol",
    "inst_id",
    "strategy",
    "direction",
    "status",
    "macro_regime",
    "macro_score",
    "entry_price",
    "initial_sl",
    "trailing_sl",
    "extreme_price",
    "qty",
    "notional_usd",
    "leverage",
    "risk_usd",
    "exit_time_tw",
    "exit_price",
    "fee_usd",
    "realized_pnl_usd",
    "realized_r",
    "cum_pnl_usd",
    "last_updated_tw",
    "notes",
]


def load_ledger(csv_path: Path = CSV_PATH) -> List[Dict[str, str]]:
    """Load existing v2 ledger rows; safely skips legacy v1 non-position WAIT rows."""
    rows: List[Dict[str, str]] = []
    if not csv_path.exists():
        return rows
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or "status" not in reader.fieldnames:
            logger.info("Detected legacy CSV schema in %s; migrating cleanly to v2 settlement ledger.", csv_path)
            return rows
        seen = set()
        for r in reader:
            sid = r.get("signal_id", "").strip()
            if sid and sid not in seen and r.get("status") in ("OPEN", "CLOSED"):
                seen.add(sid)
                rows.append(r)
    return rows


def reconcile_open_positions(
    ledger_rows: List[Dict[str, str]],
    asset_frames: Dict[str, pd.DataFrame],
    asset_decimals: Dict[str, int],
    now_utc: datetime,
    active_bars: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
    funding_histories: Optional[Dict[str, List[Tuple[int, float]]]] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Reconcile all OPEN rows in docs/live_signals.csv against confirmed 4H bars
    strictly AFTER entry_ts_ms, plus intraday stop-loss check on the active unconfirmed 4H bar:
    - Updates Chandelier 2.5x ATR Trailing Stop strictly on surviving confirmed bars (zero-repaint).
    - Immediately settles at bar close if a newly ratcheted stop is already crossed by bar close
      (preventing un-placeable exchange stop orders).
    - Includes realized OKX funding settlements accrued while the position is open.
    Returns (updated_rows, newly_closed_rows).
    """
    updated_tw = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")
    now_ms = int(now_utc.timestamp() * 1000)
    newly_closed: List[Dict[str, str]] = []

    for row in ledger_rows:
        if row.get("status") != "OPEN":
            continue

        sym = row.get("symbol", "")
        df = asset_frames.get(sym)
        if df is None or df.empty:
            continue

        d = asset_decimals.get(sym, 2)
        direction = 1 if row.get("direction") == "LONG" else -1
        entry_ts_ms = int(float(row["entry_ts_ms"]))
        entry_price = float(row["entry_price"])
        init_sl = float(row["initial_sl"])
        qty = float(row["qty"])
        risk_usd = float(row["risk_usd"]) if row.get("risk_usd") else abs(entry_price - init_sl) * qty
        fr_events = (funding_histories or {}).get(sym) or []

        # Replay deterministically over every confirmed bar strictly after entry bar
        sub = df[df["ts_ms"] > entry_ts_ms].sort_values("ts_ms")
        trail_sl = init_sl
        ext_price = entry_price
        acc_funding = 0.0
        last_settled_ts = entry_ts_ms + 14_400_000
        closed_hit = False

        for _, bar in sub.iterrows():
            b_open_ts = int(bar["ts_ms"])
            b_close_ts = b_open_ts + 14_400_000
            o_i = float(bar["open"])
            h_i = float(bar["high"])
            l_i = float(bar["low"])
            c_i = float(bar["close"])
            atr_i = float(bar["atr14"])

            # 1) STRICT SL-FIRST check against current trailing_sl
            hit = (l_i <= trail_sl) if direction == 1 else (h_i >= trail_sl)
            if hit:
                raw_exit = min(o_i, trail_sl) if direction == 1 else max(o_i, trail_sl)
                fill_exit = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                gross = (fill_exit - entry_price) * qty if direction == 1 else (entry_price - fill_exit) * qty
                fee = qty * entry_price * TAKER_FEE + qty * fill_exit * TAKER_FEE
                net_pnl = gross - fee + acc_funding
                r_mult = (net_pnl / risk_usd) if risk_usd > 0 else 0.0
                fr_tag = f" | FUNDING=${acc_funding:+.2f}" if abs(acc_funding) >= 0.005 else ""

                row["status"] = "CLOSED"
                row["trailing_sl"] = f"{trail_sl:.{d}f}"
                row["extreme_price"] = f"{ext_price:.{d}f}"
                row["exit_time_tw"] = fmt_tw(bar["close_time_utc"])
                row["exit_price"] = f"{fill_exit:.{d}f}"
                row["fee_usd"] = f"{fee:.2f}"
                row["realized_pnl_usd"] = f"{net_pnl:.2f}"
                row["realized_r"] = f"{r_mult:+.2f}"
                row["last_updated_tw"] = updated_tw
                row["notes"] = f"CLOSED: CHANDELIER_2.5ATR_TRAIL_STOP{fr_tag}"
                newly_closed.append(row)
                closed_hit = True
                logger.info(
                    "  Auto-settled %s %s (%s): exit=%s, net_pnl=$%+.2f (%+.2fR)",
                    sym, row["direction"], row["signal_id"], row["exit_price"], net_pnl, r_mult
                )
                break

            # Accrue realized funding settlements inside (b_open_ts, b_close_ts] on surviving bar
            if fr_events:
                for ft, fr_rate in fr_events:
                    if b_open_ts < ft <= b_close_ts:
                        acc_funding += -(qty * c_i * fr_rate) if direction == 1 else +(qty * c_i * fr_rate)
            last_settled_ts = b_close_ts

            # 2) Ratchet Chandelier trailing stop strictly in favor of trade
            if atr_i > 0 and not math.isnan(atr_i):
                if direction == 1:
                    ext_price = max(ext_price, h_i)
                    trail_sl = max(trail_sl, ext_price - CHANDELIER_ATR_MULT * atr_i)
                else:
                    ext_price = min(ext_price, l_i)
                    trail_sl = min(trail_sl, ext_price + CHANDELIER_ATR_MULT * atr_i)

                # Close-Breach check: if bar close already crossed newly ratcheted stop, settle at close
                close_breached = (c_i <= trail_sl) if direction == 1 else (c_i >= trail_sl)
                if close_breached:
                    fill_exit = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_exit - entry_price) * qty if direction == 1 else (entry_price - fill_exit) * qty
                    fee = qty * entry_price * TAKER_FEE + qty * fill_exit * TAKER_FEE
                    net_pnl = gross - fee + acc_funding
                    r_mult = (net_pnl / risk_usd) if risk_usd > 0 else 0.0
                    fr_tag = f" | FUNDING=${acc_funding:+.2f}" if abs(acc_funding) >= 0.005 else ""

                    row["status"] = "CLOSED"
                    row["trailing_sl"] = f"{trail_sl:.{d}f}"
                    row["extreme_price"] = f"{ext_price:.{d}f}"
                    row["exit_time_tw"] = fmt_tw(bar["close_time_utc"])
                    row["exit_price"] = f"{fill_exit:.{d}f}"
                    row["fee_usd"] = f"{fee:.2f}"
                    row["realized_pnl_usd"] = f"{net_pnl:.2f}"
                    row["realized_r"] = f"{r_mult:+.2f}"
                    row["last_updated_tw"] = updated_tw
                    row["notes"] = f"CLOSED: CHANDELIER_2.5ATR_CLOSE_BREACH{fr_tag}"
                    newly_closed.append(row)
                    closed_hit = True
                    logger.info(
                        "  Auto-settled (close-breach) %s %s (%s): close=%s crossed trail_sl=%s -> net_pnl=$%+.2f (%+.2fR)",
                        sym, row["direction"], row["signal_id"], f"{c_i:.{d}f}", row["trailing_sl"], net_pnl, r_mult
                    )
                    break

        if not closed_hit:
            # Preserve monotonic ratchet even if historical bar window shifted
            prev_trail = float(row["trailing_sl"]) if row.get("trailing_sl") else trail_sl
            trail_sl = max(trail_sl, prev_trail) if direction == 1 else min(trail_sl, prev_trail)

            # Intraday stop-loss check on active unconfirmed 4H candle (SL-only; never ratchets trailing_sl!)
            ab = (active_bars or {}).get(sym)
            if ab is not None and int(ab["ts_ms"]) > entry_ts_ms:
                ab_o = float(ab["open"])
                ab_h = float(ab["high"])
                ab_l = float(ab["low"])
                intraday_hit = (ab_l <= trail_sl) if direction == 1 else (ab_h >= trail_sl)
                if intraday_hit:
                    raw_exit = min(ab_o, trail_sl) if direction == 1 else max(ab_o, trail_sl)
                    fill_exit = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                    if fr_events:
                        for ft, fr_rate in fr_events:
                            if last_settled_ts < ft <= now_ms:
                                acc_funding += -(qty * fill_exit * fr_rate) if direction == 1 else +(qty * fill_exit * fr_rate)
                    gross = (fill_exit - entry_price) * qty if direction == 1 else (entry_price - fill_exit) * qty
                    fee = qty * entry_price * TAKER_FEE + qty * fill_exit * TAKER_FEE
                    net_pnl = gross - fee + acc_funding
                    r_mult = (net_pnl / risk_usd) if risk_usd > 0 else 0.0
                    fr_tag = f" | FUNDING=${acc_funding:+.2f}" if abs(acc_funding) >= 0.005 else ""

                    row["status"] = "CLOSED"
                    row["trailing_sl"] = f"{trail_sl:.{d}f}"
                    row["extreme_price"] = f"{ext_price:.{d}f}"
                    row["exit_time_tw"] = updated_tw
                    row["exit_price"] = f"{fill_exit:.{d}f}"
                    row["fee_usd"] = f"{fee:.2f}"
                    row["realized_pnl_usd"] = f"{net_pnl:.2f}"
                    row["realized_r"] = f"{r_mult:+.2f}"
                    row["last_updated_tw"] = updated_tw
                    row["notes"] = f"CLOSED: INTRADAY_2.5ATR_TRAIL_STOP{fr_tag}"
                    newly_closed.append(row)
                    closed_hit = True
                    logger.info(
                        "  Intraday auto-settled %s %s (%s): active_low/high breached trail_sl=%s -> exit=%s, net_pnl=$%+.2f (%+.2fR)",
                        sym, row["direction"], row["signal_id"], row["trailing_sl"], row["exit_price"], net_pnl, r_mult
                    )

        if not closed_hit:
            row["trailing_sl"] = f"{trail_sl:.{d}f}"
            row["extreme_price"] = f"{ext_price:.{d}f}"
            row["last_updated_tw"] = updated_tw

    return ledger_rows, newly_closed


def append_new_ledger_signals(
    ledger_rows: List[Dict[str, str]],
    signals: List[LiveSignal],
    now_utc: datetime,
    csv_path: Path = CSV_PATH,
    id_prefix: str = "",
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Append newly triggered LONG/SHORT entries (only for active non-WATCH_ONLY coins
    with no existing OPEN position and strict signal_id deduplication), recompute
    cumulative realized PnL, and persist the settlement CSV ledger.
    """
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    recorded_at_tw = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")

    existing_ids = {r["signal_id"] for r in ledger_rows}
    open_symbols = {r["symbol"] for r in ledger_rows if r.get("status") == "OPEN"}
    newly_opened: List[Dict[str, str]] = []

    for s in signals:
        if s.watch_only or s.action not in ("LONG", "SHORT"):
            continue
        if s.symbol in open_symbols:
            continue
        mid = f"_{id_prefix}_" if id_prefix else "_"
        sid = f"{s.candle_close_tw.replace(' ', '_')}{mid}{s.symbol}"
        if sid in existing_ids:
            continue
        if s.entry_price is None or s.initial_sl is None or s.position_qty is None:
            continue

        d = s.price_decimals
        note_str = s.reason
        if s.confidence_score is not None:
            wr_s = f" OOS_WR={s.hist_oos_wr_pct:.1f}%" if s.hist_oos_wr_pct is not None else ""
            pf_s = f" PF={fmt_pf(s.hist_oos_pf)}" if s.hist_oos_pf is not None else ""
            note_str = f"{note_str} | CONF={s.confidence_score}({s.confidence_grade}){wr_s}{pf_s}"
        new_row = {
            "signal_id": sid,
            "recorded_at_tw": recorded_at_tw,
            "entry_time_tw": s.candle_close_tw,
            "entry_ts_ms": str(s.candle_open_ts_ms),
            "symbol": s.symbol,
            "inst_id": s.resolved_inst_id,
            "strategy": s.strategy,
            "direction": s.action,
            "status": "OPEN",
            "macro_regime": s.macro_regime,
            "macro_score": f"{s.macro_score:.1f}",
            "entry_price": f"{s.entry_price:.{d}f}",
            "initial_sl": f"{s.initial_sl:.{d}f}",
            "trailing_sl": f"{s.initial_sl:.{d}f}",
            "extreme_price": f"{s.entry_price:.{d}f}",
            "qty": f"{s.position_qty:.6f}",
            "notional_usd": f"{s.notional_usd:.2f}" if s.notional_usd is not None else "0.00",
            "leverage": f"{s.leverage:.2f}" if s.leverage is not None else "0.00",
            "risk_usd": f"{s.risk_usd:.2f}",
            "exit_time_tw": "",
            "exit_price": "",
            "fee_usd": "",
            "realized_pnl_usd": "",
            "realized_r": "",
            "cum_pnl_usd": "",
            "last_updated_tw": recorded_at_tw,
            "notes": note_str,
        }
        ledger_rows.append(new_row)
        newly_opened.append(new_row)
        existing_ids.add(sid)
        open_symbols.add(s.symbol)

    # Recompute running cumulative realized PnL across CLOSED trades
    cum_pnl = 0.0
    for r in ledger_rows:
        if r.get("status") == "CLOSED" and r.get("realized_pnl_usd"):
            cum_pnl += float(r["realized_pnl_usd"])
            r["cum_pnl_usd"] = f"{cum_pnl:.2f}"
        else:
            r["cum_pnl_usd"] = ""

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LEDGER_COLUMNS)
        writer.writeheader()
        for r in ledger_rows:
            writer.writerow({col: r.get(col, "") for col in LEDGER_COLUMNS})

    logger.info(
        "Ledger saved: %s (total=%d, open=%d, closed=%d, newly_opened=%d, cum_realized=$%+.2f)",
        csv_path,
        len(ledger_rows),
        sum(1 for r in ledger_rows if r.get("status") == "OPEN"),
        sum(1 for r in ledger_rows if r.get("status") == "CLOSED"),
        len(newly_opened),
        cum_pnl,
    )
    return ledger_rows, newly_opened


# ==============================================================================
# 7. Live Signal Evaluation
# ==============================================================================

def compute_signal_confidence(
    direction: int,
    bar_row: pd.Series,
    asset: AssetConfig,
    macro_regime: str,
    live_funding: Optional[float],
    backtest_pair: Optional[AssetBacktestPair] = None,
) -> Tuple[int, str, str]:
    """
    Zero-Lookahead Dual-Track Signal Confidence Score (0-100):
    Eliminates ex-post OOS target leakage (`oos_metrics`) and splits evaluation by strategy physics:
      - Breakout Track (`A_Donchian`, `C_VolSqueeze`):
          1) Breakout volume expansion (0-40): rewards >=2.0x surge; penalizes <0.85x low-volume breakouts.
          2) Anti-chasing EMA21 distance in ATR (0-30): penalizes overstretched squeeze breakouts.
          3) Macro & 8H-normalized funding tailwind (0-30): rewards macro alignment & counter-crowded funding.
      - Pullback Track (`B_RightPullback`):
          1) Controlled rebound volume (0-35): rewards 1.05~1.75x confirmation; penalizes >=1.75x whipsaw spikes.
          2) EMA100 major trend & pullback tightness (0-35): rewards triple-EMA alignment & tight EMA21 bounce.
          3) Macro & 8H-normalized funding tailwind (0-30): identical [0, 100] scale across all strategies.
    Grades: S (>=82), A (68-81), B (55-67), C (<55).
    """
    _ = backtest_pair  # Retained in signature for caller compatibility; never used in score to prevent OOS leakage
    tags: List[str] = []

    raw_vr = bar_row.get("vol_ratio", np.nan)
    vol_r = float(raw_vr) if (raw_vr is not None and not pd.isna(raw_vr)) else 1.0
    c_p = float(bar_row["close"])
    e21 = float(bar_row["ema21"])
    e50 = float(bar_row["ema50"])
    e100 = float(bar_row["ema100"])
    atr = max(float(bar_row["atr14"]), 1e-9)
    ext_atr = abs(c_p - e21) / atr

    if asset.strategy == "B_RightPullback":
        if 1.05 <= vol_r < 1.75:
            p1 = 35
            tags.append(f"溫和放量確認 {vol_r:.1f}x")
        elif 0.80 <= vol_r < 1.05:
            p1 = 26
            tags.append(f"縮量回踩健康 {vol_r:.1f}x")
        elif 0.60 <= vol_r < 0.80:
            p1 = 16
            tags.append(f"量能偏淡 {vol_r:.1f}x")
        elif vol_r >= 1.75:
            p1 = 4
            tags.append(f"爆量洗盤警戒 {vol_r:.1f}x")
        else:
            p1 = 8
            tags.append(f"極縮量 {vol_r:.1f}x")

        ema_stack = (e21 > e50 > e100) if direction == 1 else (e21 < e50 < e100)
        with_e100 = (c_p > e100 and e50 > e100) if direction == 1 else (c_p < e100 and e50 < e100)
        side_e100 = (c_p > e100) if direction == 1 else (c_p < e100)
        if ema_stack and ext_atr <= 1.0:
            p2 = 35
            tags.append("三線順勢貼線")
        elif with_e100:
            p2 = 26
            tags.append("順EMA100主趨勢")
        elif side_e100:
            p2 = 18
            tags.append("站穩EMA100")
        else:
            p2 = 8
            tags.append("逆EMA100反彈")
    else:
        if vol_r >= 2.0:
            p1 = 40
            tags.append(f"放量起爆 {vol_r:.1f}x")
        elif vol_r >= 1.45:
            p1 = 32
            tags.append(f"放量確認 {vol_r:.1f}x")
        elif vol_r >= 1.10:
            p1 = 23
            tags.append(f"量能健康 {vol_r:.1f}x")
        elif vol_r >= 0.85:
            p1 = 14
            tags.append(f"量能普通 {vol_r:.1f}x")
        else:
            p1 = 4
            tags.append(f"縮量偏弱 {vol_r:.1f}x")

        if ext_atr <= 1.25:
            p2 = 30
            tags.append("貼均線起漲")
        elif ext_atr <= 1.90:
            p2 = 23
            tags.append("乖離健康")
        elif ext_atr <= 2.60:
            p2 = 17 if asset.strategy == "A_Donchian" else 13
            tags.append(f"乖離偏大({ext_atr:.1f}ATR)")
        else:
            p2 = 14 if asset.strategy == "A_Donchian" else 4
            tags.append(f"乖離擴大({ext_atr:.1f}ATR)" if asset.strategy == "A_Donchian" else f"追價風險({ext_atr:.1f}ATR)")

    is_with_macro = (direction == 1 and macro_regime == "RISK_ON") or (direction == -1 and macro_regime == "RISK_OFF")
    if is_with_macro:
        macro_pts = 15
        tags.append("順總經")
    elif macro_regime == "NEUTRAL":
        macro_pts = 11
        tags.append("總經中性")
    else:
        macro_pts = 6
        tags.append("獨立逆總經")

    if asset.is_gold or live_funding is None or math.isnan(live_funding):
        fund_pts = 10
    elif (direction == 1 and live_funding <= 0.0) or (direction == -1 and live_funding >= 0.0001):
        fund_pts = 15
        tags.append("費率順風")
    elif (direction == 1 and live_funding >= 0.0003) or (direction == -1 and live_funding <= -0.0002):
        fund_pts = 3
        tags.append("費率偏擠")
    else:
        fund_pts = 10

    if EXPANSION_COIN_META.get(asset.symbol, {}).get("tier_cls") == "badge-amber":
        tags.append("留意盤口深度")

    total_score = int(max(0, min(100, p1 + p2 + macro_pts + fund_pts)))
    if total_score >= 82:
        grade = "S"
    elif total_score >= 68:
        grade = "A"
    elif total_score >= 55:
        grade = "B"
    else:
        grade = "C"

    return total_score, grade, " · ".join(tags)


def build_live_signal(
    df: pd.DataFrame,
    signals_arr: np.ndarray,
    asset: AssetConfig,
    resolved_inst_id: str,
    live_funding: Optional[float],
    oi_usd: Optional[float],
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    open_ledger_row: Optional[Dict[str, str]],
    current_live_equity: float,
    last_closed_exit_utc: Optional[datetime] = None,
    backtest_pair: Optional[AssetBacktestPair] = None,
    now_utc: Optional[datetime] = None,
    active_bar: Optional[Dict[str, Any]] = None,
) -> LiveSignal:
    latest = df.iloc[-1]
    close_p = float(latest["close"])
    atr14 = float(latest["atr14"])
    ema21 = float(latest["ema21"])
    ema50 = float(latest["ema50"])
    ema100 = float(latest["ema100"])
    rsi14 = float(latest["rsi14"])
    open_ts_ms = int(latest["ts_ms"])
    bar_macro_regime = str(latest.get("macro_regime_lag1") or macro_snap.lag1_regime)
    bar_macro_score = float(latest.get("macro_score_lag1", macro_snap.lag1_score))

    hist_wr = float(backtest_pair.oos_metrics.win_rate_pct) if backtest_pair is not None else None
    hist_pf = float(backtest_pair.oos_metrics.profit_factor) if backtest_pair is not None else None
    hist_payoff = float(backtest_pair.oos_metrics.payoff_ratio) if backtest_pair is not None else None

    if asset.watch_only:
        trend_tag = "BULL_ABOVE_EMA100" if close_p > ema100 else "BEAR_BELOW_EMA100"
        return LiveSignal(
            symbol=asset.symbol,
            name=asset.name,
            requested_inst_id=asset.requested_inst_id,
            resolved_inst_id=resolved_inst_id,
            strategy=asset.strategy,
            strategy_label=asset.strategy_label,
            watch_only=True,
            candle_open_ts_ms=open_ts_ms,
            candle_open_tw=fmt_tw(latest["open_time_utc"]),
            candle_close_tw=fmt_tw(latest["close_time_utc"]),
            close_price=close_p,
            ema21=ema21,
            ema50=ema50,
            ema100=ema100,
            rsi14=rsi14,
            atr14=atr14,
            funding_rate=live_funding,
            oi_usd=oi_usd,
            raw_tech_signal="WATCH_ONLY",
            action="WATCH_ONLY",
            reason=f"大盤觀察不開單 ({trend_tag})",
            macro_regime=bar_macro_regime,
            macro_score=bar_macro_score,
            event_blackout=blackout.is_blackout,
            entry_price=None,
            initial_sl=None,
            trailing_sl=None,
            position_qty=None,
            notional_usd=None,
            leverage=None,
            risk_usd=0.0,
            price_decimals=asset.price_decimals,
            confirmed_bars_count=len(df),
            open_position_info=None,
        )

    # Check if already holding an OPEN position in the settlement ledger
    if open_ledger_row is not None:
        hold_dir = 1 if open_ledger_row["direction"] == "LONG" else -1
        entry_bar = latest
        try:
            e_ts = int(float(open_ledger_row.get("entry_ts_ms") or 0))
            matched = df[df["ts_ms"] == e_ts]
            if not matched.empty:
                entry_bar = matched.iloc[0]
        except Exception:
            entry_bar = latest
        hold_reg = str(open_ledger_row.get("macro_regime") or bar_macro_regime)
        c_score, c_grade, c_summary = compute_signal_confidence(
            hold_dir, entry_bar, asset, hold_reg, live_funding, backtest_pair
        )
        return LiveSignal(
            symbol=asset.symbol,
            name=asset.name,
            requested_inst_id=asset.requested_inst_id,
            resolved_inst_id=resolved_inst_id,
            strategy=asset.strategy,
            strategy_label=asset.strategy_label,
            watch_only=False,
            candle_open_ts_ms=open_ts_ms,
            candle_open_tw=fmt_tw(latest["open_time_utc"]),
            candle_close_tw=fmt_tw(latest["close_time_utc"]),
            close_price=close_p,
            ema21=ema21,
            ema50=ema50,
            ema100=ema100,
            rsi14=rsi14,
            atr14=atr14,
            funding_rate=live_funding,
            oi_usd=oi_usd,
            raw_tech_signal=open_ledger_row["direction"],
            action="HOLDING",
            reason=f"持倉中 {open_ledger_row['direction']}（2.5x ATR 吊燈追蹤止損：{open_ledger_row['trailing_sl']}）",
            macro_regime=bar_macro_regime,
            macro_score=bar_macro_score,
            event_blackout=blackout.is_blackout,
            entry_price=float(open_ledger_row["entry_price"]),
            initial_sl=float(open_ledger_row["initial_sl"]),
            trailing_sl=float(open_ledger_row["trailing_sl"]),
            position_qty=float(open_ledger_row["qty"]),
            notional_usd=float(open_ledger_row["notional_usd"]),
            leverage=float(open_ledger_row["leverage"]),
            risk_usd=float(open_ledger_row["risk_usd"]),
            price_decimals=asset.price_decimals,
            confirmed_bars_count=len(df),
            open_position_info=open_ledger_row,
            confidence_score=c_score,
            confidence_grade=c_grade,
            confidence_summary=c_summary,
            hist_oos_wr_pct=hist_wr,
            hist_oos_pf=hist_pf,
            hist_oos_payoff=hist_payoff,
        )

    # Guard against stale-bar re-entry right after an intraday stop-loss settlement
    latest_close_utc = latest["close_time_utc"].to_pydatetime() if hasattr(latest["close_time_utc"], "to_pydatetime") else latest["close_time_utc"]
    if last_closed_exit_utc is not None and last_closed_exit_utc > latest_close_utc:
        return LiveSignal(
            symbol=asset.symbol,
            name=asset.name,
            requested_inst_id=asset.requested_inst_id,
            resolved_inst_id=resolved_inst_id,
            strategy=asset.strategy,
            strategy_label=asset.strategy_label,
            watch_only=False,
            candle_open_ts_ms=open_ts_ms,
            candle_open_tw=fmt_tw(latest["open_time_utc"]),
            candle_close_tw=fmt_tw(latest["close_time_utc"]),
            close_price=close_p,
            ema21=ema21,
            ema50=ema50,
            ema100=ema100,
            rsi14=rsi14,
            atr14=atr14,
            funding_rate=live_funding,
            oi_usd=oi_usd,
            raw_tech_signal="WAIT",
            action="WAIT",
            reason="INTRADAY_SL_SETTLED_WAIT_NEXT_4H",
            macro_regime=bar_macro_regime,
            macro_score=bar_macro_score,
            event_blackout=blackout.is_blackout,
            entry_price=None,
            initial_sl=None,
            trailing_sl=None,
            position_qty=None,
            notional_usd=None,
            leverage=None,
            risk_usd=current_live_equity * RISK_PCT,
            price_decimals=asset.price_decimals,
            confirmed_bars_count=len(df),
            open_position_info=None,
            hist_oos_wr_pct=hist_wr,
            hist_oos_pf=hist_pf,
            hist_oos_payoff=hist_payoff,
        )

    raw_dir = int(signals_arr[-1])
    raw_sig = "LONG" if raw_dir == 1 else ("SHORT" if raw_dir == -1 else "WAIT")
    action = raw_sig
    reason = f"{asset.strategy}_{raw_sig}" if raw_dir != 0 else "NO_ENTRY_TRIGGER"

    if raw_dir != 0:
        allowed, gate_reason = check_macro_and_funding_gate(
            raw_dir, asset, bar_macro_regime, live_funding
        )
        if not allowed:
            action = "WAIT"
            reason = gate_reason
        else:
            reason = f"{asset.strategy}_{raw_sig} | {gate_reason}"

    # Global High-Impact USD Event Blackout blocks ALL new entries
    if blackout.is_blackout and action in ("LONG", "SHORT"):
        ev_title = blackout.active_event.title if blackout.active_event else "USD High-Impact Event"
        action = "WAIT"
        reason = f"EVENT_BLACKOUT: {ev_title}"
    elif blackout.is_blackout and action == "WAIT":
        ev_title = blackout.active_event.title if blackout.active_event else "USD High-Impact Event"
        reason = f"EVENT_BLACKOUT ({ev_title})"

    # Freshness lock: hourly `:11` patrol runs (>45m after 4H close) must NEVER open backdated entries on stale close_p
    if now_utc is not None and action in ("LONG", "SHORT"):
        bar_age_min = (now_utc - latest_close_utc).total_seconds() / 60.0
        if bar_age_min > MAX_ENTRY_BAR_AGE_MINUTES:
            action = "WAIT"
            reason = f"STALE_4H_BAR_PATROL_ONLY ({int(bar_age_min)}m>{int(MAX_ENTRY_BAR_AGE_MINUTES)}m)"

    entry_p = init_sl = qty = notional = leverage = None
    eff_risk = current_live_equity * RISK_PCT
    c_score: Optional[int] = None
    c_grade = ""
    c_summary = ""

    if action in ("LONG", "SHORT") and atr14 > 0:
        entry_p = close_p * (1.0 + SLIPPAGE_PCT) if action == "LONG" else close_p * (1.0 - SLIPPAGE_PCT)
        qty, notional, leverage, eff_risk, stop_dist = compute_position_size(
            current_live_equity, entry_p, atr14, risk_pct=RISK_PCT
        )
        init_sl = entry_p - stop_dist if action == "LONG" else entry_p + stop_dist

        # Pre-entry intrabar guard: do not open if active unconfirmed 4H bar already breached initial SL before cron ran
        if active_bar is not None and int(active_bar.get("ts_ms", 0)) > open_ts_ms:
            already_stopped = (
                (float(active_bar["low"]) <= init_sl)
                if action == "LONG"
                else (float(active_bar["high"]) >= init_sl)
            )
            if already_stopped:
                action = "WAIT"
                reason = "INTRABAR_SL_ALREADY_BREACHED"
                entry_p = init_sl = qty = notional = leverage = None

        if action in ("LONG", "SHORT"):
            sig_dir = 1 if action == "LONG" else -1
            c_score, c_grade, c_summary = compute_signal_confidence(
                sig_dir, latest, asset, bar_macro_regime, live_funding, backtest_pair
            )

    return LiveSignal(
        symbol=asset.symbol,
        name=asset.name,
        requested_inst_id=asset.requested_inst_id,
        resolved_inst_id=resolved_inst_id,
        strategy=asset.strategy,
        strategy_label=asset.strategy_label,
        watch_only=False,
        candle_open_ts_ms=open_ts_ms,
        candle_open_tw=fmt_tw(latest["open_time_utc"]),
        candle_close_tw=fmt_tw(latest["close_time_utc"]),
        close_price=close_p,
        ema21=ema21,
        ema50=ema50,
        ema100=ema100,
        rsi14=rsi14,
        atr14=atr14,
        funding_rate=live_funding,
        oi_usd=oi_usd,
        raw_tech_signal=raw_sig,
        action=action,
        reason=reason,
        macro_regime=bar_macro_regime,
        macro_score=bar_macro_score,
        event_blackout=blackout.is_blackout,
        entry_price=entry_p,
        initial_sl=init_sl,
        trailing_sl=init_sl,
        position_qty=qty,
        notional_usd=notional,
        leverage=leverage,
        risk_usd=eff_risk,
        price_decimals=asset.price_decimals,
        confirmed_bars_count=len(df),
        open_position_info=None,
        confidence_score=c_score,
        confidence_grade=c_grade,
        confidence_summary=c_summary,
        hist_oos_wr_pct=hist_wr,
        hist_oos_pf=hist_pf,
        hist_oos_payoff=hist_payoff,
    )


def apply_live_portfolio_risk_guards(
    signals: List[LiveSignal],
    ledger_rows: List[Dict[str, str]],
    current_equity: float,
    max_same_dir: int = MAX_SAME_DIR_POSITIONS,
    max_leverage: float = MAX_LEVERAGE,
) -> None:
    """
    Enforce shared portfolio leverage cap and same-direction concentration limit across live signals.
    Allocates capital in descending order of confidence_score so S/A-grade setups always get priority.
    """
    open_rows = [r for r in ledger_rows if r.get("status") == "OPEN"]
    open_long = sum(1 for r in open_rows if r.get("direction") == "LONG")
    open_short = sum(1 for r in open_rows if r.get("direction") == "SHORT")
    used_notional = sum(float(r.get("notional_usd") or 0.0) for r in open_rows)

    candidates = [s for s in signals if not s.watch_only and s.action in ("LONG", "SHORT")]
    candidates.sort(key=lambda x: (x.confidence_score or 0, x.hist_oos_pf or 0.0), reverse=True)

    for s in candidates:
        is_long = (s.action == "LONG")
        if (is_long and open_long >= max_same_dir) or ((not is_long) and open_short >= max_same_dir):
            s.action = "WAIT"
            s.reason = f"BLOCKED: MAX_SAME_DIR_CAP ({max_same_dir})"
            s.entry_price = s.initial_sl = s.trailing_sl = None
            s.position_qty = s.notional_usd = s.leverage = None
            continue

        avail_notional = max(0.0, current_equity * max_leverage - used_notional)
        if avail_notional <= 1.0 or not s.entry_price or s.entry_price <= 0:
            s.action = "WAIT"
            s.reason = "BLOCKED: MAX_PORTFOLIO_LEVERAGE_CAP"
            s.entry_price = s.initial_sl = s.trailing_sl = None
            s.position_qty = s.notional_usd = s.leverage = None
            continue

        if (s.notional_usd or 0.0) > avail_notional:
            stop_dist = abs(s.entry_price - (s.initial_sl or s.entry_price))
            s.position_qty = avail_notional / s.entry_price
            s.notional_usd = avail_notional
            s.leverage = avail_notional / current_equity if current_equity > 0 else 0.0
            s.risk_usd = s.position_qty * stop_dist

        used_notional += (s.notional_usd or 0.0)
        if is_long:
            open_long += 1
        else:
            open_short += 1


# ==============================================================================
# 8. Discord Rich Embed Card & Optional Telegram Push
# ==============================================================================

def build_discord_embed_payload(
    signals: List[LiveSignal],
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    ledger_rows: List[Dict[str, str]],
    newly_opened: List[Dict[str, str]],
    newly_closed: List[Dict[str, str]],
    now_utc: datetime,
    event_name: str,
    pages_url: str,
    squeeze_signals: Optional[List[LiveSignal]] = None,
    sq_newly_opened: Optional[List[Dict[str, str]]] = None,
    sq_newly_closed: Optional[List[Dict[str, str]]] = None,
    expansion_signals: Optional[List[LiveSignal]] = None,
) -> Dict[str, Any]:
    """
    Build Discord Rich Embed payload:
    - Color: Green (RISK_ON), Amber (NEUTRAL), Red (RISK_OFF or Event Blackout).
    - Concise fields: Macro score, Next 72h red-flag events, Latest 4H Trend & VolSqueeze signals,
      Ledger settlement summary, and GitHub Pages URL.
    """
    tw_now = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")
    is_manual = (event_name == "workflow_dispatch")
    sq_opened = sq_newly_opened or []
    sq_closed = sq_newly_closed or []

    if blackout.is_blackout or macro_snap.lag1_regime == "RISK_OFF":
        color = 0xEF4444  # Red
    elif macro_snap.lag1_regime == "RISK_ON":
        color = 0x10B981  # Green
    else:
        color = 0xF59E0B  # Yellow / Amber

    if blackout.is_blackout:
        title = "🚨 高危經濟數據熔斷鎖倉｜華爾街 4H 量化戰報"
    elif newly_opened or newly_closed or sq_opened or sq_closed:
        title = "🎯 4H 實戰訊號／自動結算通知｜華爾街總經量化"
    elif is_manual:
        title = "✅ 手動連線測試與總經戰況｜華爾街 4H 量化系統"
    else:
        title = "📊 華爾街總經 × 幣圈 4H 量化定時戰報"

    # Field 1: Macro overview
    comp_parts = []
    for t, c in macro_snap.components.items():
        comp_parts.append(f"{c['short']}: `{c['close']:,.2f}` ({c['score']:+.1f})")
    macro_val = (
        f"**狀態：{macro_snap.lag1_regime}**｜評分：**`{macro_snap.lag1_score:+.1f} / ±8.0`**（基準日 `{macro_snap.lag1_date_str}`）\n"
        + " ｜ ".join(comp_parts)
    )

    # Field 2: Next 72h Red-Flag USD Events
    if blackout.is_blackout and blackout.active_event:
        ev_lines = [
            f"🚨 **熔斷生效中**：{blackout.active_event.title}（{blackout.active_event.event_tw_str}，約 {blackout.minutes_to_unlock} 分鐘後解鎖）"
        ]
    else:
        ev_lines = []
    for ev in blackout.upcoming_72h_events[:4]:
        ev_lines.append(f"• `{ev.event_tw_str}` — **{ev.title}** ({ev.impact})")
    if not ev_lines:
        ev_lines = ["🟢 未來 72 小時內無美元紅標數據（交易窗口正常）"]

    # Field 3: Latest 4H Signals (GOLD / SOL / ETH + BTC Watch)
    sig_lines = []
    for s in signals:
        d = s.price_decimals
        if s.watch_only:
            fr_txt = f"{s.funding_rate*100:+.4f}%" if s.funding_rate is not None else "N/A"
            trend_icon = "📈" if s.close_price > s.ema100 else "📉"
            sig_lines.append(
                f"👁️ **BTC (`WATCH_ONLY`)**：`${fmt_price(s.close_price, d)}` {trend_icon} EMA100 `${fmt_price(s.ema100, d)}`｜費率 `{fr_txt}`"
            )
            continue

        if s.action in ("LONG", "SHORT"):
            icon = "🟢" if s.action == "LONG" else "🔴"
            conf_line = ""
            if s.confidence_score is not None:
                wr_txt = f"｜歷史OOS勝率 `{s.hist_oos_wr_pct:.0f}%` PF `{fmt_pf(s.hist_oos_pf)}`" if s.hist_oos_wr_pct is not None else ""
                conf_line = f"\n  • 信心指數：**`{s.confidence_score}分 ({s.confidence_grade}級)`**{wr_txt}（{s.confidence_summary}）"
            sig_lines.append(
                f"{icon} **{s.symbol} → {s.action}**（`{s.strategy}`）{conf_line}\n"
                f"  • 參考進場：`${fmt_price(s.entry_price, d)}`｜初始止損(2.5x ATR)：`${fmt_price(s.initial_sl, d)}`\n"
                f"  • 移動止損：`2.5x ATR 吊燈追蹤（無上限跟趨勢）`\n"
                f"  • 建議倉位：`{s.position_qty:.4f} {s.symbol}`（名義 `${s.notional_usd:,.1f}`｜`{s.leverage:.2f}x`｜風險 `${s.risk_usd:.2f}`）"
            )
        elif s.action == "HOLDING":
            sig_lines.append(
                f"🔵 **{s.symbol} → 持倉中 ({s.raw_tech_signal})**｜現價 `${fmt_price(s.close_price, d)}`｜進場 `${fmt_price(s.entry_price, d)}`｜最新追蹤止損 `${fmt_price(s.trailing_sl, d)}`"
            )
        else:
            sig_lines.append(
                f"⚪ **{s.symbol} → WAIT**｜收盤 `${fmt_price(s.close_price, d)}`｜原因：`{s.reason}`"
            )

    # Field 4: Settlement Ledger Summary
    open_cnt = sum(1 for r in ledger_rows if r.get("status") == "OPEN")
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    cum_pnl = sum(float(r["realized_pnl_usd"]) for r in closed_rows if r.get("realized_pnl_usd"))
    ledger_lines = [
        f"持倉中：**{open_cnt}** 筆｜已結算：**{len(closed_rows)}** 筆｜累計淨損益：**`${cum_pnl:+.2f}`**"
    ]
    for c_row in newly_closed:
        ledger_lines.append(
            f"🧾 剛結算：`{c_row['symbol']} {c_row['direction']}` 出場 `${c_row['exit_price']}` → **`${float(c_row['realized_pnl_usd']):+.2f}`** (`{c_row['realized_r']}R`)"
        )

    fields = [
        {"name": "🌐 華爾街跨資產總經環境 (shift 1)", "value": macro_val[:1020], "inline": False},
        {"name": "📅 未來 72h 紅標經濟數據", "value": "\n".join(ev_lines)[:1020], "inline": False},
        {"name": f"🎯 4H 實戰訊號（趨勢組｜風險 {RISK_PCT*100:.0f}%）", "value": "\n".join(sig_lines)[:1020], "inline": False},
    ]

    if squeeze_signals:
        sq_lines = []
        for s in squeeze_signals:
            d = s.price_decimals
            if s.action in ("LONG", "SHORT"):
                icon = "🟢" if s.action == "LONG" else "🔴"
                c_tag = f"｜信心 `{s.confidence_score}分({s.confidence_grade})`" if s.confidence_score is not None else ""
                sq_lines.append(
                    f"{icon} **{s.symbol} → {s.action}**（`VolSqueeze`）{c_tag}｜進場 `${fmt_price(s.entry_price, d)}`｜SL `${fmt_price(s.initial_sl, d)}`｜倉位 `{s.position_qty:.4f}`"
                )
            elif s.action == "HOLDING":
                sq_lines.append(
                    f"🔵 **{s.symbol} → 持倉 ({s.raw_tech_signal})**｜進場 `${fmt_price(s.entry_price, d)}`｜追蹤止損 `${fmt_price(s.trailing_sl, d)}`"
                )
        for c_row in sq_closed:
            sq_lines.append(
                f"🧾 剛結算：`{c_row['symbol']} {c_row['direction']}` 出場 `${c_row['exit_price']}` → **`${float(c_row['realized_pnl_usd']):+.2f}`** (`{c_row['realized_r']}R`)"
            )
        if not sq_lines:
            sq_lines = ["⚪ GOLD / SOL / ETH 皆無低波蓄力突破訊號（觀望中）"]
        fields.append({"name": "⚡ 多策略賽場｜低波蓄力組 (VolSqueeze)", "value": "\n".join(sq_lines)[:1020], "inline": False})

    if expansion_signals:
        exp_entries = [s for s in expansion_signals if s.action in ("LONG", "SHORT")]
        if exp_entries:
            exp_entries.sort(key=lambda x: (x.confidence_score or 0, x.hist_oos_pf or 0.0), reverse=True)
            rank_lines = []
            for idx_r, s in enumerate(exp_entries, 1):
                d = s.price_decimals
                icon = "🟢" if s.action == "LONG" else "🔴"
                wr_s = f"OOS勝率 {s.hist_oos_wr_pct:.0f}% PF {fmt_pf(s.hist_oos_pf)}" if s.hist_oos_wr_pct is not None else ""
                rank_lines.append(
                    f"`#{idx_r}` {icon} **{s.symbol} {s.action}**｜信心 **`{s.confidence_score}分({s.confidence_grade}級)`**｜{wr_s}｜進場 `${fmt_price(s.entry_price, d)}` / SL `${fmt_price(s.initial_sl, d)}`"
                )
            fields.append({"name": "🏆 擴充池本輪開倉優先排行（信心高→低）", "value": "\n".join(rank_lines)[:1020], "inline": False})

    fields.append({"name": "📒 自動對帳帳本狀態", "value": "\n".join(ledger_lines)[:1020], "inline": False})

    if pages_url:
        fields.append({
            "name": "🔗 完整互動戰報網頁",
            "value": f"[開啟 GitHub Pages 量化戰報]({pages_url})",
            "inline": False,
        })

    embed = {
        "title": title,
        "color": color,
        "fields": fields,
        "footer": {
            "text": f"台灣時間 {tw_now} ｜ 觸發事件: {event_name} ｜ RISK_PCT={RISK_PCT*100:.0f}% ｜ 2.5x ATR Chandelier"
        },
        "timestamp": now_utc.isoformat(),
    }
    return {"embeds": [embed]}


def _append_cache_bust_url(url: str, now_utc: datetime) -> str:
    """Append unix-timestamp query param so notification links bypass GitHub Pages 10-min cache."""
    if not url:
        return url
    parts = urlsplit(url)
    qs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "v"]
    qs.append(("v", str(int(now_utc.timestamp()))))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(qs), parts.fragment))


def _load_last_notified_bar(path: Optional[Path] = None) -> str:
    """Return the last 4H candle close timestamp (UTC+8) that successfully sent a push notification."""
    target = path or NOTIFY_STATE_PATH
    if not target.exists():
        return ""
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return str(data.get("last_4h_close_tw", "")).strip()
    except Exception:
        return ""


def _save_last_notified_bar(
    bar_close_tw: str,
    now_utc: datetime,
    event_name: str,
    path: Optional[Path] = None,
) -> None:
    """Persist last successfully notified 4H candle close so backup runs never send duplicate spam."""
    if not bar_close_tw:
        return
    target = path or NOTIFY_STATE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "last_4h_close_tw": bar_close_tw,
        "sent_at_tw": now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8"),
        "event_name": event_name,
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def send_notifications(
    session: requests.Session,
    signals: List[LiveSignal],
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    ledger_rows: List[Dict[str, str]],
    newly_opened: List[Dict[str, str]],
    newly_closed: List[Dict[str, str]],
    now_utc: datetime,
    squeeze_signals: Optional[List[LiveSignal]] = None,
    sq_newly_opened: Optional[List[Dict[str, str]]] = None,
    sq_newly_closed: Optional[List[Dict[str, str]]] = None,
    expansion_signals: Optional[List[LiveSignal]] = None,
) -> bool:
    """
    Send Discord Rich Embed & optional Telegram alerts.
    - Mandatory send when EVENT_NAME == "workflow_dispatch" (manual connectivity test) or FORCE_NOTIFY == "1".
    - Sends once per confirmed 4H candle close (deduplicated via docs/last_notify.json so backup cron runs never spam).
    - Also sends immediately whenever a new position opens or an open position auto-closes (Trend or VolSqueeze).
    - Never logs secrets.
    """
    discord_webhook = os.getenv("DISCORD_WEBHOOK", "").strip()
    tg_token = os.getenv("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.getenv("TG_CHAT_ID", "").strip()
    event_name = os.getenv("EVENT_NAME", "local").strip() or "local"
    pages_url = _append_cache_bust_url(os.getenv("PAGES_URL", "").strip(), now_utc)
    force_notify = os.getenv("FORCE_NOTIFY", "").strip() == "1"

    latest_bar_tw = signals[0].candle_close_tw if signals else ""
    last_notified_bar = _load_last_notified_bar()
    is_new_4h_bar = bool(latest_bar_tw and latest_bar_tw != last_notified_bar)
    is_manual_test = (event_name == "workflow_dispatch")
    has_trade_event = bool(newly_opened or newly_closed or sq_newly_opened or sq_newly_closed)
    should_send = is_manual_test or is_new_4h_bar or has_trade_event or force_notify

    if not discord_webhook and not (tg_token and tg_chat_id):
        logger.info("Push notifications skipped (no DISCORD_WEBHOOK or Telegram credentials configured).")
        return False

    if not should_send:
        logger.info(
            "Push notifications skipped (4H bar '%s' already notified and no new trade events, event=%s).",
            latest_bar_tw,
            event_name,
        )
        return False

    sent_any = False

    if discord_webhook:
        payload = build_discord_embed_payload(
            signals=signals,
            macro_snap=macro_snap,
            blackout=blackout,
            ledger_rows=ledger_rows,
            newly_opened=newly_opened,
            newly_closed=newly_closed,
            now_utc=now_utc,
            event_name=event_name,
            pages_url=pages_url,
            squeeze_signals=squeeze_signals,
            sq_newly_opened=sq_newly_opened,
            sq_newly_closed=sq_newly_closed,
            expansion_signals=expansion_signals,
        )
        try:
            resp = session.post(discord_webhook, json=payload, timeout=12)
            if 200 <= resp.status_code < 300:
                logger.info("Discord Rich Embed sent successfully (event=%s).", event_name)
                sent_any = True
            else:
                logger.warning("Discord webhook returned HTTP %d", resp.status_code)
        except Exception as exc:
            logger.warning("Discord webhook error: %s", exc)

    if tg_token and tg_chat_id:
        tw_now = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")
        tg_lines = [
            f"📊 華爾街 4H 量化戰報 ({tw_now})",
            f"🌐 總經：{macro_snap.lag1_regime} ({macro_snap.lag1_score:+.1f}/±8.0) | 風險：{RISK_PCT*100:.0f}%",
        ]
        for s in signals:
            d = s.price_decimals
            if s.action in ("LONG", "SHORT"):
                tg_lines.append(
                    f"🎯 {s.symbol} {s.action} @ {fmt_price(s.entry_price, d)} | SL {fmt_price(s.initial_sl, d)} | Qty {s.position_qty:.4f}"
                )
            else:
                tg_lines.append(f"• {s.symbol}: {s.action} ({fmt_price(s.close_price, d)})")
        if pages_url:
            tg_lines.append(f"🔗 戰報：{pages_url}")
        try:
            resp = session.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat_id, "text": "\n".join(tg_lines)},
                timeout=12,
            )
            if resp.status_code == 200:
                logger.info("Telegram notification sent successfully.")
                sent_any = True
            else:
                logger.warning("Telegram returned HTTP %d", resp.status_code)
        except Exception as exc:
            logger.warning("Telegram error: %s", exc)

    if sent_any and latest_bar_tw:
        _save_last_notified_bar(latest_bar_tw, now_utc, event_name)

    return sent_any


# ==============================================================================
# 9. Mobile-Friendly Dark Single-Page War Room HTML Report (docs/index.html)
# ==============================================================================

def _downsample_curve(curve: List[float], max_points: int = 240) -> List[float]:
    if len(curve) <= max_points:
        return curve
    step = (len(curve) - 1) / (max_points - 1)
    return [curve[int(round(i * step))] for i in range(max_points)]


def _build_is_oos_svg(
    is_curve: List[float],
    oos_curve: List[float],
    width: int = 640,
    height: int = 180,
) -> str:
    """
    Build clean dual-segment inline SVG curve showing IS (70%, slate-blue) and
    standalone OOS (30%, bright emerald/cyan, scaled continuously from IS end or
    clearly side-by-side separated by a vertical dashed divider).
    Both curves start at $300 so visual amplitude reflects exact independent IS & OOS performance!
    """
    pad_x, pad_y = 14, 16
    ds_is = _downsample_curve(is_curve, 160)
    ds_oos = _downsample_curve(oos_curve, 80)

    all_vals = ds_is + ds_oos + [BASE_CAPITAL_USD]
    v_min, v_max = min(all_vals), max(all_vals)
    if abs(v_max - v_min) < 1e-6:
        v_min -= 10.0
        v_max += 10.0

    usable_w = width - 2 * pad_x
    split_x = pad_x + usable_w * 0.68
    gap = 8.0

    def map_y(val: float) -> float:
        return height - pad_y - ((val - v_min) / (v_max - v_min)) * (height - 2 * pad_y)

    def to_pts(arr: List[float], x0: float, x1: float) -> str:
        if len(arr) <= 1:
            y = map_y(arr[0])
            return f"{x0:.1f},{y:.1f} {x1:.1f},{y:.1f}"
        n = len(arr)
        return " ".join(
            f"{x0 + (idx / (n - 1)) * (x1 - x0):.1f},{map_y(v):.1f}"
            for idx, v in enumerate(arr)
        )

    base_y = map_y(BASE_CAPITAL_USD)
    is_pts = to_pts(ds_is, pad_x, split_x - gap / 2)
    oos_pts = to_pts(ds_oos, split_x + gap / 2, width - pad_x)
    oos_color = "#10b981" if oos_curve[-1] >= BASE_CAPITAL_USD else "#ef4444"

    return (
        f'<svg viewBox="0 0 {width} {height}" class="eq-svg" role="img" aria-label="IS and OOS Equity Curve">'
        f'<line x1="{pad_x}" y1="{base_y:.1f}" x2="{width - pad_x}" y2="{base_y:.1f}" '
        f'stroke="#334155" stroke-dasharray="3,3" stroke-width="1"/>'
        f'<line x1="{split_x:.1f}" y1="{pad_y}" x2="{split_x:.1f}" y2="{height - pad_y}" '
        f'stroke="#475569" stroke-dasharray="4,4" stroke-width="1.2"/>'
        f'<text x="{pad_x + 4}" y="{pad_y + 10}" fill="#94a3b8" font-size="10">IS 70% ($300起)</text>'
        f'<text x="{split_x + 6:.1f}" y="{pad_y + 10}" fill="{oos_color}" font-size="10" font-weight="700">OOS 30% 樣本外 ($300起)</text>'
        f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.0" points="{is_pts}"/>'
        f'<polyline fill="none" stroke="{oos_color}" stroke-width="2.6" points="{oos_pts}"/>'
        f"</svg>"
    )


def generate_html_report(
    now_utc: datetime,
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    signals: List[LiveSignal],
    asset_backtests: Dict[str, AssetBacktestPair],
    portfolio_is: BacktestMetrics,
    portfolio_oos: BacktestMetrics,
    ledger_rows: List[Dict[str, str]],
    squeeze_signals: Optional[List[LiveSignal]] = None,
    squeeze_ledger_rows: Optional[List[Dict[str, str]]] = None,
    arena_results: Optional[List[Dict[str, Any]]] = None,
    squeeze_state_map: Optional[Dict[str, Dict[str, Any]]] = None,
    expansion_signals: Optional[List[LiveSignal]] = None,
    expansion_ledger_rows: Optional[List[Dict[str, str]]] = None,
    expansion_state_map: Optional[Dict[str, Dict[str, Any]]] = None,
    expansion_backtests: Optional[Dict[str, AssetBacktestPair]] = None,
) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    updated_tw = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")
    latest_bar_tw = signals[0].candle_close_tw if signals else "N/A"

    regime = macro_snap.lag1_regime
    regime_cls = "badge-green" if regime == "RISK_ON" else ("badge-red" if regime == "RISK_OFF" else "badge-amber")
    regime_label = (
        "RISK-ON（風險偏好開啟）"
        if regime == "RISK_ON"
        else ("RISK-OFF（避險防禦收縮）" if regime == "RISK_OFF" else "NEUTRAL（中性震盪觀察）")
    )
    score_pct = max(0.0, min(100.0, (macro_snap.lag1_score + 8.0) / 16.0 * 100.0))

    # Human-readable WAIT reason helper
    def _friendly_wait_reason(reason: str) -> str:
        if "INTRADAY_SL_SETTLED" in reason:
            return "盤中已觸發追蹤止損結算，待下根 4H 收盤重新評估"
        if "STALE_4H_BAR_PATROL_ONLY" in reason:
            return "已逾 4H 收盤開倉時效窗（每小時巡檢僅處理止損，不追舊價補單）"
        if "INTRABAR_SL_ALREADY_BREACHED" in reason:
            return "盤中價格已跌破初始止損位，取消失效訊號不追單"
        if "MAX_SAME_DIR_CAP" in reason:
            return "同向持倉已達風控上限，優先保留高信心標的"
        if "MAX_PORTFOLIO_LEVERAGE_CAP" in reason:
            return "投資組合總槓桿已達上限，暫停新增部位"
        if "EVENT_BLACKOUT" in reason:
            return "高危經濟數據熔斷，暫停開新單"
        if "NO_ENTRY_TRIGGER" in reason:
            return "未達突破／回踩條件，續觀望"
        if "FUNDING" in reason:
            return "8H 等效資金費率擁擠過濾，暫不追單"
        if "MACRO" in reason or "REGIME" in reason:
            return "總經環境過濾不符，暫不進場"
        return reason

    def _grade_style(grade: str) -> Tuple[str, str]:
        if grade == "S":
            return ("badge-green", "🔥 S 級首選")
        if grade == "A":
            return ("badge-blue", "✅ A 級優質")
        if grade == "B":
            return ("badge-amber", "⚖️ B 級次選")
        return ("badge-red", "⚠️ C 級謹慎")

    def _render_confidence_bar(s: LiveSignal) -> str:
        hist_parts = []
        if s.hist_oos_wr_pct is not None:
            hist_parts.append(f"OOS 勝率 <b>{s.hist_oos_wr_pct:.1f}%</b>")
        if s.hist_oos_payoff is not None:
            hist_parts.append(f"盈虧比 <b>{fmt_pf(s.hist_oos_payoff)}</b>")
        if s.hist_oos_pf is not None:
            hist_parts.append(f"PF <b>{fmt_pf(s.hist_oos_pf)}</b>")
        hist_str = " · ".join(hist_parts)

        if s.confidence_score is not None and s.confidence_grade:
            g_cls, g_lbl = _grade_style(s.confidence_grade)
            sum_html = (
                f'<div class="muted" style="font-size:0.72rem;margin-top:4px;">{html.escape(s.confidence_summary)}</div>'
                if s.confidence_summary else ""
            )
            return (
                f'<div class="conf-strip">'
                f'  <div class="conf-top">'
                f'    <span>信心指數 <strong class="cyan">{s.confidence_score} 分</strong> <span class="badge {g_cls}" style="font-size:0.68rem;padding:1px 6px;">{g_lbl}</span></span>'
                f'    <span class="muted" style="font-size:0.73rem;">{hist_str}</span>'
                f'  </div>'
                f'  {sum_html}'
                f'</div>'
            )
        if hist_str:
            return f'<div class="muted" style="font-size:0.73rem;margin-top:6px;">歷史參考：{hist_str}</div>'
        return ""

    # Macro cards (shown inside the Macro tab)
    macro_cards = []
    for ticker, comp in macro_snap.components.items():
        sc = comp["score"]
        sc_cls = "pos" if sc > 0 else ("neg" if sc < 0 else "neu")
        roc5_cls = "pos" if comp["roc5_pct"] >= 0 else "neg"
        unit = comp["unit"]
        val_str = f"{unit}{comp['close']:,.2f}" if unit == "$" else f"{comp['close']:,.2f}{unit}"
        macro_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <div><div class="ticker-name">{html.escape(comp['label'])}</div><div class="ticker-code">{html.escape(ticker)}</div></div>
            <span class="score-pill {sc_cls}">{sc:+.1f} / {comp['max_abs']:.0f}</span>
          </div>
          <div class="macro-price">{val_str}</div>
          <div class="macro-meta">
            <span>5日變動 <strong class="{roc5_cls}">{comp['roc5_pct']:+.2f}%</strong></span>
            <span>對 MA20 <strong>{comp['vs_ma20_pct']:+.2f}%</strong></span>
          </div>
        </div>
        """)

    # Live Signal cards (3 Active Coins: GOLD, SOL, ETH) + Compact BTC Watch Strip
    active_signal_cards: List[str] = []
    btc_watch_html = ""
    live_assets_payload: List[Dict[str, Any]] = []
    new_entry_summaries: List[str] = []
    holding_summaries: List[str] = []
    total_init_upnl = 0.0
    holding_count = 0

    for s in signals:
        d = s.price_decimals
        sym_id = html.escape(s.symbol)
        fr_str = f"{s.funding_rate * 100:+.4f}%" if s.funding_rate is not None else "N/A"
        oi_str = fmt_oi_usd(s.oi_usd)

        asset_live_meta: Dict[str, Any] = {
            "symbol": s.symbol,
            "domKey": s.symbol,
            "isPrimary": True,
            "instId": s.resolved_inst_id,
            "decimals": d,
            "close4h": float(s.close_price),
            "holding": False,
        }

        if s.watch_only:
            is_bull = s.close_price > s.ema100
            trend_lbl = "偏多（站上 EMA100）" if is_bull else "偏空（低於 EMA100）"
            trend_cls = "pos" if is_bull else "neg"
            live_assets_payload.append(asset_live_meta)
            btc_watch_html = f"""
            <div class="btc-strip" data-symbol="{sym_id}" data-inst="{html.escape(s.resolved_inst_id)}">
              <div class="btc-left">
                <span class="badge badge-amber">大盤參考</span>
                <strong>{sym_id}</strong>
                <span class="btc-px" id="live-px-{sym_id}">${fmt_price(s.close_price, d)}</span>
                <span class="live-chg muted" id="live-chg-{sym_id}">4H 收盤</span>
              </div>
              <div class="btc-right">
                <span>趨勢：<strong class="{trend_cls}">{trend_lbl}</strong></span>
                <span>費率 <b>{fr_str}</b></span>
                <span>OI <b>{oi_str}</b></span>
                <span class="muted">（僅觀察不開單）</span>
              </div>
            </div>
            """
            continue

        card_tone = "tone-wait"
        badge_cls = "badge-slate"
        badge_txt = "空手觀望"

        if s.action in ("LONG", "SHORT"):
            is_long = (s.action == "LONG")
            dir_zh = "做多" if is_long else "做空"
            card_tone = "tone-long" if is_long else "tone-short"
            badge_cls = "badge-green" if is_long else "badge-red"
            badge_txt = f"新單 {dir_zh}"
            new_entry_summaries.append(
                f"{s.symbol} {dir_zh} @ ${fmt_price(s.entry_price, d)}（掛止損 ${fmt_price(s.initial_sl, d)}）"
            )
            ep_new = float(s.entry_price or s.close_price)
            sl_new = float(s.initial_sl or 0.0)
            qty_new = float(s.position_qty or 0.0)
            risk_new = float(s.risk_usd or (BASE_CAPITAL_USD * RISK_PCT))
            upnl_new = (s.close_price - ep_new) * qty_new if is_long else (ep_new - s.close_price) * qty_new
            upnl_r_new = (upnl_new / risk_new) if risk_new > 0 else 0.0
            upnl_cls_new = "pos" if upnl_new >= 0 else "neg"
            total_init_upnl += upnl_new
            holding_count += 1
            sl_dist_new = (
                ((s.close_price - sl_new) / s.close_price * 100.0 if is_long else (sl_new - s.close_price) / s.close_price * 100.0)
                if (s.close_price > 0 and sl_new > 0) else 0.0
            )
            sl_cls_new = "neg" if sl_dist_new <= 0 else ("neu" if sl_dist_new < 1.5 else "pos")
            sl_str_new = f"觸及止損線 ({sl_dist_new:+.2f}%)" if sl_dist_new <= 0 else f"緩衝 +{sl_dist_new:.2f}%"
            asset_live_meta.update({
                "holding": True,
                "direction": s.action,
                "entryPrice": ep_new,
                "entryTsMs": int(s.candle_open_ts_ms),
                "trailingSl": sl_new,
                "qty": qty_new,
                "riskUsd": risk_new,
            })
            r_dist = abs(ep_new - sl_new)
            tp1 = (ep_new + r_dist) if is_long else (ep_new - r_dist)
            tp2 = (ep_new + 2.0 * r_dist) if is_long else (ep_new - 2.0 * r_dist)
            plan_html = f"""
            <div class="focus-panel focus-new">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">市價進場參考</span>
                  <div class="f-big">${fmt_price(s.entry_price, d)}</div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">必掛初始止損 (2.5x ATR)</span>
                  <div class="f-big neg">${fmt_price(s.initial_sl, d)}</div>
                </div>
              </div>
              <div class="focus-meta-row">
                <span>建議倉位 <b>{s.position_qty:.4f} {sym_id}</b> ({s.leverage:.2f}x)</span>
                <span>風險 <b>${s.risk_usd:.2f}</b></span>
              </div>
              <div class="sl-bar-row" style="margin-top:6px;">
                <span>即時浮動 <span class="live-mini-tag" id="upnl-tag-{sym_id}">4H</span> <b class="{upnl_cls_new}" id="live-upnl-{sym_id}">${upnl_new:+.2f} <span class="f-sub">({upnl_r_new:+.2f}R)</span></b></span>
                <span class="sl-pill {sl_cls_new}" id="live-sl-dist-{sym_id}">{sl_str_new}</span>
              </div>
              <div class="milestone-line">參考里程碑：1R <b>${fmt_price(tp1, d)}</b> ｜ 2R <b>${fmt_price(tp2, d)}</b>（追蹤止盈無上限）</div>
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            init_sl = float(s.open_position_info.get("initial_sl") or s.trailing_sl or ep)
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            card_tone = "tone-hold-long" if is_long else "tone-hold-short"
            badge_cls = "badge-green" if is_long else "badge-red"
            badge_txt = f"持倉中 · {dir_zh}"

            upnl = (s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f
            upnl_r = (upnl / risk_f) if risk_f > 0 else 0.0
            upnl_cls = "pos" if upnl >= 0 else "neg"
            total_init_upnl += upnl
            holding_count += 1
            holding_summaries.append(f"{s.symbol} {dir_zh}（追蹤止損 ${fmt_price(s.trailing_sl, d)}）")

            if s.close_price > 0 and s.trailing_sl > 0:
                sl_dist_pct = (
                    (s.close_price - s.trailing_sl) / s.close_price * 100.0
                    if is_long
                    else (s.trailing_sl - s.close_price) / s.close_price * 100.0
                )
            else:
                sl_dist_pct = 0.0
            sl_dist_cls = "neg" if sl_dist_pct <= 0 else ("neu" if sl_dist_pct < 1.5 else "pos")
            sl_dist_str = f"觸及止損線 ({sl_dist_pct:+.2f}%)" if sl_dist_pct <= 0 else f"緩衝 +{sl_dist_pct:.2f}%"

            r_dist = abs(ep - init_sl)
            tp1 = (ep + r_dist) if is_long else (ep - r_dist)
            tp2 = (ep + 2.0 * r_dist) if is_long else (ep - 2.0 * r_dist)

            asset_live_meta.update({
                "holding": True,
                "direction": dir_s,
                "entryPrice": ep,
                "entryTsMs": int(float(s.open_position_info.get("entry_ts_ms") or 0)),
                "trailingSl": float(s.trailing_sl),
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            plan_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現盈虧 <span class="live-mini-tag" id="upnl-tag-{sym_id}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{sym_id}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">交易所掛單追蹤止損</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_dist_cls}" id="live-sl-dist-{sym_id}">{sl_dist_str}</span>
              </div>
              <div class="milestone-line">參考里程碑：1R <b>${fmt_price(tp1, d)}</b> ｜ 2R <b>${fmt_price(tp2, d)}</b>（追蹤止盈無上限）</div>
            </div>
            """
        else:
            friendly_reason = _friendly_wait_reason(s.reason)
            plan_html = f"""
            <div class="focus-panel focus-wait">
              <div class="wait-main">{html.escape(friendly_reason)}</div>
              <div class="wait-sub">{html.escape(s.strategy_label)} ｜ <code>{html.escape(s.reason)}</code></div>
              {_render_confidence_bar(s)}
            </div>
            """

        live_assets_payload.append(asset_live_meta)

        active_signal_cards.append(f"""
        <div class="sig-card {card_tone}" id="card-{sym_id}" data-symbol="{sym_id}" data-inst="{html.escape(s.resolved_inst_id)}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{sym_id}</span>
              <span class="sym-sub">{html.escape(s.resolved_inst_id)}</span>
            </div>
            <span class="badge {badge_cls}" id="live-badge-{sym_id}">{badge_txt}</span>
          </div>
          <div class="price-row">
            <div class="price-main">
              <span class="live-price" id="live-px-{sym_id}">${fmt_price(s.close_price, d)}</span>
              <span class="live-chg muted" id="live-chg-{sym_id}">4H 收盤</span>
            </div>
          </div>
          {plan_html}
          <details class="tech-details">
            <summary>技術指標與 4H 收盤明細</summary>
            <div class="ind-strip">
              <span>4H 收盤 <b>${fmt_price(s.close_price, d)}</b></span>
              <span>ATR14 <b>{fmt_price(s.atr14, d)}</b></span>
              <span>RSI14 <b>{s.rsi14:.1f}</b></span>
              <span>EMA21 <b>{fmt_price(s.ema21, d)}</b></span>
              <span>EMA50 <b>{fmt_price(s.ema50, d)}</b></span>
              <span>EMA100 <b>{fmt_price(s.ema100, d)}</b></span>
              <span>費率 <b>{fr_str}</b></span>
              <span>OI <b>{oi_str}</b></span>
              <span>合約 <b>{html.escape(s.resolved_inst_id)}</b></span>
            </div>
          </details>
        </div>
        """)

    # One-line Action Callout
    if new_entry_summaries:
        action_banner_cls = "callout-entry"
        action_banner_html = (
            f"🎯 <strong>本根 4H 觸發新單：</strong>{' ｜ '.join(html.escape(x) for x in new_entry_summaries)}"
        )
    elif blackout.is_blackout and blackout.active_event:
        ev = blackout.active_event
        unlock_ts_ms = int((ev.event_utc + timedelta(hours=BLACKOUT_AFTER_HOURS)).timestamp() * 1000)
        hold_hint = f"；既有持倉續抱（{'、'.join(html.escape(x) for x in holding_summaries)}）" if holding_summaries else ""
        action_banner_cls = "callout-danger"
        action_banner_html = (
            f"🚨 <strong>數據熔斷暫停開新單：</strong>{html.escape(ev.title)}（{html.escape(ev.event_tw_str)}），"
            f"預計 <strong id=\"blackout-countdown\" data-unlock-ms=\"{unlock_ts_ms}\">{blackout.minutes_to_unlock} 分鐘</strong>後解除{hold_hint}。"
        )
    elif holding_summaries:
        action_banner_cls = "callout-hold"
        action_banner_html = (
            f"📌 <strong>目前無新進場訊號，維持持倉：</strong>{' ｜ '.join(html.escape(x) for x in holding_summaries)} — 交易所止損單對齊青色追蹤價即可。"
        )
    else:
        action_banner_cls = "callout-idle"
        action_banner_html = "⏸️ <strong>目前無持倉、無新進場訊號：</strong>空手觀望，等待下一根 4H 收盤確認。"

    # 3-Coin Combined Portfolio Hero Section + SVG Curve
    port_svg = _build_is_oos_svg(portfolio_is.equity_curve, portfolio_oos.equity_curve, width=820, height=200)
    is_bd = " / ".join(f"{k}:{v}" for k, v in portfolio_is.trade_breakdown.items())
    oos_bd = " / ".join(f"{k}:{v}" for k, v in portfolio_oos.trade_breakdown.items())

    # Per-Asset 2-Year IS/OOS table + mini curves
    asset_bt_rows = []
    asset_svg_cards = []
    for asset in ASSETS:
        if asset.watch_only:
            continue
        pair = asset_backtests[asset.symbol]
        im, om = pair.is_metrics, pair.oos_metrics
        note_s = f"（自 {pair.start_str} 起 {pair.total_bars} 根）" if pair.short_listing else f"（2 年滿 {pair.total_bars} 根）"
        asset_bt_rows.append(f"""
        <tr>
          <td rowspan="2" class="sym-cell"><strong>{asset.symbol}</strong><br><span class="muted">{html.escape(asset.strategy)}<br>{'總經開' if asset.use_macro_filter else '獨立運作'}</span></td>
          <td><span class="mode-tag tag-tech">IS 70%</span> <span class="muted">{html.escape(im.period_str)}</span></td>
          <td>{im.trades}</td>
          <td>{im.win_rate_pct:.1f}%</td>
          <td>{fmt_pf(im.payoff_ratio)}</td>
          <td>{fmt_pf(im.profit_factor)}</td>
          <td class="{'pos' if im.total_return_pct >= 0 else 'neg'}">{im.total_return_pct:+.2f}%</td>
          <td class="neg">{im.max_drawdown_pct:.2f}%</td>
          <td>${im.final_equity:,.2f}</td>
        </tr>
        <tr class="macro-row">
          <td><span class="mode-tag tag-macro">OOS 30%</span> <span class="muted">{html.escape(om.period_str)}</span></td>
          <td><strong>{om.trades}</strong></td>
          <td>{om.win_rate_pct:.1f}%</td>
          <td>{fmt_pf(om.payoff_ratio)}</td>
          <td><strong>{fmt_pf(om.profit_factor)}</strong></td>
          <td class="{'pos' if om.total_return_pct >= 0 else 'neg'}"><strong>{om.total_return_pct:+.2f}%</strong></td>
          <td class="neg"><strong>{om.max_drawdown_pct:.2f}%</strong></td>
          <td><strong>${om.final_equity:,.2f}</strong></td>
        </tr>
        """)
        asset_svg_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <strong>{asset.symbol} 權益曲線 {html.escape(note_s)}</strong>
            <span class="muted">2% 風險 / 2.5x ATR 追蹤</span>
          </div>
          {_build_is_oos_svg(im.equity_curve, om.equity_curve, width=420, height=130)}
          <div class="eq-foot">
            <span>IS：<b>{im.total_return_pct:+.1f}%</b> (PF {fmt_pf(im.profit_factor)}, MDD {im.max_drawdown_pct:.1f}%)</span>
            <span>OOS：<b class="{'pos' if om.total_return_pct >= 0 else 'neg'}">{om.total_return_pct:+.1f}%</b> (PF {fmt_pf(om.profit_factor)}, MDD {om.max_drawdown_pct:.1f}%)</span>
          </div>
        </div>
        """)

    # Economic Calendar rows
    if blackout.upcoming_week_events:
        cal_rows = "\n".join(
            f"""<tr>
              <td>{html.escape(e.event_tw_str)}</td>
              <td><strong>{html.escape(e.title)}</strong></td>
              <td><span class="badge {'badge-red' if 'High' in e.impact else 'badge-amber'}">{html.escape(e.impact)}</span></td>
              <td>{html.escape(e.forecast or '—')}</td>
              <td>{html.escape(e.previous or '—')}</td>
            </tr>"""
            for e in blackout.upcoming_week_events
        )
    else:
        cal_rows = '<tr><td colspan="5" class="muted center">本週目前無剩餘高危美元經濟數據</td></tr>'

    # Auto-Settlement Ledger KPI & Table
    open_rows = [r for r in ledger_rows if r.get("status") == "OPEN"]
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    closed_wins = [r for r in closed_rows if float(r.get("realized_pnl_usd") or 0) > 0]
    live_wr = (len(closed_wins) / len(closed_rows) * 100.0) if closed_rows else 0.0
    cum_realized = sum(float(r.get("realized_pnl_usd") or 0) for r in closed_rows)

    ledger_trs = []
    for r in reversed(ledger_rows[-50:]):
        st = r.get("status", "OPEN")
        st_cls = "badge-cyan" if st == "OPEN" else "badge-slate"
        dir_s = r.get("direction", "")
        dir_cls = "badge-green" if dir_s == "LONG" else "badge-red"
        pnl_raw = r.get("realized_pnl_usd", "")
        if pnl_raw != "":
            pv = float(pnl_raw)
            pnl_html = f'<span class="{"pos" if pv >= 0 else "neg"}"><strong>${pv:+.2f}</strong> ({html.escape(r.get("realized_r", ""))}R)</span>'
        else:
            pnl_html = '<span class="muted">持倉追蹤中</span>'
        cum_raw = r.get("cum_pnl_usd", "")
        cum_html = f"${float(cum_raw):+.2f}" if cum_raw != "" else "—"
        ledger_trs.append(f"""
        <tr data-status="{html.escape(st)}">
          <td><span class="badge {st_cls}">{html.escape(st)}</span></td>
          <td><strong>{html.escape(r.get('symbol', ''))}</strong> <span class="badge {dir_cls}">{html.escape(dir_s)}</span></td>
          <td>{html.escape(r.get('entry_time_tw', ''))}</td>
          <td>${html.escape(r.get('entry_price', ''))}</td>
          <td class="cyan">${html.escape(r.get('trailing_sl', ''))}</td>
          <td>{html.escape(r.get('exit_time_tw', '') or '—')}</td>
          <td>{('$' + html.escape(r.get('exit_price', ''))) if r.get('exit_price') else '—'}</td>
          <td>{('$' + html.escape(r.get('fee_usd', ''))) if r.get('fee_usd') else '—'}</td>
          <td>{pnl_html}</td>
          <td><strong>{cum_html}</strong></td>
        </tr>
        """)
    ledger_body = (
        "\n".join(ledger_trs)
        if ledger_trs
        else '<tr><td colspan="10" class="muted center">目前尚無已觸發之實戰進場訊號；每 4 小時收盤觸發新單或平倉時將自動登錄並結算。</td></tr>'
    )

    # Multi-Strategy Arena (A / B / D / F Comparison + VolSqueeze Shadow Cards & Ledger)
    sq_signals_list = squeeze_signals or []
    sq_rows_all = squeeze_ledger_rows or []
    sq_open_rows = [r for r in sq_rows_all if r.get("status") == "OPEN"]
    sq_closed_rows = [r for r in sq_rows_all if r.get("status") == "CLOSED"]
    sq_cum_pnl = sum(float(r["realized_pnl_usd"]) for r in sq_closed_rows if r.get("realized_pnl_usd"))
    sq_wins = sum(1 for r in sq_closed_rows if r.get("realized_pnl_usd") and float(r["realized_pnl_usd"]) > 0)
    sq_wr = (sq_wins / len(sq_closed_rows) * 100.0) if sq_closed_rows else 0.0

    arena_table_rows: List[str] = []
    for item in (arena_results or []):
        cfg = item["cfg"]
        bt_is: BacktestMetrics = item["bt_is"]
        bt_oos: BacktestMetrics = item["bt_oos"]
        lv = item["live"]
        open_txt = "、".join(lv["open_labels"]) if lv["open_labels"] else "空手"
        live_pnl_cls = "pos" if lv["realized_pnl_usd"] > 0 else ("neg" if lv["realized_pnl_usd"] < 0 else "muted")
        row_cls = "macro-row" if cfg["code"] in ("D", "G", "I", "J", "K") else ""
        max_sd = int(lv.get("max_same_dir", 0))
        dir_warn_html = (
            f' <span class="badge badge-amber" style="font-size:0.68rem;">⚠️ 同向 {max_sd} 倉</span>'
            if max_sd >= 5 else ""
        )
        arena_table_rows.append(f"""
        <tr class="{row_cls}">
          <td><strong>{html.escape(cfg['name'])}</strong> <span class="mode-tag tag-macro">{html.escape(cfg['tag'])}</span><br><span class="muted">{html.escape(cfg['desc'])}</span></td>
          <td><strong>{cfg['risk_pct']*100:.1f}%</strong></td>
          <td>PF <strong>{fmt_pf(bt_is.profit_factor)}</strong><br><span class="{'pos' if bt_is.total_return_pct >= 0 else 'neg'}">{bt_is.total_return_pct:+.1f}%</span> <span class="muted">/ {bt_is.max_drawdown_pct:.1f}%</span></td>
          <td>PF <strong class="cyan">{fmt_pf(bt_oos.profit_factor)}</strong> <span class="muted">({bt_oos.win_rate_pct:.0f}%勝)</span><br><span class="{'pos' if bt_oos.total_return_pct >= 0 else 'neg'}"><strong>{bt_oos.total_return_pct:+.1f}%</strong></span> <span class="muted">/ MDD {bt_oos.max_drawdown_pct:.1f}%</span></td>
          <td>已結算 <strong>{lv['closed_trades']}</strong> 筆 <span class="muted">({lv['win_rate_pct']:.0f}%勝)</span><br><span class="{live_pnl_cls}"><strong>${lv['realized_pnl_usd']:+.2f}</strong> ({lv['realized_r']:+.2f}R)</span></td>
          <td><span class="badge {'badge-blue' if lv['open_count'] else 'badge-slate'}">OPEN {lv['open_count']}</span>{dir_warn_html}<br><span class="muted">{html.escape(open_txt)}</span></td>
        </tr>
        """)
    arena_tbody = "\n".join(arena_table_rows)

    sq_cards_html: List[str] = []
    sq_signals_sorted = sorted(
        sq_signals_list,
        key=lambda x: 0 if x.action in ("LONG", "SHORT") else (1 if x.action == "HOLDING" else 2),
    )
    for s in sq_signals_sorted:
        d = s.price_decimals
        sym_id = html.escape(s.symbol)
        dom_key = f"SQ-{sym_id}"
        sq_st = (squeeze_state_map or {}).get(s.symbol, {})
        bb_w = sq_st.get("bb_width_pct")
        bb_q = sq_st.get("bb_q25_pct")
        is_sq = bool(sq_st.get("is_squeezed", False))
        sq_pill = (
            f'<span class="sl-pill pos">低波蓄力中（帶寬 {bb_w:.2f}% ≤ 門檻 {bb_q:.2f}%）</span>'
            if (is_sq and bb_w is not None and bb_q is not None)
            else (
                f'<span class="sl-pill neu">高波過濾（帶寬 {bb_w:.2f}% &gt; 門檻 {bb_q:.2f}%）</span>'
                if (bb_w is not None and bb_q is not None)
                else '<span class="sl-pill neu">波動率計算中</span>'
            )
        )

        sq_meta: Dict[str, Any] = {
            "symbol": s.symbol,
            "domKey": dom_key,
            "isPrimary": False,
            "instId": s.resolved_inst_id,
            "decimals": d,
            "close4h": float(s.close_price),
            "holding": False,
        }
        c_tone = "tone-wait"
        b_cls = "badge-slate"
        b_txt = "空手觀望"
        if s.action in ("LONG", "SHORT"):
            is_long = (s.action == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-long" if is_long else "tone-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"蓄力新單 {dir_zh}"
            ep_sq = float(s.entry_price or s.close_price)
            sl_sq = float(s.initial_sl or 0.0)
            qty_sq = float(s.position_qty or 0.0)
            risk_sq = float(s.risk_usd or (BASE_CAPITAL_USD * RISK_PCT))
            upnl_sq = (s.close_price - ep_sq) * qty_sq if is_long else (ep_sq - s.close_price) * qty_sq
            upnl_r_sq = (upnl_sq / risk_sq) if risk_sq > 0 else 0.0
            upnl_cls_sq = "pos" if upnl_sq >= 0 else "neg"
            sl_dist_sq = (
                ((s.close_price - sl_sq) / s.close_price * 100.0 if is_long else (sl_sq - s.close_price) / s.close_price * 100.0)
                if (s.close_price > 0 and sl_sq > 0) else 0.0
            )
            sl_cls_sq = "neg" if sl_dist_sq <= 0 else ("neu" if sl_dist_sq < 1.5 else "pos")
            sl_str_sq = f"觸及止損線 ({sl_dist_sq:+.2f}%)" if sl_dist_sq <= 0 else f"緩衝 +{sl_dist_sq:.2f}%"
            sq_meta.update({
                "holding": True,
                "direction": s.action,
                "entryPrice": ep_sq,
                "entryTsMs": int(s.candle_open_ts_ms),
                "trailingSl": sl_sq,
                "qty": qty_sq,
                "riskUsd": risk_sq,
            })
            p_html = f"""
            <div class="focus-panel focus-new">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div><span class="f-lbl">市價進場參考</span><div class="f-big">${fmt_price(s.entry_price, d)}</div></div>
                <div class="right-align"><span class="f-lbl">必掛初始止損 (2.5x ATR)</span><div class="f-big neg">${fmt_price(s.initial_sl, d)}</div></div>
              </div>
              <div class="focus-meta-row">
                <span>建議倉位 <b>{s.position_qty:.4f} {sym_id}</b> ({s.leverage:.2f}x)</span>
                <span>風險 <b>${s.risk_usd:.2f}</b></span>
              </div>
              <div class="sl-bar-row" style="margin-top:6px;">
                <span>即時浮動 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span> <b class="{upnl_cls_sq}" id="live-upnl-{dom_key}">${upnl_sq:+.2f} <span class="f-sub">({upnl_r_sq:+.2f}R)</span></b></span>
                <span class="sl-pill {sl_cls_sq}" id="live-sl-dist-{dom_key}">{sl_str_sq}</span>
              </div>
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-hold-long" if is_long else "tone-hold-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"蓄力持倉 · {dir_zh}"
            upnl = (s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f
            upnl_r = (upnl / risk_f) if risk_f > 0 else 0.0
            upnl_cls = "pos" if upnl >= 0 else "neg"
            sl_dist_pct = (
                (s.close_price - s.trailing_sl) / s.close_price * 100.0
                if is_long else (s.trailing_sl - s.close_price) / s.close_price * 100.0
            ) if (s.close_price > 0 and s.trailing_sl) else 0.0
            sl_cls = "neg" if sl_dist_pct <= 0 else ("neu" if sl_dist_pct < 1.5 else "pos")
            sl_str = f"觸及止損線 ({sl_dist_pct:+.2f}%)" if sl_dist_pct <= 0 else f"緩衝 +{sl_dist_pct:.2f}%"
            sq_meta.update({
                "holding": True,
                "direction": dir_s,
                "entryPrice": ep,
                "entryTsMs": int(float(s.open_position_info.get("entry_ts_ms") or 0)),
                "trailingSl": float(s.trailing_sl),
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            p_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現盈虧 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{dom_key}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">交易所掛單追蹤止損</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_cls}" id="live-sl-dist-{dom_key}">{sl_str}</span>
              </div>
            </div>
            """
        else:
            p_html = f"""
            <div class="focus-panel focus-wait">
              <div class="wait-main">{html.escape(_friendly_wait_reason(s.reason))}</div>
              <div class="wait-sub" style="margin-top:6px;">{sq_pill}</div>
              {_render_confidence_bar(s)}
            </div>
            """
        live_assets_payload.append(sq_meta)
        sq_cards_html.append(f"""
        <div class="sig-card {c_tone}" id="card-{dom_key}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{sym_id}</span>
              <span class="sym-sub">VolSqueeze · {html.escape(s.resolved_inst_id)}</span>
            </div>
            <span class="badge {b_cls}" id="live-badge-{dom_key}">{b_txt}</span>
          </div>
          <div class="price-row">
            <div class="price-main">
              <span class="live-price" id="live-px-{dom_key}">${fmt_price(s.close_price, d)}</span>
              <span class="live-chg muted" id="live-chg-{dom_key}">4H 收盤</span>
            </div>
          </div>
          {p_html}
        </div>
        """)

    sq_ledger_rows_html: List[str] = []
    for r in reversed(sq_rows_all):
        st = r.get("status", "")
        dir_s = r.get("direction", "")
        st_badge = '<span class="badge badge-blue">OPEN</span>' if st == "OPEN" else '<span class="badge badge-slate">CLOSED</span>'
        dir_badge = '<span class="badge badge-green">LONG</span>' if dir_s == "LONG" else '<span class="badge badge-red">SHORT</span>'
        pnl_txt = '<span class="muted">持倉追蹤中</span>'
        cum_txt = "—"
        if st == "CLOSED" and r.get("realized_pnl_usd"):
            pv = float(r["realized_pnl_usd"])
            rv = float(r.get("realized_r") or 0.0)
            pcls = "pos" if pv >= 0 else "neg"
            pnl_txt = f'<span class="{pcls}"><strong>${pv:+.2f}</strong> ({rv:+.2f}R)</span>'
        if r.get("cum_pnl_usd"):
            cv = float(r["cum_pnl_usd"])
            ccls = "pos" if cv >= 0 else "neg"
            cum_txt = f'<span class="{ccls}"><strong>${cv:+.2f}</strong></span>'
        sq_ledger_rows_html.append(f"""
        <tr>
          <td>{st_badge}</td>
          <td><strong>{html.escape(r.get('symbol', ''))}</strong> {dir_badge}</td>
          <td>{html.escape(r.get('entry_time_tw', ''))}</td>
          <td>${html.escape(r.get('entry_price', ''))}</td>
          <td class="cyan">${html.escape(r.get('trailing_sl', ''))}</td>
          <td>{html.escape(r.get('exit_time_tw', '') or '—')}</td>
          <td>{('$' + html.escape(r['exit_price'])) if r.get('exit_price') else '—'}</td>
          <td>{('$' + html.escape(r['fee_usd'])) if r.get('fee_usd') else '—'}</td>
          <td>{pnl_txt}</td>
          <td>{cum_txt}</td>
        </tr>
        """)
    sq_ledger_body = "\n".join(sq_ledger_rows_html) if sq_ledger_rows_html else (
        '<tr><td colspan="10" class="muted center">'
        "低波蓄力組（VolSqueeze）已上線平行追蹤，待下一次布林帶壓縮起爆訊號自動建倉並對帳。</td></tr>"
    )

    # Expansion 8-Coin Sleeve (XRP / ZEC / NEAR / STRK / AERO / ZK / WIF / ENA) Shadow Cards & Ledger
    exp_signals_list = expansion_signals or []
    exp_rows_all = expansion_ledger_rows or []
    exp_open_rows = [r for r in exp_rows_all if r.get("status") == "OPEN"]
    exp_closed_rows = [r for r in exp_rows_all if r.get("status") == "CLOSED"]
    exp_cum_pnl = sum(float(r["realized_pnl_usd"]) for r in exp_closed_rows if r.get("realized_pnl_usd"))
    exp_wins = sum(1 for r in exp_closed_rows if r.get("realized_pnl_usd") and float(r["realized_pnl_usd"]) > 0)
    exp_wr = (exp_wins / len(exp_closed_rows) * 100.0) if exp_closed_rows else 0.0

    exp_cards_html: List[str] = []
    exp_signals_sorted = sorted(
        exp_signals_list,
        key=lambda x: 0 if x.action in ("LONG", "SHORT") else (1 if x.action == "HOLDING" else 2),
    )
    for s in exp_signals_sorted:
        d = s.price_decimals
        sym_id = html.escape(s.symbol)
        dom_key = f"EXP-{sym_id}"
        if s.strategy == "C_VolSqueeze":
            strat_short = "VolSqueeze"
        elif s.strategy == "A_Donchian":
            strat_short = "Donchian"
        else:
            strat_short = "RightPullback"
        exp_st = (expansion_state_map or {}).get(s.symbol, {})
        exp_bt = (expansion_backtests or {}).get(s.symbol)
        coin_meta = EXPANSION_COIN_META.get(s.symbol, {"tier": "擴充標的", "tier_cls": "badge-slate", "note": ""})
        macro_mode_txt = "總經+費率開" if exp_st.get("use_macro_filter") else "獨立+費率開"
        fr_val = s.funding_rate
        if fr_val is not None and not math.isnan(fr_val):
            fr_crowded = (fr_val >= FUNDING_CROWDED_LONG) or (fr_val <= FUNDING_CROWDED_SHORT)
            fr_cls = "neg" if fr_crowded else "muted"
            fr_txt = f'費率 <span class="{fr_cls}"><strong>{fr_val*100:+.4f}%</strong></span>'
        else:
            fr_txt = '費率 N/A'
        oi_txt = f'OI {fmt_oi_usd(s.oi_usd)}'
        tier_badge_html = (
            f'<span class="badge {coin_meta["tier_cls"]}" style="font-size:0.68rem;padding:2px 6px;margin-left:4px;">'
            f'{html.escape(coin_meta["tier"])}</span>'
        )
        role_note_html = (
            f'<div class="muted" style="font-size:0.74rem;margin-top:4px;">'
            f'{html.escape(coin_meta["note"])} ｜ {macro_mode_txt} ｜ {fr_txt} · {oi_txt}</div>'
            if coin_meta.get("note") else ""
        )

        if s.strategy == "C_VolSqueeze":
            bb_w = exp_st.get("bb_width_pct")
            bb_q = exp_st.get("bb_q25_pct")
            is_sq = bool(exp_st.get("is_squeezed", False))
            state_pill = (
                f'<span class="sl-pill pos">低波蓄力中（帶寬 {bb_w:.2f}% ≤ 門檻 {bb_q:.2f}%）</span>'
                if (is_sq and bb_w is not None and bb_q is not None)
                else (
                    f'<span class="sl-pill neu">高波過濾（帶寬 {bb_w:.2f}% &gt; 門檻 {bb_q:.2f}%）</span>'
                    if (bb_w is not None and bb_q is not None)
                    else '<span class="sl-pill neu">波動率計算中</span>'
                )
            )
        elif s.strategy == "A_Donchian":
            above_e100 = exp_st.get("close_above_ema100")
            dc_h = exp_st.get("dc_high20")
            dc_l = exp_st.get("dc_low20")
            if above_e100 is True and dc_h is not None:
                state_pill = f'<span class="sl-pill pos">多頭區間（&gt;EMA100｜突破 ${fmt_price(dc_h, d)} 轉多）</span>'
            elif above_e100 is False and dc_l is not None:
                state_pill = f'<span class="sl-pill neg">空頭區間（≤EMA100｜跌破 ${fmt_price(dc_l, d)} 轉空）</span>'
            else:
                state_pill = '<span class="sl-pill neu">唐奇安通道計算中</span>'
        else:
            ema_bull = exp_st.get("ema_bull")
            state_pill = (
                '<span class="sl-pill pos">多頭排列（EMA21 &gt; EMA50｜待回踩確認）</span>'
                if ema_bull is True
                else (
                    '<span class="sl-pill neg">空頭排列（EMA21 ≤ EMA50｜待反彈確認）</span>'
                    if ema_bull is False
                    else '<span class="sl-pill neu">均線結構計算中</span>'
                )
            )

        oos_hint_html = ""
        if exp_bt is not None:
            o_m = exp_bt.oos_metrics
            short_tag = f" ｜ OKX 起始 {exp_bt.start_str}" if exp_bt.short_listing else ""
            oos_hint_html = (
                f'<div class="muted" style="font-size:0.74rem;margin-top:6px;">'
                f'OOS 基準：PF <strong>{fmt_pf(o_m.profit_factor)}</strong> · '
                f'<span class="{"pos" if o_m.total_return_pct >= 0 else "neg"}">{o_m.total_return_pct:+.1f}%</span> · '
                f'MDD {o_m.max_drawdown_pct:.1f}%{html.escape(short_tag)}</div>'
            )

        exp_meta: Dict[str, Any] = {
            "symbol": s.symbol,
            "domKey": dom_key,
            "isPrimary": False,
            "instId": s.resolved_inst_id,
            "decimals": d,
            "close4h": float(s.close_price),
            "holding": False,
        }
        c_tone = "tone-wait"
        b_cls = "badge-slate"
        b_txt = "空手觀望"
        if s.action in ("LONG", "SHORT"):
            is_long = (s.action == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-long" if is_long else "tone-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"擴充新單 {dir_zh}"
            ep_ex = float(s.entry_price or s.close_price)
            sl_ex = float(s.initial_sl or 0.0)
            qty_ex = float(s.position_qty or 0.0)
            risk_ex = float(s.risk_usd or (BASE_CAPITAL_USD * RISK_PCT))
            upnl_ex = (s.close_price - ep_ex) * qty_ex if is_long else (ep_ex - s.close_price) * qty_ex
            upnl_r_ex = (upnl_ex / risk_ex) if risk_ex > 0 else 0.0
            upnl_cls_ex = "pos" if upnl_ex >= 0 else "neg"
            sl_dist_ex = (
                ((s.close_price - sl_ex) / s.close_price * 100.0 if is_long else (sl_ex - s.close_price) / s.close_price * 100.0)
                if (s.close_price > 0 and sl_ex > 0) else 0.0
            )
            sl_cls_ex = "neg" if sl_dist_ex <= 0 else ("neu" if sl_dist_ex < 1.5 else "pos")
            sl_str_ex = f"觸及止損線 ({sl_dist_ex:+.2f}%)" if sl_dist_ex <= 0 else f"緩衝 +{sl_dist_ex:.2f}%"
            exp_meta.update({
                "holding": True,
                "direction": s.action,
                "entryPrice": ep_ex,
                "entryTsMs": int(s.candle_open_ts_ms),
                "trailingSl": sl_ex,
                "qty": qty_ex,
                "riskUsd": risk_ex,
            })
            p_html = f"""
            <div class="focus-panel focus-new">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div><span class="f-lbl">市價進場參考</span><div class="f-big">${fmt_price(s.entry_price, d)}</div></div>
                <div class="right-align"><span class="f-lbl">必掛初始止損 (2.5x ATR)</span><div class="f-big neg">${fmt_price(s.initial_sl, d)}</div></div>
              </div>
              <div class="focus-meta-row">
                <span>建議倉位 <b>{s.position_qty:.4f} {sym_id}</b> ({s.leverage:.2f}x)</span>
                <span>風險 <b>${s.risk_usd:.2f}</b></span>
              </div>
              <div class="sl-bar-row" style="margin-top:6px;">
                <span>即時浮動 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span> <b class="{upnl_cls_ex}" id="live-upnl-{dom_key}">${upnl_ex:+.2f} <span class="f-sub">({upnl_r_ex:+.2f}R)</span></b></span>
                <span class="sl-pill {sl_cls_ex}" id="live-sl-dist-{dom_key}">{sl_str_ex}</span>
              </div>
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-hold-long" if is_long else "tone-hold-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"擴充持倉 · {dir_zh}"
            upnl = (s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f
            upnl_r = (upnl / risk_f) if risk_f > 0 else 0.0
            upnl_cls = "pos" if upnl >= 0 else "neg"
            sl_dist_pct = (
                (s.close_price - s.trailing_sl) / s.close_price * 100.0
                if is_long else (s.trailing_sl - s.close_price) / s.close_price * 100.0
            ) if (s.close_price > 0 and s.trailing_sl) else 0.0
            sl_cls = "neg" if sl_dist_pct <= 0 else ("neu" if sl_dist_pct < 1.5 else "pos")
            sl_str = f"觸及止損線 ({sl_dist_pct:+.2f}%)" if sl_dist_pct <= 0 else f"緩衝 +{sl_dist_pct:.2f}%"
            exp_meta.update({
                "holding": True,
                "direction": dir_s,
                "entryPrice": ep,
                "entryTsMs": int(float(s.open_position_info.get("entry_ts_ms") or 0)),
                "trailingSl": float(s.trailing_sl),
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            p_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現盈虧 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{dom_key}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">交易所掛單追蹤止損</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_cls}" id="live-sl-dist-{dom_key}">{sl_str}</span>
              </div>
            </div>
            """
        else:
            p_html = f"""
            <div class="focus-panel focus-wait">
              <div class="wait-main">{html.escape(_friendly_wait_reason(s.reason))}</div>
              <div class="wait-sub" style="margin-top:6px;">{state_pill}</div>
              {_render_confidence_bar(s)}
            </div>
            """
        live_assets_payload.append(exp_meta)
        exp_cards_html.append(f"""
        <div class="sig-card {c_tone}" id="card-{dom_key}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{sym_id}</span>{tier_badge_html}
              <span class="sym-sub">{strat_short} · {html.escape(s.resolved_inst_id)}</span>
            </div>
            <span class="badge {b_cls}" id="live-badge-{dom_key}">{b_txt}</span>
          </div>
          <div class="price-row">
            <div class="price-main">
              <span class="live-price" id="live-px-{dom_key}">${fmt_price(s.close_price, d)}</span>
              <span class="live-chg muted" id="live-chg-{dom_key}">4H 收盤</span>
            </div>
          </div>
          {p_html}
          {role_note_html}
          {oos_hint_html}
        </div>
        """)

    exp_ledger_rows_html: List[str] = []
    for r in reversed(exp_rows_all):
        st = r.get("status", "")
        dir_s = r.get("direction", "")
        st_badge = '<span class="badge badge-blue">OPEN</span>' if st == "OPEN" else '<span class="badge badge-slate">CLOSED</span>'
        dir_badge = '<span class="badge badge-green">LONG</span>' if dir_s == "LONG" else '<span class="badge badge-red">SHORT</span>'
        r_strat = r.get("strategy", "")
        strat_tag = "蓄力" if r_strat == "C_VolSqueeze" else ("突破" if r_strat == "A_Donchian" else "回踩")
        pnl_txt = '<span class="muted">持倉追蹤中</span>'
        cum_txt = "—"
        if st == "CLOSED" and r.get("realized_pnl_usd"):
            pv = float(r["realized_pnl_usd"])
            rv = float(r.get("realized_r") or 0.0)
            pcls = "pos" if pv >= 0 else "neg"
            pnl_txt = f'<span class="{pcls}"><strong>${pv:+.2f}</strong> ({rv:+.2f}R)</span>'
        if r.get("cum_pnl_usd"):
            cv = float(r["cum_pnl_usd"])
            ccls = "pos" if cv >= 0 else "neg"
            cum_txt = f'<span class="{ccls}"><strong>${cv:+.2f}</strong></span>'
        exp_ledger_rows_html.append(f"""
        <tr>
          <td>{st_badge}</td>
          <td><strong>{html.escape(r.get('symbol', ''))}</strong> {dir_badge} <span class="muted">({strat_tag})</span></td>
          <td>{html.escape(r.get('entry_time_tw', ''))}</td>
          <td>${html.escape(r.get('entry_price', ''))}</td>
          <td class="cyan">${html.escape(r.get('trailing_sl', ''))}</td>
          <td>{html.escape(r.get('exit_time_tw', '') or '—')}</td>
          <td>{('$' + html.escape(r['exit_price'])) if r.get('exit_price') else '—'}</td>
          <td>{('$' + html.escape(r['fee_usd'])) if r.get('fee_usd') else '—'}</td>
          <td>{pnl_txt}</td>
          <td>{cum_txt}</td>
        </tr>
        """)
    exp_ledger_body = "\n".join(exp_ledger_rows_html) if exp_ledger_rows_html else (
        '<tr><td colspan="10" class="muted center">'
        "擴充 8 幣組（XRP / ZEC / NEAR / STRK / AERO / ZK / WIF / ENA）已上線獨立平行追蹤，待下一次確認訊號自動建倉並對帳。</td></tr>"
    )

    # Priority Signal Ranking Board + Always-Visible All-Strategy Open Positions Overview (Main 3 + Squeeze 3 + Expansion 8)
    all_pool_slots: List[Tuple[str, LiveSignal]] = (
        [("主趨勢", s) for s in signals if not s.watch_only]
        + [("低波蓄力", s) for s in sq_signals_list]
        + [("擴充池", s) for s in exp_signals_list]
    )
    new_pool_entries = [(grp, s) for grp, s in all_pool_slots if s.action in ("LONG", "SHORT")]
    hold_pool_entries = [(grp, s) for grp, s in all_pool_slots if s.action == "HOLDING"]
    new_pool_entries.sort(key=lambda x: (x[1].confidence_score or 0, x[1].hist_oos_pf or 0.0), reverse=True)
    hold_pool_entries.sort(key=lambda x: (x[1].confidence_score or 0, x[1].hist_oos_pf or 0.0), reverse=True)

    # Refresh top callout banner across ALL 14 strategy slots so multi-strategy entries/holdings are never omitted
    all_new_banner_items: List[str] = []
    all_hold_banner_items: List[str] = []
    for grp_b, s_b in all_pool_slots:
        d_b = s_b.price_decimals
        prefix_b = "" if grp_b == "主趨勢" else f"[{grp_b}] "
        if s_b.action in ("LONG", "SHORT"):
            dir_zh_b = "做多" if s_b.action == "LONG" else "做空"
            all_new_banner_items.append(
                f"{prefix_b}{s_b.symbol} {dir_zh_b} @ ${fmt_price(s_b.entry_price, d_b)}（掛止損 ${fmt_price(s_b.initial_sl, d_b)}）"
            )
        elif s_b.action == "HOLDING" and s_b.open_position_info:
            dir_zh_b = "做多" if s_b.open_position_info.get("direction") == "LONG" else "做空"
            all_hold_banner_items.append(
                f"{prefix_b}{s_b.symbol} {dir_zh_b}（追蹤止損 ${fmt_price(s_b.trailing_sl, d_b)}）"
            )

    if all_new_banner_items:
        action_banner_cls = "callout-entry"
        hold_tail = (
            f" ｜ 既有持倉續抱：{'、'.join(html.escape(x) for x in all_hold_banner_items)}"
            if all_hold_banner_items else ""
        )
        action_banner_html = (
            f"🎯 <strong>本根 4H 觸發新單：</strong>{' ｜ '.join(html.escape(x) for x in all_new_banner_items)}{hold_tail}"
        )
    elif blackout.is_blackout and blackout.active_event:
        ev = blackout.active_event
        unlock_ts_ms = int((ev.event_utc + timedelta(hours=BLACKOUT_AFTER_HOURS)).timestamp() * 1000)
        hold_hint = f"；既有持倉續抱（{'、'.join(html.escape(x) for x in all_hold_banner_items)}）" if all_hold_banner_items else ""
        action_banner_cls = "callout-danger"
        action_banner_html = (
            f"🚨 <strong>數據熔斷暫停開新單：</strong>{html.escape(ev.title)}（{html.escape(ev.event_tw_str)}），"
            f"預計 <strong id=\"blackout-countdown\" data-unlock-ms=\"{unlock_ts_ms}\">{blackout.minutes_to_unlock} 分鐘</strong>後解除{hold_hint}。"
        )
    elif all_hold_banner_items:
        action_banner_cls = "callout-hold"
        action_banner_html = (
            f"📌 <strong>目前無新進場訊號，全池維持持倉：</strong>{' ｜ '.join(html.escape(x) for x in all_hold_banner_items)} — 交易所止損單對齊青色追蹤價即可。"
        )
    else:
        action_banner_cls = "callout-idle"
        action_banner_html = "⏸️ <strong>目前全策略池無持倉、無新進場訊號：</strong>空手觀望，等待下一根 4H 收盤確認。"

    # Build dedicated First-Screen All-Strategy Open Positions Overview across Main + Squeeze + Expansion
    sleeve_open_specs = [
        ("主趨勢", "MAIN", open_rows, {s.symbol: s for s in signals if not s.watch_only}, "ledger", ""),
        ("低波蓄力", "SQ", sq_open_rows, {s.symbol: s for s in sq_signals_list}, "arena", "SQ-"),
        ("擴充池", "EXP", exp_open_rows, {s.symbol: s for s in exp_signals_list}, "arena", "EXP-"),
    ]
    open_board_rows: List[str] = []
    seen_open_keys = set()
    for grp_lbl, slot_pfx, l_open_rows, sig_by_sym, target_tab, card_pfx in sleeve_open_specs:
        # Merge ledger OPEN rows with any in-memory new/holding signals so unit tests & live runs stay 100% synced
        merged_items: List[Tuple[Optional[Dict[str, str]], Optional[LiveSignal]]] = []
        for r_op in l_open_rows:
            sym_op = r_op.get("symbol", "")
            if sym_op:
                seen_open_keys.add((slot_pfx, sym_op))
                merged_items.append((r_op, sig_by_sym.get(sym_op)))
        for sym_s, sig_s in sig_by_sym.items():
            if (slot_pfx, sym_s) not in seen_open_keys and sig_s.action in ("LONG", "SHORT", "HOLDING"):
                seen_open_keys.add((slot_pfx, sym_s))
                merged_items.append((sig_s.open_position_info, sig_s))

        for r_op, sig_op in merged_items:
            sym_op = (r_op.get("symbol") if r_op else None) or (sig_op.symbol if sig_op else "")
            if not sym_op:
                continue
            d_op = sig_op.price_decimals if sig_op is not None else 4
            inst_op = (
                sig_op.resolved_inst_id if sig_op is not None
                else ((r_op.get("inst_id") if r_op else "") or f"{sym_op}-USDT-SWAP")
            )
            dir_op = (
                (r_op.get("direction") if r_op else None)
                or (sig_op.action if (sig_op and sig_op.action in ("LONG", "SHORT")) else None)
                or (sig_op.raw_tech_signal if sig_op else "LONG")
            )
            is_long_op = (dir_op == "LONG")
            is_new_op = bool(sig_op is not None and sig_op.action in ("LONG", "SHORT"))
            ep_op = float(
                (r_op.get("entry_price") if (r_op and r_op.get("entry_price")) else None)
                or (sig_op.entry_price if (sig_op and sig_op.entry_price) else None)
                or (sig_op.close_price if sig_op else 0.0)
            )
            tsl_op = float(
                (r_op.get("trailing_sl") if (r_op and r_op.get("trailing_sl")) else None)
                or (sig_op.trailing_sl if (sig_op and sig_op.trailing_sl) else None)
                or (sig_op.initial_sl if (sig_op and sig_op.initial_sl) else 0.0)
            )
            qty_op = float(
                (r_op.get("qty") if (r_op and r_op.get("qty")) else None)
                or (sig_op.position_qty if (sig_op and sig_op.position_qty) else 0.0)
            )
            risk_op = float(
                (r_op.get("risk_usd") if (r_op and r_op.get("risk_usd")) else None)
                or (sig_op.risk_usd if (sig_op and sig_op.risk_usd) else (BASE_CAPITAL_USD * RISK_PCT))
            )
            entry_ts_op = int(float(
                (r_op.get("entry_ts_ms") if (r_op and r_op.get("entry_ts_ms")) else None)
                or (sig_op.candle_open_ts_ms if sig_op else 0)
            ))
            entry_tw_op = (
                (r_op.get("entry_time_tw") if (r_op and r_op.get("entry_time_tw")) else None)
                or (sig_op.candle_close_tw if sig_op else "—")
            )
            close_op = float(sig_op.close_price) if sig_op is not None else ep_op
            strat_op = (sig_op.strategy if sig_op else None) or (r_op.get("strategy", "") if r_op else "")

            upnl_op = (close_op - ep_op) * qty_op if is_long_op else (ep_op - close_op) * qty_op
            upnl_r_op = (upnl_op / risk_op) if risk_op > 0 else 0.0
            upnl_cls_op = "pos" if upnl_op >= 0 else "neg"
            sl_dist_op = (
                ((close_op - tsl_op) / close_op * 100.0 if is_long_op else (tsl_op - close_op) / close_op * 100.0)
                if (close_op > 0 and tsl_op > 0) else 0.0
            )
            sl_cls_op = "neg" if sl_dist_op <= 0 else ("neu" if sl_dist_op < 1.5 else "pos")
            sl_str_op = f"觸及止損線 ({sl_dist_op:+.2f}%)" if sl_dist_op <= 0 else f"緩衝 +{sl_dist_op:.2f}%"

            open_dom_key = f"OPEN-{slot_pfx}-{sym_op}"
            live_assets_payload.append({
                "symbol": sym_op,
                "domKey": open_dom_key,
                "isPrimary": False,
                "instId": inst_op,
                "decimals": d_op,
                "close4h": close_op,
                "holding": True,
                "direction": dir_op,
                "entryPrice": ep_op,
                "entryTsMs": entry_ts_op,
                "trailingSl": tsl_op,
                "qty": qty_op,
                "riskUsd": risk_op,
            })

            grp_tag_cls = "tag-macro" if grp_lbl == "主趨勢" else "tag-tech"
            tier_extra = ""
            if grp_lbl == "擴充池" and sym_op in EXPANSION_COIN_META:
                cm_op = EXPANSION_COIN_META[sym_op]
                tier_extra = (
                    f' <span class="badge {cm_op["tier_cls"]}" style="font-size:0.66rem;padding:1px 6px;">'
                    f'{html.escape(cm_op["tier"])}</span>'
                )
            dir_badge_op = (
                '<span class="badge badge-green">做多 LONG</span>'
                if is_long_op else '<span class="badge badge-red">做空 SHORT</span>'
            )
            state_badge_op = (
                f'<span class="badge badge-cyan" id="live-badge-{open_dom_key}">🆕 本輪新開倉</span>'
                if is_new_op else f'<span class="badge badge-slate" id="live-badge-{open_dom_key}">持倉追蹤中</span>'
            )
            conf_html_op = "—"
            if sig_op is not None and sig_op.confidence_score is not None:
                g_cls_op, g_lbl_op = _grade_style(sig_op.confidence_grade or "C")
                wr_op = f"{sig_op.hist_oos_wr_pct:.1f}%" if sig_op.hist_oos_wr_pct is not None else "—"
                pf_op = fmt_pf(sig_op.hist_oos_pf) if sig_op.hist_oos_pf is not None else "—"
                conf_html_op = (
                    f'<strong class="cyan">{sig_op.confidence_score} 分</strong> '
                    f'<span class="badge {g_cls_op}" style="font-size:0.66rem;padding:1px 6px;">{g_lbl_op}</span>'
                    f'<br><span class="muted">OOS {wr_op} · PF {pf_op}</span>'
                )

            target_card_id = f"card-{card_pfx}{sym_op}" if card_pfx else f"card-{sym_op}"
            jump_lbl = "看主帳本 ›" if grp_lbl == "主趨勢" else "看賽場卡片 ›"
            jump_tab = "ledger" if grp_lbl == "主趨勢" else "arena"
            jump_target = "panel-ledger" if grp_lbl == "主趨勢" else target_card_id

            open_board_rows.append(f"""
            <tr class="{'macro-row' if is_new_op else ''}">
              <td><strong>{html.escape(sym_op)}</strong> <span class="mode-tag {grp_tag_cls}">{grp_lbl}</span>{tier_extra}<br><span class="muted">{html.escape(strat_op)}</span></td>
              <td>{dir_badge_op}<br><div style="margin-top:4px;">{state_badge_op}</div></td>
              <td><strong>${fmt_price(ep_op, d_op)}</strong><br><span class="muted">{html.escape(entry_tw_op)}</span></td>
              <td><strong id="live-px-{open_dom_key}">${fmt_price(close_op, d_op)}</strong><br><span class="live-chg muted" id="live-chg-{open_dom_key}">4H 收盤</span></td>
              <td><strong class="{upnl_cls_op}" style="font-size:0.96rem;" id="live-upnl-{open_dom_key}">${upnl_op:+.2f} <span class="f-sub">({upnl_r_op:+.2f}R)</span></strong> <span class="live-mini-tag" id="upnl-tag-{open_dom_key}">4H</span><br><span class="muted">倉位 {qty_op:.4f} {html.escape(sym_op)}</span></td>
              <td><strong class="cyan">${fmt_price(tsl_op, d_op)}</strong><br><span class="sl-pill {sl_cls_op}" id="live-sl-dist-{open_dom_key}">{sl_str_op}</span></td>
              <td>{conf_html_op}</td>
              <td><button class="btn" style="padding:4px 9px;font-size:0.73rem;" onclick="jumpToPosition('{jump_tab}', '{html.escape(jump_target)}')">{jump_lbl}</button></td>
            </tr>
            """)

    total_all_open = len(open_board_rows)
    if open_board_rows:
        open_positions_board_html = f"""
        <div class="card priority-board" style="margin-bottom:14px;">
          <div class="sec-head" style="margin-bottom:8px;">
            <h2>📌 全策略池實盤開倉總覽（共 {total_all_open} 筆 OPEN｜主趨勢 {len(open_rows)} · 低波蓄力 {len(sq_open_rows)} · 擴充池 {len(exp_open_rows)}）</h2>
            <div class="filter-btns">
              <button class="btn" onclick="jumpToPosition('arena', 'sec-squeeze')">⚡ 蓄力組 ({len(sq_open_rows)})</button>
              <button class="btn" onclick="jumpToPosition('arena', 'sec-expansion')">🚀 擴充 8 幣組 ({len(exp_open_rows)})</button>
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>標的 / 策略組別</th><th>方向 / 狀態</th><th>進場價 / 時間</th><th>OKX 即時價</th><th>即時浮動盈虧</th><th>追蹤止損 / 緩衝</th><th>信心與 OOS 體質</th><th>明細跳轉</th></tr></thead>
              <tbody>{''.join(open_board_rows)}</tbody>
            </table>
          </div>
        </div>
        """
    else:
        open_positions_board_html = f"""
        <div class="card" style="margin-bottom:14px;padding:10px 14px;">
          <div class="sec-head" style="margin-bottom:0;">
            <span style="font-size:0.86rem;">📌 <strong>全策略池實盤開倉總覽：</strong>目前主趨勢 (0) · 低波蓄力組 (0) · 擴充 8 幣組 (0) 皆空手待命</span>
            <button class="btn" onclick="switchTab('arena')">看多策略賽場 ›</button>
          </div>
        </div>
        """

    scoring_legend = (
        "無洩漏雙軌計分模型（盲測 OOS S級 PF 4.25 → A級 1.61 → B級 1.35 → C級 0.96）：突破組看放量起爆+防追高(70)｜回踩組看溫和縮量+順EMA100並防爆量洗盤(70) ＋ 總經/8H等效費率順風(30)"
    )
    if new_pool_entries:
        p_rows = []
        for idx_p, (grp, s) in enumerate(new_pool_entries, 1):
            d = s.price_decimals
            g_cls, g_lbl = _grade_style(s.confidence_grade or "C")
            dir_b = '<span class="badge badge-green">做多 LONG</span>' if s.action == "LONG" else '<span class="badge badge-red">做空 SHORT</span>'
            wr_s = f"{s.hist_oos_wr_pct:.1f}%" if s.hist_oos_wr_pct is not None else "—"
            pf_s = fmt_pf(s.hist_oos_pf) if s.hist_oos_pf is not None else "—"
            pay_s = fmt_pf(s.hist_oos_payoff) if s.hist_oos_payoff is not None else "—"
            p_tab = "" if grp == "主趨勢" else "arena"
            p_card = (
                f"card-{s.symbol}" if grp == "主趨勢"
                else (f"card-SQ-{s.symbol}" if grp == "低波蓄力" else f"card-EXP-{s.symbol}")
            )
            p_rows.append(f"""
            <tr class="{'macro-row' if idx_p <= 2 else ''}">
              <td><strong>#{idx_p}</strong></td>
              <td><strong>{html.escape(s.symbol)}</strong> <span class="mode-tag tag-tech">{grp}</span><br><span class="muted">{html.escape(s.strategy)}</span></td>
              <td>{dir_b}</td>
              <td><strong class="cyan">{s.confidence_score or 0} 分</strong> <span class="badge {g_cls}">{g_lbl}</span><br><span class="muted">{html.escape(s.confidence_summary)}</span></td>
              <td>勝率 <strong>{wr_s}</strong><br><span class="muted">PF {pf_s} · 盈虧比 {pay_s}</span></td>
              <td>進場 <strong>${fmt_price(s.entry_price, d)}</strong><br><span class="neg">SL ${fmt_price(s.initial_sl, d)}</span></td>
              <td><button class="btn" style="padding:4px 9px;font-size:0.73rem;" onclick="jumpToPosition('{p_tab}', '{html.escape(p_card)}')">看卡片 ›</button></td>
            </tr>
            """)
        priority_board_html = f"""
        <div class="card priority-board priority-hot" style="margin-bottom:14px;">
          <div class="sec-head" style="margin-bottom:8px;">
            <h2>🏆 本輪開倉優先挑選排行（共 {len(new_pool_entries)} 筆新訊號｜依信心指數由高到低）</h2>
            <span class="muted">優先選 S / A 級標的，不必全買</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>順位</th><th>幣種 / 組別</th><th>方向</th><th>信心指數與關鍵理由</th><th>歷史 OOS 體質</th><th>參考價 / 止損</th><th>明細</th></tr></thead>
              <tbody>{''.join(p_rows)}</tbody>
            </table>
          </div>
          <div class="muted" style="font-size:0.72rem;margin-top:8px;">{scoring_legend}</div>
        </div>
        """
    else:
        # Standby quality radar: top 6 coins by historical OOS PF across all 11 unique coins
        standby_candidates = [
            (grp, s) for grp, s in all_pool_slots
            if grp != "低波蓄力" and s.hist_oos_pf is not None
        ]
        standby_candidates.sort(key=lambda x: (x[1].hist_oos_pf or 0.0, x[1].hist_oos_wr_pct or 0.0), reverse=True)
        top_pills = []
        for idx_s, (grp, s) in enumerate(standby_candidates[:6], 1):
            tier_txt = EXPANSION_COIN_META.get(s.symbol, {}).get("tier", "核心主力")
            top_pills.append(
                f'<span class="pill"><b>#{idx_s} {html.escape(s.symbol)}</b> '
                f'<span class="muted">({html.escape(tier_txt)})</span> '
                f'OOS 勝率 <b>{s.hist_oos_wr_pct:.0f}%</b> · PF <b class="cyan">{fmt_pf(s.hist_oos_pf)}</b></span>'
            )
        priority_board_html = f"""
        <div class="card priority-board" style="margin-bottom:14px;">
          <div class="sec-head" style="margin-bottom:6px;">
            <h2>🏆 開倉優先選幣雷達（本輪無新進場訊號｜下根 4H 出訊號時自動評分排序）</h2>
            <span class="muted">目前全池 OOS 歷史體質 Top 6 待命</span>
          </div>
          <div class="meta-pills" style="margin-bottom:6px;">{''.join(top_pills)}</div>
          <div class="muted" style="font-size:0.72rem;">{scoring_legend}</div>
        </div>
        """

    # Top 3-Box Glance Strip values
    regime_short = "RISK-ON" if regime == "RISK_ON" else ("RISK-OFF" if regime == "RISK_OFF" else "NEUTRAL")
    regime_hint = "偏多風險開啟" if regime == "RISK_ON" else ("偏空避險防禦" if regime == "RISK_OFF" else "中性震盪")
    regime_color_cls = "pos" if regime == "RISK_ON" else ("neg" if regime == "RISK_OFF" else "neu")

    if blackout.is_blackout and blackout.active_event:
        window_val_html = '<span class="neg">🚨 熔斷鎖倉中</span>'
        window_sub_html = f"{html.escape(blackout.active_event.title)}（{html.escape(blackout.active_event.event_tw_str)}）"
    else:
        window_val_html = '<span class="pos">🟢 可正常交易</span>'
        window_sub_html = (
            f"下個事件：{html.escape(blackout.next_event.title)}（{html.escape(blackout.next_event.event_tw_str)}）"
            if blackout.next_event
            else "本週無剩餘高危美元事件"
        )

    total_upnl_cls = "pos" if total_init_upnl > 0 else ("neg" if total_init_upnl < 0 else "cyan")
    total_upnl_str = f"${total_init_upnl:+.2f}" if holding_count > 0 else "$0.00"

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>4H 量化實戰戰報 v2</title>
  <style>
    :root {{
      --bg: #080c14;
      --panel: #101725;
      --panel-2: #151f32;
      --border: #1e293b;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #10b981;
      --red: #ef4444;
      --amber: #f59e0b;
      --cyan: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }}
    .wrap {{ max-width: 1180px; margin: 0 auto; padding: 14px 14px 40px; }}

    /* Compact Header */
    header {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 10px; padding-bottom: 12px; border-bottom: 1px solid var(--border); margin-bottom: 14px;
    }}
    h1 {{ margin: 0; font-size: 1.28rem; font-weight: 800; letter-spacing: 0.2px; }}
    .meta-pills {{ display: flex; flex-wrap: wrap; gap: 6px; font-size: 0.76rem; }}
    .pill {{ background: var(--panel); border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; color: var(--muted); }}
    .pill strong {{ color: var(--text); }}

    /* Top 3-Second Glance Strip */
    .glance-strip {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }}
    @media (max-width: 760px) {{ .glance-strip {{ grid-template-columns: 1fr; }} }}
    .glance-box {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 12px 14px; cursor: pointer; transition: border-color 0.2s ease, background 0.2s ease;
    }}
    .glance-box:hover {{ border-color: rgba(56, 189, 248, 0.45); background: #131c2e; }}
    .g-lbl {{ font-size: 0.74rem; color: var(--muted); display: flex; justify-content: space-between; align-items: center; }}
    .g-val {{ font-size: 1.32rem; font-weight: 800; margin: 3px 0 2px; }}
    .g-sub {{ font-size: 0.76rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}

    /* Action Callout */
    .callout {{
      border-radius: 10px; padding: 10px 14px; margin-bottom: 14px; font-size: 0.88rem;
      border: 1px solid var(--border); line-height: 1.5;
    }}
    .callout-entry {{ background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.5); color: #d1fae5; }}
    .callout-danger {{ background: rgba(239, 68, 68, 0.14); border-color: rgba(239, 68, 68, 0.5); color: #fee2e2; }}
    .callout-hold {{ background: rgba(56, 189, 248, 0.10); border-color: rgba(56, 189, 248, 0.4); color: #e0f2fe; }}
    .callout-idle {{ background: var(--panel); border-color: var(--border); color: #cbd5e1; }}

    /* 3-Column Active Trading Cards */
    .sig-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }}
    @media (max-width: 960px) {{ .sig-grid {{ grid-template-columns: 1fr; }} }}
    .sig-card {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 14px; border-top: 3px solid var(--border); display: flex; flex-direction: column;
    }}
    .sig-card.tone-long, .sig-card.tone-hold-long {{ border-top-color: var(--green); }}
    .sig-card.tone-short, .sig-card.tone-hold-short {{ border-top-color: var(--red); }}
    .sig-card.tone-wait {{ border-top-color: #475569; }}
    .sig-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
    .sym-title {{ font-size: 1.18rem; font-weight: 800; letter-spacing: 0.3px; }}
    .sym-sub {{ color: var(--muted); font-size: 0.78rem; margin-left: 5px; }}
    .price-row {{ margin: 8px 0 10px; }}
    .price-main {{ display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }}
    .live-price {{ font-size: 1.65rem; font-weight: 800; color: #f8fafc; letter-spacing: -0.3px; transition: color 0.25s ease; }}
    .live-price.flash-up {{ color: #34d399; }}
    .live-price.flash-down {{ color: #f87171; }}
    .live-chg {{ font-size: 0.76rem; font-weight: 700; padding: 2px 7px; border-radius: 6px; background: var(--panel-2); }}
    .live-mini-tag {{ display: inline-block; font-size: 0.64rem; font-weight: 700; padding: 0 5px; border-radius: 4px; background: rgba(56, 189, 248, 0.16); color: var(--cyan); margin-left: 4px; vertical-align: middle; }}
    .live-dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; vertical-align: middle; background: var(--amber); }}
    .live-dot.connected {{ background: var(--green); box-shadow: 0 0 8px rgba(16, 185, 129, 0.85); }}
    .live-dot.fallback {{ background: var(--amber); }}
    .live-dot.offline {{ background: var(--red); }}

    .focus-panel {{ border-radius: 10px; padding: 11px 12px; margin-bottom: 10px; flex: 1; }}
    .focus-hold {{ background: rgba(56, 189, 248, 0.06); border: 1px solid rgba(56, 189, 248, 0.25); }}
    .focus-new {{ background: rgba(16, 185, 129, 0.08); border: 1px solid rgba(16, 185, 129, 0.35); }}
    .focus-wait {{ background: var(--panel-2); border: 1px solid var(--border); display: flex; flex-direction: column; justify-content: center; }}
    .focus-main-row {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 8px; }}
    .right-align {{ text-align: right; }}
    .f-lbl {{ display: block; font-size: 0.72rem; color: var(--muted); margin-bottom: 2px; }}
    .f-big {{ font-size: 1.16rem; font-weight: 800; }}
    .f-sub {{ font-size: 0.82rem; font-weight: 700; opacity: 0.9; }}
    .sl-bar-row, .focus-meta-row {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.76rem; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
    .sl-pill {{ font-weight: 700; padding: 2px 7px; border-radius: 6px; background: rgba(15, 23, 42, 0.75); }}
    .milestone-line {{ font-size: 0.72rem; color: var(--muted); margin-top: 7px; }}
    .milestone-line b {{ color: #cbd5e1; }}
    .wait-main {{ font-size: 0.92rem; font-weight: 700; color: #e2e8f0; margin-bottom: 5px; }}
    .wait-sub {{ font-size: 0.75rem; color: var(--muted); }}
    .conf-strip {{ background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(56, 189, 248, 0.25); border-radius: 8px; padding: 6px 9px; margin-bottom: 8px; }}
    .conf-top {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.78rem; }}
    .priority-board {{ border-left: 3px solid var(--cyan); }}
    .priority-board.priority-hot {{ border-left: 3px solid var(--green); border-color: rgba(16, 185, 129, 0.45); background: rgba(16, 185, 129, 0.06); }}

    /* Collapsible Technical Details */
    .tech-details {{ font-size: 0.76rem; color: var(--muted); }}
    .tech-details summary {{ cursor: pointer; user-select: none; padding: 4px 2px; color: var(--muted); }}
    .tech-details summary:hover {{ color: var(--cyan); }}
    .ind-strip {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; background: var(--panel-2); border-radius: 8px; padding: 8px; margin-top: 6px; font-size: 0.72rem; color: var(--muted); }}
    .ind-strip b {{ display: block; color: var(--text); font-size: 0.78rem; }}

    /* Compact BTC Watch Strip */
    .btc-strip {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
      padding: 9px 14px; margin-bottom: 18px; display: flex; flex-wrap: wrap;
      justify-content: space-between; align-items: center; gap: 10px; font-size: 0.82rem;
    }}
    .btc-left, .btc-right {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .btc-px {{ font-size: 1.04rem; font-weight: 800; color: #f8fafc; }}

    /* Tabs for Secondary Details */
    .tab-bar {{
      display: flex; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--border);
      padding-bottom: 10px; margin-bottom: 14px;
    }}
    .tab-btn {{
      background: var(--panel); border: 1px solid var(--border); color: var(--muted);
      padding: 7px 14px; border-radius: 8px; font-size: 0.84rem; font-weight: 700;
      cursor: pointer; transition: all 0.15s ease;
    }}
    .tab-btn:hover {{ border-color: rgba(56, 189, 248, 0.5); color: var(--text); }}
    .tab-btn.active {{ background: rgba(56, 189, 248, 0.14); border-color: var(--cyan); color: var(--cyan); }}
    .tab-panel {{ display: none; }}
    .tab-panel.active {{ display: block; }}

    /* Shared Components inside Tabs */
    .sec-head {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; }}
    h2 {{ margin: 0; font-size: 1.02rem; font-weight: 700; color: #f8fafc; }}
    .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }}
    .regime-box {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 10px; }}
    .gauge-wrap {{ width: 100%; height: 8px; border-radius: 999px; background: linear-gradient(90deg, #ef4444 0%, #f59e0b 50%, #10b981 100%); position: relative; margin-top: 6px; }}
    .gauge-pin {{ position: absolute; top: -4px; width: 16px; height: 16px; border-radius: 50%; background: #fff; border: 3px solid #0b0f17; transform: translateX(-50%); box-shadow: 0 0 0 2px var(--cyan); }}
    .grid-4 {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }}
    .grid-3 {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
    @media (max-width: 960px) {{ .grid-4, .grid-3 {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
    @media (max-width: 560px) {{ .grid-4, .grid-3 {{ grid-template-columns: 1fr; }} }}
    .card-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px; }}
    .ticker-name {{ font-weight: 600; font-size: 0.9rem; }}
    .ticker-code {{ color: var(--muted); font-size: 0.74rem; }}
    .macro-price {{ font-size: 1.28rem; font-weight: 700; margin: 4px 0 8px; }}
    .macro-meta {{ display: flex; justify-content: space-between; font-size: 0.76rem; color: var(--muted); }}
    .score-pill {{ font-size: 0.76rem; font-weight: 700; padding: 2px 8px; border-radius: 6px; background: var(--panel-2); }}
    .badge {{ display: inline-block; font-size: 0.73rem; font-weight: 700; padding: 3px 9px; border-radius: 6px; letter-spacing: 0.3px; }}
    .badge-green {{ background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.4); }}
    .badge-red {{ background: rgba(239, 68, 68, 0.18); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.4); }}
    .badge-amber {{ background: rgba(245, 158, 11, 0.18); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.4); }}
    .badge-cyan {{ background: rgba(56, 189, 248, 0.18); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); }}
    .badge-slate {{ background: rgba(148, 163, 184, 0.14); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.25); }}
    .pos {{ color: var(--green); }}
    .neg {{ color: var(--red); }}
    .neu {{ color: var(--amber); }}
    .cyan {{ color: var(--cyan); }}
    .muted {{ color: var(--muted); font-size: 0.76rem; }}
    code {{ background: rgba(15, 23, 42, 0.9); padding: 1px 5px; border-radius: 4px; font-size: 0.73rem; color: #93c5fd; }}
    .kpi-row {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }}
    @media (max-width: 720px) {{ .kpi-row {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
    .kpi {{ background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }}
    .kpi .k-lbl {{ font-size: 0.72rem; color: var(--muted); }}
    .kpi .k-val {{ font-size: 1.2rem; font-weight: 800; margin-top: 2px; }}
    .table-wrap {{ overflow-x: auto; border-radius: 12px; border: 1px solid var(--border); background: var(--panel); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; min-width: 700px; }}
    th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
    th {{ background: var(--panel-2); color: var(--muted); font-weight: 600; font-size: 0.75rem; }}
    tr:last-child td {{ border-bottom: none; }}
    .macro-row {{ background: rgba(56, 189, 248, 0.04); }}
    .sym-cell {{ vertical-align: middle; background: rgba(15, 23, 42, 0.45); }}
    .mode-tag {{ display: inline-block; padding: 2px 7px; border-radius: 5px; font-size: 0.72rem; font-weight: 600; }}
    .tag-tech {{ background: rgba(100, 116, 139, 0.25); color: #cbd5e1; }}
    .tag-macro {{ background: rgba(56, 189, 248, 0.18); color: #38bdf8; }}
    .eq-svg {{ width: 100%; height: auto; display: block; margin: 6px 0; }}
    .eq-foot {{ display: flex; justify-content: space-between; font-size: 0.75rem; color: var(--muted); gap: 8px; flex-wrap: wrap; }}
    .filter-btns {{ display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }}
    .btn {{ background: var(--panel); border: 1px solid var(--border); color: var(--text); padding: 5px 10px; border-radius: 7px; font-size: 0.76rem; cursor: pointer; text-decoration: none; }}
    .btn.active, .btn:hover {{ border-color: var(--cyan); color: var(--cyan); }}
    .center {{ text-align: center; }}
    footer {{ text-align: center; color: var(--muted); font-size: 0.74rem; padding-top: 16px; margin-top: 22px; border-top: 1px solid var(--border); }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>4H 量化實戰戰報 v2</h1>
      <div class="meta-pills">
        <span class="pill" id="live-feed-pill"><span class="live-dot" id="live-dot"></span><strong id="live-feed-status">連線 OKX 中...</strong></span>
        <span class="pill">下次 4H 收盤 <strong id="next-4h-countdown" class="cyan">--:--:--</strong></span>
        <span class="pill">4H 基準 <strong>{html.escape(latest_bar_tw)}</strong></span>
        <span class="pill">報表更新 <strong>{html.escape(updated_tw)}</strong></span>
      </div>
    </header>

    <div class="glance-strip">
      <div class="glance-box" onclick="switchTab('macro')">
        <div class="g-lbl"><span>總經風向 (shift 1)</span><span>看明細 ›</span></div>
        <div class="g-val {regime_color_cls}">{regime_short} <span style="font-size:0.95rem;color:var(--text);">{macro_snap.lag1_score:+.1f} / ±8</span></div>
        <div class="g-sub">{regime_hint} ｜ 生效日線 {html.escape(macro_snap.lag1_date_str)}</div>
      </div>
      <div class="glance-box" onclick="switchTab('calendar')">
        <div class="g-lbl"><span>經濟數據熔斷</span><span>看日曆 ›</span></div>
        <div class="g-val">{window_val_html}</div>
        <div class="g-sub">{window_sub_html}</div>
      </div>
      <div class="glance-box" onclick="switchTab('ledger')">
        <div class="g-lbl"><span>主帳本即時浮動盈虧 <span class="live-mini-tag" id="total-upnl-tag">4H</span></span><span>看帳本 ›</span></div>
        <div class="g-val {total_upnl_cls}" id="total-live-upnl">{total_upnl_str}</div>
        <div class="g-sub">主帳本 OPEN {len(open_rows)}（累計 ${cum_realized:+.2f}）｜ 蓄力 OPEN {len(sq_open_rows)} · 擴充 OPEN {len(exp_open_rows)}</div>
      </div>
    </div>

    <div class="callout {action_banner_cls}">{action_banner_html}</div>

    {open_positions_board_html}

    {priority_board_html}

    <div class="sig-grid">{''.join(active_signal_cards)}</div>

    {btc_watch_html}

    <div class="tab-bar">
      <button class="tab-btn active" id="tab-ledger" onclick="switchTab('ledger')">📒 實盤帳本 (OPEN {len(open_rows)})</button>
      <button class="tab-btn" id="tab-arena" onclick="switchTab('arena')">🏆 多策略賽場 (A~L｜蓄力 {len(sq_open_rows)} · 擴充 {len(exp_open_rows)})</button>
      <button class="tab-btn" id="tab-macro" onclick="switchTab('macro')">🌐 總經明細 ({macro_snap.lag1_score:+.1f})</button>
      <button class="tab-btn" id="tab-calendar" onclick="switchTab('calendar')">📅 經濟日曆 ({len(blackout.upcoming_week_events)})</button>
      <button class="tab-btn" id="tab-backtest" onclick="switchTab('backtest')">📈 2年回測 (OOS {portfolio_oos.total_return_pct:+.1f}%)</button>
    </div>

    <div class="tab-panel active" id="panel-ledger">
      <div class="sec-head">
        <h2>自動追蹤止損與結算帳本（docs/live_signals.csv）</h2>
        <div class="filter-btns">
          <button class="btn active" id="btn-all" onclick="filterLedger('ALL')">全部</button>
          <button class="btn" id="btn-open" onclick="filterLedger('OPEN')">持倉中</button>
          <button class="btn" id="btn-closed" onclick="filterLedger('CLOSED')">已結算</button>
          <a class="btn" href="live_signals.csv" download>下載 CSV</a>
        </div>
      </div>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">持倉中部位 (OPEN)</div><div class="k-val cyan">{len(open_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">已自動結算 (CLOSED)</div><div class="k-val">{len(closed_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">實盤已結算勝率</div><div class="k-val">{live_wr:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">實盤累計淨損益（含手續費）</div><div class="k-val {'pos' if cum_realized >= 0 else 'neg'}">${cum_realized:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table id="ledger-table">
          <thead>
            <tr>
              <th>狀態</th>
              <th>幣種 / 方向</th>
              <th>進場時間 (UTC+8)</th>
              <th>進場價</th>
              <th>最新追蹤止損</th>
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

    <div class="tab-panel" id="panel-arena">
      <div class="sec-head">
        <h2>🏆 多策略實盤平行賽場（A ~ L 共 10 套方案同步追蹤對決）</h2>
        <div class="filter-btns">
          <button class="btn" onclick="jumpToPosition('arena', 'sec-squeeze')">⚡ 低波蓄力組 (OPEN {len(sq_open_rows)})</button>
          <button class="btn" onclick="jumpToPosition('arena', 'sec-expansion')">🚀 擴充 8 幣組 (OPEN {len(exp_open_rows)})</button>
        </div>
      </div>
      <div class="muted" style="margin-bottom:10px;">不覆蓋原趨勢帳本 ｜ 含大深度與中盤分級標註，各組獨立自動對帳並支援盤中即時止損（開倉標的自動置頂）</div>
      <div class="table-wrap" style="margin-bottom:14px;">
        <table>
          <thead>
            <tr>
              <th>方案配置</th>
              <th>單筆風險</th>
              <th>2年 IS 樣本內</th>
              <th>2年 OOS 樣本外</th>
              <th>實盤已結算成績</th>
              <th>目前實盤持倉</th>
            </tr>
          </thead>
          <tbody>{arena_tbody}</tbody>
        </table>
      </div>

      <div class="sec-head" id="sec-squeeze">
        <h2>⚡ 低波蓄力組（VolSqueeze）即時訊號與壓縮狀態</h2>
        <span class="muted">只在 60 根最低 25% 低波動盤整起爆時出手，絕不追高</span>
      </div>
      <div class="sig-grid" style="margin-bottom:14px;">{''.join(sq_cards_html)}</div>

      <div class="sec-head">
        <h2>📒 低波蓄力組獨立結算帳本（docs/squeeze_signals.csv）</h2>
        <div class="filter-btns">
          <a class="btn" href="squeeze_signals.csv" download>下載蓄力組 CSV</a>
        </div>
      </div>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">蓄力組持倉 (OPEN)</div><div class="k-val cyan">{len(sq_open_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">蓄力組已結算 (CLOSED)</div><div class="k-val">{len(sq_closed_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">蓄力組實盤勝率</div><div class="k-val">{sq_wr:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">蓄力組累計淨損益</div><div class="k-val {'pos' if sq_cum_pnl >= 0 else 'neg'}">${sq_cum_pnl:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>狀態</th>
              <th>幣種 / 方向</th>
              <th>進場時間 (UTC+8)</th>
              <th>進場價</th>
              <th>最新追蹤止損</th>
              <th>出場時間 (UTC+8)</th>
              <th>出場價</th>
              <th>手續費</th>
              <th>單筆淨損益 (R)</th>
              <th>累計淨損益</th>
            </tr>
          </thead>
          <tbody>{sq_ledger_body}</tbody>
        </table>
      </div>

      <div class="sec-head" id="sec-expansion" style="margin-top:20px;">
        <h2>🚀 擴充 8 幣組（大深度 6 檔 ＋ 中盤 2 檔）即時訊號與分級標註</h2>
        <span class="muted">藍標＝大深度主流（XRP/ZEC/NEAR/STRK/ZK/ENA）｜黃標＝中盤高爆發（AERO/WIF，大額留意深度）｜不干擾主帳本與 Discord 推播</span>
      </div>
      <div class="sig-grid" style="margin-bottom:14px;">{''.join(exp_cards_html)}</div>

      <div class="sec-head">
        <h2>📒 擴充 8 幣組獨立結算帳本（docs/expansion_signals.csv）</h2>
        <div class="filter-btns">
          <a class="btn" href="expansion_signals.csv" download>下載擴充組 CSV</a>
        </div>
      </div>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">擴充組持倉 (OPEN)</div><div class="k-val cyan">{len(exp_open_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">擴充組已結算 (CLOSED)</div><div class="k-val">{len(exp_closed_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">擴充組實盤勝率</div><div class="k-val">{exp_wr:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">擴充組累計淨損益</div><div class="k-val {'pos' if exp_cum_pnl >= 0 else 'neg'}">${exp_cum_pnl:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>狀態</th>
              <th>幣種 / 方向</th>
              <th>進場時間 (UTC+8)</th>
              <th>進場價</th>
              <th>最新追蹤止損</th>
              <th>出場時間 (UTC+8)</th>
              <th>出場價</th>
              <th>手續費</th>
              <th>單筆淨損益 (R)</th>
              <th>累計淨損益</th>
            </tr>
          </thead>
          <tbody>{exp_ledger_body}</tbody>
        </table>
      </div>
    </div>

    <div class="tab-panel" id="panel-macro">
      <div class="sec-head">
        <h2>華爾街跨資產總經環境（嚴格 shift(1) 零未來函數）</h2>
        <span class="muted">生效日線基準：{html.escape(macro_snap.lag1_date_str)} ｜ 最新行情日：{html.escape(macro_snap.latest_date_str)}</span>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="regime-box">
          <span class="badge {regime_cls}" style="font-size:0.86rem;padding:4px 11px;">{html.escape(regime_label)}</span>
          <div style="font-size:1.02rem;font-weight:700;">
            總經綜合評分：<span class="cyan">{macro_snap.lag1_score:+.1f}</span> <span class="muted">/ ±8.0（≥ +2 Risk-On ｜ ≤ -2 Risk-Off）</span>
          </div>
        </div>
        <div class="gauge-wrap"><div class="gauge-pin" style="left:{score_pct:.1f}%;"></div></div>
      </div>
      <div class="grid-4">{''.join(macro_cards)}</div>
    </div>

    <div class="tab-panel" id="panel-calendar">
      <div class="sec-head">
        <h2>本週美元高影響力經濟日曆（公布前 2H ～ 後 1H 鎖倉熔斷）</h2>
        <span class="muted">日曆來源：{html.escape(blackout.source)} ｜ 全部時間已轉換為台灣時間 UTC+8</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>台灣時間 (UTC+8)</th><th>經濟數據 / 事件</th><th>影響力</th><th>預測值</th><th>前值</th></tr>
          </thead>
          <tbody>{cal_rows}</tbody>
        </table>
      </div>
    </div>

    <div class="tab-panel" id="panel-backtest">
      <div class="sec-head">
        <h2>三幣實戰合併投資組合（GOLD＋SOL＋ETH，每筆 {RISK_PCT*100:.0f}% 風險）2 年真實回測</h2>
        <span class="muted">共用 ${BASE_CAPITAL_USD:.0f} 本金池 ｜ Taker 0.05% + 滑點 0.02% ｜ 同根 K 線先判止損</span>
      </div>
      <div class="card" style="margin-bottom:14px;">
        <div class="kpi-row">
          <div class="kpi">
            <div class="k-lbl">OOS 樣本外總報酬 ({html.escape(portfolio_oos.period_str)})</div>
            <div class="k-val {'pos' if portfolio_oos.total_return_pct >= 0 else 'neg'}">{portfolio_oos.total_return_pct:+.2f}%</div>
            <div class="muted">期末淨值 ${portfolio_oos.final_equity:,.2f}</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">OOS 樣本外獲利因子 (PF)</div>
            <div class="k-val cyan">{fmt_pf(portfolio_oos.profit_factor)}</div>
            <div class="muted">勝率 {portfolio_oos.win_rate_pct:.1f}% ｜ 盈虧比 {fmt_pf(portfolio_oos.payoff_ratio)}</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">OOS 樣本外最大回撤 (MDD)</div>
            <div class="k-val {'pos' if portfolio_oos.max_drawdown_pct > -20 else 'neg'}">{portfolio_oos.max_drawdown_pct:.2f}%</div>
            <div class="muted">OOS 筆數 {portfolio_oos.trades} ({html.escape(oos_bd)})</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">IS 樣本內表現 ({html.escape(portfolio_is.period_str)})</div>
            <div class="k-val {'pos' if portfolio_is.total_return_pct >= 0 else 'neg'}">{portfolio_is.total_return_pct:+.2f}%</div>
            <div class="muted">PF {fmt_pf(portfolio_is.profit_factor)} ｜ MDD {portfolio_is.max_drawdown_pct:.2f}% ｜ {portfolio_is.trades} 筆</div>
          </div>
        </div>
        {port_svg}
        <div class="table-wrap" style="margin-top:10px;">
          <table>
            <thead>
              <tr>
                <th>組合區段</th>
                <th>日期區間</th>
                <th>總筆數（各幣分佈）</th>
                <th>勝率</th>
                <th>平均盈虧比 (R)</th>
                <th>組合 PF</th>
                <th>組合總報酬</th>
                <th>組合最大回撤 MDD</th>
                <th>期末淨值 ($300起)</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><span class="mode-tag tag-tech">IS 70% 樣本內</span></td>
                <td>{html.escape(portfolio_is.period_str)}</td>
                <td>{portfolio_is.trades} <span class="muted">({html.escape(is_bd)})</span></td>
                <td>{portfolio_is.win_rate_pct:.1f}%</td>
                <td>{fmt_pf(portfolio_is.payoff_ratio)}</td>
                <td><strong>{fmt_pf(portfolio_is.profit_factor)}</strong></td>
                <td class="{'pos' if portfolio_is.total_return_pct >= 0 else 'neg'}"><strong>{portfolio_is.total_return_pct:+.2f}%</strong></td>
                <td class="neg">{portfolio_is.max_drawdown_pct:.2f}%</td>
                <td>${portfolio_is.final_equity:,.2f}</td>
              </tr>
              <tr class="macro-row">
                <td><span class="mode-tag tag-macro">OOS 30% 樣本外</span></td>
                <td>{html.escape(portfolio_oos.period_str)}</td>
                <td><strong>{portfolio_oos.trades}</strong> <span class="muted">({html.escape(oos_bd)})</span></td>
                <td>{portfolio_oos.win_rate_pct:.1f}%</td>
                <td>{fmt_pf(portfolio_oos.payoff_ratio)}</td>
                <td><strong class="cyan">{fmt_pf(portfolio_oos.profit_factor)}</strong></td>
                <td class="{'pos' if portfolio_oos.total_return_pct >= 0 else 'neg'}"><strong>{portfolio_oos.total_return_pct:+.2f}%</strong></td>
                <td class="neg"><strong>{portfolio_oos.max_drawdown_pct:.2f}%</strong></td>
                <td><strong>${portfolio_oos.final_equity:,.2f}</strong></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="sec-head">
        <h2>各幣種 2 年獨立績效（IS 70% / OOS 30%）</h2>
        <span class="muted">GOLD 自 2025-04-09 起完整歷史；SOL / ETH 為完整 2 年 4,380 根 4H</span>
      </div>
      <div class="table-wrap" style="margin-bottom:14px;">
        <table>
          <thead>
            <tr>
              <th>幣種 / 配置</th>
              <th>區段與日期</th>
              <th>筆數</th>
              <th>勝率</th>
              <th>盈虧比 (R)</th>
              <th>PF</th>
              <th>總報酬率</th>
              <th>最大回撤 MDD</th>
              <th>期末淨值</th>
            </tr>
          </thead>
          <tbody>{''.join(asset_bt_rows)}</tbody>
        </table>
      </div>
      <div class="grid-3">{''.join(asset_svg_cards)}</div>
    </div>

    <footer>
      Wall Street Macro × Crypto 4H Quant v2 ｜ 實戰池 GOLD + SOL + ETH (單筆風險 {RISK_PCT*100:.0f}%，2.5x ATR 追蹤止損) ｜ Yahoo Finance &amp; OKX Public V5
    </footer>
  </div>
  <script>
__LIVE_SCRIPT__
  </script>
</body>
</html>
"""
    live_assets_json = json.dumps(live_assets_payload, ensure_ascii=False).replace("</", "<\\/")
    live_script = """    function switchTab(name) {
      ['ledger', 'arena', 'macro', 'calendar', 'backtest'].forEach(k => {
        const btn = document.getElementById('tab-' + k);
        const panel = document.getElementById('panel-' + k);
        if (btn) btn.classList.toggle('active', k === name);
        if (panel) panel.classList.toggle('active', k === name);
      });
    }

    function jumpToPosition(tabName, elId) {
      if (tabName) switchTab(tabName);
      setTimeout(() => {
        const el = elId ? document.getElementById(elId) : null;
        if (el) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
          el.style.transition = 'box-shadow 0.3s ease';
          el.style.boxShadow = '0 0 0 2px #38bdf8';
          setTimeout(() => { el.style.boxShadow = ''; }, 1600);
        }
      }, 40);
    }

    function filterLedger(mode) {
      document.querySelectorAll('#ledger-table tbody tr[data-status]').forEach(tr => {
        const st = tr.getAttribute('data-status');
        tr.style.display = (mode === 'ALL' || st === mode) ? '' : 'none';
      });
      ['all', 'open', 'closed'].forEach(k => {
        const el = document.getElementById('btn-' + k);
        if (el) el.classList.toggle('active', mode === k.toUpperCase());
      });
    }

    (function initLiveWarRoom() {
      const ASSETS = __LIVE_ASSETS_JSON__;
      const byInst = {};
      const uniqueInstIds = [];
      const lastPxMap = {};
      const upnlMap = {};
      ASSETS.forEach(a => {
        if (!byInst[a.instId]) {
          byInst[a.instId] = [];
          uniqueInstIds.push(a.instId);
        }
        byInst[a.instId].push(a);
        if (a.holding && a.isPrimary) {
          upnlMap[a.symbol] = a.direction === 'LONG'
            ? (a.close4h - a.entryPrice) * a.qty
            : (a.entryPrice - a.close4h) * a.qty;
        }
      });

      function fmtNum(val, dec) {
        return Number(val).toLocaleString('en-US', {
          minimumFractionDigits: dec,
          maximumFractionDigits: dec
        });
      }

      function fmtTwTime(ms) {
        const d = new Date(ms + 8 * 3600 * 1000);
        const pad = n => String(n).padStart(2, '0');
        return pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + ':' + pad(d.getUTCSeconds());
      }

      function setFeedState(mode, text) {
        const dot = document.getElementById('live-dot');
        const lbl = document.getElementById('live-feed-status');
        if (dot) {
          dot.classList.remove('connected', 'fallback', 'offline');
          if (mode) dot.classList.add(mode);
        }
        if (lbl) lbl.textContent = text;
      }

      function refreshTotalUpnl(isLive) {
        const keys = Object.keys(upnlMap);
        if (!keys.length) return;
        let sum = 0;
        for (const k of keys) sum += upnlMap[k];
        const el = document.getElementById('total-live-upnl');
        if (el) {
          el.textContent = (sum >= 0 ? '+$' : '-$') + Math.abs(sum).toFixed(2);
          el.className = 'g-val ' + (sum > 0 ? 'pos' : (sum < 0 ? 'neg' : 'cyan'));
        }
        const tag = document.getElementById('total-upnl-tag');
        if (tag && isLive) tag.textContent = 'LIVE';
      }

      function updateCountdowns() {
        const now = Date.now();
        const periodMs = 4 * 3600 * 1000;
        const nextCloseMs = (Math.floor(now / periodMs) + 1) * periodMs;
        const remSec = Math.max(0, Math.floor((nextCloseMs - now) / 1000));
        const h = String(Math.floor(remSec / 3600)).padStart(2, '0');
        const m = String(Math.floor((remSec % 3600) / 60)).padStart(2, '0');
        const s = String(remSec % 60).padStart(2, '0');
        const closeTw = new Date(nextCloseMs + 8 * 3600 * 1000);
        const closeHr = String(closeTw.getUTCHours()).padStart(2, '0') + ':00';
        const cdEl = document.getElementById('next-4h-countdown');
        if (cdEl) cdEl.textContent = h + ':' + m + ':' + s + ' (' + closeHr + ')';

        const boEl = document.getElementById('blackout-countdown');
        if (boEl) {
          const unlockMs = Number(boEl.getAttribute('data-unlock-ms') || '0');
          if (unlockMs > 0) {
            const diffSec = Math.floor((unlockMs - now) / 1000);
            if (diffSec <= 0) {
              boEl.textContent = '已屆解鎖時間（待下次報表更新）';
            } else {
              const bm = Math.floor(diffSec / 60);
              const bs = String(diffSec % 60).padStart(2, '0');
              boEl.textContent = bm + ' 分 ' + bs + ' 秒';
            }
          }
        }
      }

      const slBreached = {};

      function markSlBreached(asset, distPct) {
        const key = asset.domKey || asset.symbol;
        slBreached[key] = true;
        const slDistEl = document.getElementById('live-sl-dist-' + key);
        if (slDistEl) {
          const suffix = (typeof distPct === 'number' && Number.isFinite(distPct) && distPct <= 0)
            ? ' (' + distPct.toFixed(2) + '%)'
            : '';
          slDistEl.textContent = '盤中已觸及止損' + suffix + '（待自動結算）';
          slDistEl.className = 'sl-pill neg';
        }
        const badgeEl = document.getElementById('live-badge-' + key);
        if (badgeEl) {
          badgeEl.textContent = '已觸及止損';
          badgeEl.className = 'badge badge-red';
        }
      }

      function applyTick(instId, priceRaw) {
        const list = byInst[instId];
        const px = Number(priceRaw);
        if (!list || !list.length || !Number.isFinite(px) || px <= 0) return;

        const prevPx = lastPxMap[instId];
        lastPxMap[instId] = px;

        for (const asset of list) {
          const key = asset.domKey || asset.symbol;
          const pxEl = document.getElementById('live-px-' + key);
          if (pxEl) {
            pxEl.textContent = '$' + fmtNum(px, asset.decimals);
            if (prevPx !== undefined && px !== prevPx) {
              const cls = px > prevPx ? 'flash-up' : 'flash-down';
              pxEl.classList.remove('flash-up', 'flash-down');
              void pxEl.offsetWidth;
              pxEl.classList.add(cls);
              setTimeout(() => pxEl.classList.remove(cls), 350);
            }
          }

          const chgEl = document.getElementById('live-chg-' + key);
          if (chgEl && asset.close4h > 0) {
            const pct = ((px - asset.close4h) / asset.close4h) * 100;
            chgEl.textContent = (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%';
            chgEl.className = 'live-chg ' + (pct > 0 ? 'pos' : (pct < 0 ? 'neg' : 'muted'));
          }

          if (asset.holding) {
            const upnl = asset.direction === 'LONG'
              ? (px - asset.entryPrice) * asset.qty
              : (asset.entryPrice - px) * asset.qty;
            if (asset.isPrimary) {
              upnlMap[asset.symbol] = upnl;
              refreshTotalUpnl(true);
            }

            const upnlR = asset.riskUsd > 0 ? (upnl / asset.riskUsd) : 0;
            const upnlEl = document.getElementById('live-upnl-' + key);
            if (upnlEl) {
              const sign = upnl >= 0 ? '+$' : '-$';
              const rSign = upnlR >= 0 ? '+' : '';
              upnlEl.innerHTML = sign + Math.abs(upnl).toFixed(2) + ' <span class="f-sub">(' + rSign + upnlR.toFixed(2) + 'R)</span>';
              upnlEl.className = 'f-big ' + (upnl >= 0 ? 'pos' : 'neg');
            }
            const tagEl = document.getElementById('upnl-tag-' + key);
            if (tagEl) tagEl.textContent = 'LIVE';

            const slDistEl = document.getElementById('live-sl-dist-' + key);
            if (slDistEl && asset.trailingSl > 0) {
              const distPct = asset.direction === 'LONG'
                ? ((px - asset.trailingSl) / px) * 100
                : ((asset.trailingSl - px) / px) * 100;
              if (slBreached[key] || distPct <= 0) {
                markSlBreached(asset, distPct);
              } else {
                slDistEl.textContent = '緩衝 +' + distPct.toFixed(2) + '%';
                slDistEl.className = 'sl-pill ' + (distPct < 1.5 ? 'neu' : 'pos');
              }
            }
          }
        }
      }

      const REST_HOSTS = ['https://www.okx.com', 'https://aws.okx.com'];
      async function checkActiveBarSlBreach() {
        const barCache = {};
        for (const asset of ASSETS) {
          if (!asset.holding || !(asset.trailingSl > 0)) continue;
          let c = barCache[asset.instId];
          if (c === undefined) {
            c = null;
            for (const host of REST_HOSTS) {
              try {
                const res = await fetch(host + '/api/v5/market/candles?instId=' + encodeURIComponent(asset.instId) + '&bar=4H&limit=1');
                if (!res.ok) continue;
                const j = await res.json();
                if (j && j.code === '0' && j.data && j.data[0]) {
                  c = j.data[0];
                  break;
                }
              } catch (_) {}
            }
            barCache[asset.instId] = c;
          }
          if (c) {
            const ts = Number(c[0]);
            const high = Number(c[2]);
            const low = Number(c[3]);
            if (ts > (asset.entryTsMs || 0)) {
              const hit = asset.direction === 'LONG' ? (low <= asset.trailingSl) : (high >= asset.trailingSl);
              if (hit) markSlBreached(asset);
            }
          }
        }
      }
      async function fetchRestSnapshot(updateStatus) {
        let okCount = 0;
        for (const instId of uniqueInstIds) {
          for (const host of REST_HOSTS) {
            try {
              const res = await fetch(host + '/api/v5/market/ticker?instId=' + encodeURIComponent(instId));
              if (!res.ok) continue;
              const j = await res.json();
              if (j && j.code === '0' && j.data && j.data[0] && j.data[0].last) {
                applyTick(instId, j.data[0].last);
                okCount++;
                break;
              }
            } catch (_) {}
          }
        }
        if (updateStatus && okCount > 0) {
          setFeedState('fallback', 'OKX 輪詢 ' + fmtTwTime(Date.now()));
        }
      }

      let ws = null;
      let pingTimer = null;
      let retryDelay = 2000;
      let wsConnected = false;

      function connectWs() {
        if (typeof WebSocket === 'undefined') return;
        try {
          ws = new WebSocket('wss://ws.okx.com/ws/v5/public');
        } catch (_) {
          return;
        }
        ws.onopen = () => {
          wsConnected = true;
          retryDelay = 2000;
          setFeedState('connected', 'OKX 即時 ' + fmtTwTime(Date.now()));
          ws.send(JSON.stringify({
            op: 'subscribe',
            args: uniqueInstIds.map(id => ({ channel: 'tickers', instId: id }))
          }));
          if (pingTimer) clearInterval(pingTimer);
          pingTimer = setInterval(() => {
            if (ws && ws.readyState === WebSocket.OPEN) {
              try { ws.send('ping'); } catch (_) {}
            }
          }, 20000);
        };
        ws.onmessage = (ev) => {
          if (ev.data === 'pong') return;
          try {
            const msg = JSON.parse(ev.data);
            if (msg && msg.data && msg.data.length) {
              for (const row of msg.data) {
                if (row.instId && row.last) applyTick(row.instId, row.last);
              }
              setFeedState('connected', 'OKX 即時 ' + fmtTwTime(Date.now()));
            }
          } catch (_) {}
        };
        ws.onclose = () => {
          wsConnected = false;
          if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
          setFeedState('fallback', '重連中...');
          setTimeout(connectWs, retryDelay);
          retryDelay = Math.min(30000, retryDelay * 2);
        };
        ws.onerror = () => {
          try { ws.close(); } catch (_) {}
        };
      }

      updateCountdowns();
      setInterval(updateCountdowns, 1000);
      fetchRestSnapshot(true);
      checkActiveBarSlBreach();
      connectWs();
      setInterval(() => { if (!wsConnected) fetchRestSnapshot(true); }, 15000);
      setInterval(checkActiveBarSlBreach, 60000);
    })();""".replace("__LIVE_ASSETS_JSON__", live_assets_json)
    html_doc = html_doc.replace("__LIVE_SCRIPT__", live_script)
    HTML_PATH.write_text(html_doc, encoding="utf-8")
    logger.info("HTML war room generated: %s (%d bytes)", HTML_PATH, len(html_doc.encode("utf-8")))


# ==============================================================================
# 10. Terminal Acceptance Summary & Main Entrypoint
# ==============================================================================

def print_terminal_summary(
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    signals: List[LiveSignal],
    asset_backtests: Dict[str, AssetBacktestPair],
    portfolio_is: BacktestMetrics,
    portfolio_oos: BacktestMetrics,
    ledger_rows: List[Dict[str, str]],
) -> None:
    print("\n" + "=" * 114)
    print(f" 華爾街總經 × 幣圈 4H 量化實戰系統 v2（RISK_PCT={RISK_PCT*100:.0f}%｜2.5x ATR Chandelier Trailing Stop）")
    print("=" * 114)
    print(
        f"總經環境 (strict shift(1) 基準日 {macro_snap.lag1_date_str}): "
        f"{macro_snap.lag1_regime} (Score: {macro_snap.lag1_score:+.1f} / ±8.0)"
    )
    if blackout.is_blackout and blackout.active_event:
        print(f"經濟數據熔斷: [ACTIVE] {blackout.active_event.title} @ {blackout.active_event.event_tw_str}")
    else:
        nxt = f"{blackout.next_event.title} @ {blackout.next_event.event_tw_str}" if blackout.next_event else "None"
        print(f"經濟數據熔斷: [CLEAR] ({blackout.source}) | 未來72h紅標: {len(blackout.upcoming_72h_events)} 筆 | Next: {nxt}")

    print("\n[最新 4H 已收盤實戰狀態]")
    print(f"{'幣種':<5} {'合約ID':<15} {'收盤價':>10} {'ATR14':>8} {'費率':>9} {'OI':>10} {'狀態':<11} {'策略 / 原因'}")
    print("-" * 114)
    for s in signals:
        fr_s = f"{s.funding_rate*100:+.4f}%" if s.funding_rate is not None else "N/A"
        print(
            f"{s.symbol:<5} {s.resolved_inst_id:<15} {fmt_price(s.close_price, s.price_decimals):>10} "
            f"{fmt_price(s.atr14, s.price_decimals):>8} {fr_s:>9} {fmt_oi_usd(s.oi_usd):>10} "
            f"{s.action:<11} {s.reason}"
        )

    print("\n[三幣實戰合併投資組合（GOLD + SOL + ETH，每筆 2% 風險，共用 $300 本金池）]")
    print(
        f"{'區段':<18} {'日期區間':<23} {'總筆數':>6} {'勝率':>7} {'盈虧比':>7} {'PF':>6} {'總報酬':>9} {'最大回撤':>9} {'期末淨值':>10}  分佈"
    )
    print("-" * 114)
    for tag, m in [("IS (前70%樣本內)", portfolio_is), ("OOS (後30%樣本外)", portfolio_oos)]:
        bd = " ".join(f"{k}:{v}" for k, v in m.trade_breakdown.items())
        print(
            f"{tag:<18} {m.period_str:<23} {m.trades:>6d} {m.win_rate_pct:>6.1f}% "
            f"{fmt_pf(m.payoff_ratio):>7} {fmt_pf(m.profit_factor):>6} {m.total_return_pct:>+8.2f}% "
            f"{m.max_drawdown_pct:>8.2f}% ${m.final_equity:>9.2f}  [{bd}]"
        )

    print("\n[各實戰幣種 2 年獨立績效（2% 風險 / 2.5x ATR 追蹤止損）]")
    print(f"{'幣種':<5} {'配置':<28} {'區段':<8} {'日期區間':<23} {'筆數':>5} {'勝率':>7} {'盈虧比':>7} {'PF':>6} {'總報酬':>9} {'最大回撤':>9}")
    print("-" * 114)
    for asset in ASSETS:
        if asset.watch_only:
            continue
        p = asset_backtests[asset.symbol]
        cfg = f"{asset.strategy} ({'總經開' if asset.use_macro_filter else '獨立'})"
        for seg_name, m in [("IS 70%", p.is_metrics), ("OOS 30%", p.oos_metrics)]:
            print(
                f"{asset.symbol:<5} {cfg:<28} {seg_name:<8} {m.period_str:<23} {m.trades:>5d} "
                f"{m.win_rate_pct:>6.1f}% {fmt_pf(m.payoff_ratio):>7} {fmt_pf(m.profit_factor):>6} "
                f"{m.total_return_pct:>+8.2f}% {m.max_drawdown_pct:>8.2f}%"
            )

    open_cnt = sum(1 for r in ledger_rows if r.get("status") == "OPEN")
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    cum_pnl = sum(float(r.get("realized_pnl_usd") or 0) for r in closed_rows)
    print(
        f"\n[自動結算帳本 docs/live_signals.csv] OPEN: {open_cnt} 筆 | CLOSED: {len(closed_rows)} 筆 | 累計淨損益: ${cum_pnl:+.2f}"
    )
    print("=" * 114 + "\n")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    now_utc = datetime.now(tz=UTC_TZ)
    session = create_http_session()
    okx = OKXClient(session)

    # 1. Fetch 3-Year Wall Street Macro Data (strict shift(1))
    macro_snap = fetch_macro_data(now_utc)

    # 2. Fetch High-Impact USD Economic Calendar (Blackout + 72h Red-Flag Events)
    blackout = fetch_economic_calendar(session, now_utc)

    # 3. Fetch OKX Confirmed 4H Data, Funding, OI & Compute Signals
    asset_frames: Dict[str, pd.DataFrame] = {}
    asset_signals: Dict[str, np.ndarray] = {}
    resolved_ids: Dict[str, str] = {}
    live_fundings: Dict[str, Optional[float]] = {}
    live_ois: Dict[str, Optional[float]] = {}
    active_bars: Dict[str, Optional[Dict[str, Any]]] = {}
    asset_decimals: Dict[str, int] = {a.symbol: a.price_decimals for a in ASSETS}

    for asset in ASSETS:
        logger.info("Fetching %s (%s)...", asset.symbol, asset.requested_inst_id)
        inst_id = okx.resolve_instrument(asset)
        target_bars = TARGET_4H_BARS_WATCH if asset.watch_only else TARGET_4H_BARS_ACTIVE
        df_4h = okx.fetch_confirmed_4h_candles(inst_id, target_bars=target_bars)
        df_4h = compute_indicators_and_align_macro(df_4h, macro_snap)
        sigs = compute_strategy_signals(df_4h, asset.strategy)
        fr = okx.fetch_funding_rate(inst_id)
        oi = okx.fetch_open_interest_usd(inst_id)
        active_bar = None if asset.watch_only else okx.fetch_active_4h_candle(inst_id)

        resolved_ids[asset.symbol] = inst_id
        asset_frames[asset.symbol] = df_4h
        asset_signals[asset.symbol] = sigs
        live_fundings[asset.symbol] = fr
        live_ois[asset.symbol] = oi
        active_bars[asset.symbol] = active_bar

        logger.info(
            "  %s [%s]: %d confirmed 4H bars (%s -> %s) | funding=%s | OI=%s",
            asset.symbol,
            inst_id,
            len(df_4h),
            df_4h["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            df_4h["close_time_utc"].iloc[-1].strftime("%Y-%m-%d"),
            f"{fr*100:+.4f}%" if fr is not None else "N/A",
            fmt_oi_usd(oi),
        )

    # 4. Run 2-Year Per-Asset IS/OOS & True 3-Coin Combined Portfolio Backtests
    active_assets = [a for a in ASSETS if not a.watch_only]
    asset_backtests: Dict[str, AssetBacktestPair] = {}
    for asset in active_assets:
        df = asset_frames[asset.symbol]
        sigs = asset_signals[asset.symbol]
        total_bars = len(df)
        split_idx = WARMUP_BARS + int((total_bars - WARMUP_BARS) * IS_RATIO)
        is_m = run_single_asset_segment(df, sigs, asset, WARMUP_BARS, split_idx, f"{asset.symbol} IS")
        oos_m = run_single_asset_segment(df, sigs, asset, split_idx, total_bars, f"{asset.symbol} OOS")
        asset_backtests[asset.symbol] = AssetBacktestPair(
            symbol=asset.symbol,
            inst_id=resolved_ids[asset.symbol],
            strategy_label=asset.strategy_label,
            total_bars=total_bars,
            start_str=df["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=total_bars < TARGET_4H_BARS_ACTIVE,
            is_metrics=is_m,
            oos_metrics=oos_m,
        )

    portfolio_is, portfolio_oos = run_combined_portfolio_backtest(
        asset_frames, asset_signals, active_assets
    )

    # 5. Reconcile Existing OPEN Ledger Positions & Auto-Settle Closed Positions (incl. intraday SL & funding)
    ledger_rows = load_ledger(CSV_PATH)
    sq_ledger_rows = load_ledger(SQUEEZE_CSV_PATH)
    main_funding_hist: Dict[str, List[Tuple[int, float]]] = {}
    for sym_open in {
        r.get("symbol", "")
        for r in (ledger_rows + sq_ledger_rows)
        if r.get("status") == "OPEN" and r.get("symbol") in resolved_ids
    }:
        main_funding_hist[sym_open] = okx.fetch_recent_funding_history(resolved_ids[sym_open], limit=100)

    ledger_rows, newly_closed = reconcile_open_positions(
        ledger_rows, asset_frames, asset_decimals, now_utc,
        active_bars=active_bars, funding_histories=main_funding_hist,
    )

    # Compute current live equity from base capital + cumulative realized ledger PnL
    realized_total = sum(
        float(r["realized_pnl_usd"]) for r in ledger_rows
        if r.get("status") == "CLOSED" and r.get("realized_pnl_usd")
    )
    current_live_equity = max(50.0, BASE_CAPITAL_USD + realized_total)
    open_by_sym = {r["symbol"]: r for r in ledger_rows if r.get("status") == "OPEN"}

    last_closed_exit_by_sym: Dict[str, datetime] = {}
    for r in ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = last_closed_exit_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    last_closed_exit_by_sym[sym] = ex_dt

    # 6. Build Live Signals for all 4 symbols (GOLD/SOL/ETH + BTC WATCH_ONLY)
    signals: List[LiveSignal] = []
    for asset in ASSETS:
        sig = build_live_signal(
            df=asset_frames[asset.symbol],
            signals_arr=asset_signals[asset.symbol],
            asset=asset,
            resolved_inst_id=resolved_ids[asset.symbol],
            live_funding=live_fundings[asset.symbol],
            oi_usd=live_ois[asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=open_by_sym.get(asset.symbol),
            current_live_equity=current_live_equity,
            last_closed_exit_utc=last_closed_exit_by_sym.get(asset.symbol),
            backtest_pair=asset_backtests.get(asset.symbol),
            now_utc=now_utc,
            active_bar=active_bars.get(asset.symbol),
        )
        signals.append(sig)

    apply_live_portfolio_risk_guards(
        signals, ledger_rows, current_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )

    # 7. Append New Confirmed Entries & Save Permanent Settlement Ledger (UTC+8)
    ledger_rows, newly_opened = append_new_ledger_signals(ledger_rows, signals, now_utc, CSV_PATH)

    # 7B. Parallel Multi-Strategy Arena: VolSqueeze Shadow Sleeve (docs/squeeze_signals.csv) & Portfolio Comparison
    squeeze_signals_map: Dict[str, np.ndarray] = {}
    squeeze_state_map: Dict[str, Dict[str, Any]] = {}
    squeeze_backtests: Dict[str, AssetBacktestPair] = {}
    for sq_asset in SQUEEZE_ASSETS:
        df_sq = asset_frames[sq_asset.symbol]
        sq_sigs = compute_strategy_signals(df_sq, sq_asset.strategy)
        squeeze_signals_map[sq_asset.symbol] = sq_sigs
        lat = df_sq.iloc[-1]
        bw_val = float(lat["bb_width"]) if not pd.isna(lat["bb_width"]) else None
        q25_val = float(lat["bb_width_q25_prev"]) if not pd.isna(lat["bb_width_q25_prev"]) else None
        squeeze_state_map[sq_asset.symbol] = {
            "bb_width_pct": bw_val * 100.0 if bw_val is not None else None,
            "bb_q25_pct": q25_val * 100.0 if q25_val is not None else None,
            "is_squeezed": bool(bw_val is not None and q25_val is not None and bw_val <= q25_val),
        }
        tot_sq = len(df_sq)
        spl_sq = WARMUP_BARS + int((tot_sq - WARMUP_BARS) * IS_RATIO)
        sq_is_m = run_single_asset_segment(df_sq, sq_sigs, sq_asset, WARMUP_BARS, spl_sq, f"{sq_asset.symbol} SQ IS")
        sq_oos_m = run_single_asset_segment(df_sq, sq_sigs, sq_asset, spl_sq, tot_sq, f"{sq_asset.symbol} SQ OOS")
        squeeze_backtests[sq_asset.symbol] = AssetBacktestPair(
            symbol=sq_asset.symbol,
            inst_id=resolved_ids[sq_asset.symbol],
            strategy_label=sq_asset.strategy_label,
            total_bars=tot_sq,
            start_str=df_sq["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=tot_sq < TARGET_4H_BARS_ACTIVE,
            is_metrics=sq_is_m,
            oos_metrics=sq_oos_m,
        )

    sq_ledger_rows, sq_newly_closed = reconcile_open_positions(
        sq_ledger_rows, asset_frames, asset_decimals, now_utc,
        active_bars=active_bars, funding_histories=main_funding_hist,
    )
    sq_realized = sum(
        float(r["realized_pnl_usd"]) for r in sq_ledger_rows
        if r.get("status") == "CLOSED" and r.get("realized_pnl_usd")
    )
    sq_live_equity = max(50.0, BASE_CAPITAL_USD + sq_realized)
    sq_open_by_sym = {r["symbol"]: r for r in sq_ledger_rows if r.get("status") == "OPEN"}
    sq_last_closed_by_sym: Dict[str, datetime] = {}
    for r in sq_ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = sq_last_closed_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    sq_last_closed_by_sym[sym] = ex_dt

    squeeze_live_signals: List[LiveSignal] = []
    for sq_asset in SQUEEZE_ASSETS:
        sq_sig = build_live_signal(
            df=asset_frames[sq_asset.symbol],
            signals_arr=squeeze_signals_map[sq_asset.symbol],
            asset=sq_asset,
            resolved_inst_id=resolved_ids[sq_asset.symbol],
            live_funding=live_fundings[sq_asset.symbol],
            oi_usd=live_ois[sq_asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=sq_open_by_sym.get(sq_asset.symbol),
            current_live_equity=sq_live_equity,
            last_closed_exit_utc=sq_last_closed_by_sym.get(sq_asset.symbol),
            backtest_pair=squeeze_backtests.get(sq_asset.symbol),
            now_utc=now_utc,
            active_bar=active_bars.get(sq_asset.symbol),
        )
        squeeze_live_signals.append(sq_sig)

    apply_live_portfolio_risk_guards(
        squeeze_live_signals, sq_ledger_rows, sq_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )

    sq_ledger_rows, sq_newly_opened = append_new_ledger_signals(
        sq_ledger_rows, squeeze_live_signals, now_utc, SQUEEZE_CSV_PATH, id_prefix="SQ"
    )

    # 7C. Parallel Expansion 8-Coin Sleeve (XRP/ZEC/NEAR/STRK/AERO/ZK/WIF/ENA -> docs/expansion_signals.csv)
    exp_frames: Dict[str, pd.DataFrame] = {}
    exp_signals_map: Dict[str, np.ndarray] = {}
    exp_resolved_ids: Dict[str, str] = {}
    exp_fundings: Dict[str, Optional[float]] = {}
    exp_ois: Dict[str, Optional[float]] = {}
    exp_active_bars: Dict[str, Optional[Dict[str, Any]]] = {}
    exp_decimals: Dict[str, int] = {a.symbol: a.price_decimals for a in EXPANSION_ASSETS}
    exp_state_map: Dict[str, Dict[str, Any]] = {}
    exp_backtests: Dict[str, AssetBacktestPair] = {}

    for exp_asset in EXPANSION_ASSETS:
        logger.info("Fetching expansion %s (%s)...", exp_asset.symbol, exp_asset.requested_inst_id)
        inst_id = okx.resolve_instrument(exp_asset)
        df_exp = okx.fetch_confirmed_4h_candles(inst_id, target_bars=TARGET_4H_BARS_ACTIVE)
        df_exp = compute_indicators_and_align_macro(df_exp, macro_snap)
        sigs_exp = compute_strategy_signals(df_exp, exp_asset.strategy)
        fr_exp = okx.fetch_funding_rate(inst_id)
        oi_exp = okx.fetch_open_interest_usd(inst_id)
        act_exp = okx.fetch_active_4h_candle(inst_id)

        exp_resolved_ids[exp_asset.symbol] = inst_id
        exp_frames[exp_asset.symbol] = df_exp
        exp_signals_map[exp_asset.symbol] = sigs_exp
        exp_fundings[exp_asset.symbol] = fr_exp
        exp_ois[exp_asset.symbol] = oi_exp
        exp_active_bars[exp_asset.symbol] = act_exp

        lat_e = df_exp.iloc[-1]
        bw_val = float(lat_e["bb_width"]) if not pd.isna(lat_e["bb_width"]) else None
        q25_val = float(lat_e["bb_width_q25_prev"]) if not pd.isna(lat_e["bb_width_q25_prev"]) else None
        ema21_v = float(lat_e["ema21"]) if not pd.isna(lat_e["ema21"]) else None
        ema50_v = float(lat_e["ema50"]) if not pd.isna(lat_e["ema50"]) else None
        ema100_v = float(lat_e["ema100"]) if not pd.isna(lat_e["ema100"]) else None
        close_v = float(lat_e["close"]) if not pd.isna(lat_e["close"]) else None
        dc_h_v = float(lat_e["dc_high20"]) if not pd.isna(lat_e["dc_high20"]) else None
        dc_l_v = float(lat_e["dc_low20"]) if not pd.isna(lat_e["dc_low20"]) else None
        exp_state_map[exp_asset.symbol] = {
            "bb_width_pct": bw_val * 100.0 if bw_val is not None else None,
            "bb_q25_pct": q25_val * 100.0 if q25_val is not None else None,
            "is_squeezed": bool(bw_val is not None and q25_val is not None and bw_val <= q25_val),
            "ema_bull": (ema21_v > ema50_v) if (ema21_v is not None and ema50_v is not None) else None,
            "close_above_ema100": (close_v > ema100_v) if (close_v is not None and ema100_v is not None) else None,
            "dc_high20": dc_h_v,
            "dc_low20": dc_l_v,
            "use_macro_filter": exp_asset.use_macro_filter,
        }

        tot_e = len(df_exp)
        spl_e = WARMUP_BARS + int((tot_e - WARMUP_BARS) * IS_RATIO)
        exp_is_m = run_single_asset_segment(df_exp, sigs_exp, exp_asset, WARMUP_BARS, spl_e, f"{exp_asset.symbol} IS")
        exp_oos_m = run_single_asset_segment(df_exp, sigs_exp, exp_asset, spl_e, tot_e, f"{exp_asset.symbol} OOS")
        exp_backtests[exp_asset.symbol] = AssetBacktestPair(
            symbol=exp_asset.symbol,
            inst_id=inst_id,
            strategy_label=exp_asset.strategy_label,
            total_bars=tot_e,
            start_str=df_exp["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=tot_e < TARGET_4H_BARS_ACTIVE,
            is_metrics=exp_is_m,
            oos_metrics=exp_oos_m,
        )
        logger.info(
            "  [EXP] %s [%s]: %d bars (%s -> %s) | OOS PF=%s Ret=%+.1f%% MDD=%.1f%%",
            exp_asset.symbol,
            inst_id,
            tot_e,
            df_exp["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            df_exp["close_time_utc"].iloc[-1].strftime("%Y-%m-%d"),
            fmt_pf(exp_oos_m.profit_factor),
            exp_oos_m.total_return_pct,
            exp_oos_m.max_drawdown_pct,
        )

    exp_ledger_rows = load_ledger(EXPANSION_CSV_PATH)
    exp_funding_hist: Dict[str, List[Tuple[int, float]]] = {}
    for sym_open in {
        r.get("symbol", "")
        for r in exp_ledger_rows
        if r.get("status") == "OPEN" and r.get("symbol") in exp_resolved_ids
    }:
        exp_funding_hist[sym_open] = okx.fetch_recent_funding_history(exp_resolved_ids[sym_open], limit=100)

    exp_ledger_rows, exp_newly_closed = reconcile_open_positions(
        exp_ledger_rows, exp_frames, exp_decimals, now_utc,
        active_bars=exp_active_bars, funding_histories=exp_funding_hist,
    )
    exp_realized = sum(
        float(r["realized_pnl_usd"]) for r in exp_ledger_rows
        if r.get("status") == "CLOSED" and r.get("realized_pnl_usd")
    )
    exp_live_equity = max(50.0, BASE_CAPITAL_USD + exp_realized)
    exp_open_by_sym = {r["symbol"]: r for r in exp_ledger_rows if r.get("status") == "OPEN"}
    exp_last_closed_by_sym: Dict[str, datetime] = {}
    for r in exp_ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = exp_last_closed_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    exp_last_closed_by_sym[sym] = ex_dt

    expansion_live_signals: List[LiveSignal] = []
    for exp_asset in EXPANSION_ASSETS:
        exp_sig = build_live_signal(
            df=exp_frames[exp_asset.symbol],
            signals_arr=exp_signals_map[exp_asset.symbol],
            asset=exp_asset,
            resolved_inst_id=exp_resolved_ids[exp_asset.symbol],
            live_funding=exp_fundings[exp_asset.symbol],
            oi_usd=exp_ois[exp_asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=exp_open_by_sym.get(exp_asset.symbol),
            current_live_equity=exp_live_equity,
            last_closed_exit_utc=exp_last_closed_by_sym.get(exp_asset.symbol),
            backtest_pair=exp_backtests.get(exp_asset.symbol),
            now_utc=now_utc,
            active_bar=exp_active_bars.get(exp_asset.symbol),
        )
        expansion_live_signals.append(exp_sig)

    apply_live_portfolio_risk_guards(
        expansion_live_signals,
        exp_ledger_rows,
        exp_live_equity,
        max_same_dir=MAX_SAME_DIR_POSITIONS,
        max_leverage=MAX_LEVERAGE,
    )

    exp_ledger_rows, exp_newly_opened = append_new_ledger_signals(
        exp_ledger_rows, expansion_live_signals, now_utc, EXPANSION_CSV_PATH, id_prefix="EXP"
    )

    trend_cfg_by_sym = {a.symbol: a for a in active_assets}
    sq_cfg_by_sym = {a.symbol: a for a in SQUEEZE_ASSETS}
    exp_cfg_by_sym = {a.symbol: a for a in EXPANSION_ASSETS}
    arena_frames: Dict[str, pd.DataFrame] = {**asset_frames, **exp_frames}
    arena_results: List[Dict[str, Any]] = []
    for pcfg in ARENA_PORTFOLIOS:
        if pcfg["code"] == "A":
            bt_is, bt_oos = portfolio_is, portfolio_oos
        else:
            slot_specs: List[Tuple[str, AssetConfig, np.ndarray]] = []
            for sleeve_tag, sym in pcfg["slots"]:
                if sleeve_tag == "TREND":
                    slot_specs.append((f"{sym}_Trend", trend_cfg_by_sym[sym], asset_signals[sym]))
                elif sleeve_tag == "SQUEEZE":
                    slot_specs.append((f"{sym}_Squeeze", sq_cfg_by_sym[sym], squeeze_signals_map[sym]))
                elif sleeve_tag == "EXPANSION":
                    slot_specs.append((f"{sym}_Exp", exp_cfg_by_sym[sym], exp_signals_map[sym]))
                else:
                    raise ValueError(f"Unknown arena sleeve_tag: {sleeve_tag}")
            bt_is, bt_oos = run_arena_portfolio_backtest(
                arena_frames, slot_specs, risk_pct=float(pcfg["risk_pct"]), label_prefix=pcfg["code"]
            )
        arena_results.append({
            "cfg": pcfg,
            "bt_is": bt_is,
            "bt_oos": bt_oos,
            "live": compute_arena_live_stats(pcfg, ledger_rows, sq_ledger_rows, expansion_rows=exp_ledger_rows),
        })

    # 8. Generate Mobile-Friendly Dark Single-Page War Room Report
    generate_html_report(
        now_utc=now_utc,
        macro_snap=macro_snap,
        blackout=blackout,
        signals=signals,
        asset_backtests=asset_backtests,
        portfolio_is=portfolio_is,
        portfolio_oos=portfolio_oos,
        ledger_rows=ledger_rows,
        squeeze_signals=squeeze_live_signals,
        squeeze_ledger_rows=sq_ledger_rows,
        arena_results=arena_results,
        squeeze_state_map=squeeze_state_map,
        expansion_signals=expansion_live_signals,
        expansion_ledger_rows=exp_ledger_rows,
        expansion_state_map=exp_state_map,
        expansion_backtests=exp_backtests,
    )

    # 9. Discord Rich Embed (mandatory test on workflow_dispatch) & Optional Telegram Push
    send_notifications(
        session=session,
        signals=signals,
        macro_snap=macro_snap,
        blackout=blackout,
        ledger_rows=ledger_rows,
        newly_opened=newly_opened,
        newly_closed=newly_closed,
        now_utc=now_utc,
        squeeze_signals=squeeze_live_signals,
        sq_newly_opened=sq_newly_opened,
        sq_newly_closed=sq_newly_closed,
        expansion_signals=expansion_live_signals,
    )

    # 10. Print Terminal Acceptance Report
    print_terminal_summary(
        macro_snap, blackout, signals, asset_backtests, portfolio_is, portfolio_oos, ledger_rows
    )
    print("\n[🏆 多策略平行賽場 (A ~ L 共 10 套方案) 2年OOS vs 實盤成績]")
    for item in arena_results:
        c = item["cfg"]
        o = item["bt_oos"]
        lv = item["live"]
        print(
            f"  {c['name']:<18} ({c['risk_pct']*100:.1f}%) | "
            f"OOS PF={fmt_pf(o.profit_factor)} Ret={o.total_return_pct:>+6.1f}% MDD={o.max_drawdown_pct:>6.1f}% | "
            f"實盤 CLOSED={lv['closed_trades']} PnL=${lv['realized_pnl_usd']:+.2f} OPEN={lv['open_count']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
