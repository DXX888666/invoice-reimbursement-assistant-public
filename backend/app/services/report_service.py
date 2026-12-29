"""报表导出：报销汇总表、异常清单、按学校模板生成的项目报销明细清单（Excel / CSV）。"""
from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.orm import AuditFinding, AuditRecord, Invoice, ReimbursementBatch

PASSED = ("passed_initial_check", "confirmed", "exported")
TEMPLATE_TYPE_LABEL = {"餐饮": "餐费", "交通": "交通", "住宿费": "住宿费", "会议费": "会议费", "培训费": "培训费", "办公费": "办公费", "通讯费": "通讯费"}
STATUS_LABEL = {
    "passed_initial_check": "通过校验",
    "confirmed": "人工复核通过",
    "exported": "已导出",
    "needs_review": "需人工复核",
    "flagged": "已拦截",
    "pending_confirmation": "待确认识别结果",
    "uploaded": "待识别",
    "processing": "识别中",
    "rejected": "已退回",
}


def latest_record(db: Session, batch: ReimbursementBatch | None) -> AuditRecord | None:
    if batch is None:
        return None
    return db.query(AuditRecord).filter(AuditRecord.batch_id == batch.id).order_by(AuditRecord.id.desc()).first()


def _findings_map(db: Session, record: AuditRecord | None) -> dict[int, list[AuditFinding]]:
    out: dict[int, list[AuditFinding]] = {}
    if record:
        for f in db.query(AuditFinding).filter(AuditFinding.audit_record_id == record.id).order_by(AuditFinding.id):
            if f.invoice_id:
                out.setdefault(f.invoice_id, []).append(f)
    return out


def batch_findings(db: Session, record: AuditRecord | None) -> list[AuditFinding]:
    """整批次规则命中（invoice_id 为空，如 R504 批次总额超限）。"""
    if record is None:
        return []
    return (
        db.query(AuditFinding)
        .filter(AuditFinding.audit_record_id == record.id, AuditFinding.invoice_id.is_(None))
        .order_by(AuditFinding.id)
        .all()
    )


def _exception_rows(db: Session, batch: ReimbursementBatch, record: AuditRecord | None) -> list[list]:
    """异常清单行（Excel 与 CSV 共用）：逐条规则命中展开；识别失败 / 不支持票种写明原因与处理建议；
    整批次规则命中单独成行（发票号码列标记“整批次”）。"""
    fmap = _findings_map(db, record)
    rows: list[list] = []
    for i in exception_invoices(batch):
        base = [
            i.invoice_number or "—", i.file_name, i.invoice_date or "—", i.seller_name or "—",
            float(i.total_amount) if i.total_amount is not None else None, i.expense_type or "—",
            STATUS_LABEL.get(i.review_status, i.review_status), i.risk_level or "—",
        ]
        finds = fmap.get(i.id, [])
        if finds:
            for f in finds:
                rows.append([*base, f.rule_code, f.finding_level, f.description, f.suggested_action])
        elif i.parse_status == "unsupported":
            rows.append([*base, "-", "warning", i.parse_error or "该文件不是可预审的增值税发票", "请按对应费用流程人工处理（如差旅费专项报销），或补充增值税发票后再提交；本张不计入通过统计。"])
        elif i.parse_status == "failed":
            rows.append([*base, "-", "error", i.parse_error or "识别失败", "请确认文件完整清晰后重新上传或重新识别；也可在预审中心人工补录关键字段后重新预审。"])
        else:
            rows.append([*base, "-", "-", i.parse_error or "尚未完成预审或未生成审核发现", "请先执行预审"])
    bf = batch_findings(db, record)
    if bf:
        total = float(sum((Decimal(i.total_amount or "0") for i in batch.invoices if i.parse_status == "parsed")))
        for f in bf:
            rows.append(["整批次", "—", "—", "—", total, "—", "整批次异常", "high", f.rule_code, f.finding_level, f.description, f.suggested_action])
    return rows


def passed_invoices(batch: ReimbursementBatch) -> list[Invoice]:
    # 与 recompute_summary 同口径：仅已成功识别（parsed）且处于通过状态的发票计入通过列表 / 金额
    return [i for i in batch.invoices if i.parse_status == "parsed" and i.review_status in PASSED]


