"""Annual contribution pace, IRS limits, Roth MAGI phase-out, and 401k employer match checks."""

from __future__ import annotations

from datetime import date
from typing import Any

from invest_agent.models import AccountContributionStatus, Snapshot


def compute_contributions(
    snapshot: Snapshot,
    profile: dict[str, Any],
    tax_limits_cfg: dict[str, Any],
    as_of: date | None = None,
) -> list[AccountContributionStatus]:
    ref_date = as_of or date.today()
    tax_year = int(tax_limits_cfg.get("tax_year", ref_date.year))
    birth_year = int(profile.get("birth_year", 1990))
    age = tax_year - birth_year
    catch_up_eligible = age >= 50

    lim_401k_cfg = tax_limits_cfg.get("401k") or {}
    lim_ira_cfg = tax_limits_cfg.get("ira") or {}

    limit_401k = float(lim_401k_cfg.get("employee_deferral_limit", 24500)) + (
        float(lim_401k_cfg.get("catch_up_age_50", 8000)) if catch_up_eligible else 0.0
    )
    limit_ira = float(lim_ira_cfg.get("contribution_limit", 7500)) + (
        float(lim_ira_cfg.get("catch_up_age_50", 1100)) if catch_up_eligible else 0.0
    )

    filing = str(profile.get("filing_status", "single"))
    magi = profile.get("magi_estimate")
    phaseout = (lim_ira_cfg.get("roth_magi_phaseout") or {}).get(filing) or {}

    accounts_cfg = profile.get("accounts") or {}
    acct_meta = {a.account_id: a for a in snapshot.accounts}
    results: list[AccountContributionStatus] = []

    for acct_id in sorted(set(accounts_cfg.keys()) | set(acct_meta.keys())):
        cfg = accounts_cfg.get(acct_id) or {}
        meta = acct_meta.get(acct_id)
        acct_type = meta.account_type if meta else cfg.get("account_type", "taxable")
        label = meta.label if meta else cfg.get("label", acct_id)

        ytd = float(cfg.get("ytd_contributions", 0.0))
        annual_plan = float(cfg.get("annual_contribution_plan", 0.0))
        match_ytd = float(cfg.get("employer_match_ytd", 0.0))
        match_target = float(cfg.get("employer_match_annual_target", 0.0))

        irs_limit: float | None = None
        if acct_type == "401k":
            irs_limit = limit_401k
        elif acct_type == "roth_ira":
            irs_limit = limit_ira

        rem_irs = round(max(0.0, irs_limit - ytd), 2) if irs_limit is not None else None
        rem_plan = round(max(0.0, annual_plan - ytd), 2)
        match_rem = round(max(0.0, match_target - match_ytd), 2)

        flags: list[str] = []
        if irs_limit is not None and ytd > irs_limit:
            flags.append(f"WARNING: YTD contributions (${ytd:,.2f}) exceed {tax_year} IRS limit (${irs_limit:,.2f}).")
        if ref_date.month >= 11 and rem_plan > 0 and acct_type in {"401k", "roth_ira"}:
            deadline_note = (
                "IRA deadline is Apr 15 next year"
                if acct_type == "roth_ira"
                else "401k payroll deadline is Dec 31"
            )
            flags.append(
                f"Year-end reminder: ${rem_plan:,.2f} remaining toward annual plan ({deadline_note})."
            )
        if acct_type == "401k" and match_rem > 0:
            flags.append(f"${match_rem:,.2f} employer match remaining to capture.")

        funding_method = str(cfg.get("funding_method") or "direct").strip().lower()
        has_rollover_tx = any(
            t.account_id == acct_id
            and any(kw in t.description.lower() for kw in ("rollover", "conversion"))
            for t in snapshot.transactions
        )
        if acct_type == "roth_ira" and funding_method == "direct" and not has_rollover_tx and magi is not None and phaseout:
            start = float(phaseout.get("start", 0))
            end = float(phaseout.get("end", 0))
            if float(magi) >= end:
                flags.append(
                    f"MAGI (${float(magi):,.0f}) exceeds direct Roth IRA limit (${end:,.0f} for {filing}); consider Backdoor Roth IRA."
                )
            elif float(magi) >= start:
                flags.append(
                    f"MAGI (${float(magi):,.0f}) is inside Roth IRA phase-out (${start:,.0f}-${end:,.0f}); partial direct limit or Backdoor Roth."
                )

        results.append(
            AccountContributionStatus(
                account_id=acct_id,
                account_label=label,
                account_type=acct_type,
                ytd_contributions=round(ytd, 2),
                annual_plan=round(annual_plan, 2),
                irs_limit=irs_limit,
                remaining_to_irs_limit=rem_irs,
                remaining_to_plan=rem_plan,
                employer_match_ytd=round(match_ytd, 2),
                employer_match_target=round(match_target, 2),
                employer_match_remaining=match_rem,
                flags=flags,
            )
        )

    return results
