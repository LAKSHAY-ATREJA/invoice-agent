import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

try:  # API tests need the web extras (installed in CI via requirements.txt)
    from fastapi.testclient import TestClient

    HAVE_FASTAPI = True
except ImportError:  # pragma: no cover
    HAVE_FASTAPI = False

from invoice_agent.abn import format_abn, is_valid_abn, normalise_abn
from invoice_agent.agent import InvoiceAgent
from invoice_agent.duplicates import find_duplicates, normalise_invoice_number
from invoice_agent.extract import RuleBasedExtractor, parse_date, parse_money
from invoice_agent.models import Invoice, LineItem, Severity, Status
from invoice_agent.store import InvoiceStore
from invoice_agent.validate import validate

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
TODAY = date(2026, 12, 18)


def sample(name: str) -> str:
    return (SAMPLES / name).read_text()


def make_agent() -> InvoiceAgent:
    return InvoiceAgent(InvoiceStore(), extractor=RuleBasedExtractor(), clock=lambda: TODAY)


class AbnTests(unittest.TestCase):
    def test_ato_example_abn_is_valid(self):
        self.assertTrue(is_valid_abn("51 824 753 556"))

    def test_single_digit_change_fails_checksum(self):
        self.assertFalse(is_valid_abn("51 824 753 557"))

    def test_wrong_length_and_empty(self):
        self.assertFalse(is_valid_abn("5182475355"))
        self.assertFalse(is_valid_abn(None))
        self.assertIsNone(normalise_abn("abc"))

    def test_format(self):
        self.assertEqual(format_abn("51824753556"), "51 824 753 556")


class ParsingTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual(parse_money("$2,750.00"), Decimal("2750.00"))
        self.assertIsNone(parse_money("n/a"))

    def test_dates(self):
        self.assertEqual(parse_date("02/12/2026"), date(2026, 12, 2))
        self.assertEqual(parse_date("2 December 2026"), date(2026, 12, 2))
        self.assertIsNone(parse_date("someday"))

    def test_extracts_clean_invoice(self):
        inv, confidence = RuleBasedExtractor().extract(sample("01_clean.txt"))
        self.assertEqual(inv.supplier_name, "Harbourline Office Supplies Pty Ltd")
        self.assertEqual(inv.supplier_abn, "18123456789")
        self.assertEqual(inv.buyer_abn, "51824753556")
        self.assertEqual(inv.invoice_number, "INV-0042")
        self.assertEqual(len(inv.line_items), 3)
        self.assertEqual(inv.total, Decimal("672.65"))
        self.assertTrue(inv.is_labelled_tax_invoice)
        self.assertEqual(confidence, 1.0)

    def test_gst_free_marker(self):
        inv, _ = RuleBasedExtractor().extract(sample("05_gst_free_items.txt"))
        self.assertEqual([i.gst_applicable for i in inv.line_items], [False, True, True])


class ValidationTests(unittest.TestCase):
    def base(self, **overrides) -> Invoice:
        fields = dict(
            supplier_name="Acme",
            supplier_abn="51824753556",
            buyer_name="Buyer Pty Ltd",
            invoice_number="A-1",
            invoice_date=date(2026, 12, 1),
            due_date=date(2026, 12, 31),
            is_labelled_tax_invoice=True,
            line_items=[LineItem(description="Widget", quantity=Decimal("2"), unit_price=Decimal("50.00"), amount=Decimal("100.00"))],
            subtotal=Decimal("100.00"),
            gst=Decimal("10.00"),
            total=Decimal("110.00"),
        )
        fields.update(overrides)
        return Invoice(**fields)

    def codes(self, inv):
        return {i.code for i in validate(inv, today=TODAY)}

    def test_clean_invoice_has_no_issues(self):
        self.assertEqual(self.codes(self.base()), set())

    def test_gst_mismatch(self):
        self.assertIn("gst_mismatch", self.codes(self.base(gst=Decimal("12.00"), total=Decimal("112.00"))))

    def test_rounding_tolerance(self):
        self.assertEqual(self.codes(self.base(gst=Decimal("10.01"), total=Decimal("110.01"))), set())

    def test_line_and_total_mismatch(self):
        bad_line = [LineItem(description="Widget", quantity=Decimal("2"), unit_price=Decimal("50.00"), amount=Decimal("90.00"))]
        codes = self.codes(self.base(line_items=bad_line, total=Decimal("120.00")))
        self.assertIn("line_amount_mismatch", codes)
        self.assertIn("subtotal_mismatch", codes)
        self.assertIn("total_mismatch", codes)

    def test_buyer_identity_required_from_1000(self):
        big = dict(
            buyer_name=None,
            line_items=[],
            subtotal=Decimal("1000.00"),
            gst=Decimal("100.00"),
            total=Decimal("1100.00"),
        )
        self.assertIn("missing_buyer_identity", self.codes(self.base(**big)))

    def test_dates(self):
        codes = self.codes(self.base(invoice_date=date(2027, 2, 1), due_date=date(2027, 1, 1)))
        self.assertIn("future_invoice_date", codes)
        self.assertIn("due_before_issue", codes)
        self.assertIn("overdue", self.codes(self.base(due_date=date(2026, 12, 10))))

    def test_missing_abn_is_an_error(self):
        issues = validate(self.base(supplier_abn=None), today=TODAY)
        self.assertEqual([i.severity for i in issues if i.code == "missing_abn"], [Severity.ERROR])


