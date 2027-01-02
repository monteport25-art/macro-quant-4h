"""Slim backward-compatible facade re-exporting v3 modular components.

All legacy dead code, Gold macro radar, bStocks earnings, 10 unused altcoin configs,
and disabled trend-chart pipeline have been removed. Active code lives in:
  - `macro_data.py`      (FRED, VIX, Fed Speak, CME FedWatch, Spatiotemporal Radar, Causal Chain)
  - `calendar_engine.py` (US macro calendar, unified event classifier & scenario engine)
  - `catalysts_radar.py` (BTC/ETH/MARKET 6-pillar catalysts & Tier-2 OKX/Binance microstructure)
  - `dashboard_cards.py` (Pure HTML renderers for Tabs 2-5)
"""

from calendar_engine import (
    CalendarItem,
    ECON_TRANSLATION_RULES,
    build_event_scenario_analysis,
    classify_event_kind,
    fetch_full_chinese_calendar,
    merge_live_speeches_into_calendar,
    summarize_calendar_expectation_context,
)
from catalysts_radar import (
    COIN_CATALYST_CONFIGS,
    CoinCatalystItem,
    CoinCatalystProfile,
    CoinCatalystRadarSnapshot,
    MarketShockAlert,
    MarketShockSnapshot,
    SymbolDerivativesTelemetry,
    _catalyst_verdict_badge,
    _classify_coin_catalyst_v2,
    detect_market_microstructure_shocks,
    fetch_coin_catalysts_radar,
)
from dashboard_cards import (
    render_calendar_tab_html,
    render_catalysts_and_microstructure_tab_html,
    render_macro_tab_html,
    render_system_guide_html,
)
from macro_data import (
    BASE_DIR,
    BINANCE_BASE_URLS,
    FRED_CACHE_DIR,
    FRED_SERIES_IDS,
    NY_TZ_NAME,
    TW_TZ,
    UTC_TZ,
    BinanceSpotClient,
    FedSpeakItem,
    FedSpeakSnapshot,
    FedWatchSnapshot,
    SpatiotemporalRadarSnapshot,
    VixSnapshot,
    _score_fed_headline,
    build_macro_context,
    classify_wti_tone,
    compute_inflation_event_preestimate,
    compute_macro_bias_and_delta,
    compute_macro_causal_cycle_forecast,
    explain_macro_component_zh,
    fetch_cme_fedwatch_futures,
    fetch_fed_speak_radar,
    fetch_spatiotemporal_radar,
    fetch_vix_snapshot,
    fmt_tw,
    normalize_exit_gear_override,
    parse_numeric_prefix,
    persist_macro_state,
    regime_zh_short,
)

__all__ = [
    "BASE_DIR", "BINANCE_BASE_URLS", "FRED_CACHE_DIR", "FRED_SERIES_IDS",
    "NY_TZ_NAME", "TW_TZ", "UTC_TZ",
    "BinanceSpotClient", "VixSnapshot", "fetch_vix_snapshot",
    "FedSpeakItem", "FedSpeakSnapshot", "fetch_fed_speak_radar", "_score_fed_headline",
    "FedWatchSnapshot", "fetch_cme_fedwatch_futures",
    "SpatiotemporalRadarSnapshot", "fetch_spatiotemporal_radar",
    "build_macro_context", "persist_macro_state", "compute_macro_bias_and_delta",
    "compute_macro_causal_cycle_forecast", "compute_inflation_event_preestimate",
    "classify_wti_tone", "normalize_exit_gear_override", "regime_zh_short",
    "explain_macro_component_zh", "parse_numeric_prefix", "fmt_tw",
    "CalendarItem", "ECON_TRANSLATION_RULES", "fetch_full_chinese_calendar",
    "merge_live_speeches_into_calendar", "summarize_calendar_expectation_context",
    "classify_event_kind", "build_event_scenario_analysis",
    "COIN_CATALYST_CONFIGS", "CoinCatalystItem", "CoinCatalystProfile", "CoinCatalystRadarSnapshot",
    "fetch_coin_catalysts_radar", "_classify_coin_catalyst_v2", "_catalyst_verdict_badge",
    "SymbolDerivativesTelemetry", "MarketShockAlert", "MarketShockSnapshot",
    "detect_market_microstructure_shocks",
    "render_macro_tab_html", "render_calendar_tab_html",
    "render_catalysts_and_microstructure_tab_html", "render_system_guide_html",
]
