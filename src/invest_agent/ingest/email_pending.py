"""Read-only Gmail IMAP scanner for Fidelity & Vanguard trade/exchange confirmation emails."""

from __future__ import annotations

import email
import imaplib
import re
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from invest_agent.agents.llm import LLMClient, extract_json_block
from invest_agent.config import Settings
from invest_agent.models import PendingTrade, Snapshot
from invest_agent.store import PortfolioStore

ALLOWED_BROKER_DOMAINS = ("fidelity.com", "vanguard.com")

TRADE_SUBJECT_KEYWORDS = (
    "order",
    "trade",
    "executed",
    "filled",
    "exchange",
    "confirmation",
    "transaction",
    "rebalance",
    "purchase",
    "redemption",
    "bought",
    "sold",
    "submitted",
    "received",
)

EXCLUDE_SUBJECT_KEYWORDS = (
    "statement",
    "1099",
    "tax form",
    "security code",
    "verification code",
    "one-time",
    "password",
    "newsletter",
    "webinar",
    "dividend",
    "proxy",
    "prospectus",
    "privacy",
    "alert settings",
)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip = True
        elif tag.lower() in {"br", "p", "div", "tr", "li", "td", "th"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._chunks.append(data)

    def text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


def _strip_html(raw: str) -> str:
    if "<html" in raw.lower() or "<body" in raw.lower() or "<div" in raw.lower() or "<td" in raw.lower():
        parser = _HTMLTextExtractor()
        parser.feed(raw)
        return parser.text()
    return raw


def _decode_hdr(val: str | None) -> str:
    if not val:
        return ""
    parts: list[str] = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts)


def is_allowed_broker_sender(from_hdr: str) -> bool:
    _, addr = parseaddr(from_hdr or "")
    if "@" not in addr:
        return False
    domain = addr.split("@", 1)[1].lower().strip()
    return any(domain == d or domain.endswith("." + d) for d in ALLOWED_BROKER_DOMAINS)


def is_trade_confirmation_subject(subject: str) -> bool:
    low = (subject or "").lower()
    if any(bad in low for bad in EXCLUDE_SUBJECT_KEYWORDS):
        return False
    return any(good in low for good in TRADE_SUBJECT_KEYWORDS)


def _resolve_ticker(token: str, asset_classes_cfg: dict[str, Any]) -> str:
    cleaned = re.sub(r"\s+", " ", (token or "").strip()).strip(".,:;()[]{}")
    if not cleaned:
        return ""
    tickers_cfg = asset_classes_cfg.get("tickers") or {}
    # Direct ticker match (e.g. "M219", "NVDA", "8561", "VTI")
    upper = cleaned.upper()
    if upper in tickers_cfg:
        return upper
    # Look for parenthesized ticker like "Developed Mkts Idx Trust (8561)"
    m = re.search(r"\(([A-Z0-9]{2,6})\)", upper)
    if m and m.group(1) in tickers_cfg:
        return m.group(1)
    # Name pattern lookup
    low = cleaned.lower()
    for pat in asset_classes_cfg.get("name_patterns") or []:
        needle = str(pat.get("match") or "").lower()
        if needle and needle in low and pat.get("ticker"):
            return str(pat["ticker"]).upper()
    # Fallback: single uppercase ticker token
    if re.fullmatch(r"[A-Z]{1,5}", upper) or re.fullmatch(r"\d{4}", upper):
        return upper
    return ""


def _resolve_account(
    sender: str,
    text: str,
    snapshot: Snapshot | None,
    profile: dict[str, Any],
) -> tuple[str, str, str]:
    sender_low = (sender or "").lower()
    low = f"{sender}\n{text}".lower()
    if any(k in low for k in ("401(k)", "401k", "retirement plan", "m219", "8561", "7555", "7553", "vemrx")):
        target_type = "401k"
    elif any(k in low for k in ("roth", "ira")):
        target_type = "roth_ira"
    elif "vanguard" in sender_low:
        target_type = "roth_ira"
    elif "fidelity" in sender_low or "fidelity" in low:
        target_type = "taxable"
    else:
        target_type = "taxable"

    if snapshot is not None:
        for a in snapshot.accounts:
            if a.account_type == target_type:
                return a.account_id, a.label, a.account_type
    for aid, cfg in (profile.get("accounts") or {}).items():
        if str(cfg.get("account_type", "")).lower() == target_type:
            return aid, str(cfg.get("label", aid)), target_type
    return target_type, target_type, target_type


