"""Turn invoice text into an :class:`Invoice`.

Two extractors share one interface (``extract(text) -> (Invoice, confidence)``):

* ``RuleBasedExtractor`` - regular expressions tuned for typical Australian
  tax invoices. Deterministic, free and testable; used by default.
* ``LLMExtractor`` - asks an LLM (Anthropic Messages API) to fill the same
  JSON schema. Used only when ``ANTHROPIC_API_KEY`` is set. Its output is
  parsed into the same pydantic model, so validation never trusts the model:
  every number it returns is re-checked by ``validate.py``.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .models import Invoice, LineItem

_MONEY = r"\$?\s*(-?[\d,]+(?:\.\d{1,2})?)"
_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d %B %Y", "%d %b %Y", "%Y-%m-%d")


def parse_money(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(raw.replace(",", "").replace("$", "").strip()).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    raw = raw.strip().rstrip(".")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _find(pattern: str, text: str, flags: int = re.IGNORECASE | re.MULTILINE) -> str | None:
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else None


class RuleBasedExtractor:
    name = "rules"

    # labelled fields that most invoice templates print
    FIELDS = {
        # "INV-0042", "INV 42", "KIT-2210", "7781"
        "invoice_number": r"invoice\s*(?:no\.?|number|#)\s*[:\-]?\s*((?:[A-Z]{1,5}[ \-])?[A-Z0-9][A-Z0-9\-/]*)",
        "invoice_date": r"(?:invoice\s*date|date\s*of\s*issue|issue\s*date)\s*[:\-]?\s*([0-9]{1,2}[ /\-][A-Za-z0-9]+[ /\-][0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
        "due_date": r"(?:due\s*date|payment\s*due)\s*[:\-]?\s*([0-9]{1,2}[ /\-][A-Za-z0-9]+[ /\-][0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
        "subtotal": r"^\s*(?:sub\s*-?\s*total|total\s*ex\.?\s*gst|amount\s*ex\.?\s*gst)\s*[:\-]?\s*" + _MONEY,
        "gst": r"^\s*(?:gst|total\s*gst|gst\s*\(10%\))\s*[:\-]?\s*" + _MONEY,
        "total": r"^\s*(?:total\s*(?:inc\.?\s*gst|amount\s*due|due)?|amount\s*due|balance\s*due)\s*[:\-]?\s*" + _MONEY,
    }

    def extract(self, text: str) -> tuple[Invoice, float]:
        found: dict[str, str | None] = {k: _find(p, text) for k, p in self.FIELDS.items()}

        supplier_abn, buyer_abn = self._abns(text)
        supplier_name = self._supplier_name(text)
        buyer_name = _find(r"(?:bill\s*to|invoice\s*to|customer)\s*[:\-]?\s*(.+)", text)
        items = self._line_items(text)

        invoice = Invoice(
            supplier_name=supplier_name,
            supplier_abn=supplier_abn,
            buyer_name=buyer_name,
            buyer_abn=buyer_abn,
            invoice_number=found["invoice_number"],
            invoice_date=parse_date(found["invoice_date"]),
            due_date=parse_date(found["due_date"]),
            is_labelled_tax_invoice=bool(re.search(r"\btax\s+invoice\b", text, re.IGNORECASE)),
            line_items=items,
            subtotal=parse_money(found["subtotal"]),
            gst=parse_money(found["gst"]),
            total=parse_money(found["total"]),
        )
        return invoice, self._confidence(invoice)

    @staticmethod
    def _abns(text: str) -> tuple[str | None, str | None]:
        """Supplier ABN is the first ABN printed; a second one (often under
        'Bill to') is treated as the buyer's."""
        abns = re.findall(r"\bABN\s*[:\-]?\s*(\d{2}\s?\d{3}\s?\d{3}\s?\d{3})", text, re.IGNORECASE)
        supplier = re.sub(r"\s", "", abns[0]) if abns else None
        buyer = re.sub(r"\s", "", abns[1]) if len(abns) > 1 else None
        return supplier, buyer

    @staticmethod
    def _supplier_name(text: str) -> str | None:
        labelled = _find(r"(?:from|supplier|vendor)\s*[:\-]\s*(.+)", text)
        if labelled:
            return labelled
        for line in text.splitlines():
            line = line.strip()
            if line and not re.search(r"tax\s+invoice|^invoice$", line, re.IGNORECASE):
                return line
        return None

    @staticmethod
    def _line_items(text: str) -> list[LineItem]:
        """Rows shaped like: ``<description>  <qty>  <unit price>  <amount>``,
        optionally ending in ``GST-free``/``*`` to mark GST-free supplies."""
        row = re.compile(
            r"^\s*(?P<desc>[A-Za-z][^\n]*?)\s{2,}(?P<qty>\d+(?:\.\d+)?)\s+"
            r"\$?(?P<unit>[\d,]+\.\d{2})\s+\$?(?P<amount>[\d,]+\.\d{2})"
            r"(?P<free>\s+(?:GST[- ]free|\*))?\s*$",
            re.MULTILINE | re.IGNORECASE,
        )
        items = []
        for m in row.finditer(text):
            items.append(
                LineItem(
                    description=m.group("desc").strip(),
                    quantity=Decimal(m.group("qty")),
                    unit_price=parse_money(m.group("unit")),
                    amount=parse_money(m.group("amount")),
                    gst_applicable=not m.group("free"),
                )
            )
        return items

    @staticmethod
    def _confidence(inv: Invoice) -> float:
        """Share of the fields a payable invoice needs that were found."""
        required = [
            inv.supplier_name,
            inv.supplier_abn,
            inv.invoice_number,
            inv.invoice_date,
            inv.total,
            inv.gst,
            inv.line_items or None,
        ]
        return round(sum(v is not None for v in required) / len(required), 2)


class LLMExtractor:
    """Optional extractor backed by the Anthropic Messages API."""

    name = "llm"
    SYSTEM = (
        "You extract data from Australian invoices. Reply with a single JSON object "
        "matching this schema and nothing else. Use null when a value is not printed; "
        "never guess or calculate a value that is not on the invoice. Dates as YYYY-MM-DD, "
        "money as strings with two decimals.\n" + json.dumps(Invoice.model_json_schema())
    )

    def __init__(self, api_key: str | None = None, model: str | None = None, timeout: float = 30.0):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.model = model or os.environ.get("INVOICE_AGENT_MODEL", "claude-haiku-4-5")
        self.timeout = timeout
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")

    def extract(self, text: str) -> tuple[Invoice, float]:
        import httpx  # imported lazily so the rule-based path has no network dependency

        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 1500,
                "system": self.SYSTEM,
                "messages": [{"role": "user", "content": text}],
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        body = "".join(block.get("text", "") for block in response.json()["content"])
        match = re.search(r"\{.*\}", body, re.DOTALL)
        if not match:
            raise ValueError("model reply contained no JSON object")
        invoice = Invoice.model_validate(json.loads(match.group(0)))
        return invoice, RuleBasedExtractor._confidence(invoice)


def default_extractor():
    """LLM extractor when a key is configured, otherwise the rule-based one."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return LLMExtractor()
    return RuleBasedExtractor()
