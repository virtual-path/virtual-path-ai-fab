from __future__ import annotations

import pytest

from app.process.generator import classify_family, derive_features, generate_process
from app.process.templates import template_for

FLANGE_PARAMS = {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
}


def test_flange_maps_to_four_station_chain():
    plan = generate_process(FLANGE_PARAMS)
    assert [step["op"] for step in plan["steps"]] == ["mill", "drill", "deburr", "inspect"]
    assert [step["station"] for step in plan["steps"]] == ["S1", "S2", "S3", "S4"]
    drill = plan["steps"][1]
    assert "5 hole" in drill["description"]
    assert "Ø30" in drill["description"] and "M8" in drill["description"]
    assert "rejected at S4" in plan["steps"][3]["description"]
    assert "4 stations" in plan["summary"]
    assert len(plan["rules"]) == 4


def test_no_holes_skips_drill_and_renumbers():
    plan = generate_process({"shape": "blank", "size_mm": 50.0})
    assert [step["op"] for step in plan["steps"]] == ["mill", "deburr", "inspect"]
    assert [step["station"] for step in plan["steps"]] == ["S1", "S2", "S3"]
    assert any("drill skipped" in rule for rule in plan["rules"])


def test_empty_params_still_plans_a_chain():
    plan = generate_process({})
    assert [step["op"] for step in plan["steps"]] == ["mill", "deburr", "inspect"]
    assert all(step["station"].startswith("S") for step in plan["steps"])


def test_derive_features_handles_generic_hole_keys():
    features = derive_features({"inner_diameter_mm": 20, "hole_count": 3, "hole_d_mm": 6.5})
    assert features["total_holes"] == 4
    labels = [group["label"] for group in features["hole_groups"]]
    assert "centre bore" in labels and "mounting holes" in labels


def test_derive_features_ignores_invalid_values():
    features = derive_features({"center_bore_d_mm": "abc", "corner_hole_count": -2, "hole_count": True})
    assert features["total_holes"] == 0


def test_derive_features_handles_llm_variant_hole_names():
    # Naming variant produced by live LLMs (observed with Doubao): mounting_hole_count etc.
    params = {
        "shape": "square_flange",
        "plate_width_mm": 100.0,
        "plate_height_mm": 100.0,
        "plate_thickness_mm": 12.0,
        "center_bore_d_mm": 30.0,
        "mounting_hole_count": 4,
        "mounting_thread": "M8",
        "mounting_hole_d_mm": 9.0,
        "mounting_hole_inset_mm": 15.0,
    }
    features = derive_features(params)
    assert features["total_holes"] == 5
    labels = [group["label"] for group in features["hole_groups"]]
    assert "centre bore" in labels
    assert any("M8" in label and "mounting holes" in label for label in labels)
    plan = generate_process(params)
    assert "5 hole" in plan["steps"][1]["description"]
    assert "Ø30" in plan["steps"][1]["description"] and "M8" in plan["steps"][1]["description"]
    assert "rejected at S4" in plan["steps"][3]["description"]


def test_generic_hole_count_is_ignored_when_prefixed_families_exist():
    # A total count plus an explicit corner family must not double count the corner holes twice.
    features = derive_features({"center_bore_d_mm": 30.0, "corner_hole_count": 4, "hole_count": 5})
    assert features["total_holes"] == 5


# --------------------------------------------------------------------------- feature extraction robustness

BRACKET_PARAMS = {
    "shape": "l_bracket",
    "base_length_mm": 80.0,
    "base_width_mm": 60.0,
    "thickness_mm": 8.0,
    "upright_height_mm": 50.0,
    "mount_hole_count": 2,
    "mount_hole_diameter_mm": 6.5,
    "hole_inset_mm": 12.0,
}


def test_derive_features_understands_mount_hole_diameter_naming():
    features = derive_features(BRACKET_PARAMS)
    assert features["total_holes"] == 2
    group = features["hole_groups"][0]
    assert group["count"] == 2
    assert group["diameter_mm"] == 6.5
    assert group["label"] == "mounting holes"
    assert features["shape"] == "l_bracket"
    plan = generate_process(BRACKET_PARAMS)
    assert [step["op"] for step in plan["steps"]] == ["mill", "drill", "deburr", "inspect"]
    assert "Drill 2 hole(s)" in plan["steps"][1]["description"]
    assert "Ø6.5" in plan["steps"][1]["description"]


