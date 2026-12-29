"""Tests for the rule-generated semantic MBD model (app.cad.mbd)."""
from __future__ import annotations

import copy
import json
import math
from datetime import date, datetime, timedelta

import pytest
from build123d import Align, Box, Cylinder

from app.cad import fallbacks
from app.cad.brep_features import extract_brep_features
from app.cad.mbd import build_mbd, normalize_date, parse_tolerance, validate_mbd
from app.materials import estimate_mass_kg, get_material

SHA = "0123456789abcdef" * 4


def _build(script: str):
    namespace: dict = {}
    exec(script, namespace)  # noqa: S102 - trusted cached scripts
    return namespace["part"], namespace["PARAMS"]


def _features(script: str):
    part, params = _build(script)
    return extract_brep_features(part), params, part


def _mbd_for(script: str, *, material_id: str | None = "45", params=None, **kwargs):
    feats, script_params, part = _features(script)
    use_params = dict(script_params)
    if params is not None:
        use_params = params
    material = get_material(material_id) if material_id else None
    metrics = {"volume_mm3": round(part.volume, 3), "bbox_mm": feats["bbox"]["size"]}
    if material:
        metrics["mass_kg"] = estimate_mass_kg(part.volume, material["density_g_cm3"])
    defaults = {"params": use_params, "material": material, "metrics": metrics,
                "part_name": use_params.get("shape", "part"), "geometry_sha256": SHA,
                "step_bytes": 48213, "task_id": "tsk_mbd_test"}
    defaults.update(kwargs)
    mbd = build_mbd(feats, **defaults)
    return mbd, feats, metrics


@pytest.fixture(scope="module")
def flange_mbd():
    mbd, feats, metrics = _mbd_for(fallbacks.FLANGE_SCRIPT)
    return mbd, feats, metrics


@pytest.fixture(scope="module")
def bushing_mbd():
    return _mbd_for(fallbacks.BUSHING_SCRIPT)[0]


@pytest.fixture(scope="module")
def shaft_mbd():
    return _mbd_for(fallbacks.STEPPED_SHAFT_SCRIPT)[0]


def _items(mbd, collection: str, **match) -> list[dict]:
    out = []
    for item in mbd["pmi"][collection]:
        if all(item.get(k) == v for k, v in match.items()):
            out.append(item)
    return out


def _mini_features(diameter: float = 8.5, count: int = 2, through: bool = True,
                   depth: float | None = None) -> dict:
    length = float(depth) if depth is not None else 10.0
    hole = {
        "id": "H-01", "cylinder_id": "F-CYL-01", "diameter": diameter, "radius": diameter / 2.0,
        "axis": [0.0, 0.0, 1.0], "axis_point": [20.0, 0.0, 0.0], "through": through,
        "depth": None if through else depth, "length": length, "position_2d": [20.0, 0.0],
        "axial_min": 0.0, "axial_max": length, "surface_anchor": [20.0 + diameter / 2.0, 0.0, length / 2.0],
        "bbox": {"min": [0.0, 0.0, 0.0], "max": [100.0, 100.0, 10.0]},
        "centroid": [20.0, 0.0, length / 2.0],
    }
    cyl = {
        "id": "F-CYL-01", "kind": "hole", "radius": diameter / 2.0, "diameter": diameter,
        "axis": [0.0, 0.0, 1.0], "axis_point": [20.0, 0.0, 0.0], "axial_min": 0.0, "axial_max": length,
        "length": length, "through": through, "face_count": 1, "face_areas": [1.0], "area": 1.0,
        "surface_anchor": hole["surface_anchor"], "axis_mid": [20.0, 0.0, length / 2.0],
        "centroid": hole["centroid"], "bbox": hole["bbox"],
    }
    group = {
        "id": "G-HOLE-01", "count": count, "diameter": diameter, "through": through,
        "depth": None if through else depth, "hole_ids": ["H-01"], "axis": [0.0, 0.0, 1.0],
        "positions": [[20.0, 0.0]], "pattern": "single", "pitch_x": None, "pitch_y": None,
        "pcd": None, "pattern_center": None, "angle_step_deg": None,
        "edge_distances": [[20.0, 80.0, 50.0, 50.0]], "min_edge_center_distance": 20.0,
        "min_edge_distance": round(20.0 - diameter / 2.0, 4), "notes": [],
    }
    plane = {
        "id": "F-PLANE-01", "kind": "plane", "normal": [0.0, 0.0, -1.0], "point": [0.0, 0.0, 0.0],
        "area": 10000.0, "centroid": [0.0, 0.0, 0.0], "bbox": {"min": [0.0, 0.0, 0.0], "max": [100.0, 100.0, 0.0]},
        "role_hint": "base",
    }
    return {
        "bbox": {"min": [0.0, 0.0, 0.0], "max": [100.0, 100.0, 10.0], "size": [100.0, 100.0, 10.0],
                 "center": [50.0, 50.0, 5.0]},
        "volume_mm3": 100000.0, "faces": [plane], "cylinders": [cyl], "holes": [hole],
        "hole_groups": [group], "conical_faces": [], "toroidal_faces": [], "fillets": [], "chamfers": [],
        "concentric": {"coaxial_steps": [], "count": 0},
        "plate": {"axis": "z", "normal": [0.0, 0.0, 1.0], "thickness": 10.0, "base_face_id": "F-PLANE-01",
                  "top_face_id": "F-PLANE-01", "thickness_candidates": [], "extent_planes": {}},
        "datum_candidates": {"A": "F-PLANE-01", "B": None, "C": None},
        "datums": [{"label": "A", "kind": "plane", "target": "F-PLANE-01"}],
    }


