"""SQLite storage for portfolio snapshots, transactions, price cache, LLM cache, and alerts."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from invest_agent.models import Account, Holding, PendingTrade, Snapshot, Transaction


class PortfolioStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account_snapshots (
                    account_id TEXT PRIMARY KEY,
                    updated_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    account_json TEXT NOT NULL,
                    holdings_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    tx_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    account_type TEXT NOT NULL,
                    tx_date TEXT NOT NULL,
                    tx_type TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    shares REAL NOT NULL,
                    amount REAL NOT NULL,
                    description TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS price_cache (
                    cache_key TEXT PRIMARY KEY,
                    as_of_date TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS llm_cache (
                    prompt_hash TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    response_text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alert_state (
                    alert_key TEXT PRIMARY KEY,
                    last_sent_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    account_label TEXT NOT NULL DEFAULT '',
                    account_type TEXT NOT NULL,
                    action TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    dollars REAL,
                    shares REAL,
                    lot_acquired_date TEXT,
                    is_contribution INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    placed_at TEXT NOT NULL,
                    baseline_shares REAL NOT NULL DEFAULT 0.0,
                    baseline_value REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    resolved_at TEXT,
                    resolved_reason TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS contribution_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tax_year INTEGER NOT NULL,
                    account_id TEXT NOT NULL,
                    dollars REAL NOT NULL,
                    logged_at TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS seen_broker_emails (
                    message_id TEXT PRIMARY KEY,
                    seen_at TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    parsed_legs INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def upsert_account_data(
        self,
        account: Account,
        holdings: list[Holding],
        transactions: list[Transaction],
        source: str,
    ) -> Snapshot:
        """Store latest holdings for an account, upsert transactions, and save a consolidated snapshot."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO account_snapshots (account_id, updated_at, source, account_json, holdings_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    source = excluded.source,
                    account_json = excluded.account_json,
                    holdings_json = excluded.holdings_json
                """,
                (
                    account.account_id,
                    now,
                    source,
                    account.model_dump_json(),
                    json.dumps([h.model_dump(mode="json") for h in holdings]),
                ),
            )
            for tx in transactions:
                conn.execute(
                    """
                    INSERT INTO transactions (tx_id, account_id, account_type, tx_date, tx_type, ticker, shares, amount, description)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tx_id) DO UPDATE SET
                        account_id = excluded.account_id,
                        account_type = excluded.account_type,
                        tx_date = excluded.tx_date,
                        tx_type = excluded.tx_type,
                        ticker = excluded.ticker,
                        shares = excluded.shares,
                        amount = excluded.amount,
                        description = excluded.description
                    """,
                    (
                        tx.tx_id,
                        tx.account_id,
                        tx.account_type,
                        tx.tx_date.isoformat(),
                        tx.tx_type,
                        tx.ticker,
                        tx.shares,
                        tx.amount,
                        tx.description,
                    ),
                )
        return self.build_consolidated_snapshot(source=source)

    def save_snapshot(self, snapshot: Snapshot) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO snapshots (snapshot_id, created_at, source, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    snapshot.snapshot_id,
                    snapshot.created_at.isoformat(),
                    snapshot.source,
                    snapshot.model_dump_json(),
                ),
            )

    def build_consolidated_snapshot(self, source: str = "consolidated") -> Snapshot:
        """Assemble a full portfolio snapshot from all stored account snapshots and transactions."""
        with self._connect() as conn:
            acct_rows = conn.execute("SELECT * FROM account_snapshots ORDER BY account_id").fetchall()
            tx_rows = conn.execute("SELECT * FROM transactions ORDER BY tx_date DESC").fetchall()

        accounts: list[Account] = []
        holdings: list[Holding] = []
        for row in acct_rows:
            accounts.append(Account.model_validate_json(row["account_json"]))
            for item in json.loads(row["holdings_json"]):
                holdings.append(Holding.model_validate(item))

        transactions = [
            Transaction(
                tx_id=r["tx_id"],
                account_id=r["account_id"],
                account_type=r["account_type"],
                tx_date=r["tx_date"],
                tx_type=r["tx_type"],
                ticker=r["ticker"],
                shares=r["shares"],
                amount=r["amount"],
                description=r["description"],
            )
            for r in tx_rows
        ]
        now = datetime.now(timezone.utc)
        snap = Snapshot(
            snapshot_id=f"snap-{now.strftime('%Y%m%d%H%M%S%f')}",
            created_at=now,
            source=source,
            accounts=accounts,
            holdings=holdings,
            transactions=transactions,
        )
        self.save_snapshot(snap)
        return snap

    def latest_snapshot(self) -> Snapshot | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM snapshots ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return Snapshot.model_validate_json(row["payload_json"])

    def get_transactions(self) -> list[Transaction]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM transactions ORDER BY tx_date DESC").fetchall()
        return [
            Transaction(
                tx_id=r["tx_id"],
                account_id=r["account_id"],
                account_type=r["account_type"],
                tx_date=r["tx_date"],
                tx_type=r["tx_type"],
                ticker=r["ticker"],
                shares=r["shares"],
                amount=r["amount"],
                description=r["description"],
            )
            for r in rows
        ]

    def get_price_cache(self, cache_key: str, as_of_date: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM price_cache WHERE cache_key = ? AND as_of_date = ?",
                (cache_key, as_of_date),
            ).fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])

    def set_price_cache(self, cache_key: str, as_of_date: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO price_cache (cache_key, as_of_date, payload_json)
                VALUES (?, ?, ?)
                """,
                (cache_key, as_of_date, json.dumps(payload)),
            )

    def get_llm_cache(self, prompt_hash: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT response_text FROM llm_cache WHERE prompt_hash = ?",
                (prompt_hash,),
            ).fetchone()
        return row["response_text"] if row else None

    def set_llm_cache(self, prompt_hash: str, model: str, response_text: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_cache (prompt_hash, model, response_text, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (prompt_hash, model, response_text, now),
            )

    def get_alert_state(self, alert_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_sent_at, payload_json FROM alert_state WHERE alert_key = ?",
                (alert_key,),
            ).fetchone()
        if not row:
            return None
        return {"last_sent_at": row["last_sent_at"], "payload": json.loads(row["payload_json"])}

    def set_alert_state(self, alert_key: str, payload: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO alert_state (alert_key, last_sent_at, payload_json)
                VALUES (?, ?, ?)
                """,
                (alert_key, now, json.dumps(payload)),
            )

    @staticmethod
    def _row_to_pending(row: sqlite3.Row) -> PendingTrade:
        lot_dt = date.fromisoformat(row["lot_acquired_date"]) if row["lot_acquired_date"] else None
        res_at = datetime.fromisoformat(row["resolved_at"]) if row["resolved_at"] else None
        return PendingTrade(
            id=int(row["id"]),
            group_id=row["group_id"],
            account_id=row["account_id"],
            account_label=row["account_label"],
            account_type=row["account_type"],
            action=row["action"],
            ticker=row["ticker"],
            dollars=row["dollars"],
            shares=row["shares"],
            lot_acquired_date=lot_dt,
            is_contribution=bool(row["is_contribution"]),
            note=row["note"],
            placed_at=datetime.fromisoformat(row["placed_at"]),
            baseline_shares=float(row["baseline_shares"]),
            baseline_value=float(row["baseline_value"]),
            status=row["status"],
            resolved_at=res_at,
            resolved_reason=row["resolved_reason"],
        )

    def add_pending_legs(self, legs: list[PendingTrade]) -> list[PendingTrade]:
        saved: list[PendingTrade] = []
        with self._connect() as conn:
            for leg in legs:
                cur = conn.execute(
                    """
                    INSERT INTO pending_trades (
                        group_id, account_id, account_label, account_type, action, ticker,
                        dollars, shares, lot_acquired_date, is_contribution, note,
                        placed_at, baseline_shares, baseline_value, status, resolved_at, resolved_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        leg.group_id,
                        leg.account_id,
                        leg.account_label,
                        leg.account_type,
                        leg.action,
                        leg.ticker.upper(),
                        leg.dollars,
                        leg.shares,
                        leg.lot_acquired_date.isoformat() if leg.lot_acquired_date else None,
                        1 if leg.is_contribution else 0,
                        leg.note,
                        leg.placed_at.isoformat(),
                        leg.baseline_shares,
                        leg.baseline_value,
                        leg.status,
                        leg.resolved_at.isoformat() if leg.resolved_at else None,
                        leg.resolved_reason,
                    ),
                )
                saved.append(leg.model_copy(update={"id": int(cur.lastrowid), "ticker": leg.ticker.upper()}))
        return saved

    def list_pending(
        self,
        statuses: tuple[str, ...] = ("pending",),
        include_resolved_since: datetime | None = None,
    ) -> list[PendingTrade]:
        if not statuses and include_resolved_since is None:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        if include_resolved_since is not None:
            clauses.append("(status IN ('settled', 'expired') AND resolved_at >= ?)")
            params.append(include_resolved_since.isoformat())
        where_sql = " OR ".join(clauses)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM pending_trades WHERE {where_sql} ORDER BY id ASC",
                params,
            ).fetchall()
        return [self._row_to_pending(r) for r in rows]

    def update_pending_status(
        self,
        trade_id: int,
        status: str,
        reason: str = "",
        resolved_at: datetime | None = None,
    ) -> None:
        ts = (resolved_at or datetime.now(timezone.utc)).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_trades
                SET status = ?, resolved_at = ?, resolved_reason = ?
                WHERE id = ?
                """,
                (status, ts, reason, trade_id),
            )

    def cancel_pending(self, target: str) -> int:
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if target.isdigit():
                cur = conn.execute(
                    """
                    UPDATE pending_trades
                    SET status = 'cancelled', resolved_at = ?, resolved_reason = 'Removed by user'
                    WHERE status = 'pending' AND id = ?
                    """,
                    (ts, int(target)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE pending_trades
                    SET status = 'cancelled', resolved_at = ?, resolved_reason = 'Removed by user'
                    WHERE status = 'pending' AND UPPER(group_id) = UPPER(?)
                    """,
                    (ts, target),
                )
            return int(cur.rowcount)

    def clear_pending(self) -> int:
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE pending_trades
                SET status = 'cancelled', resolved_at = ?, resolved_reason = 'Cleared by user'
                WHERE status = 'pending'
                """,
                (ts,),
            )
            return int(cur.rowcount)

    def log_contribution(
        self, tax_year: int, account_id: str, dollars: float, note: str = ""
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO contribution_log (tax_year, account_id, dollars, logged_at, note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tax_year, account_id, float(dollars), now, note),
            )

    def contributions_logged(self, tax_year: int) -> dict[str, float]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT account_id, SUM(dollars) AS total
                FROM contribution_log
                WHERE tax_year = ?
                GROUP BY account_id
                """,
                (tax_year,),
            ).fetchall()
        return {str(r["account_id"]): float(r["total"] or 0.0) for r in rows}

    def has_seen_broker_email(self, message_id: str) -> bool:
        if not message_id:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_broker_emails WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row is not None

    def mark_seen_broker_email(
        self, message_id: str, subject: str, parsed_legs: int = 0
    ) -> None:
        if not message_id:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO seen_broker_emails (message_id, seen_at, subject, parsed_legs)
                VALUES (?, ?, ?, ?)
                """,
                (message_id, now, subject[:300], int(parsed_legs)),
            )
