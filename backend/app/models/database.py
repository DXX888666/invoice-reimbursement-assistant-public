"""数据库连接。SQLite + SQLAlchemy 2.0。"""
from __future__ import annotations

from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine():
    s = get_settings()
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(
        f"sqlite:///{s.db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )


@lru_cache
def get_sessionmaker():
    return sessionmaker(bind=get_engine(), expire_on_commit=False, autoflush=False)


def get_db():
    """FastAPI 依赖。"""
    db = get_sessionmaker()()
    try:
        yield db
    finally:
        db.close()


def _ensure_columns(engine) -> None:
    """兼容旧库：create_all 不会给已存在的表补列，这里按 PRAGMA table_info 检查并 ALTER TABLE 补新增列。"""
    from sqlalchemy import text

    wanted = {
        "invoices": {
            "total_in_words": "TEXT",
            "manual_decision": "TEXT",
            "manual_rule_codes": "JSON DEFAULT '[]'",
            "exported_at": "TEXT",
        }
    }
    with engine.begin() as conn:
        for table, cols in wanted.items():
            exists = conn.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"), {"t": table}).first()
            if not exists:
                continue
            have = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}
            for col, ddl in cols.items():
                if col not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def init_db() -> None:
    from app.models import orm  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_columns(engine)


def reset_engine_cache() -> None:
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
