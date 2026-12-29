"""/api/v1/audit、/api/v1/agent、/api/v1/reviews：预审执行、Agent 轨迹、人工复核。"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agents.agent import run_audit, tool_catalog
from app.core.llm import get_llm
from app.models.database import get_db
from app.models.orm import AgentRun, AuditFinding, AuditRecord, Invoice, ManualReview, ReimbursementBatch
from app.models.schemas import AuditStartRequest, ReviewCreate
from app.api.serializers import invoice_json
from app.services import report_service

router = APIRouter(tags=["audit"])


def _record_json(db: Session, r: AuditRecord) -> dict:
    batch = db.get(ReimbursementBatch, r.batch_id)
    return {
        "id": r.id,
        "batch_id": r.batch_id,
        "status": r.status,
        "conclusion": r.conclusion,
        "summary": report_service.recompute_summary(db, batch, r),
        "started_at": r.started_at,
        "finished_at": r.finished_at,
        "agent_run_ids": [a.id for a in r.agent_runs],
    }


def _run_json(run: AgentRun) -> dict:
    return {
        "task_id": f"run-{run.id}",
        "id": run.id,
        "audit_record_id": run.audit_record_id,
        "batch_id": run.batch_id,
        "task_text": run.task_text,
        "planner": run.planner,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "summary": run.summary,
        "steps": [
            {"step": c.step_no, "tool": c.tool_name, "status": c.status, "summary": c.output_summary, "input": c.input_summary,
             "error": c.error, "duration_ms": c.duration_ms, "created_at": c.created_at}
            for c in run.tool_calls
        ],
    }


@router.post("/audit/{batch_id}/start")
def start_audit(batch_id: int, payload: AuditStartRequest | None = None, db: Session = Depends(get_db)):
    payload = payload or AuditStartRequest()
    batch = db.get(ReimbursementBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "批次不存在")
    if not batch.invoices:
        raise HTTPException(400, "批次内还没有发票文件，请先上传发票后再发起预审")
    if payload.planner == "llm" and not get_llm().configured:
        raise HTTPException(400, "未配置大模型，无法使用 llm 规划器；请在 .env 中配置 LLM_API_KEY / LLM_MODEL")
    try:
        record, run = run_audit(db, batch_id, task_text=payload.task_text, planner=payload.planner)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"record": _record_json(db, record), "run": _run_json(run)}


@router.get("/audit/batch/{batch_id}")
def latest_audit(batch_id: int, db: Session = Depends(get_db)):
    record = report_service.latest_record(db, db.get(ReimbursementBatch, batch_id))
    if record is None:
        return {"record": None, "findings": [], "invoices": []}
    findings = (
        db.query(AuditFinding)
        .filter(AuditFinding.audit_record_id == record.id)
        .order_by(AuditFinding.id)
        .all()
    )
    invoices = {i.id: invoice_json(i) for i in db.query(Invoice).filter(Invoice.batch_id == batch_id).all()}
    return {
        "record": _record_json(db, record),
        "findings": [
            {
                "id": f.id, "invoice_id": f.invoice_id, "rule_code": f.rule_code, "category": f.category, "finding_level": f.finding_level,
                "title": f.title, "description": f.description, "evidence": f.evidence_json or {},
                "suggested_action": f.suggested_action, "needs_review": f.needs_review, "resolved": f.resolved,
                "explanation_source": f.explanation_source,
            }
            for f in findings
        ],
        "invoices": list(invoices.values()),
        "runs": [_run_json(r) for r in record.agent_runs],
    }


@router.get("/audit/{record_id}")
def get_audit(record_id: int, db: Session = Depends(get_db)):
    record = db.get(AuditRecord, record_id)
    if not record:
        raise HTTPException(404, "审核记录不存在")
    return latest_audit(record.batch_id)


@router.get("/audit/{record_id}/findings")
def list_findings(record_id: int, db: Session = Depends(get_db)):
    return [
        {"id": f.id, "invoice_id": f.invoice_id, "rule_code": f.rule_code, "finding_level": f.finding_level, "title": f.title,
         "description": f.description, "evidence": f.evidence_json or {}, "suggested_action": f.suggested_action}
        for f in db.query(AuditFinding).filter(AuditFinding.audit_record_id == record_id).order_by(AuditFinding.id).all()
    ]


@router.get("/agent/tools")
def agent_tools():
    return tool_catalog()


@router.get("/agent/runs")
def list_runs(batch_id: int | None = None, db: Session = Depends(get_db)):
    q = db.query(AgentRun).order_by(AgentRun.id.desc())
    if batch_id:
        q = q.filter(AgentRun.batch_id == batch_id)
    return [_run_json(r) for r in q.all()]


@router.get("/agent/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db)):
    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(404, "执行记录不存在")
    return _run_json(run)


# --------------------------------------------------------------------------- 人工复核
@router.post("/reviews")
def create_review(payload: ReviewCreate, db: Session = Depends(get_db)):
    record = db.get(AuditRecord, payload.audit_record_id) if payload.audit_record_id else None
    if record is None:
        # 兼容：未传 audit_record_id 时取该发票所属批次的最新审核记录
        inv0 = db.get(Invoice, payload.invoice_id)
        record = report_service.latest_record(db, inv0.batch) if inv0 else None
    if record is None:
        raise HTTPException(404, "找不到对应的审核记录")
    inv = db.get(Invoice, payload.invoice_id)
    if not inv or inv.batch_id != record.batch_id:
        raise HTTPException(404, "发票不属于该审核记录")
    changes = payload.field_changes or {}
    if changes:
        from app.api.batches import update_invoice_fields
        from app.models.schemas import InvoiceFieldUpdate

        update_invoice_fields(inv.id, InvoiceFieldUpdate(fields=changes), db)
    if payload.decision == "confirmed":
        inv.review_status = "confirmed"
        inv.confirmed_by = payload.reviewer
        inv.confirmed_at = datetime.now().isoformat(timespec="seconds")
        for f in db.query(AuditFinding).filter(AuditFinding.audit_record_id == record.id, AuditFinding.invoice_id == inv.id):
            f.resolved = True
    elif payload.decision == "rejected":
        inv.review_status = "rejected"
    elif payload.decision == "false_positive":
        for f in db.query(AuditFinding).filter(AuditFinding.audit_record_id == record.id, AuditFinding.invoice_id == inv.id):
            f.resolved = True
        inv.review_status = "passed_initial_check"
        inv.risk_level, inv.risk_score = "low", 0
    # 记下人工结论与当时命中的规则编号：重新预审若没有新增规则命中，沿用人工结论
    inv.manual_decision = payload.decision
    inv.manual_rule_codes = [
        f.rule_code
        for f in db.query(AuditFinding).filter(
            AuditFinding.audit_record_id == record.id, AuditFinding.invoice_id == inv.id
        )
    ]
    rv = ManualReview(audit_record_id=record.id, invoice_id=inv.id, reviewer=payload.reviewer, decision=payload.decision,
                      note=payload.note, field_changes_json=changes)
    db.add(rv)
    # 复核改变了发票状态与金额：按当前状态实时重算批次汇总并写回，避免汇总卡片仍显示预审时的旧值
    summary = report_service.recompute_summary(db, db.get(ReimbursementBatch, record.batch_id), record)
    if summary:
        record.summary_json = summary
    db.commit()
    return {"review": {"id": rv.id, "invoice_id": inv.id, "decision": rv.decision, "note": rv.note, "created_at": rv.created_at},
            "invoice": invoice_json(inv)}


@router.get("/reviews")
def list_reviews(record_id: int, db: Session = Depends(get_db)):
    return [
        {"id": r.id, "invoice_id": r.invoice_id, "reviewer": r.reviewer, "decision": r.decision, "note": r.note,
         "field_changes": r.field_changes_json or {}, "created_at": r.created_at}
        for r in db.query(ManualReview).filter(ManualReview.audit_record_id == record_id).order_by(ManualReview.id).all()
    ]
