"""Original War Room CSS & client-side JavaScript extracted verbatim from HEAD:macro_quant.py
(only switchTab list updated to the 5 kept tabs: ledger, calendar, macro, catalysts, guide).
"""

ORIGINAL_CSS = '    :root {\n      --bg: #080c14;\n      --panel: #101725;\n      --panel-2: #151f32;\n      --border: #1e293b;\n      --text: #f1f5f9;\n      --muted: #94a3b8;\n      --green: #10b981;\n      --red: #ef4444;\n      --amber: #f59e0b;\n      --cyan: #38bdf8;\n    }\n    * { box-sizing: border-box; }\n    body {\n      margin: 0;\n      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", Roboto, sans-serif;\n      background: var(--bg);\n      color: var(--text);\n      line-height: 1.45;\n    }\n    .wrap { max-width: 1180px; margin: 0 auto; padding: 14px 14px 40px; }\n\n    /* Compact Header */\n    header {\n      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;\n      gap: 10px; padding-bottom: 12px; border-bottom: 1px solid var(--border); margin-bottom: 14px;\n    }\n    h1 { margin: 0; font-size: 1.28rem; font-weight: 800; letter-spacing: 0.2px; }\n    .meta-pills { display: flex; flex-wrap: wrap; gap: 6px; font-size: 0.76rem; }\n    .pill { background: var(--panel); border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; color: var(--muted); }\n    .pill strong { color: var(--text); }\n\n    /* Top 3-Second Glance Strip */\n    .glance-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }\n    @media (max-width: 760px) { .glance-strip { grid-template-columns: 1fr; } }\n    .glance-box {\n      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;\n      padding: 12px 14px; cursor: pointer; transition: border-color 0.2s ease, background 0.2s ease;\n    }\n    .glance-box:hover { border-color: rgba(56, 189, 248, 0.45); background: #131c2e; }\n    .g-lbl { font-size: 0.74rem; color: var(--muted); display: flex; justify-content: space-between; align-items: center; }\n    .g-val { font-size: 1.32rem; font-weight: 800; margin: 3px 0 2px; }\n    .g-sub { font-size: 0.76rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }\n\n    /* Action Callout */\n    .callout {\n      border-radius: 10px; padding: 10px 14px; margin-bottom: 14px; font-size: 0.88rem;\n      border: 1px solid var(--border); line-height: 1.5;\n    }\n    .callout-entry { background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.5); color: #d1fae5; }\n    .callout-danger { background: rgba(239, 68, 68, 0.14); border-color: rgba(239, 68, 68, 0.5); color: #fee2e2; }\n    .callout-hold { background: rgba(56, 189, 248, 0.10); border-color: rgba(56, 189, 248, 0.4); color: #e0f2fe; }\n    .callout-idle { background: var(--panel); border-color: var(--border); color: #cbd5e1; }\n\n    /* 3-Column Active Trading Cards */\n    .sig-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }\n    @media (max-width: 960px) { .sig-grid { grid-template-columns: 1fr; } }\n    .sig-card {\n      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;\n      padding: 14px; border-top: 3px solid var(--border); display: flex; flex-direction: column;\n    }\n    .sig-card.tone-long, .sig-card.tone-hold-long { border-top-color: var(--green); }\n    .sig-card.tone-short, .sig-card.tone-hold-short { border-top-color: var(--red); }\n    .sig-card.tone-wait { border-top-color: #475569; }\n    .sig-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }\n    .sym-title { font-size: 1.18rem; font-weight: 800; letter-spacing: 0.3px; }\n    .sym-sub { color: var(--muted); font-size: 0.78rem; margin-left: 5px; }\n    .price-row { margin: 8px 0 10px; }\n    .price-main { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }\n    .live-price { font-size: 1.65rem; font-weight: 800; color: #f8fafc; letter-spacing: -0.3px; transition: color 0.25s ease; }\n    .live-price.flash-up { color: #34d399; }\n    .live-price.flash-down { color: #f87171; }\n    .live-chg { font-size: 0.76rem; font-weight: 700; padding: 2px 7px; border-radius: 6px; background: var(--panel-2); }\n    .live-mini-tag { display: inline-block; font-size: 0.64rem; font-weight: 700; padding: 0 5px; border-radius: 4px; background: rgba(56, 189, 248, 0.16); color: var(--cyan); margin-left: 4px; vertical-align: middle; }\n    .live-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; vertical-align: middle; background: var(--amber); }\n    .live-dot.connected { background: var(--green); box-shadow: 0 0 8px rgba(16, 185, 129, 0.85); }\n    .live-dot.fallback { background: var(--amber); }\n    .live-dot.offline { background: var(--red); }\n\n    .focus-panel { border-radius: 10px; padding: 11px 12px; margin-bottom: 10px; flex: 1; }\n    .focus-hold { background: rgba(56, 189, 248, 0.06); border: 1px solid rgba(56, 189, 248, 0.25); }\n    .focus-new { background: rgba(16, 185, 129, 0.08); border: 1px solid rgba(16, 185, 129, 0.35); }\n    .focus-wait { background: var(--panel-2); border: 1px solid var(--border); display: flex; flex-direction: column; justify-content: center; }\n    .focus-main-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 8px; }\n    .right-align { text-align: right; }\n    .f-lbl { display: block; font-size: 0.72rem; color: var(--muted); margin-bottom: 2px; }\n    .f-big { font-size: 1.16rem; font-weight: 800; }\n    .f-sub { font-size: 0.82rem; font-weight: 700; opacity: 0.9; }\n    .sl-bar-row, .focus-meta-row { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.76rem; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n    .sl-pill { font-weight: 700; padding: 2px 7px; border-radius: 6px; background: rgba(15, 23, 42, 0.75); }\n    .milestone-line { font-size: 0.72rem; color: var(--muted); margin-top: 7px; }\n    .milestone-line b { color: #cbd5e1; }\n    .wait-main { font-size: 0.92rem; font-weight: 700; color: #e2e8f0; margin-bottom: 5px; }\n    .wait-sub { font-size: 0.75rem; color: var(--muted); }\n    .conf-strip { background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(56, 189, 248, 0.25); border-radius: 8px; padding: 6px 9px; margin-bottom: 8px; }\n    .conf-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.78rem; }\n    .priority-board { border-left: 3px solid var(--cyan); }\n    .priority-board.priority-hot { border-left: 3px solid var(--green); border-color: rgba(16, 185, 129, 0.45); background: rgba(16, 185, 129, 0.06); }\n    .breached-board-wrap { margin-top: 12px; padding-top: 10px; border-top: 1px dashed rgba(239, 68, 68, 0.45); }\n    .breached-board-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 6px 12px; margin-bottom: 8px; color: #fca5a5; font-size: 0.84rem; }\n    .breached-pos-table tr.breached-row { background: rgba(239, 68, 68, 0.06); opacity: 0.88; }\n    .sig-card.is-breached { border-color: rgba(239, 68, 68, 0.55); opacity: 0.86; }\n\n    /* Collapsible Technical Details */\n    .tech-details { font-size: 0.76rem; color: var(--muted); }\n    .tech-details summary { cursor: pointer; user-select: none; padding: 4px 2px; color: var(--muted); }\n    .tech-details summary:hover { color: var(--cyan); }\n    .ind-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; background: var(--panel-2); border-radius: 8px; padding: 8px; margin-top: 6px; font-size: 0.72rem; color: var(--muted); }\n    .ind-strip b { display: block; color: var(--text); font-size: 0.78rem; }\n\n    /* Compact BTC Watch Strip */\n    .btc-strip {\n      background: var(--panel); border: 1px solid var(--border); border-radius: 10px;\n      padding: 9px 14px; margin-bottom: 18px; display: flex; flex-wrap: wrap;\n      justify-content: space-between; align-items: center; gap: 10px; font-size: 0.82rem;\n    }\n    .btc-left, .btc-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }\n    .btc-px { font-size: 1.04rem; font-weight: 800; color: #f8fafc; }\n\n    /* Tabs for Secondary Details */\n    .tab-bar {\n      display: flex; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--border);\n      padding-bottom: 10px; margin-bottom: 14px;\n    }\n    .tab-btn {\n      background: var(--panel); border: 1px solid var(--border); color: var(--muted);\n      padding: 7px 14px; border-radius: 8px; font-size: 0.84rem; font-weight: 700;\n      cursor: pointer; transition: all 0.15s ease;\n    }\n    .tab-btn:hover { border-color: rgba(56, 189, 248, 0.5); color: var(--text); }\n    .tab-btn.active { background: rgba(56, 189, 248, 0.14); border-color: var(--cyan); color: var(--cyan); }\n    .tab-panel { display: none; }\n    .tab-panel.active { display: block; }\n\n    /* Shared Components inside Tabs */\n    .sec-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; }\n    h2 { margin: 0; font-size: 1.02rem; font-weight: 700; color: #f8fafc; }\n    .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }\n    .regime-box { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 10px; }\n    .gauge-wrap { width: 100%; height: 8px; border-radius: 999px; background: linear-gradient(90deg, #ef4444 0%, #f59e0b 50%, #10b981 100%); position: relative; margin-top: 6px; }\n    .gauge-pin { position: absolute; top: -4px; width: 16px; height: 16px; border-radius: 50%; background: #fff; border: 3px solid #0b0f17; transform: translateX(-50%); box-shadow: 0 0 0 2px var(--cyan); }\n    .grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }\n    .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }\n    @media (max-width: 960px) { .grid-4, .grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }\n    @media (max-width: 560px) { .grid-4, .grid-3 { grid-template-columns: 1fr; } }\n    .card-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px; }\n    .ticker-name { font-weight: 600; font-size: 0.9rem; }\n    .ticker-code { color: var(--muted); font-size: 0.74rem; }\n    .macro-price { font-size: 1.28rem; font-weight: 700; margin: 4px 0 8px; }\n    .macro-meta { display: flex; justify-content: space-between; font-size: 0.76rem; color: var(--muted); }\n    .score-pill { font-size: 0.76rem; font-weight: 700; padding: 2px 8px; border-radius: 6px; background: var(--panel-2); }\n    .badge { display: inline-block; font-size: 0.73rem; font-weight: 700; padding: 3px 9px; border-radius: 6px; letter-spacing: 0.3px; }\n    .badge-green { background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.4); }\n    .badge-red { background: rgba(239, 68, 68, 0.18); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.4); }\n    .badge-amber { background: rgba(245, 158, 11, 0.18); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.4); }\n    .badge-cyan { background: rgba(56, 189, 248, 0.18); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); }\n    .badge-slate { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.25); }\n    .pos { color: var(--green); }\n    .neg { color: var(--red); }\n    .neu { color: var(--amber); }\n    .cyan { color: var(--cyan); }\n    .muted { color: var(--muted); font-size: 0.76rem; }\n    code { background: rgba(15, 23, 42, 0.9); padding: 1px 5px; border-radius: 4px; font-size: 0.73rem; color: #93c5fd; }\n    .kpi-row { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }\n    @media (max-width: 720px) { .kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); } }\n    .kpi { background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }\n    .kpi .k-lbl { font-size: 0.72rem; color: var(--muted); }\n    .kpi .k-val { font-size: 1.2rem; font-weight: 800; margin-top: 2px; }\n    .table-wrap { overflow-x: auto; border-radius: 12px; border: 1px solid var(--border); background: var(--panel); }\n    table { width: 100%; border-collapse: collapse; font-size: 0.82rem; min-width: 700px; }\n    th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }\n    th { background: var(--panel-2); color: var(--muted); font-weight: 600; font-size: 0.75rem; }\n    tr:last-child td { border-bottom: none; }\n    .macro-row { background: rgba(56, 189, 248, 0.04); }\n    .sym-cell { vertical-align: middle; background: rgba(15, 23, 42, 0.45); }\n    .mode-tag { display: inline-block; padding: 2px 7px; border-radius: 5px; font-size: 0.72rem; font-weight: 600; }\n    .tag-tech { background: rgba(100, 116, 139, 0.25); color: #cbd5e1; }\n    .tag-macro { background: rgba(56, 189, 248, 0.18); color: #38bdf8; }\n    .eq-svg { width: 100%; height: auto; display: block; margin: 6px 0; }\n    .eq-foot { display: flex; justify-content: space-between; font-size: 0.75rem; color: var(--muted); gap: 8px; flex-wrap: wrap; }\n    .filter-btns { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }\n    .btn { background: var(--panel); border: 1px solid var(--border); color: var(--text); padding: 5px 10px; border-radius: 7px; font-size: 0.76rem; cursor: pointer; text-decoration: none; }\n    .btn.active, .btn:hover { border-color: var(--cyan); color: var(--cyan); }\n    .center { text-align: center; }\n    footer { text-align: center; color: var(--muted); font-size: 0.74rem; padding-top: 16px; margin-top: 22px; border-top: 1px solid var(--border); }\n\n    /* Guide Drawers ("資訊的資訊") & Interactive Monthly Calendar */\n    .guide-drawer { background: rgba(56, 189, 248, 0.05); border: 1px solid rgba(56, 189, 248, 0.28); border-radius: 10px; padding: 8px 12px; font-size: 0.80rem; }\n    .guide-drawer summary { cursor: pointer; font-weight: 700; color: var(--cyan); user-select: none; }\n    .guide-body { margin-top: 8px; color: #dbeafe; line-height: 1.55; display: flex; flex-direction: column; gap: 6px; font-size: 0.78rem; }\n    .guide-list { display: flex; flex-direction: column; gap: 8px; font-size: 0.80rem; color: #cbd5e1; line-height: 1.5; }\n    .cal-layout { display: grid; grid-template-columns: 390px minmax(0, 1fr); gap: 12px; align-items: start; }\n    @media (max-width: 980px) { .cal-layout { grid-template-columns: 1fr; } }\n    .cal-nav { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; }\n    .cal-weekdays { display: grid; grid-template-columns: repeat(7, 1fr); text-align: center; font-size: 0.74rem; color: var(--muted); font-weight: 700; margin-bottom: 6px; }\n    .cal-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 5px; }\n    .cal-cell {\n      min-height: 54px; border-radius: 8px; background: var(--panel-2); border: 1px solid var(--border);\n      padding: 5px 4px; cursor: pointer; display: flex; flex-direction: column; justify-content: space-between;\n      align-items: center; transition: all 0.14s ease;\n    }\n    .cal-cell:hover { border-color: rgba(56, 189, 248, 0.55); background: #172338; }\n    .cal-cell.muted-day { opacity: 0.32; cursor: default; }\n    .cal-cell.is-today { border-color: var(--amber); box-shadow: inset 0 0 0 1px rgba(245, 158, 11, 0.45); }\n    .cal-cell.is-selected { border-color: var(--cyan); background: rgba(56, 189, 248, 0.14); box-shadow: 0 0 0 1px var(--cyan); }\n    .cal-day-num { font-size: 0.80rem; font-weight: 700; }\n    .cal-dots { display: flex; gap: 3px; flex-wrap: wrap; justify-content: center; }\n    .dot-red, .dot-cyan, .dot-amber { display: inline-block; width: 7px; height: 7px; border-radius: 50%; }\n    .dot-red { background: var(--red); }\n    .dot-cyan { background: var(--cyan); }\n    .dot-amber { background: var(--amber); }\n    .cal-legend { display: flex; gap: 10px; flex-wrap: wrap; font-size: 0.72rem; margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border); }\n    .cal-event-list { display: flex; flex-direction: column; gap: 10px; max-height: 760px; overflow-y: auto; padding-right: 2px; }\n    .ev-card { background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid #475569; border-radius: 10px; padding: 11px 13px; }\n    .ev-card.ev-red { border-left-color: var(--red); }\n    .ev-card.ev-earn { border-left-color: var(--cyan); }\n    .ev-card.ev-mkt { border-left-color: var(--amber); }\n    .ev-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }\n    .ev-title { font-size: 0.94rem; font-weight: 800; color: #f8fafc; }\n    .ev-nums { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; background: rgba(15, 23, 42, 0.72); border: 1px solid var(--border); border-radius: 8px; padding: 7px 10px; margin: 7px 0; font-size: 0.77rem; }\n    .ev-nums span { color: var(--muted); display: block; font-size: 0.70rem; }\n    .ev-nums strong { font-size: 0.88rem; color: var(--text); }\n    .ev-meta-box { font-size: 0.76rem; color: #cbd5e1; line-height: 1.5; margin-top: 6px; padding-top: 6px; border-top: 1px dashed rgba(148, 163, 184, 0.2); }\n\n    /* Clean Top Hierarchy: Macro Diff + Next Event Forecast + Consolidated PnL Strip */\n    .macro-mini-grid { gap: 10px; }\n    .macro-mini-tile {\n      background: var(--panel-2); border: 1px solid var(--border); border-top: 3px solid var(--border);\n      border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 5px;\n    }\n    .mm-head { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.76rem; color: var(--muted); font-weight: 600; }\n    .mm-main { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; font-size: 0.92rem; }\n    .mm-sub { font-size: 0.75rem; color: var(--muted); line-height: 1.4; }\n    .compact-diff-table { min-width: 560px; font-size: 0.80rem; }\n    .compact-diff-table th, .compact-diff-table td { padding: 6px 10px; }\n    .diff-flat-note {\n      margin-top: 10px; padding: 8px 11px; border-radius: 8px; font-size: 0.80rem;\n      background: var(--panel-2); border: 1px solid var(--border); color: #cbd5e1;\n    }\n    .diff-unchanged-line {\n      margin-top: 8px; font-size: 0.74rem; color: var(--muted); line-height: 1.55;\n      padding: 6px 10px; border-radius: 8px; background: rgba(15, 23, 42, 0.55); border: 1px dashed rgba(148, 163, 184, 0.18);\n    }\n    .diff-unchanged-line b { color: #cbd5e1; }\n    .diff-verdict-line {\n      margin-top: 8px; font-size: 0.78rem; color: #dbeafe; line-height: 1.5;\n      padding: 7px 10px; border-radius: 8px; background: rgba(56, 189, 248, 0.06); border: 1px solid rgba(56, 189, 248, 0.22);\n    }\n    .macro-trend-box {\n      margin-top: 10px; padding: 10px 12px; border-radius: 10px;\n      background: rgba(8, 12, 20, 0.68); border: 1px solid rgba(56, 189, 248, 0.26);\n    }\n    .mtc-head {\n      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;\n      margin-bottom: 8px;\n    }\n    .mtc-title-wrap {\n      display: flex; align-items: center; gap: 8px; flex-wrap: wrap;\n      font-size: 0.84rem; color: #f8fafc;\n    }\n    .mtc-summary-pill {\n      font-size: 0.72rem; color: #cbd5e1; background: var(--panel-2);\n      border: 1px solid var(--border); border-radius: 999px; padding: 2px 9px;\n    }\n    .mtc-seg-group {\n      display: inline-flex; background: var(--panel-2); border: 1px solid var(--border);\n      border-radius: 8px; padding: 2px; gap: 2px;\n    }\n    .mtc-seg-btn {\n      appearance: none; border: none; background: transparent; color: var(--muted);\n      font-size: 0.73rem; font-weight: 600; padding: 4px 9px; border-radius: 6px;\n      cursor: pointer; transition: background 0.15s ease, color 0.15s ease;\n    }\n    .mtc-seg-btn:hover { color: #f8fafc; }\n    .mtc-seg-btn.active { background: rgba(56, 189, 248, 0.22); color: #38bdf8; }\n    .mtc-pills {\n      display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 7px;\n    }\n    .mtc-pill {\n      appearance: none; border: 1px solid var(--border); background: rgba(15, 23, 42, 0.75);\n      color: #cbd5e1; font-size: 0.71rem; font-weight: 600; padding: 3px 9px;\n      border-radius: 999px; cursor: pointer; transition: all 0.15s ease;\n    }\n    .mtc-pill:hover { border-color: rgba(56, 189, 248, 0.55); color: #f8fafc; }\n    .mtc-pill.active {\n      background: rgba(56, 189, 248, 0.18); border-color: rgba(56, 189, 248, 0.72); color: #38bdf8;\n    }\n    .mtc-readout {\n      display: flex; flex-direction: column; gap: 4px;\n      padding: 7px 10px; margin-bottom: 6px; border-radius: 8px;\n      background: var(--panel-2); border: 1px solid var(--border);\n      font-size: 0.75rem; color: #e2e8f0;\n    }\n    .mtc-readout-top {\n      display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px;\n    }\n    .mtc-readout-detail {\n      font-size: 0.73rem; color: #cbd5e1; line-height: 1.45;\n    }\n    .mtc-mode-bar {\n      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;\n      gap: 6px 10px; margin-bottom: 7px;\n    }\n    .mtc-overlay-toggle {\n      display: inline-flex; align-items: center; gap: 5px; font-size: 0.72rem; color: #fcd34d;\n      cursor: pointer; user-select: none; padding: 2px 8px; border-radius: 999px;\n      background: rgba(245, 158, 11, 0.08); border: 1px solid rgba(245, 158, 11, 0.30);\n    }\n    .mtc-overlay-toggle input { accent-color: #f59e0b; margin: 0; cursor: pointer; }\n    .mtc-log-wrap {\n      width: 100%; overflow-x: auto; max-height: 290px; overflow-y: auto;\n      border: 1px solid var(--border); border-radius: 8px; background: rgba(15, 23, 42, 0.72);\n    }\n    .mtc-log-table { width: 100%; border-collapse: collapse; font-size: 0.74rem; min-width: 520px; }\n    .mtc-log-table th {\n      position: sticky; top: 0; background: #0f172a; color: var(--muted); font-weight: 700;\n      text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border);\n    }\n    .mtc-log-table td { padding: 6px 8px; border-bottom: 1px solid rgba(148, 163, 184, 0.12); vertical-align: middle; }\n    .mtc-exhaust-box {\n      margin-top: 10px; padding: 9px 11px; border-radius: 9px;\n      background: rgba(15, 23, 42, 0.80); border: 1px solid rgba(245, 158, 11, 0.28);\n    }\n    .mtc-exhaust-head {\n      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;\n      font-size: 0.80rem; color: #f8fafc; margin-bottom: 4px;\n    }\n    .mtc-exhaust-action {\n      font-size: 0.75rem; color: #e2e8f0; line-height: 1.45; margin-bottom: 8px;\n    }\n    .mtc-check-grid {\n      display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 7px;\n    }\n    @media (max-width: 980px) {\n      .mtc-check-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }\n      .mtc-check-card:last-child:nth-child(odd) { grid-column: 1 / -1; }\n    }\n    @media (max-width: 560px) { .mtc-check-grid { grid-template-columns: 1fr; } }\n    .mtc-check-card {\n      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;\n      padding: 7px 8px; display: flex; flex-direction: column; gap: 3px;\n    }\n    .mtc-check-card.is-pass { border-color: rgba(16, 185, 129, 0.45); background: rgba(16, 185, 129, 0.06); }\n    .mtc-check-card.is-partial { border-color: rgba(245, 158, 11, 0.40); background: rgba(245, 158, 11, 0.05); }\n    .mtc-check-card.is-wait { border-color: rgba(148, 163, 184, 0.24); }\n    .mtc-chk-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 4px; flex-wrap: wrap; }\n    .mtc-chk-title { font-size: 0.71rem; font-weight: 800; color: #f8fafc; }\n    .mtc-key-tag {\n      font-size: 0.60rem; font-weight: 700; color: #fbbf24;\n      border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 4px; padding: 0 4px; white-space: nowrap;\n    }\n    .mtc-chk-metric { font-size: 0.70rem; font-weight: 700; color: #cbd5e1; }\n    .mtc-chk-note { font-size: 0.68rem; color: var(--muted); line-height: 1.35; margin-top: auto; }\n    .mtc-exhaust-guide {\n      margin-top: 8px; font-size: 0.73rem; color: #fcd34d;\n      background: rgba(245, 158, 11, 0.05); border: 1px solid rgba(245, 158, 11, 0.22);\n      border-radius: 7px; padding: 6px 9px;\n    }\n    .mtc-exhaust-guide summary { cursor: pointer; font-weight: 700; user-select: none; }\n    .mtc-ro-ts strong { color: #f8fafc; }\n    .mtc-ro-vals { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px; }\n    .mtc-ro-deltas { margin-left: auto; display: inline-flex; flex-wrap: wrap; align-items: center; gap: 5px; }\n    .mtc-svg-wrap { width: 100%; overflow: hidden; }\n    .mtc-svg { width: 100%; height: auto; display: block; touch-action: pan-y; user-select: none; }\n    .mtc-legend {\n      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;\n      gap: 6px 12px; margin-top: 6px; padding-top: 6px;\n      border-top: 1px dashed rgba(148, 163, 184, 0.18);\n      font-size: 0.70rem; color: var(--muted);\n    }\n    .mtc-legend-items { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }\n    .mtc-legend-items span { display: inline-flex; align-items: center; gap: 4px; color: #cbd5e1; }\n    .mtc-legend-items i { display: inline-block; width: 10px; height: 3px; border-radius: 2px; }\n    .ne-event-bar {\n      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;\n      background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 8px;\n    }\n    .ne-event-title-wrap { flex: 1; min-width: 240px; }\n    .ne-title { font-size: 0.98rem; font-weight: 800; color: #f8fafc; }\n    .ne-time { font-size: 0.78rem; color: #cbd5e1; margin-top: 2px; }\n    .amber-txt { color: var(--amber); }\n    .ne-nums { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }\n    .ne-num-item { text-align: right; min-width: 72px; }\n    .ne-num-item span { display: block; font-size: 0.70rem; color: var(--muted); }\n    .ne-num-item strong { font-size: 1.02rem; }\n    .ne-context {\n      font-size: 0.78rem; color: #cbd5e1; line-height: 1.5; padding: 7px 11px; margin-bottom: 9px;\n      border-radius: 8px; background: rgba(15, 23, 42, 0.7); border: 1px solid rgba(148, 163, 184, 0.18);\n    }\n    .scenario-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }\n    @media (max-width: 820px) { .scenario-grid { grid-template-columns: 1fr; } }\n    .sc-card { border-radius: 10px; padding: 9px 11px; border: 1px solid var(--border); font-size: 0.77rem; line-height: 1.5; }\n    .sc-bull { background: rgba(16, 185, 129, 0.08); border-color: rgba(16, 185, 129, 0.35); }\n    .sc-neu { background: rgba(245, 158, 11, 0.07); border-color: rgba(245, 158, 11, 0.32); }\n    .sc-bear { background: rgba(239, 68, 68, 0.08); border-color: rgba(239, 68, 68, 0.35); }\n    .sc-head { font-weight: 800; color: #f8fafc; margin-bottom: 4px; display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }\n    .sc-head span { font-size: 0.72rem; font-weight: 700; color: #cbd5e1; background: rgba(15, 23, 42, 0.65); padding: 1px 6px; border-radius: 5px; }\n    .sc-body { color: #e2e8f0; }\n    .ne-footer-preview { margin-top: 8px; font-size: 0.74rem; color: var(--muted); }\n    .ne-footer-preview strong { color: #cbd5e1; }\n    .pos-pnl-strip {\n      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 10px;\n      padding: 8px 10px; border-radius: 9px; background: var(--panel-2); border: 1px solid var(--border);\n    }\n    @media (max-width: 820px) { .pos-pnl-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); } }\n    .pp-item { display: flex; flex-direction: column; gap: 2px; }\n    .pp-lbl { font-size: 0.71rem; color: var(--muted); }\n    .pp-val { font-size: 1.06rem; font-weight: 800; }\n    .pp-sub { font-size: 0.78rem; color: #cbd5e1; margin-top: 3px; }\n\n    /* 5-Link Structural Macro Causal Chain + Pre-Event Bar + 4H Pre-Signal Strip */\n    .macro-causal-chain-box {\n      margin-top: 10px; padding: 10px 12px; border-radius: 10px;\n      background: rgba(15, 23, 42, 0.78); border: 1px solid rgba(56, 189, 248, 0.32);\n    }\n    .chain-5-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 7px; margin-top: 6px; }\n    @media (max-width: 980px) { .chain-5-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }\n    @media (max-width: 560px) { .chain-5-grid { grid-template-columns: 1fr; } }\n    .chain-step {\n      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;\n      padding: 7px 8px; display: flex; flex-direction: column; gap: 4px;\n    }\n    .cs-top { display: flex; flex-direction: column; gap: 3px; align-items: flex-start; }\n    .cs-title { font-size: 0.71rem; font-weight: 800; color: #f8fafc; }\n    .cs-metrics { font-size: 0.72rem; color: #cbd5e1; line-height: 1.4; }\n    .cs-metrics b { color: #f8fafc; }\n    .cs-ded { font-size: 0.69rem; color: var(--muted); line-height: 1.38; margin-top: auto; }\n    .chain-puzzle-row {\n      display: flex; flex-wrap: wrap; align-items: center; gap: 6px;\n      margin-top: 7px; padding-top: 7px; border-top: 1px dashed rgba(148, 163, 184, 0.22);\n    }\n    .chain-guide {\n      margin-top: 8px; font-size: 0.74rem; color: var(--cyan);\n      background: rgba(56, 189, 248, 0.05); border: 1px solid rgba(56, 189, 248, 0.20);\n      border-radius: 7px; padding: 6px 9px;\n    }\n    .chain-guide summary { cursor: pointer; font-weight: 700; user-select: none; }\n    .fwd-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.80rem; margin-bottom: 5px; }\n    .fwd-body { font-size: 0.79rem; color: #e2e8f0; line-height: 1.5; margin-bottom: 4px; }\n    .ne-frontrun-bar {\n      font-size: 0.77rem; color: #fde68a; line-height: 1.5; padding: 6px 10px; margin-bottom: 9px;\n      border-radius: 8px; background: rgba(245, 158, 11, 0.08); border: 1px dashed rgba(245, 158, 11, 0.40);\n    }\n    .ne-preest-box {\n      margin-bottom: 9px; padding: 8px 11px; border-radius: 9px;\n      background: rgba(56, 189, 248, 0.07); border: 1px solid rgba(56, 189, 248, 0.34);\n    }\n    .ne-preest-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.79rem; margin-bottom: 4px; color: #f8fafc; }\n    .ne-preest-range { font-size: 0.78rem; color: #cbd5e1; white-space: nowrap; }\n    .ne-preest-body { font-size: 0.76rem; color: #dbeafe; line-height: 1.5; margin-bottom: 3px; }\n    .ne-preest-verdict { font-size: 0.76rem; color: #f8fafc; line-height: 1.48; font-weight: 600; }\n    .presignal-strip {\n      background: var(--panel); border: 1px solid var(--border); border-left: 3px solid var(--amber);\n      border-radius: 10px; padding: 9px 12px; margin-bottom: 12px;\n    }\n    .ps-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.82rem; margin-bottom: 7px; }\n    .ps-list { display: flex; flex-wrap: wrap; gap: 7px; }\n    .ps-chip {\n      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;\n      padding: 4px 9px; font-size: 0.74rem; color: #e2e8f0; display: inline-flex; align-items: center; gap: 5px; flex-wrap: wrap;\n    }\n    .ps-chip.ps-hot { border-color: rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.10); }\n    .cat-inline {\n      margin-top: 7px; padding: 6px 9px; border-radius: 8px;\n      background: rgba(15, 23, 42, 0.55); border: 1px solid var(--border);\n      font-size: 0.72rem; line-height: 1.44;\n    }\n    .cat-warn {\n      margin-bottom: 4px; padding: 4px 7px; border-radius: 6px;\n      background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.52);\n      color: #fde68a; font-size: 0.72rem; line-height: 1.42;\n    }\n    .cat-news-row { margin-bottom: 2px; color: #e2e8f0; }\n    .cat-link { color: #7dd3fc; text-decoration: none; }\n    .cat-link:hover { text-decoration: underline; }\n    .cat-memo { font-size: 0.69rem; color: var(--muted); }\n    .cat-memo-box {\n      padding: 5px 8px; border-radius: 7px; background: var(--panel-2);\n      border: 1px dashed rgba(148, 163, 184, 0.25); font-size: 0.72rem; color: #cbd5e1; line-height: 1.45;\n    }\n    .cat-item {\n      padding: 6px 0; border-top: 1px solid rgba(148, 163, 184, 0.12);\n    }\n\n    /* Mobile-First No-Scroll Card Layout */\n    @media (max-width: 820px) {\n      html, body { overflow-x: hidden; }\n      .wrap { padding: 10px 10px 32px; max-width: 100%; }\n      header { gap: 6px; padding-bottom: 8px; margin-bottom: 10px; }\n      h1 { font-size: 1.04rem; line-height: 1.3; }\n      .meta-pills { gap: 5px; }\n      .pill { padding: 3px 8px; font-size: 0.70rem; }\n      .callout { padding: 8px 10px; font-size: 0.80rem; margin-bottom: 10px; }\n      .card { padding: 10px 11px; }\n      .sec-head { gap: 6px; margin-bottom: 8px; }\n      h2 { font-size: 0.94rem; }\n      .filter-btns { width: 100%; gap: 5px; }\n      .filter-btns .btn { padding: 4px 8px; font-size: 0.72rem; }\n      .pos-pnl-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; padding: 7px 8px; }\n      .pp-val { font-size: 0.96rem; }\n      .pp-sub { font-size: 0.72rem; line-height: 1.4; }\n\n      .mobile-cards-wrap { overflow-x: visible; border: none; background: transparent; border-radius: 0; }\n      .mobile-card-table { min-width: 0; width: 100%; display: block; }\n      .mobile-card-table thead { display: none; }\n      .mobile-card-table tbody { display: flex; flex-direction: column; gap: 9px; }\n      .mobile-card-table tr {\n        display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px 10px;\n        background: var(--panel-2); border: 1px solid var(--border); border-left: 3px solid var(--cyan);\n        border-radius: 10px; padding: 10px 11px;\n      }\n      .mobile-card-table tr.macro-row { border-left-color: var(--green); background: rgba(16, 185, 129, 0.06); }\n      .mobile-card-table tr.breached-row { border-left-color: var(--red); background: rgba(239, 68, 68, 0.08); }\n      .mobile-card-table td {\n        display: block; padding: 0; border: none; white-space: normal;\n        word-break: break-word; min-width: 0; font-size: 0.80rem;\n      }\n      .mobile-card-table td[data-label]::before {\n        content: attr(data-label); display: block; font-size: 0.67rem;\n        color: var(--muted); margin-bottom: 2px; font-weight: 600;\n      }\n\n      .open-pos-table td.cell-sym { grid-column: 1 / 2; }\n      .open-pos-table td.cell-dir { grid-column: 2 / 3; text-align: right; }\n      .open-pos-table td.cell-entry { grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .open-pos-table td.cell-px { grid-column: 2 / 3; text-align: right; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .open-pos-table td.cell-upnl {\n        grid-column: 1 / -1; background: rgba(15, 23, 42, 0.65);\n        border: 1px solid rgba(56, 189, 248, 0.20); border-radius: 8px; padding: 7px 9px;\n      }\n      .open-pos-table td.cell-sl { grid-column: 1 / -1; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .open-pos-table td.cell-conf { grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .open-pos-table td.cell-act {\n        grid-column: 2 / 3; display: flex; align-items: flex-end; justify-content: flex-end;\n        padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14);\n      }\n\n      .priority-hot-table td.cell-rank { grid-column: 1 / 2; }\n      .priority-hot-table td.cell-dir { grid-column: 2 / 3; text-align: right; }\n      .priority-hot-table td.cell-sym { grid-column: 1 / -1; }\n      .priority-hot-table td.cell-conf { grid-column: 1 / -1; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .priority-hot-table td.cell-oos { grid-column: 1 / 2; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .priority-hot-table td.cell-entry { grid-column: 2 / 3; text-align: right; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14); }\n      .priority-hot-table td.cell-act { grid-column: 1 / -1; padding-top: 6px; }\n      .priority-hot-table td.cell-act .btn { width: 100%; text-align: center; padding: 7px 10px; }\n\n      .compact-diff-table { min-width: 0; width: 100%; font-size: 0.72rem; }\n      .compact-diff-table th, .compact-diff-table td { white-space: normal; word-break: break-word; padding: 5px 6px; }\n      .macro-trend-box { padding: 8px 9px; }\n      .mtc-seg-group { width: 100%; display: flex; }\n      .mtc-seg-btn { flex: 1; text-align: center; padding: 5px 4px; font-size: 0.70rem; }\n      .mtc-pill { font-size: 0.68rem; padding: 3px 8px; }\n      .mtc-readout { font-size: 0.71rem; gap: 4px; padding: 6px 8px; }\n      .mtc-readout-detail { font-size: 0.69rem; }\n      .mtc-overlay-toggle { font-size: 0.68rem; }\n      .mtc-exhaust-box { padding: 8px 9px; }\n      .mtc-exhaust-action { font-size: 0.71rem; }\n      .mtc-ro-deltas { margin-left: 0; width: 100%; }\n      .mtc-legend { font-size: 0.66rem; }\n      .ne-event-title-wrap { min-width: 0; }\n      .ne-preest-range { white-space: normal; }\n      .ne-nums { width: 100%; justify-content: space-between; gap: 8px; }\n      .ne-num-item { text-align: left; min-width: 0; }\n      .tab-bar { gap: 6px; }\n      .tab-btn { padding: 6px 10px; font-size: 0.76rem; }\n    }\n\n    /* Per-Event Forecast & Bullish/Bearish Scenario Analysis inside Calendar Cards */\n    .ev-forecast-box {\n      margin-top: 8px; padding: 8px 10px; border-radius: 9px;\n      background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(56, 189, 248, 0.25);\n    }\n    .ev-fc-head {\n      display: flex; align-items: center; gap: 6px; flex-wrap: wrap;\n      font-size: 0.76rem; color: #f8fafc; margin-bottom: 4px;\n    }\n    .ev-fc-text {\n      font-size: 0.74rem; color: #dbeafe; line-height: 1.48; margin-bottom: 7px;\n    }\n    .ev-sc-grid {\n      display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px;\n    }\n    @media (max-width: 820px) { .ev-sc-grid { grid-template-columns: 1fr; } }\n    .ev-sc-item {\n      border-radius: 8px; padding: 7px 9px; border: 1px solid var(--border);\n      font-size: 0.72rem; line-height: 1.45; color: #e2e8f0;\n    }\n    .ev-sc-item strong {\n      display: block; margin-bottom: 2px; font-size: 0.72rem; color: #f8fafc;\n    }\n    .ev-sc-item.sc-b { background: rgba(16, 185, 129, 0.08); border-color: rgba(16, 185, 129, 0.34); }\n    .ev-sc-item.sc-n { background: rgba(245, 158, 11, 0.07); border-color: rgba(245, 158, 11, 0.30); }\n    .ev-sc-item.sc-r { background: rgba(239, 68, 68, 0.08); border-color: rgba(239, 68, 68, 0.34); }\n    .exp-bias-panel {\n      margin-top: 10px; padding: 10px 12px; border-radius: 10px;\n      background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(148, 163, 184, 0.28);\n    }\n    .exp-bias-panel.bias-bear {\n      background: rgba(239, 68, 68, 0.08); border-color: rgba(239, 68, 68, 0.45);\n    }\n    .exp-bias-panel.bias-bull {\n      background: rgba(16, 185, 129, 0.08); border-color: rgba(16, 185, 129, 0.45);\n    }\n    .exp-sig-chips {\n      display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px;\n    }\n    .exp-sig-chip {\n      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;\n      padding: 4px 9px; font-size: 0.73rem; color: #e2e8f0; display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap;\n    }'

