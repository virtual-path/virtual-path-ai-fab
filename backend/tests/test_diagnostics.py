from __future__ import annotations

import io
import json
import re
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest

from app import storage
from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.config import get_settings
from app.diagnostics import (
    GenerationTrace,
    build_diagnostics,
    render_markdown,
    trace_path,
)
from app.llm import cad_generator
from app.llm.client import ChatResult, LLMError

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
GOOD_SCRIPT = fallbacks.FLANGE_SCRIPT
BAD_SCRIPT = (
    "from build123d import *\n\n"
    "PARAMS = {'shape': 'square_flange', 'material': '45钢'}\n\n"
    "part = Box(10, 10, 10, centered=True)\n"
)
SECRET = "sk-test-SECRET-1234"
RUNTIME_ERROR = (
    "TypeError: Box.__init__() got an unexpected keyword argument 'centered'\n"
    "Traceback (most recent call last):\n"
    '  File "<generated>", line 6, in <module>\n'
)
REASONING_ERROR_TEXT = (
    "LLM returned an unexpected response shape (ValueError): empty content — "
    "only reasoning_content was returned (the reasoning likely consumed max_tokens; "
    "increase max_tokens or use a non-reasoning model)"
)


# --------------------------------------------------------------------------- helpers


def _fenced(code: str) -> str:
    return f"```python\n{code}\n```\n"


def _read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _live_settings(tmp_path, monkeypatch, *, max_tokens: str = "2500"):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_MODEL", "demo-model")
    monkeypatch.setenv("LLM_MAX_RETRIES", "3")
    monkeypatch.setenv("LLM_MAX_TOKENS", max_tokens)
    monkeypatch.setenv("LLM_TIMEOUT_S", "5")
    current = get_settings()
    current.ensure_dirs()
    storage.init_db(current.db_path)
    return current


