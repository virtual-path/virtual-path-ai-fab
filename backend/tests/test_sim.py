from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from app.process.generator import generate_process
from app.sim.adapter import build_scenario, map_sim_result, normalize_steps, scenario_id_for_steps
from app.sim.local_fallback import simulate_local

FIXTURES = Path(__file__).parent / "fixtures"
SCENARIO_SCHEMA = json.loads((FIXTURES / "scenario.v1.schema.json").read_text(encoding="utf-8"))

FLANGE_PARAMS = {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
}


def _flange_steps():
    return normalize_steps(generate_process(FLANGE_PARAMS)["steps"])


def _steps_without_holes():
    return normalize_steps(generate_process({"shape": "blank", "size_mm": 50.0})["steps"])


def test_scenario_matches_scenario_v1_schema():
    steps = _flange_steps()
    scenario = build_scenario("tsk_abc123", steps, 10, seed=42)
    jsonschema.validate(scenario, SCENARIO_SCHEMA)
    # The scenario id is derived from the process chain, never from the task id,
    # so repeated demos of the same chain reproduce the same sim RNG streams.
    assert scenario["scenarioId"] == scenario_id_for_steps(steps)
    assert scenario["scenarioId"].startswith("scn_aifab_")
    other_task = build_scenario("tsk_zzz999", steps, 10, seed=42)
    assert other_task["scenarioId"] == scenario["scenarioId"]
    shorter = build_scenario("tsk_abc123", _steps_without_holes(), 10, seed=42)
    assert shorter["scenarioId"] != scenario["scenarioId"]
    assert scenario["simulation"]["warmup"] == 0
    assert scenario["simulation"]["seeds"] == [42]
    assert scenario["orders"][0]["qty"] == 10
    horizon = scenario["simulation"]["horizon"]
    assert horizon >= 3600
    assert scenario["shifts"][0]["end"] == horizon
    assert scenario["products"][0]["route"] == ["S1", "S2", "S3", "S4"]
    assert [c["from"] for c in scenario["connections"]] == ["S1", "S2", "S3"]
    stations = scenario["zones"][0]["lines"][0]["stations"]
    assert stations[3]["process"]["scrapRate"] == pytest.approx(0.08)
    # the inspect station drives the NG demo
    assert stations[0]["process"]["scrapRate"] < 0.05


BUSHING_PARAMS = {
    "shape": "bushing",
    "outer_d_mm": 50.0,
    "inner_d_mm": 25.0,
    "length_mm": 40.0,
}


def test_rotational_bushing_chain_builds_valid_scenario_v1():
    plan = generate_process(BUSHING_PARAMS)
    assert plan["family"] == "rotational"
    assert [step["op"] for step in plan["steps"]] == ["turn", "bore", "deburr", "inspect"]

    steps = normalize_steps(plan["steps"])
    assert [step["name"] for step in steps] == ["CNC turning", "Boring", "Deburring", "Vision inspection"]
    scenario = build_scenario("tsk_bushing", steps, 10, seed=42)
    jsonschema.validate(scenario, SCENARIO_SCHEMA)

    stations = scenario["zones"][0]["lines"][0]["stations"]
    assert [station["modelId"] for station in stations] == [
        "eq.cnc.lathe@1.5.0",
        "eq.cnc.bore@1.0.0",
        "eq.deburr.bench@1.0.0",
        "eq.vision.inspect@1.0.0",
    ]
    assert stations[0]["process"]["cycleTime"] == {"dist": "triangular", "min": 42.0, "mode": 52.0, "max": 66.0}
    assert stations[1]["process"]["cycleTime"] == {"dist": "triangular", "min": 22.0, "mode": 28.0, "max": 36.0}
    assert stations[0]["footprint"]["size"] == [2600.0, 1800.0]
    assert stations[0]["footprint"]["clearance"] == 800.0
    assert stations[0]["buffer"] == {"in": {"capacity": 4}, "out": {"capacity": 4}}
    assert stations[0]["process"]["scrapRate"] == 0.0
    assert stations[1]["process"]["scrapRate"] == 0.0
    assert stations[3]["process"]["scrapRate"] == pytest.approx(0.08)
    assert scenario["products"][0]["route"] == ["S1", "S2", "S3", "S4"]
    assert scenario["scenarioId"] != build_scenario("tsk_bushing", _flange_steps(), 10, seed=42)["scenarioId"]

    # The deterministic local fallback also runs the rotational chain end to end.
    result = simulate_local("tsk_bushing", steps, scenario, workpieces=10, seed=42, fallback_reason="offline")
    kpi, trace = result["kpi"], result["trace"]
    assert kpi["throughput_units"] + kpi["scrap_units"] == 10
    assert kpi["bottleneck"] == "S1"
    ng = [event for event in trace if event["type"] == "job.finish" and event["data"].get("scrapped")]
    assert len(ng) == kpi["scrap_units"]
    assert all(event["stationId"] == "S4" for event in ng)


