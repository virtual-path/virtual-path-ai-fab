"""GET /api/report/{task_id} — feasibility report as JSON or standalone HTML."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from app.config import Settings, get_settings
from app.report.builder import ReportIncomplete, build_report, render_report_html
from app.storage import get_task, init_db

router = APIRouter(tags=["report"])


@router.get("/report/{task_id}")
def get_report(
    task_id: str,
    format: Literal["json", "html"] = "json",
    settings: Settings = Depends(get_settings),
):
    settings.ensure_dirs()
    init_db(settings.db_path)

    task = get_task(settings.db_path, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"task not found: {task_id}")
    try:
        report = build_report(task)
    except ReportIncomplete as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    if format == "html":
        return HTMLResponse(render_report_html(report))
    return JSONResponse(report)
