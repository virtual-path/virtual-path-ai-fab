from __future__ import annotations

import json
import sqlite3

from app import storage
from app.config import get_settings

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
NULL_KPI_FIELDS = (
    "workpieces",
    "sim_source",
    "verdict",
    "verdict_label",
    "cycle_time",
    "ng_rate",
    "bottleneck",
    "throughput_units",
    "scrap_units",
)


def _set_updated_at(stamps: dict[str, str]) -> None:
    conn = sqlite3.connect(str(get_settings().db_path))
    try:
        for task_id, stamp in stamps.items():
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (stamp, task_id))
        conn.commit()
    finally:
        conn.close()


def _full_pipeline(client, workpieces: int = 6) -> tuple[dict, dict, dict]:
    gen_response = client.post("/api/generate", json={"prompt": PROMPT})
    assert gen_response.status_code == 200
    gen = gen_response.json()
    task_id = gen["task_id"]

    process_response = client.post("/api/process", json={"params": gen["params"], "task_id": task_id})
    assert process_response.status_code == 200
    plan = process_response.json()

    sim_response = client.post(
        "/api/simulate",
        json={"steps": plan["steps"], "workpieces": workpieces, "task_id": task_id, "seed": 42},
    )
    assert sim_response.status_code == 200
    sim = sim_response.json()
    return gen, plan, sim


def test_tasks_empty_db(client):
    response = client.get("/api/tasks")
    assert response.status_code == 200
    assert response.json() == {"tasks": []}


def test_tasks_full_pipeline_summary_and_detail(client):
    gen, plan, sim = _full_pipeline(client, workpieces=6)
    task_id = gen["task_id"]

    response = client.get("/api/tasks")
    assert response.status_code == 200
    body = response.json()
    assert list(body.keys()) == ["tasks"]
    assert len(body["tasks"]) == 1
    summary = body["tasks"][0]

    assert summary["id"] == task_id
    assert summary["prompt"] == PROMPT
    assert summary["status"] == "simulated"
    assert summary["created_at"] and summary["updated_at"]
    assert summary["has_generate"] is True
    assert summary["has_process"] is True
    assert summary["has_simulate"] is True
    assert summary["workpieces"] == 6
    assert summary["source"] == "fallback"
    assert summary["sim_source"] == "local-fallback"
    assert summary["verdict"] in ("FEASIBLE", "CONDITIONAL")
    assert summary["verdict_label"] == ("可行" if summary["verdict"] == "FEASIBLE" else "有条件可行")
    assert isinstance(summary["cycle_time"], (int, float))
    assert isinstance(summary["ng_rate"], (int, float))
    assert summary["bottleneck"] == "S1"
    assert isinstance(summary["throughput_units"], int)
    assert isinstance(summary["scrap_units"], int)
    assert summary["throughput_units"] + summary["scrap_units"] == 6
    assert summary["cycle_time"] == sim["kpi"]["cycle_time"]
    assert summary["ng_rate"] == sim["kpi"]["ng_rate"]
    assert summary["throughput_units"] == sim["kpi"]["throughput_units"]
    assert summary["scrap_units"] == sim["kpi"]["scrap_units"]

    detail_response = client.get(f"/api/tasks/{task_id}")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["id"] == task_id
    assert detail["prompt"] == PROMPT
    assert detail["status"] == "simulated"
    assert detail["created_at"] == summary["created_at"]
    assert detail["updated_at"] == summary["updated_at"]
    # Stored stage payloads equal what the stage endpoints returned.
    assert detail["generate"] == gen
    assert detail["process"] == plan
    assert detail["simulate"] == sim
    assert detail["generate"]["stl_url"] == gen["stl_url"] == f"/files/{task_id}/final/part.stl"
    assert [step["op"] for step in detail["process"]["steps"]] == ["mill", "drill", "deburr", "inspect"]
    assert detail["simulate"]["kpi"] == sim["kpi"]
    assert len(detail["simulate"]["trace"]) == len(sim["trace"]) > 50
    assert detail["simulate"]["meta"]["workpieces"] == 6

    report = detail["report"]
    assert report is not None
    assert report["task_id"] == task_id
    assert report["prompt"] == PROMPT
    assert report["verdict"] == summary["verdict"]
    assert report["verdict_label"] == summary["verdict_label"]
    assert report["findings"] and report["suggestions"]
    assert report["part"]["stl_url"] == gen["stl_url"]
    assert report["part"]["params"]["center_bore_d_mm"] == 30.0
    assert report["simulation"]["kpi"] == sim["kpi"]
    assert report["simulation"]["trace_event_count"] == len(sim["trace"])


