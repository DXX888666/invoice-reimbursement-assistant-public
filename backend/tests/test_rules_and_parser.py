from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

import copy

from app.core.llm import loads_json_object
from app.models.orm import Invoice
from app.models.schemas import RuleFinding
from app.services import extractor
from app.services import invoice_parser as P
from app.services import rule_engine as re
from app.services.invoice_parser import cn_amount_to_decimal, parse_invoice_pdf, tax_id_checksum_valid, to_decimal
from app.services.risk_service import anchors_present, assess, explain, explain_with_llm, missing_anchors
from tests.conftest import sample_pdfs

RULES = re.load_rules()


def base_data(**over):
    data = {
        "invoice_number": "26990000000000000002", "invoice_date": "2026-01-02", "buyer_name": "广州商学院", "buyer_tax_id": "52440000779214319D",
        "seller_name": "甲公司", "seller_tax_id": "91440112MAEMUJ8Y7M", "amount_excluding_tax": "298.02", "tax_amount": "2.98", "total_amount": "301.00",
        "expense_type": "餐饮", "items": [{"name": "*餐饮服务*餐饮服务", "amount": "298.02", "tax": "2.98"}], "field_confidence": {},
    }
    data.update(over)
    return data


def codes(findings):
    return [f.rule_code for f in findings]


def test_cn_amount():
    assert cn_amount_to_decimal("叁佰零壹圆整") == Decimal("301")
    assert cn_amount_to_decimal("贰佰贰拾壹圆壹角柒分") == Decimal("221.17")
    assert cn_amount_to_decimal("壹万贰仟零伍元叁角") == Decimal("12005.30")


def test_tax_id_checksum():
    assert tax_id_checksum_valid("91440112MAEMUJ8Y7M") is True
    assert tax_id_checksum_valid("91440112MAEMUJ8Y7X") is False
    assert tax_id_checksum_valid("abc") is None
    assert to_decimal("¥ 221.17") == Decimal("221.17")


def test_parse_real_invoice_cross_validated():
    r = parse_invoice_pdf(str(sample_pdfs(1)[0]))
    d = r["data"]
    assert r["ok"] and d["invoice_number"] == "26990000000000000002"
    assert d["buyer_name"] == "广州商学院" and d["seller_name"].endswith("客家悦润餐饮有限公司")
    assert d["amount_excluding_tax"] + d["tax_amount"] == d["total_amount"] == Decimal("301.00")
    assert d["items"] and d["items"][0]["amount"] == Decimal("298.02")
    # 金额 + 税额 = 价税合计 且大写一致 -> 置信度提升
    assert d["field_confidence"]["total_amount"] >= 0.98 and d["field_confidence"]["amount_excluding_tax"] >= 0.95


def test_valid_invoice_has_no_block():
    assert re.validate_invoice(base_data(), RULES, today=date(2026, 5, 31)) == []


def test_missing_key_field_is_blocked():
    finds = re.validate_invoice(base_data(invoice_number=None), RULES, today=date(2026, 5, 31))
    assert "R101" in codes(finds) and finds[0].severity == "block" and finds[0].field == "invoice_number"


def test_amount_inconsistency_detected_with_exact_decimals():
    finds = re.validate_invoice(base_data(tax_amount="2.90"), RULES, today=date(2026, 5, 31))
    f = next(x for x in finds if x.rule_code == "R201")
    assert f.severity == "block" and f.expected == "300.92" and f.actual == "301.00"
    # 差异在容差（0.01）之内不报警，避免四舍五入误报
    assert "R201" not in codes(re.validate_invoice(base_data(tax_amount="2.99"), RULES, today=date(2026, 5, 31)))


def test_uppercase_mismatch_blocked():
    finds = re.validate_invoice(base_data(total_in_words="999"), RULES, today=date(2026, 5, 31))
    assert "R203" in codes(finds)


