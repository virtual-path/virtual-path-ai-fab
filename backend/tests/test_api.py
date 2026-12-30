from __future__ import annotations

import pytest

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
MATERIAL_KEYS = {
    "id", "name", "category", "standard", "density_g_cm3",
    "heat_treatment", "hardness", "surface_treatment", "source",
}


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
    assert gen["params"]["material"] == "45钢"
    assert gen["metrics"]["triangles"] > 12
    # material block (resolved -> default 45 steel), assumptions and density-based mass
    assert set(gen["material"]) == MATERIAL_KEYS
    assert gen["material"]["id"] == "45" and gen["material"]["name"] == "45钢" and gen["material"]["source"] == "default"
    assert gen["material"]["standard"] == "GB/T 699-2015"
    assert gen["assumptions"] == []
    # text-only generation: no reference image fields (explicit nulls, never base64)
    assert gen["input_image_url"] is None and gen["input_image"] is None
    assert gen["metrics"]["mass_kg"] == pytest.approx(round(gen["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))
    assert gen["metrics"]["mass_kg"] > 1.0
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

    # MBD-driven drawing pipeline: PDF + full QA report + MBD model are published next to DXF/SVG
    assert gen["drawing_pdf_url"] == f"/files/{task_id}/final/drawing.pdf"
    assert gen["drawing_qa_url"] == f"/files/{task_id}/final/drawing_qa.json"
    assert gen["mbd_url"] == f"/files/{task_id}/final/mbd.json"
    pdf = client.get(gen["drawing_pdf_url"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and len(pdf.content) > 5000
    qa_full = client.get(gen["drawing_qa_url"]).json()
    assert qa_full["status"] in ("passed", "warnings") and qa_full["gate"]["publishable"] is True
    assert len(qa_full["checks"]) == 14 and qa_full["errors"] == []
    mbd = client.get(gen["mbd_url"]).json()
    assert "pmi" in mbd and "features" in mbd
    assert len(mbd["traceability"]["geometry_sha256"]) == 64
    assert mbd["traceability"]["drawing_number"].startswith("VP-SQUARE_FLANGE-")
    qa = gen["drawing_qa"]
    assert qa["status"] == "passed" and qa["publishable"] is True
    assert qa["drawing_number"] == mbd["traceability"]["drawing_number"]
    assert qa["revision"] == "A" and qa["geometry_sha256"] == mbd["traceability"]["geometry_sha256"]
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert qa["errors"] == [] and qa["warnings"] == []
    assert len(qa["checks"]) == 14 and all(len(c["detail"]) <= 200 for c in qa["checks"])
    assert qa["dfm"]["summary"] == {"error": 0, "warn": 0, "info": 2}
    assert len(qa["dfm"]["items"]) == 2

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
    assert report["part"]["drawing_pdf_url"] == gen["drawing_pdf_url"]
    assert report["part"]["drawing_qa_url"] == gen["drawing_qa_url"]
    assert report["part"]["mbd_url"] == gen["mbd_url"]
    part_qa = report["part"]["drawing_qa"]
    assert part_qa["status"] == "passed" and part_qa["publishable"] is True
    assert part_qa["drawing_number"] == qa["drawing_number"] and part_qa["revision"] == "A"
    assert part_qa["geometry_sha256"] == qa["geometry_sha256"]
    assert part_qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert part_qa["dfm"] == {"error": 0, "warn": 0, "info": 2}
    assert part_qa["errors"] == []
    assert report["part"]["material"] == {"id": "45", "name": "45钢", "standard": "GB/T 699-2015", "source": "default"}
    assert report["part"]["mass_kg"] == gen["metrics"]["mass_kg"]
    assert report["part"]["assumptions"] == []
    assert any(line.startswith("Part material: 45钢") for line in report["findings"])
    assert any("Engineering drawing QA gate passed" in line and qa["drawing_number"] in line for line in report["findings"])

    html = client.get(f"/api/report/{task_id}?format=html")
    assert html.status_code == 200
    assert "text/html" in html.headers["content-type"]
    assert "可行性报告" in html.text and task_id in html.text
    assert gen["drawing_dxf_url"] in html.text and gen["drawing_svg_url"] in html.text
    assert gen["drawing_pdf_url"] in html.text and gen["drawing_qa_url"] in html.text and gen["mbd_url"] in html.text
    assert f'href="{gen["drawing_pdf_url"]}"' in html.text and ">PDF</a>" in html.text
    assert "工程图 QA 通过" in html.text and qa["drawing_number"] in html.text
    assert "工程图" in html.text
    assert "材料 45钢（GB/T 699-2015） · 默认" in html.text
    assert "重量约" in html.text and "kg" in html.text


def test_generate_material_selection_detection_and_mass(client):
    # 1) explicit UI selection wins over the prompt and drives weight + drawing title block
    gen = client.post("/api/generate", json={"prompt": PROMPT, "material": "6061"}).json()
    assert gen["source"] == "fallback"
    assert gen["material"]["id"] == "6061" and gen["material"]["name"] == "6061-T6 铝合金"
    assert gen["material"]["source"] == "selected"
    assert gen["params"]["material"] == "6061-T6 铝合金"
    assert gen["assumptions"] == []
    assert gen["metrics"]["mass_kg"] == pytest.approx(round(gen["metrics"]["volume_mm3"] * 2.70 / 1e6, 3))
    dxf = client.get(gen["drawing_dxf_url"]).text
    for needle in ("6061-T6 铝合金", "GB/T 3191-2019", "阳极氧化（本色或黑色）", "方形法兰盘", "第一角画法"):
        assert needle in dxf, needle

    # 2) no selection: "铝制散热器" detects 6061 aluminium and shapes the technical requirements
    gen = client.post("/api/generate", json={"prompt": "铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm"}).json()
    assert gen["params"]["shape"] == "heat_sink"
    assert gen["material"]["id"] == "6061" and gen["material"]["source"] == "detected"
    assert gen["params"]["material"] == "6061-T6 铝合金"
    assert gen["metrics"]["mass_kg"] == pytest.approx(round(gen["metrics"]["volume_mm3"] * 2.70 / 1e6, 3))
    svg = client.get(gen["drawing_svg_url"]).text
    assert "6061-T6 铝合金" in svg and "散热器" in svg and "20×鳍片" in svg

    # 3) material mentioned only in the prompt is detected (explicit grade beats generic words)
    gen = client.post("/api/generate", json={"prompt": "304 不锈钢 " + PROMPT}).json()
    assert gen["params"]["shape"] == "square_flange"
    assert gen["material"]["id"] == "304" and gen["material"]["source"] == "detected"
    assert gen["metrics"]["mass_kg"] == pytest.approx(round(gen["metrics"]["volume_mm3"] * 7.93 / 1e6, 3))
    svg = client.get(gen["drawing_svg_url"]).text
    assert "304 不锈钢" in svg and "酸洗钝化" in svg

    # 4) unknown selection falls back to detection/default instead of failing validation
    gen = client.post("/api/generate", json={"prompt": PROMPT, "material": "unobtainium"}).json()
    assert gen["material"]["id"] == "45" and gen["material"]["source"] == "default"
    assert gen["params"]["material"] == "45钢"


def test_bushing_cache_pipeline_uses_rotational_lathe_cell(client):
    gen = client.post("/api/generate", json={"prompt": "圆柱轴套，外径 50mm，内径 25mm，长 40mm"}).json()
    assert gen["source"] == "fallback"
    assert gen["params"]["shape"] == "bushing"
    assert gen["material"]["id"] == "45" and gen["material"]["source"] == "default"
    assert gen["metrics"]["mass_kg"] == pytest.approx(round(gen["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))
    assert gen["drawing_dxf_url"] == f"/files/{gen['task_id']}/final/drawing.dxf"
    assert gen["drawing_svg_url"] == f"/files/{gen['task_id']}/final/drawing.svg"
    assert gen["drawing_pdf_url"] == f"/files/{gen['task_id']}/final/drawing.pdf"
    assert gen["drawing_qa_url"] == f"/files/{gen['task_id']}/final/drawing_qa.json"
    assert gen["mbd_url"] == f"/files/{gen['task_id']}/final/mbd.json"
    assert gen["drawing_error"] is None
    # bushing has a non-blocking DFM warning (Ø25 bore close to the Ø50 OD): QA "warnings", still publishable
    qa = gen["drawing_qa"]
    assert qa["status"] == "warnings" and qa["publishable"] is True and qa["errors"] == []
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert qa["dfm"]["summary"]["error"] == 0 and qa["dfm"]["summary"]["warn"] >= 1
    assert any(item["rule_id"] == "HOLE_EDGE_DISTANCE" and item["severity"] == "warn" for item in qa["dfm"]["items"])
    assert any(w.startswith("DFM HOLE_EDGE_DISTANCE") for w in qa["warnings"])
    assert client.get(gen["drawing_pdf_url"]).content.startswith(b"%PDF")
    assert client.get(gen["mbd_url"]).json()["traceability"]["family"] == "rotational"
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
    assert report["part"]["drawing_pdf_url"] == gen["drawing_pdf_url"]
    assert report["part"]["drawing_qa"]["status"] == "warnings"
    assert report["part"]["drawing_qa"]["publishable"] is True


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
