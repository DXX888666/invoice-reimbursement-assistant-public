"""pytest 公共夹具：所有测试使用临时数据目录，不污染 data/app.db。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="invoice_assistant_test_")
# 单元测试固定走离线确定性路径：屏蔽本机 .env 里的模型配置，保证结果可复现、不产生 API 费用。
# 想测模型链路时设置 INVOICE_TEST_LLM=1。
if os.environ.get("INVOICE_TEST_LLM") != "1":
    os.environ["LLM_API_KEY"] = ""
    os.environ["AGENT_PLANNER"] = "deterministic"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import reset_settings_cache  # noqa: E402
from app.models.database import get_sessionmaker, init_db, reset_engine_cache  # noqa: E402

reset_settings_cache()
reset_engine_cache()

PROJECT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = PROJECT / "data" / "invoices"


def sample_pdfs(limit: int | None = None) -> list[Path]:
    files = sorted(SAMPLE_DIR.glob("*.pdf"))
    return files[:limit] if limit else files


@pytest.fixture(scope="session")
def client():
    from app.main import app

    with TestClient(app):
        pass
    yield TestClient(app)


@pytest.fixture()
def db():
    init_db()
    session = get_sessionmaker()()
    yield session
    session.rollback()
    session.close()
