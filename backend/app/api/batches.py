"""/api/v1/batches 与 /api/v1/invoices：批次管理、发票上传、识别、字段修改与确认。"""
from __future__ import annotations

import hashlib
import io
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.database import get_db
from app.models.orm import Invoice, ReimbursementBatch
from app.models.schemas import BatchCreate, InvoiceData, InvoiceFieldUpdate
from app.api.serializers import invoice_json
from app.services import extractor
from app.services.report_service import batch_info, recompute_summary
from app.services.rule_engine import load_rules

router = APIRouter(tags=["batches"])

ALLOWED_EXT = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".bmp": "image", ".webp": "image"}
ALLOWED_LABEL = "PDF / PNG / JPG / BMP / WEBP"
MEDIA_BY_EXT = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".bmp": "image/bmp", ".webp": "image/webp"}


def _batch_values(payload: BatchCreate) -> dict:
    values = payload.model_dump()
    for k in ("period_start", "period_end", "claim_date"):
        values[k] = values[k].isoformat() if values[k] else None
    _validate_batch(values)
    return values


def _validate_batch(values: dict) -> None:
    if not (values.get("name") or "").strip():
        raise HTTPException(400, "批次名称不能为空")
    values["name"] = values["name"].strip()
    ps, pe = values.get("period_start"), values.get("period_end")
    if ps and pe and ps > pe:
        raise HTTPException(400, "报销期间起始日期不能晚于结束日期")


def _get_batch(db: Session, batch_id: int) -> ReimbursementBatch:
    b = db.get(ReimbursementBatch, batch_id)
    if not b:
        raise HTTPException(404, "批次不存在")
    return b


# --------------------------------------------------------------------------- 批次
@router.post("/batches")
def create_batch(payload: BatchCreate, db: Session = Depends(get_db)):
    rules = load_rules()
    entity = rules.get("reimbursing_entity", {})
    values = _batch_values(payload)
    values["reimbursing_entity"] = payload.reimbursing_entity or entity.get("buyer_name", "")
    values["entity_tax_id"] = payload.entity_tax_id or entity.get("buyer_tax_id", "")
    b = ReimbursementBatch(**values)
    db.add(b)
    db.commit()
    return batch_info(b)


@router.get("/batches")
def list_batches(db: Session = Depends(get_db)):
    out = []
    for b in db.query(ReimbursementBatch).order_by(ReimbursementBatch.id.desc()).all():
        record = None
        for r in b.audit_records:
            if record is None or r.id > record.id:
                record = r
        out.append({
            **batch_info(b),
            "invoice_count": len(b.invoices),
            "total_amount": f"{sum(float(i.total_amount or 0) for i in b.invoices):.2f}",
            "conclusion": record.conclusion if record else None,
            "summary": recompute_summary(db, b, record) if record else {},
        })
    return out


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int, db: Session = Depends(get_db)):
    b = _get_batch(db, batch_id)
    return {**batch_info(b), "invoices": [invoice_json(i) for i in b.invoices]}


@router.put("/batches/{batch_id}")
def update_batch(batch_id: int, payload: BatchCreate, db: Session = Depends(get_db)):
    b = _get_batch(db, batch_id)
    for k, v in _batch_values(payload).items():
        setattr(b, k, v)
    db.commit()
    return batch_info(b)


@router.delete("/batches/{batch_id}")
def delete_batch(batch_id: int, db: Session = Depends(get_db)):
    b = _get_batch(db, batch_id)
    db.delete(b)
    db.commit()
    return {"deleted": batch_id}


# --------------------------------------------------------------------------- 上传
def _safe_name(name: str) -> str:
    base = Path((name or "").replace("\\", "/")).name
    base = re.sub(r"[^\w\u4e00-\u9fa5.\- ()（）]", "_", base)
    if len(base) > 120:  # 过长的文件名截断时保留扩展名，避免被误判为不支持的类型
        p = Path(base)
        base = p.stem[: 120 - len(p.suffix)] + p.suffix
    return base or "file"


