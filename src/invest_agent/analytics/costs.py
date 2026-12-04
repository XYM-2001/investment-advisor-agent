"""Portfolio cost, overlap, cash drag, and IPS concentration checks."""

from __future__ import annotations

from typing import Any

from invest_agent.models import CostAnalysis, Snapshot


def compute_costs_and_risks(
    snapshot: Snapshot,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> CostAnalysis:
    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    total_val = sum(h.market_value for h in snapshot.holdings)

    weighted_er_num = 0.0
    cash_dollars = 0.0
    ticker_totals: dict[str, float] = {}
    tlh_group_tickers: dict[str, set[str]] = {}
    non_index_tickers: dict[str, float] = {}

    for h in snapshot.holdings:
        sym = h.ticker.upper()
        ticker_totals[sym] = ticker_totals.get(sym, 0.0) + h.market_value
        info = tickers_cfg.get(sym) or {}
        er = h.expense_ratio if h.expense_ratio is not None else info.get("expense_ratio")
        if er is not None:
            weighted_er_num += h.market_value * float(er)

        mix = h.asset_class_mix or (info.get("mix") or {})
        cash_dollars += h.market_value * float(mix.get("cash", 0.0))

        grp = info.get("tlh_group")
        if grp:
            tlh_group_tickers.setdefault(str(grp), set()).add(sym)

        is_broad = h.is_broad_index or bool(info.get("is_broad_index", False))
        if not is_broad and mix.get("cash", 0.0) < 1.0:
            non_index_tickers[sym] = non_index_tickers.get(sym, 0.0) + h.market_value

    weighted_er = round((weighted_er_num / total_val) if total_val > 0 else 0.0, 6)
    annual_fee = round(weighted_er_num, 2)
    cash_dollars = round(cash_dollars, 2)
    cash_pct = round(((cash_dollars / total_val) * 100.0) if total_val > 0 else 0.0, 2)
    cash_drag_flag = cash_pct > 5.0

    overlap_notes: list[str] = []
    for grp, syms in sorted(tlh_group_tickers.items()):
        if len(syms) > 1:
            overlap_notes.append(
                f"Multiple funds in group '{grp}': {', '.join(sorted(syms))} (fine across accounts or TLH pairs, check if unintended overlap)"
            )
    if ("us_total" in tlh_group_tickers) and ("us_large" in tlh_group_tickers):
        overlap_notes.append(
            f"US Total Market ({', '.join(sorted(tlh_group_tickers['us_total']))}) overlaps heavily (~85%) with S&P 500/Large Cap ({', '.join(sorted(tlh_group_tickers['us_large']))})."
        )

    concentrations: list[dict[str, float | str]] = []
    ips_violations: list[str] = []
    for sym, val in sorted(non_index_tickers.items(), key=lambda kv: kv[1], reverse=True):
        pct = round(((val / total_val) * 100.0) if total_val > 0 else 0.0, 2)
        if pct > 5.0:
            concentrations.append({"ticker": sym, "dollars": round(val, 2), "pct": pct})
            ips_violations.append(
                f"Single non-index holding {sym} is {pct:.2f}% of total portfolio (> 5.0% IPS cap)."
            )

    if weighted_er > 0.0015:
        ips_violations.append(
            f"Weighted expense ratio {weighted_er*100:.3f}% exceeds 0.15% target."
        )

    return CostAnalysis(
        weighted_expense_ratio=weighted_er,
        annual_fee_dollars=annual_fee,
        cash_dollars=cash_dollars,
        cash_pct=cash_pct,
        cash_drag_flag=cash_drag_flag,
        overlap_notes=overlap_notes,
        single_stock_concentrations=concentrations,
        ips_violations=ips_violations,
    )
