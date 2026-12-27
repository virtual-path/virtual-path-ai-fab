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
)


def match_fallback(prompt: str) -> FallbackCase:
    """Pick the cached script with the most keyword hits; default to the flange."""
    text = (prompt or "").lower()
    best: FallbackCase | None = None
    best_score = 0
    for case in FALLBACKS:
        score = sum(1 for keyword in case.keywords if keyword.lower() in text)
        if score > best_score:
            best, best_score = case, score
    return best or FALLBACKS[0]
