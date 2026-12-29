"""双路识别交叉核对（OCR + 多模态模型）的单元测试。"""
from __future__ import annotations

import pymupdf
import pytest

from app.core.llm import LLMClient
from app.models.orm import Invoice
from app.services import dual_check, extractor, invoice_parser as P, ocr_engine
from tests.conftest import sample_pdfs


def _data(**over):
    base = {
        "invoice_type": "电子发票（普通发票）", "invoice_number": "2644200000020045731", "invoice_date": "2026-01-02",
        "buyer_name": "广州商学院", "buyer_tax_id": "52440000779214319D", "seller_name": "甲公司", "seller_tax_id": "91440112MAEMUJ8Y7M",
        "amount_excluding_tax": "298.02", "tax_amount": "2.98", "total_amount": "301.00", "items": [], "notes": [],
        "field_confidence": {k: 0.95 for k in dual_check.FIELDS},
    }
    base.update(over)
    return base


def test_agree_boosts_confidence_and_normalizes_format():
    ocr = _data(total_amount="301", invoice_date="2026年1月2日")
    llm = _data(total_amount="301.00", field_confidence={k: 0.7 for k in dual_check.FIELDS})
    m = dual_check.merge(ocr, llm)
    assert m["parse_source"] == dual_check.SOURCE_DUAL
    assert m["total_amount"] == "301.00" and m["invoice_date"] == "2026-01-02"
    assert "total_amount" in m["dual_check"]["agreed"] and m["field_confidence"]["total_amount"] == dual_check.AGREE_CONF
    assert m["dual_check"]["mismatched"] == {}


def test_mismatch_is_flagged_with_both_values():
    ocr = _data(total_amount="301.00", field_confidence={k: 0.95 for k in dual_check.FIELDS})
    llm = _data(total_amount="310.00", field_confidence={k: 0.7 for k in dual_check.FIELDS})
    m = dual_check.merge(ocr, llm)
    assert m["field_confidence"]["total_amount"] == dual_check.MISMATCH_CONF < 0.8
    assert m["dual_check"]["mismatched"]["total_amount"] == {"ocr": "301.00", "llm": "310.00"}
    assert "301.00" in m["field_notes"]["total_amount"] and "310.00" in m["field_notes"]["total_amount"]
    assert m["total_amount"] == "301.00"  # 保留置信度较高一路的值


def test_single_source_fallback_and_empty():
    m = dual_check.merge(_data(), None)
    assert m["parse_source"] == dual_check.SOURCE_OCR and m["dual_check"]["llm_used"] is False
    m = dual_check.merge(None, _data(field_confidence={k: 0.7 for k in dual_check.FIELDS}))
    assert m["parse_source"] == dual_check.SOURCE_LLM and m["field_confidence"]["total_amount"] == 0.7
    m = dual_check.merge({"total_amount": None, "field_confidence": {}}, {"total_amount": None, "field_confidence": {}})
    assert m["total_amount"] is None and m["field_confidence"]["total_amount"] == 0.0


def test_missing_on_one_side_counts_as_single_value():
    ocr = _data(buyer_tax_id=None)
    llm = _data(buyer_tax_id="52440000779214319D")
    m = dual_check.merge(ocr, llm)
    assert m["buyer_tax_id"] == "52440000779214319D" and "buyer_tax_id" in m["dual_check"]["llm_only"]
    assert "buyer_tax_id" not in m["field_notes"]


def test_mismatch_note_persisted_per_field(db):
    inv = Invoice(batch_id=1, file_name="a.png", stored_path="x", file_type="image")
    db.add(inv)
    db.flush()
    data = dual_check.merge(_data(), _data(total_amount="310.00", field_confidence={k: 0.7 for k in dual_check.FIELDS}))
    extractor.apply_to_invoice(inv, data, source=data["parse_source"], db=db)
    db.commit()
    assert "total_amount" in inv.low_confidence_fields
    f = next(x for x in inv.fields if x.field_name == "total_amount")
    assert f.needs_review and (f.note or "").startswith(dual_check.MISMATCH_PREFIX + "OCR 识别为")
    assert dual_check.MISMATCH_PREFIX not in next(x for x in inv.fields if x.field_name == "seller_name").note


@pytest.mark.skipif(not ocr_engine.available(), reason="未安装 rapidocr_onnxruntime")
def test_ocr_alone_matches_text_layer_parse():
    """没有模型时，图片发票走 OCR 单路：金额、号码应与 PDF 文字层解析结果一致。"""
    pdf = str(sample_pdfs(1)[0])
    png = pymupdf.open(pdf)[0].get_pixmap(dpi=150).tobytes("png")
    assert not LLMClient().configured
    r = extractor.extract_image(png)
    assert r["ok"], r.get("error")
    assert r["data"]["parse_source"] == dual_check.SOURCE_OCR
    ref = P.parse_invoice_pdf(pdf)["data"]
    for f in ("invoice_number", "total_amount", "tax_amount", "amount_excluding_tax", "invoice_date"):
        assert dual_check.normalize_field(f, r["data"][f]) == dual_check.normalize_field(f, ref[f]), f


def _ln(x0, y0, x1, y1, text):
    return {"box": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], "text": text, "score": 0.9}


