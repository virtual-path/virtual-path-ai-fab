from __future__ import annotations

import pytest

from app.report.builder import NG_RATE_LIMIT, ReportIncomplete, build_report, render_report_html


def _task(ng_rate: float, throughput: int, scrap: int, *, sim_source: str = "sim") -> dict:
    return {
        "id": "tsk_report01",
        "prompt": "方形法兰盘 <script>alert(1)</script>",
        "generate": {
            "source": "fallback",
            "retries": 0,
            "model": None,
            "stl_url": "/files/tsk_report01/final/part.stl",
            "step_url": "/files/tsk_report01/final/part.step",
            "params": {"center_bore_d_mm": 30.0},
            "metrics": {"triangles": 100},
        },
        "process": {"steps": [{"op": "inspect", "station": "S4", "name": "Vision inspection"}], "summary": "x"},
        "simulate": {
            "steps": [{"op": "inspect", "station": "S4", "name": "Vision inspection"}],
            "kpi": {
                "cycle_time": 60.0,
                "ng_rate": ng_rate,
                "bottleneck": "S1",
                "throughput_units": throughput,
                "scrap_units": scrap,
                "lead_time_s": 200.0,
                "lead_time_p95_s": 300.0,
                "on_time_rate": 1.0,
                "max_utilization": 0.2,
                "stations": [
                    {"station_id": "S1", "utilization": 0.2, "completed_units": 10, "scrap_units": 0, "oee": 0.2},
                    {"station_id": "S4", "utilization": 0.05, "completed_units": throughput, "scrap_units": scrap, "oee": 0.04},
                ],
            },
            "trace": [
                {"t": 10.0, "type": "job.finish", "entityId": "job_1", "stationId": "S4", "data": {"scrapped": False}},
                {"t": 20.5, "type": "job.finish", "entityId": "job_2", "stationId": "S4", "data": {"scrapped": True}},
            ],
            "meta": {"source": sim_source, "run_id": "run_x", "event_count": 2, "scenario_id": "scn_x", "workpieces": 10},
        },
    }


def test_incomplete_task_is_rejected():
    with pytest.raises(ReportIncomplete):
        build_report({"id": "tsk_x", "prompt": "p", "generate": None, "process": None, "simulate": None})
    with pytest.raises(ReportIncomplete):
        build_report({"id": "tsk_x", "prompt": "p", "generate": {"source": "fallback"}, "process": None, "simulate": None})


def test_feasible_verdict_at_or_below_thresholds():
    report = build_report(_task(ng_rate=NG_RATE_LIMIT, throughput=9, scrap=1))
    assert report["verdict"] == "FEASIBLE"
    assert report["verdict_label"] == "可行"
    assert report["simulation"]["ng_events"] == [{"t": 20.5, "job_id": "job_2", "station": "S4"}]
    assert any("S1" in line for line in report["findings"])
    assert any("S1" in line for line in report["suggestions"])


def test_high_ng_rate_is_conditional():
    report = build_report(_task(ng_rate=0.21, throughput=8, scrap=2))
    assert report["verdict"] == "CONDITIONAL"
    assert report["verdict_label"] == "有条件可行"


def test_low_throughput_is_conditional():
    # NG rate is fine (4%) but only 4 of the 10 planned workpieces came out good.
    report = build_report(_task(ng_rate=0.04, throughput=4, scrap=1))
    assert report["verdict"] == "CONDITIONAL"


def test_local_fallback_is_disclosed_in_findings_and_suggestions():
    report = build_report(_task(ng_rate=0.0, throughput=10, scrap=0, sim_source="local-fallback"))
    assert any("local fallback" in line for line in report["findings"])
    assert any("virtual-path-sim" in line for line in report["suggestions"])


def test_html_report_escapes_prompt_injection():
    html = render_report_html(build_report(_task(ng_rate=0.0, throughput=10, scrap=0)))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "可行性报告" in html
    assert "可行" in html


def test_report_part_includes_drawing_urls_and_html_links():
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    task["generate"]["drawing_dxf_url"] = "/files/tsk_report01/final/drawing.dxf"
    task["generate"]["drawing_svg_url"] = "/files/tsk_report01/final/drawing.svg"
    report = build_report(task)
    assert report["part"]["drawing_dxf_url"] == "/files/tsk_report01/final/drawing.dxf"
    assert report["part"]["drawing_svg_url"] == "/files/tsk_report01/final/drawing.svg"
    assert report["part"]["stl_url"] == "/files/tsk_report01/final/part.stl"
    html = render_report_html(report)
    assert "工程图" in html
    assert 'href="/files/tsk_report01/final/drawing.dxf"' in html
    assert 'href="/files/tsk_report01/final/drawing.svg"' in html


