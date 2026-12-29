"""Editable CAD/drawing, revision history, transactional edits and the line-validation QA gate."""
from __future__ import annotations

import base64
import json
import re
import zlib
from datetime import date, timedelta

import pytest

from app.cad import fallbacks
from app.config import get_settings
from app.edits import next_revision, patch_script_params
from app.storage import create_task, init_db, save_task_stage

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"

_TITLE_BLOCK_KEYS = {
    "part_name", "drawing_number", "revision", "material", "scale", "quantity", "mass_kg",
    "date", "projection", "unit", "designer", "reviewer", "approver",
}
_REQUIRED_ARTIFACTS = ("drawing_dxf_url", "drawing_svg_url", "drawing_pdf_url", "drawing_qa_url", "mbd_url")


# --------------------------------------------------------------------------- helpers


def _generate(client, prompt: str = PROMPT, material: str | None = None) -> dict:
    body: dict = {"prompt": prompt}
    if material is not None:
        body["material"] = material
    response = client.post("/api/generate", json=body)
    assert response.status_code == 200, response.text[:1000]
    return response.json()


def _edit(client, task_id: str, payload: dict):
    return client.post(f"/api/tasks/{task_id}/edit", json=payload)


def _final_bytes(client, gen: dict) -> dict[str, bytes]:
    files = {"stl": client.get(gen["stl_url"]).content, "step": client.get(gen["step_url"]).content}
    for key in _REQUIRED_ARTIFACTS:
        files[key] = client.get(gen[key]).content
    return files


def _pdf_stream_text(data: bytes) -> bytes:
    """Decode PDF content streams (ASCII85 + FlateDecode as written by reportlab)."""
    chunks: list[bytes] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", data, re.S):
        raw = match.group(1).strip()
        decoded: bytes | None = None
        try:
            decoded = zlib.decompress(raw)
        except zlib.error:
            a85: bytes | None = None
            try:
                if raw.startswith(b"<~"):
                    a85 = base64.a85decode(raw, adobe=True)
                else:
                    body = raw[:-2] if raw.endswith(b"~>") else raw
                    a85 = base64.a85decode(body, adobe=False)
            except Exception:
                a85 = None
            if a85 is not None:
                try:
                    decoded = zlib.decompress(a85)
                except zlib.error:
                    decoded = a85
        chunks.append(decoded if decoded is not None else raw)
    return b"\n".join(chunks) if chunks else data


def _task_generate(client, task_id: str) -> dict:
    detail = client.get(f"/api/tasks/{task_id}").json()
    return detail["generate"]


def _valid_tech_lines(material_name: str) -> list[str]:
    return [
        f"材料：{material_name}（GB/T 699-2015）；调质处理；硬度 HBW 217-255。",
        "未注圆角半径 R2，未注倒角 C1；锐边倒钝、去毛刺。",
        "未注尺寸公差按 GB/T 1804-m；未注几何公差按 GB/T 1184-K。",
        "表面处理：发黑处理（防锈）；表面不得有划伤、锈蚀、毛刺。",
        "以基准 A 面为装夹基准加工，未注垂直度、平行度按 GB/T 1184-K 执行。",
        "零件加工后应清洗干净，防锈包装。",
    ]


# --------------------------------------------------------------------------- revision helper


def test_next_revision_excel_style_sequence():
    assert next_revision("A") == "B"
    assert next_revision("B") == "C"
    assert next_revision("Y") == "Z"
    assert next_revision("Z") == "AA"
    assert next_revision("AA") == "AB"
    assert next_revision("AZ") == "BA"
    assert next_revision("ZZ") == "AAA"
    assert next_revision("a") == "B"
    # missing / malformed revisions restart at A (used as the next value for unknown old)
    assert next_revision(None) == "A"
    assert next_revision("") == "A"
    assert next_revision("12") == "A"


def test_patch_script_params_only_replaces_dict_and_keeps_unicode():
    script = (
        "# 中文注释保持原样\n"
        "from build123d import *\n\n"
        "PARAMS = {\n"
        "    'shape': 'square_flange',\n"
        "    'size_mm': 120.0,\n"
        "    'note': '中文参数',\n"
        "}\n\n"
        "def build_part():\n"
        "    return None\n\n"
        "part = build_part()\n"
    )
    new_script, old_params, new_params = patch_script_params(
        script, {"size_mm": 150.0, "note": '带"引号"的\\n中文', "assumptions": ["假设一", "假设二"]},
    )
    assert old_params["size_mm"] == 120.0
    assert new_params["size_mm"] == 150.0 and new_params["note"] == '带"引号"的\\n中文'
    assert new_script.startswith("# 中文注释保持原样\nfrom build123d import *\n\nPARAMS = {\n")
    assert new_script.endswith("}\n\ndef build_part():\n    return None\n\npart = build_part()\n")
    # parse the rewritten script and confirm the dict is still a valid Python literal in order
    import ast
    tree = ast.parse(new_script)
    assignment = next(n for n in tree.body if isinstance(n, ast.Assign))
    parsed = ast.literal_eval(assignment.value)
    assert list(parsed) == ["shape", "size_mm", "note", "assumptions"]
    assert parsed["note"] == '带"引号"的\\n中文'
    assert parsed["assumptions"] == ["假设一", "假设二"]
    assert "PARAMS = {" in new_script and "'shape': 'square_flange'" not in new_script


