"""Deterministic local trace + KPI generator used when virtual-path-sim is unreachable.

Produces the same normalized trace shape as the sim adapter so the frontend
playback is identical; NG parts are rejected at the `inspect` station according
to its scrap rate (0.08 by default).
"""
from __future__ import annotations

import math
import random
from typing import Any

from app.process.templates import TRAVEL_TIME_S, dist_mean, template_for
from app.sim.kpi import compute_takt, normalize_event


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[index]


def simulate_local(
    task_id: str,
    steps: list[dict[str, Any]],
    scenario: dict[str, Any],
    *,
    workpieces: int,
    seed: int,
    fallback_reason: str | None,
) -> dict[str, Any]:
    rng = random.Random(int(seed) * 7919 + 17)
    horizon = float(scenario["simulation"]["horizon"])
    count = len(steps)
    templates = [template_for(step["op"]) for step in steps]
    cycle_means = [dist_mean(t["cycle_time"]) for t in templates]

    inspect_idx: int | None = None
    for index in range(count - 1, -1, -1):
        if steps[index]["op"] == "inspect":
            inspect_idx = index
            break
    scrap_rate = float(templates[inspect_idx]["scrap_rate"]) if inspect_idx is not None else 0.0

    avail = [0.0] * count
    proc_total = [0.0] * count
    completed = [0] * count
    scrap_at = [0] * count
    events: list[dict[str, Any]] = []

    events.append({"t": 0.0, "type": "shift.change", "entityId": "shift_1", "entityType": "shift", "data": {"state": "on"}})
    for step in steps:
        events.append({"t": 0.0, "type": "machine.state", "entityId": step["station"], "entityType": "machine", "state": "starved"})
    for unit in range(1, workpieces + 1):
        events.append({
            "t": 0.0, "type": "job.arrive", "entityId": f"job_{unit}", "entityType": "job",
            "orderId": "wo_1", "productId": "p_part", "stationId": steps[0]["station"], "data": {"unit": unit},
        })

    good_units: list[tuple[str, float]] = []
    scrap_jobs: list[str] = []
    last_dispose = 0.0

    for unit in range(1, workpieces + 1):
        job_id = f"job_{unit}"
        prev_finish: float | None = None
        for index, step in enumerate(steps):
            station = step["station"]
            ready = 0.0 if prev_finish is None else prev_finish + TRAVEL_TIME_S
            start = max(avail[index], ready)
            dist = templates[index]["cycle_time"]
            if dist.get("dist") == "constant":
                cycle = float(dist.get("value", cycle_means[index]))
            else:
                cycle = cycle_means[index] * rng.uniform(0.9, 1.1)
            cycle = max(0.5, round(cycle, 3))
            finish = start + cycle
            avail[index] = finish
            proc_total[index] += cycle
            completed[index] += 1

            events.append({
                "t": start, "type": "job.start", "entityId": job_id, "entityType": "job",
                "orderId": "wo_1", "productId": "p_part", "stationId": station, "data": {"visit": index + 1},
            })
            events.append({"t": start, "type": "machine.state", "entityId": station, "entityType": "machine", "state": "processing"})

            scrapped = bool(index == inspect_idx and rng.random() < scrap_rate)
            events.append({
                "t": finish, "type": "job.finish", "entityId": job_id, "entityType": "job",
                "orderId": "wo_1", "productId": "p_part", "stationId": station,
                "data": {"scrapped": scrapped, "cycleTime": round(cycle, 2)},
            })
            # A following job starting at the same timestamp is appended later and wins the tie.
            events.append({
                "t": finish, "type": "machine.state", "entityId": station, "entityType": "machine",
                "state": "starved" if unit < workpieces else "idle",
            })

            if scrapped:
                scrap_at[index] += 1
                completed[index] -= 1
                scrap_jobs.append(job_id)
                last_dispose = max(last_dispose, finish)
                prev_finish = None
                break
            prev_finish = finish
            if index == count - 1:
                good_units.append((job_id, finish))
                last_dispose = max(last_dispose, finish)

    events.append({
        "t": last_dispose, "type": "order.done", "entityId": "wo_1", "entityType": "order",
        "orderId": "wo_1", "productId": "p_part",
        "data": {"produced": len(good_units), "scrap": len(scrap_jobs)},
    })
    events.sort(key=lambda item: item["t"])  # stable: preserves insertion order on ties
    trace = [normalize_event(item) for item in events]

    throughput = len(good_units)
    scrap = len(scrap_jobs)
    denom = throughput + scrap
    ng_rate = round(scrap / denom, 4) if denom > 0 else 0.0
    lead_times = [completion for _, completion in good_units]  # releaseAt = 0
    lead_avg = sum(lead_times) / len(lead_times) if lead_times else 0.0
    lead_p95 = _p95(lead_times)

    stations_kpi: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        # Same semantics as sim: utilisation = processing time / available shift time (horizon).
        utilization = min(1.0, proc_total[index] / max(1.0, horizon))
        stations_kpi.append({
            "station_id": step["station"],
            "utilization": round(utilization, 4),
            "completed_units": completed[index],
            "scrap_units": scrap_at[index],
            "oee": round(utilization, 4),
            "processing_s": round(proc_total[index], 2),
        })
    bottleneck = max(stations_kpi, key=lambda item: item["utilization"])["station_id"]
    last_station = steps[-1]["station"]
    cycle_time = compute_takt(trace, last_station, throughput, lead_avg, count)

    kpi = {
        "cycle_time": cycle_time,
        "ng_rate": ng_rate,
        "bottleneck": bottleneck,
        "throughput_units": throughput,
        "scrap_units": scrap,
        "lead_time_s": round(lead_avg, 2),
        "lead_time_p95_s": round(lead_p95, 2),
        "on_time_rate": 1.0,
        "max_utilization": max(item["utilization"] for item in stations_kpi),
        "stations": stations_kpi,
    }
    meta = {
        "source": "local-fallback",
        "scenario_id": scenario["scenarioId"],
        "run_id": None,
        "event_count": len(trace),
        "seeds": [int(seed)],
        "horizon_s": horizon,
        "workpieces": int(workpieces),
        "fallback_reason": fallback_reason,
    }
    return {"kpi": kpi, "trace": trace, "meta": meta}
