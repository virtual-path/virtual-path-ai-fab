"""AI generation diagnostics export endpoints (JSON / Markdown / ZIP).

Endpoints (mounted under `/api`):
- GET /api/tasks/{task_id}/diagnostics[?download=1]
- GET /api/tasks/{task_id}/diagnostics/report.md
- GET /api/tasks/{task_id}/diagnostics/bundle.zip
- GET /api/diagnostics/export.zip

Every response is built from the redacted diagnostics document; the API key is
never included.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.config import Settings, get_settings
from app.diagnostics import build_all_bundle, build_bundle, build_diagnostics, render_markdown
from app.storage import init_db

router = APIRouter(tags=["diagnostics"])

_NO_STORE = {"Cache-Control": "no-store"}


def _prepare(settings: Settings) -> None:
    settings.ensure_dirs()
    init_db(settings.db_path)


def _safe_filename_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value or "task")


def _diagnostics_or_404(task_id: str, settings: Settings) -> dict[str, Any]:
    _prepare(settings)
    diag = build_diagnostics(task_id, settings)
    if diag is None:
        raise HTTPException(status_code=404, detail="task not found")
    return diag


@router.get("/tasks/{task_id}/diagnostics")
def get_task_diagnostics(
    task_id: str,
    download: bool = Query(default=False),
    settings: Settings = Depends(get_settings),
) -> Response:
    diag = _diagnostics_or_404(task_id, settings)
    headers = dict(_NO_STORE)
    if download:
        filename = f"aifab-ai-log-{_safe_filename_part(task_id)}.json"
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    body = json.dumps(diag, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("/tasks/{task_id}/diagnostics/report.md")
def get_task_diagnostics_report(
    task_id: str,
    settings: Settings = Depends(get_settings),
) -> Response:
    diag = _diagnostics_or_404(task_id, settings)
    markdown = render_markdown(diag)
    headers = dict(_NO_STORE)
    headers["Content-Disposition"] = f'attachment; filename="aifab-ai-log-{_safe_filename_part(task_id)}.md"'
    return Response(
        content=markdown.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers=headers,
    )


@router.get("/tasks/{task_id}/diagnostics/bundle.zip")
def get_task_diagnostics_bundle(
    task_id: str,
    settings: Settings = Depends(get_settings),
) -> Response:
    _prepare(settings)
    data = build_bundle(task_id, settings)
    if data is None:
        raise HTTPException(status_code=404, detail="task not found")
    headers = dict(_NO_STORE)
    headers["Content-Disposition"] = f'attachment; filename="aifab-ai-log-{_safe_filename_part(task_id)}.zip"'
    return Response(content=data, media_type="application/zip", headers=headers)


@router.get("/diagnostics/export.zip")
def export_all_diagnostics(settings: Settings = Depends(get_settings)) -> Response:
    _prepare(settings)
    data = build_all_bundle(settings)
    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    headers = dict(_NO_STORE)
    headers["Content-Disposition"] = f'attachment; filename="aifab-ai-logs-all-{date_part}.zip"'
    return Response(content=data, media_type="application/zip", headers=headers)
