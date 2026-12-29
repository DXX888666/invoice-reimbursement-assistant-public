"""规则引擎（确定性部分）。限额比较、日期范围、金额加总、查重全部用代码判断，不交给模型裁量。"""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from app.core.config import get_settings
from app.models.schemas import InvoiceData, RuleFinding
from app.services.invoice_parser import tax_id_checksum_valid, to_decimal

TOL = Decimal("0.01")


def load_rules(path: str | Path | None = None) -> dict:
    """读取规则配置；文件变化后自动重新加载。"""
    p = Path(path) if path else get_settings().rules_path
    return _load_cached(str(p), p.stat().st_mtime)


@lru_cache(maxsize=8)
def _load_cached(path_str: str, mtime: float) -> dict:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _finding(
    code: str,
    category: str,
    severity: str,
    title: str,
    description: str,
    *,
    field: str | None = None,
    expected=None,
    actual=None,
    action: str = "",
) -> RuleFinding:
    return RuleFinding(
        rule_code=code,
        category=category,
        severity=severity,  # type: ignore[arg-type]
        title=title,
        description=description,
        field=field,
        expected=expected,
        actual=actual,
        suggested_action=action,
        needs_review=severity in ("review", "warn"),
    )


def _rule_title(rules: dict, code: str) -> str:
    return RULE_TITLES.get(code, code)


RULE_TITLES = {
    "R101": "关键字段缺失",
    "R102": "字段置信度低或缺失，待复核",
    "R103": "发票号码格式异常",
    "R104": "纳税人识别号校验位异常",
    "R201": "金额 + 税额 ≠ 价税合计",
    "R202": "明细金额合计与合计金额不一致",
    "R203": "价税合计大写与小写不一致",
    "R301": "确定重复发票",
    "R302": "疑似重复发票",
    "R401": "开票日期晚于报销日期",
    "R402": "超出报销时限",
    "R403": "开票日期不在报销期间内",
    "R501": "购买方抬头与报销主体不一致",
    "R502": "购买方纳税人识别号与报销主体不一致",
    "R601": "重复上传同一文件",
    "R503": "单笔金额超限额",
    "R504": "本批次报销总额超限",
    "R505": "费用类型不在可报销范围",
    "R506": "需填写事由说明",
    "R507": "住宿费超出人员类别标准",
    "R508": "疑似拆票规避单笔限额",
}