def _fake_stream_llm(monkeypatch, responses):
    calls: list[dict] = []

    def fake_stream(cfg, messages, *, timeout_s=None, temperature=None, max_tokens=None, on_delta=None):
        index = len(calls)
        calls.append({
            "messages": [dict(m) for m in messages],
            "max_tokens": max_tokens,
            "cfg": cfg,
        })
        item = responses[min(index, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if on_delta is not None:
            middle = len(item) // 2
            for chunk in (item[:middle], item[middle:]):
                if chunk:
                    on_delta(chunk)
        return ChatResult(content=item, model="demo-model")

    monkeypatch.setattr(cad_generator, "stream_chat_completion", fake_stream)
    return calls


def _fake_chat_llm(monkeypatch, responses):
    calls: list[dict] = []

    def fake_chat(cfg, messages, *, timeout_s=None, temperature=None, max_tokens=None, **kwargs):
        index = len(calls)
        calls.append({"messages": [dict(m) for m in messages], "max_tokens": max_tokens, "cfg": cfg})
        item = responses[min(index, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return ChatResult(content=item, model="demo-model")

    monkeypatch.setattr(cad_generator, "chat_completion", fake_chat)
    return calls


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        event: str | None = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
        if event is not None and data_lines:
            frames.append((event, json.loads("\n".join(data_lines))))
    return frames


# --------------------------------------------------------------------------- 1. recorder unit


def test_trace_recorder_writes_jsonl_and_never_raises(tmp_path):
    path = tmp_path / "diagnostics" / "tsk_unit" / "trace.jsonl"
    trace = GenerationTrace(path, "tsk_unit", "prompt", "6061")

    class Exploding:
        def __str__(self):
            raise RuntimeError("no str")

        def __repr__(self):
            raise RuntimeError("no repr")

    circular: list = []
    circular.append(circular)

    trace.record(
        "run_start",
        prompt="p",
        nested={"a": [1, (2, 3), {"bad": object(), "boom": Exploding()}]},
        nan=float("nan"),
        inf=float("inf"),
        circular=circular,
        path=Path("x/y"),
        raw=b"\xffbytes",
    )
    trace.add_secret(SECRET)
    trace.record("llm_error", attempt_no=1, error=f"provider echoed {SECRET} twice: {SECRET}")
    trace.record("stage", stage="understand", status="start")

    trace.close()
    # Recording after close is a silent no-op (never raises).
    trace.record("run_done", source="fallback")

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    events = [json.loads(line) for line in lines]
    assert [event["seq"] for event in events] == [1, 2, 3]
    assert all(isinstance(event["t_ms"], int) and event["t_ms"] >= 0 for event in events)
    assert all(event["ts"].endswith("+00:00") for event in events)
    assert [event["type"] for event in events] == ["run_start", "llm_error", "stage"]
    # Non-finite floats and unserialisable values were sanitised.
    run_start = events[0]
    assert run_start["prompt"] == "p"
    assert run_start["nan"] is None and run_start["inf"] is None
    assert run_start["nested"]["a"][0] == 1
    assert run_start["nested"]["a"][1] == [2, 3]
    assert run_start["circular"] == ["[...]"]
    assert run_start["path"] == str(Path("x/y"))
    assert events[1]["error"] == "provider echoed *** twice: ***"
    assert SECRET not in path.read_text(encoding="utf-8")

    # An unwritable trace path must never raise from record().
    broken = GenerationTrace(tmp_path, "tsk_dir_as_file", "p")
    broken.record("stage", stage="x", status="start")
    broken.close()


def test_trace_recorder_is_thread_safe(tmp_path):
    path = tmp_path / "diag" / "trace.jsonl"
    trace = GenerationTrace(path, "tsk_threads", "p")
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for index in range(25):
                trace.record("llm_delta", attempt_no=1, text=f"{worker_id}:{index}")
        except Exception as exc:  # pragma: no cover - recorder must never raise
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    trace.close()

    assert not errors
    events = _read_events(path)
    assert len(events) == 100
    assert sorted(event["seq"] for event in events) == list(range(1, 101))
    assert {event["text"] for event in events} == {f"{w}:{i}" for w in range(4) for i in range(25)}


# --------------------------------------------------------------------------- 1b. diagnosis heuristics


def test_diagnosis_labels_for_common_failures():
    from app.diagnostics import _diagnose

    def attempt(error: str, *, llm_error: str | None = None, source: str = "llm") -> dict:
        return {
            "attempt_no": 1, "source": source, "ok": False, "error": error,
            "llm_error": llm_error, "validation_error": None, "worker_error": None,
            "script": None, "raw_reply": None,
        }

    def doc(attempts: list[dict], *, source: str | None = "fallback", final_extra: dict | None = None, **llm) -> dict:
        final = None if source is None else {"source": source, "retries": 0, "drawing_error": None, **(final_extra or {})}
        return {
            "attempts": attempts, "events": [], "final": final, "generation": None,
            "llm": {"mode": "live", "base_url": "https://x/v1", "model": "m", **llm},
        }

    llm_cases = [
        ("LLM HTTP 401: unauthorized", "llm_auth_failed"),
        ("LLM HTTP 403: permission denied", "llm_auth_failed"),
        ("LLM HTTP 404: model not found", "llm_not_found"),
        ("LLM HTTP 429: rate limit exceeded", "llm_rate_limited"),
        ("LLM request timed out after 60s", "llm_timeout"),
        (REASONING_ERROR_TEXT, "llm_response_shape"),
        ("LLM is not configured (base_url/model missing)", "llm_not_configured"),
        ("LLM network error: ConnectError", "llm_network_error"),
        ("LLM HTTP 503: service unavailable", "llm_provider_error"),
    ]
    for message, label in llm_cases:
        diag = _diagnose(doc([attempt(f"LLM call failed: {message}", llm_error=message)]))
        assert diag["likely_cause"] == label, (message, diag)
        # The primary hint must be a full actionable sentence, never a truncated character.
        assert isinstance(diag["hints"][0], str) and len(diag["hints"][0]) > 10, diag["hints"]

    timeout_doc = doc([attempt("TimeoutError: script exceeded the 30.0s execution limit")])
    timeout_doc["attempts"][0]["worker_error"] = "TimeoutError: script exceeded the 30.0s execution limit"
    assert _diagnose(timeout_doc)["likely_cause"] == "worker_timeout"

    qa_failed = _diagnose(doc([], source="llm", final_extra={"drawing_qa": {"status": "failed"}}))
    assert qa_failed["likely_cause"] == "drawing_qa_failed"
    assert "drawing_qa" in qa_failed["hints"][0]

    ok_llm = _diagnose(doc([], source="llm"))
    assert ok_llm["likely_cause"] == "no_obvious_failure"
    assert any("成功" in hint for hint in ok_llm["hints"])

    cache_ok = _diagnose(doc([attempt("x", source="fallback") | {"ok": True, "error": None}], source="fallback", mode="cache"))
    assert cache_ok["likely_cause"] == "no_obvious_failure"
    assert any("cache" in hint for hint in cache_ok["hints"])


# --------------------------------------------------------------------------- 2. generate_cad trace hooks


def test_generate_cad_streaming_trace_merges_into_diagnostics(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    reply1 = _fenced(BAD_SCRIPT)
    reply2 = "Here is the fixed part:\n" + _fenced(GOOD_SCRIPT)
    calls = _fake_stream_llm(monkeypatch, [reply1, reply2])

    seen_tags: list[str] = []

    def fake_run(script, task_id, tag, settings_arg, material=None):
        seen_tags.append(tag)
        if tag == "a1":
            return CadRunResult(
                ok=False,
                error=RUNTIME_ERROR,
                params={"shape": "square_flange"},
                metrics={},
                stdout="worker stdout line\n",
                stderr="worker stderr line\n",
                worker_exit_code=3,
                duration_ms=11,
            )
        return CadRunResult(
            ok=True,
            params={"shape": "square_flange", "material": "45钢"},
            metrics={"triangles": 42, "volume_mm3": 1000.0},
            stl_url=f"/files/{task_id}/final/part.stl",
            step_url=f"/files/{task_id}/final/part.step",
            drawing_dxf_url=f"/files/{task_id}/final/drawing.dxf",
            drawing_svg_url=f"/files/{task_id}/final/drawing.svg",
            stdout="ok stdout\n",
            stderr="",
            worker_exit_code=0,
            duration_ms=5,
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = storage.create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT, None)
    sse_events: list[dict] = []

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=sse_events.append, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 1
    assert result["attempts"][0]["ok"] is False and result["attempts"][1]["ok"] is True
    assert seen_tags == ["a1", "a2"]
    assert len(calls) == 2

    # SSE/on_event semantics are unchanged: every streamed chunk is still forwarded.
    streamed: dict[int, str] = {}
    for event in sse_events:
        if event["event"] == "llm_delta":
            assert set(event["data"]) == {"attempt", "text"}
            attempt = event["data"]["attempt"]
            streamed[attempt] = streamed.get(attempt, "") + event["data"]["text"]
    assert streamed == {1: reply1, 2: reply2}
    client_deltas = 0
    for event in sse_events:
        if event["event"] == "llm_delta":
            client_deltas += 1
        else:
            assert event["event"] in ("stage", "attempt")

    raw_trace_text = trace_file.read_text(encoding="utf-8")
    assert "sk-test-key" not in raw_trace_text
    events = _read_events(trace_file)
    types = [event["type"] for event in events]
    assert types[0] == "run_start" and types[-1] == "run_done"
    assert "run_error" not in types
    for expected in (
        "llm_request", "llm_delta", "llm_response", "extract", "validate",
        "cad_run", "retry_feedback", "stage", "run_done",
    ):
        assert expected in types, expected

    # ---- run_start runtime snapshot (no secret, endpoint computed & sanitised)
    run_start = events[0]
    assert run_start["prompt"] == PROMPT
    assert run_start["material_requested"] is None
    assert run_start["llm_mode"] == "auto"
    assert run_start["base_url"] == "https://llm.example.com/v1"
    assert run_start["endpoint"] == "https://llm.example.com/v1/chat/completions"
    assert run_start["model"] == "demo-model"
    assert run_start["has_api_key"] is True
    assert run_start["api_key_hint"] == "****-key"
    assert run_start["source"] == "env"
    assert run_start["max_tokens"] == 2500
    assert run_start["llm_max_retries"] == 3
    assert run_start["llm_timeout_s"] == 5.0
    assert run_start["app_version"] and run_start["python"] and run_start["platform"]
    for key in ("temperature", "cad_timeout_s", "cad_max_script_chars"):
        assert key in run_start

    # ---- llm_request / llm_response / llm_delta
    llm_requests = [event for event in events if event["type"] == "llm_request"]
    assert len(llm_requests) == 2
    first_req, second_req = llm_requests
    assert first_req["attempt_no"] == 1
    assert first_req["model"] == "demo-model"
    assert first_req["endpoint"] == "https://llm.example.com/v1/chat/completions"
    assert first_req["stream"] is True
    assert first_req["max_tokens"] == 2500
    assert [m["role"] for m in first_req["messages"]] == ["system", "user"]
    assert first_req["messages"][0]["content"] == cad_generator.SYSTEM_PROMPT
    assert PROMPT in first_req["messages"][1]["content"]
    assert first_req["message_chars"] == len(first_req["messages"][0]["content"]) + len(first_req["messages"][1]["content"])
    assert second_req["attempt_no"] == 2
    assert [m["role"] for m in second_req["messages"]] == ["system", "user", "assistant", "user"]
    assert second_req["messages"][2]["content"] == reply1[:8000]
    assert "centered=True" in second_req["messages"][3]["content"]
    assert "unexpected keyword argument 'centered'" in second_req["messages"][3]["content"]

    deltas = [event for event in events if event["type"] == "llm_delta"]
    assert len(deltas) == client_deltas == 4
    assert "".join(event["text"] for event in deltas if event["attempt_no"] == 1) == reply1
    assert "".join(event["text"] for event in deltas if event["attempt_no"] == 2) == reply2

    responses = [event for event in events if event["type"] == "llm_response"]
    assert len(responses) == 2
    assert responses[0]["attempt_no"] == 1
    assert responses[0]["content"] == reply1
    assert responses[0]["content_chars"] == len(reply1)
    assert responses[0]["model_returned"] == "demo-model"
    assert responses[0]["delta_count"] == 2
    assert isinstance(responses[0]["first_token_ms"], int) and responses[0]["first_token_ms"] >= 0
    assert responses[1]["content"] == reply2 and responses[1]["delta_count"] == 2

    extracts = [event for event in events if event["type"] == "extract"]
    assert len(extracts) == 2
    assert extracts[0]["ok"] is True and extracts[0]["script_chars"] == len(BAD_SCRIPT)
    assert extracts[0]["script"] == BAD_SCRIPT
    assert extracts[1]["ok"] is True and extracts[1]["script"] == GOOD_SCRIPT

    validates = [event for event in events if event["type"] == "validate"]
    assert [(event["attempt_no"], event["ok"], event["error"]) for event in validates] == [(1, True, None), (2, True, None)]

    cad_runs = [event for event in events if event["type"] == "cad_run"]
    assert len(cad_runs) == 2
    failed_run, ok_run = cad_runs
    assert failed_run["attempt_no"] == 1 and failed_run["tag"] == "a1" and failed_run["ok"] is False
    assert "unexpected keyword argument 'centered'" in failed_run["error"]
    assert failed_run["stdout"] == "worker stdout line\n"
    assert failed_run["stderr"] == "worker stderr line\n"
    assert failed_run["worker_exit_code"] == 3
    assert failed_run["params"] == {"shape": "square_flange"} and failed_run["metrics"] == {}
    assert failed_run["duration_ms"] == 11
    assert ok_run["attempt_no"] == 2 and ok_run["tag"] == "a2" and ok_run["ok"] is True
    assert ok_run["error"] is None
    assert ok_run["stdout"] == "ok stdout\n" and ok_run["stderr"] == ""
    assert ok_run["worker_exit_code"] == 0
    assert ok_run["params"]["shape"] == "square_flange" and ok_run["metrics"]["triangles"] == 42
    assert ok_run["drawing_dxf_url"].endswith("/drawing.dxf")

    retry_feedback = [event for event in events if event["type"] == "retry_feedback"]
    assert len(retry_feedback) == 1
    assert retry_feedback[0]["attempt_no"] == 1
    assert retry_feedback[0]["next_attempt"] == 2
    assert retry_feedback[0]["history_len"] == 4
    assert "unexpected keyword argument 'centered'" in retry_feedback[0]["message"]
    assert "centered=True" in retry_feedback[0]["message"]

    stages = [(event["stage"], event["status"], event.get("attempt")) for event in events if event["type"] == "stage"]
    assert stages == [
        ("understand", "start", None),
        ("understand", "done", None),
        ("llm", "start", 1),
        ("llm", "done", 1),
        ("validate", "start", 1),
        ("validate", "done", 1),
        ("run", "start", 1),
        ("run", "error", 1),
        ("llm", "start", 2),
        ("llm", "done", 2),
        ("validate", "start", 2),
        ("validate", "done", 2),
        ("run", "start", 2),
        ("run", "done", 2),
    ]
    run_done = events[-1]
    assert run_done["task_id"] == task["id"]
    assert run_done["source"] == "llm" and run_done["retries"] == 1 and run_done["model"] == "demo-model"
    assert run_done["material"] == {"id": "45", "name": "45钢"}
    assert run_done["assumptions"] == []
    assert run_done["metrics"]["triangles"] == 42 and run_done["metrics"]["mass_kg"] > 0
    assert run_done["drawing_dxf_url"].endswith("/drawing.dxf")
    assert run_done["drawing_error"] is None
    assert run_done["script_chars"] == len(GOOD_SCRIPT)
    assert run_done["params"]["shape"] == "square_flange"

    # ---- the route persists the returned payload as the generate stage; emulate that
    storage.save_task_stage(settings.db_path, task["id"], "generate", result, "generated")

    # ---- collector merges DB attempts + trace events
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None
    assert diag["schema"] == "aifab.ai_log.v1"
    assert diag["trace_available"] is True
    assert len(diag["attempts"]) == 2
    first, second = diag["attempts"]
    assert first["attempt_no"] == 1 and first["source"] == "llm" and first["ok"] is False
    assert first["raw_reply"] == reply1 and first["raw_reply_chars"] == len(reply1)
    assert first["messages"] == first_req["messages"]
    assert first["script"] == BAD_SCRIPT
    assert first["validation_error"] is None
    assert first["stdout"] == "worker stdout line\n"
    assert first["stderr"] == "worker stderr line\n"
    assert first["worker_exit_code"] == 3
    assert first["worker_error"] == RUNTIME_ERROR
    assert "centered" in first["error"]
    assert first["params"] == {"shape": "square_flange"} and first["metrics"] == {}
    assert "centered=True" in first["retry_feedback"]
    assert first["processed"] is True
    assert second["attempt_no"] == 2 and second["source"] == "llm" and second["ok"] is True and second["error"] is None
    assert second["raw_reply"] == reply2 and second["raw_reply_chars"] == len(reply2)
    assert second["messages"] == second_req["messages"]
    assert second["script"] == GOOD_SCRIPT
    assert second["stdout"] == "ok stdout\n" and second["stderr"] == "" and second["worker_exit_code"] == 0
    assert second["params"]["shape"] == "square_flange" and second["metrics"]["triangles"] == 42
    assert diag["final"]["source"] == "llm" and diag["final"]["retries"] == 1
    assert diag["final"]["model"] == "demo-model" and diag["final"]["script_chars"] == len(GOOD_SCRIPT)
    assert diag["final"]["drawing_dxf_url"].endswith("/drawing.dxf")
    assert diag["diagnosis"]["likely_cause"] == "no_obvious_failure"
    assert any("重试" in hint for hint in diag["diagnosis"]["hints"])
    assert "sk-test-key" not in json.dumps(diag, ensure_ascii=False)

    markdown = render_markdown(diag)
    assert "### 尝试 1 · llm · 失败" in markdown and "### 尝试 2 · llm · 成功" in markdown
    assert "centered=True" in markdown and "Worker stdout" in markdown
    assert "sk-test-key" not in markdown


def test_generate_cad_trace_sync_path_validate_reject_and_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    unsafe = "import os\n\nPARAMS = {}\n\npart = os.system('calc')\n"
    _fake_chat_llm(monkeypatch, [_fenced(unsafe)])
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda *args, **kwargs: CadRunResult(
            ok=True,
            params={"shape": "square_flange"},
            metrics={"triangles": 7},
            stdout="",
            stderr="",
            worker_exit_code=0,
            duration_ms=3,
        ),
    )
    task = storage.create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT, "6061")

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, material="6061", trace=trace)
    trace.close()

    assert result["source"] == "fallback" and result["retries"] == 3
    storage.save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    events = _read_events(trace_file)
    types = [event["type"] for event in events]
    assert "run_error" not in types
    assert events[0]["type"] == "run_start" and events[0]["material_requested"] == "6061"
    assert types.count("llm_request") == 4
    assert types.count("llm_error") == 0
    llm_deltas = [event for event in events if event["type"] == "llm_delta"]
    assert llm_deltas == []
    validations = [event for event in events if event["type"] == "validate"]
    assert len(validations) == 4
    assert all(event["ok"] is False and "not allowed" in event["error"] for event in validations)
    requests = [event for event in events if event["type"] == "llm_request"]
    assert [event["stream"] for event in requests] == [False, False, False, False]
    assert all(event["max_tokens"] == 2500 for event in requests)
    # The sync path records stage events too.
    stages = [(event["stage"], event["status"], event.get("attempt")) for event in events if event["type"] == "stage"]
    assert stages[0] == ("understand", "start", None) and stages[1] == ("understand", "done", None)
    assert ("validate", "error", 1) in stages
    # Fallback attempt is recorded in the trace and merged with its DB row.
    fallback_events = [event for event in events if event["type"] == "fallback"]
    assert len(fallback_events) == 1
    assert fallback_events[0]["ok"] is True and fallback_events[0]["attempt_no"] == 5
    assert fallback_events[0]["case_id"] == "square_flange"
    assert events[-1]["type"] == "run_done" and events[-1]["source"] == "fallback"
    assert events[-1]["retries"] == 3 and events[-1]["material"]["id"] == "6061"

    diag = build_diagnostics(task["id"], settings)
    assert diag is not None
    assert len(diag["attempts"]) == 5
    assert [item["attempt_no"] for item in diag["attempts"]] == [1, 2, 3, 4, 5]
    for item in diag["attempts"][:4]:
        assert item["source"] == "llm" and item["ok"] is False
        assert item["validation_error"] and "not allowed" in item["validation_error"]
        assert item["raw_reply"] == _fenced(unsafe)
        assert item["script"] == unsafe
        assert item["error"].startswith("ScriptRejected:")
        assert item["stdout"] == "" and item["worker_exit_code"] is None
    fallback_attempt = diag["attempts"][-1]
    assert fallback_attempt["source"] == "fallback" and fallback_attempt["ok"] is True
    assert fallback_attempt["script"] == fallbacks.FLANGE_SCRIPT
    assert fallback_attempt["raw_reply"] is None and fallback_attempt["messages"] is None
    assert fallback_attempt["case_id"] == "square_flange"
    assert fallback_attempt["params"] == {"shape": "square_flange"}
    assert fallback_attempt["worker_exit_code"] == 0
    assert diag["diagnosis"]["likely_cause"] == "static_reject"
    assert diag["diagnosis"]["hints"]


# --------------------------------------------------------------------------- 3. reasoning token budget escalation


def test_reasoning_only_error_escalates_token_budget_once(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, max_tokens="2500")
    calls = _fake_chat_llm(monkeypatch, [LLMError(REASONING_ERROR_TEXT), _fenced(GOOD_SCRIPT)])
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda *args, **kwargs: CadRunResult(
            ok=True,
            params={"shape": "square_flange", "material": "45钢"},
            metrics={"triangles": 42},
            stdout="",
            stderr="",
            worker_exit_code=0,
            duration_ms=4,
        ),
    )
    task = storage.create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 1 and result["model"] == "demo-model"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 2500
    assert 4096 <= calls[1]["max_tokens"] <= 8192
    assert calls[1]["max_tokens"] == 5000

    events = _read_events(trace_file)
    requests = [event for event in events if event["type"] == "llm_request"]
    assert [event["attempt_no"] for event in requests] == [1, 2]
    assert [event["max_tokens"] for event in requests] == [2500, 5000]
    budgets = [event for event in events if event["type"] == "token_budget"]
    assert len(budgets) == 1
    assert budgets[0]["attempt_no"] == 2
    assert budgets[0]["from"] == 2500 and budgets[0]["to"] == 5000
    assert budgets[0]["reason"] == "reasoning_only"
    first_error = next(event for event in events if event["type"] == "llm_error")
    assert first_error["attempt_no"] == 1 and "only reasoning_content" in first_error["error"]
    assert events.index(budgets[0]) < events.index(requests[1])
    assert events.index(requests[0]) < events.index(first_error) < events.index(budgets[0])

    storage.save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None
    assert len(diag["attempts"]) == 2
    first, second = diag["attempts"]
    assert first["ok"] is False and first["llm_error"] == REASONING_ERROR_TEXT
    assert first["raw_reply"] is None and first["messages"] is not None
    assert first["error"] == f"LLM call failed: {REASONING_ERROR_TEXT}"
    assert second["ok"] is True and second["raw_reply"] == _fenced(GOOD_SCRIPT)
    assert diag["diagnosis"]["likely_cause"] == "no_obvious_failure"

    markdown = render_markdown(diag)
    assert "token_budget" in markdown
    assert "2500 → 5000" in markdown
    assert "reasoning_only" in markdown
    assert "Token 预算调整" in markdown


def test_non_reasoning_error_does_not_escalate_token_budget(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, max_tokens="2500")
    calls = _fake_chat_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized"), _fenced(GOOD_SCRIPT)])
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda *args, **kwargs: CadRunResult(
            ok=True,
            params={"shape": "square_flange"},
            metrics={"triangles": 9},
            stdout="",
            stderr="",
            worker_exit_code=0,
            duration_ms=2,
        ),
    )
    task = storage.create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 1
    assert [call["max_tokens"] for call in calls] == [2500, 2500]
    events = _read_events(trace_file)
    assert [event["max_tokens"] for event in events if event["type"] == "llm_request"] == [2500, 2500]
    assert not any(event["type"] == "token_budget" for event in events)
    errors = [event for event in events if event["type"] == "llm_error"]
    assert len(errors) == 1 and "LLM HTTP 401" in errors[0]["error"]


