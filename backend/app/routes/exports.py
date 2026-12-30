"""POST /api/export and POST /api/export/file — save artifacts into the local exports folder.

No file is streamed back to the browser: both endpoints write into
``<data_dir>/exports`` (see ``app.exports``) and return the absolute saved path so
the UI can show it (and the desktop launcher can open the folder on request).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.exports import ExportError, export_artifact, export_file
from app.models import ExportFileRequest, ExportRequest

router = APIRouter(tags=["exports"])


@router.post("/export")
def post_export(req: ExportRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    try:
        return export_artifact(settings, req.artifact, req.task_id)
    except ExportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None


@router.post("/export/file")
def post_export_file(req: ExportFileRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    try:
        return export_file(settings, req.filename, req.content)
    except ExportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