def exception_invoices(batch: ReimbursementBatch) -> list[Invoice]:
    return [i for i in batch.invoices if not (i.parse_status == "parsed" and i.review_status in PASSED)]


def recompute_summary(db: Session, batch: ReimbursementBatch | None, record: AuditRecord | None) -> dict:
    """按当前发票状态实时重算汇总：人工复核（确认 / 退回 / 误报）后通过数、待复核数、拦截数、退回数与通过金额随之更新。
    规则命中统计（findings / findings_by_rule / 整批次命中）仍来自本审核记录落库的发现，不因复核而消失；
    审核日期、规则版本、结论等预审元数据保留不变。非 completed 记录（如执行失败仅含错误信息）原样返回。"""
    base = (record.summary_json if record else None) or {}
    if not isinstance(base, dict):
        base = {}
    if batch is None or record is None or record.status != "completed" or "total" not in base:
        return dict(base)
    passed = needs_review = flagged = rejected = parse_failed = unsupported = 0
    passed_amount = Decimal("0")
    total_amount = Decimal("0")
    for inv in batch.invoices:
        if inv.parse_status == "unsupported":
            unsupported += 1
            continue
        if inv.parse_status != "parsed":
            parse_failed += 1
            continue
        total_amount += Decimal(inv.total_amount or "0")
        if inv.review_status in PASSED:
            passed += 1
            passed_amount += Decimal(inv.total_amount or "0")
        elif inv.review_status == "flagged":
            flagged += 1
        elif inv.review_status == "rejected":
            rejected += 1
        else:
            needs_review += 1
    findings = db.query(AuditFinding).filter(AuditFinding.audit_record_id == record.id).all()
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f.rule_code] = by_rule.get(f.rule_code, 0) + 1
    batch_rows = [f for f in findings if not f.invoice_id]
    return {
        **base,
        "total": len(batch.invoices),
        "passed": passed,
        "needs_review": needs_review,
        "flagged": flagged,
        "rejected": rejected,
        "parse_failed": parse_failed,
        "unsupported": unsupported,
        "batch_findings": len(batch_rows),
        "batch_rule_codes": sorted({f.rule_code for f in batch_rows}),
        "total_amount": f"{total_amount:.2f}",
        "passed_amount": f"{passed_amount:.2f}",
        "findings": len(findings),
        "findings_by_rule": dict(sorted(by_rule.items())),
    }


def export_summary(db: Session, batch: ReimbursementBatch) -> dict:
    record = latest_record(db, batch)
    fmap = _findings_map(db, record)
    passed = passed_invoices(batch)
    return {
        "batch": batch_info(batch),
        "audit_record_id": record.id if record else None,
        "conclusion": record.conclusion if record else "UNDETERMINED",
        "summary": recompute_summary(db, batch, record),
        "passed": [_summary_row(i) for i in passed],
        "exceptions": [
            {
                **_summary_row(i),
                "status_label": STATUS_LABEL.get(i.review_status, i.review_status),
                "parse_status": i.parse_status,
                "parse_error": i.parse_error,
                "risk_level": i.risk_level,
                "risk_score": i.risk_score,
                "findings": [
                    {
                        "rule_code": f.rule_code,
                        "level": f.finding_level,
                        "title": f.title,
                        "description": f.description,
                        "suggested_action": f.suggested_action,
                    }
                    for f in fmap.get(i.id, [])
                ],
            }
            for i in exception_invoices(batch)
        ],
        "batch_findings": [
            {"rule_code": f.rule_code, "level": f.finding_level, "title": f.title, "description": f.description,
             "suggested_action": f.suggested_action, "explanation_source": f.explanation_source}
            for f in batch_findings(db, record)
        ],
    }


def batch_info(b: ReimbursementBatch) -> dict:
    return {
        "id": b.id, "name": b.name, "applicant": b.applicant, "department": b.department,
        "applicant_category": b.applicant_category, "reimbursing_entity": b.reimbursing_entity,
        "entity_tax_id": b.entity_tax_id, "expense_type": b.expense_type, "period_start": b.period_start,
        "period_end": b.period_end, "claim_date": b.claim_date, "note": b.note, "status": b.status, "created_at": b.created_at,
    }


