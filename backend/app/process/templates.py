"""Default station templates per operation (used by process and sim stages)."""
from __future__ import annotations

import copy
import math
from typing import Any

STATION_SPACING_MM = 3200.0
TRAVEL_TIME_S = 5.0
DEFAULT_NG_RATE = 0.08  # inspect station scrap rate (NG demo is driven only by S4)

_BASE = {
    "footprint": [2400.0, 1800.0],
    "clearance": 800.0,
    "buffer_in": 4,
    "buffer_out": 4,
}

_TURN_BASE = {
    "footprint": [2600.0, 1800.0],
    "clearance": 800.0,
    "buffer_in": 4,
    "buffer_out": 4,
}

OP_TEMPLATES: dict[str, dict[str, Any]] = {
    "mill": {
        **_BASE,
        "name": "Face milling",
        "model_id": "eq.cnc.mill@1.0.0",
        "equipment_name": "CNC Machining Center",
        "cycle_time": {"dist": "triangular", "min": 55.0, "mode": 65.0, "max": 80.0},
        # NG comes from the inspect station only: all other stations have scrapRate 0.
        "scrap_rate": 0.0,
    },
    "drill": {
        **_BASE,
        "name": "Drilling",
        "model_id": "eq.drill.radial@1.0.0",
        "equipment_name": "Radial Drilling Machine",
        "cycle_time": {"dist": "triangular", "min": 35.0, "mode": 42.0, "max": 55.0},
        "scrap_rate": 0.0,
    },
    "deburr": {
        **_BASE,
        "name": "Deburring",
        "model_id": "eq.deburr.bench@1.0.0",
        "equipment_name": "Deburring Bench",
        "cycle_time": {"dist": "constant", "value": 12.0},
        "scrap_rate": 0.0,
    },
    "inspect": {
        **_BASE,
        "name": "Vision inspection",
        "model_id": "eq.vision.inspect@1.0.0",
        "equipment_name": "Vision Inspection Station",
        "cycle_time": {"dist": "constant", "value": 8.0},
        "scrap_rate": DEFAULT_NG_RATE,
    },
    "turn": {
        **_TURN_BASE,
        "name": "CNC turning",
        "model_id": "eq.cnc.lathe@1.5.0",
        "equipment_name": "CNC Lathe",
        "cycle_time": {"dist": "triangular", "min": 42.0, "mode": 52.0, "max": 66.0},
        "scrap_rate": 0.0,
    },
    "bore": {
        **_TURN_BASE,
        "name": "Boring",
        "model_id": "eq.cnc.bore@1.0.0",
        "equipment_name": "CNC Boring Unit",
        "cycle_time": {"dist": "triangular", "min": 22.0, "mode": 28.0, "max": 36.0},
        "scrap_rate": 0.0,
    },
}

DEFAULT_OP_TEMPLATE: dict[str, Any] = {
    **_BASE,
    "name": "General machining",
    "model_id": "eq.generic.station@1.0.0",
    "equipment_name": "General Machining Station",
    "cycle_time": {"dist": "constant", "value": 15.0},
    "scrap_rate": 0.0,
}


def template_for(op: str, ng_rate: float | None = None) -> dict[str, Any]:
    """Return a copy of the station template for `op`; `inspect` scrap rate can be overridden."""
    key = (op or "").strip().lower()
    template = copy.deepcopy(OP_TEMPLATES.get(key, DEFAULT_OP_TEMPLATE))
    template["op"] = key or "generic"
    if key == "inspect" and ng_rate is not None:
        template["scrap_rate"] = max(0.0, min(0.5, float(ng_rate)))
    return template


def dist_mean(dist: dict[str, Any]) -> float:
    """Analytic mean of a Scenario v1 distribution object."""
    kind = dist.get("dist")
    try:
        if kind == "constant":
            return float(dist["value"])
        if kind == "uniform":
            return (float(dist["min"]) + float(dist["max"])) / 2.0
        if kind == "triangular":
            return (float(dist["min"]) + float(dist["mode"]) + float(dist["max"])) / 3.0
        if kind == "normal":
            return float(dist["mean"])
        if kind == "lognormal":
            return math.exp(float(dist["mu"]) + float(dist["sigma"]) ** 2 / 2.0)
        if kind == "exponential":
            return float(dist["mean"])
        if kind == "empirical":
            samples = [float(sample) for sample in (dist.get("samples") or [0.0])]
            return sum(samples) / len(samples) if samples else 0.0
    except (KeyError, TypeError, ValueError):
        return 0.0
    return 0.0
