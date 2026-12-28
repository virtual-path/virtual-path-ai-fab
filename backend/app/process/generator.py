"""Rule/template-first CAD params -> process plan (`steps`).

The plan is deterministic: planar blank -> mill, holes -> drill, edges ->
deburr, final quality gate -> inspect. The LLM is never needed here (an
optional description pass can be layered on later).

Feature extraction tolerates naming variants produced by different LLMs, e.g.
`corner_hole_count` / `corner_hole` / `corner_hole_d_mm` (cached scripts) or
`mounting_hole_count` / `mounting_thread` / `mounting_hole_d_mm` (Doubao).
"""
from __future__ import annotations

import re
from typing import Any

from app.process.templates import DEFAULT_NG_RATE, template_for

_BORE_KEYS = (
    "center_bore_d_mm", "centre_bore_d_mm", "center_bore_mm", "center_hole_d_mm",
    "centre_hole_d_mm", "bore_d_mm", "inner_d_mm", "inner_diameter_mm",
)
_BORE_TOKENS = ("bore", "inner", "centre", "center_hole")
# corner_hole_count, corner_holes_count, mounting_hole_qty, hole_count, hole_number, ...
_COUNT_KEY_RE = re.compile(r"^(?P<prefix>[a-z0-9_]*?)holes?(?:_?(?:count|qty|number|num))$")
_BASE_LABELS = {"corner": "corner holes", "mounting": "mounting holes", "bolt": "bolt holes", "": "mounting holes"}
_THREAD_FALLBACK_KEYS = ("thread", "hole_thread", "tap", "hole_spec")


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


def _bore_diameter(lower: dict[str, Any]) -> float | None:
    for key in _BORE_KEYS:
        diameter = _pos_float(lower.get(key))
        if diameter:
            return diameter
    # Generic variants such as `bore_diameter_mm`, `center_bore_diameter`, `inner_dia_mm`.
    for key, value in lower.items():
        if any(token in key for token in _BORE_TOKENS) and any(
            token in key for token in ("_d_mm", "_d_", "diameter", "_dia")
        ):
            diameter = _pos_float(value)
            if diameter:
                return diameter
    return None


def _family_diameter(lower: dict[str, Any], prefix: str) -> float | None:
    if prefix:
        candidates = (
            f"{prefix}_hole_d_mm", f"{prefix}_holes_d_mm", f"{prefix}_hole_d",
            f"{prefix}_hole_diameter_mm", f"{prefix}_hole_dia_mm", f"{prefix}_hole_diameter",
        )
    else:
        candidates = ("hole_d_mm", "hole_d", "hole_diameter_mm", "hole_dia_mm", "hole_diameter")
    for key in candidates:
        diameter = _pos_float(lower.get(key))
        if diameter:
            return diameter
    # Last resort: any diameter-like key containing "hole" in the same family.
    for key, value in lower.items():
        if prefix and not key.startswith(prefix):
            continue
        if "hole" in key and any(token in key for token in ("_d_mm", "_d_", "_dia", "diameter")):
            diameter = _pos_float(value)
            if diameter:
                return diameter
    return None


def _family_thread(lower: dict[str, Any], prefix: str) -> str | None:
    candidates: list[str] = []
    if prefix:
        candidates += [f"{prefix}_hole_thread", f"{prefix}_thread", f"{prefix}_tap", f"{prefix}_hole_spec", f"{prefix}_hole"]
    else:
        candidates += list(_THREAD_FALLBACK_KEYS)
    for key in candidates:
        value = lower.get(key)
        if isinstance(value, str) and value.strip() and _pos_float(value) is None:
            return value.strip()
    return None


def derive_features(params: dict[str, Any]) -> dict[str, Any]:
    """Extract hole groups and geometric hints from CAD `params` (tolerant of key naming)."""
    data = params if isinstance(params, dict) else {}
    lower = {str(key).strip().lower(): value for key, value in data.items()}
    groups: list[dict[str, Any]] = []

    bore_d = _bore_diameter(lower)
    if bore_d:
        groups.append({"count": 1, "diameter_mm": bore_d, "label": "centre bore"})

    # Hole families declared via a *_hole_count / hole_count style key.
    families: list[tuple[str, int]] = []
    for key, value in lower.items():
        match = _COUNT_KEY_RE.match(key)
        if not match:
            continue
        count = _pos_int(value)
        if not count:
            continue
        prefix = (match.group("prefix") or "").strip("_")
        families.append((prefix, count))

    prefixed = [item for item in families if item[0]]
    generic = [item for item in families if not item[0]]
    chosen = prefixed if prefixed else generic[:1]
    seen_prefixes: set[str] = set()
    for prefix, count in chosen:
        if prefix in seen_prefixes:
            continue
        seen_prefixes.add(prefix)
        base = _BASE_LABELS.get(prefix) or (prefix.replace("_", " ") + " holes")
        thread = _family_thread(lower, prefix)
        groups.append({
            "count": count,
            "diameter_mm": _family_diameter(lower, prefix),
            "label": f"{thread} {base}" if thread else base,
        })

    if not prefixed and not generic:
        extra_holes = lower.get("holes")
        if isinstance(extra_holes, list) and extra_holes:
            groups.append({"count": len(extra_holes), "diameter_mm": None, "label": "holes"})
        elif _pos_float(lower.get("hole_d_mm")):
            groups.append({"count": 1, "diameter_mm": _pos_float(lower.get("hole_d_mm")), "label": "mounting holes"})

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
