"""LLM -> build123d script generation with a traceback feedback loop.

Loop (1 initial attempt + up to LLM_MAX_RETRIES corrective retries):
  LLM call -> extract Python block -> static check + sandboxed run
  success -> return script + params + STL/STEP URLs
  failure -> append traceback to the conversation and ask for a fix
All attempts fail (or no LLM is configured / LLM_MODE=cache) -> cached
fallback script matched by keywords in the prompt.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable

from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.cad.static_check import ScriptRejected, check_script
from app.config import Settings
from app.llm.client import LLMError, chat_completion, load_llm_config, stream_chat_completion
from app.storage import add_attempt

SYSTEM_PROMPT = """
You are a senior CAD engineer. You write build123d 0.15 (Python) scripts for machinable parts.

OUTPUT FORMAT
- Reply with ONE Python code block only (```python ... ```). No prose.

HARD RULES (enforced by a sandbox)
1. The ONLY allowed imports are `from build123d import *` and `import math`.
2. Define a top-level literal dict `PARAMS = {...}` with every driving dimension in millimetres and feature counts (plain numbers, strings and lists only).
3. Define `def build_part():` that returns a build123d Part/Solid/Compound, and assign `part = build_part()` at module level.
4. Do NOT export or read files, do not print results, do not use os/sys/subprocess/socket/eval/exec/open, and do not access attributes starting with `__`.
5. Keep it robust: up to 200 lines, under 8 seconds, all units millimetres. Prefer builder mode (BuildPart / BuildSketch / extrude). Avoid fillets/chamfers on ambiguous edge selections; if a feature is risky, skip it rather than fail.

BUILD123D 0.15 API NOTES (common mistakes)
- There is NO `centered=` argument (that is CadQuery). Use `align=`: `Box(length, width, height, align=(Align.CENTER, Align.CENTER, Align.MIN))`, `Cylinder(radius, height, align=(Align.CENTER, Align.CENTER, Align.MIN))`, `Rectangle(w, h, align=(Align.CENTER, Align.CENTER))`, `Circle(radius)`, `RectangleRounded(w, h, radius)`.
- `Locations((x, y, z))`, `GridLocations(dx, dy, nx, ny)` and `PolarLocations(radius, count)` take coordinates; nest them inside a builder. `Mode.SUBTRACT` cuts, `Mode.ADD` adds, `Mode.INTERSECT` intersects.
- Builder mode: `with BuildPart() as p:` then `Box`, `Cylinder`, `extrude(amount=..., both=...)`, `Hole(radius, depth)`, `CounterBoreHole(...)`, `CounterSinkHole(...)`, `revolve(axis=Axis.Z)`, `mirror(objects, about=Plane.XZ)`, `fillet(edges, radius)`, `chamfer(edges, length)`. `with BuildSketch(Plane.XY):` + `with BuildLine():` create 2D profiles. Return `p.part`.
- Algebra mode also works: `part = Box(40, 40, 10) - Cylinder(5, 12)` (combine shapes with `+`, `-`, `&`; specify `Locations`/`Rotation` via `.locate(...)` or `Pos(...) * shape`).
- To cut a bore/hole, subtract a cylinder with `mode=Mode.SUBTRACT` (slightly longer than the part so it breaks through) or use `Hole(radius, depth)` inside `BuildPart`.
- `fillet(edges, radius)` / `chamfer(edges, length)` need a valid edge selection (e.g. `body.edges().filter_by(Axis.Z)` or `body.edges().sort_by(Axis.Z)[-1]`). Use `offset` / `shell` sparingly.

EXAMPLE 1 (square flange plate with centre bore and four M8 corner holes)
```python
from build123d import *

PARAMS = {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
}


def build_part():
    size = PARAMS["size_mm"]
    thickness = PARAMS["thickness_mm"]
    inset = PARAMS["corner_hole_inset_mm"]
    with BuildPart() as flange:
        with BuildSketch():
            Rectangle(size, size)
            Circle(PARAMS["center_bore_d_mm"] / 2, mode=Mode.SUBTRACT)
            with GridLocations(size - 2 * inset, size - 2 * inset, 2, 2):
                Circle(PARAMS["corner_hole_d_mm"] / 2, mode=Mode.SUBTRACT)
        extrude(amount=thickness)
    return flange.part


part = build_part()
```

