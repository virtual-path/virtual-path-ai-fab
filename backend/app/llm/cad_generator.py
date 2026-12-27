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
from typing import Any

from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.config import Settings
from app.llm.client import LLMError, chat_completion, load_llm_config
from app.storage import add_attempt

SYSTEM_PROMPT = """
You are a senior CAD engineer. You write build123d (Python) scripts for machinable parts.

OUTPUT FORMAT
- Reply with ONE Python code block only (```python ... ```). No prose.

HARD RULES (enforced by a sandbox)
1. The ONLY allowed imports are `from build123d import *` and `import math`.
2. Define a top-level literal dict `PARAMS = {...}` with every driving dimension in millimetres and feature counts (plain numbers, strings and lists only).
3. Define `def build_part():` that returns a build123d Part/Solid/Compound, and assign `part = build_part()` at module level.
4. Do NOT export or read files, do not print results, do not use os/sys/subprocess/socket/eval/exec/open, and do not access attributes starting with `__`.
5. Keep it simple and robust: builder mode (BuildPart / BuildSketch / extrude); avoid fillets or chamfers on complex edges unless clearly safe. At most 120 lines and under 8 seconds.
6. All units are millimetres.

EXAMPLE (square plate with a centre bore and four corner holes)
```python
from build123d import *

PARAMS = {
    "shape": "plate",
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
    with BuildPart() as body:
        with BuildSketch():
            Rectangle(size, size)
            Circle(PARAMS["center_bore_d_mm"] / 2, mode=Mode.SUBTRACT)
            with GridLocations(size - 2 * inset, size - 2 * inset, 2, 2):
                Circle(PARAMS["corner_hole_d_mm"] / 2, mode=Mode.SUBTRACT)
        extrude(amount=thickness)
    return body.part


part = build_part()
```
""".strip()

_FENCE_RE = re.compile(r"```(?:python|py)?[ \t]*\r?\n(.*?)```", re.S | re.I)


def extract_code(text: str) -> str:
    """Pull the Python code block out of an LLM reply (tolerates fences and prose)."""
    blocks = _FENCE_RE.findall(text or "")
    if blocks:
        for block in blocks:
            if "build123d" in block or "PARAMS" in block or "def build_part" in block:
                return block.strip() + "\n"
        return blocks[0].strip() + "\n"
    return (text or "").strip() + "\n"


def _fix_message(error: str, script: str) -> str:
    return (
        "The script failed. Fix it and return the COMPLETE corrected script in one ```python block.\n\n"
        f"Failure:\n{error[-2500:]}\n\n"
        f"Previous script:\n```python\n{script[:6000]}\n```\n\n"
        "Keep the same rules: imports only build123d/math, literal PARAMS dict, build_part() and part = build_part()."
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
        "params": run.params,
        "retries": retries,
        "source": source,
        "model": model,
        "metrics": run.metrics,
        "attempts": attempts,
    }


def generate_cad(prompt: str, task_id: str, settings: Settings) -> dict[str, Any]:
    """Generate (or fall back to) a build123d script for `prompt` and publish its STL/STEP."""
    db_path: Path = settings.db_path
    cfg = load_llm_config(settings, db_path)
    attempts_view: list[dict[str, Any]] = []
    history: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Design this part as a build123d script:\n{prompt}"},
    ]
    # cache never calls the LLM; live always tries (missing config fails each attempt);
    # auto calls only when base URL + model (+ key for remote endpoints) are configured.
    use_llm = cfg.mode == "live" or (cfg.mode != "cache" and cfg.configured())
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
            try:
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
            except LLMError as exc:
                error = f"LLM call failed: {exc}"

            if script is not None:
                run = run_cad_script(script, task_id, f"a{attempt_no}", settings)
                duration_ms = int((time.monotonic() - started) * 1000)
                if run.ok:
                    add_attempt(
                        db_path, task_id, kind="cad", attempt_no=attempt_no, source="llm",
                        script=script, error=None, ok=True, duration_ms=duration_ms,
                    )
                    attempts_view.append(
                        {"attempt_no": attempt_no, "source": "llm", "ok": True, "error": None, "duration_ms": duration_ms}
                    )
                    return _build_response(
                        prompt=prompt, task_id=task_id, script=script, run=run,
                        retries=attempt_no - 1, source="llm", model=called_model, attempts=attempts_view,
                    )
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
    case = fallbacks.match_fallback(prompt)
    run = run_cad_script(case.script, task_id, "fb", settings)
    attempt_no = len(attempts_view) + 1
    add_attempt(
        db_path, task_id, kind="cad", attempt_no=attempt_no, source="fallback",
        script=case.script, error=None if run.ok else run.error, ok=run.ok, duration_ms=run.duration_ms,
    )
    attempts_view.append(
        {"attempt_no": attempt_no, "source": "fallback", "ok": run.ok,
         "error": None if run.ok else run.error, "duration_ms": run.duration_ms}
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
