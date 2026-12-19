"""SQLite persistence: processed invoices, the human review queue and an audit log.

SQLite keeps the project dependency-free; the schema is plain SQL so it ports
to Postgres unchanged.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .models import Invoice, ProcessingResult, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id            TEXT PRIMARY KEY,
    received_at   TEXT NOT NULL,
    status        TEXT NOT NULL,
    supplier_abn  TEXT,
    invoice_number TEXT,
    total         TEXT,
    result_json   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_invoices_status ON invoices(status);
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id TEXT NOT NULL REFERENCES invoices(id),
    at         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    note       TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class InvoiceStore:
    def __init__(self, path: str | Path = ":memory:"):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # -- writes -------------------------------------------------------------
    def save(self, result: ProcessingResult, actor: str = "agent") -> str:
        invoice_id = uuid.uuid4().hex[:12]
        inv = result.invoice
        with self.conn:
            self.conn.execute(
                "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    invoice_id,
                    _now(),
                    result.status.value,
                    inv.supplier_abn,
                    inv.invoice_number,
                    str(inv.total) if inv.total is not None else None,
                    result.model_dump_json(),
                ),
            )
            self._audit(invoice_id, actor, f"processed:{result.status.value}", None)
        return invoice_id

    def decide(self, invoice_id: str, approve: bool, reviewer: str, note: str | None = None) -> ProcessingResult:
        """Record a human decision on an invoice waiting in the review queue."""
        result = self.get(invoice_id)
        if result is None:
            raise KeyError(invoice_id)
        if result.status != Status.NEEDS_REVIEW:
            raise ValueError(f"invoice {invoice_id} is {result.status.value}, not awaiting review")
        result.status = Status.AUTO_APPROVED if approve else Status.REJECTED
        result.trace.append(f"human:{reviewer}:{'approved' if approve else 'rejected'}")
        with self.conn:
            self.conn.execute(
                "UPDATE invoices SET status = ?, result_json = ? WHERE id = ?",
                (result.status.value, result.model_dump_json(), invoice_id),
            )
            self._audit(invoice_id, reviewer, "approved" if approve else "rejected", note)
        return result

    def _audit(self, invoice_id: str, actor: str, action: str, note: str | None) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (invoice_id, at, actor, action, note) VALUES (?, ?, ?, ?, ?)",
            (invoice_id, _now(), actor, action, note),
        )

    # -- reads --------------------------------------------------------------
    def get(self, invoice_id: str) -> ProcessingResult | None:
        row = self.conn.execute("SELECT result_json FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        return ProcessingResult.model_validate_json(row["result_json"]) if row else None

    def review_queue(self) -> list[tuple[str, ProcessingResult]]:
        rows = self.conn.execute(
            "SELECT id, result_json FROM invoices WHERE status = ? ORDER BY received_at",
            (Status.NEEDS_REVIEW.value,),
        ).fetchall()
        return [(r["id"], ProcessingResult.model_validate_json(r["result_json"])) for r in rows]

    def accepted_history(self) -> list[tuple[str, Invoice]]:
        """Invoices that were not rejected - the reference set for duplicate checks."""
        rows = self.conn.execute(
            "SELECT id, result_json FROM invoices WHERE status != ?", (Status.REJECTED.value,)
        ).fetchall()
        return [(r["id"], ProcessingResult.model_validate_json(r["result_json"]).invoice) for r in rows]

    def audit_trail(self, invoice_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT at, actor, action, note FROM audit_log WHERE invoice_id = ? ORDER BY id", (invoice_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        rows = self.conn.execute("SELECT status, COUNT(*) AS n FROM invoices GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, default=str)
