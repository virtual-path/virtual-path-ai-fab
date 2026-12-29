from __future__ import annotations

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "virtual-path-ai-fab"
    assert body["llm"]["mode"] == "cache"
    assert body["llm"]["configured"] is False
    assert "api_key" not in response.text


def test_full_offline_pipeline(client):
    # 1) generate: cache mode -> cached fallback scripts, no LLM needed
    response = client.post("/api/generate", json={"prompt": PROMPT})
    assert response.status_code == 200
    gen = response.json()
    assert gen["source"] == "fallback"
    assert gen["retries"] == 0
    assert gen["model"] is None
    assert gen["params"]["center_bore_d_mm"] == 30.0
    assert gen["params"]["corner_hole_count"] == 4
    assert gen["metrics"]["triangles"] > 12
    task_id = gen["task_id"]

    stl = client.get(gen["stl_url"])
    assert stl.status_code == 200 and len(stl.content) > 100
    step = client.get(gen["step_url"])
    assert step.status_code == 200 and len(step.content) > 100
    # engineering drawing (DXF + SVG) is exported and served next to STL/STEP
    assert gen["drawing_dxf_url"] == f"/files/{task_id}/final/drawing.dxf"
    assert gen["drawing_svg_url"] == f"/files/{task_id}/final/drawing.svg"
    assert gen["drawing_error"] is None
    dxf = client.get(gen["drawing_dxf_url"])
    assert dxf.status_code == 200 and len(dxf.content) > 1000 and "SECTION" in dxf.text
    svg = client.get(gen["drawing_svg_url"])
    assert svg.status_code == 200 and "<svg" in svg.text and "viewBox" in svg.text

    # report before simulation -> 409
    assert client.get(f"/api/report/{task_id}").status_code == 409

    # 2) process
    response = client.post("/api/process", json={"params": gen["params"], "task_id": task_id})
    assert response.status_code == 200
    plan = response.json()
    assert plan["family"] == "prismatic"
    assert plan["family_label"] == "棱柱件 · 立式加工中心单元"
    assert [s["op"] for s in plan["steps"]] == ["mill", "drill", "deburr", "inspect"]
    assert [s["station"] for s in plan["steps"]] == ["S1", "S2", "S3", "S4"]
    assert all(s["equipment"]["name"] and s["equipment"]["model_id"] for s in plan["steps"])

    # 3) simulate: sim is unreachable in tests -> local fallback
    response = client.post(
        "/api/simulate",
        json={"steps": plan["steps"], "workpieces": 10, "task_id": task_id, "seed": 42},
    )
    assert response.status_code == 200
    sim = response.json()
    assert sim["task_id"] == task_id
    assert sim["meta"]["source"] == "local-fallback"
    assert sim["meta"]["fallback_reason"]
    assert sim["kpi"]["throughput_units"] + sim["kpi"]["scrap_units"] == 10
    assert sim["kpi"]["bottleneck"] == "S1"
    assert len(sim["trace"]) > 50
    assert sim["steps"][0]["station"] == "S1"

    # 4) report: JSON + HTML
    response = client.get(f"/api/report/{task_id}")
    assert response.status_code == 200
    report = response.json()
    assert report["task_id"] == task_id
    assert report["prompt"] == PROMPT
    assert report["verdict"] in ("FEASIBLE", "CONDITIONAL")
    assert report["verdict_label"] in ("可行", "有条件可行")
    assert report["generation"]["source"] == "fallback"
    assert report["simulation"]["trace_event_count"] == len(sim["trace"])
    assert len(report["simulation"]["ng_events"]) == report["simulation"]["kpi"]["scrap_units"]
    assert report["findings"] and report["suggestions"]
    assert report["part"]["drawing_dxf_url"] == gen["drawing_dxf_url"]
    assert report["part"]["drawing_svg_url"] == gen["drawing_svg_url"]

    html = client.get(f"/api/report/{task_id}?format=html")
    assert html.status_code == 200
    assert "text/html" in html.headers["content-type"]
    assert "可行性报告" in html.text and task_id in html.text
    assert gen["drawing_dxf_url"] in html.text and gen["drawing_svg_url"] in html.text
    assert "工程图" in html.text