def _baselines_from_snapshot(snapshot: Snapshot | None) -> dict[tuple[str, str], tuple[float, float]]:
    baselines: dict[tuple[str, str], tuple[float, float]] = {}
    if snapshot is None:
        return baselines
    for h in snapshot.holdings:
        key = (h.account_id, h.ticker.upper())
        sh, val = baselines.get(key, (0.0, 0.0))
        baselines[key] = (sh + float(h.shares), val + float(h.market_value))
    return baselines


def _scrub_for_llm(text: str) -> str:
    cleaned = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[EMAIL]", text)
    cleaned = re.sub(r"\b[A-Z]?\d{6,}\b", "[ACCT]", cleaned)
    cleaned = re.sub(r"[xX*]{4,}\d{2,4}", "[ACCT]", cleaned)
    return cleaned[:3000]


def parse_broker_confirmation_text(
    sender: str,
    subject: str,
    body: str,
    email_dt: datetime,
    snapshot: Snapshot | None,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    llm: LLMClient | None = None,
    model: str = "",
) -> list[PendingTrade]:
    """Parse Fidelity/Vanguard confirmation text into PendingTrade legs."""
    if not is_allowed_broker_sender(sender) or not is_trade_confirmation_subject(subject):
        return []

    plain = _strip_html(body)
    combined = f"{subject}\n{plain}"
    acct_id, acct_label, acct_type = _resolve_account(sender, combined, snapshot, profile)
    baselines = _baselines_from_snapshot(snapshot)
    placed_dt = email_dt.astimezone(timezone.utc) if email_dt.tzinfo else email_dt.replace(tzinfo=timezone.utc)
    gid = f"E-{placed_dt.strftime('%m%d%H%M')}"

    raw_legs: list[dict[str, Any]] = []

    # 1. Exchange / transfer pattern (common in Vanguard 401k)
    ex_pat = re.compile(
        r"(?:exchange|transfer)\s+(?:of\s+\$?([\d,]+(?:\.\d{1,2})?)\s+)?from\s+([^\n;]+?)\s+to\s+([^\n;]+?)(?:\s+for\s+\$?([\d,]+(?:\.\d{1,2})?))?(?:[\n.;]|$)",
        re.IGNORECASE,
    )
    for m in ex_pat.finditer(plain):
        amt_str = m.group(1) or m.group(4)
        if not amt_str:
            amt_near = re.search(r"\$\s*([\d,]+(?:\.\d{1,2})?)", plain[m.start() : m.end() + 120])
            amt_str = amt_near.group(1) if amt_near else None
        dollars = float(amt_str.replace(",", "")) if amt_str else None
        from_tk = _resolve_ticker(m.group(2), asset_classes_cfg)
        to_tk = _resolve_ticker(m.group(3), asset_classes_cfg)
        if from_tk and to_tk and dollars and dollars > 0:
            raw_legs.append({"action": "sell", "ticker": from_tk, "dollars": dollars, "shares": None})
            raw_legs.append({"action": "buy", "ticker": to_tk, "dollars": dollars, "shares": None})

    # 2. Explicit share / dollar buy/sell lines
    if not raw_legs:
        sh_pat = re.compile(
            r"\b(bought|buy|purchased|sold|sell)\b(?:\s+order(?:\s+to)?)?\s+([\d,]+(?:\.\d+)?)\s+(?:shares?\s+(?:of\s+)?)?([A-Z]{1,5}|\d{4})\b",
            re.IGNORECASE,
        )
        for m in sh_pat.finditer(plain):
            side = "buy" if m.group(1).lower() in {"bought", "buy", "purchased"} else "sell"
            shares = float(m.group(2).replace(",", ""))
            tk = _resolve_ticker(m.group(3), asset_classes_cfg)
            if tk and shares > 0:
                raw_legs.append({"action": side, "ticker": tk, "dollars": None, "shares": shares})

    if not raw_legs:
        dl_pat = re.compile(
            r"\b(bought|buy|purchased|sold|sell)\b\s+\$\s*([\d,]+(?:\.\d{1,2})?)\s+(?:of\s+)?([A-Z]{1,5}|\d{4})\b",
            re.IGNORECASE,
        )
        for m in dl_pat.finditer(plain):
            side = "buy" if m.group(1).lower() in {"bought", "buy", "purchased"} else "sell"
            dollars = float(m.group(2).replace(",", ""))
            tk = _resolve_ticker(m.group(3), asset_classes_cfg)
            if tk and dollars > 0:
                raw_legs.append({"action": side, "ticker": tk, "dollars": dollars, "shares": None})

    # 3. Structured label format: Action: Buy / Symbol: NVDA / Quantity: 15
    if not raw_legs:
        act_m = re.search(r"(?:Action|Order\s*Type|Transaction)\s*:\s*(Buy|Sell)", plain, re.IGNORECASE)
        sym_m = re.search(r"(?:Symbol|Ticker|Security)\s*:\s*([A-Z0-9]{2,6})", plain, re.IGNORECASE)
        qty_m = re.search(r"(?:Quantity|Shares)\s*:\s*([\d,]+(?:\.\d+)?)", plain, re.IGNORECASE)
        amt_m = re.search(r"(?:Amount|Total|Estimated\s*Total)\s*:\s*\$?\s*([\d,]+(?:\.\d{1,2})?)", plain, re.IGNORECASE)
        if act_m and sym_m and (qty_m or amt_m):
            tk = _resolve_ticker(sym_m.group(1), asset_classes_cfg)
            if tk:
                raw_legs.append(
                    {
                        "action": act_m.group(1).lower(),
                        "ticker": tk,
                        "dollars": float(amt_m.group(1).replace(",", "")) if amt_m else None,
                        "shares": float(qty_m.group(1).replace(",", "")) if qty_m else None,
                    }
                )

    # 4. Optional privacy-scrubbed LLM fallback if deterministic regex found nothing
    if not raw_legs and llm is not None and model:
        prompt = (
            "Extract brokerage trade/exchange order legs from this redacted confirmation email.\n"
            'Return ONLY JSON: {"is_trade_order": true/false, "legs": [{"action": "buy"|"sell", "ticker_or_fund": "...", "dollars": number|null, "shares": number|null}]}.\n'
            f"Subject: {_scrub_for_llm(subject)}\nBody:\n{_scrub_for_llm(plain)}"
        )
        try:
            data = extract_json_block(llm.complete(prompt, model=model))
            if data.get("is_trade_order"):
                for item in data.get("legs") or []:
                    side = str(item.get("action") or "").lower()
                    tk = _resolve_ticker(str(item.get("ticker_or_fund") or ""), asset_classes_cfg)
                    dl = float(item["dollars"]) if item.get("dollars") else None
                    sh = float(item["shares"]) if item.get("shares") else None
                    if side in {"buy", "sell"} and tk and ((dl and dl > 0) or (sh and sh > 0)):
                        raw_legs.append({"action": side, "ticker": tk, "dollars": dl, "shares": sh})
        except Exception:
            pass

    out: list[PendingTrade] = []
    for leg in raw_legs:
        tk = leg["ticker"]
        b_sh, b_val = baselines.get((acct_id, tk), (0.0, 0.0))
        out.append(
            PendingTrade(
                group_id=gid,
                account_id=acct_id,
                account_label=acct_label,
                account_type=acct_type,  # type: ignore[arg-type]
                action=leg["action"],
                ticker=tk,
                dollars=leg["dollars"],
                shares=leg["shares"],
                note=f"Auto from email: {subject[:80]}",
                placed_at=placed_dt,
                baseline_shares=round(b_sh, 6),
                baseline_value=round(b_val, 2),
                status="pending",
            )
        )
    return out


