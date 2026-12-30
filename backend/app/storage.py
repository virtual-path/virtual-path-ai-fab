"""SQLite persistence (stdlib sqlite3): tasks, generation attempts, settings."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

STAGES = ("generate", "process", "simulate")
_STAGE_COLUMNS = {"generate": "generate_json", "process": "process_json", "simulate": "simulate_json"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    prompt TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'created',
    generate_json TEXT,
    process_json TEXT,
    simulate_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    source TEXT,
    script TEXT,
    error TEXT,
    ok INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id, id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Saved LLM model profiles ("曾经的模型"): one row per endpoint + model, with its own key.
-- The effective configuration still lives in `settings` (llm_mode/base_url/model/api_key);
-- `settings.llm_active_model_id` points at the selected profile. Keys are never echoed by the API.
CREATE TABLE IF NOT EXISTS llm_models (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_llm_models_used ON llm_models(last_used_at);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_task_id() -> str:
    return "tsk_" + uuid.uuid4().hex[:10]


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def _db(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path) -> None:
    with _db(db_path) as conn:
        conn.executescript(_SCHEMA)


# --------------------------------------------------------------------------- tasks


def create_task(db_path: Path, prompt: str = "") -> dict[str, Any]:
    task_id = new_task_id()
    now = utc_now()
    with _db(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks (id, prompt, status, created_at, updated_at) VALUES (?, ?, 'created', ?, ?)",
            (task_id, prompt or "", now, now),
        )
    return get_task(db_path, task_id)  # type: ignore[return-value]


def _parse_stage(raw: Any) -> Any:
    """Decode a stored stage JSON column; malformed or empty values become None."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    task: dict[str, Any] = {
        "id": row["id"],
        "prompt": row["prompt"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    for stage, column in _STAGE_COLUMNS.items():
        task[stage] = _parse_stage(row[column])
    return task


def get_task(db_path: Path, task_id: str) -> dict[str, Any] | None:
    with _db(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(row) if row is not None else None


def list_tasks(db_path: Path, limit: int = 30) -> list[dict[str, Any]]:
    """List tasks as full parsed dicts, newest-updated first (updated_at DESC, id DESC)."""
    try:
        limit_value = int(limit)
    except (TypeError, ValueError):
        limit_value = 30
    limit_value = max(1, min(100, limit_value))
    with _db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit_value,),
        ).fetchall()
    return [_row_to_task(row) for row in rows]


