"""Transactional CAD / engineering-drawing edits (POST /api/tasks/{task_id}/edit).

Two edit kinds share one transactional pipeline:

* ``kind="cad"`` — patch top-level PARAMS literals in the stored script (AST
  surgery, no re-generation), replace the whole script, and/or change the
  material. Geometry/STL/STEP and the drawing are re-exported under a fresh
  attempt tag with ``publish=False``; only after the worker and the MBD/QA gate
  pass is the attempt published to ``final/`` and the task payload updated.
* ``kind="drawing"`` — override title block / technical requirements / general
  notes / roughness / GD&T tolerance texts, applied to the MBD model before
  validate/export so the sheet, ``mbd.json``, QA manifest and PDF all agree.
  Geometry/material are untouched (part.stl/part.step bytes stay identical).

Any failure (validation, static check, CAD error, QA gate, incomplete
artifacts) raises ``EditError`` (HTTP 422) and leaves the previously published
``final/`` files, task generate payload, revision and edit history unchanged.
"""
from __future__ import annotations

import ast
import copy
import json
import math
import re
import shutil
from datetime import date
from pathlib import Path
from typing import Any

from app.cad.runner import (
    CadRunResult,
    _publish_from_out_dir,
    _resolved_material,
    run_cad_script,
)
from app.cad.static_check import ScriptRejected, check_script
from app.config import Settings
from app.llm.cad_generator import _build_response
from app.materials import resolve_material
from app.models import EditRequest
from app.storage import clear_task_stages, get_task, save_task_stage, utc_now

GATE_BLOCKED_DETAIL = (
    "CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放"
)
NO_CAD_RESULT_DETAIL = "任务还没有可编辑的 CAD 结果"
NO_CHANGES_DETAIL = "没有需要应用的修改"
PARAMS_NOT_LITERAL_DETAIL = "脚本中的 PARAMS 不是字面量字典，无法参数化编辑；请使用脚本编辑"

_DRAWING_KEYS = ("title_block", "tech_requirements", "general_notes", "roughness", "gdt")
_TITLE_BLOCK_EDITABLE = ("part_name", "designer", "reviewer", "approver", "quantity", "date")
_TITLE_BLOCK_TEXT_FIELDS = ("part_name", "designer", "reviewer", "approver")
_GENERAL_NOTE_KEYS = ("roughness", "linear_tolerance", "geometric_tolerance")
_ROUGHNESS_VALUES = ("Ra0.4", "Ra0.8", "Ra1.6", "Ra3.2", "Ra6.3", "Ra12.5", "Ra25")
_RA_NUMBERS = (0.4, 0.8, 1.6, 3.2, 6.3, 12.5, 25.0)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RA_TOKEN_RE = re.compile(r"(?i)ra\s*([0-9]+(?:\.[0-9]+)?)")
_GD_TOL_RE = re.compile(r"^(Ø)?([0-9]+(?:\.[0-9]+)?)$")
_GD_DIA_CHARACTERISTICS = frozenset({"position", "concentricity"})
_REQUIRED_ARTIFACTS = (
    "part.stl", "part.step", "drawing.dxf", "drawing.svg", "drawing.pdf", "mbd.json", "drawing_qa.json",
)


class EditError(Exception):
    """Edit failure carrying an HTTP status code and a clear user-facing detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _truncate(text: str, limit: int = 1500) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


# --------------------------------------------------------------------------- revision helpers


def _letters_to_int(text: str) -> int:
    number = 0
    for ch in text:
        number = number * 26 + (ord(ch) - ord("A") + 1)
    return number


def _int_to_letters(number: int) -> str:
    out = ""
    while number > 0:
        number, rem = divmod(number - 1, 26)
        out = chr(ord("A") + rem) + out
    return out or "A"


def next_revision(revision: Any) -> str:
    """Next Excel-style revision letter: A->B->...->Z->AA->AB... (missing/invalid -> 'A')."""
    raw = revision.strip().upper() if isinstance(revision, str) else ""
    if not raw or not re.fullmatch(r"[A-Z]+", raw):
        return "A"
    return _int_to_letters(_letters_to_int(raw) + 1)


def _current_revision(payload: dict[str, Any]) -> str:
    raw = payload.get("revision")
    if isinstance(raw, str) and re.fullmatch(r"[A-Za-z]+", raw.strip()):
        return raw.strip().upper()
    return "A"


# --------------------------------------------------------------------------- QA gate helper


def drawing_gate_block_reason(task: dict[str, Any] | None) -> str | None:
    """None when the task's CAD + engineering drawing passed the QA gate, else the 409 copy."""
    if not isinstance(task, dict):
        return GATE_BLOCKED_DETAIL
    gen = task.get("generate")
    if not isinstance(gen, dict) or not gen:
        return GATE_BLOCKED_DETAIL
    drawing_error = gen.get("drawing_error")
    if isinstance(drawing_error, str) and drawing_error.strip():
        return GATE_BLOCKED_DETAIL
    qa = gen.get("drawing_qa")
    if not isinstance(qa, dict) or not qa:
        return GATE_BLOCKED_DETAIL
    if qa.get("publishable") is not True:
        return GATE_BLOCKED_DETAIL
    status = qa.get("status")
    if isinstance(status, str) and status.strip().lower() == "failed":
        return GATE_BLOCKED_DETAIL
    gate = qa.get("gate")
    if isinstance(gate, dict) and gate.get("publishable") is False:
        return GATE_BLOCKED_DETAIL
    return None