def _summary_row(i: Invoice) -> dict:
    return {
        "invoice_id": i.id,
        "invoice_number": i.invoice_number,
        "invoice_date": i.invoice_date,
        "seller_name": i.seller_name,
        "buyer_name": i.buyer_name,
        "amount_excluding_tax": i.amount_excluding_tax,
        "tax_amount": i.tax_amount,
        "total_amount": i.total_amount,
        "expense_type": i.expense_type,
        "invoice_type": i.invoice_type,
        "review_status": i.review_status,
        "status_label": STATUS_LABEL.get(i.review_status, i.review_status),
        "file_name": i.file_name,
    }


SUMMARY_HEADERS = ["发票号码", "开票日期", "销售方名称", "购买方名称", "金额(不含税)", "税额", "价税合计", "费用类型", "校验状态", "发票类型", "文件名"]
EXC_HEADERS = ["发票号码", "文件名", "开票日期", "销售方名称", "价税合计", "费用类型", "校验状态", "风险等级", "规则编号", "异常级别", "异常说明", "处理建议"]

_THIN = Side(style="thin", color="999999")
BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
HEAD_FILL = PatternFill("solid", fgColor="DDEBF7")


def _style_header(ws, row: int, ncols: int) -> None:
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font, cell.fill, cell.border = Font(bold=True), HEAD_FILL, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _autofit(ws, widths: list[int]) -> None:
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = w


