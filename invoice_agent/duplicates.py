"""Duplicate-payment detection against invoices already processed.

Paying the same invoice twice is one of the most common accounts-payable
losses. Two checks are run:

* exact: same supplier ABN (or name) and the same normalised invoice number
  (``INV-0042`` == ``inv 42``)
* near: same supplier and the same total within ``window_days`` of each other,
  which catches a re-sent invoice with a new number
"""
from __future__ import annotations

import re
from datetime import timedelta

from .models import Invoice, Issue, Severity


def normalise_invoice_number(number: str | None) -> str | None:
    if not number:
        return None
    digits_and_letters = re.sub(r"[^A-Za-z0-9]", "", number).upper()
    # drop a leading alphabetic prefix ("INV", "TI") and leading zeros
    core = re.sub(r"^[A-Z]+", "", digits_and_letters).lstrip("0")
    return core or digits_and_letters


def _supplier_key(inv: Invoice) -> str | None:
    if inv.supplier_abn:
        return re.sub(r"\D", "", inv.supplier_abn)
    if inv.supplier_name:
        return inv.supplier_name.strip().lower()
    return None


def find_duplicates(inv: Invoice, history: list[tuple[str, Invoice]], window_days: int = 14) -> list[Issue]:
    """``history`` is a list of ``(record_id, invoice)`` already accepted."""
    key = _supplier_key(inv)
    if key is None:
        return []
    number = normalise_invoice_number(inv.invoice_number)
    issues = []
    for record_id, past in history:
        if _supplier_key(past) != key:
            continue
        if number and number == normalise_invoice_number(past.invoice_number):
            issues.append(
                Issue(
                    code="duplicate_invoice",
                    severity=Severity.ERROR,
                    message=f"Same supplier and invoice number as record {record_id}",
                    field="invoice_number",
                )
            )
            continue
        if (
            inv.total is not None
            and past.total == inv.total
            and inv.invoice_date
            and past.invoice_date
            and abs(inv.invoice_date - past.invoice_date) <= timedelta(days=window_days)
        ):
            issues.append(
                Issue(
                    code="possible_duplicate",
                    severity=Severity.WARNING,
                    message=f"Same supplier and total ({inv.total}) as record {record_id} within {window_days} days",
                    field="total",
                )
            )
    return issues
