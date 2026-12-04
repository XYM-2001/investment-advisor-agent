"""CSV parsers for Fidelity and Vanguard exports plus inbox auto-importer."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

from invest_agent.models import Account, AccountType, Holding, Lot, Transaction, TxType


def _clean_money(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in {"--", "N/A", "n/a", "nan", "None"}:
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    s = s.replace("$", "").replace(",", "").replace("+", "").strip()
    if not s:
        return None
    try:
        num = float(s)
        return -num if neg else num
    except ValueError:
        return None


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in {"--", "N/A", "n/a", "nan", "None"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_date(val: str) -> date | None:
    s = (val or "").strip()
    if not s or s in {"--", "N/A"}:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%b %d, %Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _normalize_ticker(symbol: str, description: str = "") -> str:
    sym = (symbol or "").strip().upper().rstrip("*")
    if not sym or sym in {"CASH", "CORE", "FCASH"}:
        return "CASH"
    if sym.startswith("SPAXX"):
        return "SPAXX"
    if sym.startswith("FDRXX"):
        return "FDRXX"
    if sym.startswith("VMFXX"):
        return "VMFXX"
    # Clean Fidelity/Vanguard trailing markers like "VTI**"
    sym = re.sub(r"[^A-Z0-9.\-]", "", sym)
    if not sym and "MONEY MARKET" in description.upper():
        return "CASH"
    return sym or "CASH"


def enrich_holding_classification(
    holding: Holding, asset_classes_cfg: dict[str, Any]
) -> Holding:
    """Attach asset_class_mix, expense_ratio, is_broad_index, unclassified."""
    tickers_map = asset_classes_cfg.get("tickers", {})
    info = tickers_map.get(holding.ticker.upper())
    if not info and holding.name:
        name_lower = holding.name.lower()
        for pat in asset_classes_cfg.get("name_patterns") or []:
            needle = str(pat.get("match") or "").lower()
            if needle and needle in name_lower:
                info = pat
                if pat.get("ticker") and (
                    not holding.ticker or holding.ticker.upper().startswith(("CIT_", "UNKN"))
                ):
                    holding.ticker = str(pat["ticker"]).upper()
                break

    if info:
        holding.asset_class_mix = {
            str(k): float(v) for k, v in (info.get("mix") or {}).items()
        }
        er = info.get("expense_ratio")
        holding.expense_ratio = float(er) if er is not None else None
        holding.is_broad_index = bool(info.get("is_broad_index", False))
        holding.unclassified = False
    else:
        holding.asset_class_mix = {"unclassified": 1.0}
        holding.expense_ratio = None
        holding.is_broad_index = False
        holding.unclassified = True
    return holding


def _map_tx_type(raw_action: str) -> TxType:
    a = (raw_action or "").upper()
    if any(k in a for k in ("YOU BOUGHT", "BUY", "REINVEST", "PURCHASE", "EXCHANGE IN")):
        if "CONTRIB" in a:
            return "contribution"
        return "buy"
    if any(k in a for k in ("YOU SOLD", "SELL", "REDEMPTION", "EXCHANGE OUT")):
        return "sell"
    if any(k in a for k in ("CONTRIB", "PAYROLL", "DEPOSIT", "EMPLOYEE", "EMPLOYER")):
        return "contribution"
    if any(k in a for k in ("DIVIDEND", "CAPITAL GAIN", "DISTRIBUTION", "INTEREST")):
        return "dividend"
    if "FEE" in a:
        return "fee"
    return "other"


def _tx_id(account_id: str, tx_date: date, tx_type: str, ticker: str, amount: float, idx: int) -> str:
    raw = f"{account_id}|{tx_date.isoformat()}|{tx_type}|{ticker}|{amount:.2f}|{idx}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _resolve_account_meta(
    account_id: str,
    profile: dict[str, Any],
    default_type: AccountType = "taxable",
    default_institution: str = "unknown",
) -> tuple[str, AccountType, str]:
    accounts_cfg = profile.get("accounts", {})
    cfg = accounts_cfg.get(account_id, {})
    label = cfg.get("label", account_id)
    acct_type: AccountType = cfg.get("account_type", default_type)
    institution = cfg.get("institution", default_institution)
    return label, acct_type, institution


def match_account_id_from_text(
    text: str, profile: dict[str, Any], fallback_account_id: str | None = None
) -> str | None:
    """Match an account key in profile.yaml using account_number_match substring."""
    haystack = (text or "").strip().lower()
    if not haystack:
        return fallback_account_id
    for acct_id, cfg in (profile.get("accounts") or {}).items():
        matcher = str(cfg.get("account_number_match", "")).strip().lower()
        if matcher and matcher in haystack:
            return acct_id
    return fallback_account_id


def detect_csv_format(path: Path) -> str:
    """Detect CSV type: fidelity_positions | fidelity_lots | fidelity_history | vanguard_ofx."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:15]
    header_blob = "\n".join(lines).lower()
    if "investment name" in header_blob and ("share price" in header_blob or "trade date" in header_blob):
        return "vanguard_ofx"
    if "run date" in header_blob and "action" in header_blob:
        return "fidelity_history"
    if "acquired" in header_blob and ("term" in header_blob or "holding period" in header_blob):
        return "fidelity_lots"
    if "symbol" in header_blob and ("current value" in header_blob or "last price" in header_blob):
        return "fidelity_positions"
    if "account number" in header_blob and "shares" in header_blob:
        return "vanguard_ofx"
    raise ValueError(f"Unrecognized CSV format for {path}")


