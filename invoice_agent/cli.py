"""Process a folder of invoice text files and print a summary table.

    python -m invoice_agent.cli samples
    python -m invoice_agent.cli samples --today 2026-12-18 --json
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from .agent import InvoiceAgent
from .extract import default_extractor
from .store import InvoiceStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--db", default=":memory:", help="SQLite path (default: in-memory)")
    parser.add_argument("--today", type=date.fromisoformat, help="override today's date (YYYY-MM-DD)")
    parser.add_argument("--json", action="store_true", help="print full JSON results")
    args = parser.parse_args(argv)

    clock = (lambda: args.today) if args.today else date.today
    agent = InvoiceAgent(InvoiceStore(args.db), extractor=default_extractor(), clock=clock)

    files = sorted(args.folder.glob("*.txt"))
    if not files:
        parser.error(f"no .txt invoices in {args.folder}")

    results = []
    for path in files:
        invoice_id, result = agent.process_text(path.read_text(encoding="utf-8"))
        results.append((path.name, invoice_id, result))

    if args.json:
        print(json.dumps([{"file": f, "id": i, **r.model_dump(mode="json")} for f, i, r in results], indent=2))
        return 0

    width = max(len(f) for f, _, _ in results)
    print(f"{'file':<{width}}  {'status':<14} {'total':>10}  issues")
    for name, _, r in results:
        total = f"{r.invoice.total:.2f}" if r.invoice.total is not None else "-"
        issues = ", ".join(i.code for i in r.issues) or "-"
        print(f"{name:<{width}}  {r.status.value:<14} {total:>10}  {issues}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