def test_r203_survives_persistence():
    inv = Invoice(batch_id=1, file_name="x.pdf")
    extractor.apply_to_invoice(inv, {"total_amount": "100.00", "total_in_words": "90.00"}, source="test")
    codes = {f.rule_code for f in re.validate_invoice(extractor.invoice_to_data(inv), RULES)}
    assert "R203" in codes
    assert extractor.invoice_to_data(inv)["total_in_words"] == "90.00"


def test_items_sum_mismatch_warns():
    items = [{"name": "a", "amount": "100.00"}, {"name": "b", "amount": "100.00"}]
    assert "R202" in codes(re.validate_invoice(base_data(items=items), RULES, today=date(2026, 5, 31)))


def test_low_confidence_flagged_for_review():
    finds = re.validate_invoice(base_data(field_confidence={"seller_name": 0.5}), RULES, today=date(2026, 5, 31), threshold=0.8)
    assert "R102" in codes(finds) and finds[0].needs_review


def test_missing_non_key_confidence_field_not_silently_passed():
    """OCR 漏识别金额/税额时，字段为空且置信度 0，必须由 R102 转待复核，不能因 R101 不检查这两个字段而静默通过。"""
    data = base_data(
        amount_excluding_tax=None, tax_amount=None,
        field_confidence={"amount_excluding_tax": 0.0, "tax_amount": 0.0},
    )
    finds = re.validate_invoice(data, RULES, today=date(2026, 5, 31), threshold=0.8)
    assert codes(finds) == ["R102", "R102"]
    assert {f.field for f in finds} == {"amount_excluding_tax", "tax_amount"}
    assert all(f.needs_review and f.severity == "review" for f in finds)
    # 只缺税额同样待复核
    finds = re.validate_invoice(base_data(tax_amount=None, field_confidence={"tax_amount": 0.0}), RULES, today=date(2026, 5, 31), threshold=0.8)
    assert codes(finds) == ["R102"] and finds[0].field == "tax_amount"
    # 购买方 / 销售方税号缺失同样待复核，不因“有值才校验 R104/R502”而漏判
    for f in ("buyer_tax_id", "seller_tax_id"):
        finds = re.validate_invoice(base_data(**{f: None}, field_confidence={f: 0.0}), RULES, today=date(2026, 5, 31), threshold=0.8)
        assert codes(finds) == ["R102"] and finds[0].field == f and finds[0].needs_review
    # 关键字段缺失仍只由 R101 阻断，不重复报 R102
    finds = re.validate_invoice(base_data(invoice_number=None, field_confidence={"invoice_number": 0.0}), RULES, today=date(2026, 5, 31), threshold=0.8)
    assert codes(finds) == ["R101"]
    # 可空字段（如 invoice_code）为空不触发 R102
    finds = re.validate_invoice(base_data(invoice_code=None, field_confidence={"invoice_code": 0.0}), RULES, today=date(2026, 5, 31), threshold=0.8)
    assert finds == []
    # 必填非关键字段清单可配置：清空后不再对这些缺失告警
    relaxed = copy.deepcopy(RULES)
    relaxed["required_extra_fields"] = []
    finds = re.validate_invoice(base_data(amount_excluding_tax=None, tax_amount=None, field_confidence={}), relaxed, today=date(2026, 5, 31), threshold=0.8)
    assert finds == []


def test_date_rules():
    assert "R401" in codes(re.validate_invoice(base_data(invoice_date="2027-01-01"), RULES, today=date(2026, 5, 31)))
    assert "R402" in codes(re.validate_invoice(base_data(invoice_date="2025-01-01"), RULES, today=date(2026, 5, 31)))
    assert "R403" in codes(re.validate_period(base_data(), RULES, "2026-03-01", "2026-05-31"))


