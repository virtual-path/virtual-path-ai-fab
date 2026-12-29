"""Automatic QA gate for MBD-driven engineering drawings.

Cross-checks the semantic MBD model (``mbd.build_mbd``) against the *manifest*
written by the drawing engine (what was actually drawn and bound on the sheet),
against known artifact facts and against the DFM review.  A failed check blocks
publishing; warnings never block.

Public API
----------
``run_qa_gate(mbd, manifest, artifacts=None, dfm=None, today=None) -> dict``
``empty_manifest() -> dict``

Manifest schema (produced by the drawing engine)::

    {
      "sheet": {"width": 297, "height": 210, "unit": "mm", "scale": 0.5,
                "scale_label": "1:2", "projection": "first_angle",
                "frame": [x0, y0, x1, y1], "title_block": [x0, y0, x1, y1]},
      "views": [{"id": "main"|"top"|"left"|"iso"|..., "label": "主视图",
                 "cell": [x0, y0, x1, y1], "geometry_count": int,
                 "bbox_on_sheet": [xmin, ymin, xmax, ymax] | None,
                 "hidden_count": int}],
      "annotations": {
        "dimensions": [{"id": "D-..", "kind": "overall"|"thickness"|"hole_group"|
                        "hole_position"|..., "axis"?: "x"|"y"|"z",
                        "targets": [feature ids], "text": "..", "value"?: number,
                        "anchor_sheet"?: [sx, sy], "view"?: "main",
                        "group_id"?: "G-HOLE-01", "value_type"?: "edge_distance"|...}],
        "roughness": [{"id"?: "R-..", "value": "Ra1.6", "target": "F-..",
                       "anchor_sheet": [sx, sy], "view"?: ".."}],
        "gdt": [{"id"?: "T-..", "characteristic": "flatness"|..., "tolerance": 0.05 | "Ø0.2",
                 "datums": ["A"], "targets": ["F-.."], "anchor_sheet": [sx, sy],
                 "view"?: "..", "datums_valid"?: bool}],
        "datums": [{"label": "A", "target": "F-..", "anchor_sheet": [sx, sy], "view"?: ".."}],
        "tech_requirements": ["..."],
        "title_block": {"part_name", "drawing_number", "revision", "material", "scale",
                        "quantity", "mass_kg", "date", "projection", "unit", "design", ...},
        "general_notes": {"roughness": "其余 Ra12.5", "linear_tolerance": "GB/T 1804-m",
                          "geometric_tolerance": "GB/T 1184-K"}
      }
    }

``artifacts`` (optional facts known by the worker; missing keys are treated as
unknown and skipped, except svg/dxf bytes which are required when the dict is
given)::

    {"svg_bytes": int, "dxf_bytes": int, "pdf_bytes": int | None,
     "dxf_audit_errors": int | None, "dxf_audit_fixes": int | None,
     "step_bytes"?: int, "files"?: {...}}

Checks (id, hard gate when ``fail``)
------------------------------------
1.  ``MBD-STRUCTURE``      validate_mbd(mbd) has no errors.
2.  ``VIEWS-PRESENT``      main + >=1 orthographic view + iso view exist, each with
                           geometry_count > 0, bbox_on_sheet inside its cell and the
                           sheet frame (+1.5 mm tolerance).
3.  ``OVERALL-DIMS``       manifest overall dims for X/Y/Z equal bbox_mm (+-0.05 mm),
                           targets exist.
4.  ``THICKNESS-DIM``      if MBD has a thickness dim, manifest has a matching one.
5.  ``HOLE-CALLOUTS``      every MBD hole group has a manifest hole_group callout
                           covering count + diameter, bound to the group / hole ids,
                           plus >=1 locating dimension bound to the group.
6.  ``ROUGHNESS-BOUND``    >=1 manifest roughness entry; targets exist; anchors inside
                           frame (+1 mm); MBD general roughness note present.
7.  ``GDT-BOUND``          >=1 manifest GD&T entry; targets exist; referenced datum
                           labels exist in manifest datums and MBD datums; flatness
                           has empty datums; position/concentricity/runout have datums;
                           anchors inside frame (+1 mm).
8.  ``DATUMS-VALID``       MBD datums have manifest datum entries bound to the same
                           existing targets with anchors inside frame (+1 mm); labels
                           distinct; at least A; normals exist.
9.  ``TECH-REQUIREMENTS``  manifest tech_requirements >= 4 lines, contain the material
                           name, GB/T 1804, GB/T 1184, 表面不得有划伤 or 去毛刺; count
                           matches MBD notes.
10. ``TITLE-BLOCK``         drawing_number / revision / material / scale / quantity /
                           mass (2 %) / date (= generated_at, real, <= today) /
                           projection (first angle) / unit mm.
11. ``ARTIFACTS``           svg_bytes > 0, dxf_bytes > 0, dxf_audit_errors == 0,
                           pdf_bytes > 0 when the key is present and not None.
12. ``DFM-SEVERITY``        any DFM item with severity "error" blocks publishing.
13. ``MODEL-HASH``          geometry_sha256 is 64 hex (not a placeholder); step_bytes
                           positive when provided / when artifacts carry a STEP file.
14. ``WEIGHT-CONSISTENCY``  |mass_kg - volume_mm3 * density_g_cm3 / 1e6| <=
                           max(0.002 kg, 1 % of mass_kg).

Result::

    {"status": "passed" | "warnings" | "failed",
     "checks": [{"id", "title", "status": "pass"|"warn"|"fail", "detail"}],
     "errors": ["<CHECK-ID>: <detail>", ...],
     "warnings": ["<CHECK-ID>: <detail>", ..., "DFM <RULE>: <message>"],
     "dfm": {"items": [...], "summary": {...}} | None,
     "generated_at": "YYYY-MM-DD",
     "gate": {"publishable": bool, "blocked_reasons": [...]},
     "summary": {"pass": n, "warn": n, "fail": n}}

``publishable`` is True iff no check failed.  ``status`` is ``failed`` when any
check failed, else ``warnings`` when any check or DFM warning exists, else
``passed``.  ``summary`` counts check statuses.
"""
from __future__ import annotations