# --------------------------------------------------------------------------- traceability

def test_traceability_and_model_shell(flange_mbd):
    mbd, feats, metrics = flange_mbd
    assert mbd["mbd_version"] == "1.0"
    tr = mbd["traceability"]
    assert tr["drawing_number"] == "VP-SQUARE_FLANGE-0123"
    assert tr["revision"] == "A"
    assert tr["generated_at"] == date.today().isoformat()
    assert date.fromisoformat(tr["generated_at"]) <= date.today()
    assert tr["geometry_sha256"] == SHA
    assert tr["step_bytes"] == 48213
    assert tr["task_id"] == "tsk_mbd_test"
    assert tr["part_name"] == "square_flange"
    assert tr["shape"] == "square_flange"
    assert tr["family"] == "prismatic"
    assert tr["units"] == "mm"
    assert tr["projection"] == "first_angle"
    assert tr["bbox_mm"] == [120.0, 120.0, 12.0]
    assert tr["volume_mm3"] == pytest.approx(metrics["volume_mm3"])
    assert tr["mass_kg"] == pytest.approx(metrics["mass_kg"])
    assert tr["mass_kg"] == pytest.approx(1.266, abs=0.002)

    mat = mbd["material"]
    assert mat["id"] == "45" and mat["name"] == "45钢" and mat["density_g_cm3"] == pytest.approx(7.85)

    # features list is first-class & normalised, feature_index maps every id
    kinds = {f["kind"] for f in mbd["features"]}
    assert kinds == {"plane", "cylinder", "hole", "hole_group"}
    ids = [f["id"] for f in mbd["features"]]
    assert len(ids) == len(set(ids))
    assert mbd["feature_index"] == {f["id"]: f["kind"] for f in mbd["features"]}
    assert "G-HOLE-02" in mbd["feature_index"] and mbd["feature_index"]["G-HOLE-02"] == "hole_group"
    cyl = next(f for f in mbd["features"] if f["id"] == "F-CYL-01")
    assert cyl["kind"] == "cylinder" and cyl["cylinder_kind"] == "hole"

    pmi = mbd["pmi"]
    assert set(pmi) == {"datums", "dimensions", "roughness", "gdt", "notes", "general_notes", "assumptions"}
    assert pmi["general_notes"]["roughness"] == "其余 Ra12.5"
    assert pmi["general_notes"]["linear_tolerance"] == "GB/T 1804-m"
    assert pmi["general_notes"]["geometric_tolerance"] == "GB/T 1184-K"
    assert validate_mbd(mbd) == []
    json.dumps(mbd, ensure_ascii=False, allow_nan=False)


def test_drawing_number_generated_at_and_overrides(flange_mbd):
    _, feats, _ = flange_mbd
    mbd = build_mbd(feats)
    assert mbd["traceability"]["drawing_number"] == "VP-PART-0000"  # no sha -> 0000, shape = part_name
    assert mbd["traceability"]["geometry_sha256"] is None
    assert mbd["traceability"]["step_bytes"] is None
    assert mbd["traceability"]["generated_at"] == date.today().isoformat()
    assert validate_mbd(mbd) == []  # geometry_sha256 may be None at model level (QA enforces it)

    mbd2 = build_mbd(feats, geometry_sha256="ABCDEF" + "0" * 58, params={"shape": "my-part v2"})
    assert mbd2["traceability"]["geometry_sha256"] == ("ABCDEF" + "0" * 58).lower()
    assert mbd2["traceability"]["drawing_number"] == "VP-MY_PART_V2-ABCD"
    assert mbd2["traceability"]["shape"] == "my-part v2"
    assert validate_mbd(mbd2) == []

    mbd3 = build_mbd(feats, drawing_number="VP-CUSTOM-001", revision="B",
                     generated_at="2026-03-05", geometry_sha256="not-a-hash")
    assert mbd3["traceability"]["drawing_number"] == "VP-CUSTOM-001"
    assert mbd3["traceability"]["revision"] == "B"
    assert mbd3["traceability"]["generated_at"] == "2026-03-05"
    assert mbd3["traceability"]["geometry_sha256"] is None  # invalid hash is dropped, never faked
    assert validate_mbd(mbd3) == []

    assert normalize_date("2026-03-05T10:00:00Z") == "2026-03-05"
    assert normalize_date(datetime(2026, 3, 5, 8, 30)) == "2026-03-05"
    assert normalize_date(date(2026, 3, 5)) == "2026-03-05"
    assert normalize_date("garbage") == date.today().isoformat()
    assert normalize_date(None) == date.today().isoformat()


def test_mass_derived_from_volume_when_metrics_missing(flange_mbd):
    _, feats, _ = flange_mbd
    mat = get_material("6061")
    mbd = build_mbd(feats, material=mat, params={"shape": "square_flange"})
    vol = feats["volume_mm3"]
    assert mbd["traceability"]["volume_mm3"] == pytest.approx(vol, abs=0.01)
    assert mbd["traceability"]["mass_kg"] == pytest.approx(vol * 2.70 / 1e6, abs=0.002)
    assert mbd["traceability"]["bbox_mm"] == [120.0, 120.0, 12.0]