def test_report_part_drawing_urls_are_null_when_missing():
    report = build_report(_task(ng_rate=0.0, throughput=10, scrap=0))
    assert report["part"]["drawing_dxf_url"] is None
    assert report["part"]["drawing_svg_url"] is None
    html = render_report_html(report)
    assert "Engineering drawing" not in html
    assert "drawing.dxf" not in html


def test_legacy_payload_without_material_defaults_to_45_steel():
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    task["generate"]["metrics"] = {"triangles": 100, "volume_mm3": 161286.8}
    report = build_report(task)
    part = report["part"]
    assert part["material"] == {"id": "45", "name": "45钢", "standard": "GB/T 699-2015", "source": "default"}
    # mass is derived from the stored volume and the default density (7.85 g/cm^3)
    assert part["mass_kg"] == 1.266
    assert part["assumptions"] == []
    assert any("Part material: 45钢 (GB/T 699-2015), estimated mass 1.266 kg." == line for line in report["findings"])
    # legacy params["material"] (written by the generate pipeline) is honoured for the name
    task["generate"]["params"]["material"] = "40Cr"
    task["generate"]["metrics"] = {"triangles": 100}
    report = build_report(task)
    assert report["part"]["material"] == {"id": "40cr", "name": "40Cr", "standard": "GB/T 3077-2015", "source": "default"}
    assert report["part"]["mass_kg"] is None
    html = render_report_html(report)
    assert "40Cr" in html and "GB/T 3077-2015" in html
    assert "重量约" not in html


def test_report_includes_material_mass_and_assumptions():
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    task["generate"].update({
        "material": {
            "id": "6061", "name": "6061-T6 铝合金", "category": "变形铝合金", "standard": "GB/T 3191-2019",
            "density_g_cm3": 2.70, "heat_treatment": "T6 供货状态（固溶+人工时效）", "hardness": "HBW 95",
            "surface_treatment": "阳极氧化（本色或黑色）", "source": "detected",
        },
        "metrics": {"triangles": 100, "volume_mm3": 100000.0, "mass_kg": 0.27},
        "assumptions": ["未注明外形与厚度：取 120×120×12mm", "四角 4 个 M8 按通孔 Ø8.4 建模", "<b>粗体</b>"],
    })
    report = build_report(task)
    part = report["part"]
    assert part["material"] == {"id": "6061", "name": "6061-T6 铝合金", "standard": "GB/T 3191-2019", "source": "detected"}
    assert part["mass_kg"] == 0.27
    assert part["assumptions"] == ["未注明外形与厚度：取 120×120×12mm", "四角 4 个 M8 按通孔 Ø8.4 建模", "<b>粗体</b>"]
    assert "Part material: 6061-T6 铝合金 (GB/T 3191-2019), estimated mass 0.270 kg." in report["findings"]
    assert any("3 design assumption(s)" in line for line in report["findings"])
    assert part["params"] == {"center_bore_d_mm": 30.0}
    assert part["metrics"]["mass_kg"] == 0.27

    html = render_report_html(report)
    for needle in (
        "6061-T6 铝合金", "GB/T 3191-2019", "提示词识别", "重量约 0.270 kg",
        "设计假设", "未注明外形与厚度：取 120×120×12mm", "四角 4 个 M8 按通孔 Ø8.4 建模",
    ):
        assert needle in html, needle
    assert "<b>粗体</b>" not in html and "&lt;b&gt;粗体&lt;/b&gt;" in html
    assert "center_bore_d_mm" in html


