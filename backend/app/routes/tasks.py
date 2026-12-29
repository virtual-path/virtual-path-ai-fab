"""Task history — GET /api/tasks, GET /api/tasks/{task_id}, DELETE /api/tasks/{task_id}."""
from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.config import Settings, get_settings
from app.diagnostics import delete_task_diagnostics
from app.report.builder import ReportIncomplete, build_report
from app.storage import delete_task, get_task, init_db, list_tasks

router = APIRouter(tags=["tasks"])


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _opt_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    return None


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _safe_report(task: dict[str, Any]) -> dict[str, Any] | None:
    """build_report() when both generate + simulate are stored; never raises."""
    if not isinstance(task.get("generate"), dict) or not isinstance(task.get("simulate"), dict):
        return None
    try:
        return build_report(task)
    except ReportIncomplete:
        return None
    except Exception:
        # A malformed stored payload must never break the history endpoints.
        return None


def summarize_task(task: dict[str, Any]) -> dict[str, Any]:
    generate = task.get("generate")
    process = task.get("process")
    simulate = task.get("simulate")
    has_generate = isinstance(generate, dict)
    has_process = isinstance(process, dict)
    has_simulate = isinstance(simulate, dict)

    gen = generate if has_generate else {}
    sim = simulate if has_simulate else {}
    meta = _dict(sim.get("meta"))
    kpi = _dict(sim.get("kpi"))

    report = _safe_report(task)
    verdict = _opt_str(report.get("verdict")) if report else None
    verdict_label = _opt_str(report.get("verdict_label")) if report else None

    prompt = task.get("prompt")
    status = task.get("status")
    return {
        "id": _opt_str(task.get("id")),
        "prompt": prompt if isinstance(prompt, str) else "",
        "status": status if isinstance(status, str) else "created",
        "created_at": _opt_str(task.get("created_at")),
        "updated_at": _opt_str(task.get("updated_at")),
        "has_generate": has_generate,
        "has_process": has_process,
        "has_simulate": has_simulate,
        "workpieces": _opt_int(meta.get("workpieces")),
        "source": _opt_str(gen.get("source")),
        "sim_source": _opt_str(meta.get("source")),
        "verdict": verdict,
        "verdict_label": verdict_label,
        "cycle_time": _opt_float(kpi.get("cycle_time")),
        "ng_rate": _opt_float(kpi.get("ng_rate")),
        "bottleneck": _opt_str(kpi.get("bottleneck")),
        "throughput_units": _opt_int(kpi.get("throughput_units")),
        "scrap_units": _opt_int(kpi.get("scrap_units")),
    }


def _stage_or_none(value: Any) -> Any:
    return value if isinstance(value, dict) else None


@router.get("/tasks")
def get_tasks(
    limit: int = Query(default=30, ge=1, le=100),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)
    tasks = list_tasks(settings.db_path, limit=limit)
    return {"tasks": [summarize_task(task) for task in tasks]}


@router.get("/tasks/{task_id}")
def get_task_detail(task_id: str, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    task = get_task(settings.db_path, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"task not found: {task_id}")

    return {
        "id": task["id"],
        "prompt": task["prompt"],
        "status": task["status"],
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "generate": _stage_or_none(task.get("generate")),
        "process": _stage_or_none(task.get("process")),
        "simulate": _stage_or_none(task.get("simulate")),
        "report": _safe_report(task),
    }


@router.delete("/tasks/{task_id}")
def remove_task(task_id: str, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    if not delete_task(settings.db_path, task_id):
        raise HTTPException(status_code=404, detail=f"task not found: {task_id}")
    delete_task_diagnostics(settings, task_id)
    return {"deleted": True, "id": task_id}
