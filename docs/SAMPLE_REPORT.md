[← Back to README](../README.md) · [System Architecture →](ARCHITECTURE.md)

# Sample Weekly Report (Synthetic Fixture Data)

Below is a realistic example of the concise Markdown report rendered by `agents/report_writer.py` (and emailed as responsive HTML via `alerts.py`) using **100% synthetic fixture portfolio data** (`$248,500` household, `60/25/15` target allocation).

---

# Portfolio Report — 2026-11-30

**Total:** $248,500.00  |  **Fee:** 0.042% (~$104/yr)  |  **Cash:** $2,000.00 (0.8%)
**Accounts:** Vanguard Roth IRA $51,500  |  Vanguard 401(k) $110,000  |  Fidelity Taxable $87,000

Your $248,500.00 portfolio is ultra-low-cost (0.042%) but US Stocks (71.4% vs 60.0%) and Bonds (8.1% vs 15.0%) breached your 5/25 bands. Priority: deploy $2,000.00 idle cash and rebalance tax-free inside your 401(k).

## Top Action Plan (Start Here)
- [ ] BUY $2,000.00 VXUS in Fidelity Taxable from idle cash ($0 tax; narrows International underweight).
- [ ] SWAP $12,000.00 in Vanguard 401(k): SELL VFIAX, BUY VBTLX ($0 tax; moves Bonds toward 15.0% target).
- [ ] SET Vanguard 401(k) Future Contribution Allocation & Auto-Rebalance to VFIAX 44%, VTIAX 24%, VBTLX 21%, VEXAX 11% ($0 tax).
- [ ] SELL 450 sh VXUS (average-cost estimate) in Fidelity Taxable to harvest -$3,500.00 (-10.8%), then BUY IXUS (clear of 30-day wash sales).

## 1. Allocation & Rebalancing
US Stocks (+11.4% drift) and Bonds (-6.9% drift) triggered your 5/25 bands. Deploying idle cash first and swapping inside your 401(k) fixes drift with $0 realized capital gains.

| Asset Class | Current | % | Target | Diff | Status |
|---|---:|---:|---:|---:|---|
| US Stocks | $177,440.00 | 71.4% | 60.0% | +11.4% | Overweight |
| Intl Stocks | $48,960.00 | 19.7% | 25.0% | -5.3% | Underweight |
| Bonds | $20,100.00 | 8.1% | 15.0% | -6.9% | Underweight |
| Cash | $2,000.00 | 0.8% | 0.0% | +0.8% | On Target |

### Exact Dollar Rebalance Trades
*Uses $2,000.00 idle cash first, avoiding taxable sales (math error: $+0.00).*

| ID | Priority | Account | Action | Security | Class | Amount | Tax |
|---|---|---|---|---|---|---:|---|
| T1 | 1. Idle Cash | Fidelity Taxable | **BUY** | VXUS | Intl Stocks | $2,000.00 | $0 tax (idle cash) |
| T2 | 2. Tax-Free Swap | Vanguard 401(k) | **SELL** | VFIAX | US Stocks | $12,000.00 | $0 tax (inside tax-advantaged account) |
| T2 | 2. Tax-Free Swap | Vanguard 401(k) | **BUY** | VBTLX | Bonds | $12,000.00 | $0 tax (inside tax-advantaged account) |

### 401(k) Target Fund Mix (Keeps Household at 60/25/15)
| Fund | Class | Current | % | Target % | Target $ | Change |
|---|---|---:|---:|---:|---:|---:|
| Vanguard 500 Index Admiral (VFIAX) | US Stocks | $75,000.00 | 68.2% | **44%** | $48,400.00 | -$26,600.00 |
| Vanguard Total Intl Stock (VTIAX) | Intl Stocks | $16,000.00 | 14.5% | **24%** | $26,400.00 | +$10,400.00 |
| Vanguard Total Bond Market (VBTLX) | Bonds | $19,000.00 | 17.3% | **21%** | $23,100.00 | +$4,100.00 |
| Vanguard Extended Market (VEXAX) | US Stocks | $0.00 | 0.0% | **11%** | $12,100.00 | +$12,100.00 |

*Set Future Contribution Allocation & 6–12 mo Automatic Rebalancing to the Target % above.*

## 2. Tax Strategy & Contributions
Asset location is tax-efficient with bonds concentrated inside your 401(k). VXUS shows an actionable tax-loss harvest opportunity with zero 30-day wash-sale buys across all accounts.

- **Asset Location:** Well-placed across Taxable, Roth IRA, and 401(k).

### Tax-Loss Harvesting (Fidelity Taxable)
| ID | Ticker | Lot | Value | Est. Loss | Substitute | Status |
|---|---|---|---:|---:|---|---|
| H1 | VXUS | avg (450 sh) | $29,000.00 | -$3,500.00 (-10.8%) | IXUS, SCHF | **ACTIONABLE** (average-cost estimate) |

### 2026 Contribution Pace
| Account | YTD | Plan | IRS Limit | Remaining |
|---|---:|---:|---:|---:|
| Vanguard Roth IRA | $7,500.00 | $7,500.00 | $7,500.00 | $0.00 |
| Vanguard 401(k) | $24,500.00 | $24,500.00 | $24,500.00 | $0.00 |
| Fidelity Taxable | $12,000.00 | $12,000.00 | No limit | $0.00 |

## 3. Single Stocks, Costs & Overlap
- Portfolio fees, cash level, and concentration all pass IPS rules.

**Verification:** APPROVED (48 numbers checked; unmatched: none)

*Disclaimer: Informational only — **not financial, tax, or investment advice**. Verify balances, tax lots, wash-sale windows, and IRS limits before trading.*
