"""Unified US macroeconomic calendar, translation, Fed speech merger & single scenario engine.

Fixes from legacy `quant_extras.py`:
  - Separates PCE / Core PCE YoY vs MoM rules (zero title collision / dropped events)
  - Matches possessive `Fed's <Name> Speaks` correctly under category `"fed"`
  - Recomputes `verdict_zh` after ForexFactory backfills missing forecast/previous
  - Extends US market holidays through 2027-12-31 (zero bStocks/earnings clutter)
  - Single unified `classify_event_kind` (includes `ISM`) & `build_event_scenario_analysis`
    shared by BOTH the Next-Event Spotlight and every Interactive Calendar item
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

from macro_data import (
    NY_TZ_NAME,
    TW_TZ,
    UTC_TZ,
    SpatiotemporalRadarSnapshot,
    _tag_fed_headline_zh,
    compute_inflation_event_preestimate,
    parse_numeric_prefix,
)

logger = logging.getLogger("macro_quant")


@dataclass
class CalendarItem:
    event_id: str
    event_utc: datetime
    category: str              # "macro" | "fed" | "market"
    importance: int            # 3 = high (blackout/major), 2 = medium, 1 = low
    title_zh: str
    title_en: str
    previous_str: str = "—"
    forecast_str: str = "—"
    actual_str: str = "—"
    verdict_zh: str = ""
    verdict_cls: str = "badge-slate"
    triggers_blackout: bool = False
    related_symbol: str = "全市場 (USD)"
    what_is_it: str = ""
    impact_guide: str = ""
    quant_rule: str = ""

    @property
    def event_tw(self) -> datetime:
        return self.event_utc.astimezone(TW_TZ)

    @property
    def date_tw_str(self) -> str:
        return self.event_tw.strftime("%Y-%m-%d")

    @property
    def time_tw_str(self) -> str:
        return self.event_tw.strftime("%H:%M")


ECON_TRANSLATION_RULES: List[Tuple[re.Pattern[str], str, str, str, str, str]] = [
    (
        re.compile(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", re.I),
        "聯準會 (FOMC) 利率決議", "fed", "RATE",
        "美國聯準會決定基準聯邦基金利率區間，是全球流動性的最高總開關。",
        "降息或轉鴿點陣圖 → 美元走弱、利多 BTC/ETH；升息或鷹派延後降息 → 短線劇烈震盪偏空。",
    ),
    (
        re.compile(r"FOMC Press Conference|Fed Chair|Warsh Speaks|Powell Speaks", re.I),
        "聯準會主席記者會／談話", "fed", "NEUTRAL",
        "聯準會主席說明通膨、就業與升降息路徑的最新態度，問答環節易劇烈插針。",
        "偏鴿（通膨受控、關注就業）→ 利多風險資產；偏鷹（抗通膨優先、不急降息）→ 壓抑幣圈。",
    ),
    (
        re.compile(r"FOMC Member .* Speaks|Fed Vice Chair|Fed(?:'s|’s)?\s+.*Speaks", re.I),
        "聯準會官員公開談話", "fed", "NEUTRAL",
        "聯準會理事或地區聯準銀行總裁發表政策談話（紐約聯準總裁與理事具永久投票權）。",
        "口風轉鷹推升美元與美債殖利率（偏空 BTC/ETH）；口風轉鴿則舒緩估值壓力（偏多）。",
    ),
    (
        re.compile(r"FOMC Minutes|Meeting Minutes", re.I),
        "聯準會 FOMC 會議紀要公布", "fed", "NEUTRAL",
        "揭露三週前利率決策會議內部的多空辯論細節與政策傾向。",
        "偏寬鬆利好風險資產；擔憂通膨反彈則短線偏鷹。",
    ),
    (
        re.compile(r"Beige Book", re.I),
        "聯準會褐皮書經濟報告", "fed", "NEUTRAL",
        "12 家地區分行在決策前彙整的物價、就業與消費景氣報告。",
        "強調通膨黏著偏鷹；強調降溫放緩偏鴿。",
    ),
    (
        re.compile(r"Jackson Hole|Monetary Policy Report|Testifies|Testimony", re.I),
        "聯準會國會聽證／傑克遜霍爾年會談話", "fed", "NEUTRAL",
        "聯準會高層重要政策定調，常成為整季行情轉折點。",
        "暗示轉鬆壓低美元、利多幣圈；堅持高利率則承壓。",
    ),
    (
        re.compile(r"Trump|White House|Treasury Secretary|Bessent|Tariff|SEC Chair", re.I),
        "美國重要政經人物談話／政策公告", "fed", "NEUTRAL",
        "美國總統、財長或監管高層就關稅、財政或加密監管發表聲明。",
        "關稅或監管收緊易推升波動偏空；監管友善或緩解衝突偏多。",
    ),
    (
        re.compile(r"10-Year Note Auction|30-Year Bond Auction", re.I),
        "美國 10Y／30Y 長天期公債標售", "macro", "RATE",
        "觀察市場對長天期美債的實際承接意願。",
        "需求疲弱推升殖利率（偏空 BTC/ETH）；標售強勁壓低殖利率（偏多）。",
    ),
    # Specific CPI / PCE rules ordered strictly BEFORE generic fallbacks!
    (
        re.compile(r"Core CPI.*(?:y/y|YoY)|Core Inflation Rate YoY", re.I),
        "美國核心 CPI 通膨年增率", "macro", "INFLATION",
        "扣除食品與能源後的消費者物價年增率，衡量真實通膨黏著度。",
        "高於預期 → 強化緊縮偏空 BTC/ETH；低於預期 → 通膨降溫偏多。",
    ),
    (
        re.compile(r"Core CPI.*(?:m/m|MoM)|Core Inflation Rate MoM", re.I),
        "美國核心 CPI 通膨月增率", "macro", "INFLATION",
        "單月核心物價環比漲幅，對通膨轉折最敏感。",
        "≥0.3% 且超預期偏熱（偏空）；≤0.2% 且低於預期偏多。",
    ),
    (
        re.compile(r"\bCPI\b.*(?:y/y|YoY)|Inflation Rate YoY|Consumer Price Index YoY", re.I),
        "美國 CPI 消費者物價指數年增率", "macro", "INFLATION",
        "衡量美國家庭整體消費物價年度通膨率。",
        "高於預期偏空；低於預期偏多。",
    ),
    (
        re.compile(r"\bCPI\b.*(?:m/m|MoM)|Inflation Rate MoM|Consumer Price Index", re.I),
        "美國 CPI 消費者物價指數月增率", "macro", "INFLATION",
        "衡量美國整體物價單月變動（含油價與食品）。",
        "高於預期推升美元偏空；低於預期偏多。",
    ),
    (
        re.compile(r"Core PCE.*(?:y/y|YoY)", re.I),
        "美國核心 PCE 物價指數年增率", "macro", "INFLATION",
        "聯準會 2% 通膨目標直接採用的核心物價年增率。",
        "低於預期強化寬鬆預期（偏多）；高於預期偏空。",
    ),
    (
        re.compile(r"Core PCE.*(?:m/m|MoM)|Core PCE", re.I),
        "美國核心 PCE 物價指數月增率", "macro", "INFLATION",
        "聯準會最關注的單月核心物價環比變化。",
        "低於預期代表通膨壓力緩解（偏多）；高於預期偏空。",
    ),
    (
        re.compile(r"PCE Price Index.*(?:y/y|YoY)", re.I),
        "美國總體 PCE 物價指數年增率", "macro", "INFLATION",
        "包含食品與能源的個人消費支出總體物價年增率。",
        "低於預期偏多；高於預期偏空。",
    ),
    (
        re.compile(r"PCE Price Index", re.I),
        "美國總體 PCE 物價指數月增率", "macro", "INFLATION",
        "包含食品與能源的單月個人消費支出物價變動。",
        "低於預期偏多；高於預期偏空。",
    ),
    (
        re.compile(r"Non-?Farm Payrolls|Non Farm Payrolls|\bNFP\b|Non-?Farm Employment", re.I),
        "美國非農就業新增人數 (NFP)", "macro", "GROWTH",
        "每月第一個週五公布，美國就業冷熱的頭號指標。",
        "溫和成長利好風險偏好；過熱推升升息預期（偏空）；意外轉負則防衰退避險波動。",
    ),
    (
        re.compile(r"Unemployment Rate", re.I),
        "美國失業率", "macro", "UNEMP",
        "衡量勞動力市場閒置與衰退風險。",
        "低位偏緊支撐高息；溫和上升有助降息預期；失控飆升則引發衰退恐慌。",
    ),
    (
        re.compile(r"Average Hourly Earnings", re.I),
        "美國平均每小時薪資增速", "macro", "INFLATION",
        "衡量薪資通膨壓力。",
        "高於預期偏鷹（偏空）；低於預期偏鴿（偏多）。",
    ),
    (
        re.compile(r"Initial Jobless Claims|Unemployment Claims", re.I),
        "美國當週初領失業救濟金人數", "macro", "UNEMP",
        "每週四公布的高頻就業指標。",
        "高於預期代表就業降溫（緩解緊縮）；低於預期代表就業緊俏。",
    ),
    (
        re.compile(r"Continuing Jobless Claims", re.I),
        "美國續領失業救濟金人數", "macro", "UNEMP",
        "反映失業者重新就業的難易度。",
        "持續攀升有助壓低美債殖利率。",
    ),
    (
        re.compile(r"ADP.*Employment", re.I),
        "美國 ADP「小非農」民間就業人數", "macro", "GROWTH",
        "私部門新增就業，為官方非農前哨。",
        "極端爆冷或過熱會引發盤前波動。",
    ),
    (
        re.compile(r"JOLTS Job Openings", re.I),
        "美國 JOLTS 職位空缺數", "macro", "GROWTH",
        "企業徵才需求指標。",
        "大幅高於預期偏鷹；溫和回落有利通膨降溫。",
    ),
    (
        re.compile(r"Core PPI", re.I),
        "美國核心 PPI 生產者物價指數", "macro", "INFLATION",
        "出廠端核心成本，領先 CPI 1～2 個月。",
        "高於預期偏空；低於預期偏多。",
    ),
    (
        re.compile(r"\bPPI\b|Producer Price", re.I),
        "美國 PPI 生產者物價指數", "macro", "INFLATION",
        "企業生產端批發價格變動。",
        "低於預期有利風險資產；高於預期短線承壓。",
    ),
    (
        re.compile(r"ISM Manufacturing Employment", re.I),
        "美國 ISM 製造業就業分項", "macro", "GROWTH",
        "反映美國製造業聘僱擴張或收縮（50 為榮枯線），常作非農前哨。",
        "溫和回溫利好景氣預期；過熱推升升息預期、驟降則留意衰退風險。",
    ),
    (
        re.compile(r"ISM Manufacturing PMI", re.I),
        "美國 ISM 製造業採購經理人指數 (PMI)", "macro", "GROWTH",
        "製造業景氣領先指標（50 為榮枯線）。",
        "溫和擴張偏多；跌破 47 且大幅低於預期易引發避險。",
    ),
    (
        re.compile(r"ISM (?:Services|Non-Manufacturing|N-Mfg) PMI", re.I),
        "美國 ISM 服務業採購經理人指數 (PMI)", "macro", "GROWTH",
        "服務業佔美國 GDP 逾七成（50 為榮枯線）。",
        "維持 51～55 韌性佳；價格分項過熱須防通膨。",
    ),
    (
        re.compile(r"S&P Global.*PMI|Flash.*PMI", re.I),
        "美國標普全球 PMI 景氣指數", "macro", "GROWTH",
        "民間企業訂單與產出領先指標。",
        "高於 50 代表擴張；明顯不及預期通常壓低殖利率。",
    ),
    (
        re.compile(r"\bGDP\b", re.I),
        "美國實質 GDP 經濟成長率", "macro", "GROWTH",
        "整體經濟產出成長速度。",
        "2%～3% 穩健成長最利多；意外負成長觸發避險防禦。",
    ),
    (
        re.compile(r"Core Retail Sales", re.I),
        "美國核心零售銷售月增率（恐怖數據）", "macro", "GROWTH",
        "扣除汽車後的民間消費力道。",
        "穩健成長利好風險偏好；大幅萎縮引發衰退疑慮。",
    ),
    (
        re.compile(r"Retail Sales", re.I),
        "美國零售銷售月增率（恐怖數據）", "macro", "GROWTH",
        "佔美國經濟 70% 的民間消費動能。",
        "優於預期但不過熱最佳；過熱易推升殖利率。",
    ),
    (
        re.compile(r"Michigan Consumer Sentiment|UoM Consumer Sentiment|U Mich Sentiment", re.I),
        "美國密西根大學消費者信心指數", "macro", "GROWTH",
        "調查家庭景氣信心與未來通膨預期。",
        "信心穩健且通膨預期下降最利多 BTC/ETH。",
    ),
    (
        re.compile(r"CB Consumer Confidence|Consumer Confidence", re.I),
        "美國經濟諮商局消費者信心指數", "macro", "GROWTH",
        "聚焦家庭對就業與未來收入的信心。",
        "高於預期顯示內需穩健；驟降預警消費轉弱。",
    ),
    (
        re.compile(r"Durable Goods", re.I),
        "美國耐久財訂單月增率", "macro", "GROWTH",
        "企業大型設備資本支出意願。",
        "優於預期代表投資韌性；大幅萎縮轉趨保守。",
    ),
    (
        re.compile(r"Existing Home Sales|New Home Sales|Pending Home Sales", re.I),
        "美國成屋／新屋銷售數據", "macro", "GROWTH",
        "高利率環境下美國房市成交景氣。",
        "回溫代表實體承受力佳；持續下滑強化降息預期。",
    ),
    (
        re.compile(r"Building Permits|Housing Starts", re.I),
        "美國營建許可／新屋開工數", "macro", "GROWTH",
        "房市與營建供應鏈領先指標。",
        "溫和成長利好內需景氣。",
    ),
    (
        re.compile(r"Crude Oil Inventories|EIA Crude", re.I),
        "美國 EIA 原油庫存變動", "macro", "NEUTRAL",
        "美國商業原油庫存週變動，直接牽動 WTI 油價與通膨預期。",
        "庫存大增壓低油價（舒緩通膨偏多）；庫存大減推升油價（通膨壓力偏空）。",
    ),
]


def _translate_and_enrich_usd_event(title_en: str, indicator_en: str = "") -> Tuple[str, str, str, str, str]:
    combined = f"{title_en} {indicator_en}".strip()
    for pat, t_zh, cat, pol, what, guide in ECON_TRANSLATION_RULES:
        if pat.search(combined):
            if t_zh == "聯準會官員公開談話":
                m_who = re.search(r"(?:FOMC Member|Fed Vice Chair|Fed(?:'s|’s)?)\s+([A-Za-z-]+)\s+Speaks", combined, re.I)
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
        "macro", "NEUTRAL",
        "美國官方或權威機構定期發布之宏觀經濟統計數據。",
        "實際值若與預期落差過大，將牽動美元指數與美債殖利率波動。",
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
        num_s = f"{int(round(fv)):,}" if (abs(fv - round(fv)) < 1e-6 and abs(fv) >= 10) else f"{fv:,.2f}".rstrip("0").rstrip(".")
        return f"{num_s}{sc}{un}"
    except Exception:
        return str(val)


def _assess_macro_structural_level(title_en: str, title_zh: str, polarity: str, val_num: Optional[float], raw_str: str = "") -> Tuple[str, str]:
    if val_num is None or "%" not in (raw_str or ""):
        return ("NORMAL", "")
    combo = f"{title_en} {title_zh}"
    if polarity == "INFLATION":
        is_mom = bool(re.search(r"m/m|MoM|月增", combo, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo, re.I))
        if is_mom:
            if val_num >= 0.30:
                return ("HIGH_RESTRICTIVE", "單月年化≥3.6%偏熱高位")
        elif val_num >= 3.0:
            return ("HIGH_RESTRICTIVE", "遠高於Fed 2%目標的通膨高位")
    elif polarity == "RATE" and val_num >= 4.0:
        return ("HIGH_RESTRICTIVE", "高利率緊縮區≥4.0%")
    elif polarity == "UNEMP" and not re.search(r"Claims|申請失業", combo, re.I):
        if val_num <= 4.0:
            return ("TIGHT_LABOR", "低失業偏緊區≤4.0%")
        if val_num >= 4.8:
            return ("RECESSION_STRESS", "衰退警戒高失業區≥4.8%")
    return ("NORMAL", "")


def _compute_macro_verdict(
    actual_str: str, forecast_str: str, previous_str: str, polarity: str,
    event_utc: datetime, now_utc: datetime, title_en: str = "", title_zh: str = "",
) -> Tuple[str, str]:
    act_v = parse_numeric_prefix(actual_str)
    fc_v = parse_numeric_prefix(forecast_str)
    prev_v = parse_numeric_prefix(previous_str)

    if act_v is None:
        return ("⏳ 待公布", "badge-slate") if event_utc > now_utc else ("📌 已發布／談話事件", "badge-blue")
    ref_v = fc_v if fc_v is not None else prev_v
    ref_lbl = "預期" if fc_v is not None else "前值"
    if ref_v is None:
        return (f"已公布：{actual_str}", "badge-blue")

    struct_code, _ = _assess_macro_structural_level(title_en, title_zh, polarity, act_v, actual_str)
    diff = act_v - ref_v
    tol = max(0.02, abs(ref_v) * 0.015)
    if abs(diff) <= tol:
        if polarity == "INFLATION" and struct_code == "HIGH_RESTRICTIVE":
            return (f"⚠️ 符合{ref_lbl}・但仍在通膨高位（難轉鴿）", "badge-amber")
        if polarity == "RATE" and struct_code == "HIGH_RESTRICTIVE":
            return (f"⚠️ 符合{ref_lbl}・維持高利率緊縮水位", "badge-amber")
        return (f"⚖️ 符合{ref_lbl}", "badge-amber")

    if polarity == "INFLATION":
        if diff > 0:
            return (f"🚨 高於{ref_lbl}（通膨偏熱・幣圈承壓）", "badge-red")
        return (f"⚡ 低於{ref_lbl}（短線反抽・仍處高位）" if struct_code == "HIGH_RESTRICTIVE" else f"✅ 低於{ref_lbl}（通膨降溫・偏多）", "badge-cyan" if struct_code == "HIGH_RESTRICTIVE" else "badge-green")
    if polarity == "UNEMP":
        return (f"📉 高於{ref_lbl}（就業降溫）", "badge-amber") if diff > 0 else (f"📈 低於{ref_lbl}（就業強勁）", "badge-blue")
    if polarity == "RATE":
        return (f"⚠️ 高於{ref_lbl}（偏鷹緊縮）", "badge-red") if diff > 0 else (f"✅ 低於{ref_lbl}（偏鴿寬鬆）", "badge-green")
    if polarity == "GROWTH":
        if act_v < 0 <= ref_v:
            return ("🚨 意外轉負（衰退警戒）", "badge-red")
        return (f"📈 優於{ref_lbl}（景氣韌性）", "badge-green") if diff > 0 else (f"📉 低於{ref_lbl}（景氣放緩）", "badge-amber")
    return (f"高於{ref_lbl}" if diff > 0 else f"低於{ref_lbl}", "badge-blue")


def _build_structural_market_events(center_utc: datetime) -> List[CalendarItem]:
    """Deterministic institutional events: Quadruple Witching, Deribit Monthly Expiry, 2026-2027 US Holidays."""
    out: List[CalendarItem] = []
    seen_ym = set()
    for offset_days in (-28, 0, 28, 56):
        d = (center_utc + timedelta(days=offset_days)).date()
        ym = (d.year, d.month)
        if ym in seen_ym:
            continue
        seen_ym.add(ym)
        yr, mo = ym
        first_day = dt.date(yr, mo, 1)
        next_mo = dt.date(yr + 1, 1, 1) if mo == 12 else dt.date(yr, mo + 1, 1)
        fridays: List[dt.date] = []
        cur = first_day
        while cur < next_mo:
            if cur.weekday() == 4:
                fridays.append(cur)
            cur += dt.timedelta(days=1)

        if mo in (3, 6, 9, 12) and len(fridays) >= 3:
            qw_date = fridays[2]
            qw_ts = pd.Timestamp(f"{qw_date.isoformat()} 16:00:00", tz=NY_TZ_NAME).tz_convert("UTC").to_pydatetime()
            out.append(CalendarItem(
                event_id=f"MKT_QW_{qw_date.isoformat()}",
                event_utc=qw_ts, category="market", importance=3,
                title_zh="⚡ 美股「四巫日」季度衍生品大結算",
                title_en="US Quadruple Witching Derivatives Expiration",
                forecast_str="季度換倉爆量", actual_str="定時結算",
                verdict_zh="⚡ 尾盤爆量高波動窗口", verdict_cls="badge-amber",
                triggers_blackout=False, related_symbol="BTC / ETH / 跨資產",
                what_is_it="每年 3、6、9、12 月第三個週五，美股四大衍生品同時到期結算，常帶動加密市場連動波動。",
                impact_guide="尾盤成交量暴增 2～3 倍，留意結算前後假插針。",
                quant_rule="BTC/ETH 雙引擎嚴守 15m/4H 收盤確認與止損保護。",
            ))

        if fridays:
            exp_date = fridays[-1]
            exp_ts = datetime(exp_date.year, exp_date.month, exp_date.day, 8, 0, tzinfo=UTC_TZ)
            is_qtr = mo in (3, 6, 9, 12)
            lbl_q = "季度＋月度" if is_qtr else "月度"
            out.append(CalendarItem(
                event_id=f"MKT_DERIBIT_{exp_date.isoformat()}",
                event_utc=exp_ts, category="market", importance=3 if is_qtr else 2,
                title_zh=f"🪙 BTC／ETH {lbl_q}選擇權大交割 (16:00)",
                title_en=f"Crypto {lbl_q} Options Expiry (08:00 UTC)",
                forecast_str="最大痛點解鎖", actual_str="16:00 交割",
                verdict_zh="🪙 交割後易出新趨勢", verdict_cls="badge-amber",
                triggers_blackout=False, related_symbol="BTC / ETH",
                what_is_it="每月最後一個週五下午 4 點（UTC+8）結算數十億至上百億美元 BTC/ETH 選擇權。",
                impact_guide="交割前易受最大痛點壓制；解除對沖後常出現真突破。",
                quant_rule="下午 16:00 恰逢 4H 收盤整點，雙引擎照常依收盤訊號判定。",
            ))

    # Full 2026 Q4 – 2027 US Market Holiday Calendar
    us_holidays = [
        ("2026-11-26", "🏛️ 美股感恩節休市", "Thanksgiving Day (NYSE Closed)"),
        ("2026-12-24", "🏛️ 平安夜美股提前收盤（系統低流動性休市保護）", "Christmas Eve (NYSE Early Close)"),
        ("2026-12-25", "🏛️ 聖誕節美股休市（系統低流動性休市保護）", "Christmas Day (NYSE Closed)"),
        ("2027-01-01", "🏛️ 元旦新年美股休市（系統低流動性休市保護）", "New Year's Day (NYSE Closed)"),
        ("2027-01-18", "🏛️ 馬丁路德金恩紀念日美股休市", "MLK Jr. Day (NYSE Closed)"),
        ("2027-02-15", "🏛️ 總統日美股休市", "Presidents' Day (NYSE Closed)"),
        ("2027-03-26", "🏛️ 耶穌受難日美股休市", "Good Friday (NYSE Closed)"),
        ("2027-05-31", "🏛️ 陣亡將士紀念日美股休市", "Memorial Day (NYSE Closed)"),
        ("2027-06-18", "🏛️ 六月節美股休市", "Juneteenth (NYSE Closed)"),
        ("2027-07-05", "🏛️ 美國獨立紀念日補休", "Independence Day Observed (NYSE Closed)"),
        ("2027-09-06", "🏛️ 美國勞動節美股休市", "Labor Day (NYSE Closed)"),
        ("2027-11-25", "🏛️ 美股感恩節休市", "Thanksgiving Day (NYSE Closed)"),
        ("2027-12-24", "🏛️ 聖誕節補休（系統低流動性休市保護）", "Christmas Day Observed (NYSE Closed)"),
    ]
    for d_iso, zh_t, en_t in us_holidays:
        h_ts = pd.Timestamp(f"{d_iso} 09:30:00", tz=NY_TZ_NAME).tz_convert("UTC").to_pydatetime()
        if abs((h_ts - center_utc).days) <= 60:
            is_pause_day = d_iso.endswith(("-12-24", "-12-25", "-12-26", "-12-31", "-01-01"))
            out.append(CalendarItem(
                event_id=f"MKT_HOL_{d_iso}",
                event_utc=h_ts, category="market", importance=2,
                title_zh=zh_t, title_en=en_t,
                forecast_str="底層美股休市", actual_str="低流動性提醒",
                verdict_zh="⏸️ 暫停開新單" if is_pause_day else "🏛️ 流動性偏薄",
                verdict_cls="badge-amber" if is_pause_day else "badge-slate",
                triggers_blackout=False, related_symbol="BTC / ETH",
                what_is_it="紐約證交所與那斯達克官方休市日，全球機構交易量顯著下降。",
                impact_guide="休市期間加密貨幣易出現低量假突破與掃單插針。",
                quant_rule=(
                    "聖誕／元旦低流動性保護期：系統自動暫停 BTC/ETH 開新單（既有持倉止損照常運作）。"
                    if is_pause_day else "一般美股假日：照常運行訊號判定，留意盤中假突破。"
                ),
            ))
    return out


def fetch_full_chinese_calendar(
    session: requests.Session,
    now_utc: datetime,
    high_risk_pattern: re.Pattern[str],
    fallback_events: List[Dict[str, str]],
) -> List[CalendarItem]:
    """Fetch unified USD macro calendar (TradingView + ForexFactory + Fallback + Market Structure)."""
    start_dt = (now_utc - timedelta(days=14)).replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = (now_utc + timedelta(days=45)).replace(hour=23, minute=59, second=59, microsecond=0)
    seen_buckets: Dict[Tuple[str, int], Tuple[CalendarItem, str]] = {}  # (item, polarity)

    vip_kw_pat = re.compile(
        r"Beige Book|Jackson Hole|Testifies|Testimony|Monetary Policy Report|"
        r"Trump|White House|Treasury Secretary|Bessent|Tariff|SEC Chair|"
        r"10-Year Note Auction|30-Year Bond Auction|Fed(?:'s|’s)?\s+.*Speaks|FOMC Member|FOMC Minutes",
        re.I,
    )

    try:
        tv_url = (
            "https://economic-calendar.tradingview.com/events"
            f"?from={start_dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
            f"&to={end_dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')}&countries=US"
        )
        resp = session.get(
            tv_url,
            headers={"Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/"},
            timeout=12,
        )
        if resp.status_code == 200:
            for row in (resp.json().get("result", []) or []):
                raw_imp = int(row.get("importance", -1))
                title_en = str(row.get("title") or "").strip()
                ind_en = str(row.get("indicator") or "").strip()
                combo_en = f"{title_en} {ind_en}"
                is_kw = bool(high_risk_pattern.search(combo_en))
                is_vip = bool(vip_kw_pat.search(combo_en))
                if raw_imp < 0 and not (is_kw or is_vip):
                    continue
                try:
                    ev_utc = datetime.fromisoformat(str(row.get("date") or "").replace("Z", "+00:00")).astimezone(UTC_TZ)
                except Exception:
                    continue

                t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, ind_en)
                if raw_imp == 0 and t_zh.startswith("美國經濟指標：") and not (is_kw or is_vip):
                    continue

                unit, scale = row.get("unit"), row.get("scale")
                prev_s = _fmt_econ_val(row.get("previous"), unit, scale)
                fc_s = _fmt_econ_val(row.get("forecast"), unit, scale)
                act_s = _fmt_econ_val(row.get("actual"), unit, scale)

                is_red_blackout = (raw_imp >= 1 and is_kw) or (cat == "fed" and raw_imp >= 1) or bool(
                    re.search(r"\b(CPI|Core CPI|Non-?Farm|NFP|FOMC|Core PCE|ISM|Retail Sales|GDP|PPI)\b", combo_en, re.I)
                )
                imp_level = 3 if (raw_imp >= 1 or is_red_blackout) else 2
                v_zh, v_cls = _compute_macro_verdict(act_s, fc_s, prev_s, pol, ev_utc, now_utc, title_en=title_en, title_zh=t_zh)
                q_rule = (
                    "🚨 自動鎖倉熔斷：公布前 2H ～ 後 1H 暫停 BTC/ETH 開新單（既有持倉止損照常運作）。"
                    if is_red_blackout else "一般觀察事件：不觸發強制鎖倉，依雙引擎正常確認訊號運作。"
                )
                bkey = (t_zh, int(ev_utc.timestamp()) // 600)
                ci = CalendarItem(
                    event_id=f"TV_{row.get('id') or int(ev_utc.timestamp())}",
                    event_utc=ev_utc, category=cat, importance=imp_level,
                    title_zh=t_zh, title_en=title_en,
                    previous_str=prev_s or "—", forecast_str=fc_s or "—",
                    actual_str=act_s or ("尚未公布" if ev_utc > now_utc else "—"),
                    verdict_zh=v_zh, verdict_cls=v_cls,
                    triggers_blackout=is_red_blackout, related_symbol="BTC / ETH (USD)",
                    what_is_it=what, impact_guide=guide, quant_rule=q_rule,
                )
                existing = seen_buckets.get(bkey)
                if existing is None or (ci.actual_str not in ("—", "尚未公布") and existing[0].actual_str in ("—", "尚未公布")):
                    seen_buckets[bkey] = (ci, pol)
    except Exception as exc:
        logger.warning("TradingView calendar fetch warning: %s", exc)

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
                is_fed_speech = is_fed_chair or bool(re.search(r"FOMC Member .* Speaks|Fed Vice Chair|Fed(?:'s|’s)?\s+.*Speaks", title_en, re.I))
                if not (is_high or is_med or is_kw or is_fed_speech):
                    continue
                try:
                    ev_utc = datetime.fromisoformat(str(item.get("date", "")).replace("Z", "+00:00")).astimezone(UTC_TZ)
                except Exception:
                    continue
                t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(title_en, "")
                bkey = (t_zh, int(ev_utc.timestamp()) // 600)
                if bkey in seen_buckets:
                    ex, ex_pol = seen_buckets[bkey]
                    updated = False
                    if ex.forecast_str == "—" and item.get("forecast"):
                        ex.forecast_str = str(item["forecast"])
                        updated = True
                    if ex.previous_str == "—" and item.get("previous"):
                        ex.previous_str = str(item["previous"])
                        updated = True
                    # Recompute verdict_zh whenever FF backfills forecast/previous!
                    if updated:
                        ex.verdict_zh, ex.verdict_cls = _compute_macro_verdict(
                            ex.actual_str if ex.actual_str not in ("—", "尚未公布") else "",
                            ex.forecast_str if ex.forecast_str != "—" else "",
                            ex.previous_str if ex.previous_str != "—" else "",
                            ex_pol, ex.event_utc, now_utc, title_en=ex.title_en, title_zh=ex.title_zh,
                        )
                    if is_high or is_fed_chair:
                        ex.triggers_blackout = True
                        ex.importance = 3
                    continue

                is_red = is_high or is_fed_chair or (is_kw and impact.lower() != "low")
                imp_lvl = 3 if is_red else 2
                prev_s = str(item.get("previous") or "").strip()
                fc_s = str(item.get("forecast") or "").strip()
                v_zh, v_cls = _compute_macro_verdict("", fc_s, prev_s, pol, ev_utc, now_utc, title_en=title_en, title_zh=t_zh)
                seen_buckets[bkey] = (
                    CalendarItem(
                        event_id=f"FF_{int(ev_utc.timestamp())}_{len(seen_buckets)}",
                        event_utc=ev_utc, category=cat, importance=imp_lvl,
                        title_zh=t_zh, title_en=title_en,
                        previous_str=prev_s or "—", forecast_str=fc_s or "—",
                        actual_str="尚未公布" if ev_utc > now_utc else "已發布",
                        verdict_zh=v_zh, verdict_cls=v_cls,
                        triggers_blackout=is_red, related_symbol="BTC / ETH (USD)",
                        what_is_it=what, impact_guide=guide,
                        quant_rule="🚨 自動鎖倉熔斷：公布前 2H ～ 後 1H 暫停 BTC/ETH 開新單。" if is_red else "一般觀察事件：依雙引擎正常確認運作。",
                    ),
                    pol,
                )
    except Exception as exc:
        logger.debug("ForexFactory supplement skipped: %s", exc)

    if not seen_buckets:
        for fb in fallback_events:
            try:
                ev_utc = datetime.fromisoformat(fb["utc"].replace("Z", "+00:00")).astimezone(UTC_TZ)
            except Exception:
                continue
            if not (start_dt <= ev_utc <= end_dt):
                continue
            t_zh, cat, pol, what, guide = _translate_and_enrich_usd_event(fb["title"], "")
            bkey = (t_zh, int(ev_utc.timestamp()) // 600)
            seen_buckets[bkey] = (
                CalendarItem(
                    event_id=f"FB_{int(ev_utc.timestamp())}",
                    event_utc=ev_utc, category=cat, importance=3,
                    title_zh=t_zh, title_en=fb["title"],
                    actual_str="尚未公布" if ev_utc > now_utc else "已發布",
                    verdict_zh="⏳ 待公布" if ev_utc > now_utc else "📌 已發布",
                    verdict_cls="badge-slate", triggers_blackout=True,
                    related_symbol="BTC / ETH (USD)", what_is_it=what, impact_guide=guide,
                    quant_rule="🚨 自動鎖倉熔斷：公布前 2H ～ 後 1H 暫停 BTC/ETH 開新單。",
                ),
                pol,
            )

    items = [pair[0] for pair in seen_buckets.values()]
    items.extend(_build_structural_market_events(now_utc))
    items.sort(key=lambda x: (x.event_utc, -x.importance))
    return items


def summarize_calendar_expectation_context(
    calendar_items: Optional[List[CalendarItem]],
    now_utc: datetime,
    btc_ret20_pct: float = 0.0,
    btc_pos120: float = 0.5,
) -> str:
    if not calendar_items:
        return "近 72H 無重磅美元預期差事件"
    recent_rel: List[CalendarItem] = []
    upcoming: List[CalendarItem] = []
    for it in calendar_items:
        if it.category not in ("fed", "macro"):
            continue
        dt_h = (it.event_utc - now_utc).total_seconds() / 3600.0
        if -72.0 <= dt_h <= 0.0 and it.importance >= 2 and parse_numeric_prefix(it.actual_str) is not None:
            recent_rel.append(it)
        elif 0.0 < dt_h <= 72.0 and (it.triggers_blackout or it.importance >= 3):
            upcoming.append(it)
    parts: List[str] = []
    if recent_rel:
        recent_rel.sort(key=lambda x: (x.importance, x.event_utc), reverse=True)
        r0 = recent_rel[0]
        parts.append(f"近72H：{r0.title_zh} {r0.actual_str} vs 預期 {r0.forecast_str} → {r0.verdict_zh}")
    if upcoming:
        upcoming.sort(key=lambda x: (x.event_utc, -x.importance))
        u0 = upcoming[0]
        parts.append(f"即將公布：{u0.date_tw_str[5:]} {u0.time_tw_str} {u0.title_zh}（預期 {u0.forecast_str}）")
    return " ｜ ".join(parts) if parts else "近 72H 無重磅美元預期差事件"


def merge_live_speeches_into_calendar(
    calendar_items: List[CalendarItem],
    radar: Optional[SpatiotemporalRadarSnapshot],
    now_utc: datetime,
) -> List[CalendarItem]:
    out = list(calendar_items)
    fs = getattr(radar, "fed_speak", None) if radar is not None else None
    if fs is None or not getattr(fs, "items", None):
        return out
    existing_fed = [it for it in out if it.category == "fed"]
    for idx, fi in enumerate(fs.items[:6]):
        sp_low = (fi.speaker or "").lower()
        t_low = (fi.title or "").lower()[:24]
        is_dup = any(
            abs((ex.event_utc - fi.published_utc).total_seconds()) <= 7200
            and ((sp_low and sp_low.split()[-1] in f"{ex.title_zh} {ex.title_en}".lower()) or (t_low[:12] in f"{ex.title_zh} {ex.title_en}".lower()))
            for ex in existing_fed
        )
        if is_dup:
            continue
        tag_zh = _tag_fed_headline_zh(fi.title)
        tone_score = float(fi.tone_score)
        imp_lvl = 3 if abs(tone_score) >= 0.75 else 2
        guide = (
            "偏鷹談話：推升利率預期與美元，對 BTC/ETH 上行形成壓力。" if tone_score >= 0.75
            else ("偏鴿談話：舒緩緊縮壓力，有利 BTC/ETH 空頭回補。" if tone_score <= -0.75 else "立場中性，回歸技術結構。")
        )
        ci = CalendarItem(
            event_id=f"FEDSPEAK_{int(fi.published_utc.timestamp())}_{idx}",
            event_utc=fi.published_utc, category="fed", importance=imp_lvl,
            title_zh=f"🎙️ {fi.speaker}（{tag_zh}）：{fi.title[:72]}",
            title_en=fi.title, forecast_str="鷹鴿語氣監測",
            actual_str=fi.tone_label_zh, verdict_zh=f"{fi.tone_label_zh} ({tone_score:+.1f})",
            verdict_cls=fi.tone_cls, triggers_blackout=False, related_symbol="BTC / ETH · Fed 談話",
            what_is_it=f"來源：{fi.source}（{fi.published_tw_str} UTC+8），已納入前瞻預期偏向鎖。",
            impact_guide=guide, quant_rule="談話語氣已即時納入「前瞻預期偏向鎖（Fed 官員談話語氣）」投票。",
        )
        out.append(ci)
        existing_fed.append(ci)
    out.sort(key=lambda x: (x.event_utc, -x.importance))
    return out


# ==============================================================================
# Single Unified Event Classifier & Scenario Generator (Spotlight == Calendar!)
# ==============================================================================

def classify_event_kind(title_en: str, title_zh: str, category: str = "") -> str:
    combo = f"{title_en} {title_zh}"
    if re.search(r"Core PCE|PCE Price|Core CPI|\bCPI\b|Inflation Rate|Core PPI|\bPPI\b|Average Hourly Earnings", combo, re.I):
        return "INFLATION"
    if re.search(r"FOMC.*(Decision|Rate)|Interest Rate Decision|Federal Funds Rate", combo, re.I):
        return "FOMC_RATE"
    if category == "fed" or re.search(r"Fed(?:'s|’s)?\s+.*Speaks|Powell|Warsh|FOMC Minutes|Press Conference|Meeting Minutes", combo, re.I):
        return "FED_SPEECH"
    if re.search(r"Unemployment Rate|Jobless Claims", combo, re.I):
        return "UNEMP"
    if re.search(r"Non-?Farm|\bNFP\b|\bGDP\b|Retail Sales|\bISM\b|\bPMI\b|Consumer Sentiment|Consumer Confidence|Durable Goods", combo, re.I):
        return "NFP_GROWTH"
    if re.search(r"Crude Oil|EIA Crude", combo, re.I):
        return "OIL"
    return "GENERIC"


def build_event_scenario_analysis(
    title_zh: str,
    title_en: str,
    category: str,
    forecast_str: str,
    previous_str: str,
    actual_str: str = "",
    radar: Optional[SpatiotemporalRadarSnapshot] = None,
    impact_guide: str = "",
    include_preest: bool = True,
) -> Dict[str, Any]:
    """Single source of truth for Bull / In-Line / Bear scenarios across Spotlight & Calendar."""
    ev_kind = classify_event_kind(title_en, title_zh, category)
    fc_clean = forecast_str if forecast_str not in ("", "—", "待定") else ""
    fc_num = parse_numeric_prefix(forecast_str)
    combo = f"{title_en} {title_zh}"

    if ev_kind == "INFLATION":
        is_mom = bool(re.search(r"m/m|MoM|月增", combo, re.I)) and not bool(re.search(r"y/y|YoY|年增", combo, re.I))
        high_infl = (fc_num is not None) and ("%" in forecast_str) and ((fc_num >= 0.30) if is_mom else (fc_num >= 3.0))
        bull_cond = f"< {fc_clean}" if fc_clean else "低於預期"
        neu_cond = f"= {fc_clean}" if fc_clean else "符合預期"
        bear_cond = f"> {fc_clean}" if fc_clean else "高於預期"
        if high_infl:
            bull_body = "低於預期但絕對值仍處通膨高位 → BTC/ETH 易短線空頭回補反抽，不急追長紅，等 15m/4H 收盤確認。"
            neu_body = f"符合預期（{fc_clean} 仍偏高）→ Fed 難轉鴿、公布瞬間易上下插針，維持箱體紀律。"
            bear_body = "高於預期＋高位再惡化 → 強化緊縮與美元壓力，BTC/ETH 順勢空單具延續力、勿逆勢接刀。"
        else:
            bull_body = "通膨確定降溫 → 實質利率與 DXY 回落，利多 BTC/ETH 順勢走強。"
            neu_body = "數據無意外 → 公布瞬間防雙向插針洗盤，以技術箱體與止損為準。"
            bear_body = "通膨黏性超預期 → 強化偏鷹預期，BTC/ETH 承壓防跌破箱底。"
    elif ev_kind == "FOMC_RATE":
        bull_cond, bull_body = "降息／轉鴿點陣圖", "流動性預期打開、美元走弱 → BTC/ETH 易突破上攻。"
        neu_cond, neu_body = "按兵不動", "記者會問答易來回掃單，嚴格遵守鎖倉窗，等收盤表態。"
        bear_cond, bear_body = "升息／鷹派點陣圖", "緊縮超出預期 → 估值承壓，嚴防破箱急殺。"
    elif ev_kind == "FED_SPEECH":
        bull_cond, bull_body = "口風偏鴿（淡化通膨）", "下調緊縮預期、殖利率回落 → 有利 BTC/ETH 反彈。"
        neu_cond, neu_body = "重申依賴數據", "缺乏明確指引 → 維持既有箱體與雙引擎訊號。"
        bear_cond, bear_body = "口風偏鷹（抗通膨優先）", "推升 DXY 與殖利率 → BTC/ETH 承壓、謹慎接多。"
    elif ev_kind == "UNEMP":
        bull_cond, bull_body = "溫和小升（略鬆）", "勞動市場溫和降溫 → 舒緩緊縮壓力，利多 BTC/ETH。"
        neu_cond, neu_body = "符合預期", "未改變利率路徑 → 短震後回歸技術結構。"
        bear_cond, bear_body = "驟降過熱 或 失控飆升", "過熱推升鷹派風險；失控飆升則引發衰退去槓桿急殺。"
    elif ev_kind == "NFP_GROWTH":
        bull_cond, bull_body = "溫和略優於預期", "符合軟著陸劇本（景氣穩、不逼 Fed 轉鷹）→ 偏多 BTC/ETH。"
        neu_cond, neu_body = "符合預期", "預期已消化 → 短線洗盤後回歸箱體邊界與確認訊號。"
        bear_cond, bear_body = "過熱大超 或 明顯失速", "過熱推高殖利率壓抑幣圈；明顯失速引發避險拋壓。"
    elif ev_kind == "OIL":
        bull_cond, bull_body = "庫存大增（壓低油價）", "緩解通膨預期與殖利率壓力 → 對 BTC/ETH 偏利多。"
        neu_cond, neu_body = "符合預期", "油價維持區間波動 → 總經分數不變。"
        bear_cond, bear_body = "庫存大減（推升油價）", "WTI 走高強化通膨黏性 → 壓抑風險資產。"
    else:
        bull_cond = f"優於預期（{fc_clean}）" if fc_clean else "優於市場預期"
        neu_cond = f"符合預期（{fc_clean}）" if fc_clean else "符合市場預期"
        bear_cond = f"低於預期（{fc_clean}）" if fc_clean else "低於市場預期"
        bull_body = impact_guide or "風險偏好回溫，觀察能否放量突破壓力區。"
        neu_body = "多數預期已提前反映，防插針洗盤，嚴守止損紀律。"
        bear_body = "預期差轉空將放大波動，靜待 15m/4H 收盤確認。"

    preest = (
        compute_inflation_event_preestimate(title_zh, title_en, forecast_str, previous_str, radar=radar)
        if (include_preest and ev_kind == "INFLATION") else None
    )
    return {
        "kind": ev_kind,
        "bull_cond": bull_cond, "bull_body": bull_body,
        "neu_cond": neu_cond, "neu_body": neu_body,
        "bear_cond": bear_cond, "bear_body": bear_body,
        "preest": preest,
    }
