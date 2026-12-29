"""边界与错误处理、整批次规则闭环（R504）、报表内容与跨批次查重的端到端测试。"""
from __future__ import annotations

import csv
import io
import json
import os
import zipfile
from decimal import Decimal

import openpyxl
import pymupdf
import pytest

from app.core.config import get_settings, reset_settings_cache
from app.core.llm import get_llm
from app.models.orm import Invoice
from app.services import invoice_parser as P
from tests.conftest import PROJECT, sample_pdfs


@pytest.fixture(autouse=True)
def _clean_business_tables(db, client):
    """每个边界用例前清空业务表：避免前面测试批次的历史发票干扰查重精确断言，并保持用例独立。"""
    from app.models.orm import AgentRun, AgentToolCall, AuditFinding, AuditRecord, InvoiceField, ManualReview, ReimbursementBatch

    for model in (ManualReview, AuditFinding, AgentToolCall, AgentRun, AuditRecord, InvoiceField, Invoice, ReimbursementBatch):
        db.query(model).delete()
    db.commit()
    yield


def _create_batch(client, **over):
    payload = {"name": "边界测试批次", "applicant": "张三", "department": "后勤处", "applicant_category": "其他人员",
               "period_start": "2026-01-01", "period_end": "2026-05-31", "claim_date": "2026-05-31", "note": "因公外出事项"}
    payload.update(over)
    r = client.post("/api/v1/batches", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _upload_items(client, batch_id, items):
    files = [("files", (name, io.BytesIO(data), mime)) for name, data, mime in items]
    r = client.post(f"/api/v1/batches/{batch_id}/invoices", files=files)
    assert r.status_code == 200, r.text
    return r.json()


def _text_pdf(lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 70
    for line in lines:
        page.insert_text((48, y), line, fontname="china-s", fontsize=12)
        y += 24
    return doc.tobytes()


def _train_pdf() -> bytes:
    return _text_pdf([
        "（合成演示样例，非真实票据）",
        "铁路电子客票",
        "中国铁路 G1234 广州南 深圳北 二等座 05车12A号",
        "2026年03月01日 08:30开 票价￥74.50 检票口A12",
        "本凭证仅作为乘车信息提示，不属于增值税发票，不能作为报销凭证。",
    ])


def _air_pdf() -> bytes:
    return _text_pdf([
        "（合成演示样例，非真实票据）",
        "航空运输电子客票行程单",
        "航班号 CZ3101 承运人 中国南方航空 广州 CAN -> 北京 PEK",
        "票价 1280.00 民航发展基金 50.00 燃油附加费 60.00 合计 1390.00",
    ])


def _notice_pdf() -> bytes:
    return _text_pdf([
        "关于召开 2026 年春季学期工作安排会议的通知",
        "各部门：定于 2026 年 3 月 5 日下午 14:30 在行政楼 305 会议室召开工作安排会议。",
        "请各部门负责人准时参加，并提前准备本部门工作要点材料。特此通知。",
        "（合成演示样例，非真实文件）",
    ])


def _encrypted_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 80), "encrypted demo pdf " * 5, fontsize=12)
    return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def tight_rules(tmp_path):
    """临时把批次总额上限调小为 100.00（通过 RULES_PATH 环境变量加载），测试后恢复默认规则。"""
    rules = json.loads((PROJECT / "data" / "config" / "rules.json").read_text(encoding="utf-8"))
    rules["batch_total_limit"] = "100.00"
    tmp = tmp_path / "tight_rules.json"
    tmp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    old = os.environ.get("RULES_PATH")
    os.environ["RULES_PATH"] = str(tmp)
    reset_settings_cache()
    try:
        yield rules
    finally:
        if old is None:
            os.environ.pop("RULES_PATH", None)
        else:
            os.environ["RULES_PATH"] = old
        reset_settings_cache()


