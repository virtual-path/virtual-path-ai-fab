"""Tests for the automatic QA gate (app.cad.qa)."""
from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest

from app.cad import fallbacks
from app.cad.brep_features import extract_brep_features
from app.cad.dfm import review_dfm
from app.cad.mbd import build_mbd
from app.cad.qa import QA_CHECK_IDS, empty_manifest, run_qa_gate
from app.materials import estimate_mass_kg, get_material

SHA = "0123456789abcdef" * 4
TODAY = date.today().isoformat()


# --------------------------------------------------------------------------- builders

def _build_script(script: str):
    namespace: dict = {}
    exec(script, namespace)  # noqa: S102 - trusted cached scripts
    return namespace["part"], namespace["PARAMS"]


def _make_mbd(script: str, material_id: str | None = "45", **overrides) -> dict:
    part, params = _build_script(script)
    feats = extract_brep_features(part)
    material = get_material(material_id) if material_id else None
    metrics = {"volume_mm3": round(part.volume, 3), "bbox_mm": feats["bbox"]["size"]}
    if material:
        metrics["mass_kg"] = estimate_mass_kg(part.volume, material["density_g_cm3"])
    kwargs = {
        "params": params, "material": material, "metrics": metrics,
        "part_name": params.get("shape", "part"), "geometry_sha256": SHA,
        "step_bytes": 48213, "task_id": "tsk_qa_test",
    }
    kwargs.update(overrides)
    return build_mbd(feats, **kwargs)


def valid_manifest(mbd: dict, *, scale: float = 0.5, scale_label: str = "1:2") -> dict:
    """A complete, internally consistent drawing manifest generated from the MBD model."""
    trace, pmi = mbd["traceability"], mbd["pmi"]
    material_name = mbd["material"]["name"] if mbd.get("material") else "45钢"
    sheet = {
        "width": 297.0, "height": 210.0, "unit": "mm", "scale": scale, "scale_label": scale_label,
        "projection": "first_angle", "frame": [10.0, 10.0, 287.0, 200.0], "title_block": [159.0, 10.0, 287.0, 54.0],
    }
    views = [
        {"id": "main", "label": "主视图", "cell": [13.0, 106.0, 156.0, 197.0], "geometry_count": 42,
         "bbox_on_sheet": [30.0, 120.0, 150.0, 190.0], "hidden_count": 3},
        {"id": "left", "label": "左视图", "cell": [13.0, 12.0, 156.0, 100.0], "geometry_count": 18,
         "bbox_on_sheet": [40.0, 25.0, 140.0, 90.0], "hidden_count": 2},
        {"id": "iso", "label": "轴测图", "cell": [161.0, 106.0, 285.0, 190.0], "geometry_count": 60,
         "bbox_on_sheet": [175.0, 120.0, 270.0, 180.0], "hidden_count": 0},
    ]
    dims = []
    for i, d in enumerate(pmi["dimensions"]):
        entry = {"id": d["id"], "kind": d["kind"], "targets": list(d["targets"]), "text": d["text"], "view": "main"}
        for key in ("axis", "value", "value_type", "group_id"):
            if key in d:
                entry[key] = d[key]
        entry["anchor_sheet"] = [20.0 + 4.0 * (i % 20), 150.0]
        dims.append(entry)
    roughness = [
        {"id": r["id"], "value": r["value"], "target": r["target"],
         "anchor_sheet": [40.0 + 6.0 * i, 170.0], "view": "main"}
        for i, r in enumerate(pmi["roughness"])
    ]
    gdt = [
        {"id": t["id"], "characteristic": t["characteristic"], "tolerance": t["tolerance"],
         "datums": list(t["datums"]), "targets": list(t["targets"]),
         "anchor_sheet": [60.0 + 6.0 * i, 130.0], "view": "main", "datums_valid": True}
        for i, t in enumerate(pmi["gdt"])
    ]
    datums = [
        {"label": d["label"], "target": d["target"], "anchor_sheet": [80.0, 180.0 - 6.0 * i], "view": "main"}
        for i, d in enumerate(pmi["datums"])
    ]
    title_block = {
        "part_name": trace["part_name"], "drawing_number": trace["drawing_number"],
        "revision": trace["revision"], "material": material_name, "scale": scale_label,
        "quantity": 1, "mass_kg": trace["mass_kg"], "date": trace["generated_at"],
        "projection": "first_angle", "unit": "mm", "design": "AI",
    }
    return {
        "sheet": sheet,
        "views": views,
        "annotations": {
            "dimensions": dims, "roughness": roughness, "gdt": gdt, "datums": datums,
            "tech_requirements": list(pmi["notes"]), "title_block": title_block,
            "general_notes": dict(pmi["general_notes"]),
        },
    }


def valid_artifacts() -> dict:
    return {"svg_bytes": 4096, "dxf_bytes": 8192, "pdf_bytes": 16384, "dxf_audit_errors": 0, "dxf_audit_fixes": 1}


def _check(qa: dict, check_id: str) -> dict:
    return next(c for c in qa["checks"] if c["id"] == check_id)


