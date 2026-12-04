# Investment Advisor Agent

A local-first, **strictly read-only** personal investment analytics and multi-agent advisory system built for passive-core (Boglehead) portfolios across **Taxable Brokerage**, **Roth IRA**, and **401(k)** accounts.

All financial math — asset allocation, 5/25 drift bands, FIFO tax-lot reconstruction, tax-aware rebalancing, 401(k) household balancing, lot-level tax-loss harvesting (TLH), cross-account 30-day wash-sale detection, fee/overlap auditing, and IRS contribution limits — runs **deterministically in Python**. LLM agents only interpret the deterministic bundle, research individual stocks/non-index funds, verify Investment Policy Statement (IPS) compliance, and produce a concise mobile-friendly report.

> **Disclaimer:** This project is strictly read-only, contains zero trade-execution code, and is for educational and informational purposes only. It is **not financial, tax, or investment advice**. Always verify balances, tax lots, wash-sale windows, and IRS rules before trading.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources["Read-Only Inputs"]
        CSV["Fidelity / Vanguard CSVs"]
        Plaid["Plaid Investments API"]
        Gmail["Gmail IMAP (Read-Only)<br/>Order Confirmations"]
        Mkt["yfinance + SEC EDGAR"]
    end

    subgraph Core["Local Deterministic Engine (Python + SQLite)"]
        Store[("SQLite Store<br/>+ OS Keyring")]
        Analytics["FIFO Tax Lots · Pending Overlay<br/>5/25 Allocation · 4-Step Rebalance<br/>401(k) Balancer · TLH & Wash-Sales"]
    end

    subgraph AI["Privacy-Redacted Multi-Agent Layer"]
        Redact["Privacy Firewall<br/>(Strip IDs / Numbers / Names)"]
        Panel["Advisor + Parallel Stock Researcher<br/>+ Deterministic Regex & LLM Critic"]
    end

    subgraph Outputs["Reports & Automation"]
        Report["Concise Markdown & Mobile HTML Email<br/>(reports/latest.md)"]
        Auto["Self-Healing Weekly AutoRun<br/>(Windows Task / Optional CI)"]
    end

    CSV --> Store
    Plaid --> Store
    Gmail --> Store
    Store --> Analytics
    Analytics --> Redact
    Redact --> Panel
    Mkt --> Panel
    Analytics --> Report
    Panel --> Report
    Auto -.schedules.-> Store
    Auto -.schedules.-> Report
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for detailed sequence diagrams, the 4-step rebalancing waterfall, the pending-trades reconciliation state machine, and the full module map.

---

## Key Features

- **Zero-Hallucination Deterministic Math:**
  - Target-date fund decomposition and **5/25 rebalancing bands**.
  - **4-Step Tax-Aware Rebalancing:** deploys existing idle cash (`>= $25`) first → planned new contributions → `$0`-tax swaps inside 401(k)/Roth IRA → taxable sells only as a last resort. Prefers broad total-market index funds and state-tax-exempt short Treasuries (`SGOV`) for taxable buys.
  - **401(k) Household Target Fund Mix:** treats the 401(k) as the household balancer, computing whole-percentage fund elections (summing to 100%) to set once and auto-rebalance.
  - **FIFO Tax-Lot Reconstruction & TLH Scanner:** reconstructs lot-level short/long-term basis from 730-day transaction history, proposes non-substantially-identical substitutes (different `index_family`), and flags cross-account ±30-day wash-sale windows across Taxable, Roth IRA, and 401(k).
  - **Core Cash Synthesis:** automatically detects brokerage settlement cash (`SPAXX`/`CASH`) omitted from Plaid `holdings[]` by reconciling against `account.balances.current`.
  - **Pending-Trades Ledger + Read-Only Broker Email Scanner:** tracks recently placed brokerage orders (via CLI action IDs `T1`/`H1` or read-only Gmail IMAP scanning of Fidelity/Vanguard confirmations) so placed orders are reflected pro-forma and auto-clear once settled.
  - **IRS Contribution & Funding-Method Awareness:** tracks annual limits, employer match, and MAGI Roth IRA phase-outs while supporting `direct`, `backdoor_roth`, and `mega_backdoor_roth` funding methods.
- **Privacy-First Multi-Agent Advisory:**
  - `agents/redact.py` strips account IDs, masked account numbers, and personal names before any LLM prompt.
  - Optional `$100` rounding (`LLM_SHARE_DOLLARS=false`) or exact transaction cents (`LLM_SHARE_DOLLARS=true`).
  - **Deterministic Regex + LLM Critic** checks every `$` and `%` figure in the LLM output against the computed bundle before approving the report.
- **$0 Default Operating Cost:**
  - Supports **Antigravity CLI (`agy_cli`)** via Google AI Pro login, **Google AI Studio free-tier API (`gemini_api`)**, or **zero-LLM mode (`--no-llm`)**.
  - Free market data (`yfinance` + SEC EDGAR), free Gmail SMTP / `ntfy.sh` delivery, and local SQLite caching.

---

## Security & Privacy Guarantees

- **Strict `.gitignore` Isolation:** `.env`, `config/profile.yaml`, `data/`, `reports/`, `state.enc`, and `.venv/` are excluded from version control so personal financial data and credentials are never committed.
- **OS Keyring Storage:** Plaid access tokens and encryption keys are stored in the OS credential manager (`keyring`) locally, or passed via environment variables in headless CI.
- **Read-Only Access Only:** No brokerage order placement, transfer, or write APIs exist anywhere in the codebase. Gmail IMAP scanning uses `readonly=True` and `BODY.PEEK[]` so unread/read flags are never modified.
- **Optional Encrypted CI State:** `state_crypto.py` supports Fernet-authenticated encryption (`invest-agent state pack` / `unpack`) if you ever deploy to a private cloud runner.

