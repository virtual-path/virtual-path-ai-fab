"""Isolated CAD worker executed as a child process.

    python -I worker.py <script_path> <out_dir> <result_path>

Defense in depth: re-runs the static AST whitelist, removes dangerous builtins,
restricts imports, installs a CPython audit hook (blocks process/network events
and writes outside the output directory) and only then execs the generated
script. The authoritative result is a JSON file written to <result_path>; the
exit code is 0 even when the script fails.

After STL/STEP export the worker runs the MBD-driven drawing pipeline:
``brep_features.extract_brep_features`` -> ``mbd.build_mbd`` (written to
``mbd.json``) -> ``drawing.export_engineering_drawing(..., mbd=mbd, pdf=True)``
(``drawing.dxf`` / ``drawing.svg`` / ``drawing.pdf`` + truthful manifest) ->
DXF audit + ``qa.run_qa_gate`` (written to ``drawing_qa.json``).  When the QA
gate is not publishable the drawing files are removed and ``drawing_error``
explains why; the CAD run itself still succeeds (``ok: True``).

Worker payload additions (all optional, only present when produced):
``mbd_json`` ("mbd.json"), ``drawing_qa_json`` ("drawing_qa.json"),
``drawing_qa`` (full QA dict), ``drawing`` (only when the gate passed; includes
``"pdf": "drawing.pdf"`` / ``"pdf_bytes"``), ``drawing_error`` (string).
"""
from __future__ import annotations

import builtins
import hashlib
import json
import math
import os
import re
import struct
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from static_check import ScriptRejected, check_script  # noqa: E402

SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes", "callable",
    "chr", "complex", "dict", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "hash", "hex", "id", "int", "isinstance", "issubclass", "iter",
    "len", "list", "map", "max", "min", "next", "oct", "ord", "pow", "print",
    "range", "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum",
    "tuple", "zip", "True", "False", "None", "NotImplemented", "Ellipsis",
    "object", "__build_class__",
)
SAFE_EXCEPTION_NAMES = (
    "BaseException", "Exception", "ValueError", "TypeError", "RuntimeError",
    "ArithmeticError", "ZeroDivisionError", "IndexError", "KeyError",
    "AssertionError", "StopIteration", "AttributeError", "OverflowError",
    "LookupError", "NotImplementedError", "NameError",
)
ALLOWED_IMPORT_ROOTS = ("build123d", "math")


def _install_build123d_compat() -> None:
    """Accept two CadQuery-style Vector idioms that LLMs commonly emit for build123d 0.15.

    - ``Vector.Length`` (capital L, CadQuery) is an alias of ``Vector.length``.
    - ``Vector.rotation_to(other)`` returns the shortest-arc ``Rotation`` that points local
      +Z at ``other``, so ``Pos(mid.X, mid.Y, mid.Z) * v.rotation_to(d) * solid`` orients a
      Z-axis primitive along ``d`` (same result as ``Plane(origin=mid, z_dir=d) * solid``).

    Both aliases are additive (installed only when missing) and live in the isolated worker
    process; the generated script itself is never rewritten.
    """
    try:
        from build123d import Axis, Rotation, Vector
    except Exception:  # pragma: no cover - environment problem
        return
    if not hasattr(Vector, "Length"):
        Vector.Length = property(lambda self: self.length)
    if not hasattr(Vector, "rotation_to"):
        def rotation_to(self, other):
            target = Vector(other)
            if target.length <= 1e-12:
                return Rotation()
            target = target.normalized()
            z_axis = Vector(0, 0, 1)
            dot = max(-1.0, min(1.0, z_axis.dot(target)))
            if dot > 1.0 - 1e-12:
                return Rotation()
            if dot < -1.0 + 1e-12:
                return Rotation(X=180)
            axis_vec = z_axis.cross(target)
            angle = math.degrees(math.acos(dot))
            return Rotation(Axis((0, 0, 0), axis_vec), angle)

        Vector.rotation_to = rotation_to


