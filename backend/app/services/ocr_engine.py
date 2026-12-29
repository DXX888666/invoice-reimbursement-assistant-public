"""OCR 引擎：RapidOCR（ONNX Runtime，纯 CPU，pip 安装即用，不需要 PaddlePaddle）。

作用：
1. 作为独立于大模型的第二路识别——图片 / 扫描件发票先 OCR，再按数电票版式规则抽取字段
   （见 invoice_parser.parse_ocr_lines）；
2. OCR 结果与大模型读图结果逐字段比对（见 dual_check），不一致的字段标记待人工确认。

未安装 rapidocr_onnxruntime 时 `available()` 返回 False，上层自动退回“仅模型”单路识别。
"""
from __future__ import annotations

import threading
from typing import Any

_ENGINE: Any = None
_LOCK = threading.Lock()


def available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _engine():
    global _ENGINE
    with _LOCK:
        if _ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR

            _ENGINE = RapidOCR()
    return _ENGINE


def _load(image) -> Any:
    import numpy as np
    from PIL import Image

    if isinstance(image, (bytes, bytearray)):
        import io

        image = Image.open(io.BytesIO(image))
    if isinstance(image, Image.Image):
        image = image.convert("RGB")
    return np.asarray(image)


def ocr_lines(image) -> list[dict]:
    """返回按阅读顺序（先上后下、先左后右）排列的文本行：[{"box": [[x, y] * 4], "text": str, "score": float}]。"""
    result = _engine()(_load(image))
    # RapidOCR 1.3.x 返回 (result, elapse)；1.4.x 返回带 boxes / txts / scores 属性的对象
    if hasattr(result, "txts"):
        boxes, txts, scores = list(result.boxes or []), list(result.txts or []), list(result.scores or [])
    else:
        rows = (result[0] if isinstance(result, tuple) else result) or []
        boxes = [r[0] for r in rows]
        txts = [r[1] for r in rows]
        scores = [float(r[2]) for r in rows]
    lines = [
        {"box": [[float(p[0]), float(p[1])] for p in box], "text": str(t), "score": float(s)}
        for box, t, s in zip(boxes, txts, scores)
        if str(t).strip()
    ]
    return sorted(lines, key=lambda ln: (sum(p[1] for p in ln["box"]) / 4, sum(p[0] for p in ln["box"]) / 4))