def test_unsupported_tickets_and_corrupt_files_are_explained_end_to_end(client):
    """飞机票 / 高铁票 / 普通文档 / 损坏 PDF / 损坏图片：识别阶段给出明确原因，预审不崩溃、不静默通过、计入异常清单。"""
    b = _create_batch(client, name="边界票种与损坏文件")
    good = sample_pdfs(1)[0].read_bytes()
    up = _upload_items(client, b["id"], [
        ("train_ticket.pdf", _train_pdf(), "application/pdf"),
        ("air_itinerary.pdf", _air_pdf(), "application/pdf"),
        ("meeting_notice.pdf", _notice_pdf(), "application/pdf"),
        ("broken.pdf", b"%PDF-1.4\nnot a real pdf", "application/pdf"),
        ("encrypted.pdf", _encrypted_pdf(), "application/pdf"),
        ("broken.png", b"this is not a png image", "image/png"),
        (sample_pdfs(1)[0].name, good, "application/pdf"),
    ])
    assert up["saved"] == 7 and up["skipped"] == []

    r = client.post(f"/api/v1/batches/{b['id']}/extract")
    assert r.status_code == 200, r.text
    ext = r.json()
    assert ext["parsed"] == 1 and ext["failed"] == 3 and ext["unsupported"] == 3
    assert set(ext["unsupported_files"]) == {"train_ticket.pdf", "air_itinerary.pdf", "meeting_notice.pdf"}
    assert set(ext["failed_files"]) == {"broken.pdf", "encrypted.pdf", "broken.png"}

    invoices = {i["file_name"]: i for i in client.get(f"/api/v1/batches/{b['id']}").json()["invoices"]}
    assert invoices["train_ticket.pdf"]["parse_status"] == "unsupported"
    assert "铁路电子客票" in invoices["train_ticket.pdf"]["parse_error"] or "高铁票" in invoices["train_ticket.pdf"]["parse_error"]
    assert invoices["train_ticket.pdf"]["invoice_number"] is None
    assert "航空运输电子客票行程单" in invoices["air_itinerary.pdf"]["parse_error"]
    assert "不像增值税发票" in invoices["meeting_notice.pdf"]["parse_error"]
    assert invoices["broken.pdf"]["parse_status"] == "failed" and "无法打开 PDF" in invoices["broken.pdf"]["parse_error"]
    assert invoices["encrypted.pdf"]["parse_status"] == "failed" and "加密" in invoices["encrypted.pdf"]["parse_error"]
    assert invoices["broken.png"]["parse_status"] == "failed" and "无法打开图片" in invoices["broken.png"]["parse_error"]

    # 预审：1 张通过 + 6 张待人工处理（需复核 0 指已识别但命中复核规则的发票；失败/不支持单独计数）
    res = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"})
    assert res.status_code == 200, res.text
    rec = res.json()["record"]
    assert rec["conclusion"] == "REVIEW_REQUIRED"
    s = rec["summary"]
    assert s["total"] == 7 and s["passed"] == 1 and s["needs_review"] == 0 and s["flagged"] == 0
    assert s["unsupported"] == 3 and s["parse_failed"] == 3 and s["findings_by_rule"] == {}
    assert s["passed"] + s["needs_review"] + s["flagged"] + s["parse_failed"] + s["unsupported"] == s["total"]
    assert s["passed_amount"] == "301.00" and s["total_amount"] == "301.00"

    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    status = {i["file_name"]: (i["review_status"], i["risk_level"]) for i in detail["invoices"]}
    assert status["train_ticket.pdf"] == ("needs_review", "medium")
    assert status["broken.pdf"] == ("needs_review", "high")
    assert status["train_ticket.pdf"] and status[f"{sample_pdfs(1)[0].name}"][0] == "passed_initial_check"

    # 汇总接口：异常列表包含 6 张非通过发票的原因，批次级无命中
    summary = client.get(f"/api/v1/reports/{b['id']}/summary").json()
    assert summary["conclusion"] == "REVIEW_REQUIRED" and summary["batch_findings"] == []
    assert len(summary["exceptions"]) == 6
    by_name = {x["file_name"]: x for x in summary["exceptions"]}
    assert by_name["train_ticket.pdf"]["parse_status"] == "unsupported" and by_name["train_ticket.pdf"]["parse_error"]
    assert by_name["broken.pdf"]["parse_status"] == "failed"

    # Excel 异常清单：3 条不支持票种 + 3 条识别失败，均带原因与处理建议
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/v1/reports/{b['id']}/excel").content))
    rows = list(wb["异常清单"].values)
    assert len(rows) == 1 + 6
    desc = "\n".join(str(row[10]) for row in rows[1:])
    for token in ("铁路电子客票", "航空运输电子客票行程单", "不像增值税发票", "无法打开 PDF", "加密", "无法打开图片"):
        assert token in desc
    assert {row[8] for row in rows[1:]} == {"-"}
    info = dict((row[0], row[1]) for row in wb["预审说明"].values if row and row[0])
    assert str(info["不支持票种（非增值税发票）"]) == "3" and str(info["识别失败"]) == "3"

    # CSV 异常段同样收录 6 条
    csv_rows = list(csv.reader(io.StringIO(client.get(f"/api/v1/reports/{b['id']}/csv").content.decode("utf-8-sig"))))
    sec = next(i for i, row in enumerate(csv_rows) if row == ["异常清单"])
    assert len([row for row in csv_rows[sec + 2 :] if row]) == 6