def _assert_blocked(qa: dict, check_id: str, fragment: str | None = None) -> None:
    chk = _check(qa, check_id)
    assert chk["status"] == "fail", f"{check_id} should fail: {chk}"
    assert qa["status"] == "failed"
    assert qa["gate"]["publishable"] is False
    assert qa["gate"]["blocked_reasons"], "blocked_reasons must not be empty"
    assert any(check_id in e for e in qa["errors"])
    assert qa["errors"] == qa["gate"]["blocked_reasons"]
    if fragment is not None:
        assert fragment in chk["detail"], f"{fragment!r} not in {chk['detail']!r}"


def _dims(man: dict, kind: str) -> list[dict]:
    return [d for d in man["annotations"]["dimensions"] if d.get("kind") == kind]


# --------------------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def flange_mbd():
    return _make_mbd(fallbacks.FLANGE_SCRIPT)


@pytest.fixture(scope="module")
def shaft_mbd():
    return _make_mbd(fallbacks.STEPPED_SHAFT_SCRIPT)


@pytest.fixture(scope="module")
def bushing_mbd():
    return _make_mbd(fallbacks.BUSHING_SCRIPT)


@pytest.fixture()
def flange_manifest(flange_mbd):
    return valid_manifest(flange_mbd)


# --------------------------------------------------------------------------- happy paths

def test_valid_flange_passes_all_checks(flange_mbd, flange_manifest):
    qa = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts())
    assert qa["status"] == "passed"
    assert qa["gate"] == {"publishable": True, "blocked_reasons": []}
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert [c["id"] for c in qa["checks"]] == list(QA_CHECK_IDS)
    assert len(QA_CHECK_IDS) == len(set(QA_CHECK_IDS)) == 14
    assert all(c["status"] == "pass" for c in qa["checks"])
    assert qa["errors"] == [] and qa["warnings"] == []
    assert qa["generated_at"] == TODAY
    assert qa["dfm"]["summary"]["error"] == 0
    assert isinstance(qa["dfm"]["items"], list) and qa["dfm"]["items"]
    json.dumps(qa, ensure_ascii=False, allow_nan=False)


def test_valid_shaft_passes_and_skips_thickness(shaft_mbd):
    man = valid_manifest(shaft_mbd)
    assert shaft_mbd["traceability"]["family"] == "rotational"
    assert not _dims(man, "thickness")
    qa = run_qa_gate(shaft_mbd, man, artifacts=valid_artifacts(), dfm=review_dfm(shaft_mbd))
    assert qa["status"] == "passed"
    assert qa["gate"]["publishable"] is True
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert "跳过" in _check(qa, "THICKNESS-DIM")["detail"]
    assert _check(qa, "ROUGHNESS-BOUND")["status"] == "pass"
    assert _check(qa, "GDT-BOUND")["status"] == "pass"


def test_bushing_is_publishable_with_dfm_warning(bushing_mbd):
    man = valid_manifest(bushing_mbd)
    qa = run_qa_gate(bushing_mbd, man, artifacts=valid_artifacts())
    assert qa["gate"]["publishable"] is True
    assert qa["summary"]["fail"] == 0
    assert qa["status"] == "warnings"  # DFM warn (bushing bore edge rule) does not block
    assert qa["dfm"]["summary"]["warn"] == 1
    assert any(w.startswith("DFM HOLE_EDGE_DISTANCE") for w in qa["warnings"])
    chk = _check(qa, "DFM-SEVERITY")
    assert chk["status"] == "pass" and "warn 1" in chk["detail"]


def test_artifacts_none_and_empty_manifest_are_tolerated(flange_mbd, flange_manifest):
    qa = run_qa_gate(flange_mbd, flange_manifest, artifacts=None)
    assert qa["status"] == "passed" and qa["gate"]["publishable"] is True
    assert "跳过" in _check(qa, "ARTIFACTS")["detail"]

    for broken in ({}, None, empty_manifest()):
        res = run_qa_gate(flange_mbd, broken, artifacts=valid_artifacts())
        assert res["status"] == "failed" and res["gate"]["publishable"] is False
        assert _check(res, "VIEWS-PRESENT")["status"] == "fail"
        assert _check(res, "OVERALL-DIMS")["status"] == "fail"
        assert _check(res, "TITLE-BLOCK")["status"] == "fail"
    # garbage inputs never raise
    qa_garbage = run_qa_gate(None, None)
    assert qa_garbage["gate"]["publishable"] is False
    qa_garbage2 = run_qa_gate({"pmi": "oops"}, {"sheet": [], "views": "x", "annotations": 1})
    assert qa_garbage2["gate"]["publishable"] is False