def test_reimbursement_rules():
    ctx = {"reimbursing_entity": "广州商学院", "entity_tax_id": "52440000779214319D", "applicant_category": "其他人员", "note": ""}
    assert "R501" in codes(re.validate_reimbursement_rules(base_data(buyer_name="张三"), ctx, RULES))
    assert "R502" in codes(re.validate_reimbursement_rules(base_data(buyer_tax_id="91440101MA9W0DPJ2Y"), ctx, RULES))
    assert "R503" in codes(re.validate_reimbursement_rules(base_data(total_amount="600.00", amount_excluding_tax="594.06", tax_amount="5.94"), ctx, RULES))
    assert "R506" in codes(re.validate_reimbursement_rules(base_data(), ctx, RULES))
    assert "R506" not in codes(re.validate_reimbursement_rules(base_data(), {**ctx, "note": "项目组工作餐"}, RULES))
    assert "R505" in codes(re.validate_reimbursement_rules(base_data(expense_type="礼品"), ctx, RULES))
    assert "R504" in codes(re.validate_batch_total([base_data(total_amount="15000.00"), base_data(total_amount="15000.00")], RULES))


def _lodging(total: str, qty: str | None = "2", unit: str | None = "晚"):
    items = [{"name": "住宿费", "unit": unit, "quantity": qty, "amount": total}]
    return base_data(expense_type="住宿费", total_amount=total, amount_excluding_tax="641.28", tax_amount="58.72", items=items)


def test_lodging_standard_depends_on_applicant_category():
    """住宿费按晚计算后对比人员类别标准：其他人员 500/晚，教师 800/晚。700 元 2 晚 = 350/晚均未超标。"""
    data = _lodging("700.00")
    assert "R507" not in codes(re.validate_reimbursement_rules(data, {"reimbursing_entity": "广州商学院", "applicant_category": "教师", "note": "出差"}, RULES))
    assert "R507" not in codes(re.validate_reimbursement_rules(data, {"reimbursing_entity": "广州商学院", "applicant_category": "其他人员", "note": "出差"}, RULES))


def test_lodging_by_night_too_high_and_missing_nights():
    ctx_other = {"reimbursing_entity": "广州商学院", "applicant_category": "其他人员", "note": "出差"}
    ctx_teacher = {"reimbursing_entity": "广州商学院", "applicant_category": "教师", "note": "出差"}
    # 超标：1200 元 2 晚 = 600/晚 > 其他人员 500/晚，但 ≤ 教师 800/晚
    over = _lodging("1200.00", "2", "晚")
    f_other = [f for f in re.validate_reimbursement_rules(over, ctx_other, RULES) if f.rule_code == "R507"]
    assert len(f_other) == 1 and f_other[0].severity == "review" and f_other[0].needs_review
    assert "600.00" in f_other[0].description and "500.00" in f_other[0].expected
    assert "R507" not in codes(re.validate_reimbursement_rules(over, ctx_teacher, RULES))
    # 按天数合计也可（单位“天”）：2700 元 3 天 = 900/天 > 教师 800/天
    over_days = _lodging("2700.00", "3", "天")
    assert re.lodging_nights(over_days["items"]) == Decimal("3")
    f_day = next(f for f in re.validate_reimbursement_rules(over_days, ctx_teacher, RULES) if f.rule_code == "R507")
    assert "900.00" in f_day.description and "800.00" in f_day.expected
    # 缺晚数（单位不是 天/晚/间夜 或数量为空）→ R507 review 转人工
    for qty, unit in ((None, "晚"), ("1", "间"), ("0", "晚")):
        missing = _lodging("700.00", qty, unit)
        fs = [f for f in re.validate_reimbursement_rules(missing, ctx_teacher, RULES) if f.rule_code == "R507"]
        assert len(fs) == 1 and fs[0].severity == "review" and fs[0].field == "items"
        assert re.lodging_nights(missing["items"]) is None