def test_all_files_failed_gives_failed_conclusion(client):
    b = _create_batch(client, name="全部识别失败")
    _upload_items(client, b["id"], [("bad1.pdf", b"garbage", "application/pdf"), ("bad2.pdf", _encrypted_pdf(), "application/pdf")])
    ext = client.post(f"/api/v1/batches/{b['id']}/extract").json()
    assert ext["parsed"] == 0 and ext["failed"] == 2 and ext["unsupported"] == 0
    rec = client.post(f"/api/v1/audit/{b['id']}/start", json={}).json()["record"]
    assert rec["conclusion"] == "FAILED"
    assert rec["summary"]["parse_failed"] == 2 and rec["summary"]["passed"] == 0 and rec["summary"]["flagged"] == 0
    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    assert all(i["review_status"] == "needs_review" and i["risk_level"] == "high" for i in detail["invoices"])
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/v1/reports/{b['id']}/excel").content))
    assert len(list(wb["报销汇总表"].values)) == 2  # 表头 + 合计行
    exc = list(wb["异常清单"].values)
    assert len(exc) == 1 + 2 and all("无法打开 PDF" in row[10] or "加密" in row[10] for row in exc[1:])


def test_upload_rejections_and_zip_safety(client):
    """不支持类型 / 空文件 / 假 zip 给出跳过原因；zip 里的路径穿越只取文件名基名、系统隐藏文件忽略、解压内容校验类型。"""
    b = _create_batch(client, name="上传与zip安全")
    pdf = sample_pdfs(1)[0].read_bytes()
    up = _upload_items(client, b["id"], [
        ("normal.pdf", pdf, "application/pdf"),
        ("notes.txt", b"hello", "text/plain"),
        ("empty.pdf", b"", "application/pdf"),
        ("fake.zip", b"this is not a zip file", "application/zip"),
        ("pack.zip", _zip_bytes({
            "../../evil.pdf": pdf,
            "__MACOSX/._evil.pdf": b"appledouble",
            ".DS_Store": b"junk",
            "docs/readme.txt": b"hello",
            "nested/valid.pdf": pdf,
        }), "application/zip"),
    ])
    assert up["saved"] == 3
    skipped = "；".join(up["skipped"])
    for token in ("notes.txt", "不支持的文件类型", "empty.pdf", "空文件", "fake.zip", "不是有效的 zip", "readme.txt"):
        assert token in skipped, skipped
    assert "._evil.pdf" not in skipped and ".DS_Store" not in skipped  # 系统生成文件静默忽略

    invoices = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"]
    assert {i["file_name"] for i in invoices} == {"normal.pdf", "evil.pdf", "valid.pdf"}
    upload_root = (get_settings().upload_dir / f"batch_{b['id']}").resolve()
    for inv in invoices:
        # 实际存储带随机前缀并落在批次上传目录内；zip 内的 ../../evil.pdf 只取了基名 evil.pdf，未穿越到上级目录
        matches = [p for p in upload_root.iterdir() if p.name.endswith("_" + inv["file_name"])]
        assert len(matches) == 1 and upload_root in matches[0].resolve().parents
        assert not (upload_root / inv["file_name"]).exists()
    assert not (upload_root.parent / "evil.pdf").exists() and not (upload_root.parent.parent / "evil.pdf").exists()


def test_zip_limits_and_oversize_upload(client):
    b = _create_batch(client, name="zip与大小限制")
    pdfs = [p.read_bytes() for p in sample_pdfs(3)]
    s = get_settings()

    # 文件数上限
    old_files = s.max_zip_files
    s.max_zip_files = 2
    try:
        r = _upload_items(client, b["id"], [("many.zip", _zip_bytes({f"f{i}.pdf": d for i, d in enumerate(pdfs)}), "application/zip")])
    finally:
        s.max_zip_files = old_files
    assert r["saved"] == 2 and any("文件数超过上限" in x for x in r["skipped"])

    # 解压后总体积上限
    old_total = s.max_zip_uncompressed_mb
    s.max_zip_uncompressed_mb = 0.002
    try:
        r = _upload_items(client, b["id"], [("big.zip", _zip_bytes({"big.pdf": pdfs[0]}), "application/zip")])
    finally:
        s.max_zip_uncompressed_mb = old_total
    assert r["saved"] == 0 and any("总体积超过" in x for x in r["skipped"])

    # 单文件 / 压缩包本身超大小上限
    old_mb = s.max_upload_mb
    s.max_upload_mb = 0.001
    try:
        r = _upload_items(client, b["id"], [("x.pdf", pdfs[0], "application/pdf"), ("z.zip", _zip_bytes({"a.pdf": pdfs[0]}), "application/zip")])
    finally:
        s.max_upload_mb = old_mb
    assert r["saved"] == 0 and any("超过" in x and "上限" in x for x in r["skipped"])


