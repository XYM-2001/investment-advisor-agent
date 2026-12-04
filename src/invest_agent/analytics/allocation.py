"""Household and per-account asset allocation with target-date decomposition and 5/25 drift bands."""

from __future__ import annotations

from typing import Any

from invest_agent.models import (
    AccountAllocation,
    AllocationResult,
    AssetClassAllocation,
    Holding,
    Snapshot,
)


def compute_allocation(
    snapshot: Snapshot,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> AllocationResult:
    target_alloc: dict[str, float] = {
        str(k): float(v) for k, v in (profile.get("target_allocation") or {}).items()
    }
    bands = profile.get("rebalance_bands") or {}
    abs_band_pct = float(bands.get("absolute_pct", 5.0))
    rel_band_pct = float(bands.get("relative_pct", 25.0))

    tickers_cfg = asset_classes_cfg.get("tickers") or {}

    household_dollars: dict[str, float] = {k: 0.0 for k in target_alloc}
    acct_dollars: dict[str, dict[str, float]] = {}
    acct_totals: dict[str, float] = {}
    unclassified: set[str] = set()

    for h in snapshot.holdings:
        mix = h.asset_class_mix
        if not mix:
            info = tickers_cfg.get(h.ticker.upper())
            if info and info.get("mix"):
                mix = {str(k): float(v) for k, v in info["mix"].items()}
            else:
                mix = {"unclassified": 1.0}
                unclassified.add(h.ticker.upper())
        elif "unclassified" in mix:
            unclassified.add(h.ticker.upper())

        acct_totals[h.account_id] = acct_totals.get(h.account_id, 0.0) + h.market_value
        acct_map = acct_dollars.setdefault(h.account_id, {})
        for cls_name, weight in mix.items():
            amt = h.market_value * float(weight)
            household_dollars[cls_name] = household_dollars.get(cls_name, 0.0) + amt
            acct_map[cls_name] = acct_map.get(cls_name, 0.0) + amt

    total_value = round(sum(household_dollars.values()), 2)

    # Order: target keys first, then any extra classes (e.g. cash, reit, unclassified)
    ordered_classes = list(target_alloc.keys()) + [
        k for k in sorted(household_dollars.keys()) if k not in target_alloc
    ]

    household_rows: list[AssetClassAllocation] = []
    for cls_name in ordered_classes:
        dollars = round(household_dollars.get(cls_name, 0.0), 2)
        actual_pct = (dollars / total_value) if total_value > 0 else 0.0
        target_pct = target_alloc.get(cls_name, 0.0)
        abs_drift_pct = round((actual_pct - target_pct) * 100.0, 2)
        if target_pct > 0:
            rel_drift_pct = round(((actual_pct - target_pct) / target_pct) * 100.0, 2)
        else:
            rel_drift_pct = None

        out_of_band = False
        if total_value > 0:
            if abs(abs_drift_pct) >= abs_band_pct:
                out_of_band = True
            elif rel_drift_pct is not None and abs(rel_drift_pct) >= rel_band_pct:
                out_of_band = True

        household_rows.append(
            AssetClassAllocation(
                asset_class=cls_name,
                dollars=dollars,
                actual_pct=round(actual_pct * 100.0, 2),
                target_pct=round(target_pct * 100.0, 2),
                abs_drift_pct=abs_drift_pct,
                rel_drift_pct=rel_drift_pct,
                out_of_band=out_of_band,
            )
        )

    acct_meta = {a.account_id: a for a in snapshot.accounts}
    by_account: list[AccountAllocation] = []
    for acct_id in sorted(acct_meta.keys() | acct_totals.keys()):
        meta = acct_meta.get(acct_id)
        by_account.append(
            AccountAllocation(
                account_id=acct_id,
                label=meta.label if meta else acct_id,
                account_type=meta.account_type if meta else "taxable",
                total_value=round(acct_totals.get(acct_id, 0.0), 2),
                by_asset_class={
                    k: round(v, 2) for k, v in sorted((acct_dollars.get(acct_id) or {}).items())
                },
            )
        )

    return AllocationResult(
        total_portfolio_value=total_value,
        household=household_rows,
        by_account=by_account,
        unclassified_tickers=sorted(unclassified),
    )