# --------------------------------------------------------------------------- prismatic datums / dims

def test_prismatic_datums(flange_mbd):
    mbd, feats, _ = flange_mbd
    datums = {d["label"]: d for d in mbd["pmi"]["datums"]}
    assert set(datums) == {"A", "B", "C"}
    faces = {f["id"]: f for f in feats["faces"]}
    a, b, c = datums["A"], datums["B"], datums["C"]
    assert len({a["target"], b["target"], c["target"]}) == 3
    for d in (a, b, c):
        assert d["kind"] == "plane"
        assert d["target"] in faces
        assert d["anchor"] == faces[d["target"]]["centroid"]
        assert d["normal"] == faces[d["target"]]["normal"]
        assert d["note"]
    assert a["normal"] == [0.0, 0.0, -1.0] and a["anchor"][2] == 0.0
    assert b["normal"] == [-1.0, 0.0, 0.0] and b["anchor"][0] == -60.0
    assert c["normal"] == [0.0, -1.0, 0.0] and c["anchor"][1] == -60.0
    # normals are mutually perpendicular
    assert abs(sum(a["normal"][i] * b["normal"][i] for i in range(3))) < 1e-6
    assert abs(sum(b["normal"][i] * c["normal"][i] for i in range(3))) < 1e-6


def test_overall_and_thickness_dimensions(flange_mbd):
    mbd, feats, _ = flange_mbd
    dims = mbd["pmi"]["dimensions"]
    ids = [d["id"] for d in dims]
    assert ids == [f"D-{i:02d}" for i in range(1, len(dims) + 1)]
    overall = {d["axis"]: d for d in dims if d["kind"] == "overall"}
    assert set(overall) == {"x", "y", "z"}
    assert [overall[a]["value"] for a in "xyz"] == [120.0, 120.0, 12.0]
    assert overall["x"]["targets"] == ["F-PLANE-04", "F-PLANE-05"]
    assert overall["y"]["targets"] == ["F-PLANE-03", "F-PLANE-06"]
    assert overall["z"]["targets"] == ["F-PLANE-01", "F-PLANE-02"]
    assert overall["x"]["text"] == "120" and overall["z"]["text"] == "12"
    assert all(d["unit"] == "mm" and d["tolerance_class"] == "GB/T 1804-m" for d in overall.values())

    thickness = [d for d in dims if d["kind"] == "thickness"]
    assert len(thickness) == 1
    th = thickness[0]
    assert th["value"] == 12.0 and th["axis"] == "z" and th["name"] == "板厚"
    assert th["targets"] == ["F-PLANE-01", "F-PLANE-02"]

    index = mbd["feature_index"]
    for d in dims:
        assert d["targets"], d
        assert all(t in index for t in d["targets"]), d
        assert isinstance(d["text"], str) and d["text"]
        assert math.isfinite(d["value"])


