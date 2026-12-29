"""Isolated CAD worker executed as a child process.

    python -I worker.py <script_path> <out_dir> <result_path>

Defense in depth: re-runs the static AST whitelist, removes dangerous builtins,
restricts imports, installs a CPython audit hook (blocks process/network events
and writes outside the output directory) and only then execs the generated
script. The authoritative result is a JSON file written to <result_path>; the
exit code is 0 even when the script fails.
"""
from __future__ import annotations

import builtins
import json
import os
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

_BLOCKED_EVENT_PREFIXES = (
    "subprocess.", "os.system", "os.exec", "os.spawn", "os.fork", "os.posix_spawn",
    "os.kill", "os.startfile", "socket.", "urllib.", "http.client.", "ftplib.",
    "smtplib.", "poplib.", "imaplib.", "webbrowser.", "pty.", "telnetlib.",
)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_FS_EVENTS = ("os.remove", "os.unlink", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate")


def _write_result(result_path: str, payload: dict) -> None:
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)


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
    try:
        from drawing import export_engineering_drawing
    except Exception as exc:  # pragma: no cover - environment problem
        export_engineering_drawing = None  # type: ignore[assignment]
        drawing_import_error: str | None = f"drawing module import failed: {exc}"
    else:
        drawing_import_error = None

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
        # Engineering drawing (DXF + SVG) is best-effort: a drawing failure must
        # never fail the CAD run.
        drawing_info = None
        drawing_error = drawing_import_error
        if export_engineering_drawing is not None:
            try:
                drawing_info = export_engineering_drawing(part, out_dir, part_name=params.get("shape") or "part")
            except Exception as exc:  # noqa: BLE001 - drawing is optional
                drawing_error = f"{type(exc).__name__}: {exc}"[:300]
                for name in ("drawing.dxf", "drawing.svg"):
                    try:
                        os.remove(os.path.join(out_dir, name))
                    except OSError:
                        pass
        payload = {"ok": True, "params": params, "metrics": metrics}
        if drawing_info is not None:
            payload["drawing"] = drawing_info
        if drawing_error:
            payload["drawing_error"] = drawing_error
        _write_result(result_path, payload)
        return 0
    except BaseException:  # noqa: BLE001 - convert every failure into a JSON traceback
        _write_result(result_path, {"ok": False, "error": _clean_error(traceback.format_exc(), out_dir, script_path)})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