_BLOCKED_EVENT_PREFIXES = (
    "subprocess.", "os.system", "os.exec", "os.spawn", "os.fork", "os.posix_spawn",
    "os.kill", "os.startfile", "socket.", "urllib.", "http.client.", "ftplib.",
    "smtplib.", "poplib.", "imaplib.", "webbrowser.", "pty.", "telnetlib.",
)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_FS_EVENTS = ("os.remove", "os.unlink", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate")

_DRAWING_FILES = ("drawing.dxf", "drawing.svg", "drawing.pdf")
# Same default the drawing composer / pipeline falls back to when material.json is absent.
_DEFAULT_MATERIAL: dict = {
    "id": "45", "name": "45钢", "category": "优质碳素结构钢", "standard": "GB/T 699-2015",
    "density_g_cm3": 7.85, "heat_treatment": "调质处理", "hardness": "HBW 217-255",
    "surface_treatment": "发黑处理（防锈）", "source": "default",
}


_STEP_TIMESTAMP_RE = re.compile(
    r"(FILE_NAME\('[^']*',')[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(')"
)
_STEP_FIXED_TIMESTAMP = "2000-01-01T00:00:00"


def _normalize_step_header(path: str) -> None:
    """Pin the STEP FILE_NAME timestamp so re-exporting the same part is byte-identical.

    OpenCASCADE writes the current wall-clock time into ``FILE_NAME``; without
    pinning it, ``sha256(part.step)`` (the MBD geometry hash and drawing number
    suffix) would change on every run.  Only that timestamp literal is replaced;
    the geometry payload is untouched and the file stays valid STEP AP214.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape", newline="") as handle:
            text = handle.read()
        new_text = _STEP_TIMESTAMP_RE.sub(
            lambda m: m.group(1) + _STEP_FIXED_TIMESTAMP + m.group(2), text, count=1
        )
        if new_text != text:
            with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as handle:
                handle.write(new_text)
    except OSError:
        pass


def _file_size(path: str) -> int:
    try:
        return int(os.path.getsize(path)) if os.path.isfile(path) else 0
    except OSError:
        return 0


def _collect_artifacts(out_dir: str, step_bytes: int | None, ezdxf_module) -> dict:
    """Facts about the files actually written, for the QA ARTIFACTS / MODEL-HASH checks."""
    def size_or_none(name: str) -> int | None:
        path = os.path.join(out_dir, name)
        return _file_size(path) if os.path.isfile(path) else None

    dxf_bytes = size_or_none("drawing.dxf")
    svg_bytes = size_or_none("drawing.svg")
    pdf_bytes = size_or_none("drawing.pdf")
    dxf_errors: int | None = None
    dxf_fixes: int | None = None
    if dxf_bytes and ezdxf_module is not None:
        try:
            doc = ezdxf_module.readfile(os.path.join(out_dir, "drawing.dxf"))
            auditor = doc.audit()
            dxf_errors = len(auditor.errors)
            dxf_fixes = len(auditor.fixes)
        except Exception:
            dxf_errors = None
            dxf_fixes = None
    artifacts: dict = {
        "svg_bytes": int(svg_bytes or 0),
        "dxf_bytes": int(dxf_bytes or 0),
        "pdf_bytes": pdf_bytes,
        "dxf_audit_errors": dxf_errors,
        "dxf_audit_fixes": dxf_fixes,
        "files": {"svg": "drawing.svg", "dxf": "drawing.dxf", "pdf": "drawing.pdf", "step": "part.step"},
    }
    if isinstance(step_bytes, int) and step_bytes > 0:
        artifacts["step_bytes"] = step_bytes
    return artifacts


def _remove_drawing_files(out_dir: str) -> None:
    for name in _DRAWING_FILES:
        try:
            os.remove(os.path.join(out_dir, name))
        except OSError:
            pass


def _write_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def _write_result(result_path: str, payload: dict) -> None:
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)


def _with_qa_identity(qa_report: dict, mbd: dict | None) -> dict:
    """Attach MBD traceability identity (revision/drawing number/hash) to the QA report."""
    enriched = dict(qa_report)
    trace = mbd.get("traceability") if isinstance(mbd, dict) else None
    if isinstance(trace, dict):
        for key in ("drawing_number", "revision", "generated_at", "geometry_sha256"):
            if isinstance(enriched.get(key), str) and enriched[key].strip():
                continue
            candidate = trace.get(key)
            if isinstance(candidate, str) and candidate.strip():
                enriched[key] = candidate.strip()
    return enriched


def _compact_views(manifest: dict | None) -> list[dict]:
    """Compact view list (id / label / sheet-mm cell) from the truthful drawing manifest."""
    out: list[dict] = []
    raw_views = manifest.get("views") if isinstance(manifest, dict) else None
    if not isinstance(raw_views, list):
        return out
    for view in raw_views:
        if not isinstance(view, dict):
            continue
        vid, label, cell = view.get("id"), view.get("label"), view.get("cell")
        if not isinstance(vid, str) or not vid:
            continue
        if not isinstance(cell, (list, tuple)) or len(cell) != 4:
            continue
        try:
            clean_cell = [round(float(c), 2) for c in cell]
        except (TypeError, ValueError):
            continue
        out.append({"id": vid, "label": str(label or vid), "cell": clean_cell})
    return out


def _tolerance_text(value) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return ""
        text = f"{number:.4f}".rstrip("0").rstrip(".")
        return text or "0"
    return str(value).strip()


def _build_drawing_edit(manifest: dict | None, mbd: dict | None) -> dict:
    """Compact editable drawing model for the UI editor, built from the composed manifest + MBD."""
    manifest = manifest if isinstance(manifest, dict) else {}
    mbd = mbd if isinstance(mbd, dict) else {}
    ann = manifest.get("annotations") if isinstance(manifest.get("annotations"), dict) else {}
    tb = ann.get("title_block") if isinstance(ann.get("title_block"), dict) else {}
    gnotes = ann.get("general_notes") if isinstance(ann.get("general_notes"), dict) else {}
    pmi = mbd.get("pmi") if isinstance(mbd.get("pmi"), dict) else {}

    group_headers: dict[str, str] = {}
    for dim in pmi.get("dimensions") or []:
        if isinstance(dim, dict) and dim.get("kind") == "hole_group" and isinstance(dim.get("group_id"), str):
            text = str(dim.get("text") or "").strip()
            if text:
                group_headers[dim["group_id"]] = text
    datum_by_target: dict[str, str] = {}
    for datum in pmi.get("datums") or []:
        if isinstance(datum, dict) and isinstance(datum.get("target"), str) and isinstance(datum.get("label"), str):
            datum_by_target[datum["target"]] = datum["label"]

    roughness: list[dict] = []
    for item in pmi.get("roughness") or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            continue
        target = str(item.get("target") or "")
        entry = {"id": item["id"], "value": str(item.get("value") or ""), "target": target}
        label = None
        if target in group_headers:
            label = group_headers[target]
        elif target in datum_by_target:
            label = f"基准 {datum_by_target[target]}"
        if label:
            entry["label"] = label
        roughness.append(entry)

    gdt: list[dict] = []
    for item in pmi.get("gdt") or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            continue
        datums = [str(d) for d in (item.get("datums") or []) if isinstance(d, str)]
        gdt.append({
            "id": item["id"],
            "characteristic": str(item.get("characteristic") or ""),
            "tolerance_text": _tolerance_text(item.get("tolerance")),
            "datums": datums,
        })

    raw_qty = tb.get("quantity")
    quantity = raw_qty if isinstance(raw_qty, int) and not isinstance(raw_qty, bool) and raw_qty >= 1 else 1
    title_block = {
        "part_name": str(tb.get("part_name") or ""),
        "drawing_number": str(tb.get("drawing_number") or ""),
        "revision": str(tb.get("revision") or ""),
        "material": str(tb.get("material") or ""),
        "scale": str(tb.get("scale") or ""),
        "quantity": quantity,
        "mass_kg": tb.get("mass_kg") if isinstance(tb.get("mass_kg"), (int, float)) and not isinstance(tb.get("mass_kg"), bool) else None,
        "date": str(tb.get("date") or ""),
        "projection": str(tb.get("projection") or "first_angle"),
        "unit": str(tb.get("unit") or "mm"),
        "designer": str(tb.get("designer") or tb.get("design") or "Virtual Path AI-Fab"),
        "reviewer": str(tb.get("reviewer") or "—"),
        "approver": str(tb.get("approver") or "—"),
    }
    general_notes = {
        "roughness": str(gnotes.get("roughness") or "其余 Ra12.5"),
        "linear_tolerance": str(gnotes.get("linear_tolerance") or "GB/T 1804-m"),
        "geometric_tolerance": str(gnotes.get("geometric_tolerance") or "GB/T 1184-K"),
    }
    tech = [str(line) for line in (ann.get("tech_requirements") or []) if isinstance(line, str)]
    views = _compact_views(manifest)
    return {
        "title_block": title_block,
        "tech_requirements": tech,
        "general_notes": general_notes,
        "roughness": roughness,
        "gdt": gdt,
        "views": views,
    }


def _clean_error(text: str, out_dir: str, script_path: str) -> str:
    text = text.replace(out_dir, "<out>").replace(script_path, "<script>")
    lines = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    text = "\n".join(lines[-16:])
    return text[-4000:]


def _jsonable(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    try:
        return float(value)
    except Exception:
        return str(value)


def _stl_triangle_count(path: str) -> int | None:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            head = handle.read(84)
        if len(head) == 84:
            count = struct.unpack("<I", head[80:84])[0]
            if 84 + count * 50 == size:
                return int(count)
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            return sum(1 for line in handle if line.strip().startswith("facet normal"))
    except OSError:
        return None


def _install_restrictions(out_dir: str) -> None:
    """Install the audit hook and return nothing (restrictions stay process-wide)."""
    allowed_roots = tuple(sorted({os.path.realpath(out_dir), os.path.realpath(tempfile.gettempdir())}))

    def _under_allowed(path) -> bool:
        try:
            if isinstance(path, int):
                return False
            real = os.path.realpath(os.fspath(path))
        except Exception:
            return False
        return any(real == root or real.startswith(root + os.sep) for root in allowed_roots)

    def _audit(event: str, args) -> None:
        if event.startswith(_BLOCKED_EVENT_PREFIXES):
            raise PermissionError(f"operation not permitted in the CAD sandbox: {event}")
        if event == "open":
            path = args[0] if len(args) > 0 else None
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else 0
            if isinstance(path, int):
                return
            writing = isinstance(mode, str) and any(ch in mode for ch in "wax+")
            if isinstance(flags, int) and flags & _WRITE_FLAGS:
                writing = True
            if writing and not _under_allowed(path):
                raise PermissionError("write outside the allowed output directory is not permitted in the CAD sandbox")
        elif event in _FS_EVENTS:
            for arg in args[:2]:
                if isinstance(arg, (str, bytes, os.PathLike)) and not _under_allowed(arg):
                    raise PermissionError(f"{event} outside the allowed output directory is not permitted in the CAD sandbox")

    sys.addaudithook(_audit)


def _restricted_builtins() -> dict:
    names = set(SAFE_BUILTIN_NAMES) | set(SAFE_EXCEPTION_NAMES)
    safe = {name: getattr(builtins, name) for name in names if hasattr(builtins, name)}

    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        root = str(name).split(".")[0]
        if level != 0 or root not in ALLOWED_IMPORT_ROOTS:
            raise ImportError(f"import of '{name}' is not allowed in the CAD sandbox (allowed: build123d, math)")
        return builtins.__import__(name, globals, locals, fromlist, level)

    safe["__import__"] = _safe_import
    return safe


def main() -> int:
    if len(sys.argv) != 4:
        return 2
    script_path, raw_out_dir, result_path = sys.argv[1:4]
    script_path = os.path.abspath(script_path)
    result_path = os.path.abspath(result_path)
    out_dir = os.path.realpath(raw_out_dir)

    try:
        script = Path(script_path).read_text(encoding="utf-8")
    except OSError as exc:
        _write_result(result_path, {"ok": False, "error": f"cannot read script: {exc}"})
        return 0

    try:
        check_script(script)
    except ScriptRejected as exc:
        _write_result(result_path, {"ok": False, "error": f"ScriptRejected: {exc}"})
        return 0

    # Trusted imports happen before the audit hook is installed.
    try:
        from build123d import Shape, export_step, export_stl
    except Exception as exc:  # pragma: no cover - environment problem
        _write_result(result_path, {"ok": False, "error": f"build123d import failed: {exc}"})
        return 0
    # CadQuery-style Vector aliases some models emit (Vector.Length / Vector.rotation_to).
    _install_build123d_compat()
    try:
        from drawing import export_engineering_drawing
    except Exception as exc:  # pragma: no cover - environment problem
        export_engineering_drawing = None  # type: ignore[assignment]
        drawing_import_error: str | None = f"drawing module import failed: {exc}"
    else:
        drawing_import_error = None
    # MBD / DFM / QA engine (trusted imports before the audit hook is installed).
    try:
        from brep_features import extract_brep_features
        from mbd import apply_drawing_overrides, build_mbd, validate_mbd
        from dfm import review_dfm
        from qa import run_qa_gate
    except Exception as exc:  # pragma: no cover - environment problem
        extract_brep_features = build_mbd = validate_mbd = review_dfm = run_qa_gate = apply_drawing_overrides = None  # type: ignore[assignment]
        mbd_import_error: str | None = f"MBD module import failed: {exc}"
    else:
        mbd_import_error = None
    # Preload ezdxf (DXF audit) and reportlab/pdf_export (PDF) before the sandbox
    # restrictions are installed so their imports never hit the audit hook.
    try:
        import ezdxf as _ezdxf
    except Exception:
        _ezdxf = None
    try:
        import pdf_export as _pdf_export
        _pdf_export._ensure_fonts()
    except Exception:
        _pdf_export = None

    # Optional material chosen by the pipeline (read before the audit hook: after it,
    # only writes are restricted, but reading trusted config up front keeps the sandbox simple).
    material = None
    try:
        material_path = os.path.join(out_dir, "material.json")
        if os.path.isfile(material_path):
            with open(material_path, "r", encoding="utf-8") as handle:
                loaded_material = json.load(handle)
            if isinstance(loaded_material, dict):
                material = _jsonable(loaded_material)
    except Exception:
        material = None

    # Optional transactional edit overrides (revision + drawing overrides) written by the runner.
    edit_overrides: dict | None = None
    try:
        overrides_path = os.path.join(out_dir, "edit_overrides.json")
        if os.path.isfile(overrides_path):
            with open(overrides_path, "r", encoding="utf-8") as handle:
                loaded_overrides = json.load(handle)
            if isinstance(loaded_overrides, dict):
                edit_overrides = _jsonable(loaded_overrides)
    except Exception:
        edit_overrides = None
    revision_val = "A"
    if isinstance(edit_overrides, dict):
        raw_revision = edit_overrides.get("revision")
        if isinstance(raw_revision, str) and raw_revision.strip():
            revision_val = raw_revision.strip()
    drawing_overrides: dict | None = None
    if isinstance(edit_overrides, dict):
        candidate = edit_overrides.get("drawing")
        if isinstance(candidate, dict) and candidate:
            drawing_overrides = candidate

    _install_restrictions(out_dir)
    safe_builtins = _restricted_builtins()

    namespace = {"__builtins__": safe_builtins, "__name__": "__aifab_generated__"}
    try:
        code = compile(script, "<generated>", "exec")
        exec(code, namespace)  # noqa: S102 - sandboxed above

        part = namespace.get("part")
        if part is None:
            builder = namespace.get("build_part")
            if callable(builder):
                part = builder()
            elif builder is not None:
                part = builder
        if part is None:
            raise RuntimeError("script must define `part` or a callable `build_part()`")
        if not isinstance(part, Shape) and not (hasattr(part, "bounding_box") and hasattr(part, "volume")):
            raise TypeError(f"`part` is not a build123d Shape (got {type(part).__name__})")

        raw_params = namespace.get("PARAMS")
        params = _jsonable(raw_params) if isinstance(raw_params, dict) else {}

        stl_path = os.path.join(out_dir, "part.stl")
        step_path = os.path.join(out_dir, "part.step")
        export_stl(part, stl_path)
        export_step(part, step_path)
        _normalize_step_header(step_path)  # reproducible STEP bytes -> stable geometry_sha256

        bbox = part.bounding_box()
        size = bbox.size
        dims = [round(float(size.X), 4), round(float(size.Y), 4), round(float(size.Z), 4)]
        volume = None
        try:
            volume = round(float(part.volume), 3)
        except Exception:
            volume = None
        metrics = {
            "triangles": _stl_triangle_count(stl_path),
            "bbox_mm": dims,
            "volume_mm3": volume,
            "stl_bytes": os.path.getsize(stl_path),
            "step_bytes": os.path.getsize(step_path),
        }
        material_spec = material if isinstance(material, dict) and material.get("name") else dict(_DEFAULT_MATERIAL)
        if metrics.get("mass_kg") is None:
            try:
                density = float(material_spec.get("density_g_cm3", 7.85))
            except (TypeError, ValueError):
                density = 7.85
            if not (density > 0 and density == density and density != float("inf")):
                density = 7.85
            if isinstance(volume, (int, float)) and volume > 0:
                metrics["mass_kg"] = round(float(volume) * density / 1e6, 3)

        # MBD-driven drawing + QA gate. Best effort: a failure must never fail the CAD run.
        parent_name = Path(out_dir).parent.name
        task_hint = parent_name if parent_name and parent_name != "files" else None
        part_label = params.get("shape") or "part"
        part_name_override = None
        if isinstance(drawing_overrides, dict):
            tb_override = drawing_overrides.get("title_block")
            if isinstance(tb_override, dict) and isinstance(tb_override.get("part_name"), str) and tb_override["part_name"].strip():
                part_name_override = " ".join(tb_override["part_name"].split())
        build_part_name = part_name_override or part_label
        drawing_info: dict | None = None
        payload_drawing: dict | None = None
        drawing_views_meta: list | None = None
        drawing_edit_meta: dict | None = None
        drawing_error: str | None = drawing_import_error or mbd_import_error
        qa_report: dict | None = None
        qa_written = False
        mbd_written = False
        if drawing_error is None and export_engineering_drawing is not None:
            try:
                with open(step_path, "rb") as handle:
                    step_data = handle.read()
                step_sha256 = hashlib.sha256(step_data).hexdigest()
                step_size = len(step_data)

                features = extract_brep_features(part)
                mbd = build_mbd(
                    features,
                    params=params,
                    material=material_spec,
                    metrics=metrics,
                    part_name=build_part_name,
                    geometry_sha256=step_sha256,
                    step_bytes=step_size,
                    task_id=task_hint,
                    revision=revision_val,
                )
                if drawing_overrides and apply_drawing_overrides is not None:
                    apply_drawing_overrides(mbd, drawing_overrides)
                mbd_errors = validate_mbd(mbd)
                mbd_doc = mbd if not mbd_errors else {**mbd, "validation_errors": list(mbd_errors)}
                _write_json(os.path.join(out_dir, "mbd.json"), _jsonable(mbd_doc))
                mbd_written = True

                drawing_info = export_engineering_drawing(
                    part,
                    out_dir,
                    part_name=build_part_name,
                    params=params,
                    material=material_spec,
                    metrics=metrics,
                    task_id=task_hint,
                    mbd=mbd,
                    pdf=True,
                )
                manifest = drawing_info.pop("manifest", None) if isinstance(drawing_info, dict) else None
                if not isinstance(manifest, dict):
                    manifest = {}
                artifacts = _collect_artifacts(out_dir, step_size, _ezdxf)
                dfm = review_dfm(mbd)
                qa_report = run_qa_gate(mbd, manifest, artifacts=artifacts, dfm=dfm)
                qa_report = _with_qa_identity(qa_report, mbd)
                _write_json(os.path.join(out_dir, "drawing_qa.json"), _jsonable(qa_report))
                qa_written = True
                if qa_report.get("gate", {}).get("publishable"):
                    payload_drawing = _jsonable(drawing_info) if isinstance(drawing_info, dict) else None
                    drawing_views_meta = _compact_views(manifest)
                    drawing_edit_meta = _jsonable(_build_drawing_edit(manifest, mbd))
                else:
                    # Gate blocked: never publish drawing files; keep MBD + QA report for diagnosis.
                    _remove_drawing_files(out_dir)
                    payload_drawing = None
                    drawing_info = None
                    reasons = "；".join(str(e) for e in (qa_report.get("errors") or []))
                    drawing_error = "QA 门禁未通过，已阻止发布：" + reasons[:300]
            except Exception as exc:  # noqa: BLE001 - drawing/MBD pipeline is best effort
                drawing_error = f"MBD/drawing pipeline failed: {type(exc).__name__}: {exc}"[:400]
                drawing_info = None
                _remove_drawing_files(out_dir)
                if mbd_written and not qa_written and run_qa_gate is not None:
                    try:
                        with open(os.path.join(out_dir, "mbd.json"), "r", encoding="utf-8") as handle:
                            mbd_doc = json.load(handle)
                        qa_report = run_qa_gate(mbd_doc, {}, artifacts=None)
                        _write_json(os.path.join(out_dir, "drawing_qa.json"), _jsonable(qa_report))
                        qa_written = True
                    except Exception:
                        qa_report = None
        else:
            payload_drawing = None

        payload: dict = {"ok": True, "params": params, "metrics": metrics, "revision": revision_val}
        if mbd_written:
            payload["mbd_json"] = "mbd.json"
        if qa_written and isinstance(qa_report, dict):
            payload["drawing_qa"] = _jsonable(qa_report)
            payload["drawing_qa_json"] = "drawing_qa.json"
        if drawing_error:
            payload["drawing_error"] = drawing_error
        elif payload_drawing is not None:
            payload["drawing"] = payload_drawing
            if drawing_views_meta is not None:
                payload["drawing_views"] = drawing_views_meta
            if drawing_edit_meta is not None:
                payload["drawing_edit"] = drawing_edit_meta
        _write_result(result_path, payload)
        return 0
    except BaseException:  # noqa: BLE001 - convert every failure into a JSON traceback
        _write_result(result_path, {"ok": False, "error": _clean_error(traceback.format_exc(), out_dir, script_path)})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
