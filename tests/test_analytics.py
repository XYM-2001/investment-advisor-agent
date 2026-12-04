"""Tests for deterministic portfolio analytics: allocation, rebalance, TLH, wash-sales, limits."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from invest_agent.analytics.allocation import compute_allocation
from invest_agent.analytics.asset_location import compute_asset_location
from invest_agent.analytics.contributions import compute_contributions
from invest_agent.analytics.costs import compute_costs_and_risks
from invest_agent.analytics.rebalance import compute_rebalance_plan
from invest_agent.analytics.tlh import find_tlh_substitutes, scan_tlh_opportunities
from invest_agent.config import load_settings
from invest_agent.ingest.csv_import import (
    enrich_holding_classification,
    import_csv_file,
)
from invest_agent.models import Account, Holding, Snapshot, Transaction

FIXTURES = Path(__file__).parent / "fixtures"


def _build_fixture_snapshot() -> Snapshot:
    settings = load_settings()
    accounts: list[Account] = []
    holdings: list[Holding] = []
    txs: list[Transaction] = []

    for csv_name, acct_id in [
        ("fidelity_positions.csv", "fidelity-taxable"),
        ("vanguard_roth.csv", "vanguard-roth"),
        ("vanguard_401k.csv", "vanguard-401k"),
    ]:
        res = import_csv_file(
            FIXTURES / csv_name, acct_id, settings.profile, settings.asset_classes
        )
        acct, h, t = res[acct_id]
        if acct:
            accounts.append(acct)
        holdings.extend(h)
        txs.extend(t)

    hist = import_csv_file(
        FIXTURES / "fidelity_history.csv",
        "fidelity-taxable",
        settings.profile,
        settings.asset_classes,
    )
    txs.extend(hist["fidelity-taxable"][2])

    return Snapshot(
        snapshot_id="test-snap",
        created_at=datetime.now(timezone.utc),
        source="test",
        accounts=accounts,
        holdings=holdings,
        transactions=txs,
    )


def test_target_date_decomposition_and_drift():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    alloc = compute_allocation(snap, settings.profile, settings.asset_classes)

    assert alloc.total_portfolio_value == 248500.0
    by_cls = {r.asset_class: r for r in alloc.household}
    # VFFVX ($11,000) splits 54% us_stock ($5,940), 36% intl ($3,960), 10% bonds ($1,100)
    expected_us = 56000.0 + 40500.0 + 5940.0 + 75000.0
    expected_intl = 29000.0 + 3960.0 + 16000.0
    expected_bonds = 1100.0 + 19000.0
    assert by_cls["us_stock"].dollars == expected_us
    assert by_cls["intl_stock"].dollars == expected_intl
    assert by_cls["bonds"].dollars == expected_bonds
    assert by_cls["cash"].dollars == 2000.0
    # us_stock ~71.4% vs 60% target -> >5% abs drift -> out_of_band
    assert by_cls["us_stock"].out_of_band is True
    # bonds ~8.09% vs 15% target -> -6.91% abs drift -> out_of_band
    assert by_cls["bonds"].out_of_band is True


def test_rebalance_contributions_first_then_tax_advantaged_reconciles():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    alloc = compute_allocation(snap, settings.profile, settings.asset_classes)
    plan = compute_rebalance_plan(snap, alloc, settings.profile, settings.asset_classes)

    assert plan.rebalance_triggered is True
    assert plan.planned_new_contributions_total == 44000.0
    # Exact reconciliation of post-rebalance totals vs (current + planned contributions)
    assert abs(plan.reconciliation_error_dollars) <= 0.10
    steps = [t.step for t in plan.trades]
    assert "new_contribution" in steps
    # Ensure no taxable sells happen when tax-advantaged swaps + contributions resolve drift
    assert "taxable_sell_last_resort" not in steps


def test_tlh_substitutes_not_substantially_identical():
    settings = load_settings()
    vti_subs = find_tlh_substitutes("VTI", settings.asset_classes)
    assert "VTSAX" not in vti_subs  # same CRSP index family!
    assert "ITOT" in vti_subs
    assert "SCHB" in vti_subs

    vxus_subs = find_tlh_substitutes("VXUS", settings.asset_classes)
    assert "VTIAX" not in vxus_subs  # same FTSE Global ex US index family!
    assert "IXUS" in vxus_subs


def test_tlh_average_cost_and_cross_account_wash_sale():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    # VXUS in taxable has $3,500 loss (10.77%) on average cost basis; no VXUS/FTSE buys
    opps = scan_tlh_opportunities(
        snap, settings.profile, settings.asset_classes, as_of=date(2026, 11, 20)
    )
    assert len(opps) == 1
    assert opps[0].ticker == "VXUS"
    assert opps[0].basis_note == "average-cost estimate"
    assert opps[0].unrealized_loss_dollars == 3500.0
    assert opps[0].wash_sale_risk is False

    # Now add a taxable loss on VTI -> Roth IRA bought VTSAX (same index_family) on 2026-11-12 -> wash sale risk!
    for h in snap.holdings:
        if h.account_id == "fidelity-taxable" and h.ticker == "VTI":
            h.cost_basis_total = 65000.0  # $9,000 loss
    opps2 = scan_tlh_opportunities(
        snap, settings.profile, settings.asset_classes, as_of=date(2026, 11, 20)
    )
    vti_opp = next(o for o in opps2 if o.ticker == "VTI")
    assert vti_opp.wash_sale_risk is True
    assert any("Roth IRA" in r and "VTSAX" in r for r in vti_opp.wash_sale_reasons)


def test_asset_location_and_costs():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    # Add a taxable bond holding + concentrated single stock to verify flags
    snap.holdings.append(
        enrich_holding_classification(
            Holding(
                account_id="fidelity-taxable",
                account_type="taxable",
                ticker="BND",
                market_value=10000.0,
            ),
            settings.asset_classes,
        )
    )
    snap.holdings.append(
        enrich_holding_classification(
            Holding(
                account_id="fidelity-taxable",
                account_type="taxable",
                ticker="NVDA",
                market_value=30000.0,
            ),
            settings.asset_classes,
        )
    )
    loc = compute_asset_location(snap)
    bnd_loc = next(i for i in loc if i.ticker == "BND")
    assert "401k" in bnd_loc.recommendation

    costs = compute_costs_and_risks(snap, settings.profile, settings.asset_classes)
    assert costs.weighted_expense_ratio < 0.001
    assert len(costs.single_stock_concentrations) == 1
    assert costs.single_stock_concentrations[0]["ticker"] == "NVDA"
    assert any("NVDA" in v for v in costs.ips_violations)


def test_2026_contribution_limits_and_magi_flag():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    profile = dict(settings.profile)
    profile["magi_estimate"] = 175000  # above 2026 single phase-out end ($168,000)
    statuses = compute_contributions(
        snap, profile, settings.tax_limits, as_of=date(2026, 11, 20)
    )
    roth = next(s for s in statuses if s.account_type == "roth_ira")
    assert roth.irs_limit == 7500.0
    assert any("Backdoor Roth" in f for f in roth.flags)
    k401 = next(s for s in statuses if s.account_type == "401k")
    assert k401.irs_limit == 24500.0
    assert k401.employer_match_remaining == 6000.0


def test_401k_target_mix_balances_household():
    from invest_agent.analytics.k401_mix import compute_401k_target_mix

    settings = load_settings()
    snap = _build_fixture_snapshot()
    alloc = compute_allocation(snap, settings.profile, settings.asset_classes)
    plan = compute_rebalance_plan(snap, alloc, settings.profile, settings.asset_classes)
    mix = compute_401k_target_mix(snap, alloc, plan, settings.profile, settings.asset_classes)

    assert mix is not None
    by_ticker = {f.ticker: f for f in mix.funds}
    # Whole-number percentages sum to exactly 100 and dollars add up to the account total
    assert sum(f.target_pct for f in mix.funds) == 100
    assert abs(sum(f.target_dollars for f in mix.funds) - mix.total_value) <= 1.0
    for f in mix.funds:
        assert abs(f.change_dollars - round(f.target_dollars - f.current_dollars, 2)) <= 0.02

    # The 401(k) is the balancer: it should hold MORE bonds and international than it does today
    assert by_ticker["VBTLX"].target_pct > by_ticker["VBTLX"].current_pct
    assert by_ticker["VTIAX"].target_pct > by_ticker["VTIAX"].current_pct
    # US stocks are split 80/20 between the 500 index and the extended market fund
    us_total = by_ticker["VFIAX"].target_pct + by_ticker["VEXAX"].target_pct
    assert us_total == round(mix.class_target_pcts["us_stock"]) or abs(us_total - mix.class_target_pcts["us_stock"]) <= 1.5
    assert by_ticker["VFIAX"].target_pct >= 3 * by_ticker["VEXAX"].target_pct
    # Funds held but not in the target split would show as 0%, never negative
    assert all(f.target_pct >= 0 for f in mix.funds)


def test_401k_target_mix_none_without_401k_account():
    from invest_agent.analytics.k401_mix import compute_401k_target_mix

    settings = load_settings()
    snap = _build_fixture_snapshot()
    snap.accounts = [a for a in snap.accounts if a.account_type != "401k"]
    snap.holdings = [h for h in snap.holdings if h.account_type != "401k"]
    alloc = compute_allocation(snap, settings.profile, settings.asset_classes)
    plan = compute_rebalance_plan(snap, alloc, settings.profile, settings.asset_classes)
    assert compute_401k_target_mix(snap, alloc, plan, settings.profile, settings.asset_classes) is None


def test_fifo_lot_reconstruction_and_multi_lot_tlh():
    from invest_agent.analytics.lots import reconstruct_tax_lots_from_transactions

    settings = load_settings()
    acct = Account(
        account_id="tax1", label="Taxable", institution="fidelity", account_type="taxable"
    )
    # 1) Full match with partial sell (bought 10 @ $1000, bought 15 @ $3000, sold 5 FIFO -> 5 @ $500 + 15 @ $3000)
    h_nvda = enrich_holding_classification(
        Holding(
            account_id="tax1",
            account_type="taxable",
            ticker="NVDA",
            shares=20.0,
            price=125.0,
            market_value=2500.0,
            cost_basis_total=3500.0,
            basis_source="average",
        ),
        settings.asset_classes,
    )
    # 2) Partial pre-2yr match (holds 100 sh total, only 30 sh bought in last 2 yrs)
    h_qqqm = enrich_holding_classification(
        Holding(
            account_id="tax1",
            account_type="taxable",
            ticker="QQQM",
            shares=100.0,
            price=200.0,
            market_value=20000.0,
            cost_basis_total=19000.0,
            basis_source="average",
        ),
        settings.asset_classes,
    )
    # 3) Over-count safe fallback (txs sum to 50 sh > 10 sh held)
    h_over = enrich_holding_classification(
        Holding(
            account_id="tax1",
            account_type="taxable",
            ticker="AMZN",
            shares=10.0,
            price=200.0,
            market_value=2000.0,
            cost_basis_total=1800.0,
            basis_source="average",
        ),
        settings.asset_classes,
    )

    txs = [
        Transaction(tx_id="t1", account_id="tax1", account_type="taxable", tx_date=date(2025, 5, 1), tx_type="buy", ticker="NVDA", shares=10.0, amount=1000.0),
        Transaction(tx_id="t2", account_id="tax1", account_type="taxable", tx_date=date(2026, 2, 1), tx_type="buy", ticker="NVDA", shares=15.0, amount=3000.0),
        Transaction(tx_id="t3", account_id="tax1", account_type="taxable", tx_date=date(2026, 3, 1), tx_type="sell", ticker="NVDA", shares=5.0, amount=-600.0),
        Transaction(tx_id="t4", account_id="tax1", account_type="taxable", tx_date=date(2026, 10, 1), tx_type="buy", ticker="QQQM", shares=30.0, amount=7500.0),
        Transaction(tx_id="t5", account_id="tax1", account_type="taxable", tx_date=date(2026, 1, 1), tx_type="buy", ticker="AMZN", shares=50.0, amount=9000.0),
    ]

    reconstruct_tax_lots_from_transactions([h_nvda, h_qqqm, h_over], txs, as_of=date(2026, 11, 22))

    # Full match: lot 1 (long, winning: $500 basis vs $625 val) + lot 2 (short, losing: $3000 basis vs $1875 val)
    assert h_nvda.basis_source == "lot"
    assert len(h_nvda.lots) == 2
    assert h_nvda.lots[0].term == "long" and h_nvda.lots[0].shares == 5.0
    assert h_nvda.lots[1].term == "short" and h_nvda.lots[1].shares == 15.0

    # Partial match: pre-2yr residual 70 sh (long, $11,500 basis vs $14,000 val = gain) + 30 sh ($7,500 basis vs $6,000 val = loss)
    assert h_qqqm.basis_source == "lot"
    assert len(h_qqqm.lots) == 2
    assert h_qqqm.lots[0].acquired_date is None and h_qqqm.lots[0].shares == 70.0
    assert h_qqqm.lots[1].acquired_date == date(2026, 10, 1) and h_qqqm.lots[1].shares == 30.0

    # Over-count fallback
    assert h_over.basis_source == "average"
    assert h_over.lots == []

    snap = Snapshot(
        snapshot_id="s1",
        created_at=datetime.now(timezone.utc),
        source="test",
        accounts=[acct],
        holdings=[h_nvda, h_qqqm, h_over],
        transactions=txs,
    )
    opps = scan_tlh_opportunities(snap, settings.profile, settings.asset_classes, as_of=date(2026, 11, 22))
    # Only the losing lots are flagged (NVDA short-term $1,125 loss; QQQM 2026-10-01 $1,500 loss), NOT the winning lots!
    assert len(opps) == 2
    nvda_opp = next(o for o in opps if o.ticker == "NVDA")
    assert nvda_opp.shares == 15.0
    assert nvda_opp.term == "short"
    assert nvda_opp.basis_note == "lot-level (short-term)"
    qqqm_opp = next(o for o in opps if o.ticker == "QQQM")
    assert qqqm_opp.shares == 30.0
    assert qqqm_opp.unrealized_loss_dollars == 1500.0


def test_rebalance_deploys_idle_cash_and_avoids_qqqm_in_taxable():
    settings = load_settings()
    # Zero out planned contributions so only existing idle cash drives buys
    for cfg in settings.profile["accounts"].values():
        cfg["annual_contribution_plan"] = 0
        cfg["ytd_contributions"] = 0

    acct = Account(
        account_id="fidelity-taxable",
        label="Taxable",
        institution="fidelity",
        account_type="taxable",
        total_value=54000.0,
    )
    # QQQM is larger than FZROX, but taxable BUY must pick broad total-market FZROX, never QQQM!
    holdings = [
        enrich_holding_classification(
            Holding(account_id="fidelity-taxable", account_type="taxable", ticker="QQQM", market_value=35000.0),
            settings.asset_classes,
        ),
        enrich_holding_classification(
            Holding(account_id="fidelity-taxable", account_type="taxable", ticker="FZROX", market_value=15000.0),
            settings.asset_classes,
        ),
        enrich_holding_classification(
            Holding(account_id="fidelity-taxable", account_type="taxable", ticker="SPAXX", market_value=4000.0),
            settings.asset_classes,
        ),
    ]
    snap = Snapshot(
        snapshot_id="s-cash",
        created_at=datetime.now(timezone.utc),
        source="test",
        accounts=[acct],
        holdings=holdings,
        transactions=[],
    )
    alloc = compute_allocation(snap, settings.profile, settings.asset_classes)
    plan = compute_rebalance_plan(snap, alloc, settings.profile, settings.asset_classes)

    assert plan.idle_cash_deployed_total == 4000.0
    assert abs(plan.reconciliation_error_dollars) <= 0.10
    idle_buys = [t for t in plan.trades if t.step == "idle_cash"]
    assert idle_buys
    assert sum(t.dollars for t in idle_buys) == 4000.0
    assert all(t.suggested_ticker != "QQQM" for t in idle_buys)
    assert all(t.suggested_ticker in {"FZROX", "VXUS", "SGOV"} for t in idle_buys)


def test_roth_ira_mega_backdoor_suppresses_magi_warning():
    settings = load_settings()
    settings.profile["magi_estimate"] = 250000
    snap = _build_fixture_snapshot()

    # Default (direct): flags MAGI > $168k
    res_direct = compute_contributions(snap, settings.profile, settings.tax_limits, as_of=date(2026, 11, 30))
    roth_direct = next(r for r in res_direct if r.account_type == "roth_ira")
    assert any("MAGI" in fl for fl in roth_direct.flags)

    # Configured as mega_backdoor_roth: no MAGI phase-out warning
    settings.profile["accounts"]["vanguard-roth"]["funding_method"] = "mega_backdoor_roth"
    res_mb = compute_contributions(snap, settings.profile, settings.tax_limits, as_of=date(2026, 11, 30))
    roth_mb = next(r for r in res_mb if r.account_type == "roth_ira")
    assert not any("MAGI" in fl for fl in roth_mb.flags)