def _store(db: Session, b: ReimbursementBatch, file_name: str, data: bytes) -> tuple[Invoice | None, str | None]:
    """保存上传文件并创建发票记录。返回 (发票, 跳过原因)。只使用文件名基名，路径穿越字符全部过滤。"""
    name = _safe_name(file_name)
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXT:
        return None, f"{name}（不支持的文件类型，仅支持 {ALLOWED_LABEL} 及 ZIP）"
    if not data:
        return None, f"{name}（空文件，未保存）"
    folder = get_settings().upload_dir / f"batch_{b.id}"
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / f"{uuid.uuid4().hex[:8]}_{name}"
    stored.write_bytes(data)
    inv = Invoice(batch_id=b.id, file_name=name, stored_path=str(stored), file_type=ALLOWED_EXT[ext],
                  file_sha256=hashlib.sha256(data).hexdigest())
    db.add(inv)
    db.flush()
    return inv, None


@router.post("/batches/{batch_id}/invoices")
async def upload_invoices(batch_id: int, files: list[UploadFile] = File(...), db: Session = Depends(get_db)):
    """支持 PDF / 图片 / zip 批量上传。每个被跳过的文件都给出明确原因（类型、空文件、超大小、zip 解压限制等）。"""
    b = _get_batch(db, batch_id)
    s = get_settings()
    limit = int(s.max_upload_mb * 1024 * 1024)
    zip_max_total = int(s.max_zip_uncompressed_mb * 1024 * 1024)
    saved_ids: list[int] = []
    skipped: list[str] = []

    def _save(name: str, data: bytes) -> None:
        inv, reason = _store(db, b, name, data)
        if inv is not None:
            saved_ids.append(inv.id)
        elif reason:
            skipped.append(reason)

    for up in files:
        fname = up.filename or "上传文件"
        data = await up.read()
        if fname.lower().endswith(".zip"):
            if len(data) > limit:
                skipped.append(f"{fname}（压缩包超过 {s.max_upload_mb:g}MB 上限）")
                continue
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir()]
                    total = 0
                    count = 0
                    for info in infos:
                        raw_name = info.filename.replace("\\", "/")
                        base = Path(raw_name).name
                        if not base or base.startswith(".") or "__MACOSX" in raw_name:
                            continue  # 系统生成文件 / 隐藏文件
                        count += 1
                        if count > s.max_zip_files:
                            skipped.append(f"{fname}（压缩包内文件数超过上限 {s.max_zip_files}，其余文件未解压）")
                            break
                        if Path(base).suffix.lower() not in ALLOWED_EXT:
                            skipped.append(f"{_safe_name(base)}（不支持的文件类型，仅支持 {ALLOWED_LABEL}）")
                            continue
                        if info.file_size > limit:
                            skipped.append(f"{_safe_name(base)}（单文件超过 {s.max_upload_mb:g}MB 上限）")
                            continue
                        if total + info.file_size > zip_max_total:
                            skipped.append(f"{fname}（压缩包解压后总体积超过 {s.max_zip_uncompressed_mb:g}MB 上限，其余文件未解压）")
                            break
                        try:
                            content = zf.read(info)
                        except Exception:  # noqa: BLE001 - 加密条目 / CRC 损坏 / 超压缩比
                            skipped.append(f"{_safe_name(base)}（无法解压：压缩条目已加密或已损坏）")
                            continue
                        total += len(content)
                        _save(base, content)
            except (zipfile.BadZipFile, zipfile.LargeZipFile):
                skipped.append(f"{fname}（不是有效的 zip 压缩包）")
            except Exception as exc:  # noqa: BLE001
                skipped.append(f"{fname}（压缩包读取失败：{type(exc).__name__}）")
            continue
        if len(data) > limit:
            skipped.append(f"{_safe_name(fname)}（超过 {s.max_upload_mb:g}MB 上限）")
            continue
        _save(fname, data)
    db.commit()
    return {"saved": len(saved_ids), "skipped": skipped, "invoice_ids": saved_ids}


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, db: Session = Depends(get_db)):
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    return invoice_json(inv)


