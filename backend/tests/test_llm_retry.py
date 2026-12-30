from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from app.cad import fallbacks
from app.cad.runner import CadRunResult, run_cad_script
from app.cad.static_check import check_script
from app.config import get_settings
from app.diagnostics import GenerationTrace, build_diagnostics, trace_path
from app.llm import cad_generator
from app.llm.client import ChatResult, LLMError
from app.storage import create_task, init_db, list_attempts, save_task_stage

GOOD_SCRIPT = fallbacks.FLANGE_SCRIPT
BAD_SCRIPT = "from build123d import *\n\nPARAMS = {'shape': 'broken'}\n\npart = 1 / 0\n"
PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
MATERIAL_KEYS = {
    "id", "name", "category", "standard", "density_g_cm3",
    "heat_treatment", "hardness", "surface_treatment", "source",
}


def _live_settings(tmp_path, monkeypatch, *, retries: int = 3):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_MODEL", "demo-model")
    monkeypatch.setenv("LLM_MAX_RETRIES", str(retries))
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


def _script_with_params(extra_lines: str) -> str:
    """GOOD_SCRIPT with extra literal entries injected into PARAMS (right after `shape`)."""
    marker = '    "shape": "square_flange",\n'
    assert marker in GOOD_SCRIPT
    return GOOD_SCRIPT.replace(marker, marker + extra_lines, 1)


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
    # ... and reminds the model to keep the material / assumptions keys accurate.
    assert "assumptions" in repair_message and "material" in repair_message
    assert "never silently invent" in repair_message
    rows = list_attempts(settings.db_path, task["id"])
    assert [row["ok"] for row in rows] == [False, True]
    # No material in prompt / selection -> default 45 steel, no assumptions in the cached script.
    assert result["material"]["id"] == "45" and result["material"]["source"] == "default"
    assert set(result["material"]) == MATERIAL_KEYS
    assert result["params"]["material"] == "45钢"
    assert result["assumptions"] == []
    assert result["metrics"]["mass_kg"] == pytest.approx(
        round(result["metrics"]["volume_mm3"] * 7.85 / 1e6, 3)
    )


def test_all_attempts_fail_raises_model_failure_without_cached_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [_fenced(BAD_SCRIPT)])
    task = create_task(settings.db_path, PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings)

    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-model 无法完成本次生成（已尝试 4 次）。")
    assert "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络" in message
    assert "\n最近错误：" in message and "ZeroDivisionError" in message
    assert len(calls) == 4  # 1 initial + 3 retries, all failed; never a cached fallback part
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 4 and all(row["source"] == "llm" and row["ok"] is False for row in rows)
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


