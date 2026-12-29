"""Rule/template-first CAD params -> process plan (`steps`).

The plan is deterministic and family-aware (the LLM is never needed here):

* prismatic parts (flange, bracket, plate, block, heat sink, bearing block, ...):
  planar blank -> mill, holes -> drill, edges -> deburr, quality gate -> inspect.
* rotational parts (bushing, sleeve, shaft, ring, cylinder, ...):
  blank -> turn, bore (if a bore/inner diameter exists) or drill (other holes),
  edges -> deburr, quality gate -> inspect.

Feature extraction tolerates naming variants produced by different LLMs, e.g.
`corner_hole_count` / `corner_hole_d_mm` (cached scripts),
`mounting_hole_count` / `mounting_thread` / `mounting_hole_d_mm` (Doubao),
`mount_hole_count` / `mount_hole_diameter_mm` or `mounting_holes: [...]`.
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
_COUNT_WORDS = frozenset({"count", "qty", "number", "num"})
_HOLE_WORDS = frozenset({"hole", "holes"})
# Suffixes allowed after the "hole(s)" token for list values that enumerate holes.
_LIST_KEY_SUFFIXES = frozenset({
    "", "list", "items", "positions", "position", "pos", "locations", "location", "loc",
    "centers", "centres", "center", "centre",
})
_BASE_LABELS = {
    "corner": "corner holes",
    "mounting": "mounting holes",
    "mount": "mounting holes",
    "bolt": "bolt holes",
    "": "mounting holes",
}
_THREAD_FALLBACK_KEYS = ("thread", "hole_thread", "tap", "hole_spec")

_ROTATIONAL_SHAPE_WORDS = frozenset({
    "bushing", "sleeve", "shaft", "ring", "cylinder", "disc", "disk", "coupling", "pin",
})
_ROTATIONAL_SHAPE_CHARS = ("轴", "套", "环", "柱")
_ROTATIONAL_KEYS = frozenset({
    "outer_d_mm", "outer_d", "outer_diameter_mm", "outer_diameter", "outer_dia_mm",
    "od_mm", "od", "diameter_mm", "diameter",
    "shaft_d_mm", "shaft_d", "shaft_diameter_mm", "mid_d_mm", "mid_d", "end_d_mm", "end_d",
    "flange_d_mm", "boss_d_mm", "spindle_d_mm", "journal_d_mm",
    "outer_r_mm", "outer_radius_mm",
})
FAMILY_LABELS = {
    "rotational": "回转体 · 数控车削单元",
    "prismatic": "棱柱件 · 立式加工中心单元",
}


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


def _has_diameter_token(key: str) -> bool:
    return (
        "diameter" in key
        or "_dia" in key
        or "_d_mm" in key
        or "_d_" in key
        or key.endswith("_d")
    )


def _looks_like_bore_key(key: str) -> bool:
    if "bore" in key:
        return True
    return key.startswith(("center_hole", "centre_hole")) or "inner_d" in key or "inner_dia" in key


def _hole_head_tokens(key: str) -> list[str]:
    tokens = [token for token in key.split("_") if token]
    hole_index = next((i for i, token in enumerate(tokens) if token in _HOLE_WORDS), None)
    return tokens if hole_index is None else tokens[:hole_index]


def _prefix_matches(prefix: str, key: str) -> bool:
    """True when `key`'s words before "hole" match the family `prefix` (mount ~ mounting)."""
    if not prefix:
        return True
    if key.startswith(prefix):
        return True
    family_tokens = [token for token in prefix.split("_") if token]
    head = _hole_head_tokens(key)
    if not head or len(head) != len(family_tokens):
        return False
    return all(a.startswith(b) or b.startswith(a) for a, b in zip(head, family_tokens))


def _count_key_prefix(key: str) -> str | None:
    """Return the hole-family prefix when `key` encodes a hole count, else None."""
    match = _COUNT_KEY_RE.match(key)
    if match:
        return (match.group("prefix") or "").strip("_")
    if "hole" not in key:
        return None
    tokens = [token for token in key.split("_") if token]
    hole_index = next((i for i, token in enumerate(tokens) if token in _HOLE_WORDS), None)
    if hole_index is None:
        return None
    before, after = tokens[:hole_index], tokens[hole_index + 1:]
    if not any(token in _COUNT_WORDS for token in before + after):
        return None
    prefix_tokens = [token for token in before if token not in _COUNT_WORDS and token not in ("total", "of")]
    prefix = "_".join(prefix_tokens).strip("_")
    return "" if prefix == "total" else prefix


