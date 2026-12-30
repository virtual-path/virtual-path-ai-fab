"""Tests for the deterministic DFM review rules (app.cad.dfm)."""
from __future__ import annotations

import copy
import json

import pytest
from build123d import Align, Box, Cylinder, Pos

from app.cad import dfm as dfm_module
from app.cad import fallbacks
from app.cad.brep_features import extract_brep_features
from app.cad.dfm import review_dfm
from app.cad.mbd import build_mbd
from app.materials import estimate_mass_kg, get_material

SHA = "fedcba9876543210" * 4


def _build_script(script: str):
    namespace: dict = {}
    exec(script, namespace)  # noqa: S102 - trusted cached scripts
    return namespace["part"], namespace["PARAMS"]


def _mbd_from_part(part, params=None, material_id="45"):
    feats = extract_brep_features(part)
    material = get_material(material_id) if material_id else None
    metrics = {"volume_mm3": round(part.volume, 3), "bbox_mm": feats["bbox"]["size"]}
    if material:
        metrics["mass_kg"] = estimate_mass_kg(part.volume, material["density_g_cm3"])
    mbd = build_mbd(feats, params=params or {}, material=material, metrics=metrics, geometry_sha256=SHA)
    return mbd, feats


def _mbd_from_script(script: str, material_id="45"):
    part, params = _build_script(script)
    return _mbd_from_part(part, params, material_id)


def _items(result: dict, rule_id: str) -> list[dict]:
    return [it for it in result["items"] if it["rule_id"] == rule_id]


def _plate_with_hole(center_x: float, diameter: float = 10.0):
    """100x100x20 plate (centred in X/Y, z 0..20) with one Z hole at (center_x, 0)."""
    plate = Box(100, 100, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return plate - Pos(center_x, 0, 0) * Cylinder(diameter / 2.0, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))


@pytest.fixture(scope="module")
def flange():
    return _mbd_from_script(fallbacks.FLANGE_SCRIPT)


# --------------------------------------------------------------------------- normal parts

def test_flange_has_no_dfm_error_or_warning(flange):
    mbd, feats = flange
    result = review_dfm(mbd)
    assert result["summary"] == {"error": 0, "warn": 0, "info": 2}
    rule_ids = {it["rule_id"] for it in result["items"]}
    assert rule_ids == {"MATERIAL_MACHINABILITY", "DATUM_CLAMPING"}
    assert all(it["severity"] == "info" for it in result["items"])
    # the 4x Ø8.4 holes: centre-to-edge 15 >= 1.5*8.4 = 12.6, through length 12/8.4 = 1.43 < 8
    assert not _items(result, "HOLE_EDGE_DISTANCE")
    assert not _items(result, "HOLE_SPACING")
    assert not _items(result, "DEEP_HOLE")
    assert not _items(result, "THIN_WALL")


def test_heat_sink_only_info_notes():
    mbd, _ = _mbd_from_script(fallbacks.HEAT_SINK_SCRIPT, "6061")
    result = review_dfm(mbd)
    assert result["summary"] == {"error": 0, "warn": 0, "info": 2}
    assert {it["rule_id"] for it in result["items"]} == {"MATERIAL_MACHINABILITY", "DATUM_CLAMPING"}
    clamp = _items(result, "DATUM_CLAMPING")[0]
    assert "0 个孔" in clamp["message"] and clamp["targets"] == ["F-PLANE-01"]
    mat = _items(result, "MATERIAL_MACHINABILITY")[0]
    assert "6061" in mat["message"] and "排屑" in mat["message"]


def test_threshold_constants_are_documented():
    assert dfm_module.HOLE_EDGE_DISTANCE_FACTOR == 1.5
    assert dfm_module.HOLE_EDGE_LIGAMENT_MIN_MM == 0.5
    assert dfm_module.HOLE_SPACING_FACTOR == 2.0
    assert dfm_module.HOLE_SPACING_LIGAMENT_MIN_MM == 0.5
    assert dfm_module.BLIND_DEPTH_DIAMETER_MAX == 6.0
    assert dfm_module.THROUGH_LENGTH_DIAMETER_MAX == 8.0
    assert dfm_module.SLENDERNESS_MAX == 8.0
    assert dfm_module.MIN_WALL_THICKNESS_MM == 0.5
    assert dfm_module.THIN_WALL_RATIO == 0.02
    assert dfm_module.TOLERANCE_MIN_MM == 0.01


