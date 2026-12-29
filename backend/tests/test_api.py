from collections import Counter
import csv
import io
import json

import openpyxl

from tests.conftest import sample_pdfs


def _create_batch(client, **over):
    payload = {"name": "测试批次", "applicant": "张三", "department": "后勤处", "applicant_category": "其他人员",
               "period_start": "2026-01-01", "period_end": "2026-05-31", "claim_date": "2026-05-31", "note": "因公外出"}
    payload.update(over)
    r = client.post("/api/v1/batches", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _upload(client, batch_id, paths):
    files = [("files", (p.name, open(p, "rb"), "application/pdf")) for p in paths]
    r = client.post(f"/api/v1/batches/{batch_id}/invoices", files=files)
    for _, (_, fh, _) in files:
        fh.close()
    assert r.status_code == 200, r.text
    return r.json()


def test_health(client):
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok" and "llm_configured" in body


def test_full_flow_pass_and_export(client):
    b = _create_batch(client)
    assert _upload(client, b["id"], sample_pdfs())["saved"] == 21
    r = client.post(f"/api/v1/audit/{b['id']}/start", json={})
    assert r.status_code == 200, r.text
    rec = r.json()["record"]
    # 21 张中有 3 张 PDF 的文字层缺少购买方税号校验位 -> R104 告警 + R102 低置信度，标记待复核而不是静默通过
    assert rec["conclusion"] == "REVIEW_REQUIRED"
    assert rec["summary"]["passed"] == 18 and rec["summary"]["needs_review"] == 3 and rec["summary"]["flagged"] == 0
    assert rec["summary"]["findings_by_rule"] == {"R102": 3, "R104": 3} and rec["summary"]["total_amount"] == "4363.35"
    assert rec["summary"]["unsupported"] == 0 and rec["summary"]["parse_failed"] == 0 and rec["summary"]["batch_findings"] == 0
    steps = [s["tool"] for s in r.json()["run"]["steps"]]
    # 3 张低置信度发票在校验前由代码强制各重试一次，执行记录从 6 步变为 9 步
    assert steps == [
        "extract_invoice", "check_duplicate",
        "retry_low_confidence", "retry_low_confidence", "retry_low_confidence",
        "validate_invoice", "validate_reimbursement", "explain_findings", "generate_report",
    ]
    assert all(s["status"] == "success" and s["summary"] for s in r.json()["run"]["steps"])
    # validate_reimbursement 返回的是本步新增命中数（增量），不能把 validate_invoice 已统计的 6 条重复累计
    step4 = next(s for s in r.json()["run"]["steps"] if s["tool"] == "validate_reimbursement")
    assert json.loads(step4["summary"])["findings"] == 0
    assert "9 次工具调用" in r.json()["run"]["summary"]
    r = client.get(f"/api/v1/audit/batch/{b['id']}")
    assert Counter(i["review_status"] for i in r.json()["invoices"]) == {"passed_initial_check": 18, "needs_review": 3}
    # 异常清单应收录 3 张待复核发票的 6 条发现（R102 + R104）
    assert len(r.json()["findings"]) == 6

    # 原文件接口内联返回，前端抽屉里的 iframe 才能直接预览 PDF，而不是触发下载
    inv0 = r.json()["invoices"][0]
    fr = client.get(inv0["file_url"])
    assert fr.status_code == 200 and fr.content[:4] == b"%PDF"
    assert fr.headers["content-type"].startswith("application/pdf")
    assert fr.headers["content-disposition"].startswith("inline")

    # Excel：四张表 + 异常清单内容（规则编号、说明、级别）与预审说明
    r = client.get(f"/api/v1/reports/{b['id']}/excel")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["报销汇总表", "异常清单", "项目报销明细清单", "预审说明"]
    summary_rows = list(wb["报销汇总表"].values)
    assert summary_rows[0][0] == "发票号码" and len(summary_rows) == 1 + 18 + 1 and summary_rows[-1][0] == "合计"
    exc_rows = list(wb["异常清单"].values)
    assert exc_rows[0][0] == "发票号码" and exc_rows[0][8] == "规则编号"
    assert len(exc_rows) == 1 + 6
    assert {row[8] for row in exc_rows[1:]} == {"R102", "R104"}
    for row in exc_rows[1:]:
        assert row[0] and row[0].isdigit() and len(row[0]) == 20  # 发票号码
        assert row[9] in ("review", "warning") and row[8] in row[10] and row[11]
        assert "。；" not in (row[10] or "") and "。。" not in (row[10] or "")
    info = dict((row[0], row[1]) for row in wb["预审说明"].values if row and row[0])
    assert info["审核结论"] == "REVIEW_REQUIRED" and str(info["不支持票种（非增值税发票）"]) == "0" and info["整批次规则命中"] == "无"

    # CSV：汇总段（18 张 + 合计行）+ 异常清单段（6 条发现）
    r = client.get(f"/api/v1/reports/{b['id']}/csv")
    assert r.status_code == 200 and r.content.startswith("\ufeff发票号码".encode("utf-8"))
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][0] == "发票号码" and rows[0][6] == "价税合计"
    total_idx = next(i for i, row in enumerate(rows) if row and row[0] == "合计")
    assert total_idx == 18 + 1 and rows[total_idx][6] == "3512.21"  # 汇总表合计 = 通过校验发票的价税合计
    sec_idx = next(i for i, row in enumerate(rows) if row == ["异常清单"])
    assert rows[sec_idx + 1][8] == "规则编号"
    exc_csv = [row for row in rows[sec_idx + 2 :] if row]
    assert len(exc_csv) == 6 and {row[8] for row in exc_csv} == {"R102", "R104"}
    assert all(row[10] and row[11] for row in exc_csv)


