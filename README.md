<div align="center">

# Investment Advisor Agent

**Local-first, strictly read-only personal investment analytics & multi-agent advisory flow**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Tests-54%20Passing-2EA043?logo=pytest&logoColor=white)](#testing)
[![Cost](https://img.shields.io/badge/Default%20Cost-%240%2Fmonth-0A7E8C)](#cost--llm-backends)
[![Mode](https://img.shields.io/badge/Brokerage%20Access-Strictly%20Read--Only-6E40C9)](#security--privacy)
[![Docs](https://img.shields.io/badge/Architecture-Mermaid%20Graphs-FF3670?logo=mermaid&logoColor=white)](docs/ARCHITECTURE.md)

[Features](#key-features) · [Architecture](#system-architecture) · [Sample Report](#sample-report-preview) · [Quickstart](#quickstart) · [CLI Reference](#cli-reference) · [Documentation](#documentation-map) · [Security](#security--privacy)

</div>

---

> [!IMPORTANT]
> **Strictly Read-Only & Not Financial Advice:** This software contains **zero** trade-execution, order-routing, or money-movement code. All reports and analytics are generated locally for educational and informational purposes only and are **not financial, tax, or investment advice**. Always verify balances, tax lots, wash-sale windows, and IRS limits before placing any trades.

---

## Why Investment Advisor Agent?

Managing a passive-core (**Boglehead**) portfolio across three separate account types — **Taxable Brokerage**, **Roth IRA**, and **401(k)** — requires tedious cross-account math: tracking 5/25 drift bands, avoiding taxable capital gains, checking ±30-day wash-sale windows across *every* account, balancing 401(k) funds to offset taxable holdings, and avoiding re-proposing trades that are still settling.

Most AI finance demos ask an LLM to calculate numbers directly — which causes silent math hallucinations and leaks private financial identifiers. **Investment Advisor Agent** flips that design:

| Pillar | How It Works |
|---|---|
| **1. Deterministic Math First** | Python computes **100% of allocations, FIFO tax lots, wash-sale dates, 401(k) target splits, and exact-cent trades**. LLMs never do arithmetic. |
| **2. Privacy Firewall + Critic Audit** | Account IDs, masked numbers, and owner names are stripped before any LLM call. A **regex + LLM Critic** verifies every `$` and `%` figure in the output against the Python bundle. |
| **3. $0 Default Cost & Set-and-Forget** | Runs locally on your PC using Antigravity CLI (`agy`), free Google AI Studio (`gemini_api`), or zero-LLM mode (`--no-llm`), with a self-healing weekly catch-up scheduler. |

---

## System Architecture

```mermaid
flowchart LR
    classDef ingest fill:#eef6ff,stroke:#2563eb,color:#0f172a,stroke-width:1.5px
    classDef core fill:#ecfdf5,stroke:#059669,color:#0f172a,stroke-width:1.5px
    classDef privacy fill:#fef3c7,stroke:#d97706,color:#0f172a,stroke-width:1.5px
    classDef ai fill:#f5f3ff,stroke:#7c3aed,color:#0f172a,stroke-width:1.5px
    classDef out fill:#f1f5f9,stroke:#475569,color:#0f172a,stroke-width:1.5px

    subgraph S1["1. Read-Only Ingest"]
        CSV["Brokerage CSVs<br/>(Fidelity & Vanguard)"]:::ingest
        Plaid["Plaid Investments API<br/>(Holdings + 730d Txs)"]:::ingest
        IMAP["Gmail IMAP Scanner<br/>(Read-Only Order Alerts)"]:::ingest
        Mkt["yfinance + SEC EDGAR<br/>(Free Fundamentals & Filings)"]:::ingest
    end

    subgraph S2["2. Local Deterministic Engine"]
        Store[("SQLite Store<br/>+ OS Keyring")]:::core
        Engine["FIFO Tax Lots · Pending Overlay<br/>5/25 Allocation · 4-Step Rebalance<br/>401(k) Balancer · TLH & Wash-Sales"]:::core
    end

    subgraph S3["3. Privacy & Multi-Agent Layer"]
        Redact["Privacy Firewall<br/>(Strip IDs, Numbers, Names)"]:::privacy
        Agents["Advisor + Parallel Researcher<br/>+ Regex & LLM Critic"]:::ai
    end

    subgraph S4["4. Delivery & Automation"]
        Report["Concise Markdown<br/>& Mobile HTML Email"]:::out
        Auto["Weekly Catch-Up AutoRun<br/>(Windows Task / Optional CI)"]:::out
    end

    CSV --> Store
    Plaid --> Store
    IMAP --> Store
    Store --> Engine
    Engine --> Redact
    Redact --> Agents
    Mkt --> Agents
    Engine --> Report
    Agents --> Report
    Auto -.triggers.-> Store
    Auto -.triggers.-> Report
```

> [!TIP]
> For deep-dive diagrams — including the **Privacy & Hallucination Guard sequence**, **4-Step Rebalancing Waterfall**, **Pending-Trades state machine**, and **Weekly AutoRun decision tree** — see **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## Key Features

### Deterministic Portfolio Analytics (Zero LLM)
- **Household Allocation & 5/25 Bands:** Aggregates Taxable, Roth IRA, and 401(k) holdings, decomposes Target-Date funds into underlying stock/bond weights, and flags drift breaches (`>= 5%` absolute or `>= 25%` relative).
- **4-Step Tax-Aware Rebalancing:**
  1. **Idle Cash First (`>= $25`):** Automatically deploys uninvested cash into underweight broad total-market ETFs (`VTI`/`FZROX`, `VXUS`/`FZILX`) and state-tax-exempt short Treasuries (`SGOV`) in taxable accounts — never suggesting narrow growth ETFs or single stocks on buys.
  2. **Planned New Contributions:** Directs upcoming contributions to underweight classes with `$0` tax.
  3. **Tax-Advantaged Swaps:** Emits paired equal-dollar `SELL → BUY` swaps inside 401(k) and Roth IRA (`$0` tax).
  4. **Taxable Sells (Last Resort):** Only triggered if drift remains after steps 1–3, with estimated LTCG/STCG tax notes.
- **401(k) Household Target Fund Mix:** Computes whole-percentage 401(k) elections summing to `100%` so your 401(k) automatically balances your entire household's target allocation.
- **FIFO Tax-Lot Reconstruction & Lot-Level TLH:** Reconstructs short- and long-term cost-basis lots from 730-day transaction history, suggests non-substantially-identical substitutes (different `index_family`), and flags cross-account ±30-day wash-sale risks across all accounts.
- **Core Cash Synthesis:** Reconciles `account.balances.current - sum(holdings)` so omitted brokerage core sweep funds (`SPAXX` / `CASH`) are captured automatically.
- **Pending-Trades Ledger & Read-Only Email Scanner:** Tracks recently placed orders (via CLI action IDs `T1`/`H1` or read-only Gmail IMAP scanning of Fidelity/Vanguard confirmations), overlays them pro-forma, auto-settles them on Plaid sync, and auto-expires after 7 days.
- **Contribution & IPS Hygiene:** Checks IRS annual limits, employer match progress, Backdoor / Mega Backdoor Roth funding methods (`direct`, `backdoor_roth`, `mega_backdoor_roth`), weighted expense ratio, cash drag, fund overlap, and single-stock concentration caps.

### Multi-Agent Advisory & Verification
- **Merged Portfolio & Tax Advisor:** Translates the deterministic bundle into a concise, plain-English **Top Action Plan** (with exact-cent or `$100`-rounded mode).
- **Parallel Single-Stock Researcher:** Fetches free `yfinance` fundamentals/news and SEC EDGAR filings *only* for non-index holdings and watchlist tickers, outputting crisp `Bull | Bear | Action` rows.
- **Deterministic Regex + LLM Critic:** Extracts every `$` and `%` token from LLM text and cross-checks it against the computed bundle and IPS rules (`APPROVED` / `FLAGGED`).

---

## Sample Report Preview

Every weekly run writes a compact, mobile-scannable Markdown report (`reports/YYYY-MM-DD.md` & `reports/latest.md`) and emails it as responsive HTML.

<details>
<summary><strong>Click to preview a synthetic sample report ($248,500 example portfolio)</strong></summary>

```markdown
# Portfolio Report — 2026-11-30

**Total:** $248,500.00  |  **Fee:** 0.042% (~$104/yr)  |  **Cash:** $2,000.00 (0.8%)
**Accounts:** Vanguard Roth IRA $51,500  |  Vanguard 401(k) $110,000  |  Fidelity Taxable $87,000

Your $248,500.00 portfolio is low-cost (0.042%) but US Stocks (+11.4%) and Bonds (-6.9%)
breached your 5/25 bands. Priority: deploy $2,000.00 idle cash and rebalance tax-free inside 401(k).

## Top Action Plan (Start Here)
- [ ] BUY $2,000.00 VXUS in Fidelity Taxable from idle cash ($0 tax).
- [ ] SWAP $12,000.00 in Vanguard 401(k): SELL VFIAX -> BUY VBTLX ($0 tax).
- [ ] SELL 450 sh VXUS (avg-cost) in Fidelity Taxable to harvest -$3,500.00 (-10.8%), then BUY IXUS.

## 1. Allocation & Rebalancing
| Asset Class | Current | % | Target | Diff | Status |
|---|---:|---:|---:|---:|---|
| US Stocks | $177,440.00 | 71.4% | 60.0% | +11.4% | Overweight |
| Intl Stocks | $48,960.00 | 19.7% | 25.0% | -5.3% | Underweight |
| Bonds | $20,100.00 | 8.1% | 15.0% | -6.9% | Underweight |
| Cash | $2,000.00 | 0.8% | 0.0% | +0.8% | On Target |

### Exact Dollar Rebalance Trades
| ID | Priority | Account | Action | Security | Class | Amount | Tax |
|---|---|---|---|---|---|---:|---|
| T1 | 1. Idle Cash | Fidelity Taxable | **BUY** | VXUS | Intl Stocks | $2,000.00 | $0 tax (idle cash) |
| T2 | 2. Tax-Free Swap | Vanguard 401(k) | **SELL** | VFIAX | US Stocks | $12,000.00 | $0 tax (tax-advantaged) |
| T2 | 2. Tax-Free Swap | Vanguard 401(k) | **BUY** | VBTLX | Bonds | $12,000.00 | $0 tax (tax-advantaged) |

**Verification:** APPROVED (48 numbers checked; unmatched: none)
```

</details>

See the full synthetic report in **[docs/SAMPLE_REPORT.md](docs/SAMPLE_REPORT.md)**.

---

## Quickstart

Requires **Python 3.11+**.

### 1. Install
```powershell
git clone https://github.com/XYM-2001/investment-advisor-agent.git
cd investment-advisor-agent

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# Optional: add Plaid Investments support
pip install -e ".[plaid]"
```

### 2. Configure Locally
```powershell
Copy-Item .env.example .env
Copy-Item config\profile.example.yaml config\profile.yaml
```
Customize `config/profile.yaml` (target allocation, tax bracket, accounts, 401(k) fund menu, IPS rules) and `.env` (LLM backend, optional Gmail App Password, optional Plaid credentials). See **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** for every option.

### 3. Ingest Data & Generate Your First Report
```powershell
# Option A: Auto-import Fidelity & Vanguard CSVs from Downloads ($0)
invest-agent inbox

# Option B: Or sync read-only Plaid accounts (after `invest-agent link plaid`)
invest-agent sync

# Generate a deterministic report at $0 (zero LLM calls)
invest-agent report --no-llm

# Or generate the full multi-agent AI report -> reports/latest.md
invest-agent report
```

---

## CLI Reference

| Workflow | Command | What It Does |
|---|---|---|
| **Data Ingest** | `invest-agent inbox` | Auto-import newest Fidelity/Vanguard CSVs from `Downloads` and archive to `data/imported/`. |
| | `invest-agent import-csv <file> -a <acct>` | Import a specific positions, tax-lots (`--lots`), or transaction history CSV. |
| | `invest-agent link plaid` | Start local Plaid Link page to store read-only tokens in OS keyring. |
| | `invest-agent sync [--refresh]` | Sync CSV inbox + linked Plaid accounts (730-day history + FIFO lot reconstruction). |
| **Pending Orders** | `invest-agent scan-emails [--days 7]` | Read-only Gmail IMAP scan for Fidelity/Vanguard trade confirmation emails. |
| | `invest-agent pending add T1 H1` | Record proposed action IDs as placed orders until Plaid settles them. |
| | `invest-agent pending add-manual ...` | Record a manual order (`--account`, `--side`, `--ticker`, `--dollars`/`--shares`). |
| | `invest-agent pending list\|remove\|clear` | Inspect or cancel active pending orders. |
| **Analysis & AI** | `invest-agent analyze` | Print the full deterministic `AnalysisBundle` JSON (0 LLM calls). |
| | `invest-agent report [--no-llm] [--sync]` | Write `reports/YYYY-MM-DD.md` + `reports/latest.md` and dispatch email/push notifications. |
| | `invest-agent send-report [--path FILE]` | Email an existing Markdown report (`reports/latest.md`) as mobile-friendly HTML via SMTP/ntfy. |
| | `invest-agent research <TICKER>` | Run Bull/Bear/Judge analysis for a single stock/ETF using `yfinance` + SEC EDGAR. |
| | `invest-agent alerts` | Zero-LLM threshold checks (watchlist moves, drift bands, TLH, contribution pace). |
| **Automation** | `invest-agent autorun [--force-report]` | Self-healing scheduled entrypoint (lockfile + catch-up state). |
| | `invest-agent state pack\|unpack` | Fernet-encrypt/decrypt local state for optional private CI runners. |

---

## Cost & LLM Backends

| Backend (`LLM_BACKEND`) | Cost | Notes |
|---|---|---|
| `agy_cli` *(default)* | **$0** *(with Google AI Pro)* | Runs Antigravity CLI (`agy`) headless locally (supports Gemini 4 Neon High / Medium). |
| `gemini_api` | **$0** *(free tier)* | Uses Google AI Studio `GEMINI_API_KEY` (`gemini-3.8-flash`) via `google-genai` SDK. |
| `none` / `--no-llm` | **$0** | 100% deterministic report with all exact tables, trades, 401(k) mix, and TLH lots. |

---

## Security & Privacy

| Control | Implementation |
|---|---|
| **Git Isolation** | `.gitignore` blocks `.env`, `config/profile.yaml`, `data/`, `reports/`, `state.enc`, and `.venv/`. |
| **Credential Storage** | Plaid tokens & state encryption keys live in the OS credential manager (`keyring`) locally, or CI secrets in headless environments. |
| **LLM Redaction** | `agents/redact.py` strips `account_id`, account numbers, and personal names before any prompt; supports `$100` rounding (`LLM_SHARE_DOLLARS=false`) or exact cents (`true`). |
| **Read-Only Guarantee** | Zero brokerage write endpoints; Gmail IMAP uses `readonly=True` and `BODY.PEEK[]` (never alters unread flags). |
| **Encrypted CI State** | Optional `state_crypto.py` uses authenticated Fernet encryption (`AES-128-CBC + HMAC-SHA256`) with path-traversal protection on unpack. |

---

## Documentation Map

- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — Full system architecture, 5 Mermaid diagrams, design invariants, and module map.
- **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** — Complete setup guide for `profile.yaml`, `asset_classes.yaml`, `.env`, CSV exports, Plaid, Gmail SMTP/IMAP, Windows weekly catch-up AutoRun, and optional encrypted GitHub Actions.
- **[docs/SAMPLE_REPORT.md](docs/SAMPLE_REPORT.md)** — Full synthetic example output showing every table and section.

---

## Testing

All **54 unit & integration tests** run strictly against isolated fixtures (`config/profile.example.yaml`) and clear notification env vars via `tests/conftest.py`:

```powershell
pytest -q
```
