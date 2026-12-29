"""生成边界演示样例（合成文件，非真实票据）：用于演示上传非增值税发票 / 损坏文件时的系统处理。

输出到 data/samples/：
- 示例_铁路电子客票_高铁票.pdf        -> 识别为“不支持该票种（铁路电子客票 / 高铁票）”
- 示例_航空运输电子客票行程单_飞机票.pdf -> 识别为“不支持该票种（航空运输电子客票行程单）”
- 示例_非发票_会议通知.pdf             -> 识别为“不支持该票种（不像增值税发票）”
- 示例_损坏文件_伪装PDF.pdf            -> 识别失败（无法打开 PDF）

用法（在 backend 目录下）：python scripts/make_samples.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
OUT = PROJECT / "data" / "samples"


def _text_pdf(lines: list[str], size=(595, 842)) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=size[0], height=size[1])
    y = 70
    for line in lines:
        page.insert_text((48, y), line, fontname="china-s", fontsize=12)
        y += 24
    return doc.tobytes()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    samples = {
        "示例_铁路电子客票_高铁票.pdf": _text_pdf([
            "（合成演示样例，非真实票据）",
            "铁路电子客票",
            "中国铁路 电子客票行程信息提示",
            "车次：G1234  广州南 -> 深圳北",
            "乘车日期：2026年03月01日 08:30开",
            "座位：05车12A号  二等座",
            "票价：￥74.50  身份证号：4401**********1234",
            "检票口：A12  请提前 30 分钟到站候车",
            "本凭证仅作为乘车信息提示，不属于增值税发票，不能作为报销凭证。",
        ]),
        "示例_航空运输电子客票行程单_飞机票.pdf": _text_pdf([
            "（合成演示样例，非真实票据）",
            "航空运输电子客票行程单",
            "姓名：张三  身份证号：4401**********1234",
            "航班号：CZ3101  承运人：中国南方航空",
            "行程：广州 CAN -> 北京 PEK  座位等级：经济舱",
            "日期：2026年03月15日  客票级别：Y",
            "票价：￥1280.00  民航发展基金：￥50.00  燃油附加费：￥60.00",
            "合计：￥1390.00  行程单号码：1234567890",
            "提示：本行程单不是增值税发票，如需报销请按差旅费流程办理。",
        ]),
        "示例_非发票_会议通知.pdf": _text_pdf([
            "关于召开 2026 年春季学期工作安排会议的通知",
            "各部门：定于 2026 年 3 月 5 日下午 14:30 在行政楼 305 会议室召开工作安排会议。",
            "请各部门负责人准时参加，并提前准备本部门工作要点材料。",
            "特此通知。",
            "（合成演示样例，非真实文件）",
        ]),
    }
    for name, data in samples.items():
        (OUT / name).write_bytes(data)
        print(f"已生成 {OUT / name}（{len(data)} 字节）")
    broken = OUT / "示例_损坏文件_伪装PDF.pdf"
    broken.write_bytes(b"%PDF-1.4\n% this is a corrupted demo file, not a real PDF\n")
    print(f"已生成 {broken}（{broken.stat().st_size} 字节）")


if __name__ == "__main__":
    sys.exit(main())