# --------------------------------------------------------------------------- generate payload


def test_generate_includes_revision_views_and_drawing_edit(client):
    gen = _generate(client)
    assert gen["source"] == "fallback"
    assert gen["revision"] == "A"
    assert gen["edit_history"] == []
    assert gen["edit"] is None
    assert gen["drawing_error"] is None
    assert gen["drawing_qa"]["publishable"] is True

    # drawing_views: truthful sheet-mm cells (origin bottom-left, A4 landscape 297 x 210)
    views = gen["drawing_views"]
    assert isinstance(views, list) and len(views) >= 3
    ids = [view["id"] for view in views]
    assert "main" in ids and "iso" in ids and {"section", "left", "top"} & set(ids)
    for view in views:
        assert set(view) == {"id", "label", "cell"}
        assert isinstance(view["label"], str) and view["label"]
        x0, y0, x1, y1 = view["cell"]
        assert 0.0 <= x0 < x1 <= 297.0 and 0.0 <= y0 < y1 <= 210.0, view

    # drawing_edit: compact editable drawing model reflecting what was drawn
    edit = gen["drawing_edit"]
    assert isinstance(edit, dict)
    assert set(edit) == {"title_block", "tech_requirements", "general_notes", "roughness", "gdt", "views"}
    assert edit["views"] == views
    tb = edit["title_block"]
    assert set(tb) == _TITLE_BLOCK_KEYS
    assert tb["part_name"] == "square_flange"
    assert tb["drawing_number"] == gen["drawing_qa"]["drawing_number"]
    assert tb["revision"] == "A"
    assert tb["material"] == "45钢"
    assert isinstance(tb["scale"], str) and ":" in tb["scale"]
    assert tb["quantity"] == 1
    assert tb["mass_kg"] == pytest.approx(gen["metrics"]["mass_kg"])
    assert tb["date"] == gen["drawing_qa"]["generated_at"]
    assert tb["projection"] == "first_angle" and tb["unit"] == "mm"
    assert tb["designer"] == "Virtual Path AI-Fab" and tb["reviewer"] == "—" and tb["approver"] == "—"

    tech = edit["tech_requirements"]
    assert isinstance(tech, list) and len(tech) == 6
    joined = "\n".join(tech)
    for needle in ("45钢", "GB/T 1804", "GB/T 1184", "去毛刺"):
        assert needle in joined, needle
    assert edit["general_notes"] == {
        "roughness": "其余 Ra12.5", "linear_tolerance": "GB/T 1804-m", "geometric_tolerance": "GB/T 1184-K",
    }
    assert len(edit["roughness"]) >= 1
    for item in edit["roughness"]:
        assert set(item) >= {"id", "value", "target"}
        assert item["value"] in {"Ra0.4", "Ra0.8", "Ra1.6", "Ra3.2", "Ra6.3", "Ra12.5", "Ra25"}
    assert len(edit["gdt"]) >= 1
    for item in edit["gdt"]:
        assert set(item) == {"id", "characteristic", "tolerance_text", "datums"}
        assert isinstance(item["tolerance_text"], str) and item["tolerance_text"]
        assert isinstance(item["datums"], list)

    # compact QA shape is unchanged (drawing_views/drawing_edit are NOT inside drawing_qa)
    qa = gen["drawing_qa"]
    assert "drawing_views" not in qa and "drawing_edit" not in qa
    # persisted task payload carries the additions
    stored = _task_generate(client, gen["task_id"])
    assert stored["revision"] == "A" and stored["drawing_views"] == views and stored["drawing_edit"] == edit


# --------------------------------------------------------------------------- CAD params edit