class DuplicateTests(unittest.TestCase):
    def test_number_normalisation(self):
        self.assertEqual(normalise_invoice_number("INV-0042"), normalise_invoice_number("inv 42"))

    def test_near_duplicate_same_total_within_window(self):
        a = Invoice(supplier_abn="51824753556", invoice_number="1", invoice_date=date(2026, 12, 1), total=Decimal("50.00"))
        b = Invoice(supplier_abn="51824753556", invoice_number="2", invoice_date=date(2026, 12, 5), total=Decimal("50.00"))
        self.assertEqual([i.code for i in find_duplicates(b, [("x", a)])], ["possible_duplicate"])

    def test_different_supplier_is_not_duplicate(self):
        a = Invoice(supplier_abn="51824753556", invoice_number="1", total=Decimal("50.00"))
        b = Invoice(supplier_abn="18123456789", invoice_number="1", total=Decimal("50.00"))
        self.assertEqual(find_duplicates(b, [("x", a)]), [])


class AgentTests(unittest.TestCase):
    def test_sample_outcomes(self):
        agent = make_agent()
        expected = {
            "01_clean.txt": Status.AUTO_APPROVED,
            "02_gst_error.txt": Status.NEEDS_REVIEW,
            "03_bad_abn.txt": Status.NEEDS_REVIEW,
            "04_duplicate.txt": Status.REJECTED,
            "05_gst_free_items.txt": Status.AUTO_APPROVED,
            "06_large_no_buyer.txt": Status.NEEDS_REVIEW,
        }
        for name, status in expected.items():
            with self.subTest(name=name):
                _, result = agent.process_text(sample(name))
                self.assertEqual(result.status, status)

    def test_erp_payload_only_when_approved(self):
        agent = make_agent()
        _, ok = agent.process_text(sample("01_clean.txt"))
        _, review = agent.process_text(sample("02_gst_error.txt"))
        self.assertEqual(ok.erp_payload["header"]["invoice_amount"], "672.65")
        self.assertEqual(len(ok.erp_payload["lines"]), 3)
        self.assertIsNone(review.erp_payload)

    def test_low_confidence_goes_to_review(self):
        _, result = make_agent().process_text("Some supplier\nTotal: $10.00\nthis is not really an invoice")
        self.assertEqual(result.status, Status.NEEDS_REVIEW)

    def test_llm_failure_falls_back_to_rules(self):
        class Broken:
            name = "llm"

            def extract(self, text):
                raise TimeoutError("model timed out")

        agent = InvoiceAgent(InvoiceStore(), extractor=Broken(), clock=lambda: TODAY)
        _, result = agent.process_text(sample("01_clean.txt"))
        self.assertEqual(result.extractor, "rules")
        self.assertEqual(result.status, Status.AUTO_APPROVED)
        self.assertIn("falling back", result.trace[0])


@unittest.skipUnless(HAVE_FASTAPI, "fastapi not installed")
class ApiTests(unittest.TestCase):
    def setUp(self):
        from invoice_agent.api import create_app

        store = InvoiceStore()
        self.client = TestClient(create_app(store=store, agent=InvoiceAgent(store, RuleBasedExtractor(), clock=lambda: TODAY)))

    def test_submit_review_and_approve(self):
        r = self.client.post("/invoices", json={"text": sample("02_gst_error.txt")})
        self.assertEqual(r.status_code, 201)
        invoice_id = r.json()["id"]
        self.assertEqual(r.json()["result"]["status"], "needs_review")

        queue = self.client.get("/review").json()
        self.assertEqual([q["id"] for q in queue], [invoice_id])

        r = self.client.post(f"/review/{invoice_id}/decision", json={"approve": True, "reviewer": "ap.clerk", "note": "Supplier confirmed GST"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "auto_approved")
        self.assertIsNotNone(r.json()["erp_payload"])

        audit = self.client.get(f"/invoices/{invoice_id}/audit").json()
        self.assertEqual([a["action"] for a in audit], ["processed:needs_review", "approved"])

        r = self.client.post(f"/review/{invoice_id}/decision", json={"approve": False, "reviewer": "ap.clerk"})
        self.assertEqual(r.status_code, 409)

    def test_upload_and_errors(self):
        r = self.client.post("/invoices/upload", files={"file": ("inv.txt", sample("01_clean.txt").encode(), "text/plain")})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.client.get("/invoices/does-not-exist").status_code, 404)
        self.assertEqual(self.client.post("/invoices", json={"text": "short"}).status_code, 422)
        self.assertEqual(self.client.get("/stats").json(), {"auto_approved": 1})


if __name__ == "__main__":
    unittest.main()