# --------------------------------------------------------------------------- PARAMS AST surgery


def _is_json_primitive(value: Any) -> bool:
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_primitive(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_primitive(item) for key, item in value.items())
    return False


def _py_literal(value: Any, indent: int = 0) -> str:
    """Render a Python literal (True/False/None, unicode strings, nested containers)."""
    if value is None:
        return "None"
    if value is True:
        return "True"
    if value is False:
        return "False"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite float")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    pad = " " * indent
    pad_in = " " * (indent + 4)
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [
            f"{pad_in}{json.dumps(str(key), ensure_ascii=False)}: {_py_literal(item, indent + 4)}"
            for key, item in value.items()
        ]
        return "{\n" + ",\n".join(items) + f",\n{pad}" + "}"
    if isinstance(value, (list, tuple)):
        opened, closed = ("[", "]") if isinstance(value, list) else ("(", ")")
        if not value:
            return opened + closed
        items = [f"{pad_in}{_py_literal(item, indent + 4)}" for item in value]
        return opened + "\n" + ",\n".join(items) + f",\n{pad}{closed}"
    raise ValueError(f"unsupported literal type: {type(value).__name__}")


def _ast_offset(source: str, lineno: int, col_bytes: int) -> int:
    """Character offset in `source` for an AST (lineno, UTF-8 byte column) position."""
    lines = source.splitlines(keepends=True)
    if lineno <= 1:
        line_start = 0
    else:
        line_start = sum(len(line) for line in lines[: lineno - 1])
    if lineno - 1 >= len(lines):
        return len(source)
    line = lines[lineno - 1]
    prefix = line.encode("utf-8")[:col_bytes].decode("utf-8", errors="ignore")
    return line_start + len(prefix)


def _find_params_dict(tree: ast.Module) -> ast.Dict:
    for node in reversed(tree.body):
        value: ast.expr | None = None
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "PARAMS"
        ):
            value = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "PARAMS"
            and node.value is not None
        ):
            value = node.value
        else:
            continue
        if isinstance(value, ast.Dict):
            return value
        break
    raise EditError(422, PARAMS_NOT_LITERAL_DETAIL)


