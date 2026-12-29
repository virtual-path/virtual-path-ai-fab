"""Deterministic B-rep feature recognition for MBD / DFM / QA.

Turns a build123d shape (Part / Solid / Compound / Shape -- anything exposing
``.faces()``, ``.edges()``, ``.bounding_box()``, ``.volume`` and ``.wrapped``)
into a JSON-serialisable dictionary of machining features derived purely from
the real OpenCASCADE geometry.  No language model, no heuristics taken from
script PARAMS: the same solid always produces the same dictionary.

Public API
----------
``extract_brep_features(part) -> dict``
    Schema (version ``1.0``, units mm, all floats rounded to 4 decimals,
    ``-0.0`` normalised to ``0.0``)::

        {
          "schema_version": "1.0",
          "units": "mm",
          "bbox": {"min": [x,y,z], "max": [x,y,z], "size": [x,y,z], "center": [x,y,z]},
          "volume_mm3": float | None,
          "faces": [                              # planar faces, id F-PLANE-nn
            {"id": "F-PLANE-01", "kind": "plane",
             "normal": [nx,ny,nz],                # unit outward normal
             "point": [x,y,z],                    # a point on the plane
             "area": float, "centroid": [x,y,z],  # area centroid of the face
             "bbox": {"min": [..], "max": [..]},
             "role_hint": "base" | "top" | None}  # set for the dominant plate pair
          ],
          "cylinders": [                          # merged cylindrical faces, F-CYL-nn
            {"id": "F-CYL-01", "kind": "hole" | "boss",
             "radius": r, "diameter": d,
             "axis": [ux,uy,uz],                  # unit, canonical sign
             "axis_point": [x,y,z],               # foot of perpendicular from origin to axis
             "axial_min": a0, "axial_max": a1,    # axial coords relative to axis_point
             "length": a1-a0,
             "through": bool,                     # meaningful for holes (False for bosses)
             "face_count": n, "face_areas": [..], "area": total_area,
             "surface_anchor": [x,y,z],           # real point on the cylindrical surface
             "axis_mid": [x,y,z],                 # point on the axis at mid length
             "centroid": [x,y,z],                 # area-weighted centroid of the faces
             "bbox": {"min": [..], "max": [..]}}
          ],
          "conical_faces": [{"id": "F-CONE-01", "ref_radius": r, "semi_angle_deg": a,
                             "included_angle_deg": 2*|a|, "axis": [...], "axis_point": [...],
                             "axial_min": .., "axial_max": .., "length": ..,
                             "r_min": .., "r_max": .., "area": .., "centroid": [...],
                             "bbox": {...}, "kind_hint": "chamfer" | "countersink"}],
          "toroidal_faces": [{"id": "F-TORUS-01", "major_radius": R, "minor_radius": r,
                              "axis": [...], "axis_point": [...], "area": ..,
                              "centroid": [...], "bbox": {...}}],
          "chamfers": [{"id": "CH-01", "size_estimate": leg, "face_ids": ["F-CONE-01"],
                        "kind": "chamfer" | "countersink", "chamfer_like": True,
                        "semi_angle_deg": a, "area": .., "anchor": [x,y,z]}],
          "fillets": [{"id": "FIL-01", "radius": minor_radius, "face_ids": ["F-TORUS-01", ..],
                       "count": n, "area": total_area, "anchor": [x,y,z]}],
          "holes": [                              # one per hole cylinder, H-nn
            {"id": "H-01", "cylinder_id": "F-CYL-01", "diameter": d, "radius": r,
             "axis": [...], "axis_point": [...], "through": bool,
             "depth": length if blind else None, "length": axial length,
             "position_2d": [x,y] if axis parallel to Z else None,
             "axial_min": .., "axial_max": .., "surface_anchor": [x,y,z],
             "bbox": {...}, "centroid": [...]}
          ],
          "hole_groups": [                        # G-HOLE-nn
            {"id": "G-HOLE-01", "count": n, "diameter": d, "through": bool,
             "depth": depth | None, "hole_ids": [...], "axis": [...], "positions": [[x,y], ..],
             "pattern": "single" | "grid" | "polar" | "linear" | "other",
             "pitch_x": .., "pitch_y": .., "pitch": .., "pitch_direction": [ux,uy] | None,
             "grid_shape": [nx, ny] | None, "pcd": .., "pattern_center": [cx,cy] | None,
             "angle_step_deg": ..,
             "edge_distances": [[d_xmin, d_xmax, d_ymin, d_ymax], ..] | [],
             "min_edge_center_distance": .., "min_edge_distance": ..,
             "notes": [..]}
          ],
          "concentric": {"coaxial_steps": [{"axis": [...], "axis_point": [...],
                                            "center": [x,y] | None, "diameters": [..],
                                            "hole_ids": [..], "through": bool,
                                            "max_diameter": .., "min_diameter": ..}],
                         "count": n},
          "plate": {"axis": "x"|"y"|"z"|None, "normal": [...], "thickness": float | None,
                    "base_face_id": .., "top_face_id": .., "area_pair": float | None,
                    "thickness_candidates": [{"axis": "x"|"y"|"z", "normal": [...],
                                              "distance": .., "area_pair": ..,
                                              "area_low": .., "area_high": ..,
                                              "plane_ids": [low_id, high_id]}],
                    "extent_planes": {"x": {"low": id, "high": id, "distance": ..}, ...}},
          "datum_candidates": {"A": "F-PLANE-01", "B": "F-PLANE-03", "C": "F-PLANE-04"},
          "datums": [{"label": "A", "kind": "plane", "target": "F-PLANE-01",
                      "normal": [...], "anchor": [...], "area": .., "reason": "..."}],
          "counts": {"planes": n, "cylinders": n, "holes": n, "bosses": n,
                     "cones": n, "tori": n, "hole_groups": n}
        }

Recognition rules (all deterministic)
-------------------------------------
* Planar faces are sorted by area desc (ties broken by centroid / normal) and
  numbered ``F-PLANE-01..``.  The outward normal comes from OCC's oriented
  face normal (``BRepGProp_Face.Normal``).
* Cylindrical faces with the same radius, the same axis line (<= 0.02 mm) and
  overlapping / touching axial intervals (<= 0.05 mm) are merged into one
  cylinder (split faces of the same hole or journal collapse).  A cylinder is
  a ``hole`` when the outward face normal points toward its axis, otherwise a
  ``boss``.  Cylinders with radius < 0.05 mm are ignored; boss cylinders with
  total area < 0.5 mm^2 are ignored as fillet noise, holes are never dropped.
* ``through`` for holes is decided by probing the real solid a hair beyond
  each cylinder end on a ring just inside the wall (point-in-solid
  classifier): a through hole is open at both ends, a blind hole is closed at
  its bottom.  If no solid classifiers are available (open shell) the projected
  bounding-box extent is used as a fallback.
* Hole grouping key: diameter within 0.01 mm, same through flag, depth within
  0.05 mm, parallel axis (canonical direction).  Patterns for Z-axis groups:
  Z ``single`` -> ``grid`` (full Cartesian product of >=2 x-values and >=2
  y-values, checked before polar so a square 2x2 pattern is a grid) ->
  ``linear`` (collinear) -> ``polar`` (>=3 holes, equal radius within 0.05 mm
  around the centroid, equal angular steps within 1 deg) -> ``other``.
  Edge distances are measured against the overall part bounding box.
* Cones whose small radius touches the end of a coaxial hole of the same
  radius are ``countersink``; all other cones are ``chamfer`` evidence with
  ``size_estimate = |r_max - r_min|``.  Toroidal faces are grouped by minor
  radius into ``fillets``.
* The dominant plate pair is the axis (X/Y/Z) whose largest downward-facing
  plane and largest upward-facing plane maximise the summed area.
* Orthogonal B-rep + JSON only; works in the isolated worker (``import
  brep_features``) and in backend tests (``from app.cad.brep_features import
  ...``).  OpenCASCADE is reached through ``nanocct`` (build123d 0.15 here) or
  ``OCP`` (classic build123d), whichever is installed.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Sequence

__all__ = ["extract_brep_features", "SCHEMA_VERSION"]

SCHEMA_VERSION = "1.0"

_AXIS_ALIGN_COS = math.cos(0.08)     # axis parallel to a principal axis within 0.08 rad
_PLANE_ALIGN_COS = 0.999             # plane normal counts as axis-aligned within ~2.6 deg
_TOL_RADIUS = 0.002                  # mm: same geometric cylinder radius
_TOL_AXIS = 0.02                     # mm: same axis line
_TOL_AXIAL_TOUCH = 0.05              # mm: axial intervals overlap / touch
_TOL_THROUGH = 0.05                  # mm: projected extent tolerance (shell fallback)
_THROUGH_EPS = 0.05                  # mm: probe offset beyond a cylinder end
_MIN_CYL_RADIUS = 0.05               # mm
_MIN_BOSS_AREA = 0.5                 # mm^2
_TOL_COORD = 0.05                    # mm: generic position tolerance


# --------------------------------------------------------------------------- OCC binding

_OCC: dict[str, Any] | None = None


def _load_occ() -> dict[str, Any]:
    """Import the OCP API from ``nanocct`` (build123d 0.15) or ``OCP`` (classic)."""
    global _OCC
    if _OCC is not None:
        return _OCC
    try:
        from nanocct.BRepAdaptor import BRepAdaptor_Surface
        from nanocct.BRepClass3d import BRepClass3d_SolidClassifier
        from nanocct.BRepGProp import BRepGProp, BRepGProp_Face
        from nanocct.GProp import GProp_GProps
        from nanocct.gp import gp_Pnt, gp_Vec
    except ImportError:  # pragma: no cover - classic build123d / OCP
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.BRepGProp import BRepGProp, BRepGProp_Face
        from OCP.GProp import GProp_GProps
        from OCP.gp import gp_Pnt, gp_Vec
    _OCC = {
        "BRepAdaptor_Surface": BRepAdaptor_Surface,
        "BRepClass3d_SolidClassifier": BRepClass3d_SolidClassifier,
        "BRepGProp": BRepGProp,
        "BRepGProp_Face": BRepGProp_Face,
        "GProp_GProps": GProp_GProps,
        "gp_Pnt": gp_Pnt,
        "gp_Vec": gp_Vec,
    }
    return _OCC


# --------------------------------------------------------------------------- small math helpers

def _r(x: Any, nd: int = 4) -> float:
    """Round a float and normalise -0.0 to 0.0."""
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def _rv(vec: Sequence[float], nd: int = 4) -> list[float]:
    return [_r(c, nd) for c in vec]


def _add(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul(a: Sequence[float], s: float) -> tuple[float, float, float]:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Sequence[float]) -> tuple[float, float, float]:
    n = _norm(a)
    if n < 1e-12:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return _norm(_sub(a, b))


def _canon_dir(u: Sequence[float]) -> tuple[float, float, float]:
    """Canonical axis direction: unit vector whose first non-zero component is positive."""
    comps = [0.0 if abs(c) < 1e-9 else float(c) for c in u]
    for c in comps:
        if abs(c) > 1e-8:
            if c < 0:
                comps = [-x for x in comps]
            break
    return _unit(comps)


def _perp_basis(u: Sequence[float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Deterministic orthonormal basis (e1, e2) perpendicular to unit vector u."""
    u = _unit(u)
    if abs(u[0]) <= 0.9:
        e1 = _unit(_sub((1.0, 0.0, 0.0), _mul(u, u[0])))
    else:
        e1 = _unit(_sub((0.0, 1.0, 0.0), _mul(u, u[1])))
    e2 = _unit(_cross(u, e1))
    return e1, e2