def test_cad_params_edit_is_transactional_and_refreshes_everything(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    before_files = _final_bytes(client, gen)
    before_views = gen["drawing_views"]
    before_params = gen["params"]
    assert gen["params"]["size_mm"] == 120.0 and gen["material"]["id"] == "45"

    # downstream stages exist before the edit and must be cleared afterwards
    plan = client.post("/api/process", json={"params": gen["params"], "task_id": task_id})
    assert plan.status_code == 200
    sim = client.post(
        "/api/simulate", json={"steps": plan.json()["steps"], "workpieces": 4, "task_id": task_id},
    )
    assert sim.status_code == 200
    assert client.get(f"/api/report/{task_id}").status_code == 200

    response = _edit(client, task_id, {"kind": "cad", "params": {"size_mm": 160.0}, "material": "6061"})
    assert response.status_code == 200, response.text[:2000]
    after = response.json()

    assert after["revision"] == "B"
    assert after["edit_history"] and len(after["edit_history"]) == 1
    assert after["edit"] == after["edit_history"][0]
    assert after["edit"]["revision"] == "B" and after["edit"]["kind"] == "cad"
    assert after["edit"]["at"].endswith("+00:00")
    changes = after["edit"]["changes"]
    assert changes["params_changed"]["size_mm"] == [120.0, 160.0]
    assert changes["material"] == ["45钢", "6061-T6 铝合金"]
    assert changes["script_edited"] is False

    # geometry, material and metrics
    assert after["metrics"]["bbox_mm"] == pytest.approx([160.0, 160.0, 12.0], abs=1e-3)
    assert after["material"]["id"] == "6061" and after["material"]["name"] == "6061-T6 铝合金"
    assert after["params"]["size_mm"] == 160.0
    assert after["params"]["material"] == "6061-T6 铝合金"
    assert after["params"]["thickness_mm"] == before_params["thickness_mm"]
    assert after["metrics"]["mass_kg"] == pytest.approx(round(after["metrics"]["volume_mm3"] * 2.70 / 1e6, 3))
    assert after["metrics"]["triangles"] != gen["metrics"]["triangles"] or after["metrics"]["volume_mm3"] != gen["metrics"]["volume_mm3"]

    # script PARAMS literal was rewritten surgically, rest of script preserved
    script = after["script"]
    assert '"size_mm": 160.0' in script and '"material": "6061-T6 铝合金"' in script
    assert script.startswith("from build123d import *\n\nPARAMS = {")
    assert "def build_part():" in script and "part = build_part()" in script
    assert script.endswith("\n")
    assert script.replace('"size_mm": 160.0', '"size_mm": 120.0').replace(
        ',\n    "material": "6061-T6 铝合金"', ""
    ) == gen["script"]

    # drawing/MBD/QA re-exported under the new revision with updated editable model
    qa = after["drawing_qa"]
    assert qa["publishable"] is True and qa["status"] == "passed" and qa["errors"] == []
    assert qa["revision"] == "B"
    # the drawing-number suffix is derived from geometry_sha256, so geometry edits change it
    assert qa["drawing_number"] != gen["drawing_qa"]["drawing_number"]
    assert qa["drawing_number"].startswith("VP-SQUARE_FLANGE-")
    assert qa["geometry_sha256"] != gen["drawing_qa"]["geometry_sha256"]
    assert after["drawing_edit"]["title_block"]["revision"] == "B"
    assert after["drawing_edit"]["title_block"]["material"] == "6061-T6 铝合金"
    assert after["drawing_edit"]["title_block"]["mass_kg"] == pytest.approx(after["metrics"]["mass_kg"])
    assert after["drawing_views"] != before_views  # larger part -> new scale/layout cells

    # source/model/retries stay from the task; one edit attempt appended
    assert after["source"] == gen["source"] and after["model"] == gen["model"]
    assert after["retries"] == gen["retries"]
    assert len(after["attempts"]) == len(gen["attempts"]) + 1
    last_attempt = after["attempts"][-1]
    assert last_attempt["source"] == "edit" and last_attempt["ok"] is True and last_attempt["error"] is None
    assert isinstance(last_attempt["duration_ms"], int)

    # final artifacts refreshed
    after_files = _final_bytes(client, after)
    assert after_files["stl"] != before_files["stl"] and after_files["step"] != before_files["step"]
    assert after_files["drawing_svg_url"] != before_files["drawing_svg_url"]
    dxf = client.get(after["drawing_dxf_url"]).text
    assert "6061-T6 铝合金" in dxf and "版本 B" in dxf
    mbd = client.get(after["mbd_url"]).json()
    assert mbd["traceability"]["revision"] == "B"
    assert mbd["material"]["id"] == "6061"

    # task DB updated; downstream stages cleared
    stored = _task_generate(client, task_id)
    assert stored["revision"] == "B" and stored["edit"]["kind"] == "cad"
    assert stored["script"] == after["script"]
    detail = client.get(f"/api/tasks/{task_id}").json()
    assert detail["prompt"] == PROMPT
    assert detail["generate"]["revision"] == "B"
    assert detail["process"] is None and detail["simulate"] is None
    assert client.get(f"/api/report/{task_id}").status_code == 409


# --------------------------------------------------------------------------- CAD params validation


def test_cad_params_edit_rejections_leave_task_untouched(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    before_files = _final_bytes(client, gen)

    def assert_unchanged():
        detail = client.get(f"/api/tasks/{task_id}").json()
        assert detail["generate"]["revision"] == "A"
        assert detail["generate"]["edit_history"] == []
        assert detail["generate"]["edit"] is None
        after_files = _final_bytes(client, detail["generate"])
        assert after_files == before_files

    # unknown parameter -> 422 listing editable keys
    response = _edit(client, task_id, {"kind": "cad", "params": {"bogus_key": 1}})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "bogus_key" in detail and "size_mm" in detail
    assert_unchanged()

    # shape is never editable through params
    response = _edit(client, task_id, {"kind": "cad", "params": {"shape": "plate"}})
    assert response.status_code == 422 and "shape" in response.json()["detail"]
    assert_unchanged()

    # non-JSON value (NaN / Infinity tokens) rejected
    for raw_body in (
        '{"kind": "cad", "params": {"size_mm": NaN}}',
        '{"kind": "cad", "params": {"assumptions": ["ok", Infinity]}}',
    ):
        response = client.post(
            f"/api/tasks/{task_id}/edit", content=raw_body, headers={"content-type": "application/json"},
        )
        assert response.status_code == 422, response.text[:300]
        detail = response.json()["detail"]
        text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
        assert "size_mm" in text or "assumptions" in text or "finite" in text.lower(), text
        assert_unchanged()

    # params + script together rejected
    response = _edit(client, task_id, {"kind": "cad", "params": {"size_mm": 130.0}, "script": fallbacks.FLANGE_SCRIPT})
    assert response.status_code == 422
    assert_unchanged()

    # nothing to change
    response = _edit(client, task_id, {"kind": "cad"})
    assert response.status_code == 422 and "没有需要应用的修改" in response.json()["detail"]
    response = _edit(client, task_id, {"kind": "cad", "params": {}})
    assert response.status_code == 422 and "没有需要应用的修改" in response.json()["detail"]

    # PARAMS is not a literal dict -> cannot patch, must use script editing
    settings = get_settings()
    init_db(settings.db_path)
    non_literal = "from build123d import *\n\nPARAMS = dict(shape='square_flange', size_mm=120.0)\n\npart = None\n"
    stored = dict(gen)
    stored["script"] = non_literal
    save_task_stage(settings.db_path, task_id, "generate", stored, "generated")
    response = _edit(client, task_id, {"kind": "cad", "params": {"size_mm": 150.0}})
    assert response.status_code == 422
    assert "PARAMS" in response.json()["detail"] and "脚本编辑" in response.json()["detail"]

    # material-only edit on a non-literal script must not silently diverge either
    response = _edit(client, task_id, {"kind": "cad", "material": "6061"})
    assert response.status_code == 422 and "PARAMS" in response.json()["detail"]


# --------------------------------------------------------------------------- CAD script edit


def test_cad_script_edit_rejects_bad_scripts_and_applies_valid_edit(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    before_files = _final_bytes(client, gen)

    for bad_script in (
        "from build123d import *\nPARAMS = {\npart = 1\n",  # syntax error
        "import os\nPARAMS = {}\npart = 1\n",  # forbidden import
    ):
        response = _edit(client, task_id, {"kind": "cad", "script": bad_script})
        assert response.status_code == 422
        assert "ScriptRejected" in response.json()["detail"]
        detail = client.get(f"/api/tasks/{task_id}").json()
        assert detail["generate"]["revision"] == "A" and detail["generate"]["script"] == gen["script"]
        assert detail["generate"]["edit_history"] == [] and detail["generate"]["edit"] is None
        assert _final_bytes(client, detail["generate"]) == before_files

    # runtime failure (worker CAD error) -> 422, still untouched
    runtime_bad = fallbacks.FLANGE_SCRIPT.replace("part = build_part()", "part = 1 / 0")
    response = _edit(client, task_id, {"kind": "cad", "script": runtime_bad})
    assert response.status_code == 422 and "ZeroDivisionError" in response.json()["detail"]
    assert client.get(f"/api/tasks/{task_id}").json()["generate"]["revision"] == "A"
    assert _final_bytes(client, client.get(f"/api/tasks/{task_id}").json()["generate"]) == before_files

    # valid script replacement: different size + user-edited assumptions flow through
    valid_script = fallbacks.FLANGE_SCRIPT.replace(
        '"size_mm": 120.0,',
        '"size_mm": 150.0,\n    "assumptions": ["手动编辑脚本：外形取150mm，厚度保持12mm。"],',
    ).replace("\r\n", "\n").rstrip() + "\n"
    response = _edit(client, task_id, {"kind": "cad", "script": valid_script})
    assert response.status_code == 200, response.text[:2000]
    after = response.json()
    assert after["revision"] == "B"
    assert after["script"] == valid_script
    assert after["params"]["size_mm"] == 150.0
    assert after["metrics"]["bbox_mm"] == pytest.approx([150.0, 150.0, 12.0], abs=1e-3)
    assert after["assumptions"] == ["手动编辑脚本：外形取150mm，厚度保持12mm。"]
    assert after["edit"]["kind"] == "cad"
    assert after["edit"]["changes"]["script_edited"] is True
    assert after["edit"]["changes"]["params_changed"]["size_mm"] == [120.0, 150.0]
    assert after["edit_history"][-1]["revision"] == "B"
    assert after["drawing_qa"]["publishable"] is True and after["drawing_qa"]["revision"] == "B"
    assert after["drawing_edit"]["title_block"]["revision"] == "B"
    stored = _task_generate(client, task_id)
    assert stored["revision"] == "B" and stored["script"] == valid_script


# --------------------------------------------------------------------------- drawing edit


def test_drawing_edit_overrides_flow_into_mbd_drawing_pdf_and_qa(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    before_files = _final_bytes(client, gen)
    before_drawing_number = gen["drawing_edit"]["title_block"]["drawing_number"]
    before_sha = gen["drawing_qa"]["geometry_sha256"]
    material_name = gen["material"]["name"]
    edit_date = (date.today() - timedelta(days=3)).isoformat()
    assert edit_date != gen["drawing_edit"]["title_block"]["date"]
    rough_id = gen["drawing_edit"]["roughness"][0]["id"]
    old_rough_value = gen["drawing_edit"]["roughness"][0]["value"]
    assert old_rough_value != "Ra1.6"
    gdt = {item["id"]: item for item in gen["drawing_edit"]["gdt"]}
    flat_id = next(i for i, item in gdt.items() if item["characteristic"] == "flatness")
    pos_id = next(i for i, item in gdt.items() if item["characteristic"] == "position")

    tech = _valid_tech_lines(material_name)
    tech[4] = "自定义技术要求：以基准 A 为装夹基准，锐边倒钝、去毛刺。"  # edited line
    response = _edit(client, task_id, {
        "kind": "drawing",
        "drawing": {
            "title_block": {
                "part_name": "测试法兰盘组件", "designer": "ZhangSan", "reviewer": "LiSi",
                "approver": "WangWu", "quantity": 3, "date": edit_date,
            },
            "tech_requirements": tech,
            "general_notes": {
                "roughness": "其余 Ra6.3", "linear_tolerance": "GB/T 1804-f", "geometric_tolerance": "GB/T 1184-K",
            },
            "roughness": [{"id": rough_id, "value": "Ra1.6"}],
            "gdt": [{"id": flat_id, "tolerance_text": "0.02"}, {"id": pos_id, "tolerance_text": "Ø0.25"}],
        },
    })
    assert response.status_code == 200, response.text[:2500]
    after = response.json()
    assert after["revision"] == "B"
    assert after["edit"]["kind"] == "drawing" and after["edit"]["revision"] == "B"
    changes = after["edit"]["changes"]
    assert changes["title_block"]["part_name"] == ["square_flange", "测试法兰盘组件"]
    assert changes["title_block"]["designer"] == ["Virtual Path AI-Fab", "ZhangSan"]
    assert changes["title_block"]["reviewer"] == ["—", "LiSi"]
    assert changes["title_block"]["approver"] == ["—", "WangWu"]
    assert changes["title_block"]["quantity"] == [1, 3]
    assert changes["title_block"]["date"] == [gen["drawing_edit"]["title_block"]["date"], edit_date]
    assert changes["tech_requirements_changed"] is True
    assert changes["general_notes"]["roughness"] == ["其余 Ra12.5", "其余 Ra6.3"]
    assert changes["general_notes"]["linear_tolerance"] == ["GB/T 1804-m", "GB/T 1804-f"]
    assert changes["roughness"][rough_id] == [old_rough_value, "Ra1.6"]
    assert changes["gdt"][flat_id] == ["0.05", "0.02"]
    assert changes["gdt"][pos_id] == ["Ø0.2", "Ø0.25"]
    assert after["edit_history"][0] == after["edit"]

    # geometry / material / drawing number stay identical; STL/STEP bytes identical
    assert after["drawing_qa"]["geometry_sha256"] == before_sha
    assert after["metrics"]["volume_mm3"] == gen["metrics"]["volume_mm3"]
    assert after["material"]["id"] == gen["material"]["id"]
    after_files = _final_bytes(client, after)
    assert after_files["stl"] == before_files["stl"] and after_files["step"] == before_files["step"]
    assert after["drawing_edit"]["title_block"]["drawing_number"] == before_drawing_number
    assert after["drawing_qa"]["publishable"] is True and after["drawing_qa"]["errors"] == []
    assert after["drawing_qa"]["revision"] == "B" and after["drawing_qa"]["status"] == "passed"

    # drawing_edit mirrors the edited model
    edit = after["drawing_edit"]
    tb = edit["title_block"]
    assert tb["part_name"] == "测试法兰盘组件" and tb["revision"] == "B"
    assert tb["designer"] == "ZhangSan" and tb["reviewer"] == "LiSi" and tb["approver"] == "WangWu"
    assert tb["quantity"] == 3 and tb["date"] == edit_date
    assert tb["material"] == material_name and tb["unit"] == "mm" and tb["projection"] == "first_angle"
    assert edit["tech_requirements"] == tech
    assert edit["general_notes"] == {
        "roughness": "其余 Ra6.3", "linear_tolerance": "GB/T 1804-f", "geometric_tolerance": "GB/T 1184-K",
    }
    assert {item["id"]: item["value"] for item in edit["roughness"]}[rough_id] == "Ra1.6"
    assert {item["id"]: item["tolerance_text"] for item in edit["gdt"]}[flat_id] == "0.02"
    assert {item["id"]: item["tolerance_text"] for item in edit["gdt"]}[pos_id] == "Ø0.25"
    assert edit["views"] == after["drawing_views"]

    # mbd.json contains the edited values + new revision/date/drawing number
    mbd = client.get(after["mbd_url"]).json()
    tr = mbd["traceability"]
    assert tr["revision"] == "B" and tr["generated_at"] == edit_date and tr["drawing_number"] == before_drawing_number
    assert tr["part_name"] == "测试法兰盘组件" and tr["shape"] == "square_flange"
    assert tr["designer"] == "ZhangSan" and tr["reviewer"] == "LiSi" and tr["approver"] == "WangWu"
    assert tr["quantity"] == 3
    pmi = mbd["pmi"]
    assert pmi["notes"] == tech
    assert pmi["general_notes"]["roughness"] == "其余 Ra6.3"
    assert pmi["general_notes"]["linear_tolerance"] == "GB/T 1804-f"
    assert {r["id"]: r["value"] for r in pmi["roughness"]}[rough_id] == "Ra1.6"
    assert {t["id"]: t["tolerance"] for t in pmi["gdt"]}[flat_id] == "0.02"
    assert {t["id"]: t["tolerance"] for t in pmi["gdt"]}[pos_id] == "Ø0.25"

    # SVG / DXF carry the edited text
    svg = client.get(after["drawing_svg_url"]).text
    dxf = client.get(after["drawing_dxf_url"]).text
    for needle in ("测试法兰盘组件", "ZhangSan", "LiSi", "WangWu", "其余 Ra6.3", "0.02", "Ø0.25", tech[4]):
        assert needle in svg, f"SVG missing {needle}"
    for needle in ("版本 B", "ZhangSan", "LiSi", "WangWu", "其余 Ra6.3"):
        assert needle in dxf, f"DXF missing {needle}"
    # PDF was re-rendered from the same primitives (valid, changed, contains the ASCII designer)
    pdf = after_files["drawing_pdf_url"]
    assert pdf.startswith(b"%PDF") and pdf != before_files["drawing_pdf_url"]
    assert b"ZhangSan" in _pdf_stream_text(pdf)

    # QA full report matches
    qa_full = client.get(after["drawing_qa_url"]).json()
    assert qa_full["gate"]["publishable"] is True and qa_full["errors"] == []
    assert qa_full["revision"] == "B"
    assert next(c for c in qa_full["checks"] if c["id"] == "TITLE-BLOCK")["status"] == "pass"

    # downstream stages cleared; task payload updated
    detail = client.get(f"/api/tasks/{task_id}").json()
    assert detail["generate"]["revision"] == "B" and detail["generate"]["drawing_edit"]["title_block"]["designer"] == "ZhangSan"
    assert detail["process"] is None and detail["simulate"] is None

    # a second drawing edit preserves the previous custom title block / tech / notes and bumps C
    response = _edit(client, task_id, {"kind": "drawing", "drawing": {"gdt": [{"id": flat_id, "tolerance_text": "0.03"}]}})
    assert response.status_code == 200, response.text[:2000]
    second = response.json()
    assert second["revision"] == "C" and len(second["edit_history"]) == 2
    assert second["drawing_edit"]["title_block"]["designer"] == "ZhangSan"
    assert second["drawing_edit"]["title_block"]["part_name"] == "测试法兰盘组件"
    assert second["drawing_edit"]["tech_requirements"] == tech
    assert second["drawing_edit"]["general_notes"]["roughness"] == "其余 Ra6.3"
    assert {item["id"]: item["tolerance_text"] for item in second["drawing_edit"]["gdt"]}[flat_id] == "0.03"
    assert second["edit"]["changes"]["gdt"] == {flat_id: ["0.02", "0.03"]}
    assert second["edit"]["changes"]["title_block"] == {} and second["edit"]["changes"]["tech_requirements_changed"] is False
    assert second["drawing_qa"]["publishable"] is True and second["drawing_qa"]["revision"] == "C"
    mbd2 = client.get(second["mbd_url"]).json()
    assert mbd2["traceability"]["designer"] == "ZhangSan" and mbd2["traceability"]["revision"] == "C"


def test_drawing_edit_rejections_are_transactional(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    before_files = _final_bytes(client, gen)
    before_edit = gen["drawing_edit"]
    rough_id = before_edit["roughness"][0]["id"]

    def assert_unchanged():
        detail = client.get(f"/api/tasks/{task_id}").json()
        assert detail["generate"]["revision"] == "A"
        assert detail["generate"]["edit_history"] == [] and detail["generate"]["edit"] is None
        assert detail["generate"]["drawing_edit"] == before_edit
        assert _final_bytes(client, detail["generate"]) == before_files

    # QA-gate failure: tech requirements lose GB/T 1804 -> worker QA blocks -> 422, final untouched
    bad_tech = [line.replace("GB/T 1804", "GB/T XXXX") for line in before_edit["tech_requirements"]]
    response = _edit(client, task_id, {"kind": "drawing", "drawing": {"tech_requirements": bad_tech}})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "QA" in detail and "GB/T 1804" in detail
    assert_unchanged()

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    gdt = {item["id"]: item for item in before_edit["gdt"]}
    flat_id = next(i for i, item in gdt.items() if item["characteristic"] == "flatness")
    pos_id = next(i for i, item in gdt.items() if item["characteristic"] == "position")
    server_rejections = [
        ({"title_block": {"date": tomorrow}}, "日期"),
        ({"title_block": {"date": "2026-02-30"}}, "日期"),
        ({"title_block": {"date": "1999-01-01"}}, "日期"),
        ({"title_block": {"quantity": 0}}, "quantity"),
        ({"title_block": {"quantity": 1000}}, "quantity"),
        ({"title_block": {"quantity": 2.5}}, "quantity"),
        ({"title_block": {"material": "6061"}}, "material"),
        ({"title_block": {"drawing_number": "VP-X"}}, "drawing_number"),
        ({"title_block": {"designer": "   "}}, "designer"),
        ({"title_block": {"part_name": "x" * 61}}, "part_name"),
        ({"tech_requirements": []}, "tech_requirements"),
        ({"tech_requirements": ["a"] * 11}, "tech_requirements"),
        ({"tech_requirements": ["ok", "   "]}, "tech_requirements"),
        ({"tech_requirements": ["x" * 301]}, "tech_requirements"),
        ({"general_notes": {"foo": "bar"}}, "general_notes"),
        ({"general_notes": {"roughness": "其余 Ra99"}}, "Ra"),
        ({"general_notes": {"roughness": "其余 Ra"}}, "Ra"),
        ({"general_notes": {"linear_tolerance": ""}}, "linear_tolerance"),
        ({"roughness": [{"id": rough_id, "value": "Ra2.0"}]}, "Ra2.0"),
        ({"roughness": [{"id": "R-999", "value": "Ra1.6"}]}, "R-999"),
        ({"gdt": [{"id": "T-999", "tolerance_text": "0.05"}]}, "T-999"),
        ({"gdt": [{"id": flat_id, "tolerance_text": "-0.05"}]}, "tolerance_text"),
        ({"gdt": [{"id": flat_id, "tolerance_text": "0.0005"}]}, "0.0005"),
        ({"gdt": [{"id": flat_id, "tolerance_text": "abc"}]}, "tolerance_text"),
        ({"gdt": [{"id": pos_id, "tolerance_text": "Ø0.2"}, {"id": flat_id, "tolerance_text": "Ø0.05"}]}, "Ø 前缀"),
        ({"unknown_section": {}}, "unknown_section"),
        ({}, "没有需要应用的修改"),
    ]

    for drawing_override, needle in server_rejections:
        response = _edit(client, task_id, {"kind": "drawing", "drawing": drawing_override})
        assert response.status_code == 422, (drawing_override, response.status_code, response.text[:300])
        assert needle in response.json()["detail"], (drawing_override, response.json()["detail"])
        assert_unchanged()

    # missing body key behaves like an empty override
    response = _edit(client, task_id, {"kind": "drawing"})
    assert response.status_code == 422 and "没有需要应用的修改" in response.json()["detail"]
    assert_unchanged()


# --------------------------------------------------------------------------- edit endpoint errors


def test_edit_endpoint_unknown_task_and_task_without_generate(client):
    response = _edit(client, "tsk_missing", {"kind": "cad", "params": {"size_mm": 130.0}})
    assert response.status_code == 404 and response.json() == {"detail": "task not found"}

    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    task = create_task(settings.db_path, "只有提示词")
    for payload in (
        {"kind": "cad", "params": {"size_mm": 130.0}},
        {"kind": "drawing", "drawing": {"title_block": {"designer": "张三"}}},
    ):
        response = _edit(client, task["id"], payload)
        assert response.status_code == 409
        assert "可编辑" in response.json()["detail"] and "CAD" in response.json()["detail"]


# --------------------------------------------------------------------------- line-validation gate


def test_process_and_simulate_require_passed_drawing_qa(client):
    gen = _generate(client)
    task_id = gen["task_id"]
    plan = client.post("/api/process", json={"params": gen["params"], "task_id": task_id})
    assert plan.status_code == 200
    steps = plan.json()["steps"]
    sim = client.post("/api/simulate", json={"steps": steps, "workpieces": 5, "task_id": task_id})
    assert sim.status_code == 200

    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    stored = _task_generate(client, task_id)

    # blocked tasks: QA publishable False / drawing_error set / no generate / quality missing
    blocked_qa = dict(stored, drawing_qa={**stored["drawing_qa"], "publishable": False, "status": "failed"})
    blocked_error = dict(stored, drawing_error="QA 门禁未通过，已阻止发布：X")
    blocked_missing_qa = {k: v for k, v in stored.items() if k not in ("drawing_qa", "drawing_error")}
    for index, payload in enumerate((blocked_qa, blocked_error, blocked_missing_qa)):
        blocked_task = create_task(settings.db_path, PROMPT)["id"]
        save_task_stage(settings.db_path, blocked_task, "generate", payload, "generated")
        process_resp = client.post("/api/process", json={"params": gen["params"], "task_id": blocked_task})
        assert process_resp.status_code == 409, process_resp.text
        assert process_resp.json()["detail"] == (
            "CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放"
        )
        assert "QA" in process_resp.json()["detail"]
        sim_resp = client.post("/api/simulate", json={"steps": steps, "workpieces": 5, "task_id": blocked_task})
        assert sim_resp.status_code == 409 and "QA" in sim_resp.json()["detail"]

    # task without any generate payload
    empty_task = create_task(settings.db_path, "未生成")["id"]
    assert client.post("/api/process", json={"params": {}, "task_id": empty_task}).status_code == 409
    assert client.post(
        "/api/simulate", json={"steps": steps, "workpieces": 3, "task_id": empty_task},
    ).status_code == 409

    # unknown task_id keeps the existing 404 behaviour
    assert client.post("/api/process", json={"params": {}, "task_id": "tsk_missing"}).status_code == 404
    assert client.post(
        "/api/simulate", json={"steps": steps, "task_id": "tsk_missing"},
    ).status_code == 404

    # stateless calls without task_id stay allowed (direct API usage)
    free_plan = client.post("/api/process", json={"params": {"center_bore_d_mm": 20.0}})
    assert free_plan.status_code == 200
    free_sim = client.post("/api/simulate", json={"steps": free_plan.json()["steps"], "workpieces": 3})
    assert free_sim.status_code == 200

    # after a successful drawing/cad edit the gate stays satisfied (revision bump, QA passed)
    edited = _edit(client, task_id, {"kind": "drawing", "drawing": {"title_block": {"designer": "QA Gate"}}})
    assert edited.status_code == 200
    assert client.post("/api/process", json={"params": gen["params"], "task_id": task_id}).status_code == 200
