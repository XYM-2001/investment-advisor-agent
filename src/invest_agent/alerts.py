"""Zero-LLM daily portfolio & watchlist alerts with ntfy.sh / Windows toast / optional SMTP."""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import smtplib
import subprocess
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import requests

from invest_agent.agents.redact import ACCOUNT_TYPE_LABELS
from invest_agent.config import Settings
from invest_agent.market.prices import get_quote_cached
from invest_agent.models import AnalysisBundle
from invest_agent.store import PortfolioStore


def evaluate_alerts(
    settings: Settings,
    store: PortfolioStore,
    bundle: AnalysisBundle,
    price_move_threshold_pct: float = 3.0,
) -> list[tuple[str, str]]:
    """Return list of (alert_key, message) deduplicated against store.alert_state."""
    candidates: list[tuple[str, str]] = []

    # 1. Watchlist price moves
    for sym in bundle.watchlist_tickers:
        try:
            q = get_quote_cached(sym, store=store)
            chg = float(q.get("change_pct") or 0.0)
            if abs(chg) >= price_move_threshold_pct:
                candidates.append(
                    (
                        f"price:{sym}:{bundle.as_of}",
                        f"Watchlist {sym} moved {chg:+.2f}% (price ${q.get('price', 0.0):.2f})",
                    )
                )
        except Exception:
            continue

    # 2. Drift past 5/25 band
    for row in bundle.allocation.household:
        if row.out_of_band:
            candidates.append(
                (
                    f"drift:{row.asset_class}",
                    f"Allocation drift alert: {row.asset_class} is {row.actual_pct:.1f}% vs {row.target_pct:.1f}% target ({row.abs_drift_pct:+.1f}%)",
                )
            )

    acct_safe_labels = {
        a.account_id: ACCOUNT_TYPE_LABELS.get(a.account_type, a.account_type)
        for a in bundle.allocation.by_account
    }

    # 3. Clear TLH opportunities (privacy-safe generic account label)
    for opp in bundle.tlh_opportunities:
        if not opp.wash_sale_risk:
            subs = ", ".join(opp.substitutes[:2]) if opp.substitutes else "see asset_classes.yaml"
            safe_acct = acct_safe_labels.get(opp.account_id, "Taxable")
            candidates.append(
                (
                    f"tlh:{opp.account_id}:{opp.ticker}:{opp.lot_id or 'avg'}",
                    f"TLH opportunity ({opp.basis_note}): {opp.ticker} in {safe_acct} has ${opp.unrealized_loss_dollars:,.2f} loss ({opp.unrealized_loss_pct:.1f}%). Substitutes: {subs}",
                )
            )

    # 4. Contribution pace / limit flags (privacy-safe generic account label)
    for c in bundle.contributions:
        safe_acct = ACCOUNT_TYPE_LABELS.get(c.account_type, c.account_type)
        for fl in c.flags:
            h = hashlib.sha256(fl.encode("utf-8")).hexdigest()[:8]
            candidates.append((f"contrib:{c.account_id}:{h}", f"{safe_acct}: {fl}"))

    # Deduplicate (suppress identical alert within 24 hours)
    now = datetime.now(timezone.utc)
    fresh: list[tuple[str, str]] = []
    for key, msg in candidates:
        prev = store.get_alert_state(key)
        if prev:
            last_dt = datetime.fromisoformat(prev["last_sent_at"])
            if (now - last_dt) < timedelta(hours=24) and prev["payload"].get("msg") == msg:
                continue
        store.set_alert_state(key, {"msg": msg})
        fresh.append((key, msg))

    return fresh


def _markdown_to_html(md_text: str) -> str:
    """Render report Markdown (including tables) into clean mobile-friendly HTML."""
    try:
        from markdown_it import MarkdownIt

        body_html = MarkdownIt("commonmark").enable("table").render(md_text)
        body_html = body_html.replace("<table>", "<div style='overflow-x:auto;'><table>").replace(
            "</table>", "</table></div>"
        )
    except Exception:
        body_html = f"<pre>{html.escape(md_text)}</pre>"

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>"
        "body{font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;line-height:1.5;color:#1f2937;max-width:760px;margin:0 auto;padding:14px;background:#ffffff;}"
        "h1{font-size:20px;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:10px;}"
        "h2{font-size:16px;color:#111827;margin-top:20px;margin-bottom:8px;border-bottom:1px solid #e5e7eb;padding-bottom:4px;}"
        "h3{font-size:14px;color:#1f2937;margin-top:14px;margin-bottom:6px;}"
        "blockquote{margin:10px 0;padding:8px 12px;background:#f9fafb;border-left:4px solid #3b82f6;color:#374151;}"
        "table{border-collapse:collapse;width:100%;margin:10px 0;font-size:12.5px;}"
        "th,td{border:1px solid #d1d5db;padding:6px 8px;text-align:left;vertical-align:top;}"
        "th{background:#f3f4f6;font-weight:600;white-space:nowrap;}"
        "ul{padding-left:18px;margin:6px 0;} li{margin:4px 0;}"
        "code{background:#f3f4f6;padding:1px 4px;border-radius:3px;}"
        "</style></head><body>"
        f"{body_html}"
        "</body></html>"
    )