def test_live_mode_without_config_fails_fast_with_model_error(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_MAX_RETRIES", "3")
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    calls = []

    def guarded(cfg, messages, **kwargs):
        calls.append(cfg)
        raise LLMError("LLM is not configured (base_url/model missing)")

    monkeypatch.setattr(cad_generator, "chat_completion", guarded)
    task = create_task(settings.db_path, PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings)

    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 未配置 无法完成本次生成（已尝试 1 次）。")
    assert "\n最近错误：LLM is not configured (base_url/model missing)" in message
    # definitive config error: fail fast after the first attempt, no fallback
    assert len(calls) == 1
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False
    assert "not configured" in rows[0]["error"]
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


def test_llm_auth_error_fails_fast_and_never_falls_back(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached fallback script may run after an LLM auth failure")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings)

    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-model 无法完成本次生成（已尝试 1 次）。")
    assert "\n最近错误：LLM HTTP 401: unauthorized" in message
    assert len(calls) == 1
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False
    assert rows[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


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


def test_default_token_budget_is_8192_and_reasoning_escalation_is_a_noop_at_ceiling(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    settings = _live_settings(tmp_path, monkeypatch)
    assert settings.llm_max_tokens == 8192
    reasoning_error = (
        "LLM returned an unexpected response shape (ValueError): empty content — only reasoning_content "
        "was returned (the reasoning likely consumed max_tokens; increase max_tokens or use a non-reasoning model)"
    )
    calls = _fake_llm(monkeypatch, [LLMError(reasoning_error), _fenced(GOOD_SCRIPT)])
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda script, task_id, tag, settings_arg, material=None: CadRunResult(
            ok=True, params={"shape": "square_flange", "material": "45钢"},
            metrics={"triangles": 42, "volume_mm3": 1000.0}, duration_ms=4,
        ),
    )
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "llm" and result["retries"] == 1
    # The default already sits at the reasoning-only escalation ceiling: no larger request is sent.
    assert [call["kwargs"]["max_tokens"] for call in calls] == [8192, 8192]


# --------------------------------------------------------------------------- truncated replies (finish_reason=length)

# Cut off inside `Box(` — the exact failure shape of a reply stopped at max_tokens.
TRUNCATED_REPLY = (
    "```python\nfrom build123d import *\n\nPARAMS = {\n"
    "    \"shape\": \"complete_v8_engine\",\n    \"material\": \"45钢\",\n"
    "    \"assumptions\": [\"未提供排量和工程图：按约4.0L级V8、90°夹角、112mm缸心距建立完整发动机总成。\"],\n}\n\n"
    "def build_part():\n    body = Pos(0, 0, 0) * Box(10, 10, 10"
)
TRUNCATED_REPLY_2 = TRUNCATED_REPLY.replace("10, 10, 10", "20, 20, 20")


def _fake_llm_results(monkeypatch, responses):
    """Fake chat_completion returning ChatResult/LLMError instances verbatim."""
    calls = []

    def fake_chat(cfg, messages, **kwargs):
        calls.append({"messages": [dict(m) for m in messages], "cfg": cfg, "kwargs": kwargs})
        item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(cad_generator, "chat_completion", fake_chat)
    return calls


def _trace_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_truncated_reply_escalates_token_budget_to_16384(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "8192")
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm_results(
        monkeypatch,
        [
            ChatResult(content=TRUNCATED_REPLY, model="demo-model", finish_reason="length"),
            ChatResult(content=TRUNCATED_REPLY_2, model="demo-model", finish_reason="length"),
            ChatResult(content=_fenced(GOOD_SCRIPT), model="demo-model", finish_reason="stop"),
        ],
    )
    task = create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)
    result = cad_generator.generate_cad(PROMPT, task["id"], settings, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 2
    # 8192 -> 16384 on the first length stop; the cap holds for the second cut-off.
    assert [call["kwargs"]["max_tokens"] for call in calls] == [8192, 16384, 16384]
    feedback = calls[1]["messages"][-1]["content"]
    assert "The reply looks truncated" in feedback and "The next attempt gets a larger output budget." in feedback
    events = _trace_events(trace_file)
    responses = [event for event in events if event["type"] == "llm_response"]
    assert [event.get("finish_reason") for event in responses] == ["length", "length", "stop"]
    budgets = [event for event in events if event["type"] == "token_budget"]
    assert [(b["from"], b["to"], b["attempt_no"], b["reason"]) for b in budgets] == [
        (8192, 16384, 2, "truncated_reply"),
    ]
    requests = [event for event in events if event["type"] == "llm_request"]
    assert [event["max_tokens"] for event in requests] == [8192, 16384, 16384]


def test_truncation_detected_from_eof_syntax_error_without_finish_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "3000")
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm_results(
        monkeypatch,
        [
            ChatResult(content=TRUNCATED_REPLY, model="demo-model"),
            ChatResult(content=_fenced(GOOD_SCRIPT), model="demo-model"),
        ],
    )
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "llm" and result["retries"] == 1
    # No finish_reason from the gateway: the EOF-style SyntaxError still bumps 3000 -> 8192.
    assert [call["kwargs"]["max_tokens"] for call in calls] == [3000, 8192]
    assert "was never closed" in calls[1]["messages"][-1]["content"]


def test_non_truncated_syntax_error_does_not_escalate_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "5000")
    settings = _live_settings(tmp_path, monkeypatch)
    bad = _fenced("from build123d import *\n\nPARAMS = {'shape': 'x'}\n\ndef build_part(:\n    return None\n")
    calls = _fake_llm_results(
        monkeypatch,
        [ChatResult(content=bad, model="demo-model", finish_reason="stop"), ChatResult(content=_fenced(GOOD_SCRIPT), model="demo-model", finish_reason="stop")],
    )
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "llm" and result["retries"] == 1
    assert [call["kwargs"]["max_tokens"] for call in calls] == [5000, 5000]


def test_truncation_helpers():
    assert cad_generator._looks_truncated_script_error("ScriptRejected: SyntaxError: '(' was never closed (line 258)", None) is True
    assert cad_generator._looks_truncated_script_error(
        "ScriptRejected: SyntaxError: expected an indented block after 'for' statement on line 231 (line 231)", None
    ) is True
    assert cad_generator._looks_truncated_script_error("ScriptRejected: SyntaxError: unterminated string literal (detected at line 52)", None) is True
    assert cad_generator._looks_truncated_script_error("ScriptRejected: SyntaxError: invalid syntax (line 7)", None) is False
    assert cad_generator._looks_truncated_script_error("Traceback ...\nAttributeError: 'Vector' object has no attribute 'Length'", "stop") is False
    assert cad_generator._looks_truncated_script_error(None, "length") is True
    assert cad_generator._escalate_token_budget_for_truncation(3000) == 8192
    assert cad_generator._escalate_token_budget_for_truncation(8192) == 16384
    assert cad_generator._escalate_token_budget_for_truncation(10000) == 16384
    assert cad_generator._escalate_token_budget_for_truncation(16384) == 16384


def test_fix_message_adds_truncation_guidance_for_syntax_errors():
    truncated = cad_generator._fix_message("SyntaxError: unterminated string literal (detected at line 48)", "PARAMS = {'a': 'x")
    assert "The reply looks truncated" in truncated
    assert "≤ 200 lines" in truncated and "huge PARAMS arrays" in truncated and "long comments" in truncated
    assert "fits within max tokens" in truncated
    unterminated = cad_generator._fix_message("unterminated triple-quoted string literal (detected at line 52)", "script")
    assert "The reply looks truncated" in unterminated and "max tokens" in unterminated
    runtime = cad_generator._fix_message("ZeroDivisionError: division by zero", "script")
    assert "truncated" not in runtime and "≤ 200 lines" not in runtime
    # Every retry feedback carries the build123d 0.15 API pitfalls seen in real failed runs
    # (Vector.Length / Vector.rotation_to are CadQuery-isms; extrude belongs to BuildPart).
    assert "`.length`" in runtime and "`.Length`" in runtime and "rotation_to()" in runtime
    assert "Plane(origin=mid, z_dir=d) * Cylinder(...)" in runtime
    assert "extrude(...)` inside BuildPart AFTER the BuildSketch block" in runtime
    assert "sk.sketch" in runtime


# --------------------------------------------------------------------------- drawing/DFM QA-gate feedback retry

_QA_FAILURE_LINE = "DFM-SEVERITY: HOLE_SPACING (HOLE_SPACING: Ø11 vs Ø3.4 center distance 6.26 mm, ligament -0.94 mm)"
_REVISED_SCRIPT = "# QA-fixed hole layout\n" + GOOD_SCRIPT


def _blocked_qa_run(task_id: str, *, error_text: str = _QA_FAILURE_LINE) -> CadRunResult:
    qa = {
        "publishable": False,
        "status": "failed",
        "errors": [error_text],
        "warnings": [],
        "checks": [],
        "summary": {"pass": 13, "warn": 0, "fail": 1},
        "dfm": {
            "items": [{
                "rule_id": "HOLE_SPACING", "severity": "error", "title": "Hole spacing",
                "message": "Ø11 vs Ø3.4 center distance 6.26 mm, ligament -0.94 mm",
                "suggestion": "increase hole spacing", "targets": ["holes"],
            }],
            "summary": {"error": 1, "warn": 0, "info": 0},
        },
        "gate": {"publishable": False, "blocked_reasons": ["DFM-SEVERITY: HOLE_SPACING"]},
    }
    return CadRunResult(
        ok=True,
        params={"shape": "gpu_shroud", "material": "45钢", "assumptions": ["未注明外形：按300×128×43.2mm假定。"]},
        metrics={"triangles": 9276, "volume_mm3": 500_000.0},
        stl_url=f"/files/{task_id}/final/part.stl",
        step_url=f"/files/{task_id}/final/part.step",
        mbd_url=f"/files/{task_id}/final/mbd.json",
        drawing_qa_url=f"/files/{task_id}/final/drawing_qa.json",
        drawing_dxf_url=None,
        drawing_svg_url=None,
        drawing_pdf_url=None,
        drawing_error=f"QA 门禁未通过：{error_text}",
        drawing_qa=qa,
        duration_ms=12,
    )


def _good_qa_run(task_id: str) -> CadRunResult:
    qa = {
        "publishable": True,
        "status": "passed",
        "errors": [],
        "warnings": [],
        "checks": [],
        "summary": {"pass": 14, "warn": 0, "fail": 0},
        "dfm": {"items": [], "summary": {"error": 0, "warn": 0, "info": 0}},
        "gate": {"publishable": True},
    }
    return CadRunResult(
        ok=True,
        params={"shape": "gpu_shroud", "material": "45钢", "assumptions": ["修正孔间距，满足韧带 ≥0.5mm。"]},
        metrics={"triangles": 9276, "volume_mm3": 500_000.0},
        stl_url=f"/files/{task_id}/final/part.stl",
        step_url=f"/files/{task_id}/final/part.step",
        mbd_url=f"/files/{task_id}/final/mbd.json",
        drawing_qa_url=f"/files/{task_id}/final/drawing_qa.json",
        drawing_dxf_url=f"/files/{task_id}/final/drawing.dxf",
        drawing_svg_url=f"/files/{task_id}/final/drawing.svg",
        drawing_pdf_url=f"/files/{task_id}/final/drawing.pdf",
        drawing_error=None,
        drawing_qa=qa,
        duration_ms=8,
    )


def test_qa_gate_blocked_helper_detection():
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa=None)) is False
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa={"publishable": True, "status": "warnings"})) is False
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa={"publishable": False, "status": "failed"})) is True
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa={"status": "failed"}, drawing_error="QA 门禁未通过：x")) is True
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa={"status": "failed"})) is False
    assert cad_generator._qa_gate_blocked(CadRunResult(ok=True, drawing_qa={"gate": {"publishable": False}})) is True


