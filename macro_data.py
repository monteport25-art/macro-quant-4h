"""Unified macro data, FRED reliability, Fed Speak, CME FedWatch & causal cycle engine.

Replaces the macro/radar/forecast portions of legacy `quant_extras.py` with:
  - Explicit `fred_degraded` fail-safe (zero fabricated DGS2=DGS10 or 4.00% fallbacks)
  - Optional `FRED_API_KEY` official API support + backoff + rate-limit-friendly pooling
  - Trading-day rolling windows computed BEFORE calendar reindexing
  - Binance Spot BTC 1D reuse (exact UTC parity with `btc_box_engine.py`)
  - Negation-aware, non-double-counting Fed Speak scoring
  - FOMC-date-aligned CME FedWatch futures with cache TTL
  - Missing-month-safe (`.asfreq("MS")`) inflation pre-estimate using in-memory FRED cache
  - Single-pass `build_macro_context` & explicit `persist_macro_state` (pure renderers)
"""

from __future__ import annotations

import concurrent.futures
import html
import io
import json
import logging
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

logger = logging.getLogger("macro_quant")

TW_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc
NY_TZ_NAME = "America/New_York"

BASE_DIR = Path(__file__).resolve().parent
FRED_CACHE_DIR = BASE_DIR / ".cache" / "fred"

BINANCE_BASE_URLS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
]

FRED_SERIES_IDS: Tuple[str, ...] = (
    "DFF",           # Effective Federal Funds Rate (Daily)
    "DGS2",          # 2-Year Treasury Yield (Daily)
    "DGS10",         # 10-Year Treasury Yield (Daily)
    "DFII10",        # 10-Year TIPS Real Yield (Daily)
    "T10Y2Y",        # 10Y-2Y Curve Spread (Daily)
    "T5YIE",         # 5-Year Breakeven Inflation (Daily)
    "T10YIE",        # 10-Year Breakeven Inflation (Daily)
    "BAMLH0A0HYM2",  # ICE BofA US High Yield Credit Spread OAS (Daily)
    "DCOILWTICO",    # WTI Crude Oil Spot (Daily)
    "CPIAUCSL",      # Headline CPI Index (Monthly)
    "CPILFESL",      # Core CPI Index (Monthly)
    "PAYEMS",        # Nonfarm Payrolls Total Thousands (Monthly)
    "UNRATE",        # Unemployment Rate % (Monthly)
)
FRED_CRITICAL_SERIES = frozenset(("CPIAUCSL", "CPILFESL", "DFF", "DGS2", "DFII10", "BAMLH0A0HYM2"))

# Fallback FOMC decision UTC dates through 2027 (used when calendar list doesn't contain one)
FALLBACK_FOMC_DATES_UTC: Tuple[str, ...] = (
    "2027-01-27T19:00:00+00:00",
    "2027-03-17T18:00:00+00:00",
    "2027-04-28T18:00:00+00:00",
    "2027-06-09T18:00:00+00:00",
    "2027-07-28T18:00:00+00:00",
    "2027-09-15T18:00:00+00:00",
    "2027-10-27T18:00:00+00:00",
    "2027-12-08T19:00:00+00:00",
)

MACRO_HISTORY_MAX_BARS = 180
_MACRO_HISTORY_FIELDS = (
    "bias_score",
    "macro_score",
    "wti_oil",
    "real10",
    "dxy",
    "hy_oas",
    "vix",
    "fw_hike_prob",
    "fed_speak",
    "btc_pos120",
)


def fmt_tw(dt_utc: datetime) -> str:
    return dt_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


def parse_numeric_prefix(val_str: str) -> Optional[float]:
    """Extract numeric value with K/M/B scale normalization."""
    if not val_str:
        return None
    s = str(val_str).strip().replace(",", "").replace("$", "")
    m = re.search(r"([+\-]?\d+(?:\.\d+)?)\s*([KMBkmb])?", s)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    suf = (m.group(2) or "").upper()
    if suf == "K":
        num *= 1e3
    elif suf == "M":
        num *= 1e6
    elif suf == "B":
        num *= 1e9
    return num if math.isfinite(num) else None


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


def regime_zh_short(regime: str) -> str:
    if regime == "RISK_ON":
        return "風險開啟（偏多）"
    if regime == "RISK_OFF":
        return "避險防禦（偏空）"
    return "中性震盪（雙向）"


def explain_macro_component_zh(ticker: str, close_val: float, ma20_val: float, roc5_pct: float, score: float) -> Tuple[str, str]:
    """Return (one_line_status_zh, meta_guide_zh) for each Wall Street macro card."""
    if ticker == "NQ=F":
        st = "站上月線・科技股多頭領漲" if score > 0 else ("跌破均線・科技股承壓轉弱" if score < 0 else "均線附近拉鋸整理")
        gd = "那斯達克 100 期貨代表華爾街科技股風險偏好（權重 ±3 分）：站上 20/50 日均線時對 BTC/ETH 最友善。"
        return st, gd
    if ticker == "DX-Y.NYB":
        st = "美元走弱・資金流向風險資產" if score > 0 else ("美元強勢吸血・壓抑幣圈" if score < 0 else "美元橫盤中性")
        gd = "美元指數 (權重 ±2 分) 與加密貨幣反向：美元跌破 20 日均線代表流動性寬鬆（加分）；急升則抽乾資金（扣分）。"
        return st, gd
    if ticker == "^TNX":
        st = "殖利率回落・估值壓力減輕" if score > 0 else ("殖利率攀升・壓抑無息資產估值" if score < 0 else "殖利率持平震盪")
        gd = "美國 10 年期公債殖利率 (權重 ±2 分) 是全球定價之錨：下行有利風險資產；攀升創高則壓抑估值。"
        return st, gd
    if ticker == "CL=F":
        if score <= -1.0:
            st = "油價急漲過熱・輸入型通膨警戒"
        elif score < 0:
            st = "油價急跌・景氣需求放緩疑慮" if roc5_pct < -5 else "油價偏高・留意通膨黏性"
        else:
            st = "油價溫和偏低・通膨環境友善"
        gd = "西德州原油 (權重 -1～+1 分) 反映能源通膨：溫和回落有利降息（+1 分）；短線暴漲 >5% 或暴跌 >15% 皆會扣分。"
        return st, gd
    return ("觀察中", "")


def classify_wti_tone(wti_oil: float, oil_from_hi60: float, oil_from_lo60: float) -> Tuple[str, str, str, str]:
    """Single source of truth for WTI status across Top Macro tile and Causal Step 1.

    Returns (status_zh, badge_cls, text_cls, explanation_zh).
    """
    if wti_oil >= 80.0 and oil_from_hi60 <= -12.0:
        return (
            "高檔回落・仍偏高",
            "badge-amber",
            "amber-txt",
            f"WTI 已自 60 日高點回落 {oil_from_hi60:.1f}%，但絕對價格 ${wti_oil:.2f} 仍處 $80 上方偏高區，關注能否續跌緩解通膨。",
        )
    if wti_oil >= 85.0 or (oil_from_lo60 >= 15.0 and wti_oil >= 78.0):
        return (
            "源頭偏熱・通膨警戒",
            "badge-red",
            "neg",
            f"油價處 ${wti_oil:.2f} 高熱區（自 60 日低點 {oil_from_lo60:+.1f}%），預告未來 1~2 月 CPI 能源壓力偏高。",
        )
    if wti_oil <= 72.0:
        return (
            "油價溫和・舒緩通膨",
            "badge-green",
            "pos",
            f"WTI 處於 ${wti_oil:.2f} 溫和低位，有助壓低未來 1~2 月通膨預期。",
        )
    if oil_from_hi60 <= -12.0:
        return (
            "源頭明顯降溫",
            "badge-green",
            "pos",
            f"WTI 自 60 日高點跌 {oil_from_hi60:.1f}% 至 ${wti_oil:.2f}，能源通膨壓力顯著舒緩。",
        )
    return (
        "區間觀察・中性偏高",
        "badge-amber",
        "amber-txt",
        f"WTI ${wti_oil:.2f} 處中段拉鋸區，觀察突破 $85 轉熱或跌破 $72 降溫。",
    )


# ==============================================================================
# Minimal Binance Spot Client (data-api.binance.vision mirror failover)
# ==============================================================================

class BinanceSpotClient:
    """Minimal public market-data client for Binance Spot klines."""

    def __init__(self, session: requests.Session) -> None:
        self.session = session

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        last_err: Optional[Exception] = None
        for base in BINANCE_BASE_URLS:
            for attempt in range(1, 4):
                try:
                    resp = self.session.get(f"{base}{path}", params=params, timeout=15)
                    if resp.status_code in (451, 403):
                        break
                    if resp.status_code == 429:
                        time.sleep(0.8 * attempt)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except Exception as exc:
                    last_err = exc
                    time.sleep(0.4 * attempt)
        raise RuntimeError(f"Binance Spot API failed for {path} ({params}): {last_err}")


# ==============================================================================
# VIX Telemetry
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
    pos120: float = 0.5
    prev5_close: float = 0.0
    recent_vals: List[float] = field(default_factory=list)
    recent_dates: List[str] = field(default_factory=list)


def fetch_vix_snapshot(now_utc: datetime) -> Optional[VixSnapshot]:
    """Fetch CBOE Volatility Index (^VIX) strict NY-settled daily close for risk telemetry."""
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
        d_str = s.index[-1].strftime("%Y-%m-%d")

        if c_val >= 28.0:
            lvl, cls = "極度恐慌（劇烈拋售期）", "badge-red"
            guide = f"VIX 高達 {c_val:.1f}（≥28 恐慌紅線），市場波動劇烈，嚴守箱體與止損紀律、防插針。"
        elif c_val >= 22.0:
            lvl, cls = "波動升溫（謹慎控倉）", "badge-amber"
            guide = f"VIX 處於 {c_val:.1f}（22～28 警戒區），華爾街避險情緒升溫，留意假突破。"
        elif c_val >= 15.0:
            lvl, cls = "情緒正常（健康波動）", "badge-blue"
            guide = f"VIX 處於 {c_val:.1f}（15～22 常態區），風險資產波動結構健康。"
        else:
            lvl, cls = "極低恐慌（多頭順風）", "badge-green"
            guide = f"VIX 低於 15（目前 {c_val:.1f}），華爾街風險偏好穩定。"

        return VixSnapshot(
            date_str=d_str,
            close=c_val,
            ma20=ma20,
            roc5_pct=roc5,
            level_zh=lvl,
            badge_cls=cls,
            plain_guide=guide,
            pos120=vix_pos120,
            prev5_close=prev5_val,
            recent_vals=[round(float(v), 2) for v in s7.values],
            recent_dates=[d.strftime("%m/%d") for d in s7.index],
        )
    except Exception as exc:
        logger.warning("VIX telemetry fetch skipped: %s", exc)
        return None


# ==============================================================================
# Fed Speak Radar (Negation-Aware, Non-Double-Counting)
# ==============================================================================

@dataclass
class FedSpeakItem:
    published_utc: datetime
    published_tw_str: str
    speaker: str
    title: str
    source: str
    url: str
    tone_score: float
    tone_label_zh: str
    tone_cls: str


@dataclass
class FedSpeakSnapshot:
    stance_score: float
    stance_code: str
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

# Multi-word negation / modifier overrides evaluated FIRST (matched spans are masked)
_FED_OVERRIDE_PATTERNS: List[Tuple[re.Pattern[str], float]] = [
    # Dovish overrides (negated or ending tightening / hikes)
    (re.compile(r"\b(?:end|ends|ending|stop|stops|finish|pause|pauses|pausing|halt|halts|slow|slows|done\s+with)\s+(?:\w+\s+){0,2}(?:tighten(?:ing)?|rate\s+hikes?|hikes?)\b", re.I), -1.5),
    (re.compile(r"\b(?:rules?\s+out|ruled\s+out|unlikely\s+to|no\s+need\s+(?:for|to)|off\s+the\s+table)\s+(?:\w+\s+){0,2}(?:rate\s+hikes?|hikes?|tighten(?:ing)?|raising\s+rates?)\b", re.I), -1.5),
    # Hawkish overrides (delaying / ruling out cuts / easing)
    (re.compile(r"\b(?:delay|delays|delayed|postpone|postpones|push\s+back|pushed\s+back|no\s+rush\s+to|rules?\s+out|ruled\s+out|unlikely\s+to|skip|skips)\s+(?:\w+\s+){0,2}(?:rate\s+cuts?|cuts?|easing|cut\s+rates?)\b", re.I), 1.4),
    (re.compile(r"\bhawkish\s+dot\s+plot\b", re.I), 1.5),
    (re.compile(r"\bdovish\s+dot\s+plot\b", re.I), -1.5),
]

_FED_TERM_PATTERNS: List[Tuple[re.Pattern[str], float]] = [
    # Hawkish
    (re.compile(r"\bhawkish\b", re.I), 1.8),
    (re.compile(r"\brate\s+hikes?\b|\braises?\s+(?:interest\s+)?rates?\b|\bfurther\s+hikes?\b|\bmore\s+hikes?\b", re.I), 1.8),
    (re.compile(r"\bhigher\s+for\s+longer\b", re.I), 1.6),
    (re.compile(r"\b(?:combat|fight)\s+inflation\b|\binflation\s+(?:remains\s+)?(?:elevated|persistent|sticky|hot)\b|\bsticky\s+inflation\b|\bupside\s+inflation\b", re.I), 1.4),
    (re.compile(r"\btighten(?:ing|s|ed)?\b", re.I), 1.2),
    (re.compile(r"\brestrictive\b", re.I), 1.0),
    # Dovish
    (re.compile(r"\bdovish\b", re.I), -1.8),
    (re.compile(r"\brate\s+cuts?\b|\bcuts?\s+interest\s+rates?\b|\blower(?:s|ing)?\s+(?:interest\s+)?rates?\b", re.I), -1.6),
    (re.compile(r"\beasing\b|\baccommodative\b", re.I), -1.2),
    (re.compile(r"\bdisinflation\b|\bcooling\s+inflation\b|\binflation\s+cooling\b|\blabor\s+market\s+cooling\b", re.I), -1.2),
    (re.compile(r"\bslowing\s+growth\b|\brecession\s+risk\b", re.I), -1.1),
]


def _tag_fed_headline_zh(title: str) -> str:
    low = title.lower()
    tags: List[str] = []
    if re.search(r"\b(raise|rate hike)\b", low):
        tags.append("升息")
    elif re.search(r"\b(rate cut|lower rate)\b", low):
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
    if re.search(r"\b202[5-9]\b", low) or any(k in low for k in ("headed", "path", "outlook")):
        tags.append("利率路徑")
    if not tags:
        tags.append("官員談話")
    return "·".join(tags[:2])


