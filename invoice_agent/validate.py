"""Business rules an accounts-payable team checks before paying an invoice.

Each rule returns zero or more :class:`Issue`. Rules never modify the invoice.
GST rules follow the ATO's tax-invoice requirements: GST is 10% of taxable
supplies, and a tax invoice for a sale of $1,000 or more must show the
buyer's identity or ABN.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from decimal import Decimal

from .abn import is_valid_abn
from .models import Invoice, Issue, Severity

GST_RATE = Decimal("0.10")
TOLERANCE = Decimal("0.02")  # rounding differences between line and invoice level
BUYER_ID_THRESHOLD = Decimal("1000.00")

Rule = Callable[[Invoice], Iterable[Issue]]


def _err(code: str, msg: str, field: str | None = None) -> Issue:
    return Issue(code=code, severity=Severity.ERROR, message=msg, field=field)


def _warn(code: str, msg: str, field: str | None = None) -> Issue:
    return Issue(code=code, severity=Severity.WARNING, message=msg, field=field)


def required_fields(inv: Invoice) -> Iterable[Issue]:
    for field in ("supplier_name", "invoice_number", "invoice_date", "total"):
        if getattr(inv, field) in (None, ""):
            yield _err("missing_field", f"{field} was not found on the invoice", field)


def supplier_abn(inv: Invoice) -> Iterable[Issue]:
    if not inv.supplier_abn:
        yield _err("missing_abn", "No supplier ABN; payment may require PAYG withholding", "supplier_abn")
    elif not is_valid_abn(inv.supplier_abn):
        yield _err("invalid_abn", f"Supplier ABN {inv.supplier_abn} fails the ABN checksum", "supplier_abn")


def line_items_add_up(inv: Invoice) -> Iterable[Issue]:
    for i, item in enumerate(inv.line_items):
        expected = (item.quantity * item.unit_price).quantize(Decimal("0.01"))
        if abs(expected - item.amount) > TOLERANCE:
            yield _err(
                "line_amount_mismatch",
                f"Line {i + 1} '{item.description}': {item.quantity} x {item.unit_price} = {expected}, invoice says {item.amount}",
                f"line_items[{i}].amount",
            )
    if inv.line_items and inv.subtotal is not None:
        lines_total = sum((item.amount for item in inv.line_items), Decimal("0"))
        if abs(lines_total - inv.subtotal) > TOLERANCE:
            yield _err("subtotal_mismatch", f"Lines add up to {lines_total}, subtotal says {inv.subtotal}", "subtotal")


def gst_is_ten_percent(inv: Invoice) -> Iterable[Issue]:
    if inv.gst is None:
        yield _warn("missing_gst", "GST amount not shown; cannot claim a GST credit without it", "gst")
        return
    if inv.line_items:
        taxable = sum((i.amount for i in inv.line_items if i.gst_applicable), Decimal("0"))
    elif inv.subtotal is not None:
        taxable = inv.subtotal
    else:
        return
    expected = (taxable * GST_RATE).quantize(Decimal("0.01"))
    if abs(expected - inv.gst) > TOLERANCE:
        yield _err("gst_mismatch", f"GST should be 10% of taxable {taxable} = {expected}, invoice says {inv.gst}", "gst")


def total_adds_up(inv: Invoice) -> Iterable[Issue]:
    if inv.subtotal is None or inv.gst is None or inv.total is None:
        return
    expected = inv.subtotal + inv.gst
    if abs(expected - inv.total) > TOLERANCE:
        yield _err("total_mismatch", f"Subtotal {inv.subtotal} + GST {inv.gst} = {expected}, total says {inv.total}", "total")


def tax_invoice_requirements(inv: Invoice) -> Iterable[Issue]:
    if not inv.is_labelled_tax_invoice:
        yield _warn("not_labelled_tax_invoice", "Document is not labelled 'Tax Invoice'", None)
    if inv.total is not None and inv.total >= BUYER_ID_THRESHOLD and not (inv.buyer_name or inv.buyer_abn):
        yield _err(
            "missing_buyer_identity",
            "Tax invoices of $1,000 or more must show the buyer's identity or ABN",
            "buyer_name",
        )


def dates_make_sense(inv: Invoice, today: date | None = None) -> Iterable[Issue]:
    today = today or date.today()
    if inv.invoice_date and inv.invoice_date > today + timedelta(days=1):
        yield _err("future_invoice_date", f"Invoice date {inv.invoice_date} is in the future", "invoice_date")
    if inv.invoice_date and inv.due_date and inv.due_date < inv.invoice_date:
        yield _err("due_before_issue", "Due date is before the invoice date", "due_date")
    if inv.due_date and inv.due_date < today:
        yield _warn("overdue", f"Invoice was due on {inv.due_date}", "due_date")


DEFAULT_RULES: tuple[Rule, ...] = (
    required_fields,
    supplier_abn,
    line_items_add_up,
    gst_is_ten_percent,
    total_adds_up,
    tax_invoice_requirements,
    dates_make_sense,
)


def validate(inv: Invoice, rules: Iterable[Rule] = DEFAULT_RULES, today: date | None = None) -> list[Issue]:
    """Run every rule. ``today`` is injectable so date rules are testable."""
    issues: list[Issue] = []
    for rule in rules:
        if rule is dates_make_sense:
            issues.extend(dates_make_sense(inv, today))
        else:
            issues.extend(rule(inv))
    return issues
