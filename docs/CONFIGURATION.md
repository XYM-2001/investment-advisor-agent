[← Back to README](../README.md) · [System Architecture →](ARCHITECTURE.md)

# Configuration & Deployment Guide

Everything personal lives in gitignored local files (`.env`, `config/profile.yaml`, `data/portfolio.db`) and your OS credential manager (`keyring`).

---

## 1. Profile Configuration (`config/profile.yaml`)

Copy the template first:
```powershell
Copy-Item config\profile.example.yaml config\profile.yaml
```

### Key Fields Explained

```yaml
birth_year: 1992              # Used to check age-50 IRS catch-up eligibility
retirement_year: 2057
filing_status: single         # single | married_filing_jointly | married_filing_separately | head_of_household
federal_marginal_bracket: 0.24
magi_estimate: 140000         # Used for direct Roth IRA MAGI phase-out checks
state: CA
risk_tolerance: moderate      # conservative | moderate | aggressive

# Household target weights (must sum to 1.0)
target_allocation:
  us_stock: 0.60
  intl_stock: 0.25
  bonds: 0.15

# 5/25 rebalancing bands (trigger if |abs drift| >= 5% OR |rel drift| >= 25% of target)
rebalance_bands:
  absolute_pct: 5.0
  relative_pct: 25.0

accounts:
  fidelity-taxable:           # CSV key OR exact Plaid account_id
    label: "Taxable"
    institution: "fidelity"
    account_type: "taxable"   # taxable | roth_ira | 401k
    account_number_match: "Z12345678"
    annual_contribution_plan: 0   # Set > 0 only if you want planned future deposits in rebalance
    ytd_contributions: 0

  vanguard-roth:
    label: "Roth IRA"
    institution: "vanguard"
    account_type: "roth_ira"
    funding_method: "direct"  # direct | backdoor_roth | mega_backdoor_roth
    annual_contribution_plan: 7500
    ytd_contributions: 0

  vanguard-401k:
    label: "401k"
    institution: "vanguard"
    account_type: "401k"
    annual_contribution_plan: 24500
    ytd_contributions: 0
    employer_match_annual_target: 6000
    employer_match_ytd: 0
    fund_menu: [VFIAX, VEXAX, VTIAX, VBTLX]
    # Controls how the 401(k) Target Fund Mix splits each asset class across plan funds
    fund_split:
      us_stock: {VFIAX: 0.80, VEXAX: 0.20}
      intl_stock: {VTIAX: 1.0}
      bonds: {VBTLX: 1.0}

tlh:
  min_loss_dollars: 1000.0
  min_loss_pct: 5.0

watchlist: []

ips_rules:
  - "No single stock > 5% of total household portfolio"
  - "No leveraged or inverse ETFs"
  - "Keep weighted portfolio expense ratio <= 0.15%"
  - "Rebalance via new contributions first, then tax-advantaged trades; avoid taxable sells unless necessary"
```

> [!TIP]
> **Backdoor & Mega Backdoor Roth:** If your Roth IRA is funded via Backdoor Roth or 401(k) Mega Backdoor Roth rollovers, set `funding_method: "mega_backdoor_roth"` (or `"backdoor_roth"`) so `contributions.py` does not emit a false direct-contribution MAGI phase-out warning.

---

## 2. Custom Funds & 401(k) CITs (`config/asset_classes.yaml`)

- Add any custom ticker under `tickers:` with `mix`, `expense_ratio`, `is_broad_index`, `tlh_group`, and `index_family`.
- **Wash-Sale Substitute Rule:** TLH substitutes are chosen automatically from tickers that share the same `tlh_group` **and** have a *different* `index_family` (for example, `VTI` in `crsp_us_total` pairs with `ITOT` in `sp_total_market`, never `VTSAX` in `crsp_us_total`).
- **Institutional 401(k) Trusts (No Public Ticker):** Add a `name_patterns:` substring rule so Plaid CIT descriptions map deterministically to your plan's fund code and expense ratio.

---

## 3. Environment Variables (`.env`)

Copy `.env.example` to `.env` and configure only what you use:

| Variable | Default | Purpose |
|---|---|---|
| `LLM_BACKEND` | `agy_cli` | `agy_cli` (Google AI Pro, $0), `gemini_api` (AI Studio free tier), `gemini_cli`, or `none`. |
| `STRONG_MODEL` | `gemini-4-neon-high` | Model used for the main Portfolio & Tax Advisor call. |
| `CHEAP_MODEL` | `gemini-4-neon-medium` | Model used for parallel single-stock research and Critic verification. |
| `LLM_SHARE_DOLLARS` | `false` | `false` rounds dollars sent to LLMs to `$100`; `true` sends exact cents so prose matches trade tables to the penny (account IDs/names are always redacted). |
| `LLM_MAX_CALLS_PER_RUN` | `6` | Hard per-run cap on LLM API calls (SQLite cache hits don't consume budget). |
| `RESEARCH_MAX_TICKERS` | `3` | Maximum non-index / watchlist tickers researched per report run. |
| `WEEKLY_REPORT_WEEKDAY` | `6` | Target weekly report day (`0`=Mon … `6`=Sun). |
| `DAILY_DIGEST_ENABLED` | `false` | Set `false` for weekly full AI reports only; `true` enables zero-LLM Mon–Sat digests. |
| `GEMINI_API_KEY` | *(empty)* | Only required when `LLM_BACKEND=gemini_api`. |
| `SMTP_HOST` / `SMTP_PORT` | `smtp.gmail.com` / `587` | Gmail STARTTLS settings for formatted HTML email reports. |
| `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_TO` | *(empty)* | Gmail address and 16-character Google App Password (spaces stripped automatically). |
| `IMAP_SCAN_BROKER_EMAILS` | `true` | Enables read-only Gmail IMAP scan (`imap.gmail.com:993`) for Fidelity/Vanguard order confirmations. |
| `PLAID_CLIENT_ID` / `PLAID_SECRET` / `PLAID_ENV` | *(empty)* / `sandbox` | Optional Plaid Investments API credentials (`sandbox` or `production`). |

---

## 4. Exporting Free Brokerage CSVs

If you prefer **zero third-party aggregators**, CSV import is a first-class workflow:

1. **Fidelity Positions:** *Accounts & Trade → Portfolio → Positions → Download* (`Portfolio_Positions_*.csv`).
2. **Fidelity Tax Lots (Optional):** Switch Positions view to *Tax Lots / Unrealized Gain & Loss* → export CSV and pass `--lots` to `import-csv`.
3. **Fidelity Activity (30-Day Wash-Sale & FIFO Lots):** *Activity & Orders → History → Download* (`Accounts_History.csv`).
4. **Vanguard (Roth IRA & 401k):** *My Accounts → Balances & Holdings → Download center* → CSV (`OfxDownload.csv`).

Drop exported CSVs into `Downloads` and run:
```powershell
invest-agent inbox
```

---

## 5. Automated Weekly Scheduling

### Option A — Local Windows Catch-Up Task (Recommended for `agy_cli`)
Runs once per week automatically as soon as your PC is turned on (even if your PC was powered off on Sunday):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_tasks.ps1
```
- Triggers on logon (+2 min), wake (+2 min), and daily at 08:30.
- Exits in `< 1s` doing nothing when a report is not yet due (`data/autorun.lock` + SQLite state prevent duplicate emails).
- Logs every run to `data/autorun.log`.

### Option B — Antigravity Remote Agents (Cloud AGY, Recommended for Always-On / Mobile)
Included with Google AI Pro/Ultra personal accounts ($0 extra cost) and accessible from your phone at [antigravity.google.com](https://antigravity.google.com):
1. This repository includes `.agents/environment.json` (auto-installs `invest-agent[plaid]`) and `.agents/skills/weekly-portfolio-report/SKILL.md` (teaches the Remote Agent to run deterministic analytics, polish `reports/latest.md` using its own frontier model, and email via `invest-agent send-report`).
2. Create a **Remote Project** in Antigravity, attach your repository, and upload `config/profile.yaml` under **Project Settings → Resources → Upload files** (mounts persistently at `/home/antigravity/upload/profile.yaml`).
3. Run `scripts\copy_remote_env.ps1` locally to copy your `KEY=VALUE` environment variables (including Plaid tokens) to your clipboard without echoing secrets, and paste (`Ctrl+V`) into **Project Settings → Environment → Environment variables**.
4. Open a chat in the Remote Project and use `/automation` to schedule weekly runs (e.g., Sundays 8:30 AM `America/Los_Angeles`).

### Option C — Optional Private Cloud Runner (GitHub Actions)
A workflow template is included at `.github/workflows/weekly-report.yml` along with `scripts/setup_github_actions.ps1`:
- Stores `data/portfolio.db`, `config/profile.yaml`, and latest reports inside a **Fernet-encrypted `state.enc` archive** on a separate orphan `state` branch in a **private** repository.
- Uses `LLM_BACKEND=gemini_api` with `GEMINI_API_KEY` (automatically falls back to `--no-llm` deterministic tables if no API key is provided).
- Never deploy personal secrets or state to a public repository.