def test_batch_validation_and_audit_guards(client):
    r = client.post("/api/v1/batches", json={"name": "   "})
    assert r.status_code == 400 and "批次名称" in r.json()["detail"]
    r = client.post("/api/v1/batches", json={"name": "期间非法", "period_start": "2026-06-01", "period_end": "2026-05-01"})
    assert r.status_code == 400 and "报销期间" in r.json()["detail"]
    b = _create_batch(client, name="期间更新")
    r = client.put(f"/api/v1/batches/{b['id']}", json={"name": "期间更新", "period_start": "2026-06-01", "period_end": "2026-05-01"})
    assert r.status_code == 400

    assert client.post("/api/v1/audit/999999/start", json={}).status_code == 404
    empty = _create_batch(client, name="空批次")
    r = client.post(f"/api/v1/audit/{empty['id']}/start", json={})
    assert r.status_code == 400 and "还没有发票" in r.json()["detail"]
    assert client.post(f"/api/v1/audit/{empty['id']}/start", json={"planner": "unknown"}).status_code == 422
    assert client.get("/api/v1/audit/batch/999999").status_code == 200 and client.get("/api/v1/audit/batch/999999").json()["record"] is None
    assert get_llm() is get_llm()  # 模型客户端按配置复用


def test_manual_repair_of_failed_invoice_allows_audit(client):
    """识别失败（损坏 PDF）的发票可人工补录关键字段后恢复为 parsed 并进入预审，不被永久卡死。"""
    b = _create_batch(client, name="损坏文件人工补录")
    _upload_items(client, b["id"], [("broken.pdf", b"%PDF-1.4 broken", "application/pdf")])
    inv = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    ex = client.post(f"/api/v1/invoices/{inv['id']}/extract").json()
    assert ex["parse_status"] == "failed" and "无法打开 PDF" in ex["parse_error"]
    assert client.post(f"/api/v1/audit/{b['id']}/start", json={}).json()["record"]["conclusion"] == "FAILED"

    fixed = client.patch(f"/api/v1/invoices/{inv['id']}", json={
        "fields": {
            "invoice_number": "26442000000020099999", "invoice_date": "2026-05-01", "buyer_name": "广州商学院",
            "buyer_tax_id": "52440000779214319D", "seller_name": "人工补录销售方", "seller_tax_id": "91440112MAEMUJ8Y7M",
            "amount_excluding_tax": "100.00", "tax_amount": "0.00", "total_amount": "100.00",
        },
        "expense_type": "交通",
    })
    assert fixed.status_code == 200 and fixed.json()["parse_status"] == "parsed" and fixed.json()["parse_error"] is None
    rec = client.post(f"/api/v1/audit/{b['id']}/start", json={}).json()["record"]
    assert rec["conclusion"] == "PASS" and rec["summary"]["passed"] == 1


