"""费用类型分类：以关键词规则为主，模型理解为辅（仅在规则无法判断且已配置模型时调用）。"""
from __future__ import annotations

RULES: list[tuple[str, list[str]]] = [
    ("住宿费", ["住宿", "住宿费", "客房", "酒店"]),
    ("餐饮", ["餐饮", "餐费", "饮食", "餐厅", "食品", "饮品", "宴"]),
    ("交通", ["汽油", "柴油", "成品油", "加油", "石油", "客运", "旅客运输", "铁路", "机票", "航空运输",
            "出租车", "网约车", "公交", "地铁", "通行费", "停车", "运输服务", "车票"]),
    ("会议费", ["会议", "会展", "会务"]),
    ("培训费", ["培训", "教育", "课程"]),
    ("办公费", ["办公", "文具", "打印", "复印", "纸张", "印刷"]),
    ("通讯费", ["通讯", "电信", "话费", "网络"]),
]

KEYWORDS_FOR_LLM = ["业务招待", "礼品", "娱乐", "旅游"]


def classify(items: list[dict] | None, seller_name: str | None = None, llm=None) -> tuple[str | None, str]:
    """返回 (费用类型, 判断来源)。"""
    text = " ".join(str(i.get("name") or "") for i in (items or []))
    for expense, keywords in RULES:
        if any(k in text for k in keywords):
            return expense, "rule"
    # 明细无法判断时，用销售方名称做兜底（置信度较低，交由规则引擎提示人工确认）
    seller = seller_name or ""
    for expense, keywords in RULES:
        if any(k in seller for k in keywords):
            return expense, "rule_seller"
    if llm is not None and getattr(llm, "configured", False) and text.strip():
        try:
            data = llm.extract_json(
                system="你是费用分类助手。只能从给定选项中选择一个费用类型，只输出 JSON：{\"expense_type\": \"...\"}。",
                user=f"可选类型：{', '.join(e for e, _ in RULES)}，其他。\n发票明细：{text}\n销售方：{seller}",
            )
            value = data.get("expense_type")
            if value in [e for e, _ in RULES] + ["其他"]:
                return value, "llm"
        except Exception:  # noqa: BLE001 - 模型失败时退回未分类
            pass
    return None, "unknown"
