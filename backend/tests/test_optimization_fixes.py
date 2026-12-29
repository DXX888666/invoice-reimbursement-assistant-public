"""优化修改后的端到端回归：人工结论沿用、退回重交查重、导出状态、增量命中、R508、重试工具、旧库升级。"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text

from app.agents import agent as agent_mod
from app.models.database import _ensure_columns
from app.models.orm import AuditRecord, Invoice, ReimbursementBatch
from app.services import audit_service as svc
from app.services import extractor
from app.services import invoice_parser as P
from tests.conftest import sample_pdfs


@pytest.fixture(autouse=True)
def _clean_business_tables(db, client):
    from app.models.orm import AgentRun, AgentToolCall, AuditFinding, AuditRecord as AR, InvoiceField, ManualReview, ReimbursementBatch as RB

    for model in (ManualReview, AuditFinding, AgentToolCall, AgentRun, AR, InvoiceField, Invoice, RB):
        db.query(model).delete()
    db.commit()
    yield


def _create_batch(client, **over):
    payload = {"name": "优化回归批次", "applicant": "张三", "department": "后勤处", "applicant_category": "其他人员",
               "period_start": "2026-01-01", "period_end": "2026-05-31", "claim_date": "2026-05-31", "note": "因公工作餐"}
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


def _data(**over):
    base = {
        "invoice_type": "电子发票（普通发票）", "invoice_number": "26990000000000000002", "invoice_date": "2026-05-01",
        "buyer_name": "广州商学院", "buyer_tax_id": "52440000779214319D", "seller_name": "测试销售方有限公司",
        "seller_tax_id": "91440112MAEMUJ8Y7M", "amount_excluding_tax": "99.01", "tax_amount": "0.99", "total_amount": "100.00",
        "total_in_words": "100.00", "items": [{"name": "*汽油*95号汽油", "unit": "升", "quantity": "1", "amount": "99.01", "tax": "0.99"}],
        "field_confidence": {k: 0.95 for k in (
            "invoice_type", "invoice_number", "invoice_date", "buyer_name", "buyer_tax_id", "seller_name",
            "seller_tax_id", "amount_excluding_tax", "tax_amount", "total_amount",
        )},
        "notes": [],
    }
    base.update(over)
    return base


def _add_invoice(db, batch_id, data, *, file_name="a.pdf"):
    inv = Invoice(batch_id=batch_id, file_name=file_name, stored_path=file_name, file_type="pdf", file_sha256=uuid.uuid4().hex)
    db.add(inv)
    db.flush()
    extractor.apply_to_invoice(inv, data, source="pdf_text", db=db)
    db.commit()
    return inv


def test_r203_persisted_end_to_end(client, db):
    b = _create_batch(client, note="出行")
    inv = _add_invoice(db, b["id"], _data(total_in_words="90.00"))
    rec = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["record"]
    assert "R203" in rec["summary"]["findings_by_rule"] and rec["summary"]["flagged"] == 1
    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    assert any(f["rule_code"] == "R203" and f["invoice_id"] == inv.id for f in detail["findings"])
    assert detail["invoices"][0]["total_in_words"] == "90.00"


def test_manual_decision_reused_until_field_changes(client, db):
    b = _create_batch(client, note="因公工作餐")
    _upload(client, b["id"], sample_pdfs(1))
    inv_id = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]["id"]
    d1 = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()
    codes = set(d1["record"]["summary"]["findings_by_rule"])
    r1 = d1["record"]["id"]

    def review(record_id, decision):
        r = client.post("/api/v1/reviews", json={"audit_record_id": record_id, "invoice_id": inv_id,
                                                 "reviewer": "李四", "decision": decision, "note": "已核对"})
        assert r.status_code == 200, r.text
        return r.json()["invoice"]

    assert review(r1, "confirmed")["review_status"] == "confirmed"
    d2 = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()
    inv = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert inv["review_status"] == "confirmed" and d2["record"]["summary"]["passed"] == 1
    assert set(d2["record"]["summary"]["findings_by_rule"]) == codes

    assert review(d2["record"]["id"], "false_positive")["review_status"] == "passed_initial_check"
    d3 = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()
    inv = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert inv["review_status"] == "passed_initial_check" and inv["risk_level"] == "low" and inv["risk_score"] == 0

    assert review(d3["record"]["id"], "rejected")["review_status"] == "rejected"
    d4 = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()
    inv = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert inv["review_status"] == "rejected" and d4["record"]["summary"]["rejected"] == 1
    assert d4["record"]["summary"]["passed"] == 0

    # 字段变化后旧人工结论作废，重新预审不再沿用 rejected
    r = client.patch(f"/api/v1/invoices/{inv_id}", json={"fields": {"seller_name": "其他销售方有限公司"}})
    assert r.status_code == 200
    db.expire_all()
    assert db.get(Invoice, inv_id).manual_decision is None
    d5 = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()
    inv = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert inv["review_status"] != "rejected" and d5["record"]["summary"]["rejected"] == 0


def test_rejected_invoice_excluded_from_history_duplicates(client, db):
    b1 = _create_batch(client, name="退回历史")
    _upload(client, b1["id"], sample_pdfs(1))
    inv_id = client.get(f"/api/v1/batches/{b1['id']}").json()["invoices"][0]["id"]
    rec_id = client.post(f"/api/v1/audit/{b1['id']}/start", json={"planner": "deterministic"}).json()["record"]["id"]
    r = client.post("/api/v1/reviews", json={"audit_record_id": rec_id, "invoice_id": inv_id, "reviewer": "李四", "decision": "rejected"})
    assert r.status_code == 200

    b2 = _create_batch(client, name="退回后重交")
    _upload(client, b2["id"], sample_pdfs(1))
    d2 = client.post(f"/api/v1/audit/{b2['id']}/start", json={"planner": "deterministic"}).json()
    detail = client.get(f"/api/v1/audit/batch/{b2['id']}").json()
    assert all(f["rule_code"] not in ("R301", "R302", "R601") for f in detail["findings"]), [f["rule_code"] for f in detail["findings"]]
    assert not ({"R301", "R302", "R601"} & set(d2["record"]["summary"]["findings_by_rule"]))

    # 若历史票未被退回，再次上传同号发票应命中 R301
    db.expire_all()
    h = db.get(Invoice, inv_id)
    h.review_status = "passed_initial_check"
    db.commit()
    b3 = _create_batch(client, name="未退回历史")
    _upload(client, b3["id"], sample_pdfs(1))
    d3 = client.post(f"/api/v1/audit/{b3['id']}/start", json={"planner": "deterministic"}).json()
    assert "R301" in d3["record"]["summary"]["findings_by_rule"]


def test_export_keeps_review_status_and_sets_exported_at(client):
    b = _create_batch(client, name="导出不改状态")
    _upload(client, b["id"], sample_pdfs(1))
    inv_id = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]["id"]
    rec_id = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["record"]["id"]
    # 人工确认通过后导出，状态应保持“复核通过”，只新增导出时间
    client.post("/api/v1/reviews", json={"audit_record_id": rec_id, "invoice_id": inv_id, "reviewer": "李四", "decision": "confirmed"})
    before = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert before["review_status"] == "confirmed" and before["exported_at"] is None
    assert client.get(f"/api/v1/reports/{b['id']}/excel").status_code == 200
    after = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert after["review_status"] == "confirmed" and after["status_label"] == "人工复核通过"
    assert after["exported_at"] and after["exported_at"] != before["exported_at"]
    batch = next(x for x in client.get("/api/v1/batches").json() if x["id"] == b["id"])
    assert batch["status"] == "exported"
    # CSV 导出同样不把状态改成 exported
    assert client.get(f"/api/v1/reports/{b['id']}/csv").status_code == 200
    again = client.get(f"/api/v1/batches/{b['id']}").json()["invoices"][0]
    assert again["review_status"] == "confirmed" and again["exported_at"]


def test_dashboard_findings_by_rule_counts_latest_audit_only(client, db):
    b = _create_batch(client, note="出行")
    _add_invoice(db, b["id"], _data(buyer_tax_id=None))
    for _ in range(2):
        rec = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["record"]
    assert rec["summary"]["findings_by_rule"] == {"R102": 1}
    stats = client.get("/api/v1/dashboard/stats").json()
    assert stats["findings_by_rule"] == {"R102": 1}


def test_r508_split_detection_in_validate_batch_and_agent(client, db):
    b = _create_batch(client, name="拆票超限", note="出行")
    ids = []
    combos = [("300.00", "297.03", "2.97"), ("350.00", "346.53", "3.47"), ("420.00", "415.84", "4.16")]
    for i, (total, excl, tax) in enumerate(combos):
        inv = _add_invoice(db, b["id"], _data(
            invoice_number=f"2644200000000000010{i}", invoice_date=f"2026-05-0{i + 1}", total_amount=total,
            amount_excluding_tax=excl, tax_amount=tax, total_in_words=total,
            items=[{"name": "*汽油*95号汽油", "unit": "升", "quantity": "10", "amount": excl, "tax": tax}],
        ), file_name=f"split{i}.pdf")
        ids.append(inv.id)
    batch = db.get(ReimbursementBatch, b["id"])
    db.expire_all()
    batch = db.get(ReimbursementBatch, b["id"])
    out = svc.validate_batch(db, batch, svc.duplicate_check(db, batch))
    for inv_id in ids:
        assert "R508" in [f.rule_code for f in out[inv_id]]

    rec, run = agent_mod.run_audit(db, b["id"], planner="deterministic")
    assert rec.conclusion == "REVIEW_REQUIRED"
    assert rec.summary_json["findings_by_rule"] == {"R508": 3}
    assert rec.summary_json["needs_review"] == 3 and rec.summary_json["passed"] == 0
    detail = client.get(f"/api/v1/audit/batch/{b['id']}").json()
    f508 = [f for f in detail["findings"] if f["rule_code"] == "R508"]
    assert len(f508) == 3 and all(f["finding_level"] == "review" for f in f508)
    assert all("1000.00" in (f["evidence"].get("expected") or "") for f in f508)
    assert all("1070.00" in (f["evidence"].get("actual") or "") for f in f508)


def test_retry_low_confidence_tool_strategies_and_single_retry(db, monkeypatch):
    batch = ReimbursementBatch(name="重试批次", claim_date="2026-05-31")
    db.add(batch)
    db.flush()
    base = _data()
    low_conf = dict(base, field_confidence={k: 0.5 for k in base["field_confidence"]})
    inv_manual = _add_invoice(db, batch.id, low_conf, file_name="manual.pdf")
    inv_ok = _add_invoice(db, batch.id, dict(base, invoice_number="26442000000000000991",
                                              field_confidence={k: 0.5 for k in base["field_confidence"]}), file_name="ok.pdf")
    assert inv_ok.low_confidence_fields
    inv_diff = _add_invoice(db, batch.id, dict(base, invoice_number="26442000000000000992", total_amount="500.00",
                                               amount_excluding_tax="495.05", tax_amount="4.95", total_in_words="500.00"), file_name="diff.pdf")
    record = AuditRecord(batch_id=batch.id, status="running")
    db.add(record)
    db.flush()
    ctx = agent_mod.ToolContext(db, batch, record)

    with pytest.raises(ValueError):
        agent_mod._t_retry_low_confidence(ctx, {"invoice_id": inv_manual.id, "strategy": "bad"})
    with pytest.raises(ValueError):
        agent_mod._t_retry_low_confidence(ctx, {"invoice_id": 999999, "strategy": "manual"})

    r_manual = agent_mod._t_retry_low_confidence(ctx, {"invoice_id": inv_manual.id, "strategy": "manual"})
    assert r_manual["status"] == "manual" and "转人工" in r_manual["reason"]
    r_again = agent_mod._t_retry_low_confidence(ctx, {"invoice_id": inv_manual.id, "strategy": "manual"})
    assert r_again["status"] == "skipped" and "最多重试一次" in r_again["reason"]

    # 未配置备用读图模型：换模型策略转人工
    monkeypatch.setattr(agent_mod.get_settings(), "llm_vision_fallback_model", "")
    r_switch = agent_mod._t_retry_low_confidence(ctx, {"invoice_id": inv_diff.id, "strategy": "switch_vision_model"})
    # 注意 inv_diff 已被标记重试一次，先验证原因；另建一张验证换模型成功路径会超过一次限制，因此用独立上下文
    assert r_switch["status"] == "manual" and "LLM_VISION_FALLBACK_MODEL" in r_switch["reason"]

    # 模拟 300dpi 重新渲染 + 识别：一致则更新置信度，不一致则转人工且不覆盖字段
    ctx2 = agent_mod.ToolContext(db, batch, record)
    db.expire_all()
    fresh_ok = db.get(Invoice, inv_ok.id)
    fresh_diff = db.get(Invoice, inv_diff.id)
    conf_hi = {k: 0.99 for k in base["field_confidence"]}
    cand_ok = dict(base, invoice_number="26442000000000000991", field_confidence=conf_hi)
    cand_diff = dict(base, invoice_number="26442000000000000992", field_confidence=conf_hi)
    queue = iter([cand_ok, cand_diff])
    monkeypatch.setattr(P, "render_pdf_page_png", lambda path, page_no=0, dpi=150: b"png")
    monkeypatch.setattr(extractor, "extract_image", lambda img, mime="image/png", llm=None: {"ok": True, "needs_ocr": False, "data": next(queue)})

    r_ok = agent_mod._t_retry_low_confidence(ctx2, {"invoice_id": fresh_ok.id, "strategy": "rerender_300dpi"})
    assert r_ok["status"] == "retried" and r_ok["consistent"] is True and "重试确认了" in r_ok["reason"]
    db.refresh(fresh_ok)
    assert fresh_ok.low_confidence_fields == []

    r_bad = agent_mod._t_retry_low_confidence(ctx2, {"invoice_id": fresh_diff.id, "strategy": "rerender_300dpi"})
    assert r_bad["status"] == "manual" and r_bad["consistent"] is False and "不一致" in r_bad["reason"]
    assert r_bad["diff_fields"] and "total_amount" in r_bad["diff_fields"]
    db.refresh(fresh_diff)
    assert fresh_diff.total_amount == "500.00"
    # 每张最多一次：成功或转人工后都不再重试
    assert agent_mod._t_retry_low_confidence(ctx2, {"invoice_id": fresh_ok.id, "strategy": "manual"})["status"] == "skipped"


def test_retry_missing_fields_keeps_original_values(db, monkeypatch):
    """重试只读回部分字段时，只确认一致的低置信度字段，缺失字段、明细、费用类型和人工结论保持原值。"""
    batch = ReimbursementBatch(name="缺字段重试批次", claim_date="2026-05-31")
    db.add(batch)
    db.flush()
    base = _data()
    low_conf = {k: 0.5 for k in base["field_confidence"]}
    added = _add_invoice(db, batch.id, dict(base, field_confidence=low_conf), file_name="partial.pdf")
    db.expire_all()
    inv = db.get(Invoice, added.id)
    orig_fields = {f: getattr(inv, f) for f in (*extractor.TEXT_FIELDS, *extractor.AMOUNT_FIELDS)}
    orig_words, orig_items, orig_type = inv.total_in_words, list(inv.items_json), inv.expense_type
    assert inv.low_confidence_fields
    record = AuditRecord(batch_id=batch.id, status="running")
    db.add(record)
    db.flush()
    ctx = agent_mod.ToolContext(db, batch, record)

    # 重试结果只读出 invoice_number 且与当前值一致、置信度达标；其余字段和明细均未读出
    partial = {"invoice_number": base["invoice_number"], "field_confidence": {"invoice_number": 0.99}, "parse_source": "ocr"}
    monkeypatch.setattr(P, "render_pdf_page_png", lambda path, page_no=0, dpi=150: b"png")
    monkeypatch.setattr(extractor, "extract_image", lambda img, mime="image/png", llm=None: {"ok": True, "needs_ocr": False, "data": partial})
    r = agent_mod._t_retry_low_confidence(ctx, {"invoice_id": inv.id, "strategy": "rerender_300dpi"})
    assert r["status"] == "manual" and "重试确认了 1 个字段" in r["reason"]

    db.expire_all()
    fresh = db.get(Invoice, inv.id)
    for f, v in orig_fields.items():
        assert getattr(fresh, f) == v
    assert fresh.total_in_words == orig_words and list(fresh.items_json) == orig_items
    assert fresh.expense_type == orig_type and fresh.manual_decision is None
    assert fresh.review_status == "pending_confirmation"
    assert "invoice_number" not in fresh.low_confidence_fields and "total_amount" in fresh.low_confidence_fields
    row = next(f for f in fresh.fields if f.field_name == "invoice_number")
    assert row.confidence == 0.99 and row.needs_review is False


def test_legacy_database_gets_new_columns(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE invoices (id INTEGER PRIMARY KEY, file_name TEXT)"))
    _ensure_columns(eng)
    with eng.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(invoices)")).fetchall()}
    assert {"total_in_words", "manual_decision", "manual_rule_codes", "exported_at"} <= cols


def _low():
    return {k: 0.5 for k in _data()["field_confidence"]}


def _fake_retry(monkeypatch, data):
    monkeypatch.setattr(P, "render_pdf_page_png", lambda path, page_no=0, dpi=150: b"png")
    monkeypatch.setattr(extractor, "extract_image",
                        lambda img, mime="image/png", llm=None: {"ok": True, "data": data})


def test_retry_keeps_values_when_fields_missing(client, db, monkeypatch):
    b = _create_batch(client)
    inv = _add_invoice(db, b["id"], _data(field_confidence=_low()))
    before = (inv.seller_name, inv.total_amount, inv.items_json, inv.expense_type)
    _fake_retry(monkeypatch, {"invoice_number": inv.invoice_number,
                              "field_confidence": {"invoice_number": 0.99}})
    batch = db.get(ReimbursementBatch, b["id"])
    record = AuditRecord(batch_id=batch.id, status="running")
    db.add(record)
    db.flush()
    r = agent_mod._t_retry_low_confidence(
        agent_mod.ToolContext(db, batch, record),
        {"invoice_id": inv.id, "strategy": "rerender_300dpi"})
    db.refresh(inv)
    assert r["status"] == "manual"
    assert (inv.seller_name, inv.total_amount, inv.items_json, inv.expense_type) == before
    assert "invoice_number" not in inv.low_confidence_fields
    assert "total_amount" in inv.low_confidence_fields


def test_auto_retry_runs_before_validation(client, db, monkeypatch):
    b = _create_batch(client)
    _add_invoice(db, b["id"], _data(field_confidence=_low()))
    _fake_retry(monkeypatch, _data())
    run = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["run"]
    tools = [s["tool"] for s in run["steps"]]
    assert tools.count("retry_low_confidence") == 1
    assert tools.index("retry_low_confidence") < tools.index("validate_invoice")


def test_rejected_invoice_is_not_retried(client, db):
    b = _create_batch(client)
    inv = _add_invoice(db, b["id"], _data(field_confidence=_low()))
    inv.manual_decision = "rejected"
    db.commit()
    run = client.post(f"/api/v1/audit/{b['id']}/start", json={"planner": "deterministic"}).json()["run"]
    assert "retry_low_confidence" not in [s["tool"] for s in run["steps"]]