def _foot_on_axis(loc: Sequence[float], u: Sequence[float]) -> tuple[float, float, float]:
    """Point on the line (loc, u) closest to the world origin (canonical axis point)."""
    t = _dot(loc, u)
    return (loc[0] - u[0] * t, loc[1] - u[1] * t, loc[2] - u[2] * t)


def _axial_on(loc: Sequence[float], u: Sequence[float], p: Sequence[float]) -> float:
    return _dot(_sub(p, loc), u)


def _line_distance(p1: Sequence[float], u1: Sequence[float],
                   p2: Sequence[float], u2: Sequence[float]) -> float:
    """Shortest distance between two parallel axis lines (u1 || u2)."""
    d = _sub(p2, p1)
    t = _dot(d, u1)
    perp = (d[0] - u1[0] * t, d[1] - u1[1] * t, d[2] - u1[2] * t)
    return _norm(perp)


def _axis_letter(axis: Sequence[float]) -> str | None:
    """Return 'x'/'y'/'z' when the unit axis is parallel to a principal axis within 0.08 rad."""
    for idx, name in ((0, "x"), (1, "y"), (2, "z")):
        if abs(axis[idx]) >= _AXIS_ALIGN_COS:
            return name
    return None


def _xyz(p: Any) -> tuple[float, float, float]:
    """Coordinates of an OCC gp_Pnt/gp_Dir/gp_Vec (methods X()) or build123d Vector (floats .X)."""
    if hasattr(p, "X"):
        get_x, get_y, get_z = p.X, p.Y, p.Z
        return (
            float(get_x() if callable(get_x) else get_x),
            float(get_y() if callable(get_y) else get_y),
            float(get_z() if callable(get_z) else get_z),
        )
    return (float(p[0]), float(p[1]), float(p[2]))


def _surface_kind(get_type_result: Any) -> str:
    tail = str(get_type_result).rsplit(".", 1)[-1]
    for name, kind in (
        ("GeomAbs_Plane", "plane"),
        ("GeomAbs_Cylinder", "cylinder"),
        ("GeomAbs_Cone", "cone"),
        ("GeomAbs_Torus", "torus"),
    ):
        if tail == name:
            return kind
    return "other"