def test_qa_tolerates_malformed_field_types(flange_mbd, flange_manifest):
    # malformed containers in MBD and manifest must fail checks, never raise
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["dimensions"] = 5
    m["pmi"]["datums"] = "A"
    m["features"] = {"oops": 1}
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = {"id": "D-01"}
    man["annotations"]["roughness"] = "Ra1.6"
    man["annotations"]["gdt"] = 7
    man["annotations"]["datums"] = None
    man["annotations"]["tech_requirements"] = "技术要求"
    man["annotations"]["title_block"] = ["not", "a", "dict"]
    man["views"] = "main"
    qa = run_qa_gate(m, man, artifacts=valid_artifacts())
    assert qa["status"] == "failed" and qa["gate"]["publishable"] is False
    for check_id in ("MBD-STRUCTURE", "VIEWS-PRESENT", "OVERALL-DIMS", "ROUGHNESS-BOUND",
                     "GDT-BOUND", "DATUMS-VALID", "TECH-REQUIREMENTS", "TITLE-BLOCK"):
        assert _check(qa, check_id)["status"] == "fail", check_id


def test_overall_dim_can_carry_value_only_in_text(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    for d in _dims(man, "overall"):
        d.pop("value", None)
    qa = run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())
    assert _check(qa, "OVERALL-DIMS")["status"] == "pass", _check(qa, "OVERALL-DIMS")
    # text with a wrong number still fails
    man["annotations"]["dimensions"][0]["text"] = "125"
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "125")


def test_alternative_manifest_bindings_pass(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    # hole callout bound through the hole id only (no group id in targets)
    corner = next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-02")
    corner["targets"] = ["H-02"]
    # overall dims without axis field still match by value
    for d in _dims(man, "overall"):
        d.pop("axis", None)
    # first-angle written in Chinese & 1:1 / 1:1 scale
    man["annotations"]["title_block"]["projection"] = "第一角画法"
    man["annotations"]["title_block"]["quantity"] = 2
    qa = run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())
    assert qa["status"] == "passed", [c for c in qa["checks"] if c["status"] != "pass"]

    man2 = copy.deepcopy(flange_manifest)
    man2["sheet"]["scale"] = 1.0
    man2["sheet"]["scale_label"] = "1:1"
    man2["annotations"]["title_block"]["scale"] = "1:1"
    man2["annotations"]["title_block"]["projection"] = "第一角"
    qa2 = run_qa_gate(flange_mbd, man2, artifacts=None)
    assert qa2["status"] == "passed"


# --------------------------------------------------------------------------- MBD-STRUCTURE

def test_mbd_structure_check_blocks_broken_mbd(flange_mbd, flange_manifest):
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["notes"] = []
    _assert_blocked(run_qa_gate(m, flange_manifest), "MBD-STRUCTURE", "notes")

    m = copy.deepcopy(flange_mbd)
    m["features"].append(copy.deepcopy(m["features"][0]))
    _assert_blocked(run_qa_gate(m, flange_manifest), "MBD-STRUCTURE", "重复")

    m = copy.deepcopy(flange_mbd)
    m["pmi"]["gdt"][1]["datums"] = ["Z"]
    _assert_blocked(run_qa_gate(m, flange_manifest), "MBD-STRUCTURE", "Z")

    m = copy.deepcopy(flange_mbd)
    m["pmi"]["dimensions"][0]["targets"] = ["F-NOPE"]
    _assert_blocked(run_qa_gate(m, flange_manifest), "MBD-STRUCTURE", "F-NOPE")

    m = copy.deepcopy(flange_mbd)
    m["pmi"]["gdt"][0]["datums"] = ["A"]  # flatness with datum
    _assert_blocked(run_qa_gate(m, flange_manifest), "MBD-STRUCTURE", "flatness")


# --------------------------------------------------------------------------- OVERALL-DIMS / THICKNESS-DIM

def test_overall_dims_gate(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = [d for d in man["annotations"]["dimensions"]
                                        if not (d["kind"] == "overall" and d.get("axis") == "x")]
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "X")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "overall")[0]["value"] = 125.0
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "125")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "overall")[2]["value"] = 20.0  # z should be 12
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "20")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "overall")[1]["targets"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "targets")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "overall")[1]["targets"] = ["F-NOPE"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS", "F-NOPE")

    # within +-0.05 mm tolerance passes; 0.06 fails
    man = copy.deepcopy(flange_manifest)
    _dims(man, "overall")[0]["value"] = 120.04
    assert run_qa_gate(flange_mbd, man)["gate"]["publishable"] is True
    _dims(man, "overall")[0]["value"] = 120.06
    _assert_blocked(run_qa_gate(flange_mbd, man), "OVERALL-DIMS")


def test_thickness_dim_gate(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = [d for d in man["annotations"]["dimensions"] if d["kind"] != "thickness"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "THICKNESS-DIM", "12")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "thickness")[0]["value"] = 13.0
    _assert_blocked(run_qa_gate(flange_mbd, man), "THICKNESS-DIM", "13")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "thickness")[0]["targets"] = ["F-NOPE"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "THICKNESS-DIM", "F-NOPE")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "thickness")[0]["targets"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "THICKNESS-DIM", "targets")

    man = copy.deepcopy(flange_manifest)
    _dims(man, "thickness")[0]["value"] = 12.04
    assert run_qa_gate(flange_mbd, man)["gate"]["publishable"] is True


# --------------------------------------------------------------------------- HOLE-CALLOUTS