def test_hole_group_callouts(flange_mbd):
    mbd, _, _ = flange_mbd
    hole_dims = [d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group"]
    assert len(hole_dims) == 2
    bore, corner = hole_dims
    assert bore["group_id"] == "G-HOLE-01"
    assert bore["count"] == 1 and bore["diameter"] == 30.0 and bore["value"] == 30.0
    assert bore["text"] == "Ø30 通孔"
    assert bore["targets"] == ["G-HOLE-01", "H-01"]

    assert corner["group_id"] == "G-HOLE-02"
    assert corner["count"] == 4 and corner["diameter"] == 8.4 and corner["through"] is True
    assert corner["text"].startswith("4×Ø8.4 通孔")
    # thread hint from PARAMS corner_hole = "M8" matches the 8.4 clearance diameter
    assert "M8" in corner["text"]
    assert corner["targets"][0] == "G-HOLE-02"
    assert set(corner["targets"][1:]) == {"H-02", "H-03", "H-04", "H-05"}
    assert all(t in mbd["feature_index"] for t in bore["targets"] + corner["targets"])


def test_hole_position_dimensions(flange_mbd):
    mbd, _, _ = flange_mbd
    pos = [d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_position"]
    bore = [d for d in pos if d["group_id"] == "G-HOLE-01"]
    corner = [d for d in pos if d["group_id"] == "G-HOLE-02"]
    assert len(bore) == 2
    assert {d["value_type"] for d in bore} == {"edge_distance"}
    assert {d["axis"] for d in bore} == {"x", "y"}
    assert all(d["value"] == 60.0 for d in bore)
    assert all(d["targets"][0] == "G-HOLE-01" and len(d["targets"]) == 2 for d in bore)
    assert all(d["targets"][1] in mbd["feature_index"] for d in bore)

    by_type = {d["value_type"]: d for d in corner}
    assert set(by_type) == {"pitch_x", "pitch_y", "edge_distance"}
    assert by_type["pitch_x"]["value"] == 90.0 and by_type["pitch_x"]["axis"] == "x"
    assert by_type["pitch_y"]["value"] == 90.0 and by_type["pitch_y"]["axis"] == "y"
    assert by_type["edge_distance"]["value"] == 15.0 and by_type["edge_distance"]["axis"] == "x"
    assert by_type["edge_distance"]["targets"] == ["G-HOLE-02", "F-PLANE-04"]
    for d in pos:
        assert d["unit"] == "mm"
        assert d["value_type"] in ("edge_distance", "pitch_x", "pitch_y", "pcd", "angle_step")
        assert d["axis"] in ("x", "y", "z", "pcd")
        assert d["text"]


def test_large_plate_mbd_has_polar_pcd_and_angle_dims():
    from build123d import BuildPart, BuildSketch, Circle, Mode, PolarLocations, Rectangle, extrude

    with BuildPart() as bp:
        with BuildSketch():
            Rectangle(200, 200)
            Circle(30, mode=Mode.SUBTRACT)
            with PolarLocations(80, 12):
                Circle(3.4, mode=Mode.SUBTRACT)
        extrude(amount=20)
    feats = extract_brep_features(bp.part)
    mbd = build_mbd(feats, params={"shape": "large_plate"}, geometry_sha256=SHA,
                    material=get_material("45"), metrics={"volume_mm3": round(bp.part.volume, 3)})
    assert validate_mbd(mbd) == []
    hole_dims = {d["group_id"]: d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group"}
    assert hole_dims["G-HOLE-01"]["text"] == "Ø60 通孔"
    assert hole_dims["G-HOLE-02"]["text"] == "12×Ø6.8 通孔（分布圆 Ø160）"
    pos = [d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_position" and d["group_id"] == "G-HOLE-02"]
    types = {d["value_type"]: d for d in pos}
    assert types["pcd"]["value"] == 160.0 and types["pcd"]["axis"] == "pcd"
    assert types["pcd"]["text"] == "分布圆 Ø160"
    assert types["angle_step"]["value"] == 30.0 and types["angle_step"]["unit"] == "°"
    assert types["angle_step"]["text"] == "12×30° 均布"
    assert types["edge_distance"]["value"] == 100.0  # pattern centre (0,0) to nearest edge (100 - 0)
    assert types["edge_distance"]["axis"] == "x"
    assert types["edge_distance"]["targets"][0] == "G-HOLE-02"
    # position GD&T goes on the largest hole group (most holes: 12x bolt circle)
    position = [t for t in mbd["pmi"]["gdt"] if t["characteristic"] == "position"]
    assert len(position) == 1
    assert position[0]["targets"] == ["G-HOLE-02"]
    assert position[0]["datums"] == ["A", "B", "C"]
    assert position[0]["tolerance"] == "Ø0.2"


# --------------------------------------------------------------------------- roughness / GD&T / notes

def test_roughness_assignments(flange_mbd):
    mbd, feats, _ = flange_mbd
    rough = mbd["pmi"]["roughness"]
    assert [r["id"] for r in rough] == [f"R-{i:02d}" for i in range(1, len(rough) + 1)]
    by_target = {r["target"]: r for r in rough}
    assert len(by_target) == len(rough)  # no duplicate targets
    index = mbd["feature_index"]
    for r in rough:
        assert r["target"] in index
        assert r["target_kind"] in ("face", "hole", "plane")
        assert r["value"].startswith("Ra")
        assert len(r["anchor"]) == 3 and all(math.isfinite(c) for c in r["anchor"])
    assert by_target["F-PLANE-01"]["value"] == "Ra3.2"   # datum A (bottom)
    assert by_target["F-PLANE-02"]["value"] == "Ra3.2"   # top opposite plane
    assert by_target["F-PLANE-04"]["value"] == "Ra6.3"   # datum B
    assert by_target["F-PLANE-03"]["value"] == "Ra6.3"   # datum C
    assert by_target["G-HOLE-01"]["value"] == "Ra1.6"    # largest bore
    assert by_target["G-HOLE-02"]["value"] == "Ra3.2"    # mounting holes
    assert by_target["G-HOLE-01"]["target_kind"] == "hole"
    assert by_target["F-PLANE-01"]["target_kind"] == "plane"
    # anchors lie on the referenced geometry
    plane_a = next(f for f in feats["faces"] if f["id"] == "F-PLANE-01")
    assert by_target["F-PLANE-01"]["anchor"] == plane_a["centroid"]
    hole = next(h for h in mbd["features"] if h["kind"] == "hole" and h["id"] == "H-01")
    anchor = by_target["G-HOLE-01"]["anchor"]
    radial = math.hypot(anchor[0] - hole["axis_point"][0], anchor[1] - hole["axis_point"][1])
    assert radial == pytest.approx(hole["radius"], abs=1e-3)
    assert mbd["pmi"]["general_notes"]["roughness"] == "其余 Ra12.5"


def test_gdt_assignments(flange_mbd):
    mbd, _, _ = flange_mbd
    gdt = mbd["pmi"]["gdt"]
    labels = {d["label"] for d in mbd["pmi"]["datums"]}
    index = mbd["feature_index"]
    by_char = {}
    for t in gdt:
        by_char.setdefault(t["characteristic"], []).append(t)
        assert set(t["targets"]) <= set(index)
        assert t["targets"]
        tokens = [p for ref in t["datums"] for p in ref.split("-")]
        assert set(tokens) <= labels
        assert len(t["anchor"]) == 3
        assert t["label"] and t["symbol"]
    assert by_char["flatness"][0]["datums"] == []  # flatness never references a datum
    assert by_char["flatness"][0]["tolerance"] == 0.05
    assert by_char["flatness"][0]["targets"] == ["F-PLANE-01"]
    assert by_char["flatness"][0]["symbol"] == "▱"
    assert by_char["flatness"][0]["label"] == "平面度 0.05"
    assert by_char["parallelism"][0]["targets"] == ["F-PLANE-02"]
    assert by_char["parallelism"][0]["datums"] == ["A"]
    assert by_char["parallelism"][0]["symbol"] == "∥"
    assert {tuple(t["targets"]) for t in by_char["perpendicularity"]} == {("F-PLANE-04",), ("F-PLANE-03",)}
    assert all(t["datums"] == ["A"] for t in by_char["perpendicularity"])
    position = by_char["position"][0]
    assert position["targets"] == ["G-HOLE-02"]
    assert position["datums"] == ["A", "B", "C"]
    assert position["tolerance"] == "Ø0.2" and position["symbol"] == "⌖"
    assert parse_tolerance(position["tolerance"]) == 0.2
    assert [t["id"] for t in gdt] == [f"T-{i:02d}" for i in range(1, len(gdt) + 1)]


def test_technical_notes_and_assumptions():
    flange_params = _build(fallbacks.FLANGE_SCRIPT)[1]
    mbd, _, _ = _mbd_for(fallbacks.FLANGE_SCRIPT, params={
        **flange_params, "assumptions": ["未注圆角按 R2", 123, "   ", "孔位按理论正确尺寸", None],
    })
    notes = mbd["pmi"]["notes"]
    assert 5 <= len(notes) <= 6
    assert all(isinstance(n, str) and n.strip() for n in notes)
    assert not any(n.lstrip()[:2].rstrip(".").rstrip("、").isdigit() for n in notes)
    assert "45钢" in notes[0] and "GB/T 699" in notes[0] and "调质" in notes[0] and "HBW 217-255" in notes[0]
    assert "未注圆角半径 R2" in notes[1] and "未注倒角 C1" in notes[1] and "去毛刺" in notes[1]
    assert "GB/T 1804-m" in notes[2] and "GB/T 1184-K" in notes[2]
    assert "发黑处理" in notes[3] and "表面不得有划伤" in notes[3]
    assert "基准 A" in notes[4]
    assert "防锈包装" in notes[5]
    assert mbd["pmi"]["assumptions"] == ["未注圆角按 R2", "孔位按理论正确尺寸"]

    # default: no assumptions in params -> empty list
    mbd_default, _, _ = _mbd_for(fallbacks.FLANGE_SCRIPT)
    assert mbd_default["pmi"]["assumptions"] == []
    # non-list assumptions are ignored
    mbd_bad, _, _ = _mbd_for(fallbacks.FLANGE_SCRIPT, params={"shape": "square_flange", "assumptions": "oops"})
    assert mbd_bad["pmi"]["assumptions"] == []


def test_material_fallback_and_material_specific_notes(flange_mbd):
    _, feats, _ = flange_mbd
    mbd = build_mbd(feats, params={"shape": "square_flange"})
    assert mbd["material"] is None
    assert mbd["pmi"]["notes"][0] == "材料：45钢（GB/T 699），调质 220–250 HBW"
    assert "表面不得有划伤" in mbd["pmi"]["notes"][3]
    assert validate_mbd(mbd) == []

    alu = get_material("6061")
    mbd_al = build_mbd(feats, params={"shape": "square_flange"}, material=alu)
    assert "6061-T6 铝合金" in mbd_al["pmi"]["notes"][0]
    assert "阳极氧化" in mbd_al["pmi"]["notes"][3]
    assert "硬度 HBW 95" in mbd_al["pmi"]["notes"][0]

    q235 = get_material("q235")
    mbd_q = build_mbd(feats, params={"shape": "square_flange"}, material=q235)
    note = mbd_q["pmi"]["notes"][0]
    assert "Q235B" in note and "GB/T 700-2006" in note
    assert "硬度" not in note  # "不热处理" / hardness "—" -> no hardness wording
    assert validate_mbd(mbd_q) == []


# --------------------------------------------------------------------------- thread hints / keyway

def test_thread_hint_tap_drill_clearance_and_no_match():
    # M10 tap drill 8.5 -> threaded hole callout
    mbd = build_mbd(_mini_features(8.5, 2, through=True), params={"hole_thread": "M10"})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "2×M10-6H 螺纹孔（底孔 Ø8.5）"

    # M10 clearance 10.5 (PARAMS key containing "thread") -> clearance callout with M10
    mbd = build_mbd(_mini_features(10.5, 2, through=True), params={"mounting_thread": "M10"})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "2×Ø10.5 通孔（配 M10 螺栓）"
    assert "M10" in dim["text"] and "Ø10.5" in dim["text"] and dim["text"].startswith("2×")

    # M8 clearance 8.4 single hole -> no count prefix, still names M8
    mbd = build_mbd(_mini_features(8.4, 1, through=True), params={"corner_hole": "M8"})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "Ø8.4 通孔（配 M8 螺栓）"

    # M10 spec with a Ø20 hole does not match (tolerance 0.6 mm) -> plain callout
    mbd = build_mbd(_mini_features(20.0, 1, through=True), params={"hole_thread": "M10"})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "Ø20 通孔"
    assert "M10" not in dim["text"]

    # blind threaded hole: tap drill + depth note
    mbd = build_mbd(_mini_features(6.8, 4, through=False, depth=16.0), params={"mounting_thread": "M8"})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "4×M8-6H 螺纹孔（底孔 Ø6.8，深 16）"

    # blind non-threaded hole
    mbd = build_mbd(_mini_features(6.0, 1, through=False, depth=12.0), params={})
    dim = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group")
    assert dim["text"] == "Ø6 盲孔 深 12"


def test_flange_and_bearing_thread_hints_from_fallback_params(flange_mbd):
    mbd, _, _ = flange_mbd
    corner = next(d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group" and d["group_id"] == "G-HOLE-02")
    assert corner["text"] == "4×Ø8.4 通孔（配 M8 螺栓）"

    bearing, _, _ = _mbd_for(fallbacks.BEARING_BLOCK_SCRIPT)
    assert bearing["traceability"]["family"] == "prismatic"  # "bearing" excludes the rotational hint
    assert validate_mbd(bearing) == []
    mount = next(d for d in bearing["pmi"]["dimensions"] if d["kind"] == "hole_group" and d["diameter"] == 10.5)
    assert "M10" in mount["text"] and "2×Ø10.5 通孔" in mount["text"]
    bore = next(d for d in bearing["pmi"]["dimensions"] if d["kind"] == "hole_group" and d["diameter"] == 30.0)
    assert bore["text"] == "Ø30 通孔"
    # the Y-axis bore gets in-plane (X/Z) edge locating dims, the Z holes get pitch_x + edge distance
    pos = [d for d in bearing["pmi"]["dimensions"] if d["kind"] == "hole_position"]
    bore_pos = [d for d in pos if d["group_id"] == bore["group_id"]]
    assert {d["axis"] for d in bore_pos} == {"x", "z"}
    mount_pos = [d for d in pos if d["group_id"] == mount["group_id"]]
    assert {d["value_type"] for d in mount_pos} == {"pitch_x", "edge_distance"}
    assert next(d for d in mount_pos if d["value_type"] == "pitch_x")["value"] == 92.0


def test_keyway_hint_dimensions(shaft_mbd):
    dims = shaft_mbd["pmi"]["dimensions"]
    keyway = [d for d in dims if d["kind"] == "keyway"]
    assert len(keyway) == 3
    by_param = {d["param"]: d for d in keyway}
    assert by_param["keyway_width_mm"]["value"] == 6.0 and by_param["keyway_width_mm"]["name"] == "键槽宽度"
    assert by_param["keyway_depth_mm"]["value"] == 3.0 and by_param["keyway_depth_mm"]["name"] == "键槽深度"
    assert by_param["keyway_length_mm"]["value"] == 36.0 and by_param["keyway_length_mm"]["name"] == "键槽长度"
    for d in keyway:
        assert d["source"] == "params"
        assert d["targets"] == ["F-CYL-01"] and d["targets"][0] in shaft_mbd["feature_index"]
        assert d["text"].startswith("键槽")
    # no keyway hints -> no keyway dims
    shaft_no_hint = _mbd_for(fallbacks.STEPPED_SHAFT_SCRIPT, params={"shape": "stepped_shaft"})[0]
    assert not [d for d in shaft_no_hint["pmi"]["dimensions"] if d["kind"] == "keyway"]


# --------------------------------------------------------------------------- rotational parts

def test_rotational_bushing(bushing_mbd):
    mbd = bushing_mbd
    tr = mbd["traceability"]
    assert tr["family"] == "rotational"
    assert tr["shape"] == "bushing"
    assert validate_mbd(mbd) == []
    datums = mbd["pmi"]["datums"]
    assert [d["label"] for d in datums] == ["A", "B"]
    assert all(d["kind"] == "axis" for d in datums)
    assert datums[0]["target"] == "F-CYL-01" and datums[0]["normal"] == [0.0, 0.0, 1.0]
    assert datums[1]["target"] == "F-CYL-02"  # largest bore (coaxial -> common datum A-B)
    assert "同轴" in datums[1]["note"] and "A-B" in datums[1]["note"]
    assert datums[0]["anchor"][:2] == [0.0, 0.0] and datums[0]["anchor"][2] == 20.0

    dims = mbd["pmi"]["dimensions"]
    assert not [d for d in dims if d["kind"] == "thickness"]
    overall = {d["axis"]: d["value"] for d in dims if d["kind"] == "overall"}
    assert overall == {"x": 50.0, "y": 50.0, "z": 40.0}
    hg = [d for d in dims if d["kind"] == "hole_group"]
    assert len(hg) == 1 and hg[0]["text"] == "Ø25 通孔"

    rough = {r["target"]: r for r in mbd["pmi"]["roughness"]}
    assert rough["F-CYL-01"]["value"] == "Ra1.6" and rough["F-CYL-01"]["target_kind"] == "face"
    assert rough["F-CYL-02"]["value"] == "Ra1.6" and rough["F-CYL-02"]["target_kind"] == "hole"
    assert rough["F-PLANE-01"]["value"] == "Ra6.3" and rough["F-PLANE-02"]["value"] == "Ra6.3"

    gdt = {t["characteristic"]: t for t in mbd["pmi"]["gdt"]}
    assert set(gdt) == {"runout", "concentricity"}
    assert gdt["runout"]["targets"] == ["F-CYL-01"] and gdt["runout"]["datums"] == ["A-B"]
    assert gdt["runout"]["tolerance"] == 0.02 and gdt["runout"]["symbol"] == "↗"
    assert gdt["concentricity"]["targets"] == ["F-CYL-02"] and gdt["concentricity"]["datums"] == ["A-B"]
    assert parse_tolerance(gdt["concentricity"]["tolerance"]) == 0.025
    assert gdt["concentricity"]["symbol"] == "◎"
    notes = mbd["pmi"]["notes"]
    assert "公共基准 A-B 的圆跳动" in notes[4]


def test_rotational_stepped_shaft(shaft_mbd):
    mbd = shaft_mbd
    assert mbd["traceability"]["family"] == "rotational"
    assert validate_mbd(mbd) == []
    datums = mbd["pmi"]["datums"]
    assert [d["label"] for d in datums] == ["A", "B"]
    assert datums[0]["target"] == "F-CYL-01"  # Ø30 x 60 main journal
    assert datums[1]["target"] == "F-CYL-02"  # next outer journal Ø20
    assert "外圆" in datums[1]["note"]

    rough = {r["target"]: r for r in mbd["pmi"]["roughness"]}
    assert rough["F-CYL-01"]["value"] == "Ra1.6"
    assert rough["F-CYL-02"]["value"] == "Ra3.2" and rough["F-CYL-03"]["value"] == "Ra3.2"
    planes_rough = [r for r in mbd["pmi"]["roughness"] if r["target"].startswith("F-PLANE-")]
    assert planes_rough and all(r["value"] == "Ra6.3" and r["target_kind"] == "plane" for r in planes_rough)
    # no hole group callouts / position tolerances on a shaft without holes
    assert not [d for d in mbd["pmi"]["dimensions"] if d["kind"] == "hole_group"]
    assert not [t for t in mbd["pmi"]["gdt"] if t["characteristic"] == "position"]
    gdt = {t["characteristic"]: t for t in mbd["pmi"]["gdt"]}
    assert gdt["runout"]["targets"] == ["F-CYL-01"] and gdt["runout"]["datums"] == ["A-B"]
    assert gdt["concentricity"]["targets"] == ["F-CYL-02"] and gdt["concentricity"]["datums"] == ["A-B"]


def test_geometry_only_family_detection_and_single_datum():
    # plain cylinder, no shape hint -> geometry heuristic says rotational
    feats = extract_brep_features(Cylinder(15, 80))
    assert feats["counts"]["cylinders"] == 1
    mbd = build_mbd(feats, geometry_sha256=SHA)
    tr = mbd["traceability"]
    assert tr["family"] == "rotational" and tr["shape"] == "part"
    assert [d["label"] for d in mbd["pmi"]["datums"]] == ["A"]  # only one cylinder -> no B
    gdt = {t["characteristic"]: t for t in mbd["pmi"]["gdt"]}
    assert set(gdt) == {"runout"}  # no second cylinder for concentricity
    assert gdt["runout"]["datums"] == ["A"]  # NOT "A-B"
    assert "基准 A 的圆跳动" in mbd["pmi"]["notes"][4]
    assert validate_mbd(mbd) == []

    # plain box, no hint -> prismatic
    box_feats = extract_brep_features(Box(100, 80, 20))
    mbd_box = build_mbd(box_feats, geometry_sha256=SHA)
    assert mbd_box["traceability"]["family"] == "prismatic"
    assert [d["label"] for d in mbd_box["pmi"]["datums"]] == ["A", "B", "C"]
    assert validate_mbd(mbd_box) == []

    # shape hint overrides: a "shaft" name forces rotational even for a box-like solid
    mbd_hint = build_mbd(box_feats, params={"shape": "shaft_adapter"}, geometry_sha256=SHA)
    assert mbd_hint["traceability"]["family"] == "rotational"
    # "bearing" / "轴承" excludes the rotational hint
    assert build_mbd(box_feats, params={"shape": "轴承座"}, geometry_sha256=SHA)["traceability"]["family"] == "prismatic"


def test_deterministic_output(flange_mbd):
    _, feats, _ = flange_mbd
    mat = get_material("45")
    params = _build(fallbacks.FLANGE_SCRIPT)[1]
    kwargs = dict(params=params, material=mat, metrics={"volume_mm3": 161286.819, "mass_kg": 1.266},
                  part_name="square_flange", geometry_sha256=SHA, step_bytes=1000, task_id="t1",
                  generated_at="2026-05-01")
    a = build_mbd(copy.deepcopy(feats), **kwargs)
    b = build_mbd(copy.deepcopy(feats), **kwargs)
    assert a == b
    assert json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False)
    # input features are not mutated by build_mbd
    before = json.dumps(feats, sort_keys=True, ensure_ascii=False)
    build_mbd(feats, params={"shape": "x"}, geometry_sha256=SHA)
    assert json.dumps(feats, sort_keys=True, ensure_ascii=False) == before


# --------------------------------------------------------------------------- validator

def test_parse_tolerance():
    assert parse_tolerance(0.05) == 0.05
    assert parse_tolerance("0.025") == 0.025
    assert parse_tolerance("Ø0.2") == 0.2
    assert parse_tolerance("⌀0.025") == 0.025
    assert parse_tolerance(" Ø 0.5 ") == 0.5
    assert parse_tolerance("abc") is None
    assert parse_tolerance(None) is None
    assert parse_tolerance(True) is None
    assert parse_tolerance(float("nan")) is None


def test_validate_mbd_catches_structural_errors(flange_mbd):
    mbd, _, _ = flange_mbd
    assert validate_mbd(mbd) == []
    assert validate_mbd(None) != []
    assert validate_mbd({}) != []

    def broken(mutator):
        clone = copy.deepcopy(mbd)
        mutator(clone)
        return validate_mbd(clone)

    # traceability
    assert broken(lambda m: m["traceability"].update(drawing_number=""))
    assert broken(lambda m: m["traceability"].update(revision=" "))
    assert broken(lambda m: m["traceability"].update(part_name=""))
    assert broken(lambda m: m["traceability"].update(family="weird"))
    assert broken(lambda m: m["traceability"].update(units="inch"))
    assert broken(lambda m: m["traceability"].update(projection="isometric"))
    assert broken(lambda m: m["traceability"].update(bbox_mm=[120, 120]))
    assert broken(lambda m: m["traceability"].update(geometry_sha256="abc123"))
    assert broken(lambda m: m["traceability"].update(step_bytes=0))
    assert broken(lambda m: m["traceability"].update(generated_at="2099-01-01"))  # future
    assert broken(lambda m: m["traceability"].update(generated_at="0000-00-00"))  # placeholder
    assert broken(lambda m: m["traceability"].update(generated_at="2026/01/01"))
    assert broken(lambda m: m["traceability"].update(mass_kg=float("nan")))  # non-finite + JSON
    assert broken(lambda m: m["material"].update(name=""))
    # features / index
    assert broken(lambda m: m["features"].append(copy.deepcopy(m["features"][0])))  # duplicate id
    assert broken(lambda m: m["feature_index"].update({"F-NOPE": "plane"}))
    assert broken(lambda m: m.update(mbd_version="2.0"))
    # datums
    assert broken(lambda m: m["pmi"]["datums"][0].update(target="F-NOPE"))
    assert broken(lambda m: m["pmi"]["datums"][0].update(normal=[0, 0, 0]))
    assert broken(lambda m: m["pmi"]["datums"][0].pop("anchor"))
    assert broken(lambda m: m["pmi"]["datums"][1].update(label="A"))  # duplicate label
    assert broken(lambda m: m["pmi"]["datums"][0].update(kind="point"))
    # dimensions
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(value=float("inf")))
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(targets=[]))
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(targets=["F-NOPE"]))
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(unit=""))
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(text=""))
    assert broken(lambda m: m["pmi"]["dimensions"][1].update(id=m["pmi"]["dimensions"][0]["id"]))
    assert broken(lambda m: m["pmi"]["dimensions"][0].update(kind=""))
    # roughness
    assert broken(lambda m: m["pmi"]["roughness"][0].update(target="F-NOPE"))
    assert broken(lambda m: m["pmi"]["roughness"][0].update(value="smooth"))
    assert broken(lambda m: m["pmi"]["roughness"][0].update(target_kind="edge"))
    assert broken(lambda m: m["pmi"]["roughness"][0].pop("anchor"))
    assert broken(lambda m: m["pmi"]["roughness"][0].update(id="R-02"))  # duplicate
    # gdt
    assert broken(lambda m: m["pmi"]["gdt"][1].update(datums=["Z"]))  # unknown datum
    assert broken(lambda m: m["pmi"]["gdt"][0].update(datums=["A"]))  # flatness with datum
    assert broken(lambda m: m["pmi"]["gdt"][-1].update(datums=[]))    # position without datum
    assert broken(lambda m: m["pmi"]["gdt"][0].update(tolerance=0))
    assert broken(lambda m: m["pmi"]["gdt"][0].update(tolerance="abc"))
    assert broken(lambda m: m["pmi"]["gdt"][0].update(targets=["F-NOPE"]))
    assert broken(lambda m: m["pmi"]["gdt"][0].update(targets=[]))
    assert broken(lambda m: m["pmi"]["gdt"][0].update(characteristic="wobble"))
    assert broken(lambda m: m["pmi"]["gdt"][0].pop("anchor"))
    assert broken(lambda m: m["pmi"]["gdt"][0].update(id="T-02"))  # duplicate
    # notes / general notes / assumptions
    assert broken(lambda m: m["pmi"].update(notes=[]))
    assert broken(lambda m: m["pmi"].update(general_notes={}))
    assert broken(lambda m: m["pmi"].update(assumptions="nope"))
    # JSON serialisability
    assert broken(lambda m: m["traceability"].update(task_id=object()))


def test_mbd_large_plate_and_heat_sink_validate(flange_mbd):
    for case in fallbacks.FALLBACKS:
        mbd, feats, _ = _mbd_for(case.script)
        assert validate_mbd(mbd) == [], case.id
        tr = mbd["traceability"]
        expected_family = "rotational" if case.id in ("bushing", "stepped_shaft") else "prismatic"
        assert tr["family"] == expected_family, case.id
        # every roughness / gdt / dim target exists
        index = mbd["feature_index"]
        for r in mbd["pmi"]["roughness"]:
            assert r["target"] in index, (case.id, r)
        for t in mbd["pmi"]["gdt"]:
            assert all(x in index for x in t["targets"]), (case.id, t)
        # determinism of serialised model with fixed timestamp
        again = _mbd_for(case.script, generated_at="2026-06-01")[0]
        again2 = _mbd_for(case.script, generated_at="2026-06-01")[0]
        assert again == again2
