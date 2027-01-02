"""Clean, pruned CSS & JS bundle for BTC + ETH Dual-Engine v3 War Room.

Removes ~149 unused legacy CSS classes and ~200+ lines of orphaned multi-asset JS
(`connectOkxWs`, `open-board-*`, `markSlBreached`, etc.).
Fixes:
  - Defines `.badge-blue` and `.amber`
  - Keeps `.table-wrap { overflow-x: auto; }` above 780px (fixes tablet clipping!)
  - Adds 3-layer layout styles (`.context-ribbon`, `.hero-alert-drawer`, `.shared-gate-bar`, `.engine-detail-grid`)
  - Live Binance Spot WebSocket updates prices, BTC box position/distances, AND open holding uPnL/R/SL buffer
    with strict `Number.isFinite` guards (zero `NaN`!)
  - Syncs `.js-event-countdown` across Hero Context Ribbon and Calendar tab
"""

ORIGINAL_CSS = r"""
:root {
  --bg: #080c14;
  --card: #0f172a;
  --card-2: #111c33;
  --border: rgba(148, 163, 184, 0.18);
  --text: #f1f5f9;
  --muted: #94a3b8;
  --cyan: #38bdf8;
  --green: #10b981;
  --red: #ef4444;
  --amber: #f59e0b;
  --purple: #a78bfa;
  --radius: 14px;
}

* { box-sizing: border-box; }
code { word-break: break-word; overflow-wrap: anywhere; }
html, body {
  margin: 0;
  padding: 0;
  background: radial-gradient(circle at 18% 0%, #111d38 0%, var(--bg) 52%);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", sans-serif;
  line-height: 1.45;
  overflow-x: clip;
  -webkit-font-smoothing: antialiased;
}

.wrap { max-width: 1360px; margin: 0 auto; padding: 18px 16px 40px; }

/* Header */
header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border);
}
header h1 { margin: 0; font-size: clamp(1.18rem, 2.2vw, 1.52rem); letter-spacing: -0.01em; }
.sub { color: var(--muted); font-size: 0.80rem; margin-top: 4px; }
.head-pills { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }

.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.86);
  border: 1px solid var(--border);
  font-size: 0.74rem;
  color: #cbd5e1;
  white-space: nowrap;
  max-width: 100%;
}
.live-dot {
  width: 8px; height: 8px; border-radius: 50%;
  background: var(--amber);
  display: inline-block;
  box-shadow: 0 0 8px currentColor;
}
.live-dot.ok { background: var(--green); color: var(--green); }
.live-dot.err { background: var(--red); color: var(--red); }

/* Colors & Badges */
.pos { color: #34d399; }
.neg { color: #f87171; }
.cyan { color: var(--cyan); }
.amber, .amber-txt { color: #fbbf24; }
.muted { color: var(--muted); }
.num-nw { white-space: nowrap; font-variant-numeric: tabular-nums; }

.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.71rem;
  font-weight: 700;
  white-space: nowrap;
  max-width: 100%;
  border: 1px solid transparent;
}
.badge-green { background: rgba(16, 185, 129, 0.16); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.42); }
.badge-red { background: rgba(239, 68, 68, 0.16); color: #fca5a5; border-color: rgba(239, 68, 68, 0.42); }
.badge-amber { background: rgba(245, 158, 11, 0.16); color: #fcd34d; border-color: rgba(245, 158, 11, 0.42); }
.badge-cyan { background: rgba(56, 189, 248, 0.16); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.42); }
.badge-blue { background: rgba(59, 130, 246, 0.16); color: #93c5fd; border-color: rgba(59, 130, 246, 0.42); }
.badge-slate { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; border-color: rgba(148, 163, 184, 0.30); }

.score-pill {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 700;
  background: rgba(15, 23, 42, 0.85);
  border: 1px solid var(--border);
  white-space: nowrap;
  max-width: 100%;
}

/* Cards & Grids */
.card {
  background: linear-gradient(180deg, rgba(17, 28, 51, 0.88) 0%, rgba(15, 23, 42, 0.94) 100%);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 14px 16px;
  min-width: 0;
  max-width: 100%;
}
.card-top { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; }
.card-top > * { min-width: 0; }
.ticker-name { font-size: 0.98rem; font-weight: 700; color: #f8fafc; }
.ticker-code { font-size: 0.73rem; color: var(--muted); margin-top: 2px; }
.macro-price { font-size: 1.38rem; font-weight: 800; font-variant-numeric: tabular-nums; margin: 6px 0 4px; }
.macro-meta { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; font-size: 0.76rem; color: #cbd5e1; }

.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.engine-detail-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px; }

.kpi-row { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
.kpi {
  background: rgba(8, 12, 20, 0.56);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 10px 12px;
  min-width: 0;
  max-width: 100%;
}
.k-lbl { font-size: 0.71rem; color: var(--muted); margin-bottom: 3px; }
.k-val { font-size: 1.15rem; font-weight: 800; font-variant-numeric: tabular-nums; }

.sec-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}
.sec-head h2 { margin: 0; font-size: 1.00rem; }

/* Buttons & Filters */
.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(15, 23, 42, 0.85);
  color: #e2e8f0;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  text-decoration: none;
  transition: background 0.15s, border-color 0.15s;
}
.btn:hover { background: rgba(56, 189, 248, 0.14); border-color: rgba(56, 189, 248, 0.45); }
.btn.active { background: rgba(56, 189, 248, 0.22); border-color: var(--cyan); color: #f8fafc; }
.filter-btns { display: flex; flex-wrap: wrap; gap: 6px; }

/* Layer 1: Unified Decision Hero */
.entry-hero {
  border-radius: 16px;
  padding: 15px 16px;
  margin-bottom: 12px;
  border: 1px solid var(--border);
  background: linear-gradient(180deg, rgba(17, 28, 51, 0.96), rgba(10, 16, 30, 0.98));
}
.entry-hero.state-entry { border-color: rgba(16, 185, 129, 0.65); box-shadow: 0 0 24px rgba(16, 185, 129, 0.12); }
.entry-hero.state-entry-short { border-color: rgba(239, 68, 68, 0.65); box-shadow: 0 0 24px rgba(239, 68, 68, 0.12); }
.entry-hero.state-hold { border-color: rgba(56, 189, 248, 0.55); }
.entry-hero.state-blackout { border-color: rgba(245, 158, 11, 0.55); }
.entry-hero.state-wait { border-color: rgba(148, 163, 184, 0.30); }

.entry-hero-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
}
.entry-hero-title { font-size: 1.12rem; font-weight: 800; color: #f8fafc; }
.entry-hero-sub { font-size: 0.80rem; color: #cbd5e1; margin-top: 3px; line-height: 1.5; }
.entry-quick-links { display: flex; flex-wrap: wrap; gap: 6px; }

/* Compact single-row Context Ribbon inside Hero */
.context-ribbon {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 7px 10px;
  margin-bottom: 10px;
  border-radius: 10px;
  background: rgba(8, 12, 20, 0.62);
  border: 1px solid rgba(148, 163, 184, 0.18);
  font-size: 0.74rem;
}
.ribbon-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.24);
  background: rgba(15, 23, 42, 0.82);
  color: #e2e8f0;
  cursor: pointer;
  font-size: 0.73rem;
  max-width: 100%;
  transition: border-color 0.15s;
}
.ribbon-chip:hover { border-color: var(--cyan); }
.hero-alert-drawer {
  margin-bottom: 10px;
  padding: 8px 11px;
  border-radius: 10px;
  background: rgba(239, 68, 68, 0.10);
  border: 1px solid rgba(239, 68, 68, 0.42);
  font-size: 0.76rem;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.entry-hero-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.entry-slot {
  border-radius: 12px;
  padding: 12px;
  background: rgba(8, 12, 20, 0.56);
  border: 1px solid rgba(148, 163, 184, 0.22);
  min-width: 0;
  max-width: 100%;
}
.entry-slot.slot-long { border-color: rgba(16, 185, 129, 0.58); }
.entry-slot.slot-short { border-color: rgba(239, 68, 68, 0.58); }
.entry-slot.slot-hold { border-color: rgba(56, 189, 248, 0.55); }
.entry-slot-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.entry-sym-line { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.entry-sym { font-weight: 800; font-size: 0.98rem; color: #f8fafc; }
.entry-live-px { font-size: 1.24rem; font-weight: 800; font-variant-numeric: tabular-nums; }
.live-chg { font-size: 0.72rem; font-variant-numeric: tabular-nums; }

.entry-action-pill { padding: 3px 10px; border-radius: 999px; font-size: 0.73rem; font-weight: 800; max-width: 100%; }
.pill-go-long { background: rgba(16, 185, 129, 0.22); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.55); }
.pill-go-short { background: rgba(239, 68, 68, 0.22); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.55); }
.pill-hold { background: rgba(56, 189, 248, 0.20); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.50); }
.pill-stop { background: rgba(245, 158, 11, 0.18); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.45); }
.pill-wait { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.30); }

.entry-mini-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; margin-bottom: 6px; }
.entry-mini-kv {
  background: rgba(15, 23, 42, 0.72);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 8px;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 0.76rem;
}
.entry-mini-kv span { font-size: 0.68rem; color: var(--muted); }

.entry-cond-list { display: flex; flex-direction: column; gap: 7px; font-size: 0.78rem; color: #e2e8f0; }
.entry-cond-row { line-height: 1.5; }
.entry-cond-lbl { display: block; font-size: 0.70rem; color: var(--muted); margin-bottom: 2px; font-weight: 700; }
.entry-zone-chip {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; margin: 2px 6px 2px 0;
  border-radius: 999px; font-size: 0.71rem; font-weight: 700;
  border: 1px solid rgba(148, 163, 184, 0.28);
  background: rgba(15, 23, 42, 0.78);
}
.entry-zone-chip.is-ok { border-color: rgba(16, 185, 129, 0.55); color: #6ee7b7; background: rgba(16, 185, 129, 0.12); }
.entry-zone-chip.is-short-ok { border-color: rgba(239, 68, 68, 0.55); color: #fca5a5; background: rgba(239, 68, 68, 0.12); }
.entry-zone-chip.is-miss { color: #cbd5e1; }

.cat-warn {
  padding: 7px 10px;
  border-radius: 9px;
  background: rgba(245, 158, 11, 0.10);
  border: 1px solid rgba(245, 158, 11, 0.42);
  color: #fef3c7;
  font-size: 0.76rem;
  line-height: 1.48;
}

/* Single Shared Forward Gate Bar */
.shared-gate-bar {
  margin-bottom: 12px;
  padding: 10px 14px;
  border-radius: 12px;
  background: rgba(15, 23, 42, 0.88);
  border: 1px solid rgba(148, 163, 184, 0.28);
  font-size: 0.78rem;
}
.shared-gate-bar.bias-bear { border-color: rgba(239, 68, 68, 0.52); background: rgba(239, 68, 68, 0.06); }
.shared-gate-bar.bias-bull { border-color: rgba(16, 185, 129, 0.52); background: rgba(16, 185, 129, 0.06); }
.exp-sig-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px; }
.exp-sig-chip {
  display: inline-flex; align-items: center; flex-wrap: wrap; gap: 5px;
  padding: 3px 8px; border-radius: 8px;
  background: rgba(8, 12, 20, 0.60);
  border: 1px solid rgba(148, 163, 184, 0.18);
  font-size: 0.72rem;
  max-width: 100%;
}

/* Tabs */
.tab-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
  padding: 6px;
  border-radius: 12px;
  background: rgba(15, 23, 42, 0.86);
  border: 1px solid var(--border);
}
.tab-btn {
  padding: 7px 13px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: #cbd5e1;
  font-size: 0.80rem;
  font-weight: 700;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.tab-btn:hover { background: rgba(148, 163, 184, 0.10); color: #f8fafc; }
.tab-btn.active { background: rgba(56, 189, 248, 0.18); border-color: rgba(56, 189, 248, 0.48); color: #7dd3fc; }
.tab-panel { display: none; }
.tab-panel.active { display: block; }

/* Tables — keep horizontal scroll above 780px so 10-col ledger NEVER clips on tablets! */
.table-wrap {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: rgba(8, 12, 20, 0.48);
}
table { width: 100%; border-collapse: collapse; font-size: 0.77rem; }
th, td { padding: 8px 9px; text-align: left; border-bottom: 1px solid rgba(148, 163, 184, 0.12); vertical-align: middle; }
th { font-size: 0.71rem; color: var(--muted); font-weight: 700; background: rgba(15, 23, 42, 0.78); white-space: nowrap; }
tr:last-child td { border-bottom: none; }

/* Drawers / Collapsible Sections */
details.guide-drawer, details.chain-guide, details.chain-daily-drawer {
  border-radius: 10px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(8, 12, 20, 0.48);
  padding: 8px 11px;
  min-width: 0;
  max-width: 100%;
}
details.guide-drawer summary, details.chain-guide summary, details.chain-daily-drawer summary {
  cursor: pointer;
  font-size: 0.79rem;
  font-weight: 700;
  color: #e2e8f0;
  list-style-position: inside;
}
.guide-body { display: flex; flex-direction: column; gap: 5px; font-size: 0.76rem; color: #cbd5e1; margin-top: 8px; line-height: 1.55; }

/* Gauge Bar */
.regime-box { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
.gauge-wrap {
  position: relative;
  height: 10px;
  border-radius: 999px;
  background: linear-gradient(90deg, rgba(239, 68, 68, 0.75) 0%, rgba(245, 158, 11, 0.65) 50%, rgba(16, 185, 129, 0.75) 100%);
}
.gauge-pin {
  position: absolute;
  top: -4px;
  width: 6px; height: 18px;
  border-radius: 3px;
  background: #f8fafc;
  transform: translateX(-50%);
  box-shadow: 0 0 8px rgba(0, 0, 0, 0.85);
}

/* Macro Tab: Tiles, Diff Table & 5-Step Causal Chain */
.macro-mini-tile {
  padding: 10px 12px;
  border-radius: 10px;
  background: rgba(8, 12, 20, 0.56);
  border: 1px solid var(--border);
  border-top: 3px solid var(--cyan);
  min-width: 0;
  max-width: 100%;
}
.mm-head { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 0.74rem; color: #cbd5e1; }
.mm-main { display: flex; align-items: baseline; flex-wrap: wrap; gap: 7px; margin: 5px 0 3px; }
.mm-sub { font-size: 0.73rem; color: var(--muted); }
.diff-flat-note { margin-top: 10px; font-size: 0.77rem; color: #94a3b8; padding: 7px 10px; border-radius: 8px; background: rgba(15, 23, 42, 0.65); }
.diff-unchanged-line { margin-top: 8px; font-size: 0.73rem; color: #cbd5e1; display: flex; flex-wrap: wrap; gap: 6px 10px; }

.macro-causal-chain-box {
  padding: 12px;
  border-radius: 12px;
  background: rgba(8, 12, 20, 0.52);
  border: 1px solid rgba(56, 189, 248, 0.25);
}
.fwd-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 9px; }
.fwd-body { font-size: 0.79rem; color: #e2e8f0; line-height: 1.55; }
.chain-5-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }
.chain-step {
  padding: 8px;
  border-radius: 9px;
  background: rgba(15, 23, 42, 0.80);
  border: 1px solid rgba(148, 163, 184, 0.20);
  min-width: 0;
  max-width: 100%;
}
.chain-step.step-bull { border-color: rgba(16, 185, 129, 0.35); }
.chain-step.step-bear { border-color: rgba(239, 68, 68, 0.35); }
.cs-top { display: flex; justify-content: space-between; align-items: center; gap: 4px; margin-bottom: 6px; }
.cs-title { font-size: 0.73rem; font-weight: 800; color: #f8fafc; }
.cs-m-list { display: flex; flex-direction: column; gap: 6px; }
.cs-m-item { padding: 6px; border-radius: 7px; background: rgba(8, 12, 20, 0.65); border: 1px solid rgba(148, 163, 184, 0.14); }
.cs-m-item.is-bull { border-left: 2px solid var(--green); }
.cs-m-item.is-bear { border-left: 2px solid var(--red); }
.cs-m-head { display: flex; justify-content: space-between; align-items: center; gap: 4px; }
.cs-m-id { display: flex; flex-direction: column; }
.cs-m-name { font-size: 0.65rem; color: var(--muted); }
.cs-m-val { font-size: 0.82rem; font-weight: 800; color: #f8fafc; font-variant-numeric: tabular-nums; }
.cs-chg-pill { font-size: 0.64rem; font-weight: 700; padding: 1px 5px; border-radius: 5px; white-space: nowrap; }
.imp-bull { background: rgba(16, 185, 129, 0.16); color: #6ee7b7; }
.imp-bear { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }
.imp-flat { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; }
.cs-m-vis { margin-top: 4px; }
.cs-spark { width: 100%; height: 24px; display: block; }
.cs-m-meter { display: flex; align-items: center; gap: 5px; margin-top: 2px; font-size: 0.62rem; }
.cs-meter-track { flex: 1; height: 4px; border-radius: 999px; background: rgba(148, 163, 184, 0.18); overflow: hidden; }
.cs-meter-fill { height: 100%; border-radius: 999px; background: var(--cyan); }
.cs-meter-fill.pos-hi { background: var(--red); }
.cs-meter-fill.pos-lo { background: var(--green); }
.cs-meter-lbl.pos-hi, .cs-meter-tag.pos-hi { color: #fca5a5; }
.cs-meter-lbl.pos-lo, .cs-meter-tag.pos-lo { color: #6ee7b7; }
.cs-meter-hint { color: var(--muted); }
.chain-puzzle-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 9px 0; }
.chain-daily-table-wrap { overflow-x: auto; margin-top: 8px; }
.cdt-val { display: block; font-weight: 700; }
.cdt-dt { display: block; font-size: 0.64rem; color: var(--muted); }
.cdt-step { display: inline-block; margin-right: 4px; color: var(--cyan); font-weight: 800; }
.cs-pos-pill { font-size: 0.67rem; font-weight: 700; }
.cs-imp { font-size: 0.68rem; font-weight: 700; padding: 1px 6px; border-radius: 5px; }

/* Calendar Tab & Event Spotlight */
.ne-event-bar { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }
.ne-title { font-size: 1.05rem; font-weight: 800; color: #f8fafc; }
.ne-time { font-size: 0.78rem; color: #cbd5e1; margin-top: 2px; }
.ne-nums { display: flex; flex-wrap: wrap; gap: 12px; max-width: 100%; }
.ne-num-item { display: flex; flex-direction: column; padding: 6px 10px; border-radius: 8px; background: rgba(8, 12, 20, 0.56); border: 1px solid var(--border); font-size: 0.80rem; }
.ne-num-item span { font-size: 0.67rem; color: var(--muted); }
.ne-frontrun-bar, .ne-preest-box {
  padding: 8px 11px;
  border-radius: 9px;
  margin-bottom: 9px;
  background: rgba(56, 189, 248, 0.08);
  border: 1px solid rgba(56, 189, 248, 0.30);
  font-size: 0.76rem;
  line-height: 1.5;
}
.ne-preest-head { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; margin-bottom: 4px; }
.ne-preest-range { margin-left: auto; font-size: 0.76rem; }
.scenario-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 9px; }
.sc-card { padding: 9px 10px; border-radius: 9px; background: rgba(8, 12, 20, 0.56); border: 1px solid var(--border); font-size: 0.75rem; line-height: 1.5; }
.sc-card.sc-bull { border-top: 2px solid var(--green); }
.sc-card.sc-neu { border-top: 2px solid var(--amber); }
.sc-card.sc-bear { border-top: 2px solid var(--red); }
.sc-head { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-weight: 800; margin-bottom: 4px; color: #f8fafc; }
.sc-head span { font-size: 0.69rem; color: var(--muted); font-weight: 600; }

.cal-layout { display: grid; grid-template-columns: 360px minmax(0, 1fr); gap: 12px; align-items: start; }
.cal-month-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.cal-weekdays, .cal-grid-cells { display: grid; grid-template-columns: repeat(7, 1fr); gap: 4px; }
.cal-weekdays span { text-align: center; font-size: 0.70rem; color: var(--muted); padding: 3px 0; }
.cal-cell {
  min-height: 46px;
  padding: 4px;
  border-radius: 7px;
  border: 1px solid rgba(148, 163, 184, 0.14);
  background: rgba(8, 12, 20, 0.48);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  font-size: 0.74rem;
}
.cal-cell:hover { border-color: var(--cyan); }
.cal-cell.is-today { border-color: var(--amber); }
.cal-cell.is-selected { background: rgba(56, 189, 248, 0.22); border-color: var(--cyan); }
.cal-dots { display: flex; flex-wrap: wrap; gap: 2px; }
.cal-dot { width: 6px; height: 6px; border-radius: 50%; }
.cal-dot.red { background: var(--red); }
.cal-dot.amber { background: var(--amber); }
.cal-dot.slate { background: #64748b; }
.cal-events-list { display: flex; flex-direction: column; gap: 8px; max-height: 620px; overflow-y: auto; }
.cal-ev-item { padding: 10px; border-radius: 9px; background: rgba(8, 12, 20, 0.56); border: 1px solid rgba(148, 163, 184, 0.18); font-size: 0.77rem; }
.cal-ev-item.is-bo { border-left: 3px solid var(--red); }
.cal-ev-top { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 4px; }
.cal-ev-meta { font-size: 0.72rem; color: var(--muted); margin-top: 4px; }

footer {
  margin-top: 22px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
  font-size: 0.73rem;
  color: var(--muted);
  text-align: center;
}

/* Responsive Breakpoints */
@media (max-width: 1120px) {
  .chain-5-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .cal-layout { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 960px) {
  .entry-hero-grid, .engine-detail-grid, .grid-4, .grid-3, .grid-2, .scenario-grid { grid-template-columns: minmax(0, 1fr); }
  .kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 780px) {
  .wrap { padding: 10px 10px 28px; max-width: 100%; }
  .card, .entry-hero { padding: 12px; }
  .entry-slot { padding: 10px; }
  .chain-5-grid { grid-template-columns: minmax(0, 1fr); }
  .badge, .pill, .score-pill, .entry-action-pill, .ribbon-chip {
    white-space: normal;
    word-break: break-word;
    overflow-wrap: anywhere;
    line-height: 1.35;
    text-align: left;
  }
  .tab-bar { padding: 5px; gap: 5px; }
  .tab-btn { padding: 6px 10px; font-size: 0.76rem; flex: 1 1 auto; text-align: center; }
  .table-wrap { overflow-x: visible; border: none; background: transparent; }
  table.resp-table, table.resp-table thead, table.resp-table tbody, table.resp-table tr, table.resp-table td,
  #ledger-table, #ledger-table thead, #ledger-table tbody, #ledger-table tr, #ledger-table td { display: block; width: 100%; }
  table.resp-table thead, #ledger-table thead { display: none; }
  table.resp-table tr, #ledger-table tr {
    margin-bottom: 9px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: rgba(15, 23, 42, 0.85);
    padding: 8px 10px;
  }
  table.resp-table td, #ledger-table td {
    display: block;
    width: 100%;
    padding: 6px 0;
    border-bottom: 1px dashed rgba(148, 163, 184, 0.14);
    text-align: left;
    word-break: break-word;
    overflow-wrap: anywhere;
  }
  table.resp-table td:last-child, #ledger-table td:last-child { border-bottom: none; }
  table.resp-table td::before, #ledger-table td::before {
    content: attr(data-label);
    display: block;
    font-size: 0.68rem;
    color: var(--muted);
    font-weight: 700;
    margin-bottom: 2px;
  }
  table.resp-table td:not([data-label])::before,
  #ledger-table td:not([data-label])::before { display: none; }
  .cdt-val, .cdt-dt { display: inline; margin-right: 6px; }
}
"""