@router.get("/invoices/{invoice_id}/file")
def get_invoice_file(invoice_id: int, db: Session = Depends(get_db)):
    from fastapi.responses import FileResponse

    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    media = MEDIA_BY_EXT.get(Path(inv.stored_path).suffix.lower(), "application/pdf" if inv.file_type == "pdf" else "application/octet-stream")
    # inline：允许前端抽屉内的 iframe 直接预览 PDF / 图片，而不是被浏览器当作附件下载
    return FileResponse(inv.stored_path, media_type=media, filename=inv.file_name, content_disposition_type="inline")


@router.post("/invoices/{invoice_id}/extract")
def extract_invoice(invoice_id: int, method: str = "auto", db: Session = Depends(get_db)):
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    r = extractor.extract_file(inv.stored_path, inv.file_type, method=method)
    if r.get("ok"):
        extractor.apply_to_invoice(inv, r["data"], source=r["data"].get("parse_source", "pdf_text"), db=db)
    else:
        extractor.mark_failed(inv, r.get("error") or "识别失败", status="unsupported" if r.get("unsupported") else "failed")
    db.commit()
    return invoice_json(inv)


@router.post("/batches/{batch_id}/extract")
def extract_batch(batch_id: int, db: Session = Depends(get_db)):
    from app.services import audit_service

    b = _get_batch(db, batch_id)
    return audit_service.extract_batch(db, b)


@router.patch("/invoices/{invoice_id}")
def update_invoice_fields(invoice_id: int, payload: InvoiceFieldUpdate, db: Session = Depends(get_db)):
    """人工修改识别字段；修改后来源标记为 manual，置信度视为 1.0。"""
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    editable = (*extractor.TEXT_FIELDS, *extractor.AMOUNT_FIELDS)
    for k, v in payload.fields.items():
        if k not in editable:
            raise HTTPException(400, f"不允许修改字段: {k}")
        if k in extractor.AMOUNT_FIELDS and v not in (None, ""):
            from app.services.invoice_parser import to_decimal

            d = to_decimal(v)
            if d is None:
                raise HTTPException(400, f"金额字段 {k} 格式错误")
            v = f"{d:.2f}"
        setattr(inv, k, (str(v).strip() or None) if v is not None else None)
        f = next((x for x in inv.fields if x.field_name == k), None)
        if f is None:
            from app.models.orm import InvoiceField

            f = InvoiceField(invoice_id=inv.id, field_name=k)
            db.add(f)
            inv.fields.append(f)
        f.value, f.confidence, f.source, f.needs_review = getattr(inv, k), 1.0, "manual", False
    if payload.expense_type:
        inv.expense_type, inv.expense_source = payload.expense_type, "manual"
    inv.low_confidence_fields = [f for f in inv.low_confidence_fields if f not in payload.fields]
    if payload.fields or payload.expense_type:
        inv.manual_decision, inv.manual_rule_codes = None, []  # 字段或费用类型变了，旧人工结论作废
    if inv.parse_status in ("failed", "unsupported") and all(getattr(inv, f) for f in InvoiceData.KEY_FIELDS):
        # 识别失败 / 不支持票种后人工补全了全部关键字段：允许进入预审（视作人工录入）
        inv.parse_status = "parsed"
        inv.parse_error = None
    db.commit()
    return invoice_json(inv)


@router.post("/invoices/{invoice_id}/confirm")
def confirm_invoice(invoice_id: int, reviewer: str, note: str = "", db: Session = Depends(get_db)):
    """人工确认识别结果（可选先修改字段）。复核人必填（查询参数），确认后进入待预审状态。"""
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    reviewer = reviewer.strip()
    if not reviewer:
        raise HTTPException(400, "请填写复核人")
    if inv.parse_status != "parsed":
        raise HTTPException(400, f"发票尚未成功识别: {inv.parse_error}")
    for f in inv.fields:
        f.needs_review = False
    inv.low_confidence_fields = []
    inv.review_status = "confirmed"
    inv.manual_decision, inv.manual_rule_codes = "confirmed", []
    inv.confirmed_at = datetime.now().isoformat(timespec="seconds")
    inv.confirmed_by = reviewer
    db.commit()
    return invoice_json(inv)


@router.delete("/invoices/{invoice_id}")
def delete_invoice(invoice_id: int, db: Session = Depends(get_db)):
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "发票不存在")
    db.delete(inv)
    db.commit()
    return {"deleted": invoice_id}