def test_r504_batch_rule_end_to_end(client, tight_rules):
    """批次总额超过配置上限（R504）：批次结论不能 PASS，异常清单/CSV/预审说明/汇总接口都要体现整批次命中。"""
    b = _create_batch(client, name="整批次超限")
    _upload_items(client, b["id"], [(sample_pdfs(1)[0].name, sample_pdfs(1)[0].read_bytes(), "application/pdf")])
    r = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"})
    assert r.status_code == 200, r.text
    rec = r.json()["record"]
    s = rec["summary"]
    assert rec["conclusion"] == "REVIEW_REQUIRED"
    assert s["passed"] == 1 and s["needs_review"] == 0 and s["flagged"] == 0
    assert s["findings_by_rule"] == {"R504": 1} and s["batch_findings"] == 1 and s["batch_rule_codes"] == ["R504"]
    assert s["passed_amount"] == "301.00" and s["total_amount"] == "301.00"

    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    f504 = [f for f in detail["findings"] if f["rule_code"] == "R504"]
    assert len(f504) == 1 and f504[0]["invoice_id"] is None and f504[0]["finding_level"] == "error"
    desc = f504[0]["description"]
    assert desc.startswith("本批次（整批次）未通过规则 R504") and "整批次" in desc and "301.00" in desc and "100.00" in desc
    assert "。；" not in desc and "。。" not in desc and desc.endswith("。") and "；；" not in desc
    assert f504[0]["suggested_action"] and "。；" not in f504[0]["suggested_action"]
    inv_row = detail["invoices"][0]
    assert inv_row["review_status"] == "passed_initial_check"  # 逐票未命中，问题在整批次层面

    summary = client.get(f"/api/v1/reports/{b['id']}/summary").json()
    assert summary["conclusion"] == "REVIEW_REQUIRED"
    assert summary["batch_findings"][0]["rule_code"] == "R504" and summary["batch_findings"][0]["description"] == desc
    assert summary["batch_findings"][0]["suggested_action"]
    assert summary["exceptions"] == [] and summary["passed"][0]["total_amount"] == "301.00"

    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/v1/reports/{b['id']}/excel").content))
    exc = list(wb["异常清单"].values)
    assert len(exc) == 2 and exc[1][0] == "整批次" and exc[1][6] == "整批次异常" and exc[1][8] == "R504"
    assert exc[1][10] == desc and "R504" in exc[1][10] and "。；" not in exc[1][10]
    info = dict((row[0], row[1]) for row in wb["预审说明"].values if row and row[0])
    assert info["审核结论"] == "REVIEW_REQUIRED" and info["整批次规则命中"] == "R504"

    rows = list(csv.reader(io.StringIO(client.get(f"/api/v1/reports/{b['id']}/csv").content.decode("utf-8-sig"))))
    sec = next(i for i, row in enumerate(rows) if row == ["异常清单"])
    batch_rows = [row for row in rows[sec + 2 :] if row]
    assert len(batch_rows) == 1 and batch_rows[0][0] == "整批次" and batch_rows[0][8] == "R504" and batch_rows[0][10] == desc


def test_llm_planner_failure_falls_back_to_deterministic(client, db, monkeypatch):
    """模型规划调用异常（超时 / 鉴权失败等）时不使预审失败，自动回退确定性 6 步并在轨迹摘要中说明。"""
    from app.agents import agent as agent_mod
    from app.core.llm import LLMError

    class BrokenLLM:
        configured = True

        def chat(self, *args, **kwargs):
            raise LLMError("模拟模型服务超时")

    monkeypatch.setattr(agent_mod, "get_llm", lambda: BrokenLLM())
    b = _create_batch(client, name="规划器异常回退")
    _upload_items(client, b["id"], [(sample_pdfs(1)[0].name, sample_pdfs(1)[0].read_bytes(), "application/pdf")])
    rec, run = agent_mod.run_audit(db, b["id"], planner="llm")
    assert run.status == "success" and rec.status == "completed" and rec.conclusion == "PASS"
    assert "回退确定性流程" in run.summary
    assert [c.tool_name for c in run.tool_calls] == ["extract_invoice", "check_duplicate", "validate_invoice", "validate_reimbursement", "explain_findings", "generate_report"]
    assert all(c.status == "success" for c in run.tool_calls)


def _fake_plan_llm(responses):
    """构造仅返回预设 tool_calls 的规划模型替身（responses 为每轮 assistant 的调用列表）。"""

    class _Fn:
        def __init__(self, name, arguments="{}"):
            self.name, self.arguments = name, arguments

    class _Call:
        def __init__(self, cid, name, arguments="{}"):
            self.id, self.function = cid, _Fn(name, arguments)

        def model_dump(self):
            return {"id": self.id, "type": "function", "function": {"name": self.function.name, "arguments": self.function.arguments}}

    class _Resp:
        def __init__(self, calls):
            self.choices = [type("_Choice", (), {"message": type("_Msg", (), {"content": "", "tool_calls": calls})()})()]

    class _LLM:
        configured = True

        def __init__(self, seq):
            self.seq, self.rounds = list(seq), 0

        def chat(self, messages, **kwargs):
            self.rounds += 1
            return _Resp(self.seq.pop(0) if self.seq else [])

    return _LLM, _Call


