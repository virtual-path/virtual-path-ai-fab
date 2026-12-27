from __future__ import annotations

from dataclasses import replace

from app.cad import fallbacks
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
