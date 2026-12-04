"""Tax-aware asset location scoring across taxable, Roth IRA, and 401(k)."""

from __future__ import annotations

from invest_agent.models import AssetLocationItem, Snapshot

# 1 = least tax-efficient (put in 401k/IRA), 5 = most tax-efficient (good in taxable)
TAX_EFFICIENCY_SCORE: dict[str, int] = {
    "bonds": 1,
    "reit": 1,
    "unclassified": 2,
    "cash": 3,
    "us_stock": 4,
    "intl_stock": 5,
}


def compute_asset_location(snapshot: Snapshot) -> list[AssetLocationItem]:
    acct_map = {a.account_id: a for a in snapshot.accounts}
    has_401k = any(a.account_type == "401k" for a in snapshot.accounts)
    has_roth = any(a.account_type == "roth_ira" for a in snapshot.accounts)
    items: list[AssetLocationItem] = []

    for h in snapshot.holdings:
        if h.market_value <= 0:
            continue
        # Primary asset class (largest weight)
        mix = h.asset_class_mix or {"unclassified": 1.0}
        primary_cls = max(mix.items(), key=lambda kv: kv[1])[0]
        score = TAX_EFFICIENCY_SCORE.get(primary_cls, 3)
        acct = acct_map.get(h.account_id)
        label = acct.label if acct else h.account_id

        rec = "Optimal or acceptable placement"
        reason = "Placement matches tax characteristics."

        if h.account_type == "taxable":
            if primary_cls == "bonds":
                target_acct = "401k or Roth IRA" if has_401k else "Roth IRA"
                rec = f"Consider shifting bond allocation toward {target_acct} (via new contributions or swaps)"
                reason = "Bond interest is taxed at ordinary income rates; holding bonds in 401k/IRA shelters distributions."
            elif primary_cls == "reit":
                rec = "Move REITs to Roth IRA or 401k when rebalancing"
                reason = "REIT dividends are largely non-qualified ordinary income."
            elif primary_cls == "intl_stock":
                rec = "Keep international equity in Taxable"
                reason = "Qualifies for the Foreign Tax Credit (Form 1116) which is lost inside Roth IRA / 401k."
            elif primary_cls == "us_stock":
                rec = "Well-suited for Taxable (qualified dividends, TLH eligible)"
                reason = "Broad US index ETFs have low turnover, qualified dividends, and qualify for tax-loss harvesting."
        elif h.account_type == "roth_ira":
            if primary_cls == "bonds" and has_401k:
                rec = "Consider holding bonds in 401k instead, leaving Roth IRA for highest-expected-growth equities"
                reason = "Tax-free compounding in Roth IRA is most valuable on higher-expected-return equity funds."
            elif primary_cls == "intl_stock":
                rec = "Acceptable, though Taxable captures Foreign Tax Credit better"
                reason = "Foreign tax paid inside Roth IRA cannot be claimed as a credit."
            elif primary_cls in {"us_stock", "reit"}:
                rec = "Well-suited for Roth IRA (tax-free compounding)"
                reason = "High growth / tax-inefficient REIT distributions compound completely tax-free."
        elif h.account_type == "401k":
            if primary_cls == "bonds":
                rec = "Optimal placement (401k shelters ordinary bond income)"
                reason = "Ordinary interest is tax-deferred without consuming precious Roth space."
            elif primary_cls == "intl_stock":
                rec = "Acceptable inside 401k; prioritize Taxable for new international contributions for Foreign Tax Credit"
                reason = "Foreign Tax Credit is unavailable in 401k, though low-cost 401k intl funds remain fine."

        items.append(
            AssetLocationItem(
                ticker=h.ticker,
                account_id=h.account_id,
                account_label=label,
                account_type=h.account_type,
                asset_class=primary_cls,
                market_value=round(h.market_value, 2),
                tax_efficiency_score=score,
                recommendation=rec,
                reason=reason,
            )
        )

    return items