def test_hole_callouts_gate(flange_mbd, flange_manifest):
    # missing callout for G-HOLE-02
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = [d for d in man["annotations"]["dimensions"]
                                        if not (d["kind"] == "hole_group" and d.get("group_id") == "G-HOLE-02")]
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "G-HOLE-02")

    # missing callout for the bore group
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = [d for d in man["annotations"]["dimensions"]
                                        if not (d["kind"] == "hole_group" and d.get("group_id") == "G-HOLE-01")]
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "G-HOLE-01")

    # callout text with wrong count
    man = copy.deepcopy(flange_manifest)
    next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-02")["text"] = "5×Ø8.4 通孔"
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "数量")

    # callout text with wrong diameter (and value)
    man = copy.deepcopy(flange_manifest)
    d = next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-02")
    d["text"] = "4×Ø9 通孔"
    d["value"] = 9.0
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "Ø8.4")

    # callout not bound to the group or its holes
    man = copy.deepcopy(flange_manifest)
    d = next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-02")
    d["targets"] = ["F-PLANE-01"]
    d.pop("group_id", None)
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "G-HOLE-02")

    # missing locating dims for a group
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["dimensions"] = [
        d for d in man["annotations"]["dimensions"]
        if not (d["kind"] == "hole_position" and d.get("group_id") == "G-HOLE-02")
    ]
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "定位")

    # locating dim exists but is not bound to the group
    man = copy.deepcopy(flange_manifest)
    for d in man["annotations"]["dimensions"]:
        if d["kind"] == "hole_position" and d.get("group_id") == "G-HOLE-02":
            d["targets"] = ["F-PLANE-01"]
            d.pop("group_id", None)
    _assert_blocked(run_qa_gate(flange_mbd, man), "HOLE-CALLOUTS", "G-HOLE-02")

    # dropping one of several locating dims still passes
    man = copy.deepcopy(flange_manifest)
    first = next(d for d in man["annotations"]["dimensions"]
                 if d["kind"] == "hole_position" and d.get("group_id") == "G-HOLE-02")
    man["annotations"]["dimensions"].remove(first)
    assert run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())["status"] == "passed"


def test_hole_callout_can_be_bound_via_hole_ids_only(flange_mbd, flange_manifest):
    # bind the corner callout via hole ids only (no group id in targets)
    man = copy.deepcopy(flange_manifest)
    corner = next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-02")
    corner["targets"] = ["H-02", "H-03", "H-04", "H-05"]
    qa = run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())
    assert _check(qa, "HOLE-CALLOUTS")["status"] == "pass", _check(qa, "HOLE-CALLOUTS")


def test_hole_callout_bound_via_group_id_without_targets(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    bore = next(d for d in _dims(man, "hole_group") if d.get("group_id") == "G-HOLE-01")
    bore["targets"] = []
    qa = run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())
    assert _check(qa, "HOLE-CALLOUTS")["status"] == "pass", _check(qa, "HOLE-CALLOUTS")


# --------------------------------------------------------------------------- ROUGHNESS-BOUND

def test_roughness_gate(flange_mbd, flange_manifest):
    # no roughness at all
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND", "roughness")

    # unknown target
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"][0]["target"] = "F-NOPE-99"
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND", "F-NOPE-99")

    # anchor off-sheet
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"][1]["anchor_sheet"] = [500.0, 150.0]
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND", "anchor_sheet")

    # missing anchor
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"][0].pop("anchor_sheet")
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND")

    # bad value
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"][0]["value"] = "smooth"
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND", "smooth")

    # anchor tolerance: frame +-1 mm passes, 1.5 mm outside fails
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["roughness"][0]["anchor_sheet"] = [288.0, 9.0]
    assert run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())["status"] == "passed"
    man["annotations"]["roughness"][0]["anchor_sheet"] = [288.6, 9.0]
    _assert_blocked(run_qa_gate(flange_mbd, man), "ROUGHNESS-BOUND")

    # MBD general roughness note missing
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["general_notes"]["roughness"] = ""
    _assert_blocked(run_qa_gate(m, flange_manifest), "ROUGHNESS-BOUND", "general_notes")


# --------------------------------------------------------------------------- GDT-BOUND

