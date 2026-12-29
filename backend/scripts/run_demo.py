"""一键演示：重建默认数据目录中的演示库，创建演示批次、导入 data/invoices 下的全部发票、执行预审并导出报表。

用法（在 backend 目录下）：
    python scripts/run_demo.py                    # 默认离线确定性流程（不受 .env 模型配置影响，结果可复现）
    python scripts/run_demo.py --keep-existing    # 保留现有演示库并追加一个批次（历史发票可能触发 R301 查重）
    python scripts/run_demo.py --with-duplicate   # 额外重复上传第 1 张，演示查重拦截
    python scripts/run_demo.py --with-edge-cases  # 同时上传 data/samples 下的飞机票 / 高铁票等边界样例
    python scripts/run_demo.py --use-llm          # 使用 .env 中配置的大模型（auto：配置了模型则走 LLM 规划器）
    python scripts/run_demo.py --use-llm --planner llm

默认先清空演示库中的历史批次与上传文件再导入 21 张样例发票，避免旧批次里的同号发票触发 R301 查重，
保证重复执行结果稳定（18 通过 / 3 待复核）；演示批次的报销日期设为 2026-05-31（发票期间的月末）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
sys.path.insert(0, str(BACKEND))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-existing", action="store_true", help="保留现有演示库，不重置历史批次与上传文件")
    ap.add_argument("--with-duplicate", action="store_true", help="额外重复上传第 1 张发票，演示查重")
    ap.add_argument("--with-edge-cases", action="store_true", help="同时上传 data/samples 下的非发票 / 损坏样例，演示边界处理")
    ap.add_argument("--use-llm", action="store_true", help="使用 .env 中的大模型；不加此参数时强制离线确定性运行")
    ap.add_argument("--planner", default=None, choices=["deterministic", "llm", "auto"], help="规划器；默认离线为 deterministic，--use-llm 时为 auto")
    ap.add_argument("--name", default="2026 年春季出行费用报销（演示）")
    ap.add_argument("--claim-date", default="2026-05-31", help="报销日期，默认发票期间月末；设为今天可演示超时限拦截")
    args = ap.parse_args()

    if not args.use_llm:
        # 在任何 app 模块读取配置之前清空模型配置：默认演示固定走离线确定性路径，不产生 API 费用且结果可复现
        os.environ["LLM_API_KEY"] = ""
        os.environ["LLM_MODEL"] = "deepseek-flash"
        os.environ["AGENT_PLANNER"] = "deterministic"
    planner = args.planner or ("auto" if args.use_llm else "deterministic")

    from fastapi.testclient import TestClient  # noqa: E402

    from app.core.config import get_settings  # noqa: E402
    from app.main import app  # noqa: E402
    from app.models import orm  # noqa: E402,F401 - 确保所有表已注册
    from app.models.database import Base, get_engine, init_db  # noqa: E402
    from app.services import rule_engine  # noqa: E402

    settings = get_settings()
    if not args.keep_existing:
        # 重置演示库（先 drop_all 再 create_all，避免覆盖/删除正在被服务占用的 SQLite 文件），并清理旧上传目录
        Base.metadata.drop_all(get_engine())
        init_db()
        if settings.upload_dir.exists():
            for child in settings.upload_dir.iterdir():
                if child.is_dir() and child.name.startswith("batch_"):
                    shutil.rmtree(child, ignore_errors=True)
        print(f"已重置演示库：{settings.db_path}")
    else:
        print(f"沿用现有演示库：{settings.db_path}（若含历史发票可能触发查重）")

    invoice_dir = PROJECT / "data" / "invoices"
    sample_dir = PROJECT / "data" / "samples"

    with TestClient(app):
        pass
    client = TestClient(app)
    batch = client.post("/api/v1/batches", json={
        "name": args.name, "applicant": "演示用户", "department": "后勤保障处", "applicant_category": "其他人员",
        "period_start": "2026-01-01", "period_end": "2026-05-31", "claim_date": args.claim_date,
        "note": "因公外出车辆加油及工作餐",
    }).json()
    files = sorted(invoice_dir.glob("*.pdf"))
    handles = [("files", (p.name, open(p, "rb"), "application/pdf")) for p in files]
    if args.with_duplicate and files:
        handles.append(("files", (files[0].name, open(files[0], "rb"), "application/pdf")))
    if args.with_edge_cases:
        for p in sorted(sample_dir.iterdir()) if sample_dir.exists() else []:
            if p.is_file() and p.suffix.lower() in (".pdf", ".png", ".jpg", ".jpeg"):
                mime = "application/pdf" if p.suffix.lower() == ".pdf" else "image/*"
                handles.append(("files", (p.name, open(p, "rb"), mime)))
    up = client.post(f"/api/v1/batches/{batch['id']}/invoices", files=handles)
    for _, (_, fh, _) in handles:
        fh.close()
    up_json = up.json()
    print(f"批次 #{batch['id']}「{batch['name']}」：已上传 {up_json['saved']} 个文件" + (f"，跳过 {len(up_json['skipped'])} 个：{up_json['skipped']}" if up_json["skipped"] else ""))

    result = client.post(f"/api/v1/audit/{batch['id']}/start", json={"planner": planner}).json()
    rec, run = result["record"], result["run"]
    print(f"规划器：{run['planner']}（规则版本 {rec['summary'].get('rules_version')}，大模型配置：{rec['summary'].get('llm_configured')}）")
    print("预审结论：", rec["conclusion"])
    keys = ("total", "passed", "needs_review", "flagged", "parse_failed", "unsupported", "total_amount", "passed_amount", "findings_by_rule", "batch_rule_codes")
    print("摘要：", {k: rec["summary"].get(k) for k in keys})
    for step in run["steps"]:
        print(f"  步骤 {step['step']} {step['tool']:<17} {step['status']:<8} {step['duration_ms']} ms  {step['summary'][:110]}")
    if args.with_edge_cases:
        audit = client.get(f"/api/v1/audit/batch/{batch['id']}").json()
        for f in audit["findings"]:
            if f["invoice_id"] is None:
                print(f"  整批次规则命中 {f['rule_code']}：{f['title']} —— {f['description']}")
        for inv in audit["invoices"]:
            if inv["parse_error"]:
                print(f"  边界处理 [{inv['parse_status']}] {inv['file_name']}：{inv['parse_error']}")

    exports = settings.export_dir
    exports.mkdir(parents=True, exist_ok=True)
    if not args.keep_existing:
        # 重置演示库时同时清掉上一次（可能已不对应任何批次）的时间戳导出文件
        for p in exports.glob("batch_*"):
            p.unlink(missing_ok=True)
    before = set(exports.glob("batch_*"))
    for fmt, ext in (("excel", "xlsx"), ("csv", "csv")):
        r = client.get(f"/api/v1/reports/{batch['id']}/{fmt}")
        (exports / f"demo_报销汇总.{ext}").write_bytes(r.content)
    for p in set(exports.glob("batch_*")) - before:
        p.unlink(missing_ok=True)  # 演示只保留 demo_报销汇总.*，不堆积带时间戳的导出文件
    print(f"报表已导出到 {exports / 'demo_报销汇总.xlsx'} 与 {exports / 'demo_报销汇总.csv'}")
    print(f"规则配置：{rule_engine.load_rules().get('meta', {}).get('name', 'rules.json')}")
    print("启动服务后访问 http://127.0.0.1:8010/ ，进入「报销批次」查看该批次。")


if __name__ == "__main__":
    main()
