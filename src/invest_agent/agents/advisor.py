"""Merged Portfolio Analyst + Tax Strategist advisor agent (1 LLM call)."""

from __future__ import annotations

import json
from typing import Any

from invest_agent.actions import action_id_map
from invest_agent.agents.llm import LLMClient, extract_json_block
from invest_agent.agents.redact import (
    ACCOUNT_TYPE_LABELS,
    redact_bundle_for_llm,
    redact_profile_for_llm,
)
from invest_agent.models import AdvisorOutput, AnalysisBundle

ASSET_CLASS_NAMES: dict[str, str] = {
    "us_stock": "US Stocks",
    "intl_stock": "International Stocks",
    "bonds": "Bonds",
    "reit": "REITs",
    "cash": "Cash",
    "unclassified": "Unclassified",
}


def _pretty_account(account_type: str) -> str:
    return {
        "taxable": "Fidelity Taxable",
        "roth_ira": "Vanguard Roth IRA",
        "401k": "Vanguard 401(k)",
    }.get(account_type, ACCOUNT_TYPE_LABELS.get(account_type, account_type))


def deterministic_advisor_fallback(bundle: AnalysisBundle) -> AdvisorOutput:
    """Zero-LLM deterministic summary with concrete per-topic actions."""
    out_of_band = [r for r in bundle.allocation.household if r.out_of_band]
    if out_of_band:
        drift_summary = (
            "Your portfolio has drifted outside its 5/25 rebalance bands: "
            + ", ".join(
                f"{ASSET_CLASS_NAMES.get(r.asset_class, r.asset_class)} at {r.actual_pct:.1f}% vs {r.target_pct:.1f}% target ({r.abs_drift_pct:+.1f}%)"
                for r in out_of_band
            )
            + "."
        )
    else:
        drift_summary = "All target asset classes are currently within your 5/25 rebalancing bands."

    alloc_lines = [
        f"{ASSET_CLASS_NAMES.get(r.asset_class, r.asset_class)}: {r.actual_pct:.1f}% (target {r.target_pct:.1f}%, ${r.dollars:,.2f})"
        for r in bundle.allocation.household
    ]
    alloc_commentary = (
        f"Total portfolio value is ${bundle.total_portfolio_value:,.2f}. "
        + "Current mix: "
        + "; ".join(alloc_lines)
        + f". Weighted expense ratio is {bundle.costs.weighted_expense_ratio*100:.3f}% "
        + f"(~${bundle.costs.annual_fee_dollars:,.2f}/yr)."
    )

    reb_ids, tlh_ids = action_id_map(bundle)
    allocation_actions: list[str] = []
    for idx, t in enumerate(bundle.rebalance.trades):
        acct = _pretty_account(t.account_type)
        cls_name = ASSET_CLASS_NAMES.get(t.asset_class, t.asset_class)
        prefix = f"[{reb_ids[idx]}] " if idx in reb_ids else ""
        if t.step == "idle_cash":
            allocation_actions.append(
                f"{prefix}BUY ${t.dollars:,.2f} of {t.suggested_ticker} ({cls_name}) in {acct} using idle cash ({t.estimated_tax_note})."
            )
        elif t.step == "new_contribution":
            allocation_actions.append(
                f"{prefix}BUY ${t.dollars:,.2f} of {t.suggested_ticker} ({cls_name}) in {acct} using new contributions ({t.estimated_tax_note})."
            )
        elif t.step == "tax_advantaged_swap":
            allocation_actions.append(
                f"{prefix}{t.action.upper()} ${t.dollars:,.2f} of {t.suggested_ticker} ({cls_name}) inside {acct} ({t.estimated_tax_note})."
            )
        else:
            allocation_actions.append(
                f"{prefix}LAST RESORT {t.action.upper()} ${t.dollars:,.2f} of {t.suggested_ticker} ({cls_name}) in {acct} ({t.estimated_tax_note})."
            )
    if not allocation_actions:
        allocation_actions.append("HOLD current positions — no rebalancing trades needed right now.")

    mix = bundle.k401_target_mix
    if mix is not None and mix.funds:
        mix_str = ", ".join(
            f"{f.name} ({f.ticker}) {f.target_pct}%" for f in mix.funds if f.target_pct > 0
        )
        allocation_actions.append(
            f"SET Vanguard 401(k) future contributions + automatic rebalancing to: {mix_str}."
        )

    tlh_count = len(bundle.tlh_opportunities)
    wash_count = sum(1 for o in bundle.tlh_opportunities if o.wash_sale_risk)
    tax_parts = [
        f"Found {tlh_count} tax-loss harvesting candidate(s) in Fidelity Taxable"
        + (f" ({wash_count} blocked by 30-day wash-sale window)." if wash_count else ".")
    ]
    inefficient_loc = [
        item for item in bundle.asset_location
        if "Consider" in item.recommendation or "Move" in item.recommendation
    ]
    if inefficient_loc:
        tax_parts.append(
            f"Asset location review flagged {len(inefficient_loc)} placement improvement(s) across accounts."
        )
    else:
        tax_parts.append("Current asset location across Taxable, Roth IRA, and 401(k) aligns well with tax efficiency.")

    tax_actions: list[str] = []
    for item in inefficient_loc:
        tax_actions.append(
            f"{_pretty_account(item.account_type)} ({item.ticker}, ${item.market_value:,.2f}): {item.recommendation}."
        )
    for idx, o in enumerate(bundle.tlh_opportunities):
        sub_str = ", ".join(o.substitutes) if o.substitutes else "broad ETF (e.g., VTI or SCHG)"
        dt_str = o.acquired_date.isoformat() if o.acquired_date else "pre-2yr"
        prefix = f"[{tlh_ids[idx]}] " if idx in tlh_ids else ""
        if o.wash_sale_risk:
            tax_actions.append(
                f"WAIT on {o.ticker} TLH (${o.unrealized_loss_dollars:,.2f} est. loss): 30-day wash-sale risk ({'; '.join(o.wash_sale_reasons)}). Wait 30+ days from last buy before selling or swapping into {sub_str}."
            )
        elif o.basis_note.startswith("lot-level"):
            tax_actions.append(
                f"{prefix}SELL {o.shares:.4g} shares of {o.ticker} (bought {dt_str}, {o.term}-term) in Fidelity Taxable to harvest -${o.unrealized_loss_dollars:,.2f} (-{o.unrealized_loss_pct:.1f}%), then BUY {sub_str} (clear of 30-day wash-sale buys)."
            )
        else:
            tax_actions.append(
                f"{prefix}CONSIDER TLH on {o.ticker} in Fidelity Taxable (${o.unrealized_loss_dollars:,.2f} / {o.unrealized_loss_pct:.1f}% {o.basis_note}): confirm lot details in Fidelity, then sell and buy {sub_str}."
            )
    year_end: list[str] = []
    for c in bundle.contributions:
        acct = _pretty_account(c.account_type)
        for flag in c.flags:
            year_end.append(f"{acct}: {flag}")
            tax_actions.append(f"VERIFY {acct}: {flag}")
    if not tax_actions:
        tax_actions.append("No immediate tax-loss harvesting or asset-location moves needed.")

    risk_and_stock_actions: list[str] = []
    for v in bundle.costs.ips_violations:
        risk_and_stock_actions.append(f"ADDRESS IPS limit: {v} Trim inside tax-advantaged accounts (e.g., Vanguard Roth IRA) first for $0 tax impact.")
    for note in bundle.costs.overlap_notes:
        risk_and_stock_actions.append(f"SIMPLIFY overlap: {note} Direct new taxable buys to a single broad index ETF (such as VTI / VXUS).")
    if bundle.costs.cash_drag_flag:
        risk_and_stock_actions.append(
            f"INVEST idle cash (${bundle.costs.cash_dollars:,.2f}, {bundle.costs.cash_pct:.1f}%) into underweight target funds."
        )
    if bundle.allocation.unclassified_tickers:
        risk_and_stock_actions.append(
            f"CLASSIFY unknown ticker(s) in config/asset_classes.yaml: {', '.join(bundle.allocation.unclassified_tickers)}."
        )
    if not risk_and_stock_actions:
        risk_and_stock_actions.append("HOLD — portfolio fees, cash level, and concentration all pass your IPS rules.")

    checklist: list[str] = []
    checklist.extend(allocation_actions[:4])
    checklist.extend(tax_actions[:3])
    checklist.extend(risk_and_stock_actions[:2])
    if not checklist:
        checklist.append("Stay the course: continue automated index contributions per target allocation.")

    return AdvisorOutput(
        executive_summary=f"Portfolio snapshot as of {bundle.as_of}: ${bundle.total_portfolio_value:,.2f}. {drift_summary}",
        allocation_commentary=alloc_commentary,
        allocation_actions=allocation_actions,
        tax_strategy_commentary=" ".join(tax_parts),
        tax_actions=tax_actions,
        risk_and_stock_actions=risk_and_stock_actions,
        year_end_actions=year_end,
        action_checklist=list(dict.fromkeys(checklist)),
    )


