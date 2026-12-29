"""审核 Agent：规划 -> 工具调用 -> 结果落库 -> 生成结论。每次工具调用都写入 agent_tool_calls。

规划器两种：
- deterministic：固定编排（识别 -> 查重 -> 字段/金额/日期校验 -> 报销规则校验 -> 异常说明 -> 出报告），无需模型即可运行；
- llm：模型通过 function calling 自主决定调用顺序与参数，超步数或调用失败时自动回退到确定性流程。

7 个工具：在题目核心 6 步之外，提供 `retry_low_confidence` 低置信度重试工具
（仅允许提高 300 dpi 重新渲染、换备用读图模型、转人工三种策略；每张最多重试一次，结果不一致即转人工，
理由写入执行记录）。该工具由代码在首次校验前强制触发（不由模型决定，也不出现在开放给模型的工具列表里）：
识别出低置信度字段的已解析发票各自动重试一次，已确认、已退回或带人工结论的发票跳过；确定性流程有低置信度票时为 9 步。
重试不整份覆盖，只确认低置信度字段。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.llm import LLMClient, get_llm
from app.models.orm import AgentRun, AgentToolCall, AuditRecord, ReimbursementBatch
from app.services import audit_service as svc
from app.services.rule_engine import (
    detect_split_invoices,
    load_rules,
    validate_batch_total,
    validate_invoice,
    validate_period,
    validate_reimbursement_rules,
)


class ToolContext:
    def __init__(self, db: Session, batch: ReimbursementBatch, record: AuditRecord):
        self.db, self.batch, self.record = db, batch, record
        self.duplicates: dict[int, list] = {}
        self.findings: dict[int, list] = {}
        self.explanations: dict[tuple[int, int], tuple[str, str]] = {}
        self.flags: set[str] = set()
        self.retried_ids: set[int] = set()  # 已执行过低置信度重试的发票（每张最多重试一次）
        self._step = 0

    def next_step(self) -> int:
        self._step += 1
        return self._step

    def summary_state(self) -> dict:
        return {
            "extracted": "extract_invoice" in self.flags,
            "duplicates_checked": "check_duplicate" in self.flags,
            "invoices_validated": "validate_invoice" in self.flags,
            "reimbursement_validated": "validate_reimbursement" in self.flags,
            "explanations_generated": "explain_findings" in self.flags,
            "report_generated": "generate_report" in self.flags,
        }


# --------------------------------------------------------------------------- 工具
def _t_extract(ctx: ToolContext, args: dict) -> dict:
    r = svc.extract_batch(ctx.db, ctx.batch)
    ctx.flags.add("extract_invoice")
    return r


def _t_duplicate(ctx: ToolContext, args: dict) -> dict:
    ctx.duplicates = svc.duplicate_check(ctx.db, ctx.batch)
    ctx.flags.add("check_duplicate")
    confirmed = sum(1 for fs in ctx.duplicates.values() for f in fs if f.rule_code in ("R301", "R601"))
    suspected = sum(1 for fs in ctx.duplicates.values() for f in fs if f.rule_code == "R302")
    return {"invoices_checked": len(ctx.batch.invoices), "confirmed": confirmed, "suspected": suspected}


def _t_validate_invoices(ctx: ToolContext, args: dict) -> dict:
    if "extract_invoice" not in ctx.flags:
        _t_extract(ctx, {})
    if "check_duplicate" not in ctx.flags:
        _t_duplicate(ctx, {})
    rules = load_rules()
    today = svc.audit_date(ctx.batch)
    from app.services import extractor

    n = 0
    ctx.findings.pop(-1, None)
    for inv in ctx.batch.invoices:
        if inv.parse_status != "parsed":
            continue
        data = extractor.invoice_to_data(inv)
        fs = validate_invoice(data, rules, today=today)
        fs += validate_period(data, rules, ctx.batch.period_start, ctx.batch.period_end)
        ctx.findings[inv.id] = [*fs, *ctx.duplicates.get(inv.id, [])]
        n += 1
    ctx.flags.add("validate_invoice")
    return {"validated": n, "findings": sum(len(v) for v in ctx.findings.values())}


def _t_validate_reimbursement(ctx: ToolContext, args: dict) -> dict:
    if "validate_invoice" not in ctx.flags:
        _t_validate_invoices(ctx, {})
    rules = load_rules()
    bctx = svc.batch_ctx(ctx.batch)
    from app.services import extractor

    before = sum(len(v) for v in ctx.findings.values())
    parsed = [i for i in ctx.batch.invoices if i.parse_status == "parsed"]
    datas = {i.id: extractor.invoice_to_data(i) for i in parsed}
    for inv in parsed:
        ctx.findings.setdefault(inv.id, []).extend(validate_reimbursement_rules(datas[inv.id], bctx, rules))
    for inv_id, fs in detect_split_invoices([{**datas[i.id], "invoice_id": i.id} for i in parsed], rules).items():
        ctx.findings.setdefault(inv_id, []).extend(fs)
    batch_findings = validate_batch_total([datas[i.id] for i in parsed], rules)
    if batch_findings:
        ctx.findings.setdefault(svc.BATCH_FINDING_KEY, []).extend(batch_findings)
    ctx.flags.add("validate_reimbursement")
    return {"invoices": len(parsed), "findings": sum(len(v) for v in ctx.findings.values()) - before}


def _t_explain_findings(ctx: ToolContext, args: dict) -> dict:
    if "validate_reimbursement" not in ctx.flags:
        _t_validate_reimbursement(ctx, {})
    ctx.explanations = svc.build_explanations(ctx.findings, ctx.db)
    ctx.flags.add("explain_findings")
    llm_count = sum(1 for _, src in ctx.explanations.values() if src == "llm")
    return {"explanations": len(ctx.explanations), "template": len(ctx.explanations) - llm_count, "llm": llm_count}


def _t_report(ctx: ToolContext, args: dict) -> dict:
    if "explain_findings" not in ctx.flags:
        _t_explain_findings(ctx, {})
    summary = svc.finalize(ctx.db, ctx.record, ctx.findings, ctx.explanations)
    ctx.flags.add("generate_report")
    return {k: summary[k] for k in ("total", "passed", "needs_review", "flagged", "parse_failed", "total_amount", "passed_amount")} | {"conclusion": ctx.record.conclusion}


RETRY_STRATEGIES = ("rerender_300dpi", "switch_vision_model", "manual")


def _t_retry_low_confidence(ctx: ToolContext, args: dict) -> dict:
    """低置信度重试：仅允许提高 300dpi 重新渲染 / 换备用模型读图 / 转人工；每张最多重试一次。

    重试结果与当前已存字段不一致（或重试自身两路不一致、执行失败）时一律转人工，不覆盖现有字段；
    处理理由写在返回值里，由 Agent 执行轨迹的 output_summary 落库。
    """
    strategy = args.get("strategy") or "auto"
    if strategy not in (*RETRY_STRATEGIES, "auto"):
        raise ValueError(f"不支持的重试策略 {strategy}；仅允许 {' / '.join(RETRY_STRATEGIES)}")
    raw_id = args.get("invoice_id")
    try:
        inv_id = int(raw_id)
    except (TypeError, ValueError):
        raise ValueError(f"retry_low_confidence 需要有效的 invoice_id，收到: {raw_id!r}") from None
    inv = next((i for i in ctx.batch.invoices if i.id == inv_id), None)
    if inv is None:
        raise ValueError(f"发票不属于当前批次: {inv_id}")
    if inv.id in ctx.retried_ids:
        return {"invoice_id": inv.id, "retried": False, "status": "skipped", "strategy": strategy,
                "reason": "该发票已重试过一次（每张最多重试一次），不再重复处理"}

    from app.services import dual_check, extractor, invoice_parser as P, llm_extractor

    settings = get_settings()
    llm = get_llm()
    if strategy == "auto":
        strategy = "rerender_300dpi" if inv.file_type == "pdf" else ("switch_vision_model" if settings.llm_vision_fallback_model.strip() else "manual")
    ctx.retried_ids.add(inv.id)

    def manual(reason: str, **extra) -> dict:
        return {"invoice_id": inv.id, "retried": False, "status": "manual", "strategy": strategy, "reason": reason, **extra}

    if strategy == "manual":
        return manual("转人工：保留当前识别字段不自动覆盖，请对照发票原件人工复核")
    data: dict | None = None
    if strategy == "rerender_300dpi":
        if inv.file_type != "pdf":
            return manual("图片文件无法提高到 300 dpi 重新渲染，已转人工复核")
        try:
            png = P.render_pdf_page_png(inv.stored_path, dpi=300)
            r = extractor.extract_image(png, "image/png", llm=llm)
            if not r.get("ok"):
                return manual(f"300 dpi 重新识别失败（{r.get('error') or '未知原因'}），已转人工复核")
            data = r["data"]
        except Exception as exc:  # noqa: BLE001 - 重试失败一律转人工，不中断预审
            return manual(f"300 dpi 重新渲染/识别异常（{type(exc).__name__}: {exc}），已转人工复核")
    else:  # switch_vision_model
        alt = settings.llm_vision_fallback_model.strip()
        if not alt:
            return manual("未配置备用读图模型（LLM_VISION_FALLBACK_MODEL），已转人工复核")
        if not llm.configured:
            return manual("未配置大模型（LLM_API_KEY / LLM_MODEL），无法换模型读图，已转人工复核")
        try:
            if inv.file_type == "pdf":
                img, mime = P.render_pdf_page_png(inv.stored_path, dpi=150), "image/png"
            else:
                img = Path(inv.stored_path).read_bytes()
                mime = extractor.IMAGE_MIMES.get(Path(inv.stored_path).suffix.lower(), "image/png")
            ocr_data = None
            try:
                ro = P.parse_ocr_image(img)
                if ro.get("ok"):
                    ocr_data = ro["data"]
            except Exception:  # noqa: BLE001 - OCR 单路失败时退化为仅备用模型读图
                ocr_data = None
            llm_data = llm_extractor.extract_from_image(llm, img, mime, model=alt)
            data = dual_check.merge(ocr_data, llm_data)
        except Exception as exc:  # noqa: BLE001
            return manual(f"换模型读图（{alt}）失败（{type(exc).__name__}: {exc}），已转人工复核")
    if not data:
        return manual("重试未返回有效识别结果，已转人工复核")
    diffs: list[str] = []
    for f in (*extractor.TEXT_FIELDS, *extractor.AMOUNT_FIELDS):
        old_v = dual_check.normalize_field(f, getattr(inv, f))
        new_v = dual_check.normalize_field(f, data.get(f))
        if new_v is not None and old_v != new_v:
            diffs.append(f)
    mismatched = sorted((data.get("dual_check") or {}).get("mismatched", {}).keys())
    if diffs or mismatched:
        fields = sorted(set(diffs) | set(mismatched))
        return manual(f"重试结果与当前识别不一致（{'、'.join(fields)}），已转人工复核，不覆盖现有字段",
                      consistent=False, diff_fields=fields)
    # 只确认重试结果一致的“低置信度字段”，不整份覆盖：重试没读出来的字段、明细、费用类型和人工结论保持原值
    threshold = settings.confidence_threshold
    new_conf = data.get("field_confidence") or {}
    ok = []
    ctx.db.refresh(inv, ["fields"])
    for row in inv.fields:
        f = row.field_name
        if f not in inv.low_confidence_fields:
            continue
        new_v = dual_check.normalize_field(f, data.get(f))
        if (new_v is not None and new_v == dual_check.normalize_field(f, getattr(inv, f))
                and new_conf.get(f, 0) >= threshold):
            row.confidence, row.needs_review = new_conf[f], False
            ok.append(f)
    inv.low_confidence_fields = [f for f in inv.low_confidence_fields if f not in ok]
    ctx.db.commit()
    status = "manual" if inv.low_confidence_fields else "retried"
    return {"invoice_id": inv.id, "retried": True, "status": status, "strategy": strategy,
            "consistent": True, "reason": f"重试确认了 {len(ok)} 个字段，剩余 {len(inv.low_confidence_fields)} 个待复核"}


TOOLS: dict[str, dict[str, Any]] = {
    "extract_invoice": {
        # 不向模型开放 method=llm：规则解析在带文字层的发票上已逐字段校验，模型整体替换会降低准确率
        "description": "识别批次内全部发票文件，抽取结构化字段并计算逐字段置信度，低置信度字段标记待复核。必须最先调用。",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "handler": _t_extract,
    },
    "check_duplicate": {
        "description": "在本次报销批次内及历史报销记录中查重：文件哈希 R601、发票号码+日期+金额精确匹配 R301、销售方近似+金额+日期模糊匹配 R302，输出确定重复与疑似重复。",
        "parameters": {"type": "object", "properties": {"batch_id": {"type": "integer"}}, "required": []},
        "handler": _t_duplicate,
    },
    "validate_invoice": {
        "description": "校验抽取结果：关键字段完整性、低置信度、号码格式、税号校验位、金额+税额=价税合计、明细合计与总金额一致、大小写金额一致、开票日期合法性。",
        "parameters": {"type": "object", "properties": {"batch_id": {"type": "integer"}}, "required": []},
        "handler": _t_validate_invoices,
    },
    "validate_reimbursement": {
        "description": "按可配置规则校验报销资格：购买方抬头与税号一致、费用类型可报销、单笔与费用类型限额、住宿费人员类别标准、事由说明、批次总额。",
        "parameters": {"type": "object", "properties": {"batch_id": {"type": "integer"}}, "required": []},
        "handler": _t_validate_reimbursement,
    },
    "explain_findings": {
        "description": "为每条规则命中生成异常说明：必须锚定具体发票标识、规则编号、字段、当前值与期望值、处理建议；可选模型润色并通过锚点校验。",
        "parameters": {"type": "object", "properties": {"batch_id": {"type": "integer"}}, "required": []},
        "handler": _t_explain_findings,
    },
    "retry_low_confidence": {
        "description": "对低置信度发票执行至多一次重试：仅允许三种策略——rerender_300dpi（PDF 提高到 300 dpi 重新渲染后双路识别）、switch_vision_model（用备用读图模型 LLM_VISION_FALLBACK_MODEL 重新读图并与 OCR 交叉核对）、manual（转人工）。重试结果与现有字段不一致时自动转人工且不覆盖现有值；每张发票最多重试一次，理由写入执行记录。",
        "parameters": {
            "type": "object",
            "properties": {
                "invoice_id": {"type": "integer", "description": "需要重试的发票 id"},
                "strategy": {"type": "string", "enum": ["rerender_300dpi", "switch_vision_model", "manual"], "description": "仅允许三种策略；省略时按文件类型与配置自动选择"},
            },
            "required": ["invoice_id"],
        },
        "handler": _t_retry_low_confidence,
    },
    "generate_report": {
        "description": "汇总校验结果与异常说明，计算风险等级并落库审核发现，更新发票状态与预审结论，准备汇总表与异常清单导出。必须最后调用。",
        "parameters": {"type": "object", "properties": {"batch_id": {"type": "integer"}}, "required": []},
        "handler": _t_report,
    },
}

DETERMINISTIC_PLAN = [
    ("extract_invoice", {}),
    ("check_duplicate", {}),
    ("validate_invoice", {}),
    ("validate_reimbursement", {}),
    ("explain_findings", {}),
    ("generate_report", {}),
]

PLANNER_SYSTEM = (
    "你是报销材料预审 Agent。你可以调用工具完成一个报销批次的预审：识别发票、查重、校验发票格式与金额、"
    "校验报销规则、生成异常说明、生成报告。请根据当前进度决定下一步调用哪个工具；识别必须在最前，"
    "生成报告必须在最后；异常说明必须在生成报告之前调用。"
    "所有校验完成后调用 generate_report 并结束，不要输出与工具调用无关的内容。"
)


def _short(obj: Any, limit: int = 400) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        s = str(obj)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _call_tool(db: Session, run: AgentRun, ctx: ToolContext, step: int, name: str, args: dict) -> dict:
    tool = TOOLS[name]
    started = time.perf_counter()
    status, error, output = "success", None, None
    try:
        output = tool["handler"](ctx, args or {})
    except Exception as exc:  # noqa: BLE001 - 工具失败记录在轨迹里，由规划器决定是否重试
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        call = AgentToolCall(run_id=run.id, step_no=step, tool_name=name, input_summary=_short(args),
                             output_summary=_short(output) if output is not None else "", status=status, error=error,
                             duration_ms=int((time.perf_counter() - started) * 1000))
        db.add(call)
        run.tool_calls.append(call)
        db.commit()
    return output


def _run_step(db: Session, run: AgentRun, ctx: ToolContext, name: str, args: dict) -> dict:
    """执行一步工具；首次进入校验类步骤前，由代码强制对低置信度发票各自动重试一次。

    重试必须发生在校验之前，否则已生成的校验结果不会重算；只触发一次（auto_retry 标记）。
    已确认、已退回或带人工结论的发票不再自动重试。
    """
    if name not in ("extract_invoice", "check_duplicate") and "auto_retry" not in ctx.flags:
        ctx.flags.add("auto_retry")
        if "extract_invoice" not in ctx.flags:
            _call_tool(db, run, ctx, ctx.next_step(), "extract_invoice", {})
        for inv in ctx.batch.invoices:
            if (inv.parse_status == "parsed" and inv.low_confidence_fields
                    and not inv.manual_decision
                    and inv.review_status not in ("confirmed", "rejected")):
                _call_tool(db, run, ctx, ctx.next_step(), "retry_low_confidence", {"invoice_id": inv.id})
    return _call_tool(db, run, ctx, ctx.next_step(), name, args)


def run_audit(db: Session, batch_id: int, *, task_text: str = "", planner: str | None = None) -> tuple[AuditRecord, AgentRun]:
    settings = get_settings()
    batch = db.get(ReimbursementBatch, batch_id)
    if batch is None:
        raise ValueError(f"批次不存在: {batch_id}")
    if not batch.invoices:
        raise ValueError("批次内还没有发票文件，请先上传发票后再发起预审")
    mode = planner or settings.agent_planner
    llm = get_llm()
    if mode == "auto":
        mode = "llm" if llm.configured else "deterministic"
    if mode == "llm" and not llm.configured:
        mode = "deterministic"

    prev_status = batch.status
    record = AuditRecord(batch_id=batch_id, status="running")
    db.add(record)
    db.flush()
    run = AgentRun(audit_record_id=record.id, batch_id=batch_id, planner=mode, task_text=task_text or f"对报销批次「{batch.name}」执行预审", status="running")
    db.add(run)
    db.commit()
    ctx = ToolContext(db, batch, record)
    batch.status = "reviewing"
    planner_note = ""
    try:
        if mode == "llm":
            try:
                planner_note = _plan_with_llm(
                    db, run, ctx, llm, settings.agent_max_steps, settings.agent_max_tool_calls
                )
            except Exception as exc:  # noqa: BLE001 - 模型规划异常（网络/输出格式）不拖垮预审，回退确定性流程
                planner_note = f"模型规划异常，已回退确定性流程：{type(exc).__name__}: {exc}"
            # 模型遗漏的步骤（或规划失败时全部剩余步骤）由系统按确定性顺序补跑，保证流程完整
            for name, args in DETERMINISTIC_PLAN:
                if name not in ctx.flags:
                    _run_step(db, run, ctx, name, args)
        else:
            for name, args in DETERMINISTIC_PLAN:
                _run_step(db, run, ctx, name, args)
        run.status = "success"
        run.summary = f"完成 {len(run.tool_calls)} 次工具调用，结论 {record.conclusion}" + (f"；{planner_note}" if planner_note else "")
    except Exception as exc:  # noqa: BLE001
        record.status, record.conclusion = "failed", "FAILED"
        record.summary_json = {"error": str(exc), **ctx.summary_state()}
        run.status, run.summary = "failed", f"执行失败: {exc}"
        batch.status = prev_status if prev_status != "reviewing" else "created"
    record.finished_at = run.finished_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    db.commit()
    return record, run


def _plan_with_llm(db: Session, run: AgentRun, ctx: ToolContext, llm: LLMClient, max_steps: int, max_tool_calls: int = 12) -> str:
    """让模型决定工具调用顺序；返回写入运行摘要的说明（重复调用忽略 / 达到调用上限）。

    - 同名工具在同一批次内已执行过（含依赖自动前置执行的工具）时直接复用结果或返回已完成，
      不重复执行、不重复记步，避免模型偶发重复调用造成无效轨迹与额外耗时；
    - 实际执行/尝试的工具调用总数受 max_tool_calls 限制，超出后由 run_audit 按确定性顺序补跑剩余步骤。
    """
    messages: list[dict] = [
        {"role": "system", "content": PLANNER_SYSTEM},
        {"role": "user", "content": f"请对报销批次 id={ctx.batch.id}（{ctx.batch.name}，{len(ctx.batch.invoices)} 张发票）执行预审。"},
    ]
    model_tools = {n: t for n, t in TOOLS.items() if n != "retry_low_confidence"}
    tools = [{"type": "function", "function": {"name": n, "description": t["description"], "parameters": t["parameters"]}} for n, t in model_tools.items()]
    outputs: dict[str, Any] = {}
    used = duplicate_calls = 0
    capped = False
    for _ in range(max_steps):
        resp = llm.chat(messages, tools=tools, temperature=0.0)
        msg = resp.choices[0].message
        calls = getattr(msg, "tool_calls", None) or []
        if not calls:
            break
        messages.append({"role": "assistant", "content": msg.content or "", "tool_calls": [c.model_dump() for c in calls]})
        for call in calls:
            name = call.function.name
            if used >= max_tool_calls:
                capped = True
                messages.append({"role": "tool", "tool_call_id": call.id, "content": "已达到工具调用次数上限，未执行；系统将按确定性顺序补跑剩余步骤。"})
                continue
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            if name not in model_tools:
                used += 1
                db.add(AgentToolCall(run_id=run.id, step_no=ctx.next_step(), tool_name=name, input_summary=_short(args), status="failed", error="未知工具"))
                db.commit()
                messages.append({"role": "tool", "tool_call_id": call.id, "content": f"工具 {name} 不存在或未开放给模型，可选工具: {list(model_tools)}"})
                continue
            key = name
            if key in outputs or name in ctx.flags:
                duplicate_calls += 1
                cached = outputs.get(key)
                content = _short(cached, 800) if cached is not None else json.dumps({"already_done": True, "tool": name}, ensure_ascii=False)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
                continue
            used += 1
            try:
                output = _run_step(db, run, ctx, name, args)
                outputs[key] = output
                messages.append({"role": "tool", "tool_call_id": call.id, "content": _short(output, 800)})
            except Exception as exc:  # noqa: BLE001
                messages.append({"role": "tool", "tool_call_id": call.id, "content": f"工具执行失败: {exc}"})
        if capped:
            break
        if "generate_report" in ctx.flags:
            messages.append({"role": "user", "content": "报告已生成，请结束。"})
            break
    notes: list[str] = []
    if duplicate_calls:
        notes.append(f"已忽略模型重复工具调用 {duplicate_calls} 次（复用上次结果、不重复记步）")
    if capped:
        notes.append(f"模型工具调用达到上限 {max_tool_calls} 次，剩余步骤由系统按确定性流程补跑")
    return "；".join(notes)


def tool_catalog() -> list[dict]:
    return [{"name": n, "description": t["description"], "parameters": t["parameters"]} for n, t in TOOLS.items()]
