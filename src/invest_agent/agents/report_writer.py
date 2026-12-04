"""Deterministic markdown report assembler (zero LLM calls), optimized for clarity & mobile email."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from invest_agent.actions import action_id_map
from invest_agent.models import (
    AdvisorOutput,
    AnalysisBundle,
    CriticReport,
    ResearchNote,
)

DISCLAIMER = (
    "*Disclaimer: Informational only — **not financial, tax, or investment advice**. "
    "Verify balances, tax lots, wash-sale windows, and IRS limits before trading.*"
)

ASSET_CLASS_NAMES: dict[str, str] = {
    "us_stock": "US Stocks",
    "intl_stock": "Intl Stocks",
    "bonds": "Bonds",
    "reit": "REITs",
    "cash": "Cash",
    "unclassified": "Unclassified",
}

TICKER_LABELS: dict[str, str] = {
    "M219": "Instl 500 Index Trust (M219)",
    "8561": "Developed Mkts Idx Trust (8561)",
    "7555": "Inst Tot Bd Mkt Ix Tr (7555)",
    "7553": "Instl Ext Market Idx Tr (7553)",
    "VEMRX": "Em Mkts Stk Inx Inst Plus (VEMRX)",
}

STEP_LABELS: dict[str, str] = {
    "idle_cash": "1. Idle Cash",
    "new_contribution": "1. New Cash",
    "tax_advantaged_swap": "2. Tax-Free Swap",
    "taxable_sell_last_resort": "3. Taxable Sale",
}

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _pretty_account(account_type: str, fallback: str = "") -> str:
    return {
        "taxable": "Fidelity Taxable",
        "roth_ira": "Vanguard Roth IRA",
        "401k": "Vanguard 401(k)",
    }.get(account_type, fallback or account_type)


def _pretty_ticker(ticker: str) -> str:
    return TICKER_LABELS.get(ticker, ticker)


def _pretty_class(asset_class: str) -> str:
    return ASSET_CLASS_NAMES.get(asset_class, asset_class)


def _format_wash_sale_wait(reasons: list[str]) -> str:
    dates: list[date] = []
    for reason in reasons:
        for tok in _DATE_RE.findall(reason):
            try:
                dates.append(date.fromisoformat(tok))
            except ValueError:
                continue
    if dates:
        latest = max(dates)
        safe_after = (latest + timedelta(days=30)).isoformat()
        return f"**WAIT** (safe after {safe_after}; bought {latest.isoformat()})"
    deduped = list(dict.fromkeys(reasons))
    return f"**WAIT (Wash-Sale Risk):** {'; '.join(deduped)}"


def render_report_markdown(
    bundle: AnalysisBundle,
    advisor: AdvisorOutput,
    research: list[ResearchNote],
    critic: CriticReport,
    llm_note: str = "",
) -> str:
    lines: list[str] = []
    lines.append(f"# Portfolio Report — {bundle.as_of}")
    lines.append("")
    if llm_note:
        lines.append(f"> **Note:** {llm_note}")
        lines.append("")

    # ------------------------------------------------------------------
    # At-a-Glance Summary
    # ------------------------------------------------------------------
    acct_bits = "  |  ".join(
        f"{_pretty_account(a.account_type, a.label)} ${a.total_value:,.0f}"
        for a in bundle.allocation.by_account
    )
    lines.append(
        f"**Total:** ${bundle.total_portfolio_value:,.2f}  |  "
        f"**Fee:** {bundle.costs.weighted_expense_ratio*100:.3f}% (~${bundle.costs.annual_fee_dollars:,.0f}/yr)  |  "
        f"**Cash:** ${bundle.costs.cash_dollars:,.2f} ({bundle.costs.cash_pct:.1f}%)"
    )
    if acct_bits:
        lines.append(f"**Accounts:** {acct_bits}")
    lines.append("")
    lines.append(advisor.executive_summary)
    lines.append("")

    # ------------------------------------------------------------------
    # Top Action Plan (Single Authoritative Checklist)
    # ------------------------------------------------------------------
    lines.append("## Top Action Plan (Start Here)")
    for item in advisor.action_checklist:
        lines.append(f"- [ ] {item}")
    if not advisor.action_checklist:
        lines.append("- [ ] No immediate actions required.")
    lines.append("")

    if bundle.pending_trades or bundle.pending_notes:
        lines.append("## Pending Trades (Placed — Waiting to Settle)")
        if bundle.pending_trades:
            lines.append("| ID | Account | Action | Security | Amount | Placed | Status |")
            lines.append("|---|---|---|---|---:|---|---|")
            for p in bundle.pending_trades:
                amt = f"${p.dollars:,.2f}" if p.dollars is not None else f"{p.shares:.4g} sh"
                st = p.status.upper() + (f" ({p.resolved_reason})" if p.resolved_reason else "")
                lines.append(
                    f"| {p.group_id} | {_pretty_account(p.account_type, p.account_label)} | "
                    f"**{p.action.upper()}** | {_pretty_ticker(p.ticker)} | {amt} | "
                    f"{p.placed_at.date().isoformat()} | {st} |"
                )
            lines.append("")
        for note in bundle.pending_notes:
            lines.append(f"- {note}")
        if bundle.pending_notes:
            lines.append("")

    reb_ids, tlh_ids = action_id_map(bundle)

    # ------------------------------------------------------------------
    # 1. Allocation & Rebalancing
    # ------------------------------------------------------------------
    lines.append("## 1. Allocation & Rebalancing")
    lines.append(advisor.allocation_commentary)
    lines.append("")

    lines.append("| Asset Class | Current | % | Target | Diff | Status |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for row in bundle.allocation.household:
        if row.asset_class == "cash" and row.target_pct <= 0 and row.dollars < 1.0:
            continue
        if row.out_of_band:
            status = "Overweight" if row.abs_drift_pct > 0 else "Underweight"
        else:
            status = "On Target"
        lines.append(
            f"| {_pretty_class(row.asset_class)} | ${row.dollars:,.2f} | {row.actual_pct:.1f}% | "
            f"{row.target_pct:.1f}% | {row.abs_drift_pct:+.1f}% | {status} |"
        )
    lines.append("")
    if bundle.allocation.unclassified_tickers:
        lines.append(
            f"**Unclassified:** {', '.join(bundle.allocation.unclassified_tickers)} "
            "(add to `config/asset_classes.yaml`)."
        )
        lines.append("")

    reb = bundle.rebalance
    lines.append("### Exact Dollar Rebalance Trades")
    if reb.trades:
        cash_parts: list[str] = []
        if reb.idle_cash_deployed_total > 0:
            cash_parts.append(f"${reb.idle_cash_deployed_total:,.2f} idle cash")
        if reb.planned_new_contributions_total > 0:
            cash_parts.append(f"${reb.planned_new_contributions_total:,.2f} planned cash")
        cash_desc = " + ".join(cash_parts) if cash_parts else "tax-free swaps"
        lines.append(
            f"*Uses {cash_desc} first, avoiding taxable sales "
            f"(math error: ${reb.reconciliation_error_dollars:+.2f}).*"
        )
        lines.append("")
        lines.append("| ID | Priority | Account | Action | Security | Class | Amount | Tax |")
        lines.append("|---|---|---|---|---|---|---:|---|")
        for idx, t in enumerate(reb.trades):
            lines.append(
                f"| {reb_ids.get(idx, '—')} | {STEP_LABELS.get(t.step, t.step)} | {_pretty_account(t.account_type, t.account_label)} | "
                f"**{t.action.upper()}** | {_pretty_ticker(t.suggested_ticker)} | "
                f"{_pretty_class(t.asset_class)} | ${t.dollars:,.2f} | {t.estimated_tax_note} |"
            )
    else:
        lines.append("No rebalancing trades required right now.")
    lines.append("")

    mix = bundle.k401_target_mix
    if mix is not None and mix.funds:
        target_str = "/".join(
            f"{row.target_pct:g}" for row in bundle.allocation.household if row.target_pct > 0
        )
        lines.append(f"### 401(k) Target Fund Mix (Keeps Household at {target_str})")
        lines.append("| Fund | Class | Current | % | Target % | Target $ | Change |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        for f in mix.funds:
            sign = "+" if f.change_dollars >= 0 else "-"
            fund_label = _pretty_ticker(f.ticker) if f.ticker in TICKER_LABELS else f"{f.name} ({f.ticker})"
            lines.append(
                f"| {fund_label} | {_pretty_class(f.asset_class)} | ${f.current_dollars:,.2f} | "
                f"{f.current_pct:.1f}% | **{f.target_pct}%** | ${f.target_dollars:,.2f} | "
                f"{sign}${abs(f.change_dollars):,.2f} |"
            )
        lines.append("")
        lines.append(
            "*Set Future Contribution Allocation & 6–12 mo Automatic Rebalancing to the Target % above.*"
        )
        lines.append("")

    # ------------------------------------------------------------------
    # 2. Tax Strategy (Asset Location, TLH, Contributions)
    # ------------------------------------------------------------------
    lines.append("## 2. Tax Strategy & Contributions")
    lines.append(advisor.tax_strategy_commentary)
    lines.append("")

    inefficient_loc = [
        item for item in bundle.asset_location
        if "Consider" in item.recommendation or "Move" in item.recommendation
    ]
    if inefficient_loc:
        lines.append("### Asset Location Improvements")
        lines.append("| Account | Ticker | Class | Value | What to Do |")
        lines.append("|---|---|---|---:|---|")
        for item in inefficient_loc:
            lines.append(
                f"| {_pretty_account(item.account_type, item.account_label)} | {_pretty_ticker(item.ticker)} | "
                f"{_pretty_class(item.asset_class)} | ${item.market_value:,.2f} | {item.recommendation} |"
            )
        lines.append("")
    else:
        lines.append("- **Asset Location:** Well-placed across Taxable, Roth IRA, and 401(k).")

    if bundle.tlh_opportunities:
        lines.append("")
        lines.append("### Tax-Loss Harvesting (Fidelity Taxable)")
        lines.append("| ID | Ticker | Lot | Value | Est. Loss | Substitute | Status |")
        lines.append("|---|---|---|---:|---:|---|---|")
        for idx, o in enumerate(bundle.tlh_opportunities):
            subs = ", ".join(o.substitutes) if o.substitutes else "Broad ETF (VTI/SCHG)"
            dt_str = o.acquired_date.isoformat() if o.acquired_date else "pre-2yr"
            term_short = "ST" if o.term == "short" else ("LT" if o.term == "long" else o.term)
            lot_desc = (
                f"{dt_str} ({term_short}, {o.shares:.4g} sh)"
                if o.basis_note.startswith(("lot-level", "pre-2yr"))
                else f"avg ({o.shares:.4g} sh)"
            )
            if o.wash_sale_risk:
                ws = _format_wash_sale_wait(o.wash_sale_reasons)
            elif o.basis_note.startswith("lot-level"):
                ws = f"**ACTIONABLE** — SELL {o.shares:.4g} sh"
            else:
                ws = f"**ACTIONABLE** ({o.basis_note})"
            lines.append(
                f"| {tlh_ids.get(idx, '—')} | {o.ticker} | {lot_desc} | ${o.market_value:,.2f} | "
                f"-${o.unrealized_loss_dollars:,.2f} (-{o.unrealized_loss_pct:.1f}%) | {subs} | {ws} |"
            )
    else:
        lines.append("- **Tax-Loss Harvesting:** No taxable lots currently meet TLH thresholds.")
    lines.append("")

    if bundle.contributions:
        lines.append("### 2026 Contribution Pace")
        lines.append("| Account | YTD | Plan | IRS Limit | Remaining |")
        lines.append("|---|---:|---:|---:|---:|")
        for c in bundle.contributions:
            irs = f"${c.irs_limit:,.2f}" if c.irs_limit is not None else "No limit"
            lines.append(
                f"| {_pretty_account(c.account_type, c.account_label)} | ${c.ytd_contributions:,.2f} | "
                f"${c.annual_plan:,.2f} | {irs} | ${c.remaining_to_plan:,.2f} |"
            )
        for c in bundle.contributions:
            for fl in c.flags:
                lines.append(f"- **{_pretty_account(c.account_type, c.account_label)}:** {fl}")
        lines.append("")

    # ------------------------------------------------------------------
    # 3. Single Stocks, Costs & Overlap
    # ------------------------------------------------------------------
    lines.append("## 3. Single Stocks, Costs & Overlap")
    for viol in bundle.costs.ips_violations:
        lines.append(f"- **IPS Alert:** {viol}")
    for note in bundle.costs.overlap_notes:
        lines.append(f"- **Overlap:** {note}")
    if bundle.costs.cash_drag_flag:
        lines.append(f"- **Cash Drag:** ${bundle.costs.cash_dollars:,.2f} ({bundle.costs.cash_pct:.1f}%) idle cash.")
    if not (bundle.costs.ips_violations or bundle.costs.overlap_notes or bundle.costs.cash_drag_flag):
        lines.append("- Portfolio fees, cash level, and concentration all pass IPS rules.")
    lines.append("")

    if research:
        lines.append("### Single-Stock Research")
        lines.append("| Ticker | Bull | Bear | Action |")
        lines.append("|---|---|---|---|")
        for note in research:
            bull = note.bull_case.replace("|", "/")
            bear = note.bear_case.replace("|", "/")
            act = (note.recommended_action or note.judge_verdict).replace("|", "/")
            lines.append(f"| **{note.ticker}** | {bull} | {bear} | {act} |")
        lines.append("")

    # ------------------------------------------------------------------
    # 4. Verification & Disclaimer
    # ------------------------------------------------------------------
    status_word = "APPROVED" if critic.approved else "FLAGGED"
    lines.append(
        f"**Verification:** {status_word} ({critic.deterministic_number_check.checked_count} numbers checked; "
        f"unmatched: {critic.deterministic_number_check.unmatched_tokens or 'none'})"
    )
    for iss in critic.ips_issues + critic.number_issues:
        lines.append(f"- Note: {iss}")
    lines.append("")
    lines.append(DISCLAIMER)
    lines.append("")

    return "\n".join(lines)


def write_report_file(reports_dir: Path, as_of: str, content: str) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    out_path = reports_dir / f"{as_of}.md"
    out_path.write_text(content, encoding="utf-8")
    (reports_dir / "latest.md").write_text(content, encoding="utf-8")
    return out_path
