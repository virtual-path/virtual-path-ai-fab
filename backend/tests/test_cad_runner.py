from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from app.cad import fallbacks, runner
from app.cad.runner import run_cad_script
from app.cad.static_check import ScriptRejected, check_script

QA_TRACE = {
    "drawing_number": "VP-SQUARE_FLANGE-ABCD",
    "revision": "A",
    "generated_at": "2026-12-29",
    "geometry_sha256": "ab" * 32,
    "family": "prismatic",
}


def _write_worker_output(out_dir: Path, files: dict[str, bytes], payload: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
    (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


BASE_PARTS = {
    "part.stl": b"solid x\nendsolid x\n",
    "part.step": b"ISO-10303-21;\n",
}


@pytest.mark.parametrize(
    "bad_script",
    [
        "import os\n",
        "from os import system\n",
        "import subprocess\n",
        "__import__('os')\n",
        "part = ().__class__\n",
        "open('x.txt', 'w')\n",
        "import build123d\nbuild123d.os.system('calc')\n",
        "eval('1 + 1')\n",
        "exec('x = 1')\n",
        "x = getattr(object, 'x')\n",
        "import build123d as b\nb.subprocess.Popen(['x'])\n",
    ],
)
def test_static_check_rejects_unsafe_scripts(bad_script):
    with pytest.raises(ScriptRejected):
        check_script(bad_script)


@pytest.mark.parametrize(
    "script",
    [
        fallbacks.FLANGE_SCRIPT,
        fallbacks.BRACKET_SCRIPT,
        fallbacks.BUSHING_SCRIPT,
        fallbacks.STEPPED_SHAFT_SCRIPT,
        fallbacks.HEAT_SINK_SCRIPT,
        fallbacks.BEARING_BLOCK_SCRIPT,
    ],
)
def test_static_check_allows_fallback_scripts(script):
    check_script(script)


@pytest.mark.parametrize(
    "script, params_key, hole_count",
    [
        (fallbacks.FLANGE_SCRIPT, "center_bore_d_mm", 4),
        (fallbacks.BRACKET_SCRIPT, "base_length_mm", 2),
        (fallbacks.BUSHING_SCRIPT, "inner_d_mm", 1),
    ],
)
def test_fallback_scripts_run_and_export(settings, script, params_key, hole_count):
    result = run_cad_script(script, "tsk_test_fallback", "fb", settings)
    assert result.ok, result.error
    assert result.params[params_key] > 0
    assert result.metrics["triangles"] and result.metrics["triangles"] > 12
    assert result.metrics["stl_bytes"] > 0 and result.metrics["step_bytes"] > 0
    assert result.metrics["bbox_mm"][0] > 0 and result.metrics["bbox_mm"][2] > 0
    assert result.stl_url == "/files/tsk_test_fallback/final/part.stl"
    assert result.step_url == "/files/tsk_test_fallback/final/part.step"
    assert (settings.files_dir / "tsk_test_fallback" / "final" / "part.stl").is_file()
    assert (settings.files_dir / "tsk_test_fallback" / "final" / "part.step").is_file()


def test_static_rejection_short_circuits(settings):
    result = run_cad_script("import os\nos.system('calc')\n", "tsk_reject", "a1", settings)
    assert not result.ok
    assert "ScriptRejected" in result.error
    assert not (settings.files_dir / "tsk_reject" / "final").exists()


def test_worker_accepts_cadquery_vector_compat_aliases(settings):
    """Scripts using CadQuery-style Vector.Length / Vector.rotation_to() build in the worker."""
    script = (
        "from build123d import *\n"
        "import math\n\n"
        "PARAMS = {\"shape\": \"compat_tube\", \"material\": \"45钢\", "
        "\"assumptions\": [\"兼容性探针：验证 Vector.Length 与 Vector.rotation_to 别名。\"]}\n\n\n"
        "def tube(a, b, r):\n"
        "    a = Vector(a)\n"
        "    b = Vector(b)\n"
        "    d = b - a\n"
        "    if d.Length < 1e-6:\n"
        "        return None\n"
        "    mid = (a + b) * 0.5\n"
        "    q = Vector((0, 0, 1)).rotation_to(d.normalized())\n"
        "    return Pos(mid.X, mid.Y, mid.Z) * q * Cylinder(r, d.Length, align=(Align.CENTER, Align.CENTER, Align.CENTER))\n\n\n"
        "def build_part():\n"
        "    return tube((0, 0, 0), (40, 0, 0), 6)\n\n\n"
        "part = build_part()\n"
    )
    result = run_cad_script(script, "tsk_test_compat", "a1", settings)
    assert result.ok, result.error
    bbox = result.metrics["bbox_mm"]
    assert bbox[0] == pytest.approx(40.0, abs=0.05)
    assert bbox[1] == pytest.approx(12.0, abs=0.05)
    assert bbox[2] == pytest.approx(12.0, abs=0.05)


def test_runtime_error_returns_traceback(settings):
    script = "from build123d import *\n\nPARAMS = {'x': 1}\n\npart = 1 / 0\n"
    result = run_cad_script(script, "tsk_boom", "a1", settings)
    assert not result.ok
    assert "ZeroDivisionError" in result.error
    assert "<generated>" in result.error


def test_timeout_is_enforced(settings):
    from dataclasses import replace

    fast = replace(settings, cad_timeout_s=1.5)
    script = "from build123d import *\n\nPARAMS = {}\n\nwhile True:\n    pass\n"
    result = run_cad_script(script, "tsk_timeout", "a1", fast)
    assert not result.ok
    assert "TimeoutError" in result.error
    assert result.duration_ms >= 1000


def test_missing_part_is_reported(settings):
    script = "from build123d import *\n\nPARAMS = {}\n"
    result = run_cad_script(script, "tsk_nopart", "a1", settings)
    assert not result.ok
    assert "part" in result.error


def test_non_dict_params_become_empty(settings):
    script = (
        "from build123d import *\n\nPARAMS = [1, 2, 3]\n\n"
        "with BuildPart() as body:\n    Box(10, 10, 10)\npart = body.part\n"
    )
    result = run_cad_script(script, "tsk_params", "a1", settings)
    assert result.ok, result.error
    assert result.params == {}


def test_relative_data_dir_is_resolved(settings, tmp_path, monkeypatch):
    """Regression: the default AIFAB_DATA_DIR=./data used to break the worker.

    The worker runs with cwd=<out_dir>, so relative result paths resolved against the
    wrong directory and the fallback script failed with FileNotFoundError.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIFAB_DATA_DIR", "./rel-data")
    from app.config import get_settings

    current = get_settings()
    assert current.data_dir.is_absolute()
    assert current.files_dir.is_absolute()
    current.ensure_dirs()

    result = run_cad_script(fallbacks.FLANGE_SCRIPT, "tsk_reldir", "fb", current)
    assert result.ok, result.error
    assert result.stl_url == "/files/tsk_reldir/final/part.stl"
    final_dir = tmp_path / "rel-data" / "files" / "tsk_reldir" / "final"
    assert (final_dir / "part.stl").is_file() and (final_dir / "part.step").is_file()


def test_match_fallback_keywords():
    assert fallbacks.match_fallback("方形法兰盘，中心孔30mm，四角4个M8安装孔").id == "square_flange"
    assert fallbacks.match_fallback("L 型安装支架，底板 80×60×8mm").id == "l_bracket"
    assert fallbacks.match_fallback("圆柱轴套，外径 50mm，内径 25mm，长 40mm").id == "bushing"
    assert fallbacks.match_fallback("阶梯轴，总长 120mm，两端直径 20mm，中间直径 30mm，带一个键槽").id == "stepped_shaft"
    assert fallbacks.match_fallback("铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm").id == "heat_sink"
    assert fallbacks.match_fallback("轴承座，底座 120×40×12mm，中心孔径 30mm，两侧两个 M10 安装孔").id == "bearing_block"
    assert fallbacks.match_fallback("something entirely unknown").id == "square_flange"


@pytest.mark.parametrize(
    "script, shape, bbox, dim_texts, volume",
    [
        (fallbacks.STEPPED_SHAFT_SCRIPT, "stepped_shaft", [30.0, 30.0, 120.0], ("总长 120 ±0.3", "Ø30", "2×Ø20", "键槽 6×3×36"), 60635.0),
        (fallbacks.HEAT_SINK_SCRIPT, "heat_sink", [100.0, 80.0, 36.0], ("100 ±0.3", "80 ±0.3", "36 ±0.3"), 144000.0),
        (fallbacks.BEARING_BLOCK_SCRIPT, "bearing_block", [120.0, 44.0, 66.0], ("120 ±0.3", "44 ±0.3", "66 ±0.3"), 142941.0),
    ],
)
def test_new_fallback_scripts_run_and_export_drawing(settings, script, shape, bbox, dim_texts, volume):
    import ezdxf
    from dataclasses import replace

    # The worker runs a cold build123d + STEP export per script; allow ample headroom.
    result = run_cad_script(script, f"tsk_new_{shape}", "fb", replace(settings, cad_timeout_s=60))
    assert result.ok, result.error
    assert result.params["shape"] == shape
    for actual, expected in zip(result.metrics["bbox_mm"], bbox):
        assert actual == pytest.approx(expected, abs=1e-3)
    # Single fused solid: volume matches cylinders/box sums (heat sink fins fully fused).
    assert result.metrics["volume_mm3"] == pytest.approx(volume, abs=300.0)
    assert result.metrics["triangles"] > 12
    assert result.metrics["stl_bytes"] > 0 and result.metrics["step_bytes"] > 0

    # Drawing outputs (DXF/SVG/PDF + MBD model + QA report) are published next to STL/STEP.
    assert result.drawing_error is None
    assert result.drawing_dxf_url == f"/files/tsk_new_{shape}/final/drawing.dxf"
    assert result.drawing_svg_url == f"/files/tsk_new_{shape}/final/drawing.svg"
    assert result.drawing_pdf_url == f"/files/tsk_new_{shape}/final/drawing.pdf"
    assert result.drawing_qa_url == f"/files/tsk_new_{shape}/final/drawing_qa.json"
    assert result.mbd_url == f"/files/tsk_new_{shape}/final/mbd.json"
    final_dir = settings.files_dir / f"tsk_new_{shape}" / "final"
    dxf_path = final_dir / "drawing.dxf"
    svg_path = final_dir / "drawing.svg"
    assert dxf_path.is_file() and dxf_path.stat().st_size > 1000
    assert svg_path.is_file() and svg_path.stat().st_size > 1000
    pdf_path = final_dir / "drawing.pdf"
    qa_path = final_dir / "drawing_qa.json"
    mbd_path = final_dir / "mbd.json"
    assert pdf_path.is_file() and pdf_path.read_bytes().startswith(b"%PDF")
    qa_full = json.loads(qa_path.read_text(encoding="utf-8"))
    assert qa_full["status"] in ("passed", "warnings") and qa_full["gate"]["publishable"] is True
    assert len(qa_full["checks"]) == 14 and qa_full["errors"] == []
    qa = result.drawing_qa
    assert qa is not None and qa["status"] in ("passed", "warnings") and qa["gate"]["publishable"] is True
    assert qa["summary"]["fail"] == 0 and len(qa["checks"]) == 14
    assert qa["drawing_number"].startswith(f"VP-{shape.upper()}-") and qa["revision"] == "A"
    mbd_doc = json.loads(mbd_path.read_text(encoding="utf-8"))
    assert mbd_doc["traceability"]["geometry_sha256"] == hashlib.sha256((final_dir / "part.step").read_bytes()).hexdigest()
    assert mbd_doc["traceability"]["drawing_number"] == qa["drawing_number"]
    assert qa["geometry_sha256"] == mbd_doc["traceability"]["geometry_sha256"]

    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    assert len(msp) > 40
    assert doc.audit().has_errors is False
    dxf_texts = " ".join(e.dxf.text for e in msp if e.dxftype() == "TEXT")
    # GB first-angle drawing: same shape name, Chinese labels, overall dimensions, default 45 steel.
    for needle in ("技术要求", "第一角画法", "其余 Ra12.5", shape, "45钢", "主视图", "左视图", "轴测图", *dim_texts):
        assert needle in dxf_texts, needle
    assert "THIRD ANGLE" not in dxf_texts and "FRONT" not in dxf_texts
    svg = svg_path.read_text(encoding="utf-8")
    assert "<svg" in svg and "viewBox" in svg
    for needle in (shape, "技术要求", "第一角画法", *dim_texts):
        assert needle in svg, needle


def test_worker_applies_material_from_material_json(settings):
    """The runner writes material.json; the worker feeds it to the drawing (title block + tech req + weight)."""
    import ezdxf
    from dataclasses import replace

    from app.materials import resolve_material

    material = resolve_material("6061", "")
    result = run_cad_script(fallbacks.FLANGE_SCRIPT, "tsk_mat_worker", "fb", replace(settings, cad_timeout_s=60), material=material)
    assert result.ok, result.error
    assert result.drawing_error is None
    assert result.drawing_dxf_url == "/files/tsk_mat_worker/final/drawing.dxf"
    assert result.drawing_svg_url == "/files/tsk_mat_worker/final/drawing.svg"
    assert result.drawing_pdf_url == "/files/tsk_mat_worker/final/drawing.pdf"
    assert result.mbd_url == "/files/tsk_mat_worker/final/mbd.json"
    assert result.drawing_qa is not None and result.drawing_qa["gate"]["publishable"] is True
    final_dir = settings.files_dir / "tsk_mat_worker" / "final"
    mbd_doc = json.loads((final_dir / "mbd.json").read_text(encoding="utf-8"))
    assert mbd_doc["material"]["id"] == "6061" and mbd_doc["material"]["name"] == "6061-T6 铝合金"
    assert mbd_doc["traceability"]["mass_kg"] == pytest.approx(
        round(result.metrics["volume_mm3"] * 2.70 / 1e6, 3), abs=0.001
    )
    assert result.drawing_qa["drawing_number"] == mbd_doc["traceability"]["drawing_number"]
    doc = ezdxf.readfile(final_dir / "drawing.dxf")
    assert doc.audit().has_errors is False
    texts = [e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT"]
    joined = "\n".join(texts)
    for needle in (
        "6061-T6 铝合金", "GB/T 3191-2019", "方形法兰盘", "第一角画法",
        "材料：6061-T6 铝合金（GB/T 3191-2019）；T6 供货状态（固溶+人工时效）；硬度 HBW 95。",
        "表面处理：阳极氧化（本色或黑色）；表面不得有划伤、锈蚀、毛刺。",
        "未注尺寸公差按 GB/T 1804-m；未注几何公差按 GB/T 1184-K。",
    ):
        assert needle in joined, needle
    # weight in the title block / tech req is computed with the material density (2.70 g/cm^3)
    mass = round(result.metrics["volume_mm3"] * 2.70 / 1e6, 3)
    mass_text = f"{mass:.2f} kg" if mass >= 0.1 else f"{mass:.3f} kg"
    assert "1.27 kg" not in texts  # not the 45 steel weight
    assert any(text == mass_text for text in texts), (mass_text, [t for t in texts if "kg" in t])
    assert f"重量约 {mass:.2f} kg。" in joined
    svg = (final_dir / "drawing.svg").read_text(encoding="utf-8")
    assert "6061-T6 铝合金" in svg and "阳极氧化" in svg


# --------------------------------------------------------------------------- MBD / QA / PDF publishing


def test_runner_publishes_pdf_mbd_and_qa_and_cleans_stale_artifacts(settings, monkeypatch):
    task_id = "tsk_runner_mbd"
    final_dir = settings.files_dir / task_id / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    for stale in ("drawing.pdf", "mbd.json", "drawing_qa.json"):
        (final_dir / stale).write_text("stale", encoding="utf-8")

    qa_payload = {
        "status": "passed",
        "gate": {"publishable": True, "blocked_reasons": []},
        "summary": {"pass": 14, "warn": 0, "fail": 0},
        "errors": [],
        "warnings": [],
        "checks": [{"id": "MBD-STRUCTURE", "title": "MBD", "status": "pass", "detail": "ok"}],
        "dfm": {"items": [], "summary": {"error": 0, "warn": 0, "info": 2}},
        "generated_at": "2026-12-29",
    }
    mbd_doc = {"mbd_version": "1.0", "traceability": QA_TRACE}

    def fake_run(cmd, **kwargs):
        out_dir = Path(cmd[4])
        _write_worker_output(
            out_dir,
            {
                **BASE_PARTS,
                "drawing.dxf": b"0\nEOF\n" * 40,
                "drawing.svg": b"<svg>" + b" " * 200 + b"</svg>",
                "drawing.pdf": b"%PDF-1.4\n% fake drawing pdf\n",
                "drawing_qa.json": json.dumps(qa_payload, ensure_ascii=False).encode("utf-8"),
                "mbd.json": json.dumps(mbd_doc, ensure_ascii=False).encode("utf-8"),
            },
            {
                "ok": True,
                "params": {"shape": "square_flange"},
                "metrics": {"triangles": 12},
                "mbd_json": "mbd.json",
                "drawing_qa_json": "drawing_qa.json",
                "drawing": {
                    "dxf": "drawing.dxf", "svg": "drawing.svg", "pdf": "drawing.pdf", "pdf_bytes": 26,
                    "views": 4, "entities": 50, "sheet": "A4",
                },
                "drawing_qa": qa_payload,
            },
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("app.cad.runner.subprocess.run", fake_run)
    result = run_cad_script(fallbacks.FLANGE_SCRIPT, task_id, "fb", settings)

    assert result.ok is True and result.drawing_error is None
    assert result.drawing_dxf_url == f"/files/{task_id}/final/drawing.dxf"
    assert result.drawing_svg_url == f"/files/{task_id}/final/drawing.svg"
    assert result.drawing_pdf_url == f"/files/{task_id}/final/drawing.pdf"
    assert result.drawing_qa_url == f"/files/{task_id}/final/drawing_qa.json"
    assert result.mbd_url == f"/files/{task_id}/final/mbd.json"
    for name in ("drawing.dxf", "drawing.svg", "drawing.pdf", "drawing_qa.json", "mbd.json"):
        assert (final_dir / name).is_file() and (final_dir / name).stat().st_size > 0, name
    assert (final_dir / "drawing.pdf").read_bytes().startswith(b"%PDF")
    qa = result.drawing_qa
    assert isinstance(qa, dict)
    assert qa["status"] == "passed" and qa["gate"]["publishable"] is True
    # identity fields of the QA result are enriched from mbd.json traceability for the compact QA
    assert qa["drawing_number"] == "VP-SQUARE_FLANGE-ABCD" and qa["revision"] == "A"
    assert qa["geometry_sha256"] == "ab" * 32 and qa["generated_at"] == "2026-12-29"

    # A later legacy attempt (no PDF/MBD/QA files) must drop the stale published artifacts.
    def legacy_run(cmd, **kwargs):
        out_dir = Path(cmd[4])
        _write_worker_output(
            out_dir,
            {**BASE_PARTS, "drawing.dxf": b"0\nEOF\n" * 40, "drawing.svg": b"<svg>" + b" " * 200 + b"</svg>"},
            {
                "ok": True, "params": {}, "metrics": {},
                "drawing": {"dxf": "drawing.dxf", "svg": "drawing.svg", "views": 4, "entities": 50, "sheet": "A4"},
            },
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("app.cad.runner.subprocess.run", legacy_run)
    legacy = run_cad_script(fallbacks.FLANGE_SCRIPT, task_id, "fb", settings)
    assert legacy.ok is True and legacy.drawing_error is None
    assert legacy.drawing_dxf_url == f"/files/{task_id}/final/drawing.dxf"
    assert legacy.drawing_svg_url == f"/files/{task_id}/final/drawing.svg"
    assert legacy.drawing_pdf_url is None and legacy.drawing_qa_url is None and legacy.mbd_url is None
    assert legacy.drawing_qa is None
    for name in ("drawing.pdf", "mbd.json", "drawing_qa.json"):
        assert not (final_dir / name).exists(), name


def test_runner_qa_blocked_payload_keeps_mbd_and_qa_but_no_drawing_urls(settings, monkeypatch):
    task_id = "tsk_runner_blocked"
    final_dir = settings.files_dir / task_id / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    for stale in ("drawing.dxf", "drawing.svg", "drawing.pdf"):
        (final_dir / stale).write_text("stale", encoding="utf-8")

    qa_failed = {
        "status": "failed",
        "gate": {"publishable": False, "blocked_reasons": ["HOLE-CALLOUTS: missing callout for G-HOLE-02"]},
        "summary": {"pass": 13, "warn": 0, "fail": 1},
        "errors": ["HOLE-CALLOUTS: missing callout for G-HOLE-02"],
        "warnings": [],
        "checks": [
            {"id": "MBD-STRUCTURE", "title": "MBD", "status": "pass", "detail": "ok"},
            {"id": "HOLE-CALLOUTS", "title": "孔组标注", "status": "fail", "detail": "G-HOLE-02 缺少孔组标注"},
        ],
        "dfm": {"items": [], "summary": {"error": 0, "warn": 0, "info": 2}},
        "generated_at": "2026-12-29",
    }
    error_text = "QA 门禁未通过，已阻止发布：HOLE-CALLOUTS: missing callout for G-HOLE-02"

    def fake_run(cmd, **kwargs):
        out_dir = Path(cmd[4])
        # The worker removes drawing.dxf/svg/pdf itself when the QA gate blocks publishing and
        # keeps only the MBD model + QA report for diagnosis.
        _write_worker_output(
            out_dir,
            {
                **BASE_PARTS,
                "drawing_qa.json": json.dumps(qa_failed, ensure_ascii=False).encode("utf-8"),
                "mbd.json": json.dumps({"mbd_version": "1.0", "traceability": QA_TRACE}).encode("utf-8"),
            },
            {
                "ok": True,
                "params": {"shape": "square_flange"},
                "metrics": {"triangles": 12},
                "mbd_json": "mbd.json",
                "drawing_qa_json": "drawing_qa.json",
                "drawing_qa": qa_failed,
                "drawing_error": error_text,
            },
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("app.cad.runner.subprocess.run", fake_run)
    result = run_cad_script(fallbacks.FLANGE_SCRIPT, task_id, "fb", settings)

    assert result.ok is True
    assert result.drawing_dxf_url is None and result.drawing_svg_url is None and result.drawing_pdf_url is None
    assert result.drawing_qa_url == f"/files/{task_id}/final/drawing_qa.json"
    assert result.mbd_url == f"/files/{task_id}/final/mbd.json"
    # worker's QA-gate error text is preserved verbatim (never overwritten by the missing-files fallback)
    assert result.drawing_error == error_text
    assert result.drawing_qa is not None
    assert result.drawing_qa["status"] == "failed" and result.drawing_qa["gate"]["publishable"] is False
    assert result.drawing_qa["drawing_number"] == "VP-SQUARE_FLANGE-ABCD"
    assert result.drawing_qa["geometry_sha256"] == "ab" * 32
    for name in ("drawing.dxf", "drawing.svg", "drawing.pdf"):
        assert not (final_dir / name).exists(), name
    assert (final_dir / "mbd.json").is_file() and (final_dir / "drawing_qa.json").is_file()


def test_runner_blocks_unpublishable_drawing_from_real_worker(settings, tmp_path, monkeypatch):
    """Real worker + runner: a manifest missing the hole-group callouts fails QA -> nothing published."""
    cad_dir = Path(runner.__file__).resolve().parent
    wrapper = tmp_path / "tamper_worker.py"
    wrapper.write_text(
        "import sys\n"
        f"sys.path.insert(0, r'{cad_dir}')\n"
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
        "raise SystemExit(worker.main())\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runner, "WORKER_PATH", wrapper)
    task_id = "tsk_runner_qareal"
    result = run_cad_script(fallbacks.FLANGE_SCRIPT, task_id, "fb", replace(settings, cad_timeout_s=90))

    assert result.ok is True
    assert result.drawing_dxf_url is None and result.drawing_svg_url is None and result.drawing_pdf_url is None
    assert result.drawing_qa_url == f"/files/{task_id}/final/drawing_qa.json"
    assert result.mbd_url == f"/files/{task_id}/final/mbd.json"
    assert result.drawing_error is not None
    assert result.drawing_error.startswith("QA 门禁未通过，已阻止发布：")
    assert "HOLE-CALLOUTS" in result.drawing_error
    qa = result.drawing_qa
    assert qa is not None and qa["status"] == "failed" and qa["gate"]["publishable"] is False
    assert qa["summary"]["fail"] >= 1 and any("HOLE-CALLOUTS" in e for e in qa["errors"])
    assert qa["drawing_number"].startswith("VP-SQUARE_FLANGE-") and len(qa["geometry_sha256"]) == 64
    final_dir = settings.files_dir / task_id / "final"
    for name in ("drawing.dxf", "drawing.svg", "drawing.pdf"):
        assert not (final_dir / name).exists(), name
    for name in ("mbd.json", "drawing_qa.json", "part.stl", "part.step"):
        assert (final_dir / name).is_file() and (final_dir / name).stat().st_size > 0, name
    mbd_doc = json.loads((final_dir / "mbd.json").read_text(encoding="utf-8"))
    assert mbd_doc["traceability"]["geometry_sha256"] == hashlib.sha256((final_dir / "part.step").read_bytes()).hexdigest()
