"""401(k) target fund mix: the 401(k) acts as the household balancer toward the target allocation."""

from __future__ import annotations

from typing import Any

from invest_agent.models import (
    AllocationResult,
    K401FundTarget,
    K401TargetMix,
    RebalancePlan,
    Snapshot,
)


def _largest_remainder(weights: dict[str, float], total: int = 100) -> dict[str, int]:
    """Round non-negative weights (summing to ~1.0) to whole numbers that sum to exactly `total`."""
    wsum = sum(weights.values())
    if wsum <= 0:
        return {k: 0 for k in weights}
    raw = {k: v / wsum * total for k, v in weights.items()}
    floors = {k: int(v) for k, v in raw.items()}
    remainder = total - sum(floors.values())
    order = sorted(raw, key=lambda k: raw[k] - floors[k], reverse=True)
    for k in order[:remainder]:
        floors[k] += 1
    return floors


def _fund_split_for_class(
    asset_class: str,
    acct_cfg: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> dict[str, float]:
    """Return {ticker: weight} for a class, from profile fund_split or equal split of pure funds."""
    configured = (acct_cfg.get("fund_split") or {}).get(asset_class)
    if configured:
        split = {str(t): float(w) for t, w in configured.items() if float(w) > 0}
        total = sum(split.values())
        if total > 0:
            return {t: w / total for t, w in split.items()}

    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    pure = [
        str(sym)
        for sym in (acct_cfg.get("fund_menu") or [])
        if ((tickers_cfg.get(str(sym).upper()) or {}).get("mix") or {}).get(asset_class, 0.0) >= 0.99
    ]
    if not pure:
        return {}
    return {t: 1.0 / len(pure) for t in pure}


def compute_401k_target_mix(
    snapshot: Snapshot,
    allocation: AllocationResult,
    rebalance: RebalancePlan,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> K401TargetMix | None:
    target_alloc = {
        str(k): float(v) for k, v in (profile.get("target_allocation") or {}).items() if float(v) > 0
    }
    k_acct = next((a for a in allocation.by_account if a.account_type == "401k"), None)
    if not target_alloc or k_acct is None or k_acct.total_value <= 0:
        return None

    acct_cfg = (profile.get("accounts") or {}).get(k_acct.account_id) or {}
    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    household_by_class = {row.asset_class: row.dollars for row in allocation.household}

    # Planned idle-cash + new-contribution buys per class, split into 401(k) vs everywhere else
    new_outside: dict[str, float] = {}
    new_401k = 0.0
    for t in rebalance.trades:
        if t.step not in {"idle_cash", "new_contribution"} or t.action != "buy":
            continue
        if t.account_id == k_acct.account_id:
            if t.step == "new_contribution":
                new_401k += t.dollars
        else:
            new_outside[t.asset_class] = new_outside.get(t.asset_class, 0.0) + t.dollars

    k_total = k_acct.total_value + new_401k
    household_total = allocation.total_portfolio_value + rebalance.planned_new_contributions_total

    needs: dict[str, float] = {}
    for cls, tgt in target_alloc.items():
        outside = (
            household_by_class.get(cls, 0.0)
            - k_acct.by_asset_class.get(cls, 0.0)
            + new_outside.get(cls, 0.0)
        )
        needs[cls] = max(0.0, tgt * household_total - outside)

    need_sum = sum(needs.values())
    if need_sum > 0:
        class_dollars = {cls: v / need_sum * k_total for cls, v in needs.items()}
    else:
        tsum = sum(target_alloc.values())
        class_dollars = {cls: tgt / tsum * k_total for cls, tgt in target_alloc.items()}
    class_target_pcts = {cls: round(v / k_total * 100.0, 2) for cls, v in class_dollars.items()}

    # Fund-level weights (fraction of the whole 401(k))
    fund_weights: dict[str, float] = {}
    fund_class: dict[str, str] = {}
    for cls, dollars in class_dollars.items():
        for ticker, w in _fund_split_for_class(cls, acct_cfg, asset_classes_cfg).items():
            fund_weights[ticker] = fund_weights.get(ticker, 0.0) + dollars / k_total * w
            fund_class[ticker] = cls
    if not fund_weights:
        return None

    pcts = _largest_remainder(fund_weights, 100)

    held: dict[str, float] = {}
    held_name: dict[str, str] = {}
    held_class: dict[str, str] = {}
    for h in snapshot.holdings:
        if h.account_id != k_acct.account_id or h.market_value <= 0:
            continue
        held[h.ticker] = held.get(h.ticker, 0.0) + h.market_value
        held_name[h.ticker] = h.name
        if h.asset_class_mix:
            held_class[h.ticker] = max(h.asset_class_mix.items(), key=lambda kv: kv[1])[0]

    funds: list[K401FundTarget] = []
    for ticker in dict.fromkeys([*pcts.keys(), *held.keys()]):
        target_pct = pcts.get(ticker, 0)
        current = held.get(ticker, 0.0)
        target_dollars = round(target_pct / 100.0 * k_total, 2)
        info = tickers_cfg.get(ticker.upper()) or {}
        funds.append(
            K401FundTarget(
                ticker=ticker,
                name=str(info.get("name") or held_name.get(ticker) or ticker),
                asset_class=fund_class.get(ticker) or held_class.get(ticker) or "unclassified",
                current_dollars=round(current, 2),
                current_pct=round(current / k_acct.total_value * 100.0, 1),
                target_pct=target_pct,
                target_dollars=target_dollars,
                change_dollars=round(target_dollars - current, 2),
            )
        )
    funds.sort(key=lambda f: (-f.target_pct, -f.current_dollars))

    return K401TargetMix(
        account_label=k_acct.label,
        total_value=round(k_total, 2),
        class_target_pcts=class_target_pcts,
        funds=funds,
    )
