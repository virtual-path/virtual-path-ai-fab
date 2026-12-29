"""POST /api/generate — prompt -> build123d script -> STL/STEP (LLM with retries + cached fallback).

`POST /api/generate/stream` runs the same pipeline in a daemon worker thread and
streams progress as Server-Sent Events (see docs/api-contract.md §10).
"""
from __future__ import annotations

import json
import queue
import threading
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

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

_HEARTBEAT_S = 10.0


def _sse_frame(event: str, data: Any) -> str:
    """Encode one SSE frame (compact JSON, non-ASCII kept verbatim)."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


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


@router.post("/generate/stream")
def generate_stream(req: GenerateRequest, settings: Settings = Depends(get_settings)) -> StreamingResponse:
    """Same request as `POST /api/generate`, answered as a `text/event-stream` of progress frames.

    Validation and task creation/update happen before the stream starts, so bad input
    still returns normal 404/422 JSON responses. The work itself runs in a daemon thread
    that pushes events into a queue; the response generator forwards them as SSE frames.
    """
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

    # Worker -> generator messages: ("event", event_dict) | ("result", payload) | ("error", message) | ("end", None)
    messages: queue.Queue[tuple[str, Any]] = queue.Queue()

    def emit(event: dict[str, Any]) -> None:
        try:
            messages.put(("event", event))
        except Exception:
            pass  # a broken stream must never break generation

    def worker() -> None:
        try:
            payload = generate_cad(req.prompt, task_id, settings, on_event=emit)
            save_task_stage(settings.db_path, task_id, "generate", payload, "generated")
        except Exception as exc:  # noqa: BLE001 - every failure must reach the client as an SSE error frame
            messages.put(("error", f"CAD generation failed: {exc}"))
        else:
            messages.put(("result", payload))
        finally:
            messages.put(("end", None))

    def stream() -> Iterator[str]:
        thread = threading.Thread(target=worker, name=f"generate-{task_id}", daemon=True)
        thread.start()
        try:
            yield _sse_frame("task", {"task_id": task_id})
            while True:
                try:
                    kind, value = messages.get(timeout=_HEARTBEAT_S)
                except queue.Empty:
                    yield ": ping\n\n"
                    continue
                if kind == "event":
                    yield _sse_frame(str(value["event"]), value["data"])
                elif kind == "result":
                    yield _sse_frame("result", value)
                    break
                elif kind == "error":
                    yield _sse_frame("error", {"detail": value})
                    break
                elif kind == "end":
                    break
        except GeneratorExit:
            # Client disconnected: the daemon worker may finish in the background; nothing to clean up.
            return

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
