<div align="center">

# Youyu · Kanade Bank

**Local-First, Zero-Dependency Personal Savings Planner & AI-Native Ledger**

*Track balances, budgets, and purchase impact entirely via natural-language chat (MCP / Hermes Agent) or launch a live synced local web UI with one command.*

<p>
  <a href="README.md">简体中文</a> ·
  <strong>English</strong> ·
  <a href="README.ja.md">日本語</a>
</p>

<p>
  <a href="https://github.com/DeepZenGo/Kanade_Bank/actions/workflows/test.yml"><img src="https://github.com/DeepZenGo/Kanade_Bank/actions/workflows/test.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/Dependencies-Zero-087c65" alt="Zero Dependencies">
  <img src="https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white" alt="SQLite WAL">
  <img src="https://img.shields.io/badge/MCP-22%20Tools-7c5cbf" alt="MCP 22 Tools">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT License"></a>
</p>

<p>
  <a href="#quick-start">Quick Start</a> •
  <a href="#key-features">Key Features</a> •
  <a href="#zero-ui-text-preview">Text Preview</a> •
  <a href="#architecture">Architecture</a> •
  <a href="#hermes-agent--mcp-setup">Hermes / MCP</a> •
  <a href="PROJECT_GUIDE.md">Architecture & Maintenance Guide</a>
</p>

</div>

---

## Why Youyu?

Most expense trackers only look backward, while spreadsheet models are tedious to maintain. **Youyu (有余)** unifies **confirmed cash balances, recurring bills, shared daily budgets, before-you-buy impact simulation, goal deadline back-calculation, and AI chat bookkeeping** on top of a single local SQLite database:

- **See the real cost before you buy**: Enter a price and monthly frequency to compare **Don't Buy**, **Buy Once**, and **Buy Monthly** side-by-side — exact annual savings lost, projected 12-month balance, and months of goal delay.
- **Zero-UI smart bookkeeping & analytics from chat**: Backed by a built-in **stdio MCP server (22 tools)** and **Hermes Agent Skill v2.0**, natural-language messages like *"Luckin latte ¥15 via WeChat"*, *"Show this week's spending stats"*, or *"Classify Luckin as Entertainment from now on"* are translated into standardized 2-level categories, merchants, tags, and payment methods, auto-classified with self-learning rules (supporting zero-friction `bookkeeping_only` start), and summarized with exact integer-cent receipts and category sub-budget alerts — **zero LLM mental math**.
- **100% local, private, and dependency-free**: Pure Python 3 standard library + a single-file HTML/CSS/JS frontend. No `pip install`, no cloud accounts, no bank credentials.

---

## Three Ways to Run

| Mode | How to Launch | Storage | Best For |
|---|---|---|---|
| **AI Agent / Text-First CLI** | `youyu_mcp.py` (MCP) or `youyu.py --format text` | Local SQLite (WAL) | Everyday chat bookkeeping via Hermes Agent, budget checks, text-based purchase simulations |
| **Live Local Web UI (On-Demand)** | `youyu.py web start` / MCP `web_ui` / `youyu.py serve` | Shared SQLite DB | Stays off by default to save resources; launches & renders on command with idle auto-shutdown |
| **Offline Single-File / Snapshot** | Open [work/purchase-impact.html](work/purchase-impact.html) or `youyu.py view` | Browser `localStorage` / Read-only HTML | Zero-Python offline planning, mobile Safari, archived monthly snapshots |

---

## Key Features