EXAMPLE 2 (flanged bushing: cylinders, polar bolt-hole pattern, through bore)
```python
from build123d import *

PARAMS = {
    "shape": "flanged_bushing",
    "flange_d_mm": 72.0,
    "flange_t_mm": 10.0,
    "boss_d_mm": 38.0,
    "boss_length_mm": 30.0,
    "bore_d_mm": 20.0,
    "bolt_circle_d_mm": 56.0,
    "bolt_hole_count": 6,
    "bolt_hole_d_mm": 6.6,
}


def build_part():
    flange_t = PARAMS["flange_t_mm"]
    boss_len = PARAMS["boss_length_mm"]
    with BuildPart() as hub:
        Cylinder(PARAMS["flange_d_mm"] / 2, flange_t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, flange_t)):
            Cylinder(PARAMS["boss_d_mm"] / 2, boss_len, align=(Align.CENTER, Align.CENTER, Align.MIN))
            with PolarLocations(PARAMS["bolt_circle_d_mm"] / 2, PARAMS["bolt_hole_count"]):
                Hole(PARAMS["bolt_hole_d_mm"] / 2, depth=flange_t)
        Cylinder(
            PARAMS["bore_d_mm"] / 2,
            flange_t + boss_len + 2.0,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
            mode=Mode.SUBTRACT,
        )
    return hub.part


part = build_part()
```
""".strip()

_FENCE_BLOCK_RE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n]*)\n"
    r"(?P<body>.*?)"
    r"(?:^[ \t]*(?:`{3,}|~{3,})[ \t]*(?=\r?$)|\Z)",
    re.S | re.M,
)
_IMPORT_START_RE = re.compile(r"^[ \t]*(?:from[ \t]+build123d\b|import[ \t]+(?:build123d|math)\b)", re.M)
_LANG_TAG_LINES = frozenset({"python", "py", "python3", "py3", "build123d"})


def _normalize_reply(text: str) -> str:
    """Normalise BOM, CRLF and full-width backticks/tildes (common from CJK models)."""
    cleaned = (text or "").replace("\ufeff", "")
    cleaned = cleaned.replace("\uff40", "`").replace("\uff5e", "~")
    return cleaned.replace("\r\n", "\n").replace("\r", "\n")


def _clean_body(body: str) -> str:
    """Strip blank lines and stray language-tag lines ("python", "py", ...)."""
    lines = body.replace("\ufeff", "").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and lines[0].strip().lower() in _LANG_TAG_LINES:
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    return "\n".join(lines).strip()


def _code_score(code: str) -> int:
    score = 0
    if "build123d" in code:
        score += 4
    if "def build_part" in code:
        score += 2
    if "PARAMS" in code:
        score += 1
    return score


def extract_code(text: str) -> str:
    """Pull the Python code block out of an LLM reply (tolerates fences and prose).

    Handles any language tag, full-width backticks, ~~~ fences, a missing closing
    fence (takes to the end), multiple blocks (prefers the one containing
    build123d / def build_part) and stray leading prose or BOM. Always ends with
    a newline.
    """
    raw = _normalize_reply(text)
    blocks = []
    for match in _FENCE_BLOCK_RE.finditer(raw):
        body = _clean_body(match.group("body"))
        if body:
            blocks.append(body)
    if blocks:
        best = max(blocks, key=_code_score)
        code = best if _code_score(best) > 0 else blocks[0]
    else:
        code = raw
        match = _IMPORT_START_RE.search(code)
        if match:
            code = code[match.start():]
        code = _clean_body(code)
    return code.rstrip() + "\n"


def _fix_message(error: str, script: str) -> str:
    return (
        "The script failed. Fix it and return the COMPLETE corrected script in one ```python block.\n\n"
        f"Failure:\n{error[-2500:]}\n\n"
        f"Previous script:\n```python\n{script[:6000]}\n```\n\n"
        "Keep the same rules: imports only build123d/math, literal PARAMS dict, build_part() and part = build_part().\n"
        "Top pitfalls: do not pass `centered=` (CadQuery only; use align=(Align.CENTER, Align.CENTER, Align.MIN)); "
        "allowed imports are ONLY build123d and math; define PARAMS and build_part() and assign part = build_part(); "
        "keep fillet/chamfer edge selections simple or skip them."
    )


def _build_response(
    *,
    prompt: str,
    task_id: str,
    script: str,
    run: CadRunResult,
    retries: int,
    source: str,
    model: str | None,
    attempts: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "prompt": prompt,
        "script": script,
        "stl_url": run.stl_url,
        "step_url": run.step_url,
        "drawing_dxf_url": run.drawing_dxf_url,
        "drawing_svg_url": run.drawing_svg_url,
        "drawing_error": run.drawing_error,
        "params": run.params,
        "retries": retries,
        "source": source,
        "model": model,
        "metrics": run.metrics,
        "attempts": attempts,
    }


def _make_emit(on_event: Callable[[dict[str, Any]], None] | None) -> Callable[[dict[str, Any]], None] | None:
    """Wrap `on_event` so a failing callback can never break generation (None stays None)."""
    if on_event is None:
        return None

    def emit(event: dict[str, Any]) -> None:
        try:
            on_event(event)
        except Exception:
            pass

    return emit


def _emit_stage(emit: Callable[[dict[str, Any]], None] | None, stage: str, status: str, **fields: Any) -> None:
    if emit is None:
        return
    emit({"event": "stage", "data": {"stage": stage, "status": status, **fields}})


def _emit_attempt(
    emit: Callable[[dict[str, Any]], None] | None,
    *,
    attempt_no: int,
    source: str,
    ok: bool,
    error: str | None,
    duration_ms: int,
) -> None:
    if emit is None:
        return
    emit({
        "event": "attempt",
        "data": {"attempt_no": attempt_no, "source": source, "ok": ok, "error": error, "duration_ms": duration_ms},
    })


def _triangle_count(run: CadRunResult) -> int | None:
    value = run.metrics.get("triangles") if isinstance(run.metrics, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def generate_cad(
    prompt: str,
    task_id: str,
    settings: Settings,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Generate (or fall back to) a build123d script for `prompt` and publish its STL/STEP.

    When `on_event` is given, progress events (`stage`, `llm_delta`, `attempt`) are pushed
    to it and the LLM is called via the streaming client; without it the synchronous
    `chat_completion` is used and no events are emitted. Callback errors are ignored.
    """
    db_path: Path = settings.db_path
    emit = _make_emit(on_event)

    understand_started = time.monotonic()
    _emit_stage(emit, "understand", "start")
    cfg = load_llm_config(settings, db_path)
    attempts_view: list[dict[str, Any]] = []
    history: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Design this part as a build123d script:\n{prompt}"},
    ]
    # cache never calls the LLM; live always tries (missing config fails each attempt);
    # auto calls only when base URL + model (+ key for remote endpoints) are configured.
    use_llm = cfg.mode == "live" or (cfg.mode != "cache" and cfg.configured())
    _emit_stage(emit, "understand", "done", duration_ms=int((time.monotonic() - understand_started) * 1000))
    llm_attempts = 0
    called_model: str | None = None
    max_attempts = 1 + settings.llm_max_retries

    if use_llm:
        for attempt_no in range(1, max_attempts + 1):
            llm_attempts = attempt_no
            started = time.monotonic()
            script: str | None = None
            raw_content: str | None = None
            error: str | None = None
            _emit_stage(emit, "llm", "start", attempt=attempt_no)
            llm_started = time.monotonic()
            try:
                if emit is not None:
                    result = stream_chat_completion(
                        cfg,
                        history,
                        timeout_s=settings.llm_timeout_s,
                        temperature=settings.llm_temperature,
                        max_tokens=settings.llm_max_tokens,
                        on_delta=lambda chunk, _attempt=attempt_no: emit(
                            {"event": "llm_delta", "data": {"attempt": _attempt, "text": chunk}}
                        ),
                    )
                else:
                    result = chat_completion(
                        cfg,
                        history,
                        timeout_s=settings.llm_timeout_s,
                        temperature=settings.llm_temperature,
                        max_tokens=settings.llm_max_tokens,
                    )
                called_model = result.model
                raw_content = result.content
                script = extract_code(result.content)
                _emit_stage(
                    emit,
                    "llm",
                    "done",
                    attempt=attempt_no,
                    duration_ms=int((time.monotonic() - llm_started) * 1000),
                    model=result.model,
                )
            except LLMError as exc:
                error = f"LLM call failed: {exc}"
                _emit_stage(
                    emit,
                    "llm",
                    "error",
                    attempt=attempt_no,
                    duration_ms=int((time.monotonic() - llm_started) * 1000),
                    error=str(exc),
                )

            run: CadRunResult | None = None
            if script is not None:
                _emit_stage(emit, "validate", "start", attempt=attempt_no)
                validate_started = time.monotonic()
                try:
                    check_script(script, max_chars=settings.cad_max_script_chars)
                except ScriptRejected as exc:
                    error = f"ScriptRejected: {exc}"
                    _emit_stage(
                        emit,
                        "validate",
                        "error",
                        attempt=attempt_no,
                        duration_ms=int((time.monotonic() - validate_started) * 1000),
                        error=str(exc),
                    )
                else:
                    _emit_stage(
                        emit,
                        "validate",
                        "done",
                        attempt=attempt_no,
                        duration_ms=int((time.monotonic() - validate_started) * 1000),
                    )
                    _emit_stage(emit, "run", "start", attempt=attempt_no)
                    run_started = time.monotonic()
                    run = run_cad_script(script, task_id, f"a{attempt_no}", settings)
                    run_duration_ms = int((time.monotonic() - run_started) * 1000)
                    if run.ok:
                        _emit_stage(
                            emit,
                            "run",
                            "done",
                            attempt=attempt_no,
                            duration_ms=run_duration_ms,
                            triangles=_triangle_count(run),
                        )
                    else:
                        _emit_stage(
                            emit,
                            "run",
                            "error",
                            attempt=attempt_no,
                            duration_ms=run_duration_ms,
                            error=str(run.error or "CAD run failed"),
                        )

                duration_ms = int((time.monotonic() - started) * 1000)
                if run is not None and run.ok:
                    add_attempt(
                        db_path, task_id, kind="cad", attempt_no=attempt_no, source="llm",
                        script=script, error=None, ok=True, duration_ms=duration_ms,
                    )
                    attempts_view.append(
                        {"attempt_no": attempt_no, "source": "llm", "ok": True, "error": None, "duration_ms": duration_ms}
                    )
                    _emit_attempt(emit, attempt_no=attempt_no, source="llm", ok=True, error=None, duration_ms=duration_ms)
                    return _build_response(
                        prompt=prompt, task_id=task_id, script=script, run=run,
                        retries=attempt_no - 1, source="llm", model=called_model, attempts=attempts_view,
                    )
                if run is not None:
                    error = run.error or "CAD run failed"
            else:
                duration_ms = int((time.monotonic() - started) * 1000)

            add_attempt(
                db_path, task_id, kind="cad", attempt_no=attempt_no, source="llm",
                script=script, error=error, ok=False, duration_ms=duration_ms,
            )
            attempts_view.append(
                {"attempt_no": attempt_no, "source": "llm", "ok": False, "error": error, "duration_ms": duration_ms}
            )
            _emit_attempt(emit, attempt_no=attempt_no, source="llm", ok=False, error=error, duration_ms=duration_ms)

            if attempt_no < max_attempts:
                if raw_content is not None and script is not None:
                    history = history + [
                        {"role": "assistant", "content": raw_content[:8000]},
                        {"role": "user", "content": _fix_message(error or "", script)},
                    ]
                elif raw_content is not None:
                    history = history + [
                        {"role": "assistant", "content": raw_content[:8000]},
                        {"role": "user", "content": "Return ONLY the complete Python code block."},
                    ]
                # A transport/HTTP failure keeps the same conversation for the next try.

    # ---- cached fallback ----------------------------------------------------
    fallback_started = time.monotonic()
    _emit_stage(emit, "fallback", "start")
    case = fallbacks.match_fallback(prompt)
    run = run_cad_script(case.script, task_id, "fb", settings)
    fallback_duration_ms = int((time.monotonic() - fallback_started) * 1000)
    if run.ok:
        _emit_stage(emit, "fallback", "done", duration_ms=fallback_duration_ms, triangles=_triangle_count(run))
    else:
        _emit_stage(
            emit,
            "fallback",
            "error",
            duration_ms=fallback_duration_ms,
            triangles=_triangle_count(run),
            error=str(run.error or "fallback CAD failed"),
        )
    attempt_no = len(attempts_view) + 1
    add_attempt(
        db_path, task_id, kind="cad", attempt_no=attempt_no, source="fallback",
        script=case.script, error=None if run.ok else run.error, ok=run.ok, duration_ms=run.duration_ms,
    )
    attempts_view.append(
        {"attempt_no": attempt_no, "source": "fallback", "ok": run.ok,
         "error": None if run.ok else run.error, "duration_ms": run.duration_ms}
    )
    _emit_attempt(
        emit,
        attempt_no=attempt_no,
        source="fallback",
        ok=run.ok,
        error=None if run.ok else run.error,
        duration_ms=run.duration_ms,
    )
    if not run.ok:
        raise RuntimeError(f"fallback CAD script failed: {run.error}")
    # `retries` counts corrective retries after the initial attempt (initial + N retries = N;
    # 0 when the LLM was never called).
    retries = max(0, llm_attempts - 1)
    return _build_response(
        prompt=prompt, task_id=task_id, script=case.script, run=run,
        retries=retries, source="fallback", model=called_model, attempts=attempts_view,
    )