def test_tasks_ordering_limit_and_partial_tasks(client):
    # 1) generate-only task
    gen_a = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_a = gen_a["task_id"]

    # 2) generate + process task (no simulation)
    gen_b = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_b = gen_b["task_id"]
    plan_b = client.post("/api/process", json={"params": gen_b["params"], "task_id": task_b}).json()

    # 3) full task
    gen_c = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_c = gen_c["task_id"]
    plan_c = client.post("/api/process", json={"params": gen_c["params"], "task_id": task_c}).json()
    sim_c = client.post(
        "/api/simulate",
        json={"steps": plan_c["steps"], "workpieces": 4, "task_id": task_c, "seed": 42},
    ).json()

    # Deterministic timestamps: updated_at has 1-second resolution, so API calls can tie.
    _set_updated_at(
        {
            task_a: "2026-12-28T10:00:01+00:00",
            task_b: "2026-12-28T10:00:03+00:00",
            task_c: "2026-12-28T10:00:02+00:00",
        }
    )

    response = client.get("/api/tasks")
    assert response.status_code == 200
    tasks = response.json()["tasks"]
    assert [task["id"] for task in tasks] == [task_b, task_c, task_a]
    by_id = {task["id"]: task for task in tasks}

    # Partial: generate-only task
    partial_a = by_id[task_a]
    assert partial_a["prompt"] == PROMPT
    assert partial_a["status"] == "generated"
    assert partial_a["has_generate"] is True
    assert partial_a["has_process"] is False
    assert partial_a["has_simulate"] is False
    assert partial_a["source"] == "fallback"
    for field in NULL_KPI_FIELDS:
        assert partial_a[field] is None, field

    detail_a = client.get(f"/api/tasks/{task_a}").json()
    assert detail_a["generate"] == gen_a
    assert detail_a["process"] is None
    assert detail_a["simulate"] is None
    assert detail_a["report"] is None

    # Partial: generate + process task
    partial_b = by_id[task_b]
    assert partial_b["status"] == "processed"
    assert partial_b["has_generate"] is True
    assert partial_b["has_process"] is True
    assert partial_b["has_simulate"] is False
    assert partial_b["source"] == "fallback"
    for field in NULL_KPI_FIELDS:
        assert partial_b[field] is None, field

    detail_b = client.get(f"/api/tasks/{task_b}").json()
    assert detail_b["generate"] == gen_b
    assert detail_b["process"] == plan_b
    assert detail_b["simulate"] is None
    assert detail_b["report"] is None

    # Full task
    full_c = by_id[task_c]
    assert full_c["status"] == "simulated"
    assert full_c["has_generate"] is True
    assert full_c["has_process"] is True
    assert full_c["has_simulate"] is True
    assert full_c["workpieces"] == 4
    assert full_c["source"] == "fallback"
    assert full_c["sim_source"] == "local-fallback"
    assert full_c["verdict"] in ("FEASIBLE", "CONDITIONAL")
    assert full_c["verdict_label"] in ("可行", "有条件可行")
    assert full_c["bottleneck"] == "S1"
    assert full_c["cycle_time"] == sim_c["kpi"]["cycle_time"]
    assert full_c["ng_rate"] == sim_c["kpi"]["ng_rate"]
    assert full_c["throughput_units"] + full_c["scrap_units"] == 4

    # Limit: newest-updated first, sliced; out-of-range values are rejected.
    limited = client.get("/api/tasks", params={"limit": 2})
    assert limited.status_code == 200
    assert [task["id"] for task in limited.json()["tasks"]] == [task_b, task_c]
    one = client.get("/api/tasks", params={"limit": 1})
    assert one.status_code == 200
    assert [task["id"] for task in one.json()["tasks"]] == [task_b]
    assert client.get("/api/tasks", params={"limit": 100}).status_code == 200
    for bad_limit in (0, 101, -1, "abc"):
        assert client.get("/api/tasks", params={"limit": bad_limit}).status_code == 422

    # Tie on updated_at -> id DESC decides deterministically.
    _set_updated_at(
        {
            task_a: "2026-12-28T10:00:09+00:00",
            task_b: "2026-12-28T10:00:01+00:00",
            task_c: "2026-12-28T10:00:09+00:00",
        }
    )
    tied = client.get("/api/tasks").json()["tasks"]
    assert [task["id"] for task in tied] == sorted([task_a, task_c], reverse=True) + [task_b]


