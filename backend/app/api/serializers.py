"""FastAPI 应用的序列化辅助。"""
from __future__ import annotations

from app.models.orm import Invoice
from app.services.report_service import STATUS_LABEL


def invoice_json(inv: Invoice, with_fields: bool = True) -> dict:
    d = {
        "id": inv.id,
        "batch_id": inv.batch_id,
        "file_name": inv.file_name,
        "file_type": inv.file_type,
        "source": inv.source,
        "invoice_type": inv.invoice_type,
        "invoice_code": inv.invoice_code,
        "invoice_number": inv.invoice_number,
        "invoice_date": inv.invoice_date,
        "buyer_name": inv.buyer_name,
        "buyer_tax_id": inv.buyer_tax_id,
        "seller_name": inv.seller_name,
        "seller_tax_id": inv.seller_tax_id,
        "amount_excluding_tax": inv.amount_excluding_tax,
        "tax_amount": inv.tax_amount,
        "total_amount": inv.total_amount,
        "total_in_words": getattr(inv, "total_in_words", None),
        "currency": inv.currency,
        "expense_type": inv.expense_type,
        "expense_source": inv.expense_source,
        "items": inv.items_json or [],
        "parse_status": inv.parse_status,
        "parse_error": inv.parse_error,
        "review_status": inv.review_status,
        "status_label": STATUS_LABEL.get(inv.review_status, inv.review_status),
        "risk_level": inv.risk_level,
        "risk_score": inv.risk_score,
        "low_confidence_fields": inv.low_confidence_fields or [],
        "exported_at": getattr(inv, "exported_at", None),
        "created_at": inv.created_at,
        "confirmed_at": inv.confirmed_at,
        "confirmed_by": inv.confirmed_by,
        "file_url": f"/api/v1/invoices/{inv.id}/file",
    }
    if with_fields:
        d["fields"] = [
            {"field_name": f.field_name, "value": f.value, "confidence": f.confidence, "source": f.source, "needs_review": f.needs_review, "note": f.note}
            for f in sorted(inv.fields, key=lambda f: f.id)
        ]
    return d
