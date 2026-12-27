"""POST /api/generate — prompt -> build123d script -> STL/STEP (LLM with retries + cached fallback)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.llm.cad_generator import generate_cad
from app.models import GenerateRequest
from app.storage import (
    clear_task_stages,
    create_task,
    get_task,
    init_db,
    save_task_stage,
    update_task_prompt,
)

router = APIRouter(tags=["cad"])


@router.post("/generate")
def generate(req: GenerateRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    if req.task_id:
        if get_task(settings.db_path, req.task_id) is None:
            raise HTTPException(status_code=404, detail=f"task not found: {req.task_id}")
        task_id = req.task_id
        update_task_prompt(settings.db_path, task_id, req.prompt)
        clear_task_stages(settings.db_path, task_id, ("process", "simulate"))
    else:
        task_id = create_task(settings.db_path, req.prompt)["id"]

    try:
        payload = generate_cad(req.prompt, task_id, settings)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=f"CAD generation failed: {exc}") from None

    save_task_stage(settings.db_path, task_id, "generate", payload, "generated")
    return payload