EXTRA_CAUSAL_CHAIN_CSS = """
    /* Visual-First 5-Step Macro Causal Chain Dashboard */
    #macro-causal-chain-box .chain-5-grid {
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 9px;
    }
    @media (max-width: 1100px) {
      #macro-causal-chain-box .chain-5-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    }
    @media (max-width: 740px) {
      #macro-causal-chain-box .chain-5-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 500px) {
      #macro-causal-chain-box .chain-5-grid { grid-template-columns: 1fr; }
    }
    .chain-delta-bar {
      display: flex;
      flex-direction: column;
      gap: 7px;
      margin: 8px 0 10px;
      padding: 9px 11px;
      border-radius: 10px;
      background: rgba(15, 23, 42, 0.85);
      border: 1px solid rgba(56, 189, 248, 0.24);
    }
    .cdb-top {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 12px;
      font-size: 0.72rem;
    }
    .cdb-split-bar {
      width: 180px;
      height: 8px;
      border-radius: 999px;
      overflow: hidden;
      display: flex;
      background: rgba(148, 163, 184, 0.14);
      flex-shrink: 0;
    }
    .cdb-seg-bull { background: #10b981; height: 100%; }
    .cdb-seg-flat { background: #475569; height: 100%; }
    .cdb-seg-bear { background: #ef4444; height: 100%; }
    @media (max-width: 680px) {
      .cdb-split-bar { width: 100%; order: 3; }
    }
    .cdb-counts {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      font-variant-numeric: tabular-nums;
    }
    .cdb-movers {
      display: flex;
      flex-wrap: wrap;
      gap: 6px 14px;
      font-size: 0.70rem;
      line-height: 1.45;
      padding-top: 6px;
      border-top: 1px dashed rgba(148, 163, 184, 0.18);
    }
    .cdb-grp {
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 4px;
    }
    .cdb-chip {
      padding: 2px 7px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 0.67rem;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .cdb-chip.is-bull {
      background: rgba(16, 185, 129, 0.14);
      color: #6ee7b7;
      border: 1px solid rgba(16, 185, 129, 0.32);
    }
    .cdb-chip.is-bear {
      background: rgba(239, 68, 68, 0.14);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.32);
    }
    #macro-causal-chain-box .chain-step {
      padding: 10px;
      border-radius: 10px;
      gap: 7px;
      background: rgba(16, 23, 37, 0.90);
      border: 1px solid rgba(148, 163, 184, 0.18);
      min-width: 0;
    }
    #macro-causal-chain-box .cs-top {
      display: flex;
      flex-direction: row;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      padding-bottom: 5px;
      border-bottom: 1px solid rgba(148, 163, 184, 0.12);
    }
    #macro-causal-chain-box .cs-title {
      font-size: 0.78rem;
      font-weight: 800;
      color: #f8fafc;
    }
    .chain-step.step-bull { border-top: 3px solid var(--green) !important; }
    .chain-step.step-bear { border-top: 3px solid var(--red) !important; }
    .chain-step.step-mix { border-top: 3px solid var(--amber) !important; }
    .chain-step.step-flat { border-top: 3px solid #475569 !important; }
    .cs-m-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
      margin: 0;
    }
    .cs-m-item {
      background: rgba(8, 12, 20, 0.72);
      border: 1px solid rgba(148, 163, 184, 0.14);
      border-left: 3px solid #475569;
      border-radius: 8px;
      padding: 8px 9px;
      display: flex;
      flex-direction: column;
      gap: 5px;
      min-width: 0;
    }
    .cs-m-item.is-bull { border-left-color: var(--green); background: rgba(16, 185, 129, 0.055); }
    .cs-m-item.is-bear { border-left-color: var(--red); background: rgba(239, 68, 68, 0.055); }
    .cs-m-item.is-warn { border-left-color: var(--amber); background: rgba(245, 158, 11, 0.055); }
    .cs-m-item.is-flat { border-left-color: #64748b; }
    .cs-m-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 6px;
      min-width: 0;
    }
    .cs-m-id {
      display: flex;
      flex-direction: column;
      min-width: 0;
      gap: 1px;
    }
    .cs-m-name {
      color: #94a3b8;
      font-weight: 600;
      font-size: 0.69rem;
      line-height: 1.2;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .cs-m-val {
      color: #f8fafc;
      font-weight: 800;
      font-size: 0.96rem;
      line-height: 1.2;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }
    .cs-chg-pill {
      font-size: 0.68rem;
      font-weight: 800;
      padding: 2px 6px;
      border-radius: 6px;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
      flex-shrink: 0;
      line-height: 1.35;
    }
    .cs-chg-pill.imp-bull { color: #34d399; background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(16, 185, 129, 0.34); }
    .cs-chg-pill.imp-bear { color: #f87171; background: rgba(239, 68, 68, 0.16); border: 1px solid rgba(239, 68, 68, 0.34); }
    .cs-chg-pill.imp-warn { color: #fbbf24; background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(245, 158, 11, 0.34); }
    .cs-chg-pill.imp-flat { color: #cbd5e1; background: rgba(148, 163, 184, 0.12); border: 1px solid rgba(148, 163, 184, 0.22); }
    .cs-m-vis {
      display: flex;
      flex-direction: column;
      gap: 4px;
      min-width: 0;
    }
    .cs-spark {
      width: 100%;
      height: 26px;
      display: block;
      overflow: visible;
    }
    .cs-m-meter {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      min-width: 0;
    }
    .cs-meter-track {
      flex: 1;
      height: 4px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.18);
      overflow: hidden;
      min-width: 0;
    }
    .cs-meter-fill {
      height: 100%;
      border-radius: 999px;
    }
    .cs-meter-fill.pos-hi { background: #ef4444; }
    .cs-meter-fill.pos-lo { background: #10b981; }
    .cs-meter-fill.pos-warn { background: #f59e0b; }
    .cs-meter-fill.pos-mid { background: #38bdf8; }
    .cs-meter-lbl {
      font-size: 0.63rem;
      font-weight: 700;
      white-space: nowrap;
      flex-shrink: 0;
      font-variant-numeric: tabular-nums;
    }
    .cs-meter-lbl.pos-hi { color: #fca5a5; }
    .cs-meter-lbl.pos-lo { color: #6ee7b7; }
    .cs-meter-lbl.pos-warn { color: #fde68a; }
    .cs-meter-lbl.pos-mid { color: #cbd5e1; }
    .cs-meter-tag {
      font-size: 0.60rem;
      font-weight: 700;
      padding: 1px 5px;
      border-radius: 4px;
      white-space: nowrap;
    }
    .cs-meter-tag.pos-hi { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }
    .cs-meter-tag.pos-lo { background: rgba(16, 185, 129, 0.15); color: #6ee7b7; }
    .cs-meter-tag.pos-warn { background: rgba(245, 158, 11, 0.16); color: #fde68a; }
    .cs-meter-tag.pos-mid { background: rgba(148, 163, 184, 0.12); color: #cbd5e1; }
    .cs-meter-hint {
      font-size: 0.61rem;
      color: var(--muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .cs-pos-pill {
      font-size: 0.58rem;
      font-weight: 700;
      padding: 0 4px;
      border-radius: 4px;
      white-space: nowrap;
      line-height: 1.45;
    }
    .cs-pos-pill.pos-hi { background: rgba(239, 68, 68, 0.16); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.34); }
    .cs-pos-pill.pos-lo { background: rgba(16, 185, 129, 0.15); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.32); }
    .cs-pos-pill.pos-mid { background: rgba(148, 163, 184, 0.12); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.24); }
    .cs-pos-pill.pos-warn { background: rgba(245, 158, 11, 0.16); color: #fde68a; border: 1px solid rgba(245, 158, 11, 0.34); }
    .cs-imp {
      font-size: 0.59rem;
      font-weight: 700;
      padding: 0 4px;
      border-radius: 4px;
      white-space: nowrap;
    }
    .cs-imp.imp-bull { color: #34d399; background: rgba(16, 185, 129, 0.13); }
    .cs-imp.imp-bear { color: #f87171; background: rgba(239, 68, 68, 0.13); }
    .cs-imp.imp-warn { color: #fbbf24; background: rgba(245, 158, 11, 0.13); }
    .cs-imp.imp-flat { color: #94a3b8; background: rgba(148, 163, 184, 0.10); }
    .chain-daily-drawer {
      margin-top: 8px;
      background: rgba(8, 12, 20, 0.72);
      border: 1px solid rgba(56, 189, 248, 0.24);
      border-radius: 8px;
      padding: 7px 10px;
      font-size: 0.74rem;
      color: var(--cyan);
    }
    .chain-daily-drawer summary {
      cursor: pointer;
      font-weight: 700;
      user-select: none;
    }
    .chain-daily-table-wrap {
      overflow-x: auto;
      margin-top: 6px;
      border-radius: 7px;
      border: 1px solid var(--border);
    }
    .chain-daily-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.71rem;
      color: #e2e8f0;
      font-variant-numeric: tabular-nums;
    }
    .chain-daily-table th {
      background: #0f172a;
      color: var(--muted);
      font-weight: 700;
      padding: 5px 7px;
      text-align: left;
      border-bottom: 1px solid var(--border);
    }
    .chain-daily-table td {
      padding: 4px 7px;
      border-bottom: 1px solid rgba(148, 163, 184, 0.12);
      vertical-align: middle;
    }
    .chain-daily-table tr:last-child td { border-bottom: none; }
    .chain-daily-table tr.is-bull td:first-child { border-left: 2px solid var(--green); }
    .chain-daily-table tr.is-bear td:first-child { border-left: 2px solid var(--red); }
    .chain-daily-table tr.is-warn td:first-child { border-left: 2px solid var(--amber); }
    .chain-daily-table tr.is-flat td:first-child { border-left: 2px solid #475569; }
    .chain-daily-table tr.is-bull { background: rgba(16, 185, 129, 0.04); }
    .chain-daily-table tr.is-bear { background: rgba(239, 68, 68, 0.04); }
    .chain-daily-table tr.is-warn { background: rgba(245, 158, 11, 0.04); }
    .cdt-name { font-weight: 700; color: #f8fafc; }
    .cdt-step {
      display: inline-block;
      margin-right: 4px;
      color: var(--cyan);
      font-weight: 800;
    }
    .cdt-cp { text-align: right; }
    .cdt-val { display: block; color: #e2e8f0; font-weight: 600; }
    .cdt-dt { display: block; font-size: 0.60rem; color: #64748b; font-weight: 400; }
    .cdt-delta { font-weight: 700; }
    .cdt-note { font-size: 0.60rem; color: #fbbf24; margin-top: 1px; white-space: normal; }
"""