# --------------------------------------------------------------------------- OCC face probes

def _face_normal(occ: dict[str, Any], wrapped: Any, u: float, v: float) -> tuple[float, float, float] | None:
    """Oriented unit normal of a face at surface parameters (u, v)."""
    try:
        pnt, vec = occ["gp_Pnt"](), occ["gp_Vec"]()
        occ["BRepGProp_Face"](wrapped).Normal(float(u), float(v), pnt, vec)
        n = (vec.X(), vec.Y(), vec.Z())
        if _norm(n) < 1e-12:
            return None
        return _unit(n)
    except Exception:
        return None


def _face_centroid(occ: dict[str, Any], wrapped: Any) -> tuple[float, float, float]:
    """Area centroid of a face (falls back to the UV midpoint)."""
    try:
        props = occ["GProp_GProps"]()
        occ["BRepGProp"].SurfaceProperties_s(wrapped, props)
        c = props.CentreOfMass()
        return (float(c.X()), float(c.Y()), float(c.Z()))
    except Exception:
        return (0.0, 0.0, 0.0)


def _face_bbox(face: Any) -> dict[str, list[float]] | None:
    try:
        bb = face.bounding_box()
        return {"min": _rv(_xyz(bb.min)), "max": _rv(_xyz(bb.max))}
    except Exception:
        return None


def _union_bbox(boxes: Iterable[dict[str, list[float]] | None]) -> dict[str, list[float]] | None:
    valid = [b for b in boxes if b]
    if not valid:
        return None
    return {
        "min": [min(b["min"][i] for b in valid) for i in range(3)],
        "max": [max(b["max"][i] for b in valid) for i in range(3)],
    }


def _make_inside_probe(occ: dict[str, Any], part: Any) -> tuple[Callable[[Sequence[float]], bool], bool]:
    """Build a point-in-solid test over all solids of ``part``.

    Returns ``(inside_fn, available)``; when no classifier could be created
    (open shell / non solid) ``inside_fn`` always returns False and
    ``available`` is False so callers can fall back to bounding-box rules.
    """
    classifiers: list[Any] = []
    shapes: list[Any] = []
    try:
        shapes = list(part.solids())
    except Exception:
        shapes = []
    if not shapes:
        shapes = [part]
    for shape in shapes:
        try:
            classifiers.append(occ["BRepClass3d_SolidClassifier"](shape.wrapped))
        except Exception:
            continue
    gp_pnt = occ["gp_Pnt"]

    def _inside(point: Sequence[float]) -> bool:
        p = gp_pnt(float(point[0]), float(point[1]), float(point[2]))
        for classifier in classifiers:
            try:
                classifier.Perform(p, 1e-6)
                state = str(classifier.State()).rsplit(".", 1)[-1]
                if state in ("TopAbs_IN", "TopAbs_ON") or classifier.IsOnAFace():
                    return True
            except Exception:
                continue
        return False

    return _inside, bool(classifiers)


# --------------------------------------------------------------------------- cylinder merging

