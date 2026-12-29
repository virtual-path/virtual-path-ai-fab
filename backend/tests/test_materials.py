from __future__ import annotations

import pytest

from app.materials import (
    DEFAULT_MATERIAL_ID,
    MATERIALS,
    estimate_mass_kg,
    get_material,
    list_materials,
    resolve_material,
)

EXPECTED_NAMES = {
    "45": "45钢",
    "40cr": "40Cr",
    "q235": "Q235B",
    "6061": "6061-T6 铝合金",
    "7075": "7075-T6 铝合金",
    "304": "304 不锈钢",
    "316l": "316L 不锈钢",
    "h62": "H62 黄铜",
    "qt500": "QT500-7 球墨铸铁",
    "20crmnti": "20CrMnTi",
}
SPEC_KEYS = {
    "id", "name", "category", "standard", "density_g_cm3",
    "heat_treatment", "hardness", "surface_treatment",
}


def test_material_table_has_ten_unique_specs():
    assert DEFAULT_MATERIAL_ID == "45"
    assert len(MATERIALS) == 10
    ids = [spec["id"] for spec in MATERIALS]
    assert len(set(ids)) == 10
    assert ids == list(EXPECTED_NAMES)
    assert {spec["id"]: spec["name"] for spec in MATERIALS} == EXPECTED_NAMES
    for spec in MATERIALS:
        assert set(spec) == SPEC_KEYS, spec["id"]
        assert isinstance(spec["density_g_cm3"], (int, float)) and spec["density_g_cm3"] > 0
        for key in ("name", "category", "standard", "heat_treatment", "hardness", "surface_treatment"):
            assert isinstance(spec[key], str) and spec[key].strip(), (spec["id"], key)
        assert spec["standard"].startswith("GB/T ")


def test_material_specs_are_domain_appropriate():
    by_id = {spec["id"]: spec for spec in MATERIALS}
    for steel_id in ("45", "40cr"):
        assert "调质" in by_id[steel_id]["heat_treatment"]
        assert "HBW" in by_id[steel_id]["hardness"]
    assert "渗碳" in by_id["20crmnti"]["heat_treatment"]
    assert "58-62 HRC" == by_id["20crmnti"]["hardness"]
    assert "不热处理" in by_id["q235"]["heat_treatment"]
    assert by_id["q235"]["hardness"] == "—"
    for alu in ("6061", "7075"):
        assert "T6" in by_id[alu]["heat_treatment"]
        assert "阳极氧化" in by_id[alu]["surface_treatment"]
    for stainless in ("304", "316l"):
        assert "固溶" in by_id[stainless]["heat_treatment"]
        assert "钝化" in by_id[stainless]["surface_treatment"]
    assert "黄铜" in by_id["h62"]["category"]
    assert "球墨铸铁" in by_id["qt500"]["category"]
    assert by_id["6061"]["density_g_cm3"] == pytest.approx(2.70)
    assert by_id["45"]["density_g_cm3"] == pytest.approx(7.85)


def test_list_materials_returns_copies():
    listed = list_materials()
    assert [spec["id"] for spec in listed] == list(EXPECTED_NAMES)
    listed[0]["name"] = "mutated"
    assert MATERIALS[0]["name"] == "45钢"


@pytest.mark.parametrize(
    "prompt, expected",
    [
        ("铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm", "6061"),
        ("铝合金支架", "6061"),
        ("航空铝支架", "7075"),
        ("7075 铝板", "7075"),
        ("轴承座，底座 120×40×12mm，中心孔径 30mm", None),
        ("方形法兰盘，中心孔30mm，四角4个M8安装孔", None),
        ("方形法兰盘，中心孔300mm，四角40个M8安装孔", None),
        ("304 不锈钢板", "304"),
        ("304 不锈钢法兰", "304"),
        ("316L 不锈钢支架", "316l"),
        ("316L", "316l"),
        ("316 不锈钢", "316l"),
        ("40Cr 轴", "40cr"),
        ("45钢 阶梯轴", "45"),
        ("45# 圆钢", "45"),
        ("45号钢法兰", "45"),
        ("阶梯轴，总长 120mm，45号钢，带键槽", "45"),
        ("Q235 钢板 t=6", "q235"),
        ("Q235B 支架", "q235"),
        ("碳钢底座", "q235"),
        ("H62 黄铜套", "h62"),
        ("黄铜垫片", "h62"),
        ("铜套", "h62"),
        ("QT500-7 轴承座", "qt500"),
        ("球墨铸铁壳体", "qt500"),
        ("铸铁底座", "qt500"),
        ("20CrMnTi 齿轮轴", "20crmnti"),
        ("渗碳钢齿轮", "20crmnti"),
        ("零件长 304mm 宽 45mm", None),
        ("长 316 mm 的支架", None),
        ("6061-T6 aluminum plate", "6061"),
        ("7075 aluminium bracket", "7075"),
        ("316 stainless bracket", "316l"),
        ("stainless steel bracket", "304"),
        ("18-8 stainless part", "304"),
        ("carbon steel plate", "q235"),
        ("brass bushing", "h62"),
        ("cast iron housing", "qt500"),
        ("40Cr steel shaft", "40cr"),
        ("45 steel shaft", "45"),
        ("unspecified part", None),
    ],
)
def test_detect_material_from_prompt(prompt, expected):
    resolved = resolve_material(None, prompt)
    if expected is None:
        assert resolved["id"] == "45" and resolved["source"] == "default", (prompt, resolved["id"], resolved["source"])
    else:
        assert resolved["id"] == expected and resolved["source"] == "detected", (prompt, resolved["id"], resolved["source"])


