"""Reading a document with Claude: is it an invoice, and what is on it."""

from __future__ import annotations

import base64
import json

DOC_TYPES = [
    "tax_invoice",          # חשבונית מס
    "tax_invoice_receipt",  # חשבונית מס קבלה
    "receipt",              # קבלה
    "transaction_invoice",  # חשבון עסקה / דרישת תשלום
    "credit_note",          # חשבונית זיכוי
    "quote",                # הצעת מחיר
    "order",                # הזמנה / אישור הזמנה
    "other",
]

SCHEMA = {
    "type": "object",
    "properties": {
        "is_financial_document": {"type": "boolean"},
        "document_type": {"type": "string", "enum": DOC_TYPES},
        "vendor_name": {"type": "string"},
        "vendor_tax_id": {"type": "string"},
        "document_number": {"type": "string"},
        "date": {"type": "string"},
        "total_amount": {"type": ["number", "null"]},
        "vat_amount": {"type": ["number", "null"]},
        "currency": {"type": "string"},
        "customer_name": {"type": "string"},
        "customer_tax_id": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": [
        "is_financial_document", "document_type", "vendor_name", "vendor_tax_id",
        "document_number", "date", "total_amount", "vat_amount", "currency",
        "customer_name", "customer_tax_id", "description",
    ],
    "additionalProperties": False,
}

SYSTEM = """You read Israeli and international invoices and receipts for a small business owner.
Return the fields exactly as printed on the document. Use "" for a text field that is not on the document and null for an amount that is not on it.

- is_financial_document: true for an invoice, receipt, tax invoice, credit note or monthly bill that records a payment or a charge. false for marketing mail, order confirmations without amounts, shipping updates, statements of account, or anything else.
- document_type: חשבונית מס = tax_invoice, חשבונית מס/קבלה = tax_invoice_receipt, קבלה = receipt, חשבון עסקה or דרישת תשלום = transaction_invoice, חשבונית זיכוי = credit_note, הצעת מחיר = quote, הזמנה = order. A foreign "Invoice" or "Receipt" maps to tax_invoice or receipt.
- vendor_name: the business that issued the document, in the language printed. vendor_tax_id: its ע.מ./ח.פ./VAT number.
- customer_name / customer_tax_id: who the document is made out to (לכבוד, שם הלקוח, Bill to, Billed to). "" if not printed.
- date: the document date as YYYY-MM-DD.
- total_amount: the final total including VAT. vat_amount: the VAT (מע"מ) amount.
- currency: ILS, USD, EUR, etc.
- description: up to 8 words describing what was bought, in Hebrew."""


class Extractor:
    def __init__(self, settings: dict):
        import anthropic

        key = settings.get("anthropic_api_key") or None
        self.client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        self.model = settings.get("claude_model") or "claude-opus-5-5"
        self.effort = settings.get("claude_effort") or "low"

    def _ask(self, content: list) -> dict:
        kwargs = dict(
            model=self.model,
            max_tokens=4000,
            system=SYSTEM,
            messages=[{"role": "user", "content": content}],
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": SCHEMA},
            },
        )
        if self.model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"):
            # If a safety classifier declines, retry on a fallback model.
            resp = self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = self.client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            raise RuntimeError("Claude declined to read this document")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return json.loads(text)

    def from_file(self, data: bytes, mime: str, context: str) -> dict:
        b64 = base64.standard_b64encode(data).decode()
        if mime == "application/pdf":
            block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}
        else:
            if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                mime = "image/jpeg"
            block = {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
        return self._ask([block, {"type": "text", "text": f"Email context: {context}\nExtract the fields."}])

    def from_text(self, text: str, context: str) -> dict:
        return self._ask([
            {"type": "text", "text": f"Email context: {context}\n\nEmail body:\n{text[:60000]}\n\nExtract the fields."}
        ])
