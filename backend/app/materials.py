"""Common machining materials: specs, prompt detection and mass estimation.

The CAD pipeline resolves one material per generation (explicit UI selection ->
detected from the prompt -> default 45 steel) and carries it through the LLM
prompt, the sandboxed worker (`material.json`), the engineering drawing, the API
response and the feasibility report.

This module only uses the standard library.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Any

DEFAULT_MATERIAL_ID = "45"

# Ordered spec table (public fields only; `source` is added by resolve_material).
MATERIALS: tuple[dict[str, Any], ...] = (
    {
        "id": "45",
        "name": "45钢",
        "category": "优质碳素结构钢",
        "standard": "GB/T 699-2015",
        "density_g_cm3": 7.85,
        "heat_treatment": "调质处理",
        "hardness": "HBW 217-255",
        "surface_treatment": "发黑处理（防锈）",
    },
    {
        "id": "40cr",
        "name": "40Cr",
        "category": "合金结构钢",
        "standard": "GB/T 3077-2015",
        "density_g_cm3": 7.85,
        "heat_treatment": "调质处理",
        "hardness": "HBW 241-286",
        "surface_treatment": "发黑处理（防锈）",
    },
    {
        "id": "q235",
        "name": "Q235B",
        "category": "碳素结构钢",
        "standard": "GB/T 700-2006",
        "density_g_cm3": 7.85,
        "heat_treatment": "不热处理（热轧态供应）",
        "hardness": "—",
        "surface_treatment": "喷砂后涂防锈漆或镀锌",
    },
    {
        "id": "6061",
        "name": "6061-T6 铝合金",
        "category": "变形铝合金",
        "standard": "GB/T 3191-2019",
        "density_g_cm3": 2.70,
        "heat_treatment": "T6 供货状态（固溶+人工时效）",
        "hardness": "HBW 95",
        "surface_treatment": "阳极氧化（本色或黑色）",
    },
    {
        "id": "7075",
        "name": "7075-T6 铝合金",
        "category": "变形铝合金",
        "standard": "GB/T 3880.3-2012",
        "density_g_cm3": 2.81,
        "heat_treatment": "T6 供货状态（固溶+人工时效）",
        "hardness": "HBW 150",
        "surface_treatment": "阳极氧化（硬质阳极氧化可选）",
    },
    {
        "id": "304",
        "name": "304 不锈钢",
        "category": "奥氏体不锈钢",
        "standard": "GB/T 1220-2007",
        "density_g_cm3": 7.93,
        "heat_treatment": "固溶处理（供货状态）",
        "hardness": "HBW ≤ 187",
        "surface_treatment": "本色（酸洗钝化）",
    },
    {
        "id": "316l",
        "name": "316L 不锈钢",
        "category": "奥氏体不锈钢",
        "standard": "GB/T 1220-2007",
        "density_g_cm3": 7.98,
        "heat_treatment": "固溶处理（供货状态）",
        "hardness": "HBW ≤ 187",
        "surface_treatment": "本色（酸洗钝化）",
    },
    {
        "id": "h62",
        "name": "H62 黄铜",
        "category": "普通黄铜",
        "standard": "GB/T 5231-2022",
        "density_g_cm3": 8.43,
        "heat_treatment": "退火态（供货状态）",
        "hardness": "HBW 60-90",
        "surface_treatment": "本色（清洗钝化）",
    },
    {
        "id": "qt500",
        "name": "QT500-7 球墨铸铁",
        "category": "球墨铸铁",
        "standard": "GB/T 1348-2019",
        "density_g_cm3": 7.10,
        "heat_treatment": "去应力退火",
        "hardness": "HBW 170-230",
        "surface_treatment": "喷砂后涂防锈漆（或发黑）",
    },
    {
        "id": "20crmnti",
        "name": "20CrMnTi",
        "category": "合金结构钢（渗碳钢）",
        "standard": "GB/T 3077-2015",
        "density_g_cm3": 7.85,
        "heat_treatment": "渗碳淬火+低温回火",
        "hardness": "58-62 HRC",
        "surface_treatment": "发黑处理（防锈）",
    },
)

_BY_ID: dict[str, dict[str, Any]] = {spec["id"]: spec for spec in MATERIALS}

# Prompt-detection aliases, ordered from most specific to most generic. An
# explicit grade always beats a generic family word ("304 不锈钢" -> 304,
# "7075 铝" -> 7075, "铝制散热器" -> 6061). Bare "45" is deliberately NOT a
# prompt alias (it would match "45mm"); it is still accepted as a selected id.
_ALIAS_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("20crmnti", ("20crmnti", "aisi8620", "sncm220", "渗碳钢", "渗碳", "carburized", "carburizing")),
    (
        "qt500",
        ("qt500-7", "qt500", "ductileiron", "nodulariron", "castiron", "球墨铸铁", "球墨", "铸铁"),
    ),
    ("316l", ("022cr17ni12mo2", "316l", "sus316l", "aisi316l", "316", "sus316", "aisi316")),
    ("304", ("06cr19ni10", "sus304", "aisi304", "304", "18-8", "stainlesssteel", "stainless", "不锈钢")),
    ("40cr", ("40cr", "scr440", "aisi5140", "合金结构钢", "合金钢")),
    (
        "7075",
        ("7075-t6", "7075-t651", "7075", "航空铝", "硬铝", "aircraftaluminum", "aircraftaluminium", "aviationaluminum"),
    ),
    (
        "6061",
        (
            "6061-t6", "6061-t651", "6061", "铝合金", "铝制", "铝材", "铝板", "铝件", "铝",
            "aluminumalloy", "aluminiumalloy", "aluminum", "aluminium",
        ),
    ),
    ("h62", ("h62", "黄铜", "brass", "铜", "copper")),
    ("q235", ("q235b", "q235a", "q235", "碳素结构钢", "碳钢", "carbonsteel", "mildsteel")),
    ("45", ("45steel", "45#钢", "45#", "45号钢", "45钢", "45号", "aisi1045", "1045", "s45c", "钢", "steel")),
)

_ALL_ALIAS_LOOKUP: tuple[tuple[str, str], ...] = tuple(
    (material_id, alias) for material_id, aliases in _ALIAS_ORDER for alias in aliases
)


@lru_cache(maxsize=None)
def _alias_regex(alias: str) -> re.Pattern[str]:
    """Match an alias in a whitespace-stripped, lower-cased string.

    Aliases starting with a digit need a non-alphanumeric boundary before them
    and aliases ending with a digit need one after them, so "304" never matches
    inside "1304" or "304mm". Letter-led aliases may glue onto following words
    ("stainless steel bracket" -> "stainlesssteelbracket").
    """
    prefix = r"(?<![a-z0-9])" if alias[0].isdigit() else ""
    suffix = r"(?![a-z0-9])(?!\s*(?:mm|cm|dm|km|kg|mg|mpa|n|in|ft|°|%)(?![a-z]))" if alias[-1].isdigit() else ""
    return re.compile(prefix + re.escape(alias) + suffix)


def _normalize_views(text: Any) -> tuple[str, str]:
    """Return (tight, spaced) lower-cased views used for alias matching.

    tight:  all whitespace removed ("45 钢" -> "45钢", "stainless steel" -> "stainlesssteel").
    spaced: whitespace kept between ASCII words (so "316 stainless" keeps a boundary after
            "316" and "304mm" still fails), removed next to non-ASCII characters.
    """
    lowered = str(text if text is not None else "").lower()
    tight = re.sub(r"\s+", "", lowered)
    spaced = re.sub(r"\s+", " ", lowered).strip()
    spaced = re.sub(r"\s+(?=[^\x00-\x7f])|(?<=[^\x00-\x7f])\s+", "", spaced)
    return tight, spaced


def _detect_id(views: tuple[str, str]) -> str | None:
    tight, spaced = views
    if not tight:
        return None
    for material_id, alias in _ALL_ALIAS_LOOKUP:
        pattern = _alias_regex(alias)
        if pattern.search(tight) or pattern.search(spaced):
            return material_id
    return None


def _copy_spec(spec: dict[str, Any]) -> dict[str, Any]:
    return dict(spec)


def list_materials() -> list[dict[str, Any]]:
    """Return copies of all supported material specs (table order)."""
    return [_copy_spec(spec) for spec in MATERIALS]


def get_material(id_or_name: Any) -> dict[str, Any] | None:
    """Look up a material by id ("45", "316l"), name ("45钢") or alias ("45#", "铝").

    Returns a copy of the full spec, or None when nothing matches. Bare ids are
    accepted here (unlike prompt detection), so "45" resolves to 45 steel.
    """
    if id_or_name is None:
        return None
    raw = str(id_or_name).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered in _BY_ID:
        return _copy_spec(_BY_ID[lowered])
    for spec in MATERIALS:
        if spec["name"].lower() == lowered or _normalize_views(spec["name"])[0] == _normalize_views(raw)[0]:
            return _copy_spec(spec)
    detected = _detect_id(_normalize_views(raw))
    if detected is not None:
        return _copy_spec(_BY_ID[detected])
    return None


def detect_material(prompt: Any) -> dict[str, Any] | None:
    """Detect a material from free-form prompt text (explicit grade beats generic words)."""
    detected = _detect_id(_normalize_views(prompt))
    return _copy_spec(_BY_ID[detected]) if detected is not None else None


def resolve_material(selected: Any = None, prompt: Any = "") -> dict[str, Any]:
    """Resolve the material for one generation.

    Priority: valid UI selection (source="selected") -> prompt detection
    (source="detected") -> default 45 steel (source="default"). The returned
    dict is the full spec plus `source`.
    """
    if selected is not None and str(selected).strip():
        chosen = get_material(selected)
        if chosen is not None:
            chosen["source"] = "selected"
            return chosen
    detected = detect_material(prompt)
    if detected is not None:
        detected["source"] = "detected"
        return detected
    default = _copy_spec(_BY_ID[DEFAULT_MATERIAL_ID])
    default["source"] = "default"
    return default


def estimate_mass_kg(volume_mm3: Any, density_g_cm3: Any) -> float | None:
    """Mass in kg from a volume in mm^3 and a density in g/cm^3 (rounded to 0.001 kg)."""
    if isinstance(volume_mm3, bool) or isinstance(density_g_cm3, bool):
        return None
    try:
        volume = float(volume_mm3)
        density = float(density_g_cm3)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(volume) and math.isfinite(density)) or volume < 0 or density <= 0:
        return None
    return round(volume * density / 1e6, 3)