def test_gdt_gate(flange_mbd, flange_manifest):
    # no gdt at all
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "gdt")

    # unknown target
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][0]["targets"] = ["F-NOPE-7"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "F-NOPE-7")

    # empty targets
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][0]["targets"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "targets")

    # datum label not present in manifest datums / MBD datums
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][1]["datums"] = ["A", "Z"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "Z")

    # flatness with datums
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][0]["datums"] = ["A"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "平面度")

    # position without datums
    man = copy.deepcopy(flange_manifest)
    pos = next(g for g in man["annotations"]["gdt"] if g["characteristic"] == "position")
    pos["datums"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "position")

    # invalid tolerance
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][0]["tolerance"] = "abc"
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "tolerance")

    # missing characteristic
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][0]["characteristic"] = ""
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "characteristic")

    # anchor off-sheet (y > 200 + 1)
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][2]["anchor_sheet"] = [90.0, 205.0]
    _assert_blocked(run_qa_gate(flange_mbd, man), "GDT-BOUND", "anchor_sheet")

    # anchor at frame edge + 1 mm still passes
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["gdt"][2]["anchor_sheet"] = [9.0, 201.0]
    assert run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())["status"] == "passed"

    # removing manifest datum C breaks the position tolerance reference and the datum check
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"] = [d for d in man["annotations"]["datums"] if d["label"] != "C"]
    qa = run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())
    _assert_blocked(qa, "GDT-BOUND", "C")
    _assert_blocked(qa, "DATUMS-VALID", "C")

    # common datum "A-B" tokens are both resolved for rotational parts
    smbd = _make_mbd(fallbacks.STEPPED_SHAFT_SCRIPT)
    sman = valid_manifest(smbd)
    qa_shaft = run_qa_gate(smbd, sman, artifacts=valid_artifacts())
    assert _check(qa_shaft, "GDT-BOUND")["status"] == "pass"


# --------------------------------------------------------------------------- DATUMS-VALID

def test_datums_gate(flange_mbd, flange_manifest):
    # manifest datum A missing
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"] = [d for d in man["annotations"]["datums"] if d["label"] != "A"]
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID", "A")

    # manifest datum target mismatch
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"][0]["target"] = "F-PLANE-02"
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID", "不一致")

    # manifest datum unknown target
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"][1]["target"] = "F-NOPE"
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID", "F-NOPE")

    # duplicate label in manifest
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"][2]["label"] = "A"
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID", "重复")

    # anchor off-sheet
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"][0]["anchor_sheet"] = [-5.0, 150.0]
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID", "anchor_sheet")

    # no manifest datums
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["datums"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "DATUMS-VALID")

    # MBD datum with unknown target
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["datums"][0]["target"] = "F-NOPE"
    _assert_blocked(run_qa_gate(m, flange_manifest), "DATUMS-VALID", "F-NOPE")

    # MBD plane datum without normal
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["datums"][0]["normal"] = [0.0, 0.0, 0.0]
    _assert_blocked(run_qa_gate(m, flange_manifest), "DATUMS-VALID", "法向")

    # MBD datums without A
    m = copy.deepcopy(flange_mbd)
    m["pmi"]["datums"] = [d for d in m["pmi"]["datums"] if d["label"] != "A"]
    _assert_blocked(run_qa_gate(m, flange_manifest), "DATUMS-VALID", "A")


# --------------------------------------------------------------------------- TECH-REQUIREMENTS

def test_tech_requirements_gate(flange_mbd, flange_manifest):
    assert len(flange_manifest["annotations"]["tech_requirements"]) == 6

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = man["annotations"]["tech_requirements"][:-1]  # 5 vs 6
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "不一致")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = man["annotations"]["tech_requirements"][:3]  # < 4 lines
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "至少 4 条")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = [line.replace("45钢", "XX") for line in man["annotations"]["tech_requirements"]]
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "45钢")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = [line.replace("GB/T 1804", "GB/T X") for line in man["annotations"]["tech_requirements"]]
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "GB/T 1804")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = [line.replace("GB/T 1184", "GB/T Y") for line in man["annotations"]["tech_requirements"]]
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "GB/T 1184")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = [
        line.replace("表面不得有划伤", "外观良好").replace("去毛刺", "清理")
        for line in man["annotations"]["tech_requirements"]
    ]
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS", "去毛刺")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["tech_requirements"] = []
    _assert_blocked(run_qa_gate(flange_mbd, man), "TECH-REQUIREMENTS")


# --------------------------------------------------------------------------- TITLE-BLOCK

def test_title_block_date_gate(flange_mbd, flange_manifest):
    future = (date.today() + timedelta(days=30)).isoformat()
    for bad_date, fragment in (
        (future, "晚于今天"),
        ("2099-01-01", "晚于今天"),
        ("0000-00-00", None),
        ("2020-01-01", "generated_at"),
        ("2026/12/29", "格式"),
        ("2026-02-30", "真实"),
        ("", "日期"),
    ):
        man = copy.deepcopy(flange_manifest)
        man["annotations"]["title_block"]["date"] = bad_date
        _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", fragment)

    # today-1 is a real past date but must equal MBD generated_at
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["title_block"]["date"] = (date.today() - timedelta(days=1)).isoformat()
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "generated_at")

    # explicit `today` earlier than the document date -> future violation
    qa = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts(), today="2020-01-01")
    _assert_blocked(qa, "TITLE-BLOCK", "晚于今天")
    assert qa["generated_at"] == "2020-01-01"
    # explicit `today` equal to document date -> passes
    qa_ok = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts(), today=TODAY)
    assert qa_ok["status"] == "passed"


