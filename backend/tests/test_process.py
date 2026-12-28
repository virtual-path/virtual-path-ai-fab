from __future__ import annotations

from app.process.generator import derive_features, generate_process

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