# --------------------------------------------------------------------------- 单票校验
def validate_invoice(data: dict, rules: dict, *, today: date | None = None, threshold: float | None = None) -> list[RuleFinding]:
    """字段完整性 / 格式 / 金额一致性 / 日期合法性。data 为 InvoiceData 的 dict 形式。"""
    today = today or date.today()
    threshold = threshold if threshold is not None else get_settings().confidence_threshold
    tol = Decimal(str(rules.get("amount_tolerance", "0.01")))
    out: list[RuleFinding] = []
    conf: dict[str, float] = data.get("field_confidence") or {}

    for f in InvoiceData.KEY_FIELDS:
        if not data.get(f):
            out.append(
                _finding(
                    "R101", "field", "block", _rule_title(rules, "R101"),
                    f"发票缺少关键字段「{FIELD_LABELS.get(f, f)}」，无法进入后续校验。",
                    field=f, expected="必填", actual=None,
                    action=f"请补充或重新识别「{FIELD_LABELS.get(f, f)}」后再提交预审。",
                )
            )
    # 非关键但必填的字段（可在 rules.json 配置）：缺失时转人工复核，不能按空白直接通过
    required_extra = tuple(rules["required_extra_fields"]) if "required_extra_fields" in rules else ("amount_excluding_tax", "tax_amount")
    for f in required_extra:
        if not data.get(f):
            try:
                c = float(conf.get(f, 0.0) or 0.0)
            except (TypeError, ValueError):
                c = 0.0
            out.append(
                _finding(
                    "R102", "field", "review", _rule_title(rules, "R102"),
                    f"字段「{FIELD_LABELS.get(f, f)}」缺失或未识别出有效值（置信度 {c:.2f}），不能按空白直接通过。",
                    field=f, expected=f"已填写且置信度 ≥ {threshold:.2f}", actual="未识别",
                    action=f"请对照发票原件人工核对并补录「{FIELD_LABELS.get(f, f)}」，确认无误后再通过。",
                )
            )
    for f, c in conf.items():
        if data.get(f) and c < threshold:
            out.append(
                _finding(
                    "R102", "field", "review", _rule_title(rules, "R102"),
                    f"字段「{FIELD_LABELS.get(f, f)}」识别置信度为 {c:.2f}，低于阈值 {threshold:.2f}，当前识别值为「{data.get(f)}」。",
                    field=f, expected=f"置信度 ≥ {threshold:.2f}", actual=f"{c:.2f}",
                    action=f"请对照发票原件人工核对「{FIELD_LABELS.get(f, f)}」，确认无误后再通过。",
                )
            )

    number = data.get("invoice_number")
    if number and not re.fullmatch(r"\d{8,20}", str(number)):
        out.append(_finding("R103", "field", "block", _rule_title(rules, "R103"), f"发票号码「{number}」不是 8–20 位数字。",
                            field="invoice_number", expected="8–20 位数字", actual=number, action="请核对发票号码是否识别正确。"))
    for key in ("buyer_tax_id", "seller_tax_id"):
        value = str(data.get(key) or "")
        if value and (len(value) != 18 or tax_id_checksum_valid(value) is False):
            reason = "长度不是 18 位（可能缺少校验位）" if len(value) != 18 else "不符合统一社会信用代码校验规则"
            out.append(_finding("R104", "field", "warn", _rule_title(rules, "R104"), f"「{FIELD_LABELS[key]}」{value} {reason}。",
                                field=key, expected="18 位且校验位正确", actual=value, action="请对照发票原件核对税号是否识别完整，必要时通过发票查验平台核验。"))

    amount, tax, total = (to_decimal(data.get(k)) for k in ("amount_excluding_tax", "tax_amount", "total_amount"))
    if amount is not None and tax is not None and total is not None and abs(amount + tax - total) > tol:
        out.append(_finding("R201", "amount", "block", _rule_title(rules, "R201"),
                            f"金额 {amount} + 税额 {tax} = {amount + tax}，与价税合计 {total} 不一致，相差 {abs(amount + tax - total)}。",
                            field="total_amount", expected=str(amount + tax), actual=str(total), action="请核对发票金额字段；若确为识别错误请手工修正。"))
    items = data.get("items") or []
    if items and amount is not None:
        s = sum((to_decimal(i.get("amount")) or Decimal(0)) for i in items)
        if abs(s - amount) > tol:
            out.append(_finding("R202", "amount", "warn", _rule_title(rules, "R202"), f"明细金额合计 {s} 与合计金额 {amount} 不一致。",
                                field="items", expected=str(amount), actual=str(s), action="请核对明细行是否漏识别或金额识别错误。"))
    words_total = to_decimal(data.get("total_in_words"))
    if words_total is not None and total is not None and words_total != total:
        out.append(_finding("R203", "amount", "block", _rule_title(rules, "R203"), f"价税合计大写折算为 {words_total}，与小写 {total} 不一致。",
                            field="total_amount", expected=str(words_total), actual=str(total), action="请以发票原件为准核对价税合计；该票存在伪造或识别错误风险。"))

    d = _to_date(data.get("invoice_date"))
    if d is not None:
        if not rules.get("allow_future_date", False) and d > today:
            out.append(_finding("R401", "date", "block", _rule_title(rules, "R401"), f"开票日期 {d} 晚于报销日期 {today}。",
                                field="invoice_date", expected=f"≤ {today}", actual=str(d), action="请核对开票日期是否识别正确；未来日期的发票不可报销。"))
        validity = int(rules.get("invoice_validity_days", 180))
        if (today - d).days > validity:
            out.append(_finding("R402", "date", "block", _rule_title(rules, "R402"), f"开票日期 {d} 距报销日期 {today} 已 {(today - d).days} 天，超过 {validity} 天的报销时限。",
                                field="invoice_date", expected=f"开票后 {validity} 天内", actual=f"{(today - d).days} 天", action="超出时限的发票请补充情况说明并按超时限审批流程处理。"))
    return out