def build_workbook(db: Session, batch: ReimbursementBatch) -> Workbook:
    record = latest_record(db, batch)
    fmap = _findings_map(db, record)
    wb = Workbook()

    ws = wb.active
    ws.title = "报销汇总表"
    ws.append(SUMMARY_HEADERS)
    total = Decimal(0)
    for i in passed_invoices(batch):
        ws.append([i.invoice_number, i.invoice_date, i.seller_name, i.buyer_name, float(i.amount_excluding_tax or 0), float(i.tax_amount or 0),
                   float(i.total_amount or 0), i.expense_type, STATUS_LABEL.get(i.review_status, i.review_status), i.invoice_type, i.file_name])
        total += Decimal(i.total_amount or "0")
    ws.append(["合计", None, None, None, None, None, float(total), f"{len(passed_invoices(batch))} 张"])
    _style_header(ws, 1, len(SUMMARY_HEADERS))
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row:
            cell.border = BORDER
    _autofit(ws, [24, 12, 36, 16, 14, 10, 12, 10, 14, 20, 44])

    ws2 = wb.create_sheet("异常清单")
    ws2.append(EXC_HEADERS)
    for row in _exception_rows(db, batch, record):
        ws2.append(row)
    _style_header(ws2, 1, len(EXC_HEADERS))
    for row in ws2.iter_rows(min_row=2, max_row=ws2.max_row):
        for cell in row:
            cell.border = BORDER
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    _autofit(ws2, [24, 40, 12, 32, 12, 10, 14, 10, 10, 10, 60, 36])

    ws3 = wb.create_sheet("项目报销明细清单")
    ws3["B1"] = "项目报销明细清单"
    ws3["B1"].font = Font(bold=True, size=14)
    ws3.merge_cells("B1:E1")
    ws3.append([])
    ws3.append(["", "发票日期", "发票金额", "事项说明", "发票类型"])
    _style_header(ws3, 3, 5)
    groups: list[tuple[str, list[Invoice]]] = []
    for i in sorted(passed_invoices(batch), key=lambda x: (x.expense_type or "", x.invoice_date or "")):
        if groups and groups[-1][0] == (i.expense_type or ""):
            groups[-1][1].append(i)
        else:
            groups.append(((i.expense_type or ""), [i]))
    row = 4
    grand = Decimal(0)
    for etype, items in groups:
        start = row
        for n, i in enumerate(items):
            ws3.cell(row=row, column=2, value=i.invoice_date).border = BORDER
            ws3.cell(row=row, column=3, value=float(i.total_amount or 0)).border = BORDER
            ws3.cell(row=row, column=4, value=(batch.note or "") if n == 0 else None).border = BORDER
            ws3.cell(row=row, column=5, value=TEMPLATE_TYPE_LABEL.get(etype, etype) if n == 0 else None).border = BORDER
            grand += Decimal(i.total_amount or "0")
            row += 1
        if len(items) > 1:
            ws3.merge_cells(start_row=start, start_column=4, end_row=row - 1, end_column=4)
            ws3.merge_cells(start_row=start, start_column=5, end_row=row - 1, end_column=5)
    ws3.cell(row=row, column=2, value="合计").font = Font(bold=True)
    ws3.cell(row=row, column=3, value=float(grand)).font = Font(bold=True)
    _autofit(ws3, [4, 14, 14, 36, 24])

    ws4 = wb.create_sheet("预审说明")
    s = recompute_summary(db, batch, record)
    lines = [
        ("批次名称", batch.name),
        ("申请人 / 部门", f"{batch.applicant} / {batch.department}"),
        ("报销主体", batch.reimbursing_entity),
        ("审核结论", record.conclusion if record else "UNDETERMINED"),
        ("发票总数", s.get("total")),
        ("通过校验", s.get("passed")),
        ("需人工复核", s.get("needs_review")),
        ("已拦截", s.get("flagged")),
        ("已退回", s.get("rejected", 0)),
        ("识别失败", s.get("parse_failed")),
        ("不支持票种（非增值税发票）", s.get("unsupported", 0)),
        ("整批次规则命中", "、".join(s.get("batch_rule_codes") or []) or "无"),
        ("通过金额合计", s.get("passed_amount")),
        ("规则版本", s.get("rules_version")),
        ("导出时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("说明", s.get("disclaimer") or "本结果为自动预审意见，仅供人工审核参考，不构成最终报销审批结论。"),
    ]
    for k, v in lines:
        ws4.append([k, v])
    ws4["A1"].font = ws4["B1"].font = Font(bold=True)
    _autofit(ws4, [18, 80])
    return wb


def export_excel(db: Session, batch: ReimbursementBatch, file_name: str | None = None) -> Path:
    out_dir = get_settings().export_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / (file_name or f"batch_{batch.id}_报销汇总_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
    build_workbook(db, batch).save(path)
    _mark_exported(db, batch)
    return path


def export_csv(db: Session, batch: ReimbursementBatch, file_name: str | None = None) -> Path:
    """CSV 导出：报销汇总表（通过票 + 合计行）与异常清单（逐条规则命中 / 识别失败 / 不支持票种 / 整批次规则）两段合并，
    UTF-8 with BOM，可直接用 Excel 打开。"""
    out_dir = get_settings().export_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / (file_name or f"batch_{batch.id}_报销汇总_{datetime.now():%Y%m%d_%H%M%S}.csv")
    record = latest_record(db, batch)
    passed = passed_invoices(batch)
    total = Decimal(0)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(SUMMARY_HEADERS)
        for i in passed:
            w.writerow([i.invoice_number, i.invoice_date, i.seller_name, i.buyer_name, i.amount_excluding_tax, i.tax_amount, i.total_amount,
                        i.expense_type, STATUS_LABEL.get(i.review_status, i.review_status), i.invoice_type, i.file_name])
            total += Decimal(i.total_amount or "0")
        w.writerow(["合计", "", "", "", "", "", f"{total:.2f}", f"{len(passed)} 张", "", "", ""])
        w.writerow([])
        w.writerow(["异常清单"])
        w.writerow(EXC_HEADERS)
        w.writerows(_exception_rows(db, batch, record))
    _mark_exported(db, batch)
    return path


def _mark_exported(db: Session, batch: ReimbursementBatch) -> None:
    """导出标记单独存 exported_at：不改写发票校验状态（清单仍显示通过校验 / 复核通过），批次状态记已导出。"""
    now = datetime.now().isoformat(timespec="seconds")
    for i in passed_invoices(batch):
        i.exported_at = now
    batch.status = "exported"
    db.commit()