def test_qa_gate_error_and_fix_message_detail_and_truncation():
    long_errors = [f"DFM-SEVERITY: HOLE_SPACING error {i} " + "x" * 120 for i in range(30)]
    run = CadRunResult(
        ok=True,
        drawing_qa={"publishable": False, "status": "failed", "errors": long_errors},
        drawing_error="QA 门禁未通过",
    )
    error = cad_generator._qa_gate_error(run)
    assert error.startswith("CAD 已生成但工程图 QA 门禁未通过：")
    assert "HOLE_SPACING" in error and len(error) <= 800 and error.endswith("…")
    detail = cad_generator._qa_failure_details(run, limit=1800)
    assert len(detail) <= 1800 and "HOLE_SPACING" in detail
    message = cad_generator._qa_fix_message(detail, "def build_part():\n    return None\n")
    assert "The CAD script built a valid solid, but it failed the automatic drawing/DFM QA gate." in message
    assert "QA/DFM failures:\n" in message and "HOLE_SPACING" in message
    assert "ligaments must be positive and ≥0.5 mm" in message
    assert "keep ≥2×max diameter spacing where possible" in message
    assert "respect wall thickness, keep PARAMS/assumptions accurate, ≤200 lines." in message
    assert "Previous script:\n```python\ndef build_part():" in message
    failures_block = message.split("QA/DFM failures:\n", 1)[1].split("\n\nGuidance:", 1)[0]
    assert len(failures_block) <= 1800