def _score_fed_headline(title: str, desc: str = "") -> Tuple[float, str, str, str]:
    blob = f"{title} {desc}".lower()
    masked = blob
    score = 0.0

    # 1) Apply negation / override multi-word patterns and consume matched spans
    for pat, w in _FED_OVERRIDE_PATTERNS:
        if pat.search(masked):
            score += w
            masked = pat.sub(" ", masked)

    # 2) Apply word-boundary single-weight term patterns (no double-counting tighten/tightening)
    for pat, w in _FED_TERM_PATTERNS:
        if pat.search(masked):
            score += w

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
    cache_path = FRED_CACHE_DIR / "fed_speak_cache.json"
    owns_sess = session is None
    sess = requests.Session() if owns_sess else session
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MacroQuantBot/3.0)"}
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
    try:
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
                        pub_dt = pub_dt.replace(tzinfo=UTC_TZ) if pub_dt.tzinfo is None else pub_dt.astimezone(UTC_TZ)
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
    finally:
        if owns_sess:
            sess.close()

    fetched_source = "live"
    live_scored = sum(1 for e in raw_entries if abs(_score_fed_headline(e["title"], e.get("desc", ""))[0]) >= 0.4)
    if raw_entries and live_scored > 0:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"fetched_at": now_utc.isoformat(), "entries": raw_entries}, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            logger.debug("Fed speak cache write skipped: %s", exc)
    elif cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached_entries = cached.get("entries", []) or []
            cached_scored = sum(1 for e in cached_entries if abs(_score_fed_headline(e["title"], e.get("desc", ""))[0]) >= 0.4)
            cache_fresh = True
            if cached.get("fetched_at"):
                c_dt = datetime.fromisoformat(str(cached["fetched_at"])).astimezone(UTC_TZ)
                cache_fresh = ((now_utc - c_dt).total_seconds() / 3600.0) <= 36.0
            if cached_entries and cached_scored > 0 and (cache_fresh or not raw_entries):
                raw_entries = cached_entries
                fetched_source = "cache_fallback"
            elif not raw_entries and cached_entries:
                raw_entries = cached_entries
                fetched_source = "cache"
        except Exception as exc:
            logger.debug("Fed speak cache read skipped: %s", exc)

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
        items.append(FedSpeakItem(
            published_utc=pub_dt,
            published_tw_str=pub_dt.astimezone(TW_TZ).strftime("%m-%d %H:%M"),
            speaker=speaker,
            title=entry["title"],
            source=entry["source"],
            url=entry["url"],
            tone_score=t_score,
            tone_label_zh=tone_lbl,
            tone_cls=tone_cls,
        ))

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
        summary_zh = "近 7 日無新增聯準會官員談話或政策聲明。"

    logger.info("Fed Speak Radar (%s): %s (score=%+.2f | hawk=%d dove=%d | 48h=%d)", fetched_source, stance_code, stance_score, hawk_hits, dove_hits, recent_48h)
    return FedSpeakSnapshot(
        stance_score=stance_score, stance_code=stance_code, stance_label_zh=stance_lbl,
        badge_cls=b_cls, summary_zh=summary_zh, recent_48h_count=recent_48h,
        hawk_hits=hawk_hits, dove_hits=dove_hits, items=top_items, fetched_source=fetched_source,
    )


# ==============================================================================
# CME FedWatch 30-Day Fed Funds Futures (FOMC-Date-Aligned + Cache TTL)
# ==============================================================================

@dataclass
class FedWatchSnapshot:
    current_ffr: float
    next_fomc_implied: float
    next_fomc_delta_bps: float
    next_hike_prob_pct: float
    next_cut_prob_pct: float
    six_m_implied: float
    six_m_hikes_priced: float
    five_d_chg_bps: float
    curve_summary_zh: str
    label_zh: str
    source: str = "CME ZQ Futures"


_CME_MONTH_CODES = {
    1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M",
    7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z",
}


def _find_next_fomc_utc(now_utc: datetime, calendar_items: Optional[List[Any]]) -> Optional[datetime]:
    if calendar_items:
        fomc_cands = []
        for it in calendar_items:
            t_en = str(getattr(it, "title_en", "") or "")
            if re.search(r"FOMC.*(Decision|Rate)|Federal Funds Rate", t_en, re.I) and it.event_utc > now_utc:
                fomc_cands.append(it.event_utc)
        if fomc_cands:
            return min(fomc_cands)
    for ds in FALLBACK_FOMC_DATES_UTC:
        dt_f = datetime.fromisoformat(ds)
        if dt_f > now_utc:
            return dt_f
    return None


def _ym_offset(base_y: int, base_m: int, off: int) -> Tuple[int, int, str, str]:
    m_total = (base_y * 12 + (base_m - 1)) + off
    yy = m_total // 12
    mm = (m_total % 12) + 1
    ticker = f"ZQ{_CME_MONTH_CODES[mm]}{str(yy)[-2:]}.CBT"
    return yy, mm, ticker, f"{str(yy)[-2:]}-{mm:02d}"


def fetch_cme_fedwatch_futures(
    now_utc: datetime,
    current_ffr: Optional[float],
    next_fomc_utc: Optional[datetime] = None,
) -> Optional[FedWatchSnapshot]:
    """Derive live CME FedWatch pricing from ZQ futures aligned strictly after the next FOMC meeting."""
    cache_path = FRED_CACHE_DIR / "fedwatch_zq_cache.json"

    # First full calendar month strictly AFTER the next FOMC meeting (avoids bundling 2 meetings!)
    if next_fomc_utc is None:
        next_fomc_utc = _find_next_fomc_utc(now_utc, None)
    if next_fomc_utc is not None:
        post_fomc_off = (next_fomc_utc.year - now_utc.year) * 12 + (next_fomc_utc.month - now_utc.month) + 1
        next_off = max(1, min(3, post_fomc_off))
    else:
        next_off = 2

    mid_off = max(next_off + 2, 4)
    six_off = max(mid_off + 2, 6)
    offsets = [0, next_off, mid_off, six_off]
    targets = [(off, *_ym_offset(now_utc.year, now_utc.month, off)[2:]) for off in offsets]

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
                    results[off] = {"ticker": ticker, "ym": ym_lbl, "implied": implied, "chg5_bps": chg5_bps}
        except Exception as exc:
            logger.debug("CME ZQ fetch skipped (%s): %s", ticker, exc)

    expected_tickers = {next_off: targets[1][1], six_off: targets[3][1]}
    src_lbl = "CME ZQ Futures (live)"
    if next_off in results and six_off in results:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"fetched_at": now_utc.isoformat(), "results": results}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.debug("CME ZQ cache write skipped: %s", exc)
    elif cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            c_dt = datetime.fromisoformat(str(cached.get("fetched_at", ""))).astimezone(UTC_TZ)
            age_h = (now_utc - c_dt).total_seconds() / 3600.0
            c_res = {int(k): v for k, v in (cached.get("results") or {}).items()}
            tickers_match = (
                next_off in c_res and c_res[next_off].get("ticker") == expected_tickers[next_off]
                and six_off in c_res and c_res[six_off].get("ticker") == expected_tickers[six_off]
            )
            if age_h <= 24.0 and tickers_match:
                results = c_res
                src_lbl = "CME ZQ Futures (cache)"
            else:
                logger.info("CME ZQ cache expired (age=%.1fh) or contract mismatch; skipping.", age_h)
        except Exception as exc:
            logger.debug("CME ZQ cache read skipped: %s", exc)
            results = {}

    if next_off not in results:
        return None

    # Baseline FFR: use FRED DFF if valid, else front-month ZQ implied (never fabricate 4.00%!)
    if current_ffr is not None and math.isfinite(current_ffr) and current_ffr > 0.0:
        base_ffr = float(current_ffr)
    elif 0 in results:
        base_ffr = float(results[0]["implied"])
        src_lbl += " [ZQ0 baseline]"
    else:
        return None

    r_next = results[next_off]
    r_six = results.get(six_off, r_next)
    next_imp = float(r_next["implied"])
    six_imp = float(r_six["implied"])
    delta_next_bps = round((next_imp - base_ffr) * 100.0, 1)
    delta_6m_bps = round((six_imp - base_ffr) * 100.0, 1)

    next_hike_prob = round(max(0.0, min(100.0, (delta_next_bps / 25.0) * 100.0)), 0)
    next_cut_prob = round(max(0.0, min(100.0, (-delta_next_bps / 25.0) * 100.0)), 0)
    six_m_hikes = round(delta_6m_bps / 25.0, 2)
    chg5_bps = float(r_six.get("chg5_bps", 0.0))

    curve_parts = [f"{results[o]['ym']}: {results[o]['implied']:.2f}%" for o in (next_off, mid_off, six_off) if o in results]
    curve_zh = " → ".join(curve_parts)

    if next_hike_prob >= 15:
        lbl_zh = f"加息機率 {next_hike_prob:.0f}% · 半年 {six_m_hikes:+.1f}碼"
    elif next_cut_prob >= 15:
        lbl_zh = f"降息機率 {next_cut_prob:.0f}% · 半年 {six_m_hikes:+.1f}碼"
    else:
        lbl_zh = f"按兵不動 · 半年 {six_m_hikes:+.1f}碼"

    logger.info(
        "CME FedWatch (%s): FFR=%.2f%% | Next=%s(%+.1fbps Hike %.0f%% / Cut %.0f%%) | 6M=%+.2f hikes (5d=%+.1fbps)",
        src_lbl, base_ffr, r_next["ym"], delta_next_bps, next_hike_prob, next_cut_prob, six_m_hikes, chg5_bps,
    )
    return FedWatchSnapshot(
        current_ffr=round(base_ffr, 2),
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


# ==============================================================================
# FRED Fetcher & Spatiotemporal Big-Fish Radar
# ==============================================================================

@dataclass
class SpatiotemporalRadarSnapshot:
    daily_df: pd.DataFrame
    ref_date_str: str
    override_mode: str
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
    active_gear_code: str
    active_gear_label_zh: str
    verdict_reason_zh: str
    us10y_real_yield: float = 2.0
    us10y_2y_spread: float = 0.0
    dxy_close: float = 103.0
    dxy_pos120: float = 0.5
    hy_credit_spread: float = 3.25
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
    fred_degraded: bool = False
    fred_missing_series: List[str] = field(default_factory=list)
    fred_series_map: Dict[str, pd.Series] = field(default_factory=dict)
    btc_live_price: Optional[float] = None


def _read_fred_csv(cpath: Path, series_id: str) -> pd.Series:
    cdf = pd.read_csv(cpath)
    dt_idx = pd.to_datetime(cdf.iloc[:, 0], errors="coerce").dt.normalize()
    vals = pd.to_numeric(cdf.iloc[:, 1], errors="coerce")
    s = pd.Series(vals.values, index=dt_idx, name=series_id).dropna()
    return s[~s.index.duplicated(keep="last")].sort_index()


def _fetch_single_fred_series(
    series_id: str,
    max_cache_age_hours: float = 8.0,
    circuit_open: Optional[threading.Event] = None,
) -> Tuple[pd.Series, str]:
    """Fetch a single FRED series with optional FRED_API_KEY, backoff, circuit breaker, and source tag."""
    FRED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = FRED_CACHE_DIR / f"{series_id}.csv"
    has_stale_cache = cpath.exists()

    if has_stale_cache:
        try:
            age_h = (time.time() - cpath.stat().st_mtime) / 3600.0
            if age_h <= max_cache_age_hours:
                s = _read_fred_csv(cpath, series_id)
                if len(s) >= 20:
                    return s, "cache"
        except Exception as exc:
            logger.debug("FRED cache read skipped for %s: %s", series_id, exc)

    last_err: Optional[Exception] = None
    skip_network = (circuit_open is not None and circuit_open.is_set())

    if not skip_network:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
            "Accept": "text/csv,application/json,*/*",
        }
        api_key = os.getenv("FRED_API_KEY", "").strip()
        if has_stale_cache:
            attempts: Tuple[Tuple[int, float], ...] = ((1, 1.0), (2, 0.0))
            req_timeout = 12
        else:
            attempts = ((1, 1.0), (2, 2.5), (3, 0.0))
            req_timeout = 15

        with requests.Session() as sess:
            for attempt, backoff in attempts:
                if circuit_open is not None and circuit_open.is_set():
                    skip_network = True
                    break
                try:
                    if api_key:
                        url = (
                            f"https://api.stlouisfed.org/fred/series/observations"
                            f"?series_id={series_id}&api_key={api_key}&file_type=json&observation_start=2021-01-01"
                        )
                        resp = sess.get(url, headers=headers, timeout=req_timeout)
                        resp.raise_for_status()
                        obs = (resp.json() or {}).get("observations", [])
                        clean = pd.DataFrame([
                            {"DATE": o["date"], series_id: pd.to_numeric(o["value"], errors="coerce")}
                            for o in obs
                        ]).dropna()
                        clean["DATE"] = pd.to_datetime(clean["DATE"], errors="coerce").dt.normalize()
                        clean = clean.dropna().sort_values("DATE")
                    else:
                        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
                        resp = sess.get(url, headers=headers, timeout=req_timeout)
                        resp.raise_for_status()
                        raw_df = pd.read_csv(io.StringIO(resp.text))
                        d_col, v_col = raw_df.columns[0], raw_df.columns[1]
                        raw_df[d_col] = pd.to_datetime(raw_df[d_col], errors="coerce").dt.normalize()
                        raw_df[v_col] = pd.to_numeric(raw_df[v_col], errors="coerce")
                        clean = raw_df.dropna(subset=[d_col, v_col]).sort_values(d_col)
                        clean = clean[clean[d_col] >= pd.Timestamp("2021-01-01")]
                        clean = clean.rename(columns={d_col: "DATE", v_col: series_id})

                    if len(clean) >= 20:
                        try:
                            clean.to_csv(cpath, index=False)
                        except Exception as exc:
                            logger.debug("FRED cache write skipped for %s: %s", series_id, exc)
                        s = pd.Series(clean[series_id].values, index=clean["DATE"], name=series_id)
                        return s[~s.index.duplicated(keep="last")].sort_index(), "live"
                except Exception as exc:
                    last_err = exc
                    if backoff > 0.0 and not (circuit_open is not None and circuit_open.is_set()):
                        time.sleep(backoff)

    if has_stale_cache:
        try:
            s = _read_fred_csv(cpath, series_id)
            if len(s) >= 20:
                if skip_network:
                    logger.debug("FRED %s served from stale cache (circuit open).", series_id)
                else:
                    logger.warning("FRED %s fallback to stale cache: %s", series_id, last_err)
                return s, "fallback_cache"
        except Exception as exc:
            logger.warning("FRED %s stale cache read failed: %s", series_id, exc)

    if skip_network:
        logger.debug("FRED %s UNAVAILABLE (circuit open, no cache).", series_id)
    else:
        logger.warning("FRED %s UNAVAILABLE: %s", series_id, last_err)
    return pd.Series(dtype=float, name=series_id), "unavailable"


