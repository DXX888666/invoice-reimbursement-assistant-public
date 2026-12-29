"""Pydantic 数据模型：服务层、Agent 工具与 API 共用的接口契约。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InvoiceItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = ""
    spec: str | None = None
    unit: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    tax_rate: str | None = None
    tax: Decimal | None = None


class InvoiceData(BaseModel):
    """发票结构化数据。字段缺失用 None 表示，由规则引擎区分“票种不适用”和“识别失败”。"""

    invoice_type: str | None = None
    invoice_code: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    buyer_name: str | None = None
    buyer_tax_id: str | None = None
    seller_name: str | None = None
    seller_tax_id: str | None = None
    amount_excluding_tax: Decimal | None = None
    tax_amount: Decimal | None = None
    total_amount: Decimal | None = None
    currency: str = "CNY"
    expense_type: str | None = None
    items: list[InvoiceItem] = Field(default_factory=list)
    field_confidence: dict[str, float] = Field(default_factory=dict)
    low_confidence_fields: list[str] = Field(default_factory=list)
    parse_source: str = "pdf_text"
    notes: list[str] = Field(default_factory=list)

    KEY_FIELDS: ClassVar[tuple[str, ...]] = (
        "invoice_number",
        "invoice_date",
        "buyer_name",
        "seller_name",
        "total_amount",
    )


class RuleFinding(BaseModel):
    """单条规则命中。异常说明只锚定到：发票、规则编号、字段、当前值 / 期望值、处理建议。"""

    rule_code: str
    category: str = ""
    severity: Literal["block", "warn", "review", "info"] = "warn"
    title: str
    description: str
    field: str | None = None
    expected: Any = None
    actual: Any = None
    suggested_action: str = ""
    needs_review: bool = False


# --------------------------------------------------------------------------- API
class BatchCreate(BaseModel):
    name: str
    applicant: str = ""
    department: str = ""
    applicant_category: str = "其他人员"
    reimbursing_entity: str = ""
    entity_tax_id: str = ""
    expense_type: str = ""
    period_start: date | None = None
    period_end: date | None = None
    claim_date: date | None = None
    note: str = ""


class BatchUpdate(BatchCreate):
    pass


class InvoiceFieldUpdate(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    expense_type: str | None = None
    note: str = ""


class InvoiceConfirmRequest(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    expense_type: str | None = None
    note: str = ""


class AuditStartRequest(BaseModel):
    task_text: str = ""
    planner: Literal["auto", "llm", "deterministic"] | None = None  # 留空按配置 AGENT_PLANNER


class ReviewCreate(BaseModel):
    audit_record_id: int | None = None
    invoice_id: int
    reviewer: str = Field(..., min_length=1, description="复核人（必填）")
    decision: Literal["confirmed", "rejected", "false_positive"] = "confirmed"
    note: str = ""
    field_changes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("reviewer")
    @classmethod
    def _reviewer_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("复核人不能为空")
        return v