def _merge_cylinders(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge cylindrical faces lying on the same geometric cylinder."""
    ordered = sorted(
        raw,
        key=lambda c: (
            c["kind"], round(c["radius"], 3), tuple(round(v, 3) for v in c["axis_loc"]),
            round(c["t0"], 3), round(c["t1"], 3),
        ),
    )
    merged: list[dict[str, Any]] = []
    for rc in ordered:
        radius = float(rc["radius"])
        if radius < _MIN_CYL_RADIUS:
            continue
        d_face = _unit(rc["axis_dir"])
        u = _canon_dir(d_face)
        foot = _foot_on_axis(rc["axis_loc"], u)
        e0 = _add(rc["axis_loc"], _mul(d_face, rc["t0"]))
        e1 = _add(rc["axis_loc"], _mul(d_face, rc["t1"]))
        a0 = _axial_on(foot, u, e0)
        a1 = _axial_on(foot, u, e1)
        lo, hi = (a0, a1) if a0 <= a1 else (a1, a0)
        target: dict[str, Any] | None = None
        for m in merged:
            if m["kind"] != rc["kind"]:
                continue
            if abs(m["radius"] - radius) > _TOL_RADIUS:
                continue
            if _dot(m["axis"], u) < 0.9999:
                continue
            if _line_distance(m["axis_point"], m["axis"], foot, u) > _TOL_AXIS:
                continue
            if lo <= m["axial_max"] + _TOL_AXIAL_TOUCH and hi >= m["axial_min"] - _TOL_AXIAL_TOUCH:
                target = m
                break
        if target is None:
            target = {
                "kind": rc["kind"], "radius": radius, "axis": u, "axis_point": foot,
                "axial_min": lo, "axial_max": hi, "area": 0.0, "faces": [],
            }
            merged.append(target)
        target["axial_min"] = min(target["axial_min"], lo)
        target["axial_max"] = max(target["axial_max"], hi)
        target["area"] += float(rc["area"])
        target["faces"].append(rc)
    return merged


def _hole_is_through(cyl: dict[str, Any], inside: Callable[[Sequence[float]], bool]) -> bool:
    """Through test: probe just beyond both cylinder ends on a ring inside the wall."""
    u = cyl["axis"]
    p0 = cyl["axis_point"]
    radius = cyl["radius"]
    e1, e2 = _perp_basis(u)
    ring_r = radius * 0.5 if radius < 0.1 else max(radius - 0.02, 0.5 * radius)
    open_ends = 0
    for end_t, sign in ((cyl["axial_min"], -1.0), (cyl["axial_max"], 1.0)):
        end_pt = _add(p0, _mul(u, end_t + sign * _THROUGH_EPS))
        is_open = False
        for k in range(4):
            ang = k * math.pi / 2.0
            radial = _add(_mul(e1, math.cos(ang)), _mul(e2, math.sin(ang)))
            sample = _add(end_pt, _mul(radial, ring_r))
            if not inside(sample):
                is_open = True
                break
        if is_open:
            open_ends += 1
    return open_ends == 2


def _find_surface_anchor(cyl: dict[str, Any], inside: Callable[[Sequence[float]], bool],
                         has_probe: bool) -> tuple[float, float, float]:
    """Pick a real point on the cylindrical face (validated against the solid if possible)."""
    u = cyl["axis"]
    e1, e2 = _perp_basis(u)
    radius = cyl["radius"]
    is_hole = cyl["kind"] == "hole"
    eps = 0.02
    # Try the merged mid axial position first, then each contributing face's mid position
    # (in the canonical axis frame).
    axial_samples = [0.5 * (cyl["axial_min"] + cyl["axial_max"])]
    for rc in cyl["faces"]:
        d_face = _unit(rc["axis_dir"])
        a0 = _axial_on(cyl["axis_point"], u, _add(rc["axis_loc"], _mul(d_face, rc["t0"])))
        a1 = _axial_on(cyl["axis_point"], u, _add(rc["axis_loc"], _mul(d_face, rc["t1"])))
        axial_samples.append(0.5 * (a0 + a1))
    for axial in axial_samples:
        base = _add(cyl["axis_point"], _mul(u, axial))
        for k in range(8):
            ang = k * math.pi / 4.0
            radial = _add(_mul(e1, math.cos(ang)), _mul(e2, math.sin(ang)))
            surface_pt = _add(base, _mul(radial, radius))
            if not has_probe:
                return surface_pt
            outside_pt = _add(surface_pt, _mul(radial, eps))
            inside_pt = _add(surface_pt, _mul(radial, -eps))
            out_in = inside(outside_pt)
            in_in = inside(inside_pt)
            if is_hole and out_in and not in_in:
                return surface_pt
            if (not is_hole) and in_in and not out_in:
                return surface_pt
    base = _add(cyl["axis_point"], _mul(u, 0.5 * (cyl["axial_min"] + cyl["axial_max"])))
    return _add(base, _mul(e1, radius))


# --------------------------------------------------------------------------- planes / plate / datums

def _build_planes(raw_planes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(
        raw_planes,
        key=lambda p: (
            -round(p["area"], 3),
            round(p["centroid"][2], 3), round(p["centroid"][1], 3), round(p["centroid"][0], 3),
            round(p["normal"][2], 3), round(p["normal"][1], 3), round(p["normal"][0], 3),
        ),
    )
    planes: list[dict[str, Any]] = []
    for idx, p in enumerate(ordered, start=1):
        planes.append({
            "id": f"F-PLANE-{idx:02d}",
            "kind": "plane",
            "normal": _rv(_unit(p["normal"])),
            "point": _rv(p["point"]),
            "area": _r(p["area"]),
            "centroid": _rv(p["centroid"]),
            "bbox": p["bbox"] or {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
            "role_hint": None,
        })
    return planes


def _detect_plate(planes: list[dict[str, Any]]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    for idx, name in ((0, "x"), (1, "y"), (2, "z")):
        lows = [p for p in planes if p["normal"][idx] <= -_PLANE_ALIGN_COS]
        highs = [p for p in planes if p["normal"][idx] >= _PLANE_ALIGN_COS]
        if not lows or not highs:
            continue
        low = max(lows, key=lambda p: (p["area"], -p["centroid"][idx], p["id"]))
        high = max(highs, key=lambda p: (p["area"], p["centroid"][idx], p["id"]))
        distance = _r(high["point"][idx] - low["point"][idx])
        if distance <= 0.05:
            continue
        candidates.append({
            "axis": name,
            "normal": [1.0 if i == idx else 0.0 for i in range(3)],
            "distance": distance,
            "area_pair": _r(low["area"] + high["area"]),
            "area_low": _r(low["area"]),
            "area_high": _r(high["area"]),
            "plane_ids": [low["id"], high["id"]],
            "_low": low, "_high": high,
        })
    plate: dict[str, Any] = {
        "axis": None, "normal": None, "thickness": None, "base_face_id": None, "top_face_id": None,
        "area_pair": None, "thickness_candidates": [], "extent_planes": {},
    }
    if not candidates:
        return plate
    dominant = max(candidates, key=lambda c: (c["area_pair"], c["distance"]))
    dominant["_low"]["role_hint"] = "base"
    dominant["_high"]["role_hint"] = "top"
    extent_planes: dict[str, Any] = {}
    clean_candidates: list[dict[str, Any]] = []
    for c in candidates:
        extent_planes[c["axis"]] = {
            "low": c["plane_ids"][0], "high": c["plane_ids"][1], "distance": c["distance"],
        }
        clean_candidates.append({k: v for k, v in c.items() if not k.startswith("_")})
    plate.update({
        "axis": dominant["axis"],
        "normal": dominant["normal"],
        "thickness": dominant["distance"],
        "base_face_id": dominant["plane_ids"][0],
        "top_face_id": dominant["plane_ids"][1],
        "area_pair": dominant["area_pair"],
        "thickness_candidates": clean_candidates,
        "extent_planes": extent_planes,
    })
    return plate


def _is_axis_aligned(normal: Sequence[float]) -> bool:
    return max(abs(c) for c in normal) >= _PLANE_ALIGN_COS


def _pick_prismatic_datums(planes: list[dict[str, Any]]) -> tuple[dict[str, str | None], list[dict[str, Any]]]:
    """Orthogonal datum planes A/B/C: largest axis-aligned plane, then largest perpendicular ones."""
    candidates: dict[str, str | None] = {"A": None, "B": None, "C": None}
    datums: list[dict[str, Any]] = []
    if not planes:
        return candidates, datums
    rank_a = sorted(
        planes,
        key=lambda p: (
            0 if _is_axis_aligned(p["normal"]) else 1,
            -p["area"],
            p["centroid"][2], p["centroid"][0], p["centroid"][1],
            p["id"],
        ),
    )
    a = rank_a[0]
    candidates["A"] = a["id"]
    datums.append({
        "label": "A", "kind": "plane", "target": a["id"], "normal": list(a["normal"]),
        "anchor": list(a["centroid"]), "area": a["area"],
        "reason": f"最大面积轴对齐平面（面积 {a['area']} mm²）",
    })
    perp_a = [p for p in planes if p["id"] != a["id"] and abs(_dot(p["normal"], a["normal"])) <= 0.1]
    b = None
    if perp_a:
        b = sorted(
            perp_a,
            key=lambda p: (
                0 if _is_axis_aligned(p["normal"]) else 1,
                -p["area"],
                p["centroid"][0], p["centroid"][1], p["centroid"][2],
                p["id"],
            ),
        )[0]
        candidates["B"] = b["id"]
        datums.append({
            "label": "B", "kind": "plane", "target": b["id"], "normal": list(b["normal"]),
            "anchor": list(b["centroid"]), "area": b["area"],
            "reason": f"垂直于 A 的最大平面（面积 {b['area']} mm²）",
        })
    if b is not None:
        perp_ab = [
            p for p in planes
            if p["id"] not in (a["id"], b["id"])
            and abs(_dot(p["normal"], a["normal"])) <= 0.1
            and abs(_dot(p["normal"], b["normal"])) <= 0.1
        ]
        if perp_ab:
            c = sorted(
                perp_ab,
                key=lambda p: (
                    0 if _is_axis_aligned(p["normal"]) else 1,
                    -p["area"],
                    p["centroid"][1], p["centroid"][0], p["centroid"][2],
                    p["id"],
                ),
            )[0]
            candidates["C"] = c["id"]
            datums.append({
                "label": "C", "kind": "plane", "target": c["id"], "normal": list(c["normal"]),
                "anchor": list(c["centroid"]), "area": c["area"],
                "reason": f"同时垂直于 A、B 的最大平面（面积 {c['area']} mm²）",
            })
    return candidates, datums


# --------------------------------------------------------------------------- hole grouping / patterns

def _cluster_1d(values: Iterable[float], tol: float = _TOL_COORD) -> list[float]:
    clusters: list[list[float]] = []
    for v in sorted(float(x) for x in values):
        if clusters and v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _nearest_index(centers: Sequence[float], value: float, tol: float = _TOL_COORD) -> int | None:
    best_i, best_d = -1, tol
    for i, c in enumerate(centers):
        d = abs(c - value)
        if d <= best_d:
            best_i, best_d = i, d
    return None if best_i < 0 else best_i


def _uniform_value(values: Sequence[float], tol: float = _TOL_COORD) -> float | None:
    if len(values) < 2:
        return None
    diffs = [values[i + 1] - values[i] for i in range(len(values) - 1)]
    if max(diffs) - min(diffs) <= tol:
        return _r(sum(diffs) / len(diffs))
    return None


def _collinear(positions: Sequence[Sequence[float]], tol: float = _TOL_COORD
               ) -> tuple[bool, tuple[float, float], list[float]]:
    """Return (collinear, unit_direction, sorted_parameters_along_direction)."""
    n = len(positions)
    best = (-1.0, 0, 1)
    for i in range(n):
        for j in range(i + 1, n):
            d = math.hypot(positions[j][0] - positions[i][0], positions[j][1] - positions[i][1])
            if d > best[0]:
                best = (d, i, j)
    if best[0] <= tol:
        return False, (1.0, 0.0), []
    ax, ay = positions[best[1]]
    bx, by = positions[best[2]]
    ux, uy = (bx - ax) / best[0], (by - ay) / best[0]
    for p in positions:
        perp = abs((p[0] - ax) * uy - (p[1] - ay) * ux)
        if perp > tol:
            return False, (ux, uy), []
    params = sorted((p[0] - ax) * ux + (p[1] - ay) * uy for p in positions)
    return True, (ux, uy), params


def _pattern_2d(positions: list[list[float]]) -> dict[str, Any]:
    info: dict[str, Any] = {
        "pattern": "other",
        "pitch_x": None, "pitch_y": None, "pitch": None, "pitch_direction": None,
        "grid_shape": None, "pcd": None, "pattern_center": None, "angle_step_deg": None,
        "notes": [],
    }
    n = len(positions)
    if n == 0:
        return info
    if n == 1:
        info["pattern"] = "single"
        return info
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    xc = _cluster_1d(xs)
    yc = _cluster_1d(ys)
    # 1) grid: full Cartesian product of >=2 x and >=2 y positions (checked before polar,
    #    so a square 2x2 pattern is a grid and not a 4-hole bolt circle).
    if len(xc) >= 2 and len(yc) >= 2 and len(xc) * len(yc) == n:
        cells: set[tuple[int, int]] = set()
        ok = True
        for p in positions:
            ix = _nearest_index(xc, p[0])
            iy = _nearest_index(yc, p[1])
            if ix is None or iy is None or (ix, iy) in cells:
                ok = False
                break
            cells.add((ix, iy))
        if ok and len(cells) == n:
            info["pattern"] = "grid"
            info["grid_shape"] = [len(xc), len(yc)]
            info["pitch_x"] = _uniform_value(xc)
            info["pitch_y"] = _uniform_value(yc)
            notes = [f"{len(xc)}×{len(yc)} 网格分布"]
            if info["pitch_x"] is not None:
                notes.append(f"X 间距 {info['pitch_x']}")
            else:
                notes.append("X 方向非等距")
            if info["pitch_y"] is not None:
                notes.append(f"Y 间距 {info['pitch_y']}")
            else:
                notes.append("Y 方向非等距")
            info["notes"] = ["，".join(notes)]
            return info
    # 2) linear: all centres collinear
    col, (ux, uy), params = _collinear(positions)
    if col:
        info["pattern"] = "linear"
        diffs = [params[i + 1] - params[i] for i in range(len(params) - 1)]
        pitch = _r(sum(diffs) / len(diffs)) if diffs and (max(diffs) - min(diffs)) <= _TOL_COORD else None
        is_x = abs(uy) <= 0.02
        is_y = abs(ux) <= 0.02
        if pitch is not None:
            if is_x:
                info["pitch_x"] = pitch
            elif is_y:
                info["pitch_y"] = pitch
            else:
                info["pitch"] = pitch
                info["pitch_direction"] = [_r(ux), _r(uy)]
        axis_txt = "X" if is_x else ("Y" if is_y else "斜向")
        if pitch is not None:
            info["notes"] = [f"{n} 孔沿 {axis_txt} 方向等距排列，间距 {pitch}"]
        else:
            info["notes"] = [f"{n} 孔共线排列（非等距）"]
        return info
    # 3) polar: >=3 holes, equal radius about the centroid, equal angular steps within 1 deg
    if n >= 3:
        cx = sum(xs) / n
        cy = sum(ys) / n
        radii = [math.hypot(p[0] - cx, p[1] - cy) for p in positions]
        r_mean = sum(radii) / n
        if (max(radii) - min(radii)) <= _TOL_COORD and r_mean >= 0.5:
            angles = sorted(math.atan2(p[1] - cy, p[0] - cx) for p in positions)
            gaps = [angles[i + 1] - angles[i] for i in range(n - 1)]
            gaps.append(2.0 * math.pi - (angles[-1] - angles[0]))
            expected = 2.0 * math.pi / n
            if all(abs(g - expected) <= math.radians(1.0) + 1e-9 for g in gaps):
                info["pattern"] = "polar"
                info["pcd"] = _r(2.0 * r_mean)
                info["pattern_center"] = [_r(cx), _r(cy)]
                info["angle_step_deg"] = _r(360.0 / n)
                info["notes"] = [
                    f"{n} 孔均布于 Ø{info['pcd']} 分布圆（{_r(360.0 / n)}° 等分）"
                ]
                return info
    return info


def _build_hole_groups(holes: list[dict[str, Any]], bbox: dict[str, list[float]]) -> list[dict[str, Any]]:
    """Cluster holes by (diameter, through, depth, parallel axis) and analyse patterns."""
    ordered = sorted(holes, key=lambda h: (-round(h["diameter"], 4), h["id"]))
    clusters: list[dict[str, Any]] = []
    for h in ordered:
        placed = False
        for c in clusters:
            if abs(c["diameter"] - h["diameter"]) > 0.01:
                continue
            if c["through"] != h["through"]:
                continue
            if _dot(c["axis"], h["axis"]) < 0.9999:
                continue
            if not _same_depth(c["depth"], h["depth"]):
                continue
            c["holes"].append(h)
            placed = True
            break
        if not placed:
            clusters.append({
                "diameter": h["diameter"], "through": h["through"], "depth": h["depth"],
                "axis": h["axis"], "holes": [h],
            })
    xmin, ymin = bbox["min"][0], bbox["min"][1]
    xmax, ymax = bbox["max"][0], bbox["max"][1]
    groups: list[dict[str, Any]] = []
    for c in clusters:
        hs = c["holes"]
        is_z = _axis_letter(c["axis"]) == "z"
        # deterministic hole order inside the group: positions (Z) then id
        hs_sorted = sorted(
            hs,
            key=lambda h: (
                0 if is_z else 1,
                round(h["position_2d"][0], 3) if is_z and h["position_2d"] else 0.0,
                round(h["position_2d"][1], 3) if is_z and h["position_2d"] else 0.0,
                h["id"],
            ),
        )
        positions = [[h["position_2d"][0], h["position_2d"][1]] for h in hs_sorted if is_z and h["position_2d"]]
        count = len(hs_sorted)
        diameter = _r(sum(h["diameter"] for h in hs_sorted) / count)
        through = bool(c["through"])
        depth = None if through else _r(sum(h["depth"] for h in hs_sorted) / count)
        if is_z and len(positions) == count:
            pinfo = _pattern_2d(positions)
        else:
            pinfo = _pattern_2d([])
            pinfo["pattern"] = "single" if count == 1 else "other"
            pinfo["notes"] = ["非 Z 向孔组：仅统计数量与直径"] + (
                ["单孔"] if count == 1 else ["轴线不平行于 Z，不进行平面阵列识别"]
            )
        edge_distances: list[list[float]] = []
        min_edge_center: float | None = None
        min_edge: float | None = None
        if positions:
            radius = diameter / 2.0
            for x, y in positions:
                ds = [_r(x - xmin), _r(xmax - x), _r(y - ymin), _r(ymax - y)]
                edge_distances.append(ds)
                m = min(ds)
                if min_edge_center is None or m < min_edge_center:
                    min_edge_center = m
            if min_edge_center is not None:
                min_edge = _r(min_edge_center - radius)
        groups.append({
            "count": count,
            "diameter": diameter,
            "through": through,
            "depth": depth,
            "hole_ids": [h["id"] for h in hs_sorted],
            "axis": list(c["axis"]),
            "positions": positions,
            "pattern": pinfo["pattern"],
            "pitch_x": pinfo["pitch_x"],
            "pitch_y": pinfo["pitch_y"],
            "pitch": pinfo["pitch"],
            "pitch_direction": pinfo["pitch_direction"],
            "grid_shape": pinfo["grid_shape"],
            "pcd": pinfo["pcd"],
            "pattern_center": pinfo["pattern_center"],
            "angle_step_deg": pinfo["angle_step_deg"],
            "edge_distances": edge_distances,
            "min_edge_center_distance": _r(min_edge_center) if min_edge_center is not None else None,
            "min_edge_distance": min_edge,
            "notes": pinfo["notes"],
        })
    groups.sort(key=lambda g: (-round(g["diameter"], 4), -g["count"], g["axis"], g["through"],
                               g["depth"] if g["depth"] is not None else -1.0))
    for idx, g in enumerate(groups, start=1):
        g["id"] = f"G-HOLE-{idx:02d}"
    # keep "id" as the first key for readability
    return [{"id": g["id"], **{k: v for k, v in g.items() if k != "id"}} for g in groups]


def _same_depth(a: float | None, b: float | None) -> bool:
    if (a is None) != (b is None):
        return False
    if a is None or b is None:
        return True
    return abs(float(a) - float(b)) <= 0.05


def _build_concentric(holes: list[dict[str, Any]]) -> dict[str, Any]:
    """Coaxial hole stacks (counterbore / countersink / stepped bore evidence)."""
    lines: list[dict[str, Any]] = []
    ordered = sorted(holes, key=lambda h: (-round(h["diameter"], 4), h["id"]))
    for h in ordered:
        target = None
        for line in lines:
            if _dot(line["axis"], h["axis"]) < 0.9999:
                continue
            if _line_distance(line["axis_point"], line["axis"], h["axis_point"], h["axis"]) > _TOL_COORD:
                continue
            target = line
            break
        if target is None:
            target = {"axis": h["axis"], "axis_point": h["axis_point"], "holes": []}
            lines.append(target)
        target["holes"].append(h)
    steps: list[dict[str, Any]] = []
    for line in lines:
        if len(line["holes"]) < 2:
            continue
        hs = sorted(line["holes"], key=lambda h: (h["diameter"], h["id"]))
        letter = _axis_letter(line["axis"])
        center = None
        if letter == "z":
            center = [_r(line["axis_point"][0]), _r(line["axis_point"][1])]
        steps.append({
            "axis": list(line["axis"]),
            "axis_point": _rv(line["axis_point"]),
            "center": center,
            "diameters": [_r(h["diameter"]) for h in hs],
            "hole_ids": [h["id"] for h in hs],
            "through": any(h["through"] for h in hs),
            "max_diameter": _r(max(h["diameter"] for h in hs)),
            "min_diameter": _r(min(h["diameter"] for h in hs)),
        })
    steps.sort(key=lambda s: (-s["max_diameter"], s["axis"], s["axis_point"]))
    return {"coaxial_steps": steps, "count": len(steps)}


# --------------------------------------------------------------------------- main entry point

def _empty_result() -> dict[str, Any]:
    zero = [0.0, 0.0, 0.0]
    return {
        "schema_version": SCHEMA_VERSION,
        "units": "mm",
        "bbox": {"min": list(zero), "max": list(zero), "size": list(zero), "center": list(zero)},
        "volume_mm3": None,
        "faces": [], "cylinders": [], "conical_faces": [], "toroidal_faces": [],
        "chamfers": [], "fillets": [], "holes": [], "hole_groups": [],
        "concentric": {"coaxial_steps": [], "count": 0},
        "plate": {
            "axis": None, "normal": None, "thickness": None, "base_face_id": None,
            "top_face_id": None, "area_pair": None, "thickness_candidates": [], "extent_planes": {},
        },
        "datum_candidates": {"A": None, "B": None, "C": None},
        "datums": [],
        "counts": {
            "planes": 0, "cylinders": 0, "holes": 0, "bosses": 0,
            "cones": 0, "tori": 0, "hole_groups": 0,
        },
    }


def extract_brep_features(part: Any) -> dict[str, Any]:
    """Extract deterministic, JSON-serialisable machining features from a build123d shape."""
    result = _empty_result()
    if part is None:
        return result
    occ = _load_occ()
    try:
        bb = part.bounding_box()
        bb_min = _xyz(bb.min)
        bb_max = _xyz(bb.max)
        # Guard against inverted boxes from empty compounds.
        if any(bb_max[i] < bb_min[i] for i in range(3)):
            bb_min, bb_max = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    except Exception:
        bb_min, bb_max = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    bbox = {
        "min": _rv(bb_min),
        "max": _rv(bb_max),
        "size": _rv([bb_max[i] - bb_min[i] for i in range(3)]),
        "center": _rv([0.5 * (bb_min[i] + bb_max[i]) for i in range(3)]),
    }
    result["bbox"] = bbox
    try:
        volume = float(part.volume)
        if math.isfinite(volume) and volume > 0:
            result["volume_mm3"] = _r(volume, 3)
    except Exception:
        pass
    try:
        faces = list(part.faces())
    except Exception:
        faces = []
    if not faces:
        return result

    inside, has_probe = _make_inside_probe(occ, part)
    adaptor_cls = occ["BRepAdaptor_Surface"]

    raw_planes: list[dict[str, Any]] = []
    raw_cyls: list[dict[str, Any]] = []
    raw_cones: list[dict[str, Any]] = []
    raw_tori: list[dict[str, Any]] = []

    for face in faces:
        try:
            wrapped = face.wrapped
            adaptor = adaptor_cls(wrapped)
            kind = _surface_kind(adaptor.GetType())
            if kind == "other":
                continue
            area = float(face.area)
            if not (math.isfinite(area) and area > 1e-9):
                continue
            u0, u1 = float(adaptor.FirstUParameter()), float(adaptor.LastUParameter())
            v0, v1 = float(adaptor.FirstVParameter()), float(adaptor.LastVParameter())
            um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
            normal = _face_normal(occ, wrapped, um, vm)
            centroid = _face_centroid(occ, wrapped)
            fbb = _face_bbox(face)
        except Exception:
            continue

        if kind == "plane":
            try:
                pln = adaptor.Plane()
                loc = _xyz(pln.Location())
            except Exception:
                loc = centroid
            if normal is None:
                try:
                    pln = adaptor.Plane()
                    d = _xyz(pln.Axis().Direction())
                    reversed_face = str(wrapped.Orientation()).rsplit(".", 1)[-1] == "TopAbs_REVERSED"
                    normal = _unit(_mul(d, -1.0 if reversed_face else 1.0))
                except Exception:
                    normal = (0.0, 0.0, 1.0)
            raw_planes.append({
                "normal": _unit(normal), "point": loc, "area": area,
                "centroid": centroid, "bbox": fbb,
            })
        elif kind == "cylinder":
            try:
                cyl = adaptor.Cylinder()
                ax = cyl.Axis()
                loc = _xyz(ax.Location())
                d = _unit(_xyz(ax.Direction()))
                radius = float(cyl.Radius())
                p0 = _xyz(adaptor.Value(um, v0))
                p1 = _xyz(adaptor.Value(um, v1))
                t0 = _dot(_sub(p0, loc), d)
                t1 = _dot(_sub(p1, loc), d)
                # hole vs boss: outward normal points toward the axis for a hole
                pm = _xyz(adaptor.Value(um, vm))
                rel = _sub(pm, loc)
                radial = _sub(rel, _mul(d, _dot(rel, d)))
                hole_like = False
                if normal is not None and _norm(radial) > 1e-9:
                    hole_like = _dot(normal, radial) < 0.0
                raw_cyls.append({
                    "axis_dir": d, "axis_loc": loc, "radius": radius,
                    "t0": min(t0, t1), "t1": max(t0, t1),
                    "kind": "hole" if hole_like else "boss",
                    "area": area, "centroid": centroid, "bbox": fbb,
                })
            except Exception:
                continue
        elif kind == "cone":
            try:
                cone = adaptor.Cone()
                ax = cone.Axis()
                loc = _xyz(ax.Location())
                d = _unit(_xyz(ax.Direction()))
                ref_r = float(cone.RefRadius())
                semi = float(cone.SemiAngle())
                sin_s, cos_s = math.sin(semi), math.cos(semi)
                r0 = ref_r + v0 * sin_s
                r1 = ref_r + v1 * sin_s
                z0 = v0 * cos_s
                z1 = v1 * cos_s
                u = _canon_dir(d)
                foot = _foot_on_axis(loc, u)
                e0 = _add(loc, _mul(d, z0))
                e1 = _add(loc, _mul(d, z1))
                a0 = _axial_on(foot, u, e0)
                a1 = _axial_on(foot, u, e1)
                # axial position of the small-radius end in the canonical frame
                small_z = z0 if r0 <= r1 else z1
                a_small = _axial_on(foot, u, _add(loc, _mul(d, small_z)))
                raw_cones.append({
                    "ref_radius": ref_r, "semi_angle_deg": math.degrees(semi),
                    "axis": u, "axis_point": foot,
                    "axial_min": min(a0, a1), "axial_max": max(a0, a1),
                    "r_min": min(r0, r1), "r_max": max(r0, r1), "a_small": a_small,
                    "area": area, "centroid": centroid, "bbox": fbb,
                })
            except Exception:
                continue
        elif kind == "torus":
            try:
                tor = adaptor.Torus()
                ax = tor.Axis()
                loc = _xyz(ax.Location())
                d = _unit(_xyz(ax.Direction()))
                raw_tori.append({
                    "major_radius": float(tor.MajorRadius()),
                    "minor_radius": float(tor.MinorRadius()),
                    "axis": _canon_dir(d), "axis_point": loc,
                    "area": area, "centroid": centroid, "bbox": fbb,
                })
            except Exception:
                continue

    # ------------------------------------------------------------------ cylinders
    merged = _merge_cylinders(raw_cyls)
    # drop negligible boss fragments (fillet noise); never drop real holes
    merged = [m for m in merged if not (m["kind"] == "boss" and m["area"] < _MIN_BOSS_AREA)]
    merged.sort(key=lambda m: (
        -round(m["area"], 3), m["kind"], -round(m["radius"], 4),
        tuple(round(v, 3) for v in m["axis"]), tuple(round(v, 3) for v in m["axis_point"]),
        round(m["axial_min"], 3), round(m["axial_max"], 3),
    ))
    size = bbox["size"]
    cylinders: list[dict[str, Any]] = []
    for idx, m in enumerate(merged, start=1):
        u = _unit(m["axis"])
        foot = _foot_on_axis(m["axis_point"], u)
        length = m["axial_max"] - m["axial_min"]
        total_area = float(m["area"])
        cxs = [f["centroid"] for f in m["faces"]]
        if total_area > 0:
            centroid = tuple(
                sum(f["area"] * c[i] for f, c in zip(m["faces"], cxs)) / total_area for i in range(3)
            )
        else:
            centroid = (0.0, 0.0, 0.0)
        mid_t = 0.5 * (m["axial_min"] + m["axial_max"])
        axis_mid = _add(foot, _mul(u, mid_t))
        anchor = _find_surface_anchor(m, inside, has_probe)
        through = False
        if m["kind"] == "hole":
            if has_probe:
                through = _hole_is_through(m, inside)
            else:
                through = length >= _projected_extent(u, size) - _TOL_THROUGH
        cylinders.append({
            "id": f"F-CYL-{idx:02d}",
            "kind": m["kind"],
            "radius": _r(m["radius"]),
            "diameter": _r(2.0 * m["radius"]),
            "axis": _rv(u),
            "axis_point": _rv(foot),
            "axial_min": _r(m["axial_min"]),
            "axial_max": _r(m["axial_max"]),
            "length": _r(length),
            "through": bool(through),
            "face_count": len(m["faces"]),
            "face_areas": [_r(f["area"]) for f in m["faces"]],
            "area": _r(total_area),
            "surface_anchor": _rv(anchor),
            "axis_mid": _rv(axis_mid),
            "centroid": _rv(centroid),
            "bbox": _union_bbox(f["bbox"] for f in m["faces"]) or {
                "min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0],
            },
        })

    # ------------------------------------------------------------------ holes
    holes: list[dict[str, Any]] = []
    hole_cyls = [c for c in cylinders if c["kind"] == "hole"]
    hole_cyls.sort(key=lambda c: (
        -round(c["diameter"], 4), tuple(c["axis"]),
        round(c["axis_point"][0], 3), round(c["axis_point"][1], 3), round(c["axis_point"][2], 3),
        c["id"],
    ))
    for idx, c in enumerate(hole_cyls, start=1):
        letter = _axis_letter(c["axis"])
        position_2d = None
        if letter == "z":
            position_2d = [_r(c["axis_point"][0]), _r(c["axis_point"][1])]
        holes.append({
            "id": f"H-{idx:02d}",
            "cylinder_id": c["id"],
            "diameter": c["diameter"],
            "radius": c["radius"],
            "axis": list(c["axis"]),
            "axis_point": list(c["axis_point"]),
            "through": c["through"],
            "depth": None if c["through"] else c["length"],
            "length": c["length"],
            "position_2d": position_2d,
            "axial_min": c["axial_min"],
            "axial_max": c["axial_max"],
            "surface_anchor": list(c["surface_anchor"]),
            "bbox": c["bbox"],
            "centroid": c["centroid"],
        })

    # ------------------------------------------------------------------ cones -> chamfers
    raw_cones.sort(key=lambda c: (
        -round(c["area"], 3), tuple(round(v, 3) for v in c["axis"]),
        tuple(round(v, 3) for v in c["axis_point"]), round(c["axial_min"], 3),
    ))
    conical_faces: list[dict[str, Any]] = []
    chamfers: list[dict[str, Any]] = []
    for idx, c in enumerate(raw_cones, start=1):
        cid = f"F-CONE-{idx:02d}"
        countersink = False
        for h in holes:
            if _dot(h["axis"], c["axis"]) < 0.999:
                continue
            if _line_distance(h["axis_point"], h["axis"], c["axis_point"], c["axis"]) > 0.05:
                continue
            if abs(h["radius"] - c["r_min"]) > 0.05:
                continue
            if (h["axial_max"] + 0.1 >= c["a_small"] >= h["axial_max"] - 0.1) or (
                h["axial_min"] - 0.1 <= c["a_small"] <= h["axial_min"] + 0.1
            ):
                countersink = True
                break
        conical_faces.append({
            "id": cid,
            "ref_radius": _r(c["ref_radius"]),
            "semi_angle_deg": _r(c["semi_angle_deg"]),
            "included_angle_deg": _r(2.0 * abs(c["semi_angle_deg"])),
            "axis": _rv(c["axis"]),
            "axis_point": _rv(c["axis_point"]),
            "axial_min": _r(c["axial_min"]),
            "axial_max": _r(c["axial_max"]),
            "length": _r(c["axial_max"] - c["axial_min"]),
            "r_min": _r(c["r_min"]),
            "r_max": _r(c["r_max"]),
            "area": _r(c["area"]),
            "centroid": _rv(c["centroid"]),
            "bbox": c["bbox"] or {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
            "kind_hint": "countersink" if countersink else "chamfer",
        })
        leg = abs(c["r_max"] - c["r_min"])
        chamfers.append({
            "id": f"CH-{idx:02d}",
            "size_estimate": _r(leg) if leg > 1e-4 else None,
            "face_ids": [cid],
            "kind": "countersink" if countersink else "chamfer",
            "chamfer_like": True,
            "semi_angle_deg": _r(c["semi_angle_deg"]),
            "area": _r(c["area"]),
            "anchor": _rv(c["centroid"]),
        })

    # ------------------------------------------------------------------ tori -> fillets
    raw_tori.sort(key=lambda t: (
        round(t["minor_radius"], 3), -round(t["major_radius"], 3),
        tuple(round(v, 3) for v in t["centroid"]),
    ))
    toroidal_faces: list[dict[str, Any]] = []
    fillet_groups: list[dict[str, Any]] = []
    for idx, t in enumerate(raw_tori, start=1):
        tid = f"F-TORUS-{idx:02d}"
        toroidal_faces.append({
            "id": tid,
            "major_radius": _r(t["major_radius"]),
            "minor_radius": _r(t["minor_radius"]),
            "axis": _rv(t["axis"]),
            "axis_point": _rv(t["axis_point"]),
            "area": _r(t["area"]),
            "centroid": _rv(t["centroid"]),
            "bbox": t["bbox"] or {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
        })
        target = None
        for g in fillet_groups:
            if abs(g["radius"] - t["minor_radius"]) <= 0.01:
                target = g
                break
        if target is None:
            target = {
                "radius": float(t["minor_radius"]), "face_ids": [], "area": 0.0,
                "anchor": t["centroid"],
            }
            fillet_groups.append(target)
        target["face_ids"].append(tid)
        target["area"] += float(t["area"])
    fillets = [
        {
            "id": f"FIL-{idx:02d}",
            "radius": _r(g["radius"]),
            "face_ids": g["face_ids"],
            "count": len(g["face_ids"]),
            "area": _r(g["area"]),
            "anchor": _rv(g["anchor"]),
        }
        for idx, g in enumerate(fillet_groups, start=1)
    ]

    # ------------------------------------------------------------------ planes / plate / groups
    planes = _build_planes(raw_planes)
    plate = _detect_plate(planes)
    hole_groups = _build_hole_groups(holes, bbox)
    concentric = _build_concentric(holes)
    datum_candidates, datums = _pick_prismatic_datums(planes)

    result.update({
        "faces": planes,
        "cylinders": cylinders,
        "conical_faces": conical_faces,
        "toroidal_faces": toroidal_faces,
        "chamfers": chamfers,
        "fillets": fillets,
        "holes": holes,
        "hole_groups": hole_groups,
        "concentric": concentric,
        "plate": plate,
        "datum_candidates": datum_candidates,
        "datums": datums,
        "counts": {
            "planes": len(planes),
            "cylinders": len(cylinders),
            "holes": len(holes),
            "bosses": len(cylinders) - len(holes),
            "cones": len(conical_faces),
            "tori": len(toroidal_faces),
            "hole_groups": len(hole_groups),
        },
    })
    return result


def _projected_extent(axis: Sequence[float], size: Sequence[float]) -> float:
    return abs(axis[0]) * size[0] + abs(axis[1]) * size[1] + abs(axis[2]) * size[2]
