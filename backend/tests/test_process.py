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