def test_split_invoice_detection_r508():
    def inv(i, amount, seller="某加油站", date="2026-05-01", expense="交通"):
        return {"invoice_id": i, "invoice_number": f"26442000000000000{i:03d}", "invoice_date": date,
                "total_amount": amount, "seller_name": seller, "expense_type": expense}

    # 同销售方 + 同费用类型，3 天内 3 张合计 1200 > 单笔限额 1000（每张 400 未超 R503）
    res = re.detect_split_invoices([inv(1, "400.00"), inv(2, "400.00", date="2026-05-02"), inv(3, "400.00", date="2026-05-03")], RULES)
    assert set(res) == {1, 2, 3}
    for fs in res.values():
        assert len(fs) == 1 and fs[0].rule_code == "R508" and fs[0].severity == "review"
        assert "1000.00" in fs[0].expected and "1200.00" in fs[0].actual
    # 合计未超限不报
    assert re.detect_split_invoices([inv(1, "400.00"), inv(2, "400.00")], RULES) == {}
    # 不同销售方 / 不同费用类型 / 超过日期窗口不报
    assert re.detect_split_invoices([inv(1, "600.00"), inv(2, "600.00", seller="另一加油站")], RULES) == {}
    assert re.detect_split_invoices([inv(1, "600.00"), inv(2, "600.00", expense="餐饮")], RULES) == {}
    assert re.detect_split_invoices([inv(1, "600.00"), inv(2, "600.00", date="2026-05-10")], RULES) == {}
    # 窗口天数来自 rules.json 可配置
    tight = copy.deepcopy(RULES)
    tight["split_invoice"]["window_days"] = 0
    assert re.detect_split_invoices([inv(1, "600.00", date="2026-05-01"), inv(2, "600.00", date="2026-05-02")], tight) == {}


def test_rules_are_configurable_without_code_change():
    """只改规则参数即可调整预审口径：把批次总额上限调小后，原本通过的批次应命中 R504。"""
    data = base_data(total_amount="300.00", amount_excluding_tax="297.03", tax_amount="2.97")
    assert re.validate_batch_total([data], RULES) == []
    tight = copy.deepcopy(RULES)
    tight["batch_total_limit"] = "200.00"
    assert "R504" in codes(re.validate_batch_total([data], tight))


def _inv(i, **kw):
    d = {"invoice_id": i, "invoice_number": f"26442000000000000{i:03d}", "invoice_date": "2026-01-02", "total_amount": "100.00", "seller_name": "甲公司", "file_sha256": f"h{i}"}
    d.update(kw)
    return d


def test_exact_duplicate_confirmed():
    a, b = _inv(1), _inv(2, invoice_number="26442000000000000001")
    res = re.check_duplicates([a, b])
    assert "R301" in codes(res[2]) and "R302" not in codes(res[2])


def test_same_number_different_amount_is_duplicate():
    a = _inv(1)
    b = _inv(2, invoice_number=a["invoice_number"], total_amount="99.00")
    assert "R301" in codes(re.check_duplicates([a, b])[2])


def test_fuzzy_duplicate_review():
    a = _inv(1, seller_name="中国石化销售股份有限公司广东梅州石油分公司", invoice_date="2026-01-02")
    b = _inv(2, seller_name="中国石化销售股份有限公司广东梅州石油分公司", invoice_date="2026-01-04")
    codes_ = codes(re.check_duplicates([a, b], rules=RULES)[2])
    assert "R302" in codes_ and "R301" not in codes_


def test_history_duplicate():
    res = re.check_duplicates([_inv(1)], history=[_inv(9, invoice_number="26442000000000000001")], rules=RULES)
    assert "R301" in codes(res[1])


def test_same_file_blocked():
    a, b = _inv(1), _inv(2, invoice_number="x", file_sha256="h1")
    assert "R601" in codes(re.check_duplicates([a, b])[2])