def test_token_budget_escalation_is_capped_and_persists(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, max_tokens="4000")
    calls = _fake_chat_llm(
        monkeypatch,
        [LLMError(REASONING_ERROR_TEXT), LLMError(REASONING_ERROR_TEXT), _fenced(GOOD_SCRIPT)],
    )
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda *args, **kwargs: CadRunResult(
            ok=True, params={"shape": "square_flange"}, metrics={"triangles": 5},
            stdout="", stderr="", worker_exit_code=0, duration_ms=1,
        ),
    )
    task = storage.create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)
    result = cad_generator.generate_cad(PROMPT, task["id"], settings, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 2
    # 4000 -> 8000 (capped at 8192); the raised budget sticks for the rest of the run and a
    # second escalation at 8000 would be capped at 8192.
    assert [call["max_tokens"] for call in calls] == [4000, 8000, 8192]
    events = _read_events(trace_file)
    budgets = [(event["from"], event["to"], event["attempt_no"]) for event in events if event["type"] == "token_budget"]
    assert budgets == [(4000, 8000, 2), (8000, 8192, 3)]
    # A third consecutive reasoning-only failure at the ceiling must not record a no-op event.
    assert [event["max_tokens"] for event in events if event["type"] == "llm_request"] == [4000, 8000, 8192]


# --------------------------------------------------------------------------- 4. runner capture


def test_runner_captures_stdout_stderr_exit_code_success_and_failure(settings, monkeypatch):
    from app.cad import runner

    assert CadRunResult(ok=True).stdout == ""
    assert CadRunResult(ok=True).stderr == ""
    assert CadRunResult(ok=True).worker_exit_code is None

    script = "from build123d import *\n\nPARAMS = {'shape': 'square_flange'}\n\npart = None\n"

    def fake_success(cmd, **kwargs):
        out_dir = Path(cmd[4])
        result_path = Path(cmd[5])
        (out_dir / "part.stl").write_text("solid x\nendsolid x\n", encoding="utf-8")
        (out_dir / "part.step").write_text("ISO-10303-21;\n", encoding="utf-8")
        result_path.write_text(
            json.dumps({"ok": True, "params": {"shape": "square_flange"}, "metrics": {"triangles": 12}}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="hello stdout\n", stderr="hello stderr\n")

    monkeypatch.setattr(runner.subprocess, "run", fake_success)
    ok_result = run_cad_script(script, "tsk_diag_ok", "a1", settings)
    assert ok_result.ok is True
    assert ok_result.stdout == "hello stdout\n"
    assert ok_result.stderr == "hello stderr\n"
    assert ok_result.worker_exit_code == 0
    assert ok_result.params == {"shape": "square_flange"} and ok_result.metrics == {"triangles": 12}

    def fake_no_result(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 3, stdout="out-line\n", stderr="err-line\n")

    monkeypatch.setattr(runner.subprocess, "run", fake_no_result)
    failed = run_cad_script(script, "tsk_diag_fail", "a1", settings)
    assert failed.ok is False
    assert failed.error.startswith("worker produced no result (exit=3):")
    assert "out-line" in failed.error and "err-line" in failed.error
    assert failed.stdout == "out-line\n" and failed.stderr == "err-line\n"
    assert failed.worker_exit_code == 3

    def fake_huge(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 7, stdout="x" * 25000, stderr="y" * 25000)

    monkeypatch.setattr(runner.subprocess, "run", fake_huge)
    huge = run_cad_script(script, "tsk_diag_huge", "a1", settings)
    assert huge.ok is False and huge.worker_exit_code == 7
    assert len(huge.stdout) == 20000 and huge.stdout.endswith("…[truncated]")
    assert len(huge.stderr) == 20000 and huge.stderr.endswith("…[truncated]")

    def fake_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr(runner.subprocess, "run", fake_timeout)
    timed_out = run_cad_script(script, "tsk_diag_timeout", "a1", settings)
    assert timed_out.ok is False and "TimeoutError" in timed_out.error
    assert timed_out.stdout == "" and timed_out.stderr == "" and timed_out.worker_exit_code is None

    rejected = run_cad_script("import os\n", "tsk_diag_reject", "a1", settings)
    assert rejected.ok is False and "ScriptRejected" in rejected.error
    assert rejected.stdout == "" and rejected.stderr == "" and rejected.worker_exit_code is None


def test_runner_worker_payload_failure_keeps_captured_output(settings, monkeypatch):
    from app.cad import runner

    def fake_worker_error(cmd, **kwargs):
        Path(cmd[5]).write_text(
            json.dumps({"ok": False, "error": "ZeroDivisionError: boom\nTraceback ..."}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="some output", stderr="some warning")

    monkeypatch.setattr(runner.subprocess, "run", fake_worker_error)
    script = "from build123d import *\n\nPARAMS = {}\n\npart = 1 / 0\n"
    result = run_cad_script(script, "tsk_diag_payload_fail", "a1", settings)
    assert result.ok is False
    assert result.error == "ZeroDivisionError: boom\nTraceback ..."
    assert result.stdout == "some output" and result.stderr == "some warning"
    assert result.worker_exit_code == 0


# --------------------------------------------------------------------------- 5. API tests (shared module client/task)


@pytest.fixture(scope="module")
def api_env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("diag-api")
    data_dir = tmp / "data"
    mp = pytest.MonkeyPatch()
    for key, value in {
        "AIFAB_DATA_DIR": str(data_dir),
        "SIM_SERVICE_URL": "http://127.0.0.1:9",
        "SIM_TIMEOUT_S": "0.5",
        "LLM_MODE": "cache",
        "LLM_BASE_URL": "",
        "LLM_API_KEY": "",
        "LLM_MODEL": "",
        "LLM_TIMEOUT_S": "5",
        "CAD_TIMEOUT_S": "30",
    }.items():
        mp.setenv(key, value)
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()
    try:
        with TestClient(app) as test_client:
            yield {"client": test_client, "tmp": tmp, "data_dir": data_dir}
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def diag_task(api_env):
    client = api_env["client"]
    response = client.put(
        "/api/settings/llm",
        json={"mode": "cache", "base_url": "https://api.example.com/v1", "api_key": SECRET, "model": "demo-model"},
    )
    assert response.status_code == 200
    assert response.json()["has_api_key"] is True and response.json()["api_key_hint"] == "****1234"
    assert SECRET not in response.text

    gen_response = client.post("/api/generate", json={"prompt": PROMPT, "material": "6061"})
    assert gen_response.status_code == 200, gen_response.text
    gen = gen_response.json()
    assert gen["source"] == "fallback" and gen["retries"] == 0
    task_id = gen["task_id"]

    final_dir = api_env["data_dir"] / "files" / task_id / "final"
    qa = {
        "status": "passed",
        "drawing_no": "VPA-6061-001",
        "revision": "A",
        "geometry_hash": "sha256:abc123",
        "checks": [
            {"name": "dimensions", "status": "passed"},
            {"name": "tolerance", "status": "passed"},
        ],
        "warnings": [],
    }
    mbd = {"drawing_no": "VPA-6061-001", "revision": "A", "notes": "test mbd"}
    (final_dir / "drawing_qa.json").write_text(json.dumps(qa, ensure_ascii=False), encoding="utf-8")
    (final_dir / "mbd.json").write_text(json.dumps(mbd, ensure_ascii=False), encoding="utf-8")
    return {"task_id": task_id, "gen": gen, "qa": qa, "mbd": mbd, "final_dir": final_dir}


def test_api_diagnostics_json_report_and_bundle(api_env, diag_task):
    client = api_env["client"]
    task_id = diag_task["task_id"]
    gen = diag_task["gen"]

    # ---- trace file exists on disk and already has no raw API key
    raw_trace_file = api_env["data_dir"] / "diagnostics" / task_id / "trace.jsonl"
    assert raw_trace_file.is_file()
    assert SECRET not in raw_trace_file.read_text(encoding="utf-8")

    # ---- GET /api/tasks/{id}/diagnostics (inline JSON)
    response = client.get(f"/api/tasks/{task_id}/diagnostics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "content-disposition" not in response.headers
    assert SECRET not in response.text
    assert "sk-test" not in response.text
    assert "Authorization" not in response.text
    diag = response.json()

    assert diag["schema"] == "aifab.ai_log.v1"
    assert diag["exported_at"].endswith("+00:00")
    assert diag["app"]["name"] == "virtual-path-ai-fab"
    assert diag["app"]["version"] == "0.1.0"
    assert diag["app"]["python"] and diag["app"]["platform"]
    for lib in ("build123d", "reportlab", "ezdxf"):
        assert lib in diag["app"]
    assert diag["task"]["id"] == task_id
    assert diag["task"]["prompt"] == PROMPT
    assert diag["task"]["status"] == "generated"
    assert diag["task"]["created_at"] and diag["task"]["updated_at"]
    assert diag["task"]["material_requested"] == "6061"
    assert diag["task"]["has_generate"] is True
    assert diag["task"]["has_process"] is False and diag["task"]["has_simulate"] is False

    llm = diag["llm"]
    assert llm["mode"] == "cache"
    assert llm["base_url"] == "https://api.example.com/v1"
    assert llm["endpoint"] == "https://api.example.com/v1/chat/completions"
    assert llm["model"] == "demo-model"
    assert llm["has_api_key"] is True
    assert llm["api_key_hint"] == "****1234"
    assert llm["source"] == "db"
    for key in (
        "temperature", "max_tokens", "llm_timeout_s", "llm_max_retries",
        "cad_timeout_s", "cad_max_script_chars",
    ):
        assert key in llm
    assert "api_key" not in llm

    assert diag["trace_available"] is True
    events = diag["events"]
    types = [event["type"] for event in events]
    assert types[0] == "run_start" and types[-1] == "run_done"
    for expected in ("run_start", "stage", "cad_run", "fallback", "run_done"):
        assert expected in types, expected
    assert "llm_request" not in types and "llm_delta" not in types
    run_start = events[0]
    assert run_start["prompt"] == PROMPT and run_start["material_requested"] == "6061"
    assert run_start["llm_mode"] == "cache"
    assert run_start["has_api_key"] is True and run_start["api_key_hint"] == "****1234"
    assert SECRET not in json.dumps(events, ensure_ascii=False)

    # generation payload is stored in full
    assert diag["generation"]["task_id"] == task_id
    assert diag["generation"]["script"] == gen["script"]
    assert diag["generation"]["params"]["shape"] == "square_flange"
    assert diag["process"] is None and diag["simulate_summary"] is None

    # merged attempts: the cached fallback attempt with script + params/metrics + worker info
    assert len(diag["attempts"]) == 1
    attempt = diag["attempts"][0]
    assert attempt["attempt_no"] == 1 and attempt["source"] == "fallback"
    assert attempt["ok"] is True and attempt["error"] is None
    assert attempt["script"] == fallbacks.FLANGE_SCRIPT and attempt["script_chars"] == len(fallbacks.FLANGE_SCRIPT)
    assert attempt["raw_reply"] is None and attempt["messages"] is None
    assert attempt["raw_reply_chars"] == 0
    assert attempt["validation_error"] is None
    assert isinstance(attempt["stdout"], str) and isinstance(attempt["stderr"], str)
    assert attempt["worker_exit_code"] == 0
    assert attempt["params"]["shape"] == "square_flange" and attempt["params"]["center_bore_d_mm"] == 30.0
    assert attempt["metrics"]["triangles"] > 12 and attempt["metrics"]["volume_mm3"] > 0
    assert attempt["processed"] is True
    assert attempt["case_id"] == "square_flange"

    # final summary + QA/MBD integration + artifact list
    final = diag["final"]
    assert final["source"] == "fallback" and final["model"] is None and final["retries"] == 0
    assert final["material"]["id"] == "6061" and final["material"]["name"] == "6061-T6 铝合金"
    assert final["assumptions"] == []
    assert final["params"]["material"] == "6061-T6 铝合金"
    assert final["metrics"]["triangles"] > 12 and final["metrics"]["mass_kg"] > 0
    assert final["drawing_dxf_url"] == f"/files/{task_id}/final/drawing.dxf"
    assert final["drawing_svg_url"] == f"/files/{task_id}/final/drawing.svg"
    # Phase 2b: the generate payload carries the compact QA + PDF/MBD/QA URLs; diagnostics prefers
    # generation["drawing_qa"] over the QA file, while the MBD file is read from final/mbd.json.
    gen_qa = gen["drawing_qa"]
    assert gen_qa["publishable"] is True and len(gen_qa["checks"]) == 14
    assert gen_qa["drawing_number"] and len(gen_qa["geometry_sha256"]) == 64
    assert final["drawing_pdf_url"] == f"/files/{task_id}/final/drawing.pdf"
    assert final["drawing_error"] is None
    assert final["drawing_qa_url"] == f"/files/{task_id}/final/drawing_qa.json"
    assert final["mbd_url"] == f"/files/{task_id}/final/mbd.json"
    assert final["drawing_qa"] == gen_qa
    assert final["mbd"] == diag_task["mbd"]
    assert final["script_chars"] == len(fallbacks.FLANGE_SCRIPT)

    artifact_names = {item["name"] for item in diag["artifacts"]}
    for name in ("part.stl", "part.step", "drawing.dxf", "drawing.svg", "drawing.pdf", "drawing_qa.json", "mbd.json"):
        assert name in artifact_names, name
    assert all(isinstance(item["size"], int) and item["size"] > 0 for item in diag["artifacts"])
    assert not any(name.endswith((".pyc", ".tmp")) for name in artifact_names)

    assert diag["diagnosis"]["likely_cause"] == "no_obvious_failure"
    assert isinstance(diag["diagnosis"]["hints"], list) and diag["diagnosis"]["hints"]
    assert any("cache" in hint for hint in diag["diagnosis"]["hints"])
    assert not any(SECRET in hint for hint in diag["diagnosis"]["hints"])

    # ---- ?download=1 adds an attachment header
    download = client.get(f"/api/tasks/{task_id}/diagnostics?download=1")
    assert download.status_code == 200
    assert download.headers["content-disposition"] == f'attachment; filename="aifab-ai-log-{task_id}.json"'
    assert download.json()["schema"] == "aifab.ai_log.v1"
    assert SECRET not in download.text

    # ---- Markdown report
    report = client.get(f"/api/tasks/{task_id}/diagnostics/report.md")
    assert report.status_code == 200
    content_type = report.headers["content-type"].lower()
    assert content_type.startswith("text/markdown") and "charset=utf-8" in content_type
    assert report.headers["content-disposition"] == f'attachment; filename="aifab-ai-log-{task_id}.md"'
    assert SECRET not in report.text
    markdown = report.text
    for needle in (
        "# Virtual Path AI-Fab · AI 生成日志",
        task_id,
        PROMPT,
        "## 概要",
        "## 时间线",
        "## 尝试详情",
        "## LLM 配置（已脱敏）",
        "## 环境",
        "## 工程图 / QA / DFM",
        "## 原始事件（摘要）",
        "source=fallback",
        "****1234",
        "### 尝试 1 · fallback · 成功",
        "（旧任务未记录原始回复）",
        "from build123d import *",
        "square_flange",
        gen_qa["drawing_number"],
        gen_qa["geometry_sha256"][:12],
        "checks: 共 14 项",
        "final/drawing_qa.json",
        "final/mbd.json",
    ):
        assert needle in markdown, needle

    # ---- ZIP bundle
    bundle_response = client.get(f"/api/tasks/{task_id}/diagnostics/bundle.zip")
    assert bundle_response.status_code == 200
    assert bundle_response.headers["content-type"].startswith("application/zip")
    assert bundle_response.headers["content-disposition"] == f'attachment; filename="aifab-ai-log-{task_id}.zip"'
    archive = zipfile.ZipFile(io.BytesIO(bundle_response.content))
    names = set(archive.namelist())
    for expected in (
        "README.txt", "diagnostics.json", "report.md", "events.jsonl", "meta.json",
        "attempts/attempt-01/script.py", "final/drawing_qa.json", "final/mbd.json",
    ):
        assert expected in names, expected
    assert not any(name.endswith((".stl", ".step", ".svg", ".pdf", ".dxf")) for name in names)
    for name in names:
        data = archive.read(name)
        assert SECRET.encode("utf-8") not in data, name
        assert b"sk-test" not in data, name
    bundled_diag = json.loads(archive.read("diagnostics.json").decode("utf-8"))
    assert bundled_diag["schema"] == "aifab.ai_log.v1" and bundled_diag["task"]["id"] == task_id
    bundled_events = [json.loads(line) for line in archive.read("events.jsonl").decode("utf-8").splitlines() if line.strip()]
    assert [event["seq"] for event in bundled_events] == [event["seq"] for event in events]
    assert archive.read("attempts/attempt-01/script.py").decode("utf-8") == fallbacks.FLANGE_SCRIPT
    assert json.loads(archive.read("final/drawing_qa.json").decode("utf-8"))["status"] == "passed"
    meta = json.loads(archive.read("meta.json").decode("utf-8"))
    assert meta["schema"] == "aifab.ai_log.v1" and meta["task_id"] == task_id
    assert meta["exported_at"] == bundled_diag["exported_at"] and meta["app"]["name"] == "virtual-path-ai-fab"
    assert "attempts/attempt-NN" in archive.read("README.txt").decode("utf-8")
    assert gen_qa["drawing_number"] in archive.read("report.md").decode("utf-8")


def test_api_diagnostics_404_unknown_task(api_env):
    client = api_env["client"]
    for path in (
        "/api/tasks/tsk_missing/diagnostics",
        "/api/tasks/tsk_missing/diagnostics?download=1",
        "/api/tasks/tsk_missing/diagnostics/report.md",
        "/api/tasks/tsk_missing/diagnostics/bundle.zip",
    ):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "task not found"}


def test_api_diagnostics_export_zip_all_tasks(api_env, diag_task):
    client = api_env["client"]
    task_id = diag_task["task_id"]
    response = client.get("/api/diagnostics/export.zip")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    disposition = response.headers["content-disposition"]
    assert re.fullmatch(r'attachment; filename="aifab-ai-logs-all-\d{8}\.zip"', disposition), disposition

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(archive.namelist())
    assert "index.json" in names and "README.txt" in names
    prefix = f"tasks/{task_id}/"
    for suffix in (
        "README.txt", "diagnostics.json", "report.md", "events.jsonl", "meta.json",
        "attempts/attempt-01/script.py", "final/drawing_qa.json", "final/mbd.json",
    ):
        assert prefix + suffix in names, prefix + suffix
    index = json.loads(archive.read("index.json").decode("utf-8"))
    assert index["task_count"] == len(index["tasks"]) >= 1
    entry = next(item for item in index["tasks"] if item["task_id"] == task_id)
    assert entry["folder"] == prefix and entry["trace_available"] is True
    assert entry["likely_cause"] == "no_obvious_failure" and entry["has_generate"] is True
    assert entry["prompt"] == PROMPT
    for name in names:
        data = archive.read(name)
        assert SECRET.encode("utf-8") not in data, name
        assert b"sk-test" not in data, name


def test_export_zip_with_empty_db(client):
    response = client.get("/api/diagnostics/export.zip")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert set(archive.namelist()) == {"index.json", "README.txt"}
    index = json.loads(archive.read("index.json").decode("utf-8"))
    assert index["task_count"] == 0 and index["tasks"] == []


def test_api_legacy_task_without_trace(api_env, diag_task):
    client = api_env["client"]
    settings = get_settings()
    task = storage.create_task(settings.db_path, "旧任务：无法兰盘")
    legacy_script = "from build123d import *\n\nPARAMS = {'shape': 'square_flange'}\n\npart = 1 / 0\n"
    storage.add_attempt(
        settings.db_path, task["id"], kind="cad", attempt_no=1, source="llm",
        script=legacy_script, error="ZeroDivisionError: division by zero", ok=False, duration_ms=120,
    )
    payload = {
        "task_id": task["id"],
        "prompt": task["prompt"],
        "script": legacy_script,
        "stl_url": None,
        "step_url": None,
        "drawing_dxf_url": None,
        "drawing_svg_url": None,
        "drawing_error": "drawing export failed: boom",
        "params": {"shape": "square_flange"},
        "retries": 0,
        "source": "fallback",
        "model": None,
        "metrics": {"triangles": 12},
        "attempts": [{"attempt_no": 1, "source": "llm", "ok": False, "error": "ZeroDivisionError: division by zero", "duration_ms": 120}],
        "material": {"id": "45", "name": "45钢", "source": "default"},
        "assumptions": [],
    }
    storage.save_task_stage(settings.db_path, task["id"], "generate", payload, "generated")
    assert not (api_env["data_dir"] / "diagnostics" / task["id"]).exists()

    response = client.get(f"/api/tasks/{task['id']}/diagnostics")
    assert response.status_code == 200
    diag = response.json()
    assert diag["trace_available"] is False
    assert diag["events"] == []
    assert len(diag["attempts"]) == 1
    attempt = diag["attempts"][0]
    assert attempt["attempt_no"] == 1 and attempt["source"] == "llm" and attempt["ok"] is False
    assert attempt["script"] == legacy_script
    assert attempt["error"] == "ZeroDivisionError: division by zero"
    assert attempt["raw_reply"] is None and attempt["messages"] is None
    assert attempt["raw_reply_chars"] == 0
    assert attempt["validation_error"] is None and attempt["stdout"] == "" and attempt["stderr"] == ""
    assert attempt["worker_exit_code"] is None
    assert diag["final"]["source"] == "fallback"
    assert diag["final"]["drawing_error"] == "drawing export failed: boom"
    assert diag["diagnosis"]["likely_cause"] == "script_runtime_error"
    assert any("工程图" in hint for hint in diag["diagnosis"]["hints"])
    assert diag["llm"]["has_api_key"] is True and diag["llm"]["api_key_hint"] == "****1234"
    assert SECRET not in response.text

    report = client.get(f"/api/tasks/{task['id']}/diagnostics/report.md")
    assert report.status_code == 200
    assert "旧任务或未记录 trace" in report.text
    assert "（旧任务未记录原始回复）" in report.text
    assert task["id"] in report.text and "ZeroDivisionError" in report.text
    assert "## 工程图 / QA / DFM" in report.text and "drawing export failed: boom" in report.text
    assert SECRET not in report.text

    bundle = client.get(f"/api/tasks/{task['id']}/diagnostics/bundle.zip")
    assert bundle.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(bundle.content))
    names = set(archive.namelist())
    assert "diagnostics.json" in names and "report.md" in names and "events.jsonl" in names
    assert "attempts/attempt-01/script.py" in names and "attempts/attempt-01/error.txt" in names
    assert "attempts/attempt-01/raw_reply.txt" not in names
    assert archive.read("events.jsonl") == b""
    assert json.loads(archive.read("diagnostics.json").decode("utf-8"))["trace_available"] is False
    assert SECRET.encode("utf-8") not in bundle.content


def test_redaction_scrubs_saved_key_from_legacy_payload_and_bundle(api_env, diag_task):
    client = api_env["client"]
    settings = get_settings()
    # Ensure the fake key is the saved key in DB.
    assert client.put("/api/settings/llm", json={"api_key": SECRET}).status_code == 200
    task = storage.create_task(settings.db_path, f"prompt mentioning {SECRET}")
    echo = f"provider error echoed Bearer {SECRET} while calling {SECRET}x"
    storage.add_attempt(
        settings.db_path, task["id"], kind="cad", attempt_no=1, source="llm",
        script=f"# {SECRET}\nfrom build123d import *\n", error=echo, ok=False, duration_ms=10,
    )
    storage.save_task_stage(
        settings.db_path, task["id"], "generate",
        {
            "task_id": task["id"], "prompt": task["prompt"], "script": f"# leaked {SECRET}\n",
            "source": "fallback", "model": None, "retries": 0,
            "params": {"shape": "square_flange", "note": SECRET}, "metrics": {},
            "material": {"id": "45", "name": "45钢", "source": "default"}, "assumptions": [],
            "stl_url": None, "step_url": None, "drawing_dxf_url": None, "drawing_svg_url": None,
            "drawing_error": f"error with {SECRET}",
        },
        "generated",
    )

    response = client.get(f"/api/tasks/{task['id']}/diagnostics")
    assert response.status_code == 200
    assert SECRET not in response.text
    assert response.text.count("***") >= 3
    diag = response.json()
    assert diag["task"]["prompt"] == "prompt mentioning ***"
    assert diag["llm"]["has_api_key"] is True and diag["llm"]["api_key_hint"] == "****1234"
    assert "***" in diag["attempts"][0]["error"]
    assert "***" in diag["generation"]["script"]

    report = client.get(f"/api/tasks/{task['id']}/diagnostics/report.md")
    assert report.status_code == 200 and SECRET not in report.text and "***" in report.text

    bundle = client.get(f"/api/tasks/{task['id']}/diagnostics/bundle.zip")
    assert bundle.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(bundle.content))
    for name in archive.namelist():
        assert SECRET.encode("utf-8") not in archive.read(name), name
    assert SECRET.encode("utf-8") not in bundle.content


def test_delete_task_removes_diagnostics_directory(api_env):
    client = api_env["client"]
    settings = get_settings()
    task = storage.create_task(settings.db_path, "待删除任务")
    diag_dir = api_env["data_dir"] / "diagnostics" / task["id"]
    diag_dir.mkdir(parents=True, exist_ok=True)
    (diag_dir / "trace.jsonl").write_text('{"seq":1,"type":"run_start"}\n', encoding="utf-8")

    response = client.delete(f"/api/tasks/{task['id']}")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "id": task["id"]}
    assert not diag_dir.exists()
    assert client.get(f"/api/tasks/{task['id']}/diagnostics").status_code == 404