# --------------------------------------------------------------------------- HOLE_EDGE_DISTANCE

def test_hole_edge_distance_warns_below_1_5d():
    mbd, feats = _mbd_from_part(_plate_with_hole(-40.0, 10.0))  # 10 mm from the left edge, D=10
    g = feats["hole_groups"][0]
    assert g["min_edge_center_distance"] == 10.0 and g["min_edge_distance"] == 5.0
    result = review_dfm(mbd)
    items = _items(result, "HOLE_EDGE_DISTANCE")
    assert len(items) == 1
    item = items[0]
    assert item["severity"] == "warn"
    assert item["targets"] == [g["id"]]
    assert "1.5D" in item["message"]
    assert "10.00" in item["message"] and "15.00" in item["message"]  # measured value and 1.5*D
    assert item["suggestion"] and item["title"]
    assert result["summary"]["error"] == 0


def test_hole_edge_distance_errors_when_hole_breaks_out():
    # centre 4 mm from the edge with D=10 -> hole extends 1 mm outside, ligament -1 mm
    mbd, feats = _mbd_from_part(_plate_with_hole(-46.0, 10.0))
    g = feats["hole_groups"][0]
    assert g["min_edge_center_distance"] == 4.0
    assert g["min_edge_distance"] == pytest.approx(-1.0)
    result = review_dfm(mbd)
    items = _items(result, "HOLE_EDGE_DISTANCE")
    assert len(items) == 1
    assert items[0]["severity"] == "error"
    assert items[0]["targets"] == [g["id"]]
    assert "0.5" in items[0]["message"] and "4.00" in items[0]["message"]
    assert result["summary"]["error"] >= 1


def test_hole_edge_distance_passes_at_or_above_1_5d():
    # centre 15 mm from edge, D=10 -> exactly 1.5D -> no item
    mbd, feats = _mbd_from_part(_plate_with_hole(-35.0, 10.0))
    assert feats["hole_groups"][0]["min_edge_center_distance"] == 15.0
    assert not _items(review_dfm(mbd), "HOLE_EDGE_DISTANCE")


def test_bearing_block_mount_holes_warn_but_never_error():
    mbd, _ = _mbd_from_script(fallbacks.BEARING_BLOCK_SCRIPT)
    result = review_dfm(mbd)
    assert result["summary"]["error"] == 0
    # 14 mm from the X end with D=10.5 -> 14 < 15.75 warn, ligament 8.75 mm is healthy
    edge_items = _items(result, "HOLE_EDGE_DISTANCE")
    assert len(edge_items) == 1 and edge_items[0]["severity"] == "warn"
    assert edge_items[0]["targets"] == ["G-HOLE-02"]
    # Y-axis Ø30 bore has no 2D position -> no edge rule applied, spacing not applied to non-parallel holes
    assert not _items(result, "HOLE_SPACING")


# --------------------------------------------------------------------------- HOLE_SPACING