def test_llm_planner_ignores_duplicate_tool_calls(client, db, monkeypatch):
    """模型重复调用已执行工具：复用上次结果、不重复记步、不重复执行，摘要注明忽略次数。"""
    from app.agents import agent as agent_mod

    FakeLLM, Call = _fake_plan_llm([])
    llm = FakeLLM([
        [Call("c1", "extract_invoice")],
        [Call("c2", "extract_invoice", '{"batch_id": 1}')],
        [],
    ])
    monkeypatch.setattr(agent_mod, "get_llm", lambda: llm)
    b = _create_batch(client, name="重复工具调用去重")
    _upload_items(client, b["id"], [(sample_pdfs(1)[0].name, sample_pdfs(1)[0].read_bytes(), "application/pdf")])
    rec, run = agent_mod.run_audit(db, b["id"], planner="llm")
    assert rec.status == "completed" and rec.conclusion == "PASS" and run.status == "success"
    assert [c.tool_name for c in run.tool_calls] == ["extract_invoice", "check_duplicate", "validate_invoice", "validate_reimbursement", "explain_findings", "generate_report"]
    assert all(c.status == "success" for c in run.tool_calls)
    assert "忽略模型重复工具调用 1 次" in run.summary
    assert llm.rounds == 3


def test_llm_planner_caps_tool_calls_and_fills_deterministic(client, db, monkeypatch):
    """模型单轮请求工具数超过上限：超出部分不执行并注明，剩余步骤由确定性流程补齐。"""
    from app.agents import agent as agent_mod

    FakeLLM, Call = _fake_plan_llm([])
    llm = FakeLLM([
        [Call("c1", "extract_invoice"), Call("c2", "check_duplicate"), Call("c3", "validate_invoice")],
    ])
    monkeypatch.setattr(agent_mod, "get_llm", lambda: llm)
    monkeypatch.setattr(agent_mod.get_settings(), "agent_max_tool_calls", 2)
    b = _create_batch(client, name="工具调用上限")
    _upload_items(client, b["id"], [(sample_pdfs(1)[0].name, sample_pdfs(1)[0].read_bytes(), "application/pdf")])
    rec, run = agent_mod.run_audit(db, b["id"], planner="llm")
    assert rec.status == "completed" and rec.conclusion == "PASS" and run.status == "success"
    assert [c.tool_name for c in run.tool_calls] == ["extract_invoice", "check_duplicate", "validate_invoice", "validate_reimbursement", "explain_findings", "generate_report"]
    assert all(c.status == "success" for c in run.tool_calls)
    assert "达到上限 2 次" in run.summary and "确定性流程补跑" in run.summary
    assert llm.rounds == 1


def test_cross_batch_fuzzy_duplicate_uses_history(client, db):
    """历史批次中销售方相近、金额相同、日期相差 ≤ 3 天的发票应触发 R302 疑似重复（跨批次范围查询生效）。"""
    ref = P.parse_invoice_pdf(str(sample_pdfs(1)[0]))["data"]
    history_batch = _create_batch(client, name="历史批次")
    db.add(Invoice(
        batch_id=history_batch["id"], file_name="history.pdf", stored_path="history.pdf", file_type="pdf", file_sha256="hist-sha",
        invoice_number="26442000000099999991", invoice_date="2026-01-03", buyer_name=ref["buyer_name"], seller_name=ref["seller_name"],
        amount_excluding_tax=str(ref["amount_excluding_tax"]), tax_amount=str(ref["tax_amount"]), total_amount=str(ref["total_amount"]),
        expense_type="餐饮", parse_status="parsed", review_status="passed_initial_check",
    ))
    db.commit()
    cur = _create_batch(client, name="当前批次")
    up = _upload_items(client, cur["id"], [(sample_pdfs(1)[0].name, sample_pdfs(1)[0].read_bytes(), "application/pdf")])
    rec = client.post(f"/api/v1/audit/{cur['id']}/start", json={"planner": "deterministic"}).json()["record"]
    assert rec["conclusion"] == "REVIEW_REQUIRED"
    assert rec["summary"]["findings_by_rule"] == {"R302": 1} and rec["summary"]["needs_review"] == 1 and rec["summary"]["flagged"] == 0
    detail = client.get(f"/api/v1/audit/batch/{cur['id']}").json()
    f302 = [f for f in detail["findings"] if f["rule_code"] == "R302"]
    assert len(f302) == 1 and f302[0]["invoice_id"] == up["invoice_ids"][0]
    assert "疑似重复" in f302[0]["description"] and "历史报销记录" in f302[0]["description"]
    assert "。；" not in f302[0]["description"] and "。。" not in f302[0]["description"]