ORIGINAL_CSS = ORIGINAL_CSS + EXTRA_CAUSAL_CHAIN_CSS

EXTRA_NO_SCROLL_AND_ENTRY_CSS = """
    /* === Zero-Horizontal-Scroll Responsive Layout & Top Entry Decision Box === */
    html, body {
      max-width: 100%;
      overflow-x: hidden;
      overflow-x: clip;
    }
    .wrap, .container {
      max-width: 1180px;
      width: 100%;
      margin: 0 auto;
      padding: 14px 14px 40px;
    }
    .head-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      font-size: 0.76rem;
    }
    .callout-action {
      background: rgba(16, 185, 129, 0.14);
      border-color: rgba(16, 185, 129, 0.55);
      color: #d1fae5;
    }
    .callout-blackout {
      background: rgba(239, 68, 68, 0.16);
      border-color: rgba(239, 68, 68, 0.60);
      color: #fee2e2;
    }
    .card, .sig-card, .tab-panel, .table-wrap, .chain-daily-table-wrap,
    .grid-2, .grid-3, .grid-4, .kpi-row, .cal-layout, .entry-hero, .entry-slot,
    .ev-card, .ne-event-bar, .macro-causal-chain-box, .mtc-svg-wrap {
      min-width: 0;
      max-width: 100%;
    }
    .tab-bar, .filter-btns {
      flex-wrap: wrap;
    }
    svg {
      max-width: 100%;
    }
    .sub {
      color: var(--muted);
      font-size: 0.80rem;
      margin-top: 3px;
      line-height: 1.45;
    }

    /* Tables: fit container cleanly without horizontal scrollbar */
    .table-wrap, .chain-daily-table-wrap, .mtc-log-wrap {
      overflow-x: visible;
      max-width: 100%;
    }
    table, .compact-diff-table, .chain-daily-table, .mtc-log-table {
      width: 100% !important;
      min-width: 0 !important;
      border-collapse: collapse;
    }
    th, td {
      white-space: normal !important;
      word-break: break-word;
      overflow-wrap: anywhere;
      padding: 7px 8px;
      vertical-align: middle;
    }
    .num-nw {
      white-space: nowrap !important;
      word-break: normal !important;
      font-variant-numeric: tabular-nums;
    }
    .chain-daily-table th, .chain-daily-table td {
      white-space: normal !important;
      padding: 5px 6px;
      font-size: 0.70rem;
    }
    .chain-daily-table .cdt-cp {
      text-align: right;
    }

    /* Top Entry Decision Box ("即時開單決策雷達") */
    .entry-hero {
      background: linear-gradient(180deg, rgba(16, 23, 37, 0.98) 0%, rgba(12, 18, 30, 0.98) 100%);
      border: 1px solid rgba(148, 163, 184, 0.35);
      border-left: 5px solid #64748b;
      border-radius: 14px;
      padding: 14px 16px;
      margin-bottom: 14px;
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
    }
    .entry-hero.state-entry {
      border-color: rgba(16, 185, 129, 0.65);
      border-left-color: var(--green);
      background: linear-gradient(180deg, rgba(16, 185, 129, 0.14) 0%, rgba(16, 23, 37, 0.98) 100%);
    }
    .entry-hero.state-entry-short {
      border-color: rgba(239, 68, 68, 0.65);
      border-left-color: var(--red);
      background: linear-gradient(180deg, rgba(239, 68, 68, 0.14) 0%, rgba(16, 23, 37, 0.98) 100%);
    }
    .entry-hero.state-hold {
      border-color: rgba(56, 189, 248, 0.55);
      border-left-color: var(--cyan);
      background: linear-gradient(180deg, rgba(56, 189, 248, 0.10) 0%, rgba(16, 23, 37, 0.98) 100%);
    }
    .entry-hero.state-blackout {
      border-color: rgba(239, 68, 68, 0.72);
      border-left-color: var(--red);
      background: linear-gradient(180deg, rgba(239, 68, 68, 0.18) 0%, rgba(16, 23, 37, 0.98) 100%);
    }
    .entry-hero.state-wait {
      border-color: rgba(245, 158, 11, 0.42);
      border-left-color: var(--amber);
    }
    .entry-hero-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      padding-bottom: 10px;
      margin-bottom: 12px;
      border-bottom: 1px solid rgba(148, 163, 184, 0.18);
    }
    .entry-hero-title {
      font-size: 1.12rem;
      font-weight: 900;
      letter-spacing: 0.2px;
      color: #f8fafc;
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .entry-hero-sub {
      font-size: 0.76rem;
      color: #cbd5e1;
      margin-top: 2px;
    }
    .entry-quick-links {
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }
    .entry-quick-links .btn {
      font-size: 0.73rem;
      padding: 4px 9px;
      font-weight: 700;
      background: rgba(15, 23, 42, 0.85);
    }
    .entry-hero-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }
    .entry-slot {
      background: rgba(8, 12, 20, 0.70);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 13px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .entry-slot.slot-long { border-color: rgba(16, 185, 129, 0.58); background: rgba(16, 185, 129, 0.08); }
    .entry-slot.slot-short { border-color: rgba(239, 68, 68, 0.58); background: rgba(239, 68, 68, 0.08); }
    .entry-slot.slot-hold { border-color: rgba(56, 189, 248, 0.45); background: rgba(56, 189, 248, 0.06); }
    .entry-slot-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .entry-sym-line {
      display: flex;
      align-items: baseline;
      gap: 7px;
      flex-wrap: wrap;
    }
    .entry-sym {
      font-size: 1.05rem;
      font-weight: 900;
      color: #f8fafc;
    }
    .entry-live-px {
      font-size: 1.15rem;
      font-weight: 800;
      color: #f8fafc;
      font-variant-numeric: tabular-nums;
      transition: color 0.25s ease;
    }
    .entry-live-px.flash-up { color: #34d399; }
    .entry-live-px.flash-down { color: #f87171; }
    .entry-action-pill {
      font-size: 0.76rem;
      font-weight: 800;
      padding: 3px 10px;
      border-radius: 999px;
      white-space: nowrap;
    }
    .entry-action-pill.pill-go-long { background: rgba(16, 185, 129, 0.24); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.65); }
    .entry-action-pill.pill-go-short { background: rgba(239, 68, 68, 0.24); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.65); }
    .entry-action-pill.pill-hold { background: rgba(56, 189, 248, 0.20); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.55); }
    .entry-action-pill.pill-wait { background: rgba(245, 158, 11, 0.16); color: #fde68a; border: 1px solid rgba(245, 158, 11, 0.42); }
    .entry-action-pill.pill-stop { background: rgba(239, 68, 68, 0.20); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.55); }
    .entry-cond-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
      font-size: 0.79rem;
      line-height: 1.48;
      color: #e2e8f0;
    }
    .entry-cond-row {
      background: rgba(15, 23, 42, 0.76);
      border: 1px solid rgba(148, 163, 184, 0.18);
      border-radius: 8px;
      padding: 6px 9px;
    }
    .entry-cond-lbl {
      display: block;
      font-size: 0.68rem;
      color: var(--muted);
      font-weight: 700;
      margin-bottom: 2px;
    }
    .entry-zone-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 7px;
      margin: 2px 5px 2px 0;
      border-radius: 6px;
      font-size: 0.73rem;
      font-weight: 700;
      background: var(--panel-2);
      border: 1px solid var(--border);
      color: #e2e8f0;
    }
    .entry-zone-chip.is-ok { background: rgba(16, 185, 129, 0.16); border-color: rgba(16, 185, 129, 0.50); color: #6ee7b7; }
    .entry-zone-chip.is-short-ok { background: rgba(239, 68, 68, 0.16); border-color: rgba(239, 68, 68, 0.50); color: #fca5a5; }
    .entry-zone-chip.is-miss { background: rgba(100, 116, 139, 0.14); border-color: rgba(148, 163, 184, 0.24); color: #94a3b8; }
    .entry-mini-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 6px;
    }
    .entry-mini-kv {
      background: rgba(15, 23, 42, 0.78);
      border: 1px solid rgba(148, 163, 184, 0.18);
      border-radius: 8px;
      padding: 6px 8px;
    }
    .entry-mini-kv span {
      display: block;
      font-size: 0.67rem;
      color: var(--muted);
    }
    .entry-mini-kv strong {
      font-size: 0.88rem;
      color: #f8fafc;
      font-variant-numeric: tabular-nums;
    }

    @media (max-width: 820px) {
      .entry-hero-grid {
        grid-template-columns: 1fr !important;
      }
      .entry-hero {
        padding: 11px 12px;
      }
      .entry-hero-title {
        font-size: 1.00rem;
      }
    }

    @media (max-width: 780px) {
      .wrap, .container {
        padding: 10px 10px 32px;
      }
      .ne-event-title-wrap {
        min-width: 0 !important;
      }
      .grid-2 {
        grid-template-columns: 1fr !important;
      }
      /* Stack all data tables as clean vertical cards on narrow screens (no sideways drag) */
      .table-wrap, .chain-daily-table-wrap {
        border: none;
        background: transparent;
        border-radius: 0;
      }
      .resp-table, .compact-diff-table, .chain-daily-table, #ledger-table {
        display: block;
        width: 100% !important;
        min-width: 0 !important;
      }
      .resp-table thead, .compact-diff-table thead, .chain-daily-table thead, #ledger-table thead {
        display: none;
      }
      .resp-table tbody, .compact-diff-table tbody, .chain-daily-table tbody, #ledger-table tbody {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .resp-table tr, .compact-diff-table tr, .chain-daily-table tr, #ledger-table tr {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 6px 10px;
        background: var(--panel-2);
        border: 1px solid var(--border);
        border-radius: 10px;
        padding: 9px 10px;
      }
      .resp-table td, .compact-diff-table td, .chain-daily-table td, #ledger-table td {
        display: block;
        border: none;
        padding: 0;
        text-align: left !important;
        font-size: 0.78rem;
        min-width: 0;
      }
      .resp-table td.span-2, .compact-diff-table td.span-2, .chain-daily-table td.span-2, #ledger-table td.span-2 {
        grid-column: 1 / -1;
        padding-top: 4px;
        border-top: 1px dashed rgba(148, 163, 184, 0.16);
      }
      .resp-table td[data-label]::before,
      .compact-diff-table td[data-label]::before,
      .chain-daily-table td[data-label]::before,
      #ledger-table td[data-label]::before {
        content: attr(data-label);
        display: block;
        font-size: 0.65rem;
        color: var(--muted);
        font-weight: 600;
        margin-bottom: 1px;
      }
      .resp-table td[colspan], .compact-diff-table td[colspan], .chain-daily-table td[colspan], #ledger-table td[colspan] {
        grid-column: 1 / -1;
        text-align: center !important;
        padding: 8px 4px;
      }
      .resp-table td[colspan]::before, .compact-diff-table td[colspan]::before,
      .chain-daily-table td[colspan]::before, #ledger-table td[colspan]::before {
        display: none;
      }
    }
"""