def test_stepped_shaft_chain_without_holes_is_valid_scenario_v1():
    params = {
        "shape": "stepped_shaft",
        "total_length_mm": 120.0,
        "end_d_mm": 20.0,
        "mid_d_mm": 30.0,
        "mid_length_mm": 60.0,
        "keyway_width_mm": 6.0,
        "keyway_depth_mm": 3.0,
        "keyway_length_mm": 36.0,
    }
    plan = generate_process(params)
    assert [step["op"] for step in plan["steps"]] == ["turn", "deburr", "inspect"]
    steps = normalize_steps(plan["steps"])
    scenario = build_scenario("tsk_shaft", steps, 5, seed=7)
    jsonschema.validate(scenario, SCENARIO_SCHEMA)
    stations = scenario["zones"][0]["lines"][0]["stations"]
    assert [station["modelId"] for station in stations] == [
        "eq.cnc.lathe@1.5.0", "eq.deburr.bench@1.0.0", "eq.vision.inspect@1.0.0",
    ]
    assert [connection["from"] for connection in scenario["connections"]] == ["S1", "S2"]


def test_station_spacing_respects_footprint_clearance_for_large_equipment():
    # Rotational chain adds wider 2600 mm stations (turn / bore): the adapter must widen the
    # spacing instead of emitting a scenario that fails sim rule LAYOUT_CLEARANCE_VIOLATION.
    params = {"shape": "bushing", "outer_d_mm": 50.0, "inner_d_mm": 25.0, "length_mm": 40.0}
    steps = normalize_steps(generate_process(params)["steps"])
    assert [s["op"] for s in steps] == ["turn", "bore", "deburr", "inspect"]
    scenario = build_scenario("tsk_rot", steps, 6, seed=42)
    jsonschema.validate(scenario, SCENARIO_SCHEMA)
    station_list = scenario["zones"][0]["lines"][0]["stations"]
    for prev, cur in zip(station_list, station_list[1:]):
        gap = abs(cur["transform"]["pos"][0] - prev["transform"]["pos"][0])
        need = (
            (prev["footprint"]["size"][0] + cur["footprint"]["size"][0]) / 2.0
            + max(prev["footprint"]["clearance"], cur["footprint"]["clearance"])
        )
        assert gap >= need, f"{prev['id']} -> {cur['id']} gap {gap} < required {need}"
    # Existing 2400 mm-wide prismatic stations keep the original 3200 mm pitch (no KPI drift).
    flange = build_scenario("tsk_flange", _flange_steps(), 10, seed=42)
    xs = [s["transform"]["pos"][0] for s in flange["zones"][0]["lines"][0]["stations"]]
    assert xs == [0.0, 3200.0, 6400.0, 9600.0]


def test_station_ids_are_sanitized_and_unique():
    steps = normalize_steps([
        {"op": "mill", "station": "bad id!"},
        {"op": "inspect", "station": "bad id!"},
    ])
    assert [s["station"] for s in steps] == ["S1", "S2"]


