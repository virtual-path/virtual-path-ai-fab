"""Rule/template-first CAD params -> process plan (`steps`).

The plan is deterministic: planar blank -> mill, holes -> drill, edges ->
deburr, final quality gate -> inspect. The LLM is never needed here (an
optional description pass can be layered on later).
"""
from __future__ import annotations

from typing import Any

from app.process.templates import DEFAULT_NG_RATE, template_for

_BORE_KEYS = (
    "center_bore_d_mm", "centre_bore_d_mm", "center_bore_mm", "center_hole_d_mm",
    "centre_hole_d_mm", "bore_d_mm", "inner_d_mm", "inner_diameter_mm",
)


def _pos_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _pos_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def derive_features(params: dict[str, Any]) -> dict[str, Any]:
    """Extract hole groups and geometric hints from CAD `params` (tolerant of unknown keys)."""
    data = params if isinstance(params, dict) else {}
    groups: list[dict[str, Any]] = []

    for key in _BORE_KEYS:
        diameter = _pos_float(data.get(key))
        if diameter:
            groups.append({"count": 1, "diameter_mm": diameter, "label": "centre bore"})
            break

    corner_count = _pos_int(data.get("corner_hole_count"))
    if corner_count:
        groups.append({
            "count": corner_count,
            "diameter_mm": _pos_float(data.get("corner_hole_d_mm")),
            "label": str(data.get("corner_hole") or "corner") + " corner holes",
        })

    hole_count = _pos_int(data.get("hole_count"))
    if hole_count:
        groups.append({
            "count": hole_count,
            "diameter_mm": _pos_float(data.get("hole_d_mm")),
            "label": "mounting holes",
        })

    extra_holes = data.get("holes")
    if isinstance(extra_holes, list) and extra_holes:
        groups.append({"count": len(extra_holes), "diameter_mm": None, "label": "holes"})

    if not groups and _pos_float(data.get("hole_d_mm")):
        groups.append({"count": 1, "diameter_mm": _pos_float(data.get("hole_d_mm")), "label": "hole"})

    total_holes = sum(int(group["count"]) for group in groups)
    has_geometry = bool(data)
    return {"hole_groups": groups, "total_holes": total_holes, "has_geometry": has_geometry}


def _describe_holes(groups: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for group in groups:
        diameter = group.get("diameter_mm")
        dia = f"Ø{diameter:g} mm " if diameter else ""
        parts.append(f"{group['count']} x {dia}{group['label']}")
    return "; ".join(parts)


def generate_process(params: dict[str, Any], ng_rate: float | None = None) -> dict[str, Any]:
    """Map CAD params to an ordered list of steps (`op`, `station`, `name`, `description`)."""
    features = derive_features(params)
    steps: list[dict[str, str]] = []
    rules: list[str] = []
    counter = {"n": 0}

    def add(op: str, description: str) -> str:
        counter["n"] += 1
        station = f"S{counter['n']}"
        template = template_for(op, ng_rate=ng_rate if op == "inspect" else None)
        text = description.replace("{station}", station)
        steps.append({"op": op, "station": station, "name": template["name"], "description": text})
        return station

    station = add("mill", "Face the blank and mill the outer contour.")
    rules.append(f"blank geometry -> mill ({station})")

    if features["total_holes"] > 0:
        description = f"Drill {features['total_holes']} hole(s): {_describe_holes(features['hole_groups'])}."
        station = add("drill", description)
        rules.append(f"hole features ({features['total_holes']}) -> drill ({station})")
    else:
        rules.append("no hole features -> drill skipped")

    station = add("deburr", "Deburr all edges and hole rims.")
    rules.append(f"machined edges -> deburr ({station})")

    station = add("inspect", "Vision inspection gate; NG parts are rejected at {station}.")
    rules.append(f"final quality gate -> inspect ({station}, NG scrap rate {ng_rate if ng_rate is not None else DEFAULT_NG_RATE:.0%})")

    summary = " -> ".join(step["name"] for step in steps) + f" ({len(steps)} stations)"
    return {"steps": steps, "summary": summary, "rules": rules}
