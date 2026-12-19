"""Typed data model shared by extraction, validation, the review queue and the API."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: Decimal = Decimal("1")
    unit_price: Decimal
    amount: Decimal
    gst_applicable: bool = True


class Invoice(BaseModel):
    """An invoice as extracted from a document. Every field is optional because
    extraction can fail; validation decides what is missing."""

    supplier_name: str | None = None
    supplier_abn: str | None = None
    buyer_name: str | None = None
    buyer_abn: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    currency: str = "AUD"
    is_labelled_tax_invoice: bool = False
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: Decimal | None = None
    gst: Decimal | None = None
    total: Decimal | None = None


class Severity(str, Enum):
    ERROR = "error"  # blocks automatic posting
    WARNING = "warning"  # posted only after a human looks at it
    INFO = "info"  # recorded, never blocks


class Issue(BaseModel):
    code: str
    severity: Severity
    message: str
    field: str | None = None


class Status(str, Enum):
    AUTO_APPROVED = "auto_approved"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class ProcessingResult(BaseModel):
    invoice: Invoice
    issues: list[Issue]
    status: Status
    extraction_confidence: float = Field(ge=0.0, le=1.0)
    extractor: str
    trace: list[str] = Field(default_factory=list)
    erp_payload: dict | None = None