def test_duplicate_upload_is_blocked(client):
    b = _create_batch(client, name="含重复票")
    _upload(client, b["id"], [sample_pdfs(1)[0], sample_pdfs(1)[0]])
    r = client.post(f"/api/v1/audit/{b['id']}/start", json={}).json()
    assert r["record"]["conclusion"] == "REVIEW_REQUIRED"
    assert r["record"]["summary"]["findings_by_rule"] in ({"R601": 2}, {"R601": 1, "R301": 1}) or r["record"]["summary"]["findings_by_rule"].get("R601")
    assert r["record"]["summary"]["flagged"] >= 1


def test_manual_edit_and_review(client):
    b = _create_batch(client, name="人工复核", note="")
    _upload(client, b["id"], sample_pdfs(1))
    client.post(f"/api/v1/audit/{b['id']}/start", json={})  # 先识别，再人工修改
    inv_id = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]["id"]
    r = client.patch(f"/api/v1/invoices/{inv_id}", json={"fields": {"total_amount": "987.65"}})
    assert r.status_code == 200 and r.json()["total_amount"] == "987.65"
    rules = client.post(f"/api/v1/audit/{b['id']}/start", json={}).json()["record"]["summary"]["findings_by_rule"]
    assert "R201" in rules and "R506" in rules
    record_id = client.get(f"/api/v1/audit/batch/{b['id']}").json()["record"]["id"]
    # 复核人必填：未传或仅空白均 422，不写入复核记录
    for payload in (
        {"audit_record_id": record_id, "invoice_id": inv_id, "decision": "confirmed"},
        {"audit_record_id": record_id, "invoice_id": inv_id, "reviewer": "   ", "decision": "confirmed"},
    ):
        assert client.post("/api/v1/reviews", json=payload).status_code == 422
    # 确认识别结果接口同样要求非空复核人（缺失 422、空白 400）
    assert client.post(f"/api/v1/invoices/{inv_id}/confirm").status_code == 422
    assert client.post(f"/api/v1/invoices/{inv_id}/confirm", params={"reviewer": "  "}).status_code == 400
    r = client.post("/api/v1/reviews", json={"audit_record_id": record_id, "invoice_id": inv_id, "reviewer": "李四",
                                             "decision": "confirmed", "note": "已核对原件", "field_changes": {"total_amount": "301.00"}})
    assert r.status_code == 200 and r.json()["invoice"]["review_status"] == "confirmed"
    assert client.get(f"/api/v1/reports/{b['id']}/summary").json()["passed"][0]["total_amount"] == "301.00"
    # 复核通过后批次汇总实时更新：从拦截变为通过，通过金额按修改后的 301.00 计入
    s = client.get(f"/api/v1/audit/batch/{b['id']}").json()["record"]["summary"]
    assert s["flagged"] == 0 and s["passed"] == 1 and s["needs_review"] == 0 and s["passed_amount"] == "301.00"


