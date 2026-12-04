"""Deterministic rebalancing engine: new contributions -> tax-advantaged swaps -> taxable sells last."""

from __future__ import annotations

from typing import Any

from invest_agent.models import (
    AccountType,
    AllocationResult,
    RebalancePlan,
    RebalanceTrade,
    Snapshot,
)

DEFAULT_TICKER_BY_CLASS: dict[str, str] = {
    "us_stock": "VTI",
    "intl_stock": "VXUS",
    "bonds": "BND",
    "reit": "VNQ",
    "cash": "CASH",
}


def _pick_ticker_for_account(
    asset_class: str,
    account_id: str,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    snapshot: Snapshot,
    account_type: AccountType | None = None,
    for_buy: bool = False,
) -> str:
    """Pick an existing ticker in the account, or 401k fund_menu ticker, or default ETF."""
    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    # In taxable accounts, prefer state-tax-exempt short Treasuries (SGOV) for bonds,
    # and prefer broad total-market index funds (never QQQM or single stocks) when buying.
    if account_type == "taxable":
        if asset_class == "bonds":
            return "SGOV"
        if for_buy and asset_class in {"us_stock", "intl_stock"}:
            broad_group = "us_total" if asset_class == "us_stock" else "intl_total"
            broad_matches = [
                h
                for h in snapshot.holdings
                if h.account_id == account_id
                and (tickers_cfg.get(h.ticker.upper()) or {}).get("tlh_group") == broad_group
            ]
            if broad_matches:
                broad_matches.sort(key=lambda h: h.market_value, reverse=True)
                return broad_matches[0].ticker
            return DEFAULT_TICKER_BY_CLASS[asset_class]
    # 1. Existing pure holding in the account matching asset_class (largest position first)
    matching = [
        h
        for h in snapshot.holdings
        if h.account_id == account_id and h.asset_class_mix.get(asset_class, 0.0) >= 0.99
    ]
    if matching:
        matching.sort(key=lambda h: h.market_value, reverse=True)
        return matching[0].ticker
    # 2. 401k fund_menu ticker matching asset_class
    acct_cfg = (profile.get("accounts") or {}).get(account_id) or {}
    for sym in acct_cfg.get("fund_menu") or []:
        info = tickers_cfg.get(str(sym).upper()) or {}
        if (info.get("mix") or {}).get(asset_class, 0.0) >= 0.99:
            return str(sym).upper()
    return DEFAULT_TICKER_BY_CLASS.get(asset_class, asset_class.upper())


