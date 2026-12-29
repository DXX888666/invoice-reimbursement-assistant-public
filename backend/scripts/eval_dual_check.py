"""图片发票双路识别评测：OCR 规则解析 vs 多模态模型读图 vs 交叉核对后的结果。

做法：把 21 张样例发票 PDF 渲染成图片（模拟拍照 / 扫描件），分别用两路识别，
再与《发票明细.xlsx》标准答案逐字段比对，统计每一路的准确率、两路一致率、
不一致字段的数量，以及“两路一致但都错”的字段数（交叉核对发现不了的情况）。

用法（在 backend 目录下，需已安装 rapidocr_onnxruntime 并在 .env 配置模型）：
    python scripts/eval_dual_check.py [--dpi 150] [--limit 5]

输出：data/exports/eval/dual_check_metrics.csv、dual_check_details.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

import pymupdf

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.core.llm import LLMClient, LLMError  # noqa: E402
from app.services import dual_check, invoice_parser as P, llm_extractor, ocr_engine  # noqa: E402
from scripts.eval_field_extraction import _eq, load_ground_truth  # noqa: E402

FIELDS = ["invoice_number", "invoice_date", "buyer_name", "seller_name", "amount_excluding_tax", "tax_amount", "total_amount"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--limit", type=int, default=0, help="只评测前 N 张（调试用）")
    args = ap.parse_args()

    llm = LLMClient()
    if not llm.configured:
        sys.exit("未配置模型：请在 .env 填写 LLM_API_KEY / LLM_MODEL")
    if not ocr_engine.available():
        sys.exit("未安装 OCR：pip install rapidocr_onnxruntime")

    gt = load_ground_truth()
    files = sorted((PROJECT / "data" / "invoices").glob("*.pdf"))
    files = files[: args.limit] if args.limit else files
    details: list[dict] = []
    t0 = time.time()
    ocr_fail = llm_fail = 0
    for path in files:
        doc = pymupdf.open(path)
        # 用文字层确定该文件对应的标准答案（文字层解析已验证 21/21 正确）
        truth_no = P.parse_invoice_pdf(str(path))["data"]["invoice_number"]
        truth = gt[str(truth_no)]
        png = doc[0].get_pixmap(dpi=args.dpi).tobytes("png")

        ocr_data = None
        try:
            r = P.parse_ocr_image(png)
            ocr_data = r["data"] if r["ok"] else None
        except Exception:  # noqa: BLE001
            pass
        ocr_fail += ocr_data is None

        llm_data = None
        try:
            llm_data = llm_extractor.extract_from_image(llm, png)
        except LLMError:
            pass
        llm_fail += llm_data is None

        merged = dual_check.merge(ocr_data, llm_data)
        for f in FIELDS:
            v_o = dual_check.normalize_field(f, (ocr_data or {}).get(f))
            v_l = dual_check.normalize_field(f, (llm_data or {}).get(f))
            v_m = merged[f]
            both = v_o is not None and v_l is not None
            details.append(
                {
                    "file": path.name,
                    "field": f,
                    "truth": str(truth.get(f)),
                    "ocr": v_o,
                    "llm": v_l,
                    "merged": v_m,
                    "ocr_ok": _eq(v_o, truth.get(f)),
                    "llm_ok": _eq(v_l, truth.get(f)),
                    "merged_ok": _eq(v_m, truth.get(f)),
                    "both_present": both,
                    "agree": both and v_o == v_l,
                    "mismatch": both and v_o != v_l,
                    "agree_but_wrong": both and v_o == v_l and not _eq(v_o, truth.get(f)),
                    "mismatch_flagged": f in merged["field_notes"],
                }
            )
        dc = merged["dual_check"]
        print(f"{path.name}: OCR {'ok' if ocr_data else 'FAIL'} | 模型 {'ok' if llm_data else 'FAIL'} | 一致 {len(dc['agreed'])} 不一致 {len(dc['mismatched'])}")

    n = len(details)
    d = details
    both = [x for x in d if x["both_present"]]
    metrics = [
        {"metric": "发票数", "value": len(files)},
        {"metric": "OCR 整票失败数", "value": ocr_fail},
        {"metric": "模型整票失败数", "value": llm_fail},
        {"metric": "比对字段数", "value": n},
        {"metric": "OCR 字段准确率", "value": rate(d, "ocr_ok")},
        {"metric": "模型字段准确率", "value": rate(d, "llm_ok")},
        {"metric": "交叉核对后字段准确率", "value": rate(d, "merged_ok")},
        {"metric": "两路都有值的字段数", "value": len(both)},
        {"metric": "两路一致率", "value": rate(both, "agree")},
        {"metric": "不一致字段数", "value": sum(x["mismatch"] for x in d)},
        {"metric": "不一致且已标记待复核", "value": sum(x["mismatch"] and x["mismatch_flagged"] for x in d)},
        {"metric": "不一致字段中保留值正确的比例", "value": rate([x for x in d if x["mismatch"]], "merged_ok")},
        {"metric": "两路一致但都错的字段数", "value": sum(x["agree_but_wrong"] for x in d)},
        {"metric": "总耗时（秒）", "value": round(time.time() - t0, 1)},
    ]
    for f in FIELDS:
        sub = [x for x in d if x["field"] == f]
        metrics.append({"metric": f"准确率 {f}", "value": f"OCR {rate(sub, 'ocr_ok')} | 模型 {rate(sub, 'llm_ok')} | 核对后 {rate(sub, 'merged_ok')}"})
    for m in metrics:
        print(f"{m['metric']}: {m['value']}")

    out = PROJECT / "data" / "exports" / "eval"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "dual_check_metrics.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["metric", "value"])
        w.writeheader()
        w.writerows(metrics)
    with open(out / "dual_check_details.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(details[0]))
        w.writeheader()
        w.writerows(details)
    print(f"已写入 {out / 'dual_check_metrics.csv'}")


def rate(rows: list[dict], key: str) -> str:
    return f"{sum(1 for x in rows if x[key])}/{len(rows)}" if rows else "-"


if __name__ == "__main__":
    main()
