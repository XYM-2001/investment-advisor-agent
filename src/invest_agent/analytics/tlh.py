"""Deterministic Tax-Loss Harvesting (TLH) scanner with cross-account 30-day wash-sale check."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from invest_agent.models import Holding, Snapshot, TLHOpportunity


def find_tlh_substitutes(
    ticker: str, asset_classes_cfg: dict[str, Any]
) -> list[str]:
    """Return tickers in same tlh_group with a DIFFERENT index_family (not substantially identical)."""
    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    sym = ticker.upper()
    info = tickers_cfg.get(sym)
    if not info:
        return []
    group = info.get("tlh_group")
    fam = info.get("index_family")
    if not group or not fam:
        return []
    subs = [
        cand
        for cand, cinfo in tickers_cfg.items()
        if cand != sym
        and cinfo.get("tlh_group") == group
        and cinfo.get("index_family")
        and cinfo.get("index_family") != fam
    ]
    return sorted(subs)


def check_wash_sale_risk(
    ticker: str,
    snapshot: Snapshot,
    asset_classes_cfg: dict[str, Any],
    as_of: date | None = None,
) -> tuple[bool, list[str]]:
    """Check buys/contributions across ALL accounts (incl. 401k/IRA) within +-30 days."""
    ref_date = as_of or date.today()
    window_start = ref_date - timedelta(days=30)
    window_end = ref_date + timedelta(days=30)

    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    sym = ticker.upper()
    target_family = (tickers_cfg.get(sym) or {}).get("index_family")

    acct_labels = {a.account_id: a.label for a in snapshot.accounts}
    reasons: list[str] = []

    for tx in snapshot.transactions:
        if tx.tx_type not in {"buy", "contribution"}:
            continue
        if not (window_start <= tx.tx_date <= window_end):
            continue
        tx_sym = tx.ticker.upper()
        if not tx_sym:
            continue
        tx_family = (tickers_cfg.get(tx_sym) or {}).get("index_family")
        is_identical = tx_sym == sym or (
            target_family is not None and tx_family == target_family
        )
        if is_identical:
            label = acct_labels.get(tx.account_id, tx.account_id)
            reasons.append(
                f"{tx.tx_type} of {tx_sym} in {label} ({tx.account_type}) on {tx.tx_date.isoformat()} within +-30 days"
            )

    return (len(reasons) > 0), reasons


def scan_tlh_opportunities(
    snapshot: Snapshot,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    as_of: date | None = None,
) -> list[TLHOpportunity]:
    tlh_cfg = profile.get("tlh") or {}
    min_loss_dollars = float(tlh_cfg.get("min_loss_dollars", 1000.0))
    min_loss_pct = float(tlh_cfg.get("min_loss_pct", 5.0))
    acct_labels = {a.account_id: a.label for a in snapshot.accounts}

    opportunities: list[TLHOpportunity] = []

    for h in snapshot.holdings:
        if h.account_type != "taxable":
            continue
        if h.ticker.upper() in {"CASH", "SPAXX", "FDRXX", "FZFXX", "VMFXX", "SWVXX"}:
            continue

        acct_label = acct_labels.get(h.account_id, h.account_id)
        subs = find_tlh_substitutes(h.ticker, asset_classes_cfg)
        wash_risk, wash_reasons = check_wash_sale_risk(
            h.ticker, snapshot, asset_classes_cfg, as_of=as_of
        )

        if h.lots and h.shares > 0:
            unit_price = h.price if h.price > 0 else (h.market_value / h.shares)
            losing_lots: list[tuple[Any, float, float, float]] = []
            for lot in h.lots:
                lot_val = round(lot.shares * unit_price, 2)
                loss = round(lot.cost_basis_total - lot_val, 2)
                if loss < 50.0 or lot.cost_basis_total <= 0:
                    continue
                loss_pct = round((loss / lot.cost_basis_total) * 100.0, 2)
                if loss_pct >= min_loss_pct:
                    losing_lots.append((lot, lot_val, loss, loss_pct))

            total_losing_dollars = sum(item[2] for item in losing_lots)
            for lot, lot_val, loss, loss_pct in losing_lots:
                if loss >= min_loss_dollars or total_losing_dollars >= min_loss_dollars:
                    if lot.acquired_date is None:
                        basis_note = "pre-2yr lot (long-term)"
                    else:
                        basis_note = f"lot-level ({lot.term}-term)"
                    opportunities.append(
                        TLHOpportunity(
                            account_id=h.account_id,
                            account_label=acct_label,
                            ticker=h.ticker,
                            lot_id=lot.lot_id,
                            acquired_date=lot.acquired_date,
                            shares=lot.shares,
                            market_value=lot_val,
                            cost_basis_total=lot.cost_basis_total,
                            unrealized_loss_dollars=loss,
                            unrealized_loss_pct=loss_pct,
                            term=lot.term,
                            basis_note=basis_note,
                            substitutes=subs,
                            wash_sale_risk=wash_risk,
                            wash_sale_reasons=wash_reasons,
                        )
                    )
        elif h.cost_basis_total is not None and h.cost_basis_total > 0:
            loss = round(h.cost_basis_total - h.market_value, 2)
            if loss <= 0:
                continue
            loss_pct = round((loss / h.cost_basis_total) * 100.0, 2)
            threshold = max(min_loss_dollars, h.cost_basis_total * (min_loss_pct / 100.0))
            if loss >= threshold:
                opportunities.append(
                    TLHOpportunity(
                        account_id=h.account_id,
                        account_label=acct_label,
                        ticker=h.ticker,
                        shares=h.shares,
                        market_value=round(h.market_value, 2),
                        cost_basis_total=round(h.cost_basis_total, 2),
                        unrealized_loss_dollars=loss,
                        unrealized_loss_pct=loss_pct,
                        basis_note="average-cost estimate",
                        substitutes=subs,
                        wash_sale_risk=wash_risk,
                        wash_sale_reasons=wash_reasons,
                    )
                )

    opportunities.sort(key=lambda o: o.unrealized_loss_dollars, reverse=True)
    return opportunities
