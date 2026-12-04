"""Short, deterministic (no-LLM) daily digest email."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from invest_agent.agents.advisor import deterministic_advisor_fallback
from invest_agent.models import AnalysisBundle

ASSET_CLASS_NAMES = {
    "us_stock": "US Stocks",
    "intl_stock": "International Stocks",
    "bonds": "Bonds",
    "reit": "REITs",
    "cash": "Cash",
    "unclassified": "Unclassified",
}

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _wash_sale_waits(bundle: AnalysisBundle) -> list[str]:
    """One line per wash-sale-blocked ticker: when it's safe to harvest and the estimated loss."""
    latest_buy: dict[str, date] = {}
    losses: dict[str, float] = {}
    for o in bundle.tlh_opportunities:
        if not o.wash_sale_risk:
            continue
        losses[o.ticker] = losses.get(o.ticker, 0.0) + o.unrealized_loss_dollars
        for reason in o.wash_sale_reasons:
            for m in _DATE_RE.findall(reason):
                try:
                    d = date.fromisoformat(m)
                except ValueError:
                    continue
                if o.ticker not in latest_buy or d > latest_buy[o.ticker]:
                    latest_buy[o.ticker] = d
    lines: list[str] = []
    for ticker, loss in sorted(losses.items(), key=lambda kv: -kv[1]):
        when = latest_buy.get(ticker)
        if when:
            lines.append(
                f"WAIT on {ticker}: harvest after {(when + timedelta(days=30)).isoformat()} "
                f"(30 days past your last buy; ~${loss:,.2f} est. loss)."
            )
        else:
            lines.append(f"WAIT on {ticker}: wash-sale window active (~${loss:,.2f} est. loss).")
    return lines


def render_digest_markdown(bundle: AnalysisBundle, prev_total: float | None = None) -> str:
    total = bundle.total_portfolio_value
    if prev_total and prev_total > 0:
        delta = total - prev_total
        pct = delta / prev_total * 100.0
        sign = "+" if delta >= 0 else "-"
        change = f"{sign}${abs(delta):,.2f} ({sign}{abs(pct):.2f}%) since last digest"
    else:
        change = "first digest"

    lines: list[str] = [f"# Daily Investment Digest — {bundle.as_of}", ""]
    lines.append(f"**Total:** ${total:,.2f} — {change}")
    lines.append("")

    lines.append("| Asset Class | Current | Target | Status |")
    lines.append("|---|---:|---:|---|")
    for row in bundle.allocation.household:
        if row.target_pct <= 0 and row.dollars <= 0:
            continue
        if row.out_of_band:
            status = "Overweight" if row.abs_drift_pct > 0 else "Underweight"
        else:
            status = "On Target"
        name = ASSET_CLASS_NAMES.get(row.asset_class, row.asset_class)
        lines.append(f"| {name} | {row.actual_pct:.1f}% | {row.target_pct:.1f}% | {status} |")
    lines.append("")

    if bundle.pending_trades or bundle.pending_notes:
        lines.append("## Pending Trades (Waiting to Settle)")
        for p in bundle.pending_trades:
            amt = f"${p.dollars:,.2f}" if p.dollars is not None else f"{p.shares:.4g} sh"
            acct = {"taxable": "Fidelity Taxable", "roth_ira": "Vanguard Roth IRA", "401k": "Vanguard 401(k)"}.get(
                p.account_type, p.account_label or p.account_type
            )
            extra = f" — {p.resolved_reason}" if p.resolved_reason else ""
            lines.append(f"- [{p.group_id}] **{p.status.upper()}**: {p.action.upper()} {amt} {p.ticker} in {acct}{extra}")
        for note in bundle.pending_notes:
            lines.append(f"- {note}")
        lines.append("")

    lines.append("## Today's Actions")
    advice = deterministic_advisor_fallback(bundle)
    waits = _wash_sale_waits(bundle)
    # Keep every rebalance trade (a SELL must show its matching BUY), then the top tax/risk items,
    # then one line per wash-sale-blocked ticker.
    actions: list[str] = []
    actions.extend(advice.allocation_actions[:14])
    actions.extend([a for a in advice.tax_actions if not a.startswith("WAIT on")][:2])
    actions.extend(advice.risk_and_stock_actions[:1])
    actions.extend(waits)
    actions = list(dict.fromkeys(actions))
    if actions:
        for item in actions:
            lines.append(f"- [ ] {item}")
    else:
        lines.append("- [ ] Nothing to do today — stay the course.")
    lines.append("")

    lines.append(
        "*Placed a trade? Tell me in chat, or run `invest-agent pending add T1 T2` so it stops being suggested.*"
    )
    lines.append("")
    lines.append(
        "*The full AI report arrives every Sunday; the latest is always at `reports/latest.md`.*"
    )
    lines.append("")
    lines.append(
        "*Not financial, tax, or investment advice. Verify balances and tax lots before trading.*"
    )
    lines.append("")
    return "\n".join(lines)


def write_digest_file(reports_dir: Path, content: str) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / "digest-latest.md"
    out.write_text(content, encoding="utf-8")
    return out
