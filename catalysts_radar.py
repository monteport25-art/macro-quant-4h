"""BTC/ETH/MARKET 6-pillar catalyst radar & Tier-2 OKX/Binance microstructure detector.

Fixes from legacy `quant_extras.py`:
  - Removes 10 unused altcoin configs (keeps strictly BTC, ETH, MARKET)
  - Fixes false-bullish polarity on `spot ETF` losses & `will not approve` headlines
  - Classifies headlines BEFORE truncating to top 6 so HIGH catalysts are never buried
  - Writes `coin_catalysts_cache.json` ONCE (after translation) with 12h TTL fallback
  - Uses thread-local `with requests.Session()` in every worker thread (thread-safe, zero leaks)
  - Uses timestamp-matched OKX OI deltas (15m / 1h) instead of blind `pts[-4]`/`pts[-13]`
  - Parameterizes `break_buf_pct` and exposes `has_flow_warning` for UI consistency
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote as url_quote

import numpy as np
import pandas as pd
import requests

from macro_data import FRED_CACHE_DIR, TW_TZ, UTC_TZ

logger = logging.getLogger("macro_quant")


@dataclass(frozen=True)
class CoinCatalystItem:
    symbol: str
    published_utc: datetime
    published_tw_str: str
    title: str
    source: str
    url: str
    category: str
    category_zh: str
    impact: str            # BULLISH | BEARISH | NEUTRAL
    impact_zh: str
    impact_cls: str
    age_hours: float
    severity: str = "MEDIUM"
    pillar_zh: str = ""
    item_id: str = ""
    title_zh: str = ""


@dataclass(frozen=True)
class CoinCatalystProfile:
    symbol: str
    name_zh: str
    tokenomics_note_zh: str
    items: List[CoinCatalystItem]
    net_bias: str
    net_bias_zh: str
    net_bias_cls: str
    headline_summary_zh: str
    has_urgent_72h: bool


@dataclass(frozen=True)
class CoinCatalystRadarSnapshot:
    fetched_at_utc: datetime
    source: str
    profiles: Dict[str, CoinCatalystProfile]
    total_hits: int
    urgent_count: int
    breaking_24h: List[CoinCatalystItem] = field(default_factory=list)


COIN_CATALYST_CONFIGS: Dict[str, Dict[str, Any]] = {
    "BTC": {
        "name_zh": "比特幣 Bitcoin",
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
        "tokenomics_note_zh": "總量上限 2,100 萬枚｜追蹤 6 大催化：協議/抗量子共識、現貨 ETF 與儲備、政府/巨鯨拋壓、監管立法、清算軋空、地緣突發",
    },
    "ETH": {
        "name_zh": "以太坊 Ethereum",
        "queries": [
            "(\"Ethereum\" OR \"ETH\") (upgrade OR quantum OR EIP OR Pectra OR Fusaka OR Hegota OR Vitalik OR Buterin OR staking OR Lido OR slashing OR consensus) when:4d",
            "(\"Ethereum\" OR \"ETH\") (\"ETF inflow\" OR \"ETF outflow\" OR \"spot ETF\" OR BlackRock OR SEC OR hack OR exploit OR liquidation OR \"short squeeze\") when:4d",
        ],
        "extra_rss": [
            ("Ethereum Blog [一級]", "https://blog.ethereum.org/feed.xml", r"\b(upgrade|mainnet|quantum|post-quantum|hegota|fusaka|pectra|glamsterdam|consensus|slashing|eip-\d+|security|vulnerability|hard\s*fork)\b"),
            ("EthMagicians [一級]", "https://ethereum-magicians.org/latest.rss", r"\b(upgrade|mainnet|quantum|post-quantum|hegota|fusaka|pectra|glamsterdam|consensus|slashing|eip-\d+|hard\s*fork)\b"),
        ],
        "match_terms": ("ethereum", "eth", "ether", "pectra", "fusaka", "hegota", "vitalik", "buterin", "eip-", "lido"),
        "tokenomics_note_zh": "EIP-1559 銷毀機制｜追蹤 6 大催化：主網/抗量子升級、現貨 ETF 申贖、質押異動、監管動態、安全事故、爆倉擠壓",
    },
    "MARKET": {
        "name_zh": "加密全市場突發（監管 / 清算 / 安全 / 地緣）",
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
        "tokenomics_note_zh": "涵蓋全市場重大突發：美國加密立法/監管、大型交易所/協議安全事故、全網清算軋空、關稅/地緣/油價衝擊",
    },
}

_NEG_BUYBACK_RE = re.compile(
    r"\b(without\s+(?:any\s+)?buybacks?|no\s+(?:more\s+)?buybacks?|ends?\s+buybacks?|halts?\s+buybacks?|"
    r"pauses?\s+buybacks?|cancels?\s+buybacks?|stops?\s+buybacks?|suspends?\s+buybacks?|"
    r"delays?\s+buybacks?|lacks?\s+buybacks?|without\s+(?:a\s+)?burn|no\s+burn|delays?\s+fee\s+switch)\b", re.I,
)
_SECURITY_REG_RE = re.compile(
    r"\b(hack(?:ed|s)?|exploit(?:ed|s)?|breach(?:ed)?|drains?|drained|stolen|rug\s*pull|"
    r"lawsuit|sued|sec\s+charges|sec\s+sues|subpoena|indict(?:ed|ment)?|ban(?:ned|s)?|"
    r"delist(?:ed|s|ing)?|insolven\w*|bankrupt\w*|halts?\s+withdrawals?|network\s+outage|chain\s+halt)\b", re.I,
)
_UNLOCK_DILUTION_RE = re.compile(
    r"\b(token\s+unlock|cliff\s+unlock|vesting\s+unlock|massive\s+unlock|major\s+unlock|million\s+.*unlock|"
    r"unlock(?:s|ed|ing)?\s+\$[\d.,]+[mb]?|dilution|supply\s+overhang)\b", re.I,
)
_BUYBACK_BURN_RE = re.compile(r"\b(buyback|buy-?back|token\s+burn|fee\s+switch|repurchase\w*|deflation\w*)\b", re.I)
_ETF_OUTFLOW_RE = re.compile(
    r"\b(etf\s+outflows?|net\s+outflows?|record\s+outflows?|forced\s+share|sells?\s+bitcoin|dumps?\s+bitcoin)\b|"
    r"\betf\b.*\b(outflows?|red\s+streak|losing\s+streak|biggest\s+(?:\w+\s+)?loss|demand\s+collapses?|turns?\s+negative|flows?\s+turn\s+negative|bleeds?|exits?)\b",
    re.I,
)
_ETF_BULL_RE = re.compile(
    r"\b(etf\s+inflows?|net\s+inflows?|record\s+inflows?|approves?\s+(?:spot\s+)?(?:bitcoin|ethereum|btc|eth|crypto)?\s*etf|"
    r"launches?\s+(?:spot\s+)?(?:bitcoin|ethereum|btc|eth)?\s*etf|strategic\s+reserve|sovereign.*bitcoin|"
    r"acquires?\s+.*bitcoin|buys?\s+\$[\d.,]+[mb]?\s+.*(?:bitcoin|btc|eth))\b",
    re.I,
)
_NEG_APPROVAL_RE = re.compile(
    r"\b(?:will\s+not|won't|not\s+likely\s+to|unlikely\s+to|refuses?\s+to|fails?\s+to|declines?\s+to)\s+(?:approve|pass|sign|launch|adopt)\b",
    re.I,
)
_UPGRADE_ETF_RE = re.compile(r"\b(mainnet|hard\s*fork|soft\s*fork|upgrade|partnership|integrat\w*|etf\s+approval|etf\s+launch)\b", re.I)
_GOV_OTHER_RE = re.compile(r"\b(governance|proposal|vote|voting|dao|treasury|foundation|committee|roadmap)\b", re.I)
_NOISE_HEADLINE_RE = re.compile(r"\b(price\s+prediction|price\s+forecast|how\s+to\s+buy|where\s+to\s+buy|best\s+crypto\s+to\s+buy|sponsored|press\s+release|casino|betting)\b", re.I)
_RELEVANCE_CHECK_RE = re.compile(
    r"\b(buyback|burn|fee\s*switch|unlock|vesting|emission|upgrade|mainnet|fork|etf|hack|exploit|breach|drain|stolen|"
    r"sec|cftc|congress|clarity\s*act|stablecoin|crypto\s*bill|lawsuit|sued|delist|bankrupt|insolvent|outage|halt|"
    r"quantum|post-quantum|bip-?\d*|eip-?\d*|waystone|hashstone|slashing|consensus|vulnerability|bug|pectra|fusaka|hegota|"
    r"strategic\s+reserve|sovereign|mt\.?\s*gox|liquidation|short\s+squeeze|tariff|war|ceasefire|oil\s+surge|fomc|interest\s+rate|rate\s+(?:hike|cut))\b",
    re.I,
)
_QUANTUM_PROTO_RE = re.compile(r"\b(quantum|post-quantum|waystone|hashstone|p2mr|bip-?36[03]|q-day|shor)\b", re.I)
_PROTO_POS_RE = re.compile(r"\b(consensus|compromise|agreement|breakthrough|quantum[- ]safe|quantum[- ]resistant|protection|speed\s*up|devnet|upgrade|launch(?:es|ed)?|live|rally|surge)\b", re.I)
_PROTO_NEG_RE = re.compile(r"\b(crack(?:s|ed|ing)?|break(?:s|ing)?|vulnerable|vulnerability|flaw|bug|panic|threat|danger|broken)\b", re.I)
_SLASH_BUG_RE = re.compile(r"\b(slashing|consensus\s+bug|chain\s+split|critical\s+bug|zero[- ]day)\b", re.I)
_SHORT_SQUEEZE_RE = re.compile(r"\b(short\s+squeeze|shorts?\s+liquidated|short\s+liquidations?|bears?\s+wiped\s+out)\b", re.I)
_LONG_LIQ_RE = re.compile(r"\b(longs?\s+liquidated|liquidation\s+cascade|liquidations?\s+(?:hit|top|exceed)|wiped\s+out)\b", re.I)
_GOV_SUPPLY_RE = re.compile(r"\b(mt\.?\s*gox|government\s+(?:sells?|transfers?|moves?)|doj\s+sells?|seized\s+bitcoin|silk\s+road)\b", re.I)
_REG_BULL_RE = re.compile(r"\b((?:sec|cftc|congress).*(?:approves?|passes?|signs?|drops?|dismisses?)|(?:clarity\s*act|stablecoin\s*bill|crypto\s*bill)\s+(?:has\s+)?(?:pass(?:es|ed)|sign(?:s|ed)|approv(?:es|ed)))\b", re.I)
_REG_BEAR_RE = re.compile(r"\b((?:sec|cftc).*(?:rejects?|delays?|blocks?|sues|charges|bans?))\b", re.I)
_REG_NEU_RE = re.compile(r"\b(clarity\s*act|crypto\s*bill|stablecoin\s*bill|congress|sec|cftc)\b", re.I)
_MACRO_GEO_BEAR_RE = re.compile(r"\b(tariff|trade\s*war|war\s+escalat\w*|oil\s+surge\w*|oil\s+shock|treasury\s+yields?\s+top|bank\s+crisis)\b", re.I)
_MACRO_GEO_BULL_RE = re.compile(r"\b(ceasefire|tariff\s+pause|trade\s+deal|emergency\s+cut)\b", re.I)
_ROUNDUP_RE = re.compile(r"(?:\btop\s*\d+\s+(?:news|stories|events|hacks|moments|headlines)\b|\byear\s+in\s+review\b|\bannual\s+review\b|\bweekly\s+(?:recap|roundup)\b|\bmonthly\s+(?:recap|roundup)\b|\blook\s+back\s+at\s+20\d{2}\b|十大新聞|年度回顧)", re.I)
_STOPWORDS = frozenset(("the", "a", "an", "in", "on", "of", "to", "for", "and", "or", "as", "at", "by", "with", "is", "are", "from", "over", "into", "after", "its", "their"))


def _make_catalyst_item_id(title: str) -> str:
    return hashlib.sha1(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()[:80].encode("utf-8")).hexdigest()[:12]


def _headline_tokens(title: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]{2,}", (title or "").lower()) if w not in _STOPWORDS}


def _is_duplicate_headline(title: str, seen_prefixes: set, seen_token_sets: List[set]) -> bool:
    pref = re.sub(r"[^a-z0-9]", "", (title or "").lower())[:44]
    if pref and pref in seen_prefixes:
        return True
    toks = _headline_tokens(title)
    if len(toks) >= 4:
        for st in seen_token_sets:
            if st and (len(toks & st) / max(1, len(toks | st))) >= 0.60:
                return True
    return False


def _classify_coin_catalyst_v2(title: str, desc: str) -> Tuple[str, str, str, str, str, str, str]:
    title_s = (title or "").strip()
    text = f"{title_s} {(desc or '')[:120]}".strip()

    if _ROUNDUP_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "📰 年度/盤點回顧", "NEUTRAL", "中性回顧", "badge-slate", "LOW", "🌍 總經/地緣突發")

    # 0b) Negated approval / launch checked FIRST (fixes "SEC Will Not Approve Spot ETF"!)
    if _NEG_APPROVAL_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(sec|cftc|congress|etf|clarity\s*act|crypto\s*bill)\b", title_s, re.I) else "MEDIUM"
        return ("REGULATION_POLICY", "⚖️ 監管/核准受阻", "BEARISH", "偏空逆風", "badge-red", sev, "⚖️ 監管立法")

    if _QUANTUM_PROTO_RE.search(title_s) or _QUANTUM_PROTO_RE.search(text):
        has_pos = bool(_PROTO_POS_RE.search(title_s))
        has_neg = bool(_PROTO_NEG_RE.search(title_s))
        if has_pos and (not has_neg or re.search(r"\b(consensus|compromise|agreement|breakthrough|quantum[- ]safe|quantum[- ]resistant|waystone|hashstone|protection|devnet)\b", title_s, re.I)):
            sev = "HIGH" if re.search(r"\b(consensus|breakthrough|rally|surge|live|approv\w*|agreement|waystone|hashstone|hegota|devnet)\b", title_s, re.I) else "MEDIUM"
            return ("PROTOCOL_CONSENSUS", "🧬 協議/抗量子共識", "BULLISH", "偏多催化", "badge-green", sev, "🧬 協議共識")
        if _SLASH_BUG_RE.search(title_s):
            return ("PROTOCOL_CONSENSUS", "🧬 協議升級風險", "BEARISH", "偏空風險", "badge-red", "MEDIUM", "🧬 協議共識")
        if has_neg and not re.search(r"\b(long\s+way\s+off|explains?\s+his\s+plan|weigh\s+quantum)\b", title_s, re.I):
            sev = "HIGH" if re.search(r"\b(crack\w*|break\w*|panic|vulnerable|vulnerability)\b", title_s, re.I) else "MEDIUM"
            return ("PROTOCOL_CONSENSUS", "🧬 協議/量子風險", "BEARISH", "偏空風險", "badge-red", sev, "🧬 協議共識")

    if _SLASH_BUG_RE.search(title_s):
        return ("PROTOCOL_CONSENSUS", "🧬 協議升級風險", "BEARISH", "偏空風險", "badge-red", "MEDIUM", "🧬 協議共識")
    if _SHORT_SQUEEZE_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(million|billion|surge\w*|rally|bursts?)\b", title_s, re.I) else "MEDIUM"
        return ("SECURITY_SQUEEZE", "⚡ 空單軋空", "BULLISH", "偏多軋空", "badge-green", sev, "🚨 安全/清算擠壓")
    if _LONG_LIQ_RE.search(title_s):
        return ("SECURITY_SQUEEZE", "💥 多單連鎖清算", "BEARISH", "偏空清算", "badge-red", "HIGH", "🚨 安全/清算擠壓")
    if _NEG_BUYBACK_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "⚠️ 未啟動/暫停回購", "BEARISH", "偏空疑慮", "badge-red", "MEDIUM", "🐋 供給/巨鯨拋壓")
    if _SECURITY_REG_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(billion|\$\d{2,}m|bitcoin|ethereum|binance|coinbase|okx|tether|usdc|lido|bankrupt|insolvent|outage|halt|sec\s+(?:sues|charges))\b", title_s, re.I) else "MEDIUM"
        return ("SECURITY_REG", "🚨 安全/監管風險", "BEARISH", "偏空風險", "badge-red", sev, "🚨 安全/清算擠壓")
    if _GOV_SUPPLY_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(mt\.?\s*gox|government|doj|seized|billion)\b", title_s, re.I) else "MEDIUM"
        return ("UNLOCK_DILUTION", "🐋 政府/巨鯨拋壓", "BEARISH", "偏空供給", "badge-red", sev, "🐋 供給/巨鯨拋壓")
    if _UNLOCK_DILUTION_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(billion|\$\d{2,}m|massive|major)\b", title_s, re.I) else "MEDIUM"
        return ("UNLOCK_DILUTION", "🔓 解鎖/增發拋壓", "BEARISH", "偏空供給", "badge-red", sev, "🐋 供給/巨鯨拋壓")
    # Check ETF OUTFLOW/LOSS strictly BEFORE bullish ETF match!
    if _ETF_OUTFLOW_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(record|billion|massive|collapse\w*|biggest)\b", title_s, re.I) else "MEDIUM"
        return ("UPGRADE_ETF", "📉 ETF/機構流出拋壓", "BEARISH", "偏空拋壓", "badge-red", sev, "🏦 ETF/機構籌碼")
    if _ETF_BULL_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(record|billion|approv\w*|strategic\s+reserve|sovereign)\b", title_s, re.I) else "MEDIUM"
        return ("UPGRADE_ETF", "🏦 ETF/機構/主權買盤", "BULLISH", "偏多籌碼", "badge-green", sev, "🏦 ETF/機構籌碼")
    if _MACRO_GEO_BEAR_RE.search(title_s):
        sev = "HIGH" if re.search(r"\b(tariff|war|oil\s+surge\w*|crisis)\b", title_s, re.I) else "MEDIUM"
        return ("MACRO_GEOPOLITICS", "🌍 總經/地緣利空", "BEARISH", "偏空衝擊", "badge-red", sev, "🌍 總經/地緣突發")
    if _MACRO_GEO_BULL_RE.search(title_s):
        return ("MACRO_GEOPOLITICS", "🌍 總經/地緣緩解", "BULLISH", "偏多緩解", "badge-green", "HIGH", "🌍 總經/地緣突發")
    if _REG_BULL_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/立法利多", "BULLISH", "偏多政策", "badge-green", "HIGH", "⚖️ 監管立法")
    if _REG_BEAR_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/執法逆風", "BEARISH", "偏空監管", "badge-red", "HIGH", "⚖️ 監管立法")
    if _REG_NEU_RE.search(title_s):
        return ("REGULATION_POLICY", "⚖️ 監管/立法動態", "NEUTRAL", "中性觀察", "badge-slate", "LOW", "⚖️ 監管立法")
    if _BUYBACK_BURN_RE.search(title_s):
        return ("BUYBACK_BURN", "🔥 回購/銷毀/通縮", "BULLISH", "偏多催化", "badge-green", "MEDIUM", "🏦 ETF/機構籌碼")
    if _UPGRADE_ETF_RE.search(title_s):
        return ("UPGRADE_ETF", "⚡ 升級/ETF/合作", "BULLISH", "偏多利好", "badge-green", "MEDIUM", "🏦 ETF/機構籌碼")
    if _GOV_OTHER_RE.search(title_s):
        return ("GOVERNANCE_OTHER", "🗳️ 治理/焦點動態", "NEUTRAL", "中性觀察", "badge-amber", "LOW", "🧬 協議共識")
    return ("GOVERNANCE_OTHER", "📰 個別幣焦點", "NEUTRAL", "中性觀察", "badge-slate", "LOW", "🌍 總經/地緣突發")


def _catalyst_verdict_badge(impact: str, severity: str = "MEDIUM") -> Tuple[str, str]:
    if impact == "BULLISH":
        return ("🟢 重大利多", "badge-green") if severity == "HIGH" else ("🟢 利多", "badge-green")
    if impact == "BEARISH":
        return ("🔴 重大利空", "badge-red") if severity == "HIGH" else ("🔴 利空", "badge-red")
    return ("⚪ 中性", "badge-slate")


def _translate_headlines_zh_tw(titles: Sequence[str]) -> Dict[str, str]:
    """Thread-safe zh-TW GTX translator with JSON cache and clean session closing."""
    cache_path = FRED_CACHE_DIR / "zh_trans_cache.json"
    cache: Dict[str, str] = {}
    if cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = {str(k): str(v) for k, v in loaded.items() if k and v}
        except Exception as exc:
            logger.debug("zh_trans_cache read skipped: %s", exc)

    result: Dict[str, str] = {}
    to_fetch: List[str] = []
    seen_req: set = set()
    for raw in titles:
        t = str(raw or "").strip()
        if not t:
            continue
        if re.search(r"[\u4e00-\u9fff]", t):
            result[t] = t
        elif t in cache and re.search(r"[\u4e00-\u9fff]", cache[t]):
            result[t] = cache[t]
        elif t not in seen_req:
            seen_req.add(t)
            to_fetch.append(t)

    def _tr_one(text: str) -> Tuple[str, str]:
        try:
            with requests.Session() as sess_loc:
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
            logger.debug("zh-TW translation skipped: %s", exc)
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
            cache = {k: cache[k] for k in list(cache.keys())[-500:]}
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("zh_trans_cache write skipped: %s", exc)
    return result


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


def _parse_feed_xml(xml_bytes: bytes, default_source: str, now_utc: datetime) -> List[Dict[str, Any]]:
    root = ET.fromstring(xml_bytes.decode("utf-8-sig", errors="ignore").strip())
    atom_ns = "{http://www.w3.org/2005/Atom}"
    out: List[Dict[str, Any]] = []
    rss_items = root.findall(".//item")
    if rss_items:
        for it in rss_items[:30]:
            title, src_name = _clean_rss_source_title(it.findtext("title") or "", it.find("source"))
            if src_name == "Crypto News" and default_source:
                src_name = default_source
            if not title:
                continue
            link = (it.findtext("link") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", (it.findtext("description") or "")).strip()
            try:
                pub_dt = parsedate_to_datetime((it.findtext("pubDate") or "").strip())
                pub_dt = pub_dt.replace(tzinfo=UTC_TZ) if pub_dt.tzinfo is None else pub_dt.astimezone(UTC_TZ)
            except Exception:
                pub_dt = now_utc
            out.append({"pub_dt": pub_dt, "title": html.unescape(title)[:180], "desc": html.unescape(desc)[:260], "source": src_name[:40], "url": link})
        return out
    for en in root.findall(f".//{atom_ns}entry")[:25]:
        raw_title = (en.findtext(f"{atom_ns}title") or "").strip()
        if not raw_title:
            continue
        link_el = en.find(f"{atom_ns}link")
        link = (link_el.get("href") if link_el is not None else "") or (en.findtext(f"{atom_ns}id") or "")
        desc = re.sub(r"<[^>]+>", " ", (en.findtext(f"{atom_ns}summary") or en.findtext(f"{atom_ns}content") or "")).strip()
        pub_raw = (en.findtext(f"{atom_ns}published") or en.findtext(f"{atom_ns}updated") or "").strip()
        try:
            pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
            pub_dt = pub_dt.replace(tzinfo=UTC_TZ) if pub_dt.tzinfo is None else pub_dt.astimezone(UTC_TZ)
        except Exception:
            pub_dt = now_utc
        out.append({"pub_dt": pub_dt, "title": html.unescape(raw_title)[:180], "desc": html.unescape(desc)[:260], "source": (default_source or "Feed")[:40], "url": link.strip()})
    return out


def _build_coin_catalyst_profile(sym: str, cfg: Dict[str, Any], items: List[CoinCatalystItem]) -> CoinCatalystProfile:
    bull = sum(1 for it in items if it.impact == "BULLISH")
    bear = sum(1 for it in items if it.impact == "BEARISH")
    has_urgent = any(it.age_hours <= 72.0 and it.impact in ("BULLISH", "BEARISH") for it in items)
    if bull > 0 and bear > 0:
        nb, nb_zh, nb_cls = "MIXED", "⚖️ 多空交錯", "badge-amber"
    elif bull > 0:
        nb, nb_zh, nb_cls = "BULLISH", "🔥 近期偏多催化", "badge-green"
    elif bear > 0:
        nb, nb_zh, nb_cls = "BEARISH", "🚨 近期偏空風險", "badge-red"
    else:
        nb, nb_zh, nb_cls = "NEUTRAL", "⚪ 近期平靜", "badge-slate"
    if items:
        top = items[0]
        v_lbl, _ = _catalyst_verdict_badge(top.impact, top.severity)
        summary = f"{'【72H焦點】' if top.age_hours <= 72 else ''}[{v_lbl}] {top.category_zh}：{(top.title_zh or top.title)[:68]}"
    else:
        summary = "近 14 日無重大催化或安全異常快訊"
    return CoinCatalystProfile(sym, str(cfg.get("name_zh", sym)), str(cfg.get("tokenomics_note_zh", "")), items, nb, nb_zh, nb_cls, summary, has_urgent)


def fetch_coin_catalysts_radar(
    session: Optional[requests.Session],  # kept for caller compatibility; worker threads create own sessions
    now_utc: datetime,
    symbols: Optional[Sequence[str]] = None,
) -> CoinCatalystRadarSnapshot:
    target_syms = [s for s in (symbols or ("BTC", "ETH", "MARKET")) if s in COIN_CATALYST_CONFIGS]
    cache_path = FRED_CACHE_DIR / "coin_catalysts_cache.json"
    headers = {"User-Agent": "MacroQuantBot/3.0"}
    cutoff_utc = now_utc - timedelta(days=14)

    def _fetch_feed(sym: str, src_label: str, url: str, req_re: Optional[str]) -> Tuple[str, List[Dict[str, Any]], bool]:
        try:
            with requests.Session() as sess_loc:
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
        for q_str in cfg.get("queries", []):
            jobs.append((sym, "", f"https://news.google.com/rss/search?q={url_quote(str(q_str), safe='')}&hl=en-US&gl=US&ceid=US:en", None))
        for item in cfg.get("extra_rss", []):
            jobs.append((sym, str(item[0]), str(item[1]), str(item[2]) if len(item) == 3 and item[2] else None))

    raw_pool_by_sym: Dict[str, List[Dict[str, Any]]] = {s: [] for s in target_syms}
    ok_by_sym: Dict[str, bool] = {s: False for s in target_syms}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for sym, entries, ok in pool.map(lambda j: _fetch_feed(*j), jobs):
            if ok:
                ok_by_sym[sym] = True
                raw_pool_by_sym[sym].extend(entries)

    # Classify BEFORE truncating to top 6 so HIGH catalysts are never buried by LOW headlines!
    sev_rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
    raw_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    ok_count = sum(1 for v in ok_by_sym.values() if v)
    for sym in target_syms:
        if not ok_by_sym[sym]:
            continue
        match_terms = tuple(str(t).lower() for t in COIN_CATALYST_CONFIGS[sym].get("match_terms", (sym.lower(),)))
        rows: List[Dict[str, Any]] = []
        seen_prefixes: set = set()
        seen_toks: List[set] = []
        for entry in sorted(raw_pool_by_sym[sym], key=lambda x: x["pub_dt"], reverse=True):
            title, desc, pub_dt = str(entry["title"]).strip(), str(entry["desc"]).strip(), entry["pub_dt"]
            if not title or pub_dt < cutoff_utc:
                continue
            if _NOISE_HEADLINE_RE.search(title) or _NOISE_HEADLINE_RE.search(str(entry.get("source", ""))):
                continue
            hay = f" {title.lower()} {desc.lower()} "
            if not any(term in hay for term in match_terms) or not _RELEVANCE_CHECK_RE.search(hay):
                continue
            if _is_duplicate_headline(title, seen_prefixes, seen_toks):
                continue
            seen_prefixes.add(re.sub(r"[^a-z0-9]", "", title.lower())[:44])
            seen_toks.append(_headline_tokens(title))
            cls_tuple = _classify_coin_catalyst_v2(title, desc)
            rows.append({
                "published_iso": pub_dt.isoformat(),
                "title": title[:160],
                "desc": desc[:240],
                "source": str(entry.get("source", "Crypto News"))[:40],
                "url": str(entry.get("url", "")),
                "_cls": cls_tuple,
            })
        rows.sort(
            key=lambda r: (
                (now_utc - datetime.fromisoformat(r["published_iso"]).astimezone(UTC_TZ)).total_seconds() <= 86400.0,
                sev_rank.get(r["_cls"][5], 1),
                r["published_iso"],
            ),
            reverse=True,
        )
        raw_by_sym[sym] = rows[:6]

    source_mode = "live"
    if ok_count == 0 and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            c_dt = datetime.fromisoformat(str(cached.get("fetched_at", ""))).astimezone(UTC_TZ)
            if (now_utc - c_dt).total_seconds() / 3600.0 <= 12.0 and isinstance(cached.get("coins"), dict):
                raw_by_sym = {s: cached["coins"].get(s, []) for s in target_syms}
                source_mode = "cache"
            else:
                source_mode = "fallback"
        except Exception as exc:
            logger.debug("Catalyst cache read skipped: %s", exc)
            source_mode = "fallback"
    elif ok_count == 0:
        source_mode = "fallback"

    unique_titles = list({str(e.get("title", "")).strip() for sym in target_syms for e in raw_by_sym.get(sym, []) if str(e.get("title", "")).strip()})
    trans_map = _translate_headlines_zh_tw(unique_titles)

    # Write cache ONCE (after translation, stripping non-serializable temp `_cls`)
    if ok_count > 0:
        to_cache: Dict[str, List[Dict[str, str]]] = {}
        for sym in target_syms:
            clean_list = []
            for e in raw_by_sym.get(sym, []):
                ts_en = str(e.get("title", "")).strip()
                clean_list.append({
                    "published_iso": str(e.get("published_iso", "")),
                    "title": ts_en,
                    "title_zh": str(trans_map.get(ts_en) or e.get("title_zh") or ts_en),
                    "desc": str(e.get("desc", "")),
                    "source": str(e.get("source", "")),
                    "url": str(e.get("url", "")),
                })
            to_cache[sym] = clean_list
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"fetched_at": now_utc.isoformat(), "coins": to_cache}, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("Catalyst cache write skipped: %s", exc)

    profiles: Dict[str, CoinCatalystProfile] = {}
    total_hits = 0
    urgent_count = 0
    for sym in target_syms:
        items: List[CoinCatalystItem] = []
        for entry in raw_by_sym.get(sym, []):
            try:
                pub_dt = datetime.fromisoformat(str(entry["published_iso"])).astimezone(UTC_TZ)
            except Exception:
                pub_dt = now_utc
            if pub_dt < cutoff_utc:
                continue
            title_s = str(entry.get("title", ""))
            title_zh_s = str(trans_map.get(title_s) or entry.get("title_zh") or title_s)
            cat, cat_zh, imp, imp_zh, imp_cls, sev, pillar_zh = entry.get("_cls") or _classify_coin_catalyst_v2(title_s, str(entry.get("desc", "")))
            items.append(CoinCatalystItem(
                symbol=sym, published_utc=pub_dt, published_tw_str=pub_dt.astimezone(TW_TZ).strftime("%m-%d %H:%M"),
                title=title_s, source=str(entry.get("source", "News")), url=str(entry.get("url", "")),
                category=cat, category_zh=cat_zh, impact=imp, impact_zh=imp_zh, impact_cls=imp_cls,
                age_hours=max(0.0, (now_utc - pub_dt).total_seconds() / 3600.0),
                severity=sev, pillar_zh=pillar_zh, item_id=_make_catalyst_item_id(title_s), title_zh=title_zh_s,
            ))
        items.sort(key=lambda x: (x.age_hours <= 24.0, x.severity == "HIGH", x.published_utc), reverse=True)
        prof = _build_coin_catalyst_profile(sym, COIN_CATALYST_CONFIGS[sym], items[:6])
        profiles[sym] = prof
        total_hits += len(prof.items)
        if prof.has_urgent_72h:
            urgent_count += 1

    sym_priority = {"BTC": 0, "ETH": 1, "MARKET": 2}
    br_candidates = [
        it for s in sorted(profiles.keys(), key=lambda k: sym_priority.get(k, 3))
        for it in profiles[s].items if it.age_hours <= 24.0 and (it.severity == "HIGH" or it.impact in ("BULLISH", "BEARISH"))
    ]
    br_candidates.sort(key=lambda x: (sym_priority.get(x.symbol, 3), 0 if x.severity == "HIGH" else 1, -x.published_utc.timestamp()))
    br_dedup: List[CoinCatalystItem] = []
    br_pref: set = set()
    br_toks: List[set] = []
    for it in br_candidates:
        if _is_duplicate_headline(it.title, br_pref, br_toks):
            continue
        br_pref.add(re.sub(r"[^a-z0-9]", "", it.title.lower())[:44])
        br_toks.append(_headline_tokens(it.title))
        br_dedup.append(it)
    br_dedup.sort(key=lambda x: (x.severity == "HIGH", x.published_utc), reverse=True)
    logger.info("Coin Catalyst Radar (%s): %d feeds (%d buckets ok), %d headlines, %d breaking(24h).", source_mode, len(jobs), ok_count, total_hits, len(br_dedup[:6]))
    return CoinCatalystRadarSnapshot(now_utc, source_mode, profiles, total_hits, urgent_count, br_dedup[:6])


# ==============================================================================
# Tier-2 Physical Market-Microstructure Detector (Thread-Safe + Timestamp OI)
# ==============================================================================

@dataclass(frozen=True)
class SymbolDerivativesTelemetry:
    symbol: str
    price: float
    ret_15m_pct: float
    ret_1h_pct: float
    vol_ratio_15m: float
    oi_usd: Optional[float] = None
    oi_chg_15m_pct: Optional[float] = None
    oi_chg_1h_pct: Optional[float] = None
    funding_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None
    flow_label_zh: str = "平穩"
    flow_cls: str = "badge-slate"


@dataclass(frozen=True)
class MarketShockAlert:
    shock_id: str
    symbol: str
    kind: str
    direction: str
    verdict_zh: str
    verdict_cls: str
    title_zh: str
    detail_zh: str


@dataclass(frozen=True)
class MarketShockSnapshot:
    fetched_at_utc: datetime
    telemetry: Dict[str, SymbolDerivativesTelemetry]
    alerts: List[MarketShockAlert] = field(default_factory=list)
    has_flow_warning: bool = False


def _okx_get_json_with_fallback(sess: requests.Session, path: str, params: Dict[str, Any], okx_base_urls: Sequence[str], timeout: int = 6) -> Optional[Dict[str, Any]]:
    for base in okx_base_urls:
        try:
            r = sess.get(f"{base}{path}", params=params, timeout=timeout)
            if r.status_code == 200:
                j = r.json()
                if isinstance(j, dict) and j.get("code") == "0":
                    return j
        except Exception as exc:
            logger.debug("OKX %s%s failed: %s", base, path, exc)
    return None


def _parse_break_time_age_min(break_time_tw: str, now_utc: datetime) -> Optional[float]:
    s = (break_time_tw or "").replace("UTC+8", "").strip()
    if not s:
        return None
    try:
        dt_tw = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TW_TZ)
        return (now_utc - dt_tw.astimezone(UTC_TZ)).total_seconds() / 60.0
    except Exception:
        return None


def _oi_pct_change_by_ts(pts: List[Tuple[int, float]], delta_ms: int, tol_ms: int) -> Optional[float]:
    if len(pts) < 2:
        return None
    latest_ts, latest_val = pts[-1]
    target_ts = latest_ts - delta_ms
    best = min(pts[:-1], key=lambda x: abs(x[0] - target_ts))
    if abs(best[0] - target_ts) <= tol_ms and best[1] > 0.0:
        return (latest_val - best[1]) / best[1] * 100.0
    return None


def detect_market_microstructure_shocks(
    session: Optional[requests.Session],  # kept for compatibility; worker threads create own sessions
    btc_15m: pd.DataFrame,
    eth_15m: pd.DataFrame,
    btc_snap: Any,
    eth_snap: Any,
    now_utc: datetime,
    okx_base_urls: Sequence[str] = ("https://www.okx.com", "https://aws.okx.com"),
    break_buf_pct: float = 0.8,
) -> MarketShockSnapshot:
    syms = (("BTC", btc_15m, btc_snap), ("ETH", eth_15m, eth_snap))
    raw_okx: Dict[str, Dict[str, Any]] = {"BTC": {}, "ETH": {}}

    def _fetch_one(sym: str, field_name: str, path: str, params: Dict[str, Any]) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        with requests.Session() as sess_loc:
            return sym, field_name, _okx_get_json_with_fallback(sess_loc, path, params, okx_base_urls, timeout=6)

    jobs: List[Tuple[str, str, str, Dict[str, Any]]] = []
    for sym, _, _ in syms:
        jobs.append((sym, "oi", "/api/v5/rubik/stat/contracts/open-interest-volume", {"ccy": sym, "period": "5m"}))
        jobs.append((sym, "funding", "/api/v5/public/funding-rate", {"instId": f"{sym}-USDT-SWAP"}))
        jobs.append((sym, "lsr", "/api/v5/rubik/stat/contracts/long-short-account-ratio", {"ccy": sym, "period": "5m"}))

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for s, fn, data in pool.map(lambda j: _fetch_one(*j), jobs):
            if data is not None:
                raw_okx[s][fn] = data

    telemetry: Dict[str, SymbolDerivativesTelemetry] = {}
    alerts: List[MarketShockAlert] = []
    hour_bucket = now_utc.strftime("%Y%m%d_%H")
    up_mult = 1.0 + break_buf_pct / 100.0
    dn_mult = 1.0 - break_buf_pct / 100.0

    for sym, df15, snap in syms:
        live_px = float(getattr(snap, "live_price", 0.0) or 0.0)
        ret_15m_pct = ret_1h_pct = 0.0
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
                    except (TypeError, ValueError):
                        continue
            pts.sort(key=lambda x: x[0])
            if pts:
                oi_usd = pts[-1][1]
                oi_chg_15m_pct = _oi_pct_change_by_ts(pts, 15 * 60 * 1000, 6 * 60 * 1000)
                oi_chg_1h_pct = _oi_pct_change_by_ts(pts, 60 * 60 * 1000, 12 * 60 * 1000)

        funding_pct: Optional[float] = None
        f_j = raw_okx[sym].get("funding")
        if f_j and isinstance(f_j.get("data"), list) and f_j["data"]:
            try:
                funding_pct = float(f_j["data"][0]["fundingRate"]) * 100.0
            except (KeyError, TypeError, ValueError):
                funding_pct = None

        lsr: Optional[float] = None
        l_j = raw_okx[sym].get("lsr")
        if l_j and isinstance(l_j.get("data"), list):
            l_pts = []
            for row in l_j["data"]:
                if isinstance(row, list) and len(row) >= 2:
                    try:
                        l_pts.append((int(row[0]), float(row[1])))
                    except (TypeError, ValueError):
                        continue
            if l_pts:
                l_pts.sort(key=lambda x: x[0])
                lsr = l_pts[-1][1]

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

        telemetry[sym] = SymbolDerivativesTelemetry(sym, live_px, ret_15m_pct, ret_1h_pct, vol_ratio_15m, oi_usd, oi_chg_15m_pct, oi_chg_1h_pct, funding_pct, lsr, flow_label_zh, flow_cls)

        if sym == "BTC" and snap is not None:
            b_act = bool(getattr(snap, "box_active", False))
            b_hi, b_lo, b_id = getattr(snap, "box_hi", None), getattr(snap, "box_lo", None), int(getattr(snap, "box_id", -1))
            if b_act and b_hi and live_px > float(b_hi) * up_mult:
                alerts.append(MarketShockAlert(f"SHOCK_BTC_BOX_BREACH_UP_{hour_bucket}", "BTC", "BOX_BREACH", "UP", "⚡ 破箱向上", "badge-green", f"BTC 盤中衝破 Box #{b_id} 箱頂門檻（${live_px:,.1f} > ${float(b_hi)*up_mult:,.1f}）", f"15m {ret_15m_pct:+.2f}% / 1H {ret_1h_pct:+.2f}%｜{flow_label_zh}"))
            elif b_act and b_lo and live_px < float(b_lo) * dn_mult:
                alerts.append(MarketShockAlert(f"SHOCK_BTC_BOX_BREACH_DN_{hour_bucket}", "BTC", "BOX_BREACH", "DN", "⚡ 破箱向下", "badge-red", f"BTC 盤中跌破 Box #{b_id} 箱底門檻（${live_px:,.1f} < ${float(b_lo)*dn_mult:,.1f}）", f"15m {ret_15m_pct:+.2f}% / 1H {ret_1h_pct:+.2f}%｜{flow_label_zh}"))
            else:
                ib_dir = str(getattr(snap, "intraday_break_dir", "") or "")
                ib_age = _parse_break_time_age_min(str(getattr(snap, "intraday_break_time_tw", "") or ""), now_utc)
                if ib_dir in ("UP", "DN") and ib_age is not None and 0.0 <= ib_age <= 65.0:
                    ib_id = int(getattr(snap, "intraday_break_box_id", -1))
                    ib_px = float(getattr(snap, "intraday_break_price", 0.0) or 0.0)
                    alerts.append(MarketShockAlert(f"SHOCK_BTC_BOX_BREACH_{ib_dir}_{ib_id}", "BTC", "BOX_BREACH", ib_dir, "⚡ 破箱向上" if ib_dir == "UP" else "⚡ 破箱向下", "badge-green" if ib_dir == "UP" else "badge-red", f"BTC 舊箱體 Box #{ib_id} 剛於 4H 收盤{'向上突破' if ib_dir=='UP' else '向下跌破'}作廢（${ib_px:,.1f}）", f"1H {ret_1h_pct:+.2f}%｜{flow_label_zh}"))

        p15_thr, p1h_thr = (1.5, 2.5) if sym == "BTC" else (2.0, 3.2)
        if abs(ret_15m_pct) >= p15_thr or (abs(ret_1h_pct) >= p1h_thr and vol_ratio_15m >= 2.5):
            dir_s = "UP" if (ret_15m_pct if abs(ret_15m_pct) >= p15_thr else ret_1h_pct) >= 0 else "DN"
            alerts.append(MarketShockAlert(f"SHOCK_{sym}_PRICE_VOL_SHOCK_{dir_s}_{hour_bucket}", sym, "PRICE_VOL_SHOCK", dir_s, "🟢 急漲異動" if dir_s == "UP" else "🔴 急殺異動", "badge-green" if dir_s == "UP" else "badge-red", f"{sym} 盤中急{'漲' if dir_s=='UP' else '殺'}（15m {ret_15m_pct:+.2f}%｜1H {ret_1h_pct:+.2f}%｜量 {vol_ratio_15m:.1f}x）", f"OI 1H {f'{oi_chg_1h_pct:+.2f}%' if oi_chg_1h_pct is not None else '—'}｜{flow_label_zh}"))
        elif oi_chg_1h_pct is not None and abs(oi_chg_1h_pct) >= 3.5 and abs(ret_1h_pct) >= 1.0:
            dir_s = "UP" if ret_1h_pct >= 0 else "DN"
            alerts.append(MarketShockAlert(f"SHOCK_{sym}_OI_SQUEEZE_{dir_s}_{hour_bucket}", sym, "OI_SQUEEZE", dir_s, "🟢 籌碼劇變" if dir_s == "UP" else "🔴 籌碼劇變", "badge-green" if dir_s == "UP" else "badge-red", f"{sym} OKX OI 1H 驟變 {oi_chg_1h_pct:+.2f}%（價格 {ret_1h_pct:+.2f}%）", f"{flow_label_zh}｜量能 {vol_ratio_15m:.1f}x"))

    has_flow_warning = any(t.flow_cls in ("badge-red", "badge-amber") for t in telemetry.values())
    logger.info("Tier-2 Microstructure: BTC(15m=%+.2f%%) ETH(15m=%+.2f%%) alerts=%d flow_warn=%s", telemetry["BTC"].ret_15m_pct, telemetry["ETH"].ret_15m_pct, len(alerts), has_flow_warning)
    return MarketShockSnapshot(now_utc, telemetry, alerts, has_flow_warning)
