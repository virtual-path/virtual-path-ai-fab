"""Export artifacts into the fixed local ``<data_dir>/exports`` folder.

The backend copies or generates every exportable file server-side so the UI can
"export" without browser downloads or folder-picker dialogs.  Every file lives
under ``<settings.data_dir>/exports``:

- task artifacts (drawings, QA/MBD JSON, reports, AI logs) go into
  ``exports/<task_id>/`` keeping their fixed public filename;
- the all-tasks AI log bundle goes into the exports root as
  ``ai_log_all_<YYYYMMDD>.zip`` (local date);
- frontend-generated text files (e.g. ``*.aifab.json``) go into the exports root
  under a strictly validated basename.

No user-supplied path is ever joined to the exports root without validation, and
writes are atomic (temp file in the destination folder + ``os.replace``) so an
interrupted export never leaves a truncated artifact behind.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.diagnostics import build_all_bundle, build_bundle, build_diagnostics, render_markdown
from app.report.builder import ReportIncomplete, build_report, render_report_html
from app.storage import get_task, init_db

EXPORTS_DIRNAME = "exports"

# Final engineering-drawing files copied verbatim from ``files/<task_id>/final``.
DRAWING_ARTIFACTS = ("drawing.dxf", "drawing.svg", "drawing.pdf")
QA_ARTIFACTS = ("drawing_qa.json", "mbd.json")
FINAL_FILE_ARTIFACTS = DRAWING_ARTIFACTS + QA_ARTIFACTS
REPORT_ARTIFACTS = ("report.html", "report.json")
AI_LOG_ARTIFACTS = ("ai_log.json", "ai_log.md", "ai_log.zip")
TASK_ARTIFACTS = FINAL_FILE_ARTIFACTS + REPORT_ARTIFACTS + AI_LOG_ARTIFACTS
ALL_LOG_ARTIFACT = "ai_log_all.zip"
EXPORT_ARTIFACTS = TASK_ARTIFACTS + (ALL_LOG_ARTIFACT,)

TASK_NOT_FOUND_DETAIL = "task not found"
DRAWING_MISSING_DETAIL = "该任务没有可导出的工程图（尚未生成或 QA 门禁未通过）"

MAX_EXPORT_FILENAME_LEN = 120
MAX_EXPORT_CONTENT_CHARS = 10_000_000

_INVALID_FILENAME_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


class ExportError(Exception):
    """Export failure carrying the HTTP status code and user-facing Chinese detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# --------------------------------------------------------------------------- paths


def exports_root(settings: Settings) -> Path:
    """Absolute exports folder (``<data_dir>/exports``)."""
    return (Path(settings.data_dir) / EXPORTS_DIRNAME).resolve()


def task_export_dir(settings: Settings, task_id: str) -> Path:
    """Absolute per-task export folder (``<exports>/<task_id>``), validated to stay inside the root."""
    return _safe_child(exports_root(settings), task_id)


def _prepare(settings: Settings) -> Path:
    """Create data/exports folders and the SQLite schema, returning the absolute exports root."""
    settings.ensure_dirs()
    init_db(settings.db_path)
    root = exports_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_child(root: Path, name: str) -> Path:
    """Resolve ``root / name`` and guarantee it is a direct child of ``root`` (no traversal)."""
    resolved_root = root.resolve()
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or "\x00" in name
        or "/" in name
        or "\\" in name
    ):
        raise ExportError(422, "导出路径非法：文件名不能包含路径分隔符或 ..")
    candidate = (resolved_root / name).resolve()
    try:
        relative = candidate.relative_to(resolved_root)
    except ValueError:
        raise ExportError(422, "导出路径非法：目标不在导出目录内") from None
    if len(relative.parts) != 1:
        raise ExportError(422, "导出路径非法：目标不在导出目录内")
    return candidate


