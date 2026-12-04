"""Tests for the catch-up scheduler logic, lock, daily digest and the autorun flow."""

from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from invest_agent.analytics.bundle import build_analysis_bundle
from invest_agent.autorun import (
    DIGEST_KEY,
    REPORT_KEY,
    acquire_lock,
    decide_jobs,
    release_lock,
    run_autorun,
)
from invest_agent.config import load_settings
from invest_agent.digest import render_digest_markdown
from invest_agent.ingest.csv_import import import_csv_file
from invest_agent.store import PortfolioStore
from tests.test_analytics import FIXTURES, _build_fixture_snapshot

SUN = datetime(2026, 11, 22, 9, 0)  # Sunday (weekday 6)
MON = datetime(2026, 11, 23, 9, 0)
TUE = datetime(2026, 11, 24, 9, 0)


def test_decide_jobs_first_run_does_full_report():
    assert decide_jobs(MON, None, None) == (False, True)


def test_decide_jobs_monday_after_sunday_report_is_digest_only():
    assert decide_jobs(MON, date(2026, 11, 22), SUN) == (True, False)


def test_decide_jobs_second_trigger_same_day_does_nothing():
    assert decide_jobs(MON, MON.date(), SUN) == (False, False)


def test_decide_jobs_sunday_with_report_six_days_ago_runs_report_not_digest():
    last_report = SUN - timedelta(days=6)
    assert decide_jobs(SUN, SUN.date() - timedelta(days=1), last_report) == (False, True)


def test_decide_jobs_catches_up_after_pc_was_off_on_sunday():
    last_report = TUE - timedelta(days=9)
    assert decide_jobs(TUE, TUE.date() - timedelta(days=3), last_report) == (False, True)


def test_decide_jobs_sunday_report_not_repeated_same_day():
    assert decide_jobs(SUN, SUN.date(), SUN) == (False, False)


def test_decide_jobs_weekly_only_mode():
    # Mon-Sat never run daily digest when daily_digest_enabled=False
    assert decide_jobs(MON, None, SUN, daily_digest_enabled=False) == (False, False)
    # Catch-up runs once >= 7 days have passed (e.g. PC was off Sunday, booted Tuesday)
    assert decide_jobs(TUE, None, TUE - timedelta(days=7), daily_digest_enabled=False) == (False, True)
    # Never double-runs within 4 days even on weekly_weekday
    assert decide_jobs(SUN, None, SUN - timedelta(days=2), daily_digest_enabled=False) == (False, False)


def test_lock_blocks_fresh_and_takes_over_stale(tmp_path: Path):
    lock = tmp_path / "autorun.lock"
    assert acquire_lock(lock) is True
    assert acquire_lock(lock) is False  # fresh lock blocks a second run

    old = time.time() - 2 * 3600
    os.utime(lock, (old, old))
    assert acquire_lock(lock) is True  # stale lock (crashed run) is taken over

    release_lock(lock)
    assert not lock.exists()
    release_lock(lock)  # releasing twice is harmless


def test_digest_content_and_privacy():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )

    md = render_digest_markdown(bundle, prev_total=bundle.total_portfolio_value - 1000.0)
    assert "# Daily Investment Digest" in md
    assert f"${bundle.total_portfolio_value:,.2f}" in md
    assert "+$1,000.00" in md and "since last digest" in md
    assert "| Asset Class | Current | Target | Status |" in md
    assert "Overweight" in md or "Underweight" in md or "On Target" in md
    assert "## Today's Actions" in md
    for secret in ("Z12345678", "87654321", "99887766"):
        assert secret not in md

    first = render_digest_markdown(bundle, prev_total=None)
    assert "first digest" in first


def test_digest_keeps_every_rebalance_leg_and_shows_wash_sale_wait():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )
    md = render_digest_markdown(bundle)

    # Every SELL leg in the rebalance plan must be shown together with its matching BUY
    for t in bundle.rebalance.trades:
        assert f"${t.dollars:,.2f}" in md

    # Wash-sale-blocked tickers get an explicit "wait until" line, not a generic note
    blocked = {o.ticker for o in bundle.tlh_opportunities if o.wash_sale_risk}
    for ticker in blocked:
        assert f"WAIT on {ticker}: harvest after" in md


def _seeded_store_and_settings(tmp_path: Path):
    settings = load_settings()
    settings.data_dir = tmp_path / "data"
    settings.reports_dir = tmp_path / "reports"
    settings.smtp_host = "smtp.test"
    settings.smtp_to = "me@example.com"
    store = PortfolioStore(settings.data_dir / "portfolio.db")
    for csv_name, acct_id in [
        ("fidelity_positions.csv", "fidelity-taxable"),
        ("vanguard_roth.csv", "vanguard-roth"),
        ("vanguard_401k.csv", "vanguard-401k"),
    ]:
        parsed = import_csv_file(FIXTURES / csv_name, acct_id, settings.profile, settings.asset_classes)
        acct, holdings, txs = parsed[acct_id]
        store.upsert_account_data(acct, holdings, txs, source="test")
    return settings, store


def test_run_autorun_sends_digest_once_then_nothing_due(tmp_path: Path):
    settings, store = _seeded_store_and_settings(tmp_path)
    # Full report already done yesterday (Sunday) -> Monday is a digest-only day
    store.set_alert_state(REPORT_KEY, {"at": SUN.isoformat()})
    sync_fn = MagicMock()
    logs: list[str] = []

    with patch("invest_agent.autorun.send_email_message") as mock_send:
        code1 = run_autorun(settings, store, sync_fn, now=MON, log=logs.append)
        assert code1 == 0
        assert mock_send.call_count == 1
        assert sync_fn.call_count == 1
        subject = mock_send.call_args.kwargs["subject"]
        assert subject.startswith("Invest Agent Daily")
        assert (settings.reports_dir / "digest-latest.md").exists()

        # Second trigger the same day: no sync, no duplicate email
        code2 = run_autorun(settings, store, sync_fn, now=MON, log=logs.append)
        assert code2 == 0
        assert mock_send.call_count == 1
        assert sync_fn.call_count == 1
        assert any("Nothing due" in m for m in logs)

    assert not (settings.data_dir / "autorun.lock").exists()
    assert store.get_alert_state(DIGEST_KEY)["payload"]["date"] == MON.date().isoformat()


def test_run_autorun_retries_when_sync_or_email_fails(tmp_path: Path):
    settings, store = _seeded_store_and_settings(tmp_path)
    store.set_alert_state(REPORT_KEY, {"at": SUN.isoformat()})

    failing_sync = MagicMock(side_effect=RuntimeError("plaid down"))
    with patch("invest_agent.autorun.send_email_message") as mock_send:
        assert run_autorun(settings, store, failing_sync, now=MON, log=lambda m: None) == 1
        assert mock_send.call_count == 0
    assert store.get_alert_state(DIGEST_KEY) is None  # not marked done -> will retry

    with patch("invest_agent.autorun.send_email_message", side_effect=OSError("smtp down")):
        assert run_autorun(settings, store, MagicMock(), now=MON, log=lambda m: None) == 1
    assert store.get_alert_state(DIGEST_KEY) is None  # still retryable

    # Lock never leaks, even on failure
    assert not (settings.data_dir / "autorun.lock").exists()