def validate_period(data: dict, rules: dict, period_start: str | None, period_end: str | None) -> list[RuleFinding]:
    d = _to_date(data.get("invoice_date"))
    if d is None or not (period_start and period_end):
        return []
    ps, pe = _to_date(period_start), _to_date(period_end)
    if ps and pe and not (ps <= d <= pe):
        return [_finding("R403", "date", "warn", _rule_title(rules, "R403"), f"开票日期 {d} 不在本批次报销期间 {ps} ~ {pe} 内。",
                          field="invoice_date", expected=f"{ps} ~ {pe}", actual=str(d), action="请确认该发票是否属于本次报销事项，或调整报销期间。")]
    return []


# --------------------------------------------------------------------------- 报销规则校验（抬头一致 / 费用类型 / 限额 / 差旅标准 / 事由 / 批次总额）
def validate_reimbursement_rules(
    data: dict,
    batch_ctx: dict,
    rules: dict,
) -> list[RuleFinding]:
    """按可配置规则校验单票的报销资格：抬头一致性、费用类型范围、单笔限额、事由说明、住宿标准。"""
    out: list[RuleFinding] = []
    entity = rules.get("reimbursing_entity", {})
    entity_name = batch_ctx.get("reimbursing_entity") or entity.get("buyer_name")
    entity_tax = batch_ctx.get("entity_tax_id") or entity.get("buyer_tax_id")
    buyer_name = data.get("buyer_name")
    if buyer_name and entity_name and buyer_name.strip() != entity_name.strip():
        out.append(_finding("R501", "reimbursement", "block", _rule_title(rules, "R501"), f"发票购买方为「{buyer_name}」，与报销主体「{entity_name}」不一致。",
                            field="buyer_name", expected=entity_name, actual=buyer_name, action="请更换为抬头正确的发票，或联系销售方换开。"))
    buyer_tax = str(data.get("buyer_tax_id") or "").upper()
    if buyer_tax and entity_tax and buyer_tax != str(entity_tax).upper():
        if len(buyer_tax) >= 17 and str(entity_tax).upper().startswith(buyer_tax):
            pass  # 仅缺少校验位，已在 R104 提示人工核对，不按抬头不一致处理
        else:
            out.append(_finding("R502", "reimbursement", "warn", _rule_title(rules, "R502"), f"购买方税号 {buyer_tax} 与报销主体税号 {entity_tax} 不一致。",
                                field="buyer_tax_id", expected=entity_tax, actual=buyer_tax, action="请核对税号或换开发票。"))

    expense = data.get("expense_type")
    allowed = rules.get("allowed_expense_types", [])
    total = to_decimal(data.get("total_amount"))
    if not expense or expense == "未分类":
        out.append(_finding("R505", "reimbursement", "review", _rule_title(rules, "R505"), "无法判断该发票的费用类型，需人工指定。",
                            field="expense_type", expected="、".join(allowed), actual=expense, action="请在复核时手工选择费用类型。"))
    elif expense not in allowed:
        out.append(_finding("R505", "reimbursement", "block", _rule_title(rules, "R505"), f"费用类型「{expense}」不在可报销范围内。",
                            field="expense_type", expected="、".join(allowed), actual=expense, action="请删除该发票，或改报其他费用类型。"))
    if expense in rules.get("expense_types_requiring_note", {}) and not (batch_ctx.get("note") or "").strip():
        out.append(_finding("R506", "reimbursement", "review", _rule_title(rules, "R506"), rules["expense_types_requiring_note"][expense],
                            field="note", expected="已填写事由说明", actual=None, action="请在批次信息中填写事由说明后重新预审。"))

    if total is not None and expense:
        if expense == "住宿费":
            std = rules.get("lodging_standard_by_category", {}).get(batch_ctx.get("applicant_category", ""), rules.get("single_invoice_limit", {}).get("住宿费"))
            units = tuple(rules.get("lodging_night_units") or ("天", "晚", "间夜"))
            nights = lodging_nights(data.get("items"), units)
            if nights is None:
                out.append(_finding("R507", "reimbursement", "review", _rule_title(rules, "R507"),
                                    "住宿费无法确定住宿晚数（明细单位需为「天 / 晚 / 间夜」且数量大于 0），不能按晚核验差旅标准。",
                                    field="items", expected="明细含住宿晚数", actual="未识别住宿晚数",
                                    action="请对照发票原件核对住宿起止天数与明细单位，补录或转人工复核。"))
            elif std:
                std_d = Decimal(str(std))
                per_night = total / nights
                if per_night > std_d:
                    out.append(_finding("R507", "reimbursement", "review", _rule_title(rules, "R507"),
                                        f"住宿费 {total} ÷ {nights:g} 晚 = 每晚 {per_night:.2f}，超出「{batch_ctx.get('applicant_category')}」标准 {std}/晚。",
                                        field="total_amount", expected=f"≤ {std}/晚", actual=f"{per_night:.2f}/晚",
                                        action="请提供超标说明，交财务人工复核。"))
        else:
            limits = rules.get("single_invoice_limit", {})
            limit = limits.get(expense, limits.get("default"))
            if limit and total > Decimal(str(limit)):
                out.append(_finding("R503", "reimbursement", "block", _rule_title(rules, "R503"), f"费用类型「{expense}」单笔限额 {limit}，本票金额 {total} 超出 {total - Decimal(str(limit))}。",
                                    field="total_amount", expected=f"≤ {limit}", actual=str(total), action="请拆分为多张发票，或按超限额审批流程处理。"))
    return out


