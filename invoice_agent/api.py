"""HTTP API for the invoice agent.

POST /invoices                 submit invoice text (JSON) or a .txt upload
GET  /invoices/{id}            result, issues, trace and ERP payload
GET  /invoices/{id}/audit      audit trail
GET  /review                   human review queue
POST /review/{id}/decision     approve or reject a queued invoice
GET  /stats                    counts by status
GET  /health

Run with:  uvicorn --factory invoice_agent.api:create_app
"""
from __future__ import annotations

import os

from fastapi import FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from .agent import InvoiceAgent, to_erp_payload
from .models import ProcessingResult, Status
from .store import InvoiceStore


class InvoiceText(BaseModel):
    text: str = Field(min_length=20, description="Raw text of the invoice")


class Decision(BaseModel):
    approve: bool
    reviewer: str = Field(min_length=1)
    note: str | None = None


class Submitted(BaseModel):
    id: str
    result: ProcessingResult


def create_app(store: InvoiceStore | None = None, agent: InvoiceAgent | None = None) -> FastAPI:
    store = store or InvoiceStore(os.environ.get("INVOICE_DB", "invoices.db"))
    agent = agent or InvoiceAgent(store)
    app = FastAPI(title="invoice-agent", version="0.1.0")

    @app.get("/health")
    def health():
        return {"status": "ok", "extractor": agent.extractor.name}

    @app.post("/invoices", response_model=Submitted, status_code=201)
    def submit(body: InvoiceText):
        invoice_id, result = agent.process_text(body.text)
        return Submitted(id=invoice_id, result=result)

    @app.post("/invoices/upload", response_model=Submitted, status_code=201)
    async def upload(file: UploadFile = File(...)):
        raw = await file.read()
        if len(raw) > 1_000_000:
            raise HTTPException(413, "file too large (max 1 MB)")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(415, "only UTF-8 text invoices are supported") from None
        invoice_id, result = agent.process_text(text)
        return Submitted(id=invoice_id, result=result)

    @app.get("/invoices/{invoice_id}", response_model=ProcessingResult)
    def get_invoice(invoice_id: str):
        result = store.get(invoice_id)
        if result is None:
            raise HTTPException(404, "invoice not found")
        return result

    @app.get("/invoices/{invoice_id}/audit")
    def audit(invoice_id: str):
        if store.get(invoice_id) is None:
            raise HTTPException(404, "invoice not found")
        return store.audit_trail(invoice_id)

    @app.get("/review")
    def review_queue():
        return [
            {"id": i, "supplier": r.invoice.supplier_name, "total": r.invoice.total,
             "issues": [x.message for x in r.issues]}
            for i, r in store.review_queue()
        ]

    @app.post("/review/{invoice_id}/decision", response_model=ProcessingResult)
    def decide(invoice_id: str, decision: Decision):
        try:
            result = store.decide(invoice_id, decision.approve, decision.reviewer, decision.note)
        except KeyError:
            raise HTTPException(404, "invoice not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if result.status == Status.AUTO_APPROVED:
            result.erp_payload = to_erp_payload(result.invoice)
        return result

    @app.get("/stats")
    def stats():
        return store.stats()

    return app

