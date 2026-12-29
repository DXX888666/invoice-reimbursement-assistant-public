"""ORM 模型。金额统一用规范化的十进制字符串存储，避免浮点精度问题。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.database import Base


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ReimbursementBatch(Base):
    __tablename__ = "reimbursement_batches"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str]
    applicant: Mapped[str] = mapped_column(default="")
    department: Mapped[str] = mapped_column(default="")
    applicant_category: Mapped[str] = mapped_column(default="其他人员")  # 用于匹配差旅等标准
    reimbursing_entity: Mapped[str] = mapped_column(default="")  # 报销主体（发票购买方应与之一致）
    entity_tax_id: Mapped[str] = mapped_column(default="")
    expense_type: Mapped[str] = mapped_column(default="")  # 批次报销类型
    period_start: Mapped[str | None] = mapped_column(default=None)
    period_end: Mapped[str | None] = mapped_column(default=None)
    claim_date: Mapped[str | None] = mapped_column(default=None)  # 报销日期，报销时限以它为基准；为空取审核当天
    status: Mapped[str] = mapped_column(default="created")  # created | reviewing | audited | exported
    note: Mapped[str] = mapped_column(default="")
    created_at: Mapped[str] = mapped_column(default=now_iso)

    invoices: Mapped[list["Invoice"]] = relationship(back_populates="batch", cascade="all, delete-orphan")
    audit_records: Mapped[list["AuditRecord"]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("reimbursement_batches.id"))
    file_name: Mapped[str]
    stored_path: Mapped[str]
    file_sha256: Mapped[str] = mapped_column(default="")
    file_type: Mapped[str] = mapped_column(default="pdf")  # pdf | image
    source: Mapped[str] = mapped_column(default="")  # pdf_text | llm_text | llm_vision | manual

    invoice_type: Mapped[str | None] = mapped_column(default=None)
    invoice_code: Mapped[str | None] = mapped_column(default=None)
    invoice_number: Mapped[str | None] = mapped_column(default=None)
    invoice_date: Mapped[str | None] = mapped_column(default=None)  # YYYY-MM-DD
    buyer_name: Mapped[str | None] = mapped_column(default=None)
    buyer_tax_id: Mapped[str | None] = mapped_column(default=None)
    seller_name: Mapped[str | None] = mapped_column(default=None)
    seller_tax_id: Mapped[str | None] = mapped_column(default=None)
    amount_excluding_tax: Mapped[str | None] = mapped_column(default=None)  # Decimal 字符串
    tax_amount: Mapped[str | None] = mapped_column(default=None)
    total_amount: Mapped[str | None] = mapped_column(default=None)
    total_in_words: Mapped[str | None] = mapped_column(default=None)  # 大写金额折算值（Decimal 字符串），用于 R203 大小写核对
    currency: Mapped[str] = mapped_column(default="CNY")
    expense_type: Mapped[str | None] = mapped_column(default=None)
    expense_source: Mapped[str] = mapped_column(default="")  # 规则分类 / 模型分类 / 人工
    items_json: Mapped[list] = mapped_column(JSON, default=list)

    parse_status: Mapped[str] = mapped_column(default="uploaded")  # uploaded | processing | parsed | failed | unsupported
    parse_error: Mapped[str | None] = mapped_column(default=None)
    review_status: Mapped[str] = mapped_column(default="uploaded")  # 状态机：uploaded/pending_confirmation/reviewing/
    #   passed_initial_check/needs_review/flagged/confirmed/rejected/exported
    risk_level: Mapped[str | None] = mapped_column(default=None)  # low | medium | high
    risk_score: Mapped[int | None] = mapped_column(default=None)
    low_confidence_fields: Mapped[list] = mapped_column(JSON, default=list)
    # 人工复核结论与当时命中的规则编号：字段未变且重新预审无新增规则时沿用人工结论
    manual_decision: Mapped[str | None] = mapped_column(default=None)
    manual_rule_codes: Mapped[list] = mapped_column(JSON, default=list)
    exported_at: Mapped[str | None] = mapped_column(default=None)  # 最近一次导出时间，不改写校验状态
    created_at: Mapped[str] = mapped_column(default=now_iso)
    confirmed_at: Mapped[str | None] = mapped_column(default=None)
    confirmed_by: Mapped[str | None] = mapped_column(default=None)

    batch: Mapped[ReimbursementBatch] = relationship(back_populates="invoices")
    fields: Mapped[list["InvoiceField"]] = relationship(back_populates="invoice", cascade="all, delete-orphan")


class InvoiceField(Base):
    __tablename__ = "invoice_fields"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"))
    field_name: Mapped[str]
    value: Mapped[str | None] = mapped_column(default=None)
    confidence: Mapped[float] = mapped_column(default=0.0)
    source: Mapped[str] = mapped_column(default="pdf_text")
    needs_review: Mapped[bool] = mapped_column(default=False)
    note: Mapped[str] = mapped_column(default="")

    invoice: Mapped[Invoice] = relationship(back_populates="fields")


class AuditRecord(Base):
    __tablename__ = "audit_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("reimbursement_batches.id"))
    status: Mapped[str] = mapped_column(default="running")  # running | completed | failed
    conclusion: Mapped[str] = mapped_column(default="UNDETERMINED")  # PASS | REVIEW_REQUIRED | UNDETERMINED | FAILED
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at: Mapped[str] = mapped_column(default=now_iso)
    finished_at: Mapped[str | None] = mapped_column(default=None)

    batch: Mapped[ReimbursementBatch] = relationship(back_populates="audit_records")
    findings: Mapped[list["AuditFinding"]] = relationship(back_populates="audit_record", cascade="all, delete-orphan")
    agent_runs: Mapped[list["AgentRun"]] = relationship(back_populates="audit_record", cascade="all, delete-orphan")
    reviews: Mapped[list["ManualReview"]] = relationship(back_populates="audit_record", cascade="all, delete-orphan")


class AuditFinding(Base):
    __tablename__ = "audit_findings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    audit_record_id: Mapped[int] = mapped_column(ForeignKey("audit_records.id"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"), nullable=True)
    rule_code: Mapped[str]
    category: Mapped[str] = mapped_column(default="")  # field | amount | duplicate | date | reimbursement
    finding_level: Mapped[str] = mapped_column(default="warning")  # info | review | warning | error
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    suggested_action: Mapped[str] = mapped_column(default="")
    needs_review: Mapped[bool] = mapped_column(default=False)
    resolved: Mapped[bool] = mapped_column(default=False)
    explanation_source: Mapped[str] = mapped_column(default="template")  # template | llm
    created_at: Mapped[str] = mapped_column(default=now_iso)

    audit_record: Mapped[AuditRecord] = relationship(back_populates="findings")


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    audit_record_id: Mapped[int | None] = mapped_column(ForeignKey("audit_records.id"), nullable=True)
    batch_id: Mapped[int | None] = mapped_column(default=None)
    task_text: Mapped[str]
    planner: Mapped[str] = mapped_column(default="deterministic")  # deterministic | llm
    status: Mapped[str] = mapped_column(default="running")  # running | success | failed
    started_at: Mapped[str] = mapped_column(default=now_iso)
    finished_at: Mapped[str | None] = mapped_column(default=None)
    summary: Mapped[str] = mapped_column(default="")

    audit_record: Mapped[AuditRecord | None] = relationship(back_populates="agent_runs")
    tool_calls: Mapped[list["AgentToolCall"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="AgentToolCall.step_no"
    )


class AgentToolCall(Base):
    __tablename__ = "agent_tool_calls"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id"))
    step_no: Mapped[int]
    tool_name: Mapped[str]
    input_summary: Mapped[str] = mapped_column(default="")
    output_summary: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="success")  # success | failed
    error: Mapped[str | None] = mapped_column(default=None)
    duration_ms: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[str] = mapped_column(default=now_iso)

    run: Mapped[AgentRun] = relationship(back_populates="tool_calls")


class ManualReview(Base):
    __tablename__ = "manual_reviews"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    audit_record_id: Mapped[int] = mapped_column(ForeignKey("audit_records.id"))
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"))
    reviewer: Mapped[str] = mapped_column(default="")
    decision: Mapped[str] = mapped_column(default="confirmed")  # confirmed | rejected | false_positive
    note: Mapped[str] = mapped_column(default="")
    field_changes_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(default=now_iso)

    audit_record: Mapped[AuditRecord] = relationship(back_populates="reviews")