def send_email_message(
    settings: Settings,
    subject: str,
    plain_body: str,
    html_body: str | None = None,
) -> None:
    """Send an email via SMTP + STARTTLS (strips spaces from Gmail 16-char App Passwords)."""
    em = EmailMessage()
    em["Subject"] = subject
    em["From"] = settings.smtp_user or settings.smtp_to
    em["To"] = settings.smtp_to
    em.set_content(plain_body)
    if html_body:
        em.add_alternative(html_body, subtype="html")

    password = (settings.smtp_password or "").replace(" ", "")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
        s.starttls()
        if settings.smtp_user and password:
            s.login(settings.smtp_user, password)
        s.send_message(em)


def send_notifications(settings: Settings, alerts: list[tuple[str, str]]) -> list[str]:
    """Send alerts via optional SMTP (Gmail), optional ntfy.sh, and Windows toast."""
    if not alerts:
        return ["No new alerts."]

    body = "\n".join(f"- {msg}" for _, msg in alerts)
    title = f"Invest Agent Alerts ({len(alerts)})"
    channels_used: list[str] = []

    if settings.ntfy_url:
        try:
            requests.post(
                settings.ntfy_url,
                data=body.encode("utf-8"),
                headers={"Title": title},
                timeout=10,
            )
            channels_used.append("ntfy.sh")
        except Exception as exc:
            channels_used.append(f"ntfy.sh error: {exc}")

    if settings.smtp_host and settings.smtp_to:
        try:
            send_email_message(
                settings,
                subject=title,
                plain_body=body + "\n\nNot financial advice.",
            )
            channels_used.append("smtp")
        except Exception as exc:
            channels_used.append(f"smtp error: {exc}")

    if os.name == "nt":
        ps = shutil.which("powershell")
        if ps:
            safe_title = title.replace("'", "''")
            safe_body = body[:200].replace("'", "''").replace("\n", "; ")
            ps_cmd = (
                "if (Get-Module -ListAvailable -Name BurntToast) { "
                f"Import-Module BurntToast; New-BurntToastNotification -Text '{safe_title}', '{safe_body}' "
                "} else { Write-Output 'Toast skipped (BurntToast not installed)' }"
            )
            try:
                subprocess.run(
                    [ps, "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                channels_used.append("windows_powershell")
            except Exception:
                pass

    return channels_used or ["console"]


def run_alerts_check(
    settings: Settings, store: PortfolioStore, price_move_threshold_pct: float = 3.0
) -> tuple[list[tuple[str, str]], list[str]]:
    from invest_agent.orchestrator import run_analysis

    if store.latest_snapshot() is None:
        return [], ["No snapshot available."]
    bundle = run_analysis(settings, store)
    alerts = evaluate_alerts(
        settings, store, bundle, price_move_threshold_pct=price_move_threshold_pct
    )
    channels = send_notifications(settings, alerts)
    return alerts, channels


def notify_report_ready(
    settings: Settings, report_path: Path, bundle: AnalysisBundle | None = None
) -> str | None:
    """Send the full formatted report via SMTP (Gmail) and/or a short summary via ntfy.sh."""
    channels: list[str] = []
    md_text = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    if bundle is not None:
        report_label = bundle.as_of
    else:
        m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", md_text[:200])
        report_label = m.group(1) if m else report_path.stem

    if settings.smtp_host and settings.smtp_to:
        try:
            html_body = _markdown_to_html(md_text)
            send_email_message(
                settings,
                subject=f"Invest Agent Report — {report_label}",
                plain_body=md_text,
                html_body=html_body,
            )
            channels.append("smtp")
        except Exception as exc:
            channels.append(f"smtp error: {exc}")

    if settings.ntfy_url:
        if bundle is not None:
            out_of_band = sum(1 for r in bundle.allocation.household if r.out_of_band)
            clear_tlh = sum(1 for o in bundle.tlh_opportunities if not o.wash_sale_risk)
            body = (
                f"Report generated for {bundle.as_of}.\n"
                f"- Asset classes out of 5/25 band: {out_of_band}\n"
                f"- Clear TLH candidates: {clear_tlh}\n"
                f"- Open reports/latest.md (or {report_path.name}) for full details."
            )
        else:
            body = f"Report generated ({report_path.name}). Open reports/latest.md for full details."
        try:
            resp = requests.post(
                settings.ntfy_url,
                data=body.encode("utf-8"),
                headers={"Title": f"Invest Agent Report Ready ({report_label})"},
                timeout=10,
            )
            resp.raise_for_status()
            channels.append("ntfy.sh")
        except Exception as exc:
            channels.append(f"ntfy.sh error: {exc}")

    return ", ".join(channels) if channels else None