def test_risk_levels_and_explanation_anchored():
    w = RULES["risk_weights"]
    assert assess([], w) == (0, "low", False)
    f = next(x for x in re.validate_invoice(base_data(invoice_number=None), RULES, today=date(2026, 5, 31)) if x.rule_code == "R101")
    score, level, review = assess([f], w)
    assert level == "high" and review and score == w["missing_key_field"]
    text = explain(f, "26990000000000000002")
    for token in ("26990000000000000002", "R101", "发票号码", "必填", "处理建议"):
        assert token in text


def test_explanation_llm_rewrite_must_keep_anchors():
    """模型改写若丢掉发票标识 / 规则编号 / 期望值，必须退回模板，不能输出泛泛说明。"""
    f = next(x for x in re.validate_invoice(base_data(invoice_number=None), RULES, today=date(2026, 5, 31)) if x.rule_code == "R101")
    label = "26990000000000000002"

    class FakeLLM:
        configured = True

        def __init__(self, reply):
            self.reply = reply

        def chat_text(self, messages, **kwargs):
            return self.reply

    template = explain(f, label)
    bad = explain_with_llm(FakeLLM("这张发票存在问题，请检查后再提交。"), f, label)
    assert bad == (template, "template") and not anchors_present(f, label, "这张发票存在问题")
    good = explain_with_llm(FakeLLM(template), f, label)
    assert good == (template, "llm") and anchors_present(f, label, good[0])


def test_explanation_has_no_double_punctuation():
    """说明文案拼接不能出现「。；」「。。」；整批次规则说明以“本批次（整批次）”为主语。"""
    for f in re.validate_invoice(base_data(buyer_tax_id="91440101MA9W0DPJ2Y", total_amount="600.00"), RULES, today=date(2026, 5, 31)):
        text = explain(f, "26990000000000000002")
        assert "。；" not in text and "。。" not in text and text.endswith("。") and "；；" not in text
    batch_f = next(x for x in re.validate_batch_total([base_data(total_amount="15000.00"), base_data(total_amount="15000.00")], RULES) if x.rule_code == "R504")
    batch_text = explain(batch_f, "整批次")
    assert batch_text.startswith("本批次（整批次）未通过规则 R504") and "。；" not in batch_text and "。。" not in batch_text
    assert "全部已识别发票" in batch_f.description
    assert anchors_present(batch_f, "整批次", batch_text)


def test_explanation_llm_repair_retry_improves_pass_rate():
    """首次改写缺锚点时带着缺失清单修复一次：修复成功记为 llm，仍失败则退回模板。"""
    f = next(x for x in re.validate_invoice(base_data(invoice_number=None), RULES, today=date(2026, 5, 31)) if x.rule_code == "R101")
    label = "26990000000000000002"
    template = explain(f, label)

    class SeqLLM:
        configured = True

        def __init__(self, replies):
            self.replies, self.calls = list(replies), 0

        def chat_text(self, messages, **kwargs):
            r = self.replies[min(self.calls, len(self.replies) - 1)]
            self.calls += 1
            return r

    llm = SeqLLM(["这张发票有问题。", template])
    assert explain_with_llm(llm, f, label) == (template, "llm") and llm.calls == 2
    llm2 = SeqLLM(["这张发票有问题。", "仍未保留关键信息。"])
    assert explain_with_llm(llm2, f, label) == (template, "template") and llm2.calls == 2
    assert set(missing_anchors(f, label, "这张发票有问题。")) >= {label, "R101", "必填"}


def test_loads_json_object_tolerates_multiple_objects_and_fences():
    """模型有时输出多段 JSON 或 Markdown 代码块：只解析第一个完整对象，不再因贪心切片崩溃。"""
    assert loads_json_object('{"invoice_number": "123", "total_amount": "10.00"}\n{"extra": 1}') == {"invoice_number": "123", "total_amount": "10.00"}
    assert loads_json_object('说明文字\n```json\n{"invoice_number": "123"}\n```') == {"invoice_number": "123"}
    assert loads_json_object('{"a": {"b": 1}} 后面还有文字 {不是 JSON}') == {"a": {"b": 1}}
    import json
    import pytest as _pytest
    with _pytest.raises(json.JSONDecodeError):
        loads_json_object("没有 JSON 的普通文本")
    with _pytest.raises(json.JSONDecodeError):
        loads_json_object("[1, 2, 3]")