- **Exact Integer-Cent Accounting & Strict Separation**: Every monetary value is stored and computed as integer cents (`1 CNY = 100 fen`). Planned salaries, fixed bills, one-off events, and purchase simulations never pollute booked transactions. Bank balance reconciliations (`reconcile`) are stored as traceable adjustments excluded from income/expense totals and can be undone via `delete_adjustment`.
- **6 Responsive Web Views (Desktop & Mobile Safari)**:
  1. **Purchase Impact**: Compare net savings, hatched loss bars, savings rate, and income flow across 1 or 12 months (1–4 items/month with independent prices).
  2. **Annual Comparison**: Aligned zero-baseline bars comparing Don't Buy, Buy Once, and Buy Monthly over 12 months with goal delay.
  3. **Savings Trajectory**: 1–120 month zero-return baseline curve, optional daily budget overlay, goal deadline back-calculation (rounded up to cents, zero-division safe), and independent annual return scenarios (supports negative returns; negative balances never accrue debt interest).
  4. **Fixed Costs & Plan Extensions**: Waterfall deduction chart + one-off planned events + per-month income overrides (`monthly_income_overrides`) + mid-month opening remainders (`opening_month_remaining`).
  5. **Minimum Savings Floors**: Evaluate multiple monthly savings floors against post-fixed-cost surplus.
  6. **Ledger & Budget**: Shared daily spending budget, per-category monthly sub-budgets, interactive category breakdown bars & multi-field filters, smart auto-classify dialog, one-click fixed/one-off bill settlement, historical monthly plan snapshots, month-over-month deltas, and validated backup export/import.
- **Smart Bookkeeping, Auto-Classification & Multi-Dimensional Analytics (Schema v3)**: Unified 12-expense / 6-income 2-level taxonomy, synonym normalization, 120+ built-in merchant/keyword rules, self-learning `category_rules`, zero-friction `bookkeeping_only` cold start, SQLite read-only analytics views, and multi-period `stats` (today/week/month/last_month/last_7d/last_30d/year/custom, fair period comparisons, top merchants, tags, payment methods, trends, large & frequent-small insights, and category budget warnings).
- **Production-Grade Data Safety**: SQLite WAL concurrency, `expected_revision` optimistic locking on plans, `expected_original` guards on edits/deletes, idempotent transaction/reconciliation retries, read-only cold start without creating empty files, pre-validated backup import, seamless v1/v2 → v3 schema migration, ReDoS-safe regex validation for custom rules, and local-only Web session token & clickjacking protection (`X-Frame-Options: DENY`, `CSP frame-ancestors 'none'`).

---

## Zero-UI Text Preview

### Post-Write Standardized Receipt (`record` + `receipt_mode="compact"`)

```text
已记一笔：支出 ¥18.00 · 餐饮（瑞幸）[2026-11-28]（ID: chat-20261128-02）
· 今日支出：¥46.00（2 笔）｜本月支出：¥1,858.00
· 日常预算：剩余 ¥1,142.00 / ¥3,000.00（剩余 3 天，日均可用 ¥380.66）
· 当前余额：¥42,312.00｜目标：████░░░░ 42.3%（还差 ¥57,688.00）
· 待付固定账单 1 项（共 ¥3,200.00）
```

> Automatically attaches backend safety hints for potential duplicate entries, unmatched pending fixed/one-off bills, backdated day/month context, and budget alerts.

### Text-Mode Purchase Simulation (`simulate` + `include_text=true`)

```text
【买前试算 · 12 个月】（截止 2026-11-28，起始余额 ¥12,000.00）
· 试算假设：单次 ¥200.00 / 每月重复 ¥200.00｜基线扣除：仅固定开支

| 方案 | 期末余额 | 少攒金额 | 目标达成 | 最低余额 |
|---|---:|---:|---|---:|
| 不买（基线） | ¥48,000.00 | ¥0.00 | 第 6 月（2027-05） | ¥12,000.00 |
| 买一次 | ¥47,800.00 | ¥200.00 | 第 6 月（2027-05） | ¥12,000.00 |
| 每月重复 | ¥45,600.00 | ¥2,400.00 | 第 7 月（2027-06）（延期 1 月） | ¥12,000.00 |
```

---

## Architecture

```mermaid
flowchart LR
    CLI["CLI<br/>youyu.py --format text|json"] --> CORE["Unified API & Schemas<br/>youyu.py :: execute()"]
    MCP["MCP stdio Server<br/>youyu_mcp.py (22 Tools)"] --> CORE
    HERMES["Hermes Agent<br/>skills/youyu-ledger/SKILL.md v2"] -.-> MCP
    WEB["Local HTTP Server<br/>youyu_web.py (127.0.0.1)"] --> CORE
    UI["Single-File Web UI<br/>work/purchase-impact.html"] <--> WEB

    CORE --> CLS["Classifier & Rules<br/>youyu_classify.py"]
    CORE --> STATS["Multi-Period Stats<br/>youyu_stats.py"]
    CORE --> STORE["SQLite WAL Store<br/>youyu_store.py (Schema v3)"]
    CORE --> REPORT["Calculation & Hints Engine<br/>youyu_report.py"]
    CORE --> TEXT["Pure Text Renderers<br/>youyu_text.py"]
    STORE --> DB[("SQLite Ledger<br/>$YOUYU_DB or .youyu/ledger.sqlite3")]
```