def test_hole_spacing_warn_and_error():
    # two Ø10 holes, centre distance 18 mm -> 18 < 2*10 warn, ligament 8 mm healthy
    plate = Box(100, 100, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    for x in (-9.0, 9.0):
        plate = plate - Pos(x, 0, 0) * Cylinder(5, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd, feats = _mbd_from_part(plate)
    result = review_dfm(mbd)
    spacing = _items(result, "HOLE_SPACING")
    assert len(spacing) == 1
    assert spacing[0]["severity"] == "warn"
    assert spacing[0]["targets"] == ["H-01", "H-02"]
    assert "18.00" in spacing[0]["message"] and "20.00" in spacing[0]["message"]
    assert result["summary"]["error"] == 0

    # centre distance 10 mm == D -> touching walls, ligament 0 < 0.5 -> error
    plate2 = Box(100, 100, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    for x in (-5.0, 5.0):
        plate2 = plate2 - Pos(x, 0, 0) * Cylinder(5, 22, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd2, feats2 = _mbd_from_part(plate2)
    spacing2 = _items(review_dfm(mbd2), "HOLE_SPACING")
    assert len(spacing2) == 1 and spacing2[0]["severity"] == "error"
    assert spacing2[0]["targets"] == ["H-01", "H-02"]
    assert "0.5" in spacing2[0]["message"]

    # 2x the diameter apart is OK (>= 2*max(D))
    plate3 = Box(100, 100, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    for x in (-10.0, 10.0):
        plate3 = plate3 - Pos(x, 0, 0) * Cylinder(5, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd3, _ = _mbd_from_part(plate3)
    assert not _items(review_dfm(mbd3), "HOLE_SPACING")


def test_hole_spacing_uses_smaller_of_max_diameter_pair():
    # Ø10 and Ø6 holes 17 mm apart: 17 < 2*max(10, 6)=20 -> warn; ligament = 17 - 5 - 3 = 9 mm
    plate = Box(100, 100, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    plate = plate - Pos(-8.5, 0, 0) * Cylinder(5, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    plate = plate - Pos(8.5, 0, 0) * Cylinder(3, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd, _ = _mbd_from_part(plate)
    spacing = _items(review_dfm(mbd), "HOLE_SPACING")
    assert len(spacing) == 1 and spacing[0]["severity"] == "warn"
    assert "17.00" in spacing[0]["message"] and "20.00" in spacing[0]["message"]


def test_coaxial_stepped_holes_are_ignored_by_spacing_rule():
    part = Box(80, 60, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    part -= Pos(0, 0, 10) * Cylinder(7, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))   # Ø14 counterbore z 10..20
    part -= Pos(0, 0, 0) * Cylinder(4, 22, align=(Align.CENTER, Align.CENTER, Align.MIN))   # Ø8 through
    mbd, feats = _mbd_from_part(part)
    assert feats["concentric"]["count"] == 1
    assert len(feats["holes"]) == 2
    assert not _items(review_dfm(mbd), "HOLE_SPACING")


def test_hole_spacing_ignores_parallel_holes_at_different_axial_stations():
    # Two Ø10/Ø8 holes on nearly the same line (15 mm apart) but drilled from opposite faces
    # into separate axial stations: centre distance 15 < 2*max(10, 8) = 20, yet their axial
    # extents do not overlap, so they cannot weaken each other.  (A V8 engine's front and rear
    # cover holes produced exactly this false positive with the axis-only rule.)
    block = Box(100, 100, 60, align=(Align.CENTER, Align.CENTER, Align.MIN))
    block -= Pos(0, 0, -1) * Cylinder(5, 13, align=(Align.CENTER, Align.CENTER, Align.MIN))     # z -1..12 at y=0
    block -= Pos(0, 15, 49) * Cylinder(4, 12, align=(Align.CENTER, Align.CENTER, Align.MIN))   # z 49..61 at y=15
    mbd, feats = _mbd_from_part(block)
    assert len(feats["holes"]) == 2
    assert not _items(review_dfm(mbd), "HOLE_SPACING")

    # A third hole at the same axial station as the first one (z -1..12, y=15) DOES overlap
    # axially with the Ø10 hole 15 mm away -> the genuine close pair is still reported.
    block2 = block - Pos(0, 15, -1) * Cylinder(4, 13, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd2, feats2 = _mbd_from_part(block2)
    assert len(feats2["holes"]) == 3
    spacing2 = _items(review_dfm(mbd2), "HOLE_SPACING")
    assert len(spacing2) == 1 and spacing2[0]["severity"] == "warn"
    assert "15.00" in spacing2[0]["message"] and "20.00" in spacing2[0]["message"]


def test_axial_overlap_helper_handles_opposite_axis_directions():
    a = {"axial_min": -10.0, "axial_max": 0.0}
    b = {"axial_min": 0.0, "axial_max": 10.0}
    ua, ub, pa = (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    # b runs along -X from pb=(5,0,0) by 0..10 -> x -5..5 overlaps a (-10..0).
    assert dfm_module._axial_overlap(a, b, ua, ub, pa, (5.0, 0.0, 0.0)) is True
    # b from pb=(210,0,0) by 0..10 along -X -> x 200..210: no overlap with a.
    assert dfm_module._axial_overlap(a, b, ua, ub, pa, (210.0, 0.0, 0.0)) is False
    # Missing extents keep the conservative axis-only behaviour.
    assert dfm_module._axial_overlap({}, {}, ua, ub, pa, (5.0, 0.0, 0.0)) is True


# --------------------------------------------------------------------------- DEEP_HOLE

def test_deep_blind_hole_warns():
    part = Box(40, 40, 90, align=(Align.CENTER, Align.CENTER, Align.MIN))
    part -= Pos(0, 0, 10) * Cylinder(4, 80, align=(Align.CENTER, Align.CENTER, Align.MIN))  # Ø8, depth 80 from top
    mbd, feats = _mbd_from_part(part)
    hole = feats["holes"][0]
    assert hole["through"] is False and hole["depth"] == 80.0
    items = _items(review_dfm(mbd), "DEEP_HOLE")
    assert len(items) == 1
    assert items[0]["severity"] == "warn"
    assert "深径比" in items[0]["message"] and "10.00" in items[0]["message"]
    assert items[0]["targets"] == [hole["id"], hole["cylinder_id"]]
    assert "分级钻" in items[0]["message"] or "深孔钻" in items[0]["message"]


def test_deep_through_hole_warns():
    part = Box(100, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    part -= Cylinder(1, 110, rotation=(0, 90, 0))  # Ø2 through along X, length 100
    mbd, feats = _mbd_from_part(part)
    hole = next(h for h in feats["holes"] if h["axis"] == [1.0, 0.0, 0.0] or h["through"])
    assert hole["length"] >= 99.9
    items = _items(review_dfm(mbd), "DEEP_HOLE")
    deep = [it for it in items if "长径比" in it["message"]]
    assert len(deep) == 1 and deep[0]["severity"] == "warn"
    assert hole["id"] in deep[0]["targets"]


def test_deep_hole_threshold_boundaries():
    # blind: depth/D = 6.0 passes, 6.25 warns
    ok_part = Box(40, 40, 60, align=(Align.CENTER, Align.CENTER, Align.MIN))
    ok_part -= Pos(0, 0, 12) * Cylinder(4, 48, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd_ok, feats_ok = _mbd_from_part(ok_part)
    assert feats_ok["holes"][0]["depth"] == 48.0
    assert not [it for it in _items(review_dfm(mbd_ok), "DEEP_HOLE") if "深径比" in it["message"]]

    bad_part = Box(40, 40, 62, align=(Align.CENTER, Align.CENTER, Align.MIN))
    bad_part -= Pos(0, 0, 12) * Cylinder(4, 50, align=(Align.CENTER, Align.CENTER, Align.MIN))
    mbd_bad, _ = _mbd_from_part(bad_part)
    assert [it for it in _items(review_dfm(mbd_bad), "DEEP_HOLE") if "深径比" in it["message"]]

    # through: length/D = 8.0 passes, 9.0 warns
    for length, expect_warn in ((16, False), (18, True)):
        plate = Box(length, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
        plate -= Cylinder(1, length + 10, rotation=(0, 90, 0))
        mbd, feats = _mbd_from_part(plate)
        holes = [h for h in feats["holes"] if h["through"]]
        assert holes and holes[0]["diameter"] == 2.0
        warns = [it for it in _items(review_dfm(mbd), "DEEP_HOLE") if "长径比" in it["message"]]
        assert bool(warns) is expect_warn, (length, warns)


# --------------------------------------------------------------------------- SLENDERNESS / THIN_WALL

def test_slenderness_warns_for_long_shaft():
    mbd, feats = _mbd_from_part(Cylinder(10, 500), {"shape": "shaft"})
    assert feats["bbox"]["size"] == [20.0, 20.0, 500.0]
    result = review_dfm(mbd)
    items = _items(result, "SLENDERNESS")
    assert len(items) == 1
    assert items[0]["severity"] == "warn"
    assert "跟刀架" in items[0]["message"] and "25.00" in items[0]["message"]
    assert items[0]["targets"] == ["F-CYL-01"]

    # geometry alone (no shape hint) is enough to recognise the rotational family
    mbd_geom, _ = _mbd_from_part(Cylinder(10, 500), {})
    assert mbd_geom["traceability"]["family"] == "rotational"
    assert len(_items(review_dfm(mbd_geom), "SLENDERNESS")) == 1

    # 200 / 20 = 10 -> warn; 160 / 20 = 8 -> no warn
    assert _items(review_dfm(_mbd_from_part(Cylinder(10, 200))[0]), "SLENDERNESS")
    assert not _items(review_dfm(_mbd_from_part(Cylinder(10, 160))[0]), "SLENDERNESS")


def test_real_rotational_fallbacks_are_not_slender():
    for script in (fallbacks.BUSHING_SCRIPT, fallbacks.STEPPED_SHAFT_SCRIPT):
        mbd, _ = _mbd_from_script(script)
        assert mbd["traceability"]["family"] == "rotational"
        assert not _items(review_dfm(mbd), "SLENDERNESS")


def test_thin_wall_rules_for_prismatic_plates():
    # 0.4 mm < 0.5 mm -> warn
    mbd, _ = _mbd_from_part(Box(200, 200, 0.4))
    items = _items(review_dfm(mbd), "THIN_WALL")
    assert len(items) == 1 and items[0]["severity"] == "warn"
    assert items[0]["targets"] == ["F-PLANE-01", "F-PLANE-02"]
    assert "0.5" in items[0]["message"]

    # 2 mm < 0.02 * 200 = 4 mm -> warn (ratio criterion)
    mbd2, _ = _mbd_from_part(Box(200, 200, 2))
    items2 = _items(review_dfm(mbd2), "THIN_WALL")
    assert len(items2) == 1 and items2[0]["severity"] == "warn"
    assert "0.02" in items2[0]["message"]

    # 1 mm in a 100 mm plate -> 1 < 2 -> warn; 5 mm -> passes both criteria
    assert _items(review_dfm(_mbd_from_part(Box(100, 100, 1))[0]), "THIN_WALL")
    assert not _items(review_dfm(_mbd_from_part(Box(100, 100, 5))[0]), "THIN_WALL")
    assert not _items(review_dfm(_mbd_from_part(Box(200, 200, 10))[0]), "THIN_WALL")


# --------------------------------------------------------------------------- TOLERANCE_CAPABILITY

def test_tolerance_capability_warns_below_0_01_mm(flange):
    mbd, _ = flange
    assert not _items(review_dfm(mbd), "TOLERANCE_CAPABILITY")

    tight = copy.deepcopy(mbd)
    tight["pmi"]["gdt"][0]["tolerance"] = 0.005  # flatness 0.005 on F-PLANE-01
    items = _items(review_dfm(tight), "TOLERANCE_CAPABILITY")
    assert len(items) == 1
    assert items[0]["severity"] == "warn"
    assert items[0]["targets"] == tight["pmi"]["gdt"][0]["targets"]
    assert "0.01" in items[0]["message"] and "0.005" in items[0]["message"]

    # exactly 0.01 mm is acceptable
    edge = copy.deepcopy(mbd)
    edge["pmi"]["gdt"][0]["tolerance"] = 0.01
    assert not _items(review_dfm(edge), "TOLERANCE_CAPABILITY")

    # string tolerances with diameter symbol are parsed too
    tight_str = copy.deepcopy(mbd)
    tight_str["pmi"]["gdt"][-1]["tolerance"] = "Ø0.005"
    assert _items(review_dfm(tight_str), "TOLERANCE_CAPABILITY")
    ok_str = copy.deepcopy(mbd)
    ok_str["pmi"]["gdt"][-1]["tolerance"] = "Ø0.025"
    assert not _items(review_dfm(ok_str), "TOLERANCE_CAPABILITY")


# --------------------------------------------------------------------------- material / process info

@pytest.mark.parametrize(
    ("material_id", "keyword"),
    [
        ("304", "加工硬化"),
        ("316l", "加工硬化"),
        ("6061", "排屑"),
        ("7075", "排屑"),
        ("45", "调质后精加工"),
        ("40cr", "调质后精加工"),
        ("qt500", "刀具磨损"),
        ("h62", "粘刀"),
        ("q235", "低碳钢"),
        ("20crmnti", "渗碳"),
    ],
)
def test_material_machinability_info(material_id, keyword):
    mbd, _ = _mbd_from_script(fallbacks.FLANGE_SCRIPT, material_id)
    result = review_dfm(mbd)
    items = _items(result, "MATERIAL_MACHINABILITY")
    assert len(items) == 1
    assert items[0]["severity"] == "info"
    name = mbd["material"]["name"]
    assert name in items[0]["message"] and keyword in items[0]["message"]
    assert name in items[0]["title"]
    assert result["summary"]["error"] == 0


def test_material_machinability_without_material_still_included():
    part, params = _build_script(fallbacks.FLANGE_SCRIPT)
    mbd, _ = _mbd_from_part(part, params, material_id=None)
    assert mbd["material"] is None
    items = _items(review_dfm(mbd), "MATERIAL_MACHINABILITY")
    assert len(items) == 1
    assert "45钢" in items[0]["message"]


def test_datum_clamping_hints_by_family():
    # prismatic: datum A clamping + hole counts
    mbd, _ = _mbd_from_script(fallbacks.FLANGE_SCRIPT)
    clamp = _items(review_dfm(mbd), "DATUM_CLAMPING")
    assert len(clamp) == 1 and clamp[0]["severity"] == "info"
    assert "基准 A" in clamp[0]["message"] and "5 个孔" in clamp[0]["message"] and "2 组" in clamp[0]["message"]
    assert clamp[0]["targets"] == ["F-PLANE-01"]

    # rotational with common datum A-B
    mbd_rot, _ = _mbd_from_script(fallbacks.BUSHING_SCRIPT)
    clamp_rot = _items(review_dfm(mbd_rot), "DATUM_CLAMPING")[0]
    assert "公共轴线 A-B" in clamp_rot["message"]
    assert "两顶尖/卡盘" in clamp_rot["message"] and "1 个孔特征" in clamp_rot["message"]
    assert clamp_rot["targets"] == ["F-CYL-01", "F-CYL-02"]

    # rotational with a single datum A (only one cylinder)
    single, _ = _mbd_from_part(Cylinder(15, 80))
    clamp_single = _items(review_dfm(single), "DATUM_CLAMPING")[0]
    assert "以轴线 A 两顶尖/卡盘装夹" in clamp_single["message"]
    assert "0 个孔特征" in clamp_single["message"]


# --------------------------------------------------------------------------- integrity

def test_every_fallback_report_is_wellformed_and_deterministic():
    for case in fallbacks.FALLBACKS:
        mbd, _ = _mbd_from_script(case.script)
        index = mbd["feature_index"]
        result = review_dfm(mbd)
        again = review_dfm(mbd)
        assert result == again
        assert set(result) == {"items", "summary"}
        assert set(result["summary"]) == {"error", "warn", "info"}
        for sev in ("error", "warn", "info"):
            assert result["summary"][sev] == sum(1 for it in result["items"] if it["severity"] == sev)
        for it in result["items"]:
            assert set(it) == {"rule_id", "severity", "title", "message", "suggestion", "targets"}
            assert it["severity"] in ("error", "warn", "info")
            assert it["rule_id"] and it["title"] and it["message"] and it["suggestion"]
            assert all(t in index for t in it["targets"]), (case.id, it)
            assert isinstance(it["targets"], list)
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        # info items always present
        assert _items(result, "MATERIAL_MACHINABILITY") and _items(result, "DATUM_CLAMPING")
        # no normal fallback part produces a DFM error
        assert result["summary"]["error"] == 0, (case.id, result["items"])


def test_review_dfm_tolerates_empty_or_partial_models():
    for bad in ({}, None, {"features": [], "pmi": {}, "traceability": {}}):
        result = review_dfm(bad)
        assert result["summary"] == {"error": 0, "warn": 0, "info": 2}
        assert {it["rule_id"] for it in result["items"]} == {"MATERIAL_MACHINABILITY", "DATUM_CLAMPING"}


def test_bushing_bore_warns_on_edge_rule_but_is_not_an_error():
    # Sanity: the literal 1.5D edge rule on a Ø25 centre bore in a 50 mm OD bushing is a warn only.
    mbd, _ = _mbd_from_script(fallbacks.BUSHING_SCRIPT)
    result = review_dfm(mbd)
    assert result["summary"]["error"] == 0
    edge = _items(result, "HOLE_EDGE_DISTANCE")
    assert len(edge) == 1 and edge[0]["severity"] == "warn" and edge[0]["targets"] == ["G-HOLE-01"]
