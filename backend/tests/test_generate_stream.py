from __future__ import annotations

import json

import httpx
import pytest

from app.cad import fallbacks
from app.cad.runner import CadRunResult
from app.config import get_settings
from app.llm import cad_generator
from app.llm import client as llm_client
from app.llm.client import ChatResult, LLMConfig, LLMError, stream_chat_completion
from app.storage import create_task, init_db, list_attempts, save_task_stage

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
GOOD_SCRIPT = fallbacks.FLANGE_SCRIPT
BAD_SCRIPT = "from build123d import *\n\nPARAMS = {'shape': 'broken'}\n\npart = 1 / 0\n"
UNSAFE_SCRIPT = "import os\n\nPARAMS = {}\n\npart = os.system('calc')\n"

RESULT_KEYS = {
    "task_id", "prompt", "script", "stl_url", "step_url",
    "drawing_dxf_url", "drawing_svg_url", "drawing_pdf_url", "drawing_qa_url", "mbd_url",
    "drawing_error", "drawing_qa", "drawing_views", "drawing_edit",
    "revision", "edit_history", "edit", "params",
    "retries", "source", "model", "metrics", "attempts",
    "material", "assumptions",
    "input_image_url", "input_image",
}
COMPACT_QA_KEYS = {
    "status", "publishable", "drawing_number", "revision", "generated_at", "geometry_sha256",
    "errors", "warnings", "summary", "dfm", "checks",
}
MATERIAL_KEYS = {
    "id", "name", "category", "standard", "density_g_cm3",
    "heat_treatment", "hardness", "surface_treatment", "source",
}

_REAL_HTTPX_CLIENT = httpx.Client
_CFG = LLMConfig(
    mode="auto", base_url="https://llm.example.com/v1", model="cfg-model", api_key="sk-test", source="env"
)
_MESSAGES = [{"role": "user", "content": "hi"}]


# --------------------------------------------------------------------------- helpers


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """Split an SSE body into (event, parsed-json) frames; heartbeat comments are skipped."""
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
        assert event is not None, f"frame without event: {block!r}"
        assert data_lines, f"frame without data: {block!r}"
        frames.append((event, json.loads("\n".join(data_lines))))
    return frames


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