def test_document_kind_detection_boundaries():
    """非增值税发票（飞机票行程单 / 高铁票）与普通文档要在解析前被识别出来，避免硬解析出残缺字段。"""
    assert P.detect_document_kind("电子发票（普通发票） 发票号码：26990000000000000002 价税合计（小写）￥301.00") == P.DOC_KIND_INVOICE
    assert P.detect_document_kind("航空运输电子客票行程单 航班号 CZ3101 民航发展基金 50.00") == P.DOC_KIND_AIR
    assert P.detect_document_kind("铁路电子客票 中国铁路 G1234 广州南 深圳北 二等座") == P.DOC_KIND_TRAIN
    # 新版铁路电子客票即使带“电子发票（铁路电子客票）”字样，也按铁路票给出专属提示
    assert P.detect_document_kind("电子发票（铁路电子客票） 发票号码：2644 价税合计 ￥74.50 二等座") == P.DOC_KIND_TRAIN
    assert P.detect_document_kind("关于召开春季工作安排会议的通知 时间：2026年3月5日 地点：行政楼305") == P.DOC_KIND_OTHER
    assert "航空运输电子客票行程单" in P.unsupported_message(P.DOC_KIND_AIR)
    assert "高铁票" in P.unsupported_message(P.DOC_KIND_TRAIN)
    assert "不像增值税发票" in P.unsupported_message(P.DOC_KIND_OTHER)


def _naive_duplicates(invoices: list[dict], history: list[dict], rules: dict) -> dict[int, list[tuple]]:
    """旧版 O(n²) 两两比对实现，用作查重索引优化的等价性对照。"""
    cfg = rules.get("duplicate", {})
    sim_thr, window = float(cfg.get("fuzzy_seller_similarity", 0.85)), int(cfg.get("fuzzy_date_window_days", 3))
    pool = list(invoices) + list(history)
    out: dict[int, list[tuple]] = {}
    seen_file: dict[str, dict] = {}

    def add(inv, f):
        out.setdefault(inv["invoice_id"], []).append((f.rule_code, f.field, str(f.expected), str(f.actual)))

    for inv in pool:
        if inv.get("file_sha256") and inv["file_sha256"] in seen_file:
            other = seen_file[inv["file_sha256"]]
            if any(inv is x for x in invoices) and other is not inv:
                add(inv, re._finding("R601", "duplicate", "block", "t", "d", field="file_sha256", expected="文件内容唯一", actual=inv["file_sha256"][:12] + "…"))
        elif inv.get("file_sha256"):
            seen_file[inv["file_sha256"]] = inv
    for inv in invoices:
        number, d, total = inv.get("invoice_number"), inv.get("invoice_date"), to_decimal(inv.get("total_amount"))
        for other in pool:
            if other is inv:
                continue
            same_file = inv.get("file_sha256") and other.get("file_sha256") == inv.get("file_sha256")
            if number and other.get("invoice_number") == number and (other.get("invoice_date") != d or to_decimal(other.get("total_amount")) != total) and not same_file:
                add(inv, re._finding("R301", "duplicate", "block", "t", "d", field="invoice_number", expected="发票号码唯一", actual=number))
            elif number and other.get("invoice_number") == number and other.get("invoice_date") == d and to_decimal(other.get("total_amount")) == total and not same_file:
                add(inv, re._finding("R301", "duplicate", "block", "t", "d", field="invoice_number", expected="发票号码 + 日期 + 金额唯一", actual=f"{number} / {d} / {total}"))
            elif (
                not same_file and (not number or other.get("invoice_number") != number)
                and total is not None and to_decimal(other.get("total_amount")) == total
                and re._date_close(d, other.get("invoice_date"), window)
                and SequenceMatcher(None, re.normalize_seller(inv.get("seller_name")), re.normalize_seller(other.get("seller_name"))).ratio() >= sim_thr
            ):
                add(inv, re._finding("R302", "duplicate", "review", "t", "d", field="seller_name", expected="无相近发票", actual=f"{inv.get('seller_name')} / {total} / {d}"))
    return out