ORIGINAL_LIVE_SCRIPT = r"""
const LIVE_ASSETS = __LIVE_ASSETS_JSON__;

function switchTab(name, scrollToTab) {
  const panels = ['ledger', 'macro', 'calendar', 'catalysts', 'guide'];
  if (!panels.includes(name)) return;
  panels.forEach(p => {
    const btn = document.getElementById('tab-' + p);
    const pnl = document.getElementById('panel-' + p);
    if (btn) btn.classList.toggle('active', p === name);
    if (pnl) pnl.classList.toggle('active', p === name);
  });
  if (scrollToTab) {
    const bar = document.querySelector('.tab-bar');
    if (bar) bar.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function filterLedger(mode) {
  ['ALL', 'OPEN', 'CLOSED'].forEach(m => {
    const b = document.getElementById('btn-' + m.toLowerCase());
    if (b) b.classList.toggle('active', m === mode);
  });
  document.querySelectorAll('#ledger-table tbody tr[data-status]').forEach(tr => {
    const st = tr.getAttribute('data-status');
    tr.style.display = (mode === 'ALL' || st === mode) ? '' : 'none';
  });
}

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function pad2(n) { return String(n).padStart(2, '0'); }

function fmtNum(val, dec) {
  if (!Number.isFinite(val)) return '—';
  return val.toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec });
}

/* Interactive Calendar Controller */
(function initInteractiveCalendar() {
  const data = Array.isArray(window.__QUANT_CALENDAR_DATA__) ? window.__QUANT_CALENDAR_DATA__ : [];
  const todayStr = window.__QUANT_TODAY_TW__ || new Date().toISOString().slice(0, 10);
  const gridEl = document.getElementById('cal-grid-cells');
  const listEl = document.getElementById('cal-events-list');
  const titleEl = document.getElementById('cal-month-title');
  const dayHeadEl = document.getElementById('cal-day-heading');
  const daySubEl = document.getElementById('cal-day-sub');
  const toggleBtn = document.getElementById('cal-view-toggle');
  if (!gridEl || !listEl) return;

  let curY = parseInt(todayStr.slice(0, 4), 10);
  let curM = parseInt(todayStr.slice(5, 7), 10) - 1;
  let filterMode = 'ALL';
  let viewMode = '14D'; // '14D' | 'MONTH' | 'DAY'
  let selectedDay = '';

  function matchFilter(ev) {
    if (filterMode === 'ALL') return true;
    if (filterMode === 'BLACKOUT') return !!ev.blackout;
    return ev.category === filterMode;
  }

  function renderGrid() {
    if (titleEl) titleEl.textContent = `${curY} 年 ${curM + 1} 月`;
    const firstDow = new Date(Date.UTC(curY, curM, 1)).getUTCDay();
    const daysInMo = new Date(Date.UTC(curY, curM + 1, 0)).getUTCDate();
    const byDate = {};
    data.filter(matchFilter).forEach(ev => {
      (byDate[ev.date] = byDate[ev.date] || []).push(ev);
    });
    let html = '';
    for (let i = 0; i < firstDow; i++) html += '<div class="cal-cell" style="opacity:0.25;cursor:default;"></div>';
    for (let d = 1; d <= daysInMo; d++) {
      const ds = `${curY}-${pad2(curM + 1)}-${pad2(d)}`;
      const evs = byDate[ds] || [];
      const dots = evs.slice(0, 5).map(e => `<span class="cal-dot ${e.blackout ? 'red' : (e.importance >= 3 ? 'amber' : 'slate')}"></span>`).join('');
      const cls = ['cal-cell', ds === todayStr ? 'is-today' : '', ds === selectedDay ? 'is-selected' : ''].join(' ').trim();
      html += `<div class="${cls}" data-cal-date="${ds}"><span>${d}</span><div class="cal-dots">${dots}</div></div>`;
    }
    gridEl.innerHTML = html;
    gridEl.querySelectorAll('[data-cal-date]').forEach(el => {
      el.addEventListener('click', () => {
        selectedDay = el.getAttribute('data-cal-date') || '';
        viewMode = 'DAY';
        renderGrid();
        renderList();
      });
    });
  }

  function renderList() {
    const filtered = data.filter(matchFilter);
    let rows = [];
    const moPref = `${curY}-${pad2(curM + 1)}`;
    if (viewMode === 'DAY' && selectedDay) {
      rows = filtered.filter(e => e.date === selectedDay);
      if (dayHeadEl) dayHeadEl.textContent = `${selectedDay} 事件明細`;
      if (daySubEl) daySubEl.textContent = `共 ${rows.length} 項`;
    } else if (viewMode === 'MONTH') {
      rows = filtered.filter(e => e.date.startsWith(moPref));
      if (dayHeadEl) dayHeadEl.textContent = `${curY} 年 ${curM + 1} 月全部事件`;
      if (daySubEl) daySubEl.textContent = `共 ${rows.length} 項`;
    } else {
      const tMs = Date.parse(todayStr + 'T00:00:00Z');
      rows = filtered.filter(e => {
        const eMs = Date.parse(e.date + 'T00:00:00Z');
        return eMs >= tMs - 2 * 86400000 && eMs <= tMs + 14 * 86400000;
      });
      if (dayHeadEl) dayHeadEl.textContent = '近期 14 天重要事件';
      if (daySubEl) daySubEl.textContent = `共 ${rows.length} 項｜點擊日曆日期篩選單日`;
    }
    if (!rows.length) {
      listEl.innerHTML = '<div class="muted" style="padding:14px;text-align:center;">目前篩選條件無事件</div>';
      return;
    }
    listEl.innerHTML = rows.map(ev => `
      <div class="cal-ev-item ${ev.blackout ? 'is-bo' : ''}">
        <div class="cal-ev-top">
          <span class="badge ${ev.blackout ? 'badge-red' : 'badge-slate'}">${ev.blackout ? '🚨 鎖倉' : esc(ev.date.slice(5))}</span>
          <span class="muted">${esc(ev.date)} ${esc(ev.time)}</span>
          <strong>${esc(ev.title)}</strong>
          <span class="badge ${esc(ev.verdict_cls || 'badge-slate')}">${esc(ev.verdict)}</span>
        </div>
        <div class="cal-ev-meta">實際 <b>${esc(ev.actual)}</b> · 預期 <b>${esc(ev.forecast)}</b> · 前值 <b>${esc(ev.prev)}</b></div>
        ${ev.what ? `<div class="cal-ev-meta">📌 ${esc(ev.what)}</div>` : ''}
        <details style="margin-top:5px;">
          <summary style="cursor:pointer;font-size:0.71rem;color:#7dd3fc;">展開三情境預測</summary>
          <div style="font-size:0.72rem;color:#cbd5e1;margin-top:4px;line-height:1.5;">
            <div>🟢 <b>${esc(ev.sc_bull_c)}</b>：${esc(ev.sc_bull_b)}</div>
            <div>🟡 <b>${esc(ev.sc_neu_c)}</b>：${esc(ev.sc_neu_b)}</div>
            <div>🔴 <b>${esc(ev.sc_bear_c)}</b>：${esc(ev.sc_bear_b)}</div>
          </div>
        </details>
      </div>
    `).join('');
  }

  document.querySelectorAll('[data-cal-filter]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-cal-filter]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      filterMode = btn.getAttribute('data-cal-filter') || 'ALL';
      renderGrid();
      renderList();
    });
  });
  const prevBtn = document.getElementById('cal-prev-mo');
  const nextBtn = document.getElementById('cal-next-mo');
  if (prevBtn) prevBtn.addEventListener('click', () => { curM--; if (curM < 0) { curM = 11; curY--; } viewMode = 'MONTH'; renderGrid(); renderList(); });
  if (nextBtn) nextBtn.addEventListener('click', () => { curM++; if (curM > 11) { curM = 0; curY++; } viewMode = 'MONTH'; renderGrid(); renderList(); });
  if (toggleBtn) toggleBtn.addEventListener('click', () => { viewMode = viewMode === 'MONTH' ? '14D' : 'MONTH'; selectedDay = ''; toggleBtn.textContent = viewMode === 'MONTH' ? '切回14天' : '切換整月'; renderGrid(); renderList(); });
  renderGrid();
  renderList();
})();

/* Live Binance Spot Prices, BTC Box Distances, Open Position uPnL & Countdowns */
(function initLiveWarRoom() {
  const byInst = {};
  const livePrices = {};
  LIVE_ASSETS.forEach(a => { byInst[a.instId.toUpperCase()] = a; });

  function setFeedState(ok, text) {
    const dot = document.getElementById('live-dot');
    const lbl = document.getElementById('live-feed-status');
    if (dot) dot.className = 'live-dot ' + (ok === true ? 'ok' : (ok === false ? 'err' : ''));
    if (lbl) lbl.textContent = text;
  }

  function updateCountdowns() {
    const now = Date.now();
    const el4h = document.getElementById('next-4h-countdown');
    if (el4h) {
      const rem = 14400000 - (now % 14400000);
      const h = Math.floor(rem / 3600000);
      const m = Math.floor((rem % 3600000) / 60000);
      const s = Math.floor((rem % 60000) / 1000);
      el4h.textContent = `${pad2(h)}:${pad2(m)}:${pad2(s)}`;
    }
    ['blackout-countdown', 'holiday-countdown'].forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      const ms = parseInt(el.getAttribute('data-unlock-ms') || '0', 10);
      if (!ms) return;
      const diff = ms - now;
      if (diff <= 0) { el.textContent = '即將解鎖'; return; }
      const totalM = Math.ceil(diff / 60000);
      el.textContent = totalM >= 60 ? `${Math.floor(totalM / 60)} 小時 ${totalM % 60} 分` : `${totalM} 分鐘`;
    });
    document.querySelectorAll('.js-event-countdown').forEach(el => {
      const ms = parseInt(el.getAttribute('data-target-ms') || '0', 10);
      if (!ms) return;
      const diff = Math.floor((ms - now) / 1000);
      if (diff <= 0) { el.textContent = '已公布／解讀中'; return; }
      const d = Math.floor(diff / 86400);
      const h = Math.floor((diff % 86400) / 3600);
      const m = Math.floor((diff % 3600) / 60);
      el.textContent = d > 0 ? `${d}天 ${h}小時 ${m}分` : `${h}小時 ${m}分`;
    });
  }

  function updateBtcBoxSpans(px) {
    document.querySelectorAll('[data-btc-box-pos]').forEach(el => {
      const lo = parseFloat(el.getAttribute('data-box-lo'));
      const hi = parseFloat(el.getAttribute('data-box-hi'));
      if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) return;
      const bp = (px - lo) / (hi - lo) * 100;
      if (bp > 100) el.innerHTML = `已暫時突破箱頂（<strong class="pos">${bp.toFixed(0)}%</strong>，待 4H/日線確認）`;
      else if (bp < 0) el.innerHTML = `已暫時跌破箱底（<strong class="neg">${bp.toFixed(0)}%</strong>，待 4H/日線確認）`;
      else el.innerHTML = `目前在箱內 <strong class="cyan">${bp.toFixed(0)}%</strong> 處`;
    });
    document.querySelectorAll('[data-btc-short-dist]').forEach(el => {
      const smin = parseFloat(el.getAttribute('data-smin'));
      const bhi = parseFloat(el.getAttribute('data-box-hi'));
      const brkhi = parseFloat(el.getAttribute('data-break-hi'));
      if (!Number.isFinite(smin) || !Number.isFinite(bhi)) return;
      if (px > brkhi) el.textContent = '已超出破箱上限（待確認破箱，禁開箱內空單）';
      else if (px > bhi) el.textContent = '已暫破箱頂（僅剩緩衝區，慎防破箱）';
      else if (px >= smin) el.textContent = '已達做空價區';
      else el.textContent = `還差 +$${fmtNum(smin - px, 0)} (+${((smin - px) / Math.max(px, 1) * 100).toFixed(1)}%)`;
    });
    document.querySelectorAll('[data-btc-long-dist]').forEach(el => {
      const lmax = parseFloat(el.getAttribute('data-lmax'));
      const blo = parseFloat(el.getAttribute('data-box-lo'));
      const brklo = parseFloat(el.getAttribute('data-break-lo'));
      if (!Number.isFinite(lmax) || !Number.isFinite(blo)) return;
      if (px < brklo) el.textContent = '已跌破破箱下限（待確認破箱，禁開箱內多單）';
      else if (px < blo) el.textContent = '已暫破箱底（僅剩緩衝區，慎防破箱）';
      else if (px <= lmax) el.textContent = '已達做多價區';
      else el.textContent = `還差 -$${fmtNum(px - lmax, 0)} (-${((px - lmax) / Math.max(px, 1) * 100).toFixed(1)}%)`;
    });
    document.querySelectorAll('[data-btc-fast-note]').forEach(el => {
      const blo = parseFloat(el.getAttribute('data-box-lo'));
      const bhi = parseFloat(el.getAttribute('data-box-hi'));
      if (!Number.isFinite(blo) || !Number.isFinite(bhi)) return;
      el.textContent = (px < blo || px > bhi) ? '（目前在箱外，不觸發快攻）' : '';
    });
  }

  function applyTick(instId, priceRaw) {
    const asset = byInst[String(instId || '').toUpperCase()];
    const px = parseFloat(priceRaw);
    if (!asset || !Number.isFinite(px) || px <= 0) return;
    livePrices[asset.symbol] = px;

    const pxTxt = '$' + fmtNum(px, asset.decimals);
    document.querySelectorAll(`[data-live-px="${asset.domKey}"]`).forEach(el => { el.textContent = pxTxt; });
    const singlePx = document.getElementById('live-px-' + asset.domKey);
    if (singlePx) singlePx.textContent = pxTxt;

    if (Number.isFinite(asset.close4h) && asset.close4h > 0) {
      const chg = (px - asset.close4h) / asset.close4h * 100;
      const chgTxt = `即時 ${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%`;
      const chgCls = 'live-chg ' + (chg >= 0 ? 'pos' : 'neg');
      document.querySelectorAll(`[data-live-chg="${asset.domKey}"]`).forEach(el => { el.textContent = chgTxt; el.className = chgCls; });
    }

    if (asset.symbol === 'BTC') updateBtcBoxSpans(px);

    // Safe live holding uPnL / R / SL-distance update (ZERO NaN!)
    if (
      asset.holding &&
      Number.isFinite(asset.entryPrice) &&
      Number.isFinite(asset.qty) &&
      (asset.direction === 'LONG' || asset.direction === 'SHORT')
    ) {
      const d = asset.direction === 'LONG' ? 1 : -1;
      const partial = Number.isFinite(asset.partialPnlUsd) ? asset.partialPnlUsd : 0;
      const upnl = partial + d * (px - asset.entryPrice) * asset.qty;
      const rVal = (Number.isFinite(asset.riskUsd) && asset.riskUsd > 0) ? (upnl / asset.riskUsd) : 0;
      const uTxt = `${upnl >= 0 ? '+' : ''}$${upnl.toFixed(2)} (${rVal >= 0 ? '+' : ''}${rVal.toFixed(2)}R)`;
      document.querySelectorAll(`[data-live-upnl="${asset.domKey}"]`).forEach(el => {
        el.textContent = uTxt;
        el.className = upnl >= 0 ? 'pos' : 'neg';
      });
      if (Number.isFinite(asset.trailingSl) && asset.trailingSl > 0) {
        const slDist = d * (px - asset.trailingSl) / px * 100;
        document.querySelectorAll(`[data-live-sl-dist="${asset.domKey}"]`).forEach(el => {
          el.textContent = `距止損 ${slDist.toFixed(2)}%`;
          el.className = slDist <= 0.35 ? 'neg' : 'muted';
        });
      }
    }
  }

  async function fetchRestSnapshot() {
    try {
      const syms = JSON.stringify(LIVE_ASSETS.map(a => a.instId));
      const r = await fetch('https://data-api.binance.vision/api/v3/ticker/price?symbols=' + encodeURIComponent(syms));
      if (!r.ok) return;
      const arr = await r.json();
      if (Array.isArray(arr)) {
        arr.forEach(item => applyTick(item.symbol, item.price));
        setFeedState(true, '即時報價已連線 (REST)');
      }
    } catch (_) {}
  }

  function connectBinanceWs() {
    if (!LIVE_ASSETS.length) return;
    const streams = LIVE_ASSETS.map(a => a.instId.toLowerCase() + '@miniTicker').join('/');
    let ws;
    try {
      ws = new WebSocket(`wss://data-stream.binance.vision/stream?streams=${streams}`);
    } catch (_) {
      setFeedState(false, '報價連線失敗，改用輪詢');
      return;
    }
    ws.onopen = () => setFeedState(true, '即時報價連線中 (Binance WS)');
    ws.onmessage = ev => {
      try {
        const msg = JSON.parse(ev.data);
        const d = msg && msg.data;
        if (d && d.s && d.c) applyTick(d.s, d.c);
      } catch (_) {}
    };
    ws.onerror = () => setFeedState(false, '即時連線異常，重試中');
    ws.onclose = () => setTimeout(connectBinanceWs, 5000);
  }

  updateCountdowns();
  setInterval(updateCountdowns, 1000);
  fetchRestSnapshot();
  setInterval(fetchRestSnapshot, 30000);
  connectBinanceWs();
})();
"""
