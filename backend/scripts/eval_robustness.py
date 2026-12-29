"""小样本鲁棒性补充评测（OCR 单路，确定性路径）。

把固定抽样的发票 PDF 渲染为 150 dpi 图片，再分别加入轻微退化（旋转 2°/5°、
高斯模糊 1.2、JPEG 质量 30），观察：
1. 7 个字段的抽取准确率如何下降；
2. 出错时系统是否通过“低置信度 / 字段缺失”显式提示，而不是以高置信度静默写错。

用法（在 backend 目录下）：
    python ../backend/scripts/eval_robustness.py [--limit 6] [--dpi 150]

输出：data/exports/eval/robustness_metrics.csv、robustness_details.csv
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
import time
from pathlib import Path

import pymupdf
from PIL import Image, ImageFilter

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services import dual_check, invoice_parser as P  # noqa: E402
from scripts.eval_field_extraction import _eq, load_ground_truth  # noqa: E402

FIELDS = ["invoice_number", "invoice_date", "buyer_name", "seller_name", "amount_excluding_tax", "tax_amount", "total_amount"]
THRESHOLD = 0.80
VARIANTS = ["clean", "rotate2", "rotate5", "blur1.2", "jpeg30"]


def degrade(img: Image.Image, kind: str) -> Image.Image:
    if kind == "clean":
        return img
    if kind == "rotate2":
        return img.rotate(2, expand=True, fillcolor=(255, 255, 255))
    if kind == "rotate5":
        return img.rotate(5, expand=True, fillcolor=(255, 255, 255))
    if kind == "blur1.2":
        return img.filter(ImageFilter.GaussianBlur(1.2))
    if kind == "jpeg30":
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=30)
        buf.seek(0)
        return Image.open(buf).convert("RGB")
    raise ValueError(kind)


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=6, help="抽样发票数（按文件名排序等间隔抽取，0 表示全部）")
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--out", default=str(PROJECT / "data" / "exports" / "eval"))
    args = ap.parse_args()

    gt = load_ground_truth()
    files = sorted((PROJECT / "data" / "invoices").glob("*.pdf"))
    if args.limit and args.limit > 0 and len(files) > args.limit:
        step = len(files) / args.limit
        files = [files[int(i * step)] for i in range(args.limit)]
    print(f"评测 {len(files)} 张发票 × {len(VARIANTS)} 种图像条件：{', '.join(VARIANTS)}")

    details: list[dict] = []
    t0 = time.time()
    for path in files:
        doc = pymupdf.open(path)
        base = Image.open(io.BytesIO(doc[0].get_pixmap(dpi=args.dpi).tobytes("png"))).convert("RGB")
        truth_no = P.parse_invoice_pdf(str(path))["data"]["invoice_number"]
        truth = gt[str(truth_no)]
        for kind in VARIANTS:
            img = degrade(base, kind)
            row_errors = row_flagged = row_silent = 0
            started = time.time()
            r = None
            try:
                r = P.parse_ocr_image(to_png(img))
            except Exception:  # noqa: BLE001 - 单张异常按整票失败计
                r = None
            data = (r or {}).get("data") or {}
            ok_whole = bool((r or {}).get("ok"))
            conf = data.get("field_confidence") or {}
            for f in FIELDS:
                v = dual_check.normalize_field(f, data.get(f)) if ok_whole else None
                ok = bool(ok_whole) and _eq(v, truth.get(f))
                present = v not in (None, "")
                c = float(conf.get(f, 0.0)) if ok_whole else 0.0
                flagged = (not present) or c < THRESHOLD
                silent = (not ok) and present and c >= THRESHOLD
                details.append(
                    {
                        "file": path.name,
                        "variant": kind,
                        "field": f,
                        "truth": str(truth.get(f)),
                        "ocr": v,
                        "confidence": round(c, 2) if ok_whole else None,
                        "ok": ok,
                        "present": present,
                        "flagged": flagged,
                        "silent_high_conf": silent,
                    }
                )
                row_errors += int(not ok)
                row_flagged += int((not ok) and flagged)
                row_silent += int(silent)
            print(
                f"{path.name} [{kind}] OCR {'ok' if ok_whole else 'FAIL'} | 错误 {row_errors}/{len(FIELDS)}"
                f" 已标记 {row_flagged} 静默高置信错误 {row_silent} | {time.time() - started:.1f}s"
            )

    metrics = []
    for kind in VARIANTS:
        sub = [x for x in details if x["variant"] == kind]
        errs = [x for x in sub if not x["ok"]]
        silent = [x for x in sub if x["silent_high_conf"]]
        flagged_errs = [x for x in errs if x["flagged"]]
        per_field = {f: sum(1 for x in sub if x["field"] == f and x["ok"]) for f in FIELDS}
        metrics.append(
            {
                "variant": kind,
                "fields": len(sub),
                "correct": sum(x["ok"] for x in sub),
                "accuracy": f"{sum(x['ok'] for x in sub)}/{len(sub)}",
                "errors": len(errs),
                "errors_flagged": len(flagged_errs),
                "errors_silent_high_conf": len(silent),
                **{f"ok_{f}": f"{per_field[f]}/{len(files)}" for f in FIELDS},
            }
        )
        print(
            f"[{kind}] 准确率 {metrics[-1]['accuracy']} | 错误 {len(errs)}（低置信度/缺失标记 {len(flagged_errs)}，"
            f"高置信度静默错误 {len(silent)}）"
        )

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "robustness_metrics.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(metrics[0]))
        w.writeheader()
        w.writerows(metrics)
    with open(out / "robustness_details.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(details[0]))
        w.writeheader()
        w.writerows(details)
    print(f"总耗时 {time.time() - t0:.1f}s，已写入 {out / 'robustness_metrics.csv'}")


if __name__ == "__main__":
    main()