def test_qa_gate_blocked_attempt_feeds_back_and_retries_to_success(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    prompt = "生成一个高端显卡外壳"
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT), _fenced(_REVISED_SCRIPT)])
    seen_tags: list[str] = []

    def fake_run(script, task_id, tag, settings_arg, material=None):
        seen_tags.append(tag)
        if tag == "a1":
            return _blocked_qa_run(task_id)
        return _good_qa_run(task_id)

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)

    result = cad_generator.generate_cad(prompt, task["id"], settings, trace=trace)
    trace.close()

    # attempt 1 built a solid but was QA-blocked -> retried with QA feedback; attempt 2 passed
    assert result["source"] == "llm" and result["model"] == "demo-model" and result["retries"] == 1
    assert seen_tags == ["a1", "a2"] and len(calls) == 2
    assert len(result["attempts"]) == 2
    first_attempt, second_attempt = result["attempts"]
    assert first_attempt["source"] == "llm" and first_attempt["ok"] is False
    assert first_attempt["error"].startswith("CAD 已生成但工程图 QA 门禁未通过：")
    assert "HOLE_SPACING" in first_attempt["error"] and "DFM-SEVERITY" in first_attempt["error"]
    assert len(first_attempt["error"]) <= 800
    assert second_attempt["source"] == "llm" and second_attempt["ok"] is True and second_attempt["error"] is None
    assert result["drawing_qa"]["publishable"] is True and result["drawing_qa"]["status"] == "passed"
    assert result["drawing_error"] is None
    assert result["drawing_svg_url"] == f"/files/{task['id']}/final/drawing.svg"
    assert result["drawing_dxf_url"] == f"/files/{task['id']}/final/drawing.dxf"
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"

    # second LLM call: original conversation + raw assistant reply + QA-fix user message
    assert len(calls) == 2
    second_messages = calls[1]["messages"]
    assert [m["role"] for m in second_messages] == ["system", "user", "assistant", "user"]
    assert second_messages[2]["content"] == _fenced(GOOD_SCRIPT)[:8000]
    qa_feedback = second_messages[3]["content"]
    assert "The CAD script built a valid solid, but it failed the automatic drawing/DFM QA gate." in qa_feedback
    assert "QA/DFM failures:" in qa_feedback and "HOLE_SPACING" in qa_feedback
    assert "Ø11 vs Ø3.4 center distance 6.26 mm, ligament -0.94 mm" in qa_feedback
    assert "ligaments must be positive and ≥0.5 mm" in qa_feedback
    assert "keep ≥2×max diameter spacing where possible" in qa_feedback
    assert "≤200 lines" in qa_feedback and "Previous script:" in qa_feedback
    assert "def build_part" in qa_feedback

    # DB attempts: blocked attempt recorded as failed with QA error + script; final attempt ok
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 2
    assert rows[0]["attempt_no"] == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False
    assert rows[0]["error"] == first_attempt["error"] and rows[0]["script"] is not None
    assert rows[1]["attempt_no"] == 2 and rows[1]["ok"] is True and rows[1]["error"] is None

    # trace: cad_run ok true for both; retry_feedback carries the QA feedback; run_done last
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_done" and "run_error" not in types
    cad_runs = [e for e in trace_events if e["type"] == "cad_run"]
    assert [(e["attempt_no"], e["tag"], e["ok"]) for e in cad_runs] == [(1, "a1", True), (2, "a2", True)]
    feedback_events = [e for e in trace_events if e["type"] == "retry_feedback"]
    assert len(feedback_events) == 1
    assert feedback_events[0]["attempt_no"] == 1 and feedback_events[0]["next_attempt"] == 2
    assert feedback_events[0]["history_len"] == 4
    assert feedback_events[0]["message"] == qa_feedback and feedback_events[0]["reason"] == "qa_gate_blocked"
    requests = [e for e in trace_events if e["type"] == "llm_request"]
    assert len(requests) == 2 and len(requests[1]["messages"]) == 4
    assert "HOLE_SPACING" in requests[1]["messages"][-1]["content"]

    # diagnostics keeps the failed QA attempt + final success
    save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None and diag["final"]["source"] == "llm" and len(diag["attempts"]) == 2
    assert diag["attempts"][0]["ok"] is False and "HOLE_SPACING" in diag["attempts"][0]["error"]
    assert diag["attempts"][1]["ok"] is True
    assert diag["diagnosis"]["likely_cause"] == "no_obvious_failure"


def test_all_llm_attempts_qa_blocked_returns_blocked_result_on_last_attempt(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=1)  # max_attempts = 2
    prompt = "生成一个高端显卡外壳"
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT), _fenced(_REVISED_SCRIPT)])
    tags: list[str] = []

    def fake_run(script, task_id, tag, settings_arg, material=None):
        tags.append(tag)
        return _blocked_qa_run(task_id)

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)

    result = cad_generator.generate_cad(prompt, task["id"], settings, trace=trace)
    trace.close()

    # last attempt blocked -> graceful blocked result (no raise), not a model failure
    assert result["source"] == "llm" and result["model"] == "demo-model" and result["retries"] == 1
    assert tags == ["a1", "a2"] and len(calls) == 2
    assert len(result["attempts"]) == 2
    first_attempt, second_attempt = result["attempts"]
    assert first_attempt["ok"] is False and first_attempt["error"].startswith("CAD 已生成但工程图 QA 门禁未通过：")
    assert "HOLE_SPACING" in first_attempt["error"] and len(first_attempt["error"]) <= 800
    assert second_attempt["ok"] is True and second_attempt["error"] is None  # CAD ran on last attempt
    # blocked QA card still shown to the user: part + mbd, no drawing URLs, drawing_error set
    qa = result["drawing_qa"]
    assert isinstance(qa, dict) and qa["publishable"] is False and qa["status"] == "failed"
    assert "HOLE_SPACING" in qa["errors"][0]
    assert result["drawing_error"] and "QA 门禁未通过" in result["drawing_error"]
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"
    assert result["drawing_svg_url"] is None and result["drawing_dxf_url"] is None and result["drawing_pdf_url"] is None
    assert result["stl_url"] == f"/files/{task['id']}/final/part.stl"
    assert result["input_image_url"] is None and result["input_image"] is None
    second_messages = calls[1]["messages"]
    assert [m["role"] for m in second_messages] == ["system", "user", "assistant", "user"]
    assert "The CAD script built a valid solid" in second_messages[-1]["content"]
    assert "HOLE_SPACING" in second_messages[-1]["content"]

    rows = list_attempts(settings.db_path, task["id"])
    assert [(r["attempt_no"], r["ok"]) for r in rows] == [(1, False), (2, True)]
    assert "HOLE_SPACING" in rows[0]["error"] and rows[0]["script"] is not None
    assert rows[1]["error"] is None and rows[1]["script"] is not None

    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_done" and "run_error" not in types
    cad_runs = [e for e in trace_events if e["type"] == "cad_run"]
    assert [(e["attempt_no"], e["tag"], e["ok"]) for e in cad_runs] == [(1, "a1", True), (2, "a2", True)]
    feedback_events = [e for e in trace_events if e["type"] == "retry_feedback"]
    assert len(feedback_events) == 1
    assert feedback_events[0]["attempt_no"] == 1 and feedback_events[0]["next_attempt"] == 2
    assert feedback_events[0]["message"] == second_messages[-1]["content"]
    assert feedback_events[0]["reason"] == "qa_gate_blocked"

    # no failure raised; diagnostics final shows the blocked QA gate
    save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None and diag["final"]["source"] == "llm"
    assert diag["final"]["drawing_qa"]["publishable"] is False
    assert len(diag["attempts"]) == 2
    assert diag["attempts"][0]["ok"] is False and "HOLE_SPACING" in diag["attempts"][0]["error"]
    assert diag["attempts"][1]["ok"] is True
    assert diag["diagnosis"]["likely_cause"] == "drawing_qa_failed"


