from __future__ import annotations

import pytest

from app.cad import fallbacks
from app.cad.runner import run_cad_script
from app.cad.static_check import ScriptRejected, check_script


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


@pytest.mark.parametrize("script", [fallbacks.FLANGE_SCRIPT, fallbacks.BRACKET_SCRIPT, fallbacks.BUSHING_SCRIPT])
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
    assert fallbacks.match_fallback("something entirely unknown").id == "square_flange"