import math
import re
from datetime import date
from typing import Any, Callable, Sequence

try:  # package import (backend tests)
    from .dfm import review_dfm
    from .mbd import normalize_date, parse_tolerance, validate_mbd
except ImportError:  # pragma: no cover - worker: cad dir on sys.path
    from dfm import review_dfm
    from mbd import normalize_date, parse_tolerance, validate_mbd

__all__ = ["run_qa_gate", "empty_manifest", "QA_CHECK_IDS"]

QA_CHECK_IDS = (
    "MBD-STRUCTURE", "VIEWS-PRESENT", "OVERALL-DIMS", "THICKNESS-DIM", "HOLE-CALLOUTS",
    "ROUGHNESS-BOUND", "GDT-BOUND", "DATUMS-VALID", "TECH-REQUIREMENTS", "TITLE-BLOCK",
    "ARTIFACTS", "DFM-SEVERITY", "MODEL-HASH", "WEIGHT-CONSISTENCY",
)

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DIAMETER_RE = re.compile(r"[Ø⌀∅]\s*([0-9]+(?:\.[0-9]+)?)")
_COUNT_RE = re.compile(r"^\s*(\d+)\s*[×xX*]")

_VIEW_CLIP_TOL = 1.5
_ANCHOR_TOL = 1.0
_DIM_TOL = 0.05

_CHECK_TITLES = {
    "MBD-STRUCTURE": "MBD 结构完整性",
    "VIEWS-PRESENT": "视图齐全且投影未越界",
    "OVERALL-DIMS": "总体尺寸 X/Y/Z 齐全且与模型一致",
    "THICKNESS-DIM": "板厚尺寸与模型一致",
    "HOLE-CALLOUTS": "孔组标注与定位尺寸齐全",
    "ROUGHNESS-BOUND": "粗糙度标注已绑定到真实特征",
    "GDT-BOUND": "形位公差绑定与基准引用有效",
    "DATUMS-VALID": "基准定义与图面标注一致",
    "TECH-REQUIREMENTS": "技术要求完整且与 MBD 一致",
    "TITLE-BLOCK": "标题栏信息与 MBD 一致",
    "ARTIFACTS": "交付产物（SVG/DXF/PDF）有效",
    "DFM-SEVERITY": "DFM 无严重（error）问题",
    "MODEL-HASH": "几何哈希与 STEP 字节数可追溯",
    "WEIGHT-CONSISTENCY": "重量与体积×密度一致",
}


def empty_manifest() -> dict[str, Any]:
    """Minimal A4 landscape manifest skeleton (no views / annotations yet)."""
    return {
        "sheet": {
            "width": 297.0, "height": 210.0, "unit": "mm", "scale": 1.0, "scale_label": "1:1",
            "projection": "first_angle", "frame": [10.0, 10.0, 287.0, 200.0],
            "title_block": [159.0, 10.0, 287.0, 54.0],
        },
        "views": [],
        "annotations": {
            "dimensions": [], "roughness": [], "gdt": [], "datums": [],
            "tech_requirements": [], "title_block": {}, "general_notes": {},
        },
    }


# --------------------------------------------------------------------------- small helpers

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


def _quad(value: Any) -> tuple[float, float, float, float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 4 and all(_num(c) is not None for c in value):
        return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))
    return None


def _dicts(value: Any) -> list[dict[str, Any]]:
    """Filter a manifest/MBD list down to dict entries (tolerates malformed input)."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _dim_value(dim: dict[str, Any]) -> float | None:
    """Numeric value of a dimension: explicit ``value``, else the first number in ``text``."""
    val = _num(dim.get("value"))
    if val is not None:
        return val
    text = dim.get("text")
    if isinstance(text, str):
        match = _NUMBER_RE.search(text)
        if match:
            try:
                return float(match.group(0))
            except ValueError:
                return None
    return None


def _parse_scale(value: Any) -> float | None:
    """Parse a drawing scale label like '1:2' -> 0.5, '2:1' -> 2.0, '1:1.5' -> 0.6667."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        return v if math.isfinite(v) and v > 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip().replace("：", ":").replace(" ", "")
    if ":" not in text:
        return None
    left, _, right = text.partition(":")
    try:
        a, b = float(left), float(right)
    except ValueError:
        return None
    if not (math.isfinite(a) and math.isfinite(b)) or a <= 0 or b <= 0:
        return None
    return a / b


def _datum_tokens(ref: Any) -> list[str]:
    """'A' -> ['A']; 'A-B' (common datum) -> ['A', 'B']."""
    if not isinstance(ref, str):
        return []
    return [part.strip() for part in ref.split("-") if part.strip()]


def _view_role(view: dict[str, Any]) -> str:
    vid = str(view.get("id") or "").strip().lower()
    label = str(view.get("label") or "")
    low = label.lower()
    if vid == "iso" or "轴测" in label or "iso" in low or "等轴" in label:
        return "iso"
    if vid == "main" or "主视图" in label:
        return "main"
    if vid in ("top", "left", "right", "front", "bottom", "back", "section", "side",
               "俯视", "左视", "右视", "剖视") or any(
        key in label for key in ("俯视图", "左视图", "右视图", "仰视图", "后视图", "剖视图", "前视图", "向视图")
    ):
        return "ortho"
    return "other"


# --------------------------------------------------------------------------- QA gate

