"""双路识别交叉核对：OCR 规则解析 与 多模态模型读图 各自独立抽取，再逐字段比对。

原则：两路一致的字段可信度上调；不一致的字段不替用户做选择——保留置信度较高一路的值，
把置信度压到阈值以下（标记待复核），并把两边的值都记下来供人工对照原件确认。
本模块是纯函数，不依赖模型和 OCR 引擎，便于单元测试。
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from app.services.llm_extractor import FIELDS

AMOUNT_FIELDS = ("amount_excluding_tax", "tax_amount", "total_amount")
SOURCE_DUAL = "ocr+llm_dual"
SOURCE_OCR = "ocr"
SOURCE_LLM = "llm_vision"

AGREE_CONF = 0.97
MISMATCH_CONF = 0.5
# 不一致字段的备注以此前缀开头；前端据此标红，不要用“是否包含‘不一致’”判断（其他备注里也会出现这几个字）
MISMATCH_PREFIX = "[两路不一致] "


def normalize_field(field: str, value) -> str | None:
    """把两路的值归一到同一表示，避免“301.00 与 301”这类写法差异被误判为不一致。"""
    if value in (None, "", "null"):
        return None
    s = str(value).strip()
    if field == "invoice_date":
        m = re.search(r"(\d{4})\D(\d{1,2})\D(\d{1,2})", s)
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else s
    if field in AMOUNT_FIELDS:
        try:
            return f"{Decimal(re.sub(r'[^\d.\-]', '', s)):.2f}"
        except (InvalidOperation, ValueError):
            return s
    if field.endswith("tax_id"):
        return re.sub(r"\s", "", s).upper()
    return s


def merge(ocr: dict | None, llm_data: dict | None) -> dict:
    """ocr / llm_data 为两路各自的抽取结果（含 field_confidence），任一路可为 None（表示该路失败）。"""
    out: dict = {"currency": "CNY"}
    conf: dict[str, float] = {}
    field_notes: dict[str, str] = {}
    stats = {"agreed": [], "mismatched": {}, "ocr_only": [], "llm_only": []}

    for f in FIELDS:
        v_o = normalize_field(f, (ocr or {}).get(f))
        v_l = normalize_field(f, (llm_data or {}).get(f))
        c_o = float(((ocr or {}).get("field_confidence") or {}).get(f, 0.0))
        c_l = float(((llm_data or {}).get("field_confidence") or {}).get(f, 0.0))
        if v_o is not None and v_l is not None:
            if v_o == v_l:
                out[f], conf[f] = v_o, max(AGREE_CONF, c_o, c_l)  # 两路独立得到同一结果，可信度不低于单路
                stats["agreed"].append(f)
            else:
                prefer_ocr = c_o >= c_l
                out[f] = v_o if prefer_ocr else v_l
                conf[f] = MISMATCH_CONF
                stats["mismatched"][f] = {"ocr": v_o, "llm": v_l}
                field_notes[f] = f"{MISMATCH_PREFIX}OCR 识别为「{v_o}」，模型识别为「{v_l}」，两路结果不一致，请对照原件确认"
        elif v_o is not None:
            out[f], conf[f] = v_o, c_o
            stats["ocr_only"].append(f)
        elif v_l is not None:
            out[f], conf[f] = v_l, c_l
            stats["llm_only"].append(f)
        else:
            out[f], conf[f] = None, 0.0

    items = (ocr or {}).get("items") or (llm_data or {}).get("items") or []
    out["items"] = items
    # 大写金额折算值只来自 OCR/规则解析（模型抽取字段不含大写），随双路合并结果一起传回落库，供 R203 校验
    out["total_in_words"] = (ocr or {}).get("total_in_words")
    out["field_confidence"] = conf
    out["field_notes"] = field_notes
    out["parse_source"] = SOURCE_DUAL if (ocr and llm_data) else (SOURCE_OCR if ocr else SOURCE_LLM)
    notes = [*(ocr or {}).get("notes", []), *(llm_data or {}).get("notes", [])]
    if ocr and llm_data:
        n = len(FIELDS)
        notes.append(f"OCR 与模型两路识别：{len(stats['agreed'])}/{n} 个字段一致" + (f"，{len(stats['mismatched'])} 个字段不一致已标记待复核" if stats["mismatched"] else ""))
    out["notes"] = notes
    out["dual_check"] = {**stats, "ocr_used": bool(ocr), "llm_used": bool(llm_data)}
    return out