def _list_key_prefix(key: str) -> str | None:
    """Return the hole-family prefix for list values such as `mounting_holes: [...]`."""
    if "hole" not in key:
        return None
    tokens = [token for token in key.split("_") if token]
    hole_index = next((i for i, token in enumerate(tokens) if token in _HOLE_WORDS), None)
    if hole_index is None:
        return None
    after = tokens[hole_index + 1:]
    if after and "_".join(after) not in _LIST_KEY_SUFFIXES:
        return None
    prefix_tokens = [token for token in tokens[:hole_index] if token != "total"]
    return "_".join(prefix_tokens).strip("_")


def _bore_diameter(lower: dict[str, Any]) -> float | None:
    for key in _BORE_KEYS:
        diameter = _pos_float(lower.get(key))
        if diameter:
            return diameter
    # Generic variants such as `bore_diameter_mm`, `center_bore_diameter`, `inner_dia_mm`.
    for key, value in lower.items():
        if any(token in key for token in _BORE_TOKENS) and _has_diameter_token(key):
            diameter = _pos_float(value)
            if diameter:
                return diameter
    return None


def _family_diameter(lower: dict[str, Any], prefix: str, allow_any: bool = False) -> float | None:
    if prefix:
        candidates = (
            f"{prefix}_hole_d_mm", f"{prefix}_holes_d_mm", f"{prefix}_hole_d",
            f"{prefix}_hole_diameter_mm", f"{prefix}_hole_dia_mm", f"{prefix}_hole_diameter",
            f"{prefix}_holes_diameter_mm", f"{prefix}_hole_dia", f"{prefix}_hole_diam_mm",
        )
    else:
        candidates = (
            "hole_d_mm", "hole_d", "hole_diameter_mm", "hole_dia_mm", "hole_diameter",
            "holes_d_mm", "holes_diameter_mm", "holes_dia_mm",
        )
    for key in candidates:
        diameter = _pos_float(lower.get(key))
        if diameter:
            return diameter
    # Any diameter-like key containing "hole" in the same family (e.g. mount_hole_diameter_mm).
    for key, value in lower.items():
        if "hole" not in key or _looks_like_bore_key(key) or not _has_diameter_token(key):
            continue
        if not _prefix_matches(prefix, key):
            continue
        diameter = _pos_float(value)
        if diameter:
            return diameter
    # Single hole family: tolerate a differently-prefixed diameter key (e.g. hole_d_mm).
    if allow_any:
        for key, value in lower.items():
            if "hole" not in key or _looks_like_bore_key(key) or not _has_diameter_token(key):
                continue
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
    for key, value in lower.items():
        if not _prefix_matches(prefix, key):
            continue
        if not key.endswith(("_thread", "_tap", "_spec", "_hole_spec")):
            continue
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

    # Hole families declared via count keys (e.g. `mount_hole_count: 2`,
    # `num_mounting_holes: 2`, `holes_total_count: 4`) or list values
    # (e.g. `mounting_holes: [...]`, `holes: [...]` -> count = len).
    families: list[tuple[str, int]] = []
    for key, value in lower.items():
        prefix = _count_key_prefix(key)
        if prefix is None:
            continue
        count = _pos_int(value)
        if count:
            families.append((prefix, count))
    for key, value in lower.items():
        if not isinstance(value, list) or not value:
            continue
        prefix = _list_key_prefix(key)
        if prefix is None:
            continue
        families.append((prefix, len(value)))

    prefixed = [item for item in families if item[0]]
    generic = [item for item in families if not item[0]]
    chosen = prefixed if prefixed else generic[:1]
    allow_any_diameter = len(chosen) == 1
    seen_prefixes: set[str] = set()
    for prefix, count in chosen:
        if prefix in seen_prefixes:
            continue
        seen_prefixes.add(prefix)
        base = _BASE_LABELS.get(prefix) or (prefix.replace("_", " ") + " holes")
        thread = _family_thread(lower, prefix)
        groups.append({
            "count": count,
            "diameter_mm": _family_diameter(lower, prefix, allow_any=allow_any_diameter),
            "label": f"{thread} {base}" if thread else base,
        })

    if not prefixed and not generic:
        # Bare `hole_d_mm` / `hole_diameter_mm` without any count key -> one hole.
        for key in ("hole_d_mm", "hole_diameter_mm", "hole_dia_mm", "hole_d", "hole_diameter"):
            diameter = _pos_float(lower.get(key))
            if diameter:
                thread = _family_thread(lower, "")
                label = f"{thread} mounting holes" if thread else "mounting holes"
                groups.append({"count": 1, "diameter_mm": diameter, "label": label})
                break

    total_holes = sum(int(group["count"]) for group in groups)
    has_geometry = bool(data)
    return {
        "hole_groups": groups,
        "total_holes": total_holes,
        "has_geometry": has_geometry,
        "shape": str(lower.get("shape") or "").strip(),
    }


