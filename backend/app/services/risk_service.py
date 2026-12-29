"""风险评分与异常说明生成。

评分完全由规则命中情况决定（可解释、可复现）；异常说明先由确定性模板生成（锚定发票、规则编号、
字段、当前值 / 期望值与处理建议），配置模型后只做“改写为自然语言”，并且改写结果必须通过锚点校验，
缺少发票标识、规则编号或关键数值时自动退回模板，保证说明始终可追溯、不泛泛而谈。
"""
from __future__ import annotations

from app.core.llm import LLMClient, LLMError, get_llm
from app.models.schemas import RuleFinding
from app.services.rule_engine import FIELD_LABELS

CATEGORY_WEIGHT = {
    "field": 20,
    "amount": 30,
    "duplicate": 35,
    "date": 20,
    "reimbursement": 20,
}
BUYER_RULES = {"R501", "R502"}
CONFIDENCE_RULES = {"R102"}
LIMIT_RULES = {"R503", "R504", "R507", "R508"}


def weight_key(finding: RuleFinding) -> str:
    if finding.rule_code in BUYER_RULES:
        return "buyer_mismatch"
    if finding.rule_code in CONFIDENCE_RULES:
        return "low_confidence"
    if finding.rule_code in LIMIT_RULES:
        return "limit_exceeded"
    return {
        "field": "missing_key_field",
        "amount": "amount_inconsistent",
        "duplicate": "duplicate",
        "date": "date_invalid",
        "reimbursement": "reimbursement_violation",
    }.get(finding.category, "reimbursement_violation")


def assess(findings: list[RuleFinding], weights: dict[str, int] | None = None) -> tuple[int, str, bool]:
    """返回 (风险分 0-100, 风险等级 low|medium|high, 是否需人工复核)。"""
    weights = weights or {}
    blocked = any(f.severity == "block" for f in findings)
    score = 0
    for f in findings:
        base = weights.get(weight_key(f), CATEGORY_WEIGHT.get(f.category, 15))
        if f.severity == "block":
            score += base
        elif f.severity in ("review", "warn"):
            score += base * 0.6
    score = int(min(100, round(score)))
    level = "high" if blocked else ("medium" if score >= 40 else "low")
    needs_review = any(f.needs_review or f.severity == "block" for f in findings)
    return score, level, needs_review


def _clean_part(value) -> str:
    return str(value).strip().rstrip("。；;，, ")


def explain(finding: RuleFinding, invoice_label: str) -> str:
    """模板化异常说明：发票 + 规则编号 + 标题 + 字段 + 当前值/期望值 + 判定依据 + 建议。

    每个片段先去掉句末标点再用全角分号拼接，避免出现「。；」「。。」这类拼接标点。
    """
    subject = "本批次（整批次）" if invoice_label in ("整批次", "批次") else f"发票「{invoice_label}」"
    parts = [f"{subject}未通过规则 {finding.rule_code}「{_clean_part(finding.title)}」"]
    if finding.field:
        extra = {"expense_type": "费用类型", "file_sha256": "文件内容", "batch_total": "批次总额", "note": "事由说明"}
        label = FIELD_LABELS.get(finding.field) or extra.get(finding.field, finding.field)
        parts.append(f"涉及字段「{label}」")
    if finding.expected is not None:
        parts.append(f"期望值：{_clean_part(finding.expected)}")
    if finding.actual is not None:
        parts.append(f"当前值：{_clean_part(finding.actual)}")
    parts.append(f"判定依据：{_clean_part(finding.description)}")
    if finding.suggested_action:
        parts.append(f"处理建议：{_clean_part(finding.suggested_action)}")
    return "；".join(p for p in parts if p) + "。"


def _compact(text: str) -> str:
    """锚点比对时忽略空白差异（如“置信度 ≥ 0.80”与“置信度≥0.80”视为一致），其余字符必须逐字保留。"""
    return "".join(str(text or "").split())


def missing_anchors(finding: RuleFinding, invoice_label: str, text: str) -> list[str]:
    """返回模型改写结果中缺失的锚点（空列表表示通过）。锚点：发票标识、规则编号、存在时的期望值/当前值。"""
    if not text or not text.strip():
        return ["说明正文"]
    hay = _compact(text)
    missing: list[str] = []
    for token in (invoice_label, finding.rule_code, finding.expected, finding.actual):
        if token is None or str(token) == "":
            continue
        if _compact(token) not in hay and str(token) not in missing:
            missing.append(str(token))
    return missing


def anchors_present(finding: RuleFinding, invoice_label: str, text: str) -> bool:
    """校验模型改写后的说明是否仍锚定关键事实：发票标识、规则编号、存在时的期望值 / 当前值。"""
    return not missing_anchors(finding, invoice_label, text)


REWRITE_SYSTEM = (
    "你是报销预审异常说明的润色助手。请把给定的模板说明改写为 2-3 句通顺、客观、简洁的中文工作说明。"
    "硬性要求：不得新增、删减或改变任何事实；以下内容必须逐字原样保留，一个字符也不能改："
    "① 发票标识（引号内的发票号码、文件名或“整批次”）；② 规则编号（如 R104）；"
    "③ 所有数字、金额、日期、字段名与期望值/当前值；④ 处理建议的含义与关键动作。"
    "只输出改写后的说明正文，不要输出标题、解释或其它内容。"
)


def explain_with_llm(llm: LLMClient | None, finding: RuleFinding, invoice_label: str) -> tuple[str, str]:
    """有模型时生成自然语言版本，返回 (说明, 来源 template|llm)。

    流程：模板 → 模型改写 → 锚点校验；若缺少锚点，带着缺失清单让模型修正一次后再校验，
    仍不通过则自动退回模板（模型输出永远不能替代事实模板）。
    """
    template = explain(finding, invoice_label)
    llm = llm or get_llm()
    if not llm.configured:
        return template, "template"
    # 说明改写属于短文本但部分模型（如 deepseek-flash 推理模式）会先消耗推理 token，预算过小会只返回空正文
    max_tokens = 1600
    try:
        text = llm.chat_text(
            [
                {"role": "system", "content": REWRITE_SYSTEM},
                {"role": "user", "content": f"发票标识：{invoice_label}\n模板说明：{template}"},
            ],
            temperature=0.2,
            max_tokens=max_tokens,
        )
        missing = missing_anchors(finding, invoice_label, text)
        if missing:
            # 一次修正机会：明确列出缺失的锚点，能显著提高改写通过率；仍失败则回退模板
            repair = llm.chat_text(
                [
                    {"role": "system", "content": REWRITE_SYSTEM},
                    {"role": "user", "content": f"发票标识：{invoice_label}\n模板说明：{template}"},
                    {"role": "assistant", "content": text or ""},
                    {
                        "role": "user",
                        "content": "上一版遗漏了必须逐字保留的内容：" + "、".join(missing) + "。请修正后只输出完整的改写说明。",
                    },
                ],
                temperature=0.1,
                max_tokens=max_tokens,
            )
            if missing_anchors(finding, invoice_label, repair):
                return template, "template"
            text = repair
    except LLMError:
        return template, "template"
    return (text or template), "llm"
