"""Deterministic DFM (Design for Manufacturability) review driven by the MBD model.

Every rule reads only the semantic MBD model produced by ``mbd.build_mbd``
(recognised features, PMI, material, traceability) and applies fixed,
documented thresholds.  Nothing here depends on an LLM.

Public API
----------
``review_dfm(mbd) -> {"items": [...], "summary": {"error": n, "warn": n, "info": n}}``

Each item::

    {"rule_id": "HOLE_EDGE_DISTANCE",
     "severity": "info" | "warn" | "error",
     "title": "short Chinese title",
     "message": "measured values + rule explanation",
     "suggestion": "actionable suggestion",
     "targets": ["G-HOLE-01", ...]}          # feature ids from the MBD model

Rules and thresholds (module constants, all lengths in mm)
----------------------------------------------------------
HOLE_EDGE_DISTANCE
    Z-axis hole groups with positions.  Wall ligament = centre-to-nearest-edge
    distance - radius.  ``ligament <= HOLE_EDGE_LIGAMENT_MIN_MM`` (0.5) or the
    hole breaks outside the part -> ``error``; else centre-to-edge distance
    ``< HOLE_EDGE_DISTANCE_FACTOR * D`` (1.5 D) -> ``warn``.
HOLE_SPACING
    Every unordered pair of holes on parallel axes whose axial extents overlap
    (a hole's ``axial_min``/``axial_max`` along its own axis from ``axis_point``).
    Coaxial pairs (distance between axis lines <= 0.05 mm, e.g. counterbore steps)
    and holes at different axial stations (e.g. a front cover and a rear cover hole
    on nearly the same line) are ignored.  Centre
    distance ``< HOLE_SPACING_FACTOR * max(D1, D2)`` (2.0) -> ``warn``; wall to
    wall gap ``< HOLE_SPACING_LIGAMENT_MIN_MM`` (0.5) -> ``error``.
DEEP_HOLE
    Blind hole: depth / D ``> BLIND_DEPTH_DIAMETER_MAX`` (6) -> ``warn``.
    Through hole: length / D ``> THROUGH_LENGTH_DIAMETER_MAX`` (8) -> ``warn``.
    (length = cylindrical face length from the B-rep.)
SLENDERNESS
    family == "rotational" and overall length / max outer diameter
    ``> SLENDERNESS_MAX`` (8) -> ``warn`` (use steady rest / follow rest).
THIN_WALL
    family == "prismatic" and the MBD plate-thickness dimension has
    ``t < MIN_WALL_THICKNESS_MM`` (0.5) or
    ``t < THIN_WALL_RATIO * min(in-plane bbox)`` (0.02) -> ``warn``.
TOLERANCE_CAPABILITY
    Any GD&T tolerance (number or string such as ``"Ø0.2"``) parsed below
    ``TOLERANCE_MIN_MM`` (0.01) -> ``warn`` (grinding / lapping or relax it).
MATERIAL_MACHINABILITY
    Always one ``info`` item naming the material and practical machining
    advice (stainless, aluminium, steel, ductile iron, brass, ...).
DATUM_CLAMPING
    Always one ``info`` item: clamping datum and machining sequence hint for
    the part family, including the recognised hole count / group count.

Severity policy: ``error`` is reserved for truly broken geometry (hole breaks
out of the part, wall ligament <= 0.5 mm, overlapping hole walls); warnings do
not block publishing by themselves; info items are guidance only.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

try:  # package import (backend tests)
    from .mbd import parse_tolerance
except ImportError:  # pragma: no cover - worker: cad dir on sys.path
    from mbd import parse_tolerance

__all__ = [
    "review_dfm",
    "HOLE_EDGE_DISTANCE_FACTOR",
    "HOLE_EDGE_LIGAMENT_MIN_MM",
    "HOLE_SPACING_FACTOR",
    "HOLE_SPACING_LIGAMENT_MIN_MM",
    "BLIND_DEPTH_DIAMETER_MAX",
    "THROUGH_LENGTH_DIAMETER_MAX",
    "SLENDERNESS_MAX",
    "MIN_WALL_THICKNESS_MM",
    "THIN_WALL_RATIO",
    "TOLERANCE_MIN_MM",
]

HOLE_EDGE_DISTANCE_FACTOR = 1.5
HOLE_EDGE_LIGAMENT_MIN_MM = 0.5
HOLE_SPACING_FACTOR = 2.0
HOLE_SPACING_LIGAMENT_MIN_MM = 0.5
BLIND_DEPTH_DIAMETER_MAX = 6.0
THROUGH_LENGTH_DIAMETER_MAX = 8.0
SLENDERNESS_MAX = 8.0
MIN_WALL_THICKNESS_MM = 0.5
THIN_WALL_RATIO = 0.02
TOLERANCE_MIN_MM = 0.01

_TOL = 1e-9


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _fmt(value: float) -> str:
    s = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def _sub(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (float(a[0]) - float(b[0]), float(a[1]) - float(b[1]), float(a[2]) - float(b[2]))


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _axial_overlap(
    a: dict[str, Any],
    b: dict[str, Any],
    ua: Sequence[float],
    ub: Sequence[float],
    pa: Sequence[float],
    pb: Sequence[float],
    tol: float = 0.05,
) -> bool:
    """True when two parallel holes share some axial extent along their common direction.

    ``axial_min``/``axial_max`` are measured along each hole's own ``axis`` direction from its
    ``axis_point`` (brep_features contract), so the b interval is shifted/projected onto ``ua``
    first (handling opposite axis directions too).  Missing or non-finite extents fall back to
    True, keeping the spacing rule conservative for hand-written/legacy MBD dicts.
    """
    a0, a1 = _num(a.get("axial_min")), _num(a.get("axial_max"))
    b0, b1 = _num(b.get("axial_min")), _num(b.get("axial_max"))
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return True
    if a1 < a0:
        a0, a1 = a1, a0
    if b1 < b0:
        b0, b1 = b1, b0
    base = _dot(_sub(pb, pa), ua)
    if _dot(ua, ub) >= 0.0:
        b_lo, b_hi = base + b0, base + b1
    else:
        b_lo, b_hi = base - b1, base - b0
    return min(a1, b_hi) - max(a0, b_lo) > tol


def _item(rule_id: str, severity: str, title: str, message: str, suggestion: str,
          targets: Iterable[str] | None = None) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "severity": severity,
        "title": title,
        "message": message,
        "suggestion": suggestion,
        "targets": [t for t in (targets or []) if isinstance(t, str) and t],
    }


def _material_advice(material: dict[str, Any] | None) -> tuple[str, str]:
    if isinstance(material, dict) and (material.get("name") or material.get("id")):
        name = str(material.get("name") or material.get("id"))
        key = f"{material.get('id', '')} {name}".lower()
    else:
        name = "45钢"
        key = "45"
    if any(tok in key for tok in ("304", "316", "不锈", "stainless")):
        advice = "加工硬化明显，建议低进给、充分冷却，选用锋利刀具并避免在硬化层反复切削。"
    elif any(tok in key for tok in ("6061", "7075", "铝", "alum")):
        advice = "易加工，注意排屑与薄壁/变形控制，建议高速轻切削并充分冷却。"
    elif any(tok in key for tok in ("qt500", "球墨", "铸铁", "cast iron")):
        advice = "注意刀具磨损（硬质夹杂），建议选用硬质合金/涂层刀具并控制切削速度。"
    elif any(tok in key for tok in ("h62", "黄铜", "brass")):
        advice = "易粘刀，建议大前角锋利刀具、适当提高进给并充分润滑冷却。"
    elif any(tok in key for tok in ("20crmnti", "渗碳")):
        advice = "渗碳淬火前完成粗加工，淬火后精加工需磨削。"
    elif any(tok in key for tok in ("q235", "碳素结构", "mild")):
        advice = "低碳钢易加工，注意积屑瘤与表面质量，建议正火态加工并选用锋利刀具。"
    else:
        advice = "调质后精加工，注意刀具磨损与切削液冷却；粗精加工分开以释放应力。"
    return name, advice


def review_dfm(mbd: dict[str, Any]) -> dict[str, Any]:
    """Run the deterministic DFM rule set on an MBD model."""
    items: list[dict[str, Any]] = []
    if not isinstance(mbd, dict):
        mbd = {}
    features = [f for f in (mbd.get("features") or []) if isinstance(f, dict)]
    trace = mbd.get("traceability") if isinstance(mbd.get("traceability"), dict) else {}
    pmi = mbd.get("pmi") if isinstance(mbd.get("pmi"), dict) else {}
    material = mbd.get("material") if isinstance(mbd.get("material"), dict) else None
    family = trace.get("family")

    holes = sorted([f for f in features if f.get("kind") == "hole" and f.get("id")], key=lambda h: h["id"])
    groups = sorted([f for f in features if f.get("kind") == "hole_group" and f.get("id")], key=lambda g: g["id"])
    cyls = [f for f in features if f.get("kind") == "cylinder" and f.get("id")]
    gdt = sorted([t for t in (pmi.get("gdt") or []) if isinstance(t, dict)], key=lambda t: str(t.get("id") or ""))
    dims = [d for d in (pmi.get("dimensions") or []) if isinstance(d, dict)]

    # ------------------------------------------------------------ HOLE_EDGE_DISTANCE
    for g in groups:
        gid = g["id"]
        diameter = _num(g.get("diameter"))
        center_dist = _num(g.get("min_edge_center_distance"))
        if diameter is None or diameter <= 0 or center_dist is None:
            continue
        radius = diameter / 2.0
        ligament = _num(g.get("min_edge_distance"))
        if ligament is None:
            ligament = center_dist - radius
        count = int(g.get("count") or 0)
        if ligament <= HOLE_EDGE_LIGAMENT_MIN_MM + _TOL:
            items.append(_item(
                "HOLE_EDGE_DISTANCE", "error", "孔边壁厚不足/孔破边",
                f"孔组 {gid}（{count}×Ø{_fmt(diameter)}）最小孔边壁厚 {ligament:.2f} mm ≤ "
                f"{_fmt(HOLE_EDGE_LIGAMENT_MIN_MM)} mm（中心到边 {center_dist:.2f} mm，孔半径 {radius:.2f} mm），"
                f"孔破边或壁厚过薄。",
                "增大孔中心到边距离或减小孔径，保证孔壁厚度 > 0.5 mm（建议中心到边 ≥ 1.5D）。",
                [gid],
            ))
        elif center_dist < HOLE_EDGE_DISTANCE_FACTOR * diameter - _TOL:
            items.append(_item(
                "HOLE_EDGE_DISTANCE", "warn", "孔中心到边距离不足",
                f"孔组 {gid}（{count}×Ø{_fmt(diameter)}）孔中心到边距离 {center_dist:.2f} mm < "
                f"{_fmt(HOLE_EDGE_DISTANCE_FACTOR)}D（建议 ≥ {_fmt(HOLE_EDGE_DISTANCE_FACTOR)}D = "
                f"{HOLE_EDGE_DISTANCE_FACTOR * diameter:.2f} mm），壁间净距 {ligament:.2f} mm。",
                "增大孔中心到边距离至 ≥ 1.5D，或减小孔径。",
                [gid],
            ))

    # ------------------------------------------------------------ HOLE_SPACING
    for i in range(len(holes)):
        for j in range(i + 1, len(holes)):
            a, b = holes[i], holes[j]
            ua, ub = a.get("axis"), b.get("axis")
            if not (isinstance(ua, (list, tuple)) and isinstance(ub, (list, tuple)) and len(ua) == 3 and len(ub) == 3):
                continue
            if abs(_dot(ua, ub)) < 0.999:
                continue
            pa, pb = a.get("axis_point"), b.get("axis_point")
            da, db = _num(a.get("diameter")), _num(b.get("diameter"))
            if pa is None or pb is None or da is None or db is None or da <= 0 or db <= 0:
                continue
            delta = _sub(pb, pa)
            t = _dot(delta, ua)
            perp = (delta[0] - ua[0] * t, delta[1] - ua[1] * t, delta[2] - ua[2] * t)
            dist = _norm(perp)
            if dist <= 0.05:
                continue  # coaxial / concentric stepped holes
            if not _axial_overlap(a, b, ua, ub, pa, pb):
                continue  # parallel holes at different axial stations do not interact
            limit = HOLE_SPACING_FACTOR * max(da, db)
            if dist >= limit - _TOL:
                continue
            gap = dist - da / 2.0 - db / 2.0
            if gap < HOLE_SPACING_LIGAMENT_MIN_MM - _TOL:
                items.append(_item(
                    "HOLE_SPACING", "error", "孔间距不足（孔壁过薄/相交）",
                    f"孔 {a['id']}（Ø{_fmt(da)}）与 {b['id']}（Ø{_fmt(db)}）中心距 {dist:.2f} mm < "
                    f"{_fmt(HOLE_SPACING_FACTOR)}×max(D) = {limit:.2f} mm，壁间净距 {gap:.2f} mm "
                    f"< {_fmt(HOLE_SPACING_LIGAMENT_MIN_MM)} mm。",
                    "增大孔间距或减小孔径，避免孔壁过薄或相交。",
                    [a["id"], b["id"]],
                ))
            else:
                items.append(_item(
                    "HOLE_SPACING", "warn", "孔间距不足",
                    f"孔 {a['id']}（Ø{_fmt(da)}）与 {b['id']}（Ø{_fmt(db)}）中心距 {dist:.2f} mm < "
                    f"{_fmt(HOLE_SPACING_FACTOR)}×max(D) = {limit:.2f} mm，壁间净距 {gap:.2f} mm。",
                    "建议孔中心距 ≥ 2×max(D)，或减小孔径。",
                    [a["id"], b["id"]],
                ))

    # ------------------------------------------------------------ DEEP_HOLE
    for h in holes:
        diameter = _num(h.get("diameter"))
        length = _num(h.get("length"))
        if diameter is None or diameter <= 0 or length is None or length <= 0:
            continue
        hid = h["id"]
        targets = [hid] + ([h["cylinder_id"]] if isinstance(h.get("cylinder_id"), str) else [])
        if h.get("through"):
            ratio = length / diameter
            if ratio > THROUGH_LENGTH_DIAMETER_MAX + _TOL:
                items.append(_item(
                    "DEEP_HOLE", "warn", "深孔加工（通孔长径比过大）",
                    f"通孔 {hid}（Ø{_fmt(diameter)}，长 {_fmt(length)} mm）长径比 {ratio:.2f} > "
                    f"{_fmt(THROUGH_LENGTH_DIAMETER_MAX)}，建议分级钻/深孔钻。",
                    "采用深孔钻或分级钻，增加退刀排屑与高压冷却。",
                    targets,
                ))
        else:
            depth = _num(h.get("depth"))
            if depth is None:
                depth = length
            ratio = depth / diameter
            if ratio > BLIND_DEPTH_DIAMETER_MAX + _TOL:
                items.append(_item(
                    "DEEP_HOLE", "warn", "深孔加工（盲孔深径比过大）",
                    f"盲孔 {hid}（Ø{_fmt(diameter)}，深 {_fmt(depth)} mm）深径比 {ratio:.2f} > "
                    f"{_fmt(BLIND_DEPTH_DIAMETER_MAX)}，建议分级钻/深孔钻。",
                    "采用分级钻/深孔钻，缩短钻头悬伸并加强排屑冷却；必要时改为通孔或从两端加工。",
                    targets,
                ))

    # ------------------------------------------------------------ SLENDERNESS
    if family == "rotational":
        bbox = trace.get("bbox_mm")
        length = max((_num(v) or 0.0) for v in bbox) if isinstance(bbox, (list, tuple)) and bbox else 0.0
        bosses = [c for c in cyls if c.get("cylinder_kind") == "boss" and _num(c.get("diameter"))]
        main = None
        if bosses:
            main = sorted(bosses, key=lambda c: (-float(c["diameter"]), -float(c.get("length") or 0.0), c["id"]))[0]
            max_d = float(main["diameter"])
        elif isinstance(bbox, (list, tuple)) and len(bbox) == 3:
            dims_sorted = sorted((_num(v) or 0.0) for v in bbox)
            max_d = dims_sorted[-2]
        else:
            max_d = 0.0
        if length > 0 and max_d > 0:
            ratio = length / max_d
            if ratio > SLENDERNESS_MAX + _TOL:
                items.append(_item(
                    "SLENDERNESS", "warn", "细长轴刚性不足",
                    f"回转体零件长径比 L/D = {_fmt(length)}/{_fmt(max_d)} = {ratio:.2f} > "
                    f"{_fmt(SLENDERNESS_MAX)}，建议使用跟刀架/中心架。",
                    "使用跟刀架/中心架或分步加工，控制切削力与变形；必要时增加工艺夹头。",
                    [main["id"]] if main else [],
                ))

    # ------------------------------------------------------------ THIN_WALL
    if family == "prismatic":
        thickness_dim = next((d for d in dims if d.get("kind") == "thickness"), None)
        t = _num(thickness_dim.get("value")) if thickness_dim else None
        if thickness_dim is not None and t is not None and t > 0:
            bbox = trace.get("bbox_mm")
            axis = thickness_dim.get("axis") if thickness_dim.get("axis") in ("x", "y", "z") else "z"
            in_plane: list[float] = []
            if isinstance(bbox, (list, tuple)) and len(bbox) == 3:
                in_plane = [float(bbox[i]) for i, a in enumerate("xyz") if a != axis and _num(bbox[i]) is not None]
            min_in_plane = min(in_plane) if in_plane else 0.0
            ratio_limit = THIN_WALL_RATIO * min_in_plane
            if t < MIN_WALL_THICKNESS_MM - _TOL or (ratio_limit > 0 and t < ratio_limit - _TOL):
                targets = [tid for tid in (thickness_dim.get("targets") or []) if isinstance(tid, str)]
                items.append(_item(
                    "THIN_WALL", "warn", "薄壁/薄板刚性不足",
                    f"板厚 {_fmt(t)} mm 过薄（阈值：< {_fmt(MIN_WALL_THICKNESS_MM)} mm 或 < "
                    f"{_fmt(THIN_WALL_RATIO)}×最小平面尺寸 {_fmt(min_in_plane)} mm = {ratio_limit:.2f} mm），"
                    f"易变形、装夹困难。",
                    "增加板厚或采用真空吸盘/辅助支撑装夹，粗精加工分开并对称去料以减小变形。",
                    targets,
                ))

    # ------------------------------------------------------------ TOLERANCE_CAPABILITY
    for t in gdt:
        tol = parse_tolerance(t.get("tolerance"))
        if tol is None or tol <= 0:
            continue
        if tol < TOLERANCE_MIN_MM - 1e-12:
            tid = str(t.get("id") or "")
            targets = [x for x in (t.get("targets") or []) if isinstance(x, str)]
            items.append(_item(
                "TOLERANCE_CAPABILITY", "warn", "公差过严（< 0.01 mm）",
                f"形位公差 {tid}（{t.get('characteristic', '')}，公差 {t.get('tolerance')} mm）< "
                f"{_fmt(TOLERANCE_MIN_MM)} mm，需磨削/研磨或放宽。",
                "确认工艺能力：精磨/研磨/珩磨可达到该公差，否则在满足功能前提下放宽至 ≥ 0.01 mm。",
                targets,
            ))

    # ------------------------------------------------------------ MATERIAL_MACHINABILITY
    mat_name, advice = _material_advice(material)
    items.append(_item(
        "MATERIAL_MACHINABILITY", "info", f"材料可加工性（{mat_name}）",
        f"{mat_name}：{advice}",
        "按材料工艺规范选择刀具、切削参数与冷却方式。",
        [],
    ))

    # ------------------------------------------------------------ DATUM_CLAMPING
    datums = [d for d in (pmi.get("datums") or []) if isinstance(d, dict)]
    datum_targets = [d["target"] for d in datums if isinstance(d.get("target"), str)]
    hole_count = len(holes)
    group_count = len(groups)
    if family == "rotational":
        has_b = any(d.get("label") == "B" for d in datums)
        axis_txt = "公共轴线 A-B" if has_b else "轴线 A"
        items.append(_item(
            "DATUM_CLAMPING", "info", "装夹与工艺路线建议",
            f"以{axis_txt} 两顶尖/卡盘装夹，先车基准外圆，再加工台阶与内孔，最后车槽/倒角；"
            f"共识别 {hole_count} 个孔特征。",
            "粗精车分开，热处理后磨削主要配合面；细长部位使用中心架。",
            datum_targets,
        ))
    else:
        items.append(_item(
            "DATUM_CLAMPING", "info", "装夹与工艺路线建议",
            f"以基准 A（最大底面）装夹，先加工基准面与外形，再按孔组顺序加工 {hole_count} 个孔"
            f"（{group_count} 组：钻孔/铰孔），最后去毛刺。",
            "先面后孔、粗精分开；孔加工按先大后小、先深后浅安排，基准面优先加工。",
            datum_targets[:1] or datum_targets,
        ))

    summary = {
        "error": sum(1 for it in items if it["severity"] == "error"),
        "warn": sum(1 for it in items if it["severity"] == "warn"),
        "info": sum(1 for it in items if it["severity"] == "info"),
    }
    return {"items": items, "summary": summary}
