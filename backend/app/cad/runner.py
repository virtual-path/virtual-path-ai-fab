"""CAD script runner: static check -> isolated subprocess -> STL/STEP export."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.cad.static_check import ScriptRejected, check_script
from app.config import Settings
from app.materials import DEFAULT_MATERIAL_ID, get_material, resolve_material

WORKER_PATH = Path(__file__).resolve().with_name("worker.py")


def _resolved_material(material: dict[str, Any] | str | None) -> dict[str, Any]:
    """Normalise the material handed to `run_cad_script` into a full spec dict."""
    if isinstance(material, dict):
        base = (
            get_material(material.get("id"))
            or get_material(material.get("name"))
            or get_material(DEFAULT_MATERIAL_ID)
        )
        merged = dict(base or {})
        merged.update({key: value for key, value in material.items() if value is not None and value != ""})
        merged.setdefault("source", "default")
        try:
            density = float(merged.get("density_g_cm3"))
        except (TypeError, ValueError):
            density = 0.0
        if not density > 0 or density != density or density == float("inf"):
            merged["density_g_cm3"] = (base or {}).get("density_g_cm3", 7.85)
        return merged
    if isinstance(material, str) and material.strip():
        return resolve_material(material, "")
    return resolve_material(None, "")


@dataclass
class CadRunResult:
    ok: bool
    error: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    stl_url: str | None = None
    step_url: str | None = None
    drawing_dxf_url: str | None = None
    drawing_svg_url: str | None = None
    drawing_pdf_url: str | None = None
    drawing_qa_url: str | None = None
    mbd_url: str | None = None
    drawing_error: str | None = None
    duration_ms: int = 0
    # Captured worker process output for diagnostics (empty when no subprocess ran).
    stdout: str = ""
    stderr: str = ""
    worker_exit_code: int | None = None
    # MBD drawing pipeline QA gate result (full worker QA dict, enriched with the MBD
    # traceability identity fields; None for legacy runs that produced no QA report).
    drawing_qa: dict[str, Any] | None = None
    # Revision / truthful view cells / compact editable drawing model (worker additions).
    revision: str = "A"
    drawing_views: list[dict[str, Any]] = field(default_factory=list)
    drawing_edit: dict[str, Any] | None = None


_PUBLISHED_ARTIFACTS: tuple[tuple[str, str], ...] = (
    ("dxf", "drawing.dxf"),
    ("svg", "drawing.svg"),
    ("pdf", "drawing.pdf"),
    ("qa", "drawing_qa.json"),
    ("mbd", "mbd.json"),
)


def _read_mbd_traceability(path: Path) -> dict[str, Any]:
    """Read `traceability` from the worker's `mbd.json` (empty dict when unavailable)."""
    try:
        if not path.is_file():
            return {}
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    trace = doc.get("traceability") if isinstance(doc, dict) else None
    return trace if isinstance(trace, dict) else {}


def _enrich_drawing_qa(qa: dict[str, Any], traceability: dict[str, Any]) -> dict[str, Any]:
    """Copy the worker QA dict and fill compact-QA identity fields from MBD traceability."""
    enriched = dict(qa)
    for key in ("drawing_number", "revision", "generated_at", "geometry_sha256"):
        value = enriched.get(key)
        if isinstance(value, str) and value.strip():
            continue
        candidate = traceability.get(key)
        if isinstance(candidate, str) and candidate.strip():
            enriched[key] = candidate.strip()
    return enriched


_OUTPUT_LIMIT_CHARS = 20000
_OUTPUT_TRUNCATION_MARKER = "…[truncated]"


def _publish_from_out_dir(
    out_dir: Path,
    final_dir: Path,
    task_id: str,
    *,
    include_parts: bool = True,
) -> dict[str, str | None]:
    """Copy a successful attempt's artifacts into `files/<task_id>/final/`.

    Returns the published URL (or None) per artifact kind. Missing optional drawing
    artifacts remove stale copies from earlier runs of the same task. With
    ``include_parts=False`` (drawing-only edits) existing final part.stl/part.step
    bytes are left untouched; they are only copied when absent.
    """
    final_dir.mkdir(parents=True, exist_ok=True)
    stl_src, step_src = out_dir / "part.stl", out_dir / "part.step"
    stl_dst, step_dst = final_dir / "part.stl", final_dir / "part.step"
    if stl_src.is_file() and (include_parts or not stl_dst.is_file()):
        shutil.copyfile(stl_src, stl_dst)
    if step_src.is_file() and (include_parts or not step_dst.is_file()):
        shutil.copyfile(step_src, step_dst)
    produced: dict[str, str | None] = {kind: None for kind, _ in _PUBLISHED_ARTIFACTS}
    for kind, filename in _PUBLISHED_ARTIFACTS:
        src = out_dir / filename
        dst = final_dir / filename
        if src.is_file() and src.stat().st_size > 0:
            shutil.copyfile(src, dst)
            produced[kind] = f"/files/{task_id}/final/{filename}"
        else:
            dst.unlink(missing_ok=True)  # drop a stale artifact from an earlier run of this task
    return produced