@pytest.mark.parametrize(
    "selected, expected_id, expected_source",
    [
        ("45", "45", "selected"),
        ("45钢", "45", "selected"),
        ("45#", "45", "selected"),
        ("40Cr", "40cr", "selected"),
        ("q235", "q235", "selected"),
        ("6061", "6061", "selected"),
        ("6061-T6 铝合金", "6061", "selected"),
        ("7075", "7075", "selected"),
        ("航空铝", "7075", "selected"),
        ("304", "304", "selected"),
        ("316L", "316l", "selected"),
        ("316l", "316l", "selected"),
        ("H62", "h62", "selected"),
        ("黄铜", "h62", "selected"),
        ("QT500", "qt500", "selected"),
        ("20CrMnTi", "20crmnti", "selected"),
    ],
)
def test_selected_material_accepts_id_name_and_alias(selected, expected_id, expected_source):
    resolved = resolve_material(selected, "304 不锈钢支架")  # explicit selection beats prompt detection
    assert resolved["id"] == expected_id
    assert resolved["name"] == EXPECTED_NAMES[expected_id]
    assert resolved["source"] == expected_source
    assert set(resolved) == SPEC_KEYS | {"source"}


def test_selected_overrides_prompt_and_unknown_falls_back_to_detection():
    assert resolve_material("6061", "304 不锈钢板")["id"] == "6061"
    assert resolve_material("6061", "304 不锈钢板")["source"] == "selected"
    # unknown / empty selection falls through to prompt detection
    detected = resolve_material("unobtainium", "40Cr 轴")
    assert detected["id"] == "40cr" and detected["source"] == "detected"
    detected = resolve_material("", "铝制散热器")
    assert detected["id"] == "6061" and detected["source"] == "detected"
    assert resolve_material(None, "铝制散热器")["id"] == "6061"
    # unknown selection + no material in the prompt -> default 45 steel
    default = resolve_material("unobtainium", "轴承座，底座 120×40×12mm")
    assert default["id"] == "45" and default["name"] == "45钢" and default["source"] == "default"
    default = resolve_material(None, "方形法兰盘，中心孔300mm，四角40个M8安装孔")
    assert default["id"] == "45" and default["source"] == "default"


def test_get_material_lookup():
    assert get_material("45")["name"] == "45钢"
    assert get_material("316L")["id"] == "316l"
    assert get_material("45钢")["id"] == "45"
    assert get_material("铝")["id"] == "6061"
    assert get_material("unknown-material") is None
    assert get_material(None) is None
    assert get_material("  ") is None
    spec = get_material("6061")
    assert spec is not None and spec["density_g_cm3"] == pytest.approx(2.70)
    spec["name"] = "mutated"
    assert get_material("6061")["name"] == "6061-T6 铝合金"


def test_estimate_mass_kg():
    # 1 litre of steel (1e6 mm^3) at 7.85 g/cm^3 weighs 7.85 kg
    assert estimate_mass_kg(1_000_000, 7.85) == pytest.approx(7.85)
    assert estimate_mass_kg(60635.0, 7.85) == pytest.approx(0.476)
    assert estimate_mass_kg(1000.0, 2.70) == pytest.approx(0.003)
    assert estimate_mass_kg(0, 7.85) == 0.0
    assert estimate_mass_kg(None, 7.85) is None
    assert estimate_mass_kg(1000.0, None) is None
    assert estimate_mass_kg(-5.0, 7.85) is None
    assert estimate_mass_kg(1000.0, 0) is None
    assert estimate_mass_kg(True, 7.85) is None
    assert estimate_mass_kg("bad", 7.85) is None
