"""电子发票 PDF 解析。

策略：PDF 文字层优先，按坐标还原版式（购买方/销售方分栏、明细表列对齐），再用确定性规则校验
（金额 + 税额 = 价税合计、大写金额与小写一致、纳税人识别号校验位、明细合计）。
每一步校验结果都会影响字段置信度；置信度低的关键字段由上层标记待复核，而不是静默进入下游。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import pymupdf

CN_DIGIT = {"零": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6, "柒": 7, "捌": 8, "玖": 9}
FIELD_LABEL = {"buyer_tax_id": "购买方纳税人识别号", "seller_tax_id": "销售方纳税人识别号"}
CN_UNIT = {"拾": 10, "佰": 100, "仟": 1000}
CN_BIG = {"万": 10000, "亿": 100000000}
CN_UPPER_RE = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整]{3,}")

TAX_ID_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"
TAX_ID_WEIGHTS = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]

INVOICE_TYPE_RE = re.compile(
    r"电子发票[（(][^）)]{2,8}[）)]|增值税(?:电子)?(?:专用|普通)发票|通行费发票|定额发票"
    r"|航空运输电子客票行程单|铁路电子客票|出租车发票|客运发票|机动车销售统一发票"
)
AMOUNT_RE = re.compile(r"[¥￥]\s*([0-9,]+\.\d{2})")
DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
NUMBER_RE = re.compile(r"(?<!\d)(\d{20})(?!\d)")
TAX_ID_RE = re.compile(r"^[0-9A-Z]{18}$")
LABEL_WORDS = {"购", "买", "方", "信", "息", "销", "售", "名称", "名称："}

ITEM_HEADERS = [
    ("项目名称", "name"),
    ("规格型号", "spec"),
    ("单位", "unit"),
    ("数量", "quantity"),
    ("单价", "unit_price"),
    ("金额", "amount"),
    ("税率", "tax_rate"),
    ("税额", "tax"),
]


def normalize_text(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        d = Decimal(str(value).replace(",", "").replace("¥", "").replace("￥", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def cn_amount_to_decimal(s: str) -> Decimal | None:
    """中文大写金额 -> Decimal。支持 元/圆、角、分、整。"""
    s = normalize_text(s).replace("圆", "元").replace("整", "")
    if "元" in s:
        int_part, frac = s.split("元", 1)
    else:
        int_part, frac = s, ""
    int_part = int_part.strip()
    total, section, num = 0, 0, 0
    for ch in int_part:
        if ch in CN_DIGIT:
            num = CN_DIGIT[ch]
        elif ch in CN_UNIT:
            section += (num or 0) * CN_UNIT[ch]
            num = 0
        elif ch in CN_BIG:
            section = (section + num) * CN_BIG[ch]
            total += section
            section, num = 0, 0
        else:
            return None
    total += section + num
    jiao = fen = 0
    m = re.search(r"([零壹贰叁肆伍陆柒捌玖])角", frac)
    if m:
        jiao = CN_DIGIT[m.group(1)]
    m = re.search(r"([零壹贰叁肆伍陆柒捌玖])分", frac)
    if m:
        fen = CN_DIGIT[m.group(1)]
    return Decimal(total) + Decimal(jiao) / 10 + Decimal(fen) / 100


def tax_id_checksum_valid(code: str) -> bool | None:
    """GB 32100-2015 统一社会信用代码校验位。格式不符返回 None。"""
    code = (code or "").strip().upper()
    if len(code) != 18 or any(c not in TAX_ID_CHARS for c in code):
        return None
    total = sum(TAX_ID_CHARS.index(c) * w for c, w in zip(code[:17], TAX_ID_WEIGHTS))
    check = 31 - total % 31
    if check == 31:
        check = 0
    return TAX_ID_CHARS[check] == code[17]


# --------------------------------------------------------------------------- 版式还原
def _group_lines(words: list, tol: float = 4.0) -> list[dict]:
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines: list[dict] = []
    for w in words:
        yc = (w[1] + w[3]) / 2
        if lines and abs(lines[-1]["yc"] - yc) <= tol:
            lines[-1]["words"].append(w)
        else:
            lines.append({"yc": yc, "words": [w]})
    for ln in lines:
        ln["words"].sort(key=lambda w: w[0])
    return lines


def _line_text(line: dict) -> str:
    return "".join(w[4] for w in line["words"]).replace(" ", "")


# --------------------------------------------------------------------------- 票据类型边界
DOC_KIND_INVOICE = "invoice"
DOC_KIND_AIR = "air_ticket"
DOC_KIND_TRAIN = "train_ticket"
DOC_KIND_OTHER = "unknown"

TRAIN_MARKERS = ("铁路电子客票", "中国铁路", "铁路客票", "车次", "检票口", "二等座", "一等座", "商务座", "硬卧", "软卧", "高铁", "动车")
AIR_MARKERS = ("航空运输电子客票行程单", "电子客票行程单", "民航发展基金", "燃油附加费", "航班号", "承运人", "座位等级", "客票级别", "行程单")
INVOICE_MARKERS = ("增值税", "发票号码", "纳税人识别号", "价税合计")


def looks_like_invoice(text: str) -> bool:
    """是否具备增值税发票 / 数电票的基本要素（发票号码、价税合计、税号等）。"""
    t = normalize_text(text or "")
    if "发票号码" in t and any(k in t for k in ("价税合计", "纳税人识别号", "税额", "税率", "发票")):
        return True
    return ("增值税" in t and "发票" in t) or ("电子发票" in t and ("价税合计" in t or "发票号码" in t))


def detect_document_kind(text: str) -> str:
    """在进入字段解析前先判定票据类型，非增值税发票的票据走显式的不支持路径，而不是硬解析出残缺字段。

    优先级：航空行程单 / 铁路客票（即使版式里出现“电子发票（铁路电子客票）”也按铁路票处理）→
    含发票要素的增值税发票 / 数电票 → 其他无法识别文档。
    """
    t = normalize_text(text or "")
    if any(k in t for k in AIR_MARKERS):
        return DOC_KIND_AIR
    if any(k in t for k in TRAIN_MARKERS):
        return DOC_KIND_TRAIN
    if looks_like_invoice(t):
        return DOC_KIND_INVOICE
    return DOC_KIND_OTHER


def unsupported_message(kind: str) -> str:
    if kind == DOC_KIND_AIR:
        return (
            "该文件为航空运输电子客票行程单（飞机票），不属于增值税发票，当前系统仅预审增值税电子发票 / 数电票；"
            "请按差旅费报销流程人工处理，或补充对应增值税发票后再提交，本张不计入通过统计。"
        )
    if kind == DOC_KIND_TRAIN:
        return (
            "该文件为铁路电子客票 / 高铁票，不属于增值税发票，当前系统仅预审增值税电子发票 / 数电票；"
            "请按差旅费报销流程人工处理，或补充对应增值税发票后再提交，本张不计入通过统计。"
        )
    return (
        "文件内容不像增值税发票（未找到发票号码、价税合计、纳税人识别号等发票要素），当前系统仅支持增值税电子发票 / 数电票；"
        "请确认上传的文件是否正确，或将该文件转人工处理。"
    )


def _unsupported(text: str, raw_text: str = "") -> dict:
    kind = detect_document_kind(text)
    return {"ok": False, "needs_ocr": False, "unsupported": True, "doc_type": kind, "error": unsupported_message(kind), "raw_text": raw_text}


def _parse_parties(words: list, page_width: float, top_y: float, bottom_y: float) -> dict:
    """购买方在左半栏、销售方在右半栏。"""
    region = [w for w in words if top_y - 2 <= (w[1] + w[3]) / 2 < bottom_y - 2]
    left = [w for w in region if (w[0] + w[2]) / 2 < page_width / 2]
    right = [w for w in region if (w[0] + w[2]) / 2 >= page_width / 2]

    def pick(ws):
        tax_id, names = None, []
        for w in sorted(ws, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
            t = w[4].strip()
            if "统一社会" in t or "纳税人识别号" in t:
                m = re.search(r"[0-9A-Z]{17,18}", t)
                if m:
                    cand = m.group(0)
                    if len(cand) == 17:
                        # 部分版式文件把校验位单独排成一个字，需要向右侧相邻位置拼接
                        yc = (w[1] + w[3]) / 2
                        tail = next(
                            (
                                w2
                                for w2 in ws
                                if 0 <= w2[0] - w[2] <= 10 and abs((w2[1] + w2[3]) / 2 - yc) <= 8 and re.fullmatch(r"[0-9A-Z]", w2[4].strip())
                            ),
                            None,
                        )
                        if tail:
                            cand += tail[4].strip()
                    if len(cand) in (17, 18) and tax_id is None:
                        tax_id = cand
                continue
            if t in LABEL_WORDS or t.startswith(("下载次数",)):
                continue
            if t.startswith("名称"):
                t = re.sub(r"^名称[：:]?\s*", "", t)
            if not t:
                continue
            if TAX_ID_RE.match(t):
                if tax_id is None:
                    tax_id = t
            else:
                names.append(t)
        return tax_id, "".join(names)

    b_tax, b_name = pick(left)
    s_tax, s_name = pick(right)
    return {
        "buyer_name": b_name or None,
        "buyer_tax_id": b_tax,
        "seller_name": s_name or None,
        "seller_tax_id": s_tax,
    }


def _parse_items(words: list, page_width: float) -> tuple[list[dict], dict]:
    lines = _group_lines(words)
    header_idx = next((i for i, ln in enumerate(lines) if _line_text(ln).startswith("项目名称")), None)
    if header_idx is None:
        return [], {"items_confidence": 0.0, "items_note": "未找到明细表头"}
    header = lines[header_idx]
    hwords = header["words"]
    anchors: list[tuple[str, float]] = []
    i = 0
    while i < len(hwords):
        matched = False
        for key, col in ITEM_HEADERS:
            for k in (1, 2, 3):
                text = "".join(w[4] for w in hwords[i : i + k]).replace(" ", "")
                if text == key or (key == "税率" and text.startswith("税率")):
                    span = hwords[i : i + k]
                    anchors.append((col, (span[0][0] + span[-1][2]) / 2))
                    i += k
                    matched = True
                    break
            if matched:
                break
        i += 0 if matched else 1
    if not any(c == "amount" for c, _ in anchors):
        return [], {"items_confidence": 0.0, "items_note": "明细表头缺少金额列"}

    bottom = None
    for ln in lines[header_idx + 1 :]:
        txt = _line_text(ln)
        if "合计" in txt or "小写" in txt or "大写" in txt or any(w[4].startswith(("¥", "￥")) for w in ln["words"]):
            bottom = ln["yc"]
            break
    if bottom is None:
        return [], {"items_confidence": 0.0, "items_note": "未找到明细表结束位置"}

    rows: list[dict] = []
    for ln in lines[header_idx + 1 :]:
        if ln["yc"] >= bottom - 1:
            break
        row: dict[str, list[str]] = {}
        for w in ln["words"]:
            col = min(anchors, key=lambda a: abs((w[0] + w[2]) / 2 - a[1]))[0]
            row.setdefault(col, []).append(w[4])
        cells = {k: "".join(v) for k, v in row.items()}
        numeric = {}
        for col in ("quantity", "unit_price", "amount", "tax"):
            vals = [to_decimal(v) for v in row.get(col, [])]
            numeric[col] = next((v for v in reversed(vals) if v is not None), None)
        rate = next((v for v in row.get("tax_rate", []) if "%" in v), None) or next(
            (v for v in row.get("amount", []) if "%" in v), None
        )
        amount = numeric["amount"]
        if amount is None:
            # 没有金额的行视为上一条明细名称的换行
            name_frag = cells.get("name", "").strip()
            if name_frag and rows:
                rows[-1]["name"] = (rows[-1]["name"] + " " + name_frag).strip()
            continue
        rows.append(
            {
                "name": cells.get("name", "").strip(),
                "spec": cells.get("spec"),
                "unit": cells.get("unit"),
                "quantity": numeric["quantity"],
                "unit_price": numeric["unit_price"],
                "amount": amount,
                "tax_rate": rate,
                "tax": numeric["tax"],
            }
        )
    return rows, {"items_confidence": 0.9 if rows else 0.3, "items_note": "" if rows else "未解析到明细行"}


# --------------------------------------------------------------------------- 主入口
def parse_invoice_pdf(path: str) -> dict:
    """返回 dict：ok / needs_ocr / data(InvoiceData 兼容) / raw_text / error；
    非发票票据 / 损坏文件 / 加密文件返回 ok=False 与明确原因（unsupported=True 表示票种不支持）。"""
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001 - 损坏文件、伪装扩展名、空文件
        return {"ok": False, "needs_ocr": False, "error": f"无法打开 PDF：文件已损坏或不是有效的 PDF（{type(exc).__name__}），请重新导出后上传", "raw_text": ""}
    if getattr(doc, "needs_pass", False):
        return {"ok": False, "needs_ocr": False, "error": "PDF 已加密，无法读取；请去除密码保护后重新上传", "raw_text": ""}
    if len(doc) == 0:
        return {"ok": False, "needs_ocr": False, "error": "PDF 没有任何页面，无法识别", "raw_text": ""}
    page = doc[0]
    try:
        raw_text = normalize_text(page.get_text())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "needs_ocr": False, "error": f"PDF 文字层读取失败（{type(exc).__name__}），请重新导出后上传", "raw_text": ""}
    if len(raw_text.strip()) < 40:
        return {"ok": False, "needs_ocr": True, "error": "PDF 无有效文字层（扫描件），需要 OCR 或多模态模型", "raw_text": raw_text}
    kind = detect_document_kind(raw_text)
    if kind != DOC_KIND_INVOICE:
        return _unsupported(raw_text, raw_text)

    r = parse_words(page.get_text("words"), page.rect.width, raw_text)
    r["data"]["page_count"] = len(doc)
    return r


def parse_words(words: list, page_width: float, raw_text: str) -> dict:
    """按数电票版式从带坐标的词元中抽取字段。PDF 文字层与 OCR 结果共用这一套规则。"""
    lines = _group_lines(words)
    conf: dict[str, float] = {}
    notes: list[str] = []

    data: dict = {"currency": "CNY", "items": [], "notes": notes}

    # 票种
    m = INVOICE_TYPE_RE.search(raw_text)
    data["invoice_type"] = m.group(0) if m else None
    conf["invoice_type"] = 0.95 if m else 0.3

    # 发票号码
    numbers = NUMBER_RE.findall(raw_text)
    if len(numbers) == 1:
        data["invoice_number"], conf["invoice_number"] = numbers[0], 0.98
    elif numbers:
        label_pos = raw_text.find("发票号码")
        after = re.search(r"发票号码[：:]\s*(\d{8,20})", raw_text)
        data["invoice_number"] = after.group(1) if after else numbers[0]
        conf["invoice_number"] = 0.9 if after else 0.6
        notes.append("页面存在多个 20 位号码，已按标签位置选取")
    else:
        after = re.search(r"发票号码[：:]\s*(\d{8,20})", raw_text)
        data["invoice_number"] = after.group(1) if after else None
        conf["invoice_number"] = 0.85 if after else 0.0
    code = re.search(r"发票代码[：:]\s*(\d{10,12})", raw_text)
    data["invoice_code"] = code.group(1) if code else None

    # 开票日期
    dates = DATE_RE.findall(raw_text)
    if dates:
        y, mo, d = (int(x) for x in dates[0])
        try:
            data["invoice_date"] = date(y, mo, d).isoformat()
            conf["invoice_date"] = 0.97 if len(dates) == 1 else 0.7
        except ValueError:
            data["invoice_date"], conf["invoice_date"] = None, 0.2
            notes.append("日期文本无法解析为合法日期")
    else:
        data["invoice_date"], conf["invoice_date"] = None, 0.0

    # 金额：版式固定为「合计金额、合计税额、大写、小写合计」依次排列，以大写金额为锚点定位。
    amounts = [(m.start(), to_decimal(m.group(1))) for m in AMOUNT_RE.finditer(raw_text)]
    upper = CN_UPPER_RE.search(raw_text)
    upper_value = cn_amount_to_decimal(upper.group(0)) if upper else None
    idx_upper = upper.start() if upper else -1
    total = next((a for pos, a in amounts if idx_upper != -1 and pos > idx_upper), None)
    before = [a for pos, a in amounts if idx_upper == -1 or pos < idx_upper]
    if total is None and idx_upper == -1:
        idx_xiaoxie = raw_text.find("小写")
        total = next((a for pos, a in amounts if idx_xiaoxie != -1 and pos > idx_xiaoxie), None)
    amount_excl = before[-2] if len(before) >= 2 else None
    tax = before[-1] if before else None
    data["total_amount"] = total
    conf["total_amount"] = 0.95 if total is not None else 0.0
    if total is not None and upper_value is not None:
        if upper_value == total:
            conf["total_amount"] = 0.99
        else:
            conf["total_amount"] = 0.6
            notes.append(f"价税合计大写 {upper_value} 与小写 {total} 不一致")
    data["amount_excluding_tax"], data["tax_amount"] = amount_excl, tax
    conf["amount_excluding_tax"] = 0.9 if amount_excl is not None else 0.0
    conf["tax_amount"] = 0.9 if tax is not None else 0.0
    if total is not None and amount_excl is not None and tax is not None:
        if amount_excl + tax == total:
            conf["amount_excluding_tax"] = conf["tax_amount"] = 0.98
        else:
            conf["amount_excluding_tax"] = conf["tax_amount"] = min(conf["amount_excluding_tax"], 0.6)
            notes.append(f"金额 {amount_excl} + 税额 {tax} ≠ 价税合计 {total}")
    data["total_in_words"] = str(upper_value) if upper_value is not None else None

    # 购买方 / 销售方（按版式坐标）
    top = next((ln["yc"] for ln in lines if any(w[4] == "购" for w in ln["words"])), None)
    header_yc = next((ln["yc"] for ln in lines if _line_text(ln).startswith("项目名称")), None)
    if top is None:
        top = next((ln["yc"] for ln in lines if "名称" in _line_text(ln) and _line_text(ln).endswith("名称：")), None)
    if top is not None and header_yc is not None and header_yc > top:
        data.update(_parse_parties(words, page_width, top, header_yc))
    else:
        data.update({"buyer_name": None, "buyer_tax_id": None, "seller_name": None, "seller_tax_id": None})
    for key in ("buyer_name", "seller_name"):
        conf[key] = 0.9 if data.get(key) else 0.0
    for key in ("buyer_tax_id", "seller_tax_id"):
        value = data.get(key) or ""
        valid = tax_id_checksum_valid(value)
        if not value:
            conf[key] = 0.0
        elif len(value) != 18:
            conf[key] = 0.5
            notes.append(f"{FIELD_LABEL.get(key, key)}「{value}」不完整（文字层缺少校验位），待人工核对")
        else:
            conf[key] = 0.98 if valid else (0.6 if valid is None else 0.5)
            if valid is False:
                notes.append(f"{key} 校验位不正确")

    # 明细
    items, items_info = _parse_items(words, page_width)
    data["items"] = items
    if items:
        s = sum((i["amount"] or Decimal(0)) for i in items)
        if amount_excl is not None and s == amount_excl:
            conf["items"] = 0.95
        else:
            conf["items"] = 0.6
            notes.append(f"明细金额合计 {s} 与合计金额 {amount_excl} 不一致")
    else:
        conf["items"] = items_info["items_confidence"]

    data["field_confidence"] = conf
    data["parse_source"] = "pdf_text"
    return {"ok": True, "needs_ocr": False, "data": data, "raw_text": raw_text}


OCR_COL_KEYS = (
    ("项目名称", "name"),
    ("规格型号", "spec"),
    ("单位", "unit"),
    ("数量", "quantity"),
    ("单价", "unit_price"),
    ("金额", "amount"),
    ("税率", "tax_rate"),
    ("税额", "tax"),
)
OCR_NAME_RE = re.compile(r"^名[称稱][：:]?(.+)$")
OCR_TAX_ID_RE = re.compile(r"纳税人识别号[：:]?([0-9A-Z]{15,20})")
OCR_TOTAL_RE = re.compile(r"小写[）)]?[￥¥]([0-9,]+\.\d{2})")
OCR_NUMBER_RE = re.compile(r"发票号码[：:]?(\d{8,20})")


def _ocr_rows(lines: list[dict]) -> list[list[dict]]:
    """把 OCR 文本行按纵向位置聚成“表格行”。容差取行高中位数的 0.7 倍：同一行里数字比汉字矮，
    中心点会偏低或偏高，容差太紧会把一行拆成两行。"""
    if not lines:
        return []
    heights = sorted(max(p[1] for p in ln["box"]) - min(p[1] for p in ln["box"]) for ln in lines)
    tol = max(6.0, heights[len(heights) // 2] * 0.7)
    rows: list[list[dict]] = []
    for ln in lines:
        yc = sum(p[1] for p in ln["box"]) / 4
        if rows and abs(rows[-1][0]["_yc"] - yc) <= tol:
            rows[-1].append(ln)
        else:
            rows.append([dict(ln, _yc=yc)])
    return rows


def _row_text(row: list[dict]) -> str:
    return "".join(ln["text"].replace(" ", "") for ln in sorted(row, key=lambda ln: min(p[0] for p in ln["box"])))


def _cx(ln: dict) -> float:
    return sum(p[0] for p in ln["box"]) / 4


def _fix_ocr_tax_id(value: str, notes: list[str]) -> str:
    """OCR 容易把税号里的 0 认成 O（或反之）。若 18 位税号校验位不对，尝试逐位互换 0/O，
    恰好只有一种改法能通过校验时采纳，否则原样返回并留给人工核对。"""
    if len(value) == 18 and tax_id_checksum_valid(value) is not True:
        fixes = []
        for i, ch in enumerate(value):
            for alt in ("0", "O"):
                cand = value[:i] + alt + value[i + 1 :]
                if cand[i] != ch and tax_id_checksum_valid(cand) is True:
                    fixes.append(cand)
        if len(fixes) == 1:
            notes.append(f"税号 {value} 校验位不正确，已按校验规则纠正为 {fixes[0]}，请核对原件")
            return fixes[0]
    return value


def _ocr_split(ln: dict, anchors: list[tuple[str, float, float]], cols: tuple[str, ...]) -> list[tuple[str, str]]:
    """把一条横跨多列的 OCR 长文本按字符位置拆到各列（中日韩文字按全角、其余按半角估算宽度）。"""
    x0, x1 = min(p[0] for p in ln["box"]), max(p[0] for p in ln["box"])
    weights = [1.0 if ord(c) > 0x2E7F else 0.55 for c in ln["text"]]
    unit = (x1 - x0) / sum(weights)
    parts: list[tuple[str, str]] = []
    x = x0
    for ch, w in zip(ln["text"], weights):
        cx = x + w * unit / 2
        col = min((a for a in anchors if a[0] in cols), key=lambda a: abs(cx - a[1]))[0]
        if parts and parts[-1][0] == col:
            parts[-1] = (col, parts[-1][1] + ch)
        else:
            parts.append((col, ch))
        x += w * unit
    return parts


def parse_ocr_lines(lines: list[dict]) -> dict:
    """从 OCR 文本行中按数电票版式抽取字段。

    OCR 把“标签 + 值”合并为一行（如“名称：广州商学院”“（小写）￥197.92”），所以这里以行为单位、
    用标签正则定位，只有明细表需要借助行内坐标对齐表头。返回结构与 parse_words 一致。
    """
    lines = [ln for ln in lines if ln.get("text")]
    for ln in lines:
        ln["text"] = ln["text"].replace(" ", "")  # OCR 常在数字中间插入空格（“298. 02”）
    raw_text = "\n".join(ln["text"] for ln in lines)
    if len(raw_text.strip()) < 40:
        return {"ok": False, "needs_ocr": True, "error": "OCR 未识别出有效文本（图片可能模糊、反光、空白或不是票据），请重新拍摄或上传清晰原件", "raw_text": raw_text}
    kind = detect_document_kind(raw_text)
    if kind != DOC_KIND_INVOICE:
        return _unsupported(raw_text, raw_text)

    conf: dict[str, float] = {}
    notes: list[str] = []
    data: dict = {"currency": "CNY", "items": [], "notes": notes}
    rows = _ocr_rows(lines)
    width = max((max(p[0] for p in ln["box"]) for ln in lines), default=0.0)

    # 票种：标题常被拆成两行（“电子发”+“国（普通发票）”），正则未命中时按关键字兜底
    m = INVOICE_TYPE_RE.search(raw_text)
    if m:
        data["invoice_type"], conf["invoice_type"] = m.group(0), 0.95
    else:
        kind = "专用发票" if "专用发票" in raw_text else "普通发票"
        data["invoice_type"] = f"电子发票（{kind}）" if "发票" in raw_text else None
        conf["invoice_type"] = 0.7 if data["invoice_type"] else 0.3

    # 发票号码 / 开票日期
    m = OCR_NUMBER_RE.search(raw_text)
    data["invoice_number"] = m.group(1) if m else (NUMBER_RE.findall(raw_text) or [None])[0]
    conf["invoice_number"] = 0.98 if m else (0.7 if data["invoice_number"] else 0.0)
    dates = DATE_RE.findall(raw_text)
    data["invoice_date"] = None
    if dates:
        try:
            data["invoice_date"] = date(*(int(x) for x in dates[0])).isoformat()
        except ValueError:
            notes.append("日期文本无法解析为合法日期")
    conf["invoice_date"] = 0.97 if data["invoice_date"] else 0.0

    # 价税合计（小写）与大写
    total_row = next((i for i, r in enumerate(rows) if "小写" in _row_text(r)), None)
    m = OCR_TOTAL_RE.search(raw_text)
    total = to_decimal(m.group(1)) if m else None
    upper = None
    if total_row is not None:
        for r in rows[max(0, total_row - 1) : total_row + 2]:
            upper = next((x for ln in r if (x := CN_UPPER_RE.search(ln["text"]))), None)
            if upper:
                break
    upper_value = cn_amount_to_decimal(upper.group(0)) if upper else None
    data["total_amount"] = total
    conf["total_amount"] = 0.95 if total is not None else 0.0
    if total is not None and upper_value is not None:
        if upper_value == total:
            conf["total_amount"] = 0.99
        else:
            conf["total_amount"] = 0.7
            notes.append(f"价税合计大写 {upper_value} 与小写 {total} 不一致，请核对原件")
    data["total_in_words"] = str(upper_value) if upper_value is not None else None

    # 合计金额 / 合计税额：版式上位于“价税合计”行的上一行，且带货币符号；明细行里的金额不带符号
    amount_excl = tax = None
    if total_row is not None:
        for r in reversed(rows[:total_row]):
            r = sorted(r, key=lambda ln: min(p[0] for p in ln["box"]))
            vals = [to_decimal(x.group(1)) for ln in r for x in AMOUNT_RE.finditer(ln["text"])]
            if len(vals) >= 2:
                amount_excl, tax = vals[0], vals[1]
                break
    data["amount_excluding_tax"], data["tax_amount"] = amount_excl, tax
    conf["amount_excluding_tax"] = 0.9 if amount_excl is not None else 0.0
    conf["tax_amount"] = 0.9 if tax is not None else 0.0
    if total is not None and amount_excl is not None and tax is not None:
        if amount_excl + tax == total:
            conf["amount_excluding_tax"] = conf["tax_amount"] = 0.98
        else:
            conf["amount_excluding_tax"] = conf["tax_amount"] = min(conf["amount_excluding_tax"], 0.6)
            notes.append(f"金额 {amount_excl} + 税额 {tax} ≠ 价税合计 {total}")

    # 购买方 / 销售方：同一行左右两栏，各出现一次；按横向先后配对（左购买方、右销售方），
    # 不用页面中线划分——销售方栏的起始位置在不同版式里可能偏左。
    name_lines = sorted((ln for ln in lines if OCR_NAME_RE.match(ln["text"])), key=lambda ln: min(p[0] for p in ln["box"]))
    tax_lines = sorted((ln for ln in lines if OCR_TAX_ID_RE.search(ln["text"])), key=lambda ln: min(p[0] for p in ln["box"]))
    b, s = (name_lines + [None, None])[:2]
    data["buyer_name"] = OCR_NAME_RE.match(b["text"]).group(1) if b else None
    data["seller_name"] = OCR_NAME_RE.match(s["text"]).group(1) if s else None
    for key in ("buyer_name", "seller_name"):
        conf[key] = 0.9 if data.get(key) else 0.0
    bt, st = (tax_lines + [None, None])[:2]
    data["buyer_tax_id"] = _fix_ocr_tax_id(OCR_TAX_ID_RE.search(bt["text"]).group(1), notes) if bt else None
    data["seller_tax_id"] = _fix_ocr_tax_id(OCR_TAX_ID_RE.search(st["text"]).group(1), notes) if st else None
    for key in ("buyer_tax_id", "seller_tax_id"):
        value = data.get(key) or ""
        valid = tax_id_checksum_valid(value)
        if not value:
            conf[key] = 0.0
        elif len(value) != 18:
            conf[key] = 0.5
            notes.append(f"{FIELD_LABEL.get(key, key)}「{value}」不完整，待人工核对")
        else:
            conf[key] = 0.98 if valid else (0.6 if valid is None else 0.5)
            if valid is False:
                notes.append(f"{key} 校验位不正确")

    # 明细：以表头行各列的中心为锚点，行内文本按中心距离归列；最左侧文本若与“项目名称”左对齐则归入名称
    header_idx = next((i for i, r in enumerate(rows) if any("项目名称" in ln["text"] for ln in r)), None)
    if header_idx is not None:
        anchors = []
        for ln in rows[header_idx]:
            for key, col in OCR_COL_KEYS:
                if key in ln["text"]:
                    anchors.append((col, _cx(ln), min(p[0] for p in ln["box"])))
                    break
        name_x0 = next((a[2] for a in anchors if a[0] == "name"), None)
        end = total_row if total_row is not None else len(rows)
        for r in rows[header_idx + 1 : end]:
            row_text = _row_text(r)
            if "合计" in row_text or "价税" in row_text or "小写" in row_text:
                break
            r = sorted(r, key=lambda ln: min(p[0] for p in ln["box"]))
            # 带货币符号的是“合计”行的金额，不属于明细
            r = [ln for ln in r if not AMOUNT_RE.fullmatch(ln["text"])]
            cells: dict[str, list[str]] = {}
            for i, ln in enumerate(r):
                x0 = min(p[0] for p in ln["box"])
                x1 = max(p[0] for p in ln["box"])
                text_cols = ("name", "spec", "unit", "quantity")
                margin = max(12.0, width * 0.012)
                next_x0 = next((a[2] for a in sorted(anchors, key=lambda a: a[2]) if a[2] > name_x0 + 1), x1)
                # 从名称列起始、并延伸进右侧列的长文本，按字符位置拆分（名称列没有竖线，OCR 常把规格/单位并入名称）
                if i == 0 and name_x0 is not None and x0 < next_x0 - margin:
                    if x1 > next_x0 + margin:
                        for col, part in _ocr_split(ln, anchors, text_cols):
                            cells.setdefault(col, []).append(part)
                    else:
                        cells.setdefault("name", []).append(ln["text"])
                    continue
                col = min(anchors, key=lambda a: abs(_cx(ln) - a[1]))[0]
                cells.setdefault(col, []).append(ln["text"])
            # 表头漏识别（如“单价”）时，两个数字会挤进同一列：按左右顺序把多出的值溢出到右侧的空列
            numeric_cols = ("quantity", "unit_price", "amount", "tax")
            for j, col in enumerate(numeric_cols[:-1]):
                if len(cells.get(col, [])) > 1:
                    extra = cells[col].pop()
                    target = next((c for c in numeric_cols[j + 1 :] if not cells.get(c)), None)
                    if target:
                        cells.setdefault(target, []).insert(0, extra)
                    else:
                        cells[col].append(extra)
            cells = {k: "".join(v) for k, v in cells.items()}
            amount = to_decimal(cells.get("amount"))
            if amount is None:
                if cells.get("name") and data["items"] and "合计" not in cells["name"]:
                    data["items"][-1]["name"] += " " + cells["name"]
                continue
            data["items"].append(
                {
                    "name": cells.get("name", "").strip(),
                    "spec": cells.get("spec"),
                    "unit": cells.get("unit"),
                    "quantity": to_decimal(cells.get("quantity")),
                    "unit_price": to_decimal(cells.get("unit_price")),
                    "amount": amount,
                    "tax_rate": cells.get("tax_rate"),
                    "tax": to_decimal(cells.get("tax")),
                }
            )
    if data["items"]:
        s = sum((i["amount"] or Decimal(0)) for i in data["items"])
        if amount_excl is not None and s == amount_excl:
            conf["items"] = 0.95
        else:
            conf["items"] = 0.6
            notes.append(f"明细金额合计 {s} 与合计金额 {amount_excl} 不一致")
    else:
        conf["items"] = 0.0
        notes.append("未识别到明细行")

    data["field_confidence"] = conf
    data["parse_source"] = "ocr"
    return {"ok": True, "needs_ocr": False, "data": data, "raw_text": raw_text}


def parse_ocr_image(image) -> dict:
    """OCR 识别图片 / 扫描件发票，再按版式规则抽取字段。"""
    from app.services import ocr_engine

    if not ocr_engine.available():
        return {"ok": False, "needs_ocr": True, "error": "未安装 OCR 引擎（pip install rapidocr_onnxruntime）"}
    lines = ocr_engine.ocr_lines(image)
    r = parse_ocr_lines(lines)
    if r["ok"]:
        r["data"]["notes"].append("字段由 OCR 识别后按版式规则抽取")
        r["data"]["ocr_min_score"] = round(min((ln.get("score", 1.0) for ln in lines), default=0.0), 3)
    return r


def render_pdf_page_png(path: str, page_no: int = 0, dpi: int = 150) -> bytes:
    doc = pymupdf.open(path)
    pix = doc[page_no].get_pixmap(dpi=dpi)
    return pix.tobytes("png")


def parse_image_placeholder() -> dict:
    return {
        "ok": False,
        "needs_ocr": True,
        "error": "图片发票需要 OCR 或多模态模型；当前未配置。",
    }


def iso_today() -> date:
    return datetime.now().date()
