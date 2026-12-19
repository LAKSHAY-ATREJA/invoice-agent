# invoice-agent

An accounts-payable agent for Australian supplier invoices. It reads an invoice, checks it the way an AP team would, and decides what happens next:

- **auto-approve** clean invoices and produce an ERP-ready record
- **send to a human review queue** anything with an error, a warning or low extraction confidence
- **reject** confirmed duplicates (same supplier and invoice number)

Every decision carries a trace and an audit-log entry, so "why was this paid?" always has an answer.

```
invoice text ──► extract ──► validate ──► duplicate check ──► decide ──┬─► ERP payload (approved)
  (rules or LLM)   (AU tax rules)   (SQLite history)                     ├─► review queue ──► human approve / reject
                                                                         └─► rejected
```

## What it checks

| Rule | Why it matters |
|---|---|
| ABN checksum (Australian Business Register algorithm) | A bad ABN means the supplier details are wrong, or PAYG withholding may apply |
| Line amounts = quantity × unit price; lines add up to the subtotal | Catches keying and template errors |
| GST = 10% of the **taxable** lines (GST-free lines excluded) | You can only claim the GST credit that is actually owed |
| Subtotal + GST = total | Basic arithmetic integrity |
| Tax invoices of $1,000 or more show the buyer's identity or ABN | ATO tax-invoice requirement |
| Invoice date not in the future, due date not before issue date, overdue warning | Date sanity |
| Duplicates: same supplier + normalised invoice number (`INV-0042` = `inv 42`), or same supplier + same total within 14 days | Duplicate payments are a common AP loss |

## Extraction: rules first, LLM optional

- `RuleBasedExtractor` (default) uses regular expressions for common Australian invoice layouts. It is deterministic, free and fully tested.
- `LLMExtractor` is used when `ANTHROPIC_API_KEY` is set. The model fills the same pydantic schema, and is told to return `null` rather than guess.
- **The model is never trusted with the numbers.** Whatever it returns goes through the same validation rules. If the LLM call fails (timeout, bad JSON), the agent falls back to the rule-based extractor rather than dropping the invoice.

## Run it

```bash
pip install -r requirements.txt

# process the sample invoices
python -m invoice_agent.cli samples --today 2026-12-18

# run the API
uvicorn --factory invoice_agent.api:create_app --reload
```

Output of the CLI over the six sample invoices:

```
file                   status              total  issues
01_clean.txt           auto_approved      672.65  -
02_gst_error.txt       needs_review       732.60  gst_mismatch
03_bad_abn.txt         needs_review       418.00  invalid_abn
04_duplicate.txt       rejected           672.65  duplicate_invoice
05_gst_free_items.txt  auto_approved      536.60  -
06_large_no_buyer.txt  needs_review      3025.00  missing_buyer_identity
```

### API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/invoices` | Submit invoice text (`{"text": "..."}`) |
| `POST` | `/invoices/upload` | Submit a `.txt` file |
| `GET` | `/invoices/{id}` | Result, issues, decision trace and ERP payload |
| `GET` | `/invoices/{id}/audit` | Audit trail |
| `GET` | `/review` | Human review queue |
| `POST` | `/review/{id}/decision` | `{"approve": true, "reviewer": "name", "note": "..."}` |
| `GET` | `/stats` | Counts by status |

### Docker

```bash
docker build -t invoice-agent .
docker run -p 8000:8000 -v invoice-data:/data invoice-agent
```

## Tests

```bash
python -m pytest -q
```

The suite covers the ABN algorithm, parsing, every validation rule, duplicate detection, the decision policy (including LLM-failure fallback) and the API flow from submission through review to approval with an audit trail. CI runs it on Python 3.11 and 3.12, then builds the Docker image and smoke-tests the running container.

## Design notes

- **Explainable policy over clever policy.** The decision rules fit in ten lines (`agent.py`) so an AP lead can review them.
- **Decimal, not float**, for all money.
- **SQLite** keeps the project dependency-free; the schema is plain SQL and ports to Postgres unchanged.
- **ERP mapping** produces a header + lines record in the shape AP interface tables (e.g. Oracle AP) and accounting tools (Xero/MYOB bills) import.

## Limitations

- Text invoices only. PDFs and scans would need an OCR step (e.g. AWS Textract) in front of extraction.
- The rule-based extractor targets common layouts; unusual templates fall to low confidence and go to human review, which is the intended behaviour.
- The sample invoices are synthetic. Supplier names are fictional and the ABNs are generated only to pass the checksum, except 51 824 753 556, the ATO's published example ABN.

## License

MIT