def compute_rebalance_plan(
    snapshot: Snapshot,
    allocation: AllocationResult,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    contribution_override: float | None = None,
) -> RebalancePlan:
    target_alloc: dict[str, float] = {
        str(k): float(v) for k, v in (profile.get("target_allocation") or {}).items()
    }
    if not target_alloc or allocation.total_portfolio_value <= 0:
        return RebalancePlan(rebalance_triggered=False)

    trigger_reasons = [
        f"{row.asset_class}: {row.actual_pct:.1f}% vs target {row.target_pct:.1f}% (drift {row.abs_drift_pct:+.1f}%)"
        for row in allocation.household
        if row.out_of_band
    ]
    rebalance_triggered = len(trigger_reasons) > 0

    # Current dollars by class (include all target classes + extras)
    cur_by_class: dict[str, float] = {
        row.asset_class: row.dollars for row in allocation.household
    }
    for cls in target_alloc:
        cur_by_class.setdefault(cls, 0.0)

    # Determine available new contributions across accounts
    accounts_cfg = profile.get("accounts") or {}
    acct_meta = {a.account_id: a for a in snapshot.accounts}
    contrib_budget_by_acct: dict[str, float] = {}
    if contribution_override is not None:
        # Allocate override to taxable/roth/401k or first configured account
        first_acct = next(iter(acct_meta.keys()), next(iter(accounts_cfg.keys()), "taxable"))
        contrib_budget_by_acct[first_acct] = max(0.0, float(contribution_override))
    else:
        for acct_id, cfg in accounts_cfg.items():
            rem = max(0.0, float(cfg.get("annual_contribution_plan", 0.0)) - float(cfg.get("ytd_contributions", 0.0)))
            if rem > 0:
                contrib_budget_by_acct[acct_id] = rem

    planned_contrib_total = round(sum(contrib_budget_by_acct.values()), 2)
    post_total = allocation.total_portfolio_value + planned_contrib_total
    desired_by_class = {
        cls: round(post_total * target_alloc.get(cls, 0.0), 2)
        for cls in set(cur_by_class) | set(target_alloc)
    }

    trades: list[RebalanceTrade] = []

    # Step 0: Deploy existing idle cash (>= $25 per account) toward underweight target classes first
    working_by_class = dict(cur_by_class)
    idle_cash_deployed_total = 0.0
    if target_alloc.get("cash", 0.0) <= 0:
        for acct in allocation.by_account:
            acct_cash = round(acct.by_asset_class.get("cash", 0.0), 2)
            if acct_cash < 25.0:
                continue
            deficits = {
                cls: max(0.0, desired_by_class.get(cls, 0.0) - working_by_class.get(cls, 0.0))
                for cls in target_alloc
            }
            total_deficit = sum(deficits.values())
            remaining = acct_cash
            if total_deficit > 0:
                if acct.account_type == "taxable":
                    ordered_deficits = sorted(
                        deficits.items(),
                        key=lambda kv: (0 if kv[0] in {"intl_stock", "us_stock"} else 1, -kv[1]),
                    )
                else:
                    ordered_deficits = sorted(deficits.items(), key=lambda kv: kv[1], reverse=True)

                for cls, dfc in ordered_deficits:
                    if remaining <= 0.01 or dfc <= 0:
                        continue
                    if acct.account_type == "taxable":
                        alloc_amt = round(min(remaining, dfc), 2)
                    else:
                        alloc_amt = round(min(remaining, acct_cash * (dfc / total_deficit)), 2)
                    if alloc_amt < 1.0:
                        continue
                    ticker = _pick_ticker_for_account(
                        cls,
                        acct.account_id,
                        profile,
                        asset_classes_cfg,
                        snapshot,
                        account_type=acct.account_type,
                        for_buy=True,
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type=acct.account_type,
                            step="idle_cash",
                            action="buy",
                            asset_class=cls,
                            suggested_ticker=ticker,
                            dollars=alloc_amt,
                            estimated_tax_note="$0 tax (idle cash)",
                        )
                    )
                    working_by_class["cash"] = working_by_class.get("cash", 0.0) - alloc_amt
                    working_by_class[cls] = working_by_class.get(cls, 0.0) + alloc_amt
                    idle_cash_deployed_total += alloc_amt
                    remaining = round(remaining - alloc_amt, 2)
            if remaining >= 1.0:
                for cls, w in target_alloc.items():
                    amt = round(remaining * w, 2)
                    if amt < 1.0:
                        continue
                    ticker = _pick_ticker_for_account(
                        cls,
                        acct.account_id,
                        profile,
                        asset_classes_cfg,
                        snapshot,
                        account_type=acct.account_type,
                        for_buy=True,
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type=acct.account_type,
                            step="idle_cash",
                            action="buy",
                            asset_class=cls,
                            suggested_ticker=ticker,
                            dollars=amt,
                            estimated_tax_note="$0 tax (idle cash)",
                        )
                    )
                    working_by_class["cash"] = working_by_class.get("cash", 0.0) - amt
                    working_by_class[cls] = working_by_class.get(cls, 0.0) + amt
                    idle_cash_deployed_total += amt

    # Always suggest how to direct planned new contributions toward underweight classes,
    # even when bands aren't triggered (cash-flow rebalancing is free).
    if planned_contrib_total > 0:
        for acct_id, acct_budget in contrib_budget_by_acct.items():
            if acct_budget <= 0:
                continue
            meta = acct_meta.get(acct_id)
            acct_label = meta.label if meta else (accounts_cfg.get(acct_id, {}).get("label", acct_id))
            acct_type: AccountType = meta.account_type if meta else accounts_cfg.get(acct_id, {}).get("account_type", "taxable")

            # Compute current deficits among target classes
            deficits = {
                cls: max(0.0, desired_by_class.get(cls, 0.0) - working_by_class.get(cls, 0.0))
                for cls in target_alloc
            }
            total_deficit = sum(deficits.values())
            remaining = acct_budget
            if total_deficit > 0:
                if acct_type == "taxable":
                    # In taxable, fill equity deficits first (intl_stock / us_stock) before putting taxable cash into bonds
                    ordered_deficits = sorted(
                        deficits.items(),
                        key=lambda kv: (0 if kv[0] in {"intl_stock", "us_stock"} else 1, -kv[1]),
                    )
                else:
                    ordered_deficits = sorted(deficits.items(), key=lambda kv: kv[1], reverse=True)

                for cls, dfc in ordered_deficits:
                    if remaining <= 0.01 or dfc <= 0:
                        continue
                    if acct_type == "taxable":
                        alloc_amt = round(min(remaining, dfc), 2)
                    else:
                        alloc_amt = round(min(remaining, acct_budget * (dfc / total_deficit)), 2)
                    if alloc_amt < 1.0:
                        continue
                    ticker = _pick_ticker_for_account(
                        cls, acct_id, profile, asset_classes_cfg, snapshot, account_type=acct_type, for_buy=True
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct_id,
                            account_label=acct_label,
                            account_type=acct_type,
                            step="new_contribution",
                            action="buy",
                            asset_class=cls,
                            suggested_ticker=ticker,
                            dollars=alloc_amt,
                            estimated_tax_note="$0 tax (new contribution)",
                        )
                    )
                    working_by_class[cls] = working_by_class.get(cls, 0.0) + alloc_amt
                    remaining = round(remaining - alloc_amt, 2)
            # Any leftover contribution goes proportionally to target allocation
            if remaining >= 1.0:
                for cls, w in target_alloc.items():
                    amt = round(remaining * w, 2)
                    if amt < 1.0:
                        continue
                    ticker = _pick_ticker_for_account(
                        cls, acct_id, profile, asset_classes_cfg, snapshot, account_type=acct_type, for_buy=True
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct_id,
                            account_label=acct_label,
                            account_type=acct_type,
                            step="new_contribution",
                            action="buy",
                            asset_class=cls,
                            suggested_ticker=ticker,
                            dollars=amt,
                            estimated_tax_note="$0 tax (new contribution)",
                        )
                    )
                    working_by_class[cls] = working_by_class.get(cls, 0.0) + amt

    # Step 2: If bands are triggered, swap inside tax-advantaged accounts (401k, roth_ira)
    if rebalance_triggered:
        # Track available balances per account & asset class
        acct_cls_bal: dict[str, dict[str, float]] = {
            a.account_id: dict(a.by_asset_class) for a in allocation.by_account
        }
        tax_adv_accounts = [
            a for a in allocation.by_account if a.account_type in {"401k", "roth_ira"}
        ]
        # Prefer 401k then roth_ira for swaps
        tax_adv_accounts.sort(key=lambda a: 0 if a.account_type == "401k" else 1)

        for acct in tax_adv_accounts:
            overweight = [
                (cls, working_by_class.get(cls, 0.0) - desired_by_class.get(cls, 0.0))
                for cls in target_alloc
                if working_by_class.get(cls, 0.0) - desired_by_class.get(cls, 0.0) > 25.0
            ]
            underweight = [
                (cls, desired_by_class.get(cls, 0.0) - working_by_class.get(cls, 0.0))
                for cls in target_alloc
                if desired_by_class.get(cls, 0.0) - working_by_class.get(cls, 0.0) > 25.0
            ]
            if not overweight or not underweight:
                continue

            for over_cls, over_amt in sorted(overweight, key=lambda kv: kv[1], reverse=True):
                avail_in_acct = acct_cls_bal.get(acct.account_id, {}).get(over_cls, 0.0)
                sell_cap = min(over_amt, avail_in_acct)
                if sell_cap < 25.0:
                    continue
                for under_cls, under_amt in sorted(underweight, key=lambda kv: kv[1], reverse=True):
                    still_needed = desired_by_class.get(under_cls, 0.0) - working_by_class.get(under_cls, 0.0)
                    swap_amt = round(min(sell_cap, still_needed), 2)
                    if swap_amt < 25.0:
                        continue
                    sell_ticker = _pick_ticker_for_account(
                        over_cls, acct.account_id, profile, asset_classes_cfg, snapshot
                    )
                    buy_ticker = _pick_ticker_for_account(
                        under_cls, acct.account_id, profile, asset_classes_cfg, snapshot, account_type=acct.account_type, for_buy=True
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type=acct.account_type,
                            step="tax_advantaged_swap",
                            action="sell",
                            asset_class=over_cls,
                            suggested_ticker=sell_ticker,
                            dollars=swap_amt,
                            estimated_tax_note="$0 tax (inside tax-advantaged account)",
                        )
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type=acct.account_type,
                            step="tax_advantaged_swap",
                            action="buy",
                            asset_class=under_cls,
                            suggested_ticker=buy_ticker,
                            dollars=swap_amt,
                            estimated_tax_note="$0 tax (inside tax-advantaged account)",
                        )
                    )
                    working_by_class[over_cls] -= swap_amt
                    working_by_class[under_cls] += swap_amt
                    acct_cls_bal[acct.account_id][over_cls] = avail_in_acct - swap_amt
                    sell_cap -= swap_amt
                    if sell_cap < 25.0:
                        break

        # Step 3: Taxable sells ONLY as a last resort if drift still remains > $100
        marginal_rate = float(profile.get("federal_marginal_bracket", 0.24))
        ltcg_rate = 0.15 if marginal_rate < 0.35 else 0.20
        taxable_accounts = [a for a in allocation.by_account if a.account_type == "taxable"]
        for acct in taxable_accounts:
            for over_cls in target_alloc:
                excess = working_by_class.get(over_cls, 0.0) - desired_by_class.get(over_cls, 0.0)
                if excess <= 100.0:
                    continue
                avail = acct_cls_bal.get(acct.account_id, {}).get(over_cls, 0.0)
                sell_cap = round(min(excess, avail), 2)
                if sell_cap <= 100.0:
                    continue
                for under_cls in target_alloc:
                    deficit = desired_by_class.get(under_cls, 0.0) - working_by_class.get(under_cls, 0.0)
                    if deficit <= 100.0:
                        continue
                    amt = round(min(sell_cap, deficit), 2)
                    if amt <= 100.0:
                        continue
                    sell_ticker = _pick_ticker_for_account(
                        over_cls, acct.account_id, profile, asset_classes_cfg, snapshot
                    )
                    buy_ticker = _pick_ticker_for_account(
                        under_cls, acct.account_id, profile, asset_classes_cfg, snapshot, account_type=acct.account_type, for_buy=True
                    )
                    # Estimate gain proportion from taxable holdings in that ticker
                    matching_h = [
                        h for h in snapshot.holdings
                        if h.account_id == acct.account_id and h.ticker == sell_ticker and h.market_value > 0
                    ]
                    est_tax_note = f"Taxable sale: ~{int(ltcg_rate*100)}% LTCG / {int(marginal_rate*100)}% STCG on realized gain"
                    if matching_h and matching_h[0].cost_basis_total is not None:
                        gain_ratio = max(0.0, (matching_h[0].market_value - matching_h[0].cost_basis_total) / matching_h[0].market_value)
                        est_gain = amt * gain_ratio
                        est_tax = round(est_gain * ltcg_rate, 2)
                        est_tax_note = f"Est. LTCG tax ~${est_tax:,.2f} (15-20% on ~${est_gain:,.2f} gain)"

                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type="taxable",
                            step="taxable_sell_last_resort",
                            action="sell",
                            asset_class=over_cls,
                            suggested_ticker=sell_ticker,
                            dollars=amt,
                            estimated_tax_note=est_tax_note,
                        )
                    )
                    trades.append(
                        RebalanceTrade(
                            account_id=acct.account_id,
                            account_label=acct.label,
                            account_type="taxable",
                            step="taxable_sell_last_resort",
                            action="buy",
                            asset_class=under_cls,
                            suggested_ticker=buy_ticker,
                            dollars=amt,
                            estimated_tax_note="Reinvest proceeds",
                        )
                    )
                    working_by_class[over_cls] -= amt
                    working_by_class[under_cls] += amt
                    sell_cap -= amt

    post_rounded = {k: round(v, 2) for k, v in working_by_class.items()}
    reconcil_err = round(sum(post_rounded.values()) - post_total, 2)

    return RebalancePlan(
        rebalance_triggered=rebalance_triggered,
        trigger_reasons=trigger_reasons,
        idle_cash_deployed_total=round(idle_cash_deployed_total, 2),
        planned_new_contributions_total=planned_contrib_total,
        trades=trades,
        post_rebalance_by_class=post_rounded,
        reconciliation_error_dollars=reconcil_err,
    )