@pytest.mark.parametrize(
    "params, expected_count",
    [
        ({"mounting_hole_count": 4}, 4),
        ({"mounting_holes_count": 4}, 4),
        ({"mount_hole_count": 2}, 2),
        ({"hole_num": 3}, 3),
        ({"hole_qty": 6}, 6),
        ({"hole_number": 5}, 5),
        ({"num_mounting_holes": 2}, 2),
        ({"mounting_holes_total": 2, "mounting_holes_total_count": 2}, 2),
        ({"holes_total_count": 4}, 4),
        ({"mounting_holes": ["a", "b", "c"]}, 3),
        ({"holes": [{"x": 1}, {"x": 2}, {"x": 3}, {"x": 4}]}, 4),
        ({"mount_hole_locations": [(1, 2), (3, 4)]}, 2),
        ({"mounting_holes": ["a", "b"], "mounting_hole_count": 2}, 2),
    ],
)
def test_derive_features_count_key_and_list_variants(params, expected_count):
    features = derive_features(params)
    assert features["total_holes"] == expected_count
    assert features["hole_groups"][0]["count"] == expected_count


@pytest.mark.parametrize(
    "params, expected_count, expected_diameter",
    [
        ({"mount_hole_count": 2, "mount_hole_diameter_mm": 6.5}, 2, 6.5),
        ({"mounting_hole_count": 2, "mounting_hole_dia": 8.4}, 2, 8.4),
        ({"mounting_holes": ["a", "b"], "mounting_hole_d_mm": 5.0}, 2, 5.0),
        ({"mounting_holes": ["a", "b"], "mount_hole_d": 4.2}, 2, 4.2),
        ({"hole_count": 3, "hole_d_mm": 6.5}, 3, 6.5),
        ({"mount_hole_count": 2, "hole_diameter_mm": 7.0}, 2, 7.0),  # single family tolerates generic key
        ({"mounting_holes": ["a", "b"], "mounting_hole_spec": "M6", "mounting_hole_diameter_mm": 6.4}, 2, 6.4),
    ],
)
def test_derive_features_diameter_key_variants(params, expected_count, expected_diameter):
    features = derive_features(params)
    assert features["total_holes"] == expected_count
    assert features["hole_groups"][0]["diameter_mm"] == expected_diameter


def test_derive_features_ignores_diameter_lists_and_bore_named_hole():
    # `hole_diameters: [...]` is a dimension list, not a list of holes.
    features = derive_features({"holes": [], "hole_diameters": [6.5, 6.5]})
    assert features["total_holes"] == 0
    # A centre bore named `center_hole_d_mm` is not double-counted as a mounting hole.
    features = derive_features({"center_hole_d_mm": 30.0, "mounting_holes": ["a", "b"]})
    assert features["total_holes"] == 3
    labels = [group["label"] for group in features["hole_groups"]]
    assert labels == ["centre bore", "mounting holes"]


# --------------------------------------------------------------------------- families & equipment

BUSHING_PARAMS = {
    "shape": "bushing",
    "outer_d_mm": 50.0,
    "inner_d_mm": 25.0,
    "length_mm": 40.0,
}

STEEL_SHAFT_PARAMS = {
    "shape": "stepped_shaft",
    "total_length_mm": 120.0,
    "end_d_mm": 20.0,
    "mid_d_mm": 30.0,
    "mid_length_mm": 60.0,
    "keyway_width_mm": 6.0,
    "keyway_depth_mm": 3.0,
    "keyway_length_mm": 36.0,
}

HEAT_SINK_PARAMS = {
    "shape": "heat_sink",
    "base_length_mm": 100.0,
    "base_width_mm": 80.0,
    "base_thickness_mm": 6.0,
    "fin_count": 20,
    "fin_height_mm": 30.0,
    "fin_thickness_mm": 2.0,
}

BEARING_BLOCK_PARAMS = {
    "shape": "bearing_block",
    "base_length_mm": 120.0,
    "base_width_mm": 40.0,
    "base_thickness_mm": 12.0,
    "housing_od_mm": 60.0,
    "housing_length_mm": 44.0,
    "bore_d_mm": 30.0,
    "mount_hole_count": 2,
    "mount_hole_spec": "M10",
    "mount_hole_d_mm": 10.5,
    "mount_hole_inset_mm": 14.0,
}