def test_title_block_scale_gate(flange_mbd, flange_manifest):
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["title_block"]["scale"] = "2:1"  # sheet.scale is 0.5 -> 1:2
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "比例")

    man = copy.deepcopy(flange_manifest)
    man["annotations"]["title_block"]["scale"] = "abc"
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "比例")

    man = copy.deepcopy(flange_manifest)
    man["sheet"]["scale"] = 1.0  # sheet and title block disagree
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "sheet.scale")

    man = copy.deepcopy(flange_manifest)
    man["sheet"]["scale_label"] = "1:1"  # label disagrees with title block 1:2
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "scale_label")

    # inch scale "1:1" vs numeric 1.0 passes
    man = copy.deepcopy(flange_manifest)
    man["sheet"].update(scale=1.0, scale_label="1:1")
    man["annotations"]["title_block"]["scale"] = "1:1"
    assert run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())["status"] == "passed"


def test_title_block_fields_gate(flange_mbd, flange_manifest):
    mutations = [
        ("drawing_number", "VP-WRONG-0000", "图号"),
        ("drawing_number", "", "图号"),
        ("revision", "B", "版本"),
        ("revision", "", "版本"),
        ("material", "6061-T6 铝合金", "材料"),
        ("material", "", "材料"),
        ("quantity", 0, "quantity"),
        ("quantity", 1.5, "quantity"),
        ("quantity", None, "quantity"),
        ("mass_kg", None, "重量"),
        ("mass_kg", 9.99, "重量"),
        ("projection", "third_angle", "投影"),
        ("projection", "", "投影"),
        ("unit", "inch", "单位"),
        ("unit", None, "单位"),
    ]
    for key, value, fragment in mutations:
        man = copy.deepcopy(flange_manifest)
        man["annotations"]["title_block"][key] = value
        _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", fragment)

    # weight within 2 % passes, beyond fails
    expected = flange_mbd["traceability"]["mass_kg"]
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["title_block"]["mass_kg"] = round(expected * 1.01, 4)
    assert run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())["status"] == "passed"
    man["annotations"]["title_block"]["mass_kg"] = round(expected * 1.05, 4)
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK", "2%")

    # empty title block
    man = copy.deepcopy(flange_manifest)
    man["annotations"]["title_block"] = {}
    _assert_blocked(run_qa_gate(flange_mbd, man), "TITLE-BLOCK")


# --------------------------------------------------------------------------- ARTIFACTS

def test_artifacts_gate(flange_mbd, flange_manifest):
    def with_artifacts(**changes):
        art = valid_artifacts()
        for key, value in changes.items():
            if value is _DELETE:
                art.pop(key, None)
            else:
                art[key] = value
        return run_qa_gate(flange_mbd, flange_manifest, artifacts=art)

    assert _check(with_artifacts(), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(dxf_audit_errors=3), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(dxf_audit_errors=0), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(dxf_audit_errors=None), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(dxf_audit_errors=_DELETE), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(dxf_audit_fixes=50), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(svg_bytes=0), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(svg_bytes=_DELETE), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(dxf_bytes=0), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(dxf_bytes=None), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(pdf_bytes=0), "ARTIFACTS")["status"] == "fail"
    assert _check(with_artifacts(pdf_bytes=None), "ARTIFACTS")["status"] == "pass"
    assert _check(with_artifacts(pdf_bytes=_DELETE), "ARTIFACTS")["status"] == "pass"

    qa = with_artifacts(svg_bytes=0, dxf_audit_errors=2, pdf_bytes=0)
    _assert_blocked(qa, "ARTIFACTS", "SVG")
    assert "DXF 审计" in _check(qa, "ARTIFACTS")["detail"] and "PDF" in _check(qa, "ARTIFACTS")["detail"]


_DELETE = object()


# --------------------------------------------------------------------------- DFM-SEVERITY

def test_dfm_severity_gate(flange_mbd, flange_manifest):
    error_dfm = {"items": [
        {"rule_id": "HOLE_EDGE_DISTANCE", "severity": "error", "title": "破边",
         "message": "孔破边", "suggestion": "增大边距", "targets": ["G-HOLE-02"]},
    ], "summary": {"error": 1, "warn": 0, "info": 0}}
    qa = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts(), dfm=error_dfm)
    _assert_blocked(qa, "DFM-SEVERITY", "DFM 严重问题禁止发布")
    assert qa["dfm"]["summary"]["error"] == 1
    assert "孔破边" in _check(qa, "DFM-SEVERITY")["detail"]

    warn_dfm = {"items": [
        {"rule_id": "TEST_WARN", "severity": "warn", "title": "提示", "message": "轻微问题",
         "suggestion": "留意", "targets": []},
        {"rule_id": "INFO", "severity": "info", "title": "信息", "message": "说明",
         "suggestion": "无", "targets": []},
    ]}
    qa_warn = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts(), dfm=warn_dfm)
    assert _check(qa_warn, "DFM-SEVERITY")["status"] == "pass"
    assert qa_warn["gate"]["publishable"] is True
    assert qa_warn["status"] == "warnings"
    assert qa_warn["summary"]["fail"] == 0
    assert any(w.startswith("DFM TEST_WARN") for w in qa_warn["warnings"])
    assert qa_warn["dfm"]["summary"] == {"error": 0, "warn": 1, "info": 1}

    # dfm=None -> computed from MBD (flange has no errors)
    qa_auto = run_qa_gate(flange_mbd, flange_manifest, artifacts=valid_artifacts())
    assert qa_auto["dfm"]["summary"]["error"] == 0 and qa_auto["status"] == "passed"


