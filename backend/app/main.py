"""FastAPI 入口。启动：uvicorn app.main:app --host 127.0.0.1 --port 8010"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import audit, batches, reports, system
from app.core.config import get_settings
from app.models.database import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="发票报销助手 API", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for r in (system.router, batches.router, audit.router, reports.router):
        app.include_router(r, prefix="/api/v1")

    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(static_dir / "index.html")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith(("api/", "docs", "openapi", "assets/")):
                raise HTTPException(404)
            candidate = static_dir / full_path
            return FileResponse(candidate) if candidate.is_file() else FileResponse(static_dir / "index.html")

    return app


app = create_app()


@app.get("/health", tags=["system"])
def health_alias():
    """前端开发代理（/health -> 8010）使用的别名。"""
    return system.health()