def test_generate_failure_leaves_trace_with_run_error_sync_and_stream(client, monkeypatch):
    from app.llm import cad_generator

    def failing_run(*args, **kwargs):
        return CadRunResult(
            ok=False,
            error="worker exploded\nTraceback (most recent call last):\n  File x",
            stdout="worker stdout before crash",
            stderr="worker stderr before crash",
            worker_exit_code=2,
            duration_ms=9,
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", failing_run)

    # ---- sync /api/generate -> 500, but the trace file survives with run_error
    response = client.post("/api/generate", json={"prompt": PROMPT, "material": "6061"})
    assert response.status_code == 500
    assert "fallback CAD script failed: worker exploded" in response.json()["detail"]

    settings = get_settings()
    tasks = storage.list_tasks(settings.db_path, limit=10)
    assert len(tasks) == 1
    task_id = tasks[0]["id"]
    trace_file = trace_path(settings, task_id)
    assert trace_file.is_file()
    events = _read_events(trace_file)
    types = [event["type"] for event in events]
    assert types[0] == "run_start"
    assert types[-1] == "run_error"
    assert "run_done" not in types
    run_error = events[-1]
    assert "fallback CAD script failed: worker exploded" in run_error["error"]
    run_start = events[0]
    assert run_start["prompt"] == PROMPT and run_start["material_requested"] == "6061"
    cad_run = next(event for event in events if event["type"] == "cad_run")
    assert cad_run["ok"] is False and cad_run["tag"] == "fb" and cad_run["source"] == "fallback"
    assert cad_run["error"] == "worker exploded\nTraceback (most recent call last):\n  File x"
    assert cad_run["stdout"] == "worker stdout before crash"
    assert cad_run["stderr"] == "worker stderr before crash"
    assert cad_run["worker_exit_code"] == 2
    fallback_event = next(event for event in events if event["type"] == "fallback")
    assert fallback_event["ok"] is False and "worker exploded" in fallback_event["error"]
    assert fallback_event["attempt_no"] == 1

    diag_response = client.get(f"/api/tasks/{task_id}/diagnostics")
    assert diag_response.status_code == 200
    diag = diag_response.json()
    assert diag["trace_available"] is True
    assert diag["generation"] is None and diag["final"] is None
    assert diag["task"]["has_generate"] is False
    assert len(diag["attempts"]) == 1
    attempt = diag["attempts"][0]
    assert attempt["source"] == "fallback" and attempt["ok"] is False
    assert attempt["script"] == fallbacks.FLANGE_SCRIPT
    assert "worker exploded" in attempt["error"]
    assert attempt["stdout"] == "worker stdout before crash"
    assert attempt["stderr"] == "worker stderr before crash"
    assert attempt["worker_exit_code"] == 2
    assert diag["diagnosis"]["likely_cause"] == "fallback_failed"

    report = client.get(f"/api/tasks/{task_id}/diagnostics/report.md")
    assert report.status_code == 200 and "run_error" in report.text and "worker exploded" in report.text
    bundle = client.get(f"/api/tasks/{task_id}/diagnostics/bundle.zip")
    archive = zipfile.ZipFile(io.BytesIO(bundle.content))
    assert "attempts/attempt-01/error.txt" in archive.namelist()
    assert "attempts/attempt-01/worker_stdout.txt" in archive.namelist()
    assert "attempts/attempt-01/worker_stderr.txt" in archive.namelist()
    assert "worker exploded" in archive.read("attempts/attempt-01/error.txt").decode("utf-8")

    # ---- streaming /api/generate/stream -> SSE error frame, trace still complete
    stream_response = client.post("/api/generate/stream", json={"prompt": PROMPT})
    assert stream_response.status_code == 200
    frames = _parse_sse(stream_response.text)
    assert frames[0][0] == "task"
    stream_task_id = frames[0][1]["task_id"]
    assert frames[-1][0] == "error"
    assert "fallback CAD script failed: worker exploded" in frames[-1][1]["detail"]
    stream_trace = trace_path(settings, stream_task_id)
    assert stream_trace.is_file()
    stream_events = _read_events(stream_trace)
    stream_types = [event["type"] for event in stream_events]
    assert stream_types[0] == "run_start" and stream_types[-1] == "run_error"
    assert "cad_run" in stream_types and "fallback" in stream_types
    stream_diag = client.get(f"/api/tasks/{stream_task_id}/diagnostics").json()
    assert stream_diag["trace_available"] is True
    assert stream_diag["diagnosis"]["likely_cause"] == "fallback_failed"
    assert stream_diag["attempts"][0]["stdout"] == "worker stdout before crash"