def _compute_td_features(s: pd.Series, cal: pd.DatetimeIndex, prefix: str, *, is_price: bool = False) -> pd.DataFrame:
    """Compute trading-day rolling/diff features BEFORE calendar reindexing (no weekend distortion!)."""
    out = pd.DataFrame(index=cal)
    s_clean = pd.to_numeric(s, errors="coerce").dropna()
    if s_clean.empty:
        return out
    s_clean = s_clean[~s_clean.index.duplicated(keep="last")].sort_index()
    td = pd.DataFrame({prefix: s_clean})
    td[f"{prefix}_chg5"] = s_clean.diff(5)
    td[f"{prefix}_chg15"] = s_clean.diff(15)
    td[f"{prefix}_chg20"] = s_clean.diff(20)
    td[f"{prefix}_chg60"] = s_clean.diff(60)
    td[f"{prefix}_max25"] = s_clean.rolling(25, min_periods=5).max()
    td[f"{prefix}_min25"] = s_clean.rolling(25, min_periods=5).min()
    td[f"{prefix}_ma60"] = s_clean.rolling(60, min_periods=20).mean()
    if is_price:
        td[f"{prefix}_roc5"] = s_clean.pct_change(5) * 100.0
        td[f"{prefix}_roc20"] = s_clean.pct_change(20) * 100.0
        lo252 = s_clean.rolling(252, min_periods=60).min()
        hi252 = s_clean.rolling(252, min_periods=60).max()
        td[f"{prefix}_pct252"] = (s_clean - lo252) / (hi252 - lo252).replace(0.0, np.nan)
        lo120 = s_clean.rolling(120, min_periods=40).min()
        hi120 = s_clean.rolling(120, min_periods=40).max()
        td[f"{prefix}_pos120"] = (s_clean - lo120) / (hi120 - lo120).replace(0.0, np.nan)
        hi60 = s_clean.rolling(60, min_periods=20).max()
        lo60 = s_clean.rolling(60, min_periods=20).min()
        td[f"{prefix}_from_hi60"] = (s_clean / hi60.replace(0.0, np.nan) - 1.0) * 100.0
        td[f"{prefix}_from_lo60"] = (s_clean / lo60.replace(0.0, np.nan) - 1.0) * 100.0
    return td.reindex(cal).ffill()