def test_report_part_includes_pdf_qa_and_mbd_summary():
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    sha = "ab" * 32
    task["generate"].update({
        "drawing_dxf_url": "/files/tsk_report01/final/drawing.dxf",
        "drawing_svg_url": "/files/tsk_report01/final/drawing.svg",
        "drawing_pdf_url": "/files/tsk_report01/final/drawing.pdf",
        "drawing_qa_url": "/files/tsk_report01/final/drawing_qa.json",
        "mbd_url": "/files/tsk_report01/final/mbd.json",
        "drawing_qa": {
            "status": "warnings",
            "publishable": True,
            "drawing_number": "VP-SQUARE_FLANGE-AB12",
            "revision": "A",
            "generated_at": "2026-12-29",
            "geometry_sha256": sha,
            "errors": [],
            "warnings": ["DFM HOLE_EDGE_DISTANCE: 孔中心到边距离不足"],
            "summary": {"pass": 14, "warn": 0, "fail": 0},
            "dfm": {
                "items": [{"rule_id": "HOLE_EDGE_DISTANCE", "severity": "warn", "title": "t", "message": "m", "suggestion": "s", "targets": ["G-HOLE-02"]}],
                "summary": {"error": 0, "warn": 1, "info": 2},
            },
            "checks": [{"id": "MBD-STRUCTURE", "title": "t", "status": "pass", "detail": "ok"}],
        },
    })
    report = build_report(task)
    part = report["part"]
    assert part["drawing_pdf_url"] == "/files/tsk_report01/final/drawing.pdf"
    assert part["drawing_qa_url"] == "/files/tsk_report01/final/drawing_qa.json"
    assert part["mbd_url"] == "/files/tsk_report01/final/mbd.json"
    qa = part["drawing_qa"]
    assert qa["status"] == "warnings" and qa["publishable"] is True
    assert qa["drawing_number"] == "VP-SQUARE_FLANGE-AB12" and qa["revision"] == "A"
    assert qa["geometry_sha256"] == sha and qa["generated_at"] == "2026-12-29"
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert qa["dfm"] == {"error": 0, "warn": 1, "info": 2}
    assert qa["errors"] == []
    assert "checks" not in qa  # report keeps only a compact QA summary
    assert any(
        "Engineering drawing QA gate passed with warnings (VP-SQUARE_FLANGE-AB12)" in line
        and "DFM 0 error / 1 warn / 2 info" in line
        for line in report["findings"]
    )
    assert not any("QA gate blocked publishing" in s for s in report["suggestions"])

    html = render_report_html(report)
    assert 'href="/files/tsk_report01/final/drawing.pdf"' in html and ">PDF</a>" in html
    assert 'href="/files/tsk_report01/final/drawing_qa.json"' in html and ">QA 报告 JSON</a>" in html
    assert 'href="/files/tsk_report01/final/mbd.json"' in html and ">MBD JSON</a>" in html
    assert "工程图 QA 有警告" in html and "VP-SQUARE_FLANGE-AB12" in html
    assert "abababababab" in html
    assert "DFM 0 error / 1 warn / 2 info" in html


def test_report_failed_qa_is_flagged_and_legacy_payload_stays_clean():
    # legacy payload: no PDF / QA / MBD fields -> None, no drawing or QA block in HTML
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    report = build_report(task)
    assert report["part"]["drawing_pdf_url"] is None
    assert report["part"]["drawing_qa_url"] is None
    assert report["part"]["mbd_url"] is None
    assert report["part"]["drawing_qa"] is None
    html = render_report_html(report)
    assert "工程图 QA" not in html and "Engineering drawing" not in html and "drawing.pdf" not in html
    assert not any("Engineering drawing QA gate" in line for line in report["findings"])

    # QA-blocked payload: no dxf/svg/pdf URLs, QA report + MBD JSON remain for diagnosis
    task["generate"].update({
        "drawing_error": "QA 门禁未通过，已阻止发布：HOLE-CALLOUTS: missing callout",
        "drawing_qa_url": "/files/tsk_report01/final/drawing_qa.json",
        "mbd_url": "/files/tsk_report01/final/mbd.json",
        "drawing_qa": {
            "status": "failed",
            "publishable": False,
            "drawing_number": "VP-SQUARE_FLANGE-0000",
            "revision": "A",
            "geometry_sha256": "cd" * 32,
            "errors": ["HOLE-CALLOUTS: missing callout"],
            "warnings": [],
            "summary": {"pass": 13, "warn": 0, "fail": 1},
            "dfm": {"items": [], "summary": {"error": 0, "warn": 0, "info": 2}},
        },
    })
    report = build_report(task)
    assert report["part"]["drawing_dxf_url"] is None and report["part"]["drawing_pdf_url"] is None
    qa = report["part"]["drawing_qa"]
    assert qa["status"] == "failed" and qa["publishable"] is False
    assert qa["errors"] == ["HOLE-CALLOUTS: missing callout"]
    assert any("Engineering drawing QA gate FAILED (VP-SQUARE_FLANGE-0000)" in line for line in report["findings"])
    assert any("QA gate blocked publishing" in line for line in report["suggestions"])
    html = render_report_html(report)
    assert "工程图 QA 未通过" in html and "QA 报告 JSON" in html and "MBD JSON" in html
    assert "错误：" in html and "HOLE-CALLOUTS: missing callout" in html
    assert "Engineering drawing" in html  # QA / MBD links still render the drawing block


def test_report_mass_is_derived_from_volume_when_mass_kg_is_missing():
    task = _task(ng_rate=0.0, throughput=10, scrap=0)
    task["generate"].update({
        "material": {
            "id": "304", "name": "304 不锈钢", "standard": "GB/T 1220-2007", "density_g_cm3": 7.93, "source": "selected",
        },
        "metrics": {"triangles": 100, "volume_mm3": 500000.0},
        "assumptions": [],
    })
    report = build_report(task)
    assert report["part"]["material"]["id"] == "304" and report["part"]["material"]["source"] == "selected"
    assert report["part"]["mass_kg"] == 3.965  # 500000 mm^3 * 7.93 g/cm^3 / 1e6
    assert report["part"]["assumptions"] == []
    assert not any("design assumption" in line for line in report["findings"])
    html = render_report_html(report)
    assert "手动选择" in html and "材料 304 不锈钢（GB/T 1220-2007）" in html
    assert "设计假设" not in html
