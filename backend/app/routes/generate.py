"""POST /api/generate — prompt -> build123d script -> STL/STEP (LLM with retries + cached fallback).

`POST /api/generate/stream` runs the same pipeline in a daemon worker thread and
streams progress as Server-Sent Events (see docs/api-contract.md §10).

Optional reference image (`image_data_url`): the image is validated/preprocessed and the
configured LLM's vision capability is probed synchronously BEFORE any task is created or
updated and before an SSE stream starts, so invalid images / cache-mode / non-vision
models get a normal JSON 422 response with a clear Chinese detail. Image runs never fall
back to the cached text scripts.
"""
from __future__ import annotations

import inspect
import json
import queue
import threading
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.config import Settings, get_settings
from app.diagnostics import GenerationTrace, trace_path
from app.image_input import ImageInputError, prepare_image
from app.llm import vision as vision_module
from app.llm.cad_generator import generate_cad
from app.llm.client import load_llm_config
from app.llm.vision import check_vision_support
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

IMAGE_CACHE_MODE_DETAIL = (
    "按图片生成需要调用支持视觉的 LLM：当前为离线缓存模式，请在「设置 → 模型」切换为自动/实时并配置视觉模型"
    "（如 Qwen-VL / GLM-4V / GPT-4o / 豆包视觉）"
)
IMAGE_UNCONFIGURED_DETAIL = (
    "按图片生成需要调用支持视觉的 LLM：当前 LLM 未配置完整（需要 Base URL、模型名称，以及远程端点的 API Key），"
    "请在「设置 → 模型」配置支持视觉输入的模型（如 Qwen-VL / GLM-4V / GPT-4o / 豆包视觉）"
)

_ORIGINAL_CHECK_VISION_SUPPORT = check_vision_support


def _vision_checker():
    """Resolve the vision-check callable, honoring monkeypatches on either module."""
    if check_vision_support is not _ORIGINAL_CHECK_VISION_SUPPORT:
        return check_vision_support
    return vision_module.check_vision_support


def _sse_frame(event: str, data: Any) -> str:
    """Encode one SSE frame (compact JSON, non-ASCII kept verbatim)."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


def _accepts_kwarg(func: Any, name: str) -> bool:
    """True when `func` accepts keyword `name` (keeps test doubles without it working)."""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if name in parameters:
        return True
    return any(item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters.values())


def _accepts_trace(func: Any) -> bool:
    """True when `func` accepts a `trace` keyword (keeps test doubles without it working)."""
    return _accepts_kwarg(func, "trace")


def _run_generate_cad(
    prompt: str,
    task_id: str,
    settings: Settings,
    *,
    material: str | None,
    trace: GenerationTrace,
    on_event: Any = None,
    image: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"material": material}
    if on_event is not None:
        kwargs["on_event"] = on_event
    if _accepts_trace(generate_cad):
        kwargs["trace"] = trace
    if image is not None and _accepts_kwarg(generate_cad, "image"):
        kwargs["image"] = image
    return generate_cad(prompt, task_id, settings, **kwargs)


def _preflight_image(
    req: GenerateRequest, settings: Settings
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate the reference image and probe the configured LLM's vision capability.

    Returns ``(prepared_image, vision_check)`` — both ``None`` for text-only requests.
    Raises ``HTTPException(422)`` with a clear Chinese detail when the image is invalid,
    generation runs in offline cache mode, the LLM is not configured, or the configured
    model did not pass the real vision probe. No task is created or updated here.
    """
    if not req.image_data_url:
        return None, None
    try:
        prepared = prepare_image(req.image_data_url, req.image_name)
    except ImageInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    cfg = load_llm_config(settings, settings.db_path)
    if cfg.mode == "cache":
        raise HTTPException(status_code=422, detail=IMAGE_CACHE_MODE_DETAIL)
    if not cfg.configured():
        raise HTTPException(status_code=422, detail=IMAGE_UNCONFIGURED_DETAIL)

    check = _vision_checker()(cfg)
    if not isinstance(check, dict):
        check = {"supported": None, "reason": "视觉能力检查返回格式异常", "model": cfg.model or None}
    if check.get("supported") is not True:
        model = check.get("model") or cfg.model or "当前模型"
        reason = check.get("reason") or "视觉能力检查未通过"
        detail = (
            f"当前模型 {model} 未通过视觉能力检查，无法根据图片生成：{reason}。"
            "请在「设置 → 模型」改用支持视觉输入的模型"
        )
        raise HTTPException(status_code=422, detail=detail)
    return prepared, check


def _record_vision_check(trace: GenerationTrace, check: dict[str, Any] | None) -> None:
    """Record the preflight vision-check outcome in the diagnostics trace (never raises)."""
    if trace is None or not isinstance(check, dict):
        return
    try:
        trace.record(
            "vision_check",
            supported=check.get("supported"),
            configured=check.get("configured"),
            mode=check.get("mode"),
            model=check.get("model"),
            reason=check.get("reason"),
            latency_ms=check.get("latency_ms"),
            cached=bool(check.get("cached")),
        )
    except Exception:
        pass


@router.post("/generate")
def generate(req: GenerateRequest, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    if req.task_id and get_task(settings.db_path, req.task_id) is None:
        raise HTTPException(status_code=404, detail=f"task not found: {req.task_id}")

    # Synchronous validation + vision preflight BEFORE creating/updating the task.
    prepared, vision_check = _preflight_image(req, settings)

    if req.task_id:
        task_id = req.task_id
        update_task_prompt(settings.db_path, task_id, req.prompt)
        clear_task_stages(settings.db_path, task_id, ("process", "simulate"))
    else:
        task_id = create_task(settings.db_path, req.prompt)["id"]

    trace = GenerationTrace(trace_path(settings, task_id), task_id, req.prompt, req.material)
    _record_vision_check(trace, vision_check)
    try:
        payload = _run_generate_cad(
            req.prompt, task_id, settings, material=req.material, trace=trace, image=prepared
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=f"CAD generation failed: {exc}") from None
    finally:
        trace.close()

    save_task_stage(settings.db_path, task_id, "generate", payload, "generated")
    return payload


@router.post("/generate/stream")
def generate_stream(req: GenerateRequest, settings: Settings = Depends(get_settings)) -> StreamingResponse:
    """Same request as `POST /api/generate`, answered as a `text/event-stream` of progress frames.

    Validation, image/vision preflight and task creation/update happen before the stream
    starts, so bad input (including a non-vision or cache-mode LLM for image requests)
    still returns normal 404/422 JSON responses. The work itself runs in a daemon thread
    that pushes events into a queue; the response generator forwards them as SSE frames.
    """
    settings.ensure_dirs()
    init_db(settings.db_path)

    if req.task_id and get_task(settings.db_path, req.task_id) is None:
        raise HTTPException(status_code=404, detail=f"task not found: {req.task_id}")

    # Synchronous validation + vision preflight BEFORE creating/updating the task or streaming.
    prepared, vision_check = _preflight_image(req, settings)

    if req.task_id:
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
        trace = GenerationTrace(trace_path(settings, task_id), task_id, req.prompt, req.material)
        _record_vision_check(trace, vision_check)
        try:
            try:
                payload = _run_generate_cad(
                    req.prompt,
                    task_id,
                    settings,
                    material=req.material,
                    trace=trace,
                    on_event=emit,
                    image=prepared,
                )
                save_task_stage(settings.db_path, task_id, "generate", payload, "generated")
            finally:
                # Close before publishing result/error so readers see a complete trace file.
                trace.close()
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
