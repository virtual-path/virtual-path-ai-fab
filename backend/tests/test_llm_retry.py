from __future__ import annotations

import re
from dataclasses import replace

from app.cad import fallbacks
from app.cad.runner import run_cad_script
from app.cad.static_check import check_script
from app.config import get_settings
from app.llm import cad_generator
from app.llm.client import ChatResult, LLMError
from app.storage import create_task, init_db, list_attempts

GOOD_SCRIPT = fallbacks.FLANGE_SCRIPT
BAD_SCRIPT = "from build123d import *\n\nPARAMS = {'shape': 'broken'}\n\npart = 1 / 0\n"
PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"


def _live_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_MODEL", "demo-model")
    monkeypatch.setenv("LLM_MAX_RETRIES", "3")
    current = get_settings()
    current.ensure_dirs()
    init_db(current.db_path)
    return current


def _fake_llm(monkeypatch, responses):
    calls = []

    def fake_chat(cfg, messages, **kwargs):
        calls.append({"messages": [dict(m) for m in messages], "cfg": cfg, "kwargs": kwargs})
        item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return ChatResult(content=item, model="demo-model")

    monkeypatch.setattr(cad_generator, "chat_completion", fake_chat)
    return calls


def _fenced(code: str) -> str:
    return f"Here is the script:\n```python\n{code}\n```\n"


def test_retry_then_success_feeds_traceback_back(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [_fenced(BAD_SCRIPT), _fenced(GOOD_SCRIPT)])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "llm"
    assert result["retries"] == 1
    assert result["model"] == "demo-model"
    assert result["params"]["center_bore_d_mm"] == 30.0
    assert len(result["attempts"]) == 2
    assert result["attempts"][0]["ok"] is False and "ZeroDivisionError" in result["attempts"][0]["error"]
    assert result["attempts"][1]["ok"] is True and result["attempts"][1]["error"] is None
    assert len(calls) == 2
    repair_message = calls[1]["messages"][-1]["content"]
    assert "ZeroDivisionError" in repair_message
    # Retry feedback carries the top build123d pitfalls after the traceback.
    assert "centered=" in repair_message
    assert "build123d" in repair_message and "math" in repair_message
    assert "PARAMS" in repair_message and "build_part" in repair_message
    rows = list_attempts(settings.db_path, task["id"])
    assert [row["ok"] for row in rows] == [False, True]


def test_all_attempts_fail_then_cached_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [_fenced(BAD_SCRIPT)])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "fallback"
    assert result["retries"] == 3  # 1 initial + 3 retries, all failed
    assert len(calls) == 4
    assert len(result["attempts"]) == 5
    assert result["attempts"][-1]["source"] == "fallback" and result["attempts"][-1]["ok"] is True
    assert result["stl_url"].endswith("/final/part.stl")
    assert result["params"]["shape"] == "square_flange"


def test_live_mode_without_config_still_attempts_then_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_MAX_RETRIES", "3")
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT)])
    # The fake replaces chat_completion, so emulate the real guard for a missing config.
    def guarded(cfg, messages, **kwargs):
        calls.append(cfg)
        raise LLMError("LLM is not configured (base_url/model missing)")

    monkeypatch.setattr(cad_generator, "chat_completion", guarded)
    task = create_task(settings.db_path, PROMPT)
    result = cad_generator.generate_cad(PROMPT, task["id"], settings)
    assert result["source"] == "fallback"
    assert result["retries"] == 3
    assert len(calls) == 4
    assert result["attempts"][0]["source"] == "llm" and "not configured" in result["attempts"][0]["error"]


def test_llm_transport_errors_also_fall_back(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized")])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "fallback"
    assert result["retries"] == 3
    assert len(calls) == 4
    assert result["model"] is None  # no successful LLM response -> no model reported
    assert all("LLM call failed" in (a["error"] or "") for a in result["attempts"][:4])


def test_cache_mode_never_calls_llm(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    cached = replace(settings, llm_mode="cache")
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT)])
    task = create_task(cached.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], cached)

    assert result["source"] == "fallback"
    assert result["retries"] == 0
    assert calls == []
    assert len(result["attempts"]) == 1


def test_extract_code_handles_fences_and_prose():
    assert "build123d" in cad_generator.extract_code(_fenced(GOOD_SCRIPT))
    assert cad_generator.extract_code("```\nprint(1)\n```").strip() == "print(1)"
    assert cad_generator.extract_code("raw code\n").strip() == "raw code"


def test_extract_code_robustness_variants():
    code = GOOD_SCRIPT.strip()
    extract = cad_generator.extract_code

    # Any language tag (not just python/py).
    for tag in ("", "python", "py", "Python3", "build123d", "javascript"):
        out = extract(f"```{tag}\n{code}\n```\n")
        assert out == code + "\n", tag
    # Full-width backticks (common from CJK models).
    assert extract(f"｀｀｀python\n{code}\n｀｀｀\n") == code + "\n"
    # Tilde fences.
    assert extract(f"~~~python\n{code}\n~~~\n") == code + "\n"
    # Missing closing fence: take everything from the opening fence to the end.
    assert extract(f"```python\n{code}\n") == code + "\n"
    # Multiple blocks: prefer the block holding the real build123d program.
    multi = f"```bash\npip install build123d\n```\n\n```python\n{code}\n```\n"
    assert extract(multi) == code + "\n"
    assert extract(f"```text\nhello\n```\n```\n{code}\n```\n") == code + "\n"
    # BOM and a stray language-tag line inside the fence body.
    assert extract(f"\ufeff```python\npython\n{code}\n```\n") == code + "\n"
    assert extract(f"```python\n\ufeffpy\n\n{code}\n```\n") == code + "\n"
    # No fence: strip leading prose before the first build123d/math import line.
    prose = f"Sure, here is the build123d script you asked for:\n\n{code}\n"
    assert extract(prose) == code + "\n"
    prose_import = "Here you go:\nimport math\n" + code + "\n"
    assert extract(prose_import).startswith("import math\nfrom build123d import *")
    # Always a trailing newline.
    for text in ("", "raw code", "```\nx = 1\n```", f"```python\n{code}"):
        assert extract(text).endswith("\n")


def test_system_prompt_teaches_build123d_015_and_has_runnable_examples():
    prompt = cad_generator.SYSTEM_PROMPT
    for needle in (
        "centered=", "align=", "Box(", "Cylinder(", "Locations", "GridLocations", "PolarLocations",
        "Mode.SUBTRACT", "BuildPart", "BuildSketch", "BuildLine", "revolve", "extrude",
        "Hole(", "CounterBoreHole", "CounterSinkHole", "mirror", "fillet", "chamfer",
        "200 lines", "skip it rather than fail", "ONLY allowed imports", "Algebra mode",
    ):
        assert needle in prompt, needle
    assert len(prompt) < 8000
    blocks = re.findall(r"```python\n(.*?)```", prompt, re.S)
    assert len(blocks) == 2  # flange + rotational flanged bushing example
    for block in blocks:
        check_script(block)


def test_system_prompt_examples_run_in_worker(settings):
    blocks = re.findall(r"```python\n(.*?)```", cad_generator.SYSTEM_PROMPT, re.S)
    shapes = []
    for index, block in enumerate(blocks, start=1):
        result = run_cad_script(block, f"tsk_prompt_ex{index}", "fb", replace(settings, cad_timeout_s=60))
        assert result.ok, result.error
        assert result.drawing_error is None and result.drawing_svg_url
        shapes.append(result.params["shape"])
    assert shapes == ["square_flange", "flanged_bushing"]
