"""Build the complete deterministic AnalysisBundle from a Snapshot and Config."""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

from invest_agent.analytics.allocation import compute_allocation
from invest_agent.analytics.asset_location import compute_asset_location
from invest_agent.analytics.contributions import compute_contributions
from invest_agent.analytics.costs import compute_costs_and_risks
from invest_agent.analytics.k401_mix import compute_401k_target_mix
from invest_agent.analytics.lots import reconstruct_tax_lots_from_transactions
from invest_agent.analytics.pending import apply_pending
from invest_agent.analytics.rebalance import compute_rebalance_plan
from invest_agent.analytics.tlh import scan_tlh_opportunities
from invest_agent.models import AnalysisBundle, PendingTrade, Snapshot


def build_analysis_bundle(
    snapshot: Snapshot,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    tax_limits_cfg: dict[str, Any],
    as_of: date | None = None,
    market_context: dict[str, dict] | None = None,
    pending_trades: list[PendingTrade] | None = None,
    pending_notes: list[str] | None = None,
    contributions_logged: dict[str, float] | None = None,
) -> AnalysisBundle:
    ref_date = as_of or date.today()
    tickers_cfg = asset_classes_cfg.get("tickers") or {}

    work_snap = snapshot.model_copy(deep=True)
    # Reconstruct FIFO tax lots on the settled snapshot BEFORE applying pending pro-forma trades.
    reconstruct_tax_lots_from_transactions(
        work_snap.holdings, work_snap.transactions, as_of=ref_date
    )

    all_pending = list(pending_trades or [])
    active_pending = [p for p in all_pending if p.status == "pending"]
    if active_pending:
        work_snap = apply_pending(work_snap, active_pending, asset_classes_cfg)

    work_profile = copy.deepcopy(profile)
    if contributions_logged or any(p.is_contribution for p in active_pending):
        accts_cfg = work_profile.get("accounts") or {}
        for acct_id, cfg in accts_cfg.items():
            extra = float((contributions_logged or {}).get(acct_id, 0.0)) + sum(
                float(p.dollars or 0.0)
                for p in active_pending
                if p.account_id == acct_id and p.is_contribution
            )
            if extra > 0:
                cfg["ytd_contributions"] = float(cfg.get("ytd_contributions", 0.0)) + extra

    allocation = compute_allocation(work_snap, work_profile, asset_classes_cfg)
    rebalance = compute_rebalance_plan(work_snap, allocation, work_profile, asset_classes_cfg)
    k401_mix = compute_401k_target_mix(work_snap, allocation, rebalance, work_profile, asset_classes_cfg)
    asset_loc = compute_asset_location(work_snap)
    tlh = scan_tlh_opportunities(work_snap, work_profile, asset_classes_cfg, as_of=ref_date)
    costs = compute_costs_and_risks(work_snap, work_profile, asset_classes_cfg)
    contribs = compute_contributions(work_snap, work_profile, tax_limits_cfg, as_of=ref_date)

    non_index: set[str] = set()
    for h in work_snap.holdings:
        sym = h.ticker.upper()
        info = tickers_cfg.get(sym) or {}
        mix = h.asset_class_mix or (info.get("mix") or {})
        is_broad = h.is_broad_index or bool(info.get("is_broad_index", False))
        if not is_broad and mix.get("cash", 0.0) < 1.0:
            non_index.add(sym)

    watchlist = [str(t).upper() for t in (work_profile.get("watchlist") or [])]

    return AnalysisBundle(
        as_of=ref_date.isoformat(),
        total_portfolio_value=allocation.total_portfolio_value,
        allocation=allocation,
        rebalance=rebalance,
        k401_target_mix=k401_mix,
        asset_location=asset_loc,
        tlh_opportunities=tlh,
        costs=costs,
        contributions=contribs,
        non_index_tickers=sorted(non_index),
        watchlist_tickers=sorted(set(watchlist)),
        market_context=market_context or {},
        pending_trades=all_pending,
        pending_notes=list(pending_notes or []),
    )
