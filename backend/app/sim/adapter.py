"""Process steps -> Scenario v1 -> virtual-path-sim (HTTP) -> KPI + normalized trace.

Falls back to the deterministic local trace generator when the sim service is
unreachable, rejects the scenario, or returns an unexpected payload.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx

from app.config import Settings
from app.process.templates import STATION_SPACING_MM, TRAVEL_TIME_S, dist_mean, template_for
from app.sim.kpi import compute_takt, normalize_event

_STATION_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
_HORIZON_MIN = 3600.0
_HORIZON_MAX = 86400.0


class SimUnavailable(RuntimeError):
    """Raised when the sim service cannot be used for this request."""


# Chosen so the 4-station flange chain (S1 mill | S2 drill | S3 deburr | S4 inspect)
# yields a stable 8 good / 2 NG-at-S4 outcome with seed 42, 10 workpieces and
# scrapRate 0.08 on the pinned sim commit. Changing it changes the demo pattern.
SCENARIO_ID_SALT = 1


def scenario_id_for_steps(steps: list[dict[str, Any]]) -> str:
    """Stable Scenario id derived from the process chain (NOT the task id).

    virtual-path-sim keys its deterministic RNG streams by `scenarioId`, so
    deriving the id from the chain makes repeated demos of the same process
    chain reproduce the same NG pattern with the same seed.
    """
    chain = "|".join(f"{step['station']}:{step['op']}" for step in steps)
    digest = hashlib.sha1(f"{chain}|{SCENARIO_ID_SALT}".encode("utf-8")).hexdigest()[:10]
    return f"scn_aifab_{digest}"


def _unique_station_ids(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(steps, start=1):
        step = dict(raw)
        candidate = str(step.get("station") or "").strip()
        if not _STATION_ID_RE.match(candidate) or len(candidate) > 32 or candidate in seen:
            candidate = f"S{index}"
            suffix = 1
            while candidate in seen:
                suffix += 1
                candidate = f"S{index}_{suffix}"
        seen.add(candidate)
        step["station"] = candidate
        op = str(step.get("op") or "generic").strip().lower()
        step["op"] = op or "generic"
        normalized.append(step)
    return normalized


def normalize_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Canonical step list returned by /api/simulate (station ids match the Scenario)."""
    result: list[dict[str, Any]] = []
    for raw in _unique_station_ids(steps):
        template = template_for(raw["op"])
        result.append({
            "op": raw["op"],
            "station": raw["station"],
            "name": str(raw.get("name") or template["name"]),
            "description": str(raw.get("description") or f"{template['name']} at {raw['station']}."),
        })
    return result


