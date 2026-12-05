[← Back to README](../README.md)

# System Architecture

This document explains the internal architecture, privacy boundaries, deterministic calculation invariants, and multi-agent verification pipeline of **Investment Advisor Agent**.

## Contents
1. [End-to-End System Architecture](#1-end-to-end-system-architecture)
2. [Privacy Redaction & Anti-Hallucination Sequence](#2-privacy-redaction--anti-hallucination-sequence)
3. [4-Step Tax-Aware Rebalancing Waterfall](#3-4-step-tax-aware-rebalancing-waterfall)
4. [Pending-Trades Lifecycle & Auto-Reconciliation](#4-pending-trades-lifecycle--auto-reconciliation)
5. [Self-Healing Weekly AutoRun Flow](#5-self-healing-weekly-autorun-flow)
6. [Key Design Invariants](#6-key-design-invariants)
7. [Module Reference Map](#7-module-reference-map)

---

## 1. End-to-End System Architecture

```mermaid
flowchart TB
    classDef ingest fill:#eef6ff,stroke:#2563eb,color:#0f172a,stroke-width:1.5px
    classDef store fill:#f0fdf4,stroke:#16a34a,color:#0f172a,stroke-width:1.5px
    classDef math fill:#ecfdf5,stroke:#059669,color:#0f172a,stroke-width:1.5px
    classDef shield fill:#fef3c7,stroke:#d97706,color:#0f172a,stroke-width:1.5px
    classDef ai fill:#f5f3ff,stroke:#7c3aed,color:#0f172a,stroke-width:1.5px
    classDef out fill:#f1f5f9,stroke:#475569,color:#0f172a,stroke-width:1.5px

    subgraph Ingest["1. Strictly Read-Only Data Ingest"]
        CSV["Brokerage CSVs<br/>(Fidelity Positions/Lots/History,<br/>Vanguard OfxDownload)"]:::ingest
        Plaid["Plaid Investments API<br/>(Holdings, Core Cash Synthesis,<br/>730-Day Transactions)"]:::ingest
        IMAP["Gmail IMAP Scanner (Read-Only)<br/>(Fidelity & Vanguard Order Alerts)"]:::ingest
        Market["Free Market Context<br/>(yfinance Quotes/Fundamentals<br/>+ SEC EDGAR Filings)"]:::ingest
    end

    subgraph Storage["2. Local Storage & Secret Isolation"]
        DB[("SQLite Portfolio Store<br/>snapshots · transactions · pending_trades<br/>contribution_log · seen_broker_emails<br/>llm_cache · price_cache · alert_state")]:::store
        Keyring["OS Keyring / Env Vars<br/>(Plaid Access Tokens,<br/>State Encryption Key)"]:::store
        Cfg["YAML Config<br/>profile.yaml · asset_classes.yaml<br/>tax_limits.yaml"]:::store
    end

    subgraph Analytics["3. Deterministic Analytics Engine (Zero LLM)"]
        Lots["FIFO Tax-Lot Reconstructor<br/>(730-Day History -> Short/Long Lots)"]:::math
        Pending["Pending-Trades Overlay<br/>(Auto-Reconcile + Pro-Forma Snapshot)"]:::math
        Alloc["Allocation & 5/25 Bands<br/>(Target-Date Decomposition)"]:::math
        Rebal["4-Step Tax-Aware Rebalancer<br/>(Idle Cash -> New Cash -> Swaps -> Taxable)"]:::math
        K401["401(k) Household Balancer<br/>(Whole-% Fund Target Mix)"]:::math
        Tax["Lot-Level TLH + ±30d Wash-Sale Guard<br/>+ Asset Location + IRS Contributions"]:::math
        Costs["Weighted ER, Cash Drag,<br/>Fund Overlap & Single-Stock IPS Audit"]:::math
    end

    subgraph Firewall["4. Privacy Boundary"]
        Redact["redact.py<br/>Strip account_id, Numbers & Names<br/>Optional $100 Rounding"]:::shield
    end

    subgraph Agents["5. Multi-Agent Advisory & Verification"]
        Advisor["Portfolio & Tax Advisor<br/>(1 Strong-Model Call)"]:::ai
        Research["Parallel Stock Researcher<br/>(Bull / Bear / Judge per Non-Index Ticker)"]:::ai
        Critic["Compliance & Number Critic<br/>(Deterministic Regex + LLM Audit)"]:::ai
    end

    subgraph Output["6. Report Assembly & Delivery"]
        Writer["Deterministic Report Writer<br/>(reports/YYYY-MM-DD.md & latest.md)"]:::out
        Catalog["Stable Action Catalog<br/>(reports/latest_actions.json)"]:::out
        Notify["Delivery Channels<br/>(Mobile HTML Email · ntfy.sh · Toast)"]:::out
        Auto["Self-Healing AutoRun<br/>(Windows Task / Optional Encrypted CI)"]:::out
    end

    CSV --> DB
    Plaid --> DB
    Keyring --> Plaid
    IMAP --> DB
    DB --> Lots
    Cfg --> Analytics
    Lots --> Pending
    Pending --> Alloc
    Alloc --> Rebal
    Rebal --> K401
    Pending --> Tax
    Pending --> Costs

    Analytics --> Redact
    Market --> Research
    Redact --> Advisor
    Redact --> Critic
    Advisor --> Critic
    Research --> Critic

    Analytics --> Writer
    Analytics --> Catalog
    Advisor --> Writer
    Research --> Writer
    Critic --> Writer
    Writer --> Notify
    Auto -.triggers.-> Plaid
    Auto -.triggers.-> IMAP
    Auto -.triggers.-> Writer
```

---

## 2. Privacy Redaction & Anti-Hallucination Sequence

Every run separates **numerical computation** (Python) from **narrative synthesis** (LLMs), placing a privacy scrubber on ingress and a deterministic regex verifier on egress.

```mermaid
sequenceDiagram
    autonumber
    participant Store as SQLite Store
    participant Engine as Deterministic Engine
    participant Redact as Privacy Firewall (redact.py)
    participant LLM as LLM Client (Cached + Budgeted)
    participant Critic as Critic (Regex + LLM)
    participant Writer as Report Writer

    Store->>Engine: Raw Snapshot + Active Pending Trades + Profile
    Engine->>Engine: Reconstruct FIFO Lots -> Apply Pending Overlay -> Compute Bundle
    Engine->>Redact: AnalysisBundle (exact local figures)
    Redact->>Redact: Strip account_id, account numbers & personal labels<br/>Map accounts to Taxable / Roth IRA / 401k<br/>Round dollars to $100 if LLM_SHARE_DOLLARS=false
    par Parallel Advisory Calls (max_calls_per_run=6)
        Redact->>LLM: Advisor Prompt (Strong Model)
        Redact->>LLM: Non-Index Research Prompts (Cheap Model, capped)
    end
    LLM-->>Critic: Structured JSON (AdvisorOutput + ResearchNotes)
    Engine->>Critic: Exact AnalysisBundle + IRS Tax Limits
    Critic->>Critic: Regex-extract every $ and % token in LLM prose<br/>Verify each token against deterministic bundle (±$1 exact / ±$50 rounded)
    Critic->>LLM: Compliance & IPS Verification Call
    LLM-->>Critic: CriticReport (APPROVED / FLAGGED)
    Engine->>Writer: Exact Deterministic Tables (Allocation, Trades, 401k Mix, TLH)
    Critic->>Writer: Verified Prose + Audit Badge
    Writer-->>Store: Write reports/YYYY-MM-DD.md, latest.md & latest_actions.json
```

---

## 3. 4-Step Tax-Aware Rebalancing Waterfall

```mermaid
flowchart TD
    classDef step fill:#eef6ff,stroke:#2563eb,color:#0f172a,stroke-width:1.5px
    classDef check fill:#fef3c7,stroke:#d97706,color:#0f172a,stroke-width:1.5px
    classDef warn fill:#fef2f2,stroke:#dc2626,color:#0f172a,stroke-width:1.5px
    classDef done fill:#ecfdf5,stroke:#059669,color:#0f172a,stroke-width:1.5px

    Start(["Household Allocation & 5/25 Drift Check"]):::done --> Step0

    Step0["Step 0: Deploy Idle Cash (>= $25 / account)<br/>• Taxable buys prefer total-market funds (VTI/FZROX, VXUS/FZILX) & SGOV<br/>• Avoids narrow growth ETFs (e.g., QQQM) & single stocks on buys"]:::step
    Step0 --> Step1["Step 1: Direct Planned New Contributions<br/>• Fills largest underweight target deficits first<br/>• $0 realized tax impact"]:::step
    Step1 --> Band{"Any Asset Class<br/>Outside 5/25 Band?"}:::check

    Band -- "No" --> Done(["Emit RebalancePlan<br/>Reconciliation Error == $0.00"]):::done
    Band -- "Yes" --> Step2["Step 2: Tax-Advantaged Swaps ($0 Tax)<br/>• Priority: 401(k) first, then Roth IRA<br/>• Paired SELL -> BUY legs of identical dollar amount"]:::step
    Step2 --> Drift{"Remaining Drift<br/>> $100?"}:::check

    Drift -- "No" --> Done
    Drift -- "Yes" --> Step3["Step 3: Taxable Sale (Last Resort Only)<br/>• Estimates LTCG / STCG tax from cost basis<br/>• Prints tax warning inline in trade table"]:::warn
    Step3 --> Done
```

---

## 4. Pending-Trades Lifecycle & Auto-Reconciliation

Brokerage aggregators only reflect **settled** positions (T+1 / T+2). The Pending-Trades Ledger bridges the gap between order placement and settlement so reports never re-propose trades you already placed.

```mermaid
stateDiagram-v2
    [*] --> Captured : Gmail IMAP confirmation or CLI pending add
    Captured --> Pending : Record raw baseline_shares & baseline_value

    state Pending {
        [*] --> ProFormaOverlay : apply_pending() on snapshot deep copy
        ProFormaOverlay --> AdjustLots : Deduct sold lots (date or FIFO) / add bought positions
        AdjustLots --> SyntheticTx : Append synthetic buy tx for 30-day wash-sale checks
    }

    Pending --> Settled : Plaid sync matches tx, >=90% share delta, or >=50% dollar delta (>=5% leg)
    Pending --> Expired : Not detected in sync after 7 days
    Pending --> Cancelled : User runs pending remove or pending clear

    Settled --> ContributionLog : Persist to contribution_log if is_contribution=true
    ContributionLog --> [*]
    Expired --> [*]
    Cancelled --> [*]
```

---

## 5. Self-Healing Weekly AutoRun Flow

Designed for personal PCs that are **not powered on at a fixed schedule** — triggers on logon (+2m), wake (+2m), and daily 08:30, doing zero work until a weekly report is actually due.

```mermaid
flowchart TD
    classDef trig fill:#eef6ff,stroke:#2563eb,color:#0f172a,stroke-width:1.5px
    classDef check fill:#fef3c7,stroke:#d97706,color:#0f172a,stroke-width:1.5px
    classDef work fill:#ecfdf5,stroke:#059669,color:#0f172a,stroke-width:1.5px
    classDef noop fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-width:1.5px

    Trigger(["Task Scheduler Trigger<br/>(Logon +2m / Wake +2m / 08:30)"]):::trig --> Lock{"Acquire Lockfile<br/>(data/autorun.lock)?"}:::check
    Lock -- "Active lock < 1h" --> ExitNoop(["Exit 0 (No-Op)"]):::noop
    Lock -- "Acquired" --> Due{"Report Due?<br/>(>= 7 days elapsed, OR<br/>target weekday & >= 4 days)"}:::check

    Due -- "No (and daily digest off)" --> ReleaseNoop(["Release Lock & Exit 0"]):::noop
    Due -- "Yes" --> Sync["1. Sync Plaid + CSV Inbox"]:::work
    Sync --> Scan["2. Read-Only Gmail Broker Email Scan"]:::work
    Scan --> Gen["3. Generate Full AI Report + Critic Check"]:::work
    Gen --> Mail["4. Send Mobile HTML Email via SMTP"]:::work
    Mail --> Save["5. Record REPORT_KEY Timestamp & Release Lock"]:::work
```

---

## 6. Key Design Invariants

> [!NOTE]
> These invariants are enforced by unit tests in `tests/` and prevent subtle financial-calculation bugs:

1. **FIFO Lot Reconstruction Precedes Pending Overlay (`analytics/bundle.py`):**
   `reconstruct_tax_lots_from_transactions()` always runs on a deep copy of the *settled* snapshot *before* `apply_pending()` adjusts shares. Reversing that order would make FIFO reconstruction see reduced shares without a corresponding settled sell transaction and drop back to average-cost basis.
2. **Core Cash Synthesis Guard (`ingest/plaid_provider.py`):**
   Some brokerage Plaid feeds include core money-market cash (`SPAXX`) in `account.balances.current` while omitting it from `holdings[]`. Residual cash is synthesized *only* when `sum(holdings) > 0`, no cash holding already exists, and `balances.current - sum(holdings) >= $1.00` — preventing an empty-holdings API glitch from fabricating fake cash.
3. **Wash-Sale-Safe Taxable Buy Selection (`analytics/rebalance.py`):**
   When selecting tickers for `BUY` orders in taxable accounts, `_pick_ticker_for_account(..., for_buy=True)` strictly selects broad total-market holdings (`tlh_group == "us_total"` / `"intl_total"`, or defaults `VTI`/`VXUS`) and `SGOV` for bonds — never buying narrow growth ETFs (like `QQQM`) or single stocks that could extend wash-sale windows or increase overlap.
4. **401(k) Household Balancing Without Double-Counting (`analytics/k401_mix.py`):**
   Idle-cash buys outside the 401(k) are folded into post-trade external asset-class totals without inflating `household_total` (since idle cash is already included in `total_portfolio_value`), whereas `new_contribution` buys add to both `household_total` and the target account balance.
5. **Email Confirmation Timestamping (`ingest/email_pending.py`):**
   Pending legs parsed from Fidelity/Vanguard confirmation emails store `placed_at = email_dt` (not `now`), so if Plaid has already settled a 2-day-old order, `reconcile_pending()` settles it immediately on the next pass without double-counting.

---

## 7. Module Reference Map

| Layer | Files | Responsibility |
|---|---|---|
| **Ingest** | `ingest/csv_import.py`, `ingest/plaid_provider.py`, `ingest/plaid_link_server.py`, `ingest/email_pending.py` | Fidelity/Vanguard CSV parser & inbox archiver, Plaid holdings/transactions sync + core-cash synthesis, read-only Gmail IMAP order scanner. |
| **Storage & Security** | `store.py`, `secrets.py`, `state_crypto.py`, `models.py` | SQLite persistence, env-var + OS keyring secret lookup, Fernet-encrypted state archive, Pydantic v2 models. |
| **Analytics** | `analytics/lots.py`, `analytics/pending.py`, `analytics/allocation.py`, `analytics/rebalance.py`, `analytics/k401_mix.py`, `analytics/tlh.py`, `analytics/asset_location.py`, `analytics/costs.py`, `analytics/contributions.py`, `analytics/bundle.py` | Complete zero-LLM financial calculation engine. |
| **Market Data** | `market/prices.py`, `market/news.py` | SQLite-cached daily `yfinance` quotes/fundamentals and free SEC EDGAR filing summaries. |
| **Agents & Privacy** | `agents/redact.py`, `agents/llm.py`, `agents/advisor.py`, `agents/researcher.py`, `agents/critic.py`, `agents/report_writer.py` | PII redaction, cached/budgeted LLM backends (`agy_cli`, `gemini_cli`, `gemini_api`, `none`), Advisor, parallel Researcher, regex+LLM Critic, concise Markdown report renderer. |
| **Delivery & CLI** | `orchestrator.py`, `actions.py`, `alerts.py`, `digest.py`, `autorun.py`, `cli.py` | Pipeline orchestration, `T#`/`H#` action catalog, responsive HTML email/ntfy/toast alerts, catch-up scheduler, Typer CLI. |