# --------------------------------------------------------------------------- MODEL-HASH

def test_model_hash_gate(flange_mbd, flange_manifest):
    # missing hash: only MODEL-HASH fails (null hash is allowed by validate_mbd)
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["geometry_sha256"] = None
    qa = run_qa_gate(m, flange_manifest, artifacts=valid_artifacts())
    _assert_blocked(qa, "MODEL-HASH", "geometry_sha256")
    assert _check(qa, "MBD-STRUCTURE")["status"] == "pass"
    assert qa["summary"]["fail"] == 1

    for bad_hash in ("0" * 64, "f" * 64, "abc123", "z" * 64, "a" * 63, ""):
        m = copy.deepcopy(flange_mbd)
        m["traceability"]["geometry_sha256"] = bad_hash
        qa = run_qa_gate(m, flange_manifest, artifacts=valid_artifacts())
        assert _check(qa, "MODEL-HASH")["status"] == "fail", bad_hash

    m = copy.deepcopy(flange_mbd)
    m["traceability"]["geometry_sha256"] = SHA.upper()
    assert _check(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "MODEL-HASH")["status"] == "pass"

    # step_bytes must be positive when provided
    for bad_bytes in (0, -5, "123"):
        m = copy.deepcopy(flange_mbd)
        m["traceability"]["step_bytes"] = bad_bytes
        assert _check(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "MODEL-HASH")["status"] == "fail"

    # step_bytes null is fine unless artifacts say a STEP file exists
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["step_bytes"] = None
    assert _check(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "MODEL-HASH")["status"] == "pass"

    art = valid_artifacts()
    art["step_bytes"] = 48213
    qa_step = run_qa_gate(m, flange_manifest, artifacts=art)
    _assert_blocked(qa_step, "MODEL-HASH", "step_bytes")
    m["traceability"]["step_bytes"] = 48213
    assert _check(run_qa_gate(m, flange_manifest, artifacts=art), "MODEL-HASH")["status"] == "pass"

    m["traceability"]["step_bytes"] = None
    art2 = valid_artifacts()
    art2["files"] = {"part.step": "/files/x/final/part.step"}
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=art2), "MODEL-HASH", "step_bytes")


# --------------------------------------------------------------------------- WEIGHT-CONSISTENCY

def test_weight_consistency_gate(flange_mbd, flange_manifest):
    mass = flange_mbd["traceability"]["mass_kg"]
    volume = flange_mbd["traceability"]["volume_mm3"]
    density = flange_mbd["material"]["density_g_cm3"]
    assert mass == pytest.approx(volume * density / 1e6, abs=0.002)

    # +5 % mass -> inconsistent (also breaks title block mass)
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["mass_kg"] = round(mass * 1.05, 3)
    qa = run_qa_gate(m, flange_manifest, artifacts=valid_artifacts())
    _assert_blocked(qa, "WEIGHT-CONSISTENCY", "重量不一致")
    assert _check(qa, "TITLE-BLOCK")["status"] == "fail"

    # missing mass / volume / density
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["mass_kg"] = None
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "WEIGHT-CONSISTENCY", "mass_kg")

    m = copy.deepcopy(flange_mbd)
    m["traceability"]["volume_mm3"] = None
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "WEIGHT-CONSISTENCY", "volume_mm3")

    m = copy.deepcopy(flange_mbd)
    m["material"] = None
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "WEIGHT-CONSISTENCY", "density")

    m = copy.deepcopy(flange_mbd)
    m["material"]["density_g_cm3"] = 8.5  # inconsistent with mass computed at 7.85
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "WEIGHT-CONSISTENCY")

    # within tolerance (max(0.002 kg, 1 %)) passes
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["mass_kg"] = round(mass + 0.0015, 4)
    qa_ok = run_qa_gate(m, flange_manifest, artifacts=valid_artifacts())
    assert _check(qa_ok, "WEIGHT-CONSISTENCY")["status"] == "pass"
    assert qa_ok["status"] == "passed"

    # just outside 1 % fails
    m = copy.deepcopy(flange_mbd)
    m["traceability"]["mass_kg"] = round(mass * 1.02, 4)
    _assert_blocked(run_qa_gate(m, flange_manifest, artifacts=valid_artifacts()), "WEIGHT-CONSISTENCY")


# --------------------------------------------------------------------------- VIEWS-PRESENT

