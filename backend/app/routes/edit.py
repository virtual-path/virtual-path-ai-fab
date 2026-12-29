"""POST /api/tasks/{task_id}/edit — transactional CAD / engineering-drawing edit."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.edits import EditError, apply_edit
from app.models import EditRequest
from app.storage import init_db

router = APIRouter(tags=["cad"])


@router.post("/tasks/{task_id}/edit")
def edit_task(task_id: str, req: EditRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)
    try:
        return apply_edit(task_id, req, settings)
    except EditError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
