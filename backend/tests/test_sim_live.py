"""Live integration test against a running virtual-path-sim (opt-in).

Set AIFAB_TEST_SIM_URL (e.g. http://localhost:18090 pointing at a throwaway
sim instance) to enable. Skipped by default so the offline suite stays green.
"""
from __future__ import annotations

import os
from dataclasses import replace

import pytest

from app.config import get_settings
from app.process.generator import generate_process
from app.sim.adapter import simulate

LIVE_SIM_URL = os.environ.get("AIFAB_TEST_SIM_URL")


@pytest.mark.skipif(not LIVE_SIM_URL, reason="set AIFAB_TEST_SIM_URL to run against a live virtual-path-sim")
def test_live_sim_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    base = get_settings()
    settings = replace(base, sim_url=LIVE_SIM_URL, sim_timeout_s=20.0)
    settings.ensure_dirs()

    plan = generate_process({
        "shape": "square_flange",
        "size_mm": 120.0,
        "thickness_mm": 12.0,
        "center_bore_d_mm": 30.0,
        "corner_hole_count": 4,
        "corner_hole": "M8",
        "corner_hole_d_mm": 8.4,
    })
    result = simulate(
        task_id="tsk_live_test",
        steps=plan["steps"],
        workpieces=10,
        seed=42,
        settings=settings,
    )
    assert result["meta"]["source"] == "sim", result["meta"]
    assert result["meta"]["run_id"]
    assert result["kpi"]["throughput_units"] + result["kpi"]["scrap_units"] == 10
    assert result["kpi"]["bottleneck"] in {"S1", "S2", "S3", "S4"}
    assert 0.0 <= result["kpi"]["ng_rate"] <= 1.0
    ng = [e for e in result["trace"] if e["type"] == "job.finish" and e["data"].get("scrapped")]
    assert len(ng) == result["kpi"]["scrap_units"]
    assert all(event["stationId"] == "S4" for event in ng)
    assert result["trace"] == sorted(result["trace"], key=lambda event: event["t"])
    assert result["meta"]["event_count"] == len(result["trace"])