def _synthetic_lines():
    """按真实 OCR 输出的结构手工构造：标签与值同一行、数字行比汉字行矮、表头漏识别“单价”、税号 0 被认成 O。"""
    return [
        _ln(673, 51, 872, 70, "发票号码：26990000000000000001"),
        _ln(672, 76, 836, 96, "开票日期：2026年01月15日"),
        _ln(52, 149, 163, 173, "名称：广州商学院"),
        _ln(491, 152, 723, 171, "名称：广东中恒石化能源发展有限公司"),
        _ln(52, 195, 438, 212, "统一社会信用代码/纳税人识别号：52440000779214319D"),
        _ln(490, 195, 875, 212, "统一社会信用代码/纳税人识别号：91440101MA9WODPJ2Y"),
        _ln(91, 233, 168, 249, "项目名称"), _ln(238, 233, 318, 249, "规格型号"), _ln(397, 232, 457, 250, "单位"),
        _ln(550, 232, 611, 250, "数量"), _ln(844, 233, 913, 250, "金额"), _ln(922, 233, 1030, 250, "税率/征收率"), _ln(1144, 233, 1206, 250, "税额"),
        _ln(26, 249, 230, 267, "*汽油*95号车用汽油(VIB)"),
        _ln(503, 251, 611, 266, "35. 59782609"), _ln(661, 251, 758, 266, "6.51331908"),
        _ln(845, 250, 907, 267, "231.86"), _ln(961, 249, 996, 268, "13%"), _ln(1161, 251, 1212, 266, "30.14"),
        _ln(611, 406, 668, 423, "￥231.86"), _ln(844, 405, 893, 425, "¥ 30.14"),
        _ln(260, 431, 416, 452, "贰佰叁拾壹圆捌角陆分"), _ln(630, 428, 749, 453, "（小写）￥262.00"),
    ]


def test_parse_ocr_lines_extracts_fields_and_corrects_common_ocr_errors():
    r = P.parse_ocr_lines(_synthetic_lines())
    assert r["ok"], r.get("error")
    d = r["data"]
    assert d["invoice_number"] == "26990000000000000001" and d["invoice_date"] == "2026-01-15"
    assert d["buyer_name"] == "广州商学院" and d["seller_name"] == "广东中恒石化能源发展有限公司"
    assert str(d["amount_excluding_tax"]) == "231.86" and str(d["tax_amount"]) == "30.14" and str(d["total_amount"]) == "262.00"
    # 校验位规则把 OCR 误读的 O 纠正为 0，并留下说明
    assert d["seller_tax_id"] == "91440101MA9W0DPJ2Y" and any("纠正" in n for n in d["notes"])
    # 数字行与汉字行聚成同一表格行；表头漏了“单价”时两个数字不再挤在同一列
    item = d["items"][0]
    assert str(item["quantity"]) == "35.59782609" and str(item["unit_price"]) == "6.51331908" and str(item["tax"]) == "30.14"
    assert d["field_confidence"]["items"] >= 0.9


def test_fix_ocr_tax_id_only_accepts_unique_checksum_fix():
    assert P._fix_ocr_tax_id("91440101MA9WODPJ2Y", []) == "91440101MA9W0DPJ2Y"
    assert P._fix_ocr_tax_id("91440101MA9W0DPJ2Y", []) == "91440101MA9W0DPJ2Y"  # 本来就正确，不改
    assert P._fix_ocr_tax_id("91440112MAEMUJ8Y7M", []) == "91440112MAEMUJ8Y7M"
    assert P._fix_ocr_tax_id("5244000077921431", []) == "5244000077921431"  # 位数不够，不猜


def test_parse_ocr_lines_rejects_blank_output():
    assert P.parse_ocr_lines([_ln(0, 0, 10, 10, " 发票 ")])["ok"] is False


def test_parse_ocr_lines_rejects_non_invoice_ticket():
    """OCR 读到的是高铁票 / 飞机票行程单时，不硬解析成残缺发票，而是返回不支持票种。"""
    train = [
        _ln(40, 30, 400, 50, "铁路电子客票（合成演示）"),
        _ln(40, 60, 500, 80, "中国铁路 广州南站 G1234 次 深圳北站"),
        _ln(40, 90, 500, 110, "2026年03月01日 08:30开 二等座 05车12A号 票价￥74.50"),
        _ln(40, 120, 500, 140, "身份证号 4401**********1234 检票口 A12 请提前候车"),
    ]
    r = P.parse_ocr_lines(train)
    assert r["ok"] is False and r["unsupported"] is True and r["doc_type"] == P.DOC_KIND_TRAIN
    assert "高铁票" in r["error"] and "铁路" in r["error"]
    air = [
        _ln(40, 30, 500, 50, "航空运输电子客票行程单（合成演示）"),
        _ln(40, 60, 560, 80, "航班号 CZ3101 承运人 中国南方航空 座位等级 经济舱"),
        _ln(40, 90, 560, 110, "票价 1280.00 民航发展基金 50.00 燃油附加费 60.00 合计 1390.00"),
    ]
    r2 = P.parse_ocr_lines(air)
    assert r2["ok"] is False and r2["doc_type"] == P.DOC_KIND_AIR and "航空运输电子客票行程单" in r2["error"]
