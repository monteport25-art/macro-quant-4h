"""Pure HTML renderers for the 3-layer BTC+ETH Dual-Engine v3 War Room.

Zero network calls, zero file I/O side effects, zero Gold radar, zero overlapping SVG bubble map,
and zero unescaped external HTML injection.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from calendar_engine import CalendarItem, build_event_scenario_analysis
from catalysts_radar import (
    CoinCatalystRadarSnapshot,
    MarketShockSnapshot,
    _catalyst_verdict_badge,
)
from macro_data import (
    TW_TZ,
    SpatiotemporalRadarSnapshot,
    VixSnapshot,
    classify_wti_tone,
    explain_macro_component_zh,
    regime_zh_short,
)


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def render_macro_tab_html(
    macro_ctx: Dict[str, Any],
    macro_snap: Any,
    radar: Optional[SpatiotemporalRadarSnapshot],
    vix_snap: Optional[VixSnapshot],
) -> str:
    """Consolidated Tab 2: 4H Macro Diff + 5-Step Causal Chain + Wall St 5 Cards + v3 Radar Details."""
    if radar is None:
        return '<div class="card"><div class="muted">總經雷達資料尚未載入。</div></div>'

    bias_info = macro_ctx["bias_info"]
    chain = macro_ctx["causal_chain"]
    prev_st = bias_info.get("prev_state") or {}
    curr_st = bias_info["curr_state"]
    prev_ref = bias_info["prev_label_ref"]
    changed_rows = bias_info["changed_rows"]
    unchanged_rows = bias_info["unchanged_rows"]

    macro_score = float(getattr(macro_snap, "lag1_score", 0.0)) if macro_snap is not None else 0.0
    macro_reg = str(getattr(macro_snap, "lag1_regime", "NEUTRAL")) if macro_snap is not None else "NEUTRAL"
    macro_date = str(getattr(macro_snap, "lag1_date_str", "")) if macro_snap is not None else ""
    macro_latest = str(getattr(macro_snap, "latest_date_str", "")) if macro_snap is not None else ""
    comps = getattr(macro_snap, "components", {}) if macro_snap is not None else {}
    oil_comp = comps.get("CL=F", {}) if isinstance(comps, dict) else {}
    oil_score = float(oil_comp.get("score", 0.0)) if isinstance(oil_comp, dict) else 0.0
    oil_roc5 = float(bias_info["oil_roc5"])

    # Degraded FRED banner
    degraded_banner = ""
    if getattr(radar, "fred_degraded", False):
        miss = ", ".join(getattr(radar, "fred_missing_series", []) or [])
        degraded_banner = (
            f'<div class="cat-warn" style="margin-bottom:12px;">⚠️ <b>FRED 總經數據部分降級</b>：'
            f'暫時無法取得 <code>{_esc(miss)}</code>，前瞻預期鎖第 3 票已自動暫停計票（不會使用假預設值幹擾交易），'
            f'並已暫停寫入 <code>macro_history.json</code>。</div>'
        )

    # Tile 1: Crypto / US Macro Summary (exact v3 rule wording!)
    prev_bias_opt = prev_st.get("bias_score")
    if prev_bias_opt is not None:
        pb, db = float(prev_bias_opt), float(bias_info["delta_bias"])
        db_cls = "neg" if db <= -0.20 else ("pos" if db >= 0.20 else "muted")
        bias_pair_html = (
            f'<span class="muted" style="font-size:0.86rem;">{pb:+.2f}</span> <span class="muted">→</span> '
            f'<strong class="{"neg" if bias_info["bias_score"] < 0 else ("pos" if bias_info["bias_score"] > 0 else "amber-txt")}" style="font-size:1.18rem;">{bias_info["bias_score"]:+.2f}</strong> '
            f'<span class="{db_cls}" style="font-size:0.78rem;font-weight:700;">({db:+.2f})</span>'
        )
    else:
        bias_pair_html = f'<strong class="cyan" style="font-size:1.18rem;">{bias_info["bias_score"]:+.2f}</strong> <span class="muted" style="font-size:0.75rem;">/ ±10</span>'

    if macro_reg == "RISK_OFF":
        reg_filter_zh = "BTC 箱體空單 50/50 拆單・逆勢多單 100% 全平"
    elif macro_reg == "RISK_ON":
        reg_filter_zh = "BTC 箱體多單 50/50 拆單・逆勢空單 100% 全平"
    else:
        reg_filter_zh = "BTC 箱體多空皆維持 50/50 拆單"

    is_bf = radar.active_gear_code != "CHOP_HARVEST"
    gear_cls = "badge-red" if radar.active_gear_code == "BIG_FISH_SHORT" else ("badge-green" if radar.active_gear_code == "BIG_FISH_LONG" else ("badge-amber" if is_bf else "badge-cyan"))

    # Tile 2: WTI Oil (uses EXACT SAME classify_wti_tone as Step 1!)
    st_df = radar.daily_df
    last_r = st_df.iloc[-1] if (st_df is not None and not st_df.empty) else {}
    oil_px = float(radar.wti_oil_usd)
    oil_pct = float(radar.oil_pct252) * 100.0
    oil_from_hi60 = float(last_r.get("oil_from_hi60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    oil_from_lo60 = float(last_r.get("oil_from_lo60_pct", 0.0)) if hasattr(last_r, "get") else 0.0
    wti_status_zh, wti_b_cls, wti_txt_cls, _ = classify_wti_tone(oil_px, oil_from_hi60, oil_from_lo60)
    prev_oil_opt = prev_st.get("wti_oil")
    if prev_oil_opt is not None and abs(oil_px - float(prev_oil_opt)) >= 0.30:
        doil = oil_px - float(prev_oil_opt)
        oil_delta_html = f'<span class="{"neg" if doil > 0 else "pos"}" style="font-size:0.76rem;font-weight:700;">上根 ${float(prev_oil_opt):.2f} → {doil:+.2f}</span>'
    else:
        oil_delta_html = f'<span class="muted" style="font-size:0.75rem;">4H 持平 · 近5日 <b class="{"neg" if oil_roc5 > 0 else "pos"}">{oil_roc5:+.1f}%</b></span>'

    # Changed-only diff table
    if changed_rows:
        tr_parts = [
            f'<tr><td class="span-2" data-label="有變動的指標"><strong>{_esc(r["label"])}</strong></td>'
            f'<td class="muted" data-label="{_esc(prev_ref)}">{_esc(r["prev_str"])}</td>'
            f'<td data-label="本次 4H"><strong>{_esc(r["curr_str"])}</strong></td>'
            f'<td data-label="變化"><strong class="{r["impact_cls"]}">{_esc(r["delta_str"])}</strong></td>'
            f'<td class="{r["impact_cls"]} span-2" data-label="解讀" style="font-size:0.76rem;">{_esc(r["impact_zh"])}</td></tr>'
            for r in changed_rows
        ]
        diff_body_html = (
            f'<div class="table-wrap" style="margin-top:10px;"><table class="compact-diff-table resp-table">'
            f'<thead><tr><th>本根 4H 有變動的指標</th><th>{_esc(prev_ref)}</th><th>本次 4H</th><th>變化</th><th>市場解讀</th></tr></thead>'
            f'<tbody>{"".join(tr_parts)}</tbody></table></div>'
        )
    else:
        no_chg = f"✅ 本根 4H 核心總經指標與 {_esc(prev_ref)} 持平" if bias_info["used_prev"] else "ℹ️ 已建立本根 4H 基準快照，下根 4H 將自動比對變化。"
        diff_body_html = f'<div class="diff-flat-note">{no_chg}</div>'

    unchanged_html = (
        '<div class="diff-unchanged-line"><span class="muted">無變動：</span>'
        + " · ".join(f'<span>{_esc(r["label"])} <b>{_esc(r["curr_str"])}</b></span>' for r in unchanged_rows)
        + "</div>"
    ) if unchanged_rows else ""

    # 5-Step Crypto/US Causal Chain
    chain_steps_html = "".join(
        f'<div class="chain-step {_esc(lk.get("step_tone_cls", ""))}">'
        f'<div class="cs-top"><span class="cs-title">{_esc(lk["step"])}</span>'
        f'<span class="badge {lk["badge_cls"]}" style="font-size:0.62rem;padding:1px 6px;">{_esc(lk["status_zh"])}</span></div>'
        f'<div class="cs-metrics">{lk["metrics_html"]}</div></div>'
        for lk in chain["links"]
    )
    puzzle_pills_html = "".join(
        f'<span class="badge {p_cls}" style="font-size:0.71rem;padding:2px 8px;">{_esc(p_txt)}</span>'
        for p_txt, p_cls in chain["puzzle_pills"]
    )
    chain_ded_detail_html = "".join(
        f'<div><b>{_esc(lk["step"])}：</b>{_esc(lk["deduction_zh"])}</div>' for lk in chain["links"]
    )

    # Wall Street 5 Cards (NQ=F, DX-Y.NYB, ^TNX, CL=F, ^VIX)
    macro_cards: List[str] = []
    for ticker, comp in comps.items():
        sc = float(comp["score"])
        sc_cls = "pos" if sc > 0 else ("neg" if sc < 0 else "muted")
        roc5_cls = "pos" if comp["roc5_pct"] >= 0 else "neg"
        val_str = f"{comp['close']:,.2f} {comp['unit']}".strip()
        st_zh, gd_zh = explain_macro_component_zh(ticker, comp["close"], comp["ma20"], comp["roc5_pct"], sc)
        macro_cards.append(
            f'<div class="card">'
            f'<div class="card-top"><div><div class="ticker-name">{_esc(comp["label"])}</div><div class="ticker-code">代號 {_esc(ticker)}</div></div>'
            f'<span class="score-pill {sc_cls}">貢獻 {sc:+.1f} / ±{comp["max_abs"]:.0f}</span></div>'
            f'<div class="macro-price">{val_str}</div>'
            f'<div style="margin-bottom:6px;"><span class="badge {"badge-green" if sc > 0 else ("badge-red" if sc < 0 else "badge-amber")}">{_esc(st_zh)}</span></div>'
            f'<div class="macro-meta"><span>5日漲跌 <strong class="{roc5_cls}">{comp["roc5_pct"]:+.2f}%</strong></span>'
            f'<span>離20日線 <strong>{comp["vs_ma20_pct"]:+.2f}%</strong></span></div>'
            f'<div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {_esc(gd_zh)}</div>'
            f'</div>'
        )
    if vix_snap is not None:
        v_roc_cls = "neg" if vix_snap.roc5_pct > 0 else "pos"
        v_vs_ma = ((vix_snap.close / vix_snap.ma20 - 1.0) * 100.0) if vix_snap.ma20 else 0.0
        macro_cards.append(
            f'<div class="card">'
            f'<div class="card-top"><div><div class="ticker-name">華爾街 VIX 恐慌指數</div><div class="ticker-code">代號 ^VIX</div></div>'
            f'<span class="badge {vix_snap.badge_cls}">{_esc(vix_snap.level_zh)}</span></div>'
            f'<div class="macro-price">{vix_snap.close:.2f}</div>'
            f'<div class="macro-meta"><span>5日變動 <strong class="{v_roc_cls}">{vix_snap.roc5_pct:+.2f}%</strong></span>'
            f'<span>離20日線 <strong>{v_vs_ma:+.2f}%</strong></span></div>'
            f'<div class="muted" style="font-size:0.73rem;margin-top:8px;padding-top:7px;border-top:1px solid var(--border);line-height:1.45;">💡 {_esc(vix_snap.plain_guide)}</div>'
            f'</div>'
        )

    regime_label = regime_zh_short(macro_reg)
    regime_cls = "badge-green" if macro_reg == "RISK_ON" else ("badge-red" if macro_reg == "RISK_OFF" else "badge-amber")
    score_pct = max(0.0, min(100.0, (macro_score + 8.0) / 16.0 * 100.0))

    # Collapsible 6-dimension raw Big Fish Radar telemetry (v3 wording only)
    fw_txt = f"{radar.fed_watch.label_zh}（{radar.fed_watch.curve_summary_zh}）" if radar.fed_watch else "暫無 ZQ 期貨報價"
    fs_txt = f"{radar.fed_speak.stance_label_zh}（{radar.fed_speak.stance_score:+.2f}）" if radar.fed_speak else "暫無最新談話"
    radar_drawer = (
        f'<details class="guide-drawer" style="margin-top:12px;">'
        f'<summary>🐋 展開大魚雷達 6 維度原始數據與判讀理由（基準日 {_esc(radar.ref_date_str)}）</summary>'
        f'<div class="guide-body">'
        f'<div><b>當前檔位：</b><span class="badge {gear_cls}">{_esc(radar.active_gear_label_zh)}</span></div>'
        f'<div><b>判讀說明：</b>{_esc(radar.verdict_reason_zh)}</div>'
        f'<div class="macro-meta" style="flex-wrap:wrap;gap:10px;margin-top:4px;">'
        f'<span>空頭壓力 <b>{radar.bear_macro_pts:.2f}</b> / 多頭推力 <b>{radar.bull_macro_pts:.2f}</b></span>'
        f'<span>CPI 年增 <b>{radar.cpi_yoy_pct:.2f}%</b> · 核心 <b>{radar.core_cpi_yoy_pct:.2f}%</b></span>'
        f'<span>2Y-FF <b>{radar.fed_hike_spread:+.2f}%</b> · 10Y實質 <b>{radar.us10y_real_yield:.2f}%</b></span>'
        f'<span>DXY <b>{radar.dxy_close:.2f}</b> · HY利差 <b>{radar.hy_credit_spread:.2f}%</b></span>'
        f'<span>BTC 120日位階 <b>{radar.btc_pos120*100:.0f}%</b> (20日 {radar.btc_ret20_pct:+.1f}%)</span>'
        f'</div>'
        f'<div><b>CME FedWatch：</b>{_esc(fw_txt)} ｜ <b>Fed 官員語氣：</b>{_esc(fs_txt)}</div>'
        f'</div></details>'
    )

    return f"""
    {degraded_banner}
    <section class="card top-macro-diff-card" id="top-macro-diff-card" style="margin-bottom:14px;">
      <div class="sec-head" style="margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h2>📊 總經變動快報與 5 步因果鏈</h2>
          <span class="pill" style="font-size:0.72rem;padding:2px 9px;">對比：<strong>{_esc(prev_ref)}</strong></span>
          <span class="badge {bias_info['trend_cls']}" style="font-size:0.72rem;padding:2px 8px;">{_esc(bias_info['trend_lbl'])}</span>
        </div>
        <span class="muted" style="font-size:0.74rem;">生效日線：{_esc(macro_date)} ｜ 最新美股收盤：{_esc(macro_latest)}</span>
      </div>
      <div class="grid-2" style="gap:10px;">
        <div class="macro-mini-tile" style="border-top-color:{'var(--red)' if bias_info['dir_code'] == 'BEAR' else ('var(--green)' if bias_info['dir_code'] == 'BULL' else 'var(--amber)')};">
          <div class="mm-head"><span>🌐 幣圈／美股總經</span><span class="badge {gear_cls}" style="font-size:0.65rem;padding:1px 6px;">{_esc(radar.active_gear_label_zh.split('（')[0])}</span></div>
          <div class="mm-main"><span class="badge {bias_info['dir_cls']}" style="font-size:0.76rem;padding:2px 8px;">{_esc(bias_info['dir_lbl'].split('（')[0])}</span> {bias_pair_html}</div>
          <div class="mm-sub">總經評分 <b>{macro_score:+.1f}/±8</b> → {_esc(reg_filter_zh)} · VIX <b>{float(curr_st['vix']):.1f}</b></div>
        </div>
        <div class="macro-mini-tile" style="border-top-color:{'var(--red)' if wti_txt_cls == 'neg' else ('var(--green)' if wti_txt_cls == 'pos' else 'var(--amber)')};">
          <div class="mm-head"><span>🛢️ WTI 原油（通膨先行錨）</span><span class="badge {wti_b_cls}" style="font-size:0.65rem;padding:1px 6px;">{_esc(wti_status_zh)}</span></div>
          <div class="mm-main"><strong class="{wti_txt_cls}" style="font-size:1.28rem;">${oil_px:.2f}</strong> {oil_delta_html}</div>
          <div class="mm-sub">60日高點 <b>{oil_from_hi60:+.1f}%</b> · 年內位階 <b>{oil_pct:.0f}%</b> · 貢獻 <b>{oil_score:+.1f}分</b></div>
        </div>
      </div>
      {diff_body_html}
      {unchanged_html}
      <div class="macro-causal-chain-box" id="macro-causal-chain-box" style="margin-top:12px;">
        <div class="fwd-head">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>🧭 幣圈・美股 5 步大局因果推演</strong>
            <span class="badge {chain['stage_badge_cls']}" style="font-size:0.73rem;padding:2px 9px;">{_esc(chain['stage_label_zh'])}</span>
          </div>
          <span class="muted" style="font-size:0.71rem;">綠＝緩和利多 ｜ 紅＝劣化利空 ｜ 灰＝持平</span>
        </div>
        <div class="chain-5-grid">{chain_steps_html}</div>
        <div class="fwd-body" style="margin-top:8px;">{_esc(chain['narrative_zh'])}</div>
        <div class="chain-puzzle-row">
          <span class="muted" style="font-size:0.73rem;font-weight:700;">🧩 {_esc(chain['puzzle_title_zh'])}：</span>
          {puzzle_pills_html}
        </div>
        {chain.get('daily_table_html', '')}
        <details class="chain-guide">
          <summary>📖 展開本次 5 步數據推演摘要</summary>
          <div class="guide-body" style="margin-top:6px;">{chain_ded_detail_html}</div>
        </details>
      </div>
      {radar_drawer}
    </section>

    <div class="sec-head">
      <h2>🌐 華爾街跨資產基礎指標與 VIX（嚴格隔日生效）</h2>
      <span class="muted">總經評分決定 BTC 箱體到對邊要「50/50 拆單」或「100% 全平」</span>
    </div>
    <div class="card" style="margin-bottom:12px;">
      <div class="regime-box">
        <span class="badge {regime_cls}" style="font-size:0.86rem;padding:4px 11px;">{_esc(regime_label)}</span>
        <div style="font-size:0.98rem;font-weight:700;">
          總經綜合評分：<span class="cyan">{macro_score:+.1f}</span> <span class="muted">/ ±8.0（{_esc(reg_filter_zh)}）</span>
        </div>
      </div>
      <div class="gauge-wrap"><div class="gauge-pin" style="left:{score_pct:.1f}%;"></div></div>
    </div>
    <div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));">{''.join(macro_cards)}</div>
    """


def render_calendar_tab_html(
    blackout: Any,
    now_utc: datetime,
    radar: Optional[SpatiotemporalRadarSnapshot],
    macro_ctx: Dict[str, Any],
    is_holiday: bool = False,
) -> str:
    """Consolidated Tab 3: Next-Event Spotlight + Fed Speak Digest + Interactive Calendar (NO earnings)."""
    cal_items: List[CalendarItem] = list(getattr(blackout, "calendar_items", []) or [])
    is_active_bo = bool(getattr(blackout, "is_blackout", False) and getattr(blackout, "active_event", None))
    target_ev = blackout.active_event if is_active_bo else (getattr(blackout, "next_event", None) or getattr(blackout, "next_watch_event", None))
    if target_ev is None and cal_items:
        future_hi = sorted(
            [it for it in cal_items if it.category in ("macro", "fed") and it.event_utc > now_utc and it.importance >= 2],
            key=lambda x: (-x.importance, x.event_utc),
        )
        target_ev = future_hi[0] if future_hi else None

    if is_active_bo:
        lock_pill = '<span class="badge badge-red">🚨 熔斷鎖倉生效中</span>'
    elif is_holiday:
        lock_pill = '<span class="badge badge-amber">⏸️ 美股節日休市・暫停開新單</span>'
    else:
        lock_pill = '<span class="badge badge-green">🟢 目前可交易（公布前2H～後1H鎖倉）</span>'

    spotlight_html = ""
    if target_ev is not None:
        ev_utc: datetime = target_ev.event_utc
        ev_title_zh = getattr(target_ev, "display_title", None) or getattr(target_ev, "title_zh", None) or getattr(target_ev, "title", "重要經濟數據")
        ev_title_en = str(getattr(target_ev, "title_en", None) or getattr(target_ev, "title", "") or "")
        ev_fc = str(getattr(target_ev, "forecast", None) or getattr(target_ev, "forecast_str", "") or "—")
        ev_prev = str(getattr(target_ev, "previous", None) or getattr(target_ev, "previous_str", "") or "—")
        ev_cat = str(getattr(target_ev, "category", "") or "macro")
        sc = build_event_scenario_analysis(
            title_zh=ev_title_zh, title_en=ev_title_en, category=ev_cat,
            forecast_str=ev_fc, previous_str=ev_prev, radar=radar, include_preest=True,
        )
        ev_tw = ev_utc.astimezone(TW_TZ)
        w_names = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")
        ev_time_lbl = f"{w_names[ev_tw.weekday()]} {ev_tw.strftime('%Y-%m-%d %H:%M')} UTC+8"
        diff_s = int((ev_utc - now_utc).total_seconds())
        cd_txt = "已公布／解讀中" if diff_s <= 0 else (
            f"{diff_s // 86400}天 {(diff_s % 86400) // 3600}小時 {(diff_s % 3600) // 60}分"
            if diff_s >= 86400 else f"{diff_s // 3600}小時 {(diff_s % 3600) // 60}分"
        )
        target_ms = int(ev_utc.timestamp() * 1000)
        preest = sc.get("preest")
        preest_html = ""
        if preest is not None:
            preest_html = (
                f'<div class="ne-preest-box">'
                f'<div class="ne-preest-head"><strong>{_esc(preest["title_zh"])}</strong>'
                f'<span class="badge {preest["lean_cls"]}" style="font-size:0.70rem;">{_esc(preest["lean_lbl"])}</span>'
                f'<span class="ne-preest-range">推估 <strong class="cyan">{_esc(preest["range_str"])}</strong></span></div>'
                f'<div class="ne-preest-body">{_esc(preest["oil_link_zh"])}</div>'
                f'<div class="ne-preest-verdict">{_esc(preest["verdict_zh"])}</div></div>'
            )
        front_run = macro_ctx["causal_chain"].get("front_run_note_zh", "")
        front_html = f'<div class="ne-frontrun-bar"><strong>⚡ 大局週期視角：</strong>{_esc(front_run)}</div>' if front_run else ""

        spotlight_html = f"""
        <section class="card next-event-forecast-card" id="next-event-forecast-card" style="margin-bottom:12px;">
          <div class="sec-head" style="margin-bottom:6px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <h2>🎯 下一個重磅事件焦點</h2>
              {lock_pill}
            </div>
          </div>
          <div class="ne-event-bar">
            <div class="ne-event-title-wrap">
              <div class="ne-title">{_esc(ev_title_zh)}</div>
              <div class="ne-time">{_esc(ev_time_lbl)} ｜ 倒數 <strong class="amber-txt js-event-countdown" data-target-ms="{target_ms}">{_esc(cd_txt)}</strong></div>
            </div>
            <div class="ne-nums">
              <div class="ne-num-item"><span>市場預期</span><strong class="cyan">{_esc(ev_fc)}</strong></div>
              <div class="ne-num-item"><span>前值</span><strong>{_esc(ev_prev)}</strong></div>
            </div>
          </div>
          {front_html}
          {preest_html}
          <div class="scenario-grid">
            <div class="sc-card sc-bull"><div class="sc-head">🟢 利多情境 <span>{_esc(sc['bull_cond'])}</span></div><div class="sc-body">{_esc(sc['bull_body'])}</div></div>
            <div class="sc-card sc-neu"><div class="sc-head">🟡 符合預期 <span>{_esc(sc['neu_cond'])}</span></div><div class="sc-body">{_esc(sc['neu_body'])}</div></div>
            <div class="sc-card sc-bear"><div class="sc-head">🔴 利空情境 <span>{_esc(sc['bear_cond'])}</span></div><div class="sc-body">{_esc(sc['bear_body'])}</div></div>
          </div>
        </section>"""

    # Latest released + Fed Speak digest
    digest_parts: List[str] = []
    rel_ev = getattr(blackout, "latest_released_event", None)
    if rel_ev is not None:
        digest_parts.append(
            f'<div style="margin-bottom:6px;">📌 <strong>最新已公布：</strong>{_esc(rel_ev.display_title)}'
            f'（{_esc(rel_ev.event_tw_str)}）｜實際 <strong>{_esc(rel_ev.actual)}</strong>'
            f' · 預期 {_esc(rel_ev.forecast)} · 前值 {_esc(rel_ev.previous)}'
            f' → <span class="cyan">{_esc(rel_ev.verdict_zh)}</span></div>'
        )
    fs_snap = radar.fed_speak if (radar is not None and radar.fed_speak is not None) else None
    if fs_snap is not None:
        heads = "".join(
            f'<span style="display:inline-block;margin:2px 8px 2px 0;font-size:0.74rem;color:#cbd5e1;">'
            f'<span class="badge {fi.tone_cls}" style="font-size:0.65rem;">{_esc(fi.tone_label_zh)}</span> '
            f'{_esc(fi.speaker)}：{_esc(fi.title[:70])}（{_esc(fi.published_tw_str)}）</span>'
            for fi in fs_snap.items[:4]
        )
        digest_parts.append(
            f'<div>🎙️ <strong>聯準會官員談話即時解讀：</strong>'
            f'<span class="badge {fs_snap.badge_cls}">{_esc(fs_snap.stance_label_zh)}</span> '
            f'{_esc(fs_snap.summary_zh)}{f"<div style=margin-top:4px;>{heads}</div>" if heads else ""}</div>'
        )
    digest_html = (
        f'<div class="card" style="margin-bottom:12px;"><div style="font-size:0.82rem;line-height:1.6;">{"".join(digest_parts)}</div></div>'
        if digest_parts else ""
    )

    # Interactive monthly calendar (strictly unified scenarios, NO earnings!)
    tw_now = now_utc.astimezone(TW_TZ)
    today_str = tw_now.strftime("%Y-%m-%d")
    serialized = []
    for it in cal_items:
        sc_it = build_event_scenario_analysis(
            title_zh=it.title_zh, title_en=it.title_en, category=it.category,
            forecast_str=it.forecast_str, previous_str=it.previous_str,
            actual_str=it.actual_str, radar=radar, impact_guide=it.impact_guide,
            include_preest=False,
        )
        serialized.append({
            "id": it.event_id,
            "date": it.date_tw_str,
            "time": it.time_tw_str,
            "category": it.category,
            "importance": it.importance,
            "title": it.title_zh,
            "title_en": it.title_en,
            "prev": it.previous_str,
            "forecast": it.forecast_str,
            "actual": it.actual_str,
            "verdict": it.verdict_zh,
            "verdict_cls": it.verdict_cls,
            "blackout": it.triggers_blackout,
            "symbol": it.related_symbol,
            "what": it.what_is_it,
            "guide": it.impact_guide,
            "rule": it.quant_rule,
            "sc_bull_c": sc_it["bull_cond"],
            "sc_bull_b": sc_it["bull_body"],
            "sc_neu_c": sc_it["neu_cond"],
            "sc_neu_b": sc_it["neu_body"],
            "sc_bear_c": sc_it["bear_cond"],
            "sc_bear_b": sc_it["bear_body"],
        })

    cal_json = json.dumps(serialized, ensure_ascii=False).replace("</", "<\\/")
    return f"""
    {spotlight_html}
    {digest_html}
    <div class="sec-head">
      <h2>📅 財經月曆與重要事件（台灣時間 UTC+8）</h2>
      <div class="filter-btns">
        <button class="btn active" data-cal-filter="ALL">全部</button>
        <button class="btn" data-cal-filter="BLACKOUT">🚨 重磅鎖倉</button>
        <button class="btn" data-cal-filter="fed">🎙️ 聯準會</button>
        <button class="btn" data-cal-filter="market">🏛️ 市場結構</button>
      </div>
    </div>
    <div class="cal-layout">
      <div class="card cal-month-card">
        <div class="cal-month-head">
          <button type="button" class="btn" id="cal-prev-mo">‹ 上月</button>
          <strong id="cal-month-title">{tw_now.year} 年 {tw_now.month} 月</strong>
          <button type="button" class="btn" id="cal-next-mo">下月 ›</button>
        </div>
        <div class="cal-weekdays"><span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span></div>
        <div class="cal-grid-cells" id="cal-grid-cells"></div>
      </div>
      <div class="card cal-events-card">
        <div class="sec-head" style="margin-bottom:8px;">
          <div>
            <h3 id="cal-day-heading" style="margin:0;font-size:0.95rem;">近期 14 天重要事件</h3>
            <span class="muted" id="cal-day-sub" style="font-size:0.74rem;">點擊日曆日期篩選單日</span>
          </div>
          <button type="button" class="btn" id="cal-view-toggle">切換整月</button>
        </div>
        <div id="cal-events-list" class="cal-events-list"></div>
      </div>
    </div>
    <script>
      window.__QUANT_CALENDAR_DATA__ = {cal_json};
      window.__QUANT_TODAY_TW__ = "{today_str}";
    </script>
    """


def render_catalysts_and_microstructure_tab_html(
    market_shocks: Optional[MarketShockSnapshot],
    coin_catalysts: Optional[CoinCatalystRadarSnapshot],
    active_dir_map: Optional[Dict[str, str]] = None,
) -> str:
    """Consolidated Tab 4: Full Tier-2 Binance/OKX Microstructure + 14d BTC/ETH/MARKET Catalyst Feed."""
    # Tier-2 Microstructure Panel
    micro_html = ""
    if market_shocks is not None and market_shocks.telemetry:
        if market_shocks.alerts:
            head_badge = f'<span class="badge badge-red">🚨 {len(market_shocks.alerts)} 則盤中異動</span>'
        elif market_shocks.has_flow_warning:
            head_badge = '<span class="badge badge-amber">⚠️ 盤口警戒（未達急殺門檻）</span>'
        else:
            head_badge = '<span class="badge badge-green">✅ 盤口正常</span>'

        cards = []
        for sym in ("BTC", "ETH"):
            t = market_shocks.telemetry.get(sym)
            if t is None:
                continue
            r15_cls = "pos" if t.ret_15m_pct > 0 else ("neg" if t.ret_15m_pct < 0 else "muted")
            r1h_cls = "pos" if t.ret_1h_pct > 0 else ("neg" if t.ret_1h_pct < 0 else "muted")
            oi_1h = f"{t.oi_chg_1h_pct:+.2f}%" if t.oi_chg_1h_pct is not None else "—"
            oi_15m = f"{t.oi_chg_15m_pct:+.2f}%" if t.oi_chg_15m_pct is not None else "—"
            oi_b = f"${t.oi_usd/1e9:.2f}B" if (t.oi_usd and t.oi_usd > 0) else "—"
            fd = f"{t.funding_pct:+.4f}%" if t.funding_pct is not None else "—"
            lsr = f"{t.long_short_ratio:.2f}" if t.long_short_ratio is not None else "—"
            cards.append(
                f'<div class="card">'
                f'<div class="card-top"><div class="ticker-name">{"₿" if sym=="BTC" else "Ξ"} {sym} 盤口指紋</div>'
                f'<span class="badge {t.flow_cls}">{_esc(t.flow_label_zh)}</span></div>'
                f'<div class="kpi-row" style="margin-top:8px;">'
                f'<div class="kpi"><div class="k-lbl">15m / 1H 漲跌</div><div class="k-val {r15_cls}" style="font-size:1.0rem;">{t.ret_15m_pct:+.2f}%</div><div class="muted {r1h_cls}">1H {t.ret_1h_pct:+.2f}%</div></div>'
                f'<div class="kpi"><div class="k-lbl">15m 量比</div><div class="k-val" style="font-size:1.0rem;">{t.vol_ratio_15m:.1f}x</div><div class="muted">對比前20根均量</div></div>'
                f'<div class="kpi"><div class="k-lbl">OKX 未平倉 (OI)</div><div class="k-val" style="font-size:1.0rem;">{oi_1h}</div><div class="muted">15m {oi_15m} · {oi_b}</div></div>'
                f'<div class="kpi"><div class="k-lbl">資金費率 / 多空比</div><div class="k-val" style="font-size:1.0rem;">{fd}</div><div class="muted">LSR {lsr}</div></div>'
                f'</div></div>'
            )
        alert_rows = "".join(
            f'<div class="cat-warn" style="margin-top:8px;">'
            f'<span class="badge {a.verdict_cls}" style="margin-right:6px;">{_esc(a.verdict_zh)}</span>'
            f'<strong>{_esc(a.title_zh)}</strong> <span class="muted">｜{_esc(a.detail_zh)}</span></div>'
            for a in market_shocks.alerts
        )
        micro_html = (
            f'<section class="card" style="margin-bottom:14px;">'
            f'<div class="sec-head" style="margin-bottom:8px;"><h2>📡 二級即時資金指紋（幣安 15m 價量 ＋ OKX 5m OI / 費率 / 多空比）</h2>{head_badge}</div>'
            f'<div class="engine-detail-grid">{"".join(cards)}</div>{alert_rows}</section>'
        )

    # Full BTC/ETH/MARKET 14d Catalyst Feed
    if coin_catalysts is None or not coin_catalysts.profiles:
        return micro_html + '<div class="card"><div class="muted">目前尚無突發消息快訊。</div></div>'

    active_dirs = active_dir_map or {}
    sym_cards = []
    for sym in ("BTC", "ETH", "MARKET"):
        prof = coin_catalysts.profiles.get(sym)
        if prof is None:
            continue
        cur_dir = active_dirs.get(sym, "")
        dir_badge = f'<span class="badge badge-blue">目前持倉 {cur_dir}</span>' if cur_dir else ""
        items_html = ""
        for it in prof.items:
            v_lbl, v_cls = _catalyst_verdict_badge(it.impact, it.severity)
            age_s = f"{it.age_hours:.0f}h前" if it.age_hours >= 1 else "剛剛"
            title_disp = it.title_zh or it.title
            link_html = f'<a href="{_esc(it.url)}" target="_blank" rel="noopener noreferrer" style="color:#f8fafc;text-decoration:none;">{_esc(title_disp)}</a>' if it.url else _esc(title_disp)
            items_html += (
                f'<div style="padding:8px 0;border-top:1px solid var(--border);font-size:0.80rem;line-height:1.48;">'
                f'<div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:3px;">'
                f'<span class="badge {v_cls}" style="font-size:0.65rem;">{_esc(v_lbl)}</span>'
                f'<span class="badge badge-slate" style="font-size:0.65rem;">{_esc(it.category_zh)}</span>'
                f'<span class="muted" style="font-size:0.70rem;">{_esc(it.source)} · {_esc(it.published_tw_str)} ({age_s})</span></div>'
                f'<div style="font-weight:600;">{link_html}</div></div>'
            )
        if not items_html:
            items_html = '<div class="muted" style="padding:10px 0;font-size:0.78rem;">近 14 日無重大催化消息</div>'
        sym_cards.append(
            f'<div class="card">'
            f'<div class="card-top"><div><div class="ticker-name">{_esc(prof.name_zh)}</div>'
            f'<div class="ticker-code">{_esc(prof.tokenomics_note_zh)}</div></div>'
            f'<div style="display:flex;gap:6px;flex-wrap:wrap;">{dir_badge}<span class="badge {prof.net_bias_cls}">{_esc(prof.net_bias_zh)}</span></div></div>'
            f'<div style="margin-top:6px;">{items_html}</div></div>'
        )

    return (
        f'{micro_html}'
        f'<div class="sec-head"><h2>⚡ BTC / ETH / 全市場 6 大催化消息雷達（近 14 天・來源：{_esc(coin_catalysts.source)}）</h2>'
        f'<span class="muted">24H 焦點 {len(coin_catalysts.breaking_24h)} 則</span></div>'
        f'<div style="display:flex;flex-direction:column;gap:12px;">{"".join(sym_cards)}</div>'
    )


def render_system_guide_html() -> str:
    """100% rewritten encyclopedia strictly for BTC Dynamic Shifting Box + ETH V1 Dual-Engine v3."""
    return """
    <div class="sec-head">
      <h2>📖 BTC＋ETH 雙引擎 v3 白話百科與看盤指南</h2>
      <span class="badge badge-cyan">50/50 獨立子帳本・零未來函數</span>
    </div>
    <div class="grid-3" style="margin-bottom:14px;">
      <div class="card">
        <div class="ticker-name" style="margin-bottom:6px;">① 10 秒看盤流程</div>
        <div class="muted" style="font-size:0.80rem;line-height:1.6;">
          1. 先看首頁頂部<b>「即時開單決策雷達」</b>：判斷現在是休市／鎖倉／開單／持倉／待機。<br>
          2. 掃一眼<b>「盤勢摘要帶」</b>與<b>「共用前瞻鎖」</b>：只有出現盤口異動或高衝擊新聞時才需展開。<br>
          3. 想排查為何沒開單，點開下方 BTC/ETH 卡片裡的「近 48H 原始訊號」折疊表。
        </div>
      </div>
      <div class="card">
        <div class="ticker-name" style="margin-bottom:6px;">② 為什麼 ETH 用舊版 V1？</div>
        <div class="muted" style="font-size:0.80rem;line-height:1.6;">
          ETH 動態箱體寬度常達 10%～15%。若比照 BTC 把止損放到箱外，單筆倉位會被迫縮成 1/5（錯過暴跌大賺段）。<br>
          維持舊版 V1 <b>緊貼 15m 壓力／支撐窄止損（≤1.2%）</b>，並在 ETH 自身箱體外緣 20% 接受插針爆量 ≥1.5x 配對 4H 確認，兼顧高勝率與爆發力。
        </div>
      </div>
      <div class="card">
        <div class="ticker-name" style="margin-bottom:6px;">③ 保護與熔斷機制</div>
        <div class="muted" style="font-size:0.80rem;line-height:1.6;">
          • <b>數據鎖倉：</b>CPI / NFP / FOMC / 核心 PCE 公布<b>前 2H ～ 後 1H</b> 暫停開新單。<br>
          • <b>節日休市保護：</b>聖誕（12/24～26）與元旦（12/31～1/1）美股休市低流動性期間暫停開新單。<br>
          • <b>防接飛刀：</b>大魚多燈與前瞻偏多鎖均須日線收盤站上 <b>EMA20</b> 才准做多。<br>
          • <b>單向結算帳本：</b>以 <code>last_reconciled_ts_ms</code> 單向推進，絕不回溯重播歷史 K 線。
        </div>
      </div>
    </div>

    <div class="card">
      <div class="ticker-name" style="margin-bottom:8px;">📊 雙引擎核心參數與進出規則總表</div>
      <div class="table-wrap">
        <table class="resp-table">
          <thead>
            <tr><th>模組 / 模式</th><th>風險比例</th><th>進場觸發條件</th><th>止損 / 止盈與出場規則</th></tr>
          </thead>
          <tbody>
            <tr>
              <td data-label="模組 / 模式"><strong>BTC 動態箱體（震盪）</strong></td>
              <td data-label="風險比例"><strong>2%</strong></td>
              <td data-label="進場觸發條件">1D 橫盤 ≥5 天、寬 3.5%～10%；48h 雙重確認（15m MACD/RSI(60/40) 背離＋4H 2B/1-2-3），或箱緣 20% 緊貼 15m MACD/RSI 背離 ≤1.2% 快攻。</td>
              <td data-label="止損 / 止盈">箱外 0.25×日ATR 止損；對邊 10% 內止盈（≥1.2R）。<b>順大環境/中性</b>先鎖 50%、尾倉保本＋3.5×日ATR 追蹤；<b>逆大環境</b> 100% 全平。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>BTC 前瞻預期鎖</strong></td>
              <td data-label="風險比例"><strong>4%</strong></td>
              <td data-label="進場觸發條件">CME FedWatch＋Fed 談話＋總經壓力 <b>3/3 共振</b>；只做順勢邊箱緣 35%（對稱 48h 雙重確認或緊貼 15m ≤1.2%）。</td>
              <td data-label="止損 / 止盈">箱外 0.5% 止損（過寬退回原始止損）；不設止盈，破箱後啟動 +2R 保本＋3.5×日ATR 追蹤。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>BTC 大魚雷達</strong></td>
              <td data-label="風險比例"><strong>6%</strong></td>
              <td data-label="進場觸發條件">大魚亮燈（支援 <code>BIG_FISH</code> 雙向）＋ 4H 關鍵位 15m MACD 背離＋收盤放量 ≥1.2x＋收盤影線拒絕 ≥50%（原始止損 ≤1.2%）。</td>
              <td data-label="止損 / 止盈">箱內放箱外 0.5%，否則用 15m 原始止損；不設止盈，+2R 保本＋3.5×日ATR 追蹤＋雷達翻轉出場。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>ETH V1（震盪）</strong></td>
              <td data-label="風險比例"><strong>2%</strong></td>
              <td data-label="進場觸發條件">48h 雙重確認（15m MACD 背離＋4H 2B/1-2-3）；ETH 箱體（寬 ≤15%）外緣 20% 額外開放插針爆量 ≥1.5x。</td>
              <td data-label="止損 / 止盈">緊貼 15m/4H 原始止損；固定 <b>3R 限價全平止盈</b>。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>ETH V1（前瞻偏鎖）</strong></td>
              <td data-label="風險比例"><strong>2.5%</strong></td>
              <td data-label="進場觸發條件">共用 3/3 前瞻預期鎖，封鎖逆勢邊；對稱 48h 雙重確認或緊貼 15m ≤1.2%（不採箱緣插針量）。</td>
              <td data-label="止損 / 止盈">緊貼原始止損；不設止盈，+2R 保本＋3.5×日ATR 追蹤。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>ETH V1（大魚雷達）</strong></td>
              <td data-label="風險比例"><strong>3%</strong></td>
              <td data-label="進場觸發條件">共用 BTC 大魚雷達（＋ETH 日線 EMA20 防接飛刀）；緊貼 15m 背離＋放量 ≥1.2x（原始止損 ≤1.2%）。</td>
              <td data-label="止損 / 止盈">緊貼原始止損（不放箱外）；不設止盈，+2R 保本＋3.5×日ATR 追蹤＋雷達翻轉出場。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>讓位與反手保護</strong></td>
              <td data-label="風險比例">自動控管</td>
              <td data-label="進場觸發條件">未進入「保本長抱」之倉位遇反向訊號會自動平倉反手；BTC 震盪單（含尾倉）遇 6% 大魚訊號自動讓位。</td>
              <td data-label="止損 / 止盈">已鎖定保本長抱（<code>be_done=1</code>）之大魚/前瞻單<b>絕不反手</b>；鎖倉/休市期間亦暫停反手。</td>
            </tr>
            <tr>
              <td data-label="模組 / 模式"><strong>FRED 降級安全閥</strong></td>
              <td data-label="風險比例">風控保護</td>
              <td data-label="進場觸發條件">若關鍵 FRED 指標（CPI/Core/DFF/DGS2/DFII10/HY）缺席，系統標記 <code>fred_degraded=True</code>。</td>
              <td data-label="止損 / 止盈">絕不拿假預設值投前瞻票，並暫停污染 <code>macro_history.json</code>。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    """
