"""Action catalog: stable IDs (T1, T2, ..., H1) for proposed trades and TLH moves."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from invest_agent.models import AnalysisBundle, PendingTrade
from invest_agent.store import PortfolioStore


def _pretty_account(account_type: str, fallback: str = "") -> str:
    return {
        "taxable": "Fidelity Taxable",
        "roth_ira": "Vanguard Roth IRA",
        "401k": "Vanguard 401(k)",
    }.get(account_type, fallback or account_type)


def build_action_catalog(bundle: AnalysisBundle) -> list[dict[str, Any]]:
    """Assign T1..Tn to rebalance actions (pairing consecutive same-account swaps) and H1..Hm to actionable TLH."""
    catalog: list[dict[str, Any]] = []
    trades = bundle.rebalance.trades
    i = 0
    t_num = 1
    while i < len(trades):
        t = trades[i]
        acct_name = _pretty_account(t.account_type, t.account_label)
        paired = False
        if (
            t.step in {"tax_advantaged_swap", "taxable_sell_last_resort"}
            and t.action == "sell"
            and i + 1 < len(trades)
        ):
            nxt = trades[i + 1]
            if (
                nxt.step == t.step
                and nxt.account_id == t.account_id
                and nxt.action == "buy"
                and abs(nxt.dollars - t.dollars) <= 0.01
            ):
                aid = f"T{t_num}"
                t_num += 1
                catalog.append(
                    {
                        "id": aid,
                        "kind": "rebalance_swap",
                        "trade_indices": [i, i + 1],
                        "summary": (
                            f"SWAP ${t.dollars:,.2f} in {acct_name}: "
                            f"SELL {t.suggested_ticker} -> BUY {nxt.suggested_ticker}"
                        ),
                        "legs": [
                            {
                                "account_id": t.account_id,
                                "account_label": t.account_label,
                                "account_type": t.account_type,
                                "action": "sell",
                                "ticker": t.suggested_ticker,
                                "dollars": t.dollars,
                                "shares": None,
                                "lot_acquired_date": None,
                                "is_contribution": False,
                            },
                            {
                                "account_id": nxt.account_id,
                                "account_label": nxt.account_label,
                                "account_type": nxt.account_type,
                                "action": "buy",
                                "ticker": nxt.suggested_ticker,
                                "dollars": nxt.dollars,
                                "shares": None,
                                "lot_acquired_date": None,
                                "is_contribution": False,
                            },
                        ],
                    }
                )
                i += 2
                paired = True

        if not paired:
            aid = f"T{t_num}"
            t_num += 1
            is_contrib = t.step == "new_contribution"
            if is_contrib:
                kind = "rebalance_contribution"
                suffix = " (new contribution)"
            elif t.step == "idle_cash":
                kind = "rebalance_idle_cash"
                suffix = " (idle cash)"
            else:
                kind = "rebalance_single"
                suffix = ""
            catalog.append(
                {
                    "id": aid,
                    "kind": kind,
                    "trade_indices": [i],
                    "summary": f"{t.action.upper()} ${t.dollars:,.2f} of {t.suggested_ticker} in {acct_name}{suffix}",
                    "legs": [
                        {
                            "account_id": t.account_id,
                            "account_label": t.account_label,
                            "account_type": t.account_type,
                            "action": t.action,
                            "ticker": t.suggested_ticker,
                            "dollars": t.dollars,
                            "shares": None,
                            "lot_acquired_date": None,
                            "is_contribution": is_contrib,
                        }
                    ],
                }
            )
            i += 1

    h_num = 1
    for idx, opp in enumerate(bundle.tlh_opportunities):
        if opp.wash_sale_risk:
            continue
        aid = f"H{h_num}"
        h_num += 1
        acct_name = _pretty_account("taxable", opp.account_label)
        lot_dt = opp.acquired_date.isoformat() if opp.acquired_date else None
        sub = opp.substitutes[0] if opp.substitutes else None
        legs: list[dict[str, Any]] = [
            {
                "account_id": opp.account_id,
                "account_label": opp.account_label,
                "account_type": "taxable",
                "action": "sell",
                "ticker": opp.ticker,
                "dollars": opp.market_value,
                "shares": opp.shares,
                "lot_acquired_date": lot_dt,
                "is_contribution": False,
            }
        ]
        if sub:
            legs.append(
                {
                    "account_id": opp.account_id,
                    "account_label": opp.account_label,
                    "account_type": "taxable",
                    "action": "buy",
                    "ticker": sub,
                    "dollars": opp.market_value,
                    "shares": None,
                    "lot_acquired_date": None,
                    "is_contribution": False,
                }
            )
        summary = f"TLH SELL {opp.shares:.4g} sh {opp.ticker} (${opp.market_value:,.2f}) in {acct_name}"
        if sub:
            summary += f" -> BUY {sub}"
        catalog.append(
            {
                "id": aid,
                "kind": "tlh",
                "tlh_index": idx,
                "summary": summary,
                "legs": legs,
            }
        )

    return catalog


def action_id_map(bundle: AnalysisBundle) -> tuple[dict[int, str], dict[int, str]]:
    """Return (rebalance_trade_idx -> id, tlh_idx -> id) for rendering tables and bullets."""
    reb_map: dict[int, str] = {}
    tlh_map: dict[int, str] = {}
    for item in build_action_catalog(bundle):
        aid = item["id"]
        for tidx in item.get("trade_indices") or []:
            reb_map[int(tidx)] = aid
        if "tlh_index" in item:
            tlh_map[int(item["tlh_index"])] = aid
    return reb_map, tlh_map


def write_action_catalog(reports_dir: Path, bundle: AnalysisBundle) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / "latest_actions.json"
    payload = {
        "as_of": bundle.as_of,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "actions": build_action_catalog(bundle),
    }
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out


def load_action_catalog(reports_dir: Path) -> list[dict[str, Any]]:
    path = reports_dir / "latest_actions.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("actions") or [])


def record_actions_by_ids(
    reports_dir: Path,
    store: PortfolioStore,
    action_ids: list[str],
    fallback_bundle: AnalysisBundle | None = None,
) -> list[PendingTrade]:
    """Look up action IDs (e.g. T1, H1) and store their legs as pending trades with raw snapshot baselines."""
    catalog = load_action_catalog(reports_dir)
    if not catalog and fallback_bundle is not None:
        catalog = build_action_catalog(fallback_bundle)
    if not catalog:
        raise ValueError("No action catalog found. Run `invest-agent analyze` or generate a digest/report first.")

    by_id = {str(item["id"]).upper(): item for item in catalog}
    snap = store.latest_snapshot()
    baselines: dict[tuple[str, str], tuple[float, float]] = {}
    if snap is not None:
        for h in snap.holdings:
            key = (h.account_id, h.ticker.upper())
            sh, val = baselines.get(key, (0.0, 0.0))
            baselines[key] = (sh + float(h.shares), val + float(h.market_value))

    now = datetime.now(timezone.utc)
    to_save: list[PendingTrade] = []
    for raw_id in action_ids:
        key_id = raw_id.strip().upper()
        item = by_id.get(key_id)
        if not item:
            avail = ", ".join(by_id.keys()) or "none"
            raise ValueError(f"Unknown action ID '{raw_id}'. Available IDs: {avail}")
        for leg in item["legs"]:
            b_sh, b_val = baselines.get((leg["account_id"], str(leg["ticker"]).upper()), (0.0, 0.0))
            lot_dt = leg.get("lot_acquired_date")
            to_save.append(
                PendingTrade(
                    group_id=str(item["id"]),
                    account_id=str(leg["account_id"]),
                    account_label=str(leg.get("account_label") or ""),
                    account_type=leg["account_type"],
                    action=leg["action"],
                    ticker=str(leg["ticker"]).upper(),
                    dollars=leg.get("dollars"),
                    shares=leg.get("shares"),
                    lot_acquired_date=lot_dt,
                    is_contribution=bool(leg.get("is_contribution", False)),
                    note=str(item.get("summary") or ""),
                    placed_at=now,
                    baseline_shares=round(b_sh, 6),
                    baseline_value=round(b_val, 2),
                    status="pending",
                )
            )
    return store.add_pending_legs(to_save)