def run_advisor(
    bundle: AnalysisBundle,
    profile: dict[str, Any],
    llm: LLMClient,
    model: str,
    share_dollars: bool = False,
) -> AdvisorOutput:
    """Single merged Portfolio Analyst + Tax Strategist call returning structured AdvisorOutput."""
    redacted_bundle = redact_bundle_for_llm(bundle, profile, share_dollars=share_dollars)
    redacted_bundle.pop("market_context", None)
    redacted_profile = redact_profile_for_llm(profile, share_dollars=share_dollars)

    prompt = f"""You are a clear, practical Boglehead Portfolio Analyst & Tax Strategist writing for a busy software engineer who wants plain English and concrete next steps.
Analyze the deterministic portfolio bundle below for their household (Fidelity Taxable, Vanguard Roth IRA, and Vanguard 401(k)).

STRICT RULES:
1. NEVER invent numbers. Every dollar figure and percentage you state MUST come verbatim from the JSON below.
2. Notice privacy_mode: if `dollars_exact` is `false`, dollar amounts in the JSON are rounded to the nearest $100 (exact dollar trade tables are printed separately). If `dollars_exact` is `true`, copy every trade dollar figure verbatim to the exact cent from `rebalance.trades` (so `action_checklist` matches the Exact Dollar Rebalance Trades table to the penny and sums to the exact idle cash / contribution total). Always write expense ratios as percentages (e.g., "0.055%"), NOT raw decimals ("0.00055").
3. Use plain, human-friendly language: NEVER expose internal code names like "cash_drag_flag", "us_stock", or "tax_advantaged_swap". Write "Fidelity Taxable", "Vanguard Roth IRA", "Vanguard 401(k)", "US Stocks", "International Stocks", and "Bonds". For 401(k) funds, always use each fund's exact `name` and `ticker` from `k401_target_mix` (e.g., "Fund Name (TICKER)").
4. Every action list MUST give concrete, specific instructions (BUY/SELL/SWAP/TRIM/WAIT/VERIFY + exact ticker + account + why), grounded strictly in the bundle and IPS rules. When `tlh_opportunities` has `basis_note` starting with `"lot-level"` (with `acquired_date`, `shares`, `term`), state the exact lot (`SELL <shares> shares of <ticker> bought <acquired_date>, <term>-term`) instead of telling the user to check tax lots!
5. Respect all IPS rules in `profile_summary` (including account asset-location preferences, state tax efficiency, and Backdoor / Mega Backdoor Roth funding rules).
6. Recommend NO automatic trade execution — this is read-only guidance.
7. If `k401_target_mix` is present in the bundle, include exactly ONE allocation action telling the user to set their Vanguard 401(k) Future Contribution Allocation and Automatic Rebalancing to those exact fund percentages (use each fund's `name`, `ticker` and `target_pct` verbatim).
8. Any items in `pending_trades` with `status == "pending"` are orders the user ALREADY placed and are already reflected pro-forma in the bundle's allocation, rebalance, and TLH numbers — NEVER recommend placing those trades again.
9. BE CONCISE AND SCANNABLE (this is read on a phone):
   - `executive_summary`: 1-2 crisp sentences (<= 35 words) covering portfolio health and the #1 priority.
   - `allocation_commentary` & `tax_strategy_commentary`: 1-2 short sentences each (<= 30 words).
   - `action_checklist`: 3-5 tight, 1-line action bullets (exact action + ticker + account + amount + tax note; zero filler).
10. Return ONLY a valid JSON object matching this exact schema:
{{
  "executive_summary": "1-2 crisp sentences (<= 35 words)",
  "allocation_commentary": "1-2 short sentences on drift and tax-free rebalance plan",
  "allocation_actions": ["Short concrete bullet (BUY/SELL/SWAP ticker in account)", "..."],
  "tax_strategy_commentary": "1-2 short sentences on asset location, TLH/wash-sale status, and contributions",
  "tax_actions": ["Short concrete tax bullet", "..."],
  "risk_and_stock_actions": ["Short concrete bullet for concentration/overlap/costs", "..."],
  "year_end_actions": ["Short year-end bullet if applicable"],
  "action_checklist": ["3-5 tight 1-line prioritized actions across the whole report", "..."]
}}

profile_summary:
{json.dumps(redacted_profile, separators=(",", ":"))}

analysis_bundle:
{json.dumps(redacted_bundle, separators=(",", ":"))}
"""
    raw = llm.complete(prompt, model=model)
    data = extract_json_block(raw)
    return AdvisorOutput.model_validate(data)
