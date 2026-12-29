"""Tests for deterministic B-rep feature recognition (app.cad.brep_features)."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from pathlib import Path

import pytest
from build123d import (
    Align, Axis, Box, BuildPart, BuildSketch, Circle, Compound, Cylinder, GeomType, Mode,
    PolarLocations, Pos, Rectangle, chamfer, extrude, fillet,
)

from app.cad import fallbacks
from app.cad.brep_features import extract_brep_features

CAD_DIR = Path(__file__).resolve().parents[1] / "app" / "cad"


def _build(script: str):
    namespace: dict = {}
    exec(script, namespace)  # noqa: S102 - trusted cached scripts
    return namespace["part"], namespace["PARAMS"]


def _face(features: dict, fid: str) -> dict:
    return next(f for f in features["faces"] if f["id"] == fid)


def _cyl(features: dict, cid: str) -> dict:
    return next(c for c in features["cylinders"] if c["id"] == cid)


# --------------------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def flange():
    return _build(fallbacks.FLANGE_SCRIPT)


@pytest.fixture(scope="module")
def bracket():
    return _build(fallbacks.BRACKET_SCRIPT)


@pytest.fixture(scope="module")
def bushing():
    return _build(fallbacks.BUSHING_SCRIPT)


@pytest.fixture(scope="module")
def shaft():
    return _build(fallbacks.STEPPED_SHAFT_SCRIPT)


@pytest.fixture(scope="module")
def heat_sink():
    return _build(fallbacks.HEAT_SINK_SCRIPT)


@pytest.fixture(scope="module")
def bearing():
    return _build(fallbacks.BEARING_BLOCK_SCRIPT)


@pytest.fixture(scope="module")
def large_plate():
    """200x200x20 plate: Ø60 centre bore + 12xØ6.8 on PCD 160."""
    with BuildPart() as bp:
        with BuildSketch():
            Rectangle(200, 200)
            Circle(30, mode=Mode.SUBTRACT)
            with PolarLocations(80, 12):
                Circle(3.4, mode=Mode.SUBTRACT)
        extrude(amount=20)
    return bp.part


# --------------------------------------------------------------------------- square flange

def test_flange_bbox_and_planes(flange):
    part, _ = flange
    f = extract_brep_features(part)
    assert f["schema_version"] == "1.0"
    assert f["units"] == "mm"
    assert f["bbox"]["min"] == [-60.0, -60.0, 0.0]
    assert f["bbox"]["max"] == [60.0, 60.0, 12.0]
    assert f["bbox"]["size"] == [120.0, 120.0, 12.0]
    assert f["bbox"]["center"] == [0.0, 0.0, 6.0]
    assert f["volume_mm3"] == pytest.approx(part.volume, abs=0.01)

    # 6 planes: top/bottom (largest) + 4 side walls, all axis-aligned with outward normals
    assert len(f["faces"]) == 6
    areas = [p["area"] for p in f["faces"]]
    assert areas == sorted(areas, reverse=True)
    bottom, top = f["faces"][0], f["faces"][1]
    assert bottom["normal"] == [0.0, 0.0, -1.0] and bottom["role_hint"] == "base"
    assert top["normal"] == [0.0, 0.0, 1.0] and top["role_hint"] == "top"
    assert bottom["centroid"][2] == 0.0 and top["centroid"][2] == 12.0
    for face in f["faces"]:
        n = face["normal"]
        assert math.isclose(math.sqrt(sum(c * c for c in n)), 1.0, abs_tol=1e-3)
        assert max(abs(c) for c in n) > 0.999
        assert set(face) >= {"id", "kind", "normal", "point", "area", "centroid", "bbox", "role_hint"}
    # side wall x=-60 has outward normal -X, x=+60 has +X
    left = next(p for p in f["faces"] if p["centroid"][0] == -60.0)
    right = next(p for p in f["faces"] if p["centroid"][0] == 60.0)
    assert left["normal"] == [-1.0, 0.0, 0.0]
    assert right["normal"] == [1.0, 0.0, 0.0]


def test_flange_holes_and_groups(flange):
    part, _ = flange
    f = extract_brep_features(part)
    # 5 hole cylinders: Ø30 bore + 4x Ø8.4 corner holes
    holes = f["holes"]
    assert len(holes) == 5
    assert sorted(h["diameter"] for h in holes) == [8.4, 8.4, 8.4, 8.4, 30.0]
    assert all(h["through"] is True for h in holes)
    assert all(h["depth"] is None for h in holes)
    assert all(h["length"] == 12.0 for h in holes)
    assert all(h["axis"] == [0.0, 0.0, 1.0] for h in holes)

    bore = next(h for h in holes if h["diameter"] == 30.0)
    assert bore["position_2d"] == [0.0, 0.0]
    assert bore["cylinder_id"] == "F-CYL-01"
    corner_positions = sorted(tuple(h["position_2d"]) for h in holes if h["diameter"] == 8.4)
    assert corner_positions == [(-45.0, -45.0), (-45.0, 45.0), (45.0, -45.0), (45.0, 45.0)]

    groups = f["hole_groups"]
    assert [g["id"] for g in groups] == ["G-HOLE-01", "G-HOLE-02"]
    g_bore, g_corner = groups
    assert (g_bore["count"], g_bore["diameter"], g_bore["pattern"]) == (1, 30.0, "single")
    assert g_bore["positions"] == [[0.0, 0.0]]
    assert g_bore["edge_distances"] == [[60.0, 60.0, 60.0, 60.0]]
    assert g_bore["min_edge_center_distance"] == 60.0
    assert g_bore["min_edge_distance"] == 45.0

    assert g_corner["count"] == 4
    assert g_corner["diameter"] == 8.4
    assert g_corner["through"] is True and g_corner["depth"] is None
    assert g_corner["pattern"] == "grid"
    assert g_corner["pitch_x"] == 90.0 and g_corner["pitch_y"] == 90.0
    assert g_corner["grid_shape"] == [2, 2]
    assert g_corner["positions"] == [[-45.0, -45.0], [-45.0, 45.0], [45.0, -45.0], [45.0, 45.0]]
    assert g_corner["edge_distances"][0] == [15.0, 105.0, 15.0, 105.0]
    assert g_corner["edge_distances"][3] == [105.0, 15.0, 105.0, 15.0]
    assert all(sorted(d) == [15.0, 15.0, 105.0, 105.0] for d in g_corner["edge_distances"])
    assert g_corner["min_edge_center_distance"] == 15.0
    assert g_corner["min_edge_distance"] == pytest.approx(10.8)
    assert len(g_corner["hole_ids"]) == 4
    assert f["concentric"]["count"] == 0


def test_flange_plate_and_datums(flange):
    part, _ = flange
    f = extract_brep_features(part)
    plate = f["plate"]
    assert plate["axis"] == "z"
    assert plate["thickness"] == 12.0
    assert plate["base_face_id"] == "F-PLANE-01"
    assert plate["top_face_id"] == "F-PLANE-02"
    assert plate["area_pair"] == pytest.approx(2 * 13440.5682, abs=0.01)
    assert {c["axis"] for c in plate["thickness_candidates"]} == {"x", "y", "z"}
    assert plate["extent_planes"]["z"]["distance"] == 12.0
    assert f["datum_candidates"] == {"A": "F-PLANE-01", "B": "F-PLANE-04", "C": "F-PLANE-03"}
    datums = {d["label"]: d for d in f["datums"]}
    assert datums["A"]["normal"] == [0.0, 0.0, -1.0] and datums["A"]["anchor"][2] == 0.0
    assert datums["B"]["normal"] == [-1.0, 0.0, 0.0] and datums["B"]["anchor"][0] == -60.0
    assert datums["C"]["normal"] == [0.0, -1.0, 0.0] and datums["C"]["anchor"][1] == -60.0
    assert len({datums[k]["target"] for k in "ABC"}) == 3
    # corner fillets show up as boss cylinders of Ø12 (R6), a boss class, never as holes
    bosses = [c for c in f["cylinders"] if c["kind"] == "boss"]
    assert len(bosses) == 4
    assert all(c["diameter"] == 12.0 and c["radius"] == 6.0 for c in bosses)
    assert f["counts"] == {"planes": 6, "cylinders": 9, "holes": 5, "bosses": 4, "cones": 0, "tori": 0, "hole_groups": 2}


# --------------------------------------------------------------------------- L-bracket

def test_l_bracket_features(bracket):
    part, _ = bracket
    f = extract_brep_features(part)
    assert f["bbox"]["min"] == [0.0, -30.0, 0.0]
    assert f["bbox"]["max"] == [80.0, 30.0, 50.0]
    assert f["bbox"]["size"] == [80.0, 60.0, 50.0]

    # holes: 2x Ø6.5 through the 8 mm base plate at x=68, y=+-18
    assert len(f["holes"]) == 2
    assert all(h["diameter"] == 6.5 and h["through"] is True and h["length"] == 8.0 for h in f["holes"])
    assert sorted(tuple(h["position_2d"]) for h in f["holes"]) == [(68.0, -18.0), (68.0, 18.0)]
    assert len(f["hole_groups"]) == 1
    g = f["hole_groups"][0]
    assert g["count"] == 2 and g["diameter"] == 6.5 and g["through"] is True
    assert g["pattern"] == "linear"
    assert g["pitch_y"] == 36.0 and g["pitch_x"] is None
    assert g["min_edge_center_distance"] == 12.0
    assert g["min_edge_distance"] == pytest.approx(8.75)

    # planes: both horizontal (±Z) and vertical (±X / ±Y) faces are present
    normals = [tuple(p["normal"]) for p in f["faces"]]
    assert (0.0, 0.0, -1.0) in normals and (0.0, 0.0, 1.0) in normals
    assert (-1.0, 0.0, 0.0) in normals and (0.0, -1.0, 0.0) in normals

    # datum A is the horizontal, largest plane (bottom z=0)
    datums = {d["label"]: d for d in f["datums"]}
    a_face = _face(f, datums["A"]["target"])
    assert a_face["normal"] == [0.0, 0.0, -1.0]
    assert a_face["area"] == max(p["area"] for p in f["faces"])
    assert datums["A"]["anchor"][2] == 0.0
    # B = upright back face x=0 (normal -X), C = front face y=-30 (normal -Y)
    assert datums["B"]["normal"] == [-1.0, 0.0, 0.0] and datums["B"]["anchor"][0] == 0.0
    assert datums["C"]["normal"] == [0.0, -1.0, 0.0] and datums["C"]["anchor"][1] == -30.0

    # base plate thickness 8 (z=0..8)
    assert f["plate"]["axis"] == "z"
    assert f["plate"]["thickness"] == 8.0
    assert f["plate"]["base_face_id"] == datums["A"]["target"]


# --------------------------------------------------------------------------- rotational parts

def test_bushing_features(bushing):
    part, _ = bushing
    f = extract_brep_features(part)
    assert f["bbox"]["size"] == [50.0, 50.0, 40.0]
    cyls = {c["kind"]: c for c in f["cylinders"]}
    assert set(cyls) == {"boss", "hole"}
    outer, bore = cyls["boss"], cyls["hole"]
    assert outer["diameter"] == 50.0 and outer["length"] == 40.0 and outer["axis"] == [0.0, 0.0, 1.0]
    assert bore["diameter"] == 25.0 and bore["through"] is True and bore["length"] == 40.0
    assert outer["axis_point"] == bore["axis_point"] == [0.0, 0.0, 0.0]
    assert len(f["holes"]) == 1
    h = f["holes"][0]
    assert h["diameter"] == 25.0 and h["through"] is True and h["depth"] is None
    assert h["position_2d"] == [0.0, 0.0]
    # anchors are real surface points: boss anchor at radius 25, bore anchor at radius 12.5
    assert math.hypot(outer["surface_anchor"][0], outer["surface_anchor"][1]) == pytest.approx(25.0, abs=1e-3)
    assert math.hypot(bore["surface_anchor"][0], bore["surface_anchor"][1]) == pytest.approx(12.5, abs=1e-3)
    assert f["counts"]["cones"] == 0 and f["counts"]["tori"] == 0


def test_stepped_shaft_features(shaft):
    part, _ = shaft
    f = extract_brep_features(part)
    assert f["bbox"]["size"] == [30.0, 30.0, 120.0]
    assert f["holes"] == []
    assert f["hole_groups"] == []
    cyls = f["cylinders"]
    assert len(cyls) == 3
    assert all(c["kind"] == "boss" for c in cyls)
    # coaxial journals, never merged across the wider middle step
    assert {tuple(c["axis_point"]) for c in cyls} == {(0.0, 0.0, 0.0)}
    assert all(tuple(c["axis"]) == (0.0, 0.0, 1.0) for c in cyls)
    by_span = sorted((c["axial_min"], c["axial_max"], c["diameter"], c["length"]) for c in cyls)
    assert by_span == [(0.0, 30.0, 20.0, 30.0), (30.0, 90.0, 30.0, 60.0), (90.0, 120.0, 20.0, 30.0)]
    assert len(f["faces"]) == 9  # 4 circular shoulder/end faces + 5 keyway planes
    # keyway floor plane at x=12 is present as a planar face (geometry only)
    assert any(p["normal"] == [1.0, 0.0, 0.0] and p["centroid"][0] == 12.0 for p in f["faces"])


# --------------------------------------------------------------------------- heat sink

def test_heat_sink_features_complete_quickly(heat_sink):
    part, _ = heat_sink
    started = time.perf_counter()
    f = extract_brep_features(part)
    elapsed = time.perf_counter() - started
    assert elapsed < 6.0, f"feature extraction took {elapsed:.2f}s"
    assert f["holes"] == [] and f["cylinders"] == [] and f["hole_groups"] == []
    assert f["counts"]["planes"] == 86
    assert f["bbox"]["size"] == [100.0, 80.0, 36.0]
    assert f["plate"]["axis"] == "z"
    assert f["plate"]["thickness"] == 6.0  # base plate thickness (largest opposite plane pair)
    datums = {d["label"]: d for d in f["datums"]}
    a_face = _face(f, datums["A"]["target"])
    assert a_face["normal"] == [0.0, 0.0, -1.0] and a_face["area"] == 8000.0
    assert datums["B"]["normal"] in ([-1.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    assert datums["C"]["normal"] in ([0.0, -1.0, 0.0], [0.0, 1.0, 0.0])


# --------------------------------------------------------------------------- bearing block

def test_bearing_block_features(bearing):
    part, _ = bearing
    f = extract_brep_features(part)
    assert f["bbox"]["size"] == [120.0, 44.0, 66.0]
    holes = f["holes"]
    assert len(holes) == 3
    bore = next(h for h in holes if h["diameter"] == 30.0)
    mount = [h for h in holes if h["diameter"] == 10.5]
    assert len(mount) == 2
    # bore along Y, through the housing, no 2D Z-position
    assert bore["axis"] == [0.0, 1.0, 0.0]
    assert bore["through"] is True and bore["length"] == 44.0
    assert bore["position_2d"] is None
    assert bore["axis_point"] == [0.0, 0.0, 36.0]
    # 2x Ø10.5 mounting holes along Z through the 12 mm base
    assert all(h["axis"] == [0.0, 0.0, 1.0] and h["through"] is True and h["length"] == 12.0 for h in mount)
    assert sorted(tuple(h["position_2d"]) for h in mount) == [(-46.0, 0.0), (46.0, 0.0)]

    groups = {g["id"]: g for g in f["hole_groups"]}
    g_bore = next(g for g in groups.values() if g["diameter"] == 30.0)
    g_mount = next(g for g in groups.values() if g["diameter"] == 10.5)
    assert g_bore["pattern"] == "single" and g_bore["positions"] == []
    assert g_bore["min_edge_center_distance"] is None
    assert g_mount["count"] == 2 and g_mount["pattern"] == "linear"
    assert g_mount["pitch_x"] == 92.0 and g_mount["positions"] == [[-46.0, 0.0], [46.0, 0.0]]
    assert g_mount["min_edge_center_distance"] == 14.0

    # housing boss Ø60 along Y + base plane A at the bottom
    boss = next(c for c in f["cylinders"] if c["kind"] == "boss")
    assert boss["diameter"] == 60.0 and boss["axis"] == [0.0, 1.0, 0.0]
    assert boss["axial_min"] == -22.0 and boss["axial_max"] == 22.0
    datums = {d["label"]: d for d in f["datums"]}
    a_face = _face(f, datums["A"]["target"])
    assert a_face["normal"] == [0.0, 0.0, -1.0] and a_face["centroid"][2] == 0.0
    assert f["plate"]["axis"] == "z" and f["plate"]["thickness"] == 12.0
    assert datums["B"]["normal"] == [0.0, -1.0, 0.0]
    assert datums["C"]["normal"] == [-1.0, 0.0, 0.0]


# --------------------------------------------------------------------------- synthetic parts

def test_large_plate_polar_bolt_circle(large_plate):
    f = extract_brep_features(large_plate)
    assert f["bbox"]["size"] == [200.0, 200.0, 20.0]
    assert f["plate"]["thickness"] == 20.0
    groups = {g["diameter"]: g for g in f["hole_groups"]}
    assert set(groups) == {60.0, 6.8}
    bore = groups[60.0]
    assert bore["count"] == 1 and bore["pattern"] == "single" and bore["positions"] == [[0.0, 0.0]]
    assert bore["min_edge_center_distance"] == 100.0 and bore["min_edge_distance"] == 70.0

    bolt = groups[6.8]
    assert bolt["id"] == "G-HOLE-02"
    assert bolt["count"] == 12 and bolt["through"] is True
    assert bolt["pattern"] == "polar"
    assert bolt["pcd"] == 160.0
    assert bolt["pattern_center"] == [0.0, 0.0]
    assert bolt["angle_step_deg"] == 30.0
    assert len(bolt["positions"]) == 12
    for x, y in bolt["positions"]:
        assert math.hypot(x, y) == pytest.approx(80.0, abs=1e-3)
    # edge distances: 100 +- 80 -> 20 mm centre-to-edge, ligament 20 - 3.4 = 16.6
    assert bolt["min_edge_center_distance"] == 20.0
    assert bolt["min_edge_distance"] == pytest.approx(16.6)
    assert bolt["edge_distances"][0] == [20.0, 180.0, 100.0, 100.0]
    assert all(min(d) >= 20.0 - 1e-6 for d in bolt["edge_distances"])
    assert sum(1 for d in bolt["edge_distances"] if min(d) == 20.0) == 4  # holes on the X/Y axes
    assert f["concentric"]["count"] == 0
    datums = {d["label"]: d for d in f["datums"]}
    assert _face(f, datums["A"]["target"])["normal"] == [0.0, 0.0, -1.0]


def test_small_l_bracket():
    base = Box(40, 30, 4, align=(Align.MIN, Align.CENTER, Align.MIN))
    upright = Pos(0, 0, 4) * Box(4, 30, 20, align=(Align.MIN, Align.CENTER, Align.MIN))
    part = base + upright
    for y in (-8, 8):
        part = part - Pos(30, y, 0) * Cylinder(2.0, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
    f = extract_brep_features(part)
    assert f["bbox"]["size"] == [40.0, 30.0, 24.0]
    assert len(f["holes"]) == 2
    assert all(h["diameter"] == 4.0 and h["through"] is True and h["length"] == 4.0 for h in f["holes"])
    assert sorted(tuple(h["position_2d"]) for h in f["holes"]) == [(30.0, -8.0), (30.0, 8.0)]
    g = f["hole_groups"][0]
    assert g["count"] == 2 and g["diameter"] == 4.0 and g["pattern"] == "linear"
    assert g["pitch_y"] == 16.0
    datums = {d["label"]: d for d in f["datums"]}
    assert _face(f, datums["A"]["target"])["normal"] == [0.0, 0.0, -1.0]
    assert datums["B"]["normal"] == [-1.0, 0.0, 0.0] and datums["B"]["anchor"][0] == 0.0
    assert f["plate"]["thickness"] == 4.0


def test_counterbore_blind_hole_and_concentric_steps():
    part = Box(80, 60, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    # counterbore at (20, 0): Ø14 from z=10..20, Ø8 through z=0..20
    part -= Pos(20, 0, 10) * Cylinder(7, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
    part -= Pos(20, 0, 0) * Cylinder(4, 22, align=(Align.CENTER, Align.CENTER, Align.MIN))
    # blind hole at (-20, 0): Ø6 from z=8..20 (depth 12)
    part -= Pos(-20, 0, 8) * Cylinder(3, 12, align=(Align.CENTER, Align.CENTER, Align.MIN))
    f = extract_brep_features(part)
    assert len(f["holes"]) == 3
    by_d = {h["diameter"]: h for h in f["holes"]}
    assert by_d[14.0]["through"] is False and by_d[14.0]["depth"] == 10.0
    assert by_d[8.0]["through"] is True and by_d[8.0]["depth"] is None
    assert by_d[6.0]["through"] is False and by_d[6.0]["depth"] == 12.0
    assert by_d[6.0]["position_2d"] == [-20.0, 0.0]
    cy = {c["diameter"]: c for c in f["cylinders"]}
    assert cy[14.0]["through"] is False and cy[8.0]["through"] is True
    assert cy[14.0]["axial_min"] == 10.0 and cy[14.0]["axial_max"] == 20.0
    # concentric stack at (20, 0): Ø8 + Ø14, through because the pilot is open
    conc = f["concentric"]
    assert conc["count"] == 1
    step = conc["coaxial_steps"][0]
    assert step["center"] == [20.0, 0.0]
    assert step["diameters"] == [8.0, 14.0]
    assert step["through"] is True
    assert len(step["hole_ids"]) == 2


def test_fillets_chamfers_and_countersink_evidence():
    cyl = Cylinder(20, 40)
    filleted = fillet(cyl.edges().filter_by(GeomType.CIRCLE), 3)
    f = extract_brep_features(filleted)
    assert len(f["toroidal_faces"]) == 2
    assert all(t["major_radius"] == 17.0 and t["minor_radius"] == 3.0 for t in f["toroidal_faces"])
    assert len(f["fillets"]) == 1
    assert f["fillets"][0]["radius"] == 3.0
    assert len(f["fillets"][0]["face_ids"]) == 2
    assert f["fillets"][0]["count"] == 2

    chamfered = chamfer(cyl.edges().filter_by(GeomType.CIRCLE), 2)
    f2 = extract_brep_features(chamfered)
    assert len(f2["conical_faces"]) == 2
    assert all(c["kind_hint"] == "chamfer" and c["r_min"] == 18.0 and c["r_max"] == 20.0 for c in f2["conical_faces"])
    assert all(c["semi_angle_deg"] == pytest.approx(-45.0, abs=0.01) for c in f2["conical_faces"])
    assert [c["size_estimate"] for c in f2["chamfers"]] == [2.0, 2.0]
    assert all(c["chamfer_like"] is True and c["kind"] == "chamfer" for c in f2["chamfers"])
    assert len(f2["cylinders"]) == 1 and f2["cylinders"][0]["kind"] == "boss"

    # countersunk through hole: Ø10 bore in 60x60x20 plate, top edge chamfered 1.5
    with BuildPart() as bp:
        with BuildSketch():
            Rectangle(60, 60)
            Circle(5, mode=Mode.SUBTRACT)
        extrude(amount=20)
    top_edges = bp.part.edges().filter_by(GeomType.CIRCLE).group_by(Axis.Z)[-1]
    countersunk = chamfer(top_edges, 1.5)
    f3 = extract_brep_features(countersunk)
    assert len(f3["conical_faces"]) == 1
    cone = f3["conical_faces"][0]
    assert cone["kind_hint"] == "countersink"
    assert cone["r_min"] == 5.0 and cone["r_max"] == 6.5
    assert f3["chamfers"][0]["kind"] == "countersink"
    assert f3["chamfers"][0]["size_estimate"] == pytest.approx(1.5)
    hole = f3["holes"][0]
    assert hole["diameter"] == 10.0 and hole["through"] is True
    assert hole["length"] == 18.5


# --------------------------------------------------------------------------- robustness

def test_json_serializable_and_deterministic(flange, bearing):
    for part, _ in (flange, bearing):
        f1 = extract_brep_features(part)
        f2 = extract_brep_features(part)
        assert f1 == f2
        text = json.dumps(f1, ensure_ascii=False, allow_nan=False)
        assert "-0.0" not in text
        assert "NaN" not in text and "Infinity" not in text
        # plain python containers only
        assert type(f1["bbox"]["size"]) is list and all(type(v) is float for v in f1["bbox"]["size"])


def test_compound_empty_and_none():
    compound = Box(20, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN)) + Pos(0, 0, 20) * Box(10, 10, 10)
    assert compound.__class__.__name__ == "Part"
    f = extract_brep_features(compound)
    assert f["bbox"]["size"] == [20.0, 20.0, 25.0]
    assert f["counts"]["planes"] >= 6

    empty = extract_brep_features(Compound())
    assert empty["counts"] == {"planes": 0, "cylinders": 0, "holes": 0, "bosses": 0,
                               "cones": 0, "tori": 0, "hole_groups": 0}
    assert empty["holes"] == [] and empty["hole_groups"] == []
    assert empty["bbox"]["size"] == [0.0, 0.0, 0.0]
    assert empty["plate"]["thickness"] is None
    assert empty["datum_candidates"] == {"A": None, "B": None, "C": None}
    assert extract_brep_features(None)["counts"]["planes"] == 0


def test_worker_style_top_level_import():
    """In the isolated CAD worker the cad dir is on sys.path and modules import top-level."""
    code = (
        "import sys; sys.path.insert(0, r'%s');"
        "import brep_features, mbd, dfm, qa;"
        "f = brep_features.extract_brep_features(None);"
        "m = mbd.build_mbd(f);"
        "r = dfm.review_dfm(m);"
        "print(len(mbd.validate_mbd(m)) >= 0, r['summary']['info'] >= 2, qa.run_qa_gate(m, qa.empty_manifest())['gate']['publishable'])"
    ) % str(CAD_DIR)
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code], cwd=str(CAD_DIR),
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "True True False" in completed.stdout
