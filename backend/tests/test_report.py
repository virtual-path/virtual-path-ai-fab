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
