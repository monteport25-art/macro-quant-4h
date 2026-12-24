#!/usr/bin/env python3
"""
Wall Street Macro + Crypto 4H Quantitative Cloud System (v2 Frozen Production)
------------------------------------------------------------------------------
Frozen Production Architecture (based on 2-Year Blind IS/OOS Strategy Tournament):
- Default Risk per Trade: RISK_PCT = 0.02 (2% equity risk, configurable via env)
- Unified Execution & Exit: 4H Confirmed Close (confirm == "1", Zero-Repaint) +
  Market Confirmation Entry + 2.5x ATR Chandelier Trailing Stop (uncapped trend capture)
- Four-Asset Production Pool:
  1. GOLD (auto-resolved XAU-USDT-SWAP): ACTIVE | H_DC20_SQZ (COMEX-Active DC20 + VolSqueeze60Q25 + Anti-Climax/Wall-Room Guard) + Asymmetric Tactical Short Harvest | Dedicated Gold Dual-Channel Macro Radar ON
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

import concurrent.futures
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

import quant_extras as qx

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
BSTOCKS_CSV_PATH = DOCS_DIR / "bstocks_signals.csv"
DEEP_PB_CSV_PATH = DOCS_DIR / "deep_pullback_signals.csv"
LEAD_INFLECT_CSV_PATH = DOCS_DIR / "lead_inflect_signals.csv"
HTML_PATH = DOCS_DIR / "index.html"
NOTIFY_STATE_PATH = DOCS_DIR / "last_notify.json"

# Risk & Trade Management Parameters (Frozen v2)
BASE_CAPITAL_USD = float(os.getenv("BASE_CAPITAL_USD", "300.0"))
RISK_PCT = float(os.getenv("RISK_PCT", "0.02"))   # 2% risk per trade ($6 at $300 base equity)
MAX_LEVERAGE = 10.0                               # Max single-position & total portfolio leverage cap
CHANDELIER_ATR_MULT = 2.5                         # 2.5x ATR initial SL & Chandelier Trailing Stop

# Realistic Execution Friction & Dynamic Exit Parameters (Pure-Technical v2.1)
MAKER_FEE = 0.0002                                # 0.02% limit TP exit on perpetual swaps
TAKER_FEE = 0.0005                                # 0.05% market entry & stop exit
SLIPPAGE_PCT = 0.0002                             # 0.02% adverse market slippage
TP_PENETRATION_PCT = 0.0005                       # 0.05% conservative limit penetration required for TP fill
STAGNATION_DECAY_BARS = 18                        # 18 confirmed 4H bars (72h) dead-money stagnation threshold
STAGNATION_MIN_PEAK_R = 0.45                      # Tighten SL if peak MFE < +0.45R after 18 bars
STAGNATION_ATR_MULT = 1.65                        # Tightened ATR stop multiplier on stagnant trades

# Spatiotemporal Dual-Gear Exit (Crypto: FRED x BTC Radar | Gold: Asymmetric Tactical Short Harvest)
CHOP_TP1_R = 0.80                                 # Crypto balanced harvest: bank 50% at +0.80R (ledger settlement)
CHOP_TP2_R = 1.60                                 # Crypto chop-regime tail full exit: close remaining 50% at +1.60R (OOS-verified)
CHOP_QUICK_TP_R = 0.65                            # Crypto quick harvest reference price shown on cards
CHOP_TP1_FRAC = 0.50                              # Close 50% at CHOP_TP1_R
CHOP_POST_TP1_ATR_MULT = 2.0                      # Trail remaining half at 2.0x ATR after harvest
CHOP_POST_TP1_FLOOR_R = -0.50                     # Remaining-half floor => whole trade stays net-positive (~+0.12R)
CHOP_STALL_MIN_R = 0.60                           # Stall harvest: peak MFE >= +0.60R ...
CHOP_STALL_MAX_R = 2.0                            # ... and < +2.0R (not yet a runner)
CHOP_STALL_BARS = 6                               # ... with no new extreme for 6 confirmed 4H bars (24h)
CHOP_STALL_MIN_CLOSE_R = 0.12                     # ... while bar close still >= +0.12R in profit
CHOP_FAIL_TIGHTEN_BARS = 6                        # Early-failure SL tighten after 6 confirmed 4H bars (24h)
CHOP_FAIL_MAX_PEAK_R = 0.20                       # ...when trade never exceeded +0.20R favorable excursion...
CHOP_FAIL_MAX_CLOSE_R = -0.40                     # ...and confirmed bar close is <= -0.40R underwater...
CHOP_FAIL_TIGHTEN_ATR = 1.65                      # ...tighten SL to 1.65x ATR from ext_price

# Gold Asymmetric Tactical Harvest (Longs ride BIG_FISH; Tactical Shorts harvest at +0.48R before central-bank V-reversals)
GOLD_TACTICAL_QUICK_R = 0.35                      # Gold quick harvest reference price shown on cards
GOLD_TACTICAL_TP1_R = 0.48                        # Gold tactical harvest: bank 50% at +0.48R (turns $55-$70 drops into locked wins)
GOLD_TACTICAL_TP2_R = 1.45                        # Gold tactical tail full exit at +1.45R
GOLD_TACTICAL_TP1_FRAC = 0.50                     # Close 50% at GOLD_TACTICAL_TP1_R
GOLD_TACTICAL_POST_TP1_ATR = 1.75                 # Tightened 1.75x ATR trail after 50% harvest
GOLD_TACTICAL_POST_TP1_FLOOR_R = -0.10            # Remaining-half floor => net trade stays strictly profitable
GOLD_TACTICAL_STALL_MIN_R = 0.42                  # Gold tactical stall harvest: peak MFE >= +0.42R ...
GOLD_TACTICAL_STALL_MAX_R = 1.45                  # ... and < +1.45R
GOLD_TACTICAL_STALL_BARS = 4                      # ... with no new extreme for 4 confirmed 4H bars (16h)
GOLD_TACTICAL_STALL_MIN_CLOSE_R = 0.08            # ... while bar close still >= +0.08R in profit

# Pre-High-Impact-Event Breakeven Shield (live/reconcile only; protects open winners >= +0.35R during blackout)
PRE_EVENT_SHIELD_MIN_R = 0.35                     # Arm shield when open unrealized profit >= +0.35R
PRE_EVENT_SHIELD_LOCK_R = 0.05                    # Lock at least +0.05R (or round-trip fees + slippage) above entry
PRE_EVENT_SHIELD_STAGE = "🛡️數據前保本護盾"

# Gold Position-Quality & Anti-Climax Entry Guards (IS-selected, OOS & 2Y-PAXG verified)
GOLD_ENTRY_MAX_EXT_ATR = 2.85                     # Block chasing inside Gold's >=3.0x ATR TP1 climax overheat zone
GOLD_ENTRY_MAX_RSI_LONG = 74.0                    # Block buying blow-off overbought tops / post-TP2 re-entry
GOLD_ENTRY_MIN_RSI_SHORT = 30.0                   # Block shorting waterfall oversold bottoms / post-TP2 re-entry
GOLD_ENTRY_MIN_ADX = 15.0                         # Block Gold dead-chop entries (ADX14 < 15)
GOLD_ENTRY_MIN_CLOSE_LOC = 0.50                   # Require candle close in directional half of bar (anti-wick-trap)
GOLD_SQ_TIGHT_LAUNCH_ATR = 1.15                   # Tight EMA21 launch bypasses DC20 wall-room requirement
GOLD_SQ_MIN_WALL_ROOM_ATR = 1.35                  # Min room to unbroken 20-active-bar DC20 wall on SQ_ONLY
GOLD_DC_COUNTER_EMA_CLEAR_ATR = 1.20              # Min EMA100 clearance if DC20 fires before EMA21 crosses EMA50
GOLD_FLOOR_BOUNCE_MIN_BODY_ATR = 0.55             # Min green reversal candle body (ATR) for floor bounce long
GOLD_FLOOR_BOUNCE_MIN_VOL_RATIO = 0.75            # Min volume ratio vs 20-active-bar avg for floor bounce long
CRYPTO_FLOOR_BOUNCE_MIN_VOL_RATIO = 0.75          # Min volume ratio vs 20-bar avg for crypto bear-floor bounce long (10-coin IS/OOS verified)

# General Breakout / Pullback Entry Quality & Risk Sizing Multipliers (IS/OOS verified)
DONCHIAN_MIN_CLOSE_LOC = 0.45                     # Anti-wick-trap close quality for A_Donchian
RIGHT_PB_MIN_VOL_RATIO = 0.70                     # Reject thin-volume dead-floor B_RightPullback entries
RIGHT_PB_MIN_CLOSE_LOC = 0.45                     # Reject weak-close/wick-rejected B_RightPullback entries
CONF_C_RISK_MULT = 0.50                           # Grade C (<58) live sizing multiplier (half risk)
THIN_BOOK_RISK_MULT = 0.50                        # Thin-book (badge-amber) live sizing multiplier (half risk)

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
    r"Fed Chair|Warsh|Powell|FOMC Member|Fed Vice Chair|Fed .* Speaks|"
    r"Williams|Bowman|Waller|Jefferson|Barr|Cook|Beige Book|Jackson Hole|"
    r"PCE|Core PCE|PPI|Core PPI|Producer Price|GDP|"
    r"ISM|Unemployment Rate|Retail Sales|Monetary Policy|Interest Rate)\b",
    re.IGNORECASE,
)

# Built-in fallback USD red-flag calendar (UTC ISO) when live feed is unavailable/rate-limited
FALLBACK_USD_EVENTS: List[Dict[str, str]] = [
    {"title": "ISM Manufacturing PMI (Fallback)", "utc": "2026-12-01T15:00:00+00:00", "impact": "High"},
    {"title": "ISM Services PMI (Fallback)", "utc": "2026-12-03T15:00:00+00:00", "impact": "High"},
    {"title": "Non-Farm Payrolls / NFP (Fallback)", "utc": "2026-12-04T13:30:00+00:00", "impact": "High"},
    {"title": "FOMC Rate Decision & Powell Press Conf (Fallback)", "utc": "2026-12-09T19:00:00+00:00", "impact": "High"},
    {"title": "US CPI m/m & y/y (Fallback)", "utc": "2026-12-10T13:30:00+00:00", "impact": "High"},
    {"title": "US PPI m/m (Fallback)", "utc": "2026-12-11T13:30:00+00:00", "impact": "High"},
    {"title": "US Retail Sales m/m (Fallback)", "utc": "2026-12-16T13:30:00+00:00", "impact": "High"},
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
    strategy: str                  # "A_Donchian", "B_RightPullback", "C_VolSqueeze", or "WATCH_ONLY"
    strategy_label: str
    use_macro_filter: bool
    use_funding_filter: bool
    is_gold: bool
    watch_only: bool
    price_decimals: int
    venue: str = "OKX_SWAP"        # "OKX_SWAP" | "BINANCE_SPOT"
    long_only: bool = False
    fee_rate: float = TAKER_FEE
    asset_max_leverage: float = MAX_LEVERAGE
    underlying_ticker: str = ""
    chop_strategy: str = ""        # Optional chop-regime entry strategy (auto-switched with dual-gear radar)
    use_macro_chain_unlock: bool = False  # 5-link macro causal chain early unlock (promoted from Plan P)


ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="GOLD",
        name="Gold Perpetual",
        requested_inst_id="XAUT-USDT-SWAP",
        candidate_inst_ids=("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"),
        strategy="H_DC20_SQZ",
        strategy_label="雙檔開倉｜大魚：COMEX有效盤突破(20)+蓄力 · 震盪空：EMA50深回踩高空｜黃金專屬5環大局因果前瞻解鎖（脫鉤BTC）",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=True,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_EMA50_DeepPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="SOL",
        name="Solana",
        requested_inst_id="SOL-USDT-SWAP",
        candidate_inst_ids=("SOL-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="雙檔開倉｜大魚：右側 EMA21 回踩 · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="雙檔開倉｜大魚：唐奇安突破(20) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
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
        strategy_label="COMEX有效盤低波蓄力(60Q25)+防追高防撞牆｜2.5x ATR 追蹤｜黃金雙通道濾網",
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
        strategy_label="純粹低波布林蓄力(60Q25)｜震盪期空手防重疊｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum (低波蓄力)",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="純粹低波布林蓄力(60Q25)｜震盪期空手防重疊｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        use_macro_chain_unlock=True,
    ),
]

# Shadow Deep Pullback (Swing High/Low) Sleeve (parallel live arena ledger: docs/deep_pullback_signals.csv)
DEEP_PB_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="GOLD",
        name="Gold Perpetual (深度回踩)",
        requested_inst_id="XAUT-USDT-SWAP",
        candidate_inst_ids=("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"),
        strategy="D_EMA50_DeepPB",
        strategy_label="順勢深回踩 EMA50 確認｜高空低接・2.5x ATR 追蹤｜黃金雙通道濾網",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=True,
        watch_only=False,
        price_decimals=2,
    ),
    AssetConfig(
        symbol="SOL",
        name="Solana (深度回踩)",
        requested_inst_id="SOL-USDT-SWAP",
        candidate_inst_ids=("SOL-USDT-SWAP",),
        strategy="D_BB_TrendPB",
        strategy_label="順勢深回踩布林外軌(EMA50/100)｜高空低接・2.5x ATR 追蹤｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum (深度回踩)",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="D_EMA50_DeepPB",
        strategy_label="順勢深回踩 EMA50 確認｜高空低接・2.5x ATR 追蹤｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        use_macro_chain_unlock=True,
    ),
]

# Shadow Pure-Lagging Baseline Sleeve (old Plan A kept in parallel arena ledger: docs/lead_inflect_signals.csv)
# Compares pure lagging macro regime against the promoted main strategy (5-link macro causal chain unlock).
LEAD_INFLECT_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="GOLD",
        name="Gold Perpetual (原版對照)",
        requested_inst_id="XAUT-USDT-SWAP",
        candidate_inst_ids=("XAUT-USDT-SWAP", "XAU-USDT-SWAP", "XAUT-USDT"),
        strategy="H_DC20_SQZ",
        strategy_label="純滯後總經對照組（不含5環因果前瞻解鎖）｜COMEX有效盤突破+蓄力",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=True,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_EMA50_DeepPB",
        use_macro_chain_unlock=False,
    ),
    AssetConfig(
        symbol="SOL",
        name="Solana (原版對照)",
        requested_inst_id="SOL-USDT-SWAP",
        candidate_inst_ids=("SOL-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="純滯後總經對照組（不含5環因果前瞻解鎖）｜右側EMA21回踩",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=False,
    ),
    AssetConfig(
        symbol="ETH",
        name="Ethereum (原版對照)",
        requested_inst_id="ETH-USDT-SWAP",
        candidate_inst_ids=("ETH-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="純滯後總經對照組（不含5環因果前瞻解鎖）｜唐奇安突破(20)",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=False,
    ),
]

# Shadow Expansion 8-Coin Sleeve (parallel live arena ledger: docs/expansion_signals.csv)
# Selected via Round 1 & Round 2 2-year blind IS(70%)/OOS(30%) + OKX cross-validation + portfolio synergy
EXPANSION_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="DOGE",
        name="Dogecoin (擴充低波蓄力)",
        requested_inst_id="DOGE-USDT-SWAP",
        candidate_inst_ids=("DOGE-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="雙檔開倉｜大魚：低波布林蓄力(60Q25) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=5,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ZEC",
        name="Zcash (擴充右側回踩)",
        requested_inst_id="ZEC-USDT-SWAP",
        candidate_inst_ids=("ZEC-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="雙檔開倉｜大魚：右側 EMA21 回踩 · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="NEAR",
        name="NEAR (擴充低波蓄力)",
        requested_inst_id="NEAR-USDT-SWAP",
        candidate_inst_ids=("NEAR-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="雙檔開倉｜大魚：低波布林蓄力(60Q25) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=3,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="STRK",
        name="Starknet (擴充唐奇安突破)",
        requested_inst_id="STRK-USDT-SWAP",
        candidate_inst_ids=("STRK-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="雙檔開倉｜大魚：唐奇安突破(20) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=5,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="AERO",
        name="Aerodrome (擴充右側回踩)",
        requested_inst_id="AERO-USDT-SWAP",
        candidate_inst_ids=("AERO-USDT-SWAP",),
        strategy="B_RightPullback",
        strategy_label="雙檔開倉｜大魚：右側 EMA21 回踩 · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ZK",
        name="ZKsync (擴充唐奇安突破)",
        requested_inst_id="ZK-USDT-SWAP",
        candidate_inst_ids=("ZK-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="雙檔開倉｜大魚：唐奇安突破(20) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=6,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="WIF",
        name="dogwifhat (擴充低波蓄力)",
        requested_inst_id="WIF-USDT-SWAP",
        candidate_inst_ids=("WIF-USDT-SWAP",),
        strategy="C_VolSqueeze",
        strategy_label="雙檔開倉｜大魚：低波布林蓄力(60Q25) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="ENA",
        name="Ethena (擴充唐奇安突破)",
        requested_inst_id="ENA-USDT-SWAP",
        candidate_inst_ids=("ENA-USDT-SWAP",),
        strategy="A_Donchian",
        strategy_label="雙檔開倉｜大魚：唐奇安突破(20) · 震盪：布林外軌深回踩高空低接｜大局因果前瞻解鎖+費率濾網",
        use_macro_filter=True,
        use_funding_filter=True,
        is_gold=False,
        watch_only=False,
        price_decimals=4,
        chop_strategy="D_BB_TrendPB",
        use_macro_chain_unlock=True,
    ),
]

# Clear liquidity tier & strategy role labels shown on each Expansion card (verified via OKX L2 depth & OI)
EXPANSION_COIN_META: Dict[str, Dict[str, str]] = {
    "DOGE": {"tier": "大深度藍籌",     "tier_cls": "badge-blue",  "note": "迷因藍籌 · 主力同規雙檔"},
    "XRP":  {"tier": "已淘汰封存",     "tier_cls": "badge-slate", "note": "OOS PF 1.03 · 已由 DOGE 接棒"},
    "ZEC":  {"tier": "大深度低相關",   "tier_cls": "badge-blue",  "note": "相關性 0.46 · 主力同規雙檔"},
    "NEAR": {"tier": "大深度主流",     "tier_cls": "badge-blue",  "note": "全視窗全勝 · 主力同規雙檔"},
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
        "name": "現行主帳本｜大局因果鏈前瞻",
        "desc": "現行主帳本：GOLD / SOL / ETH 雙檔開倉 ＋ 5環大局因果鏈前瞻解鎖 ＋ 幣圈＋黃金主跌末段地板保護（黃金底部超賣快多＋反彈高空＋0.48R收割）",
        "risk_pct": 0.02,
        "slots": [("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH")],
        "tag": "⭐ 現行主帳本",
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
        "desc": "現行 3 幣趨勢 + DOGE(蓄力) + ZEC(回踩) + NEAR(蓄力)（單筆 1.5%）",
        "risk_pct": 0.015,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
        ],
        "tag": "6 幣控回撤",
    },
    {
        "code": "H",
        "name": "方案 H｜6 幣進階擴充",
        "desc": "現行 3 幣趨勢 + DOGE(蓄力) + ZEC(回踩) + NEAR(蓄力)（單筆 2.0%）",
        "risk_pct": 0.02,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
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
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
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
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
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
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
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
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"),
            ("EXPANSION", "STRK"), ("EXPANSION", "AERO"), ("EXPANSION", "ZK"),
            ("EXPANSION", "WIF"), ("EXPANSION", "ENA"),
        ],
        "tag": "全池實盤對照",
    },
    {
        "code": "M",
        "name": "方案 M｜幣股金全天候核心",
        "desc": "現行 3 主力(黃金/SOL/ETH) + 幣安美股 4 王牌現貨(輝達/美光/特斯拉/那指QQQ，單筆 1.5%)",
        "risk_pct": 0.015,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("BSTOCKS", "NVDAB"), ("BSTOCKS", "MUB"), ("BSTOCKS", "TSLAB"), ("BSTOCKS", "QQQB"),
        ],
        "tag": "⭐ 幣股雙棲首選",
    },
    {
        "code": "N",
        "name": "方案 N｜跨市場全明星旗艦",
        "desc": "大深度 7 幣核心 + 幣安美股 6 檔科技與指數現貨（橫跨幣圈・黃金・美股，單筆 1.0%）",
        "risk_pct": 0.010,
        "slots": [
            ("TREND", "GOLD"), ("TREND", "SOL"), ("TREND", "ETH"),
            ("EXPANSION", "DOGE"), ("EXPANSION", "ZEC"), ("EXPANSION", "NEAR"), ("EXPANSION", "STRK"),
            ("BSTOCKS", "NVDAB"), ("BSTOCKS", "MUB"), ("BSTOCKS", "TSLAB"),
            ("BSTOCKS", "GOOGLB"), ("BSTOCKS", "AMDB"), ("BSTOCKS", "QQQB"),
        ],
        "tag": "全資產終極分散",
    },
    {
        "code": "O",
        "name": "方案 O｜高低點深度回踩戰隊",
        "desc": "GOLD EMA50深回踩 + SOL 布林外軌深回踩 + ETH EMA50深回踩（不追突破・專抓波段高空低接）",
        "risk_pct": 0.02,
        "slots": [("DEEP_PB", "GOLD"), ("DEEP_PB", "SOL"), ("DEEP_PB", "ETH")],
        "tag": "🎯 波段高低點影子池",
    },
    {
        "code": "P",
        "name": "方案 P｜純滯後總經對照組（原版方案A）",
        "desc": "不含5環大局因果鏈前瞻解鎖的純滯後總經版本，供與現行主帳本同 2% 風險盲測對照",
        "risk_pct": 0.02,
        "slots": [("LEAD_INFLECT", "GOLD"), ("LEAD_INFLECT", "SOL"), ("LEAD_INFLECT", "ETH")],
        "tag": "📊 原版對照池",
    },
]


def format_slot_plan_tag(sleeve_tag: str, symbol: str) -> str:
    """Map a (sleeve_tag, symbol) slot back to its exact Arena plan code badge(s)."""
    st = (sleeve_tag or "").strip().upper()
    sym = (symbol or "").strip().upper()
    if st == "TREND":
        return "方案A(主帳本)"
    codes: List[str] = []
    for pcfg in ARENA_PORTFOLIOS:
        if (st, sym) in pcfg.get("slots", []):
            code = str(pcfg.get("code", "")).strip()
            if code and code not in codes:
                codes.append(code)
    if not codes:
        return f"方案({st or '未知'})"
    # Compress contiguous alphabetical runs of length >= 3 (e.g. G,H,I,J,K,L,N -> G~L/N)
    codes.sort()
    parts: List[str] = []
    i = 0
    while i < len(codes):
        j = i
        while (
            j + 1 < len(codes)
            and len(codes[j]) == 1
            and len(codes[j + 1]) == 1
            and ord(codes[j + 1]) == ord(codes[j]) + 1
        ):
            j += 1
        if j - i + 1 >= 3:
            parts.append(f"{codes[i]}~{codes[j]}")
        else:
            parts.extend(codes[i : j + 1])
        i = j + 1
    return "方案" + "/".join(parts)


# Binance Spot Tokenized US Equities & Index ETF Sleeve (parallel ledger: docs/bstocks_signals.csv)
# Selected via 2-Year US Equity 4H IS/OOS + 6-Month Live Binance Spot bStocks Cross-Validation (Spot LONG_ONLY, 1.0x cash, 0.10% fee)
BSTOCKS_ASSETS: List[AssetConfig] = [
    AssetConfig(
        symbol="NVDAB",
        name="輝達 NVIDIA (幣安美股現貨)",
        requested_inst_id="NVDABUSDT",
        candidate_inst_ids=("NVDABUSDT",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖+財報防跳空",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="NVDA",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="MUB",
        name="美光科技 Micron (幣安美股現貨)",
        requested_inst_id="MUBUSDT",
        candidate_inst_ids=("MUBUSDT",),
        strategy="C_VolSqueeze",
        strategy_label="平日低波布林蓄力｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖+財報防跳空",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="MU",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="TSLAB",
        name="特斯拉 Tesla (幣安美股現貨)",
        requested_inst_id="TSLABUSDT",
        candidate_inst_ids=("TSLABUSDT",),
        strategy="B_RightPullback",
        strategy_label="右側 EMA21 回踩｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖+財報防跳空",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="TSLA",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="GOOGLB",
        name="Google Alphabet (幣安美股現貨)",
        requested_inst_id="GOOGLBUSDT",
        candidate_inst_ids=("GOOGLBUSDT",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖+財報防跳空",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="GOOGL",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="AMDB",
        name="超微半導體 AMD (幣安美股現貨)",
        requested_inst_id="AMDBUSDT",
        candidate_inst_ids=("AMDBUSDT",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖+財報防跳空",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="AMD",
        use_macro_chain_unlock=True,
    ),
    AssetConfig(
        symbol="QQQB",
        name="那斯達克 100 ETF (幣安美股現貨)",
        requested_inst_id="QQQBUSDT",
        candidate_inst_ids=("QQQBUSDT",),
        strategy="A_Donchian",
        strategy_label="唐奇安突破(20)｜震盪期空手不接刀｜現貨僅做多 1x｜大局因果解鎖",
        use_macro_filter=True,
        use_funding_filter=False,
        is_gold=False,
        watch_only=False,
        price_decimals=2,
        venue="BINANCE_SPOT",
        long_only=True,
        fee_rate=qx.SPOT_FEE,
        asset_max_leverage=qx.SPOT_MAX_LEVERAGE,
        underlying_ticker="",
        use_macro_chain_unlock=True,
    ),
]

BSTOCKS_META: Dict[str, Dict[str, str]] = {
    "NVDAB":  {"name_zh": "輝達 NVIDIA",      "tier": "⭐ AI 算力霸主",   "tier_cls": "badge-green", "note": "幣安 bStocks 成交王 · 點差 0.8bp · BTC相關 0.38"},
    "MUB":    {"name_zh": "美光 Micron",      "tier": "⭐ 記憶體強趨勢", "tier_cls": "badge-green", "note": "2年美股盲測 PF 3.89 · 點差 0.9bp · BTC相關 0.34"},
    "TSLAB":  {"name_zh": "特斯拉 Tesla",     "tier": "⭐ 雙視窗全勝",   "tier_cls": "badge-blue",  "note": "美股2年+幣安實盤雙盲測皆勝 · 高彈性趨勢"},
    "GOOGLB": {"name_zh": "Google Alphabet", "tier": "低相關科技巨頭",  "tier_cls": "badge-blue",  "note": "點差僅 0.3bp · BTC相關性僅 0.29 極佳分散"},
    "AMDB":   {"name_zh": "超微 AMD",         "tier": "雙視窗全勝晶片",  "tier_cls": "badge-blue",  "note": "美股2年+幣安實盤雙盲測皆正報酬 · 點差 0.7bp"},
    "QQQB":   {"name_zh": "那斯達克 100 ETF", "tier": "美股大盤基準",    "tier_cls": "badge-cyan",  "note": "一籃子百大科技股無個股暴雷風險 · 點差 0.6bp"},
}


@dataclass
class MacroEvent:
    title: str
    event_utc: datetime
    impact: str
    forecast: str = ""
    previous: str = ""
    actual: str = ""
    title_zh: str = ""
    verdict_zh: str = ""
    source: str = "TradingView + ForexFactory"

    @property
    def display_title(self) -> str:
        return self.title_zh or self.title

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
    calendar_items: List[qx.CalendarItem] = field(default_factory=list)
    active_earnings_blackouts: Dict[str, qx.CalendarItem] = field(default_factory=dict)
    next_watch_event: Optional[MacroEvent] = None
    latest_released_event: Optional[MacroEvent] = None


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
    venue: str = "OKX_SWAP"
    spread_bps: Optional[float] = None
    next_earnings_str: str = ""
    tp1_price: Optional[float] = None
    tp2_price: Optional[float] = None
    tp1_pct: int = 0
    tp1_hit: bool = False
    partial_pnl_usd: float = 0.0
    sl_stage: str = "2.5x ATR 吊燈"
    exit_gear_mode: str = "BIG_FISH"
    chop_fast_tp_price: Optional[float] = None
    chop_bal_tp_price: Optional[float] = None
    tactical_hint_zh: str = ""
    active_entry_gear_zh: str = ""
    range_hint_zh: str = ""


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
    """
    Fetch full-month multi-source Chinese Economic + Stock Earnings + Derivatives Calendar,
    and derive USD High-Impact Event Blackout (-2h to +1h) & Stock Earnings Blackouts (-12h to +4h).
    """
    earnings_items, active_earn_bo = qx.fetch_stock_earnings_items(now_utc)
    cal_items = qx.fetch_full_chinese_calendar(
        session=session,
        now_utc=now_utc,
        high_risk_pattern=HIGH_RISK_EVENT_PATTERN,
        fallback_events=FALLBACK_USD_EVENTS,
        stock_earnings_items=earnings_items,
    )

    has_live_tv = any(it.event_id.startswith("TV_") for it in cal_items)
    has_live_ff = any(it.event_id.startswith("FF_") for it in cal_items)
    if has_live_tv and has_live_ff:
        source_used = "TradingView + ForexFactory + 美股財報即時日曆"
    elif has_live_tv:
        source_used = "TradingView + 美股財報即時日曆"
    elif has_live_ff:
        source_used = "ForexFactory + 美股財報即時日曆"
    else:
        source_used = "內建保底日曆 + 美股財報日曆"

    events: List[MacroEvent] = []
    watch_events: List[MacroEvent] = []
    for it in cal_items:
        is_important_fed = it.category == "fed" and it.importance >= 2
        if it.category in ("macro", "fed") and (it.triggers_blackout or is_important_fed):
            mev = MacroEvent(
                title=it.title_en,
                title_zh=it.title_zh,
                event_utc=it.event_utc,
                impact="重磅鎖倉" if it.triggers_blackout else ("聯準會重磅談話" if it.category == "fed" else "重要觀察"),
                forecast=it.forecast_str,
                previous=it.previous_str,
                actual=it.actual_str,
                verdict_zh=it.verdict_zh,
                source=source_used,
            )
            watch_events.append(mev)
            if it.triggers_blackout:
                events.append(mev)
    events.sort(key=lambda e: e.event_utc)
    watch_events.sort(key=lambda e: e.event_utc)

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
    for ev in watch_events:
        if now_utc - after_delta <= ev.event_utc <= horizon_72h:
            upcoming_72h.append(ev)
        if ev.event_utc >= now_utc - timedelta(hours=6):
            upcoming_week.append(ev)

    future_events = [e for e in events if e.event_utc >= now_utc]
    next_event = future_events[0] if future_events else None
    future_watch = [e for e in watch_events if e.event_utc >= now_utc]
    next_watch_event = future_watch[0] if future_watch else next_event
    recent_released = [
        e for e in watch_events
        if (now_utc - timedelta(hours=36)) <= e.event_utc <= now_utc
    ]
    latest_released_event = recent_released[-1] if recent_released else None

    if active_event:
        logger.warning(
            "EVENT BLACKOUT ACTIVE: %s @ %s (~%dm to unlock)",
            active_event.display_title, active_event.event_tw_str, minutes_to_unlock or 0
        )
    else:
        nxt_log = next_watch_event or next_event
        logger.info(
            "Event Blackout: CLEAR (%s) | Calendar items: %d | Next 72h red-flags/Fed: %d | Next: %s",
            source_used,
            len(cal_items),
            len(upcoming_72h),
            f"{nxt_log.display_title} ({nxt_log.impact}) @ {nxt_log.event_tw_str}" if nxt_log else "None",
        )

    return BlackoutStatus(
        is_blackout=active_event is not None,
        source=source_used,
        active_event=active_event,
        minutes_to_unlock=minutes_to_unlock,
        next_event=next_event,
        upcoming_72h_events=upcoming_72h[:8],
        upcoming_week_events=upcoming_week[:16],
        calendar_items=cal_items,
        active_earnings_blackouts=active_earn_bo,
        next_watch_event=next_watch_event,
        latest_released_event=latest_released_event,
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
        def _raw_okx_fetch(limit_bars: int) -> pd.DataFrame:
            rows_by_ts: Dict[int, List[str]] = {}
            after: Optional[str] = None
            max_pages = max(2, int(math.ceil(limit_bars / 100.0)) + 2)
            max_pages = min(30, max_pages)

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

                if len(rows_by_ts) >= limit_bars:
                    break
                if oldest_ts is None or str(oldest_ts) == after:
                    break
                after = str(oldest_ts)
                time.sleep(0.06)

            sorted_ts = sorted(rows_by_ts.keys())
            if len(sorted_ts) > limit_bars:
                sorted_ts = sorted_ts[-limit_bars:]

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

        return qx.load_or_fetch_cached_4h(f"OKX_{inst_id}", target_bars, _raw_okx_fetch)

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

    def fetch_recent_funding_history(
        self, inst_id: str, limit: int = 100, min_ts_ms: Optional[int] = None
    ) -> List[Tuple[int, float]]:
        """
        Fetch realized funding settlements [(ts_ms, realized_rate), ...] sorted ascending.
        Paginates backward up to 8 pages (800 settlements = 33+ days even on 1H-funding swaps)
        when `min_ts_ms` is provided so multi-week open positions never truncate early funding!
        """
        if not inst_id.endswith("-SWAP"):
            return []
        out: Dict[int, float] = {}
        after_cursor: Optional[str] = None
        max_pages = 8 if min_ts_ms is not None else 1
        try:
            for _ in range(max_pages):
                params: Dict[str, str] = {"instId": inst_id, "limit": str(min(100, limit))}
                if after_cursor is not None:
                    params["after"] = after_cursor
                payload = self._get("/api/v5/public/funding-rate-history", params)
                if payload.get("code") != "0" or not payload.get("data"):
                    break
                oldest_ts: Optional[int] = None
                for item in payload["data"]:
                    ts_s = item.get("fundingTime")
                    rv = item.get("realizedRate")
                    if rv in (None, ""):
                        rv = item.get("fundingRate")
                    if ts_s not in (None, "") and rv not in (None, ""):
                        t_int = int(ts_s)
                        out[t_int] = float(rv)
                        if oldest_ts is None or t_int < oldest_ts:
                            oldest_ts = t_int
                if min_ts_ms is None or oldest_ts is None or oldest_ts <= min_ts_ms or str(oldest_ts) == after_cursor:
                    break
                after_cursor = str(oldest_ts)
                time.sleep(0.05)
            return sorted(out.items(), key=lambda x: x[0])
        except Exception as exc:
            logger.warning("Funding history unavailable for %s: %s", inst_id, exc)
            return sorted(out.items(), key=lambda x: x[0])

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

# Module-level spatiotemporal gear & Gold macro maps (set once per run in main(); None => v2.1 defaults)
_RADAR_GEAR_DAILY: Optional[pd.DataFrame] = None
_GOLD_RADAR_DAILY: Optional[pd.DataFrame] = None
_RADAR_OVERRIDE: str = "AUTO"
_GOLD_RADAR_OVERRIDE: str = "AUTO"


def set_spatiotemporal_gear_map(radar: Optional["qx.SpatiotemporalRadarSnapshot"]) -> None:
    """Register lagged daily big-fish flags (auto, used for backtests) and the live override mode."""
    global _RADAR_GEAR_DAILY, _RADAR_OVERRIDE
    if radar is None:
        _RADAR_GEAR_DAILY = None
        _RADAR_OVERRIDE = "AUTO"
        return
    keep_cols = ["big_fish_long_lag1", "big_fish_short_lag1"]
    rename_cols = ["big_fish_long", "big_fish_short"]
    for src_c, dst_c in (
        ("lead_inflect_score_lag1", "lead_inflect_score"),
        ("lead_bull_inflect_lag1", "lead_bull_inflect"),
        ("lead_bear_inflect_lag1", "lead_bear_inflect"),
        ("chain_top_short_lag1", "chain_top_short"),
        ("chain_bot_long_lag1", "chain_bot_long"),
        ("chain_late_bear_lag1", "chain_late_bear"),
        ("pos120", "btc_pos120"),
    ):
        if src_c in radar.daily_df.columns:
            keep_cols.append(src_c)
            rename_cols.append(dst_c)
    g = radar.daily_df[keep_cols].copy()
    g.columns = rename_cols
    g.index = pd.to_datetime(g.index).astype("datetime64[ns]")
    g.index.name = "bar_ny_date"
    _RADAR_GEAR_DAILY = g.reset_index().sort_values("bar_ny_date")
    _RADAR_OVERRIDE = radar.override_mode


def set_gold_macro_radar_map(gold_radar: Optional["qx.GoldMacroRadarSnapshot"]) -> None:
    """Register decoupled Gold Dual-Channel Macro & independent Big-Fish Switch daily map (strict shift(1))."""
    global _GOLD_RADAR_DAILY, _GOLD_RADAR_OVERRIDE
    if gold_radar is None:
        _GOLD_RADAR_DAILY = None
        _GOLD_RADAR_OVERRIDE = "AUTO"
        return
    gdf = gold_radar.daily_df[[
        "gold_macro_score_lag1",
        "gold_macro_regime_lag1",
        "gold_short_harvest_lag1",
        "gold_priced_top_lag1",
    ]].copy()
    gdf["gold_bf_long"] = (
        gold_radar.daily_df["gold_bf_long_lag1"].fillna(True).astype(bool)
        if "gold_bf_long_lag1" in gold_radar.daily_df.columns
        else ~gdf["gold_priced_top_lag1"].astype(bool)
    )
    gdf["gold_bf_short"] = (
        gold_radar.daily_df["gold_bf_short_lag1"].fillna(False).astype(bool)
        if "gold_bf_short_lag1" in gold_radar.daily_df.columns
        else ~gdf["gold_short_harvest_lag1"].astype(bool)
    )
    gdf["gold_floor_guard_lag1"] = (
        gold_radar.daily_df["gold_floor_guard_lag1"].fillna(False).astype(bool)
        if "gold_floor_guard_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf["gold_yield_surge_brake_lag1"] = (
        gold_radar.daily_df["gold_yield_surge_brake_lag1"].fillna(False).astype(bool)
        if "gold_yield_surge_brake_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf["gold_high_tight_cap_lag1"] = (
        gold_radar.daily_df["gold_high_tight_cap_lag1"].fillna(False).astype(bool)
        if "gold_high_tight_cap_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf["gold_pos120_lag1"] = (
        pd.to_numeric(gold_radar.daily_df["gold_pos120_lag1"], errors="coerce").fillna(0.5)
        if "gold_pos120_lag1" in gold_radar.daily_df.columns
        else 0.5
    )
    gdf["gold_chain_top_short_lag1"] = (
        gold_radar.daily_df["gold_chain_top_short_lag1"].fillna(False).astype(bool)
        if "gold_chain_top_short_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf["gold_chain_bot_long_lag1"] = (
        gold_radar.daily_df["gold_chain_bot_long_lag1"].fillna(False).astype(bool)
        if "gold_chain_bot_long_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf["gold_priced_top_lag1"] = (
        gold_radar.daily_df["gold_priced_top_lag1"].fillna(False).astype(bool)
        if "gold_priced_top_lag1" in gold_radar.daily_df.columns
        else False
    )
    gdf = gdf[[
        "gold_macro_score_lag1",
        "gold_macro_regime_lag1",
        "gold_bf_long",
        "gold_bf_short",
        "gold_floor_guard_lag1",
        "gold_yield_surge_brake_lag1",
        "gold_high_tight_cap_lag1",
        "gold_pos120_lag1",
        "gold_chain_top_short_lag1",
        "gold_chain_bot_long_lag1",
        "gold_priced_top_lag1",
    ]]
    gdf.index = pd.to_datetime(gdf.index).astype("datetime64[ns]")
    gdf.index.name = "bar_ny_date"
    _GOLD_RADAR_DAILY = gdf.reset_index().sort_values("bar_ny_date")
    _GOLD_RADAR_OVERRIDE = getattr(gold_radar, "override_mode", "AUTO")


def _attach_gear_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if _RADAR_GEAR_DAILY is None or "bar_ny_date" not in out.columns:
        out["big_fish_long"] = True
        out["big_fish_short"] = True
        out["lead_inflect_score"] = 0.0
        out["lead_bull_inflect"] = False
        out["lead_bear_inflect"] = False
        out["chain_top_short"] = False
        out["chain_bot_long"] = False
        out["chain_late_bear"] = False
        out["btc_pos120"] = 0.5
    else:
        li_cols = (
            "big_fish_long", "big_fish_short",
            "lead_inflect_score", "lead_bull_inflect", "lead_bear_inflect",
            "chain_top_short", "chain_bot_long", "chain_late_bear", "btc_pos120",
        )
        base = out.drop(columns=[c for c in li_cols if c in out.columns])
        out = pd.merge_asof(
            base.sort_values("bar_ny_date"), _RADAR_GEAR_DAILY, on="bar_ny_date", direction="backward"
        ).sort_values("ts_ms").reset_index(drop=True)
        out["big_fish_long"] = out["big_fish_long"].fillna(False).astype(bool)
        out["big_fish_short"] = out["big_fish_short"].fillna(False).astype(bool)
        if "lead_inflect_score" not in out.columns:
            out["lead_inflect_score"] = 0.0
        else:
            out["lead_inflect_score"] = pd.to_numeric(out["lead_inflect_score"], errors="coerce").fillna(0.0)
        if "btc_pos120" not in out.columns:
            out["btc_pos120"] = 0.5
        else:
            out["btc_pos120"] = pd.to_numeric(out["btc_pos120"], errors="coerce").fillna(0.5)
        for bcol in ("lead_bull_inflect", "lead_bear_inflect", "chain_top_short", "chain_bot_long", "chain_late_bear"):
            if bcol not in out.columns:
                out[bcol] = False
            else:
                out[bcol] = out[bcol].fillna(False).astype(bool)

    if _GOLD_RADAR_DAILY is None or "bar_ny_date" not in out.columns:
        out["gold_macro_score_lag1"] = out.get("macro_score_lag1", 0.0)
        out["gold_macro_regime_lag1"] = "GOLD_NEUTRAL"
        out["gold_bf_long"] = True
        out["gold_bf_short"] = False
        out["gold_floor_guard_lag1"] = False
        out["gold_yield_surge_brake_lag1"] = False
        out["gold_high_tight_cap_lag1"] = False
        out["gold_pos120_lag1"] = 0.5
        out["gold_chain_top_short_lag1"] = False
        out["gold_chain_bot_long_lag1"] = False
        out["gold_priced_top_lag1"] = False
    else:
        g_cols = (
            "gold_macro_score_lag1",
            "gold_macro_regime_lag1",
            "gold_bf_long",
            "gold_bf_short",
            "gold_floor_guard_lag1",
            "gold_yield_surge_brake_lag1",
            "gold_high_tight_cap_lag1",
            "gold_pos120_lag1",
            "gold_chain_top_short_lag1",
            "gold_chain_bot_long_lag1",
            "gold_priced_top_lag1",
        )
        base_g = out.drop(columns=[c for c in g_cols if c in out.columns])
        out = pd.merge_asof(
            base_g.sort_values("bar_ny_date"), _GOLD_RADAR_DAILY, on="bar_ny_date", direction="backward"
        ).sort_values("ts_ms").reset_index(drop=True)
        out["gold_macro_score_lag1"] = out["gold_macro_score_lag1"].fillna(0.0)
        out["gold_macro_regime_lag1"] = out["gold_macro_regime_lag1"].fillna("GOLD_NEUTRAL")
        out["gold_bf_long"] = out["gold_bf_long"].fillna(True).astype(bool)
        out["gold_bf_short"] = out["gold_bf_short"].fillna(False).astype(bool)
        out["gold_floor_guard_lag1"] = out["gold_floor_guard_lag1"].fillna(False).astype(bool)
        out["gold_yield_surge_brake_lag1"] = out["gold_yield_surge_brake_lag1"].fillna(False).astype(bool)
        out["gold_high_tight_cap_lag1"] = out["gold_high_tight_cap_lag1"].fillna(False).astype(bool)
        out["gold_pos120_lag1"] = pd.to_numeric(out["gold_pos120_lag1"], errors="coerce").fillna(0.5)
        out["gold_chain_top_short_lag1"] = out["gold_chain_top_short_lag1"].fillna(False).astype(bool)
        out["gold_chain_bot_long_lag1"] = out["gold_chain_bot_long_lag1"].fillna(False).astype(bool)
        out["gold_priced_top_lag1"] = out["gold_priced_top_lag1"].fillna(False).astype(bool)
    return out


def active_radar_override(is_gold: bool = False) -> str:
    """Return active manual override (Gold uses GOLD_EXIT_GEAR_OVERRIDE; Crypto uses EXIT_GEAR_OVERRIDE)."""
    return _GOLD_RADAR_OVERRIDE if is_gold else _RADAR_OVERRIDE


def live_big_fish(direction: int, bf_long: bool, bf_short: bool, is_gold: bool = False) -> bool:
    """Resolve gear for LIVE decisions (manual override wins over the asset's own auto radar)."""
    ov = active_radar_override(is_gold)
    if ov == "CHOP_HARVEST":
        return False
    if ov == "BIG_FISH":
        return True
    if ov == "BIG_FISH_LONG":
        return direction == 1
    if ov == "BIG_FISH_SHORT":
        return direction == -1
    return bool(bf_long if direction == 1 else bf_short)


def chop_gear_applies(is_gold: bool, venue: str) -> bool:
    _ = (is_gold, venue)
    return True


def chop_stall_harvest_hit(
    direction: int,
    entry_price: float,
    stop_dist: float,
    ext_price: float,
    c_i: float,
    stall_bars: int,
    is_gold: bool = False,
) -> bool:
    """Stall-in-profit auto-harvest: Crypto (6 bars >= +0.60R) | Gold tactical short/chop (4 bars >= +0.42R)."""
    if stop_dist <= 0:
        return False
    pr = ((ext_price - entry_price) if direction == 1 else (entry_price - ext_price)) / stop_dist
    cr = ((c_i - entry_price) if direction == 1 else (entry_price - c_i)) / stop_dist
    if is_gold:
        return (
            (GOLD_TACTICAL_STALL_MIN_R <= pr < GOLD_TACTICAL_STALL_MAX_R)
            and stall_bars >= GOLD_TACTICAL_STALL_BARS
            and cr >= GOLD_TACTICAL_STALL_MIN_CLOSE_R
        )
    return (CHOP_STALL_MIN_R <= pr < CHOP_STALL_MAX_R) and stall_bars >= CHOP_STALL_BARS and cr >= CHOP_STALL_MIN_CLOSE_R


def compute_chop_quick_tp(direction: int, entry_price: float, initial_sl: float, r_mult: float = CHOP_QUICK_TP_R) -> Optional[float]:
    stop_dist = abs(entry_price - initial_sl)
    if entry_price <= 0 or stop_dist <= 0:
        return None
    pct_1r = stop_dist / entry_price
    return entry_price * (1.0 + r_mult * pct_1r) if direction == 1 else entry_price / (1.0 + r_mult * pct_1r)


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

    # Wilder ADX(14)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0.0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0.0), down_move, 0.0), index=df.index)
    atr_nz = df["atr14"].replace(0.0, np.nan)
    plus_di = 100.0 * plus_dm.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean() / atr_nz
    minus_di = 100.0 * minus_dm.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean() / atr_nz
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    df["adx14"] = dx.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean().fillna(0.0)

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
    df["prev_bb_l20"] = df["bb_l20"].shift(1)
    df["prev_bb_u20"] = df["bb_u20"].shift(1)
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
    df = _attach_gear_columns(df)
    df["bear_floor_bounce_long"] = compute_bear_floor_bounce_mask(df)
    return df


def compute_strategy_signals(
    df: pd.DataFrame,
    strategy: str,
    long_only: bool = False,
    block_weekend: bool = False,
) -> np.ndarray:
    """
    Vectorized confirmed-bar signal array: +1 (LONG), -1 (SHORT), 0 (WAIT).
    Zero look-ahead: signal at bar i close executes on bar i+1 Open.
    When `long_only=True` (e.g. Binance Spot bStocks), short triggers are suppressed to 0.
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
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        dc_h = df["dc_high20"].to_numpy()
        dc_l = df["dc_low20"].to_numpy()
        rng = np.maximum(high - low, 1e-9)
        cloc_l = (close - low) / rng
        cloc_s = (high - close) / rng
        sig[(close > dc_h) & (close > ema100) & (cloc_l >= DONCHIAN_MIN_CLOSE_LOC)] = 1
        sig[(close < dc_l) & (close < ema100) & (cloc_s >= DONCHIAN_MIN_CLOSE_LOC)] = -1

    elif strategy == "B_RightPullback":
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        p_low = df["prev_low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        p_close = df["prev_close"].to_numpy()
        p_ema21 = df["prev_ema21"].to_numpy()
        p_ema50 = df["prev_ema50"].to_numpy()
        ema50_p3 = df["ema50_prev3"].to_numpy()
        rng = np.maximum(high - low, 1e-9)
        cloc_l = (close - low) / rng
        cloc_s = (high - close) / rng
        vol_r = (
            pd.to_numeric(df["vol_ratio"], errors="coerce").fillna(1.0).to_numpy()
            if "vol_ratio" in df.columns
            else np.ones(n, dtype=float)
        )

        long_cond = (
            (ema21 > ema50)
            & (ema50 >= ema50_p3)
            & (p_low <= p_ema21 * 1.002)
            & (p_low > p_ema50 * 0.995)
            & (close > ema21)
            & (close > open_)
            & (close > p_close)
            & (vol_r >= RIGHT_PB_MIN_VOL_RATIO)
            & (cloc_l >= RIGHT_PB_MIN_CLOSE_LOC)
        )
        short_cond = (
            (ema21 < ema50)
            & (ema50 <= ema50_p3)
            & (p_high >= p_ema21 * 0.998)
            & (p_high < p_ema50 * 1.005)
            & (close < ema21)
            & (close < open_)
            & (close < p_close)
            & (vol_r >= RIGHT_PB_MIN_VOL_RATIO)
            & (cloc_s >= RIGHT_PB_MIN_CLOSE_LOC)
        )
        sig[long_cond] = 1
        sig[short_cond] = -1

    elif strategy == "C_VolSqueeze":
        pbw = df["prev_bb_width"].to_numpy()
        q25 = df["bb_width_q25_prev"].to_numpy()
        bu = df["bb_u20"].to_numpy()
        bl = df["bb_l20"].to_numpy()
        sq = pbw <= q25
        if "is_gold_dead_weekend" in df.columns:
            # Apply Gold COMEX position-quality & wall-room guards to the Gold VolSqueeze sleeve too
            high = df["high"].to_numpy()
            low = df["low"].to_numpy()
            atr = np.maximum(df["atr14"].to_numpy(), 1e-9)
            rsi = df["rsi14"].to_numpy()
            adx = df["adx14"].to_numpy() if "adx14" in df.columns else np.full(n, 25.0, dtype=float)
            dc_h = df["dc_high20"].to_numpy()
            dc_l = df["dc_low20"].to_numpy()
            dead = df["is_gold_dead_weekend"].to_numpy()
            ext_atr = np.abs(close - ema21) / atr
            room_l = (dc_h - close) / atr
            room_s = (close - dc_l) / atr
            cloc_l = (close - low) / np.maximum(high - low, 1e-9)
            cloc_s = (high - close) / np.maximum(high - low, 1e-9)
            sq_l = (
                (~dead)
                & sq
                & (close > bu)
                & (close > ema100)
                & (ema21 >= ema50 * 0.999)
                & ((close > dc_h) | (ext_atr <= GOLD_SQ_TIGHT_LAUNCH_ATR) | (room_l >= GOLD_SQ_MIN_WALL_ROOM_ATR))
                & (ext_atr <= GOLD_ENTRY_MAX_EXT_ATR)
                & (rsi <= GOLD_ENTRY_MAX_RSI_LONG)
                & (cloc_l >= GOLD_ENTRY_MIN_CLOSE_LOC)
            )
            sq_s = (
                (~dead)
                & sq
                & (close < bl)
                & (close < ema100)
                & (ema21 <= ema50 * 1.001)
                & ((close < dc_l) | (ext_atr <= GOLD_SQ_TIGHT_LAUNCH_ATR) | (room_s >= GOLD_SQ_MIN_WALL_ROOM_ATR))
                & (ext_atr <= GOLD_ENTRY_MAX_EXT_ATR)
                & (rsi >= GOLD_ENTRY_MIN_RSI_SHORT)
                & (cloc_s >= GOLD_ENTRY_MIN_CLOSE_LOC)
                & (adx >= GOLD_ENTRY_MIN_ADX)
            )
            sig[sq_l] = 1
            sig[sq_s] = -1
        else:
            sig[sq & (close > bu) & (close > ema100)] = 1
            sig[sq & (close < bl) & (close < ema100)] = -1

    elif strategy == "H_DC20_SQZ":
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        atr = np.maximum(df["atr14"].to_numpy(), 1e-9)
        rsi = df["rsi14"].to_numpy()
        adx = df["adx14"].to_numpy() if "adx14" in df.columns else np.full(n, 25.0, dtype=float)
        dc_h = df["dc_high20"].to_numpy()
        dc_l = df["dc_low20"].to_numpy()
        pbw = df["prev_bb_width"].to_numpy()
        q25 = df["bb_width_q25_prev"].to_numpy()
        bu = df["bb_u20"].to_numpy()
        bl = df["bb_l20"].to_numpy()
        sq = pbw <= q25
        dead = (
            df["is_gold_dead_weekend"].to_numpy()
            if "is_gold_dead_weekend" in df.columns
            else np.zeros(n, dtype=bool)
        )

        ext_atr = np.abs(close - ema21) / atr
        ext100_atr = np.abs(close - ema100) / atr
        room_dc_l = (dc_h - close) / atr
        room_dc_s = (close - dc_l) / atr
        close_loc_l = (close - low) / np.maximum(high - low, 1e-9)
        close_loc_s = (high - close) / np.maximum(high - low, 1e-9)

        # 1) COMEX-active 20-bar Donchian breakout (EMA21/50 aligned, or squeezed, or >=1.2 ATR EMA100 clearance)
        long_dc = (close > dc_h) & (close > ema100) & ((ema21 >= ema50) | sq | (ext100_atr >= GOLD_DC_COUNTER_EMA_CLEAR_ATR))
        short_dc = (close < dc_l) & (close < ema100) & ((ema21 <= ema50) | sq | (ext100_atr >= GOLD_DC_COUNTER_EMA_CLEAR_ATR))

        # 2) COMEX-active Low-Volatility Squeeze breakout (EMA21/50 aligned + open room before unbroken DC20 wall)
        long_sq = (
            sq
            & (close > bu)
            & (close > ema100)
            & (ema21 >= ema50 * 0.999)
            & ((close > dc_h) | (ext_atr <= GOLD_SQ_TIGHT_LAUNCH_ATR) | (room_dc_l >= GOLD_SQ_MIN_WALL_ROOM_ATR))
        )
        short_sq = (
            sq
            & (close < bl)
            & (close < ema100)
            & (ema21 <= ema50 * 1.001)
            & ((close < dc_l) | (ext_atr <= GOLD_SQ_TIGHT_LAUNCH_ATR) | (room_dc_s >= GOLD_SQ_MIN_WALL_ROOM_ATR))
        )

        # 3) Entry-Exit Climax Consistency (<2.85 ATR vs 3.0 ATR TP1 overheat zone, RSI 30..74), ADX >= 15 & Close Quality (>=0.50)
        long_clean = (
            (~dead)
            & (long_dc | long_sq)
            & (ext_atr <= GOLD_ENTRY_MAX_EXT_ATR)
            & (rsi <= GOLD_ENTRY_MAX_RSI_LONG)
            & (close_loc_l >= GOLD_ENTRY_MIN_CLOSE_LOC)
            & (adx >= GOLD_ENTRY_MIN_ADX)
        )
        short_clean = (
            (~dead)
            & (short_dc | short_sq)
            & (ext_atr <= GOLD_ENTRY_MAX_EXT_ATR)
            & (rsi >= GOLD_ENTRY_MIN_RSI_SHORT)
            & (close_loc_s >= GOLD_ENTRY_MIN_CLOSE_LOC)
            & (adx >= GOLD_ENTRY_MIN_ADX)
        )
        sig[long_clean] = 1
        sig[short_clean] = -1

    elif strategy == "D_BB_TrendPB":
        # Trend-aligned deep pullback to outer Bollinger Band (buy dip / sell rally, never chase breakouts)
        # Guarded by trend-intact close vs EMA50 (close > ema50 / close < ema50) + reversal-bar close quality >= 0.45.
        # IS-selected (10-coin pure D_BB_TrendPB): IS PF 1.21 -> 1.54 (WR 42.5% -> 46.9%), OOS PF 1.73 -> 2.57 (WR 52.3% -> 56.8%).
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        p_low = df["prev_low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        bl = df["bb_l20"].to_numpy()
        bu = df["bb_u20"].to_numpy()
        pbl = df["prev_bb_l20"].to_numpy()
        pbu = df["prev_bb_u20"].to_numpy()
        rng = np.maximum(high - low, 1e-9)
        cloc_l = (close - low) / rng
        cloc_s = (high - close) / rng
        long_cond = (ema50 > ema100) & ((low <= bl) | (p_low <= pbl)) & (close > ema50) & (close > open_) & (cloc_l >= 0.45)
        short_cond = (ema50 < ema100) & ((high >= bu) | (p_high >= pbu)) & (close < ema50) & (close < open_) & (cloc_s >= 0.45)
        sig[long_cond] = 1
        sig[short_cond] = -1

    elif strategy == "D_EMA50_DeepPB":
        # Trend-aligned deep pullback to EMA50 with reversal bar confirmation
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        p_low = df["prev_low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        p_ema50 = df["prev_ema50"].to_numpy()
        rsi = df["rsi14"].to_numpy()
        rng = np.maximum(high - low, 1e-9)
        cloc_l = (close - low) / rng
        cloc_s = (high - close) / rng
        long_cond = (
            (ema50 > ema100)
            & ((low <= ema50 * 1.002) | (p_low <= p_ema50 * 1.002))
            & (close > ema50)
            & (close > open_)
            & (cloc_l >= 0.55)
            & (rsi <= 58.0)
        )
        short_cond = (
            (ema50 < ema100)
            & ((high >= ema50 * 0.998) | (p_high >= p_ema50 * 0.998))
            & (close < ema50)
            & (close < open_)
            & (cloc_s >= 0.55)
            & (rsi >= 42.0)
        )
        sig[long_cond] = 1
        sig[short_cond] = -1

    elif strategy == "E_LeadInflect":
        # Zero-lookahead leading-inflection breakout (2Y spread, 10Y real, NQ100, DXY, WTI lagged shift(1))
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()
        p_high = df["prev_high"].to_numpy()
        p_low = df["prev_low"].to_numpy()
        atr = np.maximum(df["atr14"].to_numpy(), 1e-9)
        rsi = df["rsi14"].to_numpy()
        lb = df["lead_bull_inflect"].to_numpy(dtype=bool) if "lead_bull_inflect" in df.columns else np.zeros(n, dtype=bool)
        ls = df["lead_bear_inflect"].to_numpy(dtype=bool) if "lead_bear_inflect" in df.columns else np.zeros(n, dtype=bool)
        rng = np.maximum(high - low, 1e-9)
        cloc_l = (close - low) / rng
        cloc_s = (high - close) / rng
        ext_l = (close - ema21) / atr
        ext_s = (ema21 - close) / atr

        if "is_gold_dead_weekend" in df.columns:
            dead = df["is_gold_dead_weekend"].to_numpy(dtype=bool)
            g_sc = df["gold_macro_score_lag1"].to_numpy() if "gold_macro_score_lag1" in df.columns else np.zeros(n)
            bull_gate = (~dead) & (lb | (g_sc >= 1.5)) & (g_sc > -3.5)
            bear_gate = (~dead) & (ls | (g_sc <= -1.5)) & (g_sc < 3.5)
        else:
            bull_gate = lb
            bear_gate = ls

        long_cond = (
            bull_gate
            & (close > ema21)
            & (close > open_)
            & (close > p_high)
            & (ext_l <= 1.8)
            & (rsi <= 65.0)
            & (cloc_l >= 0.50)
        )
        short_cond = (
            bear_gate
            & (close < ema21)
            & (close < open_)
            & (close < p_low)
            & (ext_s <= 1.8)
            & (rsi >= 35.0)
            & (cloc_s >= 0.50)
        )
        sig[long_cond] = 1
        sig[short_cond] = -1
    else:
        raise ValueError(f"Unsupported strategy: {strategy}")

    if long_only:
        sig = np.where(sig == 1, 1, 0).astype(np.int8)
    if block_weekend:
        if "is_weekend" in df.columns:
            sig = np.where(df["is_weekend"].to_numpy(), 0, sig).astype(np.int8)
        if "is_gold_dead_weekend" in df.columns:
            sig = np.where(df["is_gold_dead_weekend"].to_numpy(), 0, sig).astype(np.int8)

    return sig


def compute_macro_chain_signals(
    df: pd.DataFrame,
    base_asset: AssetConfig,
) -> np.ndarray:
    """
    Plan P (`E_MacroChain`) — strictly zero-lookahead 5-link macro causal unlock:
    Uses Plan A's exact base entry signals and standard macro regime filter,
    EXCEPT when the structural causal chain unlocks early:
      - `LONG` unlocked on `chain_bot_long` (cooling inflation + easing yields + low BTC + calm credit)
      - `SHORT` unlocked on `chain_top_short` (hot inflation + firm jobs + tight yields + high BTC)
    """
    base_sig = compute_asset_signals(df, base_asset, block_weekend=base_asset.is_gold)
    reg_col = "gold_macro_regime_lag1" if (base_asset.is_gold and "gold_macro_regime_lag1" in df.columns) else "macro_regime_lag1"
    reg_arr = df[reg_col].to_numpy() if reg_col in df.columns else np.full(len(df), "NEUTRAL")
    chs_col = "gold_chain_top_short_lag1" if (base_asset.is_gold and "gold_chain_top_short_lag1" in df.columns) else "chain_top_short"
    chl_col = "gold_chain_bot_long_lag1" if (base_asset.is_gold and "gold_chain_bot_long_lag1" in df.columns) else "chain_bot_long"
    ch_s = df[chs_col].to_numpy(dtype=bool) if chs_col in df.columns else np.zeros(len(df), dtype=bool)
    ch_l = df[chl_col].to_numpy(dtype=bool) if chl_col in df.columns else np.zeros(len(df), dtype=bool)

    out = np.zeros(len(df), dtype=np.int8)
    for i in range(len(df)):
        b = int(base_sig[i])
        r = str(reg_arr[i])
        if b == 1 and (r not in ("RISK_OFF", "GOLD_BEAR") or ch_l[i]):
            out[i] = 1
        elif b == -1 and (r not in ("RISK_ON", "GOLD_BULL") or ch_s[i]):
            out[i] = -1
    return out


def compute_bear_floor_bounce_mask(df: pd.DataFrame) -> np.ndarray:
    """
    2-year IS/OOS-validated V2 Extreme-Oversold Bear-Floor Bounce LONG technical mask (zero look-ahead):
    - Bear structure (`EMA50 < EMA100`) & BTC at 120d floor (`btc_pos120 <= 0.25`)
    - Real-yield surge brake OFF (`~gold_yield_surge_brake_lag1`: not DFII10 5d >= +0.05% + strong DXY)
    - Touches/pierces lower BB (`low <= bb_l20` or `prev_low <= prev_bb_l20`) & extreme oversold (`rsi14 <= 32`)
    - Confirmed green reversal bar (`close > open`, `close > prev_close`, close location `>= 0.50`,
      volume ratio `>= CRYPTO_FLOOR_BOUNCE_MIN_VOL_RATIO`) — intentionally no harsh body cutoff so
      crypto long-wick hammer reversals are preserved.
    Caller enforces chop-long gear (`~big_fish_long`) and crypto OKX_SWAP scope so overrides work cleanly.
    """
    n = len(df)
    if n == 0:
        return np.zeros(0, dtype=bool)
    close = df["close"].to_numpy()
    open_ = df["open"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    p_low = df["prev_low"].to_numpy()
    p_close = df["prev_close"].to_numpy()
    ema50 = df["ema50"].to_numpy()
    ema100 = df["ema100"].to_numpy()
    bl = df["bb_l20"].to_numpy()
    pbl = df["prev_bb_l20"].to_numpy()
    rsi = df["rsi14"].to_numpy()
    vol_r = (
        pd.to_numeric(df["vol_ratio"], errors="coerce").fillna(0.0).to_numpy()
        if "vol_ratio" in df.columns
        else np.zeros(n, dtype=float)
    )
    ys_brake = (
        df["gold_yield_surge_brake_lag1"].to_numpy(dtype=bool)
        if "gold_yield_surge_brake_lag1" in df.columns
        else np.zeros(n, dtype=bool)
    )
    pos120 = (df["btc_pos120"] if "btc_pos120" in df.columns else pd.Series(0.5, index=df.index)).to_numpy()
    rng = np.maximum(high - low, 1e-9)
    cloc_l = (close - low) / rng
    return (
        (ema50 < ema100)
        & (pos120 <= 0.25)
        & (~ys_brake)
        & ((low <= bl) | (p_low <= pbl))
        & (rsi <= 32.0)
        & (close > open_)
        & (close > p_close)
        & (cloc_l >= 0.50)
        & (vol_r >= CRYPTO_FLOOR_BOUNCE_MIN_VOL_RATIO)
    )


def compute_gold_floor_bounce_mask(df: pd.DataFrame) -> np.ndarray:
    """
    2-year IS/OOS-validated Gold Late-Bear Floor Oversold Bounce LONG mask (zero look-ahead):
    - COMEX active session (`~is_gold_dead_weekend`), late-bear floor guard (`gold_floor_guard_lag1`),
      and non-crash macro (`gold_macro_score_lag1 > -6.5`)
    - Real-yield surge brake OFF (`~gold_yield_surge_brake_lag1`: not DFII10 5d >= +0.05% + strong DXY)
    - Bear range structure (`EMA50 < EMA100`), touches/pierces lower BB (`low <= bb_l20` or `prev_low <= prev_bb_l20`),
      and oversold washout (`min(rsi14, prev_rsi14) <= 35.0`)
    - Confirmed strong green reversal bar (`close > open`, `close > prev_close`, close location `>= 0.50`,
      body `>= GOLD_FLOOR_BOUNCE_MIN_BODY_ATR` ATR, volume ratio `>= GOLD_FLOOR_BOUNCE_MIN_VOL_RATIO`)
    Caller forces Gold Tactical 0.48R Harvest (`is_big_fish=False`) for the trade's hold.
    """
    n = len(df)
    if n == 0:
        return np.zeros(0, dtype=bool)
    close = df["close"].to_numpy()
    open_ = df["open"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    p_low = df["prev_low"].to_numpy()
    p_close = df["prev_close"].to_numpy()
    ema50 = df["ema50"].to_numpy()
    ema100 = df["ema100"].to_numpy()
    bl = df["bb_l20"].to_numpy()
    pbl = df["prev_bb_l20"].to_numpy()
    rsi = df["rsi14"].to_numpy()
    prsi = pd.Series(rsi).shift(1).fillna(50.0).to_numpy()
    atr = np.maximum(pd.to_numeric(df["atr14"], errors="coerce").fillna(0.0).to_numpy(), 1e-9)
    body_atr = (close - open_) / atr
    vol_r = (
        pd.to_numeric(df["vol_ratio"], errors="coerce").fillna(0.0).to_numpy()
        if "vol_ratio" in df.columns
        else np.zeros(n, dtype=float)
    )
    fg = (df["gold_floor_guard_lag1"] if "gold_floor_guard_lag1" in df.columns else pd.Series(False, index=df.index)).to_numpy(dtype=bool)
    ys_brake = (df["gold_yield_surge_brake_lag1"] if "gold_yield_surge_brake_lag1" in df.columns else pd.Series(False, index=df.index)).to_numpy(dtype=bool)
    gsc = (df["gold_macro_score_lag1"] if "gold_macro_score_lag1" in df.columns else pd.Series(0.0, index=df.index)).to_numpy(dtype=float)
    dead = df["is_gold_dead_weekend"].to_numpy(dtype=bool) if "is_gold_dead_weekend" in df.columns else np.zeros(n, dtype=bool)
    wknd = df["is_weekend"].to_numpy(dtype=bool) if "is_weekend" in df.columns else np.zeros(n, dtype=bool)
    rng = np.maximum(high - low, 1e-9)
    cloc_l = (close - low) / rng
    return (
        (~dead)
        & (~wknd)
        & fg
        & (~ys_brake)
        & (gsc > -6.5)
        & (ema50 < ema100)
        & ((low <= bl) | (p_low <= pbl))
        & (np.minimum(rsi, prsi) <= 35.0)
        & (close > open_)
        & (close > p_close)
        & (cloc_l >= 0.50)
        & (body_atr >= GOLD_FLOOR_BOUNCE_MIN_BODY_ATR)
        & (vol_r >= GOLD_FLOOR_BOUNCE_MIN_VOL_RATIO)
    )


def compute_asset_signals(
    df: pd.DataFrame,
    asset: AssetConfig,
    long_only: Optional[bool] = None,
    block_weekend: Optional[bool] = None,
) -> np.ndarray:
    """
    Dual-Gear Confirmed-Bar Entry Signals (strictly lagged shift(1) radar, zero look-ahead):
    - Uses `asset.strategy` when the direction's Big-Fish radar flag is ON.
    - Automatically switches to `asset.chop_strategy` (e.g. trend-aligned deep pullback)
      when the direction's Big-Fish radar flag is OFF (chop regime).
    - Non-gold OKX crypto sleeves with `use_macro_chain_unlock` + `D_BB_TrendPB` additionally enable
      the V2 Extreme-Oversold Bear-Floor Bounce LONG in chop-long mode.
    """
    lo = asset.long_only if long_only is None else long_only
    bw = asset.is_gold if block_weekend is None else block_weekend
    bf_sig = compute_strategy_signals(df, asset.strategy, long_only=lo, block_weekend=bw)
    if (not asset.chop_strategy) or asset.watch_only:
        return bf_sig
    chop_sig = compute_strategy_signals(df, asset.chop_strategy, long_only=lo, block_weekend=bw)
    bfl_col = "gold_bf_long" if asset.is_gold else "big_fish_long"
    bfs_col = "gold_bf_short" if asset.is_gold else "big_fish_short"
    bfl = df[bfl_col].to_numpy(dtype=bool) if bfl_col in df.columns else np.ones(len(df), dtype=bool)
    bfs = df[bfs_col].to_numpy(dtype=bool) if bfs_col in df.columns else np.full(len(df), not asset.is_gold, dtype=bool)
    # Crypto-only Late-Bear Floor Guard: block breakdown-chasing shorts when oil already cooled & BTC at floor,
    # keeping rebound-to-resistance shorts (chop_strategy) active. GOLD's late-bear floor guard
    # (`chain_late_bear_lag1 & gold_pos120_lag1 <= 0.25`) is already folded into `gold_short_harvest_lag1`
    # -> `gold_bf_short` inside `fetch_gold_macro_radar` so both entry and exit gears downshift uniformly.
    if asset.use_macro_chain_unlock and (not asset.is_gold) and "chain_late_bear" in df.columns:
        lb = df["chain_late_bear"].to_numpy(dtype=bool)
        s_eff_bf = bfs & (~lb)
    else:
        s_eff_bf = bfs
    use_floor_bounce = (
        (not asset.is_gold)
        and (asset.venue == "OKX_SWAP")
        and asset.use_macro_chain_unlock
        and (asset.chop_strategy == "D_BB_TrendPB")
        and ("bear_floor_bounce_long" in df.columns)
    )
    use_gold_floor_bounce = (
        asset.is_gold
        and asset.use_macro_chain_unlock
        and bool(asset.chop_strategy)
    )
    if use_gold_floor_bounce:
        gbfb = compute_gold_floor_bounce_mask(df)
        l_ok = np.where(bfl, (bf_sig == 1) | gbfb, (chop_sig == 1) | gbfb)
    elif use_floor_bounce:
        bfb = df["bear_floor_bounce_long"].to_numpy(dtype=bool)
        l_ok = np.where(bfl, bf_sig == 1, (chop_sig == 1) | bfb)
    else:
        l_ok = np.where(bfl, bf_sig == 1, chop_sig == 1)
    s_ok = np.where(s_eff_bf, bf_sig == -1, chop_sig == -1)
    out = np.zeros(len(df), dtype=np.int8)
    out[l_ok & (~s_ok)] = 1
    out[s_ok & (~l_ok)] = -1
    return out


def _format_active_entry_gear_zh(asset: AssetConfig, bf_l: bool, bf_s: bool) -> str:
    if not asset.chop_strategy:
        return ""
    bf_zh = qx.strategy_zh_name(asset.strategy)
    ch_zh = qx.strategy_zh_name(asset.chop_strategy)
    if bf_l and bf_s:
        return f"🐋 大魚開倉檔：{bf_zh}"
    if (not bf_l) and (not bf_s):
        return f"🐟 震盪開倉檔：{ch_zh}（不追破位）"
    if bf_l and (not bf_s):
        return f"⚖️ 非對稱開倉：多單🐋{bf_zh} ／ 空單🐟{ch_zh}"
    return f"⚖️ 非對稱開倉：空單🐋{bf_zh} ／ 多單🐟{ch_zh}"


def compute_gold_tactical_pullback_hint(
    df: pd.DataFrame,
    gold_regime: str,
    blackout: BlackoutStatus,
) -> str:
    """
    Non-auto-trading tactical radar on the GOLD card:
    Detects EMA100-aligned Right-Side EMA21 Pullback setups (e.g., secondary lower-high breakdown before 20-bar Donchian resets)
    and displays reference entry, 2.5x ATR stop, and 0.48R harvest price for <=1% half-risk discretionary reference.
    """
    if df is None or len(df) < WARMUP_BARS or blackout.is_blackout:
        return ""
    pb_sigs = compute_strategy_signals(df, "B_RightPullback", block_weekend=True)
    raw_pb = int(pb_sigs[-1])
    if raw_pb == 0:
        return ""
    lat = df.iloc[-1]
    c_p = float(lat["close"])
    e50 = float(lat["ema50"])
    e100 = float(lat["ema100"])
    atr = float(lat["atr14"])
    if atr <= 0 or math.isnan(atr):
        return ""
    if raw_pb == 1 and not (c_p > e100 and e50 > e100):
        return ""
    if raw_pb == -1 and not (c_p < e100):
        return ""
    if raw_pb == 1 and gold_regime == "GOLD_BEAR":
        return ""
    if raw_pb == -1 and gold_regime == "GOLD_BULL":
        return ""

    ep = c_p * (1.0 + SLIPPAGE_PCT) if raw_pb == 1 else c_p * (1.0 - SLIPPAGE_PCT)
    sd = CHANDELIER_ATR_MULT * atr
    sl = ep - sd if raw_pb == 1 else ep + sd
    tp1 = compute_chop_quick_tp(raw_pb, ep, sl, GOLD_TACTICAL_TP1_R)
    dir_lbl = "順 EMA100 回踩 EMA21 轉強做多" if raw_pb == 1 else "順 EMA100 反彈觸 EMA21 破位做空"
    tp_txt = f" · 0.48R減半鎖盈 ${tp1:,.2f}" if tp1 is not None else ""
    return (
        f"🎯 戰術回踩觀察提示（不佔 2% 主帳本・建議 ≤1% 半倉參考）：{dir_lbl}｜"
        f"參考價 ${ep:,.2f} · 2.5xATR止損 ${sl:,.2f}{tp_txt}"
    )


def check_macro_and_funding_gate(
    direction: int,
    asset: AssetConfig,
    macro_regime: str,
    funding_rate: Optional[float],
    chain_top_short: bool = False,
    chain_bot_long: bool = False,
    bear_floor_bounce_long: bool = False,
) -> Tuple[bool, str]:
    """
    Filter check:
    - GOLD (`asset.is_gold=True`): Decoupled Gold Dual-Channel Macro Radar (`GOLD_BEAR` blocks LONG; `GOLD_BULL` blocks SHORT).
    - Crypto / bStocks: Wall Street `RISK_OFF` blocks LONG; `RISK_ON` blocks SHORT; extreme funding blocks crowded side.
    - When `asset.use_macro_chain_unlock=True` (promoted main strategy), the zero-lookahead 5-link macro causal chain
      can unlock high-conviction top shorts (`chain_top_short`) and bottom longs (`chain_bot_long`) before lagging macro flips.
    - Non-gold OKX_SWAP sleeves with `use_macro_chain_unlock=True` also allow V2 extreme-oversold bear-floor bounce longs
      (`bear_floor_bounce_long`).
    """
    chain_unlock_tag = ""
    if asset.use_macro_filter:
        if asset.is_gold:
            if direction == 1 and macro_regime == "GOLD_BEAR":
                if asset.use_macro_chain_unlock and chain_bot_long:
                    chain_unlock_tag = "MACRO_CHAIN_BOTTOM_LONG_UNLOCK"
                elif asset.use_macro_chain_unlock and bear_floor_bounce_long:
                    chain_unlock_tag = "GOLD_FLOOR_BOUNCE_LONG_UNLOCK"
                else:
                    return (False, "BLOCKED: GOLD_MACRO_BEAR_NO_LONG")
            if direction == -1 and macro_regime == "GOLD_BULL":
                if asset.use_macro_chain_unlock and chain_top_short:
                    chain_unlock_tag = "MACRO_CHAIN_TOP_SHORT_UNLOCK"
                else:
                    return (False, "BLOCKED: GOLD_MACRO_BULL_NO_SHORT")
        else:
            if direction == 1 and macro_regime == "RISK_OFF":
                if asset.use_macro_chain_unlock and chain_bot_long:
                    chain_unlock_tag = "MACRO_CHAIN_BOTTOM_LONG_UNLOCK"
                elif asset.use_macro_chain_unlock and (asset.venue == "OKX_SWAP") and bear_floor_bounce_long:
                    chain_unlock_tag = "BEAR_FLOOR_BOUNCE_LONG_UNLOCK"
                else:
                    return (False, "BLOCKED: MACRO_RISK_OFF_NO_LONG")
            if direction == -1 and macro_regime == "RISK_ON":
                if asset.use_macro_chain_unlock and chain_top_short:
                    chain_unlock_tag = "MACRO_CHAIN_TOP_SHORT_UNLOCK"
                else:
                    return (False, "BLOCKED: MACRO_RISK_ON_NO_SHORT")

    if asset.use_funding_filter and funding_rate is not None and not math.isnan(funding_rate):
        if direction == 1 and funding_rate >= FUNDING_CROWDED_LONG:
            return (False, f"BLOCKED: FUNDING_CROWDED_LONG ({funding_rate*100:+.3f}%)")
        if direction == -1 and funding_rate <= FUNDING_CROWDED_SHORT:
            return (False, f"BLOCKED: FUNDING_CROWDED_SHORT ({funding_rate*100:+.3f}%)")

    if chain_unlock_tag:
        return (True, chain_unlock_tag)
    if not asset.use_macro_filter:
        tag = "INDEPENDENT_PASS"
    elif asset.is_gold:
        tag = f"GOLD_{macro_regime}_PASS"
    else:
        tag = f"MACRO_{macro_regime}_PASS"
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


def compute_dynamic_exit_targets(
    direction: int,
    entry_price: float,
    stop_dist: float,
    cur_sl: float,
    ext_price: float,
    o_i: float,
    h_i: float,
    l_i: float,
    c_i: float,
    atr_i: float,
    ema21_i: float,
    bars_held: int,
    tp1_done: bool,
    is_gold: bool = False,
    venue: str = "OKX_SWAP",
    is_big_fish: bool = True,
) -> Tuple[float, Optional[float], Optional[float], float, str]:
    """
    Pure-Technical Dynamic Stop-Loss & Dual-Stage Dynamic Take-Profit Engine (Zero-Repaint):
    - Evaluated strictly on confirmed 4H bar closes to produce exchange-placeable orders for the next 4H bar.
    - Dynamic Stop-Loss (`new_sl`, `sl_stage`):
        1) Base: 2.5x ATR Chandelier stop ratcheting monotonically from `ext_price`.
        2) Dead-Money Stagnation Decay: if `bars_held >= 18` (72h) and `peak_r < +0.45R`, tightens to `1.65x ATR`.
        3) Climax Reversal Tightening (Gold low-beta regime): when `peak_r >= +2.0R`, bar extreme extends
           `>= 3.2x ATR` beyond EMA21, and candle closes opposite to trend, tightens to `1.35x ATR` with `+0.15R` floor.
    - Dual-Stage Dynamic Limit Take-Profit (`tp1_price` partial harvest, `tp2_price` extreme blow-off full exit):
        * Gold (`is_gold=True`): TP1 (35%) = `max(1.4R, EMA21 ± 3.0 ATR)`; TP2 (100%) = `max(3.2R, EMA21 ± 5.2 ATR)`
        * All Non-Gold Assets (Crypto Perps & bStocks unified with Main): TP1 (25%) = `max(2.6R, EMA21 ± 4.2 ATR)`; TP2 (100%) = `max(6.5R, EMA21 ± 7.5 ATR)`
      Targets rise/fall dynamically with EMA21 every 4H bar (uncapped in steady trends, harvesting blow-off spikes).
    """
    if atr_i <= 0 or math.isnan(atr_i) or stop_dist <= 0 or math.isnan(ema21_i):
        return (cur_sl, None, None, 0.0, "2.5x ATR 吊燈")

    peak_r = ((ext_price - entry_price) if direction == 1 else (entry_price - ext_price)) / stop_dist
    mult = CHANDELIER_ATR_MULT
    floor_r: Optional[float] = None
    sl_stage = "2.5x ATR 吊燈"

    if bars_held >= STAGNATION_DECAY_BARS and peak_r < STAGNATION_MIN_PEAK_R:
        mult = STAGNATION_ATR_MULT
        sl_stage = f"停滯收緊 {STAGNATION_ATR_MULT:.2f}x"

    if is_gold:
        r1, a1, tp1_frac = 1.4, 3.0, 0.35
        r2, a2 = 3.2, 5.2
        if tp1_done:
            floor_r = 0.15
            sl_stage = "已減倉35%保本鎖利"
        dist_ema_atr = ((h_i - ema21_i) if direction == 1 else (ema21_i - l_i)) / atr_i
        rev_bar = (c_i < o_i) if direction == 1 else (c_i > o_i)
        if bars_held >= 1 and peak_r >= 2.0 and dist_ema_atr >= 3.2 and rev_bar:
            mult = min(mult, 1.35)
            floor_r = 0.15
            sl_stage = "過熱轉折鎖利 1.35x"
    else:
        r1, a1, tp1_frac = 2.6, 4.2, 0.25
        r2, a2 = 6.5, 7.5
        if tp1_done:
            sl_stage = "已減倉25%續抱"

    cand_sl = (ext_price - mult * atr_i) if direction == 1 else (ext_price + mult * atr_i)
    if floor_r is not None:
        fl = (entry_price + floor_r * stop_dist) if direction == 1 else (entry_price - floor_r * stop_dist)
        cand_sl = max(cand_sl, fl) if direction == 1 else min(cand_sl, fl)
    new_sl = max(cur_sl, cand_sl) if direction == 1 else min(cur_sl, cand_sl)

    # Log-symmetric target pricing on SHORT so high-ATR short targets never collapse toward $0
    pct_1r = stop_dist / max(entry_price, 1e-9)
    pct_atr = atr_i / max(ema21_i, 1e-9)

    tp1_price: Optional[float] = None
    if not tp1_done:
        if direction == 1:
            tp1_price = max(entry_price * (1.0 + r1 * pct_1r), ema21_i * (1.0 + a1 * pct_atr), c_i * 1.002)
        else:
            tp1_price = min(entry_price / (1.0 + r1 * pct_1r), ema21_i / (1.0 + a1 * pct_atr), c_i * 0.998)

    if direction == 1:
        tp2_price = max(entry_price * (1.0 + r2 * pct_1r), ema21_i * (1.0 + a2 * pct_atr), (tp1_price or c_i) * 1.005)
    else:
        tp2_price = min(entry_price / (1.0 + r2 * pct_1r), ema21_i / (1.0 + a2 * pct_atr), (tp1_price or c_i) * 0.995)

    # Dual-Gear Harvest mode:
    # - Gold (`is_gold=True`): Tactical Short / Priced-In Top Harvest (0.48R partial 50%, 1.45R full, 1.75x ATR + net-positive lock)
    # - Crypto Perps: Chop Harvest (0.80R partial 50%, 1.60R full, 2.0x ATR + net-positive lock)
    if (not is_big_fish) and chop_gear_applies(is_gold, venue):
        if is_gold:
            tp1_frac = GOLD_TACTICAL_TP1_FRAC
            if not tp1_done:
                tp1_price = (
                    max(entry_price * (1.0 + GOLD_TACTICAL_TP1_R * pct_1r), c_i * 1.0012)
                    if direction == 1
                    else min(entry_price / (1.0 + GOLD_TACTICAL_TP1_R * pct_1r), c_i * 0.9988)
                )
                if not sl_stage.startswith("停滯"):
                    sl_stage = "🐟黃金戰術收割檔"
            else:
                tp1_price = None
                cand_g = (ext_price - GOLD_TACTICAL_POST_TP1_ATR * atr_i) if direction == 1 else (ext_price + GOLD_TACTICAL_POST_TP1_ATR * atr_i)
                fl_g = (entry_price + GOLD_TACTICAL_POST_TP1_FLOOR_R * stop_dist) if direction == 1 else (entry_price - GOLD_TACTICAL_POST_TP1_FLOOR_R * stop_dist)
                cand_g = max(cand_g, fl_g) if direction == 1 else min(cand_g, fl_g)
                new_sl = max(new_sl, cand_g) if direction == 1 else min(new_sl, cand_g)
                sl_stage = "🐟黃金已收半倉鎖盈"
            tp2_price = (
                max(entry_price * (1.0 + GOLD_TACTICAL_TP2_R * pct_1r), (tp1_price or c_i) * 1.003)
                if direction == 1
                else min(entry_price / (1.0 + GOLD_TACTICAL_TP2_R * pct_1r), (tp1_price or c_i) * 0.997)
            )
        else:
            tp1_frac = CHOP_TP1_FRAC
            if not tp1_done:
                tp1_price = (
                    max(entry_price * (1.0 + CHOP_TP1_R * pct_1r), c_i * 1.0015)
                    if direction == 1
                    else min(entry_price / (1.0 + CHOP_TP1_R * pct_1r), c_i * 0.9985)
                )
                if not sl_stage.startswith("停滯"):
                    sl_stage = "🐟震盪檔 2.5x ATR"
            else:
                tp1_price = None
                cand_c = (ext_price - CHOP_POST_TP1_ATR_MULT * atr_i) if direction == 1 else (ext_price + CHOP_POST_TP1_ATR_MULT * atr_i)
                fl_c = (entry_price + CHOP_POST_TP1_FLOOR_R * stop_dist) if direction == 1 else (entry_price - CHOP_POST_TP1_FLOOR_R * stop_dist)
                cand_c = max(cand_c, fl_c) if direction == 1 else min(cand_c, fl_c)
                new_sl = max(new_sl, cand_c) if direction == 1 else min(new_sl, cand_c)
                sl_stage = "🐟已減半鎖淨賺"
            tp2_price = (
                max(entry_price * (1.0 + CHOP_TP2_R * pct_1r), (tp1_price or c_i) * 1.005)
                if direction == 1
                else min(entry_price / (1.0 + CHOP_TP2_R * pct_1r), (tp1_price or c_i) * 0.995)
            )
        if (not tp1_done) and bars_held >= CHOP_FAIL_TIGHTEN_BARS:
            close_r = ((c_i - entry_price) if direction == 1 else (entry_price - c_i)) / stop_dist
            if peak_r < CHOP_FAIL_MAX_PEAK_R and close_r <= CHOP_FAIL_MAX_CLOSE_R:
                cand_fail = (
                    (ext_price - CHOP_FAIL_TIGHTEN_ATR * atr_i)
                    if direction == 1
                    else (ext_price + CHOP_FAIL_TIGHTEN_ATR * atr_i)
                )
                new_sl = max(new_sl, cand_fail) if direction == 1 else min(new_sl, cand_fail)
                sl_stage = f"🐟失效收緊 {CHOP_FAIL_TIGHTEN_ATR:.2f}x"

    return (new_sl, tp1_price, tp2_price, tp1_frac, sl_stage)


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
    """Standalone single-asset Dynamic TP/SL + Chandelier Trailing Stop backtest over [start_idx, end_idx)."""
    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    closes = df["close"].to_numpy()
    atrs = df["atr14"].to_numpy()
    ema21s = df["ema21"].to_numpy()
    reg_col = "gold_macro_regime_lag1" if (asset.is_gold and "gold_macro_regime_lag1" in df.columns) else "macro_regime_lag1"
    bfl_col = "gold_bf_long" if (asset.is_gold and "gold_bf_long" in df.columns) else "big_fish_long"
    bfs_col = "gold_bf_short" if (asset.is_gold and "gold_bf_short" in df.columns) else "big_fish_short"
    regimes = df[reg_col].to_numpy()
    bf_longs = (df[bfl_col] if bfl_col in df.columns else pd.Series(True, index=df.index)).to_numpy()
    bf_shorts = (df[bfs_col] if bfs_col in df.columns else pd.Series(True, index=df.index)).to_numpy()
    chs_col = "gold_chain_top_short_lag1" if (asset.is_gold and "gold_chain_top_short_lag1" in df.columns) else "chain_top_short"
    chl_col = "gold_chain_bot_long_lag1" if (asset.is_gold and "gold_chain_bot_long_lag1" in df.columns) else "chain_bot_long"
    ch_top_s = (df[chs_col] if chs_col in df.columns else pd.Series(False, index=df.index)).to_numpy(dtype=bool)
    ch_bot_l = (df[chl_col] if chl_col in df.columns else pd.Series(False, index=df.index)).to_numpy(dtype=bool)
    if asset.is_gold and asset.use_macro_chain_unlock and bool(asset.chop_strategy):
        gbfb = compute_gold_floor_bounce_mask(df)
        bfb_l = gbfb
        bf_longs = bf_longs.astype(bool) & (~gbfb)
    else:
        bfb_raw = (df["bear_floor_bounce_long"] if "bear_floor_bounce_long" in df.columns else pd.Series(False, index=df.index)).to_numpy(dtype=bool)
        bfb_l = bfb_raw & (~bf_longs.astype(bool)) & (not asset.is_gold) & (asset.venue == "OKX_SWAP") & (asset.chop_strategy == "D_BB_TrendPB")
    use_chop = chop_gear_applies(asset.is_gold, asset.venue)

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
    stop_dist = 0.0
    sl_price = 0.0
    tp1_price: Optional[float] = None
    tp2_price: Optional[float] = None
    tp1_frac = 0.25
    tp1_done = False
    extreme_price = 0.0
    qty = 0.0
    risk_usd = 0.0
    realized_partial = 0.0
    bars_held = 0
    pending_dir = 0
    is_bf = True
    stall_bars = 0
    fee_rate = asset.fee_rate
    maker_fee = fee_rate if asset.venue == "BINANCE_SPOT" else MAKER_FEE

    for i in range(start_idx, end_idx):
        o_i, h_i, l_i, c_i, atr_i, ema21_i = opens[i], highs[i], lows[i], closes[i], atrs[i], ema21s[i]

        # 1) Execute pending market entry at bar i Open
        if not in_pos and pending_dir != 0:
            prev_atr = atrs[i - 1]
            if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0:
                direction = pending_dir
                entry_price = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)
                qty, _, _, risk_usd, stop_dist = compute_position_size(
                    equity, entry_price, prev_atr, max_leverage=asset.asset_max_leverage
                )
                sl_price = entry_price - stop_dist if direction == 1 else entry_price + stop_dist
                if qty > 0 and risk_usd > 0 and sl_price > 0:
                    realized_partial = -qty * entry_price * fee_rate
                    in_pos = True
                    extreme_price = entry_price
                    tp1_done = False
                    tp1_price = None
                    tp2_price = None
                    bars_held = 1
                    stall_bars = 0
                    is_bf = bool(bf_longs[i - 1] if direction == 1 else bf_shorts[i - 1])

                    # Conservative same-bar SL check on entry bar
                    if (direction == 1 and l_i <= sl_price) or (direction == -1 and h_i >= sl_price):
                        fill_sl = sl_price * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_price * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                        net = realized_partial + gross - qty * fill_sl * fee_rate
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / risk_usd)
                        in_pos = False
                    else:
                        extreme_price = max(extreme_price, h_i) if direction == 1 else min(extreme_price, l_i)
                        sl_price, tp1_price, tp2_price, tp1_frac, _ = compute_dynamic_exit_targets(
                            direction, entry_price, stop_dist, sl_price, extreme_price,
                            o_i, h_i, l_i, c_i, atr_i, ema21_i, bars_held, tp1_done,
                            is_gold=asset.is_gold, venue=asset.venue, is_big_fish=is_bf,
                        )
                        if (direction == 1 and c_i <= sl_price) or (direction == -1 and c_i >= sl_price):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
                            net = realized_partial + gross - qty * fill_c * fee_rate
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / risk_usd)
                            in_pos = False
            pending_dir = 0
        # 2) Manage open position (STRICT SL-FIRST -> Dynamic TP2 Full -> Dynamic TP1 Partial -> Ratchet + Close-Breach)
        elif in_pos:
            bars_held += 1
            if (direction == 1 and bf_longs[i]) or (direction == -1 and bf_shorts[i]):
                is_bf = True
            sl_hit = (l_i <= sl_price) if direction == 1 else (h_i >= sl_price)
            if sl_hit:
                raw_exit = min(o_i, sl_price) if direction == 1 else max(o_i, sl_price)
                fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                gross = (fill_sl - entry_price) * qty if direction == 1 else (entry_price - fill_sl) * qty
                net = realized_partial + gross - qty * fill_sl * fee_rate
                equity += net
                trade_pnls.append(net)
                trade_rs.append(net / risk_usd)
                in_pos = False
            elif tp2_price is not None and (
                (h_i >= tp2_price * (1.0 + TP_PENETRATION_PCT)) if direction == 1 else (l_i <= tp2_price * (1.0 - TP_PENETRATION_PCT))
            ):
                fill_tp2 = max(o_i, tp2_price) if direction == 1 else min(o_i, tp2_price)
                gross = (fill_tp2 - entry_price) * qty if direction == 1 else (entry_price - fill_tp2) * qty
                net = realized_partial + gross - qty * fill_tp2 * maker_fee
                equity += net
                trade_pnls.append(net)
                trade_rs.append(net / risk_usd)
                in_pos = False
            else:
                if (not tp1_done) and tp1_price is not None:
                    tp1_hit = (
                        (h_i >= tp1_price * (1.0 + TP_PENETRATION_PCT))
                        if direction == 1
                        else (l_i <= tp1_price * (1.0 - TP_PENETRATION_PCT))
                    )
                    if tp1_hit:
                        fill_tp1 = max(o_i, tp1_price) if direction == 1 else min(o_i, tp1_price)
                        q_close = qty * tp1_frac
                        gross_p = (fill_tp1 - entry_price) * q_close if direction == 1 else (entry_price - fill_tp1) * q_close
                        realized_partial += gross_p - q_close * fill_tp1 * maker_fee
                        qty -= q_close
                        tp1_done = True
                        tp1_price = None

                made_new_ext = (h_i > extreme_price) if direction == 1 else (l_i < extreme_price)
                stall_bars = 0 if made_new_ext else stall_bars + 1
                extreme_price = max(extreme_price, h_i) if direction == 1 else min(extreme_price, l_i)
                sl_price, tp1_price, tp2_price, tp1_frac, _ = compute_dynamic_exit_targets(
                    direction, entry_price, stop_dist, sl_price, extreme_price,
                    o_i, h_i, l_i, c_i, atr_i, ema21_i, bars_held, tp1_done,
                    is_gold=asset.is_gold, venue=asset.venue, is_big_fish=is_bf,
                )
                stall_exit = use_chop and (not is_bf) and chop_stall_harvest_hit(
                    direction, entry_price, stop_dist, extreme_price, c_i, stall_bars, is_gold=asset.is_gold
                )
                if stall_exit or (direction == 1 and c_i <= sl_price) or (direction == -1 and c_i >= sl_price):
                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                    gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
                    net = realized_partial + gross - qty * fill_c * fee_rate
                    equity += net
                    trade_pnls.append(net)
                    trade_rs.append(net / risk_usd)
                    in_pos = False

        # 3) Mark-to-market equity & drawdown tracking at every bar close
        unreal = 0.0
        if in_pos:
            unreal = realized_partial + ((c_i - entry_price) * qty if direction == 1 else (entry_price - c_i) * qty)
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
            if asset.long_only and raw_dir == -1:
                raw_dir = 0
            if raw_dir != 0:
                allowed, _ = check_macro_and_funding_gate(
                    raw_dir, asset, str(regimes[i]), None,
                    chain_top_short=bool(ch_top_s[i]),
                    chain_bot_long=bool(ch_bot_l[i]),
                    bear_floor_bounce_long=bool(bfb_l[i]),
                )
                if allowed:
                    pending_dir = raw_dir
                else:
                    blocked += 1

    # Force mark-to-market close at segment end for clean IS/OOS boundary
    if in_pos:
        c_last = closes[end_idx - 1]
        fill_c = c_last * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_last * (1.0 + SLIPPAGE_PCT)
        gross = (fill_c - entry_price) * qty if direction == 1 else (entry_price - fill_c) * qty
        net = realized_partial + gross - qty * fill_c * asset.fee_rate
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
        reg_col = "gold_macro_regime_lag1" if (asset.is_gold and "gold_macro_regime_lag1" in df.columns) else "macro_regime_lag1"
        bfl_col = "gold_bf_long" if (asset.is_gold and "gold_bf_long" in df.columns) else "big_fish_long"
        bfs_col = "gold_bf_short" if (asset.is_gold and "gold_bf_short" in df.columns) else "big_fish_short"
        has_bf_l = bfl_col in df.columns
        has_bf_s = bfs_col in df.columns
        chs_col = "gold_chain_top_short_lag1" if (asset.is_gold and "gold_chain_top_short_lag1" in df.columns) else "chain_top_short"
        chl_col = "gold_chain_bot_long_lag1" if (asset.is_gold and "gold_chain_bot_long_lag1" in df.columns) else "chain_bot_long"
        has_ch_s = chs_col in df.columns
        has_ch_l = chl_col in df.columns
        has_bfb_l = "bear_floor_bounce_long" in df.columns
        ts_arr = df["ts_ms"].to_numpy()
        o_arr = df["open"].to_numpy()
        h_arr = df["high"].to_numpy()
        l_arr = df["low"].to_numpy()
        c_arr = df["close"].to_numpy()
        atr_arr = df["atr14"].to_numpy()
        e21_arr = df["ema21"].to_numpy()
        reg_arr = df[reg_col].to_numpy()
        bfl_arr = df[bfl_col].to_numpy(dtype=bool) if has_bf_l else np.ones(len(df), dtype=bool)
        bfs_arr = df[bfs_col].to_numpy(dtype=bool) if has_bf_s else np.ones(len(df), dtype=bool)
        chs_arr = df[chs_col].to_numpy(dtype=bool) if has_ch_s else np.zeros(len(df), dtype=bool)
        chl_arr = df[chl_col].to_numpy(dtype=bool) if has_ch_l else np.zeros(len(df), dtype=bool)
        if asset.is_gold and asset.use_macro_chain_unlock and bool(asset.chop_strategy):
            gbfb = compute_gold_floor_bounce_mask(df)
            bfb_arr = gbfb
            bfl_arr = bfl_arr & (~gbfb)
        else:
            bfb_ok_asset = (not asset.is_gold) and (asset.venue == "OKX_SWAP") and (asset.chop_strategy == "D_BB_TrendPB") and has_bfb_l
            bfb_arr = (df["bear_floor_bounce_long"].to_numpy(dtype=bool) & (~bfl_arr)) if bfb_ok_asset else np.zeros(len(df), dtype=bool)
        ou_list = df["open_time_utc"].tolist()
        cu_list = df["close_time_utc"].tolist()
        lookup: Dict[int, Dict[str, Any]] = {}
        for idx in range(WARMUP_BARS, len(df)):
            ts = int(ts_arr[idx])
            valid_ts_set.add(ts)
            lookup[ts] = {
                "open": float(o_arr[idx]),
                "high": float(h_arr[idx]),
                "low": float(l_arr[idx]),
                "close": float(c_arr[idx]),
                "atr": float(atr_arr[idx]),
                "prev_atr": float(atr_arr[idx - 1]),
                "ema21": float(e21_arr[idx]),
                "regime": str(reg_arr[idx]),
                "sig": int(sigs[idx]),
                "bf_l": bool(bfl_arr[idx]),
                "bf_s": bool(bfs_arr[idx]),
                "prev_bf_l": bool(bfl_arr[idx - 1]),
                "prev_bf_s": bool(bfs_arr[idx - 1]),
                "ch_top_s": bool(chs_arr[idx]),
                "ch_bot_l": bool(chl_arr[idx]),
                "bfb_l": bool(bfb_arr[idx]),
                "open_utc": ou_list[idx],
                "close_utc": cu_list[idx],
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
                o_i, h_i, l_i, c_i, atr_i, ema21_i = (
                    bar["open"], bar["high"], bar["low"], bar["close"], bar["atr"], bar["ema21"]
                )
                last_close_map[sym] = c_i
                pos = positions[sym]
                fee_r = asset.fee_rate
                maker_fee = fee_r if asset.venue == "BINANCE_SPOT" else MAKER_FEE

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
                            realized_partial = -qty * entry_p * fee_r
                            # Conservative entry-bar SL check
                            if (direction == 1 and l_i <= sl_p) or (direction == -1 and h_i >= sl_p):
                                fill_sl = sl_p * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_p * (1.0 + SLIPPAGE_PCT)
                                gross = (fill_sl - entry_p) * qty if direction == 1 else (entry_p - fill_sl) * qty
                                net = realized_partial + gross - qty * fill_sl * fee_r
                                equity += net
                                trade_pnls.append(net)
                                trade_rs.append(net / risk_usd)
                                breakdown[sym] += 1
                            else:
                                ext = max(entry_p, h_i) if direction == 1 else min(entry_p, l_i)
                                is_bf_init = bool(bar["prev_bf_l"] if direction == 1 else bar["prev_bf_s"])
                                sl_p, tp1_p, tp2_p, tp1_fr, _ = compute_dynamic_exit_targets(
                                    direction, entry_p, stop_dist, sl_p, ext,
                                    o_i, h_i, l_i, c_i, atr_i, ema21_i, 1, False,
                                    is_gold=asset.is_gold, venue=asset.venue, is_big_fish=is_bf_init,
                                )
                                if (direction == 1 and c_i <= sl_p) or (direction == -1 and c_i >= sl_p):
                                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                                    gross = (fill_c - entry_p) * qty if direction == 1 else (entry_p - fill_c) * qty
                                    net = realized_partial + gross - qty * fill_c * fee_r
                                    equity += net
                                    trade_pnls.append(net)
                                    trade_rs.append(net / risk_usd)
                                    breakdown[sym] += 1
                                else:
                                    positions[sym] = {
                                        "dir": direction,
                                        "entry": entry_p,
                                        "stop_dist": stop_dist,
                                        "sl": sl_p,
                                        "tp1": tp1_p,
                                        "tp2": tp2_p,
                                        "tp1_frac": tp1_fr,
                                        "tp1_done": False,
                                        "bars_held": 1,
                                        "ext": ext,
                                        "qty": qty,
                                        "risk_usd": risk_usd,
                                        "realized_partial": realized_partial,
                                        "fee_rate": fee_r,
                                        "is_bf": is_bf_init,
                                        "stall_bars": 0,
                                    }
                    pending[sym] = 0

                elif pos is not None:
                    pos["bars_held"] += 1
                    direction = pos["dir"]
                    if (direction == 1 and bar["bf_l"]) or (direction == -1 and bar["bf_s"]):
                        pos["is_bf"] = True
                    sl_p = pos["sl"]
                    tp2_p = pos["tp2"]
                    sl_hit = (l_i <= sl_p) if direction == 1 else (h_i >= sl_p)
                    if sl_hit:
                        raw_exit = min(o_i, sl_p) if direction == 1 else max(o_i, sl_p)
                        fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - pos["entry"]) * pos["qty"] if direction == 1 else (pos["entry"] - fill_sl) * pos["qty"]
                        net = pos["realized_partial"] + gross - pos["qty"] * fill_sl * fee_r
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[sym] += 1
                        positions[sym] = None
                    elif tp2_p is not None and (
                        (h_i >= tp2_p * (1.0 + TP_PENETRATION_PCT)) if direction == 1 else (l_i <= tp2_p * (1.0 - TP_PENETRATION_PCT))
                    ):
                        fill_tp2 = max(o_i, tp2_p) if direction == 1 else min(o_i, tp2_p)
                        gross = (fill_tp2 - pos["entry"]) * pos["qty"] if direction == 1 else (pos["entry"] - fill_tp2) * pos["qty"]
                        net = pos["realized_partial"] + gross - pos["qty"] * fill_tp2 * maker_fee
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[sym] += 1
                        positions[sym] = None
                    else:
                        if (not pos["tp1_done"]) and pos["tp1"] is not None:
                            t1 = pos["tp1"]
                            if (h_i >= t1 * (1.0 + TP_PENETRATION_PCT)) if direction == 1 else (l_i <= t1 * (1.0 - TP_PENETRATION_PCT)):
                                fill_tp1 = max(o_i, t1) if direction == 1 else min(o_i, t1)
                                q_c = pos["qty"] * pos["tp1_frac"]
                                gp = (fill_tp1 - pos["entry"]) * q_c if direction == 1 else (pos["entry"] - fill_tp1) * q_c
                                pos["realized_partial"] += gp - q_c * fill_tp1 * maker_fee
                                pos["qty"] -= q_c
                                pos["tp1_done"] = True
                                pos["tp1"] = None
                        made_new = (h_i > pos["ext"]) if direction == 1 else (l_i < pos["ext"])
                        pos["stall_bars"] = 0 if made_new else (pos["stall_bars"] + 1)
                        pos["ext"] = max(pos["ext"], h_i) if direction == 1 else min(pos["ext"], l_i)
                        pos["sl"], pos["tp1"], pos["tp2"], pos["tp1_frac"], _ = compute_dynamic_exit_targets(
                            direction, pos["entry"], pos["stop_dist"], pos["sl"], pos["ext"],
                            o_i, h_i, l_i, c_i, atr_i, ema21_i, pos["bars_held"], pos["tp1_done"],
                            is_gold=asset.is_gold, venue=asset.venue, is_big_fish=pos["is_bf"],
                        )
                        stall_hit = chop_gear_applies(asset.is_gold, asset.venue) and (not pos["is_bf"]) and chop_stall_harvest_hit(
                            direction, pos["entry"], pos["stop_dist"], pos["ext"], c_i, pos["stall_bars"], is_gold=asset.is_gold
                        )
                        if stall_hit or (direction == 1 and c_i <= pos["sl"]) or (direction == -1 and c_i >= pos["sl"]):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - pos["entry"]) * pos["qty"] if direction == 1 else (pos["entry"] - fill_c) * pos["qty"]
                            net = pos["realized_partial"] + gross - pos["qty"] * fill_c * fee_r
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / pos["risk_usd"])
                            breakdown[sym] += 1
                            positions[sym] = None

                # Queue new signal on bar close for next bar Open
                if positions[sym] is None and step_i < n_ts - 1:
                    raw_dir = bar["sig"]
                    if raw_dir != 0:
                        allowed, _ = check_macro_and_funding_gate(
                            raw_dir, asset, bar["regime"], None,
                            chain_top_short=bool(bar.get("ch_top_s", False)),
                            chain_bot_long=bool(bar.get("ch_bot_l", False)),
                            bear_floor_bounce_long=bool(bar.get("bfb_l", False)),
                        )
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
                    unreal_total += pos["realized_partial"] + u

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
                net = pos["realized_partial"] + gross - pos["qty"] * fill_c * float(pos.get("fee_rate", TAKER_FEE))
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
        reg_col = "gold_macro_regime_lag1" if (asset.is_gold and "gold_macro_regime_lag1" in df.columns) else "macro_regime_lag1"
        bfl_col = "gold_bf_long" if (asset.is_gold and "gold_bf_long" in df.columns) else "big_fish_long"
        bfs_col = "gold_bf_short" if (asset.is_gold and "gold_bf_short" in df.columns) else "big_fish_short"
        has_bf_l = bfl_col in df.columns
        has_bf_s = bfs_col in df.columns
        chs_col = "gold_chain_top_short_lag1" if (asset.is_gold and "gold_chain_top_short_lag1" in df.columns) else "chain_top_short"
        chl_col = "gold_chain_bot_long_lag1" if (asset.is_gold and "gold_chain_bot_long_lag1" in df.columns) else "chain_bot_long"
        has_ch_s = chs_col in df.columns
        has_ch_l = chl_col in df.columns
        has_bfb_l = "bear_floor_bounce_long" in df.columns
        ts_arr = df["ts_ms"].to_numpy()
        o_arr = df["open"].to_numpy()
        h_arr = df["high"].to_numpy()
        l_arr = df["low"].to_numpy()
        c_arr = df["close"].to_numpy()
        atr_arr = df["atr14"].to_numpy()
        e21_arr = df["ema21"].to_numpy()
        reg_arr = df[reg_col].to_numpy()
        bfl_arr = df[bfl_col].to_numpy(dtype=bool) if has_bf_l else np.ones(len(df), dtype=bool)
        bfs_arr = df[bfs_col].to_numpy(dtype=bool) if has_bf_s else np.ones(len(df), dtype=bool)
        chs_arr = df[chs_col].to_numpy(dtype=bool) if has_ch_s else np.zeros(len(df), dtype=bool)
        chl_arr = df[chl_col].to_numpy(dtype=bool) if has_ch_l else np.zeros(len(df), dtype=bool)
        if asset.is_gold and asset.use_macro_chain_unlock and bool(asset.chop_strategy):
            gbfb = compute_gold_floor_bounce_mask(df)
            bfb_arr = gbfb
            bfl_arr = bfl_arr & (~gbfb)
        else:
            bfb_ok_asset = (not asset.is_gold) and (asset.venue == "OKX_SWAP") and (asset.chop_strategy == "D_BB_TrendPB") and has_bfb_l
            bfb_arr = (df["bear_floor_bounce_long"].to_numpy(dtype=bool) & (~bfl_arr)) if bfb_ok_asset else np.zeros(len(df), dtype=bool)
        lu: Dict[int, Dict[str, Any]] = {}
        for idx in range(WARMUP_BARS, len(df)):
            ts = int(ts_arr[idx])
            valid_ts_set.add(ts)
            lu[ts] = {
                "open": float(o_arr[idx]),
                "high": float(h_arr[idx]),
                "low": float(l_arr[idx]),
                "close": float(c_arr[idx]),
                "atr": float(atr_arr[idx]),
                "prev_atr": float(atr_arr[idx - 1]),
                "ema21": float(e21_arr[idx]),
                "regime": str(reg_arr[idx]),
                "sig": int(sigs[idx]),
                "bf_l": bool(bfl_arr[idx]),
                "bf_s": bool(bfs_arr[idx]),
                "prev_bf_l": bool(bfl_arr[idx - 1]),
                "prev_bf_s": bool(bfs_arr[idx - 1]),
                "ch_top_s": bool(chs_arr[idx]),
                "ch_bot_l": bool(chl_arr[idx]),
                "bfb_l": bool(bfb_arr[idx]),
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
                o_i, h_i, l_i, c_i, atr_i, ema21_i = (
                    bar["open"], bar["high"], bar["low"], bar["close"], bar["atr"], bar["ema21"]
                )
                last_close_map[slot_id] = c_i
                pos = positions[slot_id]

                if pos is None and pending[slot_id] != 0:
                    prev_atr = bar["prev_atr"]
                    fee_r = asset.fee_rate
                    if prev_atr > 0 and not math.isnan(prev_atr) and o_i > 0 and equity > 0:
                        direction = pending[slot_id]
                        entry_p = o_i * (1.0 + SLIPPAGE_PCT) if direction == 1 else o_i * (1.0 - SLIPPAGE_PCT)
                        used_notional = sum(
                            p["qty"] * last_close_map.get(s, p["entry"])
                            for s, p in positions.items()
                            if p is not None
                        )
                        avail_notional = max(0.0, equity * MAX_LEVERAGE - used_notional)
                        if asset.venue == "BINANCE_SPOT":
                            used_spot = sum(
                                p["qty"] * last_close_map.get(s, p["entry"])
                                for s, p in positions.items()
                                if p is not None and p.get("is_spot")
                            )
                            avail_notional = min(avail_notional, max(0.0, equity * qx.SPOT_MAX_LEVERAGE - used_spot))
                        qty, notional, _, risk_usd, stop_dist = compute_position_size(
                            equity, entry_p, prev_atr, risk_pct=risk_pct, max_leverage=asset.asset_max_leverage
                        )
                        if notional > avail_notional and entry_p > 0:
                            qty = avail_notional / entry_p
                            risk_usd = qty * stop_dist
                        sl_p = entry_p - stop_dist if direction == 1 else entry_p + stop_dist
                        if qty > 0 and risk_usd > 0 and sl_p > 0:
                            realized_partial = -qty * entry_p * fee_r
                            if (direction == 1 and l_i <= sl_p) or (direction == -1 and h_i >= sl_p):
                                fill_sl = sl_p * (1.0 - SLIPPAGE_PCT) if direction == 1 else sl_p * (1.0 + SLIPPAGE_PCT)
                                gross = (fill_sl - entry_p) * qty if direction == 1 else (entry_p - fill_sl) * qty
                                net = realized_partial + gross - qty * fill_sl * fee_r
                                equity += net
                                trade_pnls.append(net)
                                trade_rs.append(net / risk_usd)
                                breakdown[slot_id] += 1
                            else:
                                ext = max(entry_p, h_i) if direction == 1 else min(entry_p, l_i)
                                is_bf_init = bool(bar["prev_bf_l"] if direction == 1 else bar["prev_bf_s"])
                                sl_p, tp1_p, tp2_p, tp1_fr, _ = compute_dynamic_exit_targets(
                                    direction, entry_p, stop_dist, sl_p, ext,
                                    o_i, h_i, l_i, c_i, atr_i, ema21_i, 1, False,
                                    is_gold=asset.is_gold, venue=asset.venue, is_big_fish=is_bf_init,
                                )
                                if (direction == 1 and c_i <= sl_p) or (direction == -1 and c_i >= sl_p):
                                    fill_c = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                                    gross = (fill_c - entry_p) * qty if direction == 1 else (entry_p - fill_c) * qty
                                    net = realized_partial + gross - qty * fill_c * fee_r
                                    equity += net
                                    trade_pnls.append(net)
                                    trade_rs.append(net / risk_usd)
                                    breakdown[slot_id] += 1
                                else:
                                    positions[slot_id] = {
                                        "dir": direction,
                                        "entry": entry_p,
                                        "stop_dist": stop_dist,
                                        "sl": sl_p,
                                        "tp1": tp1_p,
                                        "tp2": tp2_p,
                                        "tp1_frac": tp1_fr,
                                        "tp1_done": False,
                                        "bars_held": 1,
                                        "ext": ext,
                                        "qty": qty,
                                        "risk_usd": risk_usd,
                                        "realized_partial": realized_partial,
                                        "fee_rate": fee_r,
                                        "is_spot": asset.venue == "BINANCE_SPOT",
                                        "is_bf": is_bf_init,
                                        "stall_bars": 0,
                                    }
                    pending[slot_id] = 0

                elif pos is not None:
                    pos["bars_held"] += 1
                    d = pos["dir"]
                    if (d == 1 and bar["bf_l"]) or (d == -1 and bar["bf_s"]):
                        pos["is_bf"] = True
                    sl_p = pos["sl"]
                    tp2_p = pos["tp2"]
                    fee_r = float(pos.get("fee_rate", TAKER_FEE))
                    maker_fee = fee_r if pos.get("is_spot") else MAKER_FEE
                    if (l_i <= sl_p) if d == 1 else (h_i >= sl_p):
                        raw_exit = min(o_i, sl_p) if d == 1 else max(o_i, sl_p)
                        fill_sl = raw_exit * (1.0 - SLIPPAGE_PCT) if d == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                        gross = (fill_sl - pos["entry"]) * pos["qty"] if d == 1 else (pos["entry"] - fill_sl) * pos["qty"]
                        net = pos["realized_partial"] + gross - pos["qty"] * fill_sl * fee_r
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[slot_id] += 1
                        positions[slot_id] = None
                    elif tp2_p is not None and (
                        (h_i >= tp2_p * (1.0 + TP_PENETRATION_PCT)) if d == 1 else (l_i <= tp2_p * (1.0 - TP_PENETRATION_PCT))
                    ):
                        fill_tp2 = max(o_i, tp2_p) if d == 1 else min(o_i, tp2_p)
                        gross = (fill_tp2 - pos["entry"]) * pos["qty"] if d == 1 else (pos["entry"] - fill_tp2) * pos["qty"]
                        net = pos["realized_partial"] + gross - pos["qty"] * fill_tp2 * maker_fee
                        equity += net
                        trade_pnls.append(net)
                        trade_rs.append(net / pos["risk_usd"])
                        breakdown[slot_id] += 1
                        positions[slot_id] = None
                    else:
                        if (not pos["tp1_done"]) and pos["tp1"] is not None:
                            t1 = pos["tp1"]
                            if (h_i >= t1 * (1.0 + TP_PENETRATION_PCT)) if d == 1 else (l_i <= t1 * (1.0 - TP_PENETRATION_PCT)):
                                fill_tp1 = max(o_i, t1) if d == 1 else min(o_i, t1)
                                q_c = pos["qty"] * pos["tp1_frac"]
                                gp = (fill_tp1 - pos["entry"]) * q_c if d == 1 else (pos["entry"] - fill_tp1) * q_c
                                pos["realized_partial"] += gp - q_c * fill_tp1 * maker_fee
                                pos["qty"] -= q_c
                                pos["tp1_done"] = True
                                pos["tp1"] = None
                        made_new = (h_i > pos["ext"]) if d == 1 else (l_i < pos["ext"])
                        pos["stall_bars"] = 0 if made_new else (pos["stall_bars"] + 1)
                        pos["ext"] = max(pos["ext"], h_i) if d == 1 else min(pos["ext"], l_i)
                        pos["sl"], pos["tp1"], pos["tp2"], pos["tp1_frac"], _ = compute_dynamic_exit_targets(
                            d, pos["entry"], pos["stop_dist"], pos["sl"], pos["ext"],
                            o_i, h_i, l_i, c_i, atr_i, ema21_i, pos["bars_held"], pos["tp1_done"],
                            is_gold=asset.is_gold, venue=asset.venue, is_big_fish=pos["is_bf"],
                        )
                        stall_hit = chop_gear_applies(asset.is_gold, asset.venue) and (not pos["is_bf"]) and chop_stall_harvest_hit(
                            d, pos["entry"], pos["stop_dist"], pos["ext"], c_i, pos["stall_bars"], is_gold=asset.is_gold
                        )
                        if stall_hit or (d == 1 and c_i <= pos["sl"]) or (d == -1 and c_i >= pos["sl"]):
                            fill_c = c_i * (1.0 - SLIPPAGE_PCT) if d == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                            gross = (fill_c - pos["entry"]) * pos["qty"] if d == 1 else (pos["entry"] - fill_c) * pos["qty"]
                            net = pos["realized_partial"] + gross - pos["qty"] * fill_c * fee_r
                            equity += net
                            trade_pnls.append(net)
                            trade_rs.append(net / pos["risk_usd"])
                            breakdown[slot_id] += 1
                            positions[slot_id] = None

                if positions[slot_id] is None and step_i < n_ts - 1:
                    raw_dir = bar["sig"]
                    if asset.long_only and raw_dir == -1:
                        raw_dir = 0
                    if raw_dir != 0:
                        allowed, _ = check_macro_and_funding_gate(
                            raw_dir, asset, bar["regime"], None,
                            chain_top_short=bool(bar.get("ch_top_s", False)),
                            chain_bot_long=bool(bar.get("ch_bot_l", False)),
                            bear_floor_bounce_long=bool(bar.get("bfb_l", False)),
                        )
                        if allowed:
                            pending[slot_id] = raw_dir
                        else:
                            blocked += 1

            unreal_total = 0.0
            for slot_id, pos in positions.items():
                if pos is not None and slot_id in last_close_map:
                    c_cur = last_close_map[slot_id]
                    u = (c_cur - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - c_cur) * pos["qty"]
                    unreal_total += pos["realized_partial"] + u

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
                fee_r = float(pos.get("fee_rate", TAKER_FEE))
                fill_c = c_last * (1.0 - SLIPPAGE_PCT) if pos["dir"] == 1 else c_last * (1.0 + SLIPPAGE_PCT)
                gross = (fill_c - pos["entry"]) * pos["qty"] if pos["dir"] == 1 else (pos["entry"] - fill_c) * pos["qty"]
                net = pos["realized_partial"] + gross - pos["qty"] * fill_c * fee_r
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
    bstocks_rows: Optional[List[Dict[str, str]]] = None,
    latest_prices: Optional[Dict[str, float]] = None,
    deep_pb_rows: Optional[List[Dict[str, str]]] = None,
    lead_inflect_rows: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Aggregate real forward-test ledger metrics (realized + live open uPnL) for an arena portfolio."""
    scale = (float(portfolio_cfg["risk_pct"]) / RISK_PCT) if RISK_PCT > 0 else 1.0
    member_slots = set(portfolio_cfg["slots"])
    px_map = latest_prices or {}

    closed_pnls: List[float] = []
    closed_rs: List[float] = []
    open_labels: List[str] = []
    open_upnl_usd = 0.0
    open_long = 0
    open_short = 0

    sleeve_pairs = (
        ("TREND", trend_rows),
        ("SQUEEZE", squeeze_rows),
        ("EXPANSION", expansion_rows or []),
        ("BSTOCKS", bstocks_rows or []),
        ("DEEP_PB", deep_pb_rows or []),
        ("LEAD_INFLECT", lead_inflect_rows or []),
    )
    for sleeve_tag, rows in sleeve_pairs:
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
                elif sleeve_tag == "BSTOCKS":
                    short_tag = "美股現貨"
                elif sleeve_tag == "LEAD_INFLECT":
                    short_tag = "原版對照"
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
                dir_zh = "做多" if dir_v == "LONG" else "做空"
                if dir_v == "LONG":
                    open_long += 1
                elif dir_v == "SHORT":
                    open_short += 1
                if sym in px_map and r.get("entry_price") and r.get("qty"):
                    ep = float(r["entry_price"])
                    qf = float(r["qty"])
                    cp = float(px_map[sym])
                    part_p = float(r.get("partial_pnl_usd") or 0.0)
                    raw_u = part_p + ((cp - ep) * qf if dir_v == "LONG" else (ep - cp) * qf)
                    open_upnl_usd += raw_u * scale
                open_labels.append(f"{sym}({short_tag}·{dir_zh})")

    n_closed = len(closed_pnls)
    wins = sum(1 for p in closed_pnls if p > 0)
    wr = (wins / n_closed * 100.0) if n_closed > 0 else 0.0
    return {
        "closed_trades": n_closed,
        "wins": wins,
        "win_rate_pct": wr,
        "realized_pnl_usd": sum(closed_pnls),
        "realized_r": sum(closed_rs),
        "open_upnl_usd": open_upnl_usd,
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
    "initial_qty",
    "dynamic_tp1",
    "dynamic_tp2",
    "tp1_hit",
    "partial_pnl_usd",
    "sl_stage",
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
    asset_fees: Optional[Dict[str, float]] = None,
    blackout: Optional[BlackoutStatus] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Reconcile all OPEN rows against confirmed 4H bars strictly AFTER entry_ts_ms,
    plus intraday patrol on the active unconfirmed 4H bar:
    - Recomputes Pure-Technical Dynamic Stop-Loss (2.5x ATR base + 18-bar stagnation tightening
      + Gold climax reversal lock) and Dual-Stage Dynamic Take-Profit (TP1 partial + TP2 blow-off full)
      strictly on surviving confirmed bars (zero-repaint).
    - Immediately settles at bar close if a newly ratcheted stop is crossed by bar close.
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
        fee_rate = (asset_fees or {}).get(sym, TAKER_FEE)
        inst_str = str(row.get("inst_id", ""))
        is_gold = (sym == "GOLD")
        venue = "BINANCE_SPOT" if (inst_str.endswith("USDT") and "-" not in inst_str) else "OKX_SWAP"
        maker_fee = fee_rate if venue == "BINANCE_SPOT" else MAKER_FEE

        direction = 1 if row.get("direction") == "LONG" else -1
        entry_ts_ms = int(float(row["entry_ts_ms"]))
        entry_price = float(row["entry_price"])
        init_sl = float(row["initial_sl"])
        init_qty = float(row.get("initial_qty") or row["qty"])
        row["initial_qty"] = f"{init_qty:.6f}"
        qty_rem = init_qty
        stop_dist = abs(entry_price - init_sl)
        risk_usd = float(row["risk_usd"]) if row.get("risk_usd") else stop_dist * init_qty
        fr_events = (funding_histories or {}).get(sym) or []

        # Seed initial dynamic TP1 & TP2 from entry bar (with Spatiotemporal Dual-Gear state)
        use_chop = chop_gear_applies(is_gold, venue)
        bfl_col = "gold_bf_long" if is_gold else "big_fish_long"
        bfs_col = "gold_bf_short" if is_gold else "big_fish_short"
        eb_sub = df[df["ts_ms"] <= entry_ts_ms]
        eb = eb_sub.iloc[-1] if not eb_sub.empty else df.iloc[0]
        eb_bfl = bool(eb[bfl_col]) if bfl_col in eb else True
        eb_bfs = bool(eb[bfs_col]) if bfs_col in eb else (not is_gold)
        if is_gold and direction == 1:
            gbfb_mask = compute_gold_floor_bounce_mask(df)
            eb_pos = df.index.get_loc(eb_sub.index[-1]) if not eb_sub.empty else 0
            if row.get("strategy") == "D_GoldFloorBounce" or (not eb_sub.empty and bool(gbfb_mask[eb_pos])):
                eb_bfl = False
        is_bf_pos = live_big_fish(direction, eb_bfl, eb_bfs, is_gold=is_gold) if use_chop else True
        _, tp1_cur, tp2_cur, tp1_frac, sl_stage = compute_dynamic_exit_targets(
            direction, entry_price, stop_dist, init_sl, entry_price,
            float(eb["open"]), float(eb["high"]), float(eb["low"]), float(eb["close"]),
            float(eb["atr14"]), float(eb["ema21"]), 0, False,
            is_gold=is_gold, venue=venue, is_big_fish=is_bf_pos,
        )

        # Replay deterministically over every confirmed bar strictly after entry bar
        sub = df[df["ts_ms"] > entry_ts_ms].sort_values("ts_ms")
        trail_sl = init_sl
        ext_price = entry_price
        acc_funding = 0.0
        entry_fee_total = init_qty * entry_price * fee_rate
        partial_gross = 0.0
        partial_exit_fee = 0.0
        tp1_done = False
        bars_held = 0
        stall_bars = 0
        last_settled_ts = entry_ts_ms + 14_400_000
        closed_hit = False

        def _finalize_close(exit_tw: str, fill_px: float, exit_fee_rate: float, reason_code: str) -> None:
            gross_rem = (fill_px - entry_price) * qty_rem if direction == 1 else (entry_price - fill_px) * qty_rem
            total_fee = entry_fee_total + partial_exit_fee + qty_rem * fill_px * exit_fee_rate
            net_pnl = partial_gross + gross_rem - total_fee + acc_funding
            r_mult = (net_pnl / risk_usd) if risk_usd > 0 else 0.0
            p_tag = f" | TP1_PARTIAL_DONE" if tp1_done else ""
            fr_tag = f" | FUNDING=${acc_funding:+.2f}" if abs(acc_funding) >= 0.005 else ""

            row["status"] = "CLOSED"
            row["qty"] = f"{init_qty:.6f}"
            row["trailing_sl"] = f"{trail_sl:.{d}f}"
            row["extreme_price"] = f"{ext_price:.{d}f}"
            row["dynamic_tp1"] = ""
            row["dynamic_tp2"] = ""
            row["tp1_hit"] = "1" if tp1_done else "0"
            row["partial_pnl_usd"] = ""
            row["sl_stage"] = sl_stage
            row["exit_time_tw"] = exit_tw
            row["exit_price"] = f"{fill_px:.{d}f}"
            row["fee_usd"] = f"{total_fee:.2f}"
            row["realized_pnl_usd"] = f"{net_pnl:.2f}"
            row["realized_r"] = f"{r_mult:+.2f}"
            row["last_updated_tw"] = updated_tw
            row["notes"] = f"CLOSED: {reason_code}{p_tag}{fr_tag}"
            newly_closed.append(row)
            logger.info(
                "  Auto-settled %s %s (%s) [%s]: exit=%s, net_pnl=$%+.2f (%+.2fR)",
                sym, row["direction"], row["signal_id"], reason_code, row["exit_price"], net_pnl, r_mult,
            )

        for _, bar in sub.iterrows():
            bars_held += 1
            if use_chop:
                b_bfl = bool(bar[bfl_col]) if bfl_col in bar else True
                b_bfs = bool(bar[bfs_col]) if bfs_col in bar else (not is_gold)
                if active_radar_override(is_gold) != "AUTO":
                    is_bf_pos = live_big_fish(direction, b_bfl, b_bfs, is_gold=is_gold)
                elif (not (is_gold and direction == 1 and row.get("strategy") == "D_GoldFloorBounce")) and (
                    (direction == 1 and b_bfl) or (direction == -1 and b_bfs)
                ):
                    is_bf_pos = True
            b_open_ts = int(bar["ts_ms"])
            b_close_ts = b_open_ts + 14_400_000
            o_i = float(bar["open"])
            h_i = float(bar["high"])
            l_i = float(bar["low"])
            c_i = float(bar["close"])
            atr_i = float(bar["atr14"])
            ema21_i = float(bar["ema21"])

            # 1) STRICT SL-FIRST check against current trailing_sl
            hit = (l_i <= trail_sl) if direction == 1 else (h_i >= trail_sl)
            if hit:
                raw_exit = min(o_i, trail_sl) if direction == 1 else max(o_i, trail_sl)
                fill_exit = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                _finalize_close(fmt_tw(bar["close_time_utc"]), fill_exit, fee_rate, "DYNAMIC_TRAIL_STOP")
                closed_hit = True
                break

            # 2) Dynamic TP2 (100% Full Climax Limit Exit)
            tp2_hit = tp2_cur is not None and (
                (h_i >= tp2_cur * (1.0 + TP_PENETRATION_PCT))
                if direction == 1
                else (l_i <= tp2_cur * (1.0 - TP_PENETRATION_PCT))
            )
            if tp2_hit and tp2_cur is not None:
                fill_tp2 = max(o_i, tp2_cur) if direction == 1 else min(o_i, tp2_cur)
                if fr_events:
                    for ft, fr_rate in fr_events:
                        if b_open_ts < ft <= b_close_ts:
                            acc_funding += -(qty_rem * c_i * fr_rate) if direction == 1 else +(qty_rem * c_i * fr_rate)
                _finalize_close(fmt_tw(bar["close_time_utc"]), fill_tp2, maker_fee, "DYNAMIC_CLIMAX_TP2")
                closed_hit = True
                break

            # 3) Dynamic TP1 (Partial Limit Harvest)
            if (not tp1_done) and tp1_cur is not None:
                tp1_reached = (
                    (h_i >= tp1_cur * (1.0 + TP_PENETRATION_PCT))
                    if direction == 1
                    else (l_i <= tp1_cur * (1.0 - TP_PENETRATION_PCT))
                )
                if tp1_reached:
                    fill_tp1 = max(o_i, tp1_cur) if direction == 1 else min(o_i, tp1_cur)
                    q_close = qty_rem * tp1_frac
                    partial_gross += (fill_tp1 - entry_price) * q_close if direction == 1 else (entry_price - fill_tp1) * q_close
                    partial_exit_fee += q_close * fill_tp1 * maker_fee
                    qty_rem -= q_close
                    tp1_done = True
                    tp1_cur = None

            # Accrue realized funding settlements inside (b_open_ts, b_close_ts] on surviving qty_rem
            if fr_events:
                for ft, fr_rate in fr_events:
                    if b_open_ts < ft <= b_close_ts:
                        acc_funding += -(qty_rem * c_i * fr_rate) if direction == 1 else +(qty_rem * c_i * fr_rate)
            last_settled_ts = b_close_ts

            # 4) Ratchet Dynamic SL & Recompute Dynamic TP1/TP2 strictly in favor of trade
            if atr_i > 0 and not math.isnan(atr_i):
                made_new_ext = (h_i > ext_price) if direction == 1 else (l_i < ext_price)
                stall_bars = 0 if made_new_ext else (stall_bars + 1)
                ext_price = max(ext_price, h_i) if direction == 1 else min(ext_price, l_i)
                trail_sl, tp1_cur, tp2_cur, tp1_frac, sl_stage = compute_dynamic_exit_targets(
                    direction, entry_price, stop_dist, trail_sl, ext_price,
                    o_i, h_i, l_i, c_i, atr_i, ema21_i, bars_held, tp1_done,
                    is_gold=is_gold, venue=venue, is_big_fish=is_bf_pos,
                )

                # Stall-in-Profit Auto-Harvest (Crypto 6 bars >= +0.60R | Gold tactical 4 bars >= +0.42R)
                if use_chop and (not is_bf_pos) and chop_stall_harvest_hit(
                    direction, entry_price, stop_dist, ext_price, c_i, stall_bars, is_gold=is_gold
                ):
                    fill_exit = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                    stall_reason = "GOLD_TACTICAL_STALL_TP" if is_gold else "CHOP_STALL_TAKE_PROFIT"
                    _finalize_close(fmt_tw(bar["close_time_utc"]), fill_exit, fee_rate, stall_reason)
                    closed_hit = True
                    break

                # Close-Breach check: if bar close already crossed newly ratcheted stop, settle at close
                close_breached = (c_i <= trail_sl) if direction == 1 else (c_i >= trail_sl)
                if close_breached:
                    fill_exit = c_i * (1.0 - SLIPPAGE_PCT) if direction == 1 else c_i * (1.0 + SLIPPAGE_PCT)
                    _finalize_close(fmt_tw(bar["close_time_utc"]), fill_exit, fee_rate, "DYNAMIC_CLOSE_BREACH")
                    closed_hit = True
                    break

        if not closed_hit:
            # Preserve monotonic ratchet even if historical bar window shifted
            prev_sl_stage = str(row.get("sl_stage") or "")
            computed_trail = trail_sl
            prev_trail = float(row["trailing_sl"]) if row.get("trailing_sl") else trail_sl
            trail_sl = max(trail_sl, prev_trail) if direction == 1 else min(trail_sl, prev_trail)
            if prev_sl_stage == PRE_EVENT_SHIELD_STAGE and (
                (direction == 1 and prev_trail > computed_trail)
                or (direction == -1 and prev_trail < computed_trail)
            ):
                sl_stage = PRE_EVENT_SHIELD_STAGE

            # Intraday patrol on active unconfirmed 4H candle (SL-first -> pre-placed Limit TP2 -> pre-placed Limit TP1)
            ab = (active_bars or {}).get(sym)
            if ab is not None and int(ab["ts_ms"]) > entry_ts_ms:
                ab_o = float(ab["open"])
                ab_h = float(ab["high"])
                ab_l = float(ab["low"])
                intraday_sl_hit = (ab_l <= trail_sl) if direction == 1 else (ab_h >= trail_sl)
                if intraday_sl_hit:
                    raw_exit = min(ab_o, trail_sl) if direction == 1 else max(ab_o, trail_sl)
                    fill_exit = raw_exit * (1.0 - SLIPPAGE_PCT) if direction == 1 else raw_exit * (1.0 + SLIPPAGE_PCT)
                    if fr_events:
                        for ft, fr_rate in fr_events:
                            if last_settled_ts < ft <= now_ms:
                                acc_funding += -(qty_rem * fill_exit * fr_rate) if direction == 1 else +(qty_rem * fill_exit * fr_rate)
                    _finalize_close(updated_tw, fill_exit, fee_rate, "INTRADAY_DYNAMIC_TRAIL_STOP")
                    closed_hit = True
                elif tp2_cur is not None and (
                    (ab_h >= tp2_cur * (1.0 + TP_PENETRATION_PCT))
                    if direction == 1
                    else (ab_l <= tp2_cur * (1.0 - TP_PENETRATION_PCT))
                ):
                    fill_tp2 = max(ab_o, tp2_cur) if direction == 1 else min(ab_o, tp2_cur)
                    if fr_events:
                        for ft, fr_rate in fr_events:
                            if last_settled_ts < ft <= now_ms:
                                acc_funding += -(qty_rem * fill_tp2 * fr_rate) if direction == 1 else +(qty_rem * fill_tp2 * fr_rate)
                    _finalize_close(updated_tw, fill_tp2, maker_fee, "INTRADAY_DYNAMIC_CLIMAX_TP2")
                    closed_hit = True
                elif (not tp1_done) and tp1_cur is not None and (
                    (ab_h >= tp1_cur * (1.0 + TP_PENETRATION_PCT))
                    if direction == 1
                    else (ab_l <= tp1_cur * (1.0 - TP_PENETRATION_PCT))
                ):
                    fill_tp1 = max(ab_o, tp1_cur) if direction == 1 else min(ab_o, tp1_cur)
                    q_close = qty_rem * tp1_frac
                    partial_gross += (fill_tp1 - entry_price) * q_close if direction == 1 else (entry_price - fill_tp1) * q_close
                    partial_exit_fee += q_close * fill_tp1 * maker_fee
                    qty_rem -= q_close
                    tp1_done = True
                    tp1_cur = None
                    if is_gold and (not is_bf_pos):
                        fl_g = (entry_price + GOLD_TACTICAL_POST_TP1_FLOOR_R * stop_dist) if direction == 1 else (entry_price - GOLD_TACTICAL_POST_TP1_FLOOR_R * stop_dist)
                        trail_sl = max(trail_sl, fl_g) if direction == 1 else min(trail_sl, fl_g)
                        sl_stage = "🐟黃金已收半倉鎖盈"
                    elif is_gold:
                        fl = (entry_price + 0.15 * stop_dist) if direction == 1 else (entry_price - 0.15 * stop_dist)
                        trail_sl = max(trail_sl, fl) if direction == 1 else min(trail_sl, fl)
                        sl_stage = "已減倉35%保本鎖利"
                    elif use_chop and (not is_bf_pos):
                        fl_c = (entry_price + CHOP_POST_TP1_FLOOR_R * stop_dist) if direction == 1 else (entry_price - CHOP_POST_TP1_FLOOR_R * stop_dist)
                        trail_sl = max(trail_sl, fl_c) if direction == 1 else min(trail_sl, fl_c)
                        sl_stage = "🐟已減半鎖淨賺"
                    else:
                        sl_stage = f"已減倉{int(round(tp1_frac * 100))}%續抱"

        if not closed_hit:
            if blackout is not None and blackout.is_blackout and stop_dist > 0:
                ab_cur = (active_bars or {}).get(sym)
                if ab_cur is not None and int(ab_cur.get("ts_ms", 0)) > entry_ts_ms and float(ab_cur.get("close", 0.0)) > 0:
                    ref_px = float(ab_cur["close"])
                else:
                    ref_px = float(df.iloc[-1]["close"])
                cur_r = ((ref_px - entry_price) if direction == 1 else (entry_price - ref_px)) / stop_dist
                if cur_r >= PRE_EVENT_SHIELD_MIN_R:
                    be_buf = max(entry_price * (2.0 * fee_rate + SLIPPAGE_PCT), PRE_EVENT_SHIELD_LOCK_R * stop_dist)
                    shield_sl = (entry_price + be_buf) if direction == 1 else (entry_price - be_buf)
                    tightened = (
                        (shield_sl < ref_px and shield_sl > trail_sl)
                        if direction == 1
                        else (shield_sl > ref_px and shield_sl < trail_sl)
                    )
                    if tightened:
                        trail_sl = shield_sl
                        sl_stage = PRE_EVENT_SHIELD_STAGE
                        cur_notes = str(row.get("notes") or "")
                        if "PRE_EVENT_BE_SHIELD" not in cur_notes:
                            ev_lbl = blackout.active_event.display_title if blackout.active_event else "USD_EVENT"
                            row["notes"] = (f"{cur_notes} | PRE_EVENT_BE_SHIELD({ev_lbl})" if cur_notes else f"PRE_EVENT_BE_SHIELD({ev_lbl})")
                        logger.info(
                            "  🛡️ Pre-Event Breakeven Shield armed for %s %s (%s): cur_r=%+.2fR -> SL tightened to %.*f",
                            sym, row["direction"], row["signal_id"], cur_r, d, trail_sl,
                        )
            closed_frac = (init_qty - qty_rem) / init_qty if init_qty > 0 else 0.0
            partial_net = (partial_gross - entry_fee_total * closed_frac - partial_exit_fee) if tp1_done else 0.0
            row["qty"] = f"{qty_rem:.6f}"
            row["notional_usd"] = f"{qty_rem * entry_price:.2f}"
            row["trailing_sl"] = f"{trail_sl:.{d}f}"
            row["extreme_price"] = f"{ext_price:.{d}f}"
            row["dynamic_tp1"] = f"{tp1_cur:.{d}f}" if (not tp1_done and tp1_cur is not None) else ""
            row["dynamic_tp2"] = f"{tp2_cur:.{d}f}" if tp2_cur is not None else ""
            row["tp1_hit"] = "1" if tp1_done else "0"
            row["partial_pnl_usd"] = f"{partial_net:.2f}" if tp1_done else "0.00"
            row["sl_stage"] = sl_stage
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
            "initial_qty": f"{s.position_qty:.6f}",
            "dynamic_tp1": f"{s.tp1_price:.{d}f}" if s.tp1_price is not None else "",
            "dynamic_tp2": f"{s.tp2_price:.{d}f}" if s.tp2_price is not None else "",
            "tp1_hit": "0",
            "partial_pnl_usd": "0.00",
            "sl_stage": s.sl_stage or "2.5x ATR 吊燈",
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
    strategy_override: Optional[str] = None,
) -> Tuple[int, str, str]:
    """
    IS-Calibrated Zero-Lookahead Dual-Track Signal Confidence Score (0-100):
    Calibrated on 2-year 11-asset IS (zero OOS leakage; only IS PF guard is checked, never OOS metrics):
      - Deep Pullback / Floor Bounce (`D_BB_TrendPB`, `D_EMA50_DeepPB`, `D_GoldFloorBounce`):
          1) Volume absorption (0-38): rewards >=1.75x true capitulation/absorption; penalizes <0.75x thin bounces.
          2) Signed pullback depth vs EMA21 in ATR (0-34): rewards buying below / shorting above EMA21; penalizes chasing.
          3) Macro & 8H-normalized funding tailwind (0-28): 18 macro + 10 funding (6 neutral when unavailable).
      - Right-Side Pullback (`B_RightPullback`):
          1) Volume confirmation (0-38).
          2) Launch tightness to EMA21 & close quality (0-32): rewards tight breakout back into trend direction.
          3) Macro & 8H-normalized funding tailwind (0-28).
      - Breakout Track (`A_Donchian`, `C_VolSqueeze`, `H_DC20_SQZ`):
          1) Controlled breakout volume (0-40): sweet-spot 1.15~1.75x highest; penalizes >2.5x climax traps.
          2) Close quality & healthy extension (0-32): rewards solid directional close (0.60~0.90) & 1.2~2.4 ATR.
          3) Macro & 8H-normalized funding tailwind (0-28).
    Grades: S (>=82), A (70-81), B (58-69), C (<58).
    """
    eff_strat = strategy_override or asset.strategy
    tags: List[str] = []

    raw_vr = bar_row.get("vol_ratio", np.nan)
    vol_r = float(raw_vr) if (raw_vr is not None and not pd.isna(raw_vr)) else 1.0
    o_p = float(bar_row["open"])
    h_p = float(bar_row["high"])
    l_p = float(bar_row["low"])
    c_p = float(bar_row["close"])
    e21 = float(bar_row["ema21"])
    atr = max(float(bar_row["atr14"]), 1e-9)
    ext_atr = abs(c_p - e21) / atr
    pb_depth = ((e21 - c_p) / atr) if direction == 1 else ((c_p - e21) / atr)
    rng = max(h_p - l_p, 1e-9)
    cloc = ((c_p - l_p) / rng) if direction == 1 else ((h_p - c_p) / rng)
    _ = o_p

    if eff_strat in ("B_RightPullback", "D_BB_TrendPB", "D_EMA50_DeepPB", "D_GoldFloorBounce"):
        if 1.75 <= vol_r <= 2.50:
            p1 = 38
            tags.append(f"放量承接確認 {vol_r:.1f}x")
        elif vol_r > 2.50:
            p1 = 35
            tags.append(f"強量換手吸籌 {vol_r:.1f}x")
        elif 1.15 <= vol_r < 1.75:
            p1 = 30
            tags.append(f"溫和放量確認 {vol_r:.1f}x")
        elif 0.75 <= vol_r < 1.15:
            p1 = 22
            tags.append(f"量能合格 {vol_r:.1f}x")
        else:
            p1 = 10
            tags.append(f"縮量偏弱 {vol_r:.1f}x")

        if eff_strat == "B_RightPullback":
            if ext_atr <= 1.2 and cloc >= 0.55:
                p2 = 32
                tags.append(f"貼近EMA21紮實起爆({ext_atr:.1f}ATR)")
            elif ext_atr <= 2.0 and cloc >= 0.45:
                p2 = 24
                tags.append(f"健康右側回踩({ext_atr:.1f}ATR)")
            else:
                p2 = 12
                tags.append(f"乖離過大或收盤偏弱({ext_atr:.1f}ATR)")
        else:
            if pb_depth >= 1.5:
                p2 = 34
                tags.append(f"深乖離彈性佳({pb_depth:+.1f}ATR)")
            elif pb_depth >= 0.6:
                p2 = 27
                tags.append(f"健康回踩空間({pb_depth:+.1f}ATR)")
            elif pb_depth >= -0.3:
                p2 = 21
                tags.append(f"均線附近回踩({pb_depth:+.1f}ATR)")
            else:
                p2 = 10
                tags.append(f"偏離均線防追價({pb_depth:+.1f}ATR)")
    else:
        if 1.15 <= vol_r <= 1.75:
            p1 = 40
            tags.append(f"健康放量起爆 {vol_r:.1f}x")
        elif (0.75 <= vol_r < 1.15) or (1.75 < vol_r <= 2.50):
            p1 = 32
            tags.append(f"量能確認 {vol_r:.1f}x")
        elif vol_r < 0.75:
            p1 = 16
            tags.append(f"縮量偏弱 {vol_r:.1f}x")
        else:
            p1 = 10
            tags.append(f"爆量高潮防誘盤 {vol_r:.1f}x")

        if 0.60 <= cloc <= 0.90 and 1.2 <= ext_atr <= 2.4:
            p2 = 32
            tags.append("收盤紮實乖離健康")
        elif cloc >= 0.55:
            p2 = 24
            tags.append("收盤合格")
        else:
            p2 = 12
            tags.append("長影線警戒")

    if asset.is_gold:
        is_with_macro = (direction == 1 and macro_regime == "GOLD_BULL") or (direction == -1 and macro_regime == "GOLD_BEAR")
        is_neutral_macro = (macro_regime == "GOLD_NEUTRAL")
        if is_with_macro:
            macro_pts = 18
            tags.append("順黃金宏觀")
        elif is_neutral_macro:
            macro_pts = 13
            tags.append("黃金宏觀中性")
        else:
            macro_pts = 7
            tags.append("逆黃金宏觀")
    else:
        is_with_macro = (direction == 1 and macro_regime == "RISK_ON") or (direction == -1 and macro_regime == "RISK_OFF")
        if is_with_macro:
            macro_pts = 18
            tags.append("順總經")
        elif macro_regime == "NEUTRAL":
            macro_pts = 13
            tags.append("總經中性")
        else:
            macro_pts = 7
            tags.append("獨立逆總經")

    if asset.is_gold or live_funding is None or math.isnan(live_funding):
        fund_pts = 6
    elif (direction == 1 and live_funding <= 0.0) or (direction == -1 and live_funding >= 0.0001):
        fund_pts = 10
        tags.append("費率順風")
    elif (direction == 1 and live_funding >= 0.0003) or (direction == -1 and live_funding <= -0.0002):
        fund_pts = 2
        tags.append("費率偏擠")
    else:
        fund_pts = 7

    if EXPANSION_COIN_META.get(asset.symbol, {}).get("tier_cls") == "badge-amber":
        tags.append("留意盤口深度")

    total_score = int(max(0, min(100, p1 + p2 + macro_pts + fund_pts)))
    if backtest_pair is not None and backtest_pair.is_metrics.trades >= 5 and backtest_pair.is_metrics.profit_factor < 1.0:
        total_score = min(total_score, 57)
        tags.append("IS樣本偏弱(PF<1)")
    if total_score >= 82:
        grade = "S"
    elif total_score >= 70:
        grade = "A"
    elif total_score >= 58:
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
    vix_snap: Optional[qx.VixSnapshot] = None,
    spread_bps: Optional[float] = None,
    next_earnings_str: str = "",
) -> LiveSignal:
    latest = df.iloc[-1]
    close_p = float(latest["close"])
    atr14 = float(latest["atr14"])
    ema21 = float(latest["ema21"])
    ema50 = float(latest["ema50"])
    ema100 = float(latest["ema100"])
    rsi14 = float(latest["rsi14"])
    open_ts_ms = int(latest["ts_ms"])
    if asset.is_gold and "gold_macro_regime_lag1" in latest:
        bar_macro_regime = str(latest.get("gold_macro_regime_lag1") or "GOLD_NEUTRAL")
        bar_macro_score = float(latest.get("gold_macro_score_lag1", 0.0))
    else:
        bar_macro_regime = str(latest.get("macro_regime_lag1") or macro_snap.lag1_regime)
        bar_macro_score = float(latest.get("macro_score_lag1", macro_snap.lag1_score))
    gold_tactical_hint = compute_gold_tactical_pullback_hint(df, bar_macro_regime, blackout) if asset.is_gold else ""

    hist_wr = float(backtest_pair.oos_metrics.win_rate_pct) if backtest_pair is not None else None
    hist_pf = float(backtest_pair.oos_metrics.profit_factor) if backtest_pair is not None else None
    hist_payoff = float(backtest_pair.oos_metrics.payoff_ratio) if backtest_pair is not None else None

    bfl_key_g = "gold_bf_long" if asset.is_gold else "big_fish_long"
    bfs_key_g = "gold_bf_short" if asset.is_gold else "big_fish_short"
    use_chop_g = chop_gear_applies(asset.is_gold, asset.venue)
    eff_bf_l = live_big_fish(1, bool(latest.get(bfl_key_g, True)), bool(latest.get(bfs_key_g, not asset.is_gold)), is_gold=asset.is_gold) if use_chop_g else True
    eff_bf_s = live_big_fish(-1, bool(latest.get(bfl_key_g, True)), bool(latest.get(bfs_key_g, not asset.is_gold)), is_gold=asset.is_gold) if use_chop_g else True
    entry_gear_zh = _format_active_entry_gear_zh(asset, eff_bf_l, eff_bf_s)
    if asset.is_gold:
        if (not eff_bf_l) and (not eff_bf_s):
            entry_gear_zh = "🐟 黃金震盪區間檔｜開倉：底部超賣快多／反彈EMA50高空｜止盈：0.48R減半·1.45R全平·4根停滯收割"
        elif eff_bf_l and eff_bf_s:
            entry_gear_zh = "🐋 黃金雙向大魚檔｜開倉：COMEX突破(20)+蓄力｜止盈：1.4R減35%·3.2R全平·2.5x ATR吊燈"
        elif eff_bf_l and (not eff_bf_s):
            entry_gear_zh = "⚖️ 黃金非對稱檔｜多單🐋突破大魚(1.4R/3.2R) ／ 空單🐟EMA50高空(0.48R收割)"
        else:
            entry_gear_zh = "⚖️ 黃金非對稱檔｜空單🐋破位大魚(1.4R/3.2R) ／ 多單🐟震盪低接(0.48R收割)"

    gold_range_hint = ""
    if (
        asset.is_gold
        and (not asset.watch_only)
        and (not eff_bf_l)
        and (not eff_bf_s)
        and bool(latest.get("gold_floor_guard_lag1", False))
        and (ema50 < ema100)
        and pd.notna(latest.get("bb_l20"))
    ):
        bb_l_v = float(latest["bb_l20"])
        d_g = asset.price_decimals
        ys_brake_lat = bool(latest.get("gold_yield_surge_brake_lag1", False))
        if ys_brake_lat:
            gold_range_hint = (
                f"🛑 實質利率5日急升＋強美元（暫停低位抄底快多） ｜ "
                f"🔴 反彈 EMA50 高空 ${fmt_price(ema50, d_g)} 收陰(0.48R) ｜ "
                f"🐋 站上 EMA100 ${fmt_price(ema100, d_g)} 且 EMA21>EMA50 釋放多頭大魚"
            )
        else:
            gold_range_hint = (
                f"🎯 黃金雙向震盪區間：🟢 下軌超賣強陽快多 ${fmt_price(bb_l_v, d_g)} (≥0.55ATR·≥0.75x·RSI≤35·0.48R) ｜ "
                f"🔴 反彈 EMA50 高空 ${fmt_price(ema50, d_g)} 收陰(0.48R) ｜ "
                f"🐋 站上 EMA100 ${fmt_price(ema100, d_g)} 且 EMA21>EMA50 釋放多頭大魚"
            )

    if asset.watch_only:
        trend_tag = "站上 EMA100 長期均線偏多" if close_p > ema100 else "跌破 EMA100 長期均線偏空"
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
        hold_strat = str(open_ledger_row.get("strategy") or asset.strategy)
        c_score, c_grade, c_summary = compute_signal_confidence(
            hold_dir, entry_bar, asset, hold_reg, live_funding, backtest_pair,
            strategy_override=hold_strat,
        )
        tp1_val = float(open_ledger_row["dynamic_tp1"]) if open_ledger_row.get("dynamic_tp1") else None
        tp2_val = float(open_ledger_row["dynamic_tp2"]) if open_ledger_row.get("dynamic_tp2") else None
        tp1_done_b = (open_ledger_row.get("tp1_hit") == "1")
        part_pnl_v = float(open_ledger_row.get("partial_pnl_usd") or 0.0)
        sl_stg_s = str(open_ledger_row.get("sl_stage") or "2.5x ATR 吊燈")
        ep_hold = float(open_ledger_row["entry_price"])
        isl_hold = float(open_ledger_row["initial_sl"])
        use_chop_h = chop_gear_applies(asset.is_gold, asset.venue)
        q_r_h = GOLD_TACTICAL_QUICK_R if asset.is_gold else CHOP_QUICK_TP_R
        b_r_h = GOLD_TACTICAL_TP1_R if asset.is_gold else CHOP_TP1_R
        q_tp_h = compute_chop_quick_tp(hold_dir, ep_hold, isl_hold, q_r_h) if use_chop_h else None
        b_tp_h = compute_chop_quick_tp(hold_dir, ep_hold, isl_hold, b_r_h) if use_chop_h else None
        bfl_key = "gold_bf_long" if asset.is_gold else "big_fish_long"
        bfs_key = "gold_bf_short" if asset.is_gold else "big_fish_short"
        lat_bfl = bool(latest.get(bfl_key, True))
        lat_bfs = bool(latest.get(bfs_key, not asset.is_gold))
        is_chop_hold = use_chop_h and (
            sl_stg_s.startswith("🐟")
            or (not live_big_fish(hold_dir, lat_bfl, lat_bfs, is_gold=asset.is_gold))
        )
        hold_gear_mode = "CHOP_HARVEST" if is_chop_hold else "BIG_FISH"
        tp1_pct_i = (
            int(round((GOLD_TACTICAL_TP1_FRAC if asset.is_gold else CHOP_TP1_FRAC) * 100))
            if is_chop_hold
            else (35 if asset.is_gold else 25)
        )
        return LiveSignal(
            symbol=asset.symbol,
            name=asset.name,
            requested_inst_id=asset.requested_inst_id,
            resolved_inst_id=resolved_inst_id,
            strategy=hold_strat,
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
            reason=f"持倉中 {open_ledger_row['direction']}（{sl_stg_s}：{open_ledger_row['trailing_sl']}）",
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
            venue=asset.venue,
            spread_bps=spread_bps,
            next_earnings_str=next_earnings_str,
            tp1_price=tp1_val,
            tp2_price=tp2_val,
            tp1_pct=tp1_pct_i,
            tp1_hit=tp1_done_b,
            partial_pnl_usd=part_pnl_v,
            sl_stage=sl_stg_s,
            exit_gear_mode=hold_gear_mode,
            chop_fast_tp_price=q_tp_h,
            chop_bal_tp_price=b_tp_h,
            tactical_hint_zh="",
            active_entry_gear_zh=entry_gear_zh,
        )

    # Guard against stale-bar re-entry right after an intraday stop-loss settlement
    latest_close_utc = latest["close_time_utc"].to_pydatetime() if hasattr(latest["close_time_utc"], "to_pydatetime") else latest["close_time_utc"]
    if last_closed_exit_utc is not None and last_closed_exit_utc > latest_close_utc:
        return LiveSignal(
            symbol=asset.symbol,
            name=asset.name,
            requested_inst_id=asset.requested_inst_id,
            resolved_inst_id=resolved_inst_id,
            strategy=(asset.chop_strategy if (asset.chop_strategy and (not eff_bf_l) and (not eff_bf_s)) else asset.strategy),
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
            venue=asset.venue,
            spread_bps=spread_bps,
            next_earnings_str=next_earnings_str,
            tactical_hint_zh=gold_tactical_hint,
            active_entry_gear_zh=entry_gear_zh,
            range_hint_zh=gold_range_hint,
        )

    lat_lb = bool(latest.get("chain_late_bear", False)) if (asset.use_macro_chain_unlock and not asset.is_gold) else False
    eff_bf_s_entry = eff_bf_s and (not lat_lb)
    lat_bfb = (
        bool(latest.get("bear_floor_bounce_long", False))
        and (not eff_bf_l)
        and (not asset.is_gold)
        and (asset.venue == "OKX_SWAP")
        and asset.use_macro_chain_unlock
        and (asset.chop_strategy == "D_BB_TrendPB")
    )
    lat_gbfb = (
        bool(compute_gold_floor_bounce_mask(df)[-1])
        if (asset.is_gold and asset.use_macro_chain_unlock and bool(asset.chop_strategy))
        else False
    )
    raw_dir = int(signals_arr[-1])
    if asset.chop_strategy and active_radar_override(asset.is_gold) != "AUTO" and use_chop_g:
        bw_live = asset.is_gold or asset.venue == "BINANCE_SPOT"
        bf_last = int(compute_strategy_signals(df, asset.strategy, long_only=asset.long_only, block_weekend=bw_live)[-1])
        ch_last = int(compute_strategy_signals(df, asset.chop_strategy, long_only=asset.long_only, block_weekend=bw_live)[-1])
        if asset.is_gold:
            l_ok_live = ((bf_last == 1) or lat_gbfb) if eff_bf_l else ((ch_last == 1) or lat_gbfb)
        else:
            l_ok_live = (bf_last == 1) if eff_bf_l else ((ch_last == 1) or lat_bfb)
        s_ok_live = (bf_last == -1) if eff_bf_s_entry else (ch_last == -1)
        raw_dir = 1 if (l_ok_live and not s_ok_live) else (-1 if (s_ok_live and not l_ok_live) else 0)

    if asset.chop_strategy:
        if raw_dir == 1:
            if asset.is_gold and lat_gbfb:
                eff_entry_strategy = "D_GoldFloorBounce"
            else:
                eff_entry_strategy = asset.strategy if eff_bf_l else asset.chop_strategy
        elif raw_dir == -1:
            eff_entry_strategy = asset.strategy if eff_bf_s_entry else asset.chop_strategy
        else:
            eff_entry_strategy = asset.chop_strategy if ((not eff_bf_l) and (not eff_bf_s_entry)) else asset.strategy
    else:
        eff_entry_strategy = asset.strategy

    raw_sig = "LONG" if raw_dir == 1 else ("SHORT" if raw_dir == -1 else "WAIT")
    action = raw_sig
    reason = f"{eff_entry_strategy}_{raw_sig}" if raw_dir != 0 else "NO_ENTRY_TRIGGER"

    # Spot LONG_ONLY & US Stock market-structure protections
    if asset.long_only and raw_dir == -1:
        action = "WAIT"
        reason = "SPOT_LONG_ONLY_NO_SHORT"
        raw_dir = 0

    if raw_dir != 0:
        allowed, gate_reason = check_macro_and_funding_gate(
            raw_dir, asset, bar_macro_regime, live_funding,
            chain_top_short=bool(latest.get("gold_chain_top_short_lag1" if asset.is_gold else "chain_top_short", False)),
            chain_bot_long=bool(latest.get("gold_chain_bot_long_lag1" if asset.is_gold else "chain_bot_long", False)),
            bear_floor_bounce_long=(lat_gbfb if asset.is_gold else lat_bfb),
        )
        if not allowed:
            action = "WAIT"
            reason = gate_reason
        else:
            reason = f"{eff_entry_strategy}_{raw_sig} | {gate_reason}"

    if asset.is_gold and bool(latest.get("is_gold_dead_weekend", False)):
        action = "WAIT"
        reason = "GOLD_WEEKEND_COMEX_CLOSED"

    if asset.venue == "BINANCE_SPOT":
        earn_bo = blackout.active_earnings_blackouts.get(asset.symbol)
        if earn_bo is not None:
            action = "WAIT"
            reason = f"EARNINGS_BLACKOUT: {earn_bo.title_zh}"
        elif action == "LONG" and bool(latest.get("is_weekend", False)):
            action = "WAIT"
            reason = "WEEKEND_LOW_LIQ_GUARD"
        elif action == "LONG" and vix_snap is not None and vix_snap.blocks_spot_long:
            action = "WAIT"
            reason = f"VIX_EXTREME_PANIC ({vix_snap.close:.1f})"

    # Global High-Impact USD Event Blackout blocks ALL new entries
    if blackout.is_blackout and action in ("LONG", "SHORT"):
        ev_title = blackout.active_event.display_title if blackout.active_event else "重大美元數據"
        action = "WAIT"
        reason = f"EVENT_BLACKOUT: {ev_title}"
    elif blackout.is_blackout and action == "WAIT":
        ev_title = blackout.active_event.display_title if blackout.active_event else "重大美元數據"
        reason = f"EVENT_BLACKOUT ({ev_title})"

    # Freshness lock: hourly `:11` patrol runs (>45m after 4H close) must NEVER open backdated entries on stale close_p
    if now_utc is not None and action in ("LONG", "SHORT"):
        bar_age_min = (now_utc - latest_close_utc).total_seconds() / 60.0
        if bar_age_min > MAX_ENTRY_BAR_AGE_MINUTES:
            action = "WAIT"
            reason = f"STALE_4H_BAR_PATROL_ONLY ({int(bar_age_min)}m>{int(MAX_ENTRY_BAR_AGE_MINUTES)}m)"

    entry_p = init_sl = qty = notional = leverage = None
    new_tp1 = new_tp2 = None
    new_tp1_pct = 0
    new_sl_stage = "2.5x ATR 吊燈"
    new_gear_mode = "BIG_FISH"
    new_chop_fast_tp: Optional[float] = None
    new_chop_bal_tp: Optional[float] = None
    eff_risk = current_live_equity * RISK_PCT
    c_score: Optional[int] = None
    c_grade = ""
    c_summary = ""

    if action in ("LONG", "SHORT") and atr14 > 0:
        sig_dir = 1 if action == "LONG" else -1
        c_score, c_grade, c_summary = compute_signal_confidence(
            sig_dir, latest, asset, bar_macro_regime, live_funding, backtest_pair,
            strategy_override=eff_entry_strategy,
        )
        eff_risk_pct = RISK_PCT
        if c_grade == "C":
            eff_risk_pct *= CONF_C_RISK_MULT
            reason = f"{reason} | CONF_C_HALF_RISK"
        if EXPANSION_COIN_META.get(asset.symbol, {}).get("tier_cls") == "badge-amber":
            eff_risk_pct *= THIN_BOOK_RISK_MULT
            reason = f"{reason} | THIN_BOOK_HALF_RISK"
        eff_risk_pct = max(eff_risk_pct, RISK_PCT * 0.25)

        entry_p = close_p * (1.0 + SLIPPAGE_PCT) if action == "LONG" else close_p * (1.0 - SLIPPAGE_PCT)
        qty, notional, leverage, eff_risk, stop_dist = compute_position_size(
            current_live_equity, entry_p, atr14, risk_pct=eff_risk_pct, max_leverage=asset.asset_max_leverage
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
                c_score = None
                c_grade = ""
                c_summary = ""

        if action in ("LONG", "SHORT") and entry_p is not None and init_sl is not None:
            use_chop_n = chop_gear_applies(asset.is_gold, asset.venue)
            bfl_key_n = "gold_bf_long" if asset.is_gold else "big_fish_long"
            bfs_key_n = "gold_bf_short" if asset.is_gold else "big_fish_short"
            is_bf_new = (
                False
                if (asset.is_gold and sig_dir == 1 and lat_gbfb)
                else (
                    live_big_fish(
                        sig_dir,
                        bool(latest.get(bfl_key_n, True)),
                        bool(latest.get(bfs_key_n, not asset.is_gold)),
                        is_gold=asset.is_gold,
                    )
                    if use_chop_n
                    else True
                )
            )
            new_gear_mode = "BIG_FISH" if is_bf_new else "CHOP_HARVEST"
            if use_chop_n:
                q_r_n = GOLD_TACTICAL_QUICK_R if asset.is_gold else CHOP_QUICK_TP_R
                b_r_n = GOLD_TACTICAL_TP1_R if asset.is_gold else CHOP_TP1_R
                new_chop_fast_tp = compute_chop_quick_tp(sig_dir, entry_p, init_sl, q_r_n)
                new_chop_bal_tp = compute_chop_quick_tp(sig_dir, entry_p, init_sl, b_r_n)
            _, new_tp1, new_tp2, tp1_fr, new_sl_stage = compute_dynamic_exit_targets(
                sig_dir, entry_p, stop_dist, init_sl, entry_p,
                float(latest["open"]), float(latest["high"]), float(latest["low"]), close_p,
                atr14, ema21, 0, False,
                is_gold=asset.is_gold, venue=asset.venue, is_big_fish=is_bf_new,
            )
            new_tp1_pct = int(round(tp1_fr * 100))

    return LiveSignal(
        symbol=asset.symbol,
        name=asset.name,
        requested_inst_id=asset.requested_inst_id,
        resolved_inst_id=resolved_inst_id,
        strategy=eff_entry_strategy,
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
        venue=asset.venue,
        spread_bps=spread_bps,
        next_earnings_str=next_earnings_str,
        tp1_price=new_tp1,
        tp2_price=new_tp2,
        tp1_pct=new_tp1_pct,
        tp1_hit=False,
        partial_pnl_usd=0.0,
        sl_stage=new_sl_stage,
        exit_gear_mode=new_gear_mode,
        chop_fast_tp_price=new_chop_fast_tp,
        chop_bal_tp_price=new_chop_bal_tp,
        tactical_hint_zh="" if action in ("LONG", "SHORT") else gold_tactical_hint,
        active_entry_gear_zh=entry_gear_zh,
        range_hint_zh="" if action in ("LONG", "SHORT") else gold_range_hint,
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
            s.entry_price = s.initial_sl = s.trailing_sl = s.tp1_price = s.tp2_price = None
            s.chop_fast_tp_price = s.chop_bal_tp_price = None
            s.position_qty = s.notional_usd = s.leverage = None
            continue

        avail_notional = max(0.0, current_equity * max_leverage - used_notional)
        if avail_notional <= 1.0 or not s.entry_price or s.entry_price <= 0:
            s.action = "WAIT"
            s.reason = "BLOCKED: MAX_PORTFOLIO_LEVERAGE_CAP"
            s.entry_price = s.initial_sl = s.trailing_sl = s.tp1_price = s.tp2_price = None
            s.chop_fast_tp_price = s.chop_bal_tp_price = None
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


def apply_cross_sleeve_conflict_guard(
    signals: List[LiveSignal],
    peer_open_rows: List[Dict[str, str]],
) -> None:
    """
    Prevent counter-trend floor-bounce entries on the main ledger from fighting an already-open
    opposite-direction position held by the `deep_pullback` sleeve (e.g., GOLD LONG floor bounce
    vs open GOLD SHORT EMA50 pullback).
    """
    open_dirs_by_sym: Dict[str, set] = {}
    for r in peer_open_rows:
        if r.get("status") == "OPEN" and r.get("symbol") and r.get("direction") in ("LONG", "SHORT"):
            open_dirs_by_sym.setdefault(str(r["symbol"]), set()).add(str(r["direction"]))

    for s in signals:
        if s.watch_only or s.action not in ("LONG", "SHORT"):
            continue
        is_floor_bounce = (s.strategy == "D_GoldFloorBounce") or ("FLOOR_BOUNCE" in (s.reason or ""))
        if not is_floor_bounce:
            continue
        opp_dir = "SHORT" if s.action == "LONG" else "LONG"
        if opp_dir in open_dirs_by_sym.get(s.symbol, set()):
            logger.info(
                "Cross-sleeve conflict guard blocked %s %s (%s) due to opposite %s hold in deep_pullback.",
                s.symbol, s.action, s.strategy, opp_dir,
            )
            s.action = "WAIT"
            s.reason = f"BLOCKED: CROSS_SLEEVE_OPPOSITE_HOLD ({opp_dir})"
            s.entry_price = s.initial_sl = s.trailing_sl = s.tp1_price = s.tp2_price = None
            s.chop_fast_tp_price = s.chop_bal_tp_price = None
            s.position_qty = s.notional_usd = s.leverage = None


def compute_cross_ledger_risk_summary(
    named_ledgers: List[Tuple[str, List[Dict[str, str]]]],
    base_risk_pct: float = RISK_PCT,
) -> Dict[str, Any]:
    """
    Scan ALL live ledgers for opposite-direction conflicts and same-direction stacked exposure
    (> 3% combined single-symbol risk). Purely observational telemetry + Discord/HTML warning.
    """
    by_sym: Dict[str, List[Tuple[str, str, str]]] = {}
    for label, rows in named_ledgers:
        for r in rows:
            if r.get("status") == "OPEN" and r.get("symbol") and r.get("direction") in ("LONG", "SHORT"):
                by_sym.setdefault(str(r["symbol"]), []).append(
                    (label, str(r["direction"]), str(r.get("strategy") or ""))
                )

    conflicts: List[str] = []
    stacked: List[str] = []
    for sym in sorted(by_sym.keys()):
        entries = by_sym[sym]
        longs = [e for e in entries if e[1] == "LONG"]
        shorts = [e for e in entries if e[1] == "SHORT"]
        if longs and shorts:
            l_txt = "+".join(e[0] for e in longs)
            s_txt = "+".join(e[0] for e in shorts)
            conflicts.append(f"{sym}（多：{l_txt} vs 空：{s_txt}）")
        for d_lbl, grp in (("多", longs), ("空", shorts)):
            if len(grp) >= 2:
                est_pct = len(grp) * base_risk_pct * 100.0
                if est_pct > 3.0:
                    g_txt = "+".join(e[0] for e in grp)
                    stacked.append(f"{sym} 同向{d_lbl}×{len(grp)}帳本（{g_txt}，約 {est_pct:.1f}% 曝險）")

    parts_html: List[str] = []
    parts_dc: List[str] = []
    if conflicts:
        c_s = "；".join(conflicts)
        parts_html.append(f"<div>⚔️ <strong>跨帳本反向衝突：</strong>{html.escape(c_s)}（建議實盤擇一保留順勢／高分邊，避免多空對鎖白付手續費）</div>")
        parts_dc.append(f"⚔️ 跨帳本反向衝突：{c_s}")
    if stacked:
        st_s = "；".join(stacked)
        parts_html.append(f"<div>📦 <strong>單幣重疊曝險超過 3%：</strong>{html.escape(st_s)}（實盤跟單建議單幣合計鎖在 ≤ 3.0% 風險）</div>")
        parts_dc.append(f"📦 單幣重疊曝險 >3%：{st_s}")

    if parts_html:
        html_banner = (
            '<div class="card" style="margin:10px 0;padding:9px 12px;border-color:rgba(245,158,11,0.52);'
            'background:rgba(120,53,15,0.18);font-size:0.78rem;line-height:1.55;">'
            + "".join(parts_html)
            + "</div>"
        )
    else:
        html_banner = (
            '<div style="margin:6px 0 8px 0;font-size:0.74rem;color:var(--muted);">'
            '<span class="badge badge-green" style="font-size:0.68rem;">🟢 跨帳本零衝突・單幣無重疊過載</span>'
            '（已掃描主帳本／低波蓄力／深度回踩／領先拐點／擴充 8 幣）</div>'
        )
    return {
        "conflicts": conflicts,
        "stacked": stacked,
        "html_banner": html_banner,
        "discord_note": "\n".join(parts_dc),
    }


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
    exp_newly_opened: Optional[List[Dict[str, str]]] = None,
    exp_newly_closed: Optional[List[Dict[str, str]]] = None,
    bstocks_signals: Optional[List[LiveSignal]] = None,
    bs_newly_opened: Optional[List[Dict[str, str]]] = None,
    bs_newly_closed: Optional[List[Dict[str, str]]] = None,
    deep_pb_signals: Optional[List[LiveSignal]] = None,
    dp_newly_opened: Optional[List[Dict[str, str]]] = None,
    dp_newly_closed: Optional[List[Dict[str, str]]] = None,
    vix_snap: Optional[qx.VixSnapshot] = None,
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot] = None,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    cross_risk_summary: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build 100% Traditional Chinese Discord Rich Embed payload across all sleeves
    (Main Trend, VolSqueeze, Deep Pullback Plan O, Expansion 8-Coin, and Binance Spot US Equities bStocks).
    """
    tw_now = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")
    is_manual = (event_name == "workflow_dispatch")
    sq_opened = sq_newly_opened or []
    sq_closed = sq_newly_closed or []
    dp_opened = dp_newly_opened or []
    dp_closed = dp_newly_closed or []
    ex_opened = exp_newly_opened or []
    ex_closed = exp_newly_closed or []
    bs_opened = bs_newly_opened or []
    bs_closed = bs_newly_closed or []

    if blackout.is_blackout or macro_snap.lag1_regime == "RISK_OFF":
        color = 0xEF4444
    elif macro_snap.lag1_regime == "RISK_ON":
        color = 0x10B981
    else:
        color = 0xF59E0B

    any_trade_ev = bool(
        newly_opened or newly_closed
        or sq_opened or sq_closed
        or dp_opened or dp_closed
        or ex_opened or ex_closed
        or bs_opened or bs_closed
    )
    if blackout.is_blackout:
        title = "🚨 重磅經濟數據熔斷鎖倉｜華爾街總經 × 幣股金 4H 量化戰報"
    elif any_trade_ev:
        title = "🎯 4H 實戰新開倉／止損自動結算通知｜幣圈・黃金・幣安美股現貨"
    elif is_manual:
        title = "✅ 手動連線測試與全池戰況｜華爾街 4H 量化系統"
    else:
        title = "📊 華爾街總經 × 幣圈・黃金・美股現貨 4H 定時戰報"

    reg_zh = qx.regime_zh_short(macro_snap.lag1_regime)
    comp_parts = [f"{c['label']}: `{c['close']:,.2f}` ({c['score']:+.1f}分)" for c in macro_snap.components.values()]
    if vix_snap is not None:
        comp_parts.append(f"VIX恐慌: `{vix_snap.close:.1f}` ({vix_snap.level_zh.split('（')[0]})")
    macro_val = (
        f"**總經風向：{reg_zh}**｜綜合評分：**`{macro_snap.lag1_score:+.1f} / ±8.0`**（生效日線 `{macro_snap.lag1_date_str}`）\n"
        + " ｜ ".join(comp_parts)
    )
    if radar_snap is not None:
        bar_key_embed = signals[0].candle_close_tw if signals else ""
        bias_info = qx._compute_macro_bias_and_delta(
            radar_snap,
            macro_snap,
            vix_snap,
            persist=False,
            bar_key=bar_key_embed,
            gold_radar=gold_radar_snap,
        )
        fw_txt = f"📊 CME加息預期：`{radar_snap.fed_watch.label_zh}`" if radar_snap.fed_watch else ""
        fs_txt = f"🗣️ Fed官員：`{radar_snap.fed_speak.stance_label_zh}` (`{radar_snap.fed_speak.stance_score:+.2f}`)" if radar_snap.fed_speak else ""
        extra_bits = " ｜ ".join([x for x in (fw_txt, fs_txt) if x])
        macro_val += (
            f"\n🎯 **多空速判：{bias_info['dir_lbl']}** ｜ **{bias_info['trend_lbl']}**（綜合力道 `{bias_info['bias_score']:+.1f}/±10`）"
            + (f"\n{extra_bits}" if extra_bits else "")
        )
        exp_note = f"｜{radar_snap.expectation_phase_zh}" if radar_snap.expectation_phase_zh else ""
        macro_val += (
            f"\n🧭 **幣圈時空檔位：{radar_snap.active_gear_label_zh}**"
            f"（2Y利差 `{radar_snap.fed_hike_spread:+.2f}%`[15d `{radar_snap.hike_spd_chg15:+.2f}%`] · 10Y實質 `{radar_snap.us10y_real_yield:.2f}%` · 5Y通膨預期 `{radar_snap.t5yie_pct:.2f}%` · DXY `{radar_snap.dxy_close:.1f}` · HY利差 `{radar_snap.hy_credit_spread:.2f}%` · BTC位階 `{radar_snap.btc_pos120*100:.0f}%`{exp_note}）"
        )
    if gold_radar_snap is not None:
        g_reg_zh = qx.regime_zh_short(gold_radar_snap.gold_regime_lag1)
        g_cycle = qx.compute_gold_macro_causal_cycle_forecast(radar_snap, gold_radar_snap, macro_snap, vix_snap)
        g_ov_txt = f"（手動 `{gold_radar_snap.override_mode}`）" if getattr(gold_radar_snap, "override_mode", "AUTO") != "AUTO" else ""
        macro_val += (
            f"\n🥇 **黃金專屬雷達：{g_reg_zh} (`{gold_radar_snap.gold_score_lag1:+.2f}`分)**"
            f"（實質利率 `{gold_radar_snap.real_yield_10y:.2f}%`[{gold_radar_snap.real_pts:+.2f}] · DXY `{gold_radar_snap.dxy_close:.1f}`[{gold_radar_snap.dxy_pts:+.2f}] · 5Y通膨 `{gold_radar_snap.t5yie_pct:.2f}%` · 黃金位階 `{gold_radar_snap.gold_pos120*100:.0f}%`）"
            f"\n🥇 **黃金時空檔位：{gold_radar_snap.active_gear_label_zh}**{g_ov_txt}"
            f"\n🧭 **黃金大局劇本：{g_cycle['stage_label_zh']}**"
        )

    if blackout.is_blackout and blackout.active_event:
        ev_lines = [
            f"🚨 **數據鎖倉生效中**：{blackout.active_event.display_title}（{blackout.active_event.event_tw_str}，約 {blackout.minutes_to_unlock} 分鐘後解鎖）"
        ]
        all_sig_groups = (
            list(signals)
            + list(squeeze_signals or [])
            + list(deep_pb_signals or [])
            + list(expansion_signals or [])
            + list(bstocks_signals or [])
        )
        shielded_syms = sorted({
            s_sh.symbol for s_sh in all_sig_groups
            if s_sh.action == "HOLDING" and s_sh.sl_stage == PRE_EVENT_SHIELD_STAGE
        })
        if shielded_syms:
            ev_lines.append(
                f"🛡️ **數據前保本護盾已啟動**：`{'、'.join(shielded_syms)}`（浮盈 ≥ +0.35R 止損已自動上移至保本淨賺位，虧損單不亂砍）"
            )
        else:
            ev_lines.append(
                "🛡️ **數據前保本護盾待命中**：凡已持倉且浮盈 ≥ +0.35R 之部位將自動上移止損至保本位（虧損單不亂砍）"
            )
    else:
        ev_lines = []
    for ev in blackout.upcoming_72h_events[:4]:
        fc_txt = f"｜預期 `{ev.forecast}`" if ev.forecast and ev.forecast != "—" else ""
        ev_lines.append(f"• `{ev.event_tw_str}` — **{ev.display_title}**{fc_txt}")
    if not ev_lines:
        ev_lines = ["🟢 未來 72 小時內無美元重磅鎖倉數據（可正常按訊號交易）"]

    sig_lines = []
    for s in signals:
        d = s.price_decimals
        if s.watch_only:
            fr_txt = f"{s.funding_rate*100:+.4f}%" if s.funding_rate is not None else "無"
            t_zh = "📈 站上長期均線偏多" if s.close_price > s.ema100 else "📉 低於長期均線偏空"
            sig_lines.append(
                f"👁️ **BTC（大盤觀察）**：`${fmt_price(s.close_price, d)}` {t_zh}｜費率 `{fr_txt}`"
            )
            continue

        dir_zh = "做多" if s.action == "LONG" else ("做空" if s.action == "SHORT" else ("做多" if s.raw_tech_signal == "LONG" else "做空"))
        if s.action in ("LONG", "SHORT"):
            icon = "🟢" if s.action == "LONG" else "🔴"
            conf_line = ""
            if s.confidence_score is not None:
                wr_txt = f"｜盲測勝率 `{s.hist_oos_wr_pct:.0f}%` 獲利因子 `{fmt_pf(s.hist_oos_pf)}`" if s.hist_oos_wr_pct is not None else ""
                conf_line = f"\n  • 信心指數：**`{s.confidence_score}分 ({s.confidence_grade}級)`**{wr_txt}（{s.confidence_summary}）"
            if s.exit_gear_mode == "CHOP_HARVEST" and s.chop_fast_tp_price is not None and s.tp1_price is not None:
                q_r_d = GOLD_TACTICAL_QUICK_R if s.symbol == "GOLD" else CHOP_QUICK_TP_R
                b_r_d = GOLD_TACTICAL_TP1_R if s.symbol == "GOLD" else CHOP_TP1_R
                t2_r_d = GOLD_TACTICAL_TP2_R if s.symbol == "GOLD" else CHOP_TP2_R
                tp_line = (
                    f"\n  • 🐟 {'黃金戰術收割' if s.symbol == 'GOLD' else '震盪收割'}止盈：⚡{q_r_d:.2f}R快收 **`${fmt_price(s.chop_fast_tp_price, d)}`**｜"
                    f"🎯{b_r_d:.2f}R減 `{s.tp1_pct}%` **`${fmt_price(s.tp1_price, d)}`**（鎖盈）｜尾倉{t2_r_d:.2f}R全平 `${fmt_price(s.tp2_price, d)}`"
                )
            else:
                tp_line = (
                    f"\n  • 動態止盈：分批減 `{s.tp1_pct}%` **`${fmt_price(s.tp1_price, d)}`**｜極值全平 **`${fmt_price(s.tp2_price, d)}`**（每4H動態重算）"
                    if s.tp1_price is not None else ""
                )
            gear_note = f"｜{s.active_entry_gear_zh}" if s.active_entry_gear_zh else ""
            sig_lines.append(
                f"{icon} **[方案A] {s.symbol} → 新單{dir_zh}**（{qx.strategy_zh_name(s.strategy)}{gear_note}）{conf_line}\n"
                f"  • 進場參考：`${fmt_price(s.entry_price, d)}`｜必掛初始止損：`${fmt_price(s.initial_sl, d)}`{tp_line}\n"
                f"  • 建議倉位：`{s.position_qty:.4f} {s.symbol}`（名義 `${s.notional_usd:,.1f}`｜`{s.leverage:.2f}倍`｜最大風險 `${s.risk_usd:.2f}`）"
            )
        elif s.action == "HOLDING":
            q_r_h = GOLD_TACTICAL_QUICK_R if s.symbol == "GOLD" else CHOP_QUICK_TP_R
            b_r_h = GOLD_TACTICAL_TP1_R if s.symbol == "GOLD" else CHOP_TP1_R
            tp_hold_txt = (
                f"｜已減倉鎖利 `${s.partial_pnl_usd:+.2f}` · 尾倉全平 `${fmt_price(s.tp2_price, d)}`"
                if s.tp1_hit
                else (
                    f"｜🐟{q_r_h:.2f}R快收 `${fmt_price(s.chop_fast_tp_price, d)}` / {b_r_h:.2f}R減{s.tp1_pct}% `${fmt_price(s.tp1_price, d)}`"
                    if (s.exit_gear_mode == "CHOP_HARVEST" and s.chop_fast_tp_price is not None and s.tp1_price is not None)
                    else (
                        f"｜動態止盈 TP1(-{s.tp1_pct}%) `${fmt_price(s.tp1_price, d)}` / 全平 `${fmt_price(s.tp2_price, d)}`"
                        if s.tp1_price is not None else ""
                    )
                )
            )
            sig_lines.append(
                f"🔵 **[方案A] {s.symbol} → 持倉續抱 ({dir_zh})**｜現價 `${fmt_price(s.close_price, d)}`｜進場 `${fmt_price(s.entry_price, d)}`｜動態止損 `${fmt_price(s.trailing_sl, d)}` ({s.sl_stage}){tp_hold_txt}"
            )
        else:
            rng_suf = f"\n  ↳ {s.range_hint_zh}" if s.range_hint_zh else ""
            tac_suf = f"\n  ↳ {s.tactical_hint_zh}" if s.tactical_hint_zh else ""
            g_tag = (
                "｜🐟震盪高空低接"
                if (s.active_entry_gear_zh.startswith("🐟"))
                else ("｜🐋大魚開倉" if (s.active_entry_gear_zh.startswith("🐋")) else ("｜⚖️非對稱雙檔" if s.active_entry_gear_zh else ""))
            )
            sig_lines.append(
                f"⚪ **{s.symbol} → 觀望等待**｜收盤 `${fmt_price(s.close_price, d)}`{g_tag}｜{qx.translate_reason_zh(s.reason)}{rng_suf}{tac_suf}"
            )

    fields = [
        {"name": "🌐 華爾街跨資產總經環境（零未來函數）", "value": macro_val[:1020], "inline": False},
        {"name": "📅 未來 72 小時重磅財經日曆", "value": "\n".join(ev_lines)[:1020], "inline": False},
        {"name": f"🎯 主力三幣實戰訊號（單筆風險 {RISK_PCT*100:.0f}%）", "value": "\n".join(sig_lines)[:1020], "inline": False},
    ]

    if bstocks_signals or bs_closed or bs_opened:
        bs_lines = []
        for s in (bstocks_signals or []):
            d = s.price_decimals
            nm_zh = BSTOCKS_META.get(s.symbol, {}).get("name_zh", s.symbol)
            bs_plan_tag = format_slot_plan_tag("BSTOCKS", s.symbol)
            if s.action == "LONG":
                c_tag = f"｜信心 `{s.confidence_score}分({s.confidence_grade}級)`" if s.confidence_score is not None else ""
                tp_bs = f"｜動態TP1(-{s.tp1_pct}%) `${fmt_price(s.tp1_price, d)}`" if s.tp1_price is not None else ""
                bs_lines.append(
                    f"🟢 **[{bs_plan_tag}] {s.symbol} ({nm_zh}) → 現貨買入做多**{c_tag}｜進場 `${fmt_price(s.entry_price, d)}`｜止損 `${fmt_price(s.initial_sl, d)}`{tp_bs}｜數量 `{s.position_qty:.4f}`"
                )
            elif s.action == "HOLDING":
                tp_bs_h = (
                    f"｜已減倉 `${s.partial_pnl_usd:+.2f}` · 全平 `${fmt_price(s.tp2_price, d)}`"
                    if s.tp1_hit else (f"｜動態TP1 `${fmt_price(s.tp1_price, d)}`" if s.tp1_price is not None else "")
                )
                bs_lines.append(
                    f"🔵 **[{bs_plan_tag}] {s.symbol} ({nm_zh}) → 現貨持倉續抱**｜進場 `${fmt_price(s.entry_price, d)}`｜動態止損 `${fmt_price(s.trailing_sl, d)}` ({s.sl_stage}){tp_bs_h}"
                )
        for c_row in bs_closed:
            bs_c_tag = format_slot_plan_tag("BSTOCKS", c_row["symbol"])
            bs_lines.append(
                f"🧾 美股現貨結算 [{bs_c_tag}]：`{c_row['symbol']}` 賣出 `${c_row['exit_price']}` → **`${float(c_row['realized_pnl_usd']):+.2f}`** (`{c_row['realized_r']}R`)"
            )
        if not bs_lines:
            bs_lines = [f"⚪ 目前 6 檔幣安美股現貨（輝達/美光/特斯拉/Google/AMD/QQQ）皆空手抱 USDT 觀望（總經：{reg_zh}）"]
        fields.append({"name": "🇺🇸 幣安美股現貨池 (bStocks｜純現貨 1x 不爆倉)", "value": "\n".join(bs_lines)[:1020], "inline": False})

    # Combine Squeeze + Deep Pullback (Plan O) + Expansion active signals & settlements cleanly
    arena_alert_lines = []
    for grp_tag, slv_tag, sig_grp in (
        ("蓄力組", "SQUEEZE", squeeze_signals or []),
        ("深度回踩", "DEEP_PB", deep_pb_signals or []),
        ("擴充組", "EXPANSION", expansion_signals or []),
    ):
        entries_g = [s for s in sig_grp if s.action in ("LONG", "SHORT")]
        entries_g.sort(key=lambda x: (x.confidence_score or 0, x.hist_oos_pf or 0.0), reverse=True)
        for s in entries_g:
            d = s.price_decimals
            icon = "🟢" if s.action == "LONG" else "🔴"
            d_zh = "做多" if s.action == "LONG" else "做空"
            p_tag = format_slot_plan_tag(slv_tag, s.symbol)
            tp_ar = f"｜動態TP1(-{s.tp1_pct}%) `${fmt_price(s.tp1_price, d)}`" if s.tp1_price is not None else ""
            arena_alert_lines.append(
                f"{icon} **[{grp_tag}·{p_tag}] {s.symbol} → 新單{d_zh}**｜信心 **`{s.confidence_score}分({s.confidence_grade}級)`**｜進場 `${fmt_price(s.entry_price, d)}`｜止損 `${fmt_price(s.initial_sl, d)}`{tp_ar}"
            )
    for s_dp in (deep_pb_signals or []):
        if s_dp.action == "HOLDING":
            d_dp = s_dp.price_decimals
            dir_dp = "做多" if (s_dp.open_position_info or {}).get("direction") == "LONG" else "做空"
            p_tag_dp = format_slot_plan_tag("DEEP_PB", s_dp.symbol)
            arena_alert_lines.append(
                f"🔵 **[深度回踩·{p_tag_dp}] {s_dp.symbol} → 持倉續抱 ({dir_dp})**｜進場 `${fmt_price(s_dp.entry_price, d_dp)}`｜動態止損 `${fmt_price(s_dp.trailing_sl, d_dp)}`"
            )
    for grp_tag, slv_tag, cl_list in (
        ("蓄力組", "SQUEEZE", sq_closed),
        ("深度回踩", "DEEP_PB", dp_closed),
        ("擴充組", "EXPANSION", ex_closed),
    ):
        for c_row in cl_list:
            d_zh = "做多" if c_row.get("direction") == "LONG" else "做空"
            p_tag = format_slot_plan_tag(slv_tag, c_row["symbol"])
            arena_alert_lines.append(
                f"🧾 **[{grp_tag}·{p_tag}結算]** `{c_row['symbol']} {d_zh}` 出場 `${c_row['exit_price']}` → **`${float(c_row['realized_pnl_usd']):+.2f}`** (`{c_row['realized_r']}R`)"
            )
    if arena_alert_lines:
        fields.append({"name": "⚡ 多策略賽場（低波蓄力／深度回踩方案O／擴充 8 幣）最新異動", "value": "\n".join(arena_alert_lines)[:1020], "inline": False})

    open_cnt = sum(1 for r in ledger_rows if r.get("status") == "OPEN")
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    cum_pnl = sum(float(r["realized_pnl_usd"]) for r in closed_rows if r.get("realized_pnl_usd"))
    ledger_lines = [
        f"主帳本持倉中：**{open_cnt}** 筆｜已結算：**{len(closed_rows)}** 筆｜累計已實現淨損益：**`${cum_pnl:+.2f}`**"
    ]
    for c_row in newly_closed:
        d_zh = "做多" if c_row.get("direction") == "LONG" else "做空"
        ledger_lines.append(
            f"🧾 主帳本剛結算：`{c_row['symbol']} {d_zh}` 出場 `${c_row['exit_price']}` → **`${float(c_row['realized_pnl_usd']):+.2f}`** (`{c_row['realized_r']}R`)"
        )
    fields.append({"name": "📒 自動對帳帳本摘要", "value": "\n".join(ledger_lines)[:1020], "inline": False})

    if cross_risk_summary and cross_risk_summary.get("discord_note"):
        fields.append({
            "name": "🛡️ 跨帳本衝突與重疊風險提醒",
            "value": str(cross_risk_summary["discord_note"])[:1020],
            "inline": False,
        })

    if coin_catalysts is not None and coin_catalysts.profiles:
        active_dir_discord: Dict[str, str] = {}
        for s_dc in list(signals) + list(expansion_signals or []) + list(squeeze_signals or []):
            if s_dc.watch_only:
                continue
            if s_dc.action in ("LONG", "SHORT"):
                active_dir_discord[s_dc.symbol] = s_dc.action
            elif s_dc.action == "HOLDING" and s_dc.open_position_info:
                d_dc = str(s_dc.open_position_info.get("direction", ""))
                if d_dc in ("LONG", "SHORT"):
                    active_dir_discord[s_dc.symbol] = d_dc
        cat_lines: List[str] = []
        for sym_c, prof_c in coin_catalysts.profiles.items():
            if not prof_c.items:
                continue
            sig_d_c = active_dir_discord.get(sym_c, "")
            is_active_c = bool(sig_d_c)
            if not (prof_c.has_urgent_72h or is_active_c):
                continue
            top_c = prof_c.items[0]
            conflict_c = qx._find_catalyst_conflict(prof_c, sig_d_c)
            c_pfx = "⚠️ **反向警示** " if conflict_c is not None else ""
            c_it_show = conflict_c if conflict_c is not None else top_c
            t_short = c_it_show.title[:68] + ("…" if len(c_it_show.title) > 68 else "")
            cat_lines.append(
                f"{c_pfx}**{sym_c}**｜{c_it_show.category_zh}（{c_it_show.published_tw_str}）：{t_short}"
            )
        if cat_lines:
            fields.append({
                "name": "🪙 個別幣重大催化劑（回購 / 銷毀 / 解鎖 / 風險）",
                "value": "\n".join(cat_lines[:8])[:1020],
                "inline": False,
            })

    if pages_url:
        fields.append({
            "name": "🔗 全中文互動戰情室（含每日財經日曆與指標白話百科）",
            "value": f"[點此開啟即時量化戰情室網頁]({pages_url})",
            "inline": False,
        })

    embed = {
        "title": title,
        "color": color,
        "fields": fields,
        "footer": {
            "text": f"台灣時間 {tw_now} ｜ 觸發來源: {event_name} ｜ 單筆風險 {RISK_PCT*100:.0f}% ｜ 動態追蹤止損＋雙階動態止盈"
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
    exp_newly_opened: Optional[List[Dict[str, str]]] = None,
    exp_newly_closed: Optional[List[Dict[str, str]]] = None,
    bstocks_signals: Optional[List[LiveSignal]] = None,
    bs_newly_opened: Optional[List[Dict[str, str]]] = None,
    bs_newly_closed: Optional[List[Dict[str, str]]] = None,
    deep_pb_signals: Optional[List[LiveSignal]] = None,
    dp_newly_opened: Optional[List[Dict[str, str]]] = None,
    dp_newly_closed: Optional[List[Dict[str, str]]] = None,
    vix_snap: Optional[qx.VixSnapshot] = None,
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot] = None,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    cross_risk_summary: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Send Discord Rich Embed & optional Telegram alerts across ALL sleeves (Main, Squeeze, Deep Pullback Plan O, Expansion, Binance bStocks).
    Fixes P0 bug where Expansion / bStocks / Plan O entries or intraday SL settlements failed to trigger push notifications.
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
    has_trade_event = bool(
        newly_opened or newly_closed
        or sq_newly_opened or sq_newly_closed
        or dp_newly_opened or dp_newly_closed
        or exp_newly_opened or exp_newly_closed
        or bs_newly_opened or bs_newly_closed
    )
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
            exp_newly_opened=exp_newly_opened,
            exp_newly_closed=exp_newly_closed,
            bstocks_signals=bstocks_signals,
            bs_newly_opened=bs_newly_opened,
            bs_newly_closed=bs_newly_closed,
            deep_pb_signals=deep_pb_signals,
            dp_newly_opened=dp_newly_opened,
            dp_newly_closed=dp_newly_closed,
            vix_snap=vix_snap,
            radar_snap=radar_snap,
            gold_radar_snap=gold_radar_snap,
            coin_catalysts=coin_catalysts,
            cross_risk_summary=cross_risk_summary,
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
        reg_zh = qx.regime_zh_short(macro_snap.lag1_regime)
        tg_lines = [
            f"📊 華爾街總經 × 幣股金 4H 量化戰報 ({tw_now})",
            f"🌐 總經：{reg_zh} ({macro_snap.lag1_score:+.1f}/±8.0) ｜ 單筆風險：{RISK_PCT*100:.0f}%",
        ]
        if radar_snap is not None:
            tg_bias = qx._compute_macro_bias_and_delta(
                radar_snap,
                macro_snap,
                vix_snap,
                persist=False,
                bar_key=latest_bar_tw,
                gold_radar=gold_radar_snap,
            )
            tg_lines.append(f"🎯 多空速判：{tg_bias['dir_lbl']} ｜ {tg_bias['trend_lbl']}")
            fw_s = f"CME {radar_snap.fed_watch.label_zh}" if radar_snap.fed_watch else ""
            fs_s = f"Fed語氣 {radar_snap.fed_speak.stance_label_zh}" if radar_snap.fed_speak else ""
            if fw_s or fs_s:
                tg_lines.append(" ｜ ".join([x for x in (fw_s, fs_s) if x]))
        for grp_lbl, slv_tag, s_list in (
            ("主力", "TREND", signals),
            ("美股現貨", "BSTOCKS", bstocks_signals or []),
            ("蓄力", "SQUEEZE", squeeze_signals or []),
            ("深度回踩", "DEEP_PB", deep_pb_signals or []),
            ("擴充", "EXPANSION", expansion_signals or []),
        ):
            for s in s_list:
                d = s.price_decimals
                if s.action in ("LONG", "SHORT"):
                    d_zh = "做多" if s.action == "LONG" else "做空"
                    p_tag_tg = format_slot_plan_tag(slv_tag, s.symbol)
                    tg_lines.append(
                        f"🎯 [{grp_lbl}·{p_tag_tg}] {s.symbol} 新單{d_zh} @ ${fmt_price(s.entry_price, d)} | 止損 ${fmt_price(s.initial_sl, d)} | 信心 {s.confidence_score or 0}分"
                    )
                elif grp_lbl == "主力" and not s.watch_only:
                    tg_lines.append(f"• [方案A] {s.symbol}: {qx.action_zh_label(s.action, s.raw_tech_signal)} (${fmt_price(s.close_price, d)})")
        for c_row in (
            newly_closed
            + (sq_newly_closed or [])
            + (dp_newly_closed or [])
            + (exp_newly_closed or [])
            + (bs_newly_closed or [])
        ):
            d_zh = "做多" if c_row.get("direction") == "LONG" else "做空"
            tg_lines.append(
                f"🧾 結算：{c_row['symbol']} {d_zh} 出場 ${c_row['exit_price']} -> ${float(c_row['realized_pnl_usd']):+.2f} ({c_row['realized_r']}R)"
            )
        if pages_url:
            tg_lines.append(f"🔗 全中文戰報與財經日曆：{pages_url}")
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
        f'<text x="{pad_x + 4}" y="{pad_y + 10}" fill="#94a3b8" font-size="10">樣本內訓練 70% ($300起)</text>'
        f'<text x="{split_x + 6:.1f}" y="{pad_y + 10}" fill="{oos_color}" font-size="10" font-weight="700">樣本外盲測 30% ($300起)</text>'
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
    bstocks_signals: Optional[List[LiveSignal]] = None,
    bstocks_ledger_rows: Optional[List[Dict[str, str]]] = None,
    bstocks_state_map: Optional[Dict[str, Dict[str, Any]]] = None,
    bstocks_backtests: Optional[Dict[str, AssetBacktestPair]] = None,
    deep_pb_signals: Optional[List[LiveSignal]] = None,
    deep_pb_ledger_rows: Optional[List[Dict[str, str]]] = None,
    vix_snap: Optional[qx.VixSnapshot] = None,
    radar_snap: Optional[qx.SpatiotemporalRadarSnapshot] = None,
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot] = None,
    asset_frames: Optional[Dict[str, pd.DataFrame]] = None,
    exp_frames: Optional[Dict[str, pd.DataFrame]] = None,
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None,
    cross_risk_summary: Optional[Dict[str, Any]] = None,
) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    updated_tw = now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")
    latest_bar_tw = signals[0].candle_close_tw if signals else "N/A"

    regime = macro_snap.lag1_regime
    regime_cls = "badge-green" if regime == "RISK_ON" else ("badge-red" if regime == "RISK_OFF" else "badge-amber")
    regime_label = (
        "風險偏好開啟（多頭順風・禁逆勢做空）"
        if regime == "RISK_ON"
        else ("避險防禦收縮（空頭防禦・禁追多單）" if regime == "RISK_OFF" else "中性震盪觀察（多空雙向依訊號操作）")
    )
    score_pct = max(0.0, min(100.0, (macro_snap.lag1_score + 8.0) / 16.0 * 100.0))

    active_dir_map: Dict[str, str] = {}
    for s_dm in list(signals) + list(expansion_signals or []) + list(squeeze_signals or []) + list(deep_pb_signals or []):
        if s_dm.watch_only:
            continue
        if s_dm.action in ("LONG", "SHORT"):
            active_dir_map[s_dm.symbol] = s_dm.action
        elif s_dm.action == "HOLDING" and s_dm.open_position_info:
            d_dm = str(s_dm.open_position_info.get("direction", ""))
            if d_dm in ("LONG", "SHORT"):
                active_dir_map[s_dm.symbol] = d_dm
    coin_catalysts_section_html = qx.render_coin_catalysts_section_html(coin_catalysts, active_dir_map)
    cat_tab_cnt = coin_catalysts.urgent_count if coin_catalysts is not None else 0

    def _friendly_wait_reason(reason: str) -> str:
        return qx.translate_reason_zh(reason)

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
            hist_parts.append(f"盲測勝率 <b>{s.hist_oos_wr_pct:.1f}%</b>")
        if s.hist_oos_payoff is not None:
            hist_parts.append(f"盈虧比 <b>{fmt_pf(s.hist_oos_payoff)}</b>")
        if s.hist_oos_pf is not None:
            hist_parts.append(f"獲利因子 <b>{fmt_pf(s.hist_oos_pf)}</b>")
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

    def _render_dynamic_tp_bar(s: LiveSignal) -> str:
        d_loc = s.price_decimals
        is_g = (s.symbol == "GOLD")
        q_rl = GOLD_TACTICAL_QUICK_R if is_g else CHOP_QUICK_TP_R
        b_rl = GOLD_TACTICAL_TP1_R if is_g else CHOP_TP1_R
        t2_rl = GOLD_TACTICAL_TP2_R if is_g else CHOP_TP2_R
        stall_n = GOLD_TACTICAL_STALL_BARS if is_g else CHOP_STALL_BARS
        atr_p = GOLD_TACTICAL_POST_TP1_ATR if is_g else CHOP_POST_TP1_ATR_MULT
        if s.tp1_hit:
            t2_s = f"${fmt_price(s.tp2_price, d_loc)}" if s.tp2_price is not None else "無上限追蹤"
            gear_tag = ("🐟 黃金戰術檔已收半倉鎖盈" if is_g else "🐟 震盪檔已減半鎖淨賺") if s.exit_gear_mode == "CHOP_HARVEST" else "🎯 動態止盈"
            tail_txt = (
                f'尾倉 {t2_rl:.2f}R 全平 <b>{t2_s}</b>（{atr_p:.2f}x ATR 追蹤＋橫盤 {stall_n} 根收割）'
                if s.exit_gear_mode == "CHOP_HARVEST"
                else f'尾倉極值全平 <b>{t2_s}</b>（每 4H 隨波段推遠）'
            )
            return (
                f'<div class="milestone-line">'
                f'{gear_tag}：<b class="pos">✅ 已落袋 ${s.partial_pnl_usd:+.2f}</b> ｜ '
                f'{tail_txt}</div>'
            )
        if s.tp1_price is not None:
            t2_s = f"${fmt_price(s.tp2_price, d_loc)}" if s.tp2_price is not None else "無上限"
            if s.exit_gear_mode == "CHOP_HARVEST" and s.chop_fast_tp_price is not None:
                g_title = "🐟 黃金戰術收割檔" if is_g else "🐟 震盪收割檔"
                return (
                    f'<div class="milestone-line">'
                    f'{g_title}：⚡ {q_rl:.2f}R 快收參考 <b class="cyan">${fmt_price(s.chop_fast_tp_price, d_loc)}</b> ｜ '
                    f'🎯 {b_rl:.2f}R 減 {s.tp1_pct}% <b class="pos">${fmt_price(s.tp1_price, d_loc)}</b>（帳本結算＋鎖必賺）｜ '
                    f'尾倉 {t2_rl:.2f}R 全平 <b>{t2_s}</b></div>'
                )
            chop_ref = (
                f' <span class="muted">（短打參考 {q_rl:.2f}R ${fmt_price(s.chop_fast_tp_price, d_loc)} / {b_rl:.2f}R ${fmt_price(s.chop_bal_tp_price, d_loc)}）</span>'
                if (s.chop_fast_tp_price is not None and s.chop_bal_tp_price is not None)
                else ""
            )
            gear_pfx = "🐋 大魚獵殺檔" if s.chop_fast_tp_price is not None else "🎯 動態止盈"
            return (
                f'<div class="milestone-line">'
                f'{gear_pfx}：分批減 {s.tp1_pct}% <b class="pos">${fmt_price(s.tp1_price, d_loc)}</b> ｜ '
                f'極值全平 <b>{t2_s}</b>{chop_ref}</div>'
            )
        return ""

    # Macro cards (shown inside the Macro tab with plain-Chinese meta-guides)
    macro_cards = []
    for ticker, comp in macro_snap.components.items():
        sc = comp["score"]
        sc_cls = "pos" if sc > 0 else ("neg" if sc < 0 else "neu")
        roc5_cls = "pos" if comp["roc5_pct"] >= 0 else "neg"
        unit = comp["unit"]
        val_str = f"{unit}{comp['close']:,.2f}" if unit == "$" else f"{comp['close']:,.2f}{unit}"
        st_zh, gd_zh = qx.explain_macro_component_zh(ticker, comp["close"], comp["ma20"], comp["roc5_pct"], sc)
        macro_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <div><div class="ticker-name">{html.escape(comp['label'])}</div><div class="ticker-code">代號 {html.escape(ticker)}</div></div>
            <span class="score-pill {sc_cls}">貢獻 {sc:+.1f} / ±{comp['max_abs']:.0f} 分</span>
          </div>
          <div class="macro-price">{val_str}</div>
          <div style="margin-bottom:6px;"><span class="badge {'badge-green' if sc > 0 else ('badge-red' if sc < 0 else 'badge-amber')}">{html.escape(st_zh)}</span></div>
          <div class="macro-meta">
            <span>5日漲跌 <strong class="{roc5_cls}">{comp['roc5_pct']:+.2f}%</strong></span>
            <span>離20日均線 <strong>{comp['vs_ma20_pct']:+.2f}%</strong></span>
          </div>
          <div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {html.escape(gd_zh)}</div>
        </div>
        """)

    if vix_snap is not None:
        v_roc_cls = "neg" if vix_snap.roc5_pct > 0 else "pos"
        v_vs_ma = ((vix_snap.close / vix_snap.ma20 - 1.0) * 100.0) if vix_snap.ma20 else 0.0
        macro_cards.append(f"""
        <div class="card">
          <div class="card-top">
            <div><div class="ticker-name">華爾街 VIX 恐慌指數</div><div class="ticker-code">代號 ^VIX（美股現貨保護傘）</div></div>
            <span class="badge {vix_snap.badge_cls}">{html.escape(vix_snap.level_zh)}</span>
          </div>
          <div class="macro-price">{vix_snap.close:.2f}</div>
          <div class="macro-meta">
            <span>5日變動 <strong class="{v_roc_cls}">{vix_snap.roc5_pct:+.2f}%</strong></span>
            <span>離20日均線 <strong>{v_vs_ma:+.2f}%</strong></span>
          </div>
          <div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {html.escape(vix_snap.plain_guide)}</div>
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
            "venue": s.venue,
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
            btc_cat_html = qx.render_coin_catalyst_inline_html(s.symbol, coin_catalysts, "")
            btc_watch_html = f"""
            <div class="btc-strip" data-symbol="{sym_id}" data-inst="{html.escape(s.resolved_inst_id)}" style="flex-wrap:wrap;">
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
              {f'<div style="width:100%;margin-top:4px;">{btc_cat_html}</div>' if btc_cat_html else ''}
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
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": 0.0,
                "qty": qty_new,
                "riskUsd": risk_new,
            })
            main_gear_cls = "badge-amber" if s.active_entry_gear_zh.startswith("🐋") else "badge-cyan"
            main_gear_html = (
                f'<div style="margin-top:5px;font-size:0.74rem;"><span class="badge {main_gear_cls}" style="font-size:0.68rem;padding:2px 7px;">{html.escape(s.active_entry_gear_zh)}</span></div>'
                if s.active_entry_gear_zh else ""
            )
            plan_html = f"""
            <div class="focus-panel focus-new">
              {_render_confidence_bar(s)}
              {main_gear_html}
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
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            part_f = float(s.open_position_info.get("partial_pnl_usd") or 0.0)
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            card_tone = "tone-hold-long" if is_long else "tone-hold-short"
            badge_cls = "badge-green" if is_long else "badge-red"
            badge_txt = f"持倉中 · {dir_zh}"

            upnl = part_f + ((s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f)
            upnl_r = (upnl / risk_f) if risk_f > 0 else 0.0
            upnl_cls = "pos" if upnl >= 0 else "neg"
            total_init_upnl += upnl
            holding_count += 1
            tp_banner_hint = (
                f"｜已減倉 +${part_f:.2f}" if s.tp1_hit
                else (f"｜動態TP1 ${fmt_price(s.tp1_price, d)}" if s.tp1_price else "")
            )
            holding_summaries.append(f"{s.symbol} {dir_zh}（動態止損 ${fmt_price(s.trailing_sl, d)}{tp_banner_hint}）")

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

            asset_live_meta.update({
                "holding": True,
                "direction": dir_s,
                "entryPrice": ep,
                "entryTsMs": int(float(s.open_position_info.get("entry_ts_ms") or 0)),
                "lastConfirmedTsMs": int(s.candle_open_ts_ms),
                "trailingSl": float(s.trailing_sl),
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": part_f,
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            plan_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現＋已減倉盈虧 <span class="live-mini-tag" id="upnl-tag-{sym_id}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{sym_id}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">動態止損 ({html.escape(s.sl_stage)})</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ 現存 {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_dist_cls}" id="live-sl-dist-{sym_id}">{sl_dist_str}</span>
              </div>
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        else:
            friendly_reason = _friendly_wait_reason(s.reason)
            gold_reg_line = ""
            if s.symbol == "GOLD":
                g_b_cls = "badge-green" if s.macro_regime == "GOLD_BULL" else ("badge-red" if s.macro_regime == "GOLD_BEAR" else "badge-amber")
                gold_reg_line = (
                    f'<div style="margin-top:5px;font-size:0.74rem;">'
                    f'🥇 黃金專屬風向：<span class="badge {g_b_cls}" style="font-size:0.68rem;padding:1px 6px;">'
                    f'{html.escape(qx.regime_zh_short(s.macro_regime))} ({s.macro_score:+.2f}分)</span></div>'
                )
            range_box_html = (
                f'<div id="gold-chop-range-box" style="margin-top:6px;padding:6px 9px;border-radius:8px;'
                f'background:rgba(56,189,248,0.09);border:1px solid rgba(56,189,248,0.35);'
                f'font-size:0.73rem;color:#bae6fd;line-height:1.48;">{html.escape(s.range_hint_zh)}</div>'
                if s.range_hint_zh else ""
            )
            tac_box_html = (
                f'<div style="margin-top:7px;padding:7px 9px;border-radius:8px;background:rgba(245,158,11,0.10);'
                f'border:1px dashed rgba(245,158,11,0.45);font-size:0.75rem;color:#fde68a;line-height:1.45;">'
                f'{html.escape(s.tactical_hint_zh)}</div>'
                if s.tactical_hint_zh else ""
            )
            main_gear_wait_cls = "badge-amber" if s.active_entry_gear_zh.startswith("🐋") else "badge-cyan"
            main_gear_wait_html = (
                f'<div style="margin-top:5px;font-size:0.74rem;"><span class="badge {main_gear_wait_cls}" style="font-size:0.68rem;padding:2px 7px;">{html.escape(s.active_entry_gear_zh)}</span></div>'
                if s.active_entry_gear_zh else ""
            )
            plan_html = f"""
            <div class="focus-panel focus-wait">
              <div class="wait-main">{html.escape(friendly_reason)}</div>
              <div class="wait-sub">策略：{html.escape(s.strategy_label)}</div>
              {main_gear_wait_html}
              {gold_reg_line}
              {range_box_html}
              {tac_box_html}
              {_render_confidence_bar(s)}
            </div>
            """

        live_assets_payload.append(asset_live_meta)
        rsi_hint = "超買偏熱" if s.rsi14 >= 70 else ("超賣偏冷" if s.rsi14 <= 30 else ("偏強" if s.rsi14 >= 55 else ("偏弱" if s.rsi14 <= 45 else "中性")))
        main_name_map = {"GOLD": "黃金永續", "SOL": "Solana", "ETH": "以太坊"}
        zh_sub = main_name_map.get(s.symbol, s.name)

        active_signal_cards.append(f"""
        <div class="sig-card {card_tone}" id="card-{sym_id}" data-symbol="{sym_id}" data-inst="{html.escape(s.resolved_inst_id)}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{sym_id}</span>
              <span class="sym-sub">{html.escape(zh_sub)} · {html.escape(s.resolved_inst_id)}</span>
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
          {qx.render_coin_catalyst_inline_html(s.symbol, coin_catalysts, active_dir_map.get(s.symbol, "")) if s.symbol != "GOLD" else ""}
          <details class="tech-details">
            <summary>📊 點擊展開技術指標與白話數據解讀</summary>
            <div class="ind-strip">
              <span>4H 確認收盤價 <b>${fmt_price(s.close_price, d)}</b></span>
              <span>平均波幅 ATR14 <b>${fmt_price(s.atr14, d)}</b></span>
              <span>強弱熱度 RSI14 <b>{s.rsi14:.1f} ({rsi_hint})</b></span>
              <span>短期均線 EMA21 <b>${fmt_price(s.ema21, d)}</b></span>
              <span>中期均線 EMA50 <b>${fmt_price(s.ema50, d)}</b></span>
              <span>多空生命線 EMA100 <b>${fmt_price(s.ema100, d)}</b></span>
              <span>8H 等效資金費率 <b>{fr_str}</b></span>
              <span>市場未平倉量 <b>{oi_str}</b></span>
              <span>交易標的代號 <b>{html.escape(s.resolved_inst_id)}</b></span>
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
            f"🚨 <strong>數據熔斷暫停開新單：</strong>{html.escape(ev.display_title)}（{html.escape(ev.event_tw_str)}），"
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
          <td rowspan="2" class="sym-cell"><strong>{asset.symbol}</strong><br><span class="muted">{html.escape(qx.strategy_zh_name(asset.strategy))}<br>{'總經濾網開' if asset.use_macro_filter else '獨立運作'}</span></td>
          <td><span class="mode-tag tag-tech">樣本內 70%</span> <span class="muted">{html.escape(im.period_str)}</span></td>
          <td>{im.trades}</td>
          <td>{im.win_rate_pct:.1f}%</td>
          <td>{fmt_pf(im.payoff_ratio)}</td>
          <td>{fmt_pf(im.profit_factor)}</td>
          <td class="{'pos' if im.total_return_pct >= 0 else 'neg'}">{im.total_return_pct:+.2f}%</td>
          <td class="neg">{im.max_drawdown_pct:.2f}%</td>
          <td>${im.final_equity:,.2f}</td>
        </tr>
        <tr class="macro-row">
          <td><span class="mode-tag tag-macro">樣本外盲測 30%</span> <span class="muted">{html.escape(om.period_str)}</span></td>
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
            <strong>{asset.symbol} 淨值成長曲線 {html.escape(note_s)}</strong>
            <span class="muted">單筆 2% 風險 / 2.5倍ATR移動止損</span>
          </div>
          {_build_is_oos_svg(im.equity_curve, om.equity_curve, width=420, height=130)}
          <div class="eq-foot">
            <span>樣本內：<b>{im.total_return_pct:+.1f}%</b> (獲利因子 {fmt_pf(im.profit_factor)}, 回撤 {im.max_drawdown_pct:.1f}%)</span>
            <span>盲測區：<b class="{'pos' if om.total_return_pct >= 0 else 'neg'}">{om.total_return_pct:+.1f}%</b> (獲利因子 {fmt_pf(om.profit_factor)}, 回撤 {om.max_drawdown_pct:.1f}%)</span>
          </div>
        </div>
        """)

    # Interactive Full-Month Chinese Calendar & Quant Encyclopedia Panels
    interactive_calendar_html = qx.render_interactive_calendar_html(blackout.calendar_items, now_utc)
    system_guide_html = qx.render_system_guide_html()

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
        st_zh = "持倉中" if st == "OPEN" else "已結算"
        dir_s = r.get("direction", "")
        dir_cls = "badge-green" if dir_s == "LONG" else "badge-red"
        dir_zh = "做多" if dir_s == "LONG" else "做空"
        pnl_raw = r.get("realized_pnl_usd", "")
        if pnl_raw != "":
            pv = float(pnl_raw)
            pnl_html = f'<span class="{"pos" if pv >= 0 else "neg"}"><strong>${pv:+.2f}</strong> ({html.escape(r.get("realized_r", ""))}倍風險)</span>'
        else:
            pnl_html = '<span class="muted">持倉移動止損追蹤中</span>'
        cum_raw = r.get("cum_pnl_usd", "")
        cum_html = f"${float(cum_raw):+.2f}" if cum_raw != "" else "—"
        ledger_trs.append(f"""
        <tr data-status="{html.escape(st)}">
          <td><span class="badge {st_cls}">{st_zh}</span></td>
          <td><strong>{html.escape(r.get('symbol', ''))}</strong> <span class="badge {dir_cls}">{dir_zh}</span></td>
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

    dp_signals_list = deep_pb_signals or []
    dp_rows_all = deep_pb_ledger_rows or []
    dp_open_rows = [r for r in dp_rows_all if r.get("status") == "OPEN"]

    arena_table_rows: List[str] = []
    for item in (arena_results or []):
        cfg = item["cfg"]
        bt_is: BacktestMetrics = item["bt_is"]
        bt_oos: BacktestMetrics = item["bt_oos"]
        lv = item["live"]
        open_txt = "、".join(lv["open_labels"]) if lv["open_labels"] else "空手待命"
        live_pnl_cls = "pos" if lv["realized_pnl_usd"] > 0 else ("neg" if lv["realized_pnl_usd"] < 0 else "muted")
        open_upnl_v = float(lv.get("open_upnl_usd", 0.0))
        open_upnl_html = (
            f'<br><span class="{"pos" if open_upnl_v >= 0 else "neg"}" style="font-size:0.74rem;">持倉浮盈虧 ${open_upnl_v:+.2f}</span>'
            if lv["open_count"] > 0 else ""
        )
        row_cls = "macro-row" if cfg["code"] in ("D", "G", "I", "J", "M", "N", "O") else ""
        max_sd = int(lv.get("max_same_dir", 0))
        dir_warn_html = (
            f' <span class="badge badge-amber" style="font-size:0.68rem;">⚠️ 同向 {max_sd} 倉</span>'
            if max_sd >= 5 else ""
        )
        arena_table_rows.append(f"""
        <tr class="{row_cls}">
          <td><strong>{html.escape(cfg['name'])}</strong> <span class="mode-tag tag-macro">{html.escape(cfg['tag'])}</span><br><span class="muted">{html.escape(cfg['desc'])}</span></td>
          <td><strong>{cfg['risk_pct']*100:.1f}%</strong></td>
          <td>獲利因子 <strong>{fmt_pf(bt_is.profit_factor)}</strong><br><span class="{'pos' if bt_is.total_return_pct >= 0 else 'neg'}">{bt_is.total_return_pct:+.1f}%</span> <span class="muted">/ 回撤 {bt_is.max_drawdown_pct:.1f}%</span></td>
          <td>獲利因子 <strong class="cyan">{fmt_pf(bt_oos.profit_factor)}</strong> <span class="muted">({bt_oos.win_rate_pct:.0f}%勝)</span><br><span class="{'pos' if bt_oos.total_return_pct >= 0 else 'neg'}"><strong>{bt_oos.total_return_pct:+.1f}%</strong></span> <span class="muted">/ 回撤 {bt_oos.max_drawdown_pct:.1f}%</span></td>
          <td>已結算 <strong>{lv['closed_trades']}</strong> 筆 <span class="muted">({lv['win_rate_pct']:.0f}%勝)</span><br><span class="{live_pnl_cls}"><strong>${lv['realized_pnl_usd']:+.2f}</strong> ({lv['realized_r']:+.2f}R)</span>{open_upnl_html}</td>
          <td><span class="badge {'badge-blue' if lv['open_count'] else 'badge-slate'}">持倉 {lv['open_count']} 筆</span>{dir_warn_html}<br><span class="muted">{html.escape(open_txt)}</span></td>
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
            "venue": s.venue,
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
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": 0.0,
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
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            part_f = float(s.open_position_info.get("partial_pnl_usd") or 0.0)
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-hold-long" if is_long else "tone-hold-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"蓄力持倉 · {dir_zh}"
            upnl = part_f + ((s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f)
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
                "lastConfirmedTsMs": int(s.candle_open_ts_ms),
                "trailingSl": float(s.trailing_sl),
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": part_f,
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            p_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現＋已減倉盈虧 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{dom_key}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">動態止損 ({html.escape(s.sl_stage)})</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ 現存 {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_cls}" id="live-sl-dist-{dom_key}">{sl_str}</span>
              </div>
              {_render_dynamic_tp_bar(s)}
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
        sq_gear_cls = "badge-amber" if s.active_entry_gear_zh.startswith("🐋") else "badge-cyan"
        sq_gear_html = (
            f'<div style="margin-top:5px;font-size:0.72rem;"><span class="badge {sq_gear_cls}" style="font-size:0.67rem;padding:1px 6px;">{html.escape(s.active_entry_gear_zh)}</span></div>'
            if s.active_entry_gear_zh else ""
        )
        sq_cat_html = (
            qx.render_coin_catalyst_inline_html(s.symbol, coin_catalysts, active_dir_map.get(s.symbol, ""))
            if s.symbol != "GOLD" else ""
        )
        sq_cards_html.append(f"""
        <div class="sig-card {c_tone}" id="card-{dom_key}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{sym_id}</span>
              <span class="sym-sub">低波布林蓄力 · {html.escape(s.resolved_inst_id)}</span>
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
          {sq_gear_html}
          {sq_cat_html}
        </div>
        """)

    sq_ledger_rows_html: List[str] = []
    for r in reversed(sq_rows_all):
        st = r.get("status", "")
        dir_s = r.get("direction", "")
        st_badge = '<span class="badge badge-blue">持倉中</span>' if st == "OPEN" else '<span class="badge badge-slate">已結算</span>'
        dir_badge = '<span class="badge badge-green">做多</span>' if dir_s == "LONG" else '<span class="badge badge-red">做空</span>'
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
        strat_short = qx.strategy_zh_name(s.strategy)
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
        exp_gear_cls = "badge-amber" if s.active_entry_gear_zh.startswith("🐋") else "badge-cyan"
        exp_gear_html = (
            f'<div style="margin-top:4px;font-size:0.72rem;"><span class="badge {exp_gear_cls}" style="font-size:0.67rem;padding:1px 6px;">{html.escape(s.active_entry_gear_zh)}</span></div>'
            if s.active_entry_gear_zh else ""
        )
        role_note_html = (
            f'<div class="muted" style="font-size:0.74rem;margin-top:4px;">'
            f'{html.escape(coin_meta["note"])} ｜ {macro_mode_txt} ｜ {fr_txt} · {oi_txt}</div>'
            if coin_meta.get("note") else ""
        ) + exp_gear_html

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
        elif s.strategy in ("D_BB_TrendPB", "D_EMA50_DeepPB"):
            e50_above = exp_st.get("ema50_above_ema100")
            if e50_above is True:
                state_pill = '<span class="sl-pill pos">多頭結構（EMA50 &gt; EMA100｜等待回踩低接）</span>'
            elif e50_above is False:
                state_pill = '<span class="sl-pill neg">空頭結構（EMA50 ≤ EMA100｜等待反彈高空不追跌）</span>'
            else:
                state_pill = '<span class="sl-pill neu">均線結構計算中</span>'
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
            "venue": s.venue,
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
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": 0.0,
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
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            part_f = float(s.open_position_info.get("partial_pnl_usd") or 0.0)
            dir_s = s.open_position_info["direction"]
            is_long = (dir_s == "LONG")
            dir_zh = "做多" if is_long else "做空"
            c_tone = "tone-hold-long" if is_long else "tone-hold-short"
            b_cls = "badge-green" if is_long else "badge-red"
            b_txt = f"擴充持倉 · {dir_zh}"
            upnl = part_f + ((s.close_price - ep) * qty_f if is_long else (ep - s.close_price) * qty_f)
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
                "lastConfirmedTsMs": int(s.candle_open_ts_ms),
                "trailingSl": float(s.trailing_sl),
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": part_f,
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            p_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">未實現＋已減倉盈虧 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{dom_key}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">動態止損 ({html.escape(s.sl_stage)})</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">進場 ${fmt_price(ep, d)} ｜ 現存 {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_cls}" id="live-sl-dist-{dom_key}">{sl_str}</span>
              </div>
              {_render_dynamic_tp_bar(s)}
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
          {qx.render_coin_catalyst_inline_html(s.symbol, coin_catalysts, active_dir_map.get(s.symbol, ""))}
          {oos_hint_html}
        </div>
        """)

    exp_ledger_rows_html: List[str] = []
    for r in reversed(exp_rows_all):
        st = r.get("status", "")
        dir_s = r.get("direction", "")
        st_badge = '<span class="badge badge-blue">持倉中</span>' if st == "OPEN" else '<span class="badge badge-slate">已結算</span>'
        dir_badge = '<span class="badge badge-green">做多</span>' if dir_s == "LONG" else '<span class="badge badge-red">做空</span>'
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
        "擴充 8 幣組（DOGE / ZEC / NEAR / STRK / AERO / ZK / WIF / ENA）已上線獨立平行追蹤，待下一次確認訊號自動建倉並對帳。</td></tr>"
    )

    # Binance Spot US Equities (`bStocks`) Cards & Independent Settlement Ledger (`docs/bstocks_signals.csv`)
    bs_signals_list = bstocks_signals or []
    bs_rows_all = bstocks_ledger_rows or []
    bs_open_rows = [r for r in bs_rows_all if r.get("status") == "OPEN"]
    bs_closed_rows = [r for r in bs_rows_all if r.get("status") == "CLOSED"]
    bs_cum_pnl = sum(float(r["realized_pnl_usd"]) for r in bs_closed_rows if r.get("realized_pnl_usd"))
    bs_wins = sum(1 for r in bs_closed_rows if r.get("realized_pnl_usd") and float(r["realized_pnl_usd"]) > 0)
    bs_wr = (bs_wins / len(bs_closed_rows) * 100.0) if bs_closed_rows else 0.0

    bs_cards_html: List[str] = []
    bs_ticker_by_sym = {a.symbol: a.underlying_ticker for a in BSTOCKS_ASSETS}
    bs_signals_sorted = sorted(
        bs_signals_list,
        key=lambda x: 0 if x.action == "LONG" else (1 if x.action == "HOLDING" else 2),
    )
    for s in bs_signals_sorted:
        d = s.price_decimals
        sym_id = html.escape(s.symbol)
        dom_key = f"BS-{sym_id}"
        bmeta = BSTOCKS_META.get(s.symbol, {"name_zh": s.name, "tier": "美股現貨", "tier_cls": "badge-cyan", "note": ""})
        bs_st = (bstocks_state_map or {}).get(s.symbol, {})
        bs_bt = (bstocks_backtests or {}).get(s.symbol)
        strat_zh = qx.strategy_zh_name(s.strategy)
        vol24_txt = f"24H成交 {fmt_oi_usd(s.oi_usd)}"
        sp_txt = f"點差 {s.spread_bps:.1f}bp" if s.spread_bps is not None else "點差極薄"
        is_etf_bs = not bool(bs_ticker_by_sym.get(s.symbol, ""))
        earn_txt = (
            f"下次財報 {s.next_earnings_str}"
            if s.next_earnings_str
            else ("ETF 無單一個股財報雷" if is_etf_bs else "下次財報日待公布")
        )

        if s.strategy == "C_VolSqueeze":
            bb_w = bs_st.get("bb_width_pct")
            bb_q = bs_st.get("bb_q25_pct")
            is_sq = bool(bs_st.get("is_squeezed", False))
            bs_state_pill = (
                f'<span class="sl-pill pos">平日低波壓縮蓄力中（帶寬 {bb_w:.2f}% ≤ 門檻 {bb_q:.2f}%）</span>'
                if (is_sq and bb_w is not None and bb_q is not None)
                else (
                    f'<span class="sl-pill neu">常態波動中（帶寬 {bb_w:.2f}% &gt; 壓縮門檻 {bb_q:.2f}%）</span>'
                    if (bb_w is not None and bb_q is not None)
                    else '<span class="sl-pill neu">平日波動率計算中</span>'
                )
            )
        elif s.strategy == "A_Donchian":
            above_e100 = bs_st.get("close_above_ema100")
            dc_h = bs_st.get("dc_high20")
            if above_e100 is True and dc_h is not None:
                bs_state_pill = f'<span class="sl-pill pos">多頭區間（站上 EMA100｜收盤突破 ${fmt_price(dc_h, d)} 買入）</span>'
            else:
                bs_state_pill = '<span class="sl-pill neu">防禦區間（低於 EMA100 長期均線｜現貨空手抱 USDT）</span>'
        else:
            ema_bull = bs_st.get("ema_bull")
            bs_state_pill = (
                '<span class="sl-pill pos">多頭排列（EMA21 &gt; EMA50｜待回踩收陽確認買入）</span>'
                if ema_bull is True
                else '<span class="sl-pill neu">整理／空頭排列（現貨空手抱 USDT 等待轉多）</span>'
            )

        bs_oos_html = ""
        if bs_bt is not None:
            o_m = bs_bt.oos_metrics
            bs_oos_html = (
                f'<div class="muted" style="font-size:0.73rem;margin-top:5px;">'
                f'幣安上架起始 {bs_bt.start_str}（{bs_bt.total_bars} 根 4H）｜盲測期報酬 '
                f'<span class="{"pos" if o_m.total_return_pct >= 0 else "neg"}"><b>{o_m.total_return_pct:+.1f}%</b></span> · '
                f'最大回撤 {o_m.max_drawdown_pct:.1f}%</div>'
            )

        bs_live_meta: Dict[str, Any] = {
            "symbol": s.symbol,
            "domKey": dom_key,
            "venue": "BINANCE_SPOT",
            "isPrimary": False,
            "instId": s.resolved_inst_id,
            "decimals": d,
            "close4h": float(s.close_price),
            "holding": False,
        }
        c_tone = "tone-wait"
        b_cls = "badge-slate"
        b_txt = "空手抱 USDT"
        if s.action == "LONG":
            c_tone = "tone-long"
            b_cls = "badge-green"
            b_txt = "現貨買入做多"
            ep_bs = float(s.entry_price or s.close_price)
            sl_bs = float(s.initial_sl or 0.0)
            qty_bs = float(s.position_qty or 0.0)
            risk_bs = float(s.risk_usd or (BASE_CAPITAL_USD * RISK_PCT))
            upnl_bs = (s.close_price - ep_bs) * qty_bs
            upnl_r_bs = (upnl_bs / risk_bs) if risk_bs > 0 else 0.0
            upnl_cls_bs = "pos" if upnl_bs >= 0 else "neg"
            sl_dist_bs = ((s.close_price - sl_bs) / s.close_price * 100.0) if (s.close_price > 0 and sl_bs > 0) else 0.0
            sl_cls_bs = "neg" if sl_dist_bs <= 0 else ("neu" if sl_dist_bs < 1.5 else "pos")
            sl_str_bs = f"觸及止損線 ({sl_dist_bs:+.2f}%)" if sl_dist_bs <= 0 else f"緩衝 +{sl_dist_bs:.2f}%"
            bs_live_meta.update({
                "holding": True,
                "direction": "LONG",
                "entryPrice": ep_bs,
                "entryTsMs": int(s.candle_open_ts_ms),
                "trailingSl": sl_bs,
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": 0.0,
                "qty": qty_bs,
                "riskUsd": risk_bs,
            })
            p_html = f"""
            <div class="focus-panel focus-new">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div><span class="f-lbl">幣安現貨買入參考</span><div class="f-big">${fmt_price(s.entry_price, d)}</div></div>
                <div class="right-align"><span class="f-lbl">必掛現貨止損賣單</span><div class="f-big neg">${fmt_price(s.initial_sl, d)}</div></div>
              </div>
              <div class="focus-meta-row">
                <span>建議買入 <b>{s.position_qty:.4f} 股代幣</b> (動用 ${s.notional_usd:,.1f} USDT · 1x無槓桿)</span>
                <span>最大風險 <b>${s.risk_usd:.2f}</b></span>
              </div>
              <div class="sl-bar-row" style="margin-top:6px;">
                <span>即時浮動 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span> <b class="{upnl_cls_bs}" id="live-upnl-{dom_key}">${upnl_bs:+.2f} <span class="f-sub">({upnl_r_bs:+.2f}R)</span></b></span>
                <span class="sl-pill {sl_cls_bs}" id="live-sl-dist-{dom_key}">{sl_str_bs}</span>
              </div>
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        elif s.action == "HOLDING" and s.open_position_info:
            ep = float(s.open_position_info["entry_price"])
            qty_f = float(s.open_position_info["qty"])
            risk_f = float(s.open_position_info.get("risk_usd") or (BASE_CAPITAL_USD * RISK_PCT))
            part_f = float(s.open_position_info.get("partial_pnl_usd") or 0.0)
            c_tone = "tone-hold-long"
            b_cls = "badge-green"
            b_txt = "現貨持倉續抱"
            upnl = part_f + (s.close_price - ep) * qty_f
            upnl_r = (upnl / risk_f) if risk_f > 0 else 0.0
            upnl_cls = "pos" if upnl >= 0 else "neg"
            sl_dist_pct = ((s.close_price - s.trailing_sl) / s.close_price * 100.0) if (s.close_price > 0 and s.trailing_sl) else 0.0
            sl_cls = "neg" if sl_dist_pct <= 0 else ("neu" if sl_dist_pct < 1.5 else "pos")
            sl_str = f"觸及止損線 ({sl_dist_pct:+.2f}%)" if sl_dist_pct <= 0 else f"緩衝 +{sl_dist_pct:.2f}%"
            bs_live_meta.update({
                "holding": True,
                "direction": "LONG",
                "entryPrice": ep,
                "entryTsMs": int(float(s.open_position_info.get("entry_ts_ms") or 0)),
                "lastConfirmedTsMs": int(s.candle_open_ts_ms),
                "trailingSl": float(s.trailing_sl),
                "tp1Price": float(s.tp1_price or 0.0),
                "tp2Price": float(s.tp2_price or 0.0),
                "partialPnlUsd": part_f,
                "qty": qty_f,
                "riskUsd": risk_f,
            })
            p_html = f"""
            <div class="focus-panel focus-hold">
              {_render_confidence_bar(s)}
              <div class="focus-main-row">
                <div>
                  <span class="f-lbl">現貨未實現＋已減倉盈虧 <span class="live-mini-tag" id="upnl-tag-{dom_key}">4H</span></span>
                  <div class="f-big {upnl_cls}" id="live-upnl-{dom_key}">${upnl:+.2f} <span class="f-sub">({upnl_r:+.2f}R)</span></div>
                </div>
                <div class="right-align">
                  <span class="f-lbl">動態止損 ({html.escape(s.sl_stage)})</span>
                  <div class="f-big cyan">${fmt_price(s.trailing_sl, d)}</div>
                </div>
              </div>
              <div class="sl-bar-row">
                <span class="muted">買入均價 ${fmt_price(ep, d)} ｜ 現存 {qty_f:.4f} {sym_id}</span>
                <span class="sl-pill {sl_cls}" id="live-sl-dist-{dom_key}">{sl_str}</span>
              </div>
              {_render_dynamic_tp_bar(s)}
            </div>
            """
        else:
            p_html = f"""
            <div class="focus-panel focus-wait">
              <div class="wait-main">{html.escape(_friendly_wait_reason(s.reason))}</div>
              <div class="wait-sub" style="margin-top:6px;">{bs_state_pill}</div>
              {_render_confidence_bar(s)}
            </div>
            """

        live_assets_payload.append(bs_live_meta)
        bs_gear_cls = "badge-amber" if s.active_entry_gear_zh.startswith("🐋") else "badge-cyan"
        bs_gear_html = (
            f'<div style="margin-top:5px;font-size:0.72rem;"><span class="badge {bs_gear_cls}" style="font-size:0.67rem;padding:1px 6px;">{html.escape(s.active_entry_gear_zh)}</span></div>'
            if s.active_entry_gear_zh else ""
        )
        bs_cards_html.append(f"""
        <div class="sig-card {c_tone}" id="card-{dom_key}">
          <div class="sig-head">
            <div>
              <span class="sym-title">{html.escape(bmeta['name_zh'])}</span>
              <span class="badge {bmeta['tier_cls']}" style="font-size:0.68rem;padding:2px 6px;margin-left:4px;">{html.escape(bmeta['tier'])}</span>
              <div class="sym-sub" style="margin-left:0;margin-top:2px;">幣安現貨 <code>{html.escape(s.resolved_inst_id)}</code> · {html.escape(strat_zh)}</div>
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
          {bs_gear_html}
          <div class="muted" style="font-size:0.74rem;margin-top:4px;">{html.escape(bmeta['note'])} ｜ {vol24_txt} · {sp_txt} ｜ {html.escape(earn_txt)}</div>
          {bs_oos_html}
        </div>
        """)

    bs_ledger_rows_html: List[str] = []
    for r in reversed(bs_rows_all):
        st = r.get("status", "")
        st_badge = '<span class="badge badge-blue">持倉中</span>' if st == "OPEN" else '<span class="badge badge-slate">已結算</span>'
        pnl_txt = '<span class="muted">現貨持倉追蹤中</span>'
        cum_txt = "—"
        if st == "CLOSED" and r.get("realized_pnl_usd"):
            pv = float(r["realized_pnl_usd"])
            rv = float(r.get("realized_r") or 0.0)
            pnl_txt = f'<span class="{"pos" if pv >= 0 else "neg"}"><strong>${pv:+.2f}</strong> ({rv:+.2f}倍風險)</span>'
        if r.get("cum_pnl_usd"):
            cv = float(r["cum_pnl_usd"])
            cum_txt = f'<span class="{"pos" if cv >= 0 else "neg"}"><strong>${cv:+.2f}</strong></span>'
        bs_ledger_rows_html.append(f"""
        <tr>
          <td>{st_badge}</td>
          <td><strong>{html.escape(r.get('symbol', ''))}</strong> <span class="badge badge-green">現貨做多</span></td>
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
    bs_ledger_body = "\n".join(bs_ledger_rows_html) if bs_ledger_rows_html else (
        '<tr><td colspan="10" class="muted center">'
        "幣安美股現貨池（輝達 NVDAB / 美光 MUB / 特斯拉 TSLAB / Google GOOGLB / 超微 AMDB / 那指 QQQB）已上線自動巡檢；當總經轉暖且出現平日放量突破／回踩確認訊號時將自動錄入並追蹤移動止損。</td></tr>"
    )

    # Priority Signal Ranking Board + Always-Visible All-Strategy Open Positions Overview (Main 3 + bStocks 6 + Squeeze 3 + DeepPB 3 + Expansion 8)
    grp_to_sleeve_tag: Dict[str, str] = {
        "主趨勢": "TREND",
        "美股現貨": "BSTOCKS",
        "低波蓄力": "SQUEEZE",
        "深度回踩": "DEEP_PB",
        "擴充池": "EXPANSION",
    }
    all_pool_slots: List[Tuple[str, LiveSignal]] = (
        [("主趨勢", s) for s in signals if not s.watch_only]
        + [("美股現貨", s) for s in bs_signals_list]
        + [("低波蓄力", s) for s in sq_signals_list]
        + [("深度回踩", s) for s in dp_signals_list]
        + [("擴充池", s) for s in exp_signals_list]
    )
    new_pool_entries = [(grp, s) for grp, s in all_pool_slots if s.action in ("LONG", "SHORT")]
    hold_pool_entries = [(grp, s) for grp, s in all_pool_slots if s.action == "HOLDING"]
    new_pool_entries.sort(key=lambda x: (x[1].confidence_score or 0, x[1].hist_oos_pf or 0.0), reverse=True)
    hold_pool_entries.sort(key=lambda x: (x[1].confidence_score or 0, x[1].hist_oos_pf or 0.0), reverse=True)

    # Refresh top callout banner across ALL strategy slots so multi-strategy entries/holdings are never omitted
    all_new_banner_items: List[str] = []
    all_hold_banner_items: List[str] = []
    for grp_b, s_b in all_pool_slots:
        d_b = s_b.price_decimals
        plan_tag_b = format_slot_plan_tag(grp_to_sleeve_tag[grp_b], s_b.symbol)
        prefix_b = f"[{plan_tag_b}] " if grp_b == "主趨勢" else f"[{grp_b}·{plan_tag_b}] "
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
            f"🚨 <strong>數據熔斷暫停開新單：</strong>{html.escape(ev.display_title)}（{html.escape(ev.event_tw_str)}），"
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

    # Build dedicated First-Screen All-Strategy Open Positions Overview across Main + bStocks + Squeeze + DeepPB + Expansion
    sleeve_open_specs = [
        ("主趨勢", "MAIN", open_rows, {s.symbol: s for s in signals if not s.watch_only}, "ledger", ""),
        ("美股現貨", "BS", bs_open_rows, {s.symbol: s for s in bs_signals_list}, "bstocks", "BS-"),
        ("低波蓄力", "SQ", sq_open_rows, {s.symbol: s for s in sq_signals_list}, "arena", "SQ-"),
        ("深度回踩", "DP", dp_open_rows, {s.symbol: s for s in dp_signals_list}, "arena", "DP-"),
        ("擴充池", "EXP", exp_open_rows, {s.symbol: s for s in exp_signals_list}, "arena", "EXP-"),
    ]
    open_board_rows: List[str] = []
    all_pool_init_upnl = 0.0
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
            part_op = float(
                (r_op.get("partial_pnl_usd") if (r_op and r_op.get("partial_pnl_usd")) else None)
                or (sig_op.partial_pnl_usd if sig_op else 0.0)
                or 0.0
            )
            tp1_hit_op = bool((r_op and r_op.get("tp1_hit") == "1") or (sig_op and sig_op.tp1_hit))
            tp1_op = (
                float(r_op["dynamic_tp1"]) if (r_op and r_op.get("dynamic_tp1"))
                else (sig_op.tp1_price if (sig_op and sig_op.tp1_price) else None)
            )
            tp2_op = (
                float(r_op["dynamic_tp2"]) if (r_op and r_op.get("dynamic_tp2"))
                else (sig_op.tp2_price if (sig_op and sig_op.tp2_price) else None)
            )
            tp1_pct_op = (sig_op.tp1_pct if (sig_op and sig_op.tp1_pct) else (35 if sym_op == "GOLD" else (30 if grp_lbl == "美股現貨" else 25)))
            sl_stg_op = (
                (r_op.get("sl_stage") if (r_op and r_op.get("sl_stage")) else None)
                or (sig_op.sl_stage if (sig_op and sig_op.sl_stage) else "2.5x ATR 吊燈")
            )

            upnl_op = part_op + ((close_op - ep_op) * qty_op if is_long_op else (ep_op - close_op) * qty_op)
            all_pool_init_upnl += upnl_op
            upnl_r_op = (upnl_op / risk_op) if risk_op > 0 else 0.0
            upnl_cls_op = "pos" if upnl_op >= 0 else "neg"
            sl_dist_op = (
                ((close_op - tsl_op) / close_op * 100.0 if is_long_op else (tsl_op - close_op) / close_op * 100.0)
                if (close_op > 0 and tsl_op > 0) else 0.0
            )
            sl_cls_op = "neg" if sl_dist_op <= 0 else ("neu" if sl_dist_op < 1.5 else "pos")
            sl_str_op = f"觸及止損線 ({sl_dist_op:+.2f}%)" if sl_dist_op <= 0 else f"緩衝 +{sl_dist_op:.2f}%"

            venue_op = (sig_op.venue if sig_op is not None else ("BINANCE_SPOT" if grp_lbl == "美股現貨" else "OKX_SWAP"))
            open_dom_key = f"OPEN-{slot_pfx}-{sym_op}"
            live_assets_payload.append({
                "symbol": sym_op,
                "domKey": open_dom_key,
                "slotPfx": slot_pfx,
                "venue": venue_op,
                "isOpenBoard": True,
                "isPrimary": False,
                "instId": inst_op,
                "decimals": d_op,
                "close4h": close_op,
                "holding": True,
                "direction": dir_op,
                "entryPrice": ep_op,
                "entryTsMs": entry_ts_op,
                "lastConfirmedTsMs": int(sig_op.candle_open_ts_ms) if sig_op is not None else entry_ts_op,
                "trailingSl": tsl_op,
                "tp1Price": float(tp1_op or 0.0),
                "tp2Price": float(tp2_op or 0.0),
                "partialPnlUsd": part_op,
                "qty": qty_op,
                "riskUsd": risk_op,
            })

            grp_tag_cls = "tag-macro" if grp_lbl in ("主趨勢", "美股現貨") else "tag-tech"
            plan_tag_op = format_slot_plan_tag(grp_to_sleeve_tag[grp_lbl], sym_op)
            plan_badge_op = (
                f' <span class="badge badge-cyan" style="font-size:0.65rem;padding:1px 5px;">'
                f'{html.escape(plan_tag_op)}</span>'
            )
            tier_extra = ""
            if grp_lbl == "擴充池" and sym_op in EXPANSION_COIN_META:
                cm_op = EXPANSION_COIN_META[sym_op]
                tier_extra = (
                    f' <span class="badge {cm_op["tier_cls"]}" style="font-size:0.66rem;padding:1px 6px;">'
                    f'{html.escape(cm_op["tier"])}</span>'
                )
            elif grp_lbl == "美股現貨" and sym_op in BSTOCKS_META:
                bm_op = BSTOCKS_META[sym_op]
                tier_extra = (
                    f' <span class="badge {bm_op["tier_cls"]}" style="font-size:0.66rem;padding:1px 6px;">'
                    f'{html.escape(bm_op["name_zh"])}</span>'
                )
            dir_badge_op = (
                '<span class="badge badge-green">做多</span>'
                if is_long_op else '<span class="badge badge-red">做空</span>'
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
                    f'<br><span class="muted">盲測 {wr_op} · 獲利因子 {pf_op}</span>'
                )

            target_card_id = f"card-{card_pfx}{sym_op}" if card_pfx else f"card-{sym_op}"
            jump_lbl = (
                "看主帳本 ›" if grp_lbl == "主趨勢"
                else ("看美股現貨 ›" if grp_lbl == "美股現貨" else ("看賽場方案O ›" if grp_lbl == "深度回踩" else "看賽場卡片 ›"))
            )
            jump_tab = target_tab
            jump_target = "panel-ledger" if grp_lbl == "主趨勢" else ("panel-arena" if grp_lbl == "深度回踩" else target_card_id)

            isl_op = float(
                (r_op.get("initial_sl") if (r_op and r_op.get("initial_sl")) else None)
                or (sig_op.initial_sl if (sig_op and sig_op.initial_sl) else tsl_op)
            )
            op_is_chop_eligible = (grp_lbl != "美股現貨")
            op_q_r = GOLD_TACTICAL_QUICK_R if sym_op == "GOLD" else CHOP_QUICK_TP_R
            op_b_r = GOLD_TACTICAL_TP1_R if sym_op == "GOLD" else CHOP_TP1_R
            op_t2_r = GOLD_TACTICAL_TP2_R if sym_op == "GOLD" else CHOP_TP2_R
            op_chop_fast = (
                sig_op.chop_fast_tp_price
                if (sig_op and sig_op.chop_fast_tp_price is not None)
                else (compute_chop_quick_tp(1 if is_long_op else -1, ep_op, isl_op, op_q_r) if op_is_chop_eligible else None)
            )
            op_is_chop_gear = bool(
                (sig_op and sig_op.exit_gear_mode == "CHOP_HARVEST")
                or sl_stg_op.startswith("🐟")
            )
            if op_is_chop_gear:
                tp1_pct_op = int(round((GOLD_TACTICAL_TP1_FRAC if sym_op == "GOLD" else CHOP_TP1_FRAC) * 100))

            if tp1_hit_op:
                tp_cell_html = (
                    f'<div style="margin-top:4px;font-size:0.74rem;">'
                    f'<span class="pos">✅ 已減倉 ${part_op:+.2f}</span>'
                    + (f' · 全平 <b>${fmt_price(tp2_op, d_op)}</b>' if tp2_op else '')
                    + '</div>'
                )
            elif tp1_op is not None and op_is_chop_gear and op_chop_fast is not None:
                tp_cell_html = (
                    f'<div style="margin-top:4px;font-size:0.74rem;">'
                    f'🐟 ⚡{op_q_r:.2f}R快收 <b class="cyan">${fmt_price(op_chop_fast, d_op)}</b> ｜ '
                    f'🎯{op_b_r:.2f}R減{tp1_pct_op}% <b class="pos">${fmt_price(tp1_op, d_op)}</b>'
                    + (f' · {op_t2_r:.2f}R全平 <b>${fmt_price(tp2_op, d_op)}</b>' if tp2_op else '')
                    + '</div>'
                )
            elif tp1_op is not None:
                tp_cell_html = (
                    f'<div style="margin-top:4px;font-size:0.74rem;">'
                    f'🎯 TP1(-{tp1_pct_op}%) <b class="pos">${fmt_price(tp1_op, d_op)}</b>'
                    + (f' · 全平 <b>${fmt_price(tp2_op, d_op)}</b>' if tp2_op else '')
                    + (f'<br><span class="muted">短打參考 0.65R ${fmt_price(op_chop_fast, d_op)}</span>' if op_chop_fast is not None else '')
                    + '</div>'
                )
            else:
                tp_cell_html = ""

            open_board_rows.append(f"""
            <tr id="open-row-{open_dom_key}" data-slot="{slot_pfx}" data-dom-key="{open_dom_key}" class="{'macro-row' if is_new_op else ''}">
              <td class="cell-sym"><strong>{html.escape(sym_op)}</strong> <span class="mode-tag {grp_tag_cls}">{grp_lbl}</span>{plan_badge_op}{tier_extra}<br><span class="muted">{html.escape(qx.strategy_zh_name(strat_op))}</span></td>
              <td class="cell-dir">{dir_badge_op}<br><div style="margin-top:4px;">{state_badge_op}</div></td>
              <td class="cell-entry" data-label="進場價 / 時間"><strong>${fmt_price(ep_op, d_op)}</strong><br><span class="muted">{html.escape(entry_tw_op)}</span></td>
              <td class="cell-px" data-label="交易所即時價"><strong id="live-px-{open_dom_key}">${fmt_price(close_op, d_op)}</strong><br><span class="live-chg muted" id="live-chg-{open_dom_key}">4H 收盤</span></td>
              <td class="cell-upnl" data-label="即時浮動盈虧"><strong class="{upnl_cls_op}" style="font-size:0.96rem;" id="live-upnl-{open_dom_key}">${upnl_op:+.2f} <span class="f-sub">({upnl_r_op:+.2f}R)</span></strong> <span class="live-mini-tag" id="upnl-tag-{open_dom_key}">4H</span><br><span class="muted">現存 {qty_op:.4f} {html.escape(sym_op)}</span></td>
              <td class="cell-sl" data-label="動態止損 / 動態止盈"><strong class="cyan">${fmt_price(tsl_op, d_op)}</strong> <span class="muted" style="font-size:0.72rem;">({html.escape(sl_stg_op)})</span><br><span class="sl-pill {sl_cls_op}" id="live-sl-dist-{open_dom_key}">{sl_str_op}</span>{tp_cell_html}</td>
              <td class="cell-conf" data-label="信心與盲測體質">{conf_html_op}</td>
              <td class="cell-act"><button class="btn" style="padding:4px 9px;font-size:0.73rem;" onclick="jumpToPosition('{jump_tab}', '{html.escape(jump_target)}')">{jump_lbl}</button></td>
            </tr>
            """)

    total_all_open = len(open_board_rows)
    total_upnl_cls = "pos" if total_init_upnl > 0 else ("neg" if total_init_upnl < 0 else "cyan")
    total_upnl_str = f"${total_init_upnl:+.2f}" if holding_count > 0 else "$0.00"
    all_pool_upnl_str = f"${all_pool_init_upnl:+.2f}" if total_all_open > 0 else "$0.00"
    all_pool_upnl_cls = "pos" if all_pool_init_upnl > 0 else ("neg" if all_pool_init_upnl < 0 else "cyan")

    pnl_strip_html = f"""
    <div class="pos-pnl-strip">
      <div class="pp-item">
        <span class="pp-lbl">主帳本即時浮盈虧 <span class="live-mini-tag" id="total-upnl-tag">4H</span></span>
        <strong class="{total_upnl_cls} pp-val" id="total-live-upnl">{total_upnl_str}</strong>
      </div>
      <div class="pp-item">
        <span class="pp-lbl">全策略池即時浮盈虧</span>
        <strong class="{all_pool_upnl_cls} pp-val" id="all-pool-live-upnl">{all_pool_upnl_str}</strong>
      </div>
      <div class="pp-item">
        <span class="pp-lbl">主帳本已結算累計</span>
        <strong class="{'pos' if cum_realized >= 0 else 'neg'} pp-val">${cum_realized:+.2f}</strong>
      </div>
      <div class="pp-item">
        <span class="pp-lbl">各池持倉數</span>
        <span class="pp-sub">主趨勢 <b id="cnt-slot-MAIN">{len(open_rows)}</b> · 美股 <b id="cnt-slot-BS">{len(bs_open_rows)}</b> · 蓄力 <b id="cnt-slot-SQ">{len(sq_open_rows)}</b> · 深回踩 <b id="cnt-slot-DP">{len(dp_open_rows)}</b> · 擴充 <b id="cnt-slot-EXP">{len(exp_open_rows)}</b></span>
      </div>
    </div>
    """

    if open_board_rows:
        open_positions_board_html = f"""
        <div class="card priority-board" id="open-positions-board" style="margin-bottom:14px;">
          <div class="sec-head" style="margin-bottom:8px;">
            <h2>📌 全策略池實盤開倉總覽（共 <span id="open-board-active-count">{total_all_open}</span> 筆活躍持倉）</h2>
            <div class="filter-btns">
              <button class="btn" onclick="switchTab('bstocks', true)">🇺🇸 幣安美股現貨 ({len(bs_open_rows)})</button>
              <button class="btn" onclick="jumpToPosition('arena', 'sec-squeeze')">⚡ 蓄力組 ({len(sq_open_rows)})</button>
              <button class="btn" onclick="jumpToPosition('arena', 'panel-arena')">🎯 深度回踩 ({len(dp_open_rows)})</button>
              <button class="btn" onclick="jumpToPosition('arena', 'sec-expansion')">🚀 擴充 8 幣組 ({len(exp_open_rows)})</button>
            </div>
          </div>
          {pnl_strip_html}
          <div class="table-wrap mobile-cards-wrap">
            <table class="mobile-card-table open-pos-table">
              <thead><tr><th>標的 / 策略組別</th><th>方向 / 狀態</th><th>進場價 / 時間</th><th>交易所即時價</th><th>即時浮動盈虧</th><th>動態止損 / 動態止盈 (每4H更新)</th><th>信心與盲測體質</th><th>明細跳轉</th></tr></thead>
              <tbody id="open-board-active-tbody">{''.join(open_board_rows)}<tr id="open-board-empty-row" style="display:none;"><td colspan="8" class="muted center" style="padding:14px;">目前無活躍持倉（下方部位盤中已觸及止損，待後端巡檢自動結算）</td></tr></tbody>
            </table>
          </div>
          <div id="breached-positions-wrap" class="breached-board-wrap" style="display:none;">
            <div class="breached-board-head">
              <strong>⚠️ 盤中已觸及止損・待後端自動結算（<span id="breached-board-count">0</span> 筆）</strong>
              <span class="muted" style="font-size:0.74rem;">已依交易所即時 K 線確認觸損，自動移出上方活躍持倉與浮盈虧統計，將於下次後端巡檢完成帳本結算歸檔。</span>
            </div>
            <div class="table-wrap mobile-cards-wrap">
              <table class="mobile-card-table open-pos-table breached-pos-table">
                <thead><tr><th>標的 / 策略組別</th><th>方向 / 狀態</th><th>進場價 / 時間</th><th>交易所即時價</th><th>預估止損結算</th><th>動態止損 / 動態止盈</th><th>信心與盲測體質</th><th>明細跳轉</th></tr></thead>
                <tbody id="open-board-breached-tbody"></tbody>
              </table>
            </div>
          </div>
        </div>
        """
    else:
        open_positions_board_html = f"""
        <div class="card" id="open-positions-board" style="margin-bottom:14px;padding:12px 14px;">
          <div class="sec-head" style="margin-bottom:8px;">
            <span style="font-size:0.9rem;">📌 <strong>全策略池實盤開倉總覽：</strong>目前主趨勢 (0) · 幣安美股現貨 (0) · 低波蓄力組 (0) · 深度回踩 (0) · 擴充 8 幣組 (0) 皆空手待命</span>
            <div class="filter-btns">
              <button class="btn" onclick="switchTab('bstocks', true)">看幣安美股現貨 ›</button>
              <button class="btn" onclick="switchTab('arena', true)">看多策略賽場 ›</button>
            </div>
          </div>
          {pnl_strip_html}
        </div>
        """

    scoring_legend = (
        "IS校準雙軌計分模型（N=1,887 樣本內校準，等級門檻 S≥82 / A≥70 / B≥58 / C<58）：突破組看溫和放量(1.15~1.75x)+懲罰爆量高潮陷阱(70)｜回踩組看放量承接(1.75~2.50x)+較深回撤與順EMA100(70) ＋ 總經/8H等效費率順風(30)"
    )
    if new_pool_entries:
        p_rows = []
        for idx_p, (grp, s) in enumerate(new_pool_entries, 1):
            d = s.price_decimals
            g_cls, g_lbl = _grade_style(s.confidence_grade or "C")
            plan_tag_p = format_slot_plan_tag(grp_to_sleeve_tag[grp], s.symbol)
            plan_badge_p = (
                f' <span class="badge badge-cyan" style="font-size:0.65rem;padding:1px 5px;">'
                f'{html.escape(plan_tag_p)}</span>'
            )
            dir_b = '<span class="badge badge-green">做多</span>' if s.action == "LONG" else '<span class="badge badge-red">做空</span>'
            wr_s = f"{s.hist_oos_wr_pct:.1f}%" if s.hist_oos_wr_pct is not None else "—"
            pf_s = fmt_pf(s.hist_oos_pf) if s.hist_oos_pf is not None else "—"
            pay_s = fmt_pf(s.hist_oos_payoff) if s.hist_oos_payoff is not None else "—"
            p_tab = "" if grp == "主趨勢" else ("bstocks" if grp == "美股現貨" else "arena")
            p_card = (
                f"card-{s.symbol}" if grp == "主趨勢"
                else (
                    f"card-BS-{s.symbol}" if grp == "美股現貨"
                    else (
                        f"card-SQ-{s.symbol}" if grp == "低波蓄力"
                        else ("panel-arena" if grp == "深度回踩" else f"card-EXP-{s.symbol}")
                    )
                )
            )
            if s.exit_gear_mode == "CHOP_HARVEST" and s.chop_fast_tp_price is not None and s.tp1_price is not None:
                p_tp_html = (
                    f'<br><span class="cyan" style="font-size:0.73rem;">⚡0.65R快收 ${fmt_price(s.chop_fast_tp_price, d)}</span>'
                    f'<br><span class="pos" style="font-size:0.73rem;">🎯0.80R減{s.tp1_pct}% ${fmt_price(s.tp1_price, d)}</span>'
                )
            elif s.tp1_price:
                p_tp_html = f'<br><span class="pos" style="font-size:0.74rem;">TP1(-{s.tp1_pct}%) ${fmt_price(s.tp1_price, d)}</span>'
            else:
                p_tp_html = ""
            p_rows.append(f"""
            <tr class="{'macro-row' if idx_p <= 2 else ''}">
              <td class="cell-rank" data-label="順位"><strong>#{idx_p}</strong></td>
              <td class="cell-sym"><strong>{html.escape(s.symbol)}</strong> <span class="mode-tag tag-tech">{grp}</span>{plan_badge_p}<br><span class="muted">{html.escape(qx.strategy_zh_name(s.strategy))}</span></td>
              <td class="cell-dir">{dir_b}</td>
              <td class="cell-conf" data-label="信心指數與理由"><strong class="cyan">{s.confidence_score or 0} 分</strong> <span class="badge {g_cls}">{g_lbl}</span><br><span class="muted">{html.escape(s.confidence_summary)}</span></td>
              <td class="cell-oos" data-label="歷史 OOS 體質">勝率 <strong>{wr_s}</strong><br><span class="muted">獲利因子 {pf_s} · 盈虧比 {pay_s}</span></td>
              <td class="cell-entry" data-label="參考價 / 止損 / 止盈">進場 <strong>${fmt_price(s.entry_price, d)}</strong><br><span class="neg">止損 ${fmt_price(s.initial_sl, d)}</span>{p_tp_html}</td>
              <td class="cell-act"><button class="btn" style="padding:4px 9px;font-size:0.73rem;" onclick="jumpToPosition('{p_tab}', '{html.escape(p_card)}')">看卡片 ›</button></td>
            </tr>
            """)
        priority_hot_html = f"""
        <div class="card priority-board priority-hot" style="margin-bottom:14px;">
          <div class="sec-head" style="margin-bottom:8px;">
            <h2>🏆 本輪開倉優先挑選排行（共 {len(new_pool_entries)} 筆新訊號｜依信心指數由高到低）</h2>
            <span class="muted">優先選 S / A 級標的，不必全買</span>
          </div>
          <div class="table-wrap mobile-cards-wrap">
            <table class="mobile-card-table priority-hot-table">
              <thead><tr><th>順位</th><th>幣種 / 組別</th><th>方向</th><th>信心指數與關鍵理由</th><th>歷史 OOS 體質</th><th>參考價 / 止損</th><th>明細</th></tr></thead>
              <tbody>{''.join(p_rows)}</tbody>
            </table>
          </div>
          <div class="muted" style="font-size:0.72rem;margin-top:8px;">{scoring_legend}</div>
        </div>
        """
        priority_standby_html = ""
    else:
        # Standby quality radar: collapsed single-line drawer so it doesn't clutter the homepage
        standby_candidates = [
            (grp, s) for grp, s in all_pool_slots
            if grp not in ("低波蓄力", "深度回踩") and s.hist_oos_pf is not None
        ]
        standby_candidates.sort(key=lambda x: (x[1].hist_oos_pf or 0.0, x[1].hist_oos_wr_pct or 0.0), reverse=True)
        top_pills = []
        for idx_s, (grp, s) in enumerate(standby_candidates[:6], 1):
            tier_txt = (
                BSTOCKS_META.get(s.symbol, {}).get("name_zh")
                or EXPANSION_COIN_META.get(s.symbol, {}).get("tier")
                or "核心主力"
            )
            top_pills.append(
                f'<span class="pill"><b>#{idx_s} {html.escape(s.symbol)}</b> '
                f'<span class="muted">({html.escape(tier_txt)})</span> '
                f'盲測勝率 <b>{s.hist_oos_wr_pct:.0f}%</b> · 獲利因子 <b class="cyan">{fmt_pf(s.hist_oos_pf)}</b></span>'
            )
        priority_hot_html = ""
        priority_standby_html = f"""
        <details class="guide-drawer" style="margin-bottom:12px;">
          <summary>🏆 本輪無新進場訊號｜點擊展開全池盲測體質 Top 6 待命名單</summary>
          <div class="guide-body">
            <div class="meta-pills">{''.join(top_pills)}</div>
            <div class="muted" style="font-size:0.72rem;">{scoring_legend}</div>
          </div>
        </details>
        """

    # Top 3-Box Glance Strip values (100% Traditional Chinese)
    regime_short = "風險開啟" if regime == "RISK_ON" else ("避險防禦" if regime == "RISK_OFF" else "中性震盪")
    vix_tag_sub = f" ｜ VIX恐慌 {vix_snap.close:.1f}" if vix_snap is not None else ""
    regime_hint = (
        "偏多順風（禁空單）" if regime == "RISK_ON"
        else ("偏空防禦（禁多單・美股抱現金）" if regime == "RISK_OFF" else "多空雙向依訊號")
    ) + vix_tag_sub
    regime_color_cls = "pos" if regime == "RISK_ON" else ("neg" if regime == "RISK_OFF" else "neu")

    next_disp_ev = blackout.next_watch_event or blackout.next_event
    rel_ev = blackout.latest_released_event
    if blackout.is_blackout and blackout.active_event:
        window_val_html = '<span class="neg">🚨 數據熔斷鎖倉中</span>'
        window_sub_html = f"{html.escape(blackout.active_event.display_title)}（{html.escape(blackout.active_event.event_tw_str)}）"
    else:
        window_val_html = '<span class="pos">🟢 可正常按訊號交易</span>'
        parts_sub: List[str] = []
        if next_disp_ev:
            ev_prefix = "🎙️下個談話" if next_disp_ev.impact == "聯準會重磅談話" else "🚨下個重磅"
            parts_sub.append(
                f"{ev_prefix}：{html.escape(next_disp_ev.display_title)}（{html.escape(next_disp_ev.event_tw_str)}）"
            )
        if rel_ev:
            act_txt = f"實際 {html.escape(rel_ev.actual)}" if rel_ev.actual not in ("", "—", "尚未公布") else ""
            fc_txt = f" vs 預期 {html.escape(rel_ev.forecast)}" if rel_ev.forecast not in ("", "—") else ""
            ver_txt = html.escape(rel_ev.verdict_zh) if rel_ev.verdict_zh else "已發布"
            parts_sub.append(
                f"📰最新解讀：{html.escape(rel_ev.display_title)} {act_txt}{fc_txt}｜{ver_txt}"
            )
        window_sub_html = (
            "<br>".join(parts_sub)
            if parts_sub
            else "點此查看全月每日財經數據與美股財報日曆"
        )

    # Latest released macro/Fed event + Fed Speak Radar interpretation banner for Calendar tab
    digest_rows_html: List[str] = []
    if rel_ev:
        digest_rows_html.append(
            f'<div style="margin-bottom:6px;">📌 <strong>最新已公布重磅：</strong>{html.escape(rel_ev.display_title)}'
            f'（{html.escape(rel_ev.event_tw_str)}）｜實際 <strong>{html.escape(rel_ev.actual)}</strong>'
            f' · 預期 {html.escape(rel_ev.forecast)} · 前值 {html.escape(rel_ev.previous)}'
            f' → <span class="cyan">{html.escape(rel_ev.verdict_zh)}</span></div>'
        )
    if next_disp_ev:
        digest_rows_html.append(
            f'<div style="margin-bottom:6px;">⏰ <strong>下一個重要事件：</strong>{html.escape(next_disp_ev.display_title)}'
            f'（{html.escape(next_disp_ev.event_tw_str)}｜{html.escape(next_disp_ev.impact)}）'
            f'｜預期 {html.escape(next_disp_ev.forecast)} · 前值 {html.escape(next_disp_ev.previous)}</div>'
        )
    fs_snap = radar_snap.fed_speak if (radar_snap is not None and radar_snap.fed_speak is not None) else None
    if fs_snap is not None:
        fs_headlines = ""
        if fs_snap.items:
            top_items = []
            for fi in fs_snap.items[:3]:
                top_items.append(
                    f'<span style="display:inline-block;margin:2px 8px 2px 0;font-size:0.74rem;color:#cbd5e1;">'
                    f'<span class="badge {fi.tone_cls}" style="font-size:0.66rem;">{html.escape(fi.tone_label_zh)}</span> '
                    f'{html.escape(fi.speaker)}：{html.escape(fi.title[:70])}（{html.escape(fi.published_tw_str)}）</span>'
                )
            fs_headlines = '<div style="margin-top:4px;">' + "".join(top_items) + "</div>"
        digest_rows_html.append(
            f'<div>🎙️ <strong>聯準會談話即時解讀（每小時自動抓取更新）：</strong>'
            f'<span class="badge {fs_snap.badge_cls}">{html.escape(fs_snap.stance_label_zh)}</span> '
            f'{html.escape(fs_snap.summary_zh)}{fs_headlines}</div>'
        )
    calendar_digest_html = (
        f'<div class="card" style="margin-bottom:12px;border-color:rgba(56,189,248,0.35);background:rgba(15,23,42,0.85);">'
        f'<div class="sec-head" style="margin-bottom:8px;"><h2>📰 重要事件與聯準會談話即時解讀（每小時自動更新）</h2></div>'
        f'<div style="font-size:0.82rem;line-height:1.6;">{"".join(digest_rows_html)}</div></div>'
        if digest_rows_html else ""
    )

    top_macro_diff_html = qx.render_top_macro_diff_card_html(
        radar_snap,
        gold_radar=gold_radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
        bar_key=latest_bar_tw,
        persist=True,
        btc_4h_df=(asset_frames.get("BTC") if asset_frames else None),
    )
    next_event_forecast_html = qx.render_next_event_forecast_card_html(
        blackout=blackout,
        now_utc=now_utc,
        radar=radar_snap,
        gold_radar=gold_radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
    )
    def _build_presignal_proximity_html() -> str:
        """Compute closest macro-permitted 4H entry trigger distances (Pre-Signal Proximity Radar)."""
        if not asset_frames and not exp_frames:
            return ""
        open_sym_set = {
            r.get("symbol", "")
            for r in (list(ledger_rows or []) + list(expansion_ledger_rows or []))
            if r.get("status") == "OPEN"
        }
        pool_specs: List[Tuple[str, AssetConfig, Optional[pd.DataFrame]]] = []
        for a_cfg in ASSETS:
            if not a_cfg.watch_only and asset_frames and a_cfg.symbol in asset_frames:
                pool_specs.append(("主力", a_cfg, asset_frames[a_cfg.symbol]))
        for a_cfg in EXPANSION_ASSETS:
            if exp_frames and a_cfg.symbol in exp_frames:
                pool_specs.append(("擴充", a_cfg, exp_frames[a_cfg.symbol]))

        g_reg = gold_radar_snap.gold_regime_lag1 if gold_radar_snap is not None else "GOLD_NEUTRAL"
        c_reg = macro_snap.lag1_regime
        cands: List[Dict[str, Any]] = []

        for grp_lbl, a_cfg, df_p in pool_specs:
            if df_p is None or len(df_p) < WARMUP_BARS or a_cfg.symbol in open_sym_set:
                continue
            lat = df_p.iloc[-1]
            c_p = float(lat["close"])
            if c_p <= 0 or math.isnan(c_p):
                continue
            d_p = a_cfg.price_decimals
            eff_reg = g_reg if a_cfg.is_gold else c_reg

            # Effective strategy based on lagged asset-native Big-Fish gear (+ independent manual override)
            raw_bf_l = bool(lat["gold_bf_long"]) if (a_cfg.is_gold and "gold_bf_long" in df_p.columns) else (
                bool(lat["big_fish_long"]) if "big_fish_long" in df_p.columns else True
            )
            raw_bf_s = bool(lat["gold_bf_short"]) if (a_cfg.is_gold and "gold_bf_short" in df_p.columns) else (
                bool(lat["big_fish_short"]) if "big_fish_short" in df_p.columns else (not a_cfg.is_gold)
            )
            bf_l = live_big_fish(1, raw_bf_l, raw_bf_s, is_gold=a_cfg.is_gold)
            bf_s = live_big_fish(-1, raw_bf_l, raw_bf_s, is_gold=a_cfg.is_gold)
            if a_cfg.use_macro_chain_unlock and (not a_cfg.is_gold) and bool(lat.get("chain_late_bear", False)):
                bf_s = False
            st_long = a_cfg.strategy if (bf_l or not a_cfg.chop_strategy) else a_cfg.chop_strategy
            st_short = a_cfg.strategy if (bf_s or not a_cfg.chop_strategy) else a_cfg.chop_strategy

            e21 = float(lat["ema21"])
            e50 = float(lat["ema50"])
            e100 = float(lat["ema100"])
            dc_h = float(lat["dc_high20"]) if pd.notna(lat.get("dc_high20")) else math.nan
            dc_l = float(lat["dc_low20"]) if pd.notna(lat.get("dc_low20")) else math.nan
            bb_u = float(lat["bb_u20"]) if pd.notna(lat.get("bb_u20")) else math.nan
            bb_l = float(lat["bb_l20"]) if pd.notna(lat.get("bb_l20")) else math.nan
            is_sqz = bool(
                pd.notna(lat.get("bb_width")) and pd.notna(lat.get("bb_width_q25_prev"))
                and float(lat["bb_width"]) <= float(lat["bb_width_q25_prev"])
            )

            can_bfb = (
                (not a_cfg.is_gold)
                and (a_cfg.venue == "OKX_SWAP")
                and a_cfg.use_macro_chain_unlock
                and (a_cfg.chop_strategy == "D_BB_TrendPB")
                and (not bf_l)
                and (not bool(lat.get("gold_yield_surge_brake_lag1", False)))
                and (e50 < e100)
                and (float(lat.get("btc_pos120", 0.5)) <= 0.25)
                and (float(lat.get("rsi14", 50.0)) <= 36.0)
            )
            prev_rsi_p = float(df_p["rsi14"].iloc[-2]) if len(df_p) >= 2 and pd.notna(df_p["rsi14"].iloc[-2]) else 50.0
            cur_rsi_p = float(lat.get("rsi14", 50.0))
            can_gold_bfb = (
                a_cfg.is_gold
                and a_cfg.use_macro_chain_unlock
                and bool(a_cfg.chop_strategy)
                and bool(lat.get("gold_floor_guard_lag1", False))
                and (not bool(lat.get("gold_yield_surge_brake_lag1", False)))
                and (float(lat.get("gold_macro_score_lag1", 0.0)) > -6.5)
                and (e50 < e100)
            )
            dir_cands: List[Dict[str, Any]] = []
            for dir_i, st_name in ((1, st_long), (-1, st_short)):
                ok_gate, _ = check_macro_and_funding_gate(
                    dir_i, a_cfg, eff_reg, None,
                    chain_top_short=bool(lat.get("gold_chain_top_short_lag1" if a_cfg.is_gold else "chain_top_short", False)),
                    chain_bot_long=bool(lat.get("gold_chain_bot_long_lag1" if a_cfg.is_gold else "chain_bot_long", False)),
                    bear_floor_bounce_long=(can_gold_bfb if a_cfg.is_gold else can_bfb),
                )
                if not ok_gate:
                    continue
                trig_p: Optional[float] = None
                hint_zh = ""
                if dir_i == 1 and can_gold_bfb and not math.isnan(bb_l):
                    trig_p, hint_zh = bb_l, "地板超賣強陽放量快多(≥0.55ATR·≥0.75x·0.48R)"
                elif st_name in ("A_Donchian", "H_DC20_SQZ"):
                    if dir_i == 1 and not math.isnan(dc_h):
                        lvl = max(dc_h, e100)
                        if c_p < lvl:
                            trig_p, hint_zh = lvl, "突破上沿做多"
                    elif dir_i == -1 and not math.isnan(dc_l):
                        lvl = min(dc_l, e100)
                        if c_p > lvl:
                            trig_p, hint_zh = lvl, "跌破下沿做空"
                elif st_name == "D_BB_TrendPB":
                    if dir_i == 1 and e50 > e100 and not math.isnan(bb_l) and c_p >= bb_l:
                        trig_p, hint_zh = bb_l, "回踩布林下軌低接"
                    elif dir_i == 1 and can_bfb and not math.isnan(bb_l):
                        trig_p, hint_zh = bb_l, "底部極端超賣觸下軌收陽快多(RSI≤32)"
                    elif dir_i == -1 and e50 < e100 and not math.isnan(bb_u) and c_p <= bb_u:
                        trig_p, hint_zh = bb_u, "反彈布林上軌高空"
                elif st_name == "D_EMA50_DeepPB":
                    if dir_i == 1 and e50 > e100 and c_p >= e50 * 0.998:
                        trig_p, hint_zh = e50, "深回踩 EMA50 做多"
                    elif dir_i == -1 and e50 < e100 and c_p <= e50 * 1.002:
                        trig_p, hint_zh = e50, "深反彈 EMA50 做空"
                elif st_name == "B_RightPullback":
                    if dir_i == 1 and e21 > e50 and c_p >= e21 * 0.998:
                        trig_p, hint_zh = e21, "回踩 EMA21 做多"
                    elif dir_i == -1 and e21 < e50 and c_p <= e21 * 1.002:
                        trig_p, hint_zh = e21, "反彈 EMA21 做空"
                elif st_name == "C_VolSqueeze":
                    sqz_tag = "⚡已壓縮·" if is_sqz else ""
                    if dir_i == 1 and not math.isnan(bb_u) and c_p < bb_u:
                        trig_p, hint_zh = bb_u, f"{sqz_tag}蓄力突破上軌做多"
                    elif dir_i == -1 and not math.isnan(bb_l) and c_p > bb_l:
                        trig_p, hint_zh = bb_l, f"{sqz_tag}蓄力跌破下軌做空"

                if trig_p is None or trig_p <= 0:
                    continue
                dist_pct = abs(trig_p - c_p) / c_p * 100.0
                dir_cands.append({
                    "sym": a_cfg.symbol,
                    "grp": grp_lbl,
                    "dir": dir_i,
                    "close": c_p,
                    "trig": trig_p,
                    "dist_pct": dist_pct,
                    "dec": d_p,
                    "hint": hint_zh,
                })
            if a_cfg.is_gold and (not bf_l) and (not bf_s) and len(dir_cands) >= 2:
                cands.extend(dir_cands)
            elif dir_cands:
                cands.append(min(dir_cands, key=lambda x: x["dist_pct"]))

        if not cands:
            return ""
        cands.sort(key=lambda x: x["dist_pct"])
        max_chips = 6 if sum(1 for c in cands if c["sym"] == "GOLD") >= 2 else 5
        chips = []
        for it in cands[:max_chips]:
            is_hot = it["dist_pct"] <= 2.5
            d_cls = "pos" if it["dir"] == 1 else "neg"
            d_lbl = "多" if it["dir"] == 1 else "空"
            hot_cls = " ps-hot" if is_hot else ""
            chips.append(
                f'<span class="ps-chip{hot_cls}">'
                f'<b>{html.escape(it["sym"])}</b> <span class="muted">({it["grp"]})</span> '
                f'<b class="{d_cls}">{d_lbl}</b> '
                f'觸發 <b>${fmt_price(it["trig"], it["dec"])}</b> '
                f'<span class="{"amber-txt" if is_hot else "muted"}">差 {it["dist_pct"]:.2f}%</span> '
                f'<span class="muted" style="font-size:0.69rem;">{html.escape(it["hint"])}</span>'
                f'</span>'
            )
        hot_cnt = sum(1 for x in cands[:max_chips] if x["dist_pct"] <= 2.5)
        badge_txt = f"🔥 {hot_cnt} 檔距觸發 ≤2.5%" if hot_cnt > 0 else f"監視 Top {max_chips}"
        badge_c = "badge-amber" if hot_cnt > 0 else "badge-slate"
        return f"""
        <div class="presignal-strip" id="presignal-radar-strip">
          <div class="ps-head">
            <span><strong>⚡ 下一根 4H 即將觸發預警（Pre-Signal）</strong> <span class="badge {badge_c}" style="font-size:0.66rem;padding:1px 6px;">{badge_txt}</span></span>
            <span class="muted" style="font-size:0.71rem;">已過濾總經禁用方向與已持倉標的｜先做好掛單心理準備</span>
          </div>
          <div class="ps-list">{''.join(chips)}</div>
        </div>
        """

    presignal_radar_html = _build_presignal_proximity_html()

    radar_banner_html = qx.render_spatiotemporal_radar_banner_html(
        radar_snap,
        macro_snap=macro_snap,
        vix_snap=vix_snap,
        bar_key=latest_bar_tw,
        persist=False,
        gold_radar=gold_radar_snap,
    )
    gold_radar_banner_html = qx.render_gold_macro_radar_banner_html(gold_radar_snap)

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
    .breached-board-wrap {{ margin-top: 12px; padding-top: 10px; border-top: 1px dashed rgba(239, 68, 68, 0.45); }}
    .breached-board-head {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 6px 12px; margin-bottom: 8px; color: #fca5a5; font-size: 0.84rem; }}
    .breached-pos-table tr.breached-row {{ background: rgba(239, 68, 68, 0.06); opacity: 0.88; }}
    .sig-card.is-breached {{ border-color: rgba(239, 68, 68, 0.55); opacity: 0.86; }}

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

    /* Guide Drawers ("資訊的資訊") & Interactive Monthly Calendar */
    .guide-drawer {{ background: rgba(56, 189, 248, 0.05); border: 1px solid rgba(56, 189, 248, 0.28); border-radius: 10px; padding: 8px 12px; font-size: 0.80rem; }}
    .guide-drawer summary {{ cursor: pointer; font-weight: 700; color: var(--cyan); user-select: none; }}
    .guide-body {{ margin-top: 8px; color: #dbeafe; line-height: 1.55; display: flex; flex-direction: column; gap: 6px; font-size: 0.78rem; }}
    .guide-list {{ display: flex; flex-direction: column; gap: 8px; font-size: 0.80rem; color: #cbd5e1; line-height: 1.5; }}
    .cal-layout {{ display: grid; grid-template-columns: 390px minmax(0, 1fr); gap: 12px; align-items: start; }}
    @media (max-width: 980px) {{ .cal-layout {{ grid-template-columns: 1fr; }} }}
    .cal-nav {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; }}
    .cal-weekdays {{ display: grid; grid-template-columns: repeat(7, 1fr); text-align: center; font-size: 0.74rem; color: var(--muted); font-weight: 700; margin-bottom: 6px; }}
    .cal-grid {{ display: grid; grid-template-columns: repeat(7, 1fr); gap: 5px; }}
    .cal-cell {{
      min-height: 54px; border-radius: 8px; background: var(--panel-2); border: 1px solid var(--border);
      padding: 5px 4px; cursor: pointer; display: flex; flex-direction: column; justify-content: space-between;
      align-items: center; transition: all 0.14s ease;
    }}
    .cal-cell:hover {{ border-color: rgba(56, 189, 248, 0.55); background: #172338; }}
    .cal-cell.muted-day {{ opacity: 0.32; cursor: default; }}
    .cal-cell.is-today {{ border-color: var(--amber); box-shadow: inset 0 0 0 1px rgba(245, 158, 11, 0.45); }}
    .cal-cell.is-selected {{ border-color: var(--cyan); background: rgba(56, 189, 248, 0.14); box-shadow: 0 0 0 1px var(--cyan); }}
    .cal-day-num {{ font-size: 0.80rem; font-weight: 700; }}
    .cal-dots {{ display: flex; gap: 3px; flex-wrap: wrap; justify-content: center; }}
    .dot-red, .dot-cyan, .dot-amber {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; }}
    .dot-red {{ background: var(--red); }}
    .dot-cyan {{ background: var(--cyan); }}
    .dot-amber {{ background: var(--amber); }}
    .cal-legend {{ display: flex; gap: 10px; flex-wrap: wrap; font-size: 0.72rem; margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border); }}
    .cal-event-list {{ display: flex; flex-direction: column; gap: 10px; max-height: 760px; overflow-y: auto; padding-right: 2px; }}
    .ev-card {{ background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid #475569; border-radius: 10px; padding: 11px 13px; }}
    .ev-card.ev-red {{ border-left-color: var(--red); }}
    .ev-card.ev-earn {{ border-left-color: var(--cyan); }}
    .ev-card.ev-mkt {{ border-left-color: var(--amber); }}
    .ev-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }}
    .ev-title {{ font-size: 0.94rem; font-weight: 800; color: #f8fafc; }}
    .ev-nums {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; background: rgba(15, 23, 42, 0.72); border: 1px solid var(--border); border-radius: 8px; padding: 7px 10px; margin: 7px 0; font-size: 0.77rem; }}
    .ev-nums span {{ color: var(--muted); display: block; font-size: 0.70rem; }}
    .ev-nums strong {{ font-size: 0.88rem; color: var(--text); }}
    .ev-meta-box {{ font-size: 0.76rem; color: #cbd5e1; line-height: 1.5; margin-top: 6px; padding-top: 6px; border-top: 1px dashed rgba(148, 163, 184, 0.2); }}

    /* Clean Top Hierarchy: Macro Diff + Next Event Forecast + Consolidated PnL Strip */
    .macro-mini-grid {{ gap: 10px; }}
    .macro-mini-tile {{
      background: var(--panel-2); border: 1px solid var(--border); border-top: 3px solid var(--border);
      border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 5px;
    }}
    .mm-head {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.76rem; color: var(--muted); font-weight: 600; }}
    .mm-main {{ display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; font-size: 0.92rem; }}
    .mm-sub {{ font-size: 0.75rem; color: var(--muted); line-height: 1.4; }}
    .compact-diff-table {{ min-width: 560px; font-size: 0.80rem; }}
    .compact-diff-table th, .compact-diff-table td {{ padding: 6px 10px; }}
    .diff-flat-note {{
      margin-top: 10px; padding: 8px 11px; border-radius: 8px; font-size: 0.80rem;
      background: var(--panel-2); border: 1px solid var(--border); color: #cbd5e1;
    }}
    .diff-unchanged-line {{
      margin-top: 8px; font-size: 0.74rem; color: var(--muted); line-height: 1.55;
      padding: 6px 10px; border-radius: 8px; background: rgba(15, 23, 42, 0.55); border: 1px dashed rgba(148, 163, 184, 0.18);
    }}
    .diff-unchanged-line b {{ color: #cbd5e1; }}
    .diff-verdict-line {{
      margin-top: 8px; font-size: 0.78rem; color: #dbeafe; line-height: 1.5;
      padding: 7px 10px; border-radius: 8px; background: rgba(56, 189, 248, 0.06); border: 1px solid rgba(56, 189, 248, 0.22);
    }}
    .macro-trend-box {{
      margin-top: 10px; padding: 10px 12px; border-radius: 10px;
      background: rgba(8, 12, 20, 0.68); border: 1px solid rgba(56, 189, 248, 0.26);
    }}
    .mtc-head {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
      margin-bottom: 8px;
    }}
    .mtc-title-wrap {{
      display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
      font-size: 0.84rem; color: #f8fafc;
    }}
    .mtc-summary-pill {{
      font-size: 0.72rem; color: #cbd5e1; background: var(--panel-2);
      border: 1px solid var(--border); border-radius: 999px; padding: 2px 9px;
    }}
    .mtc-seg-group {{
      display: inline-flex; background: var(--panel-2); border: 1px solid var(--border);
      border-radius: 8px; padding: 2px; gap: 2px;
    }}
    .mtc-seg-btn {{
      appearance: none; border: none; background: transparent; color: var(--muted);
      font-size: 0.73rem; font-weight: 600; padding: 4px 9px; border-radius: 6px;
      cursor: pointer; transition: background 0.15s ease, color 0.15s ease;
    }}
    .mtc-seg-btn:hover {{ color: #f8fafc; }}
    .mtc-seg-btn.active {{ background: rgba(56, 189, 248, 0.22); color: #38bdf8; }}
    .mtc-pills {{
      display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 7px;
    }}
    .mtc-pill {{
      appearance: none; border: 1px solid var(--border); background: rgba(15, 23, 42, 0.75);
      color: #cbd5e1; font-size: 0.71rem; font-weight: 600; padding: 3px 9px;
      border-radius: 999px; cursor: pointer; transition: all 0.15s ease;
    }}
    .mtc-pill:hover {{ border-color: rgba(56, 189, 248, 0.55); color: #f8fafc; }}
    .mtc-pill.active {{
      background: rgba(56, 189, 248, 0.18); border-color: rgba(56, 189, 248, 0.72); color: #38bdf8;
    }}
    .mtc-readout {{
      display: flex; flex-direction: column; gap: 4px;
      padding: 7px 10px; margin-bottom: 6px; border-radius: 8px;
      background: var(--panel-2); border: 1px solid var(--border);
      font-size: 0.75rem; color: #e2e8f0;
    }}
    .mtc-readout-top {{
      display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px;
    }}
    .mtc-readout-detail {{
      font-size: 0.73rem; color: #cbd5e1; line-height: 1.45;
    }}
    .mtc-mode-bar {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 6px 10px; margin-bottom: 7px;
    }}
    .mtc-overlay-toggle {{
      display: inline-flex; align-items: center; gap: 5px; font-size: 0.72rem; color: #fcd34d;
      cursor: pointer; user-select: none; padding: 2px 8px; border-radius: 999px;
      background: rgba(245, 158, 11, 0.08); border: 1px solid rgba(245, 158, 11, 0.30);
    }}
    .mtc-overlay-toggle input {{ accent-color: #f59e0b; margin: 0; cursor: pointer; }}
    .mtc-log-wrap {{
      width: 100%; overflow-x: auto; max-height: 290px; overflow-y: auto;
      border: 1px solid var(--border); border-radius: 8px; background: rgba(15, 23, 42, 0.72);
    }}
    .mtc-log-table {{ width: 100%; border-collapse: collapse; font-size: 0.74rem; min-width: 520px; }}
    .mtc-log-table th {{
      position: sticky; top: 0; background: #0f172a; color: var(--muted); font-weight: 700;
      text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border);
    }}
    .mtc-log-table td {{ padding: 6px 8px; border-bottom: 1px solid rgba(148, 163, 184, 0.12); vertical-align: middle; }}
    .mtc-exhaust-box {{
      margin-top: 10px; padding: 9px 11px; border-radius: 9px;
      background: rgba(15, 23, 42, 0.80); border: 1px solid rgba(245, 158, 11, 0.28);
    }}
    .mtc-exhaust-head {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
      font-size: 0.80rem; color: #f8fafc; margin-bottom: 4px;
    }}
    .mtc-exhaust-action {{
      font-size: 0.75rem; color: #e2e8f0; line-height: 1.45; margin-bottom: 8px;
    }}
    .mtc-check-grid {{
      display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 7px;
    }}
    @media (max-width: 980px) {{
      .mtc-check-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .mtc-check-card:last-child:nth-child(odd) {{ grid-column: 1 / -1; }}
    }}
    @media (max-width: 560px) {{ .mtc-check-grid {{ grid-template-columns: 1fr; }} }}
    .mtc-check-card {{
      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
      padding: 7px 8px; display: flex; flex-direction: column; gap: 3px;
    }}
    .mtc-check-card.is-pass {{ border-color: rgba(16, 185, 129, 0.45); background: rgba(16, 185, 129, 0.06); }}
    .mtc-check-card.is-partial {{ border-color: rgba(245, 158, 11, 0.40); background: rgba(245, 158, 11, 0.05); }}
    .mtc-check-card.is-wait {{ border-color: rgba(148, 163, 184, 0.24); }}
    .mtc-chk-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 4px; flex-wrap: wrap; }}
    .mtc-chk-title {{ font-size: 0.71rem; font-weight: 800; color: #f8fafc; }}
    .mtc-key-tag {{
      font-size: 0.60rem; font-weight: 700; color: #fbbf24;
      border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 4px; padding: 0 4px; white-space: nowrap;
    }}
    .mtc-chk-metric {{ font-size: 0.70rem; font-weight: 700; color: #cbd5e1; }}
    .mtc-chk-note {{ font-size: 0.68rem; color: var(--muted); line-height: 1.35; margin-top: auto; }}
    .mtc-exhaust-guide {{
      margin-top: 8px; font-size: 0.73rem; color: #fcd34d;
      background: rgba(245, 158, 11, 0.05); border: 1px solid rgba(245, 158, 11, 0.22);
      border-radius: 7px; padding: 6px 9px;
    }}
    .mtc-exhaust-guide summary {{ cursor: pointer; font-weight: 700; user-select: none; }}
    .mtc-ro-ts strong {{ color: #f8fafc; }}
    .mtc-ro-vals {{ display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
    .mtc-ro-deltas {{ margin-left: auto; display: inline-flex; flex-wrap: wrap; align-items: center; gap: 5px; }}
    .mtc-svg-wrap {{ width: 100%; overflow: hidden; }}
    .mtc-svg {{ width: 100%; height: auto; display: block; touch-action: pan-y; user-select: none; }}
    .mtc-legend {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 6px 12px; margin-top: 6px; padding-top: 6px;
      border-top: 1px dashed rgba(148, 163, 184, 0.18);
      font-size: 0.70rem; color: var(--muted);
    }}
    .mtc-legend-items {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }}
    .mtc-legend-items span {{ display: inline-flex; align-items: center; gap: 4px; color: #cbd5e1; }}
    .mtc-legend-items i {{ display: inline-block; width: 10px; height: 3px; border-radius: 2px; }}
    .ne-event-bar {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 8px;
    }}
    .ne-event-title-wrap {{ flex: 1; min-width: 240px; }}
    .ne-title {{ font-size: 0.98rem; font-weight: 800; color: #f8fafc; }}
    .ne-time {{ font-size: 0.78rem; color: #cbd5e1; margin-top: 2px; }}
    .amber-txt {{ color: var(--amber); }}
    .ne-nums {{ display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }}
    .ne-num-item {{ text-align: right; min-width: 72px; }}
    .ne-num-item span {{ display: block; font-size: 0.70rem; color: var(--muted); }}
    .ne-num-item strong {{ font-size: 1.02rem; }}
    .ne-context {{
      font-size: 0.78rem; color: #cbd5e1; line-height: 1.5; padding: 7px 11px; margin-bottom: 9px;
      border-radius: 8px; background: rgba(15, 23, 42, 0.7); border: 1px solid rgba(148, 163, 184, 0.18);
    }}
    .scenario-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }}
    @media (max-width: 820px) {{ .scenario-grid {{ grid-template-columns: 1fr; }} }}
    .sc-card {{ border-radius: 10px; padding: 9px 11px; border: 1px solid var(--border); font-size: 0.77rem; line-height: 1.5; }}
    .sc-bull {{ background: rgba(16, 185, 129, 0.08); border-color: rgba(16, 185, 129, 0.35); }}
    .sc-neu {{ background: rgba(245, 158, 11, 0.07); border-color: rgba(245, 158, 11, 0.32); }}
    .sc-bear {{ background: rgba(239, 68, 68, 0.08); border-color: rgba(239, 68, 68, 0.35); }}
    .sc-head {{ font-weight: 800; color: #f8fafc; margin-bottom: 4px; display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .sc-head span {{ font-size: 0.72rem; font-weight: 700; color: #cbd5e1; background: rgba(15, 23, 42, 0.65); padding: 1px 6px; border-radius: 5px; }}
    .sc-body {{ color: #e2e8f0; }}
    .ne-footer-preview {{ margin-top: 8px; font-size: 0.74rem; color: var(--muted); }}
    .ne-footer-preview strong {{ color: #cbd5e1; }}
    .pos-pnl-strip {{
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 10px;
      padding: 8px 10px; border-radius: 9px; background: var(--panel-2); border: 1px solid var(--border);
    }}
    @media (max-width: 820px) {{ .pos-pnl-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
    .pp-item {{ display: flex; flex-direction: column; gap: 2px; }}
    .pp-lbl {{ font-size: 0.71rem; color: var(--muted); }}
    .pp-val {{ font-size: 1.06rem; font-weight: 800; }}
    .pp-sub {{ font-size: 0.78rem; color: #cbd5e1; margin-top: 3px; }}

    /* 5-Link Structural Macro Causal Chain + Pre-Event Bar + 4H Pre-Signal Strip */
    .macro-causal-chain-box {{
      margin-top: 10px; padding: 10px 12px; border-radius: 10px;
      background: rgba(15, 23, 42, 0.78); border: 1px solid rgba(56, 189, 248, 0.32);
    }}
    .chain-5-grid {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 7px; margin-top: 6px; }}
    @media (max-width: 980px) {{ .chain-5-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
    @media (max-width: 560px) {{ .chain-5-grid {{ grid-template-columns: 1fr; }} }}
    .chain-step {{
      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
      padding: 7px 8px; display: flex; flex-direction: column; gap: 4px;
    }}
    .cs-top {{ display: flex; flex-direction: column; gap: 3px; align-items: flex-start; }}
    .cs-title {{ font-size: 0.71rem; font-weight: 800; color: #f8fafc; }}
    .cs-metrics {{ font-size: 0.72rem; color: #cbd5e1; line-height: 1.4; }}
    .cs-metrics b {{ color: #f8fafc; }}
    .cs-ded {{ font-size: 0.69rem; color: var(--muted); line-height: 1.38; margin-top: auto; }}
    .chain-puzzle-row {{
      display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
      margin-top: 7px; padding-top: 7px; border-top: 1px dashed rgba(148, 163, 184, 0.22);
    }}
    .chain-guide {{
      margin-top: 8px; font-size: 0.74rem; color: var(--cyan);
      background: rgba(56, 189, 248, 0.05); border: 1px solid rgba(56, 189, 248, 0.20);
      border-radius: 7px; padding: 6px 9px;
    }}
    .chain-guide summary {{ cursor: pointer; font-weight: 700; user-select: none; }}
    .fwd-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.80rem; margin-bottom: 5px; }}
    .fwd-body {{ font-size: 0.79rem; color: #e2e8f0; line-height: 1.5; margin-bottom: 4px; }}
    .ne-frontrun-bar {{
      font-size: 0.77rem; color: #fde68a; line-height: 1.5; padding: 6px 10px; margin-bottom: 9px;
      border-radius: 8px; background: rgba(245, 158, 11, 0.08); border: 1px dashed rgba(245, 158, 11, 0.40);
    }}
    .ne-preest-box {{
      margin-bottom: 9px; padding: 8px 11px; border-radius: 9px;
      background: rgba(56, 189, 248, 0.07); border: 1px solid rgba(56, 189, 248, 0.34);
    }}
    .ne-preest-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.79rem; margin-bottom: 4px; color: #f8fafc; }}
    .ne-preest-range {{ font-size: 0.78rem; color: #cbd5e1; white-space: nowrap; }}
    .ne-preest-body {{ font-size: 0.76rem; color: #dbeafe; line-height: 1.5; margin-bottom: 3px; }}
    .ne-preest-verdict {{ font-size: 0.76rem; color: #f8fafc; line-height: 1.48; font-weight: 600; }}
    .presignal-strip {{
      background: var(--panel); border: 1px solid var(--border); border-left: 3px solid var(--amber);
      border-radius: 10px; padding: 9px 12px; margin-bottom: 12px;
    }}
    .ps-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.82rem; margin-bottom: 7px; }}
    .ps-list {{ display: flex; flex-wrap: wrap; gap: 7px; }}
    .ps-chip {{
      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
      padding: 4px 9px; font-size: 0.74rem; color: #e2e8f0; display: inline-flex; align-items: center; gap: 5px; flex-wrap: wrap;
    }}
    .ps-chip.ps-hot {{ border-color: rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.10); }}
    .cat-inline {{
      margin-top: 7px; padding: 6px 9px; border-radius: 8px;
      background: rgba(15, 23, 42, 0.55); border: 1px solid var(--border);
      font-size: 0.72rem; line-height: 1.44;
    }}
    .cat-warn {{
      margin-bottom: 4px; padding: 4px 7px; border-radius: 6px;
      background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.52);
      color: #fde68a; font-size: 0.72rem; line-height: 1.42;
    }}
    .cat-news-row {{ margin-bottom: 2px; color: #e2e8f0; }}
    .cat-link {{ color: #7dd3fc; text-decoration: none; }}
    .cat-link:hover {{ text-decoration: underline; }}
    .cat-memo {{ font-size: 0.69rem; color: var(--muted); }}
    .cat-memo-box {{
      padding: 5px 8px; border-radius: 7px; background: var(--panel-2);
      border: 1px dashed rgba(148, 163, 184, 0.25); font-size: 0.72rem; color: #cbd5e1; line-height: 1.45;
    }}
    .cat-item {{
      padding: 6px 0; border-top: 1px solid rgba(148, 163, 184, 0.12);
    }}

    /* Mobile-First No-Scroll Card Layout */
    @media (max-width: 820px) {{
      html, body {{ overflow-x: hidden; }}
      .wrap {{ padding: 10px 10px 32px; max-width: 100%; }}
      header {{ gap: 6px; padding-bottom: 8px; margin-bottom: 10px; }}
      h1 {{ font-size: 1.04rem; line-height: 1.3; }}
      .meta-pills {{ gap: 5px; }}
      .pill {{ padding: 3px 8px; font-size: 0.70rem; }}
      .callout {{ padding: 8px 10px; font-size: 0.80rem; margin-bottom: 10px; }}
      .card {{ padding: 10px 11px; }}
      .sec-head {{ gap: 6px; margin-bottom: 8px; }}
      h2 {{ font-size: 0.94rem; }}
      .filter-btns {{ width: 100%; gap: 5px; }}
      .filter-btns .btn {{ padding: 4px 8px; font-size: 0.72rem; }}
      .pos-pnl-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; padding: 7px 8px; }}
      .pp-val {{ font-size: 0.96rem; }}
      .pp-sub {{ font-size: 0.72rem; line-height: 1.4; }}

      .mobile-cards-wrap {{ overflow-x: visible; border: none; background: transparent; border-radius: 0; }}
      .mobile-card-table {{ min-width: 0; width: 100%; display: block; }}
      .mobile-card-table thead {{ display: none; }}
      .mobile-card-table tbody {{ display: flex; flex-direction: column; gap: 9px; }}
      .mobile-card-table tr {{
        display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px 10px;
        background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid var(--cyan);
        border-radius: 10px; padding: 10px 11px;
      }}
      .mobile-card-table tr.macro-row {{ border-left-color: var(--green); background: rgba(16, 185, 129, 0.06); }}
      .mobile-card-table tr.breached-row {{ border-left-color: var(--red); background: rgba(239, 68, 68, 0.08); }}
      .mobile-card-table td {{
        display: block; padding: 0; border: none; white-space: normal;
        word-break: break-word; min-width: 0; font-size: 0.80rem;
      }}
      .mobile-card-table td[data-label]::before {{
        content: attr(data-label); display: block; font-size: 0.67rem;
        color: var(--muted); margin-bottom: 2px; font-weight: 600;
      }}

      .open-pos-table td.cell-sym {{ grid-column: 1 / 2; }}
      .open-pos-table td.cell-dir {{ grid-column: 2 / 3; text-align: right; }}
      .open-pos-table td.cell-entry {{ grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .open-pos-table td.cell-px {{ grid-column: 2 / 3; text-align: right; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .open-pos-table td.cell-upnl {{
        grid-column: 1 / -1; background: rgba(15, 23, 42, 0.65);
        border: 1px solid rgba(56, 189, 248, 0.20); border-radius: 8px; padding: 7px 9px;
      }}
      .open-pos-table td.cell-sl {{ grid-column: 1 / -1; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .open-pos-table td.cell-conf {{ grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .open-pos-table td.cell-act {{
        grid-column: 2 / 3; display: flex; align-items: flex-end; justify-content: flex-end;
        padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14);
      }}

      .priority-hot-table td.cell-rank {{ grid-column: 1 / 2; }}
      .priority-hot-table td.cell-dir {{ grid-column: 2 / 3; text-align: right; }}
      .priority-hot-table td.cell-sym {{ grid-column: 1 / -1; }}
      .priority-hot-table td.cell-conf {{ grid-column: 1 / -1; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .priority-hot-table td.cell-oos {{ grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .priority-hot-table td.cell-entry {{ grid-column: 2 / 3; text-align: right; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
      .priority-hot-table td.cell-act {{ grid-column: 1 / -1; padding-top: 6px; }}
      .priority-hot-table td.cell-act .btn {{ width: 100%; text-align: center; padding: 7px 10px; }}

      .compact-diff-table {{ min-width: 0; width: 100%; font-size: 0.72rem; }}
      .compact-diff-table th, .compact-diff-table td {{ white-space: normal; word-break: break-word; padding: 5px 6px; }}
      .macro-trend-box {{ padding: 8px 9px; }}
      .mtc-seg-group {{ width: 100%; display: flex; }}
      .mtc-seg-btn {{ flex: 1; text-align: center; padding: 5px 4px; font-size: 0.70rem; }}
      .mtc-pill {{ font-size: 0.68rem; padding: 3px 8px; }}
      .mtc-readout {{ font-size: 0.71rem; gap: 4px; padding: 6px 8px; }}
      .mtc-readout-detail {{ font-size: 0.69rem; }}
      .mtc-overlay-toggle {{ font-size: 0.68rem; }}
      .mtc-exhaust-box {{ padding: 8px 9px; }}
      .mtc-exhaust-action {{ font-size: 0.71rem; }}
      .mtc-ro-deltas {{ margin-left: 0; width: 100%; }}
      .mtc-legend {{ font-size: 0.66rem; }}
      .ne-event-title-wrap {{ min-width: 0; }}
      .ne-preest-range {{ white-space: normal; }}
      .ne-nums {{ width: 100%; justify-content: space-between; gap: 8px; }}
      .ne-num-item {{ text-align: left; min-width: 0; }}
      .tab-bar {{ gap: 6px; }}
      .tab-btn {{ padding: 6px 10px; font-size: 0.76rem; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>華爾街總經 × 幣圈・黃金・幣安美股現貨 4H 量化戰情室</h1>
      <div class="meta-pills">
        <span class="pill" id="live-feed-pill"><span class="live-dot" id="live-dot"></span><strong id="live-feed-status">雙交易所連線中...</strong></span>
        <span class="pill">下次 4H 收盤 <strong id="next-4h-countdown" class="cyan">--:--:--</strong></span>
        <span class="pill">4H 確認基準 <strong>{html.escape(latest_bar_tw)}</strong></span>
        <span class="pill" style="cursor:pointer;border-color:rgba(56,189,248,0.45);color:var(--cyan);" onclick="switchTab('guide', true)">📖 新手／指標白話百科 ›</span>
      </div>
    </header>

    <div class="callout {action_banner_cls}">{action_banner_html}</div>

    {priority_hot_html}

    {(cross_risk_summary or {}).get("html_banner", "")}

    {open_positions_board_html}

    {priority_standby_html}

    {presignal_radar_html}

    {top_macro_diff_html}

    {next_event_forecast_html}

    <div class="sig-grid">{''.join(active_signal_cards)}</div>

    {btc_watch_html}

    <div class="tab-bar">
      <button class="tab-btn active" id="tab-ledger" onclick="switchTab('ledger')">📒 主實盤帳本 (持倉 {len(open_rows)})</button>
      <button class="tab-btn" id="tab-bstocks" onclick="switchTab('bstocks')">🇺🇸 幣安美股現貨 (6檔｜持倉 {len(bs_open_rows)})</button>
      <button class="tab-btn" id="tab-calendar" onclick="switchTab('calendar')">📅 每日財經與財報日曆 ({len(blackout.calendar_items)})</button>
      <button class="tab-btn" id="tab-arena" onclick="switchTab('arena')">🏆 多策略賽場 (A~P｜14套方案)</button>
      <button class="tab-btn" id="tab-macro" onclick="switchTab('macro')">🌐 總經與恐慌指標 ({macro_snap.lag1_score:+.1f}分)</button>
      <button class="tab-btn" id="tab-catalysts" onclick="switchTab('catalysts')">🪙 個別幣事件雷達 (72H:{cat_tab_cnt})</button>
      <button class="tab-btn" id="tab-backtest" onclick="switchTab('backtest')">📈 2年盲測驗證 (盲測 {portfolio_oos.total_return_pct:+.1f}%)</button>
      <button class="tab-btn" id="tab-guide" onclick="switchTab('guide')">📖 指標白話百科與指南</button>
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
        <div class="kpi"><div class="k-lbl">持倉中部位</div><div class="k-val cyan">{len(open_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">已自動結算筆數</div><div class="k-val">{len(closed_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">實盤已結算勝率</div><div class="k-val">{live_wr:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">實盤累計淨損益（含手續費與資金費率）</div><div class="k-val {'pos' if cum_realized >= 0 else 'neg'}">${cum_realized:+.2f}</div></div>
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

    <div class="tab-panel" id="panel-bstocks">
      <div class="sec-head">
        <div>
          <h2>🇺🇸 幣安美股現貨代幣專區（Binance bStocks｜純現貨 1x 無槓桿・不爆倉・股息自動複利）</h2>
          <div class="muted">直接於幣安現貨區使用 USDT 買賣（代號結尾加 B）｜已排除 MSTRB/COINB 高幣圈重複曝險標的，嚴選 6 檔真美股低相關龍頭</div>
        </div>
        <div class="filter-btns">
          <a class="btn" href="bstocks_signals.csv" download>下載美股現貨帳本 CSV</a>
        </div>
      </div>
      <details class="guide-drawer" style="margin-bottom:12px;">
        <summary>💡 幣安美股現貨 (bStocks) 怎麼買？跟永續合約有什麼不同？（點擊展開白話說明）</summary>
        <div class="guide-body">
          <div><b>1. 1:1 真實美股資產錨定：</b>在幣安「現貨交易」搜尋 <code>NVDAB/USDT</code>、<code>MUB/USDT</code>、<code>TSLAB/USDT</code> 即可最低 $5 USDT 買入零股；無資金費率磨損、無合約爆倉風險，底層配息會自動折算進代幣乘數。</div>
          <div><b>2. 系統專屬四大現貨防護：</b>① <b>僅做多不裸空</b>（遇到總經「避險防禦」空頭期自動空手抱 USDT 現金，搭配 OKX 合約空單形成天然對沖）；② <b>1x 現金池上限</b>（計入 0.10% 現貨手續費，絕不超買超過帳戶現金）；③ <b>週末休市過濾</b>（排除週末低量死魚盤假突破，只用週一至週五真實美股量能計算）；④ <b>個股財報防跳空熔斷</b>（季報發布前 12H～後 4H 自動禁開新多單）。</div>
        </div>
      </details>
      <div class="sig-grid" style="margin-bottom:16px;">{''.join(bs_cards_html)}</div>

      <div class="sec-head">
        <h2>📒 幣安美股現貨獨立自動對帳帳本（docs/bstocks_signals.csv）</h2>
      </div>
      <div class="kpi-row">
        <div class="kpi"><div class="k-lbl">美股現貨持倉中</div><div class="k-val cyan">{len(bs_open_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">美股現貨已結算</div><div class="k-val">{len(bs_closed_rows)}</div></div>
        <div class="kpi"><div class="k-lbl">美股現貨實盤勝率</div><div class="k-val">{bs_wr:.1f}%</div></div>
        <div class="kpi"><div class="k-lbl">美股現貨累計淨損益（含0.1%現貨費）</div><div class="k-val {'pos' if bs_cum_pnl >= 0 else 'neg'}">${bs_cum_pnl:+.2f}</div></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>狀態</th>
              <th>美股代幣 / 方向</th>
              <th>買入時間 (UTC+8)</th>
              <th>買入均價</th>
              <th>最新移動止損</th>
              <th>賣出時間 (UTC+8)</th>
              <th>賣出價</th>
              <th>現貨手續費</th>
              <th>單筆淨損益 (風險倍數)</th>
              <th>累計淨損益</th>
            </tr>
          </thead>
          <tbody>{bs_ledger_body}</tbody>
        </table>
      </div>
    </div>

    <div class="tab-panel" id="panel-arena">
      <div class="sec-head">
        <h2>🏆 多策略跨市場實盤平行賽場（A ~ P 共 14 套方案：含領先拐點前瞻戰隊與幣股金全天候組合）</h2>
        <div class="filter-btns">
          <button class="btn" onclick="switchTab('bstocks')">🇺🇸 幣安美股現貨 (持倉 {len(bs_open_rows)})</button>
          <button class="btn" onclick="jumpToPosition('arena', 'sec-squeeze')">⚡ 低波蓄力組 (持倉 {len(sq_open_rows)})</button>
          <button class="btn" onclick="jumpToPosition('arena', 'sec-expansion')">🚀 擴充 8 幣組 (持倉 {len(exp_open_rows)})</button>
        </div>
      </div>
      <div class="muted" style="margin-bottom:10px;">不干擾主帳本 ｜ 方案 M、N 新增「幣圈＋黃金＋幣安美股現貨」跨市場配置，總經轉空時美股現貨自動退守 USDT 現金、幣圈順勢做空</div>
      <div class="table-wrap" style="margin-bottom:14px;">
        <table>
          <thead>
            <tr>
              <th>方案配置與定位</th>
              <th>單筆風險</th>
              <th>2年樣本內訓練 (70%)</th>
              <th>2年樣本外盲測 (30%)</th>
              <th>實盤已結算＋持倉浮盈虧</th>
              <th>目前實盤持倉明細</th>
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
        <span class="muted">藍標＝大深度主流（DOGE/ZEC/NEAR/STRK/ZK/ENA）｜黃標＝中盤高爆發（AERO/WIF，大額留意深度）｜不干擾主帳本與 Discord 推播</span>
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
      {radar_banner_html}
      {gold_radar_banner_html}
      <div class="sec-head">
        <h2>🌐 華爾街跨資產總經環境與 VIX 恐慌指標（嚴格隔日生效・零未來函數）</h2>
        <span class="muted">生效日線基準：{html.escape(macro_snap.lag1_date_str)} ｜ 最新美股收盤日：{html.escape(macro_snap.latest_date_str)}</span>
      </div>
      <details class="guide-drawer" style="margin-bottom:12px;">
        <summary>💡 總經綜合評分（-8 ～ +8 分）是怎麼算出來的？對我的單有什麼影響？（點擊展開白話說明）</summary>
        <div class="guide-body">
          <div><b>計分規則：</b>每日美股收盤結算後，綜合<b>那斯達克期貨 (±3分)</b>、<b>美元指數 (±2分)</b>、<b>10年美債殖利率 (±2分)</b> 與<b>西德州原油 (-1~+1分)</b> 四大華爾街跨資產資金流向得出總分。</div>
          <div><b>三大狀態濾網：</b>總分 <b>≥ +2.0 分為「風險開啟（偏多）」</b> → 全市場禁止逆勢做空；總分 <b>≤ -2.0 分為「避險防禦（偏空）」</b> → 全市場禁止追多（幣安美股現貨自動空手抱 USDT 避險，OKX 合約僅允許順勢做空）；介於 <b>-1.5 ～ +1.5 分為「中性震盪」</b> → 多空雙向皆可依技術突破進場。</div>
        </div>
      </details>
      <div class="card" style="margin-bottom:12px;">
        <div class="regime-box">
          <span class="badge {regime_cls}" style="font-size:0.86rem;padding:4px 11px;">{html.escape(regime_label)}</span>
          <div style="font-size:1.02rem;font-weight:700;">
            總經綜合評分：<span class="cyan">{macro_snap.lag1_score:+.1f}</span> <span class="muted">/ ±8.0 分（≥ +2 風險開啟偏多 ｜ ≤ -2 避險防禦偏空）</span>
          </div>
        </div>
        <div class="gauge-wrap"><div class="gauge-pin" style="left:{score_pct:.1f}%;"></div></div>
      </div>
      <div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(220px,1fr));">{''.join(macro_cards)}</div>
    </div>

    <div class="tab-panel" id="panel-calendar">
      {calendar_digest_html}
      {interactive_calendar_html}
    </div>

    <div class="tab-panel" id="panel-catalysts">
      {coin_catalysts_section_html}
    </div>

    <div class="tab-panel" id="panel-backtest">
      <div class="sec-head">
        <h2>📈 主力三幣合併投資組合（黃金＋SOL＋以太坊，單筆 {RISK_PCT*100:.0f}% 風險）2 年樣本外真實盲測</h2>
        <span class="muted">共用 ${BASE_CAPITAL_USD:.0f} 本金池 ｜ 雙邊手續費 0.05% + 滑價 0.02% ｜ 同根 K 線嚴格先判止損（零偷看未來）</span>
      </div>
      <details class="guide-drawer" style="margin-bottom:12px;">
        <summary>💡 怎麼看懂這張回測成績單？什麼是「樣本內訓練」與「樣本外盲測」？（點擊展開白話解讀）</summary>
        <div class="guide-body">
          <div><b>為什麼要分兩段？</b>很多回測軟體拿過去兩年全部資料調出漂亮曲線，實盤卻馬上虧錢（稱為過擬合）。本系統嚴格把歷史切成<b>「前 70% 樣本內訓練區（藍線）」</b>選定參數後完全凍結，再丟進<b>「後 30% 從未看過的樣本外盲測區（綠線）」</b>獨立從 $300 起跑驗證。</div>
          <div><b>看哪三個數字最準？</b>① <b>樣本外獲利因子 ≥ 1.30</b>（總賺金額 ÷ 總賠金額，目前主力三幣組合達 <b>{fmt_pf(portfolio_oos.profit_factor)}</b>）；② <b>樣本外最大回撤控制在 -20% 內</b>（目前僅 <b>{portfolio_oos.max_drawdown_pct:.2f}%</b>）；③ <b>盈虧比 &gt; 1.8 倍</b>（代表賺一次大波段能抵掉兩三次小止損）。</div>
        </div>
      </details>
      <div class="card" style="margin-bottom:14px;">
        <div class="kpi-row">
          <div class="kpi">
            <div class="k-lbl">樣本外盲測總報酬 ({html.escape(portfolio_oos.period_str)})</div>
            <div class="k-val {'pos' if portfolio_oos.total_return_pct >= 0 else 'neg'}">{portfolio_oos.total_return_pct:+.2f}%</div>
            <div class="muted">$300 起跑期末淨值 ${portfolio_oos.final_equity:,.2f}</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">樣本外盲測獲利因子（總賺÷總賠）</div>
            <div class="k-val cyan">{fmt_pf(portfolio_oos.profit_factor)}</div>
            <div class="muted">勝率 {portfolio_oos.win_rate_pct:.1f}% ｜ 盈虧比 {fmt_pf(portfolio_oos.payoff_ratio)} 倍</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">樣本外盲測最大回撤（最深跌幅）</div>
            <div class="k-val {'pos' if portfolio_oos.max_drawdown_pct > -20 else 'neg'}">{portfolio_oos.max_drawdown_pct:.2f}%</div>
            <div class="muted">盲測成交 {portfolio_oos.trades} 筆 ({html.escape(oos_bd)})</div>
          </div>
          <div class="kpi">
            <div class="k-lbl">樣本內訓練期表現 ({html.escape(portfolio_is.period_str)})</div>
            <div class="k-val {'pos' if portfolio_is.total_return_pct >= 0 else 'neg'}">{portfolio_is.total_return_pct:+.2f}%</div>
            <div class="muted">獲利因子 {fmt_pf(portfolio_is.profit_factor)} ｜ 回撤 {portfolio_is.max_drawdown_pct:.2f}% ｜ {portfolio_is.trades} 筆</div>
          </div>
        </div>
        {port_svg}
        <div class="table-wrap" style="margin-top:10px;">
          <table>
            <thead>
              <tr>
                <th>驗證區段</th>
                <th>日期區間</th>
                <th>總筆數（各標的分布）</th>
                <th>勝率</th>
                <th>平均盈虧比</th>
                <th>獲利因子</th>
                <th>區段總報酬</th>
                <th>最大回撤</th>
                <th>期末淨值 ($300起)</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><span class="mode-tag tag-tech">樣本內訓練 70%</span></td>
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
                <td><span class="mode-tag tag-macro">樣本外盲測 30%</span></td>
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
        <h2>各主力標的 2 年獨立回測明細（前 70% 樣本內 / 後 30% 樣本外盲測）</h2>
        <span class="muted">黃金自 2025-04-09 OKX 上架起完整歷史；SOL / ETH 為完整 2 年 4,380 根 4H K 線</span>
      </div>
      <div class="table-wrap" style="margin-bottom:14px;">
        <table>
          <thead>
            <tr>
              <th>標的 / 策略配置</th>
              <th>區段與日期</th>
              <th>筆數</th>
              <th>勝率</th>
              <th>盈虧比</th>
              <th>獲利因子</th>
              <th>總報酬率</th>
              <th>最大回撤</th>
              <th>期末淨值</th>
            </tr>
          </thead>
          <tbody>{''.join(asset_bt_rows)}</tbody>
        </table>
      </div>
      <div class="grid-3">{''.join(asset_svg_cards)}</div>
    </div>

    <div class="tab-panel" id="panel-guide">
      {system_guide_html}
    </div>

    <footer>
      戰報更新 {html.escape(updated_tw)} ｜ 華爾街總經 × 幣圈・黃金・幣安美股現貨 4H 量化實戰系統 v2 ｜ 單筆風險 {RISK_PCT*100:.0f}%・2.5倍ATR吊燈移動止損 ｜ 數據源：Yahoo Finance・OKX V5・Binance Spot・TradingView 財經日曆
    </footer>
  </div>
  <script>
__LIVE_SCRIPT__
  </script>
</body>
</html>
"""
    live_assets_json = json.dumps(live_assets_payload, ensure_ascii=False).replace("</", "<\\/")
    live_script = """    function switchTab(name, scrollToTab) {
      ['ledger', 'bstocks', 'calendar', 'arena', 'macro', 'backtest', 'guide'].forEach(k => {
        const btn = document.getElementById('tab-' + k);
        const panel = document.getElementById('panel-' + k);
        if (btn) btn.classList.toggle('active', k === name);
        if (panel) panel.classList.toggle('active', k === name);
      });
      if (scrollToTab) {
        const bar = document.querySelector('.tab-bar');
        if (bar) bar.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }

    function jumpToOpenPositions() {
      switchTab('ledger', false);
      const el = document.getElementById('open-positions-board') || document.querySelector('.tab-bar');
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        el.style.transition = 'box-shadow 0.3s ease';
        el.style.boxShadow = '0 0 0 2px #38bdf8';
        setTimeout(() => { el.style.boxShadow = ''; }, 1400);
      }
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

    /* Interactive Monthly & Daily Financial Calendar Controller */
    (function initInteractiveCalendar() {
      const ALL_ITEMS = window.__QUANT_CALENDAR_DATA__ || [];
      const TODAY_STR = window.__QUANT_TODAY_TW__ || new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
      let curYear = Number(TODAY_STR.slice(0, 4));
      let curMonth = Number(TODAY_STR.slice(5, 7)); // 1-12
      let selectedDate = TODAY_STR;
      let activeFilter = 'ALL';
      let showAllMonthList = false;

      function esc(s) {
        return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
      }

      function matchFilter(ev) {
        if (activeFilter === 'HIGH') return ev.imp >= 3 || ev.blackout || ev.cat === 'fed';
        if (activeFilter === 'EARN') return ev.cat === 'earnings';
        if (activeFilter === 'MKT') return ev.cat === 'market';
        if (activeFilter === 'DONE') return ev.act && ev.act !== '尚未公布' && ev.act !== '—' && ev.act !== '定時結算';
        return true;
      }

      function pad2(n) { return String(n).padStart(2, '0'); }

      function renderMonthGrid() {
        const titleEl = document.getElementById('cal-month-title');
        const gridEl = document.getElementById('cal-grid-cells');
        if (!gridEl) return;
        const ymPrefix = curYear + '-' + pad2(curMonth);
        if (titleEl) titleEl.textContent = curYear + ' 年 ' + curMonth + ' 月';

        const firstDow = new Date(Date.UTC(curYear, curMonth - 1, 1)).getUTCDay();
        const daysInMonth = new Date(Date.UTC(curYear, curMonth, 0)).getUTCDate();

        const byDate = {};
        ALL_ITEMS.filter(matchFilter).forEach(it => {
          if (!byDate[it.dateTw]) byDate[it.dateTw] = [];
          byDate[it.dateTw].push(it);
        });

        let htmlCells = '';
        for (let i = 0; i < firstDow; i++) {
          htmlCells += '<div class="cal-cell muted-day"></div>';
        }
        for (let d = 1; d <= daysInMonth; d++) {
          const dStr = ymPrefix + '-' + pad2(d);
          const evs = byDate[dStr] || [];
          const isToday = dStr === TODAY_STR;
          const isSel = (!showAllMonthList) && (dStr === selectedDate);
          let dots = '';
          const redCnt = evs.filter(x => (x.cat === 'macro' || x.cat === 'fed') && x.imp >= 3).length;
          const earnCnt = evs.filter(x => x.cat === 'earnings').length;
          const otherCnt = evs.length - redCnt - earnCnt;
          for (let r = 0; r < Math.min(3, redCnt); r++) dots += '<i class="dot-red" title="重磅總經／聯準會"></i>';
          for (let e = 0; e < Math.min(2, earnCnt); e++) dots += '<i class="dot-cyan" title="美股科技財報"></i>';
          for (let o = 0; o < Math.min(2, otherCnt); o++) dots += '<i class="dot-amber" title="期權結算／觀察數據"></i>';
          const cntLbl = evs.length ? '<span style="font-size:0.65rem;color:var(--muted);">' + evs.length + '件</span>' : '';
          htmlCells += '<div class="cal-cell' + (isToday ? ' is-today' : '') + (isSel ? ' is-selected' : '') + '" onclick="selectCalendarDate(\\'' + dStr + '\\')">'
            + '<div style="width:100%;display:flex;justify-content:space-between;align-items:center;padding:0 2px;"><span class="cal-day-num">' + d + '</span>' + cntLbl + '</div>'
            + '<div class="cal-dots">' + dots + '</div></div>';
        }
        gridEl.innerHTML = htmlCells;
      }

      function renderEventsList() {
        const listEl = document.getElementById('cal-events-list');
        const headEl = document.getElementById('cal-day-heading');
        const subEl = document.getElementById('cal-day-sub');
        const togBtn = document.getElementById('cal-view-toggle');
        if (!listEl) return;

        const ymPrefix = curYear + '-' + pad2(curMonth);
        let filtered = ALL_ITEMS.filter(matchFilter);
        if (showAllMonthList) {
          filtered = filtered.filter(x => x.dateTw.startsWith(ymPrefix));
          if (headEl) headEl.textContent = curYear + ' 年 ' + curMonth + ' 月完整財經與財報時間軸';
          if (subEl) subEl.textContent = '共 ' + filtered.length + ' 項重點事件（可點左側單日縮小檢視）';
          if (togBtn) togBtn.textContent = '📅 切回單日檢視';
        } else {
          filtered = filtered.filter(x => x.dateTw === selectedDate);
          const isT = selectedDate === TODAY_STR ? '（今天）' : '';
          if (headEl) headEl.textContent = selectedDate + isT + ' 重要事件明細';
          if (subEl) subEl.textContent = filtered.length
            ? ('當日共 ' + filtered.length + ' 項事件｜含前值・市場預期・實際公布值與操作影響解讀')
            : '當日無符合篩選條件之重大事件，可點選左側有圓點的日期或切換全月時間軸';
          if (togBtn) togBtn.textContent = '📋 顯示本月全部事件';
        }

        if (!filtered.length) {
          listEl.innerHTML = '<div class="muted center" style="padding:28px 12px;background:var(--panel-2);border-radius:10px;">🟢 此日期無重大排程事件（市場無數據干擾，依 4H 技術訊號正常操作）<br><button class="btn" style="margin-top:10px;" onclick="toggleCalendarListMode()">檢視本月全部重要事件 ›</button></div>';
          return;
        }

        listEl.innerHTML = filtered.map(ev => {
          const borderCls = ev.cat === 'earnings' ? 'ev-earn' : (ev.cat === 'market' ? 'ev-mkt' : (ev.imp >= 3 ? 'ev-red' : ''));
          const catTag = ev.cat === 'fed'
            ? '<span class="badge badge-red">🏦 聯準會決策</span>'
            : (ev.cat === 'earnings'
              ? '<span class="badge badge-cyan">🏢 美股財報 · ' + esc(ev.sym) + '</span>'
              : (ev.cat === 'market'
                ? '<span class="badge badge-amber">⚡ 交割／休市</span>'
                : (ev.imp >= 3 ? '<span class="badge badge-red">🔴 重磅總經</span>' : '<span class="badge badge-slate">🟡 美國經濟數據</span>')));
          const boTag = ev.blackout ? ' <span class="badge badge-red">自動鎖倉保護</span>' : '';
          const actStyle = (ev.act && ev.act !== '尚未公布' && ev.act !== '—') ? 'color:var(--cyan);' : '';
          return '<div class="ev-card ' + borderCls + '">'
            + '<div class="ev-head">'
            + '  <div><div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:4px;">'
            + '    <strong class="cyan" style="font-size:0.80rem;">' + esc(ev.dateTw) + ' ' + esc(ev.timeTw) + ' (台灣時間)</strong>'
            +      catTag + boTag
            + '  </div><div class="ev-title">' + esc(ev.titleZh) + '</div></div>'
            + '  <span class="badge ' + esc(ev.verdictCls) + '">' + esc(ev.verdict) + '</span>'
            + '</div>'
            + '<div class="ev-nums">'
            + '  <div><span>前次公布值 (前值)</span><strong>' + esc(ev.prev) + '</strong></div>'
            + '  <div><span>華爾街市場預期</span><strong>' + esc(ev.fc) + '</strong></div>'
            + '  <div><span>實際公布結果</span><strong style="' + actStyle + '">' + esc(ev.act) + '</strong></div>'
            + '</div>'
            + '<details class="tech-details">'
            + '  <summary style="color:var(--cyan);font-weight:600;">💡 點擊查看：這項事件是什麼？高於／低於預期怎麼影響我的單？</summary>'
            + '  <div class="ev-meta-box">'
            + '    <div><b>📌 指標白話解釋：</b>' + esc(ev.what) + '</div>'
            + '    <div style="margin-top:4px;"><b>📈 多空影響邏輯：</b>' + esc(ev.guide) + '</div>'
            + '    <div style="margin-top:4px;"><b>🛡️ 量化系統應對：</b>' + esc(ev.rule) + '</div>'
            + '  </div>'
            + '</details>'
            + '</div>';
        }).join('');
      }

      window.selectCalendarDate = function(dateStr) {
        if (!dateStr) return;
        selectedDate = dateStr;
        curYear = Number(dateStr.slice(0, 4));
        curMonth = Number(dateStr.slice(5, 7));
        showAllMonthList = false;
        renderMonthGrid();
        renderEventsList();
      };

      window.shiftCalendarMonth = function(delta) {
        curMonth += delta;
        if (curMonth > 12) { curMonth = 1; curYear += 1; }
        if (curMonth < 1) { curMonth = 12; curYear -= 1; }
        showAllMonthList = true;
        renderMonthGrid();
        renderEventsList();
      };

      window.setCalendarFilter = function(flt) {
        activeFilter = flt;
        ['ALL', 'HIGH', 'EARN', 'MKT', 'DONE'].forEach(k => {
          const b = document.getElementById('cal-flt-' + k);
          if (b) b.classList.toggle('active', k === flt);
        });
        if (flt !== 'ALL') showAllMonthList = true;
        renderMonthGrid();
        renderEventsList();
      };

      window.toggleCalendarListMode = function() {
        showAllMonthList = !showAllMonthList;
        renderMonthGrid();
        renderEventsList();
      };

      // Auto-select today if today has events, otherwise default to full-month timeline if today is quiet
      const todayHas = ALL_ITEMS.some(x => x.dateTw === TODAY_STR);
      showAllMonthList = !todayHas;
      renderMonthGrid();
      renderEventsList();
    })();

    (function initLiveWarRoom() {
      const ASSETS = __LIVE_ASSETS_JSON__;
      const byInst = {};
      const okxInstIds = [];
      const binanceInstIds = [];
      const lastPxMap = {};
      const upnlMap = {};
      const openBoardUpnlMap = {};

      ASSETS.forEach(a => {
        if (!byInst[a.instId]) {
          byInst[a.instId] = [];
          if (a.venue === 'BINANCE_SPOT') {
            binanceInstIds.push(a.instId);
          } else {
            okxInstIds.push(a.instId);
          }
        }
        byInst[a.instId].push(a);
        if (a.holding) {
          const baseP = Number(a.partialPnlUsd || 0);
          const initU = baseP + (a.direction === 'LONG'
            ? (a.close4h - a.entryPrice) * a.qty
            : (a.entryPrice - a.close4h) * a.qty);
          if (a.isPrimary) upnlMap[a.symbol] = initU;
          if (a.isOpenBoard) openBoardUpnlMap[a.domKey] = initU;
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
        const el = document.getElementById('total-live-upnl');
        if (el) {
          const keys = Object.keys(upnlMap);
          let sum = 0;
          for (const k of keys) sum += upnlMap[k];
          el.textContent = keys.length ? ((sum >= 0 ? '+$' : '-$') + Math.abs(sum).toFixed(2)) : '$0.00';
          el.className = 'pp-val ' + (keys.length ? (sum > 0 ? 'pos' : (sum < 0 ? 'neg' : 'cyan')) : 'cyan');
          const tag = document.getElementById('total-upnl-tag');
          if (tag && isLive) tag.textContent = '即時';
        }
        const allEl = document.getElementById('all-pool-live-upnl');
        if (allEl) {
          const allKeys = Object.keys(openBoardUpnlMap);
          let allSum = 0;
          for (const ak of allKeys) allSum += openBoardUpnlMap[ak];
          allEl.textContent = allKeys.length ? ((allSum >= 0 ? '+$' : '-$') + Math.abs(allSum).toFixed(2)) : '$0.00';
          allEl.className = 'pp-val ' + (allKeys.length ? (allSum > 0 ? 'pos' : (allSum < 0 ? 'neg' : 'cyan')) : 'cyan');
        }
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

        const neEl = document.getElementById('next-event-countdown');
        if (neEl) {
          const targetMs = Number(neEl.getAttribute('data-target-ms') || '0');
          if (targetMs > 0) {
            const remE = Math.floor((targetMs - now) / 1000);
            if (remE <= 0) {
              neEl.textContent = '已公布／即將揭曉';
            } else {
              const ed = Math.floor(remE / 86400);
              const eh = Math.floor((remE % 86400) / 3600);
              const em = Math.floor((remE % 3600) / 60);
              const es = remE % 60;
              if (ed > 0) {
                neEl.textContent = ed + '天 ' + eh + '小時 ' + em + '分';
              } else {
                neEl.textContent = eh + '小時 ' + em + '分 ' + String(es).padStart(2, '0') + '秒';
              }
            }
          }
        }
      }

      const slBreached = {};

      function syncOpenBoardCounts() {
        const activeRows = document.querySelectorAll('#open-board-active-tbody tr[data-slot]');
        const breachedRows = document.querySelectorAll('#open-board-breached-tbody tr[data-slot]');
        const activeCntEl = document.getElementById('open-board-active-count');
        if (activeCntEl) activeCntEl.textContent = String(activeRows.length);
        const emptyRow = document.getElementById('open-board-empty-row');
        if (emptyRow) emptyRow.style.display = activeRows.length === 0 ? '' : 'none';
        const breachedWrap = document.getElementById('breached-positions-wrap');
        if (breachedWrap) breachedWrap.style.display = breachedRows.length > 0 ? '' : 'none';
        const breachedCntEl = document.getElementById('breached-board-count');
        if (breachedCntEl) breachedCntEl.textContent = String(breachedRows.length);

        const slotCounts = { MAIN: 0, BS: 0, SQ: 0, DP: 0, EXP: 0 };
        activeRows.forEach(tr => {
          const sl = tr.getAttribute('data-slot');
          if (sl && Object.prototype.hasOwnProperty.call(slotCounts, sl)) slotCounts[sl] += 1;
        });
        Object.keys(slotCounts).forEach(sl => {
          const el = document.getElementById('cnt-slot-' + sl);
          if (el) el.textContent = String(slotCounts[sl]);
        });
      }

      function markSlBreached(asset, distPct) {
        const key = asset.domKey || asset.symbol;
        const already = Boolean(slBreached[key]);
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
        if (asset.trailingSl > 0 && asset.entryPrice > 0) {
          const slip = 0.0002;
          const estExit = asset.direction === 'LONG'
            ? asset.trailingSl * (1 - slip)
            : asset.trailingSl * (1 + slip);
          const estPnl = Number(asset.partialPnlUsd || 0) + (asset.direction === 'LONG'
            ? (estExit - asset.entryPrice) * asset.qty
            : (asset.entryPrice - estExit) * asset.qty);
          const estR = asset.riskUsd > 0 ? (estPnl / asset.riskUsd) : 0;
          const upnlEl = document.getElementById('live-upnl-' + key);
          if (upnlEl) {
            const sign = estPnl >= 0 ? '+$' : '-$';
            const rSign = estR >= 0 ? '+' : '';
            upnlEl.innerHTML = sign + Math.abs(estPnl).toFixed(2) + ' <span class="f-sub">(' + rSign + estR.toFixed(2) + 'R)</span>';
            upnlEl.className = (asset.isOpenBoard ? '' : 'f-big ') + (estPnl >= 0 ? 'pos' : 'neg');
          }
          const tagEl = document.getElementById('upnl-tag-' + key);
          if (tagEl) tagEl.textContent = '預估止損';
        }
        if (!already) {
          if (asset.isPrimary) delete upnlMap[asset.symbol];
          if (asset.isOpenBoard) delete openBoardUpnlMap[key];
          if (asset.isPrimary || asset.isOpenBoard) refreshTotalUpnl(true);
          if (!asset.isOpenBoard) {
            const cardEl = document.getElementById('card-' + key);
            if (cardEl) cardEl.classList.add('is-breached');
          } else {
            const rowEl = document.getElementById('open-row-' + key);
            const breachedTbody = document.getElementById('open-board-breached-tbody');
            if (rowEl && breachedTbody && rowEl.parentNode !== breachedTbody) {
              rowEl.classList.add('breached-row');
              breachedTbody.appendChild(rowEl);
              syncOpenBoardCounts();
            }
          }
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
            if (slBreached[key]) {
              const distPctB = asset.trailingSl > 0
                ? (asset.direction === 'LONG' ? ((px - asset.trailingSl) / px) * 100 : ((asset.trailingSl - px) / px) * 100)
                : undefined;
              markSlBreached(asset, distPctB);
              continue;
            }
            const baseP = Number(asset.partialPnlUsd || 0);
            const upnl = baseP + (asset.direction === 'LONG'
              ? (px - asset.entryPrice) * asset.qty
              : (asset.entryPrice - px) * asset.qty);
            if (asset.isPrimary) upnlMap[asset.symbol] = upnl;
            if (asset.isOpenBoard) openBoardUpnlMap[key] = upnl;
            if (asset.isPrimary || asset.isOpenBoard) refreshTotalUpnl(true);

            const upnlR = asset.riskUsd > 0 ? (upnl / asset.riskUsd) : 0;
            const upnlEl = document.getElementById('live-upnl-' + key);
            if (upnlEl) {
              const sign = upnl >= 0 ? '+$' : '-$';
              const rSign = upnlR >= 0 ? '+' : '';
              upnlEl.innerHTML = sign + Math.abs(upnl).toFixed(2) + ' <span class="f-sub">(' + rSign + upnlR.toFixed(2) + 'R)</span>';
              upnlEl.className = (asset.isOpenBoard ? '' : 'f-big ') + (upnl >= 0 ? 'pos' : 'neg');
            }
            const tagEl = document.getElementById('upnl-tag-' + key);
            if (tagEl) tagEl.textContent = '即時';

            const slDistEl = document.getElementById('live-sl-dist-' + key);
            if (slDistEl && asset.trailingSl > 0) {
              const distPct = asset.direction === 'LONG'
                ? ((px - asset.trailingSl) / px) * 100
                : ((asset.trailingSl - px) / px) * 100;
              const tp1HitNow = asset.tp1Price > 0 && (
                asset.direction === 'LONG' ? px >= asset.tp1Price : px <= asset.tp1Price
              );
              const tp2HitNow = asset.tp2Price > 0 && (
                asset.direction === 'LONG' ? px >= asset.tp2Price : px <= asset.tp2Price
              );
              if (slBreached[key] || distPct <= 0) {
                markSlBreached(asset, distPct);
              } else if (tp2HitNow) {
                slDistEl.textContent = '🎯 盤中觸及極值全平 TP2（待結算）';
                slDistEl.className = 'sl-pill pos';
              } else if (tp1HitNow) {
                slDistEl.textContent = '🎯 盤中觸及分批止盈 TP1（待減倉結算）';
                slDistEl.className = 'sl-pill pos';
              } else {
                slDistEl.textContent = '緩衝 +' + distPct.toFixed(2) + '%';
                slDistEl.className = 'sl-pill ' + (distPct < 1.5 ? 'neu' : 'pos');
              }
            }
          }
        }
      }

      const OKX_REST_HOSTS = ['https://www.okx.com', 'https://aws.okx.com'];
      const BIN_REST_HOSTS = ['https://data-api.binance.vision', 'https://api.binance.com'];

      async function checkActiveBarSlBreach() {
        const barCache = {};
        for (const asset of ASSETS) {
          if (!asset.holding || !(asset.trailingSl > 0)) continue;
          let candles = barCache[asset.instId];
          if (candles === undefined) {
            candles = [];
            if (asset.venue === 'BINANCE_SPOT') {
              for (const host of BIN_REST_HOSTS) {
                try {
                  const res = await fetch(host + '/api/v3/klines?symbol=' + encodeURIComponent(asset.instId) + '&interval=4h&limit=4');
                  if (!res.ok) continue;
                  const j = await res.json();
                  if (Array.isArray(j) && j.length) {
                    candles = j.map(k => [k[0], k[1], k[2], k[3]]);
                    break;
                  }
                } catch (_) {}
              }
            } else {
              for (const host of OKX_REST_HOSTS) {
                try {
                  const res = await fetch(host + '/api/v5/market/candles?instId=' + encodeURIComponent(asset.instId) + '&bar=4H&limit=4');
                  if (!res.ok) continue;
                  const j = await res.json();
                  if (j && j.code === '0' && Array.isArray(j.data) && j.data.length) {
                    candles = j.data;
                    break;
                  }
                } catch (_) {}
              }
            }
            barCache[asset.instId] = candles;
          }
          if (candles && candles.length) {
            const refTs = Math.max(Number(asset.lastConfirmedTsMs || 0), Number(asset.entryTsMs || 0));
            for (const c of candles) {
              const ts = Number(c[0]);
              const high = Number(c[2]);
              const low = Number(c[3]);
              if (ts > refTs) {
                const hit = asset.direction === 'LONG' ? (low <= asset.trailingSl) : (high >= asset.trailingSl);
                if (hit) {
                  markSlBreached(asset);
                  break;
                }
              }
            }
          }
        }
      }

      async function fetchRestSnapshot(updateStatus) {
        let okCount = 0;
        for (const instId of okxInstIds) {
          for (const host of OKX_REST_HOSTS) {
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
        for (const instId of binanceInstIds) {
          for (const host of BIN_REST_HOSTS) {
            try {
              const res = await fetch(host + '/api/v3/ticker/price?symbol=' + encodeURIComponent(instId));
              if (!res.ok) continue;
              const j = await res.json();
              if (j && j.price) {
                applyTick(instId, j.price);
                okCount++;
                break;
              }
            } catch (_) {}
          }
        }
        if (updateStatus && okCount > 0) {
          setFeedState('fallback', 'OKX+幣安 輪詢 ' + fmtTwTime(Date.now()));
        }
      }

      let ws = null;
      let pingTimer = null;
      let retryDelay = 2000;
      let wsConnected = false;

      function connectOkxWs() {
        if (typeof WebSocket === 'undefined' || !okxInstIds.length) return;
        try {
          ws = new WebSocket('wss://ws.okx.com/ws/v5/public');
        } catch (_) {
          return;
        }
        ws.onopen = () => {
          wsConnected = true;
          retryDelay = 2000;
          setFeedState('connected', 'OKX+幣安 即時 ' + fmtTwTime(Date.now()));
          ws.send(JSON.stringify({
            op: 'subscribe',
            args: okxInstIds.map(id => ({ channel: 'tickers', instId: id }))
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
              setFeedState('connected', 'OKX+幣安 即時 ' + fmtTwTime(Date.now()));
            }
          } catch (_) {}
        };
        ws.onclose = () => {
          wsConnected = false;
          if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
          setFeedState('fallback', '重連中...');
          setTimeout(connectOkxWs, retryDelay);
          retryDelay = Math.min(30000, retryDelay * 2);
        };
        ws.onerror = () => {
          try { ws.close(); } catch (_) {}
        };
      }

      let binWs = null;
      let binRetry = 2500;
      let binConnected = false;

      function connectBinanceWs() {
        if (typeof WebSocket === 'undefined' || !binanceInstIds.length) return;
        const streams = binanceInstIds.map(s => s.toLowerCase() + '@miniTicker').join('/');
        try {
          binWs = new WebSocket('wss://data-stream.binance.vision/stream?streams=' + streams);
        } catch (_) {
          return;
        }
        binWs.onopen = () => {
          binConnected = true;
          binRetry = 2500;
        };
        binWs.onmessage = (ev) => {
          try {
            const msg = JSON.parse(ev.data);
            const d = msg && msg.data ? msg.data : msg;
            if (d && d.s && d.c) {
              applyTick(String(d.s).toUpperCase(), d.c);
            }
          } catch (_) {}
        };
        binWs.onclose = () => {
          binConnected = false;
          setTimeout(connectBinanceWs, binRetry);
          binRetry = Math.min(30000, binRetry * 2);
        };
        binWs.onerror = () => {
          try { binWs.close(); } catch (_) {}
        };
      }

      updateCountdowns();
      setInterval(updateCountdowns, 1000);
      fetchRestSnapshot(true);
      checkActiveBarSlBreach();
      connectOkxWs();
      connectBinanceWs();
      setInterval(() => { if (!wsConnected || !binConnected) fetchRestSnapshot(!wsConnected); }, 15000);
      setInterval(checkActiveBarSlBreach, 60000);
    })();""".replace("__LIVE_ASSETS_JSON__", live_assets_json)
    html_doc = html_doc.replace("__LIVE_SCRIPT__", live_script)
    HTML_PATH.write_text(html_doc, encoding="utf-8")
    logger.info("HTML war room generated: %s (%d bytes)", HTML_PATH, len(html_doc.encode("utf-8")))


# ==============================================================================
# 10. Terminal Acceptance Summary & Main Entrypoint
# ==============================================================================

def _conservative_sizing_equity(
    ledger_rows: List[Dict[str, str]],
    frames_by_sym: Dict[str, pd.DataFrame],
) -> float:
    """
    Compute conservative live sizing equity = max($50, min(realized_equity, realized_equity + open_upnl)).
    Ensures open unrealized drawdowns automatically reduce new position size while unrealized gains
    are never compounded prematurely before settlement.
    """
    realized = sum(
        float(r["realized_pnl_usd"]) for r in ledger_rows
        if r.get("status") == "CLOSED" and r.get("realized_pnl_usd")
    )
    open_upnl = 0.0
    for r in ledger_rows:
        if r.get("status") == "OPEN" and r.get("entry_price") and r.get("qty"):
            sym = r.get("symbol", "")
            df = frames_by_sym.get(sym)
            if df is not None and not df.empty:
                cp = float(df["close"].iloc[-1])
                ep = float(r["entry_price"])
                qf = float(r["qty"])
                part_p = float(r.get("partial_pnl_usd") or 0.0)
                open_upnl += part_p + ((cp - ep) * qf if r.get("direction") == "LONG" else (ep - cp) * qf)
    realized_eq = BASE_CAPITAL_USD + realized
    mtm_eq = realized_eq + open_upnl
    return max(50.0, min(realized_eq, mtm_eq))


def print_terminal_summary(
    macro_snap: MacroSnapshot,
    blackout: BlackoutStatus,
    signals: List[LiveSignal],
    asset_backtests: Dict[str, AssetBacktestPair],
    portfolio_is: BacktestMetrics,
    portfolio_oos: BacktestMetrics,
    ledger_rows: List[Dict[str, str]],
    bstocks_signals: Optional[List[LiveSignal]] = None,
    vix_snap: Optional[qx.VixSnapshot] = None,
    gold_radar_snap: Optional[qx.GoldMacroRadarSnapshot] = None,
) -> None:
    reg_zh = qx.regime_zh_short(macro_snap.lag1_regime)
    vix_txt = f" ｜ VIX恐慌指數: {vix_snap.close:.2f} ({vix_snap.level_zh})" if vix_snap is not None else ""
    print("\n" + "=" * 116)
    print(f" 華爾街總經 × 幣圈・黃金・幣安美股現貨 4H 量化實戰系統 v2（單筆風險={RISK_PCT*100:.0f}%｜2.5倍ATR吊燈移動止損）")
    print("=" * 116)
    print(
        f"幣股總經環境 (隔日生效基準日 {macro_snap.lag1_date_str}): "
        f"{reg_zh} (評分: {macro_snap.lag1_score:+.1f} / ±8.0){vix_txt}"
    )
    if gold_radar_snap is not None:
        g_zh = qx.regime_zh_short(gold_radar_snap.gold_regime_lag1)
        print(
            f"黃金專屬雷達 (隔日生效基準日 {gold_radar_snap.ref_date_str}): "
            f"{g_zh} (評分: {gold_radar_snap.gold_score_lag1:+.2f} / ±8.0) ｜ "
            f"10Y實質利率={gold_radar_snap.real_yield_10y:.2f}% · DXY={gold_radar_snap.dxy_close:.2f} · 5Y通膨預期={gold_radar_snap.t5yie_pct:.2f}%"
        )
    if blackout.is_blackout and blackout.active_event:
        print(f"財經數據鎖倉: [生效中] {blackout.active_event.display_title} @ {blackout.active_event.event_tw_str}")
    else:
        nxt = f"{blackout.next_event.display_title} @ {blackout.next_event.event_tw_str}" if blackout.next_event else "無"
        print(f"財經數據鎖倉: [正常可交易] ({blackout.source}) | 全月日曆事件: {len(blackout.calendar_items)} 筆 | 下個重磅: {nxt}")

    print("\n[最新 4H 已收盤主力池實戰狀態]")
    print(f"{'標的':<7} {'交易所代號':<15} {'收盤價':>10} {'波幅ATR':>8} {'費率':>9} {'未平倉/成交':>11} {'動作':<12} {'中文原因說明'}")
    print("-" * 116)
    for s in signals:
        fr_s = f"{s.funding_rate*100:+.4f}%" if s.funding_rate is not None else "—"
        act_zh = qx.action_zh_label(s.action, s.raw_tech_signal)
        print(
            f"{s.symbol:<7} {s.resolved_inst_id:<15} {fmt_price(s.close_price, s.price_decimals):>10} "
            f"{fmt_price(s.atr14, s.price_decimals):>8} {fr_s:>9} {fmt_oi_usd(s.oi_usd):>11} "
            f"{act_zh:<12} {qx.translate_reason_zh(s.reason)}"
        )
        if s.tactical_hint_zh:
            print(f"        ↳ {s.tactical_hint_zh}")

    if bstocks_signals:
        print("\n[🇺🇸 幣安美股現貨池 (bStocks｜純現貨 1x 僅做多) 最新 4H 狀態]")
        for s in bstocks_signals:
            act_zh = qx.action_zh_label(s.action, s.raw_tech_signal)
            nm_zh = BSTOCKS_META.get(s.symbol, {}).get("name_zh", s.symbol)
            print(
                f"{s.symbol:<7} {s.resolved_inst_id:<15} {fmt_price(s.close_price, s.price_decimals):>10} "
                f"{fmt_price(s.atr14, s.price_decimals):>8} {'現貨無費率':>9} {fmt_oi_usd(s.oi_usd):>11} "
                f"{act_zh:<12} {nm_zh}｜{qx.translate_reason_zh(s.reason)}"
            )

    print("\n[主力三幣合併投資組合（黃金 + SOL + ETH，每筆 2% 風險，共用 $300 本金池）]")
    print(
        f"{'驗證區段':<18} {'日期區間':<23} {'總筆數':>6} {'勝率':>7} {'盈虧比':>7} {'獲利因子':>8} {'總報酬':>9} {'最大回撤':>9} {'期末淨值':>10}  分布"
    )
    print("-" * 116)
    for tag, m in [("樣本內訓練 (前70%)", portfolio_is), ("樣本外盲測 (後30%)", portfolio_oos)]:
        bd = " ".join(f"{k}:{v}" for k, v in m.trade_breakdown.items())
        print(
            f"{tag:<18} {m.period_str:<23} {m.trades:>6d} {m.win_rate_pct:>6.1f}% "
            f"{fmt_pf(m.payoff_ratio):>7} {fmt_pf(m.profit_factor):>8} {m.total_return_pct:>+8.2f}% "
            f"{m.max_drawdown_pct:>8.2f}% ${m.final_equity:>9.2f}  [{bd}]"
        )

    open_cnt = sum(1 for r in ledger_rows if r.get("status") == "OPEN")
    closed_rows = [r for r in ledger_rows if r.get("status") == "CLOSED"]
    cum_pnl = sum(float(r.get("realized_pnl_usd") or 0) for r in closed_rows)
    print(
        f"\n[主自動結算帳本 docs/live_signals.csv] 持倉中: {open_cnt} 筆 | 已結算: {len(closed_rows)} 筆 | 累計淨損益: ${cum_pnl:+.2f}"
    )
    print("=" * 116 + "\n")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    now_utc = datetime.now(tz=UTC_TZ)
    session = create_http_session()
    okx = OKXClient(session)
    binance = qx.BinanceSpotClient(session)

    # 1. Fetch 3-Year Wall Street Macro Data (strict shift(1)) + FRED/BTC Spatiotemporal Big-Fish Radar + VIX + Calendar
    macro_snap = fetch_macro_data(now_utc)
    vix_snap = qx.fetch_vix_snapshot(now_utc)
    blackout = fetch_economic_calendar(session, now_utc)
    radar_snap = qx.fetch_spatiotemporal_radar(
        now_utc=now_utc,
        macro_daily_df=macro_snap.daily_df,
        session=session,
        okx_base_urls=OKX_BASE_URLS,
        calendar_items=blackout.calendar_items,
    )
    gold_radar_snap = qx.fetch_gold_macro_radar(
        now_utc=now_utc,
        macro_daily_df=macro_snap.daily_df,
        calendar_items=blackout.calendar_items,
        spatiotemporal_daily_df=radar_snap.daily_df,
    )
    set_spatiotemporal_gear_map(radar_snap)
    set_gold_macro_radar_map(gold_radar_snap)
    coin_catalysts: Optional[qx.CoinCatalystRadarSnapshot] = None
    try:
        coin_catalysts = qx.fetch_coin_catalysts_radar(session=None, now_utc=now_utc)
    except Exception as exc:
        logger.warning("Coin Catalyst Radar skipped: %s", exc)

    # Map next upcoming stock earnings date string per bStock symbol for card display
    next_earn_by_bstock: Dict[str, str] = {}
    for ci in blackout.calendar_items:
        if ci.category == "earnings" and ci.event_utc >= now_utc and ci.related_symbol not in next_earn_by_bstock:
            next_earn_by_bstock[ci.related_symbol] = ci.date_tw_str

    # 3. Parallel Fetch OKX Main Assets (with local incremental 4H cache)
    asset_frames: Dict[str, pd.DataFrame] = {}
    asset_signals: Dict[str, np.ndarray] = {}
    resolved_ids: Dict[str, str] = {}
    live_fundings: Dict[str, Optional[float]] = {}
    live_ois: Dict[str, Optional[float]] = {}
    active_bars: Dict[str, Optional[Dict[str, Any]]] = {}
    asset_decimals: Dict[str, int] = {a.symbol: a.price_decimals for a in ASSETS}
    main_fees: Dict[str, float] = {a.symbol: a.fee_rate for a in ASSETS}

    def _pull_okx_asset(asset: AssetConfig) -> Tuple[str, str, pd.DataFrame, np.ndarray, Optional[float], Optional[float], Optional[Dict[str, Any]]]:
        s_local = create_http_session()
        c_local = OKXClient(s_local)
        inst_id = c_local.resolve_instrument(asset)
        t_bars = TARGET_4H_BARS_WATCH if asset.watch_only else TARGET_4H_BARS_ACTIVE
        df_4h = c_local.fetch_confirmed_4h_candles(inst_id, target_bars=t_bars)
        df_4h = compute_indicators_and_align_macro(df_4h, macro_snap)
        if asset.is_gold:
            df_4h = qx.apply_gold_comex_normalization(df_4h)
        sigs = compute_asset_signals(df_4h, asset, block_weekend=asset.is_gold)
        fr = c_local.fetch_funding_rate(inst_id)
        oi = c_local.fetch_open_interest_usd(inst_id)
        act_b = None if asset.watch_only else c_local.fetch_active_4h_candle(inst_id)
        return asset.symbol, inst_id, df_4h, sigs, fr, oi, act_b

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_pull_okx_asset, a): a for a in ASSETS}
        for f in concurrent.futures.as_completed(futs):
            sym, inst_id, df_4h, sigs, fr, oi, act_b = f.result()
            resolved_ids[sym] = inst_id
            asset_frames[sym] = df_4h
            asset_signals[sym] = sigs
            live_fundings[sym] = fr
            live_ois[sym] = oi
            active_bars[sym] = act_b
            logger.info(
                "  %s [%s]: %d confirmed 4H bars (%s -> %s) | funding=%s | OI=%s",
                sym, inst_id, len(df_4h),
                df_4h["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
                df_4h["close_time_utc"].iloc[-1].strftime("%Y-%m-%d"),
                f"{fr*100:+.4f}%" if fr is not None else "N/A",
                fmt_oi_usd(oi),
            )

    qx.sync_gold_radar_live_ema100_gear(gold_radar_snap, asset_frames.get("GOLD"))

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

    # 5. Reconcile Existing OPEN Ledger Positions (with P0-2 paginated funding history back to earliest entry_ts_ms)
    ledger_rows = load_ledger(CSV_PATH)
    sq_ledger_rows = load_ledger(SQUEEZE_CSV_PATH)
    main_funding_hist: Dict[str, List[Tuple[int, float]]] = {}
    earliest_entry_by_sym: Dict[str, int] = {}
    for r in (ledger_rows + sq_ledger_rows):
        if r.get("status") == "OPEN" and r.get("symbol") in resolved_ids and r.get("entry_ts_ms"):
            sym_o = r["symbol"]
            ets = int(float(r["entry_ts_ms"]))
            if sym_o not in earliest_entry_by_sym or ets < earliest_entry_by_sym[sym_o]:
                earliest_entry_by_sym[sym_o] = ets
    for sym_open, min_ts in earliest_entry_by_sym.items():
        main_funding_hist[sym_open] = okx.fetch_recent_funding_history(
            resolved_ids[sym_open], limit=100, min_ts_ms=min_ts
        )

    ledger_rows, newly_closed = reconcile_open_positions(
        ledger_rows, asset_frames, asset_decimals, now_utc,
        active_bars=active_bars, funding_histories=main_funding_hist, asset_fees=main_fees,
        blackout=blackout,
    )

    current_live_equity = _conservative_sizing_equity(ledger_rows, asset_frames)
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
            vix_snap=vix_snap,
        )
        signals.append(sig)

    apply_live_portfolio_risk_guards(
        signals, ledger_rows, current_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )
    dp_ledger_rows_pre = load_ledger(DEEP_PB_CSV_PATH)
    apply_cross_sleeve_conflict_guard(signals, dp_ledger_rows_pre)

    # 7. Append New Confirmed Entries & Save Permanent Settlement Ledger (UTC+8)
    ledger_rows, newly_opened = append_new_ledger_signals(ledger_rows, signals, now_utc, CSV_PATH)
    main_open_dir = {(r["symbol"], r["direction"]) for r in ledger_rows if r.get("status") == "OPEN"}

    # 7B. Parallel Multi-Strategy Arena: VolSqueeze Shadow Sleeve (docs/squeeze_signals.csv)
    squeeze_signals_map: Dict[str, np.ndarray] = {}
    squeeze_state_map: Dict[str, Dict[str, Any]] = {}
    squeeze_backtests: Dict[str, AssetBacktestPair] = {}
    for sq_asset in SQUEEZE_ASSETS:
        df_sq = asset_frames[sq_asset.symbol]
        sq_sigs = compute_asset_signals(df_sq, sq_asset, block_weekend=sq_asset.is_gold)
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
        active_bars=active_bars, funding_histories=main_funding_hist, asset_fees=main_fees,
        blackout=blackout,
    )
    sq_live_equity = _conservative_sizing_equity(sq_ledger_rows, asset_frames)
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
            vix_snap=vix_snap,
        )
        squeeze_live_signals.append(sq_sig)

    apply_live_portfolio_risk_guards(
        squeeze_live_signals, sq_ledger_rows, sq_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )

    for s in squeeze_live_signals:
        if s.action in ("LONG", "SHORT") and (s.symbol, s.action) in main_open_dir:
            s.reason = f"{s.reason} | OVERLAP_WITH_MAIN(實盤勿重複加碼)"
    sq_ledger_rows, sq_newly_opened = append_new_ledger_signals(
        sq_ledger_rows, squeeze_live_signals, now_utc, SQUEEZE_CSV_PATH, id_prefix="SQ"
    )

    # 7B-2. Parallel Deep Pullback (Swing High/Low) Shadow Sleeve (docs/deep_pullback_signals.csv)
    dp_ledger_rows = load_ledger(DEEP_PB_CSV_PATH)
    dp_signals_map: Dict[str, np.ndarray] = {}
    dp_backtests: Dict[str, AssetBacktestPair] = {}
    for dp_asset in DEEP_PB_ASSETS:
        df_dp = asset_frames[dp_asset.symbol]
        dp_sigs = compute_asset_signals(df_dp, dp_asset, block_weekend=dp_asset.is_gold)
        dp_signals_map[dp_asset.symbol] = dp_sigs
        tot_dp = len(df_dp)
        spl_dp = WARMUP_BARS + int((tot_dp - WARMUP_BARS) * IS_RATIO)
        dp_is_m = run_single_asset_segment(df_dp, dp_sigs, dp_asset, WARMUP_BARS, spl_dp, f"{dp_asset.symbol} DP IS")
        dp_oos_m = run_single_asset_segment(df_dp, dp_sigs, dp_asset, spl_dp, tot_dp, f"{dp_asset.symbol} DP OOS")
        dp_backtests[dp_asset.symbol] = AssetBacktestPair(
            symbol=dp_asset.symbol,
            inst_id=resolved_ids[dp_asset.symbol],
            strategy_label=dp_asset.strategy_label,
            total_bars=tot_dp,
            start_str=df_dp["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=tot_dp < TARGET_4H_BARS_ACTIVE,
            is_metrics=dp_is_m,
            oos_metrics=dp_oos_m,
        )

    dp_ledger_rows, dp_newly_closed = reconcile_open_positions(
        dp_ledger_rows, asset_frames, asset_decimals, now_utc,
        active_bars=active_bars, funding_histories=main_funding_hist, asset_fees=main_fees,
        blackout=blackout,
    )
    dp_live_equity = _conservative_sizing_equity(dp_ledger_rows, asset_frames)
    dp_open_by_sym = {r["symbol"]: r for r in dp_ledger_rows if r.get("status") == "OPEN"}
    dp_last_closed_by_sym: Dict[str, datetime] = {}
    for r in dp_ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = dp_last_closed_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    dp_last_closed_by_sym[sym] = ex_dt

    dp_live_signals: List[LiveSignal] = []
    for dp_asset in DEEP_PB_ASSETS:
        dp_sig = build_live_signal(
            df=asset_frames[dp_asset.symbol],
            signals_arr=dp_signals_map[dp_asset.symbol],
            asset=dp_asset,
            resolved_inst_id=resolved_ids[dp_asset.symbol],
            live_funding=live_fundings[dp_asset.symbol],
            oi_usd=live_ois[dp_asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=dp_open_by_sym.get(dp_asset.symbol),
            current_live_equity=dp_live_equity,
            last_closed_exit_utc=dp_last_closed_by_sym.get(dp_asset.symbol),
            backtest_pair=dp_backtests.get(dp_asset.symbol),
            now_utc=now_utc,
            active_bar=active_bars.get(dp_asset.symbol),
            vix_snap=vix_snap,
        )
        dp_live_signals.append(dp_sig)

    apply_live_portfolio_risk_guards(
        dp_live_signals, dp_ledger_rows, dp_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )
    for s in dp_live_signals:
        if s.action in ("LONG", "SHORT") and (s.symbol, s.action) in main_open_dir:
            s.reason = f"{s.reason} | OVERLAP_WITH_MAIN(實盤勿重複加碼)"
    dp_ledger_rows, dp_newly_opened = append_new_ledger_signals(
        dp_ledger_rows, dp_live_signals, now_utc, DEEP_PB_CSV_PATH, id_prefix="DP"
    )

    # 7B-3. Parallel Pure-Lagging Baseline Sleeve (old Plan A kept in docs/lead_inflect_signals.csv — Plan P)
    li_ledger_rows = load_ledger(LEAD_INFLECT_CSV_PATH)
    li_signals_map: Dict[str, np.ndarray] = {}
    li_backtests: Dict[str, AssetBacktestPair] = {}
    for li_asset in LEAD_INFLECT_ASSETS:
        df_li = asset_frames[li_asset.symbol]
        li_sigs = compute_asset_signals(df_li, li_asset, block_weekend=li_asset.is_gold)
        li_signals_map[li_asset.symbol] = li_sigs
        tot_li = len(df_li)
        spl_li = WARMUP_BARS + int((tot_li - WARMUP_BARS) * IS_RATIO)
        li_is_m = run_single_asset_segment(df_li, li_sigs, li_asset, WARMUP_BARS, spl_li, f"{li_asset.symbol} LI IS")
        li_oos_m = run_single_asset_segment(df_li, li_sigs, li_asset, spl_li, tot_li, f"{li_asset.symbol} LI OOS")
        li_backtests[li_asset.symbol] = AssetBacktestPair(
            symbol=li_asset.symbol,
            inst_id=resolved_ids[li_asset.symbol],
            strategy_label=li_asset.strategy_label,
            total_bars=tot_li,
            start_str=df_li["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=tot_li < TARGET_4H_BARS_ACTIVE,
            is_metrics=li_is_m,
            oos_metrics=li_oos_m,
        )

    li_ledger_rows, _ = reconcile_open_positions(
        li_ledger_rows, asset_frames, asset_decimals, now_utc,
        active_bars=active_bars, funding_histories=main_funding_hist, asset_fees=main_fees,
        blackout=blackout,
    )
    li_live_equity = _conservative_sizing_equity(li_ledger_rows, asset_frames)
    li_open_by_sym = {r["symbol"]: r for r in li_ledger_rows if r.get("status") == "OPEN"}
    li_last_closed_by_sym: Dict[str, datetime] = {}
    for r in li_ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = li_last_closed_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    li_last_closed_by_sym[sym] = ex_dt

    li_live_signals: List[LiveSignal] = []
    for li_asset in LEAD_INFLECT_ASSETS:
        li_sig = build_live_signal(
            df=asset_frames[li_asset.symbol],
            signals_arr=li_signals_map[li_asset.symbol],
            asset=li_asset,
            resolved_inst_id=resolved_ids[li_asset.symbol],
            live_funding=live_fundings[li_asset.symbol],
            oi_usd=live_ois[li_asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=li_open_by_sym.get(li_asset.symbol),
            current_live_equity=li_live_equity,
            last_closed_exit_utc=li_last_closed_by_sym.get(li_asset.symbol),
            backtest_pair=li_backtests.get(li_asset.symbol),
            now_utc=now_utc,
            active_bar=active_bars.get(li_asset.symbol),
            vix_snap=vix_snap,
        )
        li_live_signals.append(li_sig)

    apply_live_portfolio_risk_guards(
        li_live_signals, li_ledger_rows, li_live_equity, max_same_dir=3, max_leverage=MAX_LEVERAGE
    )
    for s in li_live_signals:
        if s.action in ("LONG", "SHORT") and (s.symbol, s.action) in main_open_dir:
            s.reason = f"{s.reason} | OVERLAP_WITH_MAIN(實盤勿重複加碼)"
    li_ledger_rows, _ = append_new_ledger_signals(
        li_ledger_rows, li_live_signals, now_utc, LEAD_INFLECT_CSV_PATH, id_prefix="LI"
    )

    # 7C. Parallel Expansion 8-Coin Sleeve (concurrent OKX fetch + incremental cache)
    exp_frames: Dict[str, pd.DataFrame] = {}
    exp_signals_map: Dict[str, np.ndarray] = {}
    exp_resolved_ids: Dict[str, str] = {}
    exp_fundings: Dict[str, Optional[float]] = {}
    exp_ois: Dict[str, Optional[float]] = {}
    exp_active_bars: Dict[str, Optional[Dict[str, Any]]] = {}
    exp_decimals: Dict[str, int] = {a.symbol: a.price_decimals for a in EXPANSION_ASSETS}
    exp_fees: Dict[str, float] = {a.symbol: a.fee_rate for a in EXPANSION_ASSETS}
    exp_state_map: Dict[str, Dict[str, Any]] = {}
    exp_backtests: Dict[str, AssetBacktestPair] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs_e = {pool.submit(_pull_okx_asset, ea): ea for ea in EXPANSION_ASSETS}
        for f in concurrent.futures.as_completed(futs_e):
            sym, inst_id, df_exp, sigs_exp, fr_exp, oi_exp, act_exp = f.result()
            exp_resolved_ids[sym] = inst_id
            exp_frames[sym] = df_exp
            exp_signals_map[sym] = sigs_exp
            exp_fundings[sym] = fr_exp
            exp_ois[sym] = oi_exp
            exp_active_bars[sym] = act_exp

    for exp_asset in EXPANSION_ASSETS:
        df_exp = exp_frames[exp_asset.symbol]
        sigs_exp = exp_signals_map[exp_asset.symbol]
        inst_id = exp_resolved_ids[exp_asset.symbol]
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
            "ema50_above_ema100": (ema50_v > ema100_v) if (ema50_v is not None and ema100_v is not None) else None,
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

    exp_ledger_rows = load_ledger(EXPANSION_CSV_PATH)
    exp_funding_hist: Dict[str, List[Tuple[int, float]]] = {}
    exp_earliest_by_sym: Dict[str, int] = {}
    for r in exp_ledger_rows:
        if r.get("status") == "OPEN" and r.get("symbol") in exp_resolved_ids and r.get("entry_ts_ms"):
            so = r["symbol"]
            ets = int(float(r["entry_ts_ms"]))
            if so not in exp_earliest_by_sym or ets < exp_earliest_by_sym[so]:
                exp_earliest_by_sym[so] = ets
    for sym_open, min_ts in exp_earliest_by_sym.items():
        exp_funding_hist[sym_open] = okx.fetch_recent_funding_history(
            exp_resolved_ids[sym_open], limit=100, min_ts_ms=min_ts
        )

    exp_ledger_rows, exp_newly_closed = reconcile_open_positions(
        exp_ledger_rows, exp_frames, exp_decimals, now_utc,
        active_bars=exp_active_bars, funding_histories=exp_funding_hist, asset_fees=exp_fees,
        blackout=blackout,
    )
    exp_live_equity = _conservative_sizing_equity(exp_ledger_rows, exp_frames)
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
            vix_snap=vix_snap,
        )
        expansion_live_signals.append(exp_sig)

    apply_live_portfolio_risk_guards(
        expansion_live_signals,
        exp_ledger_rows,
        exp_live_equity,
        max_same_dir=MAX_SAME_DIR_POSITIONS,
        max_leverage=MAX_LEVERAGE,
    )

    for s in expansion_live_signals:
        if s.action in ("LONG", "SHORT") and (s.symbol, s.action) in main_open_dir:
            s.reason = f"{s.reason} | OVERLAP_WITH_MAIN(實盤勿重複加碼)"
    exp_ledger_rows, exp_newly_opened = append_new_ledger_signals(
        exp_ledger_rows, expansion_live_signals, now_utc, EXPANSION_CSV_PATH, id_prefix="EXP"
    )

    # 7D. Parallel Binance Spot Tokenized US Equities Sleeve (`BSTOCKS_ASSETS` -> `docs/bstocks_signals.csv`)
    # Pre-warm 24h ticker cache once before parallel kline fetching
    binance.fetch_24h_quote_volume_and_spread("NVDABUSDT")

    bs_frames: Dict[str, pd.DataFrame] = {}
    bs_signals_map: Dict[str, np.ndarray] = {}
    bs_resolved_ids: Dict[str, str] = {}
    bs_vol24s: Dict[str, Optional[float]] = {}
    bs_spreads: Dict[str, Optional[float]] = {}
    bs_active_bars: Dict[str, Optional[Dict[str, Any]]] = {}
    bs_decimals: Dict[str, int] = {a.symbol: a.price_decimals for a in BSTOCKS_ASSETS}
    bs_fees: Dict[str, float] = {a.symbol: a.fee_rate for a in BSTOCKS_ASSETS}
    bs_state_map: Dict[str, Dict[str, Any]] = {}
    bs_backtests: Dict[str, AssetBacktestPair] = {}

    def _pull_bstock_asset(b_asset: AssetConfig) -> Tuple[str, str, pd.DataFrame, np.ndarray, Optional[float], Optional[float], Optional[Dict[str, Any]]]:
        s_loc = create_http_session()
        b_loc = qx.BinanceSpotClient(s_loc)
        b_loc._ticker_24h_cache = binance._ticker_24h_cache
        inst_id = b_loc.resolve_instrument(b_asset.candidate_inst_ids, b_asset.symbol)
        df_b = b_loc.fetch_confirmed_4h_candles(inst_id, target_bars=2000)
        df_b = compute_indicators_and_align_macro(df_b, macro_snap)
        df_b = qx.apply_bstock_weekday_normalization(df_b)
        sigs_b = compute_asset_signals(df_b, b_asset, long_only=True, block_weekend=True)
        qv, sp = b_loc.fetch_24h_quote_volume_and_spread(inst_id)
        act_b = b_loc.fetch_active_4h_candle(inst_id)
        return b_asset.symbol, inst_id, df_b, sigs_b, qv, sp, act_b

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs_b = {pool.submit(_pull_bstock_asset, ba): ba for ba in BSTOCKS_ASSETS}
        for f in concurrent.futures.as_completed(futs_b):
            sym, inst_id, df_b, sigs_b, qv, sp, act_b = f.result()
            bs_resolved_ids[sym] = inst_id
            bs_frames[sym] = df_b
            bs_signals_map[sym] = sigs_b
            bs_vol24s[sym] = qv
            bs_spreads[sym] = sp
            bs_active_bars[sym] = act_b

    for bs_asset in BSTOCKS_ASSETS:
        df_b = bs_frames[bs_asset.symbol]
        sigs_b = bs_signals_map[bs_asset.symbol]
        inst_id = bs_resolved_ids[bs_asset.symbol]
        lat_b = df_b.iloc[-1]
        bw_val = float(lat_b["bb_width"]) if not pd.isna(lat_b["bb_width"]) else None
        q25_val = float(lat_b["bb_width_q25_prev"]) if not pd.isna(lat_b["bb_width_q25_prev"]) else None
        ema21_v = float(lat_b["ema21"]) if not pd.isna(lat_b["ema21"]) else None
        ema50_v = float(lat_b["ema50"]) if not pd.isna(lat_b["ema50"]) else None
        ema100_v = float(lat_b["ema100"]) if not pd.isna(lat_b["ema100"]) else None
        close_v = float(lat_b["close"]) if not pd.isna(lat_b["close"]) else None
        dc_h_v = float(lat_b["dc_high20"]) if not pd.isna(lat_b["dc_high20"]) else None
        bs_state_map[bs_asset.symbol] = {
            "bb_width_pct": bw_val * 100.0 if bw_val is not None else None,
            "bb_q25_pct": q25_val * 100.0 if q25_val is not None else None,
            "is_squeezed": bool(bw_val is not None and q25_val is not None and bw_val <= q25_val),
            "ema_bull": (ema21_v > ema50_v) if (ema21_v is not None and ema50_v is not None) else None,
            "close_above_ema100": (close_v > ema100_v) if (close_v is not None and ema100_v is not None) else None,
            "dc_high20": dc_h_v,
        }
        tot_b = len(df_b)
        spl_b = WARMUP_BARS + int((tot_b - WARMUP_BARS) * IS_RATIO)
        bs_is_m = run_single_asset_segment(df_b, sigs_b, bs_asset, WARMUP_BARS, spl_b, f"{bs_asset.symbol} IS")
        bs_oos_m = run_single_asset_segment(df_b, sigs_b, bs_asset, spl_b, tot_b, f"{bs_asset.symbol} OOS")
        bs_backtests[bs_asset.symbol] = AssetBacktestPair(
            symbol=bs_asset.symbol,
            inst_id=inst_id,
            strategy_label=bs_asset.strategy_label,
            total_bars=tot_b,
            start_str=df_b["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            short_listing=tot_b < TARGET_4H_BARS_ACTIVE,
            is_metrics=bs_is_m,
            oos_metrics=bs_oos_m,
        )
        logger.info(
            "  [bStocks] %s [%s]: %d bars (%s -> %s) | 24hVol=%s | spread=%sbps",
            bs_asset.symbol, inst_id, tot_b,
            df_b["open_time_utc"].iloc[0].strftime("%Y-%m-%d"),
            df_b["close_time_utc"].iloc[-1].strftime("%Y-%m-%d"),
            fmt_oi_usd(bs_vol24s[bs_asset.symbol]),
            f"{bs_spreads[bs_asset.symbol]:.1f}" if bs_spreads[bs_asset.symbol] is not None else "N/A",
        )

    bs_ledger_rows = load_ledger(BSTOCKS_CSV_PATH)
    bs_ledger_rows, bs_newly_closed = reconcile_open_positions(
        bs_ledger_rows, bs_frames, bs_decimals, now_utc,
        active_bars=bs_active_bars, funding_histories=None, asset_fees=bs_fees,
        blackout=blackout,
    )
    bs_live_equity = _conservative_sizing_equity(bs_ledger_rows, bs_frames)
    bs_open_by_sym = {r["symbol"]: r for r in bs_ledger_rows if r.get("status") == "OPEN"}
    bs_last_closed_by_sym: Dict[str, datetime] = {}
    for r in bs_ledger_rows:
        if r.get("status") == "CLOSED":
            ex_dt = parse_tw_to_utc(r.get("exit_time_tw", ""))
            sym = r.get("symbol", "")
            if ex_dt is not None and sym:
                prev_dt = bs_last_closed_by_sym.get(sym)
                if prev_dt is None or ex_dt > prev_dt:
                    bs_last_closed_by_sym[sym] = ex_dt

    bstocks_live_signals: List[LiveSignal] = []
    for bs_asset in BSTOCKS_ASSETS:
        # Use raw bidirectional signals array for live display so short triggers explain SPOT_LONG_ONLY_NO_SHORT cleanly
        raw_bs_sigs = compute_asset_signals(bs_frames[bs_asset.symbol], bs_asset, long_only=False, block_weekend=True)
        bs_sig = build_live_signal(
            df=bs_frames[bs_asset.symbol],
            signals_arr=raw_bs_sigs,
            asset=bs_asset,
            resolved_inst_id=bs_resolved_ids[bs_asset.symbol],
            live_funding=None,
            oi_usd=bs_vol24s[bs_asset.symbol],
            macro_snap=macro_snap,
            blackout=blackout,
            open_ledger_row=bs_open_by_sym.get(bs_asset.symbol),
            current_live_equity=bs_live_equity,
            last_closed_exit_utc=bs_last_closed_by_sym.get(bs_asset.symbol),
            backtest_pair=bs_backtests.get(bs_asset.symbol),
            now_utc=now_utc,
            active_bar=bs_active_bars.get(bs_asset.symbol),
            vix_snap=vix_snap,
            spread_bps=bs_spreads[bs_asset.symbol],
            next_earnings_str=next_earn_by_bstock.get(bs_asset.symbol, ""),
        )
        bstocks_live_signals.append(bs_sig)

    # Enforce 1.0x total cash cap across the Binance Spot bStocks sleeve (no margin leverage!)
    apply_live_portfolio_risk_guards(
        bstocks_live_signals,
        bs_ledger_rows,
        bs_live_equity,
        max_same_dir=4,
        max_leverage=qx.SPOT_MAX_LEVERAGE,
    )

    bs_ledger_rows, bs_newly_opened = append_new_ledger_signals(
        bs_ledger_rows, bstocks_live_signals, now_utc, BSTOCKS_CSV_PATH, id_prefix="BS"
    )

    # 7E. Multi-Strategy & Cross-Market Arena Portfolios (A ~ P)
    trend_cfg_by_sym = {a.symbol: a for a in active_assets}
    sq_cfg_by_sym = {a.symbol: a for a in SQUEEZE_ASSETS}
    dp_cfg_by_sym = {a.symbol: a for a in DEEP_PB_ASSETS}
    li_cfg_by_sym = {a.symbol: a for a in LEAD_INFLECT_ASSETS}
    exp_cfg_by_sym = {a.symbol: a for a in EXPANSION_ASSETS}
    bs_cfg_by_sym = {a.symbol: a for a in BSTOCKS_ASSETS}
    arena_frames: Dict[str, pd.DataFrame] = {**asset_frames, **exp_frames, **bs_frames}
    latest_prices_all: Dict[str, float] = {
        sym: float(df_s["close"].iloc[-1])
        for sym, df_s in arena_frames.items()
        if df_s is not None and not df_s.empty
    }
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
                elif sleeve_tag == "DEEP_PB":
                    slot_specs.append((f"{sym}_DeepPB", dp_cfg_by_sym[sym], dp_signals_map[sym]))
                elif sleeve_tag == "LEAD_INFLECT":
                    slot_specs.append((f"{sym}_LeadInflect", li_cfg_by_sym[sym], li_signals_map[sym]))
                elif sleeve_tag == "EXPANSION":
                    slot_specs.append((f"{sym}_Exp", exp_cfg_by_sym[sym], exp_signals_map[sym]))
                elif sleeve_tag == "BSTOCKS":
                    slot_specs.append((f"{sym}_Spot", bs_cfg_by_sym[sym], bs_signals_map[sym]))
                else:
                    raise ValueError(f"Unknown arena sleeve_tag: {sleeve_tag}")
            bt_is, bt_oos = run_arena_portfolio_backtest(
                arena_frames, slot_specs, risk_pct=float(pcfg["risk_pct"]), label_prefix=pcfg["code"]
            )
        arena_results.append({
            "cfg": pcfg,
            "bt_is": bt_is,
            "bt_oos": bt_oos,
            "live": compute_arena_live_stats(
                pcfg,
                ledger_rows,
                sq_ledger_rows,
                expansion_rows=exp_ledger_rows,
                bstocks_rows=bs_ledger_rows,
                latest_prices=latest_prices_all,
                deep_pb_rows=dp_ledger_rows,
                lead_inflect_rows=li_ledger_rows,
            ),
        })

    cross_risk_summary = compute_cross_ledger_risk_summary(
        [
            ("主帳本", ledger_rows),
            ("低波蓄力", sq_ledger_rows),
            ("深度回踩", dp_ledger_rows),
            ("領先拐點", li_ledger_rows),
            ("擴充8幣", exp_ledger_rows),
        ],
        base_risk_pct=RISK_PCT,
    )

    # 8. Generate Full-Chinese Interactive War Room Report (with Daily Calendar & Plain-Language Encyclopedia)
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
        bstocks_signals=bstocks_live_signals,
        bstocks_ledger_rows=bs_ledger_rows,
        bstocks_state_map=bs_state_map,
        bstocks_backtests=bs_backtests,
        deep_pb_signals=dp_live_signals,
        deep_pb_ledger_rows=dp_ledger_rows,
        vix_snap=vix_snap,
        radar_snap=radar_snap,
        gold_radar_snap=gold_radar_snap,
        asset_frames=asset_frames,
        exp_frames=exp_frames,
        coin_catalysts=coin_catalysts,
        cross_risk_summary=cross_risk_summary,
    )

    # 9. Discord Rich Embed & Optional Telegram Push (covering ALL 4 sleeves!)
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
        exp_newly_opened=exp_newly_opened,
        exp_newly_closed=exp_newly_closed,
        bstocks_signals=bstocks_live_signals,
        bs_newly_opened=bs_newly_opened,
        bs_newly_closed=bs_newly_closed,
        deep_pb_signals=dp_live_signals,
        dp_newly_opened=dp_newly_opened,
        dp_newly_closed=dp_newly_closed,
        vix_snap=vix_snap,
        radar_snap=radar_snap,
        gold_radar_snap=gold_radar_snap,
        coin_catalysts=coin_catalysts,
        cross_risk_summary=cross_risk_summary,
    )

    # 10. Print Terminal Acceptance Report
    print_terminal_summary(
        macro_snap, blackout, signals, asset_backtests, portfolio_is, portfolio_oos, ledger_rows,
        bstocks_signals=bstocks_live_signals, vix_snap=vix_snap, gold_radar_snap=gold_radar_snap,
    )
    print("\n[🏆 多策略跨市場平行賽場 (A ~ P 共 14 套方案) 2年盲測 vs 實盤成績]")
    for item in arena_results:
        c = item["cfg"]
        o = item["bt_oos"]
        lv = item["live"]
        print(
            f"  {c['name']:<24} ({c['risk_pct']*100:.1f}%) | "
            f"盲測獲利因子={fmt_pf(o.profit_factor)} 報酬={o.total_return_pct:>+6.1f}% 回撤={o.max_drawdown_pct:>6.1f}% | "
            f"實盤已結算={lv['closed_trades']} 淨損益=${lv['realized_pnl_usd']:+.2f} 浮盈虧=${lv['open_upnl_usd']:+.2f} 持倉={lv['open_count']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