def parse_fidelity_positions(
    path: Path,
    account_id: str,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> tuple[Account, list[Holding]]:
    """Parse Fidelity Portfolio_Positions_*.csv into an Account and Holdings."""
    label, acct_type, institution = _resolve_account_meta(
        account_id, profile, default_type="taxable", default_institution="fidelity"
    )
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    # Find header line containing Symbol
    start_idx = 0
    for i, ln in enumerate(lines):
        if "Symbol" in ln and ("Current Value" in ln or "Quantity" in ln):
            start_idx = i
            break

    reader = csv.DictReader(lines[start_idx:])
    holdings: list[Holding] = []
    acct_number_seen = ""

    for row in reader:
        # Fidelity appends empty lines and legal disclaimers at the bottom
        sym_raw = (row.get("Symbol") or "").strip()
        desc = (row.get("Description") or "").strip()
        if not sym_raw and not desc:
            continue
        if sym_raw.startswith("The data") or "Brokerage services" in sym_raw:
            break

        acct_num = (row.get("Account Number") or row.get("Account Name/Number") or "").strip()
        if acct_num and not acct_number_seen:
            acct_number_seen = acct_num

        # If file contains multiple accounts and this row belongs to a different matched account, filter it
        if acct_num:
            matched = match_account_id_from_text(acct_num, profile)
            if matched and matched != account_id:
                continue

        ticker = _normalize_ticker(sym_raw, desc)
        current_val = _clean_money(row.get("Current Value")) or 0.0
        qty = _clean_float(row.get("Quantity"))
        price = _clean_money(row.get("Last Price"))

        if ticker in {"CASH", "SPAXX", "FDRXX", "FZFXX"} and qty is None:
            qty = current_val
            price = 1.0
        qty = qty or 0.0
        if price is None and qty > 0:
            price = current_val / qty
        price = price or 0.0

        cost_basis = _clean_money(row.get("Cost Basis Total"))
        if cost_basis is None:
            avg_cost = _clean_money(row.get("Average Cost Basis"))
            if avg_cost is not None and qty > 0:
                cost_basis = round(avg_cost * qty, 2)

        basis_source = "average" if cost_basis is not None else "unknown"
        if current_val == 0.0 and qty == 0.0:
            continue

        h = Holding(
            account_id=account_id,
            account_type=acct_type,
            ticker=ticker,
            name=desc or ticker,
            shares=qty,
            price=price,
            market_value=current_val,
            cost_basis_total=cost_basis,
            basis_source=basis_source,
        )
        holdings.append(enrich_holding_classification(h, asset_classes_cfg))

    total_val = round(sum(h.market_value for h in holdings), 2)
    masked = acct_number_seen[-4:] if len(acct_number_seen) >= 4 else acct_number_seen
    account = Account(
        account_id=account_id,
        label=label,
        institution=institution,
        account_type=acct_type,
        account_number_masked=f"***{masked}" if masked else "",
        total_value=total_val,
    )
    return account, holdings


def parse_fidelity_lots(path: Path) -> dict[str, list[Lot]]:
    """Parse optional Fidelity Unrealized Gain/Loss (lot-level) CSV keyed by ticker."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    start_idx = 0
    for i, ln in enumerate(lines):
        if "Symbol" in ln and "Acquired" in ln:
            start_idx = i
            break
    reader = csv.DictReader(lines[start_idx:])
    lots_by_ticker: dict[str, list[Lot]] = {}
    for idx, row in enumerate(reader):
        sym = _normalize_ticker(row.get("Symbol") or "")
        if not sym or sym.startswith("THE DATA"):
            continue
        qty = _clean_float(row.get("Quantity"))
        basis = _clean_money(row.get("Cost Basis") or row.get("Cost Basis Total"))
        if qty is None or basis is None or qty <= 0:
            continue
        acq = _parse_date(row.get("Acquired") or row.get("Acquired Date") or "")
        term_raw = (row.get("Term") or row.get("Holding Period") or "").strip().lower()
        term: str = "unknown"
        if "short" in term_raw:
            term = "short"
        elif "long" in term_raw:
            term = "long"
        lots_by_ticker.setdefault(sym, []).append(
            Lot(
                lot_id=f"{sym}-lot-{idx+1}",
                acquired_date=acq,
                shares=qty,
                cost_basis_total=basis,
                term=term,  # type: ignore[arg-type]
            )
        )
    return lots_by_ticker


def attach_lots_to_holdings(
    holdings: list[Holding], lots_by_ticker: dict[str, list[Lot]]
) -> list[Holding]:
    """Attach parsed tax lots to matching holdings and update basis_source='lot'."""
    for h in holdings:
        lots = lots_by_ticker.get(h.ticker.upper())
        if lots:
            h.lots = lots
            h.cost_basis_total = round(sum(lot.cost_basis_total for lot in lots), 2)
            h.basis_source = "lot"
    return holdings


def parse_fidelity_history(
    path: Path, account_id: str, profile: dict[str, Any]
) -> list[Transaction]:
    """Parse Fidelity Accounts_History.csv into Transaction models."""
    _, acct_type, _ = _resolve_account_meta(
        account_id, profile, default_type="taxable", default_institution="fidelity"
    )
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    start_idx = 0
    for i, ln in enumerate(lines):
        if "Run Date" in ln and "Action" in ln:
            start_idx = i
            break
    reader = csv.DictReader(lines[start_idx:])
    txs: list[Transaction] = []
    for idx, row in enumerate(reader):
        run_dt = _parse_date(row.get("Run Date") or "")
        if not run_dt:
            continue
        acct_text = (row.get("Account") or row.get("Account Number") or "").strip()
        if acct_text:
            matched = match_account_id_from_text(acct_text, profile)
            if matched and matched != account_id:
                continue
        action = (row.get("Action") or "").strip()
        ticker = _normalize_ticker(row.get("Symbol") or "", action)
        qty = _clean_float(row.get("Quantity")) or 0.0
        amount = _clean_money(row.get("Amount ($)") or row.get("Amount")) or 0.0
        tx_type = _map_tx_type(action)
        txs.append(
            Transaction(
                tx_id=_tx_id(account_id, run_dt, tx_type, ticker, amount, idx),
                account_id=account_id,
                account_type=acct_type,
                tx_date=run_dt,
                tx_type=tx_type,
                ticker=ticker,
                shares=abs(qty),
                amount=amount,
                description=action,
            )
        )
    return txs


def parse_vanguard_ofx_csv(
    path: Path,
    account_id: str,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> tuple[Account, list[Holding], list[Transaction]]:
    """Parse Vanguard OfxDownload.csv (supports holdings, transactions, or dual-section CSV)."""
    label, acct_type, institution = _resolve_account_meta(
        account_id, profile, default_type="roth_ira", default_institution="vanguard"
    )
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    # Split into blank-line-separated blocks
    blocks: list[list[str]] = []
    cur: list[str] = []
    for ln in text.splitlines():
        if not ln.strip():
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(ln)
    if cur:
        blocks.append(cur)

    holdings: list[Holding] = []
    txs: list[Transaction] = []
    acct_num_seen = ""

    for block in blocks:
        header_lower = block[0].lower()
        reader = csv.DictReader(io.StringIO("\n".join(block)))
        if "trade date" in header_lower or "transaction type" in header_lower:
            for idx, row in enumerate(reader):
                acct_num = (row.get("Account Number") or "").strip()
                if acct_num:
                    matched = match_account_id_from_text(acct_num, profile)
                    if matched and matched != account_id:
                        continue
                dt = _parse_date(row.get("Trade Date") or row.get("Settlement Date") or "")
                if not dt:
                    continue
                raw_type = (row.get("Transaction Type") or row.get("Transaction Description") or "").strip()
                tx_type = _map_tx_type(raw_type)
                ticker = _normalize_ticker(
                    row.get("Symbol") or "", row.get("Investment Name") or ""
                )
                shares = _clean_float(row.get("Shares")) or 0.0
                amount = _clean_money(row.get("Net Amount") or row.get("Principal Amount")) or 0.0
                txs.append(
                    Transaction(
                        tx_id=_tx_id(account_id, dt, tx_type, ticker, amount, idx),
                        account_id=account_id,
                        account_type=acct_type,
                        tx_date=dt,
                        tx_type=tx_type,
                        ticker=ticker,
                        shares=abs(shares),
                        amount=amount,
                        description=raw_type,
                    )
                )
        elif "shares" in header_lower and ("total value" in header_lower or "share price" in header_lower):
            for row in reader:
                acct_num = (row.get("Account Number") or "").strip()
                if acct_num and not acct_num_seen:
                    acct_num_seen = acct_num
                if acct_num:
                    matched = match_account_id_from_text(acct_num, profile)
                    if matched and matched != account_id:
                        continue
                inv_name = (row.get("Investment Name") or "").strip()
                ticker = _normalize_ticker(row.get("Symbol") or "", inv_name)
                shares = _clean_float(row.get("Shares")) or 0.0
                price = _clean_money(row.get("Share Price")) or 0.0
                total_val = _clean_money(row.get("Total Value"))
                if total_val is None:
                    total_val = round(shares * price, 2)
                cost_basis = _clean_money(row.get("Cost Basis") or row.get("Cost Basis Total"))
                basis_source = "average" if cost_basis is not None else "unknown"
                if total_val == 0.0 and shares == 0.0:
                    continue
                h = Holding(
                    account_id=account_id,
                    account_type=acct_type,
                    ticker=ticker,
                    name=inv_name or ticker,
                    shares=shares,
                    price=price,
                    market_value=total_val,
                    cost_basis_total=cost_basis,
                    basis_source=basis_source,
                )
                holdings.append(enrich_holding_classification(h, asset_classes_cfg))

    total_val = round(sum(h.market_value for h in holdings), 2)
    masked = acct_num_seen[-4:] if len(acct_num_seen) >= 4 else acct_num_seen
    account = Account(
        account_id=account_id,
        label=label,
        institution=institution,
        account_type=acct_type,
        account_number_masked=f"***{masked}" if masked else "",
        total_value=total_val,
    )
    return account, holdings, txs


def detect_accounts_in_csv(path: Path, profile: dict[str, Any]) -> list[str]:
    """Return matching profile account_ids present in a CSV file."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    found: list[str] = []
    for acct_id, cfg in (profile.get("accounts") or {}).items():
        matcher = str(cfg.get("account_number_match", "")).strip()
        if matcher and matcher.lower() in text.lower():
            found.append(acct_id)
    return found


def import_csv_file(
    path: Path,
    account_id: str | None,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
    lots_path: Path | None = None,
) -> dict[str, tuple[Account | None, list[Holding], list[Transaction]]]:
    """Import a CSV into normalized per-account records."""
    fmt = detect_csv_format(path)
    target_accounts = [account_id] if account_id else detect_accounts_in_csv(path, profile)
    if not target_accounts:
        raise ValueError(
            f"Could not determine account for {path.name}. Pass --account or set account_number_match in profile.yaml."
        )

    lots_map = parse_fidelity_lots(lots_path) if lots_path else {}
    results: dict[str, tuple[Account | None, list[Holding], list[Transaction]]] = {}

    for acct_id in target_accounts:
        if fmt == "fidelity_positions":
            acct, holdings = parse_fidelity_positions(path, acct_id, profile, asset_classes_cfg)
            if lots_map:
                attach_lots_to_holdings(holdings, lots_map)
            results[acct_id] = (acct, holdings, [])
        elif fmt == "fidelity_history":
            txs = parse_fidelity_history(path, acct_id, profile)
            results[acct_id] = (None, [], txs)
        elif fmt == "vanguard_ofx":
            acct, holdings, txs = parse_vanguard_ofx_csv(path, acct_id, profile, asset_classes_cfg)
            results[acct_id] = (acct, holdings, txs)
        elif fmt == "fidelity_lots":
            # Caller may attach lots directly; return empty transactions
            results[acct_id] = (None, [], [])
    return results


def scan_inbox_and_import(
    inbox_dir: Path,
    imported_dir: Path,
    store: Any,
    profile: dict[str, Any],
    asset_classes_cfg: dict[str, Any],
) -> list[str]:
    """Scan inbox_dir for newest Fidelity/Vanguard CSVs, import, and archive to imported_dir."""
    if not inbox_dir.exists():
        return []

    patterns = [
        "Portfolio_Positions_*.csv",
        "Accounts_History*.csv",
        "History_for_Account*.csv",
        "OfxDownload*.csv",
    ]
    candidates: list[Path] = []
    for pat in patterns:
        matches = sorted(inbox_dir.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            # Take newest per pattern (or all OfxDownload* if separate Roth + 401k exports)
            if pat.startswith("OfxDownload"):
                candidates.extend(matches)
            else:
                candidates.append(matches[0])

    imported_dir.mkdir(parents=True, exist_ok=True)
    messages: list[str] = []

    for csv_path in candidates:
        try:
            parsed = import_csv_file(csv_path, None, profile, asset_classes_cfg)
        except ValueError as exc:
            messages.append(f"Skipped {csv_path.name}: {exc}")
            continue

        for acct_id, (acct, holdings, txs) in parsed.items():
            if acct is not None:
                store.upsert_account_data(acct, holdings, txs, source=f"inbox:{csv_path.name}")
                messages.append(
                    f"Imported {csv_path.name} -> {acct_id}: {len(holdings)} holdings, {len(txs)} transactions"
                )
            elif txs:
                # Upsert transactions onto existing snapshot or store directly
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
                        existing_acct, existing_holdings, txs, source=f"inbox:{csv_path.name}"
                    )
                messages.append(f"Imported {csv_path.name} -> {acct_id}: {len(txs)} transactions")

        dest = imported_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{csv_path.name}"
        shutil.move(str(csv_path), str(dest))

    return messages