def test_bushing_cache_pipeline_uses_rotational_lathe_cell(client):
    gen = client.post("/api/generate", json={"prompt": "圆柱轴套，外径 50mm，内径 25mm，长 40mm"}).json()
    assert gen["source"] == "fallback"
    assert gen["params"]["shape"] == "bushing"
    assert gen["drawing_dxf_url"] == f"/files/{gen['task_id']}/final/drawing.dxf"
    assert gen["drawing_svg_url"] == f"/files/{gen['task_id']}/final/drawing.svg"
    assert gen["drawing_error"] is None
    task_id = gen["task_id"]

    plan = client.post("/api/process", json={"params": gen["params"], "task_id": task_id}).json()
    assert plan["family"] == "rotational"
    assert plan["family_label"] == "回转体 · 数控车削单元"
    assert [s["op"] for s in plan["steps"]] == ["turn", "bore", "deburr", "inspect"]
    assert [s["equipment"]["model_id"] for s in plan["steps"]] == [
        "eq.cnc.lathe@1.5.0", "eq.cnc.bore@1.0.0", "eq.deburr.bench@1.0.0", "eq.vision.inspect@1.0.0",
    ]
    assert "CNC turning" in plan["summary"] and "Boring" in plan["summary"]

    sim = client.post(
        "/api/simulate",
        json={"steps": plan["steps"], "workpieces": 6, "task_id": task_id, "seed": 42},
    ).json()
    assert sim["meta"]["source"] == "local-fallback"
    assert [s["op"] for s in sim["steps"]] == ["turn", "bore", "deburr", "inspect"]
    assert sim["kpi"]["throughput_units"] + sim["kpi"]["scrap_units"] == 6
    assert sim["kpi"]["bottleneck"] == "S1"

    report = client.get(f"/api/report/{task_id}").json()
    assert report["part"]["drawing_dxf_url"] == gen["drawing_dxf_url"]
    assert report["part"]["drawing_svg_url"] == gen["drawing_svg_url"]


def test_unknown_task_ids_return_404(client):
    assert client.post("/api/generate", json={"prompt": PROMPT, "task_id": "tsk_missing"}).status_code == 404
    assert client.post("/api/process", json={"params": {}, "task_id": "tsk_missing"}).status_code == 404
    assert client.post(
        "/api/simulate",
        json={"task_id": "tsk_missing", "steps": [{"op": "mill", "station": "S1"}], "workpieces": 5},
    ).status_code == 404
    assert client.get("/api/report/tsk_missing").status_code == 404


def test_process_and_simulate_without_task_creates_a_reportable_task(client):
    plan = client.post("/api/process", json={"params": {"center_bore_d_mm": 20.0}}).json()
    sim_response = client.post("/api/simulate", json={"steps": plan["steps"], "workpieces": 4})
    assert sim_response.status_code == 200
    sim = sim_response.json()
    task_id = sim["task_id"]
    assert task_id.startswith("tsk_")
    # processing-only task: no CAD stage yet -> report is incomplete (409)
    assert client.get(f"/api/report/{task_id}").status_code == 409


def test_prompt_validation(client):
    assert client.post("/api/generate", json={"prompt": "   "}).status_code == 422
    assert client.post("/api/generate", json={}).status_code == 422


def test_simulate_validation(client):
    assert client.post("/api/simulate", json={"steps": [], "workpieces": 10}).status_code == 422
    assert client.post(
        "/api/simulate", json={"steps": [{"op": "mill", "station": "S1"}], "workpieces": 0}
    ).status_code == 422


def test_llm_settings_never_echo_the_key(client):
    response = client.put(
        "/api/settings/llm",
        json={"mode": "cache", "base_url": "https://api.example.com/v1/", "api_key": "sk-secret-1234", "model": "demo-model"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["has_api_key"] is True
    assert body["api_key_hint"] == "****1234"
    assert "sk-secret" not in response.text
    assert body["base_url"] == "https://api.example.com/v1"
    assert body["model"] == "demo-model"
    assert body["source"] == "db"

    fetched = client.get("/api/settings/llm")
    assert fetched.status_code == 200
    assert fetched.json()["has_api_key"] is True
    assert "sk-secret" not in fetched.text

    cleared = client.put("/api/settings/llm", json={"api_key": ""})
    assert cleared.status_code == 200
    assert cleared.json()["has_api_key"] is False
    assert cleared.json()["api_key_hint"] is None


def test_llm_settings_rejects_bad_base_url(client):
    response = client.put("/api/settings/llm", json={"base_url": "ftp://example.com"})
    assert response.status_code == 422


def test_regenerate_clears_downstream_stages(client):
    gen = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_id = gen["task_id"]
    plan = client.post("/api/process", json={"params": gen["params"], "task_id": task_id}).json()
    client.post("/api/simulate", json={"steps": plan["steps"], "workpieces": 5, "task_id": task_id})
    assert client.get(f"/api/report/{task_id}").status_code == 200

    # regenerating the CAD model invalidates the old plan/simulation
    client.post("/api/generate", json={"prompt": PROMPT, "task_id": task_id})
    assert client.get(f"/api/report/{task_id}").status_code == 409


def test_serves_built_frontend_when_web_dir_present(tmp_path, monkeypatch):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>AI-Fab desktop</title>", encoding="utf-8")
    (web / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AIFAB_WEB_DIR", str(web))
    monkeypatch.setenv("SIM_SERVICE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("LLM_MODE", "cache")
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as desktop_client:
        root = desktop_client.get("/")
        assert root.status_code == 200
        assert "AI-Fab desktop" in root.text
        asset = desktop_client.get("/assets/app.js")
        assert asset.status_code == 200 and "console.log" in asset.text
        # API and generated files keep working under the catch-all web mount
        health = desktop_client.get("/api/health")
        assert health.status_code == 200 and health.json()["status"] == "ok"
        gen = desktop_client.post("/api/generate", json={"prompt": PROMPT})
        assert gen.status_code == 200
        stl = desktop_client.get(gen.json()["stl_url"])
        assert stl.status_code == 200 and len(stl.content) > 100
