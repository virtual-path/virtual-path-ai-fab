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
from dataclasses import fields as dataclass_fields, is_dataclass
from pathlib import Path
from typing import Any, Callable

from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.cad.static_check import ScriptRejected, check_script
from app.config import Settings
from app.diagnostics import GenerationTrace, completion_endpoint, runtime_snapshot
from app.llm.client import LLMError, chat_completion, load_llm_config, stream_chat_completion
from app.materials import estimate_mass_kg, resolve_material
from app.storage import add_attempt

SYSTEM_PROMPT = """
You are a senior CAD engineer. You write build123d 0.15 (Python) scripts for machinable parts.

OUTPUT FORMAT
- Reply with ONE Python code block only (```python ... ```). No prose.

HARD RULES (enforced by a sandbox)
1. The ONLY allowed imports are `from build123d import *` and `import math`.
2. Define a top-level literal dict `PARAMS = {...}` with every driving dimension in millimetres, feature counts, and the keys `"shape"`, `"material"` (string) and `"assumptions"` (list of short Chinese sentences). Plain numbers, strings and lists only.
3. Define `def build_part():` that returns a build123d Part/Solid/Compound, and assign `part = build_part()` at module level.
4. Do NOT export or read files, do not print results, do not use os/sys/subprocess/socket/eval/exec/open, and do not access attributes starting with `__`.
5. Keep it robust: up to 200 lines, under 8 seconds, all units millimetres. Prefer builder mode (BuildPart / BuildSketch / extrude). Avoid fillets/chamfers on ambiguous edge selections; if a feature is risky, skip it rather than fail.

MATERIAL
- The user message gives the material to use (`Material: ...`). Use it, put `"material": "<that name>"` in PARAMS and size features for manufacturing it. If there is no Material line and the prompt names a material, honour the prompt and set `PARAMS["material"]` to it.

ASSUMPTIONS - HONEST ENGINEERING (very important)
- `PARAMS["assumptions"]` lists, as short Chinese sentences, EVERY value you had to assume: missing overall size/thickness, hole layout or pitch, wall thickness around a bore, material, thread modelling, standard parts.
- Honour EVERY explicit number and count in the prompt exactly. NEVER silently invent or change key dimensions.
- Choose manufacturable proportions: keep real wall thickness around bores (a Ø300 bore needs a plate at least ~420 mm wide, wall >= 15 mm) and a sane thickness for the size.
- If the request is ambiguous or geometrically contradictory (e.g. "四角40个M8安装孔" cannot mean 40 holes at four corners), pick the most reasonable manufacturable reading that keeps the explicit count (e.g. 40 holes equally spaced on a pitch circle), explain the choice in `assumptions`, and state what was missing and what you chose. If a feature is unworkable, use a sensible reading and say so in `assumptions`.
- Threads such as M8: model the hole as a Ø6.8 tap drill (or Ø8.4 clearance) and record both the thread spec and the modelled diameter in PARAMS (e.g. `"mount_hole": "M8"`, `"mount_hole_d_mm": 6.8`) and mention which in `assumptions`.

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
    "material": "45钢",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
    "assumptions": [
        "未注明外形与厚度：取120×120×12mm，中心孔Ø30，四角4×M8通孔（Ø8.4）。",
    ],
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
    "material": "45钢",
    "flange_d_mm": 72.0,
    "flange_t_mm": 10.0,
    "boss_d_mm": 38.0,
    "boss_length_mm": 30.0,
    "bore_d_mm": 20.0,
    "bolt_circle_d_mm": 56.0,
    "bolt_hole_count": 6,
    "bolt_hole_d_mm": 6.6,
    "assumptions": ["未注明材料与公差：按45钢、一般公差GB/T 1804-m制造。"],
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

EXAMPLE 3 (ambiguous request: "方形法兰盘，中心孔300mm，四角40个M8安装孔" - assumptions recorded)
```python
from build123d import *

PARAMS = {
    "shape": "large_flange",
    "material": "45钢",
    "size_mm": 420.0,
    "thickness_mm": 25.0,
    "center_bore_d_mm": 300.0,
    "mount_hole_count": 40,
    "mount_hole": "M8",
    "mount_hole_d_mm": 6.8,
    "mount_hole_pcd_mm": 376.0,
    "assumptions": [
        "未给出外形与厚度：按中心孔Ø300四周留壁厚约16mm，取420×420×25mm。",
        "“四角40个M8安装孔”无法在四角布置：按Ø376分度圆均布40个M8螺纹底孔Ø6.8。",
    ],
}


def build_part():
    with BuildPart() as flange:
        with BuildSketch():
            Rectangle(PARAMS["size_mm"], PARAMS["size_mm"])
            Circle(PARAMS["center_bore_d_mm"] / 2, mode=Mode.SUBTRACT)
            with PolarLocations(PARAMS["mount_hole_pcd_mm"] / 2, PARAMS["mount_hole_count"]):
                Circle(PARAMS["mount_hole_d_mm"] / 2, mode=Mode.SUBTRACT)
        extrude(amount=PARAMS["thickness_mm"])
    return flange.part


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
        "Do not drop PARAMS[\"material\"] or PARAMS[\"assumptions\"]: keep the material name from the user message and "
        "keep the assumptions list accurate (short Chinese sentences; update it if you change any dimension, and "
        "never silently invent key dimensions).\n"
        "Top pitfalls: do not pass `centered=` (CadQuery only; use align=(Align.CENTER, Align.CENTER, Align.MIN)); "
        "allowed imports are ONLY build123d and math; define PARAMS and build_part() and assign part = build_part(); "
        "keep fillet/chamfer edge selections simple or skip them."
    )


MAX_ASSUMPTIONS = 12
MAX_ASSUMPTION_CHARS = 300


def _clean_assumptions(value: Any) -> list[str]:
    """Keep at most 12 trimmed, non-empty assumption strings (300 chars each); ignore non-lists."""
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())
        if not text:
            continue
        cleaned.append(text[:MAX_ASSUMPTION_CHARS])
        if len(cleaned) >= MAX_ASSUMPTIONS:
            break
    return cleaned


def _material_prompt_line(material: dict[str, Any]) -> str:
    hardness = str(material.get("hardness") or "").strip()
    hardness_part = f", hardness {hardness}" if hardness and hardness not in ("—", "-", "不适用", "N/A") else ""
    return (
        f"Material: {material.get('name')} ({material.get('standard')}, density {material.get('density_g_cm3')} g/cm³, "
        f"{material.get('heat_treatment')}{hardness_part}). Use this material regardless of the prompt; "
        f"put \"material\": \"{material.get('name')}\" in PARAMS. "
        f"Material source: {material.get('source')}."
    )


def _design_request(prompt: str, material: dict[str, Any]) -> str:
    return f"Design this part as a build123d script:\n{prompt}\n\n{_material_prompt_line(material)}"


_QA_WARNINGS_CAP = 6
_QA_DFM_ITEMS_CAP = 10
_QA_CHECK_DETAIL_CHARS = 200
_QA_SEVERITY_RANK = {"error": 0, "warn": 1, "info": 2}
_QA_STATUSES = ("passed", "warnings", "failed")


def _qa_text(value: Any, limit: int | None = None) -> str:
    """Single-line trimmed text; optionally capped (with an ellipsis) to at most `limit` chars."""
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _qa_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not (number >= 0) or number == float("inf") or number != number:
        return None
    return int(number)


def _compact_qa(qa: Any) -> dict[str, Any] | None:
    """Build the compact QA summary attached to the generate response.

    Returns None when there is no QA result (legacy runs) — a passing QA is never
    synthesized.  The full 14-check report stays in ``drawing_qa.json``.  Shape::

        {"status": "passed"|"warnings"|"failed", "publishable": bool,
         "drawing_number": str|None, "revision": str|None,
         "generated_at": str|None, "geometry_sha256": str|None,
         "errors": [str, ...], "warnings": [str, ...] (capped at 6),
         "summary": {"pass": n, "warn": n, "fail": n},
         "dfm": {"items": [{rule_id, severity, title, message, suggestion,
                            targets}] (warn/error first, capped at 10),
                 "summary": {"error": n, "warn": n, "info": n}},
         "checks": [{id, title, status, detail (<= 200 chars)} ... all checks]}

    Deterministic and tolerant of missing / partial keys in `qa`.
    """
    if not isinstance(qa, dict) or not qa:
        return None

    raw_checks = qa.get("checks") if isinstance(qa.get("checks"), list) else []
    checks: list[dict[str, Any]] = []
    counted = {"pass": 0, "warn": 0, "fail": 0}
    for entry in raw_checks:
        if not isinstance(entry, dict):
            continue
        status = _qa_text(entry.get("status")).lower() or "fail"
        checks.append({
            "id": _qa_text(entry.get("id")),
            "title": _qa_text(entry.get("title")),
            "status": status,
            "detail": _qa_text(entry.get("detail"), _QA_CHECK_DETAIL_CHARS),
        })
        if status in counted:
            counted[status] += 1
    raw_summary = qa.get("summary") if isinstance(qa.get("summary"), dict) else {}
    summary: dict[str, int] = {}
    for key in ("pass", "warn", "fail"):
        value = _qa_count(raw_summary.get(key))
        summary[key] = counted[key] if value is None else value

    raw_errors = qa.get("errors") if isinstance(qa.get("errors"), list) else []
    errors = [text for text in (_qa_text(item) for item in raw_errors) if text]
    raw_warnings = qa.get("warnings") if isinstance(qa.get("warnings"), list) else []
    all_warnings = [text for text in (_qa_text(item) for item in raw_warnings) if text]
    warnings = all_warnings[:_QA_WARNINGS_CAP]

    dfm_raw = qa.get("dfm")
    dfm_items_raw: list[Any]
    dfm_summary_raw: dict[str, Any]
    if isinstance(dfm_raw, dict):
        dfm_items_raw = dfm_raw.get("items") if isinstance(dfm_raw.get("items"), list) else []
        dfm_summary_raw = dfm_raw.get("summary") if isinstance(dfm_raw.get("summary"), dict) else {}
    elif isinstance(dfm_raw, list):
        dfm_items_raw, dfm_summary_raw = dfm_raw, {}
    else:
        dfm_items_raw, dfm_summary_raw = [], {}
    dfm_items: list[dict[str, Any]] = []
    dfm_counted = {"error": 0, "warn": 0, "info": 0}
    for entry in dfm_items_raw:
        if not isinstance(entry, dict):
            continue
        severity = _qa_text(entry.get("severity")).lower()
        if severity == "warning":
            severity = "warn"
        if severity not in dfm_counted:
            severity = "info"
        dfm_counted[severity] += 1
        targets_raw = entry.get("targets") if isinstance(entry.get("targets"), list) else []
        dfm_items.append({
            "rule_id": _qa_text(entry.get("rule_id")),
            "severity": severity,
            "title": _qa_text(entry.get("title")),
            "message": _qa_text(entry.get("message")),
            "suggestion": _qa_text(entry.get("suggestion")),
            "targets": [str(target) for target in targets_raw if isinstance(target, str)],
        })
    dfm_summary: dict[str, int] = {}
    for key in ("error", "warn", "info"):
        value = _qa_count(dfm_summary_raw.get(key))
        dfm_summary[key] = dfm_counted[key] if value is None else value
    # warn/error findings first (error -> warn -> info), stable within a severity, capped
    dfm_ordered = sorted(dfm_items, key=lambda item: _QA_SEVERITY_RANK.get(item["severity"], 3))
    dfm = {"items": dfm_ordered[:_QA_DFM_ITEMS_CAP], "summary": dfm_summary}

    gate = qa.get("gate") if isinstance(qa.get("gate"), dict) else {}
    publishable = gate.get("publishable")
    if not isinstance(publishable, bool):
        publishable = qa.get("publishable") if isinstance(qa.get("publishable"), bool) else None
    status = _qa_text(qa.get("status")).lower()
    if publishable is None:
        # Derive only from explicit state; a missing gate never becomes a passing verdict.
        if status in ("passed", "warnings"):
            publishable = summary["fail"] == 0 and not errors
        else:
            publishable = False
    if status not in _QA_STATUSES:
        if not publishable or summary["fail"] > 0 or errors:
            status = "failed"
        elif summary["warn"] > 0 or warnings or dfm_summary["warn"] > 0 or dfm_summary["error"] > 0:
            status = "warnings"
        elif checks or summary["pass"] > 0 or publishable:
            status = "passed"
        else:
            status = "failed"
    if status == "failed" or not publishable:
        status, publishable = "failed", False

    trace = qa.get("traceability") if isinstance(qa.get("traceability"), dict) else {}

    def _identity(key: str) -> str | None:
        for source in (qa, trace):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    return {
        "status": status,
        "publishable": publishable,
        "drawing_number": _identity("drawing_number"),
        "revision": _identity("revision"),
        "generated_at": _identity("generated_at"),
        "geometry_sha256": _identity("geometry_sha256"),
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
        "dfm": dfm,
        "checks": checks,
    }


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
    material: dict[str, Any],
    revision: str = "A",
    edit_history: list[dict[str, Any]] | None = None,
    edit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params = dict(run.params) if isinstance(run.params, dict) else {}
    if not isinstance(params.get("material"), str) or not params.get("material", "").strip():
        params["material"] = material.get("name")
    # Assumptions come from PARAMS (LLM scripts, user script edits); cached fallback scripts
    # carry no assumptions key, so they stay [] unless the user adds one explicitly.
    assumptions = _clean_assumptions(params.get("assumptions"))
    metrics = dict(run.metrics) if isinstance(run.metrics, dict) else {}
    # Same formula/rounding as the worker (round(volume * density / 1e6, 3)): one consistent mass.
    metrics["mass_kg"] = estimate_mass_kg(metrics.get("volume_mm3"), material.get("density_g_cm3"))
    raw_views = getattr(run, "drawing_views", None)
    drawing_views = [dict(view) for view in raw_views if isinstance(view, dict)] if isinstance(raw_views, list) else []
    raw_drawing_edit = getattr(run, "drawing_edit", None)
    drawing_edit = raw_drawing_edit if isinstance(raw_drawing_edit, dict) else None
    history = [dict(item) for item in edit_history if isinstance(item, dict)] if isinstance(edit_history, list) else []
    run_revision = getattr(run, "revision", None)
    resolved_revision = (
        revision if isinstance(revision, str) and revision.strip()
        else (run_revision.strip() if isinstance(run_revision, str) and run_revision.strip() else "A")
    )
    return {
        "task_id": task_id,
        "prompt": prompt,
        "script": script,
        "stl_url": run.stl_url,
        "step_url": run.step_url,
        "drawing_dxf_url": run.drawing_dxf_url,
        "drawing_svg_url": run.drawing_svg_url,
        "drawing_pdf_url": getattr(run, "drawing_pdf_url", None),
        "drawing_qa_url": getattr(run, "drawing_qa_url", None),
        "mbd_url": getattr(run, "mbd_url", None),
        "drawing_error": run.drawing_error,
        "drawing_qa": _compact_qa(getattr(run, "drawing_qa", None)),
        "drawing_views": drawing_views,
        "drawing_edit": drawing_edit,
        "revision": resolved_revision,
        "edit_history": history,
        "edit": edit if isinstance(edit, dict) else None,
        "params": params,
        "retries": retries,
        "source": source,
        "model": model,
        "metrics": metrics,
        "attempts": attempts,
        "material": dict(material),
        "assumptions": assumptions,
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


def _emit_stage(
    emit: Callable[[dict[str, Any]], None] | None,
    stage: str,
    status: str,
    *,
    trace: GenerationTrace | None = None,
    **fields: Any,
) -> None:
    # The optional trace mirrors every stage event (in both streaming and sync paths);
    # the SSE payload stays exactly `{stage, status, **fields}`.
    if trace is not None:
        trace.record("stage", stage=stage, status=status, **fields)
    if emit is None:
        return
    emit({"event": "stage", "data": {"stage": stage, "status": status, **fields}})


def _cap_text(value: Any, limit: int) -> str:
    text = "" if value is None else str(value)
    return text[:limit]


_TOKEN_BUDGET_CEILING = 8192
_TOKEN_BUDGET_FLOOR = 4096


def _is_reasoning_only_error(message: str) -> bool:
    """True for the 'empty content — only reasoning_content was returned' LLM failure."""
    lowered = (message or "").lower()
    return "only reasoning_content" in lowered or ("empty content" in lowered and "reasoning" in lowered)


def _cad_run_fields(
    run: CadRunResult,
    *,
    attempt_no: int,
    tag: str,
    source: str,
    measured_duration_ms: int | None = None,
) -> dict[str, Any]:
    """Serialise a CadRunResult for the trace, including future optional attributes."""
    duration = getattr(run, "duration_ms", None)
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        duration = measured_duration_ms
    error = getattr(run, "error", None)
    fields: dict[str, Any] = {
        "attempt_no": attempt_no,
        "source": source,
        "tag": tag,
        "ok": bool(getattr(run, "ok", False)),
        "duration_ms": duration,
        "error": _cap_text(error, 8000) if error else None,
        "stdout": _cap_text(getattr(run, "stdout", "") or "", 20000),
        "stderr": _cap_text(getattr(run, "stderr", "") or "", 20000),
        "worker_exit_code": getattr(run, "worker_exit_code", None),
        "params": getattr(run, "params", None),
        "metrics": getattr(run, "metrics", None),
        "drawing_dxf_url": getattr(run, "drawing_dxf_url", None),
        "drawing_svg_url": getattr(run, "drawing_svg_url", None),
        "drawing_error": getattr(run, "drawing_error", None),
    }
    known = {
        "ok", "error", "params", "metrics", "stl_url", "step_url", "drawing_dxf_url",
        "drawing_svg_url", "drawing_error", "duration_ms", "stdout", "stderr", "worker_exit_code",
        "revision", "drawing_views", "drawing_edit",
    }
    try:
        if is_dataclass(run):
            for item in dataclass_fields(run):
                if item.name not in known and item.name not in fields:
                    fields[item.name] = getattr(run, item.name, None)
    except Exception:
        pass
    # Future MBD/QA fields may be attached dynamically; probe the common names too.
    for name in ("drawing_pdf_url", "drawing_qa_url", "mbd_url", "dfm_url", "drawing_info", "drawing_qa", "mbd", "dfm"):
        if name not in fields:
            value = getattr(run, name, None)
            if value is not None:
                fields[name] = value
    return fields


def _trace_run_done(trace: GenerationTrace | None, task_id: str, response: dict[str, Any], run: CadRunResult | None = None) -> None:
    if trace is None:
        return
    material = response.get("material") if isinstance(response.get("material"), dict) else {}
    trace.record(
        "run_done",
        task_id=task_id,
        source=response.get("source"),
        retries=response.get("retries"),
        model=response.get("model"),
        material={"id": material.get("id"), "name": material.get("name")},
        assumptions=response.get("assumptions"),
        metrics=response.get("metrics"),
        drawing_dxf_url=response.get("drawing_dxf_url"),
        drawing_svg_url=response.get("drawing_svg_url"),
        drawing_pdf_url=response.get("drawing_pdf_url") or (getattr(run, "drawing_pdf_url", None) if run is not None else None),
        drawing_error=response.get("drawing_error"),
        drawing_qa_url=response.get("drawing_qa_url") or (getattr(run, "drawing_qa_url", None) if run is not None else None),
        mbd_url=response.get("mbd_url") or (getattr(run, "mbd_url", None) if run is not None else None),
        script_chars=len(response.get("script") or "") if isinstance(response.get("script"), str) else 0,
        params=response.get("params"),
    )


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
    material: str | None = None,
    trace: GenerationTrace | None = None,
) -> dict[str, Any]:
    """Generate (or fall back to) a build123d script for `prompt` and publish its STL/STEP.

    When `on_event` is given, progress events (`stage`, `llm_delta`, `attempt`) are pushed
    to it and the LLM is called via the streaming client; without it the synchronous
    `chat_completion` is used and no events are emitted. Callback errors are ignored.

    `material` is the optional UI selection (id, name or alias). It is resolved once
    here (selected -> detected from the prompt -> default 45 steel) and carried through
    the LLM message, every CAD run (`material.json`) and the returned payload.

    `trace` is an optional diagnostics recorder; when given, the generation process
    (LLM requests/replies/stream deltas, validation, CAD worker output, retries,
    fallback) is recorded without changing events or the return value.
    """
    if trace is not None:
        try:
            trace.add_secret(getattr(settings, "llm_api_key", "") or "")
            trace.record("run_start", prompt=prompt, material_requested=material, **runtime_snapshot(settings))
        except Exception:
            pass
    try:
        return _generate_cad_impl(prompt, task_id, settings, on_event, material, trace)
    except Exception as exc:
        if trace is not None:
            trace.record("run_error", error=str(exc) or type(exc).__name__, error_type=type(exc).__name__)
        raise


def _generate_cad_impl(
    prompt: str,
    task_id: str,
    settings: Settings,
    on_event: Callable[[dict[str, Any]], None] | None,
    material: str | None,
    trace: GenerationTrace | None,
) -> dict[str, Any]:
    db_path: Path = settings.db_path
    emit = _make_emit(on_event)
    resolved_material = resolve_material(material, prompt)

    understand_started = time.monotonic()
    _emit_stage(emit, "understand", "start", trace=trace)
    cfg = load_llm_config(settings, db_path)
    if trace is not None:
        trace.add_secret(cfg.api_key)
    attempts_view: list[dict[str, Any]] = []
    history: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _design_request(prompt, resolved_material)},
    ]
    # cache never calls the LLM; live always tries (missing config fails each attempt);
    # auto calls only when base URL + model (+ key for remote endpoints) are configured.
    use_llm = cfg.mode == "live" or (cfg.mode != "cache" and cfg.configured())
    _emit_stage(emit, "understand", "done", trace=trace, duration_ms=int((time.monotonic() - understand_started) * 1000))
    llm_attempts = 0
    called_model: str | None = None
    max_attempts = 1 + settings.llm_max_retries
    # Reasoning-only models can burn the whole default budget on hidden reasoning and
    # return empty content; escalate the budget for subsequent attempts when that happens.
    attempt_max_tokens = settings.llm_max_tokens

    if use_llm:
        for attempt_no in range(1, max_attempts + 1):
            llm_attempts = attempt_no
            started = time.monotonic()
            script: str | None = None
            raw_content: str | None = None
            error: str | None = None
            _emit_stage(emit, "llm", "start", attempt=attempt_no, trace=trace)
            llm_started = time.monotonic()
            streamed = emit is not None
            delta_count = 0
            first_token_ms: int | None = None
            partial_chunks: list[str] = []
            if trace is not None:
                messages_snapshot = [
                    {"role": str(item.get("role", "")), "content": str(item.get("content", ""))}
                    for item in history
                ]
                trace.record(
                    "llm_request",
                    attempt_no=attempt_no,
                    model=cfg.model,
                    endpoint=completion_endpoint(cfg.base_url),
                    messages=messages_snapshot,
                    message_chars=sum(len(item["content"]) for item in messages_snapshot),
                    stream=streamed,
                    max_tokens=attempt_max_tokens,
                )

            def _on_delta(chunk: str, _attempt: int = attempt_no) -> None:
                nonlocal delta_count, first_token_ms
                if trace is not None:
                    if first_token_ms is None:
                        first_token_ms = int((time.monotonic() - llm_started) * 1000)
                    delta_count += 1
                    partial_chunks.append(str(chunk))
                    trace.record("llm_delta", attempt_no=_attempt, text=chunk)
                if emit is not None:
                    emit({"event": "llm_delta", "data": {"attempt": _attempt, "text": chunk}})

            try:
                if streamed:
                    result = stream_chat_completion(
                        cfg,
                        history,
                        timeout_s=settings.llm_timeout_s,
                        temperature=settings.llm_temperature,
                        max_tokens=attempt_max_tokens,
                        on_delta=_on_delta,
                    )
                else:
                    result = chat_completion(
                        cfg,
                        history,
                        timeout_s=settings.llm_timeout_s,
                        temperature=settings.llm_temperature,
                        max_tokens=attempt_max_tokens,
                    )
                called_model = result.model
                raw_content = result.content
                llm_duration_ms = int((time.monotonic() - llm_started) * 1000)
                if trace is not None:
                    trace.record(
                        "llm_response",
                        attempt_no=attempt_no,
                        model_returned=result.model,
                        duration_ms=llm_duration_ms,
                        first_token_ms=first_token_ms if streamed else None,
                        delta_count=delta_count,
                        content_chars=len(result.content or ""),
                        content=result.content,
                    )
                try:
                    script = extract_code(result.content)
                except Exception as exc:
                    if trace is not None:
                        trace.record(
                            "extract",
                            attempt_no=attempt_no,
                            script_chars=0,
                            ok=False,
                            error=f"{type(exc).__name__}: {exc}",
                        )
                    raise
                extract_ok = bool(script and script.strip())
                if trace is not None:
                    trace.record(
                        "extract",
                        attempt_no=attempt_no,
                        script_chars=len(script or ""),
                        ok=extract_ok,
                        error=None if extract_ok else "extracted script is empty",
                        script=script,
                    )
                _emit_stage(
                    emit,
                    "llm",
                    "done",
                    trace=trace,
                    attempt=attempt_no,
                    duration_ms=llm_duration_ms,
                    model=result.model,
                )
            except LLMError as exc:
                error = f"LLM call failed: {exc}"
                llm_duration_ms = int((time.monotonic() - llm_started) * 1000)
                if trace is not None:
                    partial = "".join(partial_chunks)
                    trace.record(
                        "llm_error",
                        attempt_no=attempt_no,
                        duration_ms=llm_duration_ms,
                        error=str(exc),
                        partial_content_chars=len(partial) if partial else 0,
                        partial_content=partial or None,
                        first_token_ms=first_token_ms,
                    )
                _emit_stage(
                    emit,
                    "llm",
                    "error",
                    trace=trace,
                    attempt=attempt_no,
                    duration_ms=llm_duration_ms,
                    error=str(exc),
                )
                # Reasoning-only / empty-content failures get a larger completion budget
                # for the remaining attempts of this run (never reset, capped at 8192).
                if attempt_no < max_attempts and _is_reasoning_only_error(str(exc)):
                    escalated = min(_TOKEN_BUDGET_CEILING, max(_TOKEN_BUDGET_FLOOR, attempt_max_tokens * 2))
                    if escalated != attempt_max_tokens:
                        previous_budget = attempt_max_tokens
                        attempt_max_tokens = escalated
                        if trace is not None:
                            trace.record(
                                "token_budget",
                                attempt_no=attempt_no + 1,
                                **{"from": previous_budget, "to": attempt_max_tokens, "reason": "reasoning_only"},
                            )

            run: CadRunResult | None = None
            if script is not None:
                _emit_stage(emit, "validate", "start", attempt=attempt_no, trace=trace)
                validate_started = time.monotonic()
                try:
                    check_script(script, max_chars=settings.cad_max_script_chars)
                except ScriptRejected as exc:
                    error = f"ScriptRejected: {exc}"
                    validate_duration_ms = int((time.monotonic() - validate_started) * 1000)
                    if trace is not None:
                        trace.record(
                            "validate",
                            attempt_no=attempt_no,
                            ok=False,
                            error=str(exc),
                            duration_ms=validate_duration_ms,
                        )
                    _emit_stage(
                        emit,
                        "validate",
                        "error",
                        trace=trace,
                        attempt=attempt_no,
                        duration_ms=validate_duration_ms,
                        error=str(exc),
                    )
                else:
                    validate_duration_ms = int((time.monotonic() - validate_started) * 1000)
                    if trace is not None:
                        trace.record(
                            "validate",
                            attempt_no=attempt_no,
                            ok=True,
                            error=None,
                            duration_ms=validate_duration_ms,
                        )
                    _emit_stage(
                        emit,
                        "validate",
                        "done",
                        trace=trace,
                        attempt=attempt_no,
                        duration_ms=validate_duration_ms,
                    )
                    _emit_stage(emit, "run", "start", attempt=attempt_no, trace=trace)
                    run_started = time.monotonic()
                    run = run_cad_script(script, task_id, f"a{attempt_no}", settings, material=resolved_material)
                    run_duration_ms = int((time.monotonic() - run_started) * 1000)
                    if trace is not None:
                        trace.record(
                            "cad_run",
                            **_cad_run_fields(
                                run,
                                attempt_no=attempt_no,
                                tag=f"a{attempt_no}",
                                source="llm",
                                measured_duration_ms=run_duration_ms,
                            ),
                        )
                    if run.ok:
                        _emit_stage(
                            emit,
                            "run",
                            "done",
                            trace=trace,
                            attempt=attempt_no,
                            duration_ms=run_duration_ms,
                            triangles=_triangle_count(run),
                        )
                    else:
                        _emit_stage(
                            emit,
                            "run",
                            "error",
                            trace=trace,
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
                    response = _build_response(
                        prompt=prompt, task_id=task_id, script=script, run=run,
                        retries=attempt_no - 1, source="llm", model=called_model, attempts=attempts_view,
                        material=resolved_material,
                    )
                    _trace_run_done(trace, task_id, response, run)
                    return response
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
                    feedback = _fix_message(error or "", script)
                    if trace is not None:
                        trace.record(
                            "retry_feedback",
                            attempt_no=attempt_no,
                            message=feedback,
                            history_len=len(history) + 2,
                            next_attempt=attempt_no + 1,
                        )
                    history = history + [
                        {"role": "assistant", "content": raw_content[:8000]},
                        {"role": "user", "content": feedback},
                    ]
                elif raw_content is not None:
                    feedback = "Return ONLY the complete Python code block."
                    if trace is not None:
                        trace.record(
                            "retry_feedback",
                            attempt_no=attempt_no,
                            message=feedback,
                            history_len=len(history) + 2,
                            next_attempt=attempt_no + 1,
                        )
                    history = history + [
                        {"role": "assistant", "content": raw_content[:8000]},
                        {"role": "user", "content": feedback},
                    ]
                else:
                    # A transport/HTTP failure keeps the same conversation for the next try.
                    if trace is not None:
                        trace.record(
                            "retry_feedback",
                            attempt_no=attempt_no,
                            message=None,
                            history_len=len(history),
                            next_attempt=attempt_no + 1,
                        )

    # ---- cached fallback ----------------------------------------------------
    fallback_started = time.monotonic()
    _emit_stage(emit, "fallback", "start", trace=trace)
    case = fallbacks.match_fallback(prompt)
    run = run_cad_script(case.script, task_id, "fb", settings, material=resolved_material)
    fallback_duration_ms = int((time.monotonic() - fallback_started) * 1000)
    attempt_no = len(attempts_view) + 1
    if trace is not None:
        trace.record(
            "cad_run",
            **_cad_run_fields(
                run,
                attempt_no=attempt_no,
                tag="fb",
                source="fallback",
                measured_duration_ms=fallback_duration_ms,
            ),
        )
        trace.record(
            "fallback",
            attempt_no=attempt_no,
            case_id=getattr(case, "id", None),
            case_title=getattr(case, "title", None),
            script_chars=len(case.script or ""),
            script=case.script,
            ok=bool(run.ok),
            duration_ms=fallback_duration_ms,
            error=None if run.ok else (run.error or "fallback CAD failed"),
            params=getattr(run, "params", None) if run.ok else None,
            metrics=getattr(run, "metrics", None) if run.ok else None,
            worker_exit_code=getattr(run, "worker_exit_code", None),
            stdout=_cap_text(getattr(run, "stdout", "") or "", 20000),
            stderr=_cap_text(getattr(run, "stderr", "") or "", 20000),
        )
    if run.ok:
        _emit_stage(
            emit, "fallback", "done", trace=trace, duration_ms=fallback_duration_ms, triangles=_triangle_count(run)
        )
    else:
        _emit_stage(
            emit,
            "fallback",
            "error",
            trace=trace,
            duration_ms=fallback_duration_ms,
            triangles=_triangle_count(run),
            error=str(run.error or "fallback CAD failed"),
        )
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
    response = _build_response(
        prompt=prompt, task_id=task_id, script=case.script, run=run,
        retries=retries, source="fallback", model=called_model, attempts=attempts_view,
        material=resolved_material,
    )
    _trace_run_done(trace, task_id, response, run)
    return response
