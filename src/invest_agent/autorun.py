"""Self-healing scheduled run: daily digest + weekly full AI report with catch-up.

The Windows scheduled task fires at 8:30 AM, at logon, and on wake from sleep. Each trigger calls
`run_autorun`, which only does what is actually due, so extra triggers are harmless and missed
runs happen as soon as the PC is available.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from invest_agent.actions import write_action_catalog
from invest_agent.alerts import _markdown_to_html, notify_report_ready, send_email_message
from invest_agent.config import Settings
from invest_agent.digest import render_digest_markdown, write_digest_file
from invest_agent.ingest.email_pending import scan_broker_confirmation_emails
from invest_agent.orchestrator import run_analysis, run_report_pipeline
from invest_agent.store import PortfolioStore

DIGEST_KEY = "job:daily_digest"
REPORT_KEY = "job:weekly_report"
LOCK_STALE_SECONDS = 3600


def decide_jobs(
    now: datetime,
    last_digest_date: date | None,
    last_report_at: datetime | None,
    weekly_weekday: int = 6,
    daily_digest_enabled: bool = True,
) -> tuple[bool, bool]:
    """Return (run_digest, run_report). Weekly report runs once/week; daily digest is optional."""
    today = now.date()
    days_since_report = (today - last_report_at.date()).days if last_report_at is not None else 999
    run_report = (
        last_report_at is None
        or days_since_report >= 7
        or (now.weekday() == weekly_weekday and days_since_report >= 4)
    )
    run_digest = daily_digest_enabled and (last_digest_date != today) and not run_report
    return run_digest, run_report


def acquire_lock(lock_path: Path, stale_seconds: int = LOCK_STALE_SECONDS) -> bool:
    """Take the lock unless a fresh one exists. A stale lock (crashed run) is taken over."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        try:
            age = time.time() - lock_path.stat().st_mtime
        except OSError:
            age = stale_seconds + 1
        if age < stale_seconds:
            return False
    lock_path.write_text(f"{os.getpid()} {datetime.now().isoformat()}", encoding="utf-8")
    return True


def release_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink()
    except FileNotFoundError:
        pass


def _default_log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _load_state(
    store: PortfolioStore, settings: Settings
) -> tuple[date | None, float | None, datetime | None]:
    last_digest_date: date | None = None
    prev_total: float | None = None
    digest_state = store.get_alert_state(DIGEST_KEY)
    if digest_state:
        payload = digest_state.get("payload") or {}
        try:
            last_digest_date = date.fromisoformat(str(payload.get("date")))
        except (TypeError, ValueError):
            last_digest_date = None
        total = payload.get("total")
        prev_total = float(total) if total is not None else None

    last_report_at: datetime | None = None
    report_state = store.get_alert_state(REPORT_KEY)
    if report_state:
        try:
            last_report_at = datetime.fromisoformat(str((report_state.get("payload") or {}).get("at")))
        except (TypeError, ValueError):
            last_report_at = None
    if last_report_at is None:
        latest = settings.reports_dir / "latest.md"
        if latest.exists():
            last_report_at = datetime.fromtimestamp(latest.stat().st_mtime)
    return last_digest_date, prev_total, last_report_at


def run_autorun(
    settings: Settings,
    store: PortfolioStore,
    sync_fn: Callable[[], None],
    now: datetime | None = None,
    force_digest: bool = False,
    force_report: bool = False,
    log: Callable[[str], None] = _default_log,
) -> int:
    """Run whatever is due. Returns 0 on success/nothing due, 1 on failure (so the task retries)."""
    lock_path = settings.data_dir / "autorun.lock"
    if not acquire_lock(lock_path):
        log("Another autorun is already in progress; exiting.")
        return 0

    try:
        now = now or datetime.now()
        last_digest_date, prev_total, last_report_at = _load_state(store, settings)
        run_digest, run_report = decide_jobs(
            now,
            last_digest_date,
            last_report_at,
            settings.weekly_report_weekday,
            daily_digest_enabled=settings.daily_digest_enabled,
        )
        run_report = run_report or force_report
        run_digest = (run_digest or force_digest) and not run_report
        if not run_digest and not run_report:
            log("Nothing due (weekly report already sent recently).")
            return 0

        log(f"Due: {'full report' if run_report else 'daily digest'}. Syncing accounts...")
        try:
            sync_fn()
        except Exception as exc:  # noqa: BLE001 - any sync failure should trigger a retry
            log(f"Sync failed: {exc}")
            return 1
        log("Sync complete.")

        try:
            added_emails, email_notes = scan_broker_confirmation_emails(settings, store, days=7)
            for en in email_notes:
                log(en)
            if added_emails:
                log(f"Auto-recorded {len(added_emails)} pending trade leg(s) from Gmail.")
        except Exception as exc:  # noqa: BLE001
            log(f"Broker email scan warning: {exc}")

        email_configured = bool(settings.smtp_host and settings.smtp_to)

        if run_report:
            log("Generating full AI report...")
            out_path, _, warnings = run_report_pipeline(settings, store, no_llm=False)
            for w in warnings:
                log(f"Report warning: {w}")
            if not out_path.exists():
                log("Report file was not written.")
                return 1
            bundle = run_analysis(settings, store)
            result = notify_report_ready(settings, out_path, bundle)
            log(f"Report written to {out_path}. Notification: {result or 'none configured'}")
            if result and "error" in result:
                log("Warning: report email failed; the report is still saved locally.")
            store.set_alert_state(REPORT_KEY, {"at": now.isoformat()})
            # The full report replaces that day's digest
            store.set_alert_state(
                DIGEST_KEY, {"date": now.date().isoformat(), "total": bundle.total_portfolio_value}
            )
            return 0

        bundle = run_analysis(settings, store)
        write_action_catalog(settings.reports_dir, bundle)
        md = render_digest_markdown(bundle, prev_total)
        digest_path = write_digest_file(settings.reports_dir, md)
        if email_configured:
            total = bundle.total_portfolio_value
            if prev_total and prev_total > 0:
                delta = total - prev_total
                sign = "+" if delta >= 0 else "-"
                change = f"{sign}${abs(delta):,.0f}"
            else:
                change = "first digest"
            try:
                send_email_message(
                    settings,
                    subject=f"Invest Agent Daily — {bundle.as_of}: ${total:,.0f} ({change})",
                    plain_body=md,
                    html_body=_markdown_to_html(md),
                )
            except Exception as exc:  # noqa: BLE001
                log(f"Digest email failed: {exc}")
                return 1
            log(f"Digest emailed and saved to {digest_path}.")
        else:
            log(f"SMTP not configured; digest saved to {digest_path} only.")
        store.set_alert_state(
            DIGEST_KEY, {"date": now.date().isoformat(), "total": bundle.total_portfolio_value}
        )
        return 0
    finally:
        release_lock(lock_path)