def test_views_present_gate(flange_mbd, flange_manifest):
    def run(man):
        return run_qa_gate(flange_mbd, man, artifacts=valid_artifacts())

    # missing iso view
    man = copy.deepcopy(flange_manifest)
    man["views"] = [v for v in man["views"] if v["id"] != "iso"]
    _assert_blocked(run(man), "VIEWS-PRESENT", "轴测")

    # missing orthographic views (main + iso only)
    man = copy.deepcopy(flange_manifest)
    man["views"] = [v for v in man["views"] if v["id"] != "left"]
    _assert_blocked(run(man), "VIEWS-PRESENT", "正投影")

    # missing main view
    man = copy.deepcopy(flange_manifest)
    man["views"] = [v for v in man["views"] if v["id"] != "main"]
    _assert_blocked(run(man), "VIEWS-PRESENT", "主视图")

    # empty views
    man = copy.deepcopy(flange_manifest)
    man["views"] = []
    _assert_blocked(run(man), "VIEWS-PRESENT", "views")

    # view with no geometry
    man = copy.deepcopy(flange_manifest)
    man["views"][0]["geometry_count"] = 0
    _assert_blocked(run(man), "VIEWS-PRESENT", "几何图元")

    # null bbox_on_sheet
    man = copy.deepcopy(flange_manifest)
    man["views"][1]["bbox_on_sheet"] = None
    _assert_blocked(run(man), "VIEWS-PRESENT", "bbox_on_sheet")

    # missing cell
    man = copy.deepcopy(flange_manifest)
    man["views"][2].pop("cell")
    _assert_blocked(run(man), "VIEWS-PRESENT", "cell")

    # clipped by its cell: iso cell x1 = 285, bbox x1 = 288 exceeds by 3 > 1.5
    man = copy.deepcopy(flange_manifest)
    man["views"][2]["bbox_on_sheet"] = [175.0, 120.0, 288.0, 180.0]
    _assert_blocked(run(man), "VIEWS-PRESENT", "超出视图区")

    # within +1.5 mm tolerance still passes
    man = copy.deepcopy(flange_manifest)
    man["views"][2]["bbox_on_sheet"] = [160.0, 105.0, 286.4, 191.4]
    assert _check(run(man), "VIEWS-PRESENT")["status"] == "pass"

    # inside its cell but outside the sheet frame: cell extends past the frame, bbox x0=8 < frame 10
    man = copy.deepcopy(flange_manifest)
    man["views"][2]["cell"] = [5.0, 105.0, 290.0, 205.0]
    man["views"][2]["bbox_on_sheet"] = [8.0, 106.0, 20.0, 190.0]
    _assert_blocked(run(man), "VIEWS-PRESENT", "图框")

    # degenerate bbox
    man = copy.deepcopy(flange_manifest)
    man["views"][0]["bbox_on_sheet"] = [50.0, 50.0, 50.0, 50.0]
    _assert_blocked(run(man), "VIEWS-PRESENT", "退化")

    # missing sheet frame
    man = copy.deepcopy(flange_manifest)
    man["sheet"].pop("frame")
    _assert_blocked(run(man), "VIEWS-PRESENT", "frame")


# --------------------------------------------------------------------------- status / summary semantics

def test_summary_status_and_blocked_reasons():
    mbd = _make_mbd(fallbacks.FLANGE_SCRIPT)
    man = valid_manifest(mbd)

    qa_ok = run_qa_gate(mbd, man, artifacts=valid_artifacts())
    assert qa_ok["status"] == "passed" and qa_ok["gate"]["publishable"] is True
    assert qa_ok["gate"]["blocked_reasons"] == [] and qa_ok["errors"] == []

    # several failures accumulate
    bad = copy.deepcopy(man)
    bad["annotations"]["title_block"]["unit"] = "inch"
    bad["annotations"]["gdt"] = []
    bad["annotations"]["roughness"] = []
    qa_bad = run_qa_gate(mbd, bad, artifacts=valid_artifacts())
    assert qa_bad["status"] == "failed" and qa_bad["gate"]["publishable"] is False
    failed_ids = {c["id"] for c in qa_bad["checks"] if c["status"] == "fail"}
    assert {"TITLE-BLOCK", "GDT-BOUND", "ROUGHNESS-BOUND"} <= failed_ids
    assert qa_bad["summary"]["fail"] == len(failed_ids)
    assert qa_bad["summary"]["pass"] + qa_bad["summary"]["warn"] + qa_bad["summary"]["fail"] == 14
    assert len(qa_bad["gate"]["blocked_reasons"]) == len(failed_ids) == len(qa_bad["errors"])
    for reason, check_id in zip(qa_bad["gate"]["blocked_reasons"], [c["id"] for c in qa_bad["checks"] if c["status"] == "fail"]):
        assert reason.startswith(check_id + ":")
    json.dumps(qa_bad, ensure_ascii=False, allow_nan=False)


def test_qa_works_for_every_fallback_part():
    for case in fallbacks.FALLBACKS:
        mbd = _make_mbd(case.script)
        man = valid_manifest(mbd)
        qa = run_qa_gate(mbd, man, artifacts=valid_artifacts())
        assert qa["summary"]["fail"] == 0, (case.id, [c for c in qa["checks"] if c["status"] != "pass"])
        assert qa["gate"]["publishable"] is True, case.id
        assert qa["status"] in ("passed", "warnings"), case.id
        if qa["status"] == "warnings":
            assert qa["dfm"]["summary"]["warn"] > 0 and qa["summary"]["warn"] == 0, case.id
