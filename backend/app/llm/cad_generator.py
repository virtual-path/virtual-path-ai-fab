"""LLM -> build123d script generation with a traceback feedback loop.

Loop (1 initial attempt + up to LLM_MAX_RETRIES corrective retries):
  LLM call -> extract Python block -> static check + sandboxed run
  success -> return script + params + STL/STEP URLs
  failure -> append traceback to the conversation and ask for a fix

No silent substitution:
- When the LLM was actually attempted (mode auto with a configured LLM, or mode live)
  and no attempt produced a usable part, the run raises a clear Chinese model-failure
  RuntimeError (the last error + actionable hints) — it NEVER falls back to a cached
  script. Definitive config/auth/endpoint errors (not configured, HTTP 401/403/404)
  fail fast after the first attempt.
- Only when the LLM was not attempted (LLM_MODE=cache, or auto with an incomplete LLM
  configuration) is the cached fallback allowed, and only when the prompt keyword-matches
  one of the six built-in example parts (`match_fallback_with_score` score > 0). An
  unmatched prompt raises instead of silently producing the default flange.
- Image runs (`image=...`) never use the cached fallback either.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import fields as dataclass_fields, is_dataclass
from pathlib import Path
from typing import Any, Callable, NoReturn

from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.cad.static_check import ScriptRejected, check_script
from app.config import Settings
from app.diagnostics import GenerationTrace, completion_endpoint, runtime_snapshot
from app.image_input import (
    image_meta,
    publish_reference_image,
    remove_reference_image,
    save_diagnostics_image,
)
from app.llm.client import (
    LLMError,
    chat_completion,
    load_llm_config,
    should_disable_thinking,
    stream_chat_completion,
)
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
5. Keep it robust and COMPLETE: at most ~200 lines total, under 8 seconds, all units millimetres. A reply cut off by the output limit is always rejected, so stay compact. Prefer builder mode or algebra mode. For complex assemblies (engines, gearboxes, machine tools...) model the recognisable main assembly with loops/helpers for repeated features (cylinders, pistons, rods, bolts) and skip hidden internals instead of writing a huge script. Avoid fillets/chamfers on ambiguous edge selections; if a feature is risky, skip it rather than fail.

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
- `BuildSketch` exposes `.sketch` (a Sketch; there is NO `.part`); `BuildPart` exposes `.part`. `extrude(amount=...)` is a BuildPart operation: inside `with BuildPart() as p:` place the `with BuildSketch(...): ...` block first and call `extrude(amount=...)` AFTER it (outside the BuildSketch block). Calling `extrude` inside `with BuildSketch(...)` raises `RuntimeError: extrude doesn't apply to ['BuildPart']`. Algebra mode: `solid = extrude(face, amount=...)`.
- `Vector`: distance is `.length` (lowercase — `.Length` raises AttributeError), direction `.normalized()`, then `.cross()` / `.dot()`. There is NO `Vector.rotation_to()` method. To model a cylinder/tube between points a and b: `a = Vector(a); b = Vector(b); d = b - a; mid = (a + b) * 0.5; cyl = Plane(origin=mid, z_dir=d) * Cylinder(r, d.length, align=(Align.CENTER, Align.CENTER, Align.CENTER))` (skip when `d.length <= 1e-6`). `Pos(x, y, z) * shape`, `Pos(x, y, z) * Rot(x, y, z) * shape` (degrees) and `Plane(origin=..., z_dir=...) * shape` are valid placements.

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
    message = (
        "The script failed. Fix it and return the COMPLETE corrected script in one ```python block.\n\n"
        f"Failure:\n{error[-2500:]}\n\n"
        f"Previous script:\n```python\n{script[:6000]}\n```\n\n"
        "Keep the same rules: imports only build123d/math, literal PARAMS dict, build_part() and part = build_part().\n"
        "Do not drop PARAMS[\"material\"] or PARAMS[\"assumptions\"]: keep the material name from the user message and "
        "keep the assumptions list accurate (short Chinese sentences; update it if you change any dimension, and "
        "never silently invent key dimensions).\n"
        "Top pitfalls: do not pass `centered=` (CadQuery only; use align=(Align.CENTER, Align.CENTER, Align.MIN)); "
        "allowed imports are ONLY build123d and math; define PARAMS and build_part() and assign part = build_part(); "
        "keep fillet/chamfer edge selections simple or skip them. build123d 0.15 Vector uses `.length` (lowercase; NO "
        "`.Length`) and has NO `rotation_to()` — orient cylinders with `Plane(origin=mid, z_dir=d) * Cylinder(...)`; "
        "call `extrude(...)` inside BuildPart AFTER the BuildSketch block (never inside BuildSketch) and read `sk.sketch` "
        "(BuildSketch has no `.part`); keep the script compact and complete so it fits the output budget."
    )
    lowered = (error or "").lower()
    if "syntaxerror" in lowered or "unterminated" in lowered:
        message += (
            " The reply looks truncated (SyntaxError / unterminated string or fence, or finish_reason=length): keep the script concise "
            "(≤ 200 lines), merge repeated features into loops/helpers, avoid huge PARAMS arrays or long comments, and return the COMPLETE script in one "
            "```python block so it fits within max tokens. The next attempt gets a larger output budget."
        )
    return message


# --------------------------------------------------------------------------- drawing/DFM QA-gate feedback

_QA_GATE_ERROR_PREFIX = "CAD 已生成但工程图 QA 门禁未通过："
_QA_GATE_ERROR_MAX_CHARS = 800
_QA_FIX_DETAIL_MAX_CHARS = 1800
_QA_FIX_GUIDANCE = (
    "Guidance: avoid overlapping holes or holes too close to each other/edges (ligaments must be positive and "
    "≥0.5 mm; keep ≥2×max diameter spacing where possible), respect wall thickness, keep PARAMS/assumptions "
    "accurate, ≤200 lines."
)


def _qa_gate_blocked(run: CadRunResult) -> bool:
    """True when the CAD solid built but the drawing/DFM QA gate blocked publishing.

    Legacy/mocked runs without a `drawing_qa` dict (None) are never blocked, and
    passing / warnings-only QA results (`publishable: True`) are never blocked.
    """
    qa = getattr(run, "drawing_qa", None)
    if not isinstance(qa, dict) or not qa:
        return False
    if qa.get("publishable") is False:
        return True
    gate = qa.get("gate")
    if isinstance(gate, dict) and gate.get("publishable") is False:
        return True
    status = qa.get("status")
    drawing_error = getattr(run, "drawing_error", None)
    if (
        isinstance(status, str)
        and status.strip().lower() == "failed"
        and isinstance(drawing_error, str)
        and drawing_error.strip()
    ):
        return True
    return False


_QA_RETRYABLE_MARKERS = (
    "DFM-SEVERITY",
    "HOLE_SPACING",
    "HOLE_EDGE_DISTANCE",
    "DEEP_HOLE",
    "SLENDERNESS",
    "THIN_WALL",
    "TOLERANCE_CAPABILITY",
)


def _qa_gate_retryable(run: CadRunResult) -> bool:
    """True when a QA-blocked run is likely caused by geometry the LLM can repair (DFM/geometric).

    Annotation/template failures (e.g. THICKNESS-DIM, title block, missing callouts) are fixed by
    the drawing engine, not by regenerating geometry, so they must not burn LLM retries.
    """
    if not _qa_gate_blocked(run):
        return False
    qa = getattr(run, "drawing_qa", None)
    if not isinstance(qa, dict):
        return False
    texts: list[str] = []
    raw_errors = qa.get("errors")
    if isinstance(raw_errors, list):
        texts.extend(str(item) for item in raw_errors)
    gate = qa.get("gate")
    if isinstance(gate, dict) and isinstance(gate.get("blocked_reasons"), list):
        texts.extend(str(item) for item in gate["blocked_reasons"])
    checks = qa.get("checks")
    if isinstance(checks, list):
        for check in checks:
            if isinstance(check, dict) and str(check.get("status") or "").lower() == "fail":
                texts.append(f"{check.get('id') or ''}: {check.get('detail') or ''}")
    dfm = qa.get("dfm")
    dfm_items: list[Any] = []
    if isinstance(dfm, dict) and isinstance(dfm.get("items"), list):
        dfm_items = dfm["items"]
    elif isinstance(dfm, list):
        dfm_items = dfm
    for item in dfm_items:
        if not isinstance(item, dict):
            continue
        severity = str(item.get("severity") or "").strip().lower()
        if severity in ("error", "fail", "failed", "critical"):
            texts.append(f"{item.get('rule_id') or ''}: {item.get('message') or item.get('title') or ''}")
    joined = "\n".join(texts)
    return any(marker in joined for marker in _QA_RETRYABLE_MARKERS)


def _qa_retry_affordable(run: CadRunResult, settings: Settings) -> bool:
    """False when a QA-feedback retry would likely time out the CAD worker.

    A QA retry regenerates the script and re-runs the whole CAD worker. When the blocked
    build already consumed more than 40% of the CAD timeout (36 s with the desktop's 90 s,
    24 s with the backend's default 60 s), the corrected (usually heavier) script has too
    little headroom: return the blocked result gracefully instead of burning the remaining
    attempts on CAD timeouts (a real V8-engine run spent 62-72 s per build and every QA
    retry hit the 90 s limit).
    """
    duration = getattr(run, "duration_ms", None)
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return True
    budget_ms = max(15.0, 0.4 * float(settings.cad_timeout_s)) * 1000.0
    return float(duration) < budget_ms


def _qa_failure_details(run: CadRunResult, *, limit: int = _QA_GATE_ERROR_MAX_CHARS) -> str:
    """Joined QA / DFM failure lines for retry feedback (deduplicated, truncated to `limit` chars)."""
    parts: list[str] = []

    def add(text: Any) -> None:
        cleaned = " ".join(str(text or "").split())
        if cleaned and cleaned not in parts:
            parts.append(cleaned)

    qa = getattr(run, "drawing_qa", None)
    if isinstance(qa, dict):
        raw_errors = qa.get("errors")
        if isinstance(raw_errors, list):
            for item in raw_errors:
                add(item)
        gate = qa.get("gate")
        if isinstance(gate, dict) and isinstance(gate.get("blocked_reasons"), list):
            for item in gate["blocked_reasons"]:
                add(item)
        dfm = qa.get("dfm")
        if isinstance(dfm, dict) and isinstance(dfm.get("items"), list):
            dfm_items = dfm["items"]
        elif isinstance(dfm, list):
            dfm_items = dfm
        else:
            dfm_items = []
        for item in dfm_items:
            if not isinstance(item, dict):
                continue
            severity = str(item.get("severity") or "").strip().lower()
            if severity not in ("error", "fail", "failed", "critical"):
                continue
            rule = str(item.get("rule_id") or "").strip()
            message = str(item.get("message") or item.get("title") or "").strip()
            if rule and message:
                add(f"{rule}: {message}")
            else:
                add(message or rule)
    if not parts:
        drawing_error = getattr(run, "drawing_error", None)
        if isinstance(drawing_error, str) and drawing_error.strip():
            add(drawing_error)
    joined = "\n".join(parts)
    if len(joined) > limit:
        joined = joined[: max(0, limit - 1)].rstrip() + "…"
    return joined


def _qa_gate_error(run: CadRunResult) -> str:
    """Attempt error text: prefix + first QA/DFM errors (whole string <= 800 chars)."""
    budget = max(0, _QA_GATE_ERROR_MAX_CHARS - len(_QA_GATE_ERROR_PREFIX))
    detail = _qa_failure_details(run, limit=budget) or "工程图 QA 门禁未通过（无详细原因）"
    text = _QA_GATE_ERROR_PREFIX + detail
    if len(text) > _QA_GATE_ERROR_MAX_CHARS:
        text = text[: _QA_GATE_ERROR_MAX_CHARS - 1].rstrip() + "…"
    return text


def _qa_fix_message(qa_detail: str, script: str) -> str:
    """Retry user message feeding drawing/DFM QA failures back to the model."""
    detail = (qa_detail or "").strip() or "工程图 QA 门禁未通过（无详细原因）"
    if len(detail) > _QA_FIX_DETAIL_MAX_CHARS:
        detail = detail[: _QA_FIX_DETAIL_MAX_CHARS - 1].rstrip() + "…"
    return (
        "The CAD script built a valid solid, but it failed the automatic drawing/DFM QA gate. "
        "Fix the geometry and return the COMPLETE corrected script in one ```python block so the QA gate passes.\n\n"
        f"QA/DFM failures:\n{detail}\n\n"
        f"{_QA_FIX_GUIDANCE}\n\n"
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


_IMAGE_DESIGN_INSTRUCTION = (
    "The user supplied a reference photo/drawing of the part. Infer geometry, features, material and "
    "approximate dimensions from the image; if dimensions are not stated/legible, choose manufacturable "
    "values and list every assumption in PARAMS[\"assumptions\"]; honor the user's text prompt as well. "
    "If the text prompt and the image disagree on an explicit dimension, follow the number stated in the "
    "text prompt and record the difference in PARAMS[\"assumptions\"]."
)


def _image_design_request(prompt: str, material: dict[str, Any]) -> str:
    """Text part of the multimodal design request (same rules as `_design_request` plus image guidance)."""
    return (
        "Design this part as a build123d script from the user's text request and the attached reference image.\n"
        f"{prompt}\n\n"
        f"{_IMAGE_DESIGN_INSTRUCTION}\n\n"
        f"{_material_prompt_line(material)}"
    )


def _image_user_message(prompt: str, material: dict[str, Any], image: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-compatible multimodal user message: text prompt + reference image data URL."""
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": _image_design_request(prompt, material)},
            {"type": "image_url", "image_url": {"url": image["data_url"]}},
        ],
    }


