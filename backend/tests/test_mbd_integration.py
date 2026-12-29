"""Phase 2a integration tests: MBD -> drawing + manifest -> PDF -> QA gate in the CAD worker.

The worker is exercised through real ``python -I worker.py`` subprocesses (the
same way the runner invokes it) so the audit hook, trusted imports, output
files and ``result.json`` payload are all verified end to end.  Wrapper scripts
inject a single fault (tampered manifest / failing PDF writer) to prove the QA
gate blocks publishing and that CAD still succeeds.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import ezdxf
import pytest

from app.cad import fallbacks
from app.cad.brep_features import extract_brep_features
from app.cad.drawing import export_engineering_drawing
from app.cad.mbd import build_mbd, validate_mbd
from app.cad.qa import QA_CHECK_IDS, run_qa_gate
from app.materials import estimate_mass_kg, get_material, resolve_material

CAD_DIR = Path(__file__).resolve().parents[1] / "app" / "cad"
WORKER_PATH = CAD_DIR / "worker.py"
DRAWING_FILES = ("drawing.dxf", "drawing.svg", "drawing.pdf")


# --------------------------------------------------------------------------- worker driver

def _child_env(out_dir: Path) -> dict[str, str]:
    """Minimal worker environment, mirroring app.cad.runner._child_env (HOME inside out_dir)."""
    home = out_dir / "home"
    (home / "AppData" / "Roaming").mkdir(parents=True, exist_ok=True)
    (home / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TEMP": str(out_dir),
        "TMP": str(out_dir),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
    }
    for name in ("SYSTEMROOT", "WINDIR", "COMSPEC", "HOMEDRIVE", "HOMEPATH"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    if os.name == "nt":
        drive, tail = os.path.splitdrive(str(home))
        env["HOMEDRIVE"], env["HOMEPATH"] = drive, tail
    return env


def _run_worker(
    tmp_path: Path,
    script: str,
    *,
    tag: str,
    task_id: str | None = None,
    material: str | dict | None = "45",
    wrapper: str | None = None,
    run_dir: str = "run",
) -> tuple[dict, Path]:
    """Run worker.py (or a fault-injection wrapper) on `script`; return (payload, out_dir)."""
    task = task_id or f"tsk_int_{tag}"
    out_dir = tmp_path / run_dir / "files" / task / "a1"
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = tmp_path / run_dir / f"{tag}_script.py"
    script_path.write_text(script, encoding="utf-8")
    if material is not None:
        if isinstance(material, dict):
            spec = material
        else:
            spec = resolve_material(material, "")
        (out_dir / "material.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    result_path = out_dir / "result.json"
    if wrapper is None:
        cmd = [sys.executable, "-I", str(WORKER_PATH), str(script_path), str(out_dir), str(result_path)]
    else:
        wrapper_path = tmp_path / run_dir / f"{tag}_wrapper.py"
        wrapper_path.write_text(wrapper, encoding="utf-8")
        cmd = [sys.executable, "-I", str(wrapper_path), str(script_path), str(out_dir), str(result_path)]
    completed = subprocess.run(
        cmd, cwd=str(out_dir), env=_child_env(out_dir), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=240,
    )
    assert completed.returncode == 0, f"worker exited {completed.returncode}: {completed.stderr[-800:]}"
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    return payload, out_dir


def _dxf_texts(path: Path) -> tuple[object, list[str], str]:
    doc = ezdxf.readfile(path)
    texts = [e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT"]
    return doc, texts, "\n".join(texts)


def _check(qa: dict, check_id: str) -> dict:
    return next(c for c in qa["checks"] if c["id"] == check_id)


def _assert_publishable(payload: dict, out_dir: Path) -> dict:
    assert payload["ok"] is True, payload.get("error")
    assert "drawing_error" not in payload, payload.get("drawing_error")
    for name in ("mbd.json", "drawing_qa.json", "part.step", "part.stl", *DRAWING_FILES):
        assert (out_dir / name).is_file(), f"{name} missing"
        assert (out_dir / name).stat().st_size > 0, f"{name} empty"
    qa = payload["drawing_qa"]
    assert qa == json.loads((out_dir / "drawing_qa.json").read_text(encoding="utf-8"))
    assert qa["gate"]["publishable"] is True
    assert qa["status"] in ("passed", "warnings")
    assert qa["errors"] == [] and qa["gate"]["blocked_reasons"] == []
    assert qa["summary"]["fail"] == 0
    assert [c["id"] for c in qa["checks"]] == list(QA_CHECK_IDS)
    assert all(c["status"] == "pass" for c in qa["checks"])
    assert payload["mbd_json"] == "mbd.json" and payload["drawing_qa_json"] == "drawing_qa.json"
    drawing = payload["drawing"]
    assert "manifest" not in drawing  # manifest stays out of the worker payload
    assert "manifest" not in json.dumps(payload)
    assert drawing["dxf"] == "drawing.dxf" and drawing["svg"] == "drawing.svg"
    assert drawing["pdf"] == "drawing.pdf"
    assert drawing["pdf_bytes"] == (out_dir / "drawing.pdf").stat().st_size > 5000
    assert (out_dir / "drawing.pdf").read_bytes().startswith(b"%PDF")
    doc, texts, joined = _dxf_texts(out_dir / "drawing.dxf")
    assert doc.audit().has_errors is False
    # 实打实的 MBD 事实证明：geometry_sha256 == sha256(part.step)
    mbd = json.loads((out_dir / "mbd.json").read_text(encoding="utf-8"))
    step_bytes = (out_dir / "part.step").read_bytes()
    assert mbd["traceability"]["geometry_sha256"] == hashlib.sha256(step_bytes).hexdigest()
    assert mbd["traceability"]["step_bytes"] == len(step_bytes)
    assert mbd["traceability"]["drawing_number"] == drawing["drawing_number"]
    assert validate_mbd(mbd) == []
    return {"qa": qa, "mbd": mbd, "drawing": drawing, "texts": texts, "joined": joined}


@pytest.fixture(scope="module")
def flange_result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("flange")
    payload, out_dir = _run_worker(tmp_path, fallbacks.FLANGE_SCRIPT, tag="flange")
    return payload, out_dir, _assert_publishable(payload, out_dir)


# --------------------------------------------------------------------------- happy paths

def test_worker_square_flange_end_to_end(flange_result):
    payload, out_dir, facts = flange_result
    qa, mbd, drawing, texts, joined = facts["qa"], facts["mbd"], facts["drawing"], facts["texts"], facts["joined"]

    # QA verdict: all 14 checks pass; flange has no DFM warnings -> "passed"
    assert qa["status"] == "passed"
    assert qa["summary"] == {"pass": 14, "warn": 0, "fail": 0}
    assert qa["dfm"]["summary"]["error"] == 0 and qa["dfm"]["summary"]["warn"] == 0

    # MBD traceability & B-rep features
    tr = mbd["traceability"]
    assert tr["part_name"] == "square_flange" and tr["shape"] == "square_flange"
    assert tr["family"] == "prismatic"
    assert tr["drawing_number"] == f"VP-SQUARE_FLANGE-{tr['geometry_sha256'][:4].upper()}"
    assert re.fullmatch(r"[0-9a-f]{64}", tr["geometry_sha256"])
    assert tr["mass_kg"] == pytest.approx(metrics_mass := payload["metrics"]["mass_kg"])
    assert metrics_mass == pytest.approx(round(payload["metrics"]["volume_mm3"] * 7.85 / 1e6, 3))
    assert mbd["material"]["id"] == "45"
    groups = {f["id"]: f for f in mbd["features"] if f["kind"] == "hole_group"}
    assert groups["G-HOLE-01"]["diameter"] == 30.0 and groups["G-HOLE-01"]["pattern"] == "single"
    assert groups["G-HOLE-02"]["count"] == 4 and groups["G-HOLE-02"]["pattern"] == "grid"
    assert groups["G-HOLE-02"]["pitch_x"] == 90.0 and groups["G-HOLE-02"]["pitch_y"] == 90.0

    # drawing + title block bound to MBD identity
    assert drawing["drawing_number"] == tr["drawing_number"]
    assert drawing["revision"] == "A"
    assert drawing["family"] == "prismatic" and drawing["scale"] == "1:2.5"
    for needle in ("VP-SQUARE_FLANGE-", "版本 A", tr["generated_at"], "45钢", "1.27 kg", "方形法兰盘"):
        assert needle in joined, needle
    # MBD-driven callouts with locating info + roughness bound to real holes
    for needle in (
        "Ø30 通孔", "距左端面 60", "距前端面 60", "孔壁 Ra1.6",
        "4×M8-6H 安装孔", "孔距 90×90", "边距 15", "孔壁 Ra3.2",
        "Ra3.2", "Ra6.3", "其余 Ra12.5", "0.05", "Ø0.2",
    ):
        assert needle in texts, needle
    svg = (out_dir / "drawing.svg").read_text(encoding="utf-8")
    for needle in ("Ø30 通孔", "距左端面 60", "4×M8-6H 安装孔", "孔距 90×90", "VP-SQUARE_FLANGE-"):
        assert needle in svg, needle
    # worker result.json stays small (MBD + manifest are not embedded in the payload)
    result_size = (out_dir / "result.json").stat().st_size
    assert result_size < 60000, result_size
    assert (out_dir / "mbd.json").stat().st_size > 5000


def test_worker_stepped_shaft_rotational(tmp_path):
    payload, out_dir = _run_worker(tmp_path, fallbacks.STEPPED_SHAFT_SCRIPT, tag="shaft", material="40cr")
    facts = _assert_publishable(payload, out_dir)
    qa, mbd, texts, joined = facts["qa"], facts["mbd"], facts["texts"], facts["joined"]
    tr = mbd["traceability"]
    assert tr["family"] == "rotational"
    assert tr["drawing_number"] == f"VP-STEPPED_SHAFT-{tr['geometry_sha256'][:4].upper()}"
    assert mbd["material"]["id"] == "40cr"
    # rotational datums are axis datums A (outer journal) / B (second journal)
    datums = {d["label"]: d for d in mbd["pmi"]["datums"]}
    assert datums["A"]["kind"] == "axis" and datums["B"]["kind"] == "axis"
    # no hole groups on the shaft, DFM has no warnings -> QA "passed"
    assert qa["status"] == "passed"
    assert not [f for f in mbd["features"] if f["kind"] == "hole_group"]
    for needle in (
        "总长 120 ±0.3", "Ø30", "2×Ø20", "键槽 6×3×36", "0.02", "Ø0.025", "A-B",
        "Ra1.6", "Ra6.3", "其余 Ra12.5", "40Cr", "GB/T 3077-2015", "阶梯轴",
    ):
        assert needle in joined or needle in texts, needle
    assert "版本 A" in joined


def test_worker_bearing_block_dfm_warning_and_thread_hint(tmp_path):
    payload, out_dir = _run_worker(tmp_path, fallbacks.BEARING_BLOCK_SCRIPT, tag="bearing")
    facts = _assert_publishable(payload, out_dir)
    qa, mbd, texts, joined = facts["qa"], facts["mbd"], facts["texts"], facts["joined"]
    # DFM warns (mount holes 14 mm < 1.5 x 10.5) do not block; QA status is "warnings"
    assert qa["status"] == "warnings"
    assert qa["dfm"]["summary"]["error"] == 0 and qa["dfm"]["summary"]["warn"] >= 1
    assert any(w.startswith("DFM HOLE_EDGE_DISTANCE") for w in qa["warnings"])
    groups = {g["id"]: g for g in mbd["features"] if g["kind"] == "hole_group"}
    assert groups["G-HOLE-01"]["diameter"] == 30.0 and groups["G-HOLE-01"]["pattern"] == "single"
    assert groups["G-HOLE-02"]["count"] == 2 and groups["G-HOLE-02"]["pitch_x"] == 92.0
    for needle in (
        "Ø30 通孔", "距左端面 60", "距顶面 30", "2×M10-6H 安装孔", "孔距 92", "边距 14",
        "Ra1.6", "Ra3.2", "轴承座", "1:1.5",
    ):
        assert needle in texts or needle in joined, needle
    # overall Z is 66 but the MBD plate thickness is 12: a dedicated thickness dim "12" is added
    assert "66 ±0.3" in texts
    assert "12" in texts
    assert "12 ±0.2" not in texts


def test_worker_custom_plate_with_unknown_params_still_gets_mbd_callouts(tmp_path):
    script = '''from build123d import *

PARAMS = {"shape": "custom_plate", "assumptions": []}

with BuildPart() as plate:
    with BuildSketch():
        Rectangle(120, 80)
        Circle(10, mode=Mode.SUBTRACT)
        with Locations((42, 22), (-42, 22), (42, -22), (-42, -22)):
            Circle(4.5, mode=Mode.SUBTRACT)
    extrude(amount=12)

part = plate.part
'''
    payload, out_dir = _run_worker(tmp_path, script, tag="custom", material="6061")
    facts = _assert_publishable(payload, out_dir)
    qa, mbd, texts, joined = facts["qa"], facts["mbd"], facts["texts"], facts["joined"]
    assert qa["status"] == "passed"
    groups = {g["id"]: g for g in mbd["features"] if g["kind"] == "hole_group"}
    assert set(groups) == {"G-HOLE-01", "G-HOLE-02"}
    assert groups["G-HOLE-01"]["diameter"] == 20.0 and groups["G-HOLE-01"]["count"] == 1
    assert groups["G-HOLE-02"]["diameter"] == 9.0 and groups["G-HOLE-02"]["count"] == 4
    assert groups["G-HOLE-02"]["pattern"] == "grid"
    assert groups["G-HOLE-02"]["pitch_x"] == 84.0 and groups["G-HOLE-02"]["pitch_y"] == 44.0
    # no hole keys exist in PARAMS at all -> every callout/locating line came from the B-rep/MBD engine
    for needle in (
        "Ø20 通孔", "距左端面 60", "距前端面 40",
        "4×Ø9 通孔", "孔距 84×44", "边距 18",
        "孔壁 Ra1.6", "孔壁 Ra3.2", "0.05", "Ø0.2", "Ra3.2", "Ra6.3",
        "custom_plate", "6061-T6 铝合金", "GB/T 3191-2019", "版本 A",
    ):
        assert needle in texts or needle in joined, needle
    assert "0.29 kg" in " ".join(texts) or "0.293 kg" in " ".join(texts)
    assert mbd["material"]["id"] == "6061"
    # manifest proof: the QA report chain is complete and manifest-free in the payload
    assert payload["drawing"]["family"] == "prismatic" and payload["drawing"]["scale"] == "1:2"


def test_worker_without_material_json_uses_default_45_steel(tmp_path):
    payload, out_dir = _run_worker(tmp_path, fallbacks.BRACKET_SCRIPT, tag="nomaterial", material=None)
    facts = _assert_publishable(payload, out_dir)
    mbd, joined = facts["mbd"], facts["joined"]
    assert mbd["material"]["id"] == "45" and mbd["material"]["name"] == "45钢"
    vol = payload["metrics"]["volume_mm3"]
    assert payload["metrics"]["mass_kg"] == pytest.approx(round(vol * 7.85 / 1e6, 3))
    assert mbd["traceability"]["mass_kg"] == payload["metrics"]["mass_kg"]
    for needle in ("45钢", "GB/T 699-2015", "L 型支架"):
        assert needle in joined, needle


# --------------------------------------------------------------------------- QA gate blocks publishing

def _tamper_wrapper() -> str:
    """Worker wrapper: strip hole_group dims from the truthful manifest -> QA HOLE-CALLOUTS must fail."""
    return (
        "import sys\n"
        f"sys.path.insert(0, r'{CAD_DIR}')\n"
        "import drawing\n"
        "_real_export = drawing.export_engineering_drawing\n"
        "def _tampered_export(*args, **kwargs):\n"
        "    info = _real_export(*args, **kwargs)\n"
        "    manifest = info.get('manifest')\n"
        "    if isinstance(manifest, dict):\n"
        "        dims = manifest.get('annotations', {}).get('dimensions', [])\n"
        "        manifest['annotations']['dimensions'] = [d for d in dims if d.get('kind') != 'hole_group']\n"
        "    return info\n"
        "drawing.export_engineering_drawing = _tampered_export\n"
        "import worker\n"
        "sys.argv = ['worker.py', sys.argv[1], sys.argv[2], sys.argv[3]]\n"
        "raise SystemExit(worker.main())\n"
    )


def _pdf_fail_wrapper() -> str:
    """Worker wrapper: make the PDF writer fail -> pipeline must fail safely, CAD still ok."""
    return (
        "import sys\n"
        f"sys.path.insert(0, r'{CAD_DIR}')\n"
        "import pdf_export\n"
        "def _boom(sheet, path):\n"
        "    raise RuntimeError('pdf writer exploded')\n"
        "pdf_export.export_sheet_pdf = _boom\n"
        "import worker\n"
        "sys.argv = ['worker.py', sys.argv[1], sys.argv[2], sys.argv[3]]\n"
        "raise SystemExit(worker.main())\n"
    )


def test_worker_blocks_publish_when_qa_gate_fails(tmp_path):
    payload, out_dir = _run_worker(
        tmp_path, fallbacks.FLANGE_SCRIPT, tag="blocked", wrapper=_tamper_wrapper(),
    )
    # CAD result stays ok, but the drawing is blocked and no drawing file survives
    assert payload["ok"] is True
    assert "drawing" not in payload
    assert "drawing_error" in payload
    assert payload["drawing_error"].startswith("QA 门禁未通过，已阻止发布：")
    assert "HOLE-CALLOUTS" in payload["drawing_error"]
    assert len(payload["drawing_error"]) <= 340
    for name in DRAWING_FILES:
        assert not (out_dir / name).exists(), f"{name} must be removed when the gate blocks"
    # diagnosis artifacts remain in the payload + attempt dir
    qa = payload["drawing_qa"]
    assert qa == json.loads((out_dir / "drawing_qa.json").read_text(encoding="utf-8"))
    assert qa["status"] == "failed" and qa["gate"]["publishable"] is False
    assert qa["gate"]["blocked_reasons"] and qa["errors"] == qa["gate"]["blocked_reasons"]
    assert _check(qa, "HOLE-CALLOUTS")["status"] == "fail"
    assert payload["drawing_qa_json"] == "drawing_qa.json" and payload["mbd_json"] == "mbd.json"
    assert (out_dir / "mbd.json").is_file()
    mbd = json.loads((out_dir / "mbd.json").read_text(encoding="utf-8"))
    assert mbd["traceability"]["geometry_sha256"] == hashlib.sha256((out_dir / "part.step").read_bytes()).hexdigest()
    assert (out_dir / "part.stl").is_file() and (out_dir / "part.step").is_file()


def test_worker_pdf_failure_fails_drawing_but_not_cad(tmp_path):
    payload, out_dir = _run_worker(
        tmp_path, fallbacks.BUSHING_SCRIPT, tag="pdffail", wrapper=_pdf_fail_wrapper(),
    )
    assert payload["ok"] is True
    assert "drawing" not in payload
    assert payload["drawing_error"].startswith("MBD/drawing pipeline failed:")
    assert "pdf writer exploded" in payload["drawing_error"]
    for name in DRAWING_FILES:
        assert not (out_dir / name).exists(), f"{name} must be removed on pipeline failure"
    assert (out_dir / "part.stl").is_file() and (out_dir / "part.step").is_file()
    assert payload["mbd_json"] == "mbd.json" and (out_dir / "mbd.json").is_file()
    # degraded QA report is still written so the failure is diagnosable
    qa = payload["drawing_qa"]
    assert qa == json.loads((out_dir / "drawing_qa.json").read_text(encoding="utf-8"))
    assert qa["status"] == "failed" and qa["gate"]["publishable"] is False
    assert payload["drawing_qa_json"] == "drawing_qa.json"


# --------------------------------------------------------------------------- determinism

def test_mbd_drawing_number_and_hash_are_deterministic(tmp_path):
    task = "tsk_determinism"
    p1, d1 = _run_worker(tmp_path, fallbacks.FLANGE_SCRIPT, tag="det_a", task_id=task, run_dir="run1")
    p2, d2 = _run_worker(tmp_path, fallbacks.FLANGE_SCRIPT, tag="det_b", task_id=task, run_dir="run2")
    for payload, out_dir in ((p1, d1), (p2, d2)):
        assert payload["ok"] is True and "drawing_error" not in payload
        assert payload["drawing_qa"]["gate"]["publishable"] is True
    m1 = json.loads((d1 / "mbd.json").read_text(encoding="utf-8"))
    m2 = json.loads((d2 / "mbd.json").read_text(encoding="utf-8"))
    # STEP bytes are reproducible (header timestamp pinned) -> same sha256, same drawing number, same MBD
    step1, step2 = (d1 / "part.step").read_bytes(), (d2 / "part.step").read_bytes()
    assert step1 == step2
    assert m1["traceability"]["geometry_sha256"] == m2["traceability"]["geometry_sha256"]
    assert m1["traceability"]["drawing_number"] == m2["traceability"]["drawing_number"]
    assert m1["traceability"]["drawing_number"] == f"VP-SQUARE_FLANGE-{m1['traceability']['geometry_sha256'][:4].upper()}"
    assert m1 == m2
    assert p1["drawing"]["drawing_number"] == p2["drawing"]["drawing_number"]
    # generated_at is never a placeholder / future date
    from datetime import date
    assert date.fromisoformat(m1["traceability"]["generated_at"]) <= date.today()


# --------------------------------------------------------------------------- library API (no worker)

def test_export_engineering_drawing_legacy_and_pdf(tmp_path):
    ns: dict = {}
    exec(fallbacks.FLANGE_SCRIPT, ns)  # noqa: S102 - trusted cached script
    part, params = ns["part"], ns["PARAMS"]
    material = get_material("45")
    metrics = {"volume_mm3": round(float(part.volume), 3), "mass_kg": estimate_mass_kg(part.volume, 7.85)}

    # legacy call without mbd: unchanged dxf/svg output, no manifest, no pdf unless requested
    legacy_dir = tmp_path / "legacy"
    info = export_engineering_drawing(
        part, legacy_dir, part_name="square_flange", params=params, material=material,
        metrics=metrics, task_id="tsk_legacy001", date="2026-12-29",
    )
    assert info["dxf"] == "drawing.dxf" and info["svg"] == "drawing.svg"
    assert "manifest" not in info and "pdf" not in info
    assert (legacy_dir / "drawing.dxf").is_file() and (legacy_dir / "drawing.svg").is_file()
    assert not (legacy_dir / "drawing.pdf").exists()
    doc, texts, joined = _dxf_texts(legacy_dir / "drawing.dxf")
    assert doc.audit().has_errors is False
    assert "4×M8-6H 安装孔" in texts and "VP-AIFAB-LEGACY" in joined

    # legacy + pdf=True: PDF is rendered from the same sheet primitives
    pdf_dir = tmp_path / "legacy_pdf"
    info_pdf = export_engineering_drawing(
        part, pdf_dir, part_name="square_flange", params=params, material=material,
        metrics=metrics, task_id="tsk_legacy001", date="2026-12-29", pdf=True,
    )
    assert info_pdf["pdf"] == "drawing.pdf"
    pdf_path = pdf_dir / "drawing.pdf"
    assert pdf_path.is_file() and info_pdf["pdf_bytes"] == pdf_path.stat().st_size > 5000
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert "manifest" not in info_pdf

    # MBD mode: manifest is returned, truthful and passes the QA gate with real artifacts
    feats = extract_brep_features(part)
    mbd = build_mbd(
        feats, params=params, material=material, metrics=metrics, part_name="square_flange",
        geometry_sha256="ab" * 32, step_bytes=1234, task_id="tsk_legacy001", generated_at="2026-12-29",
    )
    mbd_dir = tmp_path / "mbd"
    info_mbd = export_engineering_drawing(
        part, mbd_dir, part_name="square_flange", params=params, material=material,
        metrics=metrics, task_id="tsk_legacy001", mbd=mbd, pdf=True,
    )
    manifest = info_mbd["manifest"]
    assert manifest["sheet"]["scale"] == pytest.approx(0.4) and manifest["sheet"]["scale_label"] == "1:2.5"
    assert manifest["sheet"]["projection"] == "first_angle"
    view_ids = [v["id"] for v in manifest["views"]]
    assert view_ids == ["main", "section", "left", "iso"]
    for view in manifest["views"]:
        assert view["geometry_count"] > 0 and view["bbox_on_sheet"] is not None
        bx0, by0, bx1, by1 = view["bbox_on_sheet"]
        cx0, cy0, cx1, cy1 = view["cell"]
        assert cx0 - 1.5 <= bx0 <= bx1 <= cx1 + 1.5 and cy0 - 1.5 <= by0 <= by1 <= cy1 + 1.5, view
    feature_ids = set(mbd["feature_index"])
    ann = manifest["annotations"]
    hole_dims = [d for d in ann["dimensions"] if d["kind"] == "hole_group"]
    assert {d["group_id"] for d in hole_dims} == {"G-HOLE-01", "G-HOLE-02"}
    assert all(set(d["targets"]) <= feature_ids for d in hole_dims)
    loc_dims = [d for d in ann["dimensions"] if d["kind"] == "hole_position"]
    assert {d["group_id"] for d in loc_dims} == {"G-HOLE-01", "G-HOLE-02"}
    assert {d["value_type"] for d in loc_dims if d["group_id"] == "G-HOLE-02"} == {"pitch_x", "pitch_y", "edge_distance"}
    for coll, key in (("roughness", "target"),):
        for entry in ann[coll]:
            assert entry[key] in feature_ids and "Ra" in entry["value"]
    assert all(t in feature_ids for g in ann["gdt"] for t in g["targets"])
    assert {d["label"] for d in ann["datums"]} == {"A", "B", "C"}
    assert ann["title_block"]["drawing_number"] == mbd["traceability"]["drawing_number"]
    assert ann["title_block"]["date"] == "2026-12-29"
    assert ann["title_block"]["material"] == "45钢"
    assert len(ann["tech_requirements"]) == len(mbd["pmi"]["notes"]) == 6
    # the returned manifest drives the QA gate to a publishable verdict
    size = lambda p: p.stat().st_size if p.is_file() else None
    artifacts = {
        "svg_bytes": size(mbd_dir / "drawing.svg"), "dxf_bytes": size(mbd_dir / "drawing.dxf"),
        "pdf_bytes": size(mbd_dir / "drawing.pdf"), "dxf_audit_errors": 0, "dxf_audit_fixes": 0,
    }
    qa = run_qa_gate(mbd, manifest, artifacts=artifacts, today="2026-12-29")
    assert qa["gate"]["publishable"] is True and qa["errors"] == []

    # A tampered manifest (callout dropped) is caught by the same gate
    broken = json.loads(json.dumps(manifest))
    broken["annotations"]["dimensions"] = [d for d in broken["annotations"]["dimensions"] if d["kind"] != "hole_group"]
    qa_bad = run_qa_gate(mbd, broken, artifacts=artifacts, today="2026-12-29")
    assert qa_bad["gate"]["publishable"] is False
    assert _check(qa_bad, "HOLE-CALLOUTS")["status"] == "fail"


def test_mbd_drawing_handles_rotational_end_view_callouts(tmp_path):
    """Bushing (single bore) and flanged-style bolt circles get MBD end-view callouts + roughness."""
    for name, script in (("bushing", fallbacks.BUSHING_SCRIPT), ("stepped_shaft", fallbacks.STEPPED_SHAFT_SCRIPT)):
        ns: dict = {}
        exec(script, ns)  # noqa: S102 - trusted cached script
        part, params = ns["part"], ns["PARAMS"]
        material = get_material("45")
        feats = extract_brep_features(part)
        metrics = {"volume_mm3": round(float(part.volume), 3), "mass_kg": estimate_mass_kg(part.volume, 7.85)}
        mbd = build_mbd(feats, params=params, material=material, metrics=metrics, part_name=name,
                        geometry_sha256="cd" * 32, step_bytes=1000, task_id="tsk_rot001")
        out = tmp_path / name
        info = export_engineering_drawing(part, out, part_name=name, params=params, material=material,
                                          metrics=metrics, task_id="tsk_rot001", mbd=mbd, pdf=True)
        manifest = info["manifest"]
        size = lambda p: p.stat().st_size if p.is_file() else 0
        artifacts = {"svg_bytes": size(out / "drawing.svg"), "dxf_bytes": size(out / "drawing.dxf"),
                     "pdf_bytes": size(out / "drawing.pdf"), "dxf_audit_errors": 0}
        qa = run_qa_gate(mbd, manifest, artifacts=artifacts, dfm=None)
        assert qa["gate"]["publishable"] is True, [c for c in qa["checks"] if c["status"] != "pass"]
        ann = manifest["annotations"]
        if name == "bushing":
            hole_dims = [d for d in ann["dimensions"] if d["kind"] == "hole_group"]
            assert [d["group_id"] for d in hole_dims] == ["G-HOLE-01"]
            assert hole_dims[0]["text"] == "Ø25 通孔"
            assert any(d["kind"] == "hole_position" and d["group_id"] == "G-HOLE-01" for d in ann["dimensions"])
            rough_targets = {r["target"] for r in ann["roughness"]}
            assert {"F-CYL-01", "G-HOLE-01"}.issubset(rough_targets)
            _, texts, _ = _dxf_texts(out / "drawing.dxf")
            for needle in ("Ø25 通孔", "距左端面 25", "距前端面 25", "Ra1.6", "0.02", "Ø0.025", "A-B"):
                assert needle in texts, needle
        else:
            # stepped shaft has no holes: only axis datums / runout / coaxiality and plane roughness
            assert not [d for d in ann["dimensions"] if d["kind"] == "hole_group"]
            assert {d["label"] for d in ann["datums"]} == {"A", "B"}
            assert {g["characteristic"] for g in ann["gdt"]} == {"runout", "concentricity"}
            assert all(g["datums"] == ["A-B"] for g in ann["gdt"])
            _, texts, _ = _dxf_texts(out / "drawing.dxf")
            assert "Ra6.3" in texts and "总长 120 ±0.3" in texts
