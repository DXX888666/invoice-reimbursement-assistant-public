"""发票字段抽取评测：用 21 张样例发票 PDF 与人工整理的《发票明细.xlsx》标准答案逐字段比对。

用法（在 backend 目录下）：
    python ../backend/scripts/eval_field_extraction.py                 # 规则解析（PDF 文字层 + 版式还原）
    python ../backend/scripts/eval_field_extraction.py --method llm    # 改用大模型抽取（需配置 LLM_API_KEY）
    python ../backend/scripts/eval_field_extraction.py --sample        # 额外输出每张发票的逐字段比对明细

输出：字段准确率表 + 费用类型准确率，写入 data/exports/eval/field_extraction_metrics.csv。
"""
from __future__ import annotations

import argparse
import csv
import sys
from decimal import Decimal
from pathlib import Path

import openpyxl

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.expense_classifier import classify  # noqa: E402
from app.services.extractor import extract_file  # noqa: E402

GT_TYPE_MAP = {"交通": "交通", "餐饮": "餐饮"}  # 标准答案中的发票类型 -> 系统费用类型


def load_ground_truth() -> dict[str, dict]:
    ws = openpyxl.load_workbook(PROJECT / "data" / "ground_truth" / "发票明细.xlsx").active
    gt = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[6] is None:
            continue
        gt[str(row[6])] = {
            "invoice_number": str(row[6]),
            "invoice_date": str(row[2]).replace("/", "-")[:10],
            "buyer_name": row[3],
            "seller_name": row[8],
            "amount_excluding_tax": Decimal(str(row[9])),
            "tax_amount": Decimal(str(row[10])),
            "total_amount": Decimal(str(row[11])),
            "expense_type": GT_TYPE_MAP.get(row[1], row[1]),
        }
    return gt


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--method", default="auto", choices=["auto", "llm"])
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--out", default=str(PROJECT / "data" / "exports" / "eval"))
    args = ap.parse_args()

    gt = load_ground_truth()
    fields = ["invoice_number", "invoice_date", "buyer_name", "seller_name", "amount_excluding_tax", "tax_amount", "total_amount", "expense_type"]
    correct = {f: 0 for f in fields}
    rows, details = [], []
    files = sorted((PROJECT / "data" / "invoices").glob("*.pdf"))
    for path in files:
        r = extract_file(str(path), "pdf", method=args.method)
        data = r.get("data") or {}
        number = data.get("invoice_number")
        truth = gt.get(str(number))
        pred = {
            "invoice_number": number,
            "invoice_date": data.get("invoice_date"),
            "buyer_name": data.get("buyer_name"),
            "seller_name": data.get("seller_name"),
            "amount_excluding_tax": data.get("amount_excluding_tax"),
            "tax_amount": data.get("tax_amount"),
            "total_amount": data.get("total_amount"),
            "expense_type": classify(data.get("items"), data.get("seller_name"))[0],
        }
        # 发票号码不在标准答案中时，按文件名中的金额和日期找不到对应项，记为整票错误
        if truth is None:
            truth = next((v for k, v in gt.items() if k == str(number)), None)
        for f in fields:
            ok = truth is not None and _eq(pred[f], truth.get(f))
            correct[f] += int(ok)
            if args.sample:
                details.append({"file": path.name, "field": f, "predicted": pred[f], "truth": truth.get(f) if truth else None, "ok": ok})
    n = len(files)
    for f in fields:
        rows.append({"method": args.method, "field": f, "correct": correct[f], "total": n, "accuracy": round(correct[f] / n, 4)})
        print(f"{args.method:5s} {f:24s} {correct[f]}/{n} = {correct[f] / n:.2%}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "field_extraction_metrics.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if details:
        with open(out / "field_extraction_details.csv", "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(details[0]))
            w.writeheader()
            w.writerows(details)
    print(f"已写入 {out / 'field_extraction_metrics.csv'}")


def _eq(pred, truth) -> bool:
    if truth is None:
        return False
    if isinstance(truth, Decimal):
        try:
            return Decimal(str(pred)) == truth
        except Exception:  # noqa: BLE001
            return False
    if pred is None:
        return False
    return str(pred).strip() == str(truth).strip()


if __name__ == "__main__":
    main()
