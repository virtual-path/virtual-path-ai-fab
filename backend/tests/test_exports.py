"""Backend export-to-folder API tests (POST /api/export, POST /api/export/file).

A single real cache-mode flange task is generated/procedured/simulated once per module
(module-scoped TestClient + tmp data dir); validation/error cases use fresh `client`
fixtures so every assertion stays isolated from the shared exports folder.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from app import storage
from app.config import get_settings

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
SECRET = "sk-test-EXPORT-SECRET-9876"
FINAL_ARTIFACTS = ["drawing.dxf", "drawing.svg", "drawing.pdf", "drawing_qa.json", "mbd.json"]
TASK_ARTIFACTS = [
    "drawing.dxf",
    "drawing.svg",
    "drawing.pdf",
    "drawing_qa.json",
    "mbd.json",
    "report.html",
    "report.json",
    "ai_log.json",
    "ai_log.md",
    "ai_log.zip",
]
DRAWING_MISSING = "该任务没有可导出的工程图（尚未生成或 QA 门禁未通过）"


# --------------------------------------------------------------------------- fixtures / helpers


@pytest.fixture(scope="module")
def export_env(tmp_path_factory):
    """One real pipeline run (generate + process + simulate) in an isolated data dir."""
    tmp = tmp_path_factory.mktemp("exports-api")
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
        with TestClient(app) as client:
            # Store a secret API key (cache mode keeps the deterministic fallback) so the AI log
            # exports can be checked for redaction.
            settings_response = client.put(
                "/api/settings/llm",
                json={
                    "mode": "cache",
                    "base_url": "https://api.example.com/v1",
                    "api_key": SECRET,
                    "model": "demo-model",
                },
            )
            assert settings_response.status_code == 200, settings_response.text

            gen_response = client.post("/api/generate", json={"prompt": PROMPT, "material": "45"})
            assert gen_response.status_code == 200, gen_response.text
            gen = gen_response.json()
            task_id = gen["task_id"]

            plan_response = client.post("/api/process", json={"params": gen["params"], "task_id": task_id})
            assert plan_response.status_code == 200, plan_response.text
            plan = plan_response.json()

            sim_response = client.post(
                "/api/simulate",
                json={"steps": plan["steps"], "workpieces": 10, "task_id": task_id, "seed": 42},
            )
            assert sim_response.status_code == 200, sim_response.text

            yield {
                "client": client,
                "tmp": tmp,
                "data_dir": data_dir,
                "exports_root": (data_dir / "exports").resolve(),
                "task_dir": (data_dir / "exports" / task_id).resolve(),
                "task_id": task_id,
                "gen": gen,
                "final_dir": data_dir / "files" / task_id / "final",
            }
    finally:
        mp.undo()


def _snapshot_outside_exports(data_dir: Path) -> dict[str, tuple[int, str]]:
    """Content hash of every data-dir file except ``exports/**`` and the live SQLite files."""
    root = data_dir.resolve()
    exports_dir = (root / "exports").resolve()
    snapshot: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        resolved = path.resolve()
        if resolved == exports_dir or exports_dir in resolved.parents:
            continue
        if resolved.name.startswith("aifab.sqlite3"):
            continue
        snapshot[resolved.relative_to(root).as_posix()] = (
            resolved.stat().st_size,
            hashlib.sha256(resolved.read_bytes()).hexdigest(),
        )
    return snapshot


def _assert_export_body(
    body: dict,
    *,
    artifact: str,
    filename: str,
    folder: Path,
    data: bytes,
) -> Path:
    target = folder / filename
    assert body == {
        "ok": True,
        "artifact": artifact,
        "filename": filename,
        "path": str(target),
        "folder": str(folder),
        "size": len(data),
    }
    assert Path(body["path"]).is_absolute() and Path(body["folder"]).is_absolute()
    assert target.is_file()
    assert target.read_bytes() == data
    return target


# --------------------------------------------------------------------------- 1. final artifacts (verbatim copy)


def test_export_final_artifacts_copy_bytes_and_overwrite(export_env):
    client = export_env["client"]
    task_id = export_env["task_id"]
    data_dir = export_env["data_dir"]
    final_dir = export_env["final_dir"]
    task_dir = export_env["task_dir"]

    before = _snapshot_outside_exports(data_dir)

    for artifact in FINAL_ARTIFACTS:
        source = final_dir / artifact
        assert source.is_file() and source.stat().st_size > 0, artifact
        source_bytes = source.read_bytes()

        # Second call overwrites the same deterministic file with identical bytes.
        for _ in range(2):
            response = client.post("/api/export", json={"task_id": task_id, "artifact": artifact})
            assert response.status_code == 200, (artifact, response.text)
            _assert_export_body(
                response.json(),
                artifact=artifact,
                filename=artifact,
                folder=task_dir,
                data=source_bytes,
            )

        exported = task_dir / artifact
        assert exported.read_bytes() == source_bytes
        # The source in files/<task_id>/final is untouched and the export lives under exports/.
        assert source.read_bytes() == source_bytes
        assert data_dir.resolve() / "exports" in exported.resolve().parents

    # Exactly the exported artifacts (no temp files, nothing extra) sit in the task folder.
    assert sorted(path.name for path in task_dir.iterdir()) == sorted(FINAL_ARTIFACTS)
    # Nothing outside <data>/exports was created or modified.
    assert _snapshot_outside_exports(data_dir) == before


# --------------------------------------------------------------------------- 2. report artifacts


def test_export_report_json_and_html(export_env):
    client = export_env["client"]
    task_id = export_env["task_id"]
    task_dir = export_env["task_dir"]

    # ---- report.json
    json_response = client.post("/api/export", json={"task_id": task_id, "artifact": "report.json"})
    assert json_response.status_code == 200, json_response.text
    json_body = json_response.json()
    raw_json = (task_dir / "report.json").read_bytes()
    json_path = _assert_export_body(
        json_body,
        artifact="report.json",
        filename="report.json",
        folder=task_dir,
        data=raw_json,
    )
    json_text = raw_json.decode("utf-8")
    assert "可行" in json_text  # UTF-8 with ensure_ascii=False
    assert '\n  "task_id"' in json_text  # pretty-printed
    assert SECRET not in json_text
    report = json.loads(json_text)
    assert report["task_id"] == task_id
    assert report["prompt"] == PROMPT
    assert report["verdict"] in ("FEASIBLE", "CONDITIONAL")
    assert report["verdict_label"] in ("可行", "有条件可行")
    assert report["part"]["params"]["center_bore_d_mm"] == 30.0
    assert report["part"]["material"]["id"] == "45" and report["part"]["material"]["name"] == "45钢"
    assert report["generation"]["source"] == "fallback"
    assert report["simulation"]["meta"]["source"] == "local-fallback"
    assert report["simulation"]["trace_event_count"] > 50
    assert report["findings"] and report["suggestions"]

    # ---- report.html
    html_response = client.post("/api/export", json={"task_id": task_id, "artifact": "report.html"})
    assert html_response.status_code == 200, html_response.text
    html_body = html_response.json()
    raw_html = (task_dir / "report.html").read_bytes()
    html_path = _assert_export_body(
        html_body,
        artifact="report.html",
        filename="report.html",
        folder=task_dir,
        data=raw_html,
    )
    html_text = raw_html.decode("utf-8")
    for needle in (
        "<!doctype html>",
        "可行性报告",
        task_id,
        report["verdict"],
        report["verdict_label"],
        "45钢",
        f"/files/{task_id}/final/drawing.dxf",
        f"/files/{task_id}/final/drawing_qa.json",
        "工程图 QA 通过",
    ):
        assert needle in html_text, needle
    assert SECRET not in html_text

    # ---- deterministic overwrite of both report files (ignore generated_at: two requests may
    # legitimately land in different wall-clock seconds, so compare everything else)
    def _content_without_timestamp(artifact: str, raw: bytes) -> bytes:
        if artifact == "report.json":
            data = json.loads(raw.decode("utf-8"))
            data.pop("generated_at", None)
            return json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        text = raw.decode("utf-8")
        normalized = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\+\d{2}:\d{2}|Z)?", "<ts>", text)
        return normalized.encode("utf-8")

    for artifact, expected_path, expected_bytes in (
        ("report.json", json_path, raw_json),
        ("report.html", html_path, raw_html),
    ):
        again = client.post("/api/export", json={"task_id": task_id, "artifact": artifact})
        assert again.status_code == 200, (artifact, again.text)
        assert again.json()["path"] == str(expected_path)
        rewritten = expected_path.read_bytes()
        assert rewritten
        assert _content_without_timestamp(artifact, rewritten) == _content_without_timestamp(artifact, expected_bytes)


def test_export_report_incomplete_task_returns_409(client):
    settings = get_settings()

    # Task created only via /api/simulate: simulate payload, but no generate payload.
    plan = client.post("/api/process", json={"params": {"center_bore_d_mm": 20.0}}).json()
    sim_response = client.post(
        "/api/simulate",
        json={"steps": plan["steps"], "workpieces": 4, "seed": 42},
    )
    assert sim_response.status_code == 200, sim_response.text
    sim_task = sim_response.json()["task_id"]
    for artifact in ("report.json", "report.html"):
        response = client.post("/api/export", json={"task_id": sim_task, "artifact": artifact})
        assert response.status_code == 409, (artifact, response.text)
        assert response.json() == {
            "detail": "task has no CAD generation result yet (call /api/generate first)"
        }

    # Task with a stored generate payload but no simulation yet (also no final drawing files).
    gen_only = storage.create_task(settings.db_path, PROMPT)
    storage.save_task_stage(
        settings.db_path,
        gen_only["id"],
        "generate",
        {"source": "fallback", "retries": 0, "params": {}, "metrics": {}},
        "generated",
    )
    for artifact in ("report.json", "report.html"):
        response = client.post("/api/export", json={"task_id": gen_only["id"], "artifact": artifact})
        assert response.status_code == 409, (artifact, response.text)
        assert response.json() == {"detail": "task has no simulation result yet (call /api/simulate first)"}

    # Failed exports wrote no per-task folder.
    exports_root = (settings.data_dir / "exports").resolve()
    assert not (exports_root / sim_task).exists()
    assert not (exports_root / gen_only["id"]).exists()


# --------------------------------------------------------------------------- 3. AI log exports


def test_export_ai_log_json_markdown_and_zip(export_env):
    client = export_env["client"]
    task_id = export_env["task_id"]
    task_dir = export_env["task_dir"]

    exported: dict[str, bytes] = {}
    for artifact in ("ai_log.json", "ai_log.md", "ai_log.zip"):
        response = client.post("/api/export", json={"task_id": task_id, "artifact": artifact})
        assert response.status_code == 200, (artifact, response.text)
        target = task_dir / artifact
        body = response.json()
        assert body["ok"] is True and body["artifact"] == artifact and body["filename"] == artifact
        assert body["folder"] == str(task_dir) and body["path"] == str(target)
        assert target.is_file() and body["size"] == target.stat().st_size > 0
        exported[artifact] = target.read_bytes()

    # ---- ai_log.json: pretty UTF-8, redacted, schema aifab.ai_log.v1
    json_text = exported["ai_log.json"].decode("utf-8")
    assert SECRET not in json_text and "sk-test" not in json_text
    assert "data:image" not in json_text  # never raw base64 payloads
    assert '\n  "schema"' in json_text
    diag = json.loads(json_text)
    assert diag["schema"] == "aifab.ai_log.v1"
    assert diag["task"]["id"] == task_id
    assert diag["task"]["prompt"] == PROMPT
    assert diag["task"]["has_generate"] is True
    assert diag["task"]["has_process"] is True
    assert diag["task"]["has_simulate"] is True
    assert diag["llm"]["has_api_key"] is True and "api_key" not in diag["llm"]
    assert diag["llm"]["api_key_hint"] == "****9876"
    assert diag["trace_available"] is True
    event_types = [event["type"] for event in diag["events"]]
    assert event_types[0] == "run_start" and "run_done" in event_types
    assert diag["final"]["source"] == "fallback"
    assert diag["attempts"] and diag["attempts"][0]["source"] == "fallback"
    assert diag["diagnosis"]["likely_cause"] == "no_obvious_failure"

    # ---- ai_log.md: readable Chinese Markdown built from the same redacted document
    markdown_text = exported["ai_log.md"].decode("utf-8")
    assert SECRET not in markdown_text and "sk-test" not in markdown_text
    for needle in (
        "# Virtual Path AI-Fab · AI 生成日志",
        "AI 生成日志",
        task_id,
        PROMPT,
        "## 概要",
        "## 尝试详情",
        "source=fallback",
        "****9876",
    ):
        assert needle in markdown_text, needle

    # ---- ai_log.zip: valid diagnostic bundle, every entry scrubbed of the secret
    archive = zipfile.ZipFile(io.BytesIO(exported["ai_log.zip"]))
    names = set(archive.namelist())
    for expected in (
        "README.txt",
        "meta.json",
        "diagnostics.json",
        "report.md",
        "events.jsonl",
        "attempts/attempt-01/script.py",
        "final/drawing_qa.json",
        "final/mbd.json",
    ):
        assert expected in names, expected
    bundled_diag = json.loads(archive.read("diagnostics.json").decode("utf-8"))
    assert bundled_diag["schema"] == "aifab.ai_log.v1" and bundled_diag["task"]["id"] == task_id
    events = [json.loads(line) for line in archive.read("events.jsonl").decode("utf-8").splitlines() if line.strip()]
    assert [event["seq"] for event in events] == [event["seq"] for event in diag["events"]]
    assert "AI 生成日志" in archive.read("report.md").decode("utf-8")
    for name in names:
        data = archive.read(name)
        assert SECRET.encode("utf-8") not in data, name
        assert b"sk-test" not in data, name


# --------------------------------------------------------------------------- 4. all-tasks AI log bundle


def test_export_all_ai_logs_zip(export_env):
    client = export_env["client"]
    task_id = export_env["task_id"]
    exports_root = export_env["exports_root"]

    before_date = datetime.now().strftime("%Y%m%d")
    response = client.post("/api/export", json={"artifact": "ai_log_all.zip"})
    after_date = datetime.now().strftime("%Y%m%d")
    assert response.status_code == 200, response.text
    body = response.json()

    today_name = f"ai_log_all_{before_date}.zip"
    if after_date != before_date and body["filename"] == f"ai_log_all_{after_date}.zip":
        today_name = f"ai_log_all_{after_date}.zip"
    assert body["artifact"] == "ai_log_all.zip"
    assert re.fullmatch(r"ai_log_all_\d{8}\.zip", body["filename"])
    assert body["filename"] == today_name
    assert body["folder"] == str(exports_root)
    assert body["path"] == str(exports_root / today_name)
    target = Path(body["path"])
    assert target.is_file() and body["size"] == target.stat().st_size > 0

    archive = zipfile.ZipFile(io.BytesIO(target.read_bytes()))
    names = set(archive.namelist())
    assert "index.json" in names and "README.txt" in names
    prefix = f"tasks/{task_id}/"
    for suffix in (
        "README.txt",
        "diagnostics.json",
        "report.md",
        "events.jsonl",
        "meta.json",
        "attempts/attempt-01/script.py",
        "final/drawing_qa.json",
        "final/mbd.json",
    ):
        assert prefix + suffix in names, prefix + suffix
    index = json.loads(archive.read("index.json").decode("utf-8"))
    assert index["task_count"] == len(index["tasks"]) >= 1
    entry = next(item for item in index["tasks"] if item["task_id"] == task_id)
    assert entry["folder"] == prefix and entry["trace_available"] is True
    assert entry["has_generate"] is True and entry["prompt"] == PROMPT
    for name in names:
        assert SECRET.encode("utf-8") not in archive.read(name), name

    # Same-day re-export overwrites the same file; any supplied task_id is ignored.
    again = client.post("/api/export", json={"artifact": "ai_log_all.zip", "task_id": task_id})
    assert again.status_code == 200, again.text
    assert again.json()["path"] == body["path"] and again.json()["filename"] == body["filename"]
    ignored = client.post("/api/export", json={"artifact": "ai_log_all.zip", "task_id": "tsk_does_not_exist"})
    assert ignored.status_code == 200, ignored.text
    assert ignored.json()["path"] == body["path"] and ignored.json()["filename"] == body["filename"]
    explicit_null = client.post("/api/export", json={"artifact": "ai_log_all.zip", "task_id": None})
    assert explicit_null.status_code == 200, explicit_null.text
    assert explicit_null.json()["path"] == body["path"]
    assert [path.name for path in exports_root.glob("ai_log_all_*.zip")] == [body["filename"]]


def test_export_all_ai_logs_zip_with_empty_database(client):
    response = client.post("/api/export", json={"artifact": "ai_log_all.zip"})
    assert response.status_code == 200, response.text
    body = response.json()
    exports_root = (get_settings().data_dir / "exports").resolve()
    assert body["folder"] == str(exports_root)
    assert re.fullmatch(r"ai_log_all_\d{8}\.zip", body["filename"])
    target = Path(body["path"])
    assert target.is_file() and body["size"] == target.stat().st_size
    archive = zipfile.ZipFile(io.BytesIO(target.read_bytes()))
    assert set(archive.namelist()) == {"index.json", "README.txt"}
    index = json.loads(archive.read("index.json").decode("utf-8"))
    assert index["task_count"] == 0 and index["tasks"] == []


# --------------------------------------------------------------------------- 5. validation & error cases


def test_export_request_validation_and_missing_files(client):
    settings = get_settings()
    exports_root = (settings.data_dir / "exports").resolve()

    # Bogus / missing artifact -> Pydantic 422.
    assert client.post("/api/export", json={"artifact": "evil.txt", "task_id": "tsk_x"}).status_code == 422
    assert client.post("/api/export", json={"task_id": "tsk_x"}).status_code == 422
    assert client.post("/api/export", json={"artifact": "drawing.dxf;rm -rf", "task_id": "tsk_x"}).status_code == 422

    # Missing / null / blank task_id for every task artifact -> 422 with a detail message.
    for artifact in TASK_ARTIFACTS:
        for payload in (
            {"artifact": artifact},
            {"artifact": artifact, "task_id": None},
            {"artifact": artifact, "task_id": "   "},
        ):
            response = client.post("/api/export", json=payload)
            assert response.status_code == 422, (artifact, payload, response.text)
            assert response.json().get("detail"), (artifact, payload)

    # Unknown task -> 404 {"detail": "task not found"} for every task artifact.
    for artifact in TASK_ARTIFACTS:
        response = client.post("/api/export", json={"artifact": artifact, "task_id": "tsk_missing"})
        assert response.status_code == 404, (artifact, response.text)
        assert response.json() == {"detail": "task not found"}

    # Traversal-looking task ids are simply unknown tasks (404) and never touch the filesystem.
    for bogus_id in ("../evil", "..\\evil", "tsk_missing/../x", "tsk_missing\\x"):
        response = client.post("/api/export", json={"artifact": "drawing.dxf", "task_id": bogus_id})
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "task not found"}

    # A task without final drawing files -> 409 with the exact Chinese details.
    plan = client.post("/api/process", json={"params": {"center_bore_d_mm": 20.0}}).json()
    sim_response = client.post(
        "/api/simulate",
        json={"steps": plan["steps"], "workpieces": 4, "seed": 42},
    )
    assert sim_response.status_code == 200, sim_response.text
    empty_task = sim_response.json()["task_id"]
    for artifact in ("drawing.dxf", "drawing.svg", "drawing.pdf"):
        response = client.post("/api/export", json={"task_id": empty_task, "artifact": artifact})
        assert response.status_code == 409, (artifact, response.text)
        assert response.json() == {"detail": DRAWING_MISSING}
    for artifact in ("drawing_qa.json", "mbd.json"):
        response = client.post("/api/export", json={"task_id": empty_task, "artifact": artifact})
        assert response.status_code == 409, (artifact, response.text)
        assert response.json() == {"detail": f"该任务没有可导出的 {artifact} 文件"}

    # Empty (0-byte) final files count as missing as well.
    final_dir = settings.files_dir / empty_task / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    for artifact in ("drawing.svg", "drawing_qa.json", "mbd.json"):
        (final_dir / artifact).write_bytes(b"")
        response = client.post("/api/export", json={"task_id": empty_task, "artifact": artifact})
        assert response.status_code == 409, (artifact, response.text)
        expected = DRAWING_MISSING if artifact == "drawing.svg" else f"该任务没有可导出的 {artifact} 文件"
        assert response.json() == {"detail": expected}

    # None of the failed exports created a task folder or stray file in the exports root.
    assert exports_root.is_dir()
    assert list(exports_root.iterdir()) == []


# --------------------------------------------------------------------------- 6. frontend-generated files


def test_export_file_writes_project_file_to_exports_root(client):
    settings = get_settings()
    exports_root = (settings.data_dir / "exports").resolve()
    filename = "virtual-path-project-20261230.aifab.json"
    content = json.dumps(
        {"schema": "aifab.project.v1", "name": "方形法兰盘", "tasks": [{"id": "tsk_x"}]},
        ensure_ascii=False,
        indent=2,
    )

    response = client.post("/api/export/file", json={"filename": filename, "content": content})
    assert response.status_code == 200, response.text
    body = response.json()
    target = exports_root / filename
    assert body == {
        "ok": True,
        "artifact": "file",
        "filename": filename,
        "path": str(target),
        "folder": str(exports_root),
        "size": len(content.encode("utf-8")),
    }
    assert target.read_bytes() == content.encode("utf-8")
    assert json.loads(target.read_text(encoding="utf-8"))["name"] == "方形法兰盘"

    # Overwrite the same file; surrounding whitespace is stripped from the filename.
    updated = '{"schema":"aifab.project.v1","revision":2}'
    again = client.post("/api/export/file", json={"filename": f"  {filename}  ", "content": updated})
    assert again.status_code == 200, again.text
    assert again.json()["filename"] == filename
    assert again.json()["path"] == str(target)
    assert again.json()["size"] == len(updated.encode("utf-8"))
    assert target.read_bytes() == updated.encode("utf-8")
    assert sorted(path.name for path in exports_root.iterdir()) == [filename]


def test_export_file_rejects_invalid_filenames(client):
    settings = get_settings()
    exports_root = (settings.data_dir / "exports").resolve()
    bad_names = [
        "../evil.json",
        "..\\evil.json",
        "a/b.json",
        "a\\b.json",
        "sub/dir/file.json",
        "..",
        ".",
        "foo..json",
        "con",
        "CON",
        "Con.json",
        "prn.txt",
        "aux.json",
        "nul",
        "com1",
        "COM9.json",
        "lpt1.txt",
        "LPT9",
        "CON .txt",
        "x?.json",
        "a*b.json",
        'a"b.json',
        "a<b.json",
        "a>b.json",
        "a|b.json",
        "a:b.json",
        "",
        "   ",
        "\t\n",
        "x" * 121,
        "trailing.",
        "trailing. ",
        "bad\x00name.json",
        "bad\nname.json",
        "bad\x1fname.json",
    ]
    for name in bad_names:
        response = client.post("/api/export/file", json={"filename": name, "content": "{}"})
        assert response.status_code == 422, (name, response.text)
        detail = response.json()["detail"]
        assert isinstance(detail, str) and detail.startswith("文件名非法："), (name, detail)

    # No file was written anywhere (exports root is absent or empty; nothing escaped elsewhere).
    assert not exports_root.exists() or list(exports_root.iterdir()) == []
    assert not (settings.data_dir / "evil.json").exists()
    assert not (settings.data_dir.parent / "evil.json").exists()


def test_export_file_boundary_names_and_content_limit(client):
    settings = get_settings()
    exports_root = (settings.data_dir / "exports").resolve()

    # 120 characters after strip is accepted (121 was rejected above).
    long_name = "a" * 116 + ".txt"
    assert len(long_name) == 120
    long_response = client.post("/api/export/file", json={"filename": long_name, "content": "ok"})
    assert long_response.status_code == 200, long_response.text
    assert long_response.json()["filename"] == long_name
    assert (exports_root / long_name).read_text(encoding="utf-8") == "ok"

    # Unicode filename and content round-trip as UTF-8 bytes.
    unicode_name = "法兰盘项目-导出.json"
    unicode_response = client.post("/api/export/file", json={"filename": unicode_name, "content": "中文内容"})
    assert unicode_response.status_code == 200, unicode_response.text
    assert (exports_root / unicode_name).read_text(encoding="utf-8") == "中文内容"

    # Content limit: 10_000_001 chars -> Pydantic 422 and nothing written; exactly 10_000_000 -> 200.
    over = client.post("/api/export/file", json={"filename": "huge.bin", "content": "x" * 10_000_001})
    assert over.status_code == 422, over.text
    assert not (exports_root / "huge.bin").exists()

    at_limit = client.post("/api/export/file", json={"filename": "limit.txt", "content": "y" * 10_000_000})
    assert at_limit.status_code == 200, at_limit.text
    assert at_limit.json()["size"] == 10_000_000
    assert (exports_root / "limit.txt").stat().st_size == 10_000_000

    # Missing / wrongly typed fields -> Pydantic 422.
    assert client.post("/api/export/file", json={"content": "{}"}).status_code == 422
    assert client.post("/api/export/file", json={"filename": "a.json"}).status_code == 422
    assert client.post("/api/export/file", json={"filename": 123, "content": "{}"}).status_code == 422
    assert client.post("/api/export/file", json={"filename": "a.json", "content": None}).status_code == 422
