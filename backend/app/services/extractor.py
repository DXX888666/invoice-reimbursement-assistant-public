"""发票抽取编排：文件 -> 结构化数据 -> 落库（含逐字段置信度）。"""
from __future__ import annotations

from decimal import Decimal

from app.core.config import get_settings
from app.core.llm import LLMClient, LLMError, get_llm
from app.models.orm import Invoice, InvoiceField
from app.models.schemas import InvoiceData
from app.services import invoice_parser as P
from app.services import llm_extractor
from app.services.expense_classifier import classify

TEXT_FIELDS = (
    "invoice_type",
    "invoice_code",
    "invoice_number",
    "invoice_date",
    "buyer_name",
    "buyer_tax_id",
    "seller_name",
    "seller_tax_id",
)
AMOUNT_FIELDS = ("amount_excluding_tax", "tax_amount", "total_amount")
CONFIDENCE_FIELDS = tuple(InvoiceData.KEY_FIELDS) + ("amount_excluding_tax", "tax_amount", "buyer_tax_id")

IMAGE_MIMES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".bmp": "image/bmp", ".webp": "image/webp"}


def _image_error(image_bytes: bytes) -> str | None:
    """上传的图片是否可解码（空文件、损坏文件、伪装扩展名在识别前给出明确原因）。"""
    if not image_bytes:
        return "图片文件为空，无法识别"
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as im:
            im.verify()
    except Exception:  # noqa: BLE001
        return "无法打开图片：文件已损坏或不是有效的图片格式（支持 PNG / JPG / BMP / WEBP），请重新导出后上传"
    return None


def extract_image(image_bytes: bytes, mime: str = "image/png", *, llm: LLMClient | None = None) -> dict:
    """图片 / 扫描件发票：OCR 规则解析与多模态模型读图双路识别，逐字段交叉核对（见 dual_check）。

    先做文件可读性校验与非发票票种判定（如高铁票、航空行程单不调用模型，直接返回不支持原因）；
    任一路不可用或失败时自动退化为单路，并在 notes 里说明。
    """
    from app.services import dual_check, ocr_engine

    bad = _image_error(image_bytes)
    if bad:
        return {"ok": False, "needs_ocr": False, "error": bad}
    llm = llm or get_llm()
    errors: list[str] = []
    ocr_data = None
    if ocr_engine.available():
        try:
            r = P.parse_ocr_image(image_bytes)
            if r.get("ok"):
                ocr_data = r["data"]
            elif r.get("unsupported"):
                # OCR 已识别出文字且判定为非增值税发票（高铁票 / 行程单 / 普通文档）：不调用模型，直接说明原因
                return {"ok": False, "needs_ocr": False, "unsupported": True, "doc_type": r.get("doc_type"), "error": r["error"]}
            else:
                errors.append(f"OCR: {r.get('error')}")
        except Exception as exc:  # noqa: BLE001 - OCR 崩溃不应拖垮模型这一路
            errors.append(f"OCR 异常: {type(exc).__name__}: {exc}")
    else:
        errors.append("OCR 引擎未安装")

    llm_data = None
    if llm.configured:
        try:
            llm_data = llm_extractor.extract_from_image(llm, image_bytes, mime)
        except Exception as exc:  # noqa: BLE001 - 模型读图任何失败（含返回格式错误）都退化为 OCR 单路
            errors.append(f"模型读图: {exc}")
    else:
        errors.append("未配置多模态模型")

    if ocr_data is None and llm_data is None:
        return {"ok": False, "needs_ocr": True, "error": "；".join(errors)}
    merged = dual_check.merge(ocr_data, llm_data)
    if not (ocr_data and llm_data):
        merged["notes"].append("单路识别，未能交叉核对：" + "；".join(errors))
    return {"ok": True, "needs_ocr": False, "data": merged}


