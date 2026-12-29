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

WORKER_PATH = Path(__file__).resolve().with_name("worker.py")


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
    drawing_error: str | None = None
    duration_ms: int = 0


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


def run_cad_script(script: str, task_id: str, tag: str, settings: Settings) -> CadRunResult:
    """Execute `script` in an isolated worker and publish the exported files.

    `tag` names the attempt output directory (`a1`, `a2`, ..., `fb`); successful
    output is copied to `files/<task_id>/final/part.{stl,step}`.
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

    cmd = [sys.executable, "-I", str(WORKER_PATH), str(script_path), str(out_dir), str(result_path)]
    extra: dict[str, Any] = {}
    if os.name == "nt":
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    error: str | None = None
    captured = ""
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
        captured = (completed.stdout or "") + (completed.stderr or "")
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
        return CadRunResult(ok=False, error=error, duration_ms=_elapsed_ms())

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
        )
    if not payload.get("ok"):
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(ok=False, error=str(payload.get("error") or "unknown CAD error")[:4000], duration_ms=_elapsed_ms())

    stl_src = out_dir / "part.stl"
    step_src = out_dir / "part.step"
    if not (stl_src.is_file() and stl_src.stat().st_size > 0 and step_src.is_file() and step_src.stat().st_size > 0):
        shutil.rmtree(out_dir, ignore_errors=True)
        return CadRunResult(ok=False, error="CAD script finished without producing STL/STEP files", duration_ms=_elapsed_ms())

    final_dir = settings.files_dir / task_id / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(stl_src, final_dir / "part.stl")
    shutil.copyfile(step_src, final_dir / "part.step")

    # Engineering drawing (DXF + SVG) is optional: publish whichever files the
    # worker produced and carry any drawing error without failing the CAD run.
    drawing = payload.get("drawing") if isinstance(payload.get("drawing"), dict) else None
    drawing_error = payload.get("drawing_error") if isinstance(payload.get("drawing_error"), str) else None
    produced: dict[str, str | None] = {"dxf": None, "svg": None}
    for kind, filename in (("dxf", "drawing.dxf"), ("svg", "drawing.svg")):
        src = out_dir / filename
        dst = final_dir / filename
        if src.is_file() and src.stat().st_size > 0:
            shutil.copyfile(src, dst)
            produced[kind] = f"/files/{task_id}/final/{filename}"
        else:
            dst.unlink(missing_ok=True)  # drop a stale drawing from an earlier run of this task
    if drawing is not None and not (produced["dxf"] and produced["svg"]) and not drawing_error:
        drawing_error = "drawing files were not produced"

    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    return CadRunResult(
        ok=True,
        params=params,
        metrics=metrics,
        stl_url=f"/files/{task_id}/final/part.stl",
        step_url=f"/files/{task_id}/final/part.step",
        drawing_dxf_url=produced["dxf"],
        drawing_svg_url=produced["svg"],
        drawing_error=drawing_error,
        duration_ms=_elapsed_ms(),
    )
