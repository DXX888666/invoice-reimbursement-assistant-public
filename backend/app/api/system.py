"""/api/v1/system：健康检查与统计。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.llm import get_llm
from app.models.database import get_db
from app.models.orm import AuditFinding, AuditRecord, Invoice, ReimbursementBatch

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    llm = get_llm()
    return {
        "status": "ok",
        "app": get_settings().app_name,
        "llm_configured": llm.configured,
        "agent_planner": get_settings().agent_planner,
    }


@router.get("/dashboard/stats")
def stats(db: Session = Depends(get_db)):
    invoices = db.query(Invoice).all()
    by_status: dict[str, int] = {}
    for i in invoices:
        by_status[i.review_status] = by_status.get(i.review_status, 0) + 1
    records = db.query(AuditRecord).all()
    return {
        "batches": db.query(func.count(ReimbursementBatch.id)).scalar(),
        "invoices": len(invoices),
        "invoices_by_status": by_status,
        "audits": len(records),
        "conclusions": {c: sum(1 for r in records if r.conclusion == c) for c in ("PASS", "REVIEW_REQUIRED", "UNDETERMINED", "FAILED")},
        # 规则命中分布只统计每个批次最新一次预审，避免重复预审或历史记录把同一发票重复计数
        "findings_by_rule": {
            code: n
            for code, n in db.query(AuditFinding.rule_code, func.count(AuditFinding.id))
            .filter(
                AuditFinding.audit_record_id.in_(
                    db.query(func.max(AuditRecord.id)).group_by(AuditRecord.batch_id)
                )
            )
            .group_by(AuditFinding.rule_code)
            .all()
        },
    }