def _is_duplicate_pending(cand: PendingTrade, existing: list[PendingTrade]) -> bool:
    for ex in existing:
        if ex.account_id != cand.account_id or ex.action != cand.action or ex.ticker.upper() != cand.ticker.upper():
            continue
        if cand.dollars is not None and ex.dollars is not None:
            if abs(cand.dollars - ex.dollars) <= max(25.0, 0.10 * ex.dollars):
                return True
        if cand.shares is not None and ex.shares is not None:
            if abs(cand.shares - ex.shares) <= max(0.05, 0.10 * ex.shares):
                return True
        if cand.dollars is None and cand.shares is None:
            return True
    return False


def _extract_email_body(msg: email.message.Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            decoded = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)
    return "\n".join(plain_parts) if plain_parts else "\n".join(html_parts)


def scan_broker_confirmation_emails(
    settings: Settings,
    store: PortfolioStore,
    days: int = 7,
    llm: LLMClient | None = None,
) -> tuple[list[PendingTrade], list[str]]:
    """Read-only Gmail IMAP scan for recent Fidelity/Vanguard trade confirmation emails."""
    if not settings.imap_scan_broker_emails:
        return [], ["Broker email scanning disabled (IMAP_SCAN_BROKER_EMAILS=false)."]
    user = settings.smtp_user
    password = (settings.smtp_password or "").replace(" ", "")
    if not settings.imap_host or not user or not password:
        return [], ["IMAP credentials not configured; skipped broker email scan."]

    since_str = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
    snap = store.latest_snapshot()
    existing = store.list_pending(statuses=("pending",))
    added: list[PendingTrade] = []
    notes: list[str] = []

    try:
        with imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port) as imap:
            imap.login(user, password)
            imap.select("INBOX", readonly=True)

            msg_ids: set[bytes] = set()
            for needle in ("fidelity", "vanguard"):
                typ, data = imap.search(None, f'(SINCE "{since_str}" FROM "{needle}")')
                if typ == "OK" and data and data[0]:
                    msg_ids.update(data[0].split())

            for mid in sorted(msg_ids):
                typ, fetched = imap.fetch(mid, "(BODY.PEEK[])")
                if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                    continue
                msg = email.message_from_bytes(fetched[0][1])
                message_id = (msg.get("Message-ID") or "").strip() or f"imap-{mid.decode(errors='ignore')}"
                if store.has_seen_broker_email(message_id):
                    continue

                sender = _decode_hdr(msg.get("From"))
                subject = _decode_hdr(msg.get("Subject"))
                if not is_allowed_broker_sender(sender) or not is_trade_confirmation_subject(subject):
                    store.mark_seen_broker_email(message_id, subject, parsed_legs=0)
                    continue

                try:
                    email_dt = parsedate_to_datetime(msg.get("Date") or "")
                except Exception:
                    email_dt = datetime.now(timezone.utc)
                if email_dt.tzinfo is None:
                    email_dt = email_dt.replace(tzinfo=timezone.utc)

                body = _extract_email_body(msg)
                legs = parse_broker_confirmation_text(
                    sender=sender,
                    subject=subject,
                    body=body,
                    email_dt=email_dt,
                    snapshot=snap,
                    profile=settings.profile,
                    asset_classes_cfg=settings.asset_classes,
                    llm=llm,
                    model=settings.cheap_model,
                )
                to_save = [leg for leg in legs if not _is_duplicate_pending(leg, existing + added)]
                if to_save:
                    saved = store.add_pending_legs(to_save)
                    added.extend(saved)
                    notes.append(f"Auto-recorded {len(saved)} pending leg(s) from email: {subject[:60]}")
                store.mark_seen_broker_email(message_id, subject, parsed_legs=len(to_save))
    except Exception as exc:  # noqa: BLE001 - email scan must never crash report pipeline
        notes.append(f"Broker email scan warning: {exc}")

    return added, notes