def test_flange_stays_prismatic_with_unchanged_chain():
    plan = generate_process(FLANGE_PARAMS)
    assert plan["family"] == "prismatic"
    assert plan["family_label"] == "棱柱件 · 立式加工中心单元"
    assert [step["op"] for step in plan["steps"]] == ["mill", "drill", "deburr", "inspect"]
    assert [step["name"] for step in plan["steps"]] == ["Face milling", "Drilling", "Deburring", "Vision inspection"]
    assert plan["summary"] == "Face milling -> Drilling -> Deburring -> Vision inspection (4 stations)"
    assert plan["rules"] == [
        "blank geometry -> mill (S1)",
        "hole features (5) -> drill (S2)",
        "machined edges -> deburr (S3)",
        "final quality gate -> inspect (S4, NG scrap rate 8%)",
    ]
    equipment = [step["equipment"] for step in plan["steps"]]
    assert equipment == [
        {"name": "CNC Machining Center", "model_id": "eq.cnc.mill@1.0.0"},
        {"name": "Radial Drilling Machine", "model_id": "eq.drill.radial@1.0.0"},
        {"name": "Deburring Bench", "model_id": "eq.deburr.bench@1.0.0"},
        {"name": "Vision Inspection Station", "model_id": "eq.vision.inspect@1.0.0"},
    ]
    # Existing step fields are still present alongside `equipment`.
    for step in plan["steps"]:
        assert {"op", "station", "name", "description", "equipment"} <= set(step)


def test_templates_keep_existing_numbers_and_add_lathe_and_boring():
    mill, drill, deburr, inspect = (template_for(op) for op in ("mill", "drill", "deburr", "inspect"))
    assert mill["model_id"] == "eq.cnc.mill@1.0.0"
    assert mill["cycle_time"] == {"dist": "triangular", "min": 55.0, "mode": 65.0, "max": 80.0}
    assert drill["model_id"] == "eq.drill.radial@1.0.0"
    assert drill["cycle_time"] == {"dist": "triangular", "min": 35.0, "mode": 42.0, "max": 55.0}
    assert deburr["model_id"] == "eq.deburr.bench@1.0.0"
    assert deburr["cycle_time"] == {"dist": "constant", "value": 12.0}
    assert inspect["model_id"] == "eq.vision.inspect@1.0.0"
    assert inspect["cycle_time"] == {"dist": "constant", "value": 8.0}
    assert inspect["scrap_rate"] == pytest.approx(0.08)
    assert mill["equipment_name"] == "CNC Machining Center"
    assert drill["equipment_name"] == "Radial Drilling Machine"
    assert deburr["equipment_name"] == "Deburring Bench"
    assert inspect["equipment_name"] == "Vision Inspection Station"

    turn = template_for("turn")
    assert turn["name"] == "CNC turning"
    assert turn["model_id"] == "eq.cnc.lathe@1.5.0"
    assert turn["equipment_name"] == "CNC Lathe"
    assert turn["cycle_time"] == {"dist": "triangular", "min": 42.0, "mode": 52.0, "max": 66.0}
    assert turn["scrap_rate"] == 0.0
    assert turn["footprint"] == [2600.0, 1800.0] and turn["clearance"] == 800.0
    assert turn["buffer_in"] == 4 and turn["buffer_out"] == 4

    bore = template_for("bore")
    assert bore["name"] == "Boring"
    assert bore["model_id"] == "eq.cnc.bore@1.0.0"
    assert bore["equipment_name"] == "CNC Boring Unit"
    assert bore["cycle_time"] == {"dist": "triangular", "min": 22.0, "mode": 28.0, "max": 36.0}
    assert bore["scrap_rate"] == 0.0
    assert bore["footprint"] == [2600.0, 1800.0] and bore["clearance"] == 800.0
    assert bore["buffer_in"] == 4 and bore["buffer_out"] == 4


def test_bushing_maps_to_rotational_turn_bore_chain():
    plan = generate_process(BUSHING_PARAMS)
    assert plan["family"] == "rotational"
    assert plan["family_label"] == "回转体 · 数控车削单元"
    assert [step["op"] for step in plan["steps"]] == ["turn", "bore", "deburr", "inspect"]
    assert [step["name"] for step in plan["steps"]] == ["CNC turning", "Boring", "Deburring", "Vision inspection"]
    assert [step["station"] for step in plan["steps"]] == ["S1", "S2", "S3", "S4"]
    assert [step["equipment"]["name"] for step in plan["steps"]] == [
        "CNC Lathe", "CNC Boring Unit", "Deburring Bench", "Vision Inspection Station",
    ]
    assert [step["equipment"]["model_id"] for step in plan["steps"]] == [
        "eq.cnc.lathe@1.5.0", "eq.cnc.bore@1.0.0", "eq.deburr.bench@1.0.0", "eq.vision.inspect@1.0.0",
    ]
    assert "Ø25" in plan["steps"][1]["description"]
    assert "rejected at S4" in plan["steps"][3]["description"]
    assert "4 stations" in plan["summary"]
    assert plan["rules"][0].startswith("rotational geometry -> turn (S1)")
    assert "bore feature (1) -> bore (S2)" in plan["rules"]