# --------------------------------------------------------------------------- trace snapshot sanitising

_DATA_URL_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+")


def _image_placeholder(image: dict[str, Any] | None = None, data_url: str | None = None) -> str:
    """Compact placeholder such as `<image:image/png, 12.3 KB>` — never the base64 payload."""
    mime = "image/png"
    size_bytes: int | None = None
    if isinstance(image, dict) and isinstance(image.get("bytes"), (bytes, bytearray)):
        size_bytes = len(image["bytes"])
        if isinstance(image.get("mime"), str) and image["mime"]:
            mime = image["mime"]
    if size_bytes is None and isinstance(data_url, str):
        match = re.match(r"data:([^;,]+);base64,(.*)$", data_url, re.DOTALL)
        if match:
            mime = match.group(1)
            payload = re.sub(r"\s+", "", match.group(2))
            size_bytes = max(0, (len(payload) * 3) // 4 - payload.count("="))
    if size_bytes is None:
        return f"<image:{mime}>"
    return f"<image:{mime}, {size_bytes / 1024.0:.1f} KB>"


def _sanitize_content_for_trace(content: Any, image: dict[str, Any] | None = None) -> Any:
    """Strip inline base64 image data URLs from chat message content before it reaches the trace."""
    if isinstance(content, str):
        return _DATA_URL_RE.sub(lambda match: _image_placeholder(image, match.group(0)), content)
    if isinstance(content, list):
        parts: list[Any] = []
        for part in content:
            if not isinstance(part, dict):
                parts.append(part if isinstance(part, str) else str(part))
                continue
            if str(part.get("type") or "") == "image_url":
                image_url = part.get("image_url")
                url = image_url.get("url") if isinstance(image_url, dict) else image_url
                placeholder = _image_placeholder(image, url if isinstance(url, str) else None)
                parts.append({"type": "image_url", "image_url": {"url": placeholder}})
                continue
            copied = dict(part)
            text = copied.get("text")
            if isinstance(text, str):
                copied["text"] = _sanitize_content_for_trace(text, image)
            parts.append(copied)
        return parts
    if content is None:
        return ""
    return _sanitize_content_for_trace(str(content), image)


def _snapshot_messages(history: list[dict[str, Any]], image: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """JSON-safe, base64-free copy of the conversation for `llm_request` trace events."""
    return [
        {"role": str(item.get("role", "")), "content": _sanitize_content_for_trace(item.get("content", ""), image)}
        for item in history
    ]


def _snapshot_chars(messages_snapshot: list[dict[str, Any]]) -> int:
    total = 0
    for item in messages_snapshot:
        content = item.get("content")
        total += len(content) if isinstance(content, str) else len(json.dumps(content, ensure_ascii=False))
    return total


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
    input_image_url: str | None = None,
    input_image: dict[str, Any] | None = None,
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
        "input_image_url": input_image_url if isinstance(input_image_url, str) and input_image_url else None,
        "input_image": dict(input_image) if isinstance(input_image, dict) else None,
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
# Output truncation is a different failure from reasoning-only empty content: with thinking
# disabled the script itself can exceed a small budget (complex assemblies, ~9000 chars), so a
# cut-off reply escalates the next attempt further — up to 16384 completion tokens.
_TRUNCATION_BUDGET_FLOOR = 8192
_TRUNCATION_BUDGET_CEILING = 16384
_TRUNCATION_ERROR_RE = re.compile(
    r"was never closed|unterminated|unexpected eof|expected an indented block|unexpected end of",
    re.IGNORECASE,
)


def _looks_truncated_script_error(error: str | None, finish_reason: str | None = None) -> bool:
    """True when the reply was cut off by the completion limit.

    `finish_reason == 'length'` is authoritative; when a gateway omits the stop reason, the
    EOF-style SyntaxError messages a truncated Python block produces are used as a fallback.
    """
    if (finish_reason or "").strip().lower() == "length":
        return True
    text = error or ""
    lowered = text.lower()
    if "syntaxerror" not in lowered and "scriptrejected" not in lowered:
        return False
    return bool(_TRUNCATION_ERROR_RE.search(text))


def _escalate_token_budget_for_truncation(budget: int) -> int:
    """Next completion budget after a truncated reply (floor 8192, doubled, capped at 16384)."""
    return min(_TRUNCATION_BUDGET_CEILING, max(_TRUNCATION_BUDGET_FLOOR, budget * 2))


def _is_reasoning_only_error(message: str) -> bool:
    """True for the 'empty content — only reasoning_content was returned' LLM failure."""
    lowered = (message or "").lower()
    return "only reasoning_content" in lowered or ("empty content" in lowered and "reasoning" in lowered)


_FAIL_FAST_HTTP_RE = re.compile(r"llm http (401|403|404)\b", re.IGNORECASE)


def _is_fail_fast_llm_error(message: str) -> bool:
    """True for definitive config/auth/endpoint errors that must not be retried identically.

    - `LLM is not configured (base_url/model missing)`
    - `LLM HTTP 401` / `LLM HTTP 403` (bad key, no permission, quota/billing auth)
    - `LLM HTTP 404` (wrong base_url/endpoint or unknown model name)

    Every other failure (429, 5xx, timeout, network, response shape, script/worker errors)
    keeps the existing retry loop with traceback feedback.
    """
    lowered = (message or "").lower()
    if "llm is not configured" in lowered or "base_url/model missing" in lowered:
        return True
    return bool(_FAIL_FAST_HTTP_RE.search(lowered))


def _last_attempt_error(attempts_view: list[dict[str, Any]]) -> str:
    """Last non-empty attempt error, first ~600 chars (for the user-facing failure message)."""
    for item in reversed(attempts_view):
        error = item.get("error")
        if isinstance(error, str) and error.strip():
            text = error.strip()
            prefix = "LLM call failed: "
            if text.startswith(prefix):
                text = text[len(prefix):].strip() or text
            return text if len(text) <= 600 else text[:600].rstrip() + "…"
    return "未知错误"


def _fail_llm_generation(model: str | None, attempts_view: list[dict[str, Any]]) -> NoReturn:
    """Policy A: the model was attempted and failed — report it, never run a cached fallback."""
    model_label = model.strip() if isinstance(model, str) and model.strip() else "未配置"
    count = len(attempts_view)
    last_error = _last_attempt_error(attempts_view)
    raise RuntimeError(
        f"模型调用失败，未生成模型：当前模型 {model_label} 无法完成本次生成（已尝试 {count} 次）。"
        "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。\n"
        f"最近错误：{last_error}"
    )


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
        input_image_url=response.get("input_image_url"),
        input_image=response.get("input_image"),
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
    image: dict[str, Any] | None = None,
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
    fallback) is recorded without changing events or the return value. Inline base64
    image data URLs are replaced by a compact `<image:image/png, N KB>` placeholder in
    `llm_request` snapshots so traces/diagnostics never embed image bytes.

    `image` is an optional prepared reference image (``prepare_image()`` dict). When
    given, the initial user message becomes an OpenAI-style multimodal content list
    (text + `image_url` data URL), retries keep the original multimodal content list,
    the canonical PNG is published to ``files/<task_id>/final/input.png`` on success and
    the response carries ``input_image_url`` + ``input_image`` metadata. An image run
    NEVER falls back to the cached text fallback: if every LLM attempt fails it raises
    ``RuntimeError`` (the reference PNG is kept only under ``data/diagnostics/<task_id>``).
    Text-only runs behave exactly as before and remove a stale ``final/input.png``.

    Cached fallback (text-only runs) is only considered when the LLM was NOT attempted
    (explicit cache mode, or auto mode with an incomplete LLM configuration) and is
    keyword-matched against the six built-in example parts. When no keyword matches
    (`match_fallback_with_score` score 0), the default flange is NOT substituted: a failed
    fallback attempt is recorded and the run raises ``RuntimeError`` with a Chinese
    explanation instead. When the LLM WAS attempted and every attempt failed (any reason),
    no cached fallback runs at all: a Chinese model-failure ``RuntimeError`` (last error +
    hints) is raised, with fail-fast on definitive config/auth/endpoint errors
    (not configured, HTTP 401/403/404).

    Drawing/DFM QA-gate feedback retry: when a generated script builds a valid solid but
    the drawing QA gate blocked publishing (``run.drawing_qa["publishable"] is False``)
    and retries remain, that attempt is recorded as failed with the QA/DFM errors and the
    next LLM attempt receives a QA-fix user message (previous script + guidance). On the
    last attempt the blocked result is still returned gracefully so the user can see the
    part and edit it.
    """
    if trace is not None:
        try:
            trace.add_secret(getattr(settings, "llm_api_key", "") or "")
            trace.record(
                "run_start",
                prompt=prompt,
                material_requested=material,
                input_image=image_meta(image),
                **runtime_snapshot(settings),
            )
        except Exception:
            pass
    try:
        return _generate_cad_impl(prompt, task_id, settings, on_event, material, trace, image)
    except Exception as exc:
        if trace is not None:
            trace.record("run_error", error=str(exc) or type(exc).__name__, error_type=type(exc).__name__)
        raise


def _validate_prepared_image(image: Any) -> dict[str, Any] | None:
    """Accept None or a prepared image dict from `prepare_image()`; reject anything else."""
    if image is None:
        return None
    if not isinstance(image, dict):
        raise ValueError("image must be a prepared image dict from prepare_image()")
    data_url = image.get("data_url")
    png = image.get("bytes")
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        raise ValueError("image.data_url must be a base64 image data URL from prepare_image()")
    if not isinstance(png, (bytes, bytearray)) or not png:
        raise ValueError("image.bytes must contain the processed PNG bytes from prepare_image()")
    return image


def _fail_image_generation(
    settings: Settings,
    task_id: str,
    image: dict[str, Any],
    attempts_view: list[dict[str, Any]],
    use_llm: bool,
) -> NoReturn:
    """Image runs never use the cached text fallback: keep diagnostics copy and raise clearly."""
    try:
        save_diagnostics_image(settings, task_id, image)
    except Exception:
        pass
    if not use_llm:
        raise RuntimeError(
            "按图片生成失败：LLM 不可用（未配置或当前为离线缓存模式），无法根据图片生成；未使用离线缓存兜底"
        )
    count = len(attempts_view)
    last_error = ""
    for item in reversed(attempts_view):
        error = item.get("error")
        if isinstance(error, str) and error.strip():
            last_error = " ".join(error.split())[:300]
            break
    suffix = f"（共 {count} 次尝试，末次错误：{last_error}）" if last_error else f"（共 {count} 次尝试）"
    raise RuntimeError(f"按图片生成失败：LLM 多次尝试未能生成可用脚本{suffix}；未使用离线缓存兜底")


def _generate_cad_impl(
    prompt: str,
    task_id: str,
    settings: Settings,
    on_event: Callable[[dict[str, Any]], None] | None,
    material: str | None,
    trace: GenerationTrace | None,
    image: dict[str, Any] | None = None,
) -> dict[str, Any]:
    db_path: Path = settings.db_path
    image = _validate_prepared_image(image)
    img_meta = image_meta(image) if image is not None else None
    emit = _make_emit(on_event)
    resolved_material = resolve_material(material, prompt)

    understand_started = time.monotonic()
    _emit_stage(emit, "understand", "start", trace=trace)
    cfg = load_llm_config(settings, db_path)
    if trace is not None:
        trace.add_secret(cfg.api_key)
    # Ark/Doubao thinking suppression is decided from the endpoint/model once per run; it is
    # recorded in every `llm_request` trace event so diagnostics explain the effective flag.
    thinking_disabled = should_disable_thinking(cfg)
    attempts_view: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        (
            _image_user_message(prompt, resolved_material, image)
            if image is not None
            else {"role": "user", "content": _design_request(prompt, resolved_material)}
        ),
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
    # Last built-but-QA-blocked attempt: if a later QA-feedback retry fails harder (timeout,
    # syntax error, ...), return this earlier build instead of discarding it.
    best_blocked: dict[str, Any] | None = None

    def _bump_budget_for_truncation(attempt_no: int, error_text: str | None, finish_reason: str | None) -> None:
        """Give the next attempt a larger completion budget when this reply was cut off.

        Recorded as a `token_budget` trace event with `reason="truncated_reply"`; the raised
        budget persists for the rest of the run and is never reset.
        """
        nonlocal attempt_max_tokens
        if attempt_no >= max_attempts or not _looks_truncated_script_error(error_text, finish_reason):
            return
        escalated = _escalate_token_budget_for_truncation(attempt_max_tokens)
        if escalated == attempt_max_tokens:
            return
        previous_budget = attempt_max_tokens
        attempt_max_tokens = escalated
        if trace is not None:
            trace.record(
                "token_budget",
                attempt_no=attempt_no + 1,
                **{"from": previous_budget, "to": attempt_max_tokens, "reason": "truncated_reply"},
            )

    if use_llm:
        for attempt_no in range(1, max_attempts + 1):
            llm_attempts = attempt_no
            started = time.monotonic()
            script: str | None = None
            raw_content: str | None = None
            error: str | None = None
            fail_fast = False
            finish_reason: str | None = None
            _emit_stage(emit, "llm", "start", attempt=attempt_no, trace=trace)
            llm_started = time.monotonic()
            streamed = emit is not None
            delta_count = 0
            first_token_ms: int | None = None
            partial_chunks: list[str] = []
            if trace is not None:
                messages_snapshot = _snapshot_messages(history, image)
                trace.record(
                    "llm_request",
                    attempt_no=attempt_no,
                    model=cfg.model,
                    endpoint=completion_endpoint(cfg.base_url),
                    messages=messages_snapshot,
                    message_chars=_snapshot_chars(messages_snapshot),
                    stream=streamed,
                    max_tokens=attempt_max_tokens,
                    thinking="disabled" if thinking_disabled else "default",
                    thinking_disabled=thinking_disabled,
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
                raw_finish = getattr(result, "finish_reason", None)
                finish_reason = raw_finish.strip() if isinstance(raw_finish, str) and raw_finish.strip() else None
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
                        finish_reason=finish_reason,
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
                # Definitive config/auth/endpoint errors: do not retry identical requests.
                fail_fast = _is_fail_fast_llm_error(str(exc))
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
                    qa_retry_wanted = _qa_gate_retryable(run) and attempt_no < max_attempts
                    if qa_retry_wanted and not _qa_retry_affordable(run, settings):
                        # The build already used too much of the CAD timeout: a regenerated
                        # script would likely time out. Fall through and return this build as
                        # a graceful QA-blocked result instead of burning the remaining attempts.
                        if trace is not None:
                            trace.record(
                                "qa_retry_skipped",
                                attempt_no=attempt_no,
                                reason="build_too_slow",
                                build_ms=getattr(run, "duration_ms", None),
                                cad_timeout_ms=int(float(settings.cad_timeout_s) * 1000),
                            )
                    if qa_retry_wanted and _qa_retry_affordable(run, settings):
                        # The CAD solid built, but the automatic drawing/DFM QA gate blocked publishing
                        # because of a geometry/DFM defect the model can repair. Feed those failures
                        # back and use the remaining retries instead of returning a blocked result.
                        best_blocked = {
                            "attempt_no": attempt_no,
                            "script": script,
                            "run": run,
                            "duration_ms": duration_ms,
                        }
                        error = _qa_gate_error(run)
                        attempts_view.append(
                            {"attempt_no": attempt_no, "source": "llm", "ok": False, "error": error, "duration_ms": duration_ms}
                        )
                        add_attempt(
                            db_path, task_id, kind="cad", attempt_no=attempt_no, source="llm",
                            script=script, error=error, ok=False, duration_ms=duration_ms,
                        )
                        _emit_attempt(emit, attempt_no=attempt_no, source="llm", ok=False, error=error, duration_ms=duration_ms)
                        if raw_content is not None:
                            feedback = _qa_fix_message(
                                _qa_failure_details(run, limit=_QA_FIX_DETAIL_MAX_CHARS), script
                            )
                            history = history + [
                                {"role": "assistant", "content": raw_content[:8000]},
                                {"role": "user", "content": feedback},
                            ]
                        else:
                            # No raw LLM reply captured: fall back to the traceback-style fix message.
                            feedback = _fix_message(error, script)
                            history = history + [{"role": "user", "content": feedback}]
                        if trace is not None:
                            trace.record(
                                "retry_feedback",
                                attempt_no=attempt_no,
                                message=feedback,
                                history_len=len(history),
                                next_attempt=attempt_no + 1,
                                reason="qa_gate_blocked",
                            )
                        continue
                    # Final success path: QA gate passed / warnings-only / legacy no-QA, OR the QA gate
                    # blocked on the last attempt — then we still return the blocked result gracefully
                    # (source llm, drawing_qa publishable False, drawing_error, mbd_url, no drawing URLs).
                    add_attempt(
                        db_path, task_id, kind="cad", attempt_no=attempt_no, source="llm",
                        script=script, error=None, ok=True, duration_ms=duration_ms,
                    )
                    attempts_view.append(
                        {"attempt_no": attempt_no, "source": "llm", "ok": True, "error": None, "duration_ms": duration_ms}
                    )
                    _emit_attempt(emit, attempt_no=attempt_no, source="llm", ok=True, error=None, duration_ms=duration_ms)
                    if image is not None:
                        # Publish the canonical reference PNG atomically next to the CAD artifacts.
                        input_image_url = publish_reference_image(settings, task_id, image)
                        input_image = img_meta if input_image_url else None
                    else:
                        # A text-only (re)generation of a task must not keep an older reference image.
                        remove_reference_image(settings, task_id)
                        input_image_url = None
                        input_image = None
                    response = _build_response(
                        prompt=prompt, task_id=task_id, script=script, run=run,
                        retries=attempt_no - 1, source="llm", model=called_model, attempts=attempts_view,
                        material=resolved_material,
                        input_image_url=input_image_url,
                        input_image=input_image,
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

            if fail_fast:
                # 401/403/404/not-configured: retrying the same request cannot help.
                break

            if attempt_no < max_attempts:
                _bump_budget_for_truncation(attempt_no, error, finish_reason if raw_content is not None else None)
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

    # ---- a later QA-feedback retry failed harder than an earlier built attempt ----------
    # (e.g. the regenerated script hit the CAD timeout): never discard a part that actually
    # built. Return the earlier build as the same graceful QA-blocked result a last-attempt
    # block returns (source llm, drawing_qa publishable False, drawing_error, mbd_url, no
    # drawing URLs), marking its attempt entry as the successful one.
    if use_llm and best_blocked is not None:
        recovered_attempts = [dict(item) for item in attempts_view]
        for item in reversed(recovered_attempts):
            if item.get("attempt_no") == best_blocked["attempt_no"] and item.get("source") == "llm":
                item["ok"] = True
                item["error"] = None
                break
        if image is not None:
            input_image_url = publish_reference_image(settings, task_id, image)
            input_image = img_meta if input_image_url else None
        else:
            remove_reference_image(settings, task_id)
            input_image_url = None
            input_image = None
        response = _build_response(
            prompt=prompt,
            task_id=task_id,
            script=best_blocked["script"],
            run=best_blocked["run"],
            retries=max(0, llm_attempts - 1),
            source="llm",
            model=called_model,
            attempts=recovered_attempts,
            material=resolved_material,
            input_image_url=input_image_url,
            input_image=input_image,
        )
        _trace_run_done(trace, task_id, response, best_blocked["run"])
        return response

    # ---- image runs never fall back to the cached text scripts --------------
    if image is not None:
        _fail_image_generation(settings, task_id, image, attempts_view, use_llm)

    # ---- LLM attempted and failed: report the model problem, never a fallback part ----
    if use_llm:
        _fail_llm_generation(cfg.model, attempts_view)

    # ---- cached fallback (LLM not attempted; score-matched examples only) ---
    fallback_started = time.monotonic()
    _emit_stage(emit, "fallback", "start", trace=trace)
    attempt_no = len(attempts_view) + 1
    case, match_score = fallbacks.match_fallback_with_score(prompt)
    if case is None or match_score <= 0:
        # No cached example matches this prompt: never silently substitute the default flange.
        message = fallbacks.FALLBACK_UNMATCHED_MESSAGE
        fallback_duration_ms = int((time.monotonic() - fallback_started) * 1000)
        if trace is not None:
            trace.record(
                "fallback",
                attempt_no=attempt_no,
                case_id=None,
                case_title=None,
                matched_score=0,
                script_chars=0,
                script=None,
                ok=False,
                duration_ms=fallback_duration_ms,
                error=message,
                params=None,
                metrics=None,
                worker_exit_code=None,
                stdout="",
                stderr="",
            )
        _emit_stage(
            emit,
            "fallback",
            "error",
            trace=trace,
            duration_ms=fallback_duration_ms,
            triangles=None,
            error=message,
        )
        add_attempt(
            db_path, task_id, kind="cad", attempt_no=attempt_no, source="fallback",
            script=None, error=message, ok=False, duration_ms=fallback_duration_ms,
        )
        attempts_view.append(
            {"attempt_no": attempt_no, "source": "fallback", "ok": False,
             "error": message, "duration_ms": fallback_duration_ms}
        )
        _emit_attempt(
            emit,
            attempt_no=attempt_no,
            source="fallback",
            ok=False,
            error=message,
            duration_ms=fallback_duration_ms,
        )
        raise RuntimeError(message)
    run = run_cad_script(case.script, task_id, "fb", settings, material=resolved_material)
    fallback_duration_ms = int((time.monotonic() - fallback_started) * 1000)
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
            matched_score=match_score,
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
    # Text-only fallback success: drop a stale reference image from an earlier image run.
    remove_reference_image(settings, task_id)
    response = _build_response(
        prompt=prompt, task_id=task_id, script=case.script, run=run,
        retries=retries, source="fallback", model=called_model, attempts=attempts_view,
        material=resolved_material,
        input_image_url=None,
        input_image=None,
    )
    _trace_run_done(trace, task_id, response, run)
    return response