---

## Quick Start

### Prerequisites

- **Python 3.9+** (standard library only — zero third-party packages)

```sh
git clone https://github.com/DeepZenGo/Kanade_Bank.git
cd Kanade_Bank
python3 -m unittest discover -v
```

### Option 1: On-Demand Live Local Web Ledger (Resource-Saving, Synced with SQLite & AI)

By default the Web UI stays off so zero HTTP server or rendering resources are consumed while SQLite & MCP run in the background. Launch it only when you want charts, then stop it manually or let idle timeout shut it down:

```sh
# Start Web UI on demand in the background (auto-stops after 900s idle; --open launches browser)
python3 youyu.py --format text web start --port 8765 --idle-timeout 900 --open

# Check status / stop Web UI anytime (SQLite DB keeps running in the background)
python3 youyu.py --format text web status
python3 youyu.py --format text web stop

# Foreground mode is also supported with optional idle auto-shutdown:
python3 youyu.py serve --port 8765 --idle-timeout 900
```

> In MCP (`youyu_mcp.py`), set `--web-ui on-demand|disabled|eager` or `YOUYU_WEB_UI=on-demand` (default). In `on-demand` mode, no Web UI starts at boot; the `web_ui` tool (`start` / `status` / `stop`) launches and tears down the Web UI on command while keeping the SQLite ledger available continuously.

### Option 2: Zero-Python Static Single File

Open [work/purchase-impact.html](work/purchase-impact.html) directly in any modern browser to explore all 6 views offline with `localStorage` persistence and JSON backup export/import.

### Option 3: Text-First CLI (with external `$YOUYU_DB`)

```sh
export YOUYU_DB="$HOME/Documents/youyu/ledger.sqlite3"

python3 youyu.py --format text status --detail detailed
python3 youyu.py --format text report --month 2026-11 --as-of 2026-11-28
python3 youyu.py --format text simulate --price-cents 20000 --horizon-months 12 --annual-return-percent 3.5
python3 youyu.py --format text entries --order desc --limit 10
python3 youyu.py view --month 2026-11 --as-of 2026-11-28 --output report.html
```

---

## Hermes Agent / MCP Setup

Run the portable cross-platform installer (never modifies your existing `config.yaml`; installs the Skill and prints a ready-to-paste MCP snippet resolved for the current machine):

```sh
python3 skills/youyu-ledger/scripts/install_hermes_skill.py --db "$HOME/Documents/youyu/ledger.sqlite3"
```

- On macOS / Linux, defaults to `--mode symlink` so future `git pull` updates both backend code and Skill rules automatically.
- On Windows, defaults to `--mode copy` (re-run with `--force` after `git pull`).
- See [PROJECT_GUIDE.md](PROJECT_GUIDE.md) and [skills/youyu-ledger/references/hermes-setup.md](skills/youyu-ledger/references/hermes-setup.md) for the full dev-machine → runtime-machine workflow.

---

<details>
<summary><strong>All 24 Operations (21 Ledger MCP / Web Tools + web_ui + describe / view)</strong></summary>