def test_qa_retry_skipped_when_blocked_build_already_used_too_much_timeout(tmp_path, monkeypatch):
    # Real V8-engine run: the blocked build took 62-72 s of the 90 s desktop CAD timeout and
    # every QA-feedback retry then hit the timeout. Above 40% of the timeout the retry is
    # skipped and the blocked build is returned gracefully right away.
    settings = _live_settings(tmp_path, monkeypatch)
    prompt = "生成完整V8发动机"
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT), _fenced(_REVISED_SCRIPT)])

    def fake_run(script, task_id, tag, settings_arg, material=None):
        return replace(_blocked_qa_run(task_id), duration_ms=30000)  # 30 s > 40% of 60 s

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)
    result = cad_generator.generate_cad(prompt, task["id"], settings, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["model"] == "demo-model" and result["retries"] == 0
    assert len(calls) == 1  # no QA feedback retry was sent to the LLM
    assert result["drawing_qa"]["publishable"] is False
    assert "QA 门禁未通过" in result["drawing_error"]
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"
    assert result["drawing_svg_url"] is None and result["stl_url"] == f"/files/{task['id']}/final/part.stl"
    assert len(result["attempts"]) == 1 and result["attempts"][0]["ok"] is True

    events = _trace_events(trace_file)
    skipped = [e for e in events if e["type"] == "qa_retry_skipped"]
    assert len(skipped) == 1
    assert skipped[0]["attempt_no"] == 1 and skipped[0]["reason"] == "build_too_slow"
    assert skipped[0]["build_ms"] == 30000 and skipped[0]["cad_timeout_ms"] == 60000
    assert not [e for e in events if e["type"] == "retry_feedback"]
    assert events[-1]["type"] == "run_done" and not [e for e in events if e["type"] == "run_error"]


def test_best_blocked_build_is_returned_when_later_qa_retry_times_out(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_TIMEOUT_S", "300")  # 120 s threshold: the 30 s build may retry
    settings = _live_settings(tmp_path, monkeypatch)
    prompt = "生成完整V8发动机"
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT), _fenced(_REVISED_SCRIPT)])
    tags: list[str] = []

    def fake_run(script, task_id, tag, settings_arg, material=None):
        tags.append(tag)
        if tag == "a1":
            return replace(_blocked_qa_run(task_id), duration_ms=30000)
        return CadRunResult(
            ok=False,
            error="TimeoutError: script exceeded the 300.0s execution limit",
            duration_ms=300000,
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)
    result = cad_generator.generate_cad(prompt, task["id"], settings, trace=trace)
    trace.close()

    # All QA-feedback retries failed harder (timeout) -> the earlier build is returned as the
    # graceful QA-blocked result instead of raising "模型调用失败，未生成模型".
    assert tags == ["a1", "a2", "a3", "a4"] and len(calls) == 4
    assert result["source"] == "llm" and result["model"] == "demo-model" and result["retries"] == 3
    assert result["script"] and "from build123d import *" in result["script"]
    assert result["params"]["shape"] == "square_flange" or result["params"]["shape"] == "gpu_shroud"
    assert result["drawing_qa"]["publishable"] is False and "QA 门禁未通过" in result["drawing_error"]
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"
    assert result["drawing_svg_url"] is None and result["drawing_dxf_url"] is None
    assert result["stl_url"] == f"/files/{task['id']}/final/part.stl"
    attempts = result["attempts"]
    assert len(attempts) == 4
    assert attempts[0]["ok"] is True and attempts[0]["error"] is None
    assert all(a["ok"] is False and "TimeoutError" in a["error"] for a in attempts[1:])

    events = _trace_events(trace_file)
    assert events[-1]["type"] == "run_done" and not [e for e in events if e["type"] == "run_error"]
    cad_runs = [(e["attempt_no"], e["tag"], e["ok"]) for e in events if e["type"] == "cad_run"]
    assert cad_runs == [(1, "a1", True), (2, "a2", False), (3, "a3", False), (4, "a4", False)]
    assert not [e for e in events if e["type"] == "qa_retry_skipped"]