def _describe_holes(groups: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for group in groups:
        diameter = group.get("diameter_mm")
        dia = f"Ø{diameter:g} mm " if diameter else ""
        parts.append(f"{group['count']} x {dia}{group['label']}")
    return "; ".join(parts)


def classify_family(params: dict[str, Any]) -> tuple[str, str]:
    """Classify a part as `rotational` (lathe cell) or `prismatic` (mill cell)."""
    data = params if isinstance(params, dict) else {}
    lower = {str(key).strip().lower(): value for key, value in data.items()}
    shape = str(lower.get("shape") or "").strip().lower()
    tokens = {token for token in re.split(r"[^a-z0-9]+", shape) if token}
    # "轴承" (bearing) is prismatic: strip it before probing for the "轴" (shaft) hint.
    shape_probe = shape.replace("轴承", "")
    rotational = bool(tokens & _ROTATIONAL_SHAPE_WORDS) or any(
        char in shape_probe for char in _ROTATIONAL_SHAPE_CHARS
    )
    if not rotational and any(key in _ROTATIONAL_KEYS for key in lower):
        rotational = True
    family = "rotational" if rotational else "prismatic"
    return family, FAMILY_LABELS[family]


def generate_process(params: dict[str, Any], ng_rate: float | None = None) -> dict[str, Any]:
    """Map CAD params to an ordered list of steps (`op`, `station`, `name`, `description`, `equipment`)."""
    features = derive_features(params)
    family, family_label = classify_family(params)
    steps: list[dict[str, Any]] = []
    rules: list[str] = []
    counter = {"n": 0}

    def add(op: str, description: str) -> str:
        counter["n"] += 1
        station = f"S{counter['n']}"
        template = template_for(op, ng_rate=ng_rate if op == "inspect" else None)
        text = description.replace("{station}", station)
        steps.append({
            "op": op,
            "station": station,
            "name": template["name"],
            "description": text,
            "equipment": {
                "name": template.get("equipment_name") or template["name"],
                "model_id": template["model_id"],
            },
        })
        return station

    groups = features["hole_groups"]
    bore_group = next((group for group in groups if "bore" in str(group.get("label", "")).lower()), None)
    other_groups = [group for group in groups if group is not bore_group]
    other_count = sum(int(group["count"]) for group in other_groups)
    effective_ng = ng_rate if ng_rate is not None else DEFAULT_NG_RATE

    if family == "rotational":
        station = add("turn", "Chuck the blank and turn the outer profile (face, rough and finish).")
        rules.append(f"rotational geometry -> turn ({station})")
        if bore_group is not None:
            bore_count = int(bore_group["count"])
            description = f"Bore {bore_count} inner feature(s): {_describe_holes([bore_group])}."
            station = add("bore", description)
            rules.append(f"bore feature ({bore_count}) -> bore ({station})")
        elif other_count > 0:
            description = f"Drill {other_count} hole(s): {_describe_holes(other_groups)}."
            station = add("drill", description)
            rules.append(f"hole features ({other_count}) -> drill ({station})")
        else:
            rules.append("no bore or hole features -> bore/drill skipped")
    else:
        station = add("mill", "Face the blank and mill the outer contour.")
        rules.append(f"blank geometry -> mill ({station})")
        if features["total_holes"] > 0:
            description = f"Drill {features['total_holes']} hole(s): {_describe_holes(features['hole_groups'])}."
            station = add("drill", description)
            rules.append(f"hole features ({features['total_holes']}) -> drill ({station})")
        else:
            rules.append("no hole features -> drill skipped")

    if family == "rotational":
        station = add("deburr", "Deburr all turned edges and hole rims.")
    else:
        station = add("deburr", "Deburr all edges and hole rims.")
    rules.append(f"machined edges -> deburr ({station})")

    station = add("inspect", "Vision inspection gate; NG parts are rejected at {station}.")
    rules.append(f"final quality gate -> inspect ({station}, NG scrap rate {effective_ng:.0%})")

    summary = " -> ".join(step["name"] for step in steps) + f" ({len(steps)} stations)"
    return {
        "steps": steps,
        "summary": summary,
        "rules": rules,
        "family": family,
        "family_label": family_label,
    }