def extract_file(stored_path: str, file_type: str, *, method: str = "auto", llm: LLMClient | None = None) -> dict:
    """返回 {ok, needs_ocr, data, error, unsupported?, doc_type?}。method=llm 时在文字层基础上改用模型抽取，用于对比实验。"""
    llm = llm or get_llm()
    try:
        if file_type == "pdf":
            r = P.parse_invoice_pdf(stored_path)
            if r["ok"]:
                if method == "llm" and llm.configured:
                    try:
                        data = llm_extractor.extract_from_text(llm, r["raw_text"])
                        return {"ok": True, "needs_ocr": False, "data": data, "raw_text": r["raw_text"]}
                    except Exception as exc:  # noqa: BLE001 - 模型抽取失败自动回退规则解析结果
                        r["data"]["notes"].append(f"模型抽取失败，已使用规则解析结果: {exc}")
                return r
            if r.get("unsupported") or not r.get("needs_ocr"):
                return r
            try:
                png = P.render_pdf_page_png(stored_path)
            except Exception as exc:  # noqa: BLE001
                return {**r, "ok": False, "needs_ocr": False, "error": f"扫描件无法渲染为图片: {exc}"}
            return {**extract_image(png, "image/png", llm=llm), "raw_text": r.get("raw_text", "")}

        # 图片
        ext = "." + stored_path.rsplit(".", 1)[-1].lower() if "." in stored_path else ""
        with open(stored_path, "rb") as fh:
            return extract_image(fh.read(), IMAGE_MIMES.get(ext, "image/png"), llm=llm)
    except FileNotFoundError:
        return {"ok": False, "needs_ocr": False, "error": "原文件不存在（可能已被移动或删除），请重新上传"}
    except Exception as exc:  # noqa: BLE001 - 任何解析异常都转成可展示的失败原因，不使整批识别中断
        return {"ok": False, "needs_ocr": False, "error": f"识别过程发生异常（{type(exc).__name__}），请重新上传或转人工处理"}


def _jsonable_items(items: list[dict]) -> list[dict]:
    return [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in i.items()} for i in items or []]


def apply_to_invoice(inv: Invoice, data: dict, *, source: str, db=None) -> None:
    threshold = get_settings().confidence_threshold
    for f in TEXT_FIELDS:
        v = data.get(f)
        setattr(inv, f, str(v).strip() if v not in (None, "") else None)
    for f in AMOUNT_FIELDS:
        d = P.to_decimal(data.get(f))
        setattr(inv, f, f"{d:.2f}" if d is not None else None)
    words = P.to_decimal(data.get("total_in_words"))
    inv.total_in_words = (f"{words:.2f}" if words is not None else None)
    inv.manual_decision, inv.manual_rule_codes = None, []
    inv.items_json = _jsonable_items(data.get("items") or [])
    inv.source = source
    conf = data.get("field_confidence") or {}
    field_notes = data.get("field_notes") or {}
    low = []
    for f in CONFIDENCE_FIELDS:
        if not data.get(f) or float(conf.get(f, 0.0)) < threshold:
            low.append(f)
    inv.low_confidence_fields = low
    llm = get_llm()
    inv.expense_type, inv.expense_source = classify(inv.items_json, inv.seller_name, llm)
    inv.parse_status = "parsed"
    inv.parse_error = None
    inv.review_status = "pending_confirmation"
    if db is not None:
        db.query(InvoiceField).filter(InvoiceField.invoice_id == inv.id).delete()
        for f in (*TEXT_FIELDS, *AMOUNT_FIELDS):
            c = float(conf.get(f, 0.0))
            note = field_notes.get(f) or "; ".join(data.get("notes") or [])
            db.add(
                InvoiceField(
                    invoice_id=inv.id,
                    field_name=f,
                    value=getattr(inv, f),
                    confidence=round(c, 3),
                    source=source,
                    needs_review=(not getattr(inv, f)) or c < threshold or f in field_notes,
                    note=note,
                )
            )


def invoice_to_data(inv: Invoice) -> dict:
    """ORM -> 规则引擎使用的 dict。带回落库的逐字段置信度，让低置信度规则 R102 在预审阶段真正生效。"""
    conf = {f.field_name: f.confidence for f in getattr(inv, "fields", []) or [] if f.field_name}
    for f in CONFIDENCE_FIELDS:
        if f not in conf and getattr(inv, f, None) in (None, ""):
            conf[f] = 0.0
    return {
        **{f: getattr(inv, f) for f in (*TEXT_FIELDS, *AMOUNT_FIELDS)},
        "total_in_words": getattr(inv, "total_in_words", None),
        "expense_type": inv.expense_type,
        "items": inv.items_json or [],
        "file_name": inv.file_name,
        "field_confidence": conf,
    }


def mark_failed(inv: Invoice, message: str, *, status: str = "failed") -> None:
    """识别失败（failed）或票种不支持（unsupported）：显式落库原因并转人工复核，不静默通过。"""
    inv.parse_status = status if status in ("failed", "unsupported") else "failed"
    inv.parse_error = message
    inv.review_status = "needs_review"