def fetch_spatiotemporal_radar(
    now_utc: datetime,
    macro_daily_df: pd.DataFrame,
    session: Optional[requests.Session] = None,
    override_raw: Optional[str] = None,
    calendar_items: Optional[List[Any]] = None,
    calendar_surprise_fn: Any = None,
    btc_1d_df: Optional[pd.DataFrame] = None,
    btc_live_price: Optional[float] = None,
) -> SpatiotemporalRadarSnapshot:
    """Build Zero-Lookahead Spatiotemporal Big-Fish Radar (v3 BTC+ETH unified)."""
    override_mode = normalize_exit_gear_override(override_raw)
    eff_ny_date = pd.Timestamp((pd.Timestamp(now_utc).tz_convert(NY_TZ_NAME) - pd.Timedelta(hours=1)).date())

    fred_map: Dict[str, pd.Series] = {}
    fred_sources: Dict[str, str] = {}
    circuit_open = threading.Event()
    fail_lock = threading.Lock()
    net_fail_count = [0]

    def _job(idx_sid: Tuple[int, str]) -> Tuple[str, pd.Series, str]:
        i, sid = idx_sid
        if i > 0 and not circuit_open.is_set():
            time.sleep(0.15)
        ser, tag = _fetch_single_fred_series(sid, circuit_open=circuit_open)
        if tag in ("fallback_cache", "unavailable") and not circuit_open.is_set():
            with fail_lock:
                if not circuit_open.is_set():
                    net_fail_count[0] += 1
                    if net_fail_count[0] >= 2:
                        circuit_open.set()
                        logger.warning(
                            "FRED circuit breaker tripped after %d network failures; using cached series for remaining FRED IDs.",
                            net_fail_count[0],
                        )
        return sid, ser, tag

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_job, (i, sid)) for i, sid in enumerate(FRED_SERIES_IDS)]
        for f in concurrent.futures.as_completed(futs):
            try:
                sid, ser, tag = f.result()
                fred_map[sid] = ser
                fred_sources[sid] = tag
            except Exception as exc:
                logger.warning("FRED worker exception: %s", exc)

    missing_series = sorted([sid for sid in FRED_SERIES_IDS if fred_sources.get(sid, "unavailable") == "unavailable"])
    fred_degraded = any(sid in FRED_CRITICAL_SERIES for sid in missing_series)
    if fred_degraded:
        logger.warning("FRED DEGRADED MODE ACTIVE — missing critical series: %s", missing_series)

    start_cal = min(pd.Timestamp("2023-01-01"), macro_daily_df.index.min())
    end_cal = max(eff_ny_date, macro_daily_df.index.max())
    cal = pd.date_range(start=start_cal, end=end_cal, freq="D")
    d_df = pd.DataFrame(index=cal)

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
        m_df.index = pd.DatetimeIndex([d + pd.DateOffset(months=1) + pd.Timedelta(days=11) for d in m_df.index])
        m_df = m_df[~m_df.index.duplicated(keep="last")].sort_index()
        d_df = d_df.join(m_df, how="left")
        for col in m_df.columns:
            d_df[col] = d_df[col].ffill()

    for col, fallback in [("cpi_yoy", np.nan), ("cpi_yoy_chg3", 0.0), ("core_yoy", np.nan), ("nfp_3m", np.nan), ("unrate", np.nan), ("sahm_gap", 0.0)]:
        d_df[col] = d_df[col].ffill().fillna(fallback) if col in d_df.columns else fallback

    # Native trading-day rolling features FIRST, then reindex onto calendar!
    # NEVER substitute DGS10 for DGS2!
    def _raw_macro_col(col: str) -> pd.Series:
        if col not in macro_daily_df.columns:
            return pd.Series(dtype=float)
        base = macro_daily_df["source_date_lag1"].notna() if "source_date_lag1" in macro_daily_df.columns else pd.Series(True, index=macro_daily_df.index)
        s_m = pd.to_numeric(macro_daily_df[col], errors="coerce").dropna()
        # Filter weekday observations only so yfinance calendar reindex ffill doesn't dilute trading-day windows
        s_m = s_m[s_m.index.dayofweek < 5]
        return s_m[s_m.diff().abs().fillna(1.0) > 1e-12] if len(s_m) > 20 else s_m

    oil_src = fred_map.get("DCOILWTICO", pd.Series(dtype=float))
    if oil_src.empty:
        oil_src = _raw_macro_col("CL=F")
    dgs10_src = fred_map.get("DGS10", pd.Series(dtype=float))
    if dgs10_src.empty:
        dgs10_src = _raw_macro_col("^TNX")
    dgs2_src = fred_map.get("DGS2", pd.Series(dtype=float))
    dff_src = fred_map.get("DFF", pd.Series(dtype=float))
    t5_src = fred_map.get("T5YIE", pd.Series(dtype=float))
    t10_src = fred_map.get("T10YIE", pd.Series(dtype=float))
    dfii_src = fred_map.get("DFII10", pd.Series(dtype=float))
    t10y2y_src = fred_map.get("T10Y2Y", pd.Series(dtype=float))
    hy_src = fred_map.get("BAMLH0A0HYM2", pd.Series(dtype=float))
    dxy_src = _raw_macro_col("DX-Y.NYB")
    nq_src = _raw_macro_col("NQ=F")

    oil_td = _compute_td_features(oil_src, cal, "DCOILWTICO", is_price=True)
    dgs10_td = _compute_td_features(dgs10_src, cal, "DGS10")
    dgs2_td = _compute_td_features(dgs2_src, cal, "DGS2")
    dff_td = _compute_td_features(dff_src, cal, "DFF")
    t5_td = _compute_td_features(t5_src if not t5_src.empty else t10_src, cal, "T5YIE")
    t10_td = _compute_td_features(t10_src, cal, "T10YIE")
    dfii_td = _compute_td_features(dfii_src, cal, "DFII10")
    t10y2y_td = _compute_td_features(t10y2y_src, cal, "T10Y2Y")
    hy_td = _compute_td_features(hy_src, cal, "BAMLH0A0HYM2")
    dxy_td = _compute_td_features(dxy_src, cal, "dxy", is_price=True)
    nq_td = _compute_td_features(nq_src, cal, "nq_close", is_price=True)

    # Native trading-day fed_hike_spread (only when BOTH real DGS2 and real DFF exist!)
    has_real_spd = (not dgs2_src.empty) and (not dff_src.empty)
    if has_real_spd:
        spd_union = pd.concat([dgs2_src.rename("d2"), dff_src.rename("ff")], axis=1).sort_index().ffill().dropna()
        spd_native = (spd_union["d2"] - spd_union["ff"]).rename("fed_hike_spread")
        spd_td = _compute_td_features(spd_native, cal, "fed_hike_spread")
    else:
        spd_td = pd.DataFrame(index=cal)

    td_frames = [f for f in (oil_td, dgs10_td, dgs2_td, dff_td, t5_td, t10_td, dfii_td, t10y2y_td, hy_td, dxy_td, nq_td, spd_td) if not f.empty]
    if td_frames:
        d_df = pd.concat([d_df] + td_frames, axis=1)

    # Populate clean column aliases with strict zero-fabrication for DGS2 / fed_hike_spread (batched to avoid fragmentation)
    fed_hike_spread_s = d_df.get("fed_hike_spread", pd.Series(0.0, index=cal)).fillna(0.0)
    hy_oas_s = d_df["BAMLH0A0HYM2"] if "BAMLH0A0HYM2" in d_df.columns else np.nan
    alias_cols: Dict[str, Any] = {
        "DCOILWTICO": d_df["DCOILWTICO"] if "DCOILWTICO" in d_df.columns else np.nan,
        "oil_roc5": d_df.get("DCOILWTICO_roc5", pd.Series(0.0, index=cal)).fillna(0.0),
        "oil_pct252": d_df.get("DCOILWTICO_pct252", pd.Series(0.5, index=cal)).fillna(0.5),
        "oil_from_hi60_pct": d_df.get("DCOILWTICO_from_hi60", pd.Series(0.0, index=cal)).fillna(0.0),
        "oil_from_lo60_pct": d_df.get("DCOILWTICO_from_lo60", pd.Series(0.0, index=cal)).fillna(0.0),
        "DGS10": d_df["DGS10"] if "DGS10" in d_df.columns else np.nan,
        "DGS2": d_df["DGS2"] if "DGS2" in d_df.columns else np.nan,
        "DFF": d_df["DFF"] if "DFF" in d_df.columns else np.nan,
        "T10YIE": d_df["T10YIE"] if "T10YIE" in d_df.columns else np.nan,
        "T5YIE": d_df["T5YIE"] if "T5YIE" in d_df.columns else np.nan,
        "DFII10": d_df["DFII10"] if "DFII10" in d_df.columns else np.nan,
        "T10Y2Y": d_df["T10Y2Y"] if "T10Y2Y" in d_df.columns else np.nan,
        "BAMLH0A0HYM2": hy_oas_s,
        "dxy": d_df["dxy"].fillna(103.0) if "dxy" in d_df.columns else 103.0,
        "dxy_roc5": d_df.get("dxy_roc5", pd.Series(0.0, index=cal)).fillna(0.0),
        "dxy_roc20": d_df.get("dxy_roc20", pd.Series(0.0, index=cal)).fillna(0.0),
        "dxy_pos120": d_df.get("dxy_pos120", pd.Series(0.5, index=cal)).fillna(0.5),
        "nq_roc5": d_df.get("nq_close_roc5", pd.Series(0.0, index=cal)).fillna(0.0),
        "fed_hike_spread": fed_hike_spread_s,
        "hike_spd_chg15": d_df.get("fed_hike_spread_chg15", pd.Series(0.0, index=cal)).fillna(0.0),
        "hike_spd_max25": d_df.get("fed_hike_spread_max25", fed_hike_spread_s).fillna(fed_hike_spread_s),
        "hike_spd_min25": d_df.get("fed_hike_spread_min25", fed_hike_spread_s).fillna(fed_hike_spread_s),
        "dgs2_chg5": d_df.get("DGS2_chg5", pd.Series(0.0, index=cal)).fillna(0.0),
        "real10_chg5": d_df.get("DFII10_chg5", pd.Series(0.0, index=cal)).fillna(0.0),
        "real10_chg20": d_df.get("DFII10_chg20", pd.Series(0.0, index=cal)).fillna(0.0),
        "t5yie_chg20": d_df.get("T5YIE_chg20", pd.Series(0.0, index=cal)).fillna(0.0),
        "t10yie_chg20": d_df.get("T10YIE_chg20", pd.Series(0.0, index=cal)).fillna(0.0),
        "t10y2y_chg20": d_df.get("T10Y2Y_chg20", pd.Series(0.0, index=cal)).fillna(0.0),
        "dff_chg60": d_df.get("DFF_chg60", pd.Series(0.0, index=cal)).fillna(0.0),
        "hy_vs_ma60": (hy_oas_s - d_df.get("BAMLH0A0HYM2_ma60", hy_oas_s)).fillna(0.0) if isinstance(hy_oas_s, pd.Series) else pd.Series(0.0, index=cal),
        "hy_chg20": d_df.get("BAMLH0A0HYM2_chg20", pd.Series(0.0, index=cal)).fillna(0.0),
    }
    d_df = pd.concat(
        [
            d_df.drop(columns=[c for c in alias_cols if c in d_df.columns]),
            pd.DataFrame(alias_cols, index=d_df.index),
        ],
        axis=1,
    ).copy()

    # STRICT shift(1) on daily macro variables so day T never peeks at day T close
    d_lag = d_df.shift(1).ffill()

    # Reuse Binance Spot BTC 1D frame (UTC-aligned, matching btc_box_engine.py!)
    if btc_1d_df is not None and not btc_1d_df.empty:
        b_idx = pd.DatetimeIndex(btc_1d_df.index)
        if b_idx.tz is not None:
            b_idx = b_idx.tz_convert("UTC").tz_localize(None)
        b_daily = pd.DataFrame(
            {
                "high": btc_1d_df["high"].to_numpy(dtype=np.float64),
                "low": btc_1d_df["low"].to_numpy(dtype=np.float64),
                "close": btc_1d_df["close"].to_numpy(dtype=np.float64),
            },
            index=b_idx.normalize(),
        )
        b_daily = b_daily[~b_daily.index.duplicated(keep="last")].sort_index().reindex(cal).ffill()
    else:
        b_daily = pd.DataFrame({"high": np.nan, "low": np.nan, "close": np.nan}, index=cal)

    h120 = b_daily["high"].rolling(120, min_periods=40).max()
    l120 = b_daily["low"].rolling(120, min_periods=40).min()
    b_daily["pos120"] = ((b_daily["close"] - l120) / (h120 - l120).replace(0.0, np.nan)).fillna(0.5)
    b_daily["range14_pct"] = (
        (b_daily["high"].rolling(14, min_periods=7).max() - b_daily["low"].rolling(14, min_periods=7).min())
        / b_daily["close"].replace(0.0, np.nan) * 100.0
    ).fillna(15.0)
    b_daily["days_high21"] = (b_daily["pos120"] >= 0.65).astype(float).rolling(21, min_periods=7).sum().fillna(0.0)
    b_daily["days_low21"] = (b_daily["pos120"] <= 0.35).astype(float).rolling(21, min_periods=7).sum().fillna(0.0)
    b_daily["btc_ret20"] = ((b_daily["close"] / b_daily["close"].shift(20) - 1.0) * 100.0).fillna(0.0)
    b_daily["hi_coiled"] = (b_daily["days_high21"].rolling(12, min_periods=1).max() >= 10) & (b_daily["range14_pct"].rolling(12, min_periods=1).min() <= 13.5)
    b_daily["lo_coiled"] = (b_daily["days_low21"].rolling(12, min_periods=1).max() >= 12) & (b_daily["range14_pct"].rolling(12, min_periods=1).min() <= 12.5)
    # Note: btc_1d_df already contains strictly settled UTC daily candles (< today UTC), so align by settled date directly!
    b_lag = b_daily[["close", "pos120", "range14_pct", "days_high21", "days_low21", "btc_ret20", "hi_coiled", "lo_coiled"]].ffill()

    st = d_lag.join(b_lag)
    st["score_lag1"] = macro_daily_df["score_lag1"].reindex(cal).ffill().fillna(0.0)
    st["cpi_cooling"] = (st["cpi_yoy"] < st["cpi_yoy"].shift(35)) | (st["t10yie_chg20"] <= -0.05)

    # 4-Dimensional De-Duplicated Transmission + Cross-Counterbalance Veto
    cpi_yoy_a = st["cpi_yoy"].fillna(np.nan).to_numpy()
    cpi_chg3_a = st["cpi_yoy_chg3"].fillna(0.0).to_numpy()
    oil_a = st["DCOILWTICO"].fillna(np.nan).to_numpy()
    oil_pct_a = st["oil_pct252"].fillna(0.5).to_numpy()
    hike_spd_a = st["fed_hike_spread"].fillna(0.0).to_numpy()
    hike_chg15_a = st["hike_spd_chg15"].fillna(0.0).to_numpy()
    hike_max25_a = st["hike_spd_max25"].fillna(0.0).to_numpy()
    hike_min25_a = st["hike_spd_min25"].fillna(0.0).to_numpy()
    dgs2_chg5_a = st["dgs2_chg5"].fillna(0.0).to_numpy()
    real_chg5_a = st["real10_chg5"].fillna(0.0).to_numpy()
    dff_chg60_a = st["dff_chg60"].fillna(0.0).to_numpy()
    dfii10_a = st["DFII10"].fillna(np.nan).to_numpy()
    real_chg20_a = st["real10_chg20"].fillna(0.0).to_numpy()
    t10y2y_chg20_a = st["t10y2y_chg20"].fillna(0.0).to_numpy()
    nfp3_a = st["nfp_3m"].fillna(np.nan).to_numpy()
    unr_a = st["unrate"].fillna(np.nan).to_numpy()
    sahm_a = st["sahm_gap"].fillna(0.0).to_numpy()
    dxy_pos_a = st["dxy_pos120"].fillna(0.5).to_numpy()
    dxy_roc_a = st["dxy_roc20"].fillna(0.0).to_numpy()
    hy_oas_a = st["BAMLH0A0HYM2"].fillna(np.nan).to_numpy()
    hy_vs_ma_a = st["hy_vs_ma60"].fillna(0.0).to_numpy()
    hy_chg_a = st["hy_chg20"].fillna(0.0).to_numpy()

    jobs_strong = np.isfinite(unr_a) & np.isfinite(nfp3_a) & (unr_a <= 4.3) & (nfp3_a >= 40.0)
    jobs_cracking = (np.isfinite(nfp3_a) & (nfp3_a < 0.0)) | (sahm_a >= 0.40) | ((t10y2y_chg20_a >= 0.20) & np.isfinite(nfp3_a) & (nfp3_a < 35.0))

    bear_pts = np.zeros(len(st))
    bull_pts = np.zeros(len(st))

    infl_hot = (np.isfinite(cpi_yoy_a) & (cpi_yoy_a >= 3.15)) | (cpi_chg3_a >= 0.30) | (np.isfinite(oil_a) & (oil_a >= 82.0)) | (oil_pct_a >= 0.72)
    infl_sticky = (np.isfinite(cpi_yoy_a) & (cpi_yoy_a >= 2.95)) | (np.isfinite(oil_a) & (oil_a >= 78.0))

    hawk_rollover = (hike_max25_a >= 0.30) & ((hike_spd_a - hike_max25_a) <= -0.16) & (dgs2_chg5_a <= -0.05)
    dove_rollover = (hike_min25_a <= -0.35) & ((hike_spd_a - hike_min25_a) >= 0.18) & (dgs2_chg5_a >= 0.06)

    rate_hawkish_static = (hike_spd_a >= 0.15) | (np.isfinite(dfii10_a) & (dfii10_a >= 2.15) & (real_chg20_a >= 0.08))
    rate_hawkish = (rate_hawkish_static & (~hawk_rollover)) | (hike_chg15_a >= 0.16)
    rate_extreme_hawk = (hike_spd_a >= 0.45) | (np.isfinite(dfii10_a) & (dfii10_a >= 2.40))

    bear_pts += np.where(infl_hot, 0.75, np.where(infl_sticky, 0.35, 0.0))
    bear_pts += np.where(rate_hawkish, 0.75, np.where(has_real_spd & (hike_spd_a >= -0.20), 0.25, 0.0))
    bear_pts += np.where(infl_hot & rate_extreme_hawk & (~hawk_rollover), 0.50, 0.0)

    infl_benign = (np.isfinite(cpi_yoy_a) & (cpi_yoy_a <= 2.80) & (cpi_chg3_a <= 0.15)) | (np.isfinite(oil_a) & (oil_a <= 72.0) & np.isfinite(cpi_yoy_a) & (cpi_yoy_a <= 3.00))
    rate_dovish_static = (~jobs_cracking) & ((has_real_spd & (hike_spd_a <= -0.30)) | (dff_chg60_a <= -0.20) | (real_chg20_a <= -0.12) | (np.isfinite(dfii10_a) & (dfii10_a <= 1.80)))
    rate_dovish = (rate_dovish_static & (~dove_rollover)) | ((~jobs_cracking) & (hike_chg15_a <= -0.16))
    rate_strong_dove = (~jobs_cracking) & ((has_real_spd & (hike_spd_a <= -0.50)) | (dff_chg60_a <= -0.20))

    bull_pts += np.where(infl_benign, 0.85, 0.0)
    bull_pts += np.where(rate_dovish, 0.85, 0.0)
    bull_pts += np.where(infl_benign & rate_strong_dove & (~dove_rollover), 0.45, 0.0)

    bear_pts += np.where(infl_hot & jobs_strong, 0.85, 0.0)
    bear_pts += np.where(jobs_cracking, 0.90, 0.0)
    bull_pts += np.where(infl_benign & jobs_strong & (~jobs_cracking), 0.75, 0.0)
    stagflation_tug = np.isfinite(cpi_yoy_a) & (cpi_yoy_a >= 3.15) & (~jobs_strong) & (~jobs_cracking) & (hike_spd_a < 0.35)
    bear_pts -= np.where(stagflation_tug, 0.40, 0.0)
    bull_pts -= np.where(stagflation_tug, 0.40, 0.0)

    bear_pts += np.where((dxy_pos_a >= 0.72) | (dxy_roc_a >= 1.8), 0.75, 0.0)
    bull_pts += np.where((dxy_pos_a <= 0.30) | (dxy_roc_a <= -1.5), 0.75, 0.0)
    bear_pts += np.where((hy_vs_ma_a >= 0.25) | (hy_chg_a >= 0.30) | (np.isfinite(hy_oas_a) & (hy_oas_a >= 3.65)), 0.75, 0.0)
    bull_pts += np.where(np.isfinite(hy_oas_a) & (hy_vs_ma_a <= -0.08) & (hy_chg_a <= 0.10), 0.60, 0.0)

    veto_long = (hy_chg_a >= 0.38) | (hy_vs_ma_a >= 0.35) | ((dxy_pos_a >= 0.85) & (dxy_roc_a >= 1.5))
    veto_short = np.isfinite(hy_oas_a) & (hy_vs_ma_a <= -0.20) & (dxy_pos_a <= 0.20)

    pos_arr = st["pos120"].to_numpy()
    ret20_arr = st["btc_ret20"].to_numpy()
    sell_news_long = (pos_arr >= 0.78) & (ret20_arr >= 11.0) & (dgs2_chg5_a >= 0.08) & (real_chg5_a >= 0.06)
    sell_news_short = (pos_arr <= 0.25) & (ret20_arr <= -11.0) & (dgs2_chg5_a <= -0.08) & (real_chg5_a <= -0.06)

    st = pd.concat([st, pd.DataFrame({
        "bear_macro_pts": bear_pts,
        "bull_macro_pts": bull_pts,
        "net_macro": bull_pts - bear_pts,
        "veto_long": veto_long,
        "veto_short": veto_short,
        "stagflation_tug": stagflation_tug,
        "hawk_rollover": hawk_rollover,
        "dove_rollover": dove_rollover,
        "sell_news_long": sell_news_long,
        "sell_news_short": sell_news_short,
    }, index=st.index)], axis=1)

    # Wave-Latch state machine (strictly causal)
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

    for idx_i in range(len(st)):
        pos_v = pos_arr[idx_i]
        ret20_v = ret20_arr[idx_i]
        if math.isnan(pos_v) or math.isnan(bear_arr[idx_i]):
            continue
        s_exh = ((pos_v <= 0.18) and (ret20_v <= -18.0)) or bool(sell_news_short[idx_i]) or bool(hawk_rollover[idx_i] and pos_v <= 0.35)
        s_exh_arr[idx_i] = s_exh
        s_trig = (not veto_short[idx_i]) and (not s_exh) and (bear_arr[idx_i] >= 2.5) and (net_arr[idx_i] <= -1.0) and bool(hi_c_arr[idx_i])
        if s_exh or sc_arr[idx_i] >= 4.0 or veto_short[idx_i]:
            s_latch = 0
        elif s_trig:
            s_latch = 28
        elif s_latch > 0:
            s_latch -= 1
        bf_short[idx_i] = s_latch > 0

        l_exh = ((pos_v >= 0.90) and (ret20_v >= 24.0)) or bool(sell_news_long[idx_i]) or bool(dove_rollover[idx_i] and pos_v >= 0.70)
        l_exh_arr[idx_i] = l_exh
        l_trig_bull = (not veto_long[idx_i]) and (not l_exh) and (bull_arr[idx_i] >= 2.5) and (net_arr[idx_i] >= 1.2) and bool(hi_c_arr[idx_i])
        marginal_relief = bool(cool_arr[idx_i]) or (real_chg20_a[idx_i] <= -0.08) or (dxy_roc_a[idx_i] <= -1.0)
        l_trig_bottom = (not veto_long[idx_i]) and (not l_exh) and bool(lo_c_arr[idx_i]) and marginal_relief and (sc_arr[idx_i] >= 2.0)
        if l_exh or sc_arr[idx_i] <= -4.0 or veto_long[idx_i]:
            l_latch = 0
        elif l_trig_bull or l_trig_bottom:
            l_latch = 28
        elif l_latch > 0:
            l_latch -= 1
        bf_long[idx_i] = l_latch > 0

    st = pd.concat([st, pd.DataFrame({
        "big_fish_short_lag1": bf_short,
        "big_fish_long_lag1": bf_long,
        "short_exhausted": s_exh_arr,
        "long_exhausted": l_exh_arr,
    }, index=st.index)], axis=1)

    ref_row = st.loc[eff_ny_date] if eff_ny_date in st.index else st.iloc[-1]
    ref_dt = eff_ny_date if eff_ny_date in st.index else st.index[-1]

    def _sf(col: str, default: float = 0.0) -> float:
        v = ref_row[col]
        try:
            f = float(v)
            return f if math.isfinite(f) else default
        except (TypeError, ValueError):
            return default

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
        gear_lbl = "🐋 大魚獵殺檔（多空雙向・+2R保本＋3.5x日ATR長抱）"
    elif eff_l:
        gear_code = "BIG_FISH_LONG"
        gear_lbl = "🐋 大魚多燈（只准做多・+2R保本＋3.5x日ATR長抱）"
    elif eff_s:
        gear_code = "BIG_FISH_SHORT"
        gear_lbl = "🐋 大魚空燈（只准做空・+2R保本＋3.5x日ATR長抱）"
    else:
        gear_code = "CHOP_HARVEST"
        gear_lbl = "🐟 震盪模式（BTC 動態箱體 50/50 拆單 ｜ ETH 雙重確認 3R）"

    bear_v = _sf("bear_macro_pts", 0.0)
    bull_v = _sf("bull_macro_pts", 0.0)
    pos_pct = _sf("pos120", 0.5) * 100.0
    ret20_p = _sf("btc_ret20", 0.0)
    spd_v = _sf("fed_hike_spread", 0.0)
    real10_v = _sf("DFII10", 0.0)
    dxy_v = _sf("dxy", 103.0)
    dxy_p_v = _sf("dxy_pos120", 0.5)
    hy_v = _sf("BAMLH0A0HYM2", 0.0)
    hy_ma_v = _sf("hy_vs_ma60", 0.0)
    veto_l_b = bool(ref_row["veto_long"])
    veto_s_b = bool(ref_row["veto_short"])
    stag_b = bool(ref_row["stagflation_tug"])
    t5yie_v = _sf("T5YIE", 0.0)
    t5yie_chg20_v = _sf("t5yie_chg20", 0.0)
    hike_chg15_v = _sf("hike_spd_chg15", 0.0)
    hike_max25_v = _sf("hike_spd_max25", 0.0)
    hike_min25_v = _sf("hike_spd_min25", 0.0)
    dgs2_chg5_v = _sf("dgs2_chg5", 0.0)
    real10_chg5_v = _sf("real10_chg5", 0.0)
    hawk_roll_b = bool(ref_row["hawk_rollover"])
    dove_roll_b = bool(ref_row["dove_rollover"])
    sn_long_b = bool(ref_row["sell_news_long"])
    sn_short_b = bool(ref_row["sell_news_short"])
    peak_delta25_v = (spd_v - hike_max25_v) if spd_v >= 0.0 else (spd_v - hike_min25_v)

    if sn_long_b:
        exp_phase_zh = "⚠️ 多頭偷跑後美債殖利率反彈（防利多出盡）"
    elif sn_short_b:
        exp_phase_zh = "⚠️ 空頭提前宣洩後美債殖利率回落（防利空出盡）"
    elif hawk_roll_b:
        exp_phase_zh = f"📉 鷹派加息預期見頂鈍化（2Y利差自高點回落 {spd_v - hike_max25_v:+.2f}%）"
    elif dove_roll_b:
        exp_phase_zh = f"📈 鴿派降息預期見底反彈（2Y利差自低點回升 {spd_v - hike_min25_v:+.2f}%）"
    elif hike_chg15_v >= 0.16:
        exp_phase_zh = f"🔥 華爾街提前炒作鷹派緊縮（15日利率預期 {hike_chg15_v:+.2f}%）"
    elif hike_chg15_v <= -0.16:
        exp_phase_zh = f"🕊️ 華爾街提前搶跑降息寬鬆（15日利率預期 {hike_chg15_v:+.2f}%）"
    else:
        exp_phase_zh = "⚖️ 利率與通膨預期斜率平穩（無極端偷跑背離）"

    cal_surprise_zh = (
        calendar_surprise_fn(calendar_items, now_utc, btc_ret20_pct=ret20_p, btc_pos120=pos_pct / 100.0)
        if callable(calendar_surprise_fn) else ""
    )

    if fred_degraded:
        degraded_note = f" ⚠️ FRED 部分數據暫時缺席 ({', '.join(missing_series[:4])})，相關投票已暫停。"
    else:
        degraded_note = ""

    if override_mode != "AUTO":
        reason_zh = f"手動覆蓋開關已啟用（EXIT_GEAR_OVERRIDE={override_mode}）｜自動雷達原判讀：多燈={'亮' if auto_l else '熄'}、空燈={'亮' if auto_s else '熄'}。{degraded_note}"
    elif eff_l and eff_s:
        reason_zh = f"多空雙向大魚亮燈 ➔ BTC (6%) 與 ETH (3%) 皆只取 4H 關鍵位緊貼 15m MACD 背離＋放量，+2R 保本＋3.5x 日ATR 長抱。{degraded_note}"
    elif eff_s:
        reason_zh = f"四維緊縮共振（空頭壓力 {bear_v:.1f} 分）＋ BTC 高位蓄積破位（120日位階 {pos_pct:.0f}%）➔ 大魚空燈亮起，只准做空長抱（+2R 保本＋3.5x 日ATR 追蹤）。{degraded_note}"
    elif eff_l:
        reason_zh = f"大盤蓄力完成（120日位階 {pos_pct:.0f}%）＋寬鬆順風（多頭推力 {bull_v:.1f} 分）➔ 大魚多燈亮起，站穩日線 EMA20 時只准做多長抱（+2R 保本＋3.5x 日ATR 追蹤）。{degraded_note}"
    else:
        reason_zh = (
            f"四維制衡判讀為非單邊大魚期（空壓 {bear_v:.1f} vs 多推 {bull_v:.1f}｜{exp_phase_zh}｜BTC 120日位階 {pos_pct:.0f}%）"
            f" ➔ BTC 執行【動態平移箱體】（順勢/中性到對邊 50/50 拆單、逆大環境 100% 全平），ETH 執行【舊版 V1 震盪 3R】。{degraded_note}"
        )

    fed_speak_snap = fetch_fed_speak_radar(session=session, now_utc=now_utc)
    dff_live = float(ref_row["DFF"]) if (pd.notna(ref_row["DFF"]) and math.isfinite(float(ref_row["DFF"]))) else None
    next_fomc = _find_next_fomc_utc(now_utc, calendar_items)
    fed_watch_snap = fetch_cme_fedwatch_futures(now_utc=now_utc, current_ffr=dff_live, next_fomc_utc=next_fomc)

    btc_cl_lag1 = _sf("close", float(btc_live_price or 0.0))
    logger.info(
        "Spatiotemporal Radar v3 (%s, degraded=%s, override=%s): %s | Bear=%.2f Bull=%.2f | HikeSpd=%+.2f%% HY=%.2f%% | BTC_1D=$%.0f(pos120=%.0f%%)",
        ref_dt.strftime("%Y-%m-%d"), fred_degraded, override_mode, gear_code,
        bear_v, bull_v, spd_v, hy_v, btc_cl_lag1, pos_pct,
    )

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
        net_macro_pts=_sf("net_macro", 0.0),
        fed_funds_rate=_sf("DFF", 0.0),
        us2y_yield=_sf("DGS2", 0.0),
        fed_hike_spread=spd_v,
        cpi_yoy_pct=_sf("cpi_yoy", 0.0),
        core_cpi_yoy_pct=_sf("core_yoy", 0.0),
        cpi_cooling=bool(ref_row["cpi_cooling"]),
        nfp_3m_avg_k=_sf("nfp_3m", 0.0),
        unrate_pct=_sf("unrate", 0.0),
        wti_oil_usd=_sf("DCOILWTICO", 0.0),
        oil_pct252=_sf("oil_pct252", 0.5),
        btc_close_lag1=btc_cl_lag1,
        btc_pos120=_sf("pos120", 0.5),
        btc_range14_pct=_sf("range14_pct", 15.0),
        btc_hi_days21=int(round(_sf("days_high21", 0.0))),
        btc_lo_days21=int(round(_sf("days_low21", 0.0))),
        btc_ret20_pct=ret20_p,
        btc_hi_coiled=bool(ref_row["hi_coiled"]),
        btc_lo_coiled=bool(ref_row["lo_coiled"]),
        short_exhausted=bool(ref_row["short_exhausted"]),
        long_exhausted=bool(ref_row["long_exhausted"]),
        active_gear_code=gear_code,
        active_gear_label_zh=gear_lbl,
        verdict_reason_zh=reason_zh,
        us10y_real_yield=real10_v,
        us10y_2y_spread=_sf("T10Y2Y", 0.0),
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
        fred_degraded=fred_degraded,
        fred_missing_series=missing_series,
        fred_series_map=fred_map,
        btc_live_price=btc_live_price,
    )