def run_qa_gate(
    mbd: dict[str, Any],
    manifest: dict[str, Any],
    artifacts: dict[str, Any] | None = None,
    dfm: dict[str, Any] | None = None,
    today: Any = None,
) -> dict[str, Any]:
    """Run all QA checks and return the gate verdict (see module docstring)."""
    mbd = mbd if isinstance(mbd, dict) else {}
    manifest = manifest if isinstance(manifest, dict) else {}
    artifacts_in = artifacts if isinstance(artifacts, dict) else None
    today_iso = normalize_date(today) if today is not None else date.today().isoformat()
    today_date = date.fromisoformat(today_iso)

    trace = mbd.get("traceability") if isinstance(mbd.get("traceability"), dict) else {}
    pmi = mbd.get("pmi") if isinstance(mbd.get("pmi"), dict) else {}
    material = mbd.get("material") if isinstance(mbd.get("material"), dict) else None
    material_name = None
    if material and isinstance(material.get("name"), str) and material["name"].strip():
        material_name = material["name"]

    features = _dicts(mbd.get("features"))
    feature_ids: set[str] = {f["id"] for f in features if isinstance(f.get("id"), str) and f["id"]}
    if isinstance(mbd.get("feature_index"), dict):
        feature_ids |= {k for k in mbd["feature_index"] if isinstance(k, str)}
    mbd_datums = _dicts(pmi.get("datums"))
    mbd_datum_labels = {d["label"] for d in mbd_datums if isinstance(d.get("label"), str) and d["label"]}
    mbd_groups = sorted(
        [f for f in features if f.get("kind") == "hole_group" and isinstance(f.get("id"), str)],
        key=lambda g: g["id"],
    )
    mbd_holes = {f["id"]: f for f in features if f.get("kind") == "hole" and isinstance(f.get("id"), str)}
    mbd_dims = _dicts(pmi.get("dimensions"))
    mbd_notes = [n for n in (pmi.get("notes") if isinstance(pmi.get("notes"), list) else [])
                 if isinstance(n, str) and n.strip()]
    mbd_general = pmi.get("general_notes") if isinstance(pmi.get("general_notes"), dict) else {}

    sheet = manifest.get("sheet") if isinstance(manifest.get("sheet"), dict) else {}
    views = manifest.get("views") if isinstance(manifest.get("views"), list) else []
    ann = manifest.get("annotations") if isinstance(manifest.get("annotations"), dict) else {}
    m_dims = _dicts(ann.get("dimensions"))
    m_rough = _dicts(ann.get("roughness"))
    m_gdt = _dicts(ann.get("gdt"))
    m_datums = _dicts(ann.get("datums"))
    raw_tech = ann.get("tech_requirements") if isinstance(ann.get("tech_requirements"), list) else []
    tb = ann.get("title_block") if isinstance(ann.get("title_block"), dict) else {}

    frame_q = _quad(sheet.get("frame"))
    sheet_w = _num(sheet.get("width")) or 297.0
    sheet_h = _num(sheet.get("height")) or 210.0
    frame_ok = frame_q is not None
    fx0, fy0, fx1, fy1 = frame_q if frame_q is not None else (0.0, 0.0, sheet_w, sheet_h)

    def anchor_ok(anchor: Any, tol: float = _ANCHOR_TOL) -> bool:
        if not (isinstance(anchor, (list, tuple)) and len(anchor) == 2
                and _num(anchor[0]) is not None and _num(anchor[1]) is not None):
            return False
        x, y = float(anchor[0]), float(anchor[1])
        return fx0 - tol <= x <= fx1 + tol and fy0 - tol <= y <= fy1 + tol

    checks: list[dict[str, Any]] = []

    def run_check(check_id: str, fn: Callable[[], tuple[str, str]]) -> None:
        try:
            status, detail = fn()
        except Exception as exc:  # defensive: a malformed manifest must fail, not crash the worker
            status, detail = "fail", f"检查执行异常: {type(exc).__name__}: {exc}"
        checks.append({
            "id": check_id,
            "title": _CHECK_TITLES[check_id],
            "status": status,
            "detail": str(detail),
        })

    # ------------------------------------------------------------------ 1 MBD-STRUCTURE
    def c_mbd_structure() -> tuple[str, str]:
        errs = validate_mbd(mbd)
        if errs:
            head = "；".join(errs[:5])
            more = f" 等共 {len(errs)} 项" if len(errs) > 5 else ""
            return "fail", f"MBD 结构校验失败：{head}{more}"
        return "pass", "MBD 结构校验通过（id 唯一、目标/基准存在、数值有限、JSON 可序列化）"

    # ------------------------------------------------------------------ 2 VIEWS-PRESENT
    def c_views_present() -> tuple[str, str]:
        problems: list[str] = []
        if not frame_ok:
            problems.append("sheet.frame 缺失或非法")
        if not views:
            return "fail", "manifest.views 缺失或为空"
        dict_views = [v for v in views if isinstance(v, dict)]
        roles = [_view_role(v) for v in dict_views]
        if "main" not in roles:
            problems.append("缺少主视图（id=main 或 label=主视图）")
        if "ortho" not in roles:
            problems.append("缺少正投影视图（俯视/左视/右视/剖视等）")
        if "iso" not in roles:
            problems.append("缺少轴测图（id=iso 或 label=轴测图）")
        for idx, view in enumerate(views):
            if not isinstance(view, dict):
                problems.append(f"views[{idx}] 不是 dict")
                continue
            vid = str(view.get("id") or view.get("label") or f"views[{idx}]")
            gc = view.get("geometry_count")
            if isinstance(gc, bool) or not isinstance(gc, int) or gc <= 0:
                problems.append(f"视图 {vid} 无几何图元（geometry_count={gc!r}）")
            cell = _quad(view.get("cell"))
            bbox = _quad(view.get("bbox_on_sheet"))
            if cell is None:
                problems.append(f"视图 {vid} 缺少有效 cell")
            if bbox is None:
                problems.append(f"视图 {vid} 缺少 bbox_on_sheet（几何为空）")
            if cell is None or bbox is None:
                continue
            cx0, cy0, cx1, cy1 = cell
            bx0, by0, bx1, by1 = bbox
            if cx1 <= cx0 or cy1 <= cy0:
                problems.append(f"视图 {vid} 的 cell 退化")
            if bx1 <= bx0 or by1 <= by0:
                problems.append(f"视图 {vid} 的投影范围退化（bbox_on_sheet）")
            if (bx0 < cx0 - _VIEW_CLIP_TOL or by0 < cy0 - _VIEW_CLIP_TOL
                    or bx1 > cx1 + _VIEW_CLIP_TOL or by1 > cy1 + _VIEW_CLIP_TOL):
                problems.append(
                    f"视图 {vid} 投影范围 [{_fmt(bx0)},{_fmt(by0)},{_fmt(bx1)},{_fmt(by1)}] 超出视图区 cell "
                    f"[{_fmt(cx0)},{_fmt(cy0)},{_fmt(cx1)},{_fmt(cy1)}]（容差 {_VIEW_CLIP_TOL} mm）"
                )
            if (bx0 < fx0 - _VIEW_CLIP_TOL or by0 < fy0 - _VIEW_CLIP_TOL
                    or bx1 > fx1 + _VIEW_CLIP_TOL or by1 > fy1 + _VIEW_CLIP_TOL):
                problems.append(f"视图 {vid} 投影范围超出图框")
        if problems:
            return "fail", "；".join(problems[:6]) + (f" 等共 {len(problems)} 项" if len(problems) > 6 else "")
        return "pass", f"{len(views)} 个视图齐全（主视图 + 正投影 + 轴测），投影范围均在视图区与图框内"

    # ------------------------------------------------------------------ 3 OVERALL-DIMS
    def c_overall_dims() -> tuple[str, str]:
        bbox = trace.get("bbox_mm")
        if not (isinstance(bbox, (list, tuple)) and len(bbox) == 3 and all(_num(c) is not None for c in bbox)):
            return "fail", "MBD traceability.bbox_mm 缺失或非法，无法核对总体尺寸"
        size = [float(c) for c in bbox]
        overall = [d for d in m_dims if d.get("kind") == "overall"]
        problems: list[str] = []
        used: set[int] = set()
        for idx, axis in enumerate("xyz"):
            cands = [d for d in overall if str(d.get("axis") or "").strip().lower() == axis]
            if not cands:
                # tolerate overall dims that omit `axis` but carry the matching value
                cands = [
                    d for d in overall
                    if not d.get("axis") and id(d) not in used
                    and _dim_value(d) is not None
                    and abs(_dim_value(d) - size[idx]) <= _DIM_TOL
                ]
            if not cands:
                problems.append(f"缺少 {axis.upper()} 向总体尺寸（应为 {_fmt(size[idx])}）")
                continue
            dim = cands[0]
            used.add(id(dim))
            val = _dim_value(dim)
            if val is None:
                problems.append(f"{axis.upper()} 向总体尺寸 value 非法: {dim.get('value')!r}")
            elif abs(val - size[idx]) > _DIM_TOL + 1e-9:
                problems.append(f"{axis.upper()} 向总体尺寸 {_fmt(val)} ≠ 模型 {_fmt(size[idx])}（容差 {_DIM_TOL} mm）")
            targets = dim.get("targets")
            if not isinstance(targets, list) or not targets:
                problems.append(f"{axis.upper()} 向总体尺寸缺少 targets")
            else:
                unknown = [t for t in targets if t not in feature_ids]
                if unknown:
                    problems.append(f"{axis.upper()} 向总体尺寸引用未知特征 {unknown}")
        if problems:
            return "fail", "；".join(problems)
        return "pass", f"总体尺寸 X/Y/Z = {_fmt(size[0])}/{_fmt(size[1])}/{_fmt(size[2])} 齐全、与模型一致且目标有效"

    # ------------------------------------------------------------------ 4 THICKNESS-DIM
    def c_thickness_dim() -> tuple[str, str]:
        mbd_th = [d for d in mbd_dims if d.get("kind") == "thickness"]
        if not mbd_th:
            return "pass", "MBD 无板厚尺寸（非板类/回转体），跳过"
        expected = _num(mbd_th[0].get("value"))
        expected_targets = mbd_th[0].get("targets") or []
        cands = [d for d in m_dims if d.get("kind") == "thickness"]
        if not cands:
            return "fail", f"缺少板厚尺寸（模型板厚 {_fmt(expected) if expected is not None else '?'} mm，目标 {expected_targets}）"
        dim = cands[0]
        problems: list[str] = []
        val = _dim_value(dim)
        if val is None:
            problems.append(f"板厚尺寸 value 非法: {dim.get('value')!r}")
        elif expected is not None and abs(val - expected) > _DIM_TOL + 1e-9:
            problems.append(f"板厚尺寸 {_fmt(val)} ≠ 模型 {_fmt(expected)}（容差 {_DIM_TOL} mm）")
        targets = dim.get("targets")
        if not isinstance(targets, list) or not targets:
            problems.append("板厚尺寸缺少 targets")
        else:
            unknown = [t for t in targets if t not in feature_ids]
            if unknown:
                problems.append(f"板厚尺寸引用未知特征 {unknown}")
        if problems:
            return "fail", "；".join(problems)
        return "pass", f"板厚尺寸 {_fmt(expected) if expected is not None else '?'} mm 已标注且目标有效"

    # ------------------------------------------------------------------ 5 HOLE-CALLOUTS
    def _bound_to_group(dim: dict[str, Any], group: dict[str, Any]) -> bool:
        gid = group["id"]
        if dim.get("group_id") == gid:
            return True
        targets = dim.get("targets") if isinstance(dim.get("targets"), list) else []
        acceptable = {gid}
        for hid in group.get("hole_ids") or []:
            acceptable.add(hid)
            hole = mbd_holes.get(hid)
            if hole and isinstance(hole.get("cylinder_id"), str):
                acceptable.add(hole["cylinder_id"])
        return bool(acceptable & {t for t in targets if isinstance(t, str)})

    def _callout_covers(dim: dict[str, Any], group: dict[str, Any]) -> tuple[bool, str]:
        text = str(dim.get("text") or "")
        diameter = float(group["diameter"])
        count = int(group["count"])
        diam_ok = False
        for match in _DIAMETER_RE.finditer(text):
            if abs(float(match.group(1)) - diameter) <= 0.05:
                diam_ok = True
                break
        if not diam_ok:
            val = _num(dim.get("value"))
            if val is not None and abs(val - diameter) <= 0.05:
                diam_ok = True
        if not diam_ok:
            return False, f"标注未包含直径 Ø{_fmt(diameter)}（text={text!r}）"
        match = _COUNT_RE.match(text)
        if match:
            if int(match.group(1)) != count:
                return False, f"标注数量 {match.group(1)} ≠ {count}（text={text!r}）"
        elif count != 1:
            return False, f"标注未包含数量 {count}×（text={text!r}）"
        return True, ""

    def c_hole_callouts() -> tuple[str, str]:
        if not mbd_groups:
            return "pass", "MBD 无孔组，跳过"
        problems: list[str] = []
        locating_kinds = {"hole_position", "pcd", "pitch", "pitch_x", "pitch_y", "edge_distance"}
        locating_types = {"edge_distance", "pitch_x", "pitch_y", "pcd", "angle_step"}
        for group in mbd_groups:
            gid = group["id"]
            label = f"{gid}（{group['count']}×Ø{_fmt(float(group['diameter']))}）"
            hg = [d for d in m_dims if d.get("kind") == "hole_group" and _bound_to_group(d, group)]
            alt_ok = False
            if not hg:
                alt_ok = any(
                    d.get("kind") != "hole_group" and _bound_to_group(d, group) and _callout_covers(d, group)[0]
                    for d in m_dims
                )
            callout_ok = alt_ok
            if hg:
                results = [_callout_covers(d, group) for d in hg]
                callout_ok = any(ok for ok, _ in results)
                if not callout_ok:
                    problems.append(f"{label} 孔组标注未覆盖数量/直径：{results[0][1]}")
            elif not alt_ok:
                problems.append(f"{label} 缺少孔组标注（kind=hole_group 且绑定到 {gid} 或孔 id）")
            # locating dims bound to this group (callout dims and angle-only dims do not count alone)
            loc = [
                d for d in m_dims
                if d.get("kind") != "hole_group"
                and _bound_to_group(d, group)
                and (d.get("kind") in locating_kinds or d.get("value_type") in locating_types)
            ]
            if not loc:
                problems.append(f"{label} 缺少定位尺寸（hole_position/pcd/pitch/edge_distance 且绑定到 {gid}）")
        if problems:
            return "fail", "；".join(problems[:8]) + (f" 等共 {len(problems)} 项" if len(problems) > 8 else "")
        return "pass", f"{len(mbd_groups)} 组孔均有孔组标注（数量+直径）与定位尺寸"

    # ------------------------------------------------------------------ 6 ROUGHNESS-BOUND
    def c_roughness_bound() -> tuple[str, str]:
        problems: list[str] = []
        if not m_rough:
            problems.append("manifest 无表面粗糙度标注（roughness 为空）")
        for idx, item in enumerate(m_rough):
            rid = str(item.get("id") or f"roughness[{idx}]")
            value = item.get("value")
            target = item.get("target")
            if not isinstance(value, str) or "Ra" not in value:
                problems.append(f"粗糙度 {rid} value 非法: {value!r}")
            if not isinstance(target, str) or target not in feature_ids:
                problems.append(f"粗糙度 {rid} 目标 {target!r} 不存在于 MBD 特征")
            if not anchor_ok(item.get("anchor_sheet")):
                problems.append(f"粗糙度 {rid} anchor_sheet 缺失或超出图框")
        g_rough = mbd_general.get("roughness")
        if not isinstance(g_rough, str) or not g_rough.strip():
            problems.append("MBD general_notes.roughness 缺失（其余粗糙度总注）")
        if problems:
            return "fail", "；".join(problems[:6]) + (f" 等共 {len(problems)} 项" if len(problems) > 6 else "")
        return "pass", f"{len(m_rough)} 处粗糙度均绑定到真实特征，锚点在图框内，总注 {g_rough}"

    # ------------------------------------------------------------------ 7 GDT-BOUND
    def c_gdt_bound() -> tuple[str, str]:
        problems: list[str] = []
        if not m_gdt:
            problems.append("manifest 无形位公差标注（gdt 为空）")
        manifest_labels = {d["label"] for d in m_datums if isinstance(d.get("label"), str) and d["label"]}
        for idx, item in enumerate(m_gdt):
            tid = str(item.get("id") or f"gdt[{idx}]")
            char = item.get("characteristic")
            if not isinstance(char, str) or not char.strip():
                problems.append(f"形位公差 {tid} 缺少 characteristic")
                char = ""
            tol = parse_tolerance(item.get("tolerance"))
            if tol is None or tol <= 0:
                problems.append(f"形位公差 {tid} tolerance 非法: {item.get('tolerance')!r}")
            targets = item.get("targets")
            if not isinstance(targets, list) or not targets:
                problems.append(f"形位公差 {tid} 缺少 targets")
            else:
                for t in targets:
                    if not isinstance(t, str) or t not in feature_ids:
                        problems.append(f"形位公差 {tid} 目标 {t!r} 不存在于 MBD 特征")
            raw_refs = item.get("datums")
            if raw_refs is None:
                refs: list[Any] = []
            elif isinstance(raw_refs, list):
                refs = raw_refs
            else:
                problems.append(f"形位公差 {tid} 的 datums 必须为列表")
                refs = []
            for ref in refs:
                tokens = _datum_tokens(ref)
                if not tokens:
                    problems.append(f"形位公差 {tid} 含非法基准引用 {ref!r}")
                    continue
                for token in tokens:
                    if token not in manifest_labels:
                        problems.append(f"形位公差 {tid} 引用基准 {token} 未在图面 datums 中标注")
                    if token not in mbd_datum_labels:
                        problems.append(f"形位公差 {tid} 引用基准 {token} 不在 MBD datums 中")
            if char == "flatness" and refs:
                problems.append(f"形位公差 {tid} 为平面度，datums 必须为空（实际 {refs}）")
            if char in ("position", "concentricity", "runout") and not refs:
                problems.append(f"形位公差 {tid}（{char}）必须引用基准")
            if not anchor_ok(item.get("anchor_sheet")):
                problems.append(f"形位公差 {tid} anchor_sheet 缺失或超出图框")
        if problems:
            return "fail", "；".join(problems[:6]) + (f" 等共 {len(problems)} 项" if len(problems) > 6 else "")
        return "pass", f"{len(m_gdt)} 项形位公差目标/基准有效、基准引用合法、锚点在图框内"

    # ------------------------------------------------------------------ 8 DATUMS-VALID
    def c_datums_valid() -> tuple[str, str]:
        problems: list[str] = []
        if not mbd_datums:
            problems.append("MBD 缺少基准定义（pmi.datums 为空）")
        if not any(d.get("label") == "A" for d in mbd_datums):
            problems.append("MBD 基准中缺少主基准 A")
        seen: set[str] = set()
        for d in mbd_datums:
            label = d.get("label")
            if not isinstance(label, str) or not label.strip():
                problems.append("MBD 基准缺少 label")
                continue
            if label in seen:
                problems.append(f"MBD 基准标签重复: {label}")
            seen.add(label)
            if d.get("target") not in feature_ids:
                problems.append(f"MBD 基准 {label} 目标 {d.get('target')!r} 不存在于特征")
            kind = d.get("kind")
            normal = d.get("normal")
            normal_ok = (
                isinstance(normal, (list, tuple)) and len(normal) == 3
                and all(_num(c) is not None for c in normal)
                and math.sqrt(sum(float(c) ** 2 for c in normal)) > 0.5
            )
            if kind == "plane" and not normal_ok:
                problems.append(f"平面基准 {label} 缺少有效法向 normal")
            elif kind == "axis" and not normal_ok:
                problems.append(f"轴线基准 {label} 缺少有效方向 normal")
            elif kind not in ("plane", "axis"):
                problems.append(f"基准 {label} kind 非法: {kind!r}")
        if not m_datums:
            problems.append("manifest 缺少基准标注（datums 为空）")
        manifest_by_label: dict[str, dict[str, Any]] = {}
        for d in m_datums:
            label = d.get("label")
            if not isinstance(label, str) or not label.strip():
                problems.append("manifest 基准缺少 label")
                continue
            if label in manifest_by_label:
                problems.append(f"manifest 基准标签重复: {label}")
                continue
            manifest_by_label[label] = d
            target = d.get("target")
            if not isinstance(target, str) or target not in feature_ids:
                problems.append(f"图面基准 {label} 目标 {target!r} 不存在于 MBD 特征")
            if not anchor_ok(d.get("anchor_sheet")):
                problems.append(f"图面基准 {label} anchor_sheet 缺失或超出图框")
        for d in mbd_datums:
            label = d.get("label")
            if label not in seen:
                continue
            if label not in manifest_by_label:
                problems.append(f"图面缺少基准 {label} 的标注")
            elif manifest_by_label[label].get("target") != d.get("target"):
                problems.append(
                    f"图面基准 {label} 目标 {manifest_by_label[label].get('target')!r} 与 MBD {d.get('target')!r} 不一致"
                )
        if problems:
            return "fail", "；".join(problems[:6]) + (f" 等共 {len(problems)} 项" if len(problems) > 6 else "")
        return "pass", f"基准 {', '.join(sorted(seen))} 在 MBD 与图面一致，目标有效、锚点在图框内"

    # ------------------------------------------------------------------ 9 TECH-REQUIREMENTS
    def c_tech_requirements() -> tuple[str, str]:
        problems: list[str] = []
        lines = [x.strip() for x in raw_tech if isinstance(x, str) and x.strip()]
        if len(lines) != len(raw_tech):
            problems.append("技术要求包含空行或非字符串条目")
        if len(lines) < 4:
            problems.append(f"图面技术要求仅 {len(lines)} 条（至少 4 条）")
        joined = "\n".join(lines)
        if material_name:
            if material_name not in joined:
                problems.append(f"技术要求未包含材料名称 {material_name}")
        elif "材料" not in joined:
            problems.append("技术要求未注明材料")
        if "GB/T 1804" not in joined:
            problems.append("技术要求缺少 GB/T 1804（未注尺寸公差）")
        if "GB/T 1184" not in joined:
            problems.append("技术要求缺少 GB/T 1184（未注几何公差）")
        if "表面不得有划伤" not in joined and "去毛刺" not in joined:
            problems.append("技术要求缺少表面质量/去毛刺要求")
        if not mbd_notes:
            problems.append("MBD pmi.notes 为空")
        elif len(lines) != len(mbd_notes):
            problems.append(f"技术要求条数 {len(lines)} 与 MBD 技术要求 {len(mbd_notes)} 条不一致")
        if problems:
            return "fail", "；".join(problems)
        return "pass", f"{len(lines)} 条技术要求完整（材料/GB/T 1804/GB/T 1184/表面要求）且与 MBD 一致"

    # ------------------------------------------------------------------ 10 TITLE-BLOCK
    def c_title_block() -> tuple[str, str]:
        if not tb:
            return "fail", "manifest annotations.title_block 缺失"
        problems: list[str] = []
        # drawing number
        my_no = trace.get("drawing_number")
        tb_no = tb.get("drawing_number")
        if not isinstance(tb_no, str) or not tb_no.strip():
            problems.append("标题栏缺少图号 drawing_number")
        elif isinstance(my_no, str) and my_no.strip() and tb_no.strip() != my_no.strip():
            problems.append(f"图号 {tb_no!r} 与 MBD {my_no!r} 不一致")
        # revision
        tb_rev = tb.get("revision")
        my_rev = trace.get("revision")
        if not isinstance(tb_rev, str) or not tb_rev.strip():
            problems.append("标题栏缺少版本 revision")
        elif isinstance(my_rev, str) and my_rev.strip() and tb_rev.strip() != my_rev.strip():
            problems.append(f"版本 {tb_rev!r} 与 MBD {my_rev!r} 不一致")
        # material
        if material_name:
            tb_mat = tb.get("material")
            if not isinstance(tb_mat, str) or not tb_mat.strip():
                problems.append("标题栏缺少材料")
            elif material_name not in tb_mat:
                problems.append(f"标题栏材料 {tb_mat!r} 与 MBD 材料 {material_name!r} 不一致")
        # scale
        scale = _num(sheet.get("scale"))
        tb_scale = tb.get("scale")
        parsed = _parse_scale(tb_scale)
        if scale is None or scale <= 0:
            problems.append(f"sheet.scale 缺失或非法: {sheet.get('scale')!r}")
        if parsed is None:
            problems.append(f"标题栏比例 {tb_scale!r} 缺失或无法解析（应形如 1:2 / 2:1）")
        elif scale is not None and scale > 0 and abs(parsed - scale) > max(1e-4, 1e-3 * scale):
            problems.append(f"标题栏比例 {tb_scale!r}（{parsed:g}）与 sheet.scale（{scale:g}）不一致")
        label = sheet.get("scale_label")
        if isinstance(label, str) and label.strip() and parsed is not None:
            pl = _parse_scale(label)
            if pl is None or abs(pl - parsed) > max(1e-4, 1e-3 * parsed):
                problems.append(f"sheet.scale_label {label!r} 与标题栏比例 {tb_scale!r} 不一致")
        # quantity
        qty = tb.get("quantity")
        if (isinstance(qty, bool) or not isinstance(qty, (int, float))
                or not math.isfinite(float(qty)) or float(qty) < 1 or float(qty) != int(qty)):
            problems.append(f"标题栏数量 quantity 非法: {qty!r}（应为 ≥ 1 的整数）")
        # mass
        expected_mass = _num(trace.get("mass_kg"))
        if expected_mass is None:
            vol = _num(trace.get("volume_mm3"))
            dens = _num(material.get("density_g_cm3")) if material else None
            if vol is not None and dens is not None and dens > 0:
                expected_mass = vol * dens / 1e6
        if expected_mass is None:
            problems.append("MBD 缺少 mass_kg/volume_mm3/material.density，无法核对标题栏重量")
        else:
            tb_mass = _num(tb.get("mass_kg"))
            if tb_mass is None:
                problems.append(f"标题栏缺少重量 mass_kg（应约 {expected_mass:.3f} kg）")
            elif abs(tb_mass - expected_mass) > max(0.002, 0.02 * abs(expected_mass)) + 1e-12:
                problems.append(
                    f"标题栏重量 {tb_mass:g} kg 与模型 {expected_mass:.3f} kg 偏差超过 2%"
                )
        # date
        gen = trace.get("generated_at")
        tb_date = tb.get("date")
        if not isinstance(tb_date, str) or not _DATE_RE.match(tb_date.strip()):
            problems.append(f"标题栏日期缺失或格式非法: {tb_date!r}")
        else:
            tb_date = tb_date.strip()
            parsed_date: date | None = None
            try:
                parsed_date = date.fromisoformat(tb_date)
            except ValueError:
                problems.append(f"标题栏日期不是真实日期: {tb_date!r}")
            if parsed_date is not None:
                if isinstance(gen, str) and tb_date != gen:
                    problems.append(f"标题栏日期 {tb_date} 与 MBD generated_at {gen} 不一致")
                if parsed_date.year < 2000:
                    problems.append(f"标题栏日期 {tb_date} 为占位日期")
                if parsed_date > today_date:
                    problems.append(f"标题栏日期 {tb_date} 晚于今天 {today_iso}（不允许未来/占位日期）")
        # projection
        proj = tb.get("projection")
        proj_str = str(proj).strip() if isinstance(proj, str) else ""
        proj_ok = proj_str.lower() in ("first_angle", "第一角", "第一角画法")
        if not proj_ok:
            problems.append(f"标题栏投影 {proj!r} 非法（应为 first_angle / 第一角）")
        if str(trace.get("projection") or "first_angle").strip().lower() != "first_angle":
            problems.append(f"MBD 投影方式 {trace.get('projection')!r} 非第一角")
        # unit
        if str(tb.get("unit") or "").strip().lower() != "mm":
            problems.append(f"标题栏单位 {tb.get('unit')!r} 应为 mm")
        if problems:
            return "fail", "；".join(problems[:8]) + (f" 等共 {len(problems)} 项" if len(problems) > 8 else "")
        return "pass", "标题栏图号/版本/材料/比例/数量/重量/日期/投影/单位均与 MBD 一致"

    # ------------------------------------------------------------------ 11 ARTIFACTS
    def c_artifacts() -> tuple[str, str]:
        if artifacts_in is None:
            return "pass", "未提供产物信息（artifacts=None，跳过）"
        problems: list[str] = []
        svg = artifacts_in.get("svg_bytes")
        if _num(svg) is None:
            problems.append(f"svg_bytes 缺失或非法: {svg!r}")
        elif float(svg) <= 0:
            problems.append("SVG 文件为空（svg_bytes=0）")
        dxf = artifacts_in.get("dxf_bytes")
        if _num(dxf) is None:
            problems.append(f"dxf_bytes 缺失或非法: {dxf!r}")
        elif float(dxf) <= 0:
            problems.append("DXF 文件为空（dxf_bytes=0）")
        audit = artifacts_in.get("dxf_audit_errors")
        if audit is not None:
            if _num(audit) is None or float(audit) != 0:
                problems.append(f"DXF 审计存在错误（dxf_audit_errors={audit!r}）")
        if "pdf_bytes" in artifacts_in and artifacts_in.get("pdf_bytes") is not None:
            pdf = artifacts_in.get("pdf_bytes")
            if _num(pdf) is None or float(pdf) <= 0:
                problems.append(f"PDF 文件为空或非法（pdf_bytes={pdf!r}）")
        if problems:
            return "fail", "；".join(problems)
        audit_txt = "未检查" if audit is None else f"{int(float(audit))} 错误"
        return "pass", f"SVG {int(float(svg))} B、DXF {int(float(dxf))} B 有效，DXF 审计 {audit_txt}"

    # ------------------------------------------------------------------ 12 DFM-SEVERITY
    dfm_obj: dict[str, Any] | None = None

    def _ensure_dfm() -> dict[str, Any] | None:
        nonlocal dfm_obj
        if dfm_obj is not None:
            return dfm_obj
        if isinstance(dfm, dict) and isinstance(dfm.get("items"), list):
            items = [it for it in dfm["items"] if isinstance(it, dict)]
            summary = dfm.get("summary") if isinstance(dfm.get("summary"), dict) else _dfm_summary(items)
            dfm_obj = {"items": items, "summary": summary}
            return dfm_obj
        try:
            computed = review_dfm(mbd)
            if isinstance(computed, dict) and isinstance(computed.get("items"), list):
                dfm_obj = {
                    "items": computed["items"],
                    "summary": computed.get("summary", _dfm_summary(computed["items"])),
                }
        except Exception:
            dfm_obj = None
        return dfm_obj

    def c_dfm_severity() -> tuple[str, str]:
        obj = _ensure_dfm()
        if obj is None:
            return "warn", "DFM 审查结果不可用（未提供且无法计算）"
        error_items = [it for it in obj["items"] if it.get("severity") == "error"]
        warn_items = [it for it in obj["items"] if it.get("severity") == "warn"]
        info_items = [it for it in obj["items"] if it.get("severity") == "info"]
        if error_items:
            msgs = [
                f"{it.get('rule_id')}: {it.get('message')}（目标 {it.get('targets')}）"
                for it in error_items[:4]
            ]
            return "fail", f"DFM 严重问题禁止发布（{len(error_items)} 项）：" + "；".join(msgs)
        return "pass", f"DFM 审查无 error（warn {len(warn_items)} 项，info {len(info_items)} 项）"

    # ------------------------------------------------------------------ 13 MODEL-HASH
    def c_model_hash() -> tuple[str, str]:
        problems: list[str] = []
        sha = trace.get("geometry_sha256")
        if not isinstance(sha, str) or not _HEX64.match(sha.strip()):
            problems.append(f"geometry_sha256 缺失或不是 64 位十六进制: {sha!r}")
        elif len(set(sha.strip().lower())) == 1:
            problems.append(f"geometry_sha256 为占位值: {sha!r}")
        sb = trace.get("step_bytes")
        if sb is not None and (isinstance(sb, bool) or not isinstance(sb, int) or sb <= 0):
            problems.append(f"traceability.step_bytes 非法: {sb!r}")
        if artifacts_in is not None:
            astep = artifacts_in.get("step_bytes")
            files = artifacts_in.get("files") if isinstance(artifacts_in.get("files"), dict) else {}
            step_exists = (_num(astep) is not None and float(astep) > 0) or any(
                "step" in str(k).lower() for k in files
            )
            if step_exists and (isinstance(sb, bool) or not isinstance(sb, int) or sb <= 0):
                problems.append("产物包含 STEP 文件，但 traceability.step_bytes 缺失或非正")
        if problems:
            return "fail", "；".join(problems)
        return "pass", f"geometry_sha256={sha[:12]}… 有效，step_bytes={sb if sb is not None else '未提供'}"

    # ------------------------------------------------------------------ 14 WEIGHT-CONSISTENCY
    def c_weight_consistency() -> tuple[str, str]:
        problems: list[str] = []
        vol = _num(trace.get("volume_mm3"))
        mass = _num(trace.get("mass_kg"))
        dens = _num(material.get("density_g_cm3")) if material else None
        if vol is None or vol <= 0:
            problems.append("MBD volume_mm3 缺失或非正")
        if dens is None or dens <= 0:
            problems.append("MBD material.density_g_cm3 缺失或非正，无法校核重量")
        if mass is None or mass <= 0:
            problems.append("MBD mass_kg 缺失或非正")
        if problems:
            return "fail", "；".join(problems)
        expected = vol * dens / 1e6
        limit = max(0.002, 0.01 * abs(mass))
        diff = abs(mass - expected)
        if diff > limit + 1e-12:
            return "fail", (
                f"重量不一致：mass_kg={mass:g} kg，volume×density/1e6={expected:.4f} kg，"
                f"偏差 {diff:.4f} kg > 容差 {limit:.4f} kg"
            )
        return "pass", f"重量一致：{mass:g} kg ≈ {_fmt(vol)} mm³ × {dens:g} g/cm³ / 1e6 = {expected:.4f} kg"

    for check_id, fn in (
        ("MBD-STRUCTURE", c_mbd_structure),
        ("VIEWS-PRESENT", c_views_present),
        ("OVERALL-DIMS", c_overall_dims),
        ("THICKNESS-DIM", c_thickness_dim),
        ("HOLE-CALLOUTS", c_hole_callouts),
        ("ROUGHNESS-BOUND", c_roughness_bound),
        ("GDT-BOUND", c_gdt_bound),
        ("DATUMS-VALID", c_datums_valid),
        ("TECH-REQUIREMENTS", c_tech_requirements),
        ("TITLE-BLOCK", c_title_block),
        ("ARTIFACTS", c_artifacts),
        ("DFM-SEVERITY", c_dfm_severity),
        ("MODEL-HASH", c_model_hash),
        ("WEIGHT-CONSISTENCY", c_weight_consistency),
    ):
        run_check(check_id, fn)

    # DFM must be resolved even if the check short-circuited earlier
    obj = _ensure_dfm()

    pass_count = sum(1 for c in checks if c["status"] == "pass")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    fail_count = sum(1 for c in checks if c["status"] == "fail")
    errors = [f"{c['id']}: {c['detail']}" for c in checks if c["status"] == "fail"]
    warnings = [f"{c['id']}: {c['detail']}" for c in checks if c["status"] == "warn"]
    dfm_warn_count = 0
    if obj is not None:
        for it in obj["items"]:
            if it.get("severity") == "warn":
                dfm_warn_count += 1
                warnings.append(f"DFM {it.get('rule_id')}: {it.get('message')}")
    publishable = fail_count == 0
    if fail_count:
        status = "failed"
    elif warn_count or dfm_warn_count:
        status = "warnings"
    else:
        status = "passed"
    return {
        "status": status,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "dfm": obj,
        "generated_at": today_iso,
        "gate": {"publishable": publishable, "blocked_reasons": list(errors)},
        "summary": {"pass": pass_count, "warn": warn_count, "fail": fail_count},
    }


def _dfm_summary(items: Sequence[dict[str, Any]]) -> dict[str, int]:
    return {
        "error": sum(1 for it in items if it.get("severity") == "error"),
        "warn": sum(1 for it in items if it.get("severity") == "warn"),
        "info": sum(1 for it in items if it.get("severity") == "info"),
    }
