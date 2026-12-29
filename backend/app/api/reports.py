"""/api/v1/reports：汇总预览、Excel / CSV 导出。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.models.database import get_db
from app.models.orm import ReimbursementBatch
from app.services import report_service

router = APIRouter(tags=["reports"])


def _batch(db: Session, batch_id: int) -> ReimbursementBatch:
    b = db.get(ReimbursementBatch, batch_id)
    if not b:
        raise HTTPException(404, "批次不存在")
    return b


@router.get("/reports/{batch_id}/summary")
def summary(batch_id: int, db: Session = Depends(get_db)):
    return report_service.export_summary(db, _batch(db, batch_id))


@router.get("/reports/{batch_id}/excel")
def export_excel(batch_id: int, db: Session = Depends(get_db)):
    path = report_service.export_excel(db, _batch(db, batch_id))
    return FileResponse(path, filename=path.name, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/reports/{batch_id}/csv")
def export_csv(batch_id: int, db: Session = Depends(get_db)):
    path = report_service.export_csv(db, _batch(db, batch_id))
    return FileResponse(path, filename=path.name, media_type="text/csv; charset=utf-8")