# ==============================================================================
# Macro Bias / 4H Delta & Explicit State Persistence
# ==============================================================================

def _short_bar_label(bar_str: str) -> str:
    s = (bar_str or "").strip().replace(" UTC+8", "")
    m = re.match(r"^\d{4}-(\d{2}-\d{2}\s+\d{2}:\d{2})", s)
    return m.group(1) if m else s


def _canonical_4h_ts(bar_close_tw: Optional[str], updated_tw: Optional[str]) -> str:
    for raw in (bar_close_tw, updated_tw):
        s = str(raw or "").strip().replace(" UTC+8", "")
        m = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}):(\d{2})", s)
        if m:
            h_floor = (int(m.group(2)) // 4) * 4
            return f"{m.group(1)} {h_floor:02d}:00"
    return ""


def _clean_num(val: Any, ndigits: int = 2) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return round(f, ndigits) if math.isfinite(f) else None


def _snapshot_to_history_row(st: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(st, dict):
        return None
    ts = _canonical_4h_ts(st.get("bar_close_tw"), st.get("updated_tw"))
    if not ts:
        return None
    row: Dict[str, Any] = {"ts": ts, "bar_close_tw": f"{ts} UTC+8"}
    for k in _MACRO_HISTORY_FIELDS:
        row[k] = _clean_num(st.get(k), 2)
    return row


def compute_macro_bias_and_delta(
    radar: SpatiotemporalRadarSnapshot,
    macro_snap: Any,
    vix_snap: Any,
    now_utc: datetime,
    bar_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Pure computation of 4H-anchored macro bias & diff (ZERO file writes!)."""
    state_path = BASE_DIR / "docs" / "last_macro_state.json"
    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    oil_comp = comps.get("CL=F", {}) if isinstance(comps, dict) else {}
    oil_roc5 = float(oil_comp.get("roc5_pct", 0.0)) if isinstance(oil_comp, dict) else 0.0
    nq_comp = comps.get("NQ=F", {}) if isinstance(comps, dict) else {}
    nq_close = float(nq_comp.get("close", 0.0)) if isinstance(nq_comp, dict) else 0.0
    fs_score = float(radar.fed_speak.stance_score) if radar.fed_speak else 0.0
    fw_hike = float(radar.fed_watch.next_hike_prob_pct) if radar.fed_watch else 0.0
    fw_6m = float(radar.fed_watch.six_m_hikes_priced) if radar.fed_watch else (radar.fed_hike_spread / 0.25)
    fw_5d_bps = float(radar.fed_watch.five_d_chg_bps) if radar.fed_watch else 0.0
    vix_val = float(getattr(vix_snap, "close", 18.0)) if vix_snap is not None else 18.0

    radar_net = float(radar.bull_macro_pts - radar.bear_macro_pts)
    unified_bias = round(max(-10.0, min(10.0, macro_score * 0.55 + radar_net * 0.95 - fs_score * 0.55 - fw_6m * 0.45)), 2)

    norm_bar_key = (bar_key or "").strip()
    curr_state: Dict[str, Any] = {
        "bar_close_tw": norm_bar_key,
        "updated_tw": now_utc.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M"),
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
        "nq_close": round(nq_close, 1),
        "btc_pos120": round(radar.btc_pos120 * 100.0, 1),
        "fred_degraded": bool(radar.fred_degraded),
    }

    loaded: Optional[Dict[str, Any]] = None
    if state_path.exists():
        try:
            raw_loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw_loaded, dict):
                loaded = raw_loaded
        except Exception as exc:
            logger.debug("last_macro_state.json read skipped: %s", exc)

    prev_state: Optional[Dict[str, Any]] = None
    if loaded is not None:
        nested_prev = loaded.get("prev_4h_snapshot")
        curr_4h = _canonical_4h_ts(norm_bar_key, None) if norm_bar_key else ""
        loaded_4h = _canonical_4h_ts(loaded.get("bar_close_tw"), loaded.get("updated_tw"))
        if norm_bar_key and (loaded.get("bar_close_tw") == norm_bar_key or (curr_4h and loaded_4h == curr_4h)):
            if isinstance(nested_prev, dict) and "bias_score" in nested_prev:
                nested_4h = _canonical_4h_ts(nested_prev.get("bar_close_tw"), nested_prev.get("updated_tw"))
                if not curr_4h or nested_4h != curr_4h:
                    prev_state = dict(nested_prev)
        elif "bias_score" in loaded:
            prev_state = {k: v for k, v in loaded.items() if k != "prev_4h_snapshot"}

    if prev_state is not None and prev_state.get("bar_close_tw"):
        p4 = _canonical_4h_ts(prev_state.get("bar_close_tw"), prev_state.get("updated_tw"))
        if p4:
            prev_state = dict(prev_state)
            prev_state["bar_close_tw"] = f"{p4} UTC+8"

    if unified_bias <= -1.5:
        dir_code, dir_lbl, dir_cls = "BEAR", "🔴 偏空（緊縮逆風）", "badge-red"
    elif unified_bias >= 1.5:
        dir_code, dir_lbl, dir_cls = "BULL", "🟢 偏多（寬鬆順風）", "badge-green"
    else:
        dir_code, dir_lbl, dir_cls = "NEUTRAL", "🟡 中性拉鋸（多空互抵）", "badge-amber"

    used_prev = prev_state is not None
    if used_prev and prev_state is not None:
        delta_bias = round(unified_bias - float(prev_state.get("bias_score", unified_bias)), 2)
        prev_label_ref = f"上根 4H ({_short_bar_label(str(prev_state.get('bar_close_tw') or prev_state.get('updated_tw')))})"
    else:
        delta_bias = round(-(fw_5d_bps / 25.0) * 0.5 - radar.hike_spd_chg15 * 1.2, 2)
        prev_label_ref = "近 5~15 日動能"

    if dir_code == "BEAR":
        if delta_bias <= -0.20:
            trend_lbl, trend_cls = f"⬇️ 比{prev_label_ref}更空（壓力擴大）", "badge-red"
        elif delta_bias >= 0.20:
            trend_lbl, trend_cls = f"↗️ 仍偏空，但比{prev_label_ref}緩和", "badge-cyan"
        else:
            trend_lbl, trend_cls = f"➡️ 與{prev_label_ref}持平（維持偏空）", "badge-amber"
    elif dir_code == "BULL":
        if delta_bias >= 0.20:
            trend_lbl, trend_cls = f"⬆️ 比{prev_label_ref}更利多", "badge-green"
        elif delta_bias <= -0.20:
            trend_lbl, trend_cls = f"↘️ 仍偏多，但比{prev_label_ref}轉弱", "badge-amber"
        else:
            trend_lbl, trend_cls = f"➡️ 與{prev_label_ref}持平（維持偏多）", "badge-cyan"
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
    # FIXED: credit tracks hy_oas (not vix!), nq tracks nq_close (not macro_score!)
    node_deltas = {
        "cpi": _tag_delta(curr_state["cpi"], p.get("cpi"), True, 0.05),
        "fedspeak": _tag_delta(curr_state["fed_speak"], p.get("fed_speak"), True, 0.15),
        "rate_exp": _tag_delta(curr_state["fw_hike_prob"], p.get("fw_hike_prob"), True, 3.0),
        "real10": _tag_delta(curr_state["real10"], p.get("real10"), True, 0.03),
        "dxy": _tag_delta(curr_state["dxy"], p.get("dxy"), True, 0.2),
        "credit": _tag_delta(curr_state["hy_oas"], p.get("hy_oas"), True, 0.08),
        "nq": _tag_delta(curr_state["nq_close"], p.get("nq_close"), False, 50.0) if p.get("nq_close") is not None else "＝持平",
    }

    factor_specs = [
        ("wti_oil", "🛢️ WTI 原油", curr_state["wti_oil"], p.get("wti_oil"), "$", True, 0.30, "通膨成本升溫", "通膨成本舒緩"),
        ("cpi", "CPI 通膨年增", curr_state["cpi"], p.get("cpi"), "%", True, 0.05, "通膨壓力上升", "通膨降溫"),
        ("real10", "10Y 實質利率", curr_state["real10"], p.get("real10"), "%", True, 0.03, "壓抑無息資產", "估值壓力緩解"),
        ("fw_hike_prob", "CME 加息機率", curr_state["fw_hike_prob"], p.get("fw_hike_prob"), "%", True, 2.0, "緊縮預期升溫", "加息壓力緩和"),
        ("hy_oas", "高收益債 HY 利差", curr_state["hy_oas"], p.get("hy_oas"), "%", True, 0.08, "信用避險升溫", "信用風險回穩"),
        ("dxy", "美元指數 DXY", curr_state["dxy"], p.get("dxy"), "", True, 0.20, "強美元吸血承壓", "美元轉弱順風"),
        ("vix", "VIX 恐慌指數", curr_state["vix"], p.get("vix"), "", True, 0.50, "市場恐慌升高", "恐慌回落"),
        ("fed_speak", "Fed 官員語氣", curr_state["fed_speak"], p.get("fed_speak"), "", True, 0.15, "官員口風轉鷹", "官員口風轉鴿"),
    ]
    changed_rows: List[Dict[str, Any]] = []
    unchanged_rows: List[Dict[str, Any]] = []
    for key, lbl, cv, pv_opt, unit, hi_bear, eps, bear_note, bull_note in factor_specs:
        curr_str = f"${cv:.2f}" if unit == "$" else (f"{cv:.0f}%" if key == "fw_hike_prob" else f"{cv:.2f}{unit}")
        if pv_opt is not None:
            pv_f = float(pv_opt)
            d = float(cv) - pv_f
            prev_str = f"${pv_f:.2f}" if unit == "$" else (f"{pv_f:.0f}%" if key == "fw_hike_prob" else f"{pv_f:.2f}{unit}")
            changed = abs(d) >= eps
            if changed:
                more_bear = (d > 0) == hi_bear
                imp_cls = "neg" if more_bear else "pos"
                imp_zh = f"🔴 更空（{bear_note}）" if more_bear else f"🟢 緩和（{bull_note}）"
                delta_str = f"{d:+.2f}" if unit == "$" else (f"{d:+.0f}%" if key == "fw_hike_prob" else f"{d:+.2f}{unit}")
            else:
                imp_cls, imp_zh, delta_str = "muted", "持平", "0"
        else:
            prev_str, changed, imp_cls, imp_zh, delta_str = "—", False, "muted", "尚無前期基準", "—"
        row_obj = {"key": key, "label": lbl, "prev_str": prev_str, "curr_str": curr_str, "delta_str": delta_str, "changed": changed, "impact_cls": imp_cls, "impact_zh": imp_zh}
        (changed_rows if changed else unchanged_rows).append(row_obj)

    return {
        "bias_score": unified_bias,
        "delta_bias": delta_bias,
        "dir_code": dir_code,
        "dir_lbl": dir_lbl,
        "dir_cls": dir_cls,
        "trend_lbl": trend_lbl,
        "trend_cls": trend_cls,
        "node_deltas": node_deltas,
        "used_prev": used_prev,
        "curr_state": curr_state,
        "prev_state": prev_state,
        "prev_label_ref": prev_label_ref,
        "changed_rows": changed_rows,
        "unchanged_rows": unchanged_rows,
        "oil_roc5": oil_roc5,
    }


def persist_macro_state(bias_info: Dict[str, Any], fred_degraded: bool = False) -> None:
    """Explicitly persist `docs/last_macro_state.json` & `docs/macro_history.json` ONCE per run.

    When `fred_degraded=True`, still records `last_macro_state.json` with `fred_degraded: true`
    but SKIPS appending degraded data into `macro_history.json` to protect history integrity!
    """
    state_path = BASE_DIR / "docs" / "last_macro_state.json"
    curr_state = dict(bias_info["curr_state"])
    prev_state = bias_info.get("prev_state")
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        to_save = dict(curr_state)
        to_save["fred_degraded"] = bool(fred_degraded)
        if prev_state is not None:
            to_save["prev_4h_snapshot"] = prev_state
            to_save["prev_updated_tw"] = prev_state.get("bar_close_tw") or prev_state.get("updated_tw")
        state_path.write_text(json.dumps(to_save, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("last_macro_state.json write failed: %s", exc)

    if fred_degraded:
        logger.warning("Skipping docs/macro_history.json append because FRED is degraded.")
        return

    hist_path = BASE_DIR / "docs" / "macro_history.json"
    by_ts: Dict[str, Dict[str, Any]] = {}
    if hist_path.exists():
        try:
            raw_list = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(raw_list, list):
                for item in raw_list:
                    norm = _snapshot_to_history_row(item) if isinstance(item, dict) else None
                    if norm is not None:
                        by_ts[norm["ts"]] = norm
        except Exception as exc:
            logger.debug("macro_history.json read skipped: %s", exc)
    c_row = _snapshot_to_history_row(curr_state)
    if c_row is not None:
        by_ts[c_row["ts"]] = c_row
    rows = sorted(by_ts.values(), key=lambda r: r["ts"])[-MACRO_HISTORY_MAX_BARS:]
    try:
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        hist_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("macro_history.json write failed: %s", exc)


# ==============================================================================
# 5-Link Structural Macro Causal Cycle Engine (Unified WTI/Labor/BTC Live Price)
# ==============================================================================

def _us_trading_day_mask(df: pd.DataFrame) -> pd.Series:
    idx = pd.to_datetime(df.index)
    is_weekday = pd.Series(idx.dayofweek < 5, index=df.index)
    mkt_cols = [c for c in ("DGS10", "T5YIE", "dxy", "nq_close", "BAMLH0A0HYM2", "DCOILWTICO") if c in df.columns]
    if not mkt_cols:
        return is_weekday
    any_chg = pd.Series(False, index=df.index)
    for c in mkt_cols:
        col_s = pd.to_numeric(df[c], errors="coerce")
        any_chg = any_chg | (col_s.diff().abs() > 1e-9).fillna(False)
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
    empty: Dict[str, Any] = {
        "curr": None, "prev": None, "delta": None, "delta_pct": None,
        "pos_pct": None, "latest_date": "", "trail_vals": [], "trail_dates": [],
        "checkpoints": [None, None, None, None], "cp_dates": ["", "", "", ""],
    }
    if df is None or df.empty or col not in df.columns:
        return empty
    s_raw = pd.to_numeric(df[col], errors="coerce").dropna()
    if s_raw.empty or not math.isfinite(float(s_raw.iloc[-1])):
        return empty

    if is_monthly:
        segs: List[Tuple[float, pd.Timestamp]] = []
        idx = len(s_raw) - 1
        while idx >= 0 and len(segs) < 3:
            val = float(s_raw.iloc[idx])
            seg_end_dt = pd.Timestamp(s_raw.index[idx])
            seg_start = idx
            while seg_start > 0:
                if abs(float(s_raw.iloc[seg_start - 1]) - val) >= 1e-6 or (seg_end_dt - pd.Timestamp(s_raw.index[seg_start - 1])).days > 36:
                    break
                seg_start -= 1
            segs.append((val, pd.Timestamp(s_raw.index[seg_start])))
            idx = seg_start - 1
        segs.reverse()
        latest_val, latest_dt = segs[-1]
        prev_val, prev_dt = segs[-2] if len(segs) >= 2 else (latest_val, latest_dt)
        cps = ([segs[-3][0], prev_val, None, latest_val] if len(segs) >= 3 else ([None, prev_val, None, latest_val] if len(segs) == 2 else [None, None, None, latest_val]))
        cp_d = ([segs[-3][1].strftime("%m/%d"), prev_dt.strftime("%m/%d"), "", latest_dt.strftime("%m/%d")] if len(segs) >= 3 else (["", prev_dt.strftime("%m/%d"), "", latest_dt.strftime("%m/%d")] if len(segs) == 2 else ["", "", "", latest_dt.strftime("%m/%d")]))
        delta = latest_val - prev_val
        return {
            "curr": latest_val, "prev": prev_val,
            "delta": delta if math.isfinite(delta) else 0.0,
            "delta_pct": ((latest_val / prev_val - 1.0) * 100.0 if abs(prev_val) > 1e-9 else 0.0),
            "pos_pct": None, "latest_date": latest_dt.strftime("%m/%d"),
            "trail_vals": [v for v, _ in segs], "trail_dates": [d.strftime("%m/%d") for _, d in segs],
            "checkpoints": cps, "cp_dates": cp_d,
        }

    s = pd.to_numeric(df.loc[_us_trading_day_mask(df), col], errors="coerce").dropna() if not is_crypto else s_raw
    if len(s) < 6:
        s = s_raw
    end_idx = len(s) - 1
    steps = 0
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
    s_pos = s_raw.loc[:latest_dt].tail(pos_window_days)
    lo, hi = (float(s_pos.min()), float(s_pos.max())) if not s_pos.empty else (latest_val, latest_val)
    pos_pct = max(0.0, min(100.0, (latest_val - lo) / (hi - lo) * 100.0)) if hi > lo else 50.0
    delta = latest_val - prev_val
    delta_pct = (latest_val / prev_val - 1.0) * 100.0 if abs(prev_val) > 1e-9 else 0.0
    return {
        "curr": latest_val, "prev": prev_val,
        "delta": delta if math.isfinite(delta) else 0.0,
        "delta_pct": delta_pct if math.isfinite(delta_pct) else 0.0,
        "pos_pct": pos_pct, "latest_date": latest_dt.strftime("%m/%d"),
        "trail_vals": [float(v) for v in trail_slice.values if math.isfinite(float(v))],
        "trail_dates": [pd.Timestamp(d).strftime("%m/%d") for d in trail_slice.index],
        "checkpoints": [float(s.iloc[prev_idx]), float(s.iloc[mid_idx]), float(s.iloc[yest_idx]), latest_val],
        "cp_dates": [pd.Timestamp(s.index[prev_idx]).strftime("%m/%d"), pd.Timestamp(s.index[mid_idx]).strftime("%m/%d"), pd.Timestamp(s.index[yest_idx]).strftime("%m/%d"), latest_dt.strftime("%m/%d")],
    }


def _render_mini_sparkline_svg(vals: Optional[List[float]], color: str, width: int = 120, height: int = 26) -> str:
    clean = [float(v) for v in (vals or []) if v is not None and math.isfinite(float(v))]
    if len(clean) < 2:
        return ""
    lo, hi = min(clean), max(clean)
    span = hi - lo
    px_pad, py_top, py_bot = 3.0, 3.5, 3.0
    iw, ih = width - 2 * px_pad, height - py_top - py_bot
    pts = [
        f"{px_pad + (i / (len(clean) - 1)) * iw:.1f},{(py_top + ih / 2.0) if span <= 1e-9 else (py_top + (1.0 - (v - lo) / span) * ih):.1f}"
        for i, v in enumerate(clean)
    ]
    fx, fy = pts[0].split(",")
    lx, ly = pts[-1].split(",")
    base_y = height - py_bot
    area_pts = f"{fx},{base_y:.1f} " + " ".join(pts) + f" {lx},{base_y:.1f}"
    return (
        f'<svg class="cs-spark" viewBox="0 0 {width} {height}" preserveAspectRatio="none" aria-hidden="true">'
        f'<polygon fill="{color}" fill-opacity="0.14" points="{area_pts}" />'
        f'<polyline fill="none" stroke="{color}" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" points="{" ".join(pts)}" />'
        f'<circle cx="{lx}" cy="{ly}" r="2.6" fill="{color}" stroke="#080c14" stroke-width="0.8" />'
        f'</svg>'
    )


def _short_delta_label(delta_str: str) -> str:
    s = (delta_str or "").strip()
    for p in ("5日 ", "前月 "):
        if s.startswith(p):
            s = s[len(p):].strip()
    m_pct = re.search(r"([▲▼])\s*[+\-]?\d+(?:\.\d+)?\(([+\-]?\d+(?:\.\d+)?%)\)", s)
    return f"{m_pct.group(1)}{m_pct.group(2)}" if m_pct else s.replace("bps", "bp")


def _mk_metric_tile(
    name: str, val_str: str, pos_lbl: str, pos_cls: str,
    d_str: str, imp_lbl: str, imp_cls: str, imp_sgn: int,
    spark_vals: Optional[List[float]] = None, daily_row: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    tone_map = {"imp-bull": "is-bull", "imp-bear": "is-bear", "imp-warn": "is-warn", "imp-flat": "is-flat"}
    col_map = {"imp-bull": "#34d399", "imp-bear": "#f87171", "imp-warn": "#fbbf24", "imp-flat": "#94a3b8"}
    m_pct = re.search(r"(\d+)\s*%", pos_lbl or "")
    pos_pct = max(0, min(100, int(m_pct.group(1)))) if m_pct else None
    spark_svg = _render_mini_sparkline_svg(spark_vals, col_map.get(imp_cls, "#94a3b8")) if spark_vals else ""
    if pos_pct is not None:
        meter = f'<div class="cs-m-meter"><div class="cs-meter-track"><div class="cs-meter-fill {pos_cls}" style="width:{max(4, pos_pct)}%"></div></div><span class="cs-meter-lbl {pos_cls}">{html.escape(pos_lbl)}</span></div>'
    else:
        meter = f'<div class="cs-m-meter"><span class="cs-meter-tag {pos_cls}">{html.escape(pos_lbl)}</span><span class="cs-meter-hint">{html.escape(imp_lbl)}</span></div>'
    tip = html.escape(f"{name} {val_str} · {d_str} · {pos_lbl} · {imp_lbl}")
    return {
        "html": (
            f'<div class="cs-m-item {tone_map.get(imp_cls, "is-flat")}" title="{tip}">'
            f'<div class="cs-m-head"><div class="cs-m-id"><span class="cs-m-name">{html.escape(name)}</span><b class="cs-m-val">{html.escape(val_str)}</b></div>'
            f'<span class="cs-chg-pill {imp_cls}">{html.escape(_short_delta_label(d_str))}</span></div>'
            f'<div class="cs-m-vis">{spark_svg}{meter}</div></div>'
        ),
        "impact_sign": imp_sgn,
        "daily_row": daily_row,
    }


def compute_macro_causal_cycle_forecast(
    radar: Optional[SpatiotemporalRadarSnapshot],
    macro_snap: Any = None,
    vix_snap: Any = None,
) -> Dict[str, Any]:
    """5-Link Structural Macro Causal Chain Engine (Crypto / US Macro only)."""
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
    us2y = float(radar.us2y_yield)
    hike_spd = float(radar.fed_hike_spread)
    tnx_10y = float(comps.get("^TNX", {}).get("close")) if (isinstance(comps, dict) and comps.get("^TNX", {}).get("close") is not None) else (us2y + t10y2y)
    real10 = float(radar.us10y_real_yield)
    real10_chg20 = float(last_r.get("real10_chg20", 0.0)) if hasattr(last_r, "get") else 0.0
    fw_6m = float(radar.fed_watch.six_m_hikes_priced) if radar.fed_watch else (hike_spd / 0.25)

    dxy = float(radar.dxy_close)
    dxy_pos120 = float(radar.dxy_pos120)
    hy_oas = float(radar.hy_credit_spread)
    hy_vs_ma60 = float(radar.hy_vs_ma60)
    vix_close = float(getattr(vix_snap, "close", 18.0)) if vix_snap is not None else 18.0

    # BTC live price (matching Hero!) + T-1 daily close clearly distinguished
    btc_t1_close = float(radar.btc_close_lag1)
    btc_display_px = float(radar.btc_live_price) if (radar.btc_live_price and radar.btc_live_price > 0) else btc_t1_close
    btc_pos120 = float(radar.btc_pos120)
    btc_ret20 = float(radar.btc_ret20_pct)

    # Link 1: Source Inflation (mutually exclusive infl_hot vs infl_cool + unified WTI helper!)
    wti_status_zh, wti_b_cls, _, wti_exp_zh = classify_wti_tone(wti_oil, oil_from_hi60, oil_from_lo60)
    infl_hot = (wti_oil >= 85.0) or (oil_from_lo60 >= 15.0 and wti_oil >= 78.0) or (cpi_yoy >= 3.4 and t5yie >= 2.30)
    infl_cool = (not infl_hot) and ((oil_from_hi60 <= -12.0 and wti_oil < 80.0) or (wti_oil <= 72.0) or (t5yie <= 2.20))

    if infl_hot:
        l1_cls, l1_st, l1_ded = "badge-red", "🔴 源頭偏熱", wti_exp_zh
        cool_reason_zh = ""
    elif infl_cool:
        l1_cls, l1_st = "badge-green", "🟢 源頭已降溫"
        if oil_from_hi60 <= -12.0:
            cool_reason_zh = f"WTI 自 60 日高點跌 {oil_from_hi60:.1f}% 至 ${wti_oil:.1f}"
        elif wti_oil <= 72.0:
            cool_reason_zh = f"WTI 處於溫和低位 ${wti_oil:.1f}"
        else:
            cool_reason_zh = f"5Y 通膨預期回落至 {t5yie:.2f}%"
        l1_ded = f"{cool_reason_zh}，預告未來 1~2 月 CPI 壓力緩解。"
    else:
        l1_cls, l1_st, l1_ded = wti_b_cls, wti_status_zh, wti_exp_zh
        cool_reason_zh = f"5Y 通膨預期 {t5yie:.2f}% / WTI ${wti_oil:.1f}"

    # Link 2: Labor & Yield Curve (unified polarity with hot inflation!)
    jobs_firm = (unrate <= 4.3) and (nfp_3m >= 35.0)
    if infl_hot and jobs_firm:
        l2_cls, l2_st = "badge-red", "🔴 偏緊撐高息"
        l2_ded = f"通膨仍熱搭配失業率 {unrate:.1f}%、非農 {nfp_3m:+.0f}k，強就業支撐 Fed 維持高利率。"
    elif nfp_3m < 10.0 or unrate >= 4.4:
        l2_cls, l2_st = "badge-green", "🟢 轉弱逼降息"
        l2_ded = f"非農降至 {nfp_3m:+.0f}k／失業率升至 {unrate:.1f}%，景氣降溫將促使 Fed 轉鴿。"
    else:
        l2_cls, l2_st = "badge-amber", "🟡 穩健偏緊"
        l2_ded = f"非農 {nfp_3m:+.0f}k、失業率 {unrate:.1f}%，就業尚未顯著轉弱，暫難逼出急降息。"

    # Link 3: Treasury Yields
    fed_tight = (hike_spd >= 0.15) or (real10 >= 2.25)
    fed_ease = (hike_spd <= -0.15) or (real10_chg20 <= -0.12)
    if hike_spd >= 0.15 or real10 >= 2.35:
        l3_cls, l3_st = "badge-red", "🔴 高息壓估值"
        l3_ded = f"10Y實質 {real10:.2f}%＋2Y-FF {hike_spd:+.2f}% 高企，墊高 BTC/ETH 等風險資產機會成本。"
    elif fed_ease:
        l3_cls, l3_st = "badge-green", "🟢 殖利率轉鬆"
        l3_ded = f"2Y-FF {hike_spd:+.2f}% 邁向寬鬆定價、實質利率回落，流動性壓力減輕。"
    else:
        l3_cls, l3_st = "badge-amber", "🟡 利率觀望"
        l3_ded = "美債殖利率處過渡區，等待下波通膨與就業數據。"

    # Link 4: Dollar DXY x Credit / VIX
    if dxy_pos120 >= 0.72 or hy_vs_ma60 >= 0.15 or vix_close >= 24.0:
        l4_cls, l4_st = "badge-red", "🔴 強美元偏緊"
        l4_ded = f"強美元 DXY ({dxy:.1f}) 疊加 HY 利差 {hy_oas:.2f}%，壓抑風險資產反彈延續性。"
    elif dxy_pos120 <= 0.35 and hy_vs_ma60 <= 0.0 and vix_close < 20.0:
        l4_cls, l4_st = "badge-green", "🟢 流動性順風"
        l4_ded = f"弱美元 ({dxy:.1f})＋信用利差平穩，資金環境有利幣圈趨勢。"
    else:
        l4_cls, l4_st = "badge-amber", "🟡 流動性中性"
        l4_ded = f"DXY 位階 {dxy_pos120*100:.0f}%、VIX {vix_close:.1f}，尚無極端失血或放水。"

    # Link 5: Cycle Playbook (aligned with BTC live position & v3 thresholds)
    if infl_hot and jobs_firm and fed_tight and btc_pos120 >= 0.50:
        stage_code, stage_label_zh, stage_badge_cls = "TOP_SHORT_CYCLE", "🟥 劇本：高位築頂・緊縮逆風期", "badge-red"
        l5_cls, l5_st = "badge-red", "🔴 高位風險區"
        l5_ded = f"BTC 位階 {btc_pos120*100:.0f}% 遇上緊縮共振，順勢空單具較佳延續力。"
        narrative_zh = f"緊縮築頂劇本：油價與通膨預期偏熱、就業仍緊撐住 Fed 高息，10Y 實質利率 ({real10:.2f}%) 與美元 ({dxy:.1f}) 同步施壓。"
        puzzle_title_zh = "緊縮反轉觀察拼圖"
        puzzle_pills = [
            (f"🔥 1. 源頭偏熱（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-red"),
            (f"🔥 2. 強就業撐高息（非農 {nfp_3m:+.0f}k · 2Y-FF {hike_spd:+.2f}%）", "badge-red"),
            ("⏳ 3. 等油價跌回高點 -12% 或 10Y 實質轉跌", "badge-slate"),
        ]
        front_run_note_zh = "市場對通膨重燃高度敏感，重磅數據前易偏謹慎；若數據再超預期，空方較具延續力。"
    elif infl_cool and fed_tight and btc_pos120 <= 0.30:
        stage_code, stage_label_zh, stage_badge_cls = "LATE_BEAR_COOLING", "🟧 劇本：緊縮主跌末段・源頭降溫", "badge-amber"
        l5_cls, l5_st = "badge-cyan", "🟠 低位待反轉"
        l5_ded = f"BTC 位於低位 ({btc_pos120*100:.0f}%、20日 {btc_ret20:+.1f}%)；債市仍反映高息，觀察築底拼圖。"
        narrative_zh = f"{cool_reason_zh}，但 10Y 實質利率 ({real10:.2f}%) 與強美元 DXY ({dxy:.1f}) 仍在滯後收水。低位追空勝率遞減，留意 3 塊反轉拼圖。"
        puzzle_title_zh = "下一輪築底反轉 3 塊拼圖"
        puzzle_pills = [
            (f"✅ 1. 源頭降溫（{cool_reason_zh}）", "badge-green"),
            (f"🟡 2. 就業觀察（非農 {nfp_3m:+.0f}k · 失業率 {unrate:.1f}%）", "badge-amber"),
            ("⏳ 3. 等債市放手（10Y實質 <2.25% · 2Y-FF <+0.35%）", "badge-slate"),
        ]
        front_run_note_zh = f"大局處緊縮主跌末段（BTC 120日位階 {btc_pos120*100:.0f}%），若數據未超預期惡化，易觸發空頭回補。"
    elif infl_cool and fed_ease and btc_pos120 <= 0.55:
        stage_code, stage_label_zh, stage_badge_cls = "BOTTOM_LONG_CYCLE", "🟩 劇本：低位築底・寬鬆順風", "badge-green"
        l5_cls, l5_st = "badge-green", "🟢 底部順風區"
        l5_ded = f"BTC 位階 {btc_pos120*100:.0f}% 搭配通膨降溫與寬鬆定價。"
        narrative_zh = f"通膨降溫且債市邁向寬鬆定價（2Y-FF {hike_spd:+.2f}%、10Y實質 {real10:.2f}%），對 BTC/ETH 多單較有利。"
        puzzle_title_zh = "多頭健康檢查"
        puzzle_pills = [
            (f"✅ 1. 通膨受控（WTI ${wti_oil:.1f} · T5Y {t5yie:.2f}%）", "badge-green"),
            (f"✅ 2. 債市轉鬆（2Y-FF {hike_spd:+.2f}%）", "badge-green"),
            (f"👀 3. 確認 HY 利差平穩 ({hy_oas:.2f}%)", "badge-cyan"),
        ]
        front_run_note_zh = "大局偏寬鬆順風，數據符合或低於預期較易延續多頭。"
    else:
        stage_code, stage_label_zh, stage_badge_cls = "TRANSITION_CYCLE", "⚖️ 劇本：大週期過渡平衡期", "badge-slate"
        l5_cls, l5_st = "badge-slate", "⚪ 中段觀望"
        l5_ded = f"BTC 120日位階 {btc_pos120*100:.0f}%（20日 {btc_ret20:+.1f}%），宏觀未形成極端單邊共振。"
        narrative_zh = "通膨源頭、就業與美債定價尚未形成單邊共振，嚴格依賴 BTC 動態箱體與 ETH V1 技術確認進出場。"
        puzzle_title_zh = "下個單邊大週期觀察拼圖"
        puzzle_pills = [
            (f"① 源頭：WTI ${wti_oil:.1f}（≥$85 偏熱／≤$72 降溫）", "badge-slate"),
            (f"② 美債：10Y實質 {real10:.2f}%（<2.25% 寬鬆）", "badge-slate"),
            (f"③ 美元：DXY {dxy:.1f}（位階 {dxy_pos120*100:.0f}%）", "badge-slate"),
        ]
        front_run_note_zh = "大局處過渡期，重磅數據前市場傾向壓縮波動等待表態。"

    def _mk_pos(pct: Optional[float]) -> Tuple[str, str]:
        if pct is None or not math.isfinite(pct):
            return "中位", "pos-mid"
        return (f"高位 {pct:.0f}%", "pos-hi") if pct >= 70 else ((f"低位 {pct:.0f}%", "pos-lo") if pct <= 30 else (f"中位 {pct:.0f}%", "pos-mid"))

    def _mk_row(step_tag: str, name: str, s_info: Dict[str, Any], fmt_fn, d_str: str, d_cls: str, p_lbl: str, p_cls: str, imp_lbl: str, imp_cls: str) -> Dict[str, Any]:
        cps = s_info.get("checkpoints", [None, None, None, None])
        cpd = s_info.get("cp_dates", ["", "", "", ""])
        return {
            "step_tag": step_tag, "name": name,
            "cps": [fmt_fn(v) if (v is not None and math.isfinite(float(v))) else "—" for v in cps],
            "cp_dates": list(cpd), "delta_str": d_str, "delta_cls": d_cls,
            "pos_label": p_lbl, "pos_cls": p_cls, "imp_label": imp_lbl, "imp_cls": imp_cls,
        }

    def _series_tile(step_tag: str, tile_name: str, row_name: str, col: str, val_fmt, val: float, *, is_monthly: bool = False, is_crypto: bool = False, hi_bear: bool = True, eps: float = 0.03, th_bull: float = -0.05, th_bear: float = 0.05, pct_mode: bool = False, pos_override: Optional[float] = None) -> Dict[str, Any]:
        si = _extract_series_change_and_pos(st_df, col, is_monthly=is_monthly, is_crypto=is_crypto, lookback_obs=5, pos_window_days=120 if is_crypto else 180)
        p_lbl, p_cls = _mk_pos(pos_override if pos_override is not None else si["pos_pct"])
        d_val = (si["delta_pct"] if pct_mode else si["delta"]) or 0.0
        pfx = "前月" if is_monthly else "5日"
        if abs(d_val) < eps:
            d_str, d_cls, imp_lbl, imp_cls, sgn = f"{pfx} 持平", "muted", "持平·中性", "imp-flat", 0
        else:
            arr = "▲" if d_val > 0 else "▼"
            d_str = f"{pfx} {arr}{d_val:+.1f}%" if pct_mode else f"{pfx} {arr}{d_val:+.2f}"
            is_bear = (d_val >= th_bear) if hi_bear else (d_val <= th_bull)
            is_bull = (d_val <= th_bull) if hi_bear else (d_val >= th_bear)
            if is_bear:
                d_cls, imp_lbl, imp_cls, sgn = "neg", "劣化·偏空", "imp-bear", -1
            elif is_bull:
                d_cls, imp_lbl, imp_cls, sgn = "pos", "緩和·偏多", "imp-bull", 1
            else:
                d_cls, imp_lbl, imp_cls, sgn = "muted", "小幅波動", "imp-flat", 0
        return _mk_metric_tile(
            tile_name, val_fmt(val), p_lbl, p_cls, d_str, imp_lbl, imp_cls, sgn,
            spark_vals=si["trail_vals"],
            daily_row=_mk_row(step_tag, row_name, si, val_fmt, d_str, d_cls, p_lbl, p_cls, imp_lbl, imp_cls),
        )

    l1_items = [
        _series_tile("①", "WTI原油", "WTI原油(FRED)", "DCOILWTICO", lambda v: f"${v:.1f}", wti_oil, hi_bear=True, eps=0.4, th_bull=-2.0, th_bear=2.0, pct_mode=True, pos_override=float(radar.oil_pct252) * 100.0),
        _series_tile("①", "CPI年增", "CPI年增(月)", "cpi_yoy", lambda v: f"{v:.2f}%", cpi_yoy, is_monthly=True, hi_bear=True, eps=0.01, th_bull=-0.05, th_bear=0.05),
        _series_tile("①", "5Y通膨", "5Y通膨預期", "T5YIE", lambda v: f"{v:.2f}%", t5yie, hi_bear=True, eps=0.01, th_bull=-0.03, th_bear=0.03),
    ]
    l2_items = [
        _series_tile("②", "非農3均", "非農3月均(月)", "nfp_3m", lambda v: f"{v:+.0f}k", nfp_3m, is_monthly=True, hi_bear=infl_hot, eps=1.0, th_bull=-15.0, th_bear=15.0),
        _series_tile("②", "失業率", "失業率(月)", "unrate", lambda v: f"{v:.1f}%", unrate, is_monthly=True, hi_bear=False, eps=0.02, th_bull=-0.08, th_bear=0.08),
        _series_tile("②", "10Y-2Y", "10Y-2Y利差", "T10Y2Y", lambda v: f"{v:+.2f}%", t10y2y, hi_bear=False, eps=0.01, th_bull=-0.04, th_bear=0.04),
    ]
    l3_items = [
        _series_tile("③", "2Y-FF", "2Y-FF利差", "fed_hike_spread", lambda v: f"{v:+.2f}%", hike_spd, hi_bear=True, eps=0.01, th_bull=-0.03, th_bear=0.03),
        _series_tile("③", "10Y名目", "10Y名目利率", "DGS10", lambda v: f"{v:.2f}%", tnx_10y, hi_bear=True, eps=0.01, th_bull=-0.04, th_bear=0.04),
        _series_tile("③", "10Y實質", "10Y實質利率", "DFII10", lambda v: f"{v:.2f}%", real10, hi_bear=True, eps=0.01, th_bull=-0.03, th_bear=0.03),
    ]
    # Add CME tile cleanly
    cme_d = float(radar.fed_watch.five_d_chg_bps) if radar.fed_watch else 0.0
    cme_cls = "imp-bear" if cme_d >= 3 else ("imp-bull" if cme_d <= -3 else "imp-flat")
    cme_pos = ("鷹派高位", "pos-hi") if fw_6m >= 0.5 else (("降息低位", "pos-lo") if fw_6m <= -0.5 else ("觀望中位", "pos-mid"))
    l3_items.append(_mk_metric_tile(
        "CME半年", f"{fw_6m:+.1f}碼", cme_pos[0], cme_pos[1],
        f"5日 {cme_d:+.1f}bps" if radar.fed_watch else "無報價",
        "轉鷹·偏空" if cme_d >= 3 else ("轉鴿·偏多" if cme_d <= -3 else "持平"),
        cme_cls, -1 if cme_d >= 3 else (1 if cme_d <= -3 else 0),
        spark_vals=([fw_6m - cme_d / 25.0, fw_6m] if radar.fed_watch else None),
    ))
    l4_items = [
        _series_tile("④", "美元DXY", "美元指數 DXY", "dxy", lambda v: f"{v:.1f}", dxy, hi_bear=True, eps=0.05, th_bull=-0.35, th_bear=0.35, pct_mode=True, pos_override=dxy_pos120 * 100.0),
        _series_tile("④", "HY利差", "HY信用利差", "BAMLH0A0HYM2", lambda v: f"{v:.2f}%", hy_oas, hi_bear=True, eps=0.01, th_bull=-0.06, th_bear=0.06),
        _mk_metric_tile(
            "恐慌VIX", f"{vix_close:.1f}",
            *_mk_pos(float(getattr(vix_snap, "pos120", 0.5)) * 100.0 if vix_snap else 50.0),
            f"5日 {float(getattr(vix_snap, 'roc5_pct', 0.0)):+.1f}%" if vix_snap else "—",
            "升溫·偏空" if (vix_snap and vix_snap.roc5_pct >= 6) else ("回落·偏多" if (vix_snap and vix_snap.roc5_pct <= -6) else "持平"),
            "imp-bear" if (vix_snap and vix_snap.roc5_pct >= 6) else ("imp-bull" if (vix_snap and vix_snap.roc5_pct <= -6) else "imp-flat"),
            -1 if (vix_snap and vix_snap.roc5_pct >= 6) else (1 if (vix_snap and vix_snap.roc5_pct <= -6) else 0),
            spark_vals=list(getattr(vix_snap, "recent_vals", []) or []) if vix_snap else None,
        ),
    ]
    # Link 5 uses live BTC price clearly labeled vs T-1 settled close!
    btc_si = _extract_series_change_and_pos(st_df, "close", is_crypto=True, lookback_obs=5, pos_window_days=120)
    btc_dp = btc_si["delta_pct"] or 0.0
    btc_lbl = f"BTC 現價" if (radar.btc_live_price and radar.btc_live_price > 0) else "BTC (T-1)"
    btc_imp = "imp-bull" if btc_dp >= 2.5 else ("imp-bear" if btc_dp <= -2.5 else "imp-flat")
    l5_items = [
        _mk_metric_tile(
            btc_lbl, f"${btc_display_px:,.0f}", *_mk_pos(btc_pos120 * 100.0),
            f"5日 {btc_dp:+.1f}%", f"昨日收盤 ${btc_t1_close:,.0f}", btc_imp,
            1 if btc_dp >= 2.5 else (-1 if btc_dp <= -2.5 else 0),
            spark_vals=btc_si["trail_vals"],
            daily_row=_mk_row("⑤", f"BTC 1D(T-1) / 現價 ${btc_display_px:,.0f}", btc_si, lambda v: f"${v:,.0f}", f"5日 {btc_dp:+.1f}%", "pos" if btc_dp >= 2.5 else ("neg" if btc_dp <= -2.5 else "muted"), *_mk_pos(btc_pos120 * 100.0), "偏多" if btc_dp >= 2.5 else ("偏空" if btc_dp <= -2.5 else "震盪"), btc_imp),
        ),
    ]
    nq_val = float(comps.get("NQ=F", {}).get("close")) if (isinstance(comps, dict) and comps.get("NQ=F", {}).get("close") is not None) else None
    if nq_val is not None:
        l5_items.append(_series_tile("⑤", "納指NQ", "納指 NQ=F", "nq_close", lambda v: f"{v:,.0f}", nq_val, hi_bear=False, eps=0.2, th_bull=-1.2, th_bear=1.2, pct_mode=True))

    def _mk_link(title: str, b_cls: str, st_zh: str, items: List[Dict[str, Any]], ded: str) -> Dict[str, Any]:
        bn = sum(1 for x in items if x["impact_sign"] > 0)
        rn = sum(1 for x in items if x["impact_sign"] < 0)
        tone = "step-bull" if bn > rn else ("step-bear" if rn > bn else ("step-mix" if (bn and rn) else "step-flat"))
        return {
            "step": title, "badge_cls": b_cls, "status_zh": st_zh, "step_tone_cls": tone,
            "metrics_html": f'<div class="cs-m-list">{"".join(x["html"] for x in items)}</div>',
            "deduction_zh": ded,
        }

    links = [
        _mk_link("① 源頭物價", l1_cls, l1_st, l1_items, l1_ded),
        _mk_link("② 就業景氣", l2_cls, l2_st, l2_items, l2_ded),
        _mk_link("③ 美債利率", l3_cls, l3_st, l3_items, l3_ded),
        _mk_link("④ 美元流動性", l4_cls, l4_st, l4_items, l4_ded),
        _mk_link("⑤ 資產位階", l5_cls, l5_st, l5_items, l5_ded),
    ]

    all_items = l1_items + l2_items + l3_items + l4_items + l5_items
    dt_rows_html = []
    for it in all_items:
        dr = it.get("daily_row")
        if not dr:
            continue
        cells = "".join(
            f'<td class="cdt-cp" data-label="{lbl}"><span class="cdt-val">{html.escape(dr["cps"][i])}</span>'
            f'{f"<span class=cdt-dt>{html.escape(dr[chr(99)+chr(112)+chr(95)+chr(100)+chr(97)+chr(116)+chr(101)+chr(115)][i])}</span>" if dr["cp_dates"][i] else ""}</td>'
            for i, lbl in enumerate(("5日前/2月前", "2~3日前/前月", "前1日", "最新"))
        )
        dt_rows_html.append(
            f'<tr><td class="cdt-name span-2" data-label="指標"><span class="cdt-step">{html.escape(dr["step_tag"])}</span>{html.escape(dr["name"])}</td>'
            f'{cells}<td class="cdt-delta {dr["delta_cls"]}" data-label="變化">{html.escape(dr["delta_str"])}</td>'
            f'<td class="cdt-pos" data-label="位階"><span class="cs-pos-pill {dr["pos_cls"]}">{html.escape(dr["pos_label"])}</span></td>'
            f'<td class="cdt-imp span-2" data-label="判讀"><span class="cs-imp {dr["imp_cls"]}">{html.escape(dr["imp_label"])}</span></td></tr>'
        )
    daily_table_html = (
        f'<details class="chain-daily-drawer"><summary>📅 展開 {len(dt_rows_html)} 項總經指標近 5 日對照表</summary>'
        f'<div class="chain-daily-table-wrap"><table class="chain-daily-table resp-table">'
        f'<thead><tr><th>環節 / 指標</th><th>5日前/2月前</th><th>2~3日前/前月</th><th>前1日</th><th>最新</th><th>變化</th><th>位階</th><th>影響</th></tr></thead>'
        f'<tbody>{"".join(dt_rows_html)}</tbody></table></div></details>'
    ) if dt_rows_html else ""

    return {
        "stage_code": stage_code, "stage_label_zh": stage_label_zh, "stage_badge_cls": stage_badge_cls,
        "links": links, "narrative_zh": narrative_zh, "puzzle_title_zh": puzzle_title_zh,
        "puzzle_pills": puzzle_pills, "front_run_note_zh": front_run_note_zh,
        "daily_table_html": daily_table_html,
    }


# ==============================================================================
# Missing-Month-Safe Inflation Event Pre-Estimate (Uses In-Memory FRED Map!)
# ==============================================================================

def _pad_range(lo_r: float, hi_r: float, step: float = 0.1) -> Tuple[float, float]:
    if abs(hi_r - lo_r) < 0.05:
        lo_r = round(max(0.0, lo_r - step), 1)
        hi_r = round(hi_r + step, 1)
    return lo_r, hi_r


def compute_inflation_event_preestimate(
    ev_title_zh: str,
    ev_title_en: str,
    ev_forecast: str,
    ev_previous: str,
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
) -> Optional[Dict[str, Any]]:
    """Quant pre-estimate using `.asfreq('MS')` before YoY/MoM so missing months (e.g. Oct 2025) never invert trends."""
    combo = f"{ev_title_en} {ev_title_zh}"
    if not re.search(r"Core PCE|PCE Price|Core CPI|\bCPI\b|Inflation Rate", combo, re.I):
        return None
    fc_val = parse_numeric_prefix(ev_forecast)
    prev_val = parse_numeric_prefix(ev_previous)
    if prev_val is None and fc_val is None:
        return None

    fmap = getattr(radar, "fred_series_map", {}) if radar is not None else {}

    def _get_series(name: str) -> pd.Series:
        s = fmap.get(name)
        if s is not None and not s.empty:
            return s
        p = FRED_CACHE_DIR / f"{name}.csv"
        return _read_fred_csv(p, name) if p.exists() else pd.Series(dtype=float)

    def _ms(s: pd.Series) -> pd.Series:
        s = s.dropna()
        if s.empty:
            return s
        return s[~s.index.duplicated(keep="last")].sort_index().asfreq("MS")

    try:
        core_s = _ms(_get_series("CPILFESL"))
        cpi_s = _ms(_get_series("CPIAUCSL"))
        oil_s = _get_series("DCOILWTICO")
        if core_s.empty or cpi_s.empty or oil_s.empty:
            return None
        core_yoy = ((core_s / core_s.shift(12) - 1.0) * 100.0).dropna()
        core_mom = ((core_s / core_s.shift(1) - 1.0) * 100.0).dropna()
        cpi_yoy = ((cpi_s / cpi_s.shift(12) - 1.0) * 100.0).dropna()
        cpi_mom = ((cpi_s / cpi_s.shift(1) - 1.0) * 100.0).dropna()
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

    # Use latest available oil monthly delta (reflects upcoming release better than stale prior month!)
    oil_latest_m = float(oil_m.iloc[-1])
    oil_prev_m = float(oil_m.iloc[-2])
    oil_m_chg = ((oil_latest_m / oil_prev_m - 1.0) * 100.0) if oil_prev_m > 0 else 0.0
    data_month_zh = f"{core_yoy.index[-1].month} 月"

    base_prev = prev_val if prev_val is not None else (fc_val or 0.0)
    base_fc = fc_val if fc_val is not None else base_prev

    if is_core and is_pce and not is_mom:
        core_delta = c_y_now - c_y_prev
        oil_adj = -0.02 if (oil_m_chg <= -8.0 and c_m_now < c_m_prev) else (0.03 if (oil_m_chg >= 8.0 and c_m_now > c_m_prev) else 0.0)
        est_val = base_prev + core_delta + oil_adj
        lo_r, hi_r = _pad_range(round(est_val - 0.05, 1), round(est_val + 0.05, 1))
        title_zh = f"🛢️ 油價 × 核心CPI 量化預估（對照 {data_month_zh} 核心年增）"
        oil_link_zh = f"核心 CPI 年增 {c_y_now:.2f}%（前月 {c_y_prev:.2f}%，Δ{core_delta:+.2f}%），核心月增 {c_m_now:+.2f}%；最新 WTI 月均 ${oil_prev_m:.1f} → ${oil_latest_m:.1f}（{oil_m_chg:+.1f}%）。"
        tail_note = "須防醫療與核心服務細項波動。"
    elif is_core and is_pce and is_mom:
        est_val = max(0.0, c_m_now * 0.85)
        lo_r, hi_r = _pad_range(round(max(0.0, est_val - 0.05), 1), round(est_val + 0.05, 1))
        title_zh = f"🛢️ 核心 PCE 月增量化預估（參考 {data_month_zh} 核心 CPI）"
        oil_link_zh = f"參考最新核心 CPI 月增 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%）及 WTI 月均變化 {oil_m_chg:+.1f}%。"
        tail_note = "單月細項噪音較大。"
    elif (not is_core) and (not is_mom):
        h_delta = h_y_now - h_y_prev
        oil_dir_adj = 0.10 if oil_m_chg >= 8.0 else (-0.10 if oil_m_chg <= -8.0 else 0.0)
        est_val = base_prev + (h_delta * 0.6) + oil_dir_adj
        lo_r, hi_r = _pad_range(round(est_val - 0.1, 1), round(est_val + 0.1, 1))
        title_zh = "🛢️ 油價傳導量化預估（整體通膨年增）"
        oil_link_zh = f"已修正缺月對齊：最新整體 CPI 年增 {h_y_now:.2f}%（前月 {h_y_prev:.2f}%，Δ{h_delta:+.2f}%）；最新 WTI 月均 ${oil_prev_m:.1f} → ${oil_latest_m:.1f}（{oil_m_chg:+.1f}%）。"
        tail_note = "能源價格波動大，實際值可能出現 ±0.1% 意外差。"
    elif (not is_core) and is_mom:
        est_val = h_m_now * 0.5 + (0.015 * oil_m_chg)
        lo_r, hi_r = _pad_range(round(est_val - 0.1, 1), round(est_val + 0.1, 1))
        title_zh = "🛢️ 油價傳導量化預估（整體通膨月增）"
        oil_link_zh = f"最新整體 CPI 月增 {h_m_now:+.2f}% 疊加最新 WTI 月均變化 {oil_m_chg:+.1f}%。"
        tail_note = "汽油與食品單月波動可能造成短線插針。"
    elif is_core and not is_mom:
        est_val = c_y_now + (0.05 if (oil_m_chg >= 8.0 and c_m_now > c_m_prev) else (-0.05 if (oil_m_chg <= -8.0 and c_m_now < c_m_prev) else 0.0))
        lo_r, hi_r = _pad_range(round(est_val - 0.05, 1), round(est_val + 0.05, 1))
        title_zh = "🛢️ 油價 × 核心趨勢預估（核心 CPI 年增）"
        oil_link_zh = f"最新核心 CPI 年增 {c_y_now:.2f}%（月增 {c_m_now:+.2f}%），WTI 月均變化 {oil_m_chg:+.1f}%。"
        tail_note = "房租與核心服務黏性為主要變數。"
    else:
        est_val = c_m_now + (0.03 if oil_m_chg >= 10.0 else (-0.03 if oil_m_chg <= -10.0 else 0.0))
        lo_r, hi_r = _pad_range(round(max(0.0, est_val - 0.05), 1), round(est_val + 0.05, 1))
        title_zh = "🛢️ 油價 × 核心趨勢預估（核心 CPI 月增）"
        oil_link_zh = f"最新核心 CPI 月增 {c_m_now:+.2f}%（前月 {c_m_prev:+.2f}%），搭配最新 WTI 月均變化 {oil_m_chg:+.1f}% 推估。"
        tail_note = "單月細項噪音大，公布後仍以 4H 收盤確認方向。"

    range_str = f"{lo_r:.1f}% ～ {hi_r:.1f}%"
    est_str = f"{est_val:+.2f}%" if is_mom else f"{est_val:.2f}%"
    diff = est_val - base_fc
    if diff <= -0.08:
        lean_lbl, lean_cls, lean_short = "🟢 傾向低於預期", "badge-green", f"低於預期 {base_fc:.1f}%"
    elif diff <= -0.02:
        lean_lbl, lean_cls, lean_short = "🟢 傾向符合～略低", "badge-cyan", f"符合～略低 {base_fc:.1f}%"
    elif diff >= 0.08:
        lean_lbl, lean_cls, lean_short = "🔴 傾向高於預期", "badge-red", f"高於預期 {base_fc:.1f}%"
    elif diff >= 0.02:
        lean_lbl, lean_cls, lean_short = "🟡 傾向符合～略高", "badge-amber", f"符合～略高 {base_fc:.1f}%"
    else:
        lean_lbl, lean_cls, lean_short = "🟡 緊貼市場預期", "badge-amber", f"緊貼預期 {base_fc:.1f}%"

    return {
        "title_zh": title_zh,
        "range_str": range_str,
        "est_str": est_str,
        "lean_lbl": lean_lbl,
        "lean_cls": lean_cls,
        "oil_link_zh": oil_link_zh,
        "verdict_zh": f"量化推估落點約 {est_str}（區間 {range_str}），對比預期 {ev_forecast}（前值 {ev_previous}）偏向「{lean_short}」；{tail_note}",
    }


def build_macro_context(
    now_utc: datetime,
    macro_snap: Any,
    radar_snap: SpatiotemporalRadarSnapshot,
    vix_snap: Optional[VixSnapshot],
    bar_4h_tw: str,
) -> Dict[str, Any]:
    """Single-pass macro context computed ONCE per run and shared by all renderers + notifications."""
    bias_info = compute_macro_bias_and_delta(radar_snap, macro_snap, vix_snap, now_utc=now_utc, bar_key=bar_4h_tw)
    causal_chain = compute_macro_causal_cycle_forecast(radar_snap, macro_snap=macro_snap, vix_snap=vix_snap)
    return {
        "bias_info": bias_info,
        "causal_chain": causal_chain,
        "bar_4h_tw": bar_4h_tw,
    }
