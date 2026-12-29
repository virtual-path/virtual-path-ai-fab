"""POST /api/process — CAD params -> rule/template-first process plan."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.edits import drawing_gate_block_reason
from app.models import ProcessRequest
from app.process.generator import generate_process
from app.storage import clear_task_stages, get_task, init_db, save_task_stage

router = APIRouter(tags=["process"])


@router.post("/process")
def create_process(req: ProcessRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    if req.task_id:
        task = get_task(settings.db_path, req.task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"task not found: {req.task_id}")
        # Line validation / playback requires a CAD model whose engineering drawing passed QA.
        blocked = drawing_gate_block_reason(task)
        if blocked:
            raise HTTPException(status_code=409, detail=blocked)

    payload = generate_process(req.params)
    if req.task_id:
        clear_task_stages(settings.db_path, req.task_id, ("simulate",))
        save_task_stage(settings.db_path, req.task_id, "process", payload, "processed")
    return payload
