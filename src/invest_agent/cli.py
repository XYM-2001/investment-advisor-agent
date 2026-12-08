"""Typer CLI for invest-agent."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Literal, Optional

import typer

from invest_agent.actions import record_actions_by_ids
from invest_agent.agents.llm import LLMError, build_llm_client
from invest_agent.agents.researcher import deterministic_research_fallback, research_ticker
from invest_agent.alerts import notify_report_ready, run_alerts_check, send_email_message
from invest_agent.config import load_settings
from invest_agent.ingest.csv_import import import_csv_file, scan_inbox_and_import
from invest_agent.ingest.email_pending import scan_broker_confirmation_emails
from invest_agent.market.news import get_research_context
from invest_agent.models import PendingTrade
from invest_agent.orchestrator import run_analysis, run_report_pipeline
from invest_agent.state_crypto import pack_state, unpack_state
from invest_agent.store import PortfolioStore

app = typer.Typer(
    name="invest-agent",
    help="Read-only personal investment analytics & low-cost multi-agent advisory CLI.",
    no_args_is_help=True,
)
link_app = typer.Typer(help="Link optional read-only aggregator accounts.")
app.add_typer(link_app, name="link")
pending_app = typer.Typer(help="Track placed brokerage orders while waiting for Plaid settlement.")
app.add_typer(pending_app, name="pending")
state_app = typer.Typer(help="Pack/unpack encrypted portfolio state for CI/GitHub Actions.")
app.add_typer(state_app, name="state")


def _get_store_and_settings():
    settings = load_settings()
    store = PortfolioStore(settings.data_dir / "portfolio.db")
    return settings, store


@app.command("import-csv")
def import_csv_cmd(
    path: Path = typer.Argument(..., exists=True, help="Path to Fidelity or Vanguard CSV export."),
    account: Optional[str] = typer.Option(None, "--account", "-a", help="Account key in profile.yaml (e.g., fidelity-taxable)."),
    lots: Optional[Path] = typer.Option(None, "--lots", help="Optional Fidelity Unrealized Gain/Loss lot-level CSV."),
) -> None:
    """Import a Fidelity or Vanguard CSV export into the local SQLite portfolio store."""
    settings, store = _get_store_and_settings()
    parsed = import_csv_file(
        path, account, settings.profile, settings.asset_classes, lots_path=lots
    )
    for acct_id, (acct, holdings, txs) in parsed.items():
        if acct is not None:
            store.upsert_account_data(acct, holdings, txs, source=f"csv:{path.name}")
            typer.echo(
                f"Imported {path.name} -> {acct_id}: {len(holdings)} holdings (${acct.total_value:,.2f}), {len(txs)} transactions."
            )
        elif txs:
            existing = store.latest_snapshot()
            existing_acct = next(
                (a for a in (existing.accounts if existing else []) if a.account_id == acct_id),
                None,
            )
            if existing_acct:
                existing_holdings = [
                    h for h in (existing.holdings if existing else []) if h.account_id == acct_id
                ]
                store.upsert_account_data(
                    existing_acct, existing_holdings, txs, source=f"csv:{path.name}"
                )
            typer.echo(f"Imported {path.name} -> {acct_id}: {len(txs)} transactions.")


@app.command("inbox")
def inbox_cmd(
    inbox_dir: Optional[Path] = typer.Option(None, "--dir", help="Override INBOX_DIR (defaults to %USERPROFILE%\\Downloads)."),
) -> None:
    """Scan INBOX_DIR for newest Fidelity & Vanguard CSVs, auto-import, and archive to data/imported/."""
    settings, store = _get_store_and_settings()
    target_dir = inbox_dir or settings.inbox_dir
    msgs = scan_inbox_and_import(
        target_dir,
        settings.data_dir / "imported",
        store,
        settings.profile,
        settings.asset_classes,
    )
    if not msgs:
        typer.echo(f"No matching Fidelity/Vanguard CSVs found in {target_dir}.")
    else:
        for m in msgs:
            typer.echo(m)


@link_app.command("plaid")
def link_plaid_cmd(
    port: int = typer.Option(8765, "--port", help="Local port for Plaid Link server."),
) -> None:
    """Start local Plaid Link web page to connect Fidelity/Vanguard (optional `pip install .[plaid]`)."""
    settings, _ = _get_store_and_settings()
    if not settings.plaid_client_id or not settings.plaid_secret:
        typer.echo("Error: Set PLAID_CLIENT_ID and PLAID_SECRET in .env first.", err=True)
        raise typer.Exit(code=1)
    from invest_agent.ingest.plaid_link_server import run_plaid_link_server

    typer.echo(f"Open http://127.0.0.1:{port} in your browser to link your read-only account.")
    run_plaid_link_server(settings.plaid_client_id, settings.plaid_secret, settings.plaid_env, port=port)


@link_app.command("plaid-sandbox-test")
def link_plaid_sandbox_test_cmd(
    institution_id: str = typer.Option("ins_109508", "--institution", help="Plaid sandbox institution ID."),
    days: int = typer.Option(90, "--days", help="Transaction lookback window in days."),
) -> None:
    """Verify Plaid Investments end-to-end using Plaid Sandbox (does not touch production keys)."""
    settings, store = _get_store_and_settings()
    if not settings.plaid_client_id or not settings.plaid_secret:
        typer.echo("Error: Set PLAID_CLIENT_ID and PLAID_SECRET in .env first.", err=True)
        raise typer.Exit(code=1)
    if settings.plaid_env != "sandbox":
        typer.echo("Error: plaid-sandbox-test requires PLAID_ENV=sandbox in .env.", err=True)
        raise typer.Exit(code=1)

    from invest_agent.ingest.plaid_provider import (
        PlaidProvider,
        create_sandbox_test_token,
    )
    from invest_agent.secrets import set_secret

    access_token = create_sandbox_test_token(
        settings.plaid_client_id, settings.plaid_secret, institution_id=institution_id
    )
    set_secret("plaid_access_token:sandbox", access_token)

    provider = PlaidProvider(
        item_names=["sandbox"],
        client_id=settings.plaid_client_id,
        secret=settings.plaid_secret,
        env="sandbox",
        asset_classes_cfg=settings.asset_classes,
    )
    accts = provider.list_accounts()
    all_holdings = provider.holdings()
    all_txs = provider.transactions(days=days)
    for acct in accts:
        h_for_a = [h for h in all_holdings if h.account_id == acct.account_id]
        t_for_a = [t for t in all_txs if t.account_id == acct.account_id]
        store.upsert_account_data(acct, h_for_a, t_for_a, source="plaid-sandbox")
        typer.echo(
            f"Sandbox account {acct.label} ({acct.account_type}): {len(h_for_a)} holdings, {len(t_for_a)} transactions"
        )
    typer.echo(
        f"Plaid sandbox verification succeeded: {len(accts)} investment account(s), {len(all_holdings)} total holding(s)."
    )


@app.command("sync")
def sync_cmd(
    days: int = typer.Option(730, "--days", help="Transaction lookback window in days (default 730 for 2-year lot reconstruction)."),
    refresh: bool = typer.Option(False, "--refresh", help="Call Plaid /investments/refresh before fetching holdings."),
) -> None:
    """Sync from CSV inbox and any linked Plaid items in keyring."""
    settings, store = _get_store_and_settings()
    msgs = scan_inbox_and_import(
        settings.inbox_dir,
        settings.data_dir / "imported",
        store,
        settings.profile,
        settings.asset_classes,
    )
    for m in msgs:
        typer.echo(m)

    if settings.plaid_client_id and settings.plaid_secret:
        from invest_agent.analytics.lots import reconstruct_tax_lots_from_transactions
        from invest_agent.ingest.plaid_provider import PlaidProvider
        from invest_agent.secrets import get_secret

        candidate_names = ["fidelity", "vanguard", "default"]
        if settings.plaid_env == "sandbox":
            candidate_names.append("sandbox")
        items = [
            name for name in candidate_names
            if get_secret(f"plaid_access_token:{name}")
        ]
        if items:
            provider = PlaidProvider(
                item_names=items,
                client_id=settings.plaid_client_id,
                secret=settings.plaid_secret,
                env=settings.plaid_env,
                asset_classes_cfg=settings.asset_classes,
            )
            if refresh:
                for item_name in items:
                    try:
                        provider.refresh_investments([item_name])
                        typer.echo(f"Triggered Plaid /investments/refresh for {item_name}.")
                    except Exception as exc:
                        typer.echo(f"Warning: Plaid refresh for {item_name} failed: {exc}", err=True)

            existing_snap = store.latest_snapshot()
            accts = provider.list_accounts()
            all_holdings = provider.holdings()
            all_txs = provider.transactions(days=days)
            stored_txs = store.get_transactions()
            tx_by_id = {t.tx_id: t for t in stored_txs}
            for t in all_txs:
                tx_by_id[t.tx_id] = t
            combined_txs = list(tx_by_id.values())

            for acct in accts:
                h_for_a = [h for h in all_holdings if h.account_id == acct.account_id]
                t_for_a = [t for t in all_txs if t.account_id == acct.account_id]
                if not h_for_a and acct.total_value > 0 and existing_snap is not None:
                    prev_holdings = [
                        h for h in existing_snap.holdings
                        if h.account_id == acct.account_id or (
                            acct.account_type == "taxable" and h.account_type == "taxable"
                        )
                    ]
                    if prev_holdings:
                        h_for_a = prev_holdings
                        typer.echo(
                            f"Warning: Plaid returned 0 holdings for {acct.label} (balance ${acct.total_value:,.2f}); "
                            "preserved previously imported holdings.",
                            err=True,
                        )
                    else:
                        typer.echo(
                            f"Warning: Plaid returned 0 holdings for {acct.label} despite non-zero balance "
                            "(likely an institution/Akoya holdings-endpoint restriction; import a Fidelity positions CSV via `inbox` if needed).",
                            err=True,
                        )
                reconstruct_tax_lots_from_transactions(h_for_a, combined_txs)
                lot_count = sum(1 for h in h_for_a if h.basis_source == "lot")
                store.upsert_account_data(acct, h_for_a, t_for_a, source="plaid")
                typer.echo(
                    f"Synced Plaid account {acct.label} ({acct.account_type}): {len(h_for_a)} holdings, "
                    f"{len(t_for_a)} transactions" + (f" ({lot_count} lot-reconstructed)" if lot_count else "")
                )
        else:
            typer.echo("No Plaid tokens found in keyring (CSV-only sync completed).")
    elif not msgs:
        typer.echo("Sync complete (no new CSVs in inbox; Plaid not configured).")


@app.command("autorun")
def autorun_cmd(
    force_digest: bool = typer.Option(False, "--force-digest", help="Send today's digest even if already sent."),
    force_report: bool = typer.Option(False, "--force-report", help="Run the full AI report even if not due."),
) -> None:
    """Scheduled entrypoint: sync, then send whatever is due (daily digest / weekly full report)."""
    from invest_agent.autorun import run_autorun

    settings, store = _get_store_and_settings()
    code = run_autorun(
        settings,
        store,
        sync_fn=lambda: sync_cmd(days=730, refresh=False),
        force_digest=force_digest,
        force_report=force_report,
    )
    raise typer.Exit(code=code)


@app.command("analyze")
def analyze_cmd() -> None:
    """Run deterministic analytics only ($0, no LLM) and print JSON AnalysisBundle."""
    settings, store = _get_store_and_settings()
    bundle = run_analysis(settings, store)
    typer.echo(bundle.model_dump_json(indent=2))


@app.command("report")
def report_cmd(
    no_llm: bool = typer.Option(False, "--no-llm", help="Use deterministic template report ($0, zero LLM calls)."),
    sync: bool = typer.Option(False, "--sync", help="Run Plaid/inbox sync before generating the report."),
) -> None:
    """Generate consolidated markdown report under reports/YYYY-MM-DD.md (and reports/latest.md)."""
    if sync:
        sync_cmd(days=730, refresh=False)
    settings, store = _get_store_and_settings()
    if not no_llm and settings.llm_backend == "gemini_api" and not settings.gemini_api_key:
        typer.echo(
            "Notice: GEMINI_API_KEY is not set; running weekly report in deterministic --no-llm mode ($0)."
        )
        no_llm = True
    out_path, _, warnings = run_report_pipeline(settings, store, no_llm=no_llm)
    for w in warnings:
        typer.echo(f"Warning: {w}", err=True)
    typer.echo(f"Report written to: {out_path}")
    if settings.ntfy_url or (settings.smtp_host and settings.smtp_to):
        bundle = run_analysis(settings, store)
        push_res = notify_report_ready(settings, out_path, bundle)
        if push_res:
            typer.echo(f"Notification sent: {push_res}")
    typer.echo("Reminder: Not financial advice.")


@app.command("send-report")
def send_report_cmd(
    path: Optional[Path] = typer.Option(None, "--path", "-p", help="Report file to email (defaults to reports/latest.md)."),
) -> None:
    """Email an existing Markdown report (default: reports/latest.md) as formatted HTML via SMTP/ntfy."""
    settings, _ = _get_store_and_settings()
    target = path or (settings.reports_dir / "latest.md")
    if not target.exists():
        typer.echo(f"Error: Report file not found: {target}", err=True)
        raise typer.Exit(code=1)
    res = notify_report_ready(settings, target, bundle=None)
    if not res:
        typer.echo("No notification channel configured (set SMTP_* or NTFY_URL).")
        return
    if "error" in res:
        typer.echo(f"Error sending report: {res}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Notification sent: {res}")


@app.command("test-email")
def test_email_cmd(
    send_latest_report: bool = typer.Option(
        False, "--send-latest-report", help="Email reports/latest.md instead of a short test ping."
    ),
) -> None:
    """Verify Gmail/SMTP email configuration by sending a test message or the latest report."""
    settings, _ = _get_store_and_settings()
    missing = [
        name
        for name, val in [
            ("SMTP_HOST", settings.smtp_host),
            ("SMTP_USER", settings.smtp_user),
            ("SMTP_PASSWORD", settings.smtp_password),
            ("SMTP_TO", settings.smtp_to),
        ]
        if not val
    ]
    if missing:
        typer.echo(
            f"Error: Missing {', '.join(missing)} in .env. Fill in your Gmail address and 16-character App Password first.",
            err=True,
        )
        raise typer.Exit(code=1)

    latest = settings.reports_dir / "latest.md"
    if send_latest_report and latest.exists():
        res = notify_report_ready(settings, latest, bundle=None)
        if res and "error" in res:
            typer.echo(f"Error sending report email: {res}", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"Sent latest report ({latest.name}) to {settings.smtp_to} via {res}.")
    else:
        send_email_message(
            settings,
            subject="Invest Agent Gmail Connected",
            plain_body=(
                "Gmail notifications are active!\n\n"
                "- Daily alerts run at 8:30 AM\n"
                "- Monthly full reports run on the 1st at 9:00 AM\n\n"
                "Not financial advice."
            ),
        )
        typer.echo(f"Sent test email to {settings.smtp_to}.")


@app.command("alerts")
def alerts_cmd(
    threshold_pct: float = typer.Option(3.0, "--threshold-pct", help="Watchlist daily move % threshold."),
) -> None:
    """Run daily zero-LLM alert checks and dispatch notifications."""
    settings, store = _get_store_and_settings()
    alerts, channels = run_alerts_check(
        settings, store, price_move_threshold_pct=threshold_pct
    )
    if not alerts:
        typer.echo("No new alerts.")
    else:
        for _, msg in alerts:
            typer.echo(f"ALERT: {msg}")
        typer.echo(f"Dispatched via: {', '.join(channels)}")


@app.command("research")
def research_cmd(
    ticker: str = typer.Argument(..., help="Ticker symbol to research (yfinance + SEC EDGAR + bull/bear/judge)."),
    no_llm: bool = typer.Option(False, "--no-llm", help="Deterministic summary without LLM."),
) -> None:
    """Research an individual stock or ETF using free yfinance + SEC EDGAR + 1 CHEAP_MODEL call."""
    settings, store = _get_store_and_settings()
    ctx = get_research_context(ticker, settings.sec_user_agent, store=store)
    if no_llm or settings.llm_backend == "none":
        note = deterministic_research_fallback(ticker, ctx)
    else:
        llm = build_llm_client(
            settings.llm_backend,
            store=store,
            gemini_api_key=settings.gemini_api_key,
            max_calls_per_run=settings.llm_max_calls_per_run,
        )
        try:
            note = research_ticker(
                ticker,
                ctx,
                settings.profile,
                llm,
                settings.cheap_model,
                share_dollars=settings.llm_share_dollars,
            )
        except LLMError as exc:
            typer.echo(f"Warning: {exc}", err=True)
            note = deterministic_research_fallback(ticker, ctx)

    typer.echo(note.model_dump_json(indent=2))
    typer.echo("Not financial advice.")


@pending_app.command("add")
def pending_add_cmd(
    ids: list[str] = typer.Argument(..., help="Action IDs from latest digest/report (e.g. T1 T2 H1)."),
) -> None:
    """Record proposed action IDs as placed orders waiting for Plaid settlement."""
    settings, store = _get_store_and_settings()
    fallback = None
    if not (settings.reports_dir / "latest_actions.json").exists() and store.latest_snapshot() is not None:
        fallback = run_analysis(settings, store)
    try:
        saved = record_actions_by_ids(settings.reports_dir, store, ids, fallback_bundle=fallback)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    for leg in saved:
        amt = f"${leg.dollars:,.2f}" if leg.dollars is not None else f"{leg.shares:.4g} sh"
        typer.echo(
            f"Recorded #{leg.id} [{leg.group_id}]: {leg.action.upper()} {amt} {leg.ticker} in {leg.account_label or leg.account_type}"
        )


@pending_app.command("add-manual")
def pending_add_manual_cmd(
    account: str = typer.Option(..., "--account", "-a", help="Account type (taxable, roth_ira, 401k) or account_id."),
    side: Literal["buy", "sell"] = typer.Option(..., "--side", "-s", help="Order side: buy or sell."),
    ticker: str = typer.Option(..., "--ticker", "-t", help="Ticker symbol (e.g., VTI, AMD, 8561)."),
    dollars: Optional[float] = typer.Option(None, "--dollars", "-d", help="Order dollar amount."),
    shares: Optional[float] = typer.Option(None, "--shares", help="Order share count."),
    contribution: bool = typer.Option(False, "--contribution", help="Count this buy as a new contribution toward annual plan."),
    note: str = typer.Option("", "--note", help="Optional note."),
) -> None:
    """Record a manual placed order not listed by action ID."""
    if dollars is None and shares is None:
        typer.echo("Error: Provide at least one of --dollars or --shares.", err=True)
        raise typer.Exit(code=1)

    settings, store = _get_store_and_settings()
    snap = store.latest_snapshot()
    acct_id = account
    acct_label = account
    acct_type = "taxable"

    matched = False
    if snap is not None:
        for a in snap.accounts:
            if a.account_id == account or a.account_type == account.lower():
                acct_id, acct_label, acct_type = a.account_id, a.label, a.account_type
                matched = True
                break
    if not matched:
        for aid, cfg in (settings.profile.get("accounts") or {}).items():
            if aid == account or str(cfg.get("account_type", "")).lower() == account.lower():
                acct_id = aid
                acct_label = str(cfg.get("label", aid))
                acct_type = str(cfg.get("account_type", "taxable"))
                matched = True
                break
    if not matched:
        typer.echo(f"Error: Could not match account '{account}'. Use taxable, roth_ira, 401k, or an account_id.", err=True)
        raise typer.Exit(code=1)

    sym = ticker.strip().upper()
    b_sh, b_val = 0.0, 0.0
    if snap is not None:
        for h in snap.holdings:
            if h.account_id == acct_id and h.ticker.upper() == sym:
                b_sh += float(h.shares)
                b_val += float(h.market_value)

    now = datetime.now(timezone.utc)
    gid = f"M-{int(now.timestamp())}"
    saved = store.add_pending_legs(
        [
            PendingTrade(
                group_id=gid,
                account_id=acct_id,
                account_label=acct_label,
                account_type=acct_type,  # type: ignore[arg-type]
                action=side,
                ticker=sym,
                dollars=dollars,
                shares=shares,
                is_contribution=contribution,
                note=note or f"Manual {side.upper()} {sym}",
                placed_at=now,
                baseline_shares=round(b_sh, 6),
                baseline_value=round(b_val, 2),
                status="pending",
            )
        ]
    )
    leg = saved[0]
    amt = f"${leg.dollars:,.2f}" if leg.dollars is not None else f"{leg.shares:.4g} sh"
    typer.echo(f"Recorded #{leg.id} [{leg.group_id}]: {leg.action.upper()} {amt} {leg.ticker} in {acct_label}")


@pending_app.command("list")
def pending_list_cmd() -> None:
    """Show active pending trades and any resolved within the last 3 days."""
    from datetime import timedelta

    _, store = _get_store_and_settings()
    rows = store.list_pending(
        statuses=("pending",),
        include_resolved_since=datetime.now(timezone.utc) - timedelta(days=3),
    )
    if not rows:
        typer.echo("No pending trades.")
        return
    for r in rows:
        amt = f"${r.dollars:,.2f}" if r.dollars is not None else f"{r.shares:.4g} sh"
        extra = f" ({r.resolved_reason})" if r.resolved_reason else ""
        typer.echo(
            f"#{r.id} [{r.group_id}] {r.status.upper()}: {r.action.upper()} {amt} {r.ticker} "
            f"in {r.account_label or r.account_type} (placed {r.placed_at.date().isoformat()}){extra}"
        )


@pending_app.command("remove")
def pending_remove_cmd(
    target: str = typer.Argument(..., help="Numeric trade ID (e.g. 3) or group ID (e.g. T1, M-123)."),
) -> None:
    """Cancel a pending trade (or all legs of a group ID)."""
    _, store = _get_store_and_settings()
    n = store.cancel_pending(target)
    typer.echo(f"Cancelled {n} pending trade leg(s)." if n else f"No active pending trade matched '{target}'.")


@pending_app.command("clear")
def pending_clear_cmd() -> None:
    """Cancel all active pending trades."""
    _, store = _get_store_and_settings()
    n = store.clear_pending()
    typer.echo(f"Cleared {n} active pending trade leg(s).")


@app.command("scan-emails")
def scan_emails_cmd(
    days: int = typer.Option(7, "--days", help="Look back N days in Gmail INBOX (read-only)."),
    no_llm: bool = typer.Option(False, "--no-llm", help="Use deterministic email regex parser only."),
) -> None:
    """Read-only Gmail IMAP scan for Fidelity/Vanguard trade confirmation emails -> pending_trades."""
    settings, store = _get_store_and_settings()
    llm = None
    if not no_llm and settings.llm_backend != "none":
        if settings.llm_backend != "gemini_api" or settings.gemini_api_key:
            llm = build_llm_client(
                settings.llm_backend,
                store=store,
                gemini_api_key=settings.gemini_api_key,
                max_calls_per_run=settings.llm_max_calls_per_run,
            )
    added, notes = scan_broker_confirmation_emails(settings, store, days=days, llm=llm)
    for leg in added:
        amt = f"${leg.dollars:,.2f}" if leg.dollars is not None else f"{leg.shares:.4g} sh"
        typer.echo(
            f"Auto-pending #{leg.id} [{leg.group_id}]: {leg.action.upper()} {amt} {leg.ticker} in {leg.account_label or leg.account_type}"
        )
    if not added and not notes:
        typer.echo("No new Fidelity/Vanguard trade confirmation emails found.")
    for n in notes:
        typer.echo(n)


@state_app.command("pack")
def state_pack_cmd(
    out: Path = typer.Option(Path("state.enc"), "--out", "-o", help="Output encrypted state archive path."),
    key: Optional[str] = typer.Option(None, "--key", help="Encryption key (defaults to STATE_ENCRYPTION_KEY env var)."),
) -> None:
    """Pack and encrypt portfolio.db, profile.yaml, and latest reports for CI storage."""
    settings, _ = _get_store_and_settings()
    enc_key = (key or os.environ.get("STATE_ENCRYPTION_KEY", "")).strip()
    if not enc_key:
        typer.echo("Error: Set STATE_ENCRYPTION_KEY or pass --key.", err=True)
        raise typer.Exit(code=1)
    packed = pack_state(settings.root, out, enc_key)
    typer.echo(f"Packed {len(packed)} state file(s) -> {out}")


@state_app.command("unpack")
def state_unpack_cmd(
    inp: Path = typer.Option(Path("state.enc"), "--in", "-i", exists=True, help="Encrypted state archive path."),
    key: Optional[str] = typer.Option(None, "--key", help="Encryption key (defaults to STATE_ENCRYPTION_KEY env var)."),
) -> None:
    """Decrypt and restore portfolio.db, profile.yaml, and latest reports from an archive."""
    settings, _ = _get_store_and_settings()
    enc_key = (key or os.environ.get("STATE_ENCRYPTION_KEY", "")).strip()
    if not enc_key:
        typer.echo("Error: Set STATE_ENCRYPTION_KEY or pass --key.", err=True)
        raise typer.Exit(code=1)
    extracted = unpack_state(inp, settings.root, enc_key)
    typer.echo(f"Unpacked {len(extracted)} state file(s) into {settings.root}")
