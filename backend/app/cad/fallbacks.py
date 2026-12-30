"""Cached, pre-written build123d fallback scripts.

Used when no LLM is configured, `LLM_MODE=cache`, or every LLM attempt failed.
These scripts obey exactly the same sandbox rules as generated scripts, so they
go through the same runner (no special path).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FallbackCase:
    id: str
    title: str
    keywords: tuple[str, ...]
    script: str


FLANGE_SCRIPT = '''from build123d import *

PARAMS = {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
    "outer_corner_radius_mm": 6.0,
}


def build_part():
    size = PARAMS["size_mm"]
    thickness = PARAMS["thickness_mm"]
    inset = PARAMS["corner_hole_inset_mm"]
    with BuildPart() as flange:
        with BuildSketch():
            RectangleRounded(size, size, PARAMS["outer_corner_radius_mm"])
            Circle(PARAMS["center_bore_d_mm"] / 2, mode=Mode.SUBTRACT)
            with GridLocations(size - 2 * inset, size - 2 * inset, 2, 2):
                Circle(PARAMS["corner_hole_d_mm"] / 2, mode=Mode.SUBTRACT)
        extrude(amount=thickness)
    return flange.part


part = build_part()
'''

BRACKET_SCRIPT = '''from build123d import *

PARAMS = {
    "shape": "l_bracket",
    "base_length_mm": 80.0,
    "base_width_mm": 60.0,
    "thickness_mm": 8.0,
    "upright_height_mm": 50.0,
    "hole_count": 2,
    "hole_d_mm": 6.5,
    "hole_inset_mm": 12.0,
}


def build_part():
    length = PARAMS["base_length_mm"]
    width = PARAMS["base_width_mm"]
    thickness = PARAMS["thickness_mm"]
    height = PARAMS["upright_height_mm"]
    inset = PARAMS["hole_inset_mm"]
    hole_r = PARAMS["hole_d_mm"] / 2
    with BuildPart() as bracket:
        # base plate: X 0..length, Y -width/2..width/2, Z 0..thickness
        with BuildSketch(Plane.XY):
            with Locations((length / 2, 0)):
                Rectangle(length, width)
            with Locations((length - inset, width / 2 - inset), (length - inset, -(width / 2 - inset))):
                Circle(hole_r, mode=Mode.SUBTRACT)
        extrude(amount=thickness)
        # upright plate: X 0..thickness, Z thickness..height, Y full width
        with BuildSketch(Plane.XZ):
            with Locations((thickness / 2, (height + thickness) / 2)):
                Rectangle(thickness, height - thickness)
        extrude(amount=width / 2, both=True)
    return bracket.part


part = build_part()
'''

BUSHING_SCRIPT = '''from build123d import *

PARAMS = {
    "shape": "bushing",
    "outer_d_mm": 50.0,
    "inner_d_mm": 25.0,
    "length_mm": 40.0,
}


def build_part():
    with BuildPart() as bushing:
        with BuildSketch():
            Circle(PARAMS["outer_d_mm"] / 2)
            Circle(PARAMS["inner_d_mm"] / 2, mode=Mode.SUBTRACT)
        extrude(amount=PARAMS["length_mm"])
    return bushing.part


part = build_part()
'''

STEPPED_SHAFT_SCRIPT = '''from build123d import *

PARAMS = {
    "shape": "stepped_shaft",
    "total_length_mm": 120.0,
    "end_d_mm": 20.0,
    "mid_d_mm": 30.0,
    "mid_length_mm": 60.0,
    "keyway_width_mm": 6.0,
    "keyway_depth_mm": 3.0,
    "keyway_length_mm": 36.0,
}


def build_part():
    total = PARAMS["total_length_mm"]
    end_r = PARAMS["end_d_mm"] / 2
    mid_r = PARAMS["mid_d_mm"] / 2
    mid_len = PARAMS["mid_length_mm"]
    end_len = (total - mid_len) / 2
    kw = PARAMS["keyway_width_mm"]
    kd = PARAMS["keyway_depth_mm"]
    kl = PARAMS["keyway_length_mm"]
    key_start = end_len + (mid_len - kl) / 2
    with BuildPart() as shaft:
        Cylinder(end_r, end_len, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, end_len)):
            Cylinder(mid_r, mid_len, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, end_len + mid_len)):
            Cylinder(end_r, total - end_len - mid_len, align=(Align.CENTER, Align.CENTER, Align.MIN))
        # keyway: rectangular pocket cut into the +X side of the middle section (+1 mm overshoot)
        with Locations((mid_r - kd, 0, key_start)):
            Box(kd + 1.0, kw, kl, align=(Align.MIN, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    return shaft.part


part = build_part()
'''

HEAT_SINK_SCRIPT = '''from build123d import *

PARAMS = {
    "shape": "heat_sink",
    "base_length_mm": 100.0,
    "base_width_mm": 80.0,
    "base_thickness_mm": 6.0,
    "fin_count": 20,
    "fin_height_mm": 30.0,
    "fin_thickness_mm": 2.0,
}


def build_part():
    length = PARAMS["base_length_mm"]
    width = PARAMS["base_width_mm"]
    base_t = PARAMS["base_thickness_mm"]
    count = int(PARAMS["fin_count"])
    fin_h = PARAMS["fin_height_mm"]
    fin_t = PARAMS["fin_thickness_mm"]
    spacing = length / count
    with BuildPart() as sink:
        Box(length, width, base_t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        for i in range(count):
            x = -length / 2 + (i + 0.5) * spacing
            # fins overlap 1 mm into the base so every fin fuses into one solid
            with Locations((x, 0, base_t - 1.0)):
                Box(fin_t, width, fin_h + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return sink.part


part = build_part()
'''

BEARING_BLOCK_SCRIPT = '''from build123d import *

PARAMS = {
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


def build_part():
    base_len = PARAMS["base_length_mm"]
    base_w = PARAMS["base_width_mm"]
    base_t = PARAMS["base_thickness_mm"]
    od = PARAMS["housing_od_mm"]
    housing_len = PARAMS["housing_length_mm"]
    hole_count = int(PARAMS["mount_hole_count"])
    hole_r = PARAMS["mount_hole_d_mm"] / 2
    inset = PARAMS["mount_hole_inset_mm"]
    # housing axis along Y, overlapping the base by half the base thickness so it fuses
    housing_z = od / 2 + base_t / 2
    with BuildPart() as block:
        Box(base_len, base_w, base_t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, housing_z)):
            Cylinder(od / 2, housing_len, rotation=(90, 0, 0))
            Cylinder(PARAMS["bore_d_mm"] / 2, housing_len + 2.0, rotation=(90, 0, 0), mode=Mode.SUBTRACT)
        span = base_len - 2 * inset
        for i in range(hole_count):
            x = 0.0 if hole_count == 1 else -span / 2 + i * span / (hole_count - 1)
            with Locations((x, 0, -1.0)):
                Cylinder(hole_r, base_t + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    return block.part


part = build_part()
'''

FALLBACKS: tuple[FallbackCase, ...] = (
    FallbackCase(
        id="square_flange",
        title="Square flange, centre bore + 4x M8 corner holes",
        keywords=("法兰", "flange", "中心孔", "四角", "m8", "盘"),
        script=FLANGE_SCRIPT,
    ),
    FallbackCase(
        id="l_bracket",
        title="L-shaped mounting bracket",
        keywords=("支架", "bracket", "立板", "l 型", "l型", "l-shaped", "l shaped", "安装板"),
        script=BRACKET_SCRIPT,
    ),
    FallbackCase(
        id="bushing",
        title="Cylindrical bushing / sleeve",
        keywords=("轴套", "bushing", "sleeve", "套筒", "衬套", "圆环", "cylind", "圆柱", "套"),
        script=BUSHING_SCRIPT,
    ),
    FallbackCase(
        id="stepped_shaft",
        title="Stepped shaft with keyway (two ends + middle section)",
        keywords=("阶梯轴", "轴", "shaft", "键槽", "keyway", "轴类"),
        script=STEPPED_SHAFT_SCRIPT,
    ),
    FallbackCase(
        id="heat_sink",
        title="Aluminium heat sink (base plate + fin array)",
        keywords=("散热", "散热器", "鳍片", "heat sink", "heatsink", "fins", "fin"),
        script=HEAT_SINK_SCRIPT,
    ),
    FallbackCase(
        id="bearing_block",
        title="Bearing block (base plate + bored housing + mounting holes)",
        keywords=("轴承座", "轴承", "bearing block", "pillow block", "bearing"),
        script=BEARING_BLOCK_SCRIPT,
    ),
)


FALLBACK_UNMATCHED_MESSAGE = (
    "离线缓存兜底无法匹配当前需求：仅支持 6 个内置示例零件（方形法兰盘、L 型支架、轴套、阶梯轴、铝制散热器、轴承座）。"
    "当前为离线/缓存兜底（未调用或未成功调用 LLM）；请在「设置 → 模型」配置并启用 LLM（自动/实时模式）后重试。"
)


def match_fallback_with_score(prompt: str) -> tuple[FallbackCase | None, int]:
    """Best keyword-matched cached script and its hit count; ``(None, 0)`` when nothing matches.

    The score is the number of keyword hits (case-insensitive substring test) for the
    winning case; a score of 0 means the prompt does not correspond to any of the six
    built-in example parts, so callers must NOT substitute the default flange.
    """
    text = (prompt or "").lower()
    best: FallbackCase | None = None
    best_score = 0
    for case in FALLBACKS:
        score = sum(1 for keyword in case.keywords if keyword.lower() in text)
        if score > best_score:
            best, best_score = case, score
    return best, best_score


def match_fallback(prompt: str) -> FallbackCase:
    """Pick the cached script with the most keyword hits; default to the flange (back-compat).

    Direct callers keep the historical default-to-flange behaviour; `generate_cad` uses
    `match_fallback_with_score` so unmatched prompts never silently produce a flange.
    """
    case, _score = match_fallback_with_score(prompt)
    return case or FALLBACKS[0]