def delete_task(db_path: Path, task_id: str) -> bool:
    """Delete a task and its attempts rows in one transaction. False when the task does not exist."""
    with _db(db_path) as conn:
        existing = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if existing is None:
            return False
        conn.execute("DELETE FROM attempts WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    return True


def save_task_stage(db_path: Path, task_id: str, stage: str, payload: dict[str, Any], status: str) -> None:
    if stage not in STAGES:
        raise ValueError(f"unknown stage: {stage}")
    column = _STAGE_COLUMNS[stage]
    now = utc_now()
    with _db(db_path) as conn:
        conn.execute(
            f"UPDATE tasks SET {column} = ?, status = ?, updated_at = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), status, now, task_id),
        )


def clear_task_stages(db_path: Path, task_id: str, stages: tuple[str, ...]) -> None:
    """Reset stale downstream stage payloads (e.g. when a task is regenerated)."""
    columns = [_STAGE_COLUMNS[stage] for stage in stages if stage in _STAGE_COLUMNS]
    if not columns:
        return
    assignments = ", ".join(f"{column} = NULL" for column in columns)
    with _db(db_path) as conn:
        conn.execute(
            f"UPDATE tasks SET {assignments}, updated_at = ? WHERE id = ?",
            (utc_now(), task_id),
        )


def update_task_prompt(db_path: Path, task_id: str, prompt: str) -> None:
    with _db(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET prompt = ?, updated_at = ? WHERE id = ?",
            (prompt, utc_now(), task_id),
        )


# ------------------------------------------------------------------------ attempts


def add_attempt(
    db_path: Path,
    task_id: str,
    *,
    kind: str,
    attempt_no: int,
    source: str | None,
    script: str | None,
    error: str | None,
    ok: bool,
    duration_ms: int | None,
) -> None:
    with _db(db_path) as conn:
        conn.execute(
            "INSERT INTO attempts (task_id, kind, attempt_no, source, script, error, ok, duration_ms, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, kind, attempt_no, source, script, error, 1 if ok else 0, duration_ms, utc_now()),
        )


def list_attempts(db_path: Path, task_id: str) -> list[dict[str, Any]]:
    with _db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM attempts WHERE task_id = ? ORDER BY id ASC", (task_id,)
        ).fetchall()
    return [
        {
            "id": row["id"],
            "task_id": row["task_id"],
            "kind": row["kind"],
            "attempt_no": row["attempt_no"],
            "source": row["source"],
            "script": row["script"],
            "error": row["error"],
            "ok": bool(row["ok"]),
            "duration_ms": row["duration_ms"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


# ------------------------------------------------------------------------ settings


def get_all_settings(db_path: Path) -> dict[str, str]:
    with _db(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def set_settings(db_path: Path, values: dict[str, str | None]) -> None:
    """Upsert non-None values; a None value deletes the stored key."""
    now = utc_now()
    with _db(db_path) as conn:
        for key, value in values.items():
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (key, value, now),
                )


# ------------------------------------------------------------------------ saved LLM models

_LLM_MODEL_COLUMNS = ("id", "name", "base_url", "model", "api_key", "created_at", "updated_at", "last_used_at")


def new_llm_model_id() -> str:
    return "llm_" + uuid.uuid4().hex[:10]


def llm_now() -> str:
    """Microsecond UTC timestamp for saved-model recency ordering.

    Saved models can be created/switched within the same second (e.g. a quick save ->
    switch -> save in tests or fast clicks); second-precision timestamps would tie and make
    the "most recently used first" order depend on random ids.
    """
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _llm_model_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in _LLM_MODEL_COLUMNS}


def list_llm_models(db_path: Path) -> list[dict[str, Any]]:
    """All saved LLM profiles, most recently used first."""
    with _db(db_path) as conn:
        rows = conn.execute(
            "SELECT id, name, base_url, model, api_key, created_at, updated_at, last_used_at"
            " FROM llm_models"
            " ORDER BY COALESCE(last_used_at, updated_at) DESC, updated_at DESC, created_at DESC, rowid DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def get_llm_model(db_path: Path, model_id: str) -> dict[str, Any] | None:
    with _db(db_path) as conn:
        row = conn.execute(
            "SELECT id, name, base_url, model, api_key, created_at, updated_at, last_used_at"
            " FROM llm_models WHERE id = ?",
            (model_id,),
        ).fetchone()
    return _llm_model_row(row)


def create_llm_model(
    db_path: Path,
    *,
    name: str,
    base_url: str,
    model: str,
    api_key: str = "",
    last_used_at: str | None = None,
) -> dict[str, Any]:
    model_id = new_llm_model_id()
    now = llm_now()
    with _db(db_path) as conn:
        conn.execute(
            "INSERT INTO llm_models (id, name, base_url, model, api_key, created_at, updated_at, last_used_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (model_id, name, base_url, model, api_key or "", now, now, last_used_at),
        )
    created = get_llm_model(db_path, model_id)
    assert created is not None
    return created


def update_llm_model(db_path: Path, model_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    """Update allowed columns of a saved model; returns the updated row (None if missing)."""
    allowed = ("name", "base_url", "model", "api_key", "last_used_at")
    updates = {key: fields[key] for key in allowed if key in fields}
    now = llm_now()
    with _db(db_path) as conn:
        existing = conn.execute("SELECT id FROM llm_models WHERE id = ?", (model_id,)).fetchone()
        if existing is None:
            return None
        assignments = ["updated_at = ?"] + [f"{key} = ?" for key in updates]
        params: list[Any] = [now] + list(updates.values()) + [model_id]
        conn.execute(f"UPDATE llm_models SET {', '.join(assignments)} WHERE id = ?", params)
    return get_llm_model(db_path, model_id)


def delete_llm_model(db_path: Path, model_id: str) -> bool:
    with _db(db_path) as conn:
        cur = conn.execute("DELETE FROM llm_models WHERE id = ?", (model_id,))
    return cur.rowcount > 0