def lodging_nights(items: list[dict] | None, units: tuple[str, ...] = ("天", "晚", "间夜")) -> Decimal | None:
    """住宿晚数：汇总明细中单位为「天 / 晚 / 间夜」的数量；没有有效晚数返回 None（交由 R507 转人工）。"""
    n = sum(
        (to_decimal(i.get("quantity")) or Decimal(0))
        for i in (items or [])
        if str(i.get("unit") or "").strip() in units
    )
    return n if n > 0 else None


def validate_batch_total(invoices: list[dict], rules: dict) -> list[RuleFinding]:
    """整批次总额校验：按本批次全部已识别发票（parse_status=parsed）的价税合计加总，包含同时命中其他异常的发票；
    未识别/不支持的票据没有金额，不参与加总。"""
    limit = to_decimal(rules.get("batch_total_limit"))
    if limit is None:
        return []
    total = sum((to_decimal(i.get("total_amount")) or Decimal(0)) for i in invoices)
    if total > limit:
        return [_finding("R504", "reimbursement", "block", _rule_title(rules, "R504"), f"本批次已识别发票价税合计共 {total}，超过批次限额 {limit}（按本批次全部已识别发票加总，包含其他异常发票）。",
                         field="batch_total", expected=f"≤ {limit}", actual=str(total), action="请拆分为多个批次提交，或按超限额审批流程处理。")]
    return []


def detect_split_invoices(invoices: list[dict], rules: dict) -> dict[int, list[RuleFinding]]:
    """拆票检测 R508：按规范化销售方 + 费用类型分组，同一组内 3 天窗口的多张发票合计超过单笔限额时提示人工复核。

    invoices 元素为 invoice_to_data 的 dict（需带 invoice_id）；返回 {invoice_id: [RuleFinding]}。
    """
    cfg = rules.get("split_invoice") or {}
    window = int(cfg.get("window_days", 3))
    limits = rules.get("single_invoice_limit", {})
    groups: dict[tuple[str, str], list[dict]] = {}
    for inv in invoices:
        seller = normalize_seller(inv.get("seller_name"), rules)
        expense = str(inv.get("expense_type") or "").strip()
        if not seller or not expense:
            continue
        groups.setdefault((seller, expense), []).append(inv)
    out: dict[int, list[RuleFinding]] = {}
    for (seller, expense), group in groups.items():
        limit = to_decimal(limits.get(expense, limits.get("default")))
        if limit is None:
            continue
        for inv in group:
            inv_id = inv.get("invoice_id")
            d = _to_date(inv.get("invoice_date"))
            if inv_id is None or d is None:
                continue
            near: list[tuple[dict, Decimal]] = []
            for other in group:
                od = _to_date(other.get("invoice_date"))
                if od is None or abs((od - d).days) > window:
                    continue
                amt = to_decimal(other.get("total_amount"))
                if amt is not None:
                    near.append((other, amt))
            if len(near) < 2:
                continue
            s = sum((a for _, a in near), Decimal(0))
            if s <= limit:
                continue
            out.setdefault(inv_id, []).append(
                _finding(
                    "R508", "reimbursement", "review", _rule_title(rules, "R508"),
                    f"销售方「{inv.get('seller_name') or seller}」在 {window} 天内「{expense}」发票共 {len(near)} 张，"
                    f"合计 {s:.2f}，超过单笔限额 {limit}，疑似拆分开票规避限额。",
                    field="total_amount", expected=f"≤ {limit}", actual=f"{s:.2f}",
                    action="请核对是否为同一事项拆分开票；确属多次发生的，请补充说明并交人工复核。",
                )
            )
    return out