def test_indexed_duplicate_check_matches_naive_reference():
    """索引化后的查重结果（规则、字段、期望值、当前值及顺序）必须与旧版两两比对完全一致。"""
    sellers = ["中国石化销售股份有限公司广东梅州石油分公司", "中国石化销售股份有限公司广东梅州市石油分公司", "广州毅欣餐饮有限公司", "广州谊欣餐饮有限公司", "深圳市龙盛北加油加气站有限公司"]
    invoices = []
    for i in range(1, 26):
        invoices.append({
            "invoice_id": i, "invoice_number": f"26442000000000000{i % 9:02d}", "invoice_date": f"2026-01-{1 + (i % 6):02d}",
            "total_amount": f"{100 + (i % 5) * 50}.00", "seller_name": sellers[i % len(sellers)], "file_sha256": f"h{i % 12}", "file_name": f"f{i}.pdf",
        })
    history = [
        {"invoice_id": -1, "invoice_number": "2644200000000000001", "invoice_date": "2026-01-02", "total_amount": "100.00", "seller_name": sellers[0], "file_sha256": None},
        {"invoice_id": -1, "invoice_number": "99999999999999999999", "invoice_date": "2026-01-03", "total_amount": "200.00", "seller_name": sellers[1], "file_sha256": None},
    ]
    got = {
        k: sorted((f.rule_code, f.field, str(f.expected), str(f.actual)) for f in v)
        for k, v in re.check_duplicates(copy.deepcopy(invoices), copy.deepcopy(history), RULES).items()
    }
    expected = {k: sorted(v) for k, v in _naive_duplicates(copy.deepcopy(invoices), copy.deepcopy(history), RULES).items()}
    assert got == expected
    assert any(code == "R601" for fs in got.values() for code, *_ in fs) and any(code == "R301" for fs in got.values() for code, *_ in fs)
    assert any(code == "R302" for fs in got.values() for code, *_ in fs)
    # 索引化后同样的命中数量（逐票规则计数一致）
    from collections import Counter
    naive = _naive_duplicates(copy.deepcopy(invoices), copy.deepcopy(history), RULES)
    assert Counter(code for fs in got.values() for code, *_ in fs) == Counter(code for fs in naive.values() for code, *_ in fs)


def test_explanation_uses_chinese_field_labels():
    """异常说明里的字段名应为中文字段名（发票号码 / 批次总额 / 事由说明），不暴露英文字段键。"""
    f101 = next(x for x in re.validate_invoice(base_data(invoice_number=None), RULES, today=date(2026, 5, 31)) if x.rule_code == "R101")
    t101 = explain(f101, "26990000000000000002")
    assert "涉及字段「发票号码」" in t101 and "invoice_number" not in t101
    batch_f = next(x for x in re.validate_batch_total([base_data(total_amount="15000.00"), base_data(total_amount="15000.00")], RULES) if x.rule_code == "R504")
    tb = explain(batch_f, "整批次")
    assert "涉及字段「批次总额」" in tb and "batch_total" not in tb
    ctx = {"reimbursing_entity": "广州商学院", "applicant_category": "其他人员", "note": ""}
    f506 = next(x for x in re.validate_reimbursement_rules(base_data(), ctx, RULES) if x.rule_code == "R506")
    assert "涉及字段「事由说明」" in explain(f506, "26990000000000000002")