ORIGINAL_CSS = ORIGINAL_CSS + EXTRA_NO_SCROLL_AND_ENTRY_CSS

ORIGINAL_LIVE_SCRIPT = '    function scrollToCalendar() {\n      const el = document.getElementById(\'home-calendar-section\');\n      if (el) {\n        el.scrollIntoView({ behavior: \'smooth\', block: \'start\' });\n        el.style.transition = \'box-shadow 0.3s ease\';\n        el.style.boxShadow = \'0 0 0 2px #38bdf8\';\n        setTimeout(() => { el.style.boxShadow = \'\'; }, 1400);\n      }\n    }\n\n    function switchTab(name, scrollToTab) {\n      if (name === \'calendar\') {\n        scrollToCalendar();\n        return;\n      }\n      [\'ledger\', \'macro\', \'catalysts\', \'guide\'].forEach(k => {\n        const btn = document.getElementById(\'tab-\' + k);\n        const panel = document.getElementById(\'panel-\' + k);\n        if (btn) btn.classList.toggle(\'active\', k === name);\n        if (panel) panel.classList.toggle(\'active\', k === name);\n      });\n      if (scrollToTab) {\n        const bar = document.querySelector(\'.tab-bar\');\n        if (bar) bar.scrollIntoView({ behavior: \'smooth\', block: \'start\' });\n      }\n    }\n\n    function jumpToOpenPositions() {\n      switchTab(\'ledger\', false);\n      const el = document.getElementById(\'open-positions-board\') || document.querySelector(\'.tab-bar\');\n      if (el) {\n        el.scrollIntoView({ behavior: \'smooth\', block: \'start\' });\n        el.style.transition = \'box-shadow 0.3s ease\';\n        el.style.boxShadow = \'0 0 0 2px #38bdf8\';\n        setTimeout(() => { el.style.boxShadow = \'\'; }, 1400);\n      }\n    }\n\n    function jumpToPosition(tabName, elId) {\n      if (tabName) switchTab(tabName);\n      setTimeout(() => {\n        const el = elId ? document.getElementById(elId) : null;\n        if (el) {\n          el.scrollIntoView({ behavior: \'smooth\', block: \'center\' });\n          el.style.transition = \'box-shadow 0.3s ease\';\n          el.style.boxShadow = \'0 0 0 2px #38bdf8\';\n          setTimeout(() => { el.style.boxShadow = \'\'; }, 1600);\n        }\n      }, 40);\n    }\n\n    function filterLedger(mode) {\n      document.querySelectorAll(\'#ledger-table tbody tr[data-status]\').forEach(tr => {\n        const st = tr.getAttribute(\'data-status\');\n        tr.style.display = (mode === \'ALL\' || st === mode) ? \'\' : \'none\';\n      });\n      [\'all\', \'open\', \'closed\'].forEach(k => {\n        const el = document.getElementById(\'btn-\' + k);\n        if (el) el.classList.toggle(\'active\', mode === k.toUpperCase());\n      });\n    }\n\n    /* Interactive Monthly & Daily Financial Calendar Controller */\n    (function initInteractiveCalendar() {\n      const ALL_ITEMS = window.__QUANT_CALENDAR_DATA__ || [];\n      const TODAY_STR = window.__QUANT_TODAY_TW__ || new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);\n      let curYear = Number(TODAY_STR.slice(0, 4));\n      let curMonth = Number(TODAY_STR.slice(5, 7)); // 1-12\n      let selectedDate = TODAY_STR;\n      let activeFilter = \'ALL\';\n      let viewMode = \'UPCOMING14\'; // \'UPCOMING14\' | \'MONTH\' | \'DAY\'\n\n      function esc(s) {\n        return String(s || \'\').replace(/&/g, \'&amp;\').replace(/</g, \'&lt;\').replace(/>/g, \'&gt;\').replace(/"/g, \'&quot;\');\n      }\n\n      function matchFilter(ev) {\n        if (activeFilter === \'HIGH\') return ev.imp >= 3 || ev.blackout || ev.cat === \'fed\';\n        if (activeFilter === \'SPEECH\') return ev.cat === \'fed\';\n        if (activeFilter === \'EARN\') return ev.cat === \'earnings\';\n        if (activeFilter === \'MKT\') return ev.cat === \'market\';\n        if (activeFilter === \'DONE\') return ev.act && ev.act !== \'尚未公布\' && ev.act !== \'—\' && ev.act !== \'定時結算\';\n        return true;\n      }\n\n      function pad2(n) { return String(n).padStart(2, \'0\'); }\n\n      function renderMonthGrid() {\n        const titleEl = document.getElementById(\'cal-month-title\');\n        const gridEl = document.getElementById(\'cal-grid-cells\');\n        if (!gridEl) return;\n        const ymPrefix = curYear + \'-\' + pad2(curMonth);\n        if (titleEl) titleEl.textContent = curYear + \' 年 \' + curMonth + \' 月\';\n\n        const firstDow = new Date(Date.UTC(curYear, curMonth - 1, 1)).getUTCDay();\n        const daysInMonth = new Date(Date.UTC(curYear, curMonth, 0)).getUTCDate();\n\n        const byDate = {};\n        ALL_ITEMS.filter(matchFilter).forEach(it => {\n          if (!byDate[it.dateTw]) byDate[it.dateTw] = [];\n          byDate[it.dateTw].push(it);\n        });\n\n        let htmlCells = \'\';\n        for (let i = 0; i < firstDow; i++) {\n          htmlCells += \'<div class="cal-cell muted-day"></div>\';\n        }\n        for (let d = 1; d <= daysInMonth; d++) {\n          const dStr = ymPrefix + \'-\' + pad2(d);\n          const evs = byDate[dStr] || [];\n          const isToday = dStr === TODAY_STR;\n          const isSel = (viewMode === \'DAY\') && (dStr === selectedDate);\n          let dots = \'\';\n          const redCnt = evs.filter(x => (x.cat === \'macro\' || x.cat === \'fed\') && x.imp >= 3).length;\n          const earnCnt = evs.filter(x => x.cat === \'earnings\').length;\n          const otherCnt = evs.length - redCnt - earnCnt;\n          for (let r = 0; r < Math.min(3, redCnt); r++) dots += \'<i class="dot-red" title="重磅總經／聯準會・談話"></i>\';\n          for (let e = 0; e < Math.min(2, earnCnt); e++) dots += \'<i class="dot-cyan" title="美股科技財報"></i>\';\n          for (let o = 0; o < Math.min(2, otherCnt); o++) dots += \'<i class="dot-amber" title="期權結算／觀察數據"></i>\';\n          const cntLbl = evs.length ? \'<span style="font-size:0.65rem;color:var(--muted);">\' + evs.length + \'件</span>\' : \'\';\n          htmlCells += \'<div class="cal-cell\' + (isToday ? \' is-today\' : \'\') + (isSel ? \' is-selected\' : \'\') + \'" onclick="selectCalendarDate(\\\'\' + dStr + \'\\\')">\'\n            + \'<div style="width:100%;display:flex;justify-content:space-between;align-items:center;padding:0 2px;"><span class="cal-day-num">\' + d + \'</span>\' + cntLbl + \'</div>\'\n            + \'<div class="cal-dots">\' + dots + \'</div></div>\';\n        }\n        gridEl.innerHTML = htmlCells;\n      }\n\n      function renderEventsList() {\n        const listEl = document.getElementById(\'cal-events-list\');\n        const headEl = document.getElementById(\'cal-day-heading\');\n        const subEl = document.getElementById(\'cal-day-sub\');\n        const togBtn = document.getElementById(\'cal-view-toggle\');\n        if (!listEl) return;\n\n        const ymPrefix = curYear + \'-\' + pad2(curMonth);\n        const nowMs = Date.now();\n        let filtered = ALL_ITEMS.filter(matchFilter);\n        if (viewMode === \'UPCOMING14\') {\n          const minMs = nowMs - 48 * 3600 * 1000;\n          const maxMs = nowMs + 14 * 86400 * 1000;\n          let upList = filtered.filter(x => x.tsMs >= minMs && x.tsMs <= maxMs);\n          if (!upList.length) {\n            upList = filtered.filter(x => x.dateTw.startsWith(ymPrefix));\n          }\n          filtered = upList;\n          if (headEl) headEl.textContent = \'未來 14 天所有影響 BTC 的關鍵事件與談話（含近 48H 已公布）\';\n          if (subEl) subEl.textContent = \'共 \' + filtered.length + \' 項重點訊息｜每筆皆附預測判讀與利多／利空劇本\';\n          if (togBtn) togBtn.textContent = \'📋 切換本月全部事件\';\n        } else if (viewMode === \'MONTH\') {\n          filtered = filtered.filter(x => x.dateTw.startsWith(ymPrefix));\n          if (headEl) headEl.textContent = curYear + \' 年 \' + curMonth + \' 月完整財經・談話・財報時間軸\';\n          if (subEl) subEl.textContent = \'共 \' + filtered.length + \' 項重點事件（可點左側單日縮小檢視）\';\n          if (togBtn) togBtn.textContent = \'🔥 切回未來 14 天\';\n        } else {\n          filtered = filtered.filter(x => x.dateTw === selectedDate);\n          const isT = selectedDate === TODAY_STR ? \'（今天）\' : \'\';\n          if (headEl) headEl.textContent = selectedDate + isT + \' 重要事件明細\';\n          if (subEl) subEl.textContent = filtered.length\n            ? (\'當日共 \' + filtered.length + \' 項事件｜含前值・預期・實際值與利多／利空預測分析\')\n            : \'當日無符合篩選條件之重大事件，可點選左側有圓點的日期或切換未來 14 天\';\n          if (togBtn) togBtn.textContent = \'🔥 切回未來 14 天\';\n        }\n\n        if (!filtered.length) {\n          listEl.innerHTML = \'<div class="muted center" style="padding:28px 12px;background:var(--panel-2);border-radius:10px;">🟢 此條件下無重大排程事件<br><button class="btn" style="margin-top:10px;" onclick="setCalendarFilter(\\\'ALL\\\')">顯示全部重要事件 ›</button></div>\';\n          return;\n        }\n\n        listEl.innerHTML = filtered.map(ev => {\n          const borderCls = ev.cat === \'earnings\' ? \'ev-earn\' : (ev.cat === \'market\' ? \'ev-mkt\' : (ev.imp >= 3 ? \'ev-red\' : \'\'));\n          const catTag = ev.cat === \'fed\'\n            ? \'<span class="badge badge-red">🎙️ 聯準會／人物談話</span>\'\n            : (ev.cat === \'earnings\'\n              ? \'<span class="badge badge-cyan">🏢 美股財報 · \' + esc(ev.sym) + \'</span>\'\n              : (ev.cat === \'market\'\n                ? \'<span class="badge badge-amber">⚡ 交割／休市</span>\'\n                : (ev.imp >= 3 ? \'<span class="badge badge-red">🔴 重磅總經</span>\' : \'<span class="badge badge-slate">🟡 美國經濟數據</span>\')));\n          const boTag = ev.blackout ? \' <span class="badge badge-red">自動鎖倉保護</span>\' : \'\';\n          const actStyle = (ev.act && ev.act !== \'尚未公布\' && ev.act !== \'—\') ? \'color:var(--cyan);\' : \'\';\n          const forecastHtml = (ev.preText || ev.bullText || ev.bearText)\n            ? \'<div class="ev-forecast-box">\'\n              + \'<div class="ev-fc-head"><strong>🔮 預測與利多／利空分析</strong><span class="badge \' + esc(ev.preCls || \'badge-slate\') + \'">\' + esc(ev.preBadge || \'盤前預判\') + \'</span></div>\'\n              + \'<div class="ev-fc-text">\' + esc(ev.preText) + \'</div>\'\n              + \'<div class="ev-sc-grid">\'\n              + \'  <div class="ev-sc-item sc-b"><strong>🟢 利多 BTC · \' + esc(ev.bullCond) + \'</strong>\' + esc(ev.bullText) + \'</div>\'\n              + \'  <div class="ev-sc-item sc-n"><strong>🟡 符合預期 · \' + esc(ev.neuCond) + \'</strong>\' + esc(ev.neuText) + \'</div>\'\n              + \'  <div class="ev-sc-item sc-r"><strong>🔴 利空 BTC · \' + esc(ev.bearCond) + \'</strong>\' + esc(ev.bearText) + \'</div>\'\n              + \'</div>\'\n              + \'</div>\'\n            : \'\';\n          return \'<div class="ev-card \' + borderCls + \'">\'\n            + \'<div class="ev-head">\'\n            + \'  <div><div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:4px;">\'\n            + \'    <strong class="cyan" style="font-size:0.80rem;">\' + esc(ev.dateTw) + \' \' + esc(ev.timeTw) + \' (台灣時間)</strong>\'\n            +      catTag + boTag\n            + \'  </div><div class="ev-title">\' + esc(ev.titleZh) + \'</div></div>\'\n            + \'  <span class="badge \' + esc(ev.verdictCls) + \'">\' + esc(ev.verdict) + \'</span>\'\n            + \'</div>\'\n            + \'<div class="ev-nums">\'\n            + \'  <div><span>前次公布值 (前值)</span><strong>\' + esc(ev.prev) + \'</strong></div>\'\n            + \'  <div><span>華爾街市場預期</span><strong>\' + esc(ev.fc) + \'</strong></div>\'\n            + \'  <div><span>實際公布結果</span><strong style="\' + actStyle + \'">\' + esc(ev.act) + \'</strong></div>\'\n            + \'</div>\'\n            + forecastHtml\n            + \'<details class="tech-details" style="margin-top:6px;">\'\n            + \'  <summary style="color:var(--cyan);font-weight:600;">💡 點擊展開：指標白話解釋與系統鎖倉規則</summary>\'\n            + \'  <div class="ev-meta-box">\'\n            + \'    <div><b>📌 指標白話解釋：</b>\' + esc(ev.what) + \'</div>\'\n            + \'    <div style="margin-top:4px;"><b>📈 傳統市場傳導：</b>\' + esc(ev.guide) + \'</div>\'\n            + \'    <div style="margin-top:4px;"><b>🛡️ 量化系統應對：</b>\' + esc(ev.rule) + \'</div>\'\n            + \'  </div>\'\n            + \'</details>\'\n            + \'</div>\';\n        }).join(\'\');\n      }\n\n      window.selectCalendarDate = function(dateStr) {\n        if (!dateStr) return;\n        selectedDate = dateStr;\n        curYear = Number(dateStr.slice(0, 4));\n        curMonth = Number(dateStr.slice(5, 7));\n        viewMode = \'DAY\';\n        renderMonthGrid();\n        renderEventsList();\n      };\n\n      window.shiftCalendarMonth = function(delta) {\n        curMonth += delta;\n        if (curMonth > 12) { curMonth = 1; curYear += 1; }\n        if (curMonth < 1) { curMonth = 12; curYear -= 1; }\n        viewMode = \'MONTH\';\n        renderMonthGrid();\n        renderEventsList();\n      };\n\n      window.setCalendarFilter = function(flt) {\n        activeFilter = flt;\n        [\'ALL\', \'HIGH\', \'SPEECH\', \'EARN\', \'MKT\', \'DONE\'].forEach(k => {\n          const b = document.getElementById(\'cal-flt-\' + k);\n          if (b) b.classList.toggle(\'active\', k === flt);\n        });\n        if (flt === \'DONE\') viewMode = \'MONTH\';\n        else if (viewMode === \'DAY\') viewMode = \'UPCOMING14\';\n        renderMonthGrid();\n        renderEventsList();\n      };\n\n      window.toggleCalendarListMode = function() {\n        viewMode = (viewMode === \'UPCOMING14\') ? \'MONTH\' : \'UPCOMING14\';\n        renderMonthGrid();\n        renderEventsList();\n      };\n\n      // Default directly to Upcoming 14 days (includes recent 48h released speeches/data)\n      viewMode = \'UPCOMING14\';\n      renderMonthGrid();\n      renderEventsList();\n    })();\n\n    (function initLiveWarRoom() {\n      const ASSETS = __LIVE_ASSETS_JSON__;\n      const byInst = {};\n      const okxInstIds = [];\n      const binanceInstIds = [];\n      const lastPxMap = {};\n      const upnlMap = {};\n      const openBoardUpnlMap = {};\n\n      ASSETS.forEach(a => {\n        if (!byInst[a.instId]) {\n          byInst[a.instId] = [];\n          if (a.venue === \'BINANCE_SPOT\') {\n            binanceInstIds.push(a.instId);\n          } else {\n            okxInstIds.push(a.instId);\n          }\n        }\n        byInst[a.instId].push(a);\n        if (a.holding) {\n          const baseP = Number(a.partialPnlUsd || 0);\n          const initU = baseP + (a.direction === \'LONG\'\n            ? (a.close4h - a.entryPrice) * a.qty\n            : (a.entryPrice - a.close4h) * a.qty);\n          if (a.isPrimary) upnlMap[a.symbol] = initU;\n          if (a.isOpenBoard) openBoardUpnlMap[a.domKey] = initU;\n        }\n      });\n\n      function fmtNum(val, dec) {\n        return Number(val).toLocaleString(\'en-US\', {\n          minimumFractionDigits: dec,\n          maximumFractionDigits: dec\n        });\n      }\n\n      function fmtTwTime(ms) {\n        const d = new Date(ms + 8 * 3600 * 1000);\n        const pad = n => String(n).padStart(2, \'0\');\n        return pad(d.getUTCHours()) + \':\' + pad(d.getUTCMinutes()) + \':\' + pad(d.getUTCSeconds());\n      }\n\n      function setFeedState(mode, text) {\n        const dot = document.getElementById(\'live-dot\');\n        const lbl = document.getElementById(\'live-feed-status\');\n        if (dot) {\n          dot.classList.remove(\'connected\', \'fallback\', \'offline\');\n          if (mode) dot.classList.add(mode);\n        }\n        if (lbl) lbl.textContent = text;\n      }\n\n      function refreshTotalUpnl(isLive) {\n        const el = document.getElementById(\'total-live-upnl\');\n        if (el) {\n          const keys = Object.keys(upnlMap);\n          let sum = 0;\n          for (const k of keys) sum += upnlMap[k];\n          el.textContent = keys.length ? ((sum >= 0 ? \'+$\' : \'-$\') + Math.abs(sum).toFixed(2)) : \'$0.00\';\n          el.className = \'pp-val \' + (keys.length ? (sum > 0 ? \'pos\' : (sum < 0 ? \'neg\' : \'cyan\')) : \'cyan\');\n          const tag = document.getElementById(\'total-upnl-tag\');\n          if (tag && isLive) tag.textContent = \'即時\';\n        }\n        const allEl = document.getElementById(\'all-pool-live-upnl\');\n        if (allEl) {\n          const allKeys = Object.keys(openBoardUpnlMap);\n          let allSum = 0;\n          for (const ak of allKeys) allSum += openBoardUpnlMap[ak];\n          allEl.textContent = allKeys.length ? ((allSum >= 0 ? \'+$\' : \'-$\') + Math.abs(allSum).toFixed(2)) : \'$0.00\';\n          allEl.className = \'pp-val \' + (allKeys.length ? (allSum > 0 ? \'pos\' : (allSum < 0 ? \'neg\' : \'cyan\')) : \'cyan\');\n        }\n      }\n\n      function updateCountdowns() {\n        const now = Date.now();\n        const periodMs = 4 * 3600 * 1000;\n        const nextCloseMs = (Math.floor(now / periodMs) + 1) * periodMs;\n        const remSec = Math.max(0, Math.floor((nextCloseMs - now) / 1000));\n        const h = String(Math.floor(remSec / 3600)).padStart(2, \'0\');\n        const m = String(Math.floor((remSec % 3600) / 60)).padStart(2, \'0\');\n        const s = String(remSec % 60).padStart(2, \'0\');\n        const closeTw = new Date(nextCloseMs + 8 * 3600 * 1000);\n        const closeHr = String(closeTw.getUTCHours()).padStart(2, \'0\') + \':00\';\n        const cdEl = document.getElementById(\'next-4h-countdown\');\n        if (cdEl) cdEl.textContent = h + \':\' + m + \':\' + s + \' (\' + closeHr + \')\';\n\n        const boEl = document.getElementById(\'blackout-countdown\');\n        if (boEl) {\n          const unlockMs = Number(boEl.getAttribute(\'data-unlock-ms\') || \'0\');\n          if (unlockMs > 0) {\n            const diffSec = Math.floor((unlockMs - now) / 1000);\n            if (diffSec <= 0) {\n              boEl.textContent = \'已屆解鎖時間（待下次報表更新）\';\n            } else {\n              const bm = Math.floor(diffSec / 60);\n              const bs = String(diffSec % 60).padStart(2, \'0\');\n              boEl.textContent = bm + \' 分 \' + bs + \' 秒\';\n            }\n          }\n        }\n\n        const holEl = document.getElementById(\'holiday-countdown\');\n        if (holEl) {\n          const unlockMs = Number(holEl.getAttribute(\'data-unlock-ms\') || \'0\');\n          if (unlockMs > 0) {\n            const diffSec = Math.floor((unlockMs - now) / 1000);\n            if (diffSec <= 0) {\n              holEl.textContent = \'已屆恢復時間（待下次報表更新）\';\n            } else if (diffSec >= 3600) {\n              const hh = Math.floor(diffSec / 3600);\n              const hm = Math.floor((diffSec % 3600) / 60);\n              holEl.textContent = hh + \' 小時 \' + hm + \' 分\';\n            } else {\n              const bm = Math.floor(diffSec / 60);\n              const bs = String(diffSec % 60).padStart(2, \'0\');\n              holEl.textContent = bm + \' 分 \' + bs + \' 秒\';\n            }\n          }\n        }\n\n        const neEl = document.getElementById(\'next-event-countdown\');\n        if (neEl) {\n          const targetMs = Number(neEl.getAttribute(\'data-target-ms\') || \'0\');\n          if (targetMs > 0) {\n            const remE = Math.floor((targetMs - now) / 1000);\n            if (remE <= 0) {\n              neEl.textContent = \'已公布／即將揭曉\';\n            } else {\n              const ed = Math.floor(remE / 86400);\n              const eh = Math.floor((remE % 86400) / 3600);\n              const em = Math.floor((remE % 3600) / 60);\n              const es = remE % 60;\n              if (ed > 0) {\n                neEl.textContent = ed + \'天 \' + eh + \'小時 \' + em + \'分\';\n              } else {\n                neEl.textContent = eh + \'小時 \' + em + \'分 \' + String(es).padStart(2, \'0\') + \'秒\';\n              }\n            }\n          }\n        }\n      }\n\n      const slBreached = {};\n\n      function syncOpenBoardCounts() {\n        const activeRows = document.querySelectorAll(\'#open-board-active-tbody tr[data-slot]\');\n        const breachedRows = document.querySelectorAll(\'#open-board-breached-tbody tr[data-slot]\');\n        const activeCntEl = document.getElementById(\'open-board-active-count\');\n        if (activeCntEl) activeCntEl.textContent = String(activeRows.length);\n        const emptyRow = document.getElementById(\'open-board-empty-row\');\n        if (emptyRow) emptyRow.style.display = activeRows.length === 0 ? \'\' : \'none\';\n        const breachedWrap = document.getElementById(\'breached-positions-wrap\');\n        if (breachedWrap) breachedWrap.style.display = breachedRows.length > 0 ? \'\' : \'none\';\n        const breachedCntEl = document.getElementById(\'breached-board-count\');\n        if (breachedCntEl) breachedCntEl.textContent = String(breachedRows.length);\n\n        const slotCounts = { MAIN: 0, BS: 0, SQ: 0, DP: 0, EXP: 0 };\n        activeRows.forEach(tr => {\n          const sl = tr.getAttribute(\'data-slot\');\n          if (sl && Object.prototype.hasOwnProperty.call(slotCounts, sl)) slotCounts[sl] += 1;\n        });\n        Object.keys(slotCounts).forEach(sl => {\n          const el = document.getElementById(\'cnt-slot-\' + sl);\n          if (el) el.textContent = String(slotCounts[sl]);\n        });\n      }\n\n      function markSlBreached(asset, distPct) {\n        const key = asset.domKey || asset.symbol;\n        const already = Boolean(slBreached[key]);\n        slBreached[key] = true;\n        const slDistEl = document.getElementById(\'live-sl-dist-\' + key);\n        if (slDistEl) {\n          const suffix = (typeof distPct === \'number\' && Number.isFinite(distPct) && distPct <= 0)\n            ? \' (\' + distPct.toFixed(2) + \'%)\'\n            : \'\';\n          slDistEl.textContent = \'盤中已觸及止損\' + suffix + \'（待自動結算）\';\n          slDistEl.className = \'sl-pill neg\';\n        }\n        const badgeEl = document.getElementById(\'live-badge-\' + key);\n        if (badgeEl) {\n          badgeEl.textContent = \'已觸及止損\';\n          badgeEl.className = \'badge badge-red\';\n        }\n        if (asset.trailingSl > 0 && asset.entryPrice > 0) {\n          const slip = 0.0002;\n          const estExit = asset.direction === \'LONG\'\n            ? asset.trailingSl * (1 - slip)\n            : asset.trailingSl * (1 + slip);\n          const estPnl = Number(asset.partialPnlUsd || 0) + (asset.direction === \'LONG\'\n            ? (estExit - asset.entryPrice) * asset.qty\n            : (asset.entryPrice - estExit) * asset.qty);\n          const estR = asset.riskUsd > 0 ? (estPnl / asset.riskUsd) : 0;\n          const upnlEl = document.getElementById(\'live-upnl-\' + key);\n          if (upnlEl) {\n            const sign = estPnl >= 0 ? \'+$\' : \'-$\';\n            const rSign = estR >= 0 ? \'+\' : \'\';\n            upnlEl.innerHTML = sign + Math.abs(estPnl).toFixed(2) + \' <span class="f-sub">(\' + rSign + estR.toFixed(2) + \'R)</span>\';\n            upnlEl.className = (asset.isOpenBoard ? \'\' : \'f-big \') + (estPnl >= 0 ? \'pos\' : \'neg\');\n          }\n          const tagEl = document.getElementById(\'upnl-tag-\' + key);\n          if (tagEl) tagEl.textContent = \'預估止損\';\n        }\n        if (!already) {\n          if (asset.isPrimary) delete upnlMap[asset.symbol];\n          if (asset.isOpenBoard) delete openBoardUpnlMap[key];\n          if (asset.isPrimary || asset.isOpenBoard) refreshTotalUpnl(true);\n          if (!asset.isOpenBoard) {\n            const cardEl = document.getElementById(\'card-\' + key);\n            if (cardEl) cardEl.classList.add(\'is-breached\');\n          } else {\n            const rowEl = document.getElementById(\'open-row-\' + key);\n            const breachedTbody = document.getElementById(\'open-board-breached-tbody\');\n            if (rowEl && breachedTbody && rowEl.parentNode !== breachedTbody) {\n              rowEl.classList.add(\'breached-row\');\n              breachedTbody.appendChild(rowEl);\n              syncOpenBoardCounts();\n            }\n          }\n        }\n      }\n\n      function applyTick(instId, priceRaw) {\n        const list = byInst[instId];\n        const px = Number(priceRaw);\n        if (!list || !list.length || !Number.isFinite(px) || px <= 0) return;\n\n        const prevPx = lastPxMap[instId];\n        lastPxMap[instId] = px;\n\n        for (const asset of list) {\n          const key = asset.domKey || asset.symbol;\n          const pxEl = document.getElementById(\'live-px-\' + key);\n          if (pxEl) {\n            pxEl.textContent = \'$\' + fmtNum(px, asset.decimals);\n            if (prevPx !== undefined && px !== prevPx) {\n              const cls = px > prevPx ? \'flash-up\' : \'flash-down\';\n              pxEl.classList.remove(\'flash-up\', \'flash-down\');\n              void pxEl.offsetWidth;\n              pxEl.classList.add(cls);\n              setTimeout(() => pxEl.classList.remove(cls), 350);\n            }\n          }\n          document.querySelectorAll(\'[data-live-px="\' + key + \'"]\').forEach(el => {\n            el.textContent = \'$\' + fmtNum(px, asset.decimals);\n            if (prevPx !== undefined && px !== prevPx) {\n              const cls = px > prevPx ? \'flash-up\' : \'flash-down\';\n              el.classList.remove(\'flash-up\', \'flash-down\');\n              void el.offsetWidth;\n              el.classList.add(cls);\n              setTimeout(() => el.classList.remove(cls), 350);\n            }\n          });\n\n          const chgEl = document.getElementById(\'live-chg-\' + key);\n          if (chgEl && asset.close4h > 0) {\n            const pct = ((px - asset.close4h) / asset.close4h) * 100;\n            chgEl.textContent = \'15m \' + (pct >= 0 ? \'+\' : \'\') + pct.toFixed(2) + \'%\';\n            chgEl.className = \'live-chg \' + (pct > 0 ? \'pos\' : (pct < 0 ? \'neg\' : \'muted\'));\n          }\n          if (asset.close4h > 0) {\n            const pct2 = ((px - asset.close4h) / asset.close4h) * 100;\n            const txt2 = \'15m \' + (pct2 >= 0 ? \'+\' : \'\') + pct2.toFixed(2) + \'%\';\n            const cls2 = \'live-chg \' + (pct2 > 0 ? \'pos\' : (pct2 < 0 ? \'neg\' : \'muted\'));\n            document.querySelectorAll(\'[data-live-chg="\' + key + \'"]\').forEach(el => {\n              el.textContent = txt2;\n              el.className = cls2;\n            });\n          }\n\n          if (key === \'BTC\') {\n            document.querySelectorAll(\'[data-btc-box-pos]\').forEach(el => {\n              const lo = Number(el.getAttribute(\'data-box-lo\') || \'0\');\n              const hi = Number(el.getAttribute(\'data-box-hi\') || \'0\');\n              if (hi > lo) {\n                const bp = ((px - lo) / (hi - lo)) * 100;\n                if (bp > 100) {\n                  el.innerHTML = \'已暫時突破箱頂（<strong class="pos">\' + bp.toFixed(0) + \'%</strong>，待 4H/日線收盤確認破箱）\';\n                } else if (bp < 0) {\n                  el.innerHTML = \'已暫時跌破箱底（<strong class="neg">\' + bp.toFixed(0) + \'%</strong>，待 4H/日線收盤確認破箱）\';\n                } else {\n                  el.innerHTML = \'目前在箱內 <strong class="cyan">\' + bp.toFixed(0) + \'%</strong> 處\';\n                }\n              }\n            });\n            document.querySelectorAll(\'[data-btc-short-dist]\').forEach(el => {\n              const smin = Number(el.getAttribute(\'data-smin\') || \'0\');\n              const bhi = Number(el.getAttribute(\'data-box-hi\') || \'0\');\n              const brkHi = Number(el.getAttribute(\'data-break-hi\') || \'0\');\n              if (smin > 0 && brkHi > 0) {\n                if (px > brkHi) {\n                  el.textContent = \'已超出破箱上限（待確認破箱，禁開箱內空單）\';\n                } else if (px > bhi) {\n                  el.textContent = \'已暫破箱頂（僅剩緩衝區，慎防破箱）\';\n                } else if (px >= smin) {\n                  el.textContent = \'已達做空價區\';\n                } else {\n                  const ds = smin - px;\n                  el.textContent = \'還差 +$\' + fmtNum(ds, 0) + \' (+\' + (ds / Math.max(px, 1) * 100).toFixed(1) + \'%)\';\n                }\n              }\n            });\n            document.querySelectorAll(\'[data-btc-long-dist]\').forEach(el => {\n              const lmax = Number(el.getAttribute(\'data-lmax\') || \'0\');\n              const blo = Number(el.getAttribute(\'data-box-lo\') || \'0\');\n              const brkLo = Number(el.getAttribute(\'data-break-lo\') || \'0\');\n              if (lmax > 0 && brkLo > 0) {\n                if (px < brkLo) {\n                  el.textContent = \'已跌破破箱下限（待確認破箱，禁開箱內多單）\';\n                } else if (px < blo) {\n                  el.textContent = \'已暫破箱底（僅剩緩衝區，慎防破箱）\';\n                } else if (px <= lmax) {\n                  el.textContent = \'已達做多價區\';\n                } else {\n                  const dl = px - lmax;\n                  el.textContent = \'還差 -$\' + fmtNum(dl, 0) + \' (-\' + (dl / Math.max(px, 1) * 100).toFixed(1) + \'%)\';\n                }\n              }\n            });\n            document.querySelectorAll(\'[data-btc-fast-note]\').forEach(el => {\n              const blo = Number(el.getAttribute(\'data-box-lo\') || \'0\');\n              const bhi = Number(el.getAttribute(\'data-box-hi\') || \'0\');\n              if (bhi > blo) {\n                el.textContent = (px < blo || px > bhi) ? \'（目前在箱外，不觸發快攻）\' : \'\';\n              }\n            });\n          }\n\n          if (asset.holding) {\n            if (slBreached[key]) {\n              const distPctB = asset.trailingSl > 0\n                ? (asset.direction === \'LONG\' ? ((px - asset.trailingSl) / px) * 100 : ((asset.trailingSl - px) / px) * 100)\n                : undefined;\n              markSlBreached(asset, distPctB);\n              continue;\n            }\n            const baseP = Number(asset.partialPnlUsd || 0);\n            const upnl = baseP + (asset.direction === \'LONG\'\n              ? (px - asset.entryPrice) * asset.qty\n              : (asset.entryPrice - px) * asset.qty);\n            if (asset.isPrimary) upnlMap[asset.symbol] = upnl;\n            if (asset.isOpenBoard) openBoardUpnlMap[key] = upnl;\n            if (asset.isPrimary || asset.isOpenBoard) refreshTotalUpnl(true);\n\n            const upnlR = asset.riskUsd > 0 ? (upnl / asset.riskUsd) : 0;\n            const upnlEl = document.getElementById(\'live-upnl-\' + key);\n            if (upnlEl) {\n              const sign = upnl >= 0 ? \'+$\' : \'-$\';\n              const rSign = upnlR >= 0 ? \'+\' : \'\';\n              upnlEl.innerHTML = sign + Math.abs(upnl).toFixed(2) + \' <span class="f-sub">(\' + rSign + upnlR.toFixed(2) + \'R)</span>\';\n              upnlEl.className = (asset.isOpenBoard ? \'\' : \'f-big \') + (upnl >= 0 ? \'pos\' : \'neg\');\n            }\n            const tagEl = document.getElementById(\'upnl-tag-\' + key);\n            if (tagEl) tagEl.textContent = \'即時\';\n\n            const slDistEl = document.getElementById(\'live-sl-dist-\' + key);\n            if (slDistEl && asset.trailingSl > 0) {\n              const distPct = asset.direction === \'LONG\'\n                ? ((px - asset.trailingSl) / px) * 100\n                : ((asset.trailingSl - px) / px) * 100;\n              const tp1HitNow = asset.tp1Price > 0 && (\n                asset.direction === \'LONG\' ? px >= asset.tp1Price : px <= asset.tp1Price\n              );\n              const tp2HitNow = asset.tp2Price > 0 && (\n                asset.direction === \'LONG\' ? px >= asset.tp2Price : px <= asset.tp2Price\n              );\n              if (slBreached[key] || distPct <= 0) {\n                markSlBreached(asset, distPct);\n              } else if (tp2HitNow) {\n                slDistEl.textContent = \'🎯 盤中觸及極值全平 TP2（待結算）\';\n                slDistEl.className = \'sl-pill pos\';\n              } else if (tp1HitNow) {\n                slDistEl.textContent = \'🎯 盤中觸及分批止盈 TP1（待減倉結算）\';\n                slDistEl.className = \'sl-pill pos\';\n              } else {\n                slDistEl.textContent = \'緩衝 +\' + distPct.toFixed(2) + \'%\';\n                slDistEl.className = \'sl-pill \' + (distPct < 1.5 ? \'neu\' : \'pos\');\n              }\n            }\n          }\n        }\n      }\n\n      const OKX_REST_HOSTS = [\'https://www.okx.com\', \'https://aws.okx.com\'];\n      const BIN_REST_HOSTS = [\'https://data-api.binance.vision\', \'https://api.binance.com\'];\n\n      async function checkActiveBarSlBreach() {\n        const barCache = {};\n        for (const asset of ASSETS) {\n          if (!asset.holding || !(asset.trailingSl > 0)) continue;\n          let candles = barCache[asset.instId];\n          if (candles === undefined) {\n            candles = [];\n            if (asset.venue === \'BINANCE_SPOT\') {\n              for (const host of BIN_REST_HOSTS) {\n                try {\n                  const res = await fetch(host + \'/api/v3/klines?symbol=\' + encodeURIComponent(asset.instId) + \'&interval=4h&limit=4\');\n                  if (!res.ok) continue;\n                  const j = await res.json();\n                  if (Array.isArray(j) && j.length) {\n                    candles = j.map(k => [k[0], k[1], k[2], k[3]]);\n                    break;\n                  }\n                } catch (_) {}\n              }\n            } else {\n              for (const host of OKX_REST_HOSTS) {\n                try {\n                  const res = await fetch(host + \'/api/v5/market/candles?instId=\' + encodeURIComponent(asset.instId) + \'&bar=4H&limit=4\');\n                  if (!res.ok) continue;\n                  const j = await res.json();\n                  if (j && j.code === \'0\' && Array.isArray(j.data) && j.data.length) {\n                    candles = j.data;\n                    break;\n                  }\n                } catch (_) {}\n              }\n            }\n            barCache[asset.instId] = candles;\n          }\n          if (candles && candles.length) {\n            const refTs = Math.max(Number(asset.lastConfirmedTsMs || 0), Number(asset.entryTsMs || 0));\n            for (const c of candles) {\n              const ts = Number(c[0]);\n              const high = Number(c[2]);\n              const low = Number(c[3]);\n              if (ts > refTs) {\n                const hit = asset.direction === \'LONG\' ? (low <= asset.trailingSl) : (high >= asset.trailingSl);\n                if (hit) {\n                  markSlBreached(asset);\n                  break;\n                }\n              }\n            }\n          }\n        }\n      }\n\n      async function fetchRestSnapshot(updateStatus) {\n        let okCount = 0;\n        for (const instId of okxInstIds) {\n          for (const host of OKX_REST_HOSTS) {\n            try {\n              const res = await fetch(host + \'/api/v5/market/ticker?instId=\' + encodeURIComponent(instId));\n              if (!res.ok) continue;\n              const j = await res.json();\n              if (j && j.code === \'0\' && j.data && j.data[0] && j.data[0].last) {\n                applyTick(instId, j.data[0].last);\n                okCount++;\n                break;\n              }\n            } catch (_) {}\n          }\n        }\n        for (const instId of binanceInstIds) {\n          for (const host of BIN_REST_HOSTS) {\n            try {\n              const res = await fetch(host + \'/api/v3/ticker/price?symbol=\' + encodeURIComponent(instId));\n              if (!res.ok) continue;\n              const j = await res.json();\n              if (j && j.price) {\n                applyTick(instId, j.price);\n                okCount++;\n                break;\n              }\n            } catch (_) {}\n          }\n        }\n        if (updateStatus && okCount > 0) {\n          setFeedState(\'fallback\', (okxInstIds.length ? \'OKX+幣安 輪詢 \' : \'幣安 REST 輪詢 \') + fmtTwTime(Date.now()));\n        }\n      }\n\n      let ws = null;\n      let pingTimer = null;\n      let retryDelay = 2000;\n      let wsConnected = false;\n\n      function connectOkxWs() {\n        if (typeof WebSocket === \'undefined\' || !okxInstIds.length) return;\n        try {\n          ws = new WebSocket(\'wss://ws.okx.com/ws/v5/public\');\n        } catch (_) {\n          return;\n        }\n        ws.onopen = () => {\n          wsConnected = true;\n          retryDelay = 2000;\n          setFeedState(\'connected\', \'OKX+幣安 即時 \' + fmtTwTime(Date.now()));\n          ws.send(JSON.stringify({\n            op: \'subscribe\',\n            args: okxInstIds.map(id => ({ channel: \'tickers\', instId: id }))\n          }));\n          if (pingTimer) clearInterval(pingTimer);\n          pingTimer = setInterval(() => {\n            if (ws && ws.readyState === WebSocket.OPEN) {\n              try { ws.send(\'ping\'); } catch (_) {}\n            }\n          }, 20000);\n        };\n        ws.onmessage = (ev) => {\n          if (ev.data === \'pong\') return;\n          try {\n            const msg = JSON.parse(ev.data);\n            if (msg && msg.data && msg.data.length) {\n              for (const row of msg.data) {\n                if (row.instId && row.last) applyTick(row.instId, row.last);\n              }\n              setFeedState(\'connected\', \'OKX+幣安 即時 \' + fmtTwTime(Date.now()));\n            }\n          } catch (_) {}\n        };\n        ws.onclose = () => {\n          wsConnected = false;\n          if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }\n          setFeedState(\'fallback\', \'重連中...\');\n          setTimeout(connectOkxWs, retryDelay);\n          retryDelay = Math.min(30000, retryDelay * 2);\n        };\n        ws.onerror = () => {\n          try { ws.close(); } catch (_) {}\n        };\n      }\n\n      let binWs = null;\n      let binRetry = 2500;\n      let binConnected = false;\n\n      function connectBinanceWs() {\n        if (typeof WebSocket === \'undefined\' || !binanceInstIds.length) return;\n        const streams = binanceInstIds.map(s => s.toLowerCase() + \'@miniTicker\').join(\'/\');\n        try {\n          binWs = new WebSocket(\'wss://data-stream.binance.vision/stream?streams=\' + streams);\n        } catch (_) {\n          return;\n        }\n        binWs.onopen = () => {\n          binConnected = true;\n          binRetry = 2500;\n          if (!okxInstIds.length) setFeedState(\'connected\', \'幣安即時 \' + fmtTwTime(Date.now()));\n        };\n        binWs.onmessage = (ev) => {\n          try {\n            const msg = JSON.parse(ev.data);\n            const d = msg && msg.data ? msg.data : msg;\n            if (d && d.s && d.c) {\n              applyTick(String(d.s).toUpperCase(), d.c);\n              if (!okxInstIds.length) setFeedState(\'connected\', \'幣安即時 \' + fmtTwTime(Date.now()));\n            }\n          } catch (_) {}\n        };\n        binWs.onclose = () => {\n          binConnected = false;\n          if (!okxInstIds.length) setFeedState(\'fallback\', \'幣安重連中...\');\n          setTimeout(connectBinanceWs, binRetry);\n          binRetry = Math.min(30000, binRetry * 2);\n        };\n        binWs.onerror = () => {\n          try { binWs.close(); } catch (_) {}\n        };\n      }\n\n      updateCountdowns();\n      setInterval(updateCountdowns, 1000);\n      fetchRestSnapshot(true);\n      checkActiveBarSlBreach();\n      connectOkxWs();\n      connectBinanceWs();\n      setInterval(() => { const okxMissing = okxInstIds.length > 0 && !wsConnected; const binMissing = binanceInstIds.length > 0 && !binConnected; if (okxMissing || binMissing) fetchRestSnapshot(okxMissing || (!okxInstIds.length && binMissing)); }, 15000);\n      setInterval(checkActiveBarSlBreach, 60000);\n    })();'