| Operation | Mode | MCP / Web | Description |
|---|---|---|---|
| `smart_record` | Write | Yes | Smart bookkeeping entry (single `item` or batch `items` 1–50): auto-classifies with learned + built-in rules, supports zero-friction `auto_init`, returns category progress & receipt |
| `classify_preview` | Read | Yes | Read-only auto-classification and pending-bill match preview without creating/writing DB |
| `stats` | Read | Yes | Multi-dimensional analytics across today/week/month/last_month/last_7d/last_30d/year/custom with fair comparisons, subcategories, top merchants, tags, trends, insights, and sub-budgets |
| `categories` | Read | Yes | Read canonical 12-expense / 6-income 2-level taxonomy, used categories, learned rules, and category sub-budgets |
| `manage_rules` | Write | Yes | List, upsert, or delete custom/learned classification rules with optional `apply_to_existing: true` historical reclassification |
| `status` | Read | Yes | Single-call dashboard (balance or bookkeeping mode, today/month spend, daily & category budgets, pending bills, goal progress, alerts, `summary_text`) |
| `plan` | Read | Yes | Read current plan document and optimistic-lock `revision` |
| `set_plan` | Write | Yes | Initialize (`expected_revision: 0`) or replace full plan with optional `effective_month` snapshot |
| `patch_plan` | Write | Yes | Partial plan updates (scalar fields, fixed bills, one-offs, monthly income overrides, `set_category_budgets`, auto-upgrade from `bookkeeping_only`) |
| `record` | Write | Yes | Book one confirmed structured transaction (including v3 subcategory/merchant/tags/payment_method) with idempotent retries |
| `record_batch` | Write | Yes | Atomically book 1–100 transactions in one commit with a single aggregated receipt |
| `correct` | Write | Yes | Correct a transaction guarded by `expected_original`, optionally saving a `learn_rule` atomically |
| `delete` | Write | Yes | Delete a transaction guarded by `expected_original` |
| `reconcile` | Write | Yes | Record a traceable balance adjustment (excluded from income/expense) |
| `delete_adjustment` | Write | Yes | Undo a mistaken reconciliation guarded by `expected_original` |
| `entries` | Read | Yes | Filter transactions by date, kind, category, subcategory, merchant, tag, payment_method, needs_review, amount range, keyword, order, and limit |
| `adjustments` | Read | Yes | List balance reconciliation adjustments |
| `report` | Read | Yes | Monthly cash flow, 2-level category breakdown, daily & category budgets, pending bills, MoM deltas, and optional `summary_text` |
| `simulate` | Read | Yes | 1–120 month three-scenario comparison, goal deadline back-calculation, savings floors, and independent return scenarios |
| `export_backup` | Read | Yes | Export full `youyu-ledger-backup` JSON bundle (Schema v3 including `category_rules`) |
| `import_backup` | Write | Yes | Validate and atomically restore a v1/v2/v3 backup bundle (`replace: true` required to overwrite) |
| `describe` | Read | CLI/API | Inspect API version, units, and JSON Schemas |
| `view` | Read | CLI/API | Generate a standalone interactive HTML monthly snapshot report |
| `web_ui` | Lifecycle | MCP / CLI (`web`) | Start/status/stop the optional local Web UI on demand with idle auto-shutdown |

</details>

---

## Documentation & Tests

- [PROJECT_GUIDE.md](PROJECT_GUIDE.md) — Full architecture, dual-machine deployment SOP, calculation invariants & maintenance guide (ZH)
- [AGENTS.md](AGENTS.md) — AI agent command reference & rules (ZH)
- [youyu-savings-spec.md](youyu-savings-spec.md) — v0.9 product specification & acceptance criteria (ZH)
- [skills/youyu-ledger/](skills/youyu-ledger/SKILL.md) — Portable Hermes Agent Skill v2.0, taxonomy translation guide, reply templates & installer
- [tests/](tests/test_smart_bookkeeping.py) — 51 automated unit, spec-acceptance, smart-bookkeeping, MCP, HTTP, security, and WAL tests

## Roadmap

- [x] **P0 Complete**: 6 responsive views, SQLite WAL store, v1/v2→v3 auto-migration, historical plan snapshots, balance reconciliation & undo, full backup/restore
- [x] **Smart Bookkeeping & Multi-Dimensional Analytics**: 22 MCP tools, 2-level taxonomy & self-learning classifier, zero-friction `bookkeeping_only` mode, multi-period `stats` & category sub-budgets, on-demand Web UI analytics & filters, Hermes Skill v2.0
- [ ] **P1 Planned**: Multiple savings goals & saved scenarios, phased income/expense plans, separate interest-bearing pools, CSV export

## License

[MIT](LICENSE) © 2026 DeepZenGo