FIELD_LABELS = {
    "invoice_number": "发票号码",
    "invoice_date": "开票日期",
    "buyer_name": "购买方名称",
    "buyer_tax_id": "购买方纳税人识别号",
    "seller_name": "销售方名称",
    "seller_tax_id": "销售方纳税人识别号",
    "total_amount": "价税合计",
    "amount_excluding_tax": "金额",
    "tax_amount": "税额",
    "items": "费用明细",
    "invoice_type": "发票类型",
}


# --------------------------------------------------------------------------- 查重
_SUFFIX_RE = re.compile(r"(有限责任公司|股份有限公司|有限公司|分公司|公司|集团)$")
# 只保留通用地区前缀；针对具体商户（如“中国石化销售股份有限公司广东”）的企业前缀放在 rules.json 的
# seller_normalize.strip_prefixes 中配置，避免把样例专用写法写死在查重代码里
_REGION_PREFIX = ("广东省", "广州市", "深圳市", "广东", "广州", "深圳")


def seller_prefixes(rules: dict | None = None) -> tuple[str, ...]:
    cfg = rules if rules is not None else load_rules()
    extra = (cfg.get("seller_normalize") or {}).get("strip_prefixes") or []
    return tuple(str(p) for p in extra if p) + _REGION_PREFIX


def normalize_seller(name: str | None, rules: dict | None = None) -> str:
    s = re.sub(r"\s+", "", name or "")
    s = re.sub(r"[（(].*?[）)]", "", s)
    for _ in range(2):
        s = _SUFFIX_RE.sub("", s)
    for p in seller_prefixes(rules):
        if s.startswith(p):
            s = s[len(p):]
            break
    return s


