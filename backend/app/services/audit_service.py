"""预审业务逻辑：被 Agent 工具调用，也可单独调用（不经过 Agent）。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.llm import get_llm
from app.models.orm import AuditFinding, AuditRecord, Invoice, ReimbursementBatch
from app.models.schemas import RuleFinding
from app.services import extractor
from app.services.risk_service import assess, explain, explain_with_llm
from app.services.rule_engine import (
    check_duplicates,
    detect_split_invoices,
    load_rules,
    validate_batch_total,
    validate_invoice,
    validate_period,
    validate_reimbursement_rules,
)

BATCH_FINDING_KEY = -1  # findings 字典中存放“整批次规则命中（R504）”的键


def batch_ctx(batch: ReimbursementBatch) -> dict:
    return {
        "reimbursing_entity": batch.reimbursing_entity,
        "entity_tax_id": batch.entity_tax_id,
        "applicant_category": batch.applicant_category,
        "note": batch.note,
    }


def audit_date(batch: ReimbursementBatch) -> date:
    return date.fromisoformat(batch.claim_date) if batch.claim_date else date.today()


# --------------------------------------------------------------------------- 步骤 1：识别
def extract_batch(db: Session, batch: ReimbursementBatch, method: str = "auto") -> dict:
    """识别批次内未识别的发票。识别失败 / 不支持票种分别计数并落库明确原因，不中断其余发票。"""
    result = {"total": 0, "parsed": 0, "failed": 0, "unsupported": 0, "failed_files": [], "unsupported_files": []}
    for inv in batch.invoices:
        if inv.parse_status == "parsed":
            continue
        result["total"] += 1
        inv.parse_status = "processing"
        inv.parse_error = None
        try:
            r = extractor.extract_file(inv.stored_path, inv.file_type, method=method)
        except Exception as exc:  # noqa: BLE001 - 兜底：单张异常不影响整批
            r = {"ok": False, "needs_ocr": False, "error": f"识别过程发生异常（{type(exc).__name__}），请重新上传或转人工处理"}
        if r.get("ok"):
            extractor.apply_to_invoice(inv, r["data"], source=r["data"].get("parse_source", "pdf_text"), db=db)
            result["parsed"] += 1
        else:
            unsupported = bool(r.get("unsupported"))
            extractor.mark_failed(inv, r.get("error") or "识别失败", status="unsupported" if unsupported else "failed")
            if unsupported:
                result["unsupported"] += 1
                result["unsupported_files"].append(inv.file_name)
            else:
                result["failed"] += 1
                result["failed_files"].append(inv.file_name)
    db.commit()
    return result


# --------------------------------------------------------------------------- 步骤 2：查重
def duplicate_check(db: Session, batch: ReimbursementBatch) -> dict[int, list[RuleFinding]]:
    rules = load_rules()
    current = [
        {
            "invoice_id": i.id,
            "invoice_number": i.invoice_number,
            "invoice_date": i.invoice_date,
            "total_amount": i.total_amount,
            "seller_name": i.seller_name,
            "file_sha256": i.file_sha256,
            "file_name": i.file_name,
        }
        for i in batch.invoices
    ]
    # 只与已成功识别的历史发票比对（识别失败/不支持票种没有可靠字段，不参与查重）
    history = [
        {
            "invoice_id": -1,
            "invoice_number": i.invoice_number,
            "invoice_date": i.invoice_date,
            "total_amount": i.total_amount,
            "seller_name": i.seller_name,
            "file_sha256": None,
        }
        for i in db.query(Invoice).filter(
            Invoice.batch_id != batch.id,
            Invoice.parse_status == "parsed",
            Invoice.review_status != "rejected",  # 已退回的发票重新提交时不算历史重复
        ).all()
    ]
    return check_duplicates(current, history, rules)


# --------------------------------------------------------------------------- 步骤 3/4：校验
def validate_batch(db: Session, batch: ReimbursementBatch, dup: dict[int, list[RuleFinding]]) -> dict[int, list[RuleFinding]]:
    rules = load_rules()
    today = audit_date(batch)
    ctx = batch_ctx(batch)
    out: dict[int, list[RuleFinding]] = {}
    parsed = [i for i in batch.invoices if i.parse_status == "parsed"]
    datas = {i.id: extractor.invoice_to_data(i) for i in parsed}
    split = detect_split_invoices([{**datas[i.id], "invoice_id": i.id} for i in parsed], rules)
    for inv in parsed:
        data = datas[inv.id]
        finds = [
            *validate_invoice(data, rules, today=today),
            *validate_period(data, rules, batch.period_start, batch.period_end),
            *validate_reimbursement_rules(data, ctx, rules),
            *dup.get(inv.id, []),
            *split.get(inv.id, []),
        ]
        out[inv.id] = finds
    batch_findings = validate_batch_total([datas[i.id] for i in parsed], rules)
    if batch_findings:
        out.setdefault(BATCH_FINDING_KEY, []).extend(batch_findings)
    return out


# --------------------------------------------------------------------------- 步骤 5：异常说明
def build_explanations(findings: dict[int, list[RuleFinding]], db: Session, *, use_llm: bool = True) -> dict[tuple[int, int], tuple[str, str]]:
    """为每条命中生成锚定说明，返回 {(invoice_id, 序号): (说明文本, 来源 template|llm)}。"""
    llm = get_llm() if use_llm else None
    if llm is not None and not llm.configured:
        llm = None
    out: dict[tuple[int, int], tuple[str, str]] = {}
    explained = 0
    for inv_id, finds in findings.items():
        inv = db.get(Invoice, inv_id) if inv_id and inv_id > 0 else None
        label = (inv.invoice_number or inv.file_name) if inv else "整批次"
        for idx, f in enumerate(finds):
            if llm and explained < 40:
                text, source = explain_with_llm(llm, f, label)
            else:
                text, source = explain(f, label), "template"
            explained += 1
            out[(inv_id, idx)] = (text, source)
    return out


# --------------------------------------------------------------------------- 步骤 6：落库与结论
def finalize(
    db: Session,
    record: AuditRecord,
    findings: dict[int, list[RuleFinding]],
    explanations: dict[tuple[int, int], tuple[str, str]] | None = None,
    *,
    use_llm_explain: bool = True,
) -> dict:
    batch = db.get(ReimbursementBatch, record.batch_id)
    rules = load_rules()
    weights = rules.get("risk_weights", {})
    if explanations is None:
        explanations = build_explanations(findings, db, use_llm=use_llm_explain)
    db.query(AuditFinding).filter(AuditFinding.audit_record_id == record.id).delete()
    db.flush()
    invoice_findings: dict[int, list[RuleFinding]] = {}
    batch_findings = [f for k, fs in findings.items() if not k or k <= 0 for f in fs]
    for inv_id, finds in findings.items():
        inv = db.get(Invoice, inv_id) if inv_id and inv_id > 0 else None
        label = (inv.invoice_number or inv.file_name) if inv else "整批次"
        for idx, f in enumerate(finds):
            explanation, source = explanations.get((inv_id, idx)) or (explain(f, label), "template")
            db.add(
                AuditFinding(
                    audit_record_id=record.id,
                    invoice_id=inv_id if inv_id and inv_id > 0 else None,
                    rule_code=f.rule_code,
                    category=f.category,
                    finding_level={"block": "error", "review": "review", "warn": "warning", "info": "info"}[f.severity],
                    title=f.title,
                    description=explanation,
                    evidence_json={
                        "rule_code": f.rule_code, "field": f.field, "expected": f.expected, "actual": f.actual,
                        "severity": f.severity, "suggested_action": f.suggested_action,
                    },
                    suggested_action=f.suggested_action,
                    needs_review=f.needs_review,
                    explanation_source=source,
                )
            )
        if inv:
            invoice_findings[inv_id] = finds

    # 更新每张发票的状态与风险（识别失败 → failed；非增值税发票票据 → unsupported，两者都转人工且不计入通过）
    passed = review = flagged = failed = unsupported = rejected = 0
    passed_amount = Decimal(0)
    for inv in batch.invoices:
        if inv.parse_status != "parsed":
            if inv.parse_status == "unsupported":
                inv.review_status, inv.risk_level, inv.risk_score = "needs_review", "medium", 0
                unsupported += 1
            else:
                inv.review_status, inv.risk_level, inv.risk_score = "needs_review", "high", 100
                failed += 1
            continue
        finds = invoice_findings.get(inv.id, [])
        score, level, needs = assess([f for f in finds if f.severity != "info"], weights)
        inv.risk_score, inv.risk_level = score, level
        # 人工结论沿用：字段未改过（manual_decision 未被清空）且本次命中的规则集合未超出当时人工看过的规则编号，则沿用原结论
        codes = {f.rule_code for f in finds if f.severity != "info"}
        if inv.manual_decision and codes <= set(inv.manual_rule_codes or []):
            if inv.manual_decision == "rejected":
                inv.review_status = "rejected"
                rejected += 1
            else:
                inv.review_status = "confirmed" if inv.manual_decision == "confirmed" else "passed_initial_check"
                if inv.manual_decision == "false_positive":
                    inv.risk_score, inv.risk_level = 0, "low"
                db.flush()
                db.query(AuditFinding).filter(
                    AuditFinding.audit_record_id == record.id,
                    AuditFinding.invoice_id == inv.id).update({"resolved": True})
                passed += 1
                passed_amount += Decimal(inv.total_amount or "0")
            continue
        if level == "high":
            inv.review_status = "flagged"
            flagged += 1
        elif needs:
            inv.review_status = "needs_review"
            review += 1
        else:
            inv.review_status = "passed_initial_check"
            passed += 1
            passed_amount += Decimal(inv.total_amount or "0")
    total_amount = sum((Decimal(i.total_amount or "0") for i in batch.invoices if i.parse_status == "parsed"))
    batch_blocked = any(f.severity != "info" for f in batch_findings)
    summary = {
        "total": len(batch.invoices),
        "passed": passed,
        "needs_review": review,
        "flagged": flagged,
        "rejected": rejected,
        "parse_failed": failed,
        "unsupported": unsupported,
        "batch_findings": len(batch_findings),
        "batch_rule_codes": sorted({f.rule_code for f in batch_findings}),
        "total_amount": f"{total_amount:.2f}",
        "passed_amount": f"{passed_amount:.2f}",
        "findings": sum(len(v) for v in findings.values()),
        "findings_by_rule": _count_by_rule(findings),
        "audit_date": audit_date(batch).isoformat(),
        "rules_version": rules.get("meta", {}).get("version"),
        "llm_configured": get_llm().configured,
        "disclaimer": "本结果为自动预审意见，仅供人工审核参考，不构成最终报销审批结论。",
    }
    record.summary_json = summary
    total_invoices = len(batch.invoices)
    if total_invoices == 0:
        conclusion = "UNDETERMINED"
    elif failed == total_invoices:
        conclusion = "FAILED"  # 所有文件都识别失败，没有可用于预审的发票
    elif batch_blocked or passed != total_invoices:
        # 整批次规则命中（如 R504 批次总额超限）同样不允许批级 PASS，必须转人工复核或拆分批次
        conclusion = "REVIEW_REQUIRED"
    else:
        conclusion = "PASS"
    record.conclusion = conclusion
    record.status = "completed"
    batch.status = "audited"
    return summary


def _count_by_rule(findings: dict[int, list[RuleFinding]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for finds in findings.values():
        for f in finds:
            out[f.rule_code] = out.get(f.rule_code, 0) + 1
    return dict(sorted(out.items()))