def test_local_fallback_trace_and_kpi_are_consistent():
    steps = _flange_steps()
    scenario = build_scenario("tsk_local", steps, 10, seed=42)
    result = simulate_local("tsk_local", steps, scenario, workpieces=10, seed=42, fallback_reason="offline")
    assert result["meta"]["source"] == "local-fallback"
    assert result["meta"]["fallback_reason"] == "offline"
    kpi, trace = result["kpi"], result["trace"]
    assert kpi["throughput_units"] + kpi["scrap_units"] == 10
    assert kpi["ng_rate"] == pytest.approx(kpi["scrap_units"] / 10, abs=1e-4)
    assert kpi["bottleneck"] == "S1"
    assert trace == sorted(trace, key=lambda event: event["t"])
    assert {event["type"] for event in trace} >= {"job.arrive", "job.start", "job.finish", "order.done"}
    ng = [e for e in trace if e["type"] == "job.finish" and e["data"].get("scrapped")]
    assert len(ng) == kpi["scrap_units"]
    assert all(event["stationId"] == "S4" for event in ng)
    assert 0 < kpi["cycle_time"] < 200
    assert kpi["max_utilization"] <= 1.0


def test_local_fallback_is_deterministic():
    steps = _flange_steps()
    scenario = build_scenario("tsk_det", steps, 10, seed=7)
    first = simulate_local("tsk_det", steps, scenario, workpieces=10, seed=7, fallback_reason=None)
    second = simulate_local("tsk_det", steps, scenario, workpieces=10, seed=7, fallback_reason=None)
    assert first["trace"] == second["trace"]
    assert first["kpi"] == second["kpi"]


def test_map_sim_result_uses_kpis_for_bottleneck_and_aggregate_for_scalars():
    # Mirrors a real virtual-path-sim SimRunRecord: `aggregate` has no bottlenecks field.
    record = {
        "runId": "run_x",
        "status": "COMPLETED",
        "seeds": [42],
        "kpis": [{"bottlenecks": [{"rank": 1, "stationId": "S1", "utilization": 0.09}], "eventCount": 3}],
        "aggregate": {
            "throughputUnits": 8,
            "scrapUnits": 2,
            "leadTimeAvgSec": 100.0,
            "leadTimeP95Sec": 150.0,
            "onTimeRate": 1.0,
            "maximumUtilization": 0.2,
            "stations": [
                {
                    "stationId": "S1",
                    "utilization": 0.2,
                    "completedUnits": 10,
                    "scrapUnits": 0,
                    "oee": 0.2,
                    "processingSec": 100.0,
                }
            ],
        },
    }
    events = [
        {"t": 0, "type": "job.arrive", "entityId": "job_1", "entityType": "job", "stationId": "S1"},
        {"t": 10, "type": "job.finish", "entityId": "job_1", "entityType": "job", "stationId": "S4", "data": {"scrapped": False}},
        {"t": 30, "type": "job.finish", "entityId": "job_2", "entityType": "job", "stationId": "S4", "data": {"scrapped": False}},
    ]
    steps = _flange_steps()
    scenario = build_scenario("tsk_map", steps, 10, seed=42)
    mapped = map_sim_result(record, events, steps, scenario, 42, workpieces=10)
    assert mapped["meta"]["source"] == "sim"
    assert mapped["meta"]["run_id"] == "run_x"
    assert mapped["meta"]["workpieces"] == 10
    assert mapped["kpi"]["bottleneck"] == "S1"
    assert mapped["kpi"]["ng_rate"] == pytest.approx(0.2)
    assert mapped["kpi"]["cycle_time"] == pytest.approx(20.0)
    assert mapped["kpi"]["stations"][0]["station_id"] == "S1"
    assert mapped["kpi"]["stations"][0]["oee"] == pytest.approx(0.2)
    assert mapped["trace"][0]["t"] == 0.0