def patch_script_params(
    script: str, patch: dict[str, Any]
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Merge `patch` into the top-level literal `PARAMS = {...}` dict; returns (new_script, old, new).

    Only the exact span of the dict literal is replaced; the rest of the script is
    preserved byte-for-byte and a trailing newline is ensured.
    """
    try:
        tree = ast.parse(script, filename="<stored>", mode="exec")
    except SyntaxError as exc:
        raise EditError(422, f"脚本语法错误，无法解析 PARAMS：{exc.msg}（第 {exc.lineno} 行）") from None
    dict_node = _find_params_dict(tree)
    try:
        old_params = ast.literal_eval(dict_node)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        raise EditError(422, PARAMS_NOT_LITERAL_DETAIL) from None
    if not isinstance(old_params, dict):
        raise EditError(422, PARAMS_NOT_LITERAL_DETAIL)
    old_params = dict(old_params)

    if "shape" in patch:
        raise EditError(422, '不允许修改参数 "shape"（零件类型由脚本决定；如需更换零件类型请使用脚本编辑）')

    existing_keys = [key for key in old_params if isinstance(key, str)]
    allowed = [key for key in existing_keys if key != "shape"]
    for extra in ("material", "assumptions"):
        if extra not in allowed:
            allowed.append(extra)
    unknown = [key for key in patch if key not in allowed]
    if unknown:
        raise EditError(
            422,
            f"不允许修改参数：{', '.join(str(k) for k in unknown)}；可编辑参数：{', '.join(sorted(allowed))}",
        )
    for key, value in patch.items():
        if not _is_json_primitive(value):
            raise EditError(
                422,
                f"参数 {key} 的值必须为 JSON 基础类型（字符串/数字/布尔/null/列表/对象），且不能为 NaN/Infinity",
            )

    merged = {**old_params, **patch}
    start = _ast_offset(script, dict_node.lineno, dict_node.col_offset)
    end = _ast_offset(script, dict_node.end_lineno or dict_node.lineno, dict_node.end_col_offset or 0)
    lines = script.splitlines()
    line = lines[dict_node.lineno - 1] if 0 <= dict_node.lineno - 1 < len(lines) else ""
    base_indent = len(line[: len(line) - len(line.lstrip(" \t"))])
    try:
        literal = _py_literal(merged, base_indent)
    except ValueError as exc:
        raise EditError(422, f"无法生成 PARAMS 字面量：{exc}") from None
    new_script = script[:start] + literal + script[end:]
    if not new_script.endswith("\n"):
        new_script += "\n"
    return new_script, old_params, merged


# --------------------------------------------------------------------------- drawing overrides


def _validate_date(value: Any) -> str:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise EditError(422, f"标题栏日期格式非法：{value!r}（应为 YYYY-MM-DD）")
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise EditError(422, f"标题栏日期不是真实日期：{text}") from None
    if parsed.year < 2000:
        raise EditError(422, f"标题栏日期不能为占位日期：{text}")
    if parsed > date.today():
        raise EditError(422, f"标题栏日期不能晚于今天（{date.today().isoformat()}）：{text}")
    return parsed.isoformat()


def _validate_roughness_value(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise EditError(422, f"{where} 必须为字符串")
    normalized = value.strip()
    if normalized not in _ROUGHNESS_VALUES:
        raise EditError(
            422,
            f"{where} 值非法：{normalized!r}（允许：{'/'.join(_ROUGHNESS_VALUES)}）",
        )
    return normalized


def _validate_general_note(key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise EditError(422, f"general_notes.{key} 必须为字符串")
    text = " ".join(value.split())
    if not text:
        raise EditError(422, f"general_notes.{key} 不能为空")
    if len(text) > 60:
        raise EditError(422, f"general_notes.{key} 过长（最多 60 个字符）")
    if key == "roughness" and re.search(r"(?i)ra", text):
        tokens = _RA_TOKEN_RE.findall(text)
        if not tokens:
            raise EditError(422, f"general_notes.roughness 的 Ra 值格式非法：{text!r}")
        for token in tokens:
            try:
                number = float(token)
            except ValueError:
                raise EditError(422, f"general_notes.roughness 的 Ra 值非法：Ra{token}") from None
            if not any(abs(number - allowed) <= 1e-9 for allowed in _RA_NUMBERS):
                raise EditError(
                    422,
                    f"general_notes.roughness 的 Ra 值非法：Ra{token}（允许 Ra0.4/Ra0.8/Ra1.6/Ra3.2/Ra6.3/Ra12.5/Ra25）",
                )
    return text


def _validate_gdt_tolerance(value: Any, tid: str, characteristic: str) -> str:
    if not isinstance(value, str):
        raise EditError(422, f"形位公差 {tid} 的 tolerance_text 必须为字符串")
    text = value.strip()
    for symbol in ("⌀", "∅", "Φ", "φ", "ϕ", "ø"):
        text = text.replace(symbol, "Ø")
    match = _GD_TOL_RE.match(text)
    if not match:
        raise EditError(
            422,
            f"形位公差 {tid} 的 tolerance_text 格式非法：{value!r}（应为正数如 0.05，或 Ø0.2；不支持负值/科学计数法）",
        )
    try:
        number = float(match.group(2))
    except ValueError:
        raise EditError(422, f"形位公差 {tid} 的 tolerance_text 格式非法：{value!r}") from None
    if not math.isfinite(number) or number < 0.001:
        raise EditError(422, f"形位公差 {tid} 的公差值必须为 ≥ 0.001 的正数：{value!r}")
    if match.group(1) and characteristic not in _GD_DIA_CHARACTERISTICS:
        raise EditError(
            422,
            f"形位公差 {tid}（{characteristic}）不支持 Ø 前缀；仅位置度/同轴度可使用 Ø",
        )
    return ("Ø" if match.group(1) else "") + match.group(2)


def _validate_drawing_request(drawing: Any, old_edit: dict[str, Any]) -> dict[str, Any]:
    """Validate / normalise the user's drawing override object; raises EditError(422)."""
    if drawing is None:
        raise EditError(422, NO_CHANGES_DETAIL)
    if not isinstance(drawing, dict):
        raise EditError(422, "drawing 必须为 JSON 对象")
    if not drawing:
        raise EditError(422, NO_CHANGES_DETAIL)
    unknown_top = [key for key in drawing if key not in _DRAWING_KEYS]
    if unknown_top:
        raise EditError(
            422,
            f"不允许的工程图修改字段：{', '.join(str(k) for k in unknown_top)}（允许：{', '.join(_DRAWING_KEYS)}）",
        )

    normalized: dict[str, Any] = {}

    if "title_block" in drawing:
        raw_tb = drawing.get("title_block")
        if not isinstance(raw_tb, dict):
            raise EditError(422, "title_block 必须为 JSON 对象")
        unknown_tb = [key for key in raw_tb if key not in _TITLE_BLOCK_EDITABLE]
        if unknown_tb:
            raise EditError(
                422,
                f"不允许修改标题栏字段：{', '.join(str(k) for k in unknown_tb)}"
                f"（允许：{', '.join(_TITLE_BLOCK_EDITABLE)}；图号/材料/比例/版本/重量/投影/单位不可通过图纸编辑修改）",
            )
        tb: dict[str, Any] = {}
        for key, value in raw_tb.items():
            if key in _TITLE_BLOCK_TEXT_FIELDS:
                if not isinstance(value, str):
                    raise EditError(422, f"title_block.{key} 必须为字符串")
                text = " ".join(value.split())
                if not text:
                    raise EditError(422, f"title_block.{key} 不能为空")
                if len(text) > 60:
                    raise EditError(422, f"title_block.{key} 过长（最多 60 个字符）")
                tb[key] = text
            elif key == "quantity":
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 999:
                    raise EditError(422, f"title_block.quantity 必须为 1..999 的整数（收到 {value!r}）")
                tb[key] = value
            elif key == "date":
                tb[key] = _validate_date(value)
        if tb:
            normalized["title_block"] = tb

    if "tech_requirements" in drawing:
        raw_tech = drawing.get("tech_requirements")
        if not isinstance(raw_tech, list):
            raise EditError(422, "tech_requirements 必须为字符串列表（1..10 条）")
        if not 1 <= len(raw_tech) <= 10:
            raise EditError(422, f"tech_requirements 必须包含 1..10 条技术要求（收到 {len(raw_tech)} 条）")
        tech: list[str] = []
        for index, item in enumerate(raw_tech):
            if not isinstance(item, str):
                raise EditError(422, f"tech_requirements[{index}] 必须为字符串")
            text = " ".join(item.split())
            if not text:
                raise EditError(422, f"tech_requirements[{index}] 不能为空")
            if len(text) > 300:
                raise EditError(422, f"tech_requirements[{index}] 过长（最多 300 个字符）")
            tech.append(text)
        normalized["tech_requirements"] = tech

    if "general_notes" in drawing:
        raw_gn = drawing.get("general_notes")
        if not isinstance(raw_gn, dict):
            raise EditError(422, "general_notes 必须为 JSON 对象")
        unknown_gn = [key for key in raw_gn if key not in _GENERAL_NOTE_KEYS]
        if unknown_gn:
            raise EditError(
                422,
                f"不允许修改 general_notes 字段：{', '.join(str(k) for k in unknown_gn)}"
                f"（允许：{', '.join(_GENERAL_NOTE_KEYS)}）",
            )
        gn = {key: _validate_general_note(key, value) for key, value in raw_gn.items()}
        if gn:
            normalized["general_notes"] = gn

    old_rough_items = old_edit.get("roughness") if isinstance(old_edit.get("roughness"), list) else []
    old_rough_ids = [
        item["id"] for item in old_rough_items
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]
    if "roughness" in drawing:
        raw_rough = drawing.get("roughness")
        if not isinstance(raw_rough, list):
            raise EditError(422, "roughness 必须为列表（[{id, value}]）")
        rough: list[dict[str, str]] = []
        for index, item in enumerate(raw_rough):
            if not isinstance(item, dict):
                raise EditError(422, f"roughness[{index}] 必须为 {{id, value}} 对象")
            unknown_item_keys = [key for key in item if key not in ("id", "value")]
            if unknown_item_keys:
                raise EditError(422, f"roughness[{index}] 含不允许的字段：{', '.join(map(str, unknown_item_keys))}")
            rid = item.get("id")
            if not isinstance(rid, str) or not rid.strip():
                raise EditError(422, f"roughness[{index}].id 必须为非空字符串")
            rid = rid.strip()
            if rid not in old_rough_ids:
                raise EditError(
                    422,
                    f"未知的粗糙度标注 id：{rid}（可编辑 id：{', '.join(old_rough_ids) or '无'}）",
                )
            value = _validate_roughness_value(item.get("value"), f"roughness[{rid}].value")
            rough.append({"id": rid, "value": value})
        if rough:
            normalized["roughness"] = rough

    old_gdt_items = old_edit.get("gdt") if isinstance(old_edit.get("gdt"), list) else []
    old_gdt_map = {
        item["id"]: str(item.get("characteristic") or "")
        for item in old_gdt_items
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    if "gdt" in drawing:
        raw_gdt = drawing.get("gdt")
        if not isinstance(raw_gdt, list):
            raise EditError(422, "gdt 必须为列表（[{id, tolerance_text}]）")
        gdt: list[dict[str, str]] = []
        for index, item in enumerate(raw_gdt):
            if not isinstance(item, dict):
                raise EditError(422, f"gdt[{index}] 必须为 {{id, tolerance_text}} 对象")
            unknown_item_keys = [key for key in item if key not in ("id", "tolerance_text")]
            if unknown_item_keys:
                raise EditError(422, f"gdt[{index}] 含不允许的字段：{', '.join(map(str, unknown_item_keys))}")
            tid = item.get("id")
            if not isinstance(tid, str) or not tid.strip():
                raise EditError(422, f"gdt[{index}].id 必须为非空字符串")
            tid = tid.strip()
            if tid not in old_gdt_map:
                raise EditError(
                    422,
                    f"未知的形位公差 id：{tid}（可编辑 id：{', '.join(old_gdt_map) or '无'}）",
                )
            text = _validate_gdt_tolerance(item.get("tolerance_text"), tid, old_gdt_map[tid])
            gdt.append({"id": tid, "tolerance_text": text})
        if gdt:
            normalized["gdt"] = gdt

    if not normalized:
        raise EditError(422, NO_CHANGES_DETAIL)
    return normalized


def _merge_drawing_overrides(old_edit: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """Effective full override state: current drawing_edit (from the task) + the request patch."""
    old_tb = old_edit.get("title_block") if isinstance(old_edit.get("title_block"), dict) else {}
    tb: dict[str, Any] = {}
    for key in _TITLE_BLOCK_EDITABLE:
        value = old_tb.get(key)
        if key == "quantity":
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                tb[key] = value
        elif key == "date":
            if isinstance(value, str) and _DATE_RE.match(value.strip()):
                tb[key] = value.strip()
        elif isinstance(value, str) and value.strip():
            tb[key] = value.strip()
    tb.update(request.get("title_block") or {})

    if "tech_requirements" in request:
        tech = [str(item) for item in request["tech_requirements"]]
    else:
        old_tech = old_edit.get("tech_requirements") if isinstance(old_edit.get("tech_requirements"), list) else []
        tech = [str(item) for item in old_tech if isinstance(item, str) and item.strip()]

    old_gn = old_edit.get("general_notes") if isinstance(old_edit.get("general_notes"), dict) else {}
    gn: dict[str, str] = {}
    for key in _GENERAL_NOTE_KEYS:
        value = old_gn.get(key)
        if isinstance(value, str) and value.strip():
            gn[key] = value.strip()
    gn.update(request.get("general_notes") or {})

    rough_order: list[str] = []
    rough_values: dict[str, str] = {}
    old_rough = old_edit.get("roughness") if isinstance(old_edit.get("roughness"), list) else []
    for item in old_rough:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] not in rough_values:
            rough_order.append(item["id"])
            rough_values[item["id"]] = str(item.get("value") or "")
    for item in request.get("roughness") or []:
        rid = item["id"]
        if rid not in rough_values:
            rough_order.append(rid)
        rough_values[rid] = item["value"]

    gdt_order: list[str] = []
    gdt_values: dict[str, str] = {}
    old_gdt = old_edit.get("gdt") if isinstance(old_edit.get("gdt"), list) else []
    for item in old_gdt:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] not in gdt_values:
            gdt_order.append(item["id"])
            gdt_values[item["id"]] = str(item.get("tolerance_text") or "")
    for item in request.get("gdt") or []:
        tid = item["id"]
        if tid not in gdt_values:
            gdt_order.append(tid)
        gdt_values[tid] = item["tolerance_text"]

    return {
        "title_block": tb,
        "tech_requirements": tech,
        "general_notes": gn,
        "roughness": [{"id": rid, "value": rough_values[rid]} for rid in rough_order],
        "gdt": [{"id": tid, "tolerance_text": gdt_values[tid]} for tid in gdt_order],
    }


def _list_field_map(items: Any, field: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                out[item["id"]] = item.get(field)
    return out


def _drawing_changes(old_edit: dict[str, Any], new_edit: dict[str, Any]) -> dict[str, Any]:
    old_edit = old_edit if isinstance(old_edit, dict) else {}
    new_edit = new_edit if isinstance(new_edit, dict) else {}
    old_tb = old_edit.get("title_block") if isinstance(old_edit.get("title_block"), dict) else {}
    new_tb = new_edit.get("title_block") if isinstance(new_edit.get("title_block"), dict) else {}
    tb_changes: dict[str, Any] = {}
    for key in _TITLE_BLOCK_EDITABLE:
        if old_tb.get(key) != new_tb.get(key):
            tb_changes[key] = [old_tb.get(key), new_tb.get(key)]

    old_tech = old_edit.get("tech_requirements") if isinstance(old_edit.get("tech_requirements"), list) else []
    new_tech = new_edit.get("tech_requirements") if isinstance(new_edit.get("tech_requirements"), list) else []

    old_gn = old_edit.get("general_notes") if isinstance(old_edit.get("general_notes"), dict) else {}
    new_gn = new_edit.get("general_notes") if isinstance(new_edit.get("general_notes"), dict) else {}
    gn_changes: dict[str, Any] = {}
    for key in _GENERAL_NOTE_KEYS:
        if old_gn.get(key) != new_gn.get(key):
            gn_changes[key] = [old_gn.get(key), new_gn.get(key)]

    def _diff_lists(field: str) -> dict[str, Any]:
        old_map = _list_field_map(old_edit.get(field), "value" if field == "roughness" else "tolerance_text")
        new_map = _list_field_map(new_edit.get(field), "value" if field == "roughness" else "tolerance_text")
        diff: dict[str, Any] = {}
        for key in list(old_map.keys()) + [k for k in new_map if k not in old_map]:
            if old_map.get(key) != new_map.get(key):
                diff[key] = [old_map.get(key), new_map.get(key)]
        return diff

    return {
        "title_block": tb_changes,
        "tech_requirements_changed": old_tech != new_tech,
        "general_notes": gn_changes,
        "roughness": _diff_lists("roughness"),
        "gdt": _diff_lists("gdt"),
    }


# --------------------------------------------------------------------------- helpers for edits


def _params_diff(old_params: Any, new_params: Any) -> dict[str, Any]:
    old_map = old_params if isinstance(old_params, dict) else {}
    new_map = new_params if isinstance(new_params, dict) else {}
    diff: dict[str, Any] = {}
    keys = list(old_map.keys()) + [key for key in new_map if key not in old_map]
    for key in keys:
        if old_map.get(key) != new_map.get(key):
            diff[key] = [old_map.get(key), new_map.get(key)]
    return diff


def _current_material(gen: dict[str, Any], prompt: str) -> dict[str, Any]:
    raw = gen.get("material")
    if (
        isinstance(raw, dict)
        and isinstance(raw.get("id"), str) and raw["id"].strip()
        and isinstance(raw.get("name"), str) and raw["name"].strip()
    ):
        base = resolve_material(raw["id"], prompt)
        merged = dict(base)
        merged.update({key: value for key, value in raw.items() if value is not None and value != ""})
        merged.setdefault("source", "default")
        return merged
    params = gen.get("params") if isinstance(gen.get("params"), dict) else {}
    return resolve_material(params.get("material"), prompt)


def _resolve_material_override(material: Any, prompt: str) -> dict[str, Any]:
    """Empty/blank material means re-detect from the prompt (same as /api/generate)."""
    if material is None:
        return resolve_material(None, prompt)
    text = str(material).strip()
    return resolve_material(text or None, prompt)


def _material_changed(old_material: dict[str, Any], new_material: dict[str, Any]) -> bool:
    old_key = (old_material.get("id"), old_material.get("name"))
    new_key = (new_material.get("id"), new_material.get("name"))
    return old_key != new_key


def _next_edit_tag(settings: Settings, task_id: str) -> str:
    base = settings.files_dir.resolve() / task_id
    number = 1
    while True:
        tag = f"e{number}"
        if not (base / tag).exists():
            return tag
        number += 1


def _qa_publishable(qa: Any) -> bool:
    if not isinstance(qa, dict):
        return False
    gate = qa.get("gate")
    if isinstance(gate, dict):
        return gate.get("publishable") is True
    return False


def _qa_failure_detail(result: CadRunResult) -> str:
    qa = result.drawing_qa if isinstance(result.drawing_qa, dict) else None
    errors: list[str] = []
    if isinstance(qa, dict):
        raw = qa.get("errors")
        if not isinstance(raw, list) or not raw:
            gate = qa.get("gate")
            raw = gate.get("blocked_reasons") if isinstance(gate, dict) else []
        if isinstance(raw, list):
            errors = [str(item) for item in raw if str(item).strip()]
    error_text = _truncate("；".join(errors), 1100)
    drawing_error = result.drawing_error if isinstance(result.drawing_error, str) else None
    if drawing_error and drawing_error.startswith("QA 门禁"):
        detail = f"工程图 QA 门禁未通过，编辑未生效：{error_text or drawing_error}"
    elif drawing_error:
        detail = f"工程图导出失败，编辑未生效：{drawing_error}"
    elif error_text or (qa is not None and not _qa_publishable(qa)):
        detail = f"工程图 QA 门禁未通过，编辑未生效：{error_text or 'QA 未通过'}"
    else:
        detail = "编辑未生效：工程图未通过 QA 门禁"
    return _truncate(detail, 2000)


def _missing_artifacts(out_dir: Path) -> list[str]:
    missing: list[str] = []
    for name in _REQUIRED_ARTIFACTS:
        path = out_dir / name
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(name)
        except OSError:
            missing.append(name)
    return missing


def _execute_attempt(
    task_id: str,
    tag: str,
    script: str,
    material: dict[str, Any],
    edit_overrides: dict[str, Any],
    settings: Settings,
) -> tuple[CadRunResult, Path]:
    """Run one attempt with publish=False and enforce the CAD + drawing QA gate transactionally."""
    out_dir = (settings.files_dir.resolve() / task_id / tag).resolve()
    result = run_cad_script(
        script,
        task_id,
        tag,
        settings,
        material=material,
        edit_overrides=edit_overrides,
        publish=False,
    )
    if not result.ok:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise EditError(422, _truncate(f"CAD 执行失败，编辑未生效：{result.error or '未知错误'}", 2000))
    qa = result.drawing_qa if isinstance(result.drawing_qa, dict) else None
    if result.drawing_error or not _qa_publishable(qa):
        detail = _qa_failure_detail(result)
        shutil.rmtree(out_dir, ignore_errors=True)
        raise EditError(422, detail)
    missing = _missing_artifacts(out_dir)
    if missing:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise EditError(422, f"编辑未生效：交付产物不完整（缺少 {', '.join(missing)}）")
    return result, out_dir


def _attempts_with_edit(old_attempts: Any, duration_ms: Any) -> list[dict[str, Any]]:
    attempts = (
        [dict(item) for item in old_attempts if isinstance(item, dict)]
        if isinstance(old_attempts, list) else []
    )
    last_no = 0
    for item in attempts:
        number = item.get("attempt_no")
        if isinstance(number, int) and not isinstance(number, bool) and number > last_no:
            last_no = number
    duration = int(duration_ms) if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool) else 0
    attempts.append({
        "attempt_no": last_no + 1,
        "source": "edit",
        "ok": True,
        "error": None,
        "duration_ms": max(0, duration),
    })
    return attempts


def _finish_edit(
    *,
    task_id: str,
    task: dict[str, Any],
    gen: dict[str, Any],
    settings: Settings,
    script: str,
    run: CadRunResult,
    out_dir: Path,
    material: dict[str, Any],
    revision: str,
    entry: dict[str, Any],
    history: list[dict[str, Any]],
    include_parts: bool,
) -> dict[str, Any]:
    final_dir = settings.files_dir / task_id / "final"
    produced = _publish_from_out_dir(out_dir, final_dir, task_id, include_parts=include_parts)
    missing_kinds = [kind for kind in ("dxf", "svg", "pdf", "qa", "mbd") if not produced.get(kind)]
    if missing_kinds:
        raise EditError(422, f"编辑未生效：发布失败（缺少 {', '.join(missing_kinds)}）")
    run.stl_url = f"/files/{task_id}/final/part.stl"
    run.step_url = f"/files/{task_id}/final/part.step"
    run.drawing_dxf_url = produced.get("dxf")
    run.drawing_svg_url = produced.get("svg")
    run.drawing_pdf_url = produced.get("pdf")
    run.drawing_qa_url = produced.get("qa")
    run.mbd_url = produced.get("mbd")
    run.drawing_error = None

    prompt = task.get("prompt")
    if not isinstance(prompt, str) or not prompt:
        prompt = gen.get("prompt") if isinstance(gen.get("prompt"), str) else ""
    retries_raw = gen.get("retries")
    retries = retries_raw if isinstance(retries_raw, int) and not isinstance(retries_raw, bool) else 0
    source = gen.get("source") if isinstance(gen.get("source"), str) and gen.get("source") else "fallback"
    model = gen.get("model") if isinstance(gen.get("model"), str) else None
    # The reference image is historical provenance of the original generation: edits keep
    # `input_image_url` / `input_image` from the previous generate payload and never touch
    # `final/input.png` (publishing only copies part/drawing artifacts and leaves it alone).
    previous_image_url = gen.get("input_image_url")
    input_image_url = previous_image_url if isinstance(previous_image_url, str) and previous_image_url.strip() else None
    previous_image_meta = gen.get("input_image")
    input_image = dict(previous_image_meta) if isinstance(previous_image_meta, dict) else None
    payload = _build_response(
        prompt=prompt,
        task_id=task_id,
        script=script,
        run=run,
        retries=retries,
        source=source,
        model=model,
        attempts=_attempts_with_edit(gen.get("attempts"), run.duration_ms),
        material=material,
        revision=revision,
        edit_history=history,
        edit=entry,
        input_image_url=input_image_url,
        input_image=input_image,
    )
    save_task_stage(settings.db_path, task_id, "generate", payload, "generated")
    clear_task_stages(settings.db_path, task_id, ("process", "simulate"))
    return payload


# --------------------------------------------------------------------------- public entry point


def apply_edit(task_id: str, req: EditRequest, settings: Settings) -> dict[str, Any]:
    task = get_task(settings.db_path, task_id)
    if task is None:
        raise EditError(404, "task not found")
    gen = task.get("generate")
    old_script = gen.get("script") if isinstance(gen, dict) else None
    if not isinstance(gen, dict) or not isinstance(old_script, str) or not old_script.strip():
        raise EditError(409, NO_CAD_RESULT_DETAIL)

    prompt = task.get("prompt")
    if not isinstance(prompt, str) or not prompt:
        prompt = gen.get("prompt") if isinstance(gen.get("prompt"), str) else ""
    old_params = dict(gen.get("params")) if isinstance(gen.get("params"), dict) else {}
    old_material = _current_material(gen, prompt)
    old_revision = _current_revision(gen)
    new_revision = next_revision(old_revision)
    old_history = (
        [copy.deepcopy(item) for item in gen.get("edit_history") if isinstance(item, dict)]
        if isinstance(gen.get("edit_history"), list) else []
    )

    if req.kind == "cad":
        return _apply_cad_edit(
            task_id=task_id, task=task, gen=gen, settings=settings, req=req, prompt=prompt,
            old_script=old_script, old_params=old_params, old_material=old_material,
            old_revision=old_revision, new_revision=new_revision, old_history=old_history,
        )
    if req.kind == "drawing":
        return _apply_drawing_edit(
            task_id=task_id, task=task, gen=gen, settings=settings, req=req, prompt=prompt,
            old_script=old_script, old_material=old_material,
            new_revision=new_revision, old_history=old_history,
        )
    raise EditError(422, f"不支持的编辑类型：{req.kind!r}")


def _apply_cad_edit(
    *,
    task_id: str,
    task: dict[str, Any],
    gen: dict[str, Any],
    settings: Settings,
    req: EditRequest,
    prompt: str,
    old_script: str,
    old_params: dict[str, Any],
    old_material: dict[str, Any],
    old_revision: str,
    new_revision: str,
    old_history: list[dict[str, Any]],
) -> dict[str, Any]:
    if req.params is not None and req.script is not None:
        raise EditError(422, "不能同时提交 params 与 script，请分两次编辑")
    if req.params is None and req.script is None and req.material is None:
        raise EditError(422, NO_CHANGES_DETAIL)

    script_edited = req.script is not None
    new_material = old_material
    params_patch: dict[str, Any] | None = None

    if req.script is not None:
        if not isinstance(req.script, str) or not req.script.strip():
            raise EditError(422, "脚本不能为空")
        normalized = req.script.replace("\r\n", "\n").replace("\r", "\n").rstrip() + "\n"
        try:
            check_script(normalized, max_chars=settings.cad_max_script_chars)
        except ScriptRejected as exc:
            raise EditError(422, _truncate(f"脚本校验未通过（ScriptRejected）：{exc}", 800)) from None
        new_script = normalized
        if req.material is not None:
            new_material = _resolve_material_override(req.material, prompt)
        literal_old_params: dict[str, Any] | None = None
        literal_new_params: dict[str, Any] | None = None
    else:
        if req.params is None:
            patch = {}
        elif isinstance(req.params, dict):
            patch = copy.deepcopy(req.params)
        else:
            raise EditError(422, "params 必须为 JSON 对象")
        if not patch and req.material is None:
            raise EditError(422, NO_CHANGES_DETAIL)
        if "shape" in patch:
            raise EditError(422, '不允许修改参数 "shape"（零件类型由脚本决定；如需更换零件类型请使用脚本编辑）')
        for key, value in patch.items():
            if not isinstance(key, str):
                raise EditError(422, "params 的键必须为字符串")
            if not _is_json_primitive(value):
                raise EditError(
                    422,
                    f"参数 {key} 的值必须为 JSON 基础类型（字符串/数字/布尔/null/列表/对象），且不能为 NaN/Infinity",
                )
        if req.material is not None:
            new_material = _resolve_material_override(req.material, prompt)
            patch["material"] = new_material["name"]
        elif "material" in patch:
            raw_material = patch.get("material")
            if not isinstance(raw_material, str):
                raise EditError(422, "参数 material 必须为字符串（材料名称/牌号）")
            new_material = _resolve_material_override(raw_material, prompt)
            patch["material"] = new_material["name"]
        try:
            new_script, literal_old_params, literal_new_params = patch_script_params(old_script, patch)
        except EditError:
            raise
        try:
            check_script(new_script, max_chars=settings.cad_max_script_chars)
        except ScriptRejected as exc:
            raise EditError(422, _truncate(f"脚本校验未通过（ScriptRejected）：{exc}", 800)) from None
        params_patch = patch

    settings.ensure_dirs()
    tag = _next_edit_tag(settings, task_id)
    material_spec = _resolved_material(new_material)
    overrides = {"revision": new_revision, "kind": "cad", "drawing": {}}
    result, out_dir = _execute_attempt(task_id, tag, new_script, material_spec, overrides, settings)

    new_params = result.params if isinstance(result.params, dict) else {}
    if params_patch is not None:
        params_changed: dict[str, Any] = {}
        for key in params_patch:
            old_value = (literal_old_params or {}).get(key)
            new_value = (literal_new_params or {}).get(key, params_patch[key])
            if old_value != new_value:
                params_changed[key] = [old_value, new_value]
    else:
        params_changed = _params_diff(old_params, new_params)

    changes: dict[str, Any] = {"params_changed": params_changed}
    if _material_changed(old_material, new_material):
        changes["material"] = [old_material.get("name"), new_material.get("name")]
    changes["script_edited"] = bool(script_edited)

    entry = {
        "revision": new_revision,
        "kind": "cad",
        "at": utc_now(),
        "changes": changes,
    }
    history = old_history + [entry]
    return _finish_edit(
        task_id=task_id, task=task, gen=gen, settings=settings, script=new_script, run=result,
        out_dir=out_dir, material=new_material, revision=new_revision, entry=entry, history=history,
        include_parts=True,
    )


def _apply_drawing_edit(
    *,
    task_id: str,
    task: dict[str, Any],
    gen: dict[str, Any],
    settings: Settings,
    req: EditRequest,
    prompt: str,
    old_script: str,
    old_material: dict[str, Any],
    new_revision: str,
    old_history: list[dict[str, Any]],
) -> dict[str, Any]:
    old_edit = gen.get("drawing_edit")
    qa = gen.get("drawing_qa")
    if (
        not isinstance(old_edit, dict) or not old_edit
        or not isinstance(qa, dict) or qa.get("publishable") is not True
        or (isinstance(gen.get("drawing_error"), str) and gen["drawing_error"].strip())
    ):
        raise EditError(422, "当前任务还没有可编辑的工程图（需先通过 QA 门禁并生成工程图）")
    normalized = _validate_drawing_request(req.drawing, old_edit)
    merged = _merge_drawing_overrides(old_edit, normalized)

    settings.ensure_dirs()
    tag = _next_edit_tag(settings, task_id)
    material_spec = _resolved_material(old_material)
    overrides = {"revision": new_revision, "kind": "drawing", "drawing": merged}
    result, out_dir = _execute_attempt(task_id, tag, old_script, material_spec, overrides, settings)

    new_edit = result.drawing_edit if isinstance(result.drawing_edit, dict) else {}
    changes = _drawing_changes(old_edit, new_edit)
    entry = {
        "revision": new_revision,
        "kind": "drawing",
        "at": utc_now(),
        "changes": changes,
    }
    history = old_history + [entry]
    return _finish_edit(
        task_id=task_id, task=task, gen=gen, settings=settings, script=old_script, run=result,
        out_dir=out_dir, material=old_material, revision=new_revision, entry=entry, history=history,
        include_parts=False,
    )
