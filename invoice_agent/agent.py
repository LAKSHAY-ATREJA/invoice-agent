"""The invoice agent: extract -> validate -> check duplicates -> decide -> map to ERP.

The decision policy is deliberately simple and explainable, because an
accounts-payable team has to be able to answer "why was this paid?":

* any ERROR issue, or extraction confidence below ``review_threshold``
  -> ``needs_review`` (a person decides; nothing is rejected automatically
     except confirmed duplicates)
* a confirmed duplicate (same supplier + invoice number) -> ``rejected``
* only WARNING/INFO issues -> ``needs_review`` if any warning, else
  ``auto_approved``

Every step appends to ``trace`` so the reasoning is visible in the API and
the audit log.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from .duplicates import find_duplicates
from .extract import RuleBasedExtractor, default_extractor
from .models import Invoice, Issue, ProcessingResult, Severity, Status
from .store import InvoiceStore
from .validate import validate


class InvoiceAgent:
    def __init__(self, store: InvoiceStore, extractor=None, review_threshold: float = 0.85, clock=date.today):
        self.store = store
        self.extractor = extractor or default_extractor()
        self.review_threshold = review_threshold
        self.clock = clock

    def process_text(self, text: str) -> tuple[str, ProcessingResult]:
        trace: list[str] = []
        try:
            invoice, confidence = self.extractor.extract(text)
            extractor_name = self.extractor.name
        except Exception as exc:  # LLM/network failure: fall back, never drop the invoice
            trace.append(f"extract:{getattr(self.extractor, 'name', '?')} failed ({exc.__class__.__name__}); falling back to rules")
            fallback = RuleBasedExtractor()
            invoice, confidence = fallback.extract(text)
            extractor_name = fallback.name
        trace.append(f"extract:{extractor_name} confidence={confidence:.2f}")

        issues = validate(invoice, today=self.clock())
        trace.append(f"validate: {len(issues)} issue(s)")
        dupes = find_duplicates(invoice, self.store.accepted_history())
        issues.extend(dupes)
        trace.append(f"duplicates: {len(dupes)} match(es)")

        status = self.decide(issues, confidence)
        trace.append(f"decision:{status.value}")
        result = ProcessingResult(
            invoice=invoice,
            issues=issues,
            status=status,
            extraction_confidence=confidence,
            extractor=extractor_name,
            trace=trace,
            erp_payload=to_erp_payload(invoice) if status == Status.AUTO_APPROVED else None,
        )
        invoice_id = self.store.save(result)
        return invoice_id, result

    def decide(self, issues: list[Issue], confidence: float) -> Status:
        if any(i.code == "duplicate_invoice" for i in issues):
            return Status.REJECTED
        if confidence < self.review_threshold:
            return Status.NEEDS_REVIEW
        if any(i.severity in (Severity.ERROR, Severity.WARNING) for i in issues):
            return Status.NEEDS_REVIEW
        return Status.AUTO_APPROVED


def to_erp_payload(inv: Invoice) -> dict:
    """Map to a generic AP-invoice interface record (header + lines), the
    shape most ERPs (Oracle AP interface tables, Xero/MYOB bills) import."""

    def money(v: Decimal | None) -> str | None:
        return f"{v:.2f}" if v is not None else None

    return {
        "header": {
            "invoice_num": inv.invoice_number,
            "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
            "due_date": inv.due_date.isoformat() if inv.due_date else None,
            "vendor_name": inv.supplier_name,
            "vendor_abn": inv.supplier_abn,
            "invoice_currency_code": inv.currency,
            "invoice_amount": money(inv.total),
            "tax_amount": money(inv.gst),
        },
        "lines": [
            {
                "line_number": n,
                "description": item.description,
                "quantity_invoiced": str(item.quantity),
                "unit_price": money(item.unit_price),
                "amount": money(item.amount),
                "tax_code": "GST" if item.gst_applicable else "GST-FREE",
            }
            for n, item in enumerate(inv.line_items, start=1)
        ],
    }