def estimate_horizon(steps: list[dict[str, Any]], workpieces: int) -> float:
    total_cycle = sum(dist_mean(template_for(step["op"])["cycle_time"]) for step in steps)
    travel = TRAVEL_TIME_S * max(0, len(steps) - 1)
    raw = max(_HORIZON_MIN, workpieces * (total_cycle + travel) * 3.0)
    rounded = float(int((raw + 599) // 600) * 600)
    return min(_HORIZON_MAX, rounded)


def build_scenario(
    task_id: str,
    normalized_steps: list[dict[str, Any]],
    workpieces: int,
    seed: int = 42,
    ng_rate: float | None = None,
) -> dict[str, Any]:
    """Build a Scenario v1 document for `normalized_steps` (see `normalize_steps`)."""
    horizon = estimate_horizon(normalized_steps, workpieces)
    templates = [
        template_for(step["op"], ng_rate=ng_rate if step["op"] == "inspect" else None)
        for step in normalized_steps
    ]
    stations: list[dict[str, Any]] = []
    x = 0.0
    for index, step in enumerate(normalized_steps):
        template = templates[index]
        if index > 0:
            prev = templates[index - 1]
            # Keep consecutive footprints apart by at least max(clearanceA, clearanceB) so larger
            # equipment (e.g. CNC lathe / boring station, 2600 mm wide) still passes sim rule LAYOUT.
            gap = (prev["footprint"][0] + template["footprint"][0]) / 2.0 + max(prev["clearance"], template["clearance"])
            x += max(STATION_SPACING_MM, gap)
        stations.append({
            "id": step["station"],
            "name": f"{step['station']} {step['name']}"[:200],
            "modelId": template["model_id"],
            "transform": {"pos": [x, 0, 0], "rotY": 0},
            "footprint": {"size": list(template["footprint"]), "clearance": template["clearance"]},
            "process": {"cycleTime": template["cycle_time"], "scrapRate": template["scrap_rate"]},
            "buffer": {"in": {"capacity": template["buffer_in"]}, "out": {"capacity": template["buffer_out"]}},
        })
    route = [step["station"] for step in normalized_steps]
    connections = [
        {
            "from": normalized_steps[i]["station"],
            "to": normalized_steps[i + 1]["station"],
            "type": "conveyor",
            "travelTime": TRAVEL_TIME_S,
        }
        for i in range(len(normalized_steps) - 1)
    ]
    return {
        "schemaVersion": "1.0",
        "scenarioId": scenario_id_for_steps(normalized_steps),
        "name": f"AI-Fab cell for {task_id}"[:200],
        "description": "Generated by virtual-path-ai-fab: "
        + " -> ".join(f"{s['op']}({s['station']})" for s in normalized_steps),
        "units": {"length": "mm", "time": "s", "upAxis": "Y"},
        "zones": [
            {
                "id": "zone_1",
                "name": "AI-Fab Cell",
                "lines": [{"id": "line_1", "name": "Line 1", "stations": stations}],
            }
        ],
        "products": [
            {"id": "p_part", "name": "AI-Fab workpiece", "route": route, "bom": ["mat_blank"]}
        ],
        "orders": [{"id": "wo_1", "productId": "p_part", "qty": int(workpieces), "releaseAt": 0}],
        "shifts": [{"id": "shift_1", "name": "Demo shift", "start": 0, "end": horizon}],
        "connections": connections,
        "simulation": {"horizon": horizon, "warmup": 0, "seeds": [int(seed)], "detail": "standard"},
        "metadata": {
            "author": "virtual-path-ai-fab",
            "notes": "Auto-generated process chain for simulation playback.",
        },
    }


class SimClient:
    """Thin HTTP client for the virtual-path-sim `/api/v1` endpoints we use."""

    def __init__(self, base_url: str, timeout_s: float = 20.0):
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s, trust_env=False)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SimClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @staticmethod
    def _check(response: httpx.Response, what: str) -> None:
        if response.status_code >= 400:
            body = response.text[:240].replace("\n", " ")
            raise SimUnavailable(f"sim {what} failed: HTTP {response.status_code}: {body}")

    def upsert_scenario(self, scenario: dict[str, Any]) -> None:
        scenario_id = scenario["scenarioId"]
        response = self._client.put(f"/api/v1/scenarios/{scenario_id}", json=scenario)
        if response.status_code == 404:
            response = self._client.post("/api/v1/scenarios", json=scenario)
            if response.status_code == 409:
                response = self._client.put(f"/api/v1/scenarios/{scenario_id}", json=scenario)
        self._check(response, "scenario upsert")

    def run(self, scenario_id: str, seed: int) -> dict[str, Any]:
        response = self._client.post(
            "/api/v1/sim-runs",
            json={"scenarioId": scenario_id, "seeds": [int(seed)], "detail": "standard"},
        )
        self._check(response, "sim run")
        try:
            record = response.json()
        except ValueError:
            raise SimUnavailable("sim run returned invalid JSON") from None
        if not isinstance(record, dict) or record.get("status") != "COMPLETED":
            status = record.get("status") if isinstance(record, dict) else None
            error = record.get("error") if isinstance(record, dict) else None
            raise SimUnavailable(f"sim run not completed (status={status}, error={error})")
        return record

    def events(self, run_id: str, seed: int) -> list[dict[str, Any]]:
        response = self._client.get(
            f"/api/v1/sim-runs/{run_id}/events",
            params={
                "seed": int(seed),
                "types": "job.arrive,job.start,job.finish,machine.state,order.done,shift.change",
            },
        )
        self._check(response, "event log")
        parsed: list[dict[str, Any]] = []
        for line in response.text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                raise SimUnavailable("sim event log contained invalid JSON") from None
            if isinstance(item, dict):
                parsed.append(item)
        return parsed


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _map_kpi(record: dict[str, Any], events: list[dict[str, Any]], steps: list[dict[str, Any]]) -> dict[str, Any]:
    kpis = record.get("kpis") or []
    first = kpis[0] if kpis and isinstance(kpis[0], dict) else {}
    aggregate = record.get("aggregate") if isinstance(record.get("aggregate"), dict) else {}

    throughput = int(aggregate.get("throughputUnits", first.get("throughputUnits", 0)) or 0)
    scrap = int(aggregate.get("scrapUnits", first.get("scrapUnits", 0)) or 0)
    denom = throughput + scrap
    ng_rate = round(scrap / denom, 4) if denom > 0 else 0.0
    lead = _num(aggregate.get("leadTimeAvgSec", first.get("leadTimeAvgSec", 0.0)))
    lead_p95 = _num(aggregate.get("leadTimeP95Sec", first.get("leadTimeP95Sec", 0.0)))
    on_time = _num(aggregate.get("onTimeRate", first.get("onTimeRate", 1.0)), 1.0)
    max_util = _num(aggregate.get("maximumUtilization", first.get("maximumUtilization", 0.0)))

    stations_raw = aggregate.get("stations")
    if not (isinstance(stations_raw, list) and stations_raw):
        stations_raw = first.get("stations") or []
    stations: list[dict[str, Any]] = []
    for item in stations_raw:
        if not isinstance(item, dict):
            continue
        stations.append({
            "station_id": str(item.get("stationId", "")),
            "utilization": round(_num(item.get("utilization")), 4),
            "completed_units": int(item.get("completedUnits", 0) or 0),
            "scrap_units": int(item.get("scrapUnits", 0) or 0),
            "oee": round(_num(item.get("oee")), 4),
            "processing_s": round(_num(item.get("processingSec")), 2),
        })

    # The aggregate KPI has no bottleneck ranking: take it from the per-seed KPI.
    bottlenecks = first.get("bottlenecks") or []
    if bottlenecks and isinstance(bottlenecks[0], dict) and bottlenecks[0].get("stationId"):
        bottleneck = str(bottlenecks[0]["stationId"])
    elif stations:
        bottleneck = max(stations, key=lambda s: s["utilization"])["station_id"]
    else:
        bottleneck = steps[0]["station"] if steps else ""

    last_station = steps[-1]["station"] if steps else ""
    cycle_time = compute_takt(events, last_station, throughput, lead, len(steps))
    return {
        "cycle_time": cycle_time,
        "ng_rate": ng_rate,
        "bottleneck": bottleneck,
        "throughput_units": throughput,
        "scrap_units": scrap,
        "lead_time_s": round(lead, 2),
        "lead_time_p95_s": round(lead_p95, 2),
        "on_time_rate": round(on_time, 4),
        "max_utilization": round(max_util, 4),
        "stations": stations,
    }


def map_sim_result(
    record: dict[str, Any],
    raw_events: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    scenario: dict[str, Any],
    seed: int,
    workpieces: int | None = None,
) -> dict[str, Any]:
    """Map a virtual-path-sim run record + NDJSON events to the AI-Fab contract shape."""
    events = [normalize_event(item) for item in raw_events if isinstance(item, dict)]
    events.sort(key=lambda e: e["t"])  # stable: equal timestamps keep their log order
    kpi = _map_kpi(record, events, steps)
    planned = int(workpieces) if workpieces is not None else kpi["throughput_units"] + kpi["scrap_units"]
    meta = {
        "source": "sim",
        "scenario_id": scenario["scenarioId"],
        "run_id": str(record.get("runId") or ""),
        "event_count": len(events),
        "seeds": record.get("seeds") or [int(seed)],
        "horizon_s": float(scenario["simulation"]["horizon"]),
        "workpieces": planned,
        "fallback_reason": None,
    }
    return {"kpi": kpi, "trace": events, "meta": meta}


def simulate(
    *,
    task_id: str,
    steps: list[dict[str, Any]],
    workpieces: int,
    seed: int,
    settings: Settings,
    ng_rate: float | None = None,
) -> dict[str, Any]:
    """Run the process chain on virtual-path-sim; fall back to the local trace generator."""
    normalized = normalize_steps(steps)
    scenario = build_scenario(task_id, normalized, workpieces, seed=seed, ng_rate=ng_rate)

    fallback_reason: str | None = None
    try:
        with SimClient(settings.sim_url, settings.sim_timeout_s) as client:
            client.upsert_scenario(scenario)
            record = client.run(scenario["scenarioId"], seed)
            raw_events = client.events(str(record.get("runId") or ""), seed)
        mapped = map_sim_result(record, raw_events, normalized, scenario, seed, workpieces=workpieces)
        return {
            "task_id": task_id,
            "steps": normalized,
            "kpi": mapped["kpi"],
            "trace": mapped["trace"],
            "meta": mapped["meta"],
        }
    except (SimUnavailable, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        fallback_reason = f"{type(exc).__name__}: {exc}"[:300]

    from app.sim.local_fallback import simulate_local

    local = simulate_local(
        task_id, normalized, scenario, workpieces=workpieces, seed=seed, fallback_reason=fallback_reason
    )
    return {
        "task_id": task_id,
        "steps": normalized,
        "kpi": local["kpi"],
        "trace": local["trace"],
        "meta": local["meta"],
    }