---

## Repository Layout

```text
investment-agent/
├── config/
│   ├── asset_classes.yaml      # Ticker classifications, ERs, TLH groups & CIT patterns
│   ├── profile.example.yaml    # Template personal profile (copy to profile.yaml)
│   └── tax_limits.yaml         # IRS contribution limits & Roth MAGI phase-outs
├── docs/
│   └── ARCHITECTURE.md         # Full system architecture & Mermaid diagrams
├── scripts/
│   ├── register_tasks.ps1      # Windows Task Scheduler weekly catch-up setup
│   └── setup_github_actions.ps1# Optional private GitHub Actions bootstrap
├── src/invest_agent/
│   ├── ingest/                 # CSV importer, Plaid provider, Gmail IMAP scanner
│   ├── analytics/              # Lots, pending overlay, allocation, rebalance, TLH, 401k mix
│   ├── agents/                 # Redaction, LLM clients, Advisor, Researcher, Critic, Writer
│   ├── market/                 # Cached yfinance quotes & SEC EDGAR filings
│   ├── actions.py              # Stable action ID catalog (T1..Tn, H1..Hm)
│   ├── alerts.py               # Mobile HTML email (SMTP), ntfy.sh & Windows toast
│   ├── autorun.py              # Self-healing weekly/daily scheduler with lockfile
│   ├── cli.py                  # Typer CLI entrypoint
│   ├── state_crypto.py         # Fernet-encrypted state pack/unpack
│   └── store.py                # SQLite persistence
├── tests/                      # 54 unit & integration tests (isolated fixtures)
├── .env.example                # Environment variable template
└── pyproject.toml
```

---

## Quickstart

### 1. Install
Requires **Python 3.11+**.

```powershell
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

Edit `config/profile.yaml` with your target allocation, tax bracket, accounts, 401(k) fund menu/split, and IPS rules. Edit `.env` with your preferred LLM backend (`agy_cli`, `gemini_api`, or `none`) and optional Gmail SMTP settings (using a 16-character Google App Password).

### 3. Ingest Portfolio Data
**Option A — Free Local CSV Exports (Primary, \$0):**
```powershell
# Auto-import newest Fidelity & Vanguard CSVs from Downloads (archives to data/imported/)
invest-agent inbox

# Or import a specific file explicitly
invest-agent import-csv path\to\Portfolio_Positions.csv --account fidelity-taxable
```

**Option B — Optional Plaid Read-Only Sync:**
```powershell
# Set PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV in .env
invest-agent link plaid
invest-agent sync
```

### 4. Run Analytics & Reports
```powershell
# Deterministic JSON analytics only ($0, zero LLM calls)
invest-agent analyze

# Full deterministic Markdown report ($0, zero LLM calls)
invest-agent report --no-llm

# Full multi-agent AI report (Advisor + Stock Research + Critic) -> reports/latest.md
invest-agent report

# Sync Plaid + scan recent broker confirmation emails + generate & email report
invest-agent sync
invest-agent scan-emails --days 7
invest-agent report
```

---

## CLI Reference

| Command | Description |
|---|---|
| `invest-agent inbox` | Auto-import Fidelity & Vanguard CSVs from `INBOX_DIR` (`~/Downloads`). |
| `invest-agent import-csv <path>` | Import a single positions, tax-lots, or history CSV. |
| `invest-agent link plaid` | Launch local Plaid Link page to store read-only tokens in OS keyring. |
| `invest-agent sync [--refresh]` | Sync CSV inbox and linked Plaid accounts (730-day tx window + FIFO lots). |
| `invest-agent scan-emails [--days 7]` | Read-only Gmail IMAP scan for Fidelity/Vanguard trade confirmations. |
| `invest-agent pending add <IDs...>` | Record proposed actions (`T1`, `H1`) as pending until broker settlement. |
| `invest-agent pending add-manual ...` | Record a manual placed trade (`--account`, `--side`, `--ticker`, `--dollars`/`--shares`). |
| `invest-agent pending list\|remove\|clear` | Inspect or cancel active pending trades. |
| `invest-agent analyze` | Output the full deterministic `AnalysisBundle` JSON (0 LLM calls). |
| `invest-agent report [--no-llm] [--sync]` | Generate `reports/YYYY-MM-DD.md` & `reports/latest.md` and dispatch notifications. |
| `invest-agent research <TICKER>` | Run Bull/Bear/Judge research on one ticker using `yfinance` + SEC EDGAR. |
| `invest-agent alerts` | Run zero-LLM threshold alerts (drift bands, TLH, watchlist moves, contribution flags). |
| `invest-agent autorun` | Self-healing scheduled entrypoint (lockfile + catch-up state). |
| `invest-agent state pack\|unpack` | Fernet-encrypt/decrypt local state archive for private CI runners. |

---

## Weekly Automation (Windows Catch-Up)

If your PC isn't on at a fixed hour, register the self-healing weekly task:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_tasks.ps1
```

Set `DAILY_DIGEST_ENABLED=false` in `.env` for weekly-only reports. `InvestAgent-AutoRun` triggers at logon (+2 min), on wake (+2 min), and at 08:30 daily: if a weekly report is due, it syncs Plaid, scans Gmail for unsettled broker confirmations, generates the full AI report, and emails it; otherwise it exits immediately in under a second. Logs are written to `data/autorun.log`.

---

## Testing

All tests run against isolated fixture data (`config/profile.example.yaml`) and never read your personal `config/profile.yaml` or send live notifications:

```powershell
pytest -q
```