def _fake_stream_llm(monkeypatch, responses):
    """Replace cad_generator.stream_chat_completion with a fake that streams in two chunks."""
    calls: list[dict] = []

    def fake_stream(cfg, messages, *, timeout_s=None, temperature=None, max_tokens=None, on_delta=None):
        index = len(calls)
        calls.append({"messages": [dict(m) for m in messages], "cfg": cfg, "timeout_s": timeout_s, "kwargs": {
            "temperature": temperature, "max_tokens": max_tokens,
        }})
        item = responses[min(index, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if on_delta is not None:
            for chunk in (item[:24], item[24:]):
                if chunk:
                    on_delta(chunk)
        return ChatResult(content=item, model="demo-model")

    monkeypatch.setattr(cad_generator, "stream_chat_completion", fake_stream)
    return calls


def _patch_transport(monkeypatch, handler) -> None:
    """Route httpx.Client(...) created inside app.llm.client through an httpx.MockTransport."""

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(llm_client.httpx, "Client", factory)


def _stage_events(events: list[dict]) -> list[dict]:
    return [e["data"] for e in events if e["event"] == "stage"]


# --------------------------------------------------------------------------- SSE endpoint


def test_stream_cache_mode_sse(client):
    response = client.post("/api/generate/stream", json={"prompt": PROMPT})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    frames = parse_sse(response.text)
    assert frames[0][0] == "task"
    task_id = frames[0][1]["task_id"]
    assert task_id.startswith("tsk_")
    assert frames[-1][0] == "result"
    assert {name for name, _ in frames} <= {"task", "stage", "attempt", "result"}

    stages = [(data["stage"], data["status"]) for name, data in frames if name == "stage"]
    assert stages == [
        ("understand", "start"),
        ("understand", "done"),
        ("fallback", "start"),
        ("fallback", "done"),
    ]
    fallback_done = next(
        data for name, data in frames
        if name == "stage" and data["stage"] == "fallback" and data["status"] == "done"
    )
    assert set(fallback_done) == {"stage", "status", "duration_ms", "triangles"}
    assert isinstance(fallback_done["duration_ms"], int)
    assert isinstance(fallback_done["triangles"], int) and fallback_done["triangles"] > 12

    attempts = [data for name, data in frames if name == "attempt"]
    assert len(attempts) == 1
    assert attempts[0]["source"] == "fallback" and attempts[0]["ok"] is True
    assert attempts[0]["error"] is None and attempts[0]["attempt_no"] == 1

    result = frames[-1][1]
    assert set(result) == RESULT_KEYS
    assert result["task_id"] == task_id
    assert result["source"] == "fallback" and result["retries"] == 0
    assert result["params"]["center_bore_d_mm"] == 30.0
    assert result["params"]["corner_hole_count"] == 4
    assert result["metrics"]["triangles"] > 12
    # material/defaults/metrics additions
    assert set(result["material"]) == MATERIAL_KEYS
    assert result["material"]["id"] == "45" and result["material"]["name"] == "45钢"
    assert result["material"]["source"] == "default"
    assert result["assumptions"] == []
    assert result["input_image_url"] is None and result["input_image"] is None
    assert result["params"]["material"] == "45钢"
    assert result["metrics"]["mass_kg"] == pytest.approx(round(result["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))
    assert result["drawing_dxf_url"] == f"/files/{task_id}/final/drawing.dxf"
    assert result["drawing_svg_url"] == f"/files/{task_id}/final/drawing.svg"
    assert result["drawing_pdf_url"] == f"/files/{task_id}/final/drawing.pdf"
    assert result["drawing_qa_url"] == f"/files/{task_id}/final/drawing_qa.json"
    assert result["mbd_url"] == f"/files/{task_id}/final/mbd.json"
    assert result["drawing_error"] is None
    dxf = client.get(result["drawing_dxf_url"])
    svg = client.get(result["drawing_svg_url"])
    pdf = client.get(result["drawing_pdf_url"])
    qa_json = client.get(result["drawing_qa_url"])
    mbd_json = client.get(result["mbd_url"])
    assert dxf.status_code == 200 and len(dxf.content) > 1000
    assert svg.status_code == 200 and len(svg.content) > 1000
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert qa_json.status_code == 200 and qa_json.json()["status"] == "passed"
    assert len(qa_json.json()["checks"]) == 14
    assert mbd_json.status_code == 200 and "pmi" in mbd_json.json()

    # compact QA attached to the streamed result (full report stays in drawing_qa.json)
    qa = result["drawing_qa"]
    assert set(qa) == COMPACT_QA_KEYS
    assert qa["status"] == "passed" and qa["publishable"] is True
    assert qa["errors"] == [] and qa["warnings"] == []
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert len(qa["checks"]) == 14 and all(len(c["detail"]) <= 200 for c in qa["checks"])
    assert {c["id"] for c in qa["checks"]} >= {"MBD-STRUCTURE", "HOLE-CALLOUTS", "DFM-SEVERITY"}
    assert qa["drawing_number"].startswith("VP-SQUARE_FLANGE-")
    assert qa["revision"] == "A" and qa["generated_at"]
    assert len(qa["geometry_sha256"]) == 64
    assert mbd_json.json()["traceability"]["geometry_sha256"] == qa["geometry_sha256"]
    assert set(qa["dfm"]) == {"items", "summary"}
    assert qa["dfm"]["summary"] == {"error": 0, "warn": 0, "info": 2}
    assert all(set(item) == {"rule_id", "severity", "title", "message", "suggestion", "targets"} for item in qa["dfm"]["items"])

    # persisted: task has the generate stage, STL is served
    stored = client.get(f"/api/tasks/{task_id}")
    assert stored.status_code == 200
    task = stored.json()
    assert task["prompt"] == PROMPT
    assert task["status"] == "generated"
    assert task["generate"]["task_id"] == task_id
    assert task["generate"]["stl_url"] == result["stl_url"]
    stl = client.get(result["stl_url"])
    assert stl.status_code == 200 and len(stl.content) > 100


def test_stream_validation_errors_return_json_before_stream(client):
    for payload in ({"prompt": "   "}, {}):
        response = client.post("/api/generate/stream", json=payload)
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/json")

    missing = client.post("/api/generate/stream", json={"prompt": PROMPT, "task_id": "tsk_missing"})
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/json")
    assert missing.json() == {"detail": "task not found: tsk_missing"}


def test_stream_reuses_task_and_clears_downstream_stages(client):
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    task = create_task(settings.db_path, "旧提示词")
    save_task_stage(settings.db_path, task["id"], "process", {"steps": []}, "processed")
    save_task_stage(settings.db_path, task["id"], "simulate", {"kpi": {}}, "simulated")

    response = client.post("/api/generate/stream", json={"prompt": PROMPT, "task_id": task["id"]})
    assert response.status_code == 200
    frames = parse_sse(response.text)
    assert frames[0] == ("task", {"task_id": task["id"]})
    result = frames[-1][1]
    assert frames[-1][0] == "result"
    assert result["task_id"] == task["id"] and result["source"] == "fallback"

    stored = client.get(f"/api/tasks/{task['id']}").json()
    assert stored["prompt"] == PROMPT
    assert stored["status"] == "generated"
    assert stored["generate"]["task_id"] == task["id"]
    assert stored["process"] is None and stored["simulate"] is None
    assert client.get(f"/api/report/{task['id']}").status_code == 409


def test_routes_forward_selected_material_to_pipeline(client, monkeypatch):
    from app.routes import generate as generate_routes

    seen: list[dict] = []

    def fake_generate(prompt, task_id, settings, on_event=None, material=None):
        seen.append({"prompt": prompt, "material": material, "stream": on_event is not None})
        if on_event is not None:
            on_event({"event": "stage", "data": {"stage": "understand", "status": "start"}})
        return {
            "task_id": task_id, "prompt": prompt, "script": "s", "stl_url": None, "step_url": None,
            "drawing_dxf_url": None, "drawing_svg_url": None, "drawing_error": None, "params": {},
            "retries": 0, "source": "fallback", "model": None, "metrics": {}, "attempts": [],
            "material": {"id": "6061", "name": "6061-T6 铝合金", "source": "selected"},
            "assumptions": [],
        }

    monkeypatch.setattr(generate_routes, "generate_cad", fake_generate)

    plain = client.post("/api/generate", json={"prompt": PROMPT, "material": "6061"})
    assert plain.status_code == 200
    stream = client.post("/api/generate/stream", json={"prompt": PROMPT, "material": "6061"})
    assert stream.status_code == 200
    frames = parse_sse(stream.text)
    assert frames[-1][0] == "result"
    assert frames[-1][1]["material"]["id"] == "6061"
    # no material in request -> None reaches the pipeline (which detects from the prompt / defaults)
    plain_none = client.post("/api/generate", json={"prompt": PROMPT, "material": "   "})
    assert plain_none.status_code == 200
    assert seen == [
        {"prompt": PROMPT, "material": "6061", "stream": False},
        {"prompt": PROMPT, "material": "6061", "stream": True},
        {"prompt": PROMPT, "material": None, "stream": False},
    ]


def test_stream_honours_selected_material_end_to_end(client):
    response = client.post("/api/generate/stream", json={"prompt": PROMPT, "material": "316l"})
    assert response.status_code == 200
    frames = parse_sse(response.text)
    result = frames[-1][1]
    assert frames[-1][0] == "result"
    assert set(result) == RESULT_KEYS
    assert result["material"]["id"] == "316l" and result["material"]["name"] == "316L 不锈钢"
    assert result["material"]["source"] == "selected"
    assert result["params"]["material"] == "316L 不锈钢"
    assert result["assumptions"] == []
    assert result["metrics"]["mass_kg"] == pytest.approx(round(result["metrics"]["volume_mm3"] * 7.98 / 1e6, 3))
    # the material landed in the published drawing (title block + technical requirements)
    dxf = client.get(result["drawing_dxf_url"])
    assert dxf.status_code == 200
    for needle in ("316L 不锈钢", "GB/T 1220-2007", "固溶处理（供货状态）", "本色（酸洗钝化）", "方形法兰盘"):
        assert needle in dxf.text, needle
    svg = client.get(result["drawing_svg_url"])
    assert "316L 不锈钢" in svg.text
    # PDF + MBD + QA artifacts follow the selected material as well
    pdf = client.get(result["drawing_pdf_url"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    mbd = client.get(result["mbd_url"]).json()
    assert mbd["material"]["id"] == "316l" and mbd["material"]["name"] == "316L 不锈钢"
    assert result["drawing_qa"]["status"] == "passed" and result["drawing_qa"]["publishable"] is True
    assert client.get(result["drawing_qa_url"]).json()["gate"]["publishable"] is True


def test_stream_emits_error_frame_when_worker_raises(client, monkeypatch):
    from app.routes import generate as generate_routes

    def boom(prompt, task_id, settings, on_event=None, material=None):
        if on_event is not None:
            on_event({"event": "stage", "data": {"stage": "fallback", "status": "start"}})
        raise RuntimeError("fallback CAD script failed: boom")

    monkeypatch.setattr(generate_routes, "generate_cad", boom)
    response = client.post("/api/generate/stream", json={"prompt": PROMPT})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = parse_sse(response.text)
    task_id = frames[0][1]["task_id"]
    assert frames[0][0] == "task" and task_id.startswith("tsk_")
    assert ("stage", {"stage": "fallback", "status": "start"}) in frames
    assert frames[-1] == ("error", {"detail": "CAD generation failed: fallback CAD script failed: boom"})

    stored = client.get(f"/api/tasks/{task_id}").json()
    assert stored["generate"] is None
    assert stored["status"] == "created"


# --------------------------------------------------------------------------- cad_generator events


def test_fake_llm_streaming_event_order(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_stream_llm(monkeypatch, [BAD_SCRIPT, GOOD_SCRIPT])

    def forbidden_chat(*args, **kwargs):
        raise AssertionError("chat_completion must not be used when on_event is provided")

    monkeypatch.setattr(cad_generator, "chat_completion", forbidden_chat)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=events.append)

    assert result["source"] == "llm"
    assert result["retries"] == 1
    assert result["model"] == "demo-model"
    assert len(calls) == 2
    # the resolved material is part of the design request sent to the LLM
    first_request = calls[0]["messages"][1]["content"]
    assert PROMPT in first_request
    assert "Material: 45钢" in first_request and "GB/T 699-2015" in first_request
    assert result["material"]["id"] == "45" and result["material"]["source"] == "default"
    assert result["params"]["material"] == "45钢"
    assert result["assumptions"] == []
    assert result["metrics"]["mass_kg"] == pytest.approx(round(result["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))
    assert result["attempts"][0]["ok"] is False and "ZeroDivisionError" in result["attempts"][0]["error"]
    assert result["attempts"][1]["ok"] is True and result["attempts"][1]["error"] is None
    assert "ZeroDivisionError" in calls[1]["messages"][-1]["content"]
    # the successful LLM attempt runs through the MBD/QA/PDF worker pipeline too
    assert result["drawing_pdf_url"] and result["drawing_qa_url"] and result["mbd_url"]
    assert result["drawing_qa"]["publishable"] is True and result["drawing_qa"]["summary"]["fail"] == 0

    # exact stage order
    stages = [
        (e["data"]["stage"], e["data"]["status"], e["data"].get("attempt"))
        for e in events
        if e["event"] == "stage"
    ]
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

    # llm_delta events carry the attempt number and reconstruct each response
    deltas: dict[int, str] = {}
    for event in events:
        if event["event"] == "llm_delta":
            assert set(event["data"]) == {"attempt", "text"}
            attempt = event["data"]["attempt"]
            deltas[attempt] = deltas.get(attempt, "") + event["data"]["text"]
    assert deltas == {1: BAD_SCRIPT, 2: GOOD_SCRIPT}

    # exact data keys per stage
    stage_data = {
        (e["data"]["stage"], e["data"]["status"], e["data"].get("attempt")): e["data"]
        for e in events if e["event"] == "stage"
    }
    understand_start = stage_data[("understand", "start", None)]
    assert understand_start == {"stage": "understand", "status": "start"}
    understand_done = stage_data[("understand", "done", None)]
    assert set(understand_done) == {"stage", "status", "duration_ms"}
    assert isinstance(understand_done["duration_ms"], int)
    assert set(stage_data[("llm", "start", 1)]) == {"stage", "status", "attempt"}
    llm_done = stage_data[("llm", "done", 1)]
    assert set(llm_done) == {"stage", "status", "attempt", "duration_ms", "model"}
    assert llm_done["model"] == "demo-model" and isinstance(llm_done["duration_ms"], int)
    assert set(stage_data[("validate", "start", 1)]) == {"stage", "status", "attempt"}
    assert set(stage_data[("validate", "done", 1)]) == {"stage", "status", "attempt", "duration_ms"}
    assert set(stage_data[("run", "start", 1)]) == {"stage", "status", "attempt"}
    run_error = stage_data[("run", "error", 1)]
    assert set(run_error) == {"stage", "status", "attempt", "duration_ms", "error"}
    assert "ZeroDivisionError" in run_error["error"]
    run_done = stage_data[("run", "done", 2)]
    assert set(run_done) == {"stage", "status", "attempt", "duration_ms", "triangles"}
    assert isinstance(run_done["triangles"], int) and run_done["triangles"] > 12

    attempt_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempt_events) == 2
    for attempt in attempt_events:
        assert set(attempt) == {"attempt_no", "source", "ok", "error", "duration_ms"}
        assert attempt["source"] == "llm"
        assert isinstance(attempt["duration_ms"], int) and attempt["duration_ms"] >= 0
    assert attempt_events[0]["attempt_no"] == 1 and attempt_events[0]["ok"] is False
    assert "ZeroDivisionError" in attempt_events[0]["error"]
    assert attempt_events[1]["attempt_no"] == 2 and attempt_events[1]["ok"] is True
    assert attempt_events[1]["error"] is None

    # attempt events close their attempt, and the last event is the successful attempt
    def _index(predicate) -> int:
        return next(i for i, event in enumerate(events) if predicate(event))

    run_error_i = _index(lambda e: e["event"] == "stage" and e["data"]["stage"] == "run" and e["data"]["status"] == "error")
    attempt_1_i = _index(lambda e: e["event"] == "attempt" and e["data"]["attempt_no"] == 1)
    llm_start_2_i = _index(lambda e: e["event"] == "stage" and e["data"]["stage"] == "llm" and e["data"]["status"] == "start" and e["data"]["attempt"] == 2)
    run_done_i = _index(lambda e: e["event"] == "stage" and e["data"]["stage"] == "run" and e["data"]["status"] == "done")
    attempt_2_i = _index(lambda e: e["event"] == "attempt" and e["data"]["attempt_no"] == 2)
    assert run_error_i < attempt_1_i < llm_start_2_i < run_done_i < attempt_2_i == len(events) - 1


def test_streaming_llm_validate_rejection_skips_run_stage(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    _fake_stream_llm(monkeypatch, [UNSAFE_SCRIPT, GOOD_SCRIPT])
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=events.append)

    assert result["source"] == "llm" and result["retries"] == 1
    stages_1 = [
        (e["data"]["stage"], e["data"]["status"])
        for e in events
        if e["event"] == "stage" and e["data"].get("attempt") == 1
    ]
    assert stages_1 == [("llm", "start"), ("llm", "done"), ("validate", "start"), ("validate", "error")]
    validate_error = next(
        e["data"] for e in events
        if e["event"] == "stage" and e["data"]["stage"] == "validate" and e["data"]["status"] == "error"
    )
    assert set(validate_error) == {"stage", "status", "attempt", "duration_ms", "error"}
    assert "not allowed" in validate_error["error"]
    attempt_1 = next(e["data"] for e in events if e["event"] == "attempt" and e["data"]["attempt_no"] == 1)
    assert attempt_1["ok"] is False and attempt_1["error"].startswith("ScriptRejected:")
    assert result["attempts"][0]["ok"] is False and result["attempts"][0]["error"].startswith("ScriptRejected:")
    assert result["attempts"][1]["ok"] is True


def test_streaming_llm_auth_failure_fails_fast_and_reports_model_error_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_stream_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached fallback script may run when the configured LLM fails")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=events.append)

    message = str(excinfo.value)
    expected = (
        "模型调用失败，未生成模型：当前模型 demo-model 无法完成本次生成（已尝试 1 次）。"
        "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。\n"
        "最近错误：LLM HTTP 401: unauthorized"
    )
    assert message == expected
    assert len(calls) == 1  # definitive auth failure: fail fast, no identical retries, no fallback

    llm_errors = [
        e["data"] for e in events
        if e["event"] == "stage" and e["data"]["stage"] == "llm" and e["data"]["status"] == "error"
    ]
    assert len(llm_errors) == 1 and llm_errors[0]["attempt"] == 1
    assert set(llm_errors[0]) == {"stage", "status", "attempt", "duration_ms", "error"}
    assert llm_errors[0]["error"] == "LLM HTTP 401: unauthorized"
    assert not any(
        e["event"] == "stage" and e["data"]["stage"] in ("validate", "run", "fallback") for e in events
    )
    attempts = [e["data"] for e in events if e["event"] == "attempt"]
    assert attempts == [{
        "attempt_no": 1, "source": "llm", "ok": False,
        "error": "LLM call failed: LLM HTTP 401: unauthorized", "duration_ms": attempts[0]["duration_ms"],
    }]
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


def test_streaming_llm_transient_failures_retry_then_report_model_error_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_stream_llm(monkeypatch, [LLMError("LLM HTTP 500: provider down")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached fallback script may run after LLM attempts failed")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=events.append)

    message = str(excinfo.value)
    expected = (
        "模型调用失败，未生成模型：当前模型 demo-model 无法完成本次生成（已尝试 4 次）。"
        "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。\n"
        "最近错误：LLM HTTP 500: provider down"
    )
    assert message == expected
    assert len(calls) == 4  # 1 initial + 3 retries for a transient/non-definitive error, still no fallback

    llm_errors = [
        e["data"] for e in events
        if e["event"] == "stage" and e["data"]["stage"] == "llm" and e["data"]["status"] == "error"
    ]
    assert [e["attempt"] for e in llm_errors] == [1, 2, 3, 4]
    for error in llm_errors:
        assert set(error) == {"stage", "status", "attempt", "duration_ms", "error"}
        assert error["error"] == "LLM HTTP 500: provider down"
    assert not any(
        e["event"] == "stage" and e["data"]["stage"] in ("validate", "run", "fallback") for e in events
    )
    attempts = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts) == 4
    assert [a["attempt_no"] for a in attempts] == [1, 2, 3, 4]
    assert all(a["source"] == "llm" and a["ok"] is False for a in attempts)
    assert all(a["error"] == "LLM call failed: LLM HTTP 500: provider down" for a in attempts)
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 4 and all(row["source"] == "llm" and row["ok"] is False for row in rows)
    assert not (settings.files_dir / task["id"] / "final").exists()


def test_failing_on_event_callback_never_breaks_generation(settings):
    init_db(settings.db_path)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    def on_event(event):
        events.append(event)
        raise RuntimeError("listener exploded")

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=on_event)

    assert result["source"] == "fallback" and result["retries"] == 0
    stages = [(e["stage"], e["status"]) for e in _stage_events(events)]
    assert stages == [("understand", "start"), ("understand", "done"), ("fallback", "start"), ("fallback", "done")]
    assert events[-1]["event"] == "attempt"
    assert events[-1]["data"]["source"] == "fallback" and events[-1]["data"]["ok"] is True


def test_fallback_failure_emits_error_stage_and_attempt_then_raises(settings, monkeypatch):
    init_db(settings.db_path)
    task = create_task(settings.db_path, PROMPT)
    failed = CadRunResult(ok=False, error="worker crashed", duration_ms=7)
    monkeypatch.setattr(cad_generator, "run_cad_script", lambda *args, **kwargs: failed)
    events: list[dict] = []

    with pytest.raises(RuntimeError, match="fallback CAD script failed: worker crashed"):
        cad_generator.generate_cad(PROMPT, task["id"], settings, on_event=events.append)

    fallback = [d for d in _stage_events(events) if d["stage"] == "fallback"]
    assert [d["status"] for d in fallback] == ["start", "error"]
    assert set(fallback[1]) == {"stage", "status", "duration_ms", "triangles", "error"}
    assert fallback[1]["triangles"] is None and fallback[1]["error"] == "worker crashed"
    assert events[-1] == {
        "event": "attempt",
        "data": {"attempt_no": 1, "source": "fallback", "ok": False, "error": "worker crashed", "duration_ms": 7},
    }


# --------------------------------------------------------------------------- stream_chat_completion


def test_stream_chat_completion_parses_sse_deltas(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["accept"] = request.headers.get("accept")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        sse = "".join([
            ": keep-alive\n\n",
            'data: {"model":"demo-model","choices":[{"delta":{"role":"assistant","content":""}}]}\n\n',
            'data: {"model":"demo-model","choices":[{"delta":{"reasoning_content":"private thinking"}}]}\n\n',
            'data: {"model":"demo-model","choices":[{"delta":{"content":"from build123d "}}]}\n\n',
            'data: {"choices":[]}\n\n',
            'data: {"choices":[{"delta":{"content":"import *\\n"}}]}\n\n',
            'data: {"model":"demo-model","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            "data: [DONE]\n\n",
        ])
        return httpx.Response(
            200, headers={"content-type": "text/event-stream; charset=utf-8"}, content=sse.encode("utf-8")
        )

    _patch_transport(monkeypatch, handler)
    deltas: list[str] = []

    result = stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0, on_delta=deltas.append)

    assert seen["url"] == "https://llm.example.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["accept"] == "text/event-stream"
    assert seen["body"]["model"] == "cfg-model"
    assert seen["body"]["stream"] is True
    assert seen["body"]["messages"] == _MESSAGES
    assert deltas == ["from build123d ", "import *\n"]
    assert result.content == "from build123d import *\n"
    assert result.model == "demo-model"
    assert result.usage is None


def test_stream_chat_completion_handles_non_stream_json_response(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "model": "fallback-model",
                "usage": {"total_tokens": 9},
                "choices": [{"message": {"role": "assistant", "content": GOOD_SCRIPT}}],
            },
        )

    _patch_transport(monkeypatch, handler)
    deltas: list[str] = []

    result = stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0, on_delta=deltas.append)

    assert deltas == [GOOD_SCRIPT]
    assert result.content == GOOD_SCRIPT
    assert result.model == "fallback-model"
    assert result.usage is None


def test_stream_chat_completion_errors_are_safe_llm_errors(monkeypatch):
    with pytest.raises(LLMError, match="LLM is not configured"):
        stream_chat_completion(
            LLMConfig(mode="auto", base_url="", model="m", api_key="k", source="env"), _MESSAGES, timeout_s=5.0
        )

    def http_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="denied: " + "x" * 600)

    _patch_transport(monkeypatch, http_error)
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert message.startswith("LLM HTTP 401: denied: ")
    assert len(message) <= len("LLM HTTP 401: ") + 300
    assert "sk-test" not in message

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _patch_transport(monkeypatch, timeout)
    with pytest.raises(LLMError, match="LLM request timed out after 5s"):
        stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0)

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope", request=request)

    _patch_transport(monkeypatch, network)
    with pytest.raises(LLMError, match="LLM network error: ConnectError"):
        stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0)

    def only_reasoning(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"reasoning_content":"only thinking"}}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    _patch_transport(monkeypatch, only_reasoning)
    with pytest.raises(LLMError, match=r"LLM returned an unexpected response shape \(ValueError\)"):
        stream_chat_completion(_CFG, _MESSAGES, timeout_s=5.0)
