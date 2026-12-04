"""Pending-trade reconciliation against new snapshots and pro-forma overlay for analytics."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from invest_agent.ingest.csv_import import enrich_holding_classification
from invest_agent.models import Holding, Lot, PendingTrade, Snapshot, Transaction
from invest_agent.store import PortfolioStore


def _tx_matches_leg(tx: Transaction, leg: PendingTrade) -> bool:
    if tx.account_id != leg.account_id or tx.ticker.upper() != leg.ticker.upper():
        return False
    if tx.tx_date < leg.placed_at.date():
        return False
    if leg.action == "buy" and tx.tx_type not in {"buy", "contribution"}:
        return False
    if leg.action == "sell" and tx.tx_type != "sell":
        return False

    if leg.shares is not None and leg.shares > 0.001 and tx.shares > 0:
        tol = max(0.05, 0.15 * leg.shares)
        if abs(tx.shares - leg.shares) <= tol or tx.shares >= 0.85 * leg.shares:
            return True
    if leg.dollars is not None and leg.dollars > 0 and abs(tx.amount) > 0:
        tol = max(25.0, 0.15 * leg.dollars)
        if abs(abs(tx.amount) - leg.dollars) <= tol:
            return True
    return False


def reconcile_pending(
    store: PortfolioStore,
    snapshot: Snapshot,
    today: date | None = None,
    expiry_days: int = 7,
) -> list[str]:
    """Auto-settle pending trades once seen in synced holdings/transactions, or expire after 7 days."""
    ref_date = today or date.today()
    active = store.list_pending(statuses=("pending",))
    if not active:
        return []

    cur_holdings: dict[tuple[str, str], tuple[float, float]] = {}
    for h in snapshot.holdings:
        key = (h.account_id, h.ticker.upper())
        sh, val = cur_holdings.get(key, (0.0, 0.0))
        cur_holdings[key] = (sh + float(h.shares), val + float(h.market_value))

    now_utc = datetime.now(timezone.utc)
    notes: list[str] = []

    for leg in active:
        cur_sh, cur_val = cur_holdings.get((leg.account_id, leg.ticker.upper()), (0.0, 0.0))
        settled_reason = ""

        # 1. Transaction match
        for tx in snapshot.transactions:
            if _tx_matches_leg(tx, leg):
                settled_reason = f"Matched {tx.tx_type} transaction on {tx.tx_date.isoformat()}"
                break

        # 2. Share delta match
        if not settled_reason and leg.shares is not None and leg.shares > 0.001:
            delta_sh = (cur_sh - leg.baseline_shares) if leg.action == "buy" else (leg.baseline_shares - cur_sh)
            if delta_sh >= 0.90 * leg.shares:
                settled_reason = f"Share balance changed by {delta_sh:+.4g} sh"

        # 3. Dollar delta match (only when new position or leg >= 5% of baseline to ignore market noise)
        if not settled_reason and leg.dollars is not None and leg.dollars > 0:
            significant = leg.baseline_value <= 0 or leg.dollars >= 0.05 * leg.baseline_value
            if significant:
                delta_val = (
                    (cur_val - leg.baseline_value)
                    if leg.action == "buy"
                    else (leg.baseline_value - cur_val)
                )
                if delta_val >= 0.50 * leg.dollars:
                    settled_reason = f"Position value changed by {delta_val:+,.2f}"

        if settled_reason:
            store.update_pending_status(leg.id, "settled", reason=settled_reason, resolved_at=now_utc)
            if leg.is_contribution and leg.dollars and leg.dollars > 0:
                store.log_contribution(
                    ref_date.year,
                    leg.account_id,
                    leg.dollars,
                    note=f"Settled pending {leg.group_id} {leg.ticker}",
                )
            notes.append(
                f"Settled {leg.group_id}: {leg.action.upper()} {leg.ticker} ({settled_reason})."
            )
            continue

        age_days = (ref_date - leg.placed_at.date()).days
        if age_days >= expiry_days:
            reason = f"Not seen in sync after {expiry_days} days"
            store.update_pending_status(leg.id, "expired", reason=reason, resolved_at=now_utc)
            notes.append(
                f"Expired {leg.group_id}: {leg.action.upper()} {leg.ticker} ({reason})."
            )

    return notes


def _remove_lot_shares(
    holding: Holding, shares_to_remove: float, lot_acquired_date: date | None
) -> None:
    if not holding.lots or shares_to_remove <= 0:
        return
    ordered_indices = list(range(len(holding.lots)))
    if lot_acquired_date is not None:
        ordered_indices.sort(
            key=lambda idx: (0 if holding.lots[idx].acquired_date == lot_acquired_date else 1, idx)
        )

    rem = shares_to_remove
    updated: dict[int, Lot | None] = {}
    for idx in ordered_indices:
        lot = holding.lots[idx]
        if rem <= 1e-6:
            updated[idx] = lot
            continue
        if lot.shares <= rem + 1e-6:
            rem -= lot.shares
            updated[idx] = None
        else:
            ratio = (lot.shares - rem) / lot.shares
            updated[idx] = lot.model_copy(
                update={
                    "shares": round(lot.shares - rem, 6),
                    "cost_basis_total": round(lot.cost_basis_total * ratio, 2),
                }
            )
            rem = 0.0

    holding.lots = [
        updated[i] for i in range(len(holding.lots)) if updated.get(i) is not None
    ]  # type: ignore[misc]


def apply_pending(
    snapshot: Snapshot,
    pending_legs: list[PendingTrade],
    asset_classes_cfg: dict[str, Any],
) -> Snapshot:
    """Apply active pending trades pro-forma onto a deep copy of snapshot."""
    work = snapshot.model_copy(deep=True)
    active = [p for p in pending_legs if p.status == "pending"]
    if not active:
        return work

    acct_by_id = {a.account_id: a for a in work.accounts}

    for idx, leg in enumerate(active):
        sym = leg.ticker.upper()
        matches = [h for h in work.holdings if h.account_id == leg.account_id and h.ticker.upper() == sym]

        if leg.action == "sell":
            if not matches:
                continue
            h = matches[0]
            unit_price = h.price if h.price > 0 else (h.market_value / h.shares if h.shares > 0 else 0.0)
            if leg.shares is not None and leg.shares > 0:
                sell_shares = min(h.shares, leg.shares) if h.shares > 0 else 0.0
                sell_dollars = (
                    leg.dollars
                    if (leg.dollars is not None and leg.dollars > 0 and h.shares <= 0)
                    else (sell_shares * unit_price if unit_price > 0 else (leg.dollars or 0.0))
                )
                frac = (sell_shares / h.shares) if h.shares > 0 else (
                    min(1.0, sell_dollars / h.market_value) if h.market_value > 0 else 0.0
                )
            else:
                sell_dollars = min(h.market_value, float(leg.dollars or 0.0))
                frac = (sell_dollars / h.market_value) if h.market_value > 0 else 0.0
                sell_shares = h.shares * frac if h.shares > 0 else 0.0

            h.market_value = round(max(0.0, h.market_value - sell_dollars), 2)
            h.shares = round(max(0.0, h.shares - sell_shares), 6)
            if h.cost_basis_total is not None:
                h.cost_basis_total = round(max(0.0, h.cost_basis_total * (1.0 - frac)), 2)
            _remove_lot_shares(h, sell_shares, leg.lot_acquired_date)

            if h.market_value <= 0.01 and h.shares <= 1e-6:
                work.holdings = [item for item in work.holdings if item is not h]
            continue

        # BUY leg
        if matches:
            h = matches[0]
            unit_price = h.price if h.price > 0 else (h.market_value / h.shares if h.shares > 0 else 0.0)
            if leg.dollars is not None and leg.dollars > 0:
                buy_dollars = float(leg.dollars)
                buy_shares = (
                    float(leg.shares)
                    if (leg.shares is not None and leg.shares > 0)
                    else (buy_dollars / unit_price if unit_price > 0 else 0.0)
                )
            else:
                buy_shares = float(leg.shares or 0.0)
                buy_dollars = buy_shares * unit_price if unit_price > 0 else 0.0

            h.market_value = round(h.market_value + buy_dollars, 2)
            h.shares = round(h.shares + buy_shares, 6)
            if h.cost_basis_total is not None:
                h.cost_basis_total = round(h.cost_basis_total + buy_dollars, 2)
            if h.lots and buy_shares > 0:
                h.lots.append(
                    Lot(
                        lot_id=f"pending-{leg.group_id}-{idx}",
                        acquired_date=leg.placed_at.date(),
                        shares=round(buy_shares, 6),
                        cost_basis_total=round(buy_dollars, 2),
                        term="short",
                    )
                )
        else:
            buy_dollars = float(leg.dollars or 0.0)
            buy_shares = float(leg.shares or 0.0)
            price = (buy_dollars / buy_shares) if (buy_shares > 0 and buy_dollars > 0) else 0.0
            new_h = Holding(
                account_id=leg.account_id,
                account_type=leg.account_type,
                ticker=sym,
                name=sym,
                shares=round(buy_shares, 6),
                price=round(price, 4),
                market_value=round(buy_dollars, 2),
                cost_basis_total=round(buy_dollars, 2),
                basis_source="average",
            )
            enrich_holding_classification(new_h, asset_classes_cfg)
            work.holdings.append(new_h)

        # Synthetic buy/contribution tx so cross-account 30-day wash-sale checks see pending buys
        work.transactions.append(
            Transaction(
                tx_id=f"pending-{leg.id}-{leg.group_id}-{idx}",
                account_id=leg.account_id,
                account_type=leg.account_type,
                tx_date=leg.placed_at.date(),
                tx_type="contribution" if leg.is_contribution else "buy",
                ticker=sym,
                shares=float(leg.shares or 0.0),
                amount=round(float(leg.dollars or 0.0), 2),
                description=f"Pending {leg.group_id}: {leg.note}".strip(),
            )
        )

    # Recompute account totals from holdings
    totals_by_acct: dict[str, float] = {}
    for h in work.holdings:
        totals_by_acct[h.account_id] = totals_by_acct.get(h.account_id, 0.0) + h.market_value
    for acct in work.accounts:
        acct.total_value = round(totals_by_acct.get(acct.account_id, 0.0), 2)
    # Ensure any referenced account_id without Account entry doesn't crash
    _ = acct_by_id
    return work