def _clip_output(text: str | None, limit: int = _OUTPUT_LIMIT_CHARS) -> str:
    """Bound captured worker output to `limit` chars, ending with a truncation marker."""
    value = text or ""
    if len(value) <= limit:
        return value
    marker = _OUTPUT_TRUNCATION_MARKER
    if limit <= len(marker):
        return value[:limit]
    return value[: limit - len(marker)] + marker


def _child_env(out_dir: Path) -> dict[str, str]:
    """Minimal environment for the worker: no API keys, no real user profile, home inside out_dir."""
    home = out_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    appdata = home / "AppData" / "Roaming"
    localappdata = home / "AppData" / "Local"
    appdata.mkdir(parents=True, exist_ok=True)
    localappdata.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TEMP": str(out_dir),
        "TMP": str(out_dir),
        # build123d's import chain (IPython / platformdirs) needs a resolvable home directory.
        # Point it inside the sandbox output dir so the real user profile stays out of reach.
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(localappdata),
    }
    for name in ("SYSTEMROOT", "WINDIR", "COMSPEC", "HOMEDRIVE", "HOMEPATH"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    if os.name == "nt":
        drive, tail = os.path.splitdrive(str(home))
        env["HOMEDRIVE"], env["HOMEPATH"] = drive, tail
    return env


def run_cad_script(
    script: str,
    task_id: str,
    tag: str,
    settings: Settings,
    material: dict[str, Any] | str | None = None,
    edit_overrides: dict[str, Any] | None = None,
    publish: bool = True,
) -> CadRunResult:
    """Execute `script` in an isolated worker and optionally publish the exported files.

    `tag` names the attempt output directory (`a1`, `a2`, ..., `fb`, `e1`...); successful
    output is copied to `files/<task_id>/final/part.{stl,step}`. The resolved
    material is written to `<out_dir>/material.json` for the worker (drawing
    title block, technical requirements and weight); missing material defaults
    to 45 steel.

    When ``edit_overrides`` is given it is written to ``<out_dir>/edit_overrides.json``
    (``{"revision": "B", "kind": "cad"|"drawing", "drawing": {...}}``) so the worker
    applies the new revision and drawing overrides to MBD/drawing/QA consistently.

    Optional MBD drawing artifacts produced by the worker are published next to
    them when present (and stale copies removed otherwise): `drawing.pdf`,
    `mbd.json`, `drawing_qa.json` in addition to `drawing.dxf` / `drawing.svg`.
    The worker QA report (`payload["drawing_qa"]`, enriched with the MBD
    traceability identity) is exposed as ``CadRunResult.drawing_qa``.

    With ``publish=False`` the attempt output stays in its own ``<out_dir>`` only
    (``final/`` is neither written nor cleaned, URLs stay None) so a caller can
    validate/QA-gate the attempt and publish it later via ``_publish_from_out_dir``.
    """
    started = time.monotonic()

    def _elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        check_script(script, max_chars=settings.cad_max_script_chars)
    except ScriptRejected as exc:
        return CadRunResult(ok=False, error=f"ScriptRejected: {exc}", duration_ms=_elapsed_ms())

    settings.ensure_dirs()
    # Absolute paths only: the worker runs with cwd=out_dir, so every path handed to it
    # (script, out_dir, result.json) must be absolute or it resolves against the wrong cwd.
    out_dir = (settings.files_dir.resolve() / task_id / tag).resolve()
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = (settings.temp_dir.resolve() / f"{task_id}_{tag}.py").resolve()
    script_path.write_text(script, encoding="utf-8")
    result_path = (out_dir / "result.json").resolve()
    material_spec = _resolved_material(material)
    (out_dir / "material.json").write_text(json.dumps(material_spec, ensure_ascii=False), encoding="utf-8")
    if edit_overrides is not None:
        (out_dir / "edit_overrides.json").write_text(
            json.dumps(edit_overrides, ensure_ascii=False), encoding="utf-8"
        )

    cmd = [sys.executable, "-I", str(WORKER_PATH), str(script_path), str(out_dir), str(result_path)]
    extra: dict[str, Any] = {}
    if os.name == "nt":
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    error: str | None = None
    captured = ""
    stdout_text = ""
    stderr_text = ""
    worker_exit_code: int | None = None
    completed: subprocess.CompletedProcess[str] | None = None
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(out_dir),
            env=_child_env(out_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.cad_timeout_s,
            **extra,
        )
        stdout_text = completed.stdout or ""
        stderr_text = completed.stderr or ""
        worker_exit_code = completed.returncode
        captured = stdout_text + stderr_text
    except subprocess.TimeoutExpired:
        error = f"TimeoutError: script exceeded the {settings.cad_timeout_s:.1f}s execution limit"
    except OSError as exc:
        error = f"runner error: {exc}"
    finally:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass

    if error is not None:
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(
            ok=False,
            error=error,
            duration_ms=_elapsed_ms(),
            stdout=_clip_output(stdout_text),
            stderr=_clip_output(stderr_text),
            worker_exit_code=worker_exit_code,
        )

    payload: dict[str, Any] | None = None
    if result_path.is_file():
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
    if not isinstance(payload, dict):
        tail = captured.strip()[-600:]
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(
            ok=False,
            error=f"worker produced no result (exit={completed.returncode}): {tail}",
            duration_ms=_elapsed_ms(),
            stdout=_clip_output(stdout_text),
            stderr=_clip_output(stderr_text),
            worker_exit_code=worker_exit_code,
        )
    if not payload.get("ok"):
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(
            ok=False,
            error=str(payload.get("error") or "unknown CAD error")[:4000],
            duration_ms=_elapsed_ms(),
            stdout=_clip_output(stdout_text),
            stderr=_clip_output(stderr_text),
            worker_exit_code=worker_exit_code,
        )

    stl_src = out_dir / "part.stl"
    step_src = out_dir / "part.step"
    if not (stl_src.is_file() and stl_src.stat().st_size > 0 and step_src.is_file() and step_src.stat().st_size > 0):
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(
            ok=False,
            error="CAD script finished without producing STL/STEP files",
            duration_ms=_elapsed_ms(),
            stdout=_clip_output(stdout_text),
            stderr=_clip_output(stderr_text),
            worker_exit_code=worker_exit_code,
        )

    final_dir = settings.files_dir / task_id / "final"
    # Engineering drawing (DXF/SVG/PDF), MBD model and QA report are optional: publish
    # whichever files the worker produced and carry any drawing error without failing the
    # CAD run.  On QA-blocked runs the worker removes the drawing files itself and keeps
    # `mbd.json` + `drawing_qa.json` for diagnosis; stale artifacts from an earlier run of
    # the same task are always removed when the current attempt did not produce them.
    drawing = payload.get("drawing") if isinstance(payload.get("drawing"), dict) else None
    drawing_error = payload.get("drawing_error") if isinstance(payload.get("drawing_error"), str) else None
    if publish:
        produced = _publish_from_out_dir(out_dir, final_dir, task_id)
        available = {kind: produced[kind] is not None for kind in produced}
    else:
        produced = {kind: None for kind, _ in _PUBLISHED_ARTIFACTS}
        available = {
            kind: ((out_dir / filename).is_file() and (out_dir / filename).stat().st_size > 0)
            for kind, filename in _PUBLISHED_ARTIFACTS
        }
    if drawing is not None and not (available["dxf"] and available["svg"]) and not drawing_error:
        drawing_error = "drawing files were not produced"
    if drawing is not None and drawing.get("pdf") and not available["pdf"] and not drawing_error:
        drawing_error = "drawing files were not produced"

    raw_qa = payload.get("drawing_qa")
    drawing_qa: dict[str, Any] | None = None
    if isinstance(raw_qa, dict):
        drawing_qa = _enrich_drawing_qa(raw_qa, _read_mbd_traceability(out_dir / "mbd.json"))

    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    raw_views = payload.get("drawing_views")
    drawing_views = [item for item in raw_views if isinstance(item, dict)] if isinstance(raw_views, list) else []
    raw_edit = payload.get("drawing_edit")
    drawing_edit = raw_edit if isinstance(raw_edit, dict) else None
    raw_revision = payload.get("revision")
    revision = raw_revision.strip() if isinstance(raw_revision, str) and raw_revision.strip() else "A"
    final_url = (lambda name: f"/files/{task_id}/final/{name}") if publish else (lambda name: None)
    return CadRunResult(
        ok=True,
        params=params,
        metrics=metrics,
        stl_url=final_url("part.stl"),
        step_url=final_url("part.step"),
        drawing_dxf_url=produced["dxf"],
        drawing_svg_url=produced["svg"],
        drawing_pdf_url=produced["pdf"],
        drawing_qa_url=produced["qa"],
        mbd_url=produced["mbd"],
        drawing_error=drawing_error,
        drawing_qa=drawing_qa,
        duration_ms=_elapsed_ms(),
        stdout=_clip_output(stdout_text),
        stderr=_clip_output(stderr_text),
        worker_exit_code=worker_exit_code,
        revision=revision,
        drawing_views=drawing_views,
        drawing_edit=drawing_edit,
    )