def test_stepped_shaft_turns_without_bore_or_drill():
    plan = generate_process(STEEL_SHAFT_PARAMS)
    assert plan["family"] == "rotational"
    assert [step["op"] for step in plan["steps"]] == ["turn", "deburr", "inspect"]
    assert [step["station"] for step in plan["steps"]] == ["S1", "S2", "S3"]
    assert any("bore/drill skipped" in rule for rule in plan["rules"])
    assert "3 stations" in plan["summary"]


def test_heat_sink_maps_to_prismatic_chain_without_holes():
    plan = generate_process(HEAT_SINK_PARAMS)
    assert plan["family"] == "prismatic"
    assert [step["op"] for step in plan["steps"]] == ["mill", "deburr", "inspect"]
    assert [step["equipment"]["name"] for step in plan["steps"]] == [
        "CNC Machining Center", "Deburring Bench", "Vision Inspection Station",
    ]
    assert any("drill skipped" in rule for rule in plan["rules"])


def test_bearing_block_is_prismatic_with_drilled_bore_and_mount_holes():
    plan = generate_process(BEARING_BLOCK_PARAMS)
    assert plan["family"] == "prismatic"
    assert [step["op"] for step in plan["steps"]] == ["mill", "drill", "deburr", "inspect"]
    drill = plan["steps"][1]
    assert "Drill 3 hole(s)" in drill["description"]
    assert "Ø30" in drill["description"] and "M10" in drill["description"] and "Ø10.5" in drill["description"]


def test_rotational_with_other_holes_but_no_bore_uses_drill():
    params = {"shape": "shaft", "shaft_d_mm": 25.0, "length_mm": 90.0, "cross_hole_count": 1, "cross_hole_d_mm": 6.0}
    plan = generate_process(params)
    assert plan["family"] == "rotational"
    assert [step["op"] for step in plan["steps"]] == ["turn", "drill", "deburr", "inspect"]
    assert "Drill 1 hole(s)" in plan["steps"][1]["description"] and "Ø6" in plan["steps"][1]["description"]


def test_rotational_bore_wins_over_extra_holes():
    params = {
        "shape": "flanged_bushing",
        "flange_d_mm": 72.0,
        "flange_t_mm": 10.0,
        "boss_d_mm": 38.0,
        "boss_length_mm": 30.0,
        "bore_d_mm": 20.0,
        "bolt_hole_count": 6,
        "bolt_hole_d_mm": 6.6,
    }
    plan = generate_process(params)
    assert plan["family"] == "rotational"
    assert [step["op"] for step in plan["steps"]] == ["turn", "bore", "deburr", "inspect"]
    assert "Ø20" in plan["steps"][1]["description"]


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"shape": "bushing"}, "rotational"),
        ({"shape": "sleeve"}, "rotational"),
        ({"shape": "stepped_shaft"}, "rotational"),
        ({"shape": "o_ring"}, "rotational"),
        ({"shape": "cylinder_pin"}, "rotational"),
        ({"shape": "disc"}, "rotational"),
        ({"shape": "disk"}, "rotational"),
        ({"shape": "coupling"}, "rotational"),
        ({"shape": "pin"}, "rotational"),
        ({"shape": "阶梯轴"}, "rotational"),
        ({"shape": "轴套"}, "rotational"),
        ({"shape": "圆环"}, "rotational"),
        ({"shape": "圆柱销"}, "rotational"),
        ({"shape": "part", "outer_d_mm": 40.0}, "rotational"),
        ({"shape": "part", "outer_diameter_mm": 40.0}, "rotational"),
        ({"shape": "part", "od_mm": 40.0}, "rotational"),
        ({"shape": "part", "shaft_d_mm": 20.0}, "rotational"),
        ({"shape": "part", "mid_d_mm": 30.0}, "rotational"),
        ({"shape": "part", "end_d_mm": 20.0}, "rotational"),
        ({"shape": "part", "diameter_mm": 10.0}, "rotational"),
        ({"shape": "square_flange"}, "prismatic"),
        ({"shape": "l_bracket"}, "prismatic"),
        ({"shape": "plate"}, "prismatic"),
        ({"shape": "block"}, "prismatic"),
        ({"shape": "heat_sink"}, "prismatic"),
        ({"shape": "bearing_block"}, "prismatic"),
        ({"shape": "轴承座"}, "prismatic"),
        (BEARING_BLOCK_PARAMS, "prismatic"),
        (FLANGE_PARAMS, "prismatic"),
        ({}, "prismatic"),
    ],
)
def test_classify_family(params, expected):
    family, label = classify_family(params)
    assert family == expected
    assert label == ("回转体 · 数控车削单元" if expected == "rotational" else "棱柱件 · 立式加工中心单元")