def test_qa_retry_affordability_threshold():
    from types import SimpleNamespace

    settings = SimpleNamespace(cad_timeout_s=60.0)
    assert cad_generator._qa_retry_affordable(CadRunResult(ok=True, duration_ms=23999), settings) is True
    assert cad_generator._qa_retry_affordable(CadRunResult(ok=True, duration_ms=24000), settings) is False
    assert cad_generator._qa_retry_affordable(CadRunResult(ok=True, duration_ms=None), settings) is True
    # Small timeouts never drop the threshold below 15 s.
    tiny = SimpleNamespace(cad_timeout_s=5.0)
    assert cad_generator._qa_retry_affordable(CadRunResult(ok=True, duration_ms=14999), tiny) is True
    assert cad_generator._qa_retry_affordable(CadRunResult(ok=True, duration_ms=15000), tiny) is False


# --------------------------------------------------------------------------- materials & assumptions


def test_generate_cad_passes_material_to_llm_and_publishes_material_drawing(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT)])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, material="6061")

    # 1) the LLM user message carries the resolved material + instruction to honour it
    user_message = calls[0]["messages"][1]["content"]
    assert PROMPT in user_message
    assert "Material: 6061-T6 铝合金" in user_message
    assert "GB/T 3191-2019" in user_message
    assert "density 2.7 g/cm³" in user_message
    assert "Use this material regardless of the prompt" in user_message
    assert '"material": "6061-T6 铝合金"' in user_message

    # 2) response material block + params + mass from the material density
    assert set(result["material"]) == MATERIAL_KEYS
    assert result["material"]["id"] == "6061"
    assert result["material"]["name"] == "6061-T6 铝合金"
    assert result["material"]["source"] == "selected"
    assert result["material"]["density_g_cm3"] == pytest.approx(2.70)
    assert result["params"]["material"] == "6061-T6 铝合金"
    assert result["assumptions"] == []  # cached script has no assumptions key; no fallback -> clean list
    assert "volume_mm3" in result["metrics"] and "triangles" in result["metrics"]
    assert result["metrics"]["mass_kg"] == pytest.approx(round(result["metrics"]["volume_mm3"] * 2.70 / 1e6, 3))
    assert result["metrics"]["mass_kg"] != pytest.approx(round(result["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))

    # 3) the material reached the worker (material.json) and the published drawing title block
    import ezdxf

    final_dir = settings.files_dir / task["id"] / "final"
    doc = ezdxf.readfile(final_dir / "drawing.dxf")
    texts = "\n".join(e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT")
    assert "6061-T6 铝合金" in texts and "GB/T 3191-2019" in texts and "阳极氧化" in texts
    # Phase 2b: PDF + MBD model + compact QA travel with the generate response and final dir
    assert result["drawing_pdf_url"] == f"/files/{task['id']}/final/drawing.pdf"
    assert result["drawing_qa_url"] == f"/files/{task['id']}/final/drawing_qa.json"
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"
    assert (final_dir / "drawing.pdf").read_bytes().startswith(b"%PDF")
    qa = result["drawing_qa"]
    assert qa["status"] == "passed" and qa["publishable"] is True and qa["errors"] == []
    assert qa["drawing_number"].startswith("VP-SQUARE_FLANGE-") and qa["summary"]["fail"] == 0
    import json as _json

    mbd_doc = _json.loads((final_dir / "mbd.json").read_text(encoding="utf-8"))
    assert mbd_doc["material"]["id"] == "6061"
    assert qa["geometry_sha256"] == mbd_doc["traceability"]["geometry_sha256"]
    assert (final_dir / "material.json").is_file() is False  # material.json stays in the attempt dir
    assert (settings.files_dir / task["id"] / "a1" / "material.json").is_file()
    import json

    saved = json.loads((settings.files_dir / task["id"] / "a1" / "material.json").read_text(encoding="utf-8"))
    assert saved["id"] == "6061" and saved["source"] == "selected"


def test_generate_cad_detects_material_and_sanitises_assumptions(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    raw_items = [
        "  未注明外形与厚度：取 120×120×12mm  ",
        "",
        "   ",
        123,
        None,
        {"nested": True},
        "四角4个M8：按通孔Ø8.4建模，未注螺纹公差按6H。",
        "长" * 400,
    ] + [f"假设条目{i}" for i in range(10)]
    script = _script_with_params(f'    "assumptions": {raw_items!r},\n')
    check_script(script)
    _fake_llm(monkeypatch, [_fenced(script)])
    prompt = "方形法兰盘，中心孔30mm，四角4个M8安装孔，材料 304 不锈钢"
    task = create_task(settings.db_path, prompt)

    result = cad_generator.generate_cad(prompt, task["id"], settings)

    assert result["source"] == "llm"
    # prompt-detected material wins over the default because the UI did not choose one
    assert result["material"]["id"] == "304" and result["material"]["source"] == "detected"
    assert result["material"]["name"] == "304 不锈钢"
    assert result["params"]["material"] == "304 不锈钢"
    assumptions = result["assumptions"]
    assert len(assumptions) == 12  # capped at 12 items
    assert assumptions[0] == "未注明外形与厚度：取 120×120×12mm"  # trimmed
    assert assumptions[1] == "四角4个M8：按通孔Ø8.4建模，未注螺纹公差按6H。"
    assert all(isinstance(item, str) and item.strip() for item in assumptions)
    assert all(len(item) <= 300 for item in assumptions)
    assert "长" * 300 in assumptions  # 300 char cap
    assert result["metrics"]["mass_kg"] == pytest.approx(round(result["metrics"]["volume_mm3"] * 7.93 / 1e6, 3))
    # material + assumptions are kept in params; the drawing picks up the detected material
    assert result["params"]["assumptions"] == raw_items
    import ezdxf

    doc = ezdxf.readfile(settings.files_dir / task["id"] / "final" / "drawing.dxf")
    texts = "\n".join(e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT")
    assert "304 不锈钢" in texts and "固溶处理（供货状态）" in texts and "本色（酸洗钝化）" in texts


@pytest.mark.parametrize("literal", ["'not-a-list'", "{'a': 1}", "None", "[1, 2, 3]", '["", "   "]'])
def test_generate_cad_ignores_invalid_assumptions(tmp_path, monkeypatch, literal):
    settings = _live_settings(tmp_path, monkeypatch)
    script = _script_with_params(f'    "assumptions": {literal},\n')
    check_script(script)
    _fake_llm(monkeypatch, [_fenced(script)])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings)

    assert result["source"] == "llm"
    assert result["assumptions"] == []


def test_generate_cad_llm_success_surfaces_assumptions_and_mass(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT)])
    seen: list[dict] = []

    def fake_run(script, task_id, tag, settings, material=None):
        seen.append({"tag": tag, "material": material})
        return CadRunResult(
            ok=True,
            params={"shape": "large_flange", "assumptions": ["未给出外形：取420×420×25mm", "40个M8按Ø376分度圆均布"]},
            metrics={"triangles": 900, "volume_mm3": 2_000_000.0},
            stl_url="/files/x/final/part.stl", step_url="/files/x/final/part.step",
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, material="316L")

    assert [entry["tag"] for entry in seen] == ["a1"]
    assert seen[0]["material"]["id"] == "316l" and seen[0]["material"]["source"] == "selected"
    assert result["source"] == "llm"
    # assumptions from PARAMS are cleaned and surfaced; derived material/metrics fields are present
    assert result["assumptions"] == ["未给出外形：取420×420×25mm", "40个M8按Ø376分度圆均布"]
    assert result["material"]["id"] == "316l"
    assert result["params"]["material"] == "316L 不锈钢"  # added because the script did not set it
    assert result["metrics"]["mass_kg"] == pytest.approx(round(2_000_000.0 * 7.98 / 1e6, 3))
    # mocked legacy run without MBD/QA artifacts: additive fields default to None (no synthetic pass)
    assert result["drawing_pdf_url"] is None and result["drawing_qa_url"] is None and result["mbd_url"] is None
    assert result["drawing_qa"] is None


def test_generate_cad_forwards_material_to_failed_attempts_and_reports_model_failure(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT), LLMError("LLM down"), LLMError("LLM down"), LLMError("LLM down")])
    seen: list[dict] = []

    def fake_run(script, task_id, tag, settings, material=None):
        seen.append({"tag": tag, "material": material})
        return CadRunResult(
            ok=False, error="ZeroDivisionError: fake failure", duration_ms=3,
            params={"shape": "large_flange"}, metrics={"volume_mm3": 2_000_000.0},
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        cad_generator.generate_cad(PROMPT, task["id"], settings, material="316L")

    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-model 无法完成本次生成（已尝试 4 次）。")
    assert "\n最近错误：LLM down" in message
    # only the first attempt produced a script (worker failed); the rest were transport errors; never "fb"
    assert [entry["tag"] for entry in seen] == ["a1"]
    assert all(entry["material"]["id"] == "316l" and entry["material"]["source"] == "selected" for entry in seen)
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 4 and all(row["source"] == "llm" and row["ok"] is False for row in rows)
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


def test_generate_cad_forwards_detected_material_to_cache_fallback_run(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    cached = replace(settings, llm_mode="cache")
    calls = _fake_llm(monkeypatch, [])
    seen: list[dict] = []

    def fake_run(script, task_id, tag, settings, material=None):
        seen.append({"tag": tag, "material": material})
        return CadRunResult(ok=True, params={"shape": "heat_sink"}, metrics={"triangles": 42, "volume_mm3": 144_000.0})

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    prompt = "铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm"
    task = create_task(cached.db_path, prompt)

    result = cad_generator.generate_cad(prompt, task["id"], cached)

    # LLM not attempted (cache mode): the keyword-matched heat-sink fallback runs with the detected material
    assert calls == []
    assert [entry["tag"] for entry in seen] == ["fb"]
    assert seen[0]["material"]["id"] == "6061" and seen[0]["material"]["source"] == "detected"
    assert result["source"] == "fallback"
    assert result["material"]["id"] == "6061" and result["material"]["source"] == "detected"
    assert result["params"]["material"] == "6061-T6 铝合金"
    assert result["assumptions"] == []
    assert result["metrics"]["mass_kg"] == pytest.approx(round(144_000.0 * 2.70 / 1e6, 3))


def test_generate_cad_existing_params_material_is_not_overwritten(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)

    def fake_run(script, task_id, tag, settings, material=None):
        return CadRunResult(
            ok=True, params={"shape": "square_flange", "material": "45钢"},
            metrics={"triangles": 10, "volume_mm3": None},
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    _fake_llm(monkeypatch, [_fenced(GOOD_SCRIPT)])
    task = create_task(settings.db_path, PROMPT)

    result = cad_generator.generate_cad(PROMPT, task["id"], settings, material="45")
    assert result["params"]["material"] == "45钢"
    assert result["metrics"]["mass_kg"] is None  # volume missing -> mass is None, key still present


def test_material_prompt_line_omits_na_hardness():
    from app.materials import resolve_material

    q235_line = cad_generator._material_prompt_line(resolve_material("q235", ""))
    assert "Material: Q235B" in q235_line and "不热处理" in q235_line
    assert "hardness" not in q235_line  # hardness "—" is not advertised
    steel_line = cad_generator._material_prompt_line(resolve_material("45", ""))
    assert "hardness HBW 217-255" in steel_line


def test_clean_assumptions_rules():
    clean = cad_generator._clean_assumptions
    assert clean(None) == []
    assert clean("text") == []
    assert clean({"a": "b"}) == []
    assert clean(["  a  b ", "", "   ", 1, None, ["x"], "c"]) == ["a b", "c"]
    assert clean([f"item{i}" for i in range(20)]) == [f"item{i}" for i in range(12)]
    long_item = clean(["x" * 450])[0]
    assert len(long_item) == 300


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
    # Hardened material + honest-assumption rules (fix for silently hallucinated geometry).
    for needle in (
        "MATERIAL", "ASSUMPTIONS", "PARAMS[\"assumptions\"]", "NEVER silently invent",
        "Honour EVERY explicit number", "壁厚", "Ø300 bore", "420 mm", "四角40个M8安装孔",
        "pitch circle", "M8", "6.8", "assumptions",
    ):
        assert needle in prompt, needle
    assert "assumptions" in cad_generator._fix_message("boom", "script")
    # build123d 0.15 pitfalls seen in real failed runs (V8 engine log): Vector has `.length`
    # (no `.Length` / `rotation_to()`), extrude belongs to BuildPart, BuildSketch exposes `.sketch`.
    for needle in (
        "Plane(origin=mid, z_dir=d) * Cylinder(r, d.length", "`.length`", "`.Length`", "rotation_to()",
        ".sketch", "outside the BuildSketch block",
    ):
        assert needle in prompt, needle
    # 9000 chars: the earlier budget was 8000 before the 0.15 API pitfall notes (~600 chars) were added.
    assert len(prompt) < 9000
    blocks = re.findall(r"```python\n(.*?)```", prompt, re.S)
    assert len(blocks) == 3  # flange + flanged bushing + ambiguous large-flange example
    for block in blocks:
        check_script(block)
    # Every example records material + assumptions in PARAMS.
    for block in blocks:
        assert '"material"' in block and '"assumptions"' in block


def test_system_prompt_examples_run_in_worker(settings):
    blocks = re.findall(r"```python\n(.*?)```", cad_generator.SYSTEM_PROMPT, re.S)
    shapes = []
    results = []
    for index, block in enumerate(blocks, start=1):
        result = run_cad_script(block, f"tsk_prompt_ex{index}", "fb", replace(settings, cad_timeout_s=60))
        assert result.ok, result.error
        assert result.drawing_error is None and result.drawing_svg_url
        assert result.drawing_pdf_url == f"/files/tsk_prompt_ex{index}/final/drawing.pdf"
        assert result.drawing_qa_url == f"/files/tsk_prompt_ex{index}/final/drawing_qa.json"
        assert result.mbd_url == f"/files/tsk_prompt_ex{index}/final/mbd.json"
        assert result.drawing_qa is not None and result.drawing_qa["gate"]["publishable"] is True
        assert result.drawing_qa["status"] in ("passed", "warnings") and result.drawing_qa["errors"] == []
        shapes.append(result.params["shape"])
        results.append(result)
    assert shapes == ["square_flange", "flanged_bushing", "large_flange"]
    # The ambiguous-request example documents its assumptions in PARAMS (surfaced by the UI).
    third = results[2]
    assert third.params["center_bore_d_mm"] == 300.0
    assert third.params["mount_hole_count"] == 40
    assert third.params["size_mm"] == 420.0
    assumptions = third.params["assumptions"]
    assert isinstance(assumptions, list) and len(assumptions) == 2
    assert all(isinstance(item, str) and item.strip() for item in assumptions)
    assert any("420" in item for item in assumptions)
    assert any("40" in item and "M8" in item for item in assumptions)
    # First two examples also carry PARAMS["assumptions"].
    assert results[0].params["assumptions"] and results[1].params["assumptions"]

def test_qa_gate_retryable_only_for_geometry_dfm_failures():
    # Annotation/template failures are fixed by the drawing engine, not by regenerating geometry;
    # only DFM/geometric failures should consume LLM retries.
    annotation_blocked = CadRunResult(
        ok=True,
        drawing_qa={"publishable": False, "status": "failed", "errors": ["THICKNESS-DIM: 缺少板厚尺寸（模型板厚 3 mm）"]},
        drawing_error="QA 门禁未通过，已阻止发布：THICKNESS-DIM",
    )
    assert cad_generator._qa_gate_blocked(annotation_blocked) is True
    assert cad_generator._qa_gate_retryable(annotation_blocked) is False

    dfm_blocked = CadRunResult(
        ok=True,
        drawing_qa={"publishable": False, "status": "failed", "errors": ["DFM-SEVERITY: HOLE_EDGE_DISTANCE (G-HOLE-01)"]},
        drawing_error="QA 门禁未通过，已阻止发布：DFM-SEVERITY",
    )
    assert cad_generator._qa_gate_retryable(dfm_blocked) is True

    clean = CadRunResult(ok=True, drawing_qa={"publishable": True, "status": "passed", "errors": []})
    assert cad_generator._qa_gate_retryable(clean) is False
