"""基于大模型的结构化抽取（可选通道）。

适用场景：① 文字层存在但版式特殊、规则解析失败；② 扫描件 / 图片（多模态）。
置信度不采用模型自报数值，而是用“值是否能在原文中逐字找到”这一客观信号：
能找到 → 0.85（可信但低于规则解析的交叉校验结果），找不到 → 0.4（必须人工确认）。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal

from app.core.llm import LLMError, loads_json_object

FIELDS = [
    "invoice_type",
    "invoice_number",
    "invoice_date",
    "buyer_name",
    "buyer_tax_id",
    "seller_name",
    "seller_tax_id",
    "amount_excluding_tax",
    "tax_amount",
    "total_amount",
]

SYSTEM = (
    "你是发票信息抽取助手。只根据用户给出的发票文本抽取字段，严禁编造或补全："
    "文本中不存在的字段输出 null。日期输出 YYYY-MM-DD，金额输出不含单位的数字字符串。"
    "items 为明细数组，每项含 name、quantity、unit_price、amount、tax_rate、tax。只输出 JSON 对象。"
)


def _norm_date(v) -> str | None:
    if not v:
        return None
    m = re.search(r"(\d{4})\D(\d{1,2})\D(\d{1,2})", str(v))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def _norm_amount(v) -> str | None:
    if v in (None, "", "null"):
        return None
    try:
        d = Decimal(re.sub(r"[^\d.\-]", "", str(v)))
    except Exception:  # noqa: BLE001
        return None
    return str(d)


def _grounded(value, raw: str) -> bool:
    if value is None:
        return False
    v = str(value).replace(" ", "")
    return bool(v) and v in raw.replace(" ", "")


def normalize_llm_output(data: dict, raw: str) -> dict:
    out: dict = {}
    conf: dict[str, float] = {}
    for f in FIELDS:
        v = data.get(f)
        if f == "invoice_date":
            v = _norm_date(v)
            grounded = bool(v) and bool(re.search(r"\s*".join(re.split(r"-", v)), raw))
        elif f in ("amount_excluding_tax", "tax_amount", "total_amount"):
            amt = _norm_amount(v)
            grounded = _grounded(amt, raw) or (amt is not None and _grounded(amt.rstrip("0").rstrip("."), raw))
            v = amt
        else:
            v = str(v).strip() if v not in (None, "") else None
            grounded = _grounded(v, raw)
        out[f] = v
        conf[f] = 0.85 if (v is not None and grounded) else (0.4 if v is not None else 0.0)
    items = []
    for it in data.get("items") or []:
        if isinstance(it, dict):
            items.append(
                {
                    "name": str(it.get("name") or ""),
                    "spec": it.get("spec"),
                    "unit": it.get("unit"),
                    "quantity": _norm_amount(it.get("quantity")),
                    "unit_price": _norm_amount(it.get("unit_price")),
                    "amount": _norm_amount(it.get("amount")),
                    "tax_rate": str(it.get("tax_rate")) if it.get("tax_rate") else None,
                    "tax": _norm_amount(it.get("tax")),
                }
            )
    out["items"] = items
    out["field_confidence"] = conf
    out["currency"] = "CNY"
    out["notes"] = ["字段由大模型抽取，置信度按“是否在原文中逐字出现”计算"]
    return out


def extract_from_text(llm, raw_text: str) -> dict:
    data = llm.extract_json(system=SYSTEM, user=raw_text[:6000])
    return normalize_llm_output(data, raw_text)


def extract_from_image(llm, image_bytes: bytes, mime: str = "image/png", *, model: str | None = None) -> dict:
    prompt = (
        "请识别这张发票并抽取以下字段，只输出 JSON 对象："
        + json.dumps(
            {
                f: "字符串或 null"
                for f in FIELDS
            },
            ensure_ascii=False,
        )
        + '，以及 "items": [{"name": "", "quantity": "", "unit_price": "", "amount": "", "tax_rate": "", "tax": ""}]。'
        "看不清或不确定的字段输出 null，不要猜测。日期 YYYY-MM-DD，金额为数字字符串。"
    )
    model_name = model or llm.vision_model
    text = llm.chat_text(
        [{"role": "user", "content": llm.image_message(prompt, image_bytes, mime)}],
        json_mode=True,
        model=model_name,
    )
    if not text.strip():
        raise LLMError(
            f"模型 {model_name} 未返回图片识别结果（该模型可能不支持多模态输入）。"
            "请在 .env 中配置支持图片的 LLM_VISION_MODEL，或接入 OCR 引擎。"
        )
    try:
        data = loads_json_object(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型 {model_name} 返回的图片识别内容不是合法 JSON，已跳过该路") from exc
    if not any(data.get(f) for f in FIELDS):
        raise LLMError(f"模型 {model_name} 未能从图片中识别出发票字段，请改用多模态模型或 OCR 引擎。")
    out = normalize_llm_output(data, "")
    # 图片无法做原文 grounding，统一给中等偏低置信度，要求人工确认
    out["field_confidence"] = {k: (0.7 if out.get(k) else 0.0) for k in FIELDS}
    out["notes"] = ["字段由多模态模型从图片识别，无法做原文比对，需人工确认"]
    return out


def today_iso() -> str:
    return datetime.now().date().isoformat()
