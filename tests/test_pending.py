"""Tests for the Pending-Trades Ledger: pro-forma overlay, reconciliation, catalog, CLI, and redaction."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from invest_agent.actions import (
    build_action_catalog,
    record_actions_by_ids,
    write_action_catalog,
)
from invest_agent.agents.advisor import deterministic_advisor_fallback
from invest_agent.agents.critic import run_critic
from invest_agent.agents.redact import redact_bundle_for_llm
from invest_agent.agents.report_writer import render_report_markdown
from invest_agent.analytics.bundle import build_analysis_bundle
from invest_agent.analytics.pending import reconcile_pending
from invest_agent.config import load_settings
from invest_agent.digest import render_digest_markdown
from invest_agent.models import PendingTrade, Transaction
from invest_agent.orchestrator import run_analysis
from invest_agent.store import PortfolioStore
from tests.test_analytics import _build_fixture_snapshot


def _seeded_store(tmp_path: Path):
    settings = load_settings()
    settings.data_dir = tmp_path / "data"
    settings.reports_dir = tmp_path / "reports"
    store = PortfolioStore(settings.data_dir / "portfolio.db")
    snap = _build_fixture_snapshot()
    for acct in snap.accounts:
        h_for_a = [h for h in snap.holdings if h.account_id == acct.account_id]
        t_for_a = [t for t in snap.transactions if t.account_id == acct.account_id]
        store.upsert_account_data(acct, h_for_a, t_for_a, source="test")
    return settings, store


def test_action_catalog_pairs_swaps_and_records_pending(tmp_path: Path):
    settings, store = _seeded_store(tmp_path)
    bundle = run_analysis(settings, store, as_of=date(2026, 11, 24))
    catalog = build_action_catalog(bundle)
    assert any(item["kind"] == "rebalance_swap" and len(item["legs"]) == 2 for item in catalog)
    assert any(item["id"].startswith("T") for item in catalog)

    write_action_catalog(settings.reports_dir, bundle)
    swap_id = next(item["id"] for item in catalog if item["kind"] == "rebalance_swap")
    saved = record_actions_by_ids(settings.reports_dir, store, [swap_id])
    assert len(saved) == 2
    assert all(p.status == "pending" for p in saved)

    # Re-running analysis applies the pending swap pro-forma and reduces/clears that trade
    bundle_after = run_analysis(settings, store, as_of=date(2026, 11, 24))
    swap_before = sum(t.dollars for t in bundle.rebalance.trades if t.step == "tax_advantaged_swap")
    swap_after = sum(t.dollars for t in bundle_after.rebalance.trades if t.step == "tax_advantaged_swap")
    assert swap_after < swap_before
    assert len(bundle_after.pending_trades) == 2

    # Cancel by group_id restores original trade count
    assert store.cancel_pending(swap_id) == 2
    bundle_restored = run_analysis(settings, store, as_of=date(2026, 11, 24))
    assert len(bundle_restored.rebalance.trades) == len(bundle.rebalance.trades)


def test_pending_contribution_reduces_planned_cash_and_logs_on_settlement(tmp_path: Path):
    settings, store = _seeded_store(tmp_path)
    bundle_before = run_analysis(settings, store, as_of=date(2026, 11, 24))
    planned_before = bundle_before.rebalance.planned_new_contributions_total
    assert planned_before > 0

    now = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
    store.add_pending_legs(
        [
            PendingTrade(
                group_id="T1",
                account_id="fidelity-taxable",
                account_label="Taxable",
                account_type="taxable",
                action="buy",
                ticker="VTI",
                dollars=5000.0,
                is_contribution=True,
                placed_at=now,
                baseline_shares=100.0,
                baseline_value=56000.0,
            )
        ]
    )

    bundle_pending = run_analysis(settings, store, as_of=date(2026, 11, 24))
    assert bundle_pending.rebalance.planned_new_contributions_total == planned_before - 5000.0

    # Simulate Plaid returning the settled buy transaction
    snap = store.latest_snapshot()
    assert snap is not None
    acct = next(a for a in snap.accounts if a.account_id == "fidelity-taxable")
    h_for_a = [h for h in snap.holdings if h.account_id == "fidelity-taxable"]
    t_for_a = [t for t in snap.transactions if t.account_id == "fidelity-taxable"]
    t_for_a.append(
        Transaction(
            tx_id="settled-vti-contrib",
            account_id="fidelity-taxable",
            account_type="taxable",
            tx_date=date(2026, 11, 25),
            tx_type="buy",
            ticker="VTI",
            shares=17.0,
            amount=5000.0,
            description="Settled VTI buy",
        )
    )
    store.upsert_account_data(acct, h_for_a, t_for_a, source="test")

    bundle_settled = run_analysis(settings, store, as_of=date(2026, 11, 25))
    assert any("Settled T1" in n for n in bundle_settled.pending_notes)
    # Logged contribution persists in contribution_log so remaining planned cash stays reduced
    assert bundle_settled.rebalance.planned_new_contributions_total == planned_before - 5000.0


def test_pending_tlh_clears_lot_and_triggers_wash_sale_on_synthetic_buy(tmp_path: Path):
    settings, store = _seeded_store(tmp_path)
    snap = store.latest_snapshot()
    assert snap is not None
    # Pick a taxable losing holding from fixture
    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits, as_of=date(2026, 11, 24)
    )
    clear_opps = [o for o in bundle.tlh_opportunities if not o.wash_sale_risk]
    if clear_opps:
        opp = clear_opps[0]
        now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
        legs = [
            PendingTrade(
                group_id="H1",
                account_id=opp.account_id,
                account_label=opp.account_label,
                account_type="taxable",
                action="sell",
                ticker=opp.ticker,
                dollars=opp.market_value,
                shares=opp.shares,
                lot_acquired_date=opp.acquired_date,
                placed_at=now,
                baseline_shares=opp.shares,
                baseline_value=opp.market_value,
            )
        ]
        bundle_after = build_analysis_bundle(
            snap,
            settings.profile,
            settings.asset_classes,
            settings.tax_limits,
            as_of=date(2026, 11, 24),
            pending_trades=legs,
        )
        assert not any(
            o.ticker == opp.ticker and o.acquired_date == opp.acquired_date
            for o in bundle_after.tlh_opportunities
        )

    # Synthetic pending buy in 401k/IRA triggers 30-day wash-sale block on identical index family
    buy_leg = PendingTrade(
        group_id="T9",
        account_id="vanguard-roth",
        account_label="Roth IRA",
        account_type="roth_ira",
        action="buy",
        ticker="VTI",
        dollars=2000.0,
        placed_at=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc),
    )
    bundle_ws = build_analysis_bundle(
        snap,
        settings.profile,
        settings.asset_classes,
        settings.tax_limits,
        as_of=date(2026, 11, 24),
        pending_trades=[buy_leg],
    )
    vti_opps = [o for o in bundle_ws.tlh_opportunities if o.ticker == "VTI"]
    if vti_opps:
        assert all(o.wash_sale_risk for o in vti_opps)


def test_reconcile_share_dollar_noise_and_expiry(tmp_path: Path):
    settings, store = _seeded_store(tmp_path)
    snap = store.latest_snapshot()
    assert snap is not None
    vti = next(h for h in snap.holdings if h.account_id == "fidelity-taxable" and h.ticker == "VTI")
    placed = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)

    # 1. Small dollar leg (<5% of baseline) should NOT settle on minor market noise (+$300)
    vti.market_value += 300.0
    store.add_pending_legs(
        [
            PendingTrade(
                group_id="M-NOISE",
                account_id="fidelity-taxable",
                account_label="Taxable",
                account_type="taxable",
                action="buy",
                ticker="VTI",
                dollars=500.0,  # < 5% of $56,000
                placed_at=datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc),
                baseline_shares=vti.shares,
                baseline_value=vti.market_value - 300.0,
            ),
            # 2. Old leg (>=7 days) not seen in sync expires
            PendingTrade(
                group_id="M-OLD",
                account_id="fidelity-taxable",
                account_label="Taxable",
                account_type="taxable",
                action="buy",
                ticker="SCHG",
                dollars=1000.0,
                placed_at=placed,
                baseline_shares=0.0,
                baseline_value=0.0,
            ),
            # 3. Share-based leg settles when >= 90% share delta observed
            PendingTrade(
                group_id="M-SH",
                account_id="fidelity-taxable",
                account_label="Taxable",
                account_type="taxable",
                action="buy",
                ticker="VTI",
                shares=20.0,
                placed_at=datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc),
                baseline_shares=vti.shares - 20.0,
                baseline_value=vti.market_value - 5000.0,
            ),
        ]
    )

    notes = reconcile_pending(store, snap, today=date(2026, 11, 24), expiry_days=7)
    assert any("Expired M-OLD" in n for n in notes)
    assert any("Settled M-SH" in n for n in notes)
    active = store.list_pending(statuses=("pending",))
    assert [p.group_id for p in active] == ["M-NOISE"]
    assert store.clear_pending() == 1


def test_privacy_redaction_and_rendering_with_pending(tmp_path: Path):
    settings, store = _seeded_store(tmp_path)
    store.add_pending_legs(
        [
            PendingTrade(
                group_id="T1",
                account_id="Z12345678",
                account_label="SecretAcctName",
                account_type="taxable",
                action="buy",
                ticker="VTI",
                dollars=3000.0,
                placed_at=datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
            )
        ]
    )
    bundle = run_analysis(settings, store, as_of=date(2026, 11, 24))

    redacted = redact_bundle_for_llm(bundle, settings.profile, share_dollars=False)
    assert len(redacted["pending_trades"]) == 1
    assert "account_id" not in redacted["pending_trades"][0]
    assert redacted["pending_trades"][0]["account_label"] == "Taxable"
    assert "Z12345678" not in str(redacted)

    advisor = deterministic_advisor_fallback(bundle)
    critic = run_critic(advisor, [], bundle, settings.profile, settings.tax_limits, llm=None, model="none")
    report_md = render_report_markdown(bundle, advisor, [], critic)
    assert "## Pending Trades (Placed — Waiting to Settle)" in report_md
    assert "| ID | Priority | Account |" in report_md

    digest_md = render_digest_markdown(bundle)
    assert "## Pending Trades (Waiting to Settle)" in digest_md
    assert "invest-agent pending add" in digest_md