def test_delete_task_removes_task_report_and_attempts(client):
    gen = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_id = gen["task_id"]
    settings = get_settings()
    keep_id = storage.create_task(settings.db_path, "保留的任务")["id"]
    assert len(storage.list_attempts(settings.db_path, task_id)) >= 1

    response = client.delete(f"/api/tasks/{task_id}")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "id": task_id}

    missing_get = client.get(f"/api/tasks/{task_id}")
    assert missing_get.status_code == 404
    assert missing_get.json() == {"detail": f"task not found: {task_id}"}
    assert client.get(f"/api/report/{task_id}").status_code == 404
    assert client.delete(f"/api/tasks/{task_id}").status_code == 404

    tasks = client.get("/api/tasks").json()["tasks"]
    assert [task["id"] for task in tasks] == [keep_id]

    # Task row and attempts rows are gone.
    assert storage.list_attempts(settings.db_path, task_id) == []
    conn = sqlite3.connect(str(settings.db_path))
    try:
        task_rows = conn.execute("SELECT COUNT(*) FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
        attempt_rows = conn.execute("SELECT COUNT(*) FROM attempts WHERE task_id = ?", (task_id,)).fetchone()[0]
    finally:
        conn.close()
    assert task_rows == 0
    assert attempt_rows == 0
    assert len(storage.list_attempts(settings.db_path, keep_id)) == 0


def test_unknown_task_returns_404(client):
    get_response = client.get("/api/tasks/tsk_missing")
    assert get_response.status_code == 404
    assert get_response.json() == {"detail": "task not found: tsk_missing"}

    delete_response = client.delete("/api/tasks/tsk_missing")
    assert delete_response.status_code == 404
    assert delete_response.json() == {"detail": "task not found: tsk_missing"}


def test_tasks_tolerate_missing_and_malformed_payloads(client):
    db_path = get_settings().db_path
    empty_id = storage.create_task(db_path, "empty task")["id"]
    weird_id = storage.create_task(db_path, "malformed stages")["id"]
    broken_id = storage.create_task(db_path, "invalid json")["id"]

    weird_simulate = {
        "kpi": "not-a-dict",
        "meta": {"workpieces": "many", "source": 7},
        "trace": [{"type": "job.finish"}],
        "steps": [],
    }
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE tasks SET status = ?, generate_json = ?, process_json = ?, simulate_json = ? WHERE id = ?",
            ("simulated", json.dumps("not-a-dict"), json.dumps(["not", "a", "dict"]), json.dumps(weird_simulate), weird_id),
        )
        conn.execute("UPDATE tasks SET generate_json = ? WHERE id = ?", ("{not valid json", broken_id))
        conn.commit()
    finally:
        conn.close()

    response = client.get("/api/tasks")
    assert response.status_code == 200
    by_id = {task["id"]: task for task in response.json()["tasks"]}
    assert set(by_id) == {empty_id, weird_id, broken_id}

    empty = by_id[empty_id]
    assert empty["prompt"] == "empty task"
    assert empty["status"] == "created"
    assert empty["has_generate"] is False
    assert empty["has_process"] is False
    assert empty["has_simulate"] is False
    assert empty["source"] is None
    for field in NULL_KPI_FIELDS:
        assert empty[field] is None, field

    weird = by_id[weird_id]
    assert weird["status"] == "simulated"
    assert weird["has_generate"] is False
    assert weird["has_process"] is False
    assert weird["has_simulate"] is True
    for field in NULL_KPI_FIELDS:
        assert weird[field] is None, field

    broken = by_id[broken_id]
    assert broken["has_generate"] is False
    assert broken["verdict"] is None

    empty_detail = client.get(f"/api/tasks/{empty_id}").json()
    assert empty_detail["generate"] is None
    assert empty_detail["process"] is None
    assert empty_detail["simulate"] is None
    assert empty_detail["report"] is None

    weird_detail = client.get(f"/api/tasks/{weird_id}").json()
    assert weird_detail["generate"] is None
    assert weird_detail["process"] is None
    assert weird_detail["simulate"] == weird_simulate
    assert weird_detail["report"] is None

    broken_detail = client.get(f"/api/tasks/{broken_id}")
    assert broken_detail.status_code == 200
    assert broken_detail.json()["generate"] is None
    assert broken_detail.json()["report"] is None