def test_review_updates_summary_in_realtime(client):
    b = _create_batch(client, name="复核汇总实时更新", note="")
    _upload(client, b["id"], sample_pdfs(1))
    client.post(f"/api/v1/audit/{b['id']}/start", json={})
    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    record_id = detail["record"]["id"]
    inv_id = detail["invoices"][0]["id"]
    s0 = detail["record"]["summary"]
    # 该张餐饮发票无事由说明命中 R506；若与历史批次同号还会叠加查重命中，因此只断言“未通过且未计入通过金额”
    assert s0["total"] == 1 and s0["passed"] == 0 and s0["passed_amount"] == "0.00"
    assert s0["needs_review"] + s0["flagged"] == 1
    assert "R506" in s0["findings_by_rule"] and s0["findings"] == sum(s0["findings_by_rule"].values())
    initial_rules, initial_findings = s0["findings_by_rule"], s0["findings"]

    def _review(decision):
        r = client.post("/api/v1/reviews", json={"audit_record_id": record_id, "invoice_id": inv_id,
                                                 "reviewer": "李四", "decision": decision, "note": "已核对原件"})
        assert r.status_code == 200, r.text
        return r

    def _excel_summary_and_info():
        r = client.get(f"/api/v1/reports/{b['id']}/excel")
        assert r.status_code == 200 and r.content[:2] == b"PK"
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        total_row = list(wb["报销汇总表"].values)[-1]
        info = dict((row[0], row[1]) for row in wb["预审说明"].values if row and row[0])
        return len(list(wb["报销汇总表"].values)), total_row, info

    def _csv_total_and_exceptions():
        r = client.get(f"/api/v1/reports/{b['id']}/csv")
        assert r.status_code == 200 and r.content[:2] != b""
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        total_idx = next(i for i, row in enumerate(rows) if row and row[0] == "合计")
        sec_idx = next(i for i, row in enumerate(rows) if row == ["异常清单"])
        return total_idx, rows[total_idx][6], rows[total_idx][7], [row for row in rows[sec_idx + 2:] if row]

    # 1) 确认通过：待复核 → 通过，通过金额计入 301.00，规则命中历史保留
    _review("confirmed")
    d = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    s = d["record"]["summary"]
    assert (s["passed"], s["needs_review"], s["flagged"], s["rejected"]) == (1, 0, 0, 0)
    assert s["passed_amount"] == "301.00" and s["total_amount"] == "301.00"
    assert s["findings"] == initial_findings and s["findings_by_rule"] == initial_rules
    listing = next(x for x in client.get("/api/v1/batches").json() if x["id"] == b["id"])
    assert listing["summary"]["passed"] == 1 and listing["summary"]["passed_amount"] == "301.00"
    rep = client.get(f"/api/v1/reports/{b['id']}/summary").json()
    assert rep["summary"]["passed"] == 1 and rep["summary"]["passed_amount"] == "301.00"
    assert [x["invoice_id"] for x in rep["passed"]] == [inv_id] and rep["exceptions"] == []
    nrows, total_row, info = _excel_summary_and_info()
    assert nrows == 3 and total_row[0] == "合计" and total_row[6] == 301.0 and total_row[7] == "1 张"
    assert str(info["通过校验"]) == "1" and str(info["需人工复核"]) == "0" and str(info["已拦截"]) == "0"
    assert str(info["通过金额合计"]) == "301.00"
    total_idx, csv_total, csv_count, exc = _csv_total_and_exceptions()
    assert total_idx == 2 and csv_total == "301.00" and csv_count == "1 张" and exc == []

    # 2) 退回：不计入通过，通过金额归零，异常清单重新列出该票的规则命中
    _review("rejected")
    s = client.get(f"/api/v1/audit/batch/{b['id']}").json()["record"]["summary"]
    assert (s["passed"], s["needs_review"], s["flagged"], s["rejected"]) == (0, 0, 0, 1)
    assert s["passed_amount"] == "0.00" and s["findings_by_rule"] == initial_rules
    rep = client.get(f"/api/v1/reports/{b['id']}/summary").json()
    assert rep["passed"] == [] and [x["invoice_id"] for x in rep["exceptions"]] == [inv_id]
    nrows, total_row, info = _excel_summary_and_info()
    assert nrows == 2 and total_row[0] == "合计" and total_row[6] == 0 and total_row[7] == "0 张"
    assert str(info["通过校验"]) == "0" and str(info["通过金额合计"]) == "0.00"
    total_idx, csv_total, csv_count, exc = _csv_total_and_exceptions()
    assert total_idx == 1 and csv_total == "0.00" and csv_count == "0 张"
    assert len(exc) == initial_findings and "R506" in {row[8] for row in exc}

    # 3) 标记误报：恢复通过状态、风险清零，重新计入通过金额
    r = _review("false_positive")
    inv = r.json()["invoice"]
    assert inv["review_status"] == "passed_initial_check" and inv["risk_level"] == "low" and inv["risk_score"] == 0
    s = client.get(f"/api/v1/audit/batch/{b['id']}").json()["record"]["summary"]
    assert (s["passed"], s["needs_review"], s["flagged"], s["rejected"]) == (1, 0, 0, 0)
    assert s["passed_amount"] == "301.00"


def test_agent_endpoints(client):
    b = _create_batch(client, name="轨迹")
    _upload(client, b["id"], sample_pdfs(2))
    run = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["run"]
    assert len(run["steps"]) == 6 and run["planner"] == "deterministic"
    assert client.get(f"/api/v1/agent/runs/{run['id']}").json()["steps"][0]["tool"] == "extract_invoice"
    tools = client.get("/api/v1/agent/tools").json()
    assert [t["name"] for t in tools] == [
        "extract_invoice", "check_duplicate", "validate_invoice", "validate_reimbursement", "explain_findings",
        "retry_low_confidence", "generate_report",
    ]
    r = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "llm"})
    assert r.status_code == 400  # 未配置模型时拒绝 llm 规划器


def test_dashboard(client):
    stats = client.get("/api/v1/dashboard/stats").json()
    assert stats["batches"] >= 1 and stats["invoices"] >= 1 and "findings_by_rule" in stats
