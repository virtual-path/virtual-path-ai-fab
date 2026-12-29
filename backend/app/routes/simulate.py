"""POST /api/simulate — process steps -> Scenario v1 -> virtual-path-sim (or local fallback)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.edits import drawing_gate_block_reason
from app.models import SimulateRequest
from app.sim.adapter import simulate
from app.storage import create_task, get_task, init_db, save_task_stage

router = APIRouter(tags=["simulation"])


@router.post("/simulate")
def run_simulation(req: SimulateRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    if req.task_id:
        task = get_task(settings.db_path, req.task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"task not found: {req.task_id}")
        # Line playback simulation requires the task's CAD + engineering drawing to pass QA.
        blocked = drawing_gate_block_reason(task)
        if blocked:
            raise HTTPException(status_code=409, detail=blocked)
        task_id = req.task_id
    else:
        task_id = create_task(settings.db_path, "")["id"]

    raw_steps = [step.model_dump(exclude_none=True) for step in req.steps]
    payload = simulate(
        task_id=task_id,
        steps=raw_steps,
        workpieces=req.workpieces,
        seed=req.seed,
        settings=settings,
    )
    save_task_stage(settings.db_path, task_id, "simulate", payload, "simulated")
    return payload