def check_duplicates(invoices: list[dict], history: list[dict] | None = None, rules: dict | None = None) -> dict[int, list[RuleFinding]]:
    """精确匹配（发票号码 + 开票日期 + 金额）与模糊匹配（规范化销售方 + 金额 + 日期近似）。

    invoices / history 的元素：invoice_id, invoice_number, invoice_date, total_amount, seller_name, file_sha256。
    返回 {invoice_id: [RuleFinding]}。
    """
    rules = rules or {}
    cfg = rules.get("duplicate", {})
    sim_thr = float(cfg.get("fuzzy_seller_similarity", 0.85))
    window = int(cfg.get("fuzzy_date_window_days", 3))
    history = list(history or [])
    for inv in invoices:
        inv.setdefault("invoice_id", id(inv))
    pool = list(invoices) + history
    result: dict[int, list[RuleFinding]] = {}

    # 文件名哈希查重 R601（只对本批次内的发票报告）
    seen_file: dict[str, dict] = {}
    for inv in pool:
        sha = inv.get("file_sha256")
        if not sha:
            continue
        if sha in seen_file:
            other = seen_file[sha]
            if _in_batch(inv, invoices) and other is not inv:
                result.setdefault(inv["invoice_id"], []).append(
                    _finding("R601", "duplicate", "block", _rule_title(rules, "R601"),
                             f"文件「{inv.get('file_name', '')}」与{_describe(other, invoices)}上传的文件内容完全相同。",
                             field="file_sha256", expected="文件内容唯一", actual=sha[:12] + "…",
                             action="请删除重复上传的文件。"))
        else:
            seen_file[sha] = inv

    # 预先建立索引，把 O(n²) 的两两比对降为“同号 / 同金额候选集”内比对：
    #   R301 只需看发票号码相同的候选；R302 只需看金额相同的候选；销售方规范化结果只算一次。
    by_number: dict[str, list[dict]] = {}
    by_amount: dict[str, list[dict]] = {}
    norm_seller: dict[int, str] = {}
    for other in pool:
        num = other.get("invoice_number")
        if num:
            by_number.setdefault(str(num), []).append(other)
        amt = to_decimal(other.get("total_amount"))
        if amt is not None:
            by_amount.setdefault(f"{amt:.2f}", []).append(other)
        norm_seller[id(other)] = normalize_seller(other.get("seller_name"), rules)

    for inv in invoices:
        if not _in_batch(inv, invoices):
            continue
        finds = result.setdefault(inv["invoice_id"], [])
        number, d, total = inv.get("invoice_number"), inv.get("invoice_date"), to_decimal(inv.get("total_amount"))
        sha = inv.get("file_sha256")

        # R301 确定重复：发票号码相同，再区分“日期/金额一致”与“日期或金额不一致”
        if number:
            for other in by_number.get(str(number), []):
                if other is inv:
                    continue
                same_file = bool(sha) and other.get("file_sha256") == sha
                if same_file:
                    continue  # 同一文件已由 R601 报告，不重复按 R301 计
                if other.get("invoice_date") != d or to_decimal(other.get("total_amount")) != total:
                    finds.append(_finding("R301", "duplicate", "block", _rule_title(rules, "R301"),
                                          f"发票号码 {number} 与{_describe(other, invoices)}的发票相同，但日期或金额不一致（本票 {d} / {total}）。",
                                          field="invoice_number", expected="发票号码唯一", actual=number,
                                          action="请核对是否为同一张发票的不同版本，或是否存在伪造。"))
                else:
                    finds.append(_finding("R301", "duplicate", "block", _rule_title(rules, "R301"),
                                          f"发票号码 {number}、开票日期 {d}、金额 {total} 与{_describe(other, invoices)}的发票完全一致。",
                                          field="invoice_number", expected="发票号码 + 日期 + 金额唯一", actual=f"{number} / {d} / {total}",
                                          action="确定重复：请从本次报销中移除该发票。"))

        # R302 疑似重复：号码不同（或缺失）、金额相同、日期相近、规范化销售方相似度达标
        if total is not None:
            amt_key = f"{total:.2f}"
            my_seller = norm_seller[id(inv)]
            for other in by_amount.get(amt_key, []):
                if other is inv:
                    continue
                if number and other.get("invoice_number") == number:
                    continue
                if sha and other.get("file_sha256") == sha:
                    continue
                if not _date_close(d, other.get("invoice_date"), window):
                    continue
                if SequenceMatcher(None, my_seller, norm_seller[id(other)]).ratio() < sim_thr:
                    continue
                finds.append(_finding("R302", "duplicate", "review", _rule_title(rules, "R302"),
                                      f"本票与{_describe(other, invoices)}的一张发票销售方相近、金额相同（{total}）、开票日期相差不超过 {window} 天，但发票号码不同。",
                                      field="seller_name", expected="无相近发票", actual=f"{inv.get('seller_name')} / {total} / {d}",
                                      action="疑似重复：请人工核对两张发票原件，确认是否为重复开票或补打票。"))
    return result


def _in_batch(inv: dict, invoices: list[dict]) -> bool:
    return any(inv is x for x in invoices)


def _describe(other: dict, invoices: list[dict]) -> str:
    if _in_batch(other, invoices):
        return "本次报销中另一张发票"
    return "历史报销记录"


def _date_close(a: str | None, b: str | None, window: int) -> bool:
    da, db = _to_date(a), _to_date(b)
    if da is None or db is None:
        return False
    return abs((da - db).days) <= window


def _to_date(v) -> date | None:
    if not v:
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None
