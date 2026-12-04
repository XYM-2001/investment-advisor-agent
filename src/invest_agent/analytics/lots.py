"""FIFO tax-lot reconstruction from transaction history for taxable holdings."""

from __future__ import annotations

from datetime import date

from invest_agent.models import Holding, Lot, Transaction

CASH_TICKERS = {"CASH", "SPAXX", "FDRXX", "FZFXX", "VMFXX", "SWVXX"}


def reconstruct_tax_lots_from_transactions(
    holdings: list[Holding],
    transactions: list[Transaction],
    as_of: date | None = None,
) -> list[Holding]:
    """Reconstruct FIFO lots on taxable holdings that lack explicit lot-level basis."""
    ref_date = as_of or date.today()

    tx_by_acct_ticker: dict[tuple[str, str], list[Transaction]] = {}
    for tx in transactions:
        if tx.tx_type not in {"buy", "sell"} or tx.shares <= 0 or not tx.ticker:
            continue
        key = (tx.account_id, tx.ticker.upper())
        tx_by_acct_ticker.setdefault(key, []).append(tx)

    for key in tx_by_acct_ticker:
        # Chronological; process buys before sells on the same date
        tx_by_acct_ticker[key].sort(
            key=lambda t: (t.tx_date, 0 if t.tx_type == "buy" else 1)
        )

    for h in holdings:
        sym = h.ticker.upper()
        if h.account_type != "taxable" or h.basis_source == "lot" or h.shares <= 0 or sym in CASH_TICKERS:
            continue

        txs = tx_by_acct_ticker.get((h.account_id, sym), [])
        if not txs:
            continue

        fifo: list[dict] = []
        for tx in txs:
            if tx.tx_type == "buy":
                fifo.append(
                    {
                        "acquired_date": tx.tx_date,
                        "shares": float(tx.shares),
                        "cost_basis_total": abs(float(tx.amount)),
                    }
                )
            elif tx.tx_type == "sell":
                to_sell = float(tx.shares)
                while to_sell > 1e-6 and fifo:
                    front = fifo[0]
                    if front["shares"] <= to_sell + 1e-6:
                        to_sell -= front["shares"]
                        fifo.pop(0)
                    else:
                        rem_ratio = (front["shares"] - to_sell) / front["shares"]
                        front["shares"] = round(front["shares"] - to_sell, 6)
                        front["cost_basis_total"] = round(front["cost_basis_total"] * rem_ratio, 2)
                        to_sell = 0.0

        fifo_shares = round(sum(item["shares"] for item in fifo), 6)
        if fifo_shares <= 0:
            continue

        tol = max(0.01, h.shares * 0.005)
        if fifo_shares > h.shares + tol:
            # Over-count (e.g., incomplete sell or split history) -> safe average-cost fallback
            continue

        reconstructed: list[Lot] = []
        if abs(fifo_shares - h.shares) <= tol:
            # Full match
            pass
        elif fifo_shares < h.shares - 0.01:
            # Residual shares bought before the 2-year transaction window
            rem_shares = round(h.shares - fifo_shares, 6)
            fifo_basis = round(sum(item["cost_basis_total"] for item in fifo), 2)
            rem_basis = (
                max(0.0, round(h.cost_basis_total - fifo_basis, 2))
                if h.cost_basis_total is not None
                else 0.0
            )
            reconstructed.append(
                Lot(
                    lot_id=f"{sym}-pre-window",
                    acquired_date=None,
                    shares=rem_shares,
                    cost_basis_total=rem_basis,
                    term="long",
                )
            )

        for idx, item in enumerate(fifo, start=1):
            acq: date = item["acquired_date"]
            term = "long" if (ref_date - acq).days > 365 else "short"
            reconstructed.append(
                Lot(
                    lot_id=f"{sym}-{acq.isoformat()}-{idx}",
                    acquired_date=acq,
                    shares=round(item["shares"], 6),
                    cost_basis_total=round(item["cost_basis_total"], 2),
                    term=term,  # type: ignore[arg-type]
                )
            )

        if reconstructed:
            h.lots = reconstructed
            h.basis_source = "lot"

    return holdings