def _atomic_write(target: Path, data: bytes) -> int:
    """Atomically write ``data`` to ``target`` (overwriting) and return the byte count."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return len(data)


def _result(artifact: str, target: Path, size: int) -> dict[str, Any]:
    resolved = target.resolve()
    return {
        "ok": True,
        "artifact": artifact,
        "filename": resolved.name,
        "path": str(resolved),
        "folder": str(resolved.parent),
        "size": size,
    }


# --------------------------------------------------------------------------- filename validation


def validate_export_filename(filename: str) -> str:
    """Validate a caller-supplied export filename; returns the stripped basename.

    Raises :class:`ExportError` (422) with a Chinese ``文件名非法：…`` message for
    empty/over-long names, path separators, ``..``, Windows-invalid/control characters,
    trailing dots/spaces and Windows reserved device names (CON, PRN, AUX, NUL, COM1-9,
    LPT1-9 — also with an extension such as ``CON.txt``).
    """
    if not isinstance(filename, str):
        raise ExportError(422, "文件名非法：必须是字符串")
    name = filename.strip()
    if not name:
        raise ExportError(422, "文件名非法：文件名不能为空")
    if len(name) > MAX_EXPORT_FILENAME_LEN:
        raise ExportError(422, f"文件名非法：长度不能超过 {MAX_EXPORT_FILENAME_LEN} 个字符")
    if ".." in name:
        raise ExportError(422, "文件名非法：不能包含 ..")
    if any(char in _INVALID_FILENAME_CHARS for char in name):
        raise ExportError(422, '文件名非法：不能包含 / \\ < > : " | ? * 等字符')
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ExportError(422, "文件名非法：不能包含控制字符")
    if name.endswith(".") or name.endswith(" "):
        raise ExportError(422, "文件名非法：不能以点或空格结尾")
    # Windows reserves device names regardless of extension or trailing spaces before the dot
    # (e.g. "CON", "con.json", "COM1 .txt").
    stem = name.split(".", 1)[0].rstrip(" .").upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise ExportError(422, f"文件名非法：{stem} 是 Windows 保留文件名")
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        raise ExportError(422, "文件名非法：包含无法编码的字符") from None
    return name


# --------------------------------------------------------------------------- exports


def _read_final_artifact(settings: Settings, task_id: str, artifact: str) -> bytes:
    source = settings.files_dir / task_id / "final" / artifact
    try:
        if not source.is_file() or source.stat().st_size <= 0:
            raise FileNotFoundError(str(source))
        data = source.read_bytes()
    except OSError:
        data = b""
    if not data:
        if artifact in DRAWING_ARTIFACTS:
            raise ExportError(409, DRAWING_MISSING_DETAIL)
        raise ExportError(409, f"该任务没有可导出的 {artifact} 文件")
    return data


def _build_task_bytes(settings: Settings, task: dict[str, Any], task_id: str, artifact: str) -> bytes:
    if artifact in FINAL_FILE_ARTIFACTS:
        return _read_final_artifact(settings, task_id, artifact)

    if artifact in REPORT_ARTIFACTS:
        try:
            report = build_report(task)
        except ReportIncomplete as exc:
            raise ExportError(409, str(exc)) from None
        if artifact == "report.json":
            return json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
        return render_report_html(report).encode("utf-8")

    if artifact == "ai_log.zip":
        bundle = build_bundle(task_id, settings)
        if bundle is None:
            raise ExportError(404, TASK_NOT_FOUND_DETAIL)
        return bundle

    # ai_log.json / ai_log.md: built from the same redacted diagnostics document as the
    # existing diagnostics routes (API keys / secrets are scrubbed before export).
    diagnostics = build_diagnostics(task_id, settings)
    if diagnostics is None:
        raise ExportError(404, TASK_NOT_FOUND_DETAIL)
    if artifact == "ai_log.json":
        return json.dumps(diagnostics, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    return render_markdown(diagnostics).encode("utf-8")


def export_artifact(settings: Settings, artifact: str, task_id: str | None = None) -> dict[str, Any]:
    """Export one named artifact into the local exports folder and describe where it landed."""
    root = _prepare(settings)

    if artifact == ALL_LOG_ARTIFACT:
        # Whole-installation bundle: no task_id needed; any supplied task_id is ignored.
        data = build_all_bundle(settings)
        filename = f"ai_log_all_{datetime.now().strftime('%Y%m%d')}.zip"
        target = _safe_child(root, filename)
        size = _atomic_write(target, data)
        return _result(artifact, target, size)

    if artifact not in TASK_ARTIFACTS:
        raise ExportError(422, f"不支持的导出类型：{artifact}")

    normalized_task_id = (task_id or "").strip() if isinstance(task_id, str) else ""
    if not normalized_task_id:
        raise ExportError(422, f"导出 {artifact} 需要提供 task_id")

    task = get_task(settings.db_path, normalized_task_id)
    if task is None:
        raise ExportError(404, TASK_NOT_FOUND_DETAIL)

    folder = task_export_dir(settings, normalized_task_id)
    data = _build_task_bytes(settings, task, normalized_task_id, artifact)
    target = _safe_child(folder, artifact)
    size = _atomic_write(target, data)
    return _result(artifact, target, size)


def export_file(settings: Settings, filename: str, content: str) -> dict[str, Any]:
    """Write a frontend-generated UTF-8 text file (e.g. ``*.aifab.json``) into the exports root."""
    name = validate_export_filename(filename)
    if not isinstance(content, str):
        raise ExportError(422, "导出内容非法：必须是字符串")
    if len(content) > MAX_EXPORT_CONTENT_CHARS:
        raise ExportError(422, f"导出内容过大：不能超过 {MAX_EXPORT_CONTENT_CHARS} 个字符")
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError:
        raise ExportError(422, "导出内容非法：包含无法编码的字符") from None

    root = _prepare(settings)
    target = _safe_child(root, name)
    size = _atomic_write(target, data)
    return _result("file", target, size)
