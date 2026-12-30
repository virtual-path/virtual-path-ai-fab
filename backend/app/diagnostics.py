"""AI generation diagnostics: trace recorder, collector, Markdown report and ZIP bundle.

The trace is a JSONL file at ``<data_dir>/diagnostics/<task_id>/trace.jsonl`` written
by :class:`GenerationTrace` (one JSON object per line, flushed immediately so a crash
or worker timeout still leaves partial logs).  :func:`build_diagnostics` merges the
trace with SQLite attempts and stored stage payloads into a self-contained
``aifab.ai_log.v1`` document used to debug generation bugs.

Security: the API key is never included.  Runtime snapshots carry only
``has_api_key`` + a masked hint, endpoints have sensitive query parameters redacted,
and every exported string is defensively scrubbed of any known secret.
"""
from __future__ import annotations

import io
import json
import math
import platform
import re
import shutil
import threading
import time
import zipfile
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app import __version__ as APP_VERSION
from app.config import Settings
from app.llm.client import completion_url, llm_settings_view, load_llm_config, mask_api_key
from app.storage import get_task, list_attempts, list_tasks

SCHEMA = "aifab.ai_log.v1"
INDEX_SCHEMA = "aifab.ai_log.index.v1"
APP_NAME = "virtual-path-ai-fab"
TRACE_FILENAME = "trace.jsonl"

_ATTEMPT_EVENT_TYPES = frozenset({
    "llm_request", "llm_response", "llm_error", "extract", "validate",
    "cad_run", "retry_feedback", "fallback",
})


# --------------------------------------------------------------------------- paths


def diagnostics_root(settings: Settings) -> Path:
    return settings.data_dir / "diagnostics"


def task_diagnostics_dir(settings: Settings, task_id: str) -> Path:
    return diagnostics_root(settings) / task_id


def trace_path(settings: Settings, task_id: str) -> Path:
    return task_diagnostics_dir(settings, task_id) / TRACE_FILENAME


def delete_task_diagnostics(settings: Settings, task_id: str) -> None:
    """Remove the diagnostics directory of a task (ignore errors, never raises)."""
    try:
        shutil.rmtree(task_diagnostics_dir(settings, task_id), ignore_errors=True)
    except Exception:
        pass


# --------------------------------------------------------------------------- redaction / sanitising


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except Exception:
        try:
            return repr(value)
        except Exception:
            return f"<{type(value).__name__}>"


def _json_safe(value: Any, _depth: int = 0, _seen: set[int] | None = None) -> Any:
    """Convert any Python value into something ``json.dumps`` always accepts."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:
            return ""
    if isinstance(value, Path):
        return str(value)
    if _depth >= 8:
        return _safe_str(value)
    if _seen is None:
        _seen = set()
    if isinstance(value, dict):
        if id(value) in _seen:
            return "{...}"
        _seen.add(id(value))
        try:
            result: dict[str, Any] = {}
            for key, item in value.items():
                try:
                    safe_key = key if isinstance(key, str) else _safe_str(key)
                except Exception:
                    safe_key = "<key>"
                result[safe_key] = _json_safe(item, _depth + 1, _seen)
            return result
        except Exception:
            return _safe_str(value)
        finally:
            _seen.discard(id(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        if id(value) in _seen:
            return "[...]"
        _seen.add(id(value))
        try:
            return [_json_safe(item, _depth + 1, _seen) for item in value]
        except Exception:
            return _safe_str(value)
        finally:
            _seen.discard(id(value))
    return _safe_str(value)


def secret_candidates(settings: Settings) -> list[str]:
    """All known API-key values for this installation (never exported themselves)."""
    raw: set[str] = set()
    env_key = getattr(settings, "llm_api_key", "") or ""
    if isinstance(env_key, str):
        raw.add(env_key)
    try:
        cfg = load_llm_config(settings, settings.db_path)
        raw.add(cfg.api_key or "")
    except Exception:
        pass
    candidates = {item.strip() for item in raw if isinstance(item, str) and len(item.strip()) >= 3}
    # Longest first so a shorter overlapping fragment cannot leave part of the key behind.
    return sorted(candidates, key=len, reverse=True)


def redact_text(text: str, secrets: Iterable[str]) -> str:
    if not text:
        return text
    result = text
    for secret in secrets:
        if secret and secret in result:
            result = result.replace(secret, "***")
    return result


def redact_obj(value: Any, secrets: Iterable[str]) -> Any:
    secrets = list(secrets)
    if not secrets:
        return value
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [redact_obj(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item, secrets) for item in value]
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            new_key = redact_text(key, secrets) if isinstance(key, str) else key
            result[new_key] = redact_obj(item, secrets)
        return result
    return value


def _redact_bytes(data: bytes, secrets: Iterable[str]) -> bytes:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return redact_text(text, list(secrets)).encode("utf-8")


_SENSITIVE_PARAM_EXACT = frozenset({"sig", "signature", "key", "token", "secret", "password", "passwd", "auth", "authorization", "apikey", "api_key", "access_token"})
_SENSITIVE_PARAM_PARTS = ("api_key", "apikey", "token", "secret", "password", "passwd", "authorization", "signature", "credential")


def _is_sensitive_param(name: str) -> bool:
    lowered = (name or "").strip().lower()
    if lowered in _SENSITIVE_PARAM_EXACT:
        return True
    if lowered in ("key", "sig"):
        return True
    return any(part in lowered for part in _SENSITIVE_PARAM_PARTS)


def sanitize_endpoint(url: str) -> str:
    """Redact credentials in userinfo / sensitive query parameters of an endpoint URL."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return re.sub(r"(?i)((?:key|api_key|token|secret|password|sig)=)[^&#]*", r"\1***", url)
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, _, host = netloc.rpartition("@")
        if ":" in userinfo:
            user = userinfo.split(":", 1)[0]
            netloc = f"{user}:***@{host}"
    query = parts.query
    if query:
        kept: list[tuple[str, str]] = []
        for key, value in parse_qsl(query, keep_blank_values=True):
            kept.append((key, "***" if _is_sensitive_param(key) else value))
        query = urlencode(kept)
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def completion_endpoint(base_url: str) -> str:
    """Computed chat-completions URL with secrets stripped/redacted (never raises)."""
    if not base_url:
        return ""
    try:
        return sanitize_endpoint(completion_url(base_url))
    except Exception:
        return sanitize_endpoint(base_url)


# --------------------------------------------------------------------------- trace recorder


class GenerationTrace:
    """Thread-safe, never-raising JSONL trace recorder for one generation run."""

    def __init__(
        self,
        path: Path,
        task_id: str,
        prompt: str,
        material_requested: str | None = None,
    ) -> None:
        self.path = Path(path)
        self.task_id = task_id
        self.prompt = prompt
        self.material_requested = material_requested
        self._started = time.monotonic()
        self._seq = 0
        self._lock = threading.Lock()
        self._secrets: list[str] = []
        self._fh: Any = None
        self._closed = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # "w" truncates a trace from an earlier generation of the same task.
            self._fh = open(self.path, "w", encoding="utf-8", newline="\n")
        except Exception:
            self._fh = None

    def add_secret(self, value: str | None) -> None:
        """Register a secret value that must never be written to the trace."""
        try:
            secret = (value or "").strip() if isinstance(value, str) else ""
            if len(secret) < 3:
                return
            with self._lock:
                if secret not in self._secrets:
                    self._secrets.append(secret)
                    self._secrets.sort(key=len, reverse=True)
        except Exception:
            pass

    def record(self, event_type: str, **fields: Any) -> None:
        """Append one event line; diagnostics must never break generation."""
        try:
            with self._lock:
                if self._closed:
                    return
                self._seq += 1
                event: dict[str, Any] = {
                    "seq": self._seq,
                    "t_ms": int((time.monotonic() - self._started) * 1000),
                    "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    "type": _safe_str(event_type),
                }
                secrets = list(self._secrets)
                for key, value in fields.items():
                    name = _safe_str(key)
                    if name in ("seq", "t_ms", "ts", "type"):
                        continue
                    safe = _json_safe(value)
                    if secrets:
                        safe = redact_obj(safe, secrets)
                    event[name] = safe
                line = json.dumps(event, ensure_ascii=False)
                if self._fh is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._fh = open(self.path, "a", encoding="utf-8", newline="\n")
                self._fh.write(line + "\n")
                self._fh.flush()
        except Exception:
            # A closed/broken diagnostics file must never affect generation.
            pass

    def close(self) -> None:
        try:
            with self._lock:
                self._closed = True
                if self._fh is not None:
                    try:
                        self._fh.flush()
                    except Exception:
                        pass
                    try:
                        self._fh.close()
                    except Exception:
                        pass
                    self._fh = None
        except Exception:
            pass


# --------------------------------------------------------------------------- runtime snapshot


def _effective_llm_config(settings: Settings) -> Any:
    try:
        return load_llm_config(settings, settings.db_path)
    except Exception:
        return SimpleNamespace(
            mode=getattr(settings, "llm_mode", "auto") or "auto",
            base_url=getattr(settings, "llm_base_url", "") or "",
            model=getattr(settings, "llm_model", "") or "",
            api_key=getattr(settings, "llm_api_key", "") or "",
            source="env",
        )


def _llm_snapshot_from_settings(settings: Settings) -> dict[str, Any]:
    cfg = _effective_llm_config(settings)
    view: dict[str, Any] | None = None
    try:
        view = llm_settings_view(settings, settings.db_path)
    except Exception:
        view = {
            "mode": cfg.mode,
            "base_url": cfg.base_url,
            "model": cfg.model,
            "has_api_key": bool(cfg.api_key),
            "api_key_hint": mask_api_key(cfg.api_key),
            "source": cfg.source,
        }
    base_url = view.get("base_url") or ""
    return {
        "mode": view.get("mode") or cfg.mode,
        "base_url": base_url,
        "endpoint": completion_endpoint(base_url),
        "model": view.get("model") if view.get("model") is not None else cfg.model,
        "has_api_key": bool(view.get("has_api_key")),
        "api_key_hint": view.get("api_key_hint"),
        "source": view.get("source"),
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "llm_timeout_s": settings.llm_timeout_s,
        "llm_max_retries": settings.llm_max_retries,
        "cad_timeout_s": settings.cad_timeout_s,
        "cad_max_script_chars": settings.cad_max_script_chars,
    }


def runtime_snapshot(settings: Settings) -> dict[str, Any]:
    """Runtime configuration snapshot without any secret (stored in trace `run_start`)."""
    llm = _llm_snapshot_from_settings(settings)
    return {
        "llm_mode": llm["mode"],
        "base_url": llm["base_url"],
        "endpoint": llm["endpoint"],
        "model": llm["model"],
        "has_api_key": llm["has_api_key"],
        "api_key_hint": llm["api_key_hint"],
        "source": llm["source"],
        "temperature": llm["temperature"],
        "max_tokens": llm["max_tokens"],
        "llm_timeout_s": llm["llm_timeout_s"],
        "llm_max_retries": llm["llm_max_retries"],
        "cad_timeout_s": llm["cad_timeout_s"],
        "cad_max_script_chars": llm["cad_max_script_chars"],
        "app_version": APP_VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
    }


def _package_version(name: str) -> str | None:
    try:
        return importlib_metadata.version(name)
    except Exception:
        return None


def app_info() -> dict[str, Any]:
    return {
        "name": APP_NAME,
        "version": APP_VERSION or "0.1.0",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "build123d": _package_version("build123d"),
        "reportlab": _package_version("reportlab"),
        "ezdxf": _package_version("ezdxf"),
    }


# --------------------------------------------------------------------------- collector helpers


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _read_trace(path: Path) -> tuple[bool, list[dict[str, Any]]]:
    if not path.is_file():
        return False, []
    events: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    events.append(item)
    except OSError:
        return False, []
    return True, events


def _read_json_file(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _list_final_artifacts(final_dir: Path) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    try:
        if not final_dir.is_dir():
            return artifacts
        for entry in sorted(final_dir.iterdir(), key=lambda item: item.name):
            try:
                if not entry.is_file():
                    continue
                artifacts.append({"name": entry.name, "size": entry.stat().st_size})
            except OSError:
                continue
    except OSError:
        pass
    return artifacts


def _simulate_summary(sim: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(sim, dict):
        return None
    kpi = sim.get("kpi") if isinstance(sim.get("kpi"), dict) else None
    meta = sim.get("meta") if isinstance(sim.get("meta"), dict) else None
    trace = sim.get("trace")
    steps = sim.get("steps")
    return {
        "kpi": kpi,
        "meta": meta,
        "trace_len": len(trace) if isinstance(trace, list) else 0,
        "step_count": len(steps) if isinstance(steps, list) else 0,
    }


def _new_attempt_entry(attempt_no: int, source: str) -> dict[str, Any]:
    return {
        "attempt_no": attempt_no,
        "source": source,
        "ok": None,
        "error": None,
        "duration_ms": None,
        "script": None,
        "script_chars": 0,
        "raw_reply": None,
        "raw_reply_chars": 0,
        "messages": None,
        "validation_error": None,
        "stdout": "",
        "stderr": "",
        "worker_exit_code": None,
        "params": None,
        "metrics": None,
        "processed": False,
        # Extra trace-derived diagnostics (None / absent for legacy DB-only attempts).
        "model": None,
        "llm_duration_ms": None,
        "first_token_ms": None,
        "delta_count": None,
        "llm_error": None,
        "worker_error": None,
        "extract_ok": None,
        "extract_error": None,
        "retry_feedback": None,
        "worker_duration_ms": None,
        "tag": None,
        "drawing_error": None,
        "case_id": None,
        "case_title": None,
        "_from_trace": False,
    }


def _apply_trace_event(entry: dict[str, Any], etype: str, ev: dict[str, Any]) -> None:
    from_trace = bool(entry.get("_from_trace"))
    if etype == "llm_request":
        messages = ev.get("messages")
        if isinstance(messages, list):
            entry["messages"] = messages
        entry["message_chars"] = ev.get("message_chars")
        if ev.get("model") is not None:
            entry["model"] = ev.get("model")
        entry["endpoint"] = ev.get("endpoint")
        entry["stream"] = ev.get("stream")
    elif etype == "llm_response":
        content = ev.get("content")
        entry["raw_reply"] = content if isinstance(content, str) else None
        chars = ev.get("content_chars")
        entry["raw_reply_chars"] = chars if isinstance(chars, int) else len(entry["raw_reply"] or "")
        if ev.get("model_returned"):
            entry["model"] = ev.get("model_returned")
        entry["llm_duration_ms"] = ev.get("duration_ms")
        entry["first_token_ms"] = ev.get("first_token_ms")
        entry["delta_count"] = ev.get("delta_count")
    elif etype == "llm_error":
        entry["llm_error"] = ev.get("error")
        entry["llm_duration_ms"] = ev.get("duration_ms")
        entry["partial_content_chars"] = ev.get("partial_content_chars")
        if entry.get("first_token_ms") is None:
            entry["first_token_ms"] = ev.get("first_token_ms")
        if ev.get("partial_content") is not None:
            entry["partial_content"] = ev.get("partial_content")
        if from_trace:
            entry["ok"] = False
            if not entry.get("error"):
                message = str(ev.get("error") or "").strip()
                entry["error"] = f"LLM call failed: {message}" if message else "LLM call failed"
    elif etype == "extract":
        entry["extract_ok"] = ev.get("ok")
        entry["extract_error"] = ev.get("error")
        if not entry.get("script") and isinstance(ev.get("script"), str):
            entry["script"] = ev.get("script")
        if isinstance(ev.get("script_chars"), int):
            entry["script_chars"] = ev.get("script_chars")
        if from_trace and ev.get("ok") is False and not entry.get("error"):
            entry["error"] = ev.get("error") or "code extraction failed"
    elif etype == "validate":
        if ev.get("ok"):
            entry["validation_error"] = None
        else:
            entry["validation_error"] = ev.get("error") or "validation failed"
        if from_trace:
            if ev.get("ok"):
                entry["ok"] = True if entry.get("ok") is None else entry.get("ok")
            else:
                entry["ok"] = False
                if not entry.get("error"):
                    message = str(ev.get("error") or "validation failed")
                    entry["error"] = message if message.startswith("ScriptRejected") else f"ScriptRejected: {message}"
    elif etype == "cad_run":
        entry["processed"] = True
        entry["tag"] = ev.get("tag")
        entry["worker_exit_code"] = ev.get("worker_exit_code")
        entry["stdout"] = ev.get("stdout") if isinstance(ev.get("stdout"), str) else (entry.get("stdout") or "")
        entry["stderr"] = ev.get("stderr") if isinstance(ev.get("stderr"), str) else (entry.get("stderr") or "")
        entry["worker_duration_ms"] = ev.get("duration_ms")
        if ev.get("params") is not None:
            entry["params"] = ev.get("params")
        if ev.get("metrics") is not None:
            entry["metrics"] = ev.get("metrics")
        if ev.get("error"):
            entry["worker_error"] = ev.get("error")
        if ev.get("drawing_error"):
            entry["drawing_error"] = ev.get("drawing_error")
        if from_trace:
            entry["ok"] = bool(ev.get("ok"))
            if not entry["ok"] and not entry.get("error"):
                entry["error"] = ev.get("error") or "CAD run failed"
    elif etype == "retry_feedback":
        entry["retry_feedback"] = ev.get("message")
        entry["retry_history_len"] = ev.get("history_len")
    elif etype == "fallback":
        entry["processed"] = True
        entry["ok"] = bool(ev.get("ok"))
        if entry.get("duration_ms") is None and ev.get("duration_ms") is not None:
            entry["duration_ms"] = ev.get("duration_ms")
        entry["worker_duration_ms"] = ev.get("duration_ms")
        if ev.get("case_id") is not None:
            entry["case_id"] = ev.get("case_id")
        if ev.get("case_title") is not None:
            entry["case_title"] = ev.get("case_title")
        if isinstance(ev.get("script"), str) and ev.get("script"):
            entry["script"] = ev.get("script")
        if ev.get("error"):
            entry["error"] = ev.get("error")
            entry["worker_error"] = entry.get("worker_error") or ev.get("error")
        if ev.get("params") is not None:
            entry["params"] = ev.get("params")
        if ev.get("metrics") is not None:
            entry["metrics"] = ev.get("metrics")
        if ev.get("worker_exit_code") is not None:
            entry["worker_exit_code"] = ev.get("worker_exit_code")
        if isinstance(ev.get("stdout"), str):
            entry["stdout"] = ev.get("stdout")
        if isinstance(ev.get("stderr"), str):
            entry["stderr"] = ev.get("stderr")


def _merge_attempts(
    db_attempts: list[dict[str, Any]],
    events: list[dict[str, Any]],
    run_start_ts: Any,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    index: dict[tuple[int, str], dict[str, Any]] = {}
    cutoff = _parse_ts(run_start_ts)
    cutoff_floor = cutoff.replace(microsecond=0) if cutoff is not None else None

    for row in db_attempts:
        if cutoff_floor is not None:
            created = _parse_ts(row.get("created_at"))
            if created is not None and created < cutoff_floor:
                # Stale row from an earlier generation of the same task (the trace file
                # only holds the latest generation).
                continue
        raw_no = row.get("attempt_no")
        try:
            attempt_no = int(raw_no) if raw_no is not None else 0
        except (TypeError, ValueError):
            attempt_no = 0
        source = row.get("source") if isinstance(row.get("source"), str) and row.get("source") else "llm"
        entry = _new_attempt_entry(attempt_no, source)
        entry.update({
            "ok": bool(row.get("ok")),
            "error": row.get("error"),
            "duration_ms": row.get("duration_ms"),
            "script": row.get("script"),
            "attempt_id": row.get("id"),
            "created_at": row.get("created_at"),
        })
        if isinstance(entry["script"], str):
            entry["script_chars"] = len(entry["script"])
        key = (attempt_no, source)
        previous = index.get(key)
        if previous is not None and previous in entries:
            # A later row with the same key supersedes an earlier generation's row.
            entries[entries.index(previous)] = entry
        else:
            entries.append(entry)
        index[key] = entry

    for ev in events:
        etype = ev.get("type")
        if etype not in _ATTEMPT_EVENT_TYPES:
            continue
        raw_no = ev.get("attempt_no")
        try:
            attempt_no = int(raw_no)
        except (TypeError, ValueError):
            continue
        if etype == "fallback":
            source = "fallback"
        elif isinstance(ev.get("source"), str) and ev.get("source"):
            source = ev.get("source")
        elif etype == "cad_run" and ev.get("tag") == "fb":
            source = "fallback"
        else:
            source = "llm"
        entry = index.get((attempt_no, source))
        if entry is None:
            same = [item for item in entries if item["attempt_no"] == attempt_no]
            if len(same) == 1 and same[0]["source"] == source:
                entry = same[0]
            else:
                entry = _new_attempt_entry(attempt_no, source)
                entry["_from_trace"] = True
                entries.append(entry)
                index[(attempt_no, source)] = entry
        _apply_trace_event(entry, etype, ev)

    for entry in entries:
        script = entry.get("script")
        entry["script_chars"] = len(script) if isinstance(script, str) else 0
        reply = entry.get("raw_reply")
        if not entry.get("raw_reply_chars") and isinstance(reply, str):
            entry["raw_reply_chars"] = len(reply)
        if not entry.get("error"):
            if entry.get("llm_error"):
                entry["error"] = f"LLM call failed: {entry['llm_error']}"
            elif entry.get("validation_error"):
                message = str(entry["validation_error"])
                entry["error"] = message if message.startswith("ScriptRejected") else f"ScriptRejected: {message}"
            elif entry.get("worker_error"):
                entry["error"] = entry["worker_error"]
            elif entry.get("extract_error"):
                entry["error"] = entry["extract_error"]
        if entry.get("ok") is None:
            entry["ok"] = False
        if entry.get("stdout") is None:
            entry["stdout"] = ""
        if entry.get("stderr") is None:
            entry["stderr"] = ""
        entry.pop("_from_trace", None)

    entries.sort(key=lambda item: (item.get("attempt_no") or 0, 0 if item.get("source") != "fallback" else 1))
    return entries


# --------------------------------------------------------------------------- diagnosis heuristics


_LLM_HINTS: dict[str, str] = {
    "llm_not_configured": "LLM 未配置（base_url/model 缺失）：在设置中填写 LLM 配置，或继续使用 cache 回退模式",
    "llm_auth_failed": "LLM 鉴权失败（HTTP 401/403）：检查 API Key 是否有效、是否有该模型的访问权限",
    "llm_not_found": "LLM 接口返回 404：检查 base_url 是否缺少 /v1 前缀，以及模型名称是否正确",
    "llm_rate_limited": "LLM 限流或额度不足（HTTP 429/quota）：稍后重试或检查服务商账户额度",
    "llm_timeout": "LLM 请求超时：检查网络/代理连通性，或适当增大 LLM_TIMEOUT_S",
    "llm_response_shape": "LLM 响应格式异常或内容为空：检查模型是否兼容 OpenAI chat/completions，推理模型是否耗尽 max_tokens",
    "llm_network_error": "LLM 网络连接失败：检查 base_url、DNS/代理与网络连通性",
    "llm_provider_error": "LLM 服务端错误（HTTP 5xx）：服务商暂时不可用，稍后重试",
    "llm_bad_request": "LLM 请求被拒绝（HTTP 400/422）：检查模型名、max_tokens/temperature 参数兼容性",
    "llm_http_error": "LLM 请求返回 HTTP 错误：查看 llm_error 完整信息",
}

_SCRIPT_HINTS: dict[str, str] = {
    "fallback_failed": "内置回退脚本也执行失败：查看 worker 错误、stdout/stderr 与 CAD 运行环境",
    "script_too_long": "生成脚本超过长度限制（CAD_MAX_SCRIPT_CHARS）：让模型精简脚本或提高上限",
    "static_reject": "脚本未通过静态安全检查（禁用 import/名称/属性或空脚本）：查看校验错误并调整提示词",
    "worker_timeout": "CAD worker 执行超时：脚本可能死循环或几何运算过重，检查脚本或增大 CAD_TIMEOUT_S",
    "worker_no_result": "CAD worker 未写出结果（可能崩溃或依赖导入失败）：查看 worker stderr",
    "worker_env_error": "CAD worker 环境异常（build123d 导入失败等）：检查后端 Python 环境依赖",
    "worker_no_output": "脚本未产出 STL/STEP（part 为空或导出失败）：检查 part = build_part() 与几何合法性",
    "centered_kwarg": "脚本使用了 CadQuery 的 centered= 参数：build123d 应改用 align=(Align.CENTER, ...)",
    "script_syntax_error": "生成脚本存在语法错误（SyntaxError）：对比原始回复与提取后的脚本",
    "script_name_error": "生成脚本引用了未定义名称（NameError）：查看完整 traceback",
    "script_attribute_error": "生成脚本访问了不存在的属性（AttributeError）：可能是 build123d API 用法错误",
    "script_runtime_error": "生成脚本运行时异常：查看尝试详情中的 traceback 与脚本内容",
    "drawing_qa_failed": "工程图 QA 未通过：查看 drawing_qa 的 checks/warnings 与 drawing_error",
    "drawing_failed": "工程图导出存在错误：查看 drawing_error 与 worker stderr",
}


def _has_any(text: str, needles: Iterable[str]) -> bool:
    lowered = text.lower()
    return any(needle in lowered for needle in needles)


def _llm_error_causes(text: str) -> list[tuple[str, str]]:
    if not text:
        return []
    causes: list[tuple[str, str]] = []

    def add(label: str) -> None:
        if label not in [item[0] for item in causes]:
            causes.append((label, _LLM_HINTS[label]))

    lowered = text.lower()
    if "not configured" in lowered or "base_url/model missing" in lowered:
        add("llm_not_configured")
    if _has_any(lowered, ("llm http 401", "llm http 403", "unauthorized", "invalid api key", "invalid_api_key", "permission")):
        add("llm_auth_failed")
    if "llm http 404" in lowered or "model not found" in lowered or "does not exist" in lowered:
        add("llm_not_found")
    if _has_any(lowered, ("llm http 429", "rate limit", "rate_limit", "quota", "insufficient balance", "余额不足", "too many requests")):
        add("llm_rate_limited")
    if _has_any(lowered, ("timed out", "timeout")):
        add("llm_timeout")
    if _has_any(lowered, ("unexpected response shape", "empty content", "non-json response", "empty error response", "jsondecodeerror")):
        add("llm_response_shape")
    if "llm network error" in lowered:
        add("llm_network_error")
    if re.search(r"llm http 5\d\d", lowered):
        add("llm_provider_error")
    if _has_any(lowered, ("llm http 400", "llm http 422")):
        add("llm_bad_request")
    if not causes and "llm http " in lowered:
        add("llm_http_error")
    return causes


def _script_causes(
    *,
    validation_error: str = "",
    worker_error: str = "",
    db_error: str = "",
    source: str = "",
    script_text: str = "",
) -> list[tuple[str, str]]:
    causes: list[tuple[str, str]] = []

    def add(label: str) -> None:
        if label not in [item[0] for item in causes]:
            causes.append((label, _SCRIPT_HINTS[label]))

    val = validation_error or ""
    worker = worker_error or ""
    combined = "\n".join(part for part in (val, worker, db_error or "") if part)
    lowered = combined.lower()

    if source == "fallback" and ("fallback cad script failed" in lowered or (db_error and not worker and "fallback" in lowered)):
        add("fallback_failed")
    if "script is too long" in lowered:
        add("script_too_long")
    if "not allowed" in lowered or "script is empty" in lowered:
        add("static_reject")
    if "timed out" in lowered or "script exceeded" in lowered or "timeouterror" in lowered:
        add("worker_timeout")
    if "build123d import failed" in lowered:
        add("worker_env_error")
    if "worker produced no result" in lowered:
        add("worker_no_result")
    if "without producing stl/step" in lowered:
        add("worker_no_output")
    if "unexpected keyword argument 'centered'" in lowered or "unexpected keyword argument \"centered\"" in lowered or (
        "centered=" in (script_text or "") and "unexpected keyword argument" in lowered
    ):
        add("centered_kwarg")
    if "syntaxerror" in lowered:
        add("script_syntax_error")
    if "nameerror" in lowered:
        add("script_name_error")
    if "attributeerror" in lowered:
        add("script_attribute_error")
    runtime_markers = ("typeerror", "valueerror", "indexerror", "keyerror", "zerodivisionerror", "runtimeerror", "overflowerror", "assertionerror", "traceback")
    is_llm_error = lowered.startswith("llm call failed") or "llm http " in lowered or "llm is not configured" in lowered
    if not is_llm_error and (
        worker
        or db_error
        or (val and not ("not allowed" in lowered or "script is empty" in lowered or "script is too long" in lowered or "syntaxerror" in lowered))
    ):
        if any(marker in lowered for marker in runtime_markers) or (not causes and (worker or db_error)):
            add("script_runtime_error")
    return causes


def _diagnose_attempt(attempt: dict[str, Any]) -> list[tuple[str, str]]:
    causes: list[tuple[str, str]] = []
    source = str(attempt.get("source") or "")
    llm_error = str(attempt.get("llm_error") or "")
    db_error = str(attempt.get("error") or "")
    if not llm_error and db_error.startswith("LLM call failed"):
        llm_error = db_error
    if llm_error:
        causes.extend(_llm_error_causes(llm_error))
    validation_error = str(attempt.get("validation_error") or "")
    if not validation_error and db_error.startswith("ScriptRejected"):
        validation_error = db_error
    worker_error = str(attempt.get("worker_error") or "")
    script_text = str(attempt.get("script") or "") + "\n" + str(attempt.get("raw_reply") or "")
    if source == "fallback" and attempt.get("ok") is False:
        causes.insert(0, ("fallback_failed", _SCRIPT_HINTS["fallback_failed"]))
    script_causes = _script_causes(
        validation_error=validation_error,
        worker_error=worker_error,
        db_error=db_error if source != "fallback" or not attempt.get("ok") else "",
        source=source,
        script_text=script_text,
    )
    for label, hint in script_causes:
        if label not in [item[0] for item in causes]:
            causes.append((label, hint))
    return causes


def _qa_failed(qa: Any) -> bool:
    if not isinstance(qa, dict):
        return False
    status = str(qa.get("status") or "").strip().lower()
    if status in ("failed", "fail", "error", "blocked"):
        return True
    if qa.get("ok") is False or qa.get("passed") is False:
        return True
    if status in ("passed", "pass", "ok", "success", "warning", "warn", "skipped"):
        # An explicit passing status wins over a stale error list.
        return False
    errors = qa.get("errors")
    if isinstance(errors, list) and errors:
        return True
    checks = qa.get("checks")
    if isinstance(checks, list):
        for item in checks:
            if isinstance(item, dict):
                item_status = str(item.get("status") or item.get("result") or "").strip().lower()
                if item_status in ("fail", "failed", "error") or item.get("ok") is False or item.get("passed") is False:
                    return True
    return False


def _diagnose(doc: dict[str, Any]) -> dict[str, Any]:
    attempts = doc.get("attempts") if isinstance(doc.get("attempts"), list) else []
    events = doc.get("events") if isinstance(doc.get("events"), list) else []
    final = doc.get("final") if isinstance(doc.get("final"), dict) else None
    generation = doc.get("generation") if isinstance(doc.get("generation"), dict) else None
    llm = doc.get("llm") if isinstance(doc.get("llm"), dict) else {}
    mode = str(llm.get("mode") or "").lower()
    source = (final.get("source") if final else None) or (generation.get("source") if generation else None)

    global_causes: list[tuple[str, str]] = []

    def add_global(label: str, hint: str) -> None:
        if label not in [item[0] for item in global_causes]:
            global_causes.append((label, hint))

    per_attempt: dict[int, list[tuple[str, str]]] = {}
    for pos, attempt in enumerate(attempts):
        if not isinstance(attempt, dict):
            continue
        causes = _diagnose_attempt(attempt)
        per_attempt[pos] = causes
        for label, hint in causes:
            add_global(label, hint)

    run_errors: list[str] = []
    for ev in events:
        if isinstance(ev, dict) and ev.get("type") == "run_error":
            message = str(ev.get("error") or "")
            if message:
                run_errors.append(message)
    if run_errors:
        joined = "\n".join(run_errors)
        if "fallback cad script failed" in joined.lower():
            add_global("fallback_failed", _SCRIPT_HINTS["fallback_failed"])
        for label, hint in _script_causes(worker_error=joined, db_error=joined, source="fallback"):
            add_global(label, hint)
        for label, hint in _llm_error_causes(joined):
            add_global(label, hint)

    qa = (final.get("drawing_qa") if final else None) or (generation.get("drawing_qa") if generation else None)
    qa_failed = _qa_failed(qa)
    drawing_error = ""
    if final and isinstance(final.get("drawing_error"), str):
        drawing_error = final.get("drawing_error") or ""
    elif generation and isinstance(generation.get("drawing_error"), str):
        drawing_error = generation.get("drawing_error") or ""
    if qa_failed:
        add_global("drawing_qa_failed", _SCRIPT_HINTS["drawing_qa_failed"])
    if drawing_error:
        add_global("drawing_failed", _SCRIPT_HINTS["drawing_failed"])

    llm_indexes = [pos for pos, attempt in enumerate(attempts) if isinstance(attempt, dict) and attempt.get("source") != "fallback"]
    last_llm_pos = llm_indexes[-1] if llm_indexes else None
    last_llm = attempts[last_llm_pos] if last_llm_pos is not None else None

    def first_label(causes: list[tuple[str, str]]) -> str | None:
        return causes[0][0] if causes else None

    likely = "unknown"
    primary_hint = ""

    if run_errors and not final:
        primary_label = first_label(global_causes)
        if primary_label:
            likely = primary_label
    elif final is None:
        if global_causes:
            likely = global_causes[0][0]
    elif source == "llm":
        if qa_failed:
            likely = "drawing_qa_failed"
        elif drawing_error:
            likely = "drawing_failed"
        else:
            likely = "no_obvious_failure"
    elif source == "fallback":
        last_attempt_causes = per_attempt.get(last_llm_pos, []) if last_llm_pos is not None else []
        if last_llm is not None and last_llm.get("ok") is False and last_attempt_causes:
            likely = last_attempt_causes[0][0]
        elif not llm_indexes and mode != "cache" and (not llm.get("base_url") or not llm.get("model")):
            likely = "llm_not_configured"
            add_global("llm_not_configured", _LLM_HINTS["llm_not_configured"])
        elif global_causes:
            likely = global_causes[0][0]
        elif mode == "cache":
            likely = "no_obvious_failure"
        else:
            likely = "unknown"
    else:
        if global_causes:
            likely = global_causes[0][0]

    # Hints: primary cause first, then the other causes, then context.
    hints: list[str] = []
    hint_by_label: dict[str, str] = {}
    for label, hint in global_causes:
        hint_by_label.setdefault(label, hint)
    if qa_failed:
        hint_by_label.setdefault("drawing_qa_failed", _SCRIPT_HINTS["drawing_qa_failed"])
    if drawing_error:
        hint_by_label.setdefault("drawing_failed", _SCRIPT_HINTS["drawing_failed"])
    hint_by_label.setdefault("llm_not_configured", _LLM_HINTS["llm_not_configured"])

    def push(text: str) -> None:
        if text and text not in hints:
            hints.append(text)

    if likely in _LLM_HINTS:
        primary_hint = _LLM_HINTS[likely]
    elif likely in _SCRIPT_HINTS:
        primary_hint = _SCRIPT_HINTS[likely]
    if primary_hint:
        push(primary_hint)
    for label, _hint in global_causes:
        push(hint_by_label.get(label, ""))
    retries = None
    if isinstance(final, dict):
        retries = final.get("retries")
    if source == "llm" and likely == "no_obvious_failure":
        push("LLM 生成成功")
        if isinstance(retries, int) and retries > 0:
            push(f"经过 {retries} 次纠正重试后成功（早期失败见尝试详情）")
        elif global_causes:
            push("早期尝试曾失败，但最终 LLM 生成成功（详见尝试详情）")
    if source == "fallback" and final is not None:
        if run_errors:
            push("回退脚本也失败，生成中止")
        elif mode == "cache":
            push("LLM 模式为 cache：未调用 LLM，直接使用内置缓存脚本（非故障）")
        else:
            push("LLM 未产出可用脚本，已回退到内置缓存脚本并生成成功")
    if final is None and not run_errors:
        push("任务尚未完成 CAD 生成：查看 attempts / events 中记录的错误")
    if likely == "unknown" and not hints:
        push("未发现明显异常，请查看时间线与尝试详情")
    if not hints:
        push("无")
    return {"likely_cause": likely, "hints": hints[:10]}


# --------------------------------------------------------------------------- collector


def build_diagnostics(task_id: str, settings: Settings) -> dict[str, Any] | None:
    """Build the complete, redacted diagnostics document for one task (None if missing)."""
    try:
        task = get_task(settings.db_path, task_id)
    except Exception:
        return None
    if task is None:
        return None

    secrets = secret_candidates(settings)
    try:
        db_attempts = list_attempts(settings.db_path, task_id)
    except Exception:
        db_attempts = []

    trace_file = trace_path(settings, task_id)
    trace_available, events = _read_trace(trace_file)
    run_start = next((ev for ev in events if ev.get("type") == "run_start"), None)
    run_start_ts = run_start.get("ts") if isinstance(run_start, dict) else None

    attempts = _merge_attempts(db_attempts, events, run_start_ts)

    generation = task.get("generate") if isinstance(task.get("generate"), dict) else None
    process = task.get("process") if isinstance(task.get("process"), dict) else None
    simulate = task.get("simulate") if isinstance(task.get("simulate"), dict) else None

    # ---- LLM runtime snapshot: prefer what was recorded when the run started.
    fresh_llm = _llm_snapshot_from_settings(settings)
    if isinstance(run_start, dict):
        llm: dict[str, Any] = {"mode": run_start.get("llm_mode") or run_start.get("mode")}
        for key in (
            "base_url", "endpoint", "model", "has_api_key", "api_key_hint", "source",
            "temperature", "max_tokens", "llm_timeout_s", "llm_max_retries",
            "cad_timeout_s", "cad_max_script_chars",
        ):
            value = run_start.get(key)
            llm[key] = fresh_llm.get(key) if value is None else value
        if not llm.get("endpoint"):
            llm["endpoint"] = completion_endpoint(llm.get("base_url") or "")
        llm["has_api_key"] = bool(llm.get("has_api_key"))
    else:
        llm = fresh_llm

    # ---- task summary
    material_requested: Any = None
    if isinstance(run_start, dict) and run_start.get("material_requested") is not None:
        material_requested = run_start.get("material_requested")
    elif isinstance(generation, dict):
        params = generation.get("params") if isinstance(generation.get("params"), dict) else {}
        material = generation.get("material") if isinstance(generation.get("material"), dict) else {}
        material_requested = params.get("material") or material.get("name")
    task_info = {
        "id": task.get("id") or task_id,
        "prompt": task.get("prompt") or "",
        "status": task.get("status") or "created",
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "material_requested": material_requested,
        "has_generate": generation is not None,
        "has_process": process is not None,
        "has_simulate": simulate is not None,
    }

    # ---- final directory artifacts (QA / MBD / DFM JSON + compact file list)
    final_dir = settings.files_dir / task_id / "final"
    qa_file = final_dir / "drawing_qa.json"
    mbd_file = final_dir / "mbd.json"
    dfm_file = final_dir / "dfm.json"
    qa_json = _read_json_file(qa_file) if qa_file.is_file() else None
    mbd_json = _read_json_file(mbd_file) if mbd_file.is_file() else None
    dfm_json = _read_json_file(dfm_file) if dfm_file.is_file() else None
    artifacts = _list_final_artifacts(final_dir)

    final: dict[str, Any] | None = None
    if isinstance(generation, dict):
        script = generation.get("script")
        qa_value = generation.get("drawing_qa") if generation.get("drawing_qa") is not None else qa_json
        mbd_value = generation.get("mbd") if generation.get("mbd") is not None else mbd_json
        dfm_value = generation.get("dfm") if generation.get("dfm") is not None else dfm_json
        drawing_pdf_url = generation.get("drawing_pdf_url")
        if not drawing_pdf_url and (final_dir / "drawing.pdf").is_file():
            drawing_pdf_url = f"/files/{task_id}/final/drawing.pdf"
        drawing_qa_url = generation.get("drawing_qa_url")
        if not drawing_qa_url and qa_file.is_file():
            drawing_qa_url = f"/files/{task_id}/final/drawing_qa.json"
        mbd_url = generation.get("mbd_url")
        if not mbd_url and mbd_file.is_file():
            mbd_url = f"/files/{task_id}/final/mbd.json"
        final = {
            "source": generation.get("source"),
            "model": generation.get("model"),
            "retries": generation.get("retries"),
            "params": generation.get("params"),
            "metrics": generation.get("metrics"),
            "material": generation.get("material"),
            "assumptions": generation.get("assumptions"),
            "drawing_dxf_url": generation.get("drawing_dxf_url"),
            "drawing_svg_url": generation.get("drawing_svg_url"),
            "drawing_pdf_url": drawing_pdf_url,
            "drawing_error": generation.get("drawing_error"),
            "drawing_qa_url": drawing_qa_url,
            "mbd_url": mbd_url,
            "input_image_url": generation.get("input_image_url"),
            "input_image": generation.get("input_image"),
            "drawing_qa": qa_value,
            "mbd": mbd_value,
            "dfm": dfm_value,
            "script_chars": len(script) if isinstance(script, str) else 0,
        }

    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "exported_at": _utc_now(),
        "app": app_info(),
        "task": task_info,
        "llm": llm,
        "generation": generation,
        "process": process,
        "simulate_summary": _simulate_summary(simulate),
        "trace_available": trace_available,
        "events": events,
        "attempts": attempts,
        "final": final,
        "artifacts": artifacts,
        "diagnosis": {"likely_cause": "unknown", "hints": []},
    }
    # Defensive scrub of every known API-key value before anything leaves this module.
    doc = _json_safe(redact_obj(doc, secrets))
    doc["diagnosis"] = _json_safe(redact_obj(_diagnose(doc), secrets))
    return doc


# --------------------------------------------------------------------------- Markdown report


def _md_inline(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    text = _safe_str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").strip()
    return text if text else "—"


def _first_line(value: Any, limit: int = 300) -> str:
    lines = [line.strip() for line in _safe_str(value or "").replace("\r\n", "\n").split("\n") if line.strip()]
    text = lines[0] if lines else ""
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _code_block(content: Any, lang: str = "") -> str:
    text = "" if content is None else _safe_str(content)
    longest = 0
    for match in re.finditer(r"`+", text):
        longest = max(longest, len(match.group(0)))
    fence = "`" * max(3, longest + 1)
    body = text if text.endswith("\n") else text + "\n"
    return f"{fence}{lang}\n{body}{fence}\n"


def _event_summary(ev: dict[str, Any]) -> str:
    etype = _safe_str(ev.get("type") or "?")
    if etype == "run_start":
        image_note = ""
        start_image = ev.get("input_image")
        if isinstance(start_image, dict):
            image_note = (
                f" · input_image={_md_inline(start_image.get('name'))}"
                f"（{_md_inline(start_image.get('width'))}×{_md_inline(start_image.get('height'))}, "
                f"{_md_inline(start_image.get('bytes'))} bytes）"
            )
        return (
            f"**run_start** · prompt={len(_safe_str(ev.get('prompt') or ''))} chars"
            f" · material_requested={_md_inline(ev.get('material_requested'))}"
            f" · mode={_md_inline(ev.get('llm_mode'))} · model={_md_inline(ev.get('model'))}"
            f" · endpoint={_md_inline(ev.get('endpoint'))} · has_api_key={_md_inline(ev.get('has_api_key'))}"
            f" · api_key_hint={_md_inline(ev.get('api_key_hint'))}{image_note}"
        )
    if etype == "vision_check":
        return (
            f"**vision_check** · supported={_md_inline(ev.get('supported'))}"
            f" · model={_md_inline(ev.get('model'))} · mode={_md_inline(ev.get('mode'))}"
            f" · latency_ms={_md_inline(ev.get('latency_ms'))} · cached={_md_inline(ev.get('cached'))}"
            + (f" · reason={_first_line(ev.get('reason'), 300)}" if ev.get("reason") else "")
        )
    if etype == "stage":
        parts = [f"**stage** {_md_inline(ev.get('stage'))}/{_md_inline(ev.get('status'))}"]
        if ev.get("attempt") is not None:
            parts.append(f"attempt={ev.get('attempt')}")
        if ev.get("duration_ms") is not None:
            parts.append(f"duration_ms={ev.get('duration_ms')}")
        if ev.get("model") is not None:
            parts.append(f"model={_md_inline(ev.get('model'))}")
        if ev.get("triangles") is not None:
            parts.append(f"triangles={_md_inline(ev.get('triangles'))}")
        if ev.get("error") is not None:
            parts.append(f"error={_first_line(ev.get('error'), 400)}")
        return " · ".join(parts)
    if etype == "llm_request":
        messages = ev.get("messages") if isinstance(ev.get("messages"), list) else []
        thinking_note = " · thinking=disabled" if ev.get("thinking_disabled") else ""
        return (
            f"**llm_request** · attempt={_md_inline(ev.get('attempt_no'))} · model={_md_inline(ev.get('model'))}"
            f" · messages={len(messages)}（{_md_inline(ev.get('message_chars'))} chars）"
            f" · stream={_md_inline(ev.get('stream'))}{thinking_note}"
        )
    if etype == "llm_response":
        return (
            f"**llm_response** · attempt={_md_inline(ev.get('attempt_no'))}"
            f" · model={_md_inline(ev.get('model_returned'))} · duration_ms={_md_inline(ev.get('duration_ms'))}"
            f" · first_token_ms={_md_inline(ev.get('first_token_ms'))} · deltas={_md_inline(ev.get('delta_count'))}"
            f" · content_chars={_md_inline(ev.get('content_chars'))}"
        )
    if etype == "llm_error":
        return (
            f"**llm_error** · attempt={_md_inline(ev.get('attempt_no'))}"
            f" · duration_ms={_md_inline(ev.get('duration_ms'))} · {_first_line(ev.get('error'), 400)}"
        )
    if etype == "extract":
        state = "ok" if ev.get("ok") else f"失败: {_first_line(ev.get('error'))}"
        return f"**extract** · attempt={_md_inline(ev.get('attempt_no'))} · script_chars={_md_inline(ev.get('script_chars'))} · {state}"
    if etype == "validate":
        state = "通过" if ev.get("ok") else f"拒绝: {_first_line(ev.get('error'), 400)}"
        return f"**validate** · attempt={_md_inline(ev.get('attempt_no'))} · {state}"
    if etype == "cad_run":
        parts = [
            f"**cad_run** · attempt={_md_inline(ev.get('attempt_no'))} · tag={_md_inline(ev.get('tag'))}"
            f" · {'ok' if ev.get('ok') else '失败'} · duration_ms={_md_inline(ev.get('duration_ms'))}"
        ]
        if ev.get("worker_exit_code") is not None:
            parts.append(f"exit={ev.get('worker_exit_code')}")
        if ev.get("error"):
            parts.append(f"error={_first_line(ev.get('error'), 400)}")
        if ev.get("drawing_error"):
            parts.append(f"drawing_error={_first_line(ev.get('drawing_error'), 200)}")
        return " · ".join(parts)
    if etype == "retry_feedback":
        message = ev.get("message")
        if isinstance(message, str) and message:
            return (
                f"**retry_feedback** · attempt={_md_inline(ev.get('attempt_no'))} · {len(message)} chars"
                f" → next_attempt={_md_inline(ev.get('next_attempt'))}"
            )
        return (
            f"**retry_feedback** · attempt={_md_inline(ev.get('attempt_no'))} · 保持原对话历史"
            f"（history_len={_md_inline(ev.get('history_len'))}）→ next_attempt={_md_inline(ev.get('next_attempt'))}"
        )
    if etype == "token_budget":
        return (
            f"**token_budget** · next_attempt={_md_inline(ev.get('attempt_no'))}"
            f" · max_tokens {_md_inline(ev.get('from'))} → {_md_inline(ev.get('to'))}"
            f" · reason={_md_inline(ev.get('reason'))}（仅 reasoning_content/空内容，自动提高预算）"
        )
    if etype == "fallback":
        parts = [
            f"**fallback** · attempt={_md_inline(ev.get('attempt_no'))}"
            f" · {_md_inline(ev.get('case_id'))}（{_md_inline(ev.get('case_title'))}）"
            f" · {'ok' if ev.get('ok') else '失败'} · duration_ms={_md_inline(ev.get('duration_ms'))}"
        ]
        if ev.get("error"):
            parts.append(f"error={_first_line(ev.get('error'), 400)}")
        return " · ".join(parts)
    if etype == "run_done":
        done_image = ""
        if ev.get("input_image_url"):
            done_image = f" · input_image_url={_md_inline(ev.get('input_image_url'))}"
        return (
            f"**run_done** · source={_md_inline(ev.get('source'))} · model={_md_inline(ev.get('model'))}"
            f" · retries={_md_inline(ev.get('retries'))} · script_chars={_md_inline(ev.get('script_chars'))}"
            f"{done_image}"
        )
    if etype == "run_error":
        return f"**run_error** · {_first_line(ev.get('error'), 600)}"
    try:
        extra = {key: value for key, value in ev.items() if key not in ("seq", "t_ms", "ts", "type")}
        compact = json.dumps(extra, ensure_ascii=False)
    except Exception:
        compact = _safe_str(ev)
    if len(compact) > 300:
        compact = compact[:300] + "…"
    return f"**{etype}** · {compact}"


def _format_duration_ms(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{int(value)} ms"


def _deep_find(obj: Any, candidates: frozenset[str], depth: int = 0) -> Any:
    if depth > 8 or obj is None:
        return None
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).strip().lower() in candidates and not isinstance(value, (dict, list)) and value not in (None, ""):
                return value
        for value in obj.values():
            found = _deep_find(value, candidates, depth + 1)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj[:50]:
            found = _deep_find(item, candidates, depth + 1)
            if found is not None:
                return found
    return None


def _summarize_checks(qa: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key in ("checks", "warnings", "errors", "issues"):
        value = qa.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            if key == "checks":
                passed = failed = warned = other = 0
                details: list[str] = []
                for item in value:
                    if isinstance(item, dict):
                        status = _safe_str(item.get("status") or item.get("result") or "").strip().lower()
                        if not status:
                            if item.get("ok") is True or item.get("passed") is True:
                                status = "passed"
                            elif item.get("ok") is False or item.get("passed") is False:
                                status = "failed"
                        name = item.get("name") or item.get("id") or item.get("check") or item.get("title") or "check"
                        message = item.get("message") or item.get("detail") or item.get("error") or ""
                    else:
                        status = ""
                        name = item
                        message = ""
                    if status in ("pass", "passed", "ok", "true", "success"):
                        passed += 1
                    elif status in ("warn", "warning", "warned", "skipped", "skip"):
                        warned += 1
                        details.append(f"{name}（{status}）{(': ' + _md_inline(message)) if message else ''}")
                    elif status in ("fail", "failed", "error", "errored", "false"):
                        failed += 1
                        details.append(f"{name}（{status}）{(': ' + _md_inline(message)) if message else ''}")
                    else:
                        other += 1
                        details.append(f"{name}{(': ' + _md_inline(message)) if message else ''}")
                lines.append(f"- checks: 共 {len(value)} 项（通过 {passed} / 警告 {warned} / 失败 {failed} / 其他 {other}）")
                for detail in details[:20]:
                    lines.append(f"  - {detail}")
            else:
                label = {"errors": "errors", "issues": "issues", "warnings": "warnings"}.get(key, key)
                lines.append(f"- {label}: 共 {len(value)} 条")
                for item in value[:20]:
                    if isinstance(item, dict):
                        text = item.get("message") or item.get("detail") or item.get("error") or item.get("name") or json.dumps(item, ensure_ascii=False)
                    else:
                        text = item
                    lines.append(f"  - {_md_inline(text)}")
        elif isinstance(value, dict):
            lines.append(f"- {key}: 共 {len(value)} 项")
            for name, item in list(value.items())[:20]:
                if isinstance(item, dict):
                    status = _md_inline(item.get("status") or item.get("result") or item.get("ok"))
                    message = item.get("message") or item.get("detail") or item.get("error") or ""
                    lines.append(f"  - {_md_inline(name)}: {status}{(' · ' + _md_inline(message)) if message else ''}")
                else:
                    lines.append(f"  - {_md_inline(name)}: {_md_inline(item)}")
        else:
            lines.append(f"- {key}: {_md_inline(value)}")
    return lines


def render_markdown(diag: dict[str, Any]) -> str:
    """Render the human-readable Chinese Markdown report for a diagnostics document."""
    app = diag.get("app") if isinstance(diag.get("app"), dict) else {}
    task = diag.get("task") if isinstance(diag.get("task"), dict) else {}
    llm = diag.get("llm") if isinstance(diag.get("llm"), dict) else {}
    events = diag.get("events") if isinstance(diag.get("events"), list) else []
    attempts = diag.get("attempts") if isinstance(diag.get("attempts"), list) else []
    generation = diag.get("generation") if isinstance(diag.get("generation"), dict) else None
    final = diag.get("final") if isinstance(diag.get("final"), dict) else None
    artifacts = diag.get("artifacts") if isinstance(diag.get("artifacts"), list) else []
    diagnosis = diag.get("diagnosis") if isinstance(diag.get("diagnosis"), dict) else {}

    lines: list[str] = []
    lines.append("# Virtual Path AI-Fab · AI 生成日志")
    lines.append("")
    lines.append(f"- 任务 ID: `{_md_inline(task.get('id'))}`")
    lines.append(f"- 提示词: {_md_inline(task.get('prompt'))}")
    lines.append(f"- 任务创建/更新时间: {_md_inline(task.get('created_at'))} / {_md_inline(task.get('updated_at'))}")
    lines.append(f"- 导出时间: {_md_inline(diag.get('exported_at'))}")
    lines.append(
        f"- 应用: {_md_inline(app.get('name'))} {_md_inline(app.get('version'))}"
        f" · Python {_md_inline(app.get('python'))} · {_md_inline(app.get('platform'))}"
    )
    lines.append(f"- Trace 可用: {_md_inline(bool(diag.get('trace_available')))}（events: {len(events)}）")
    lines.append("")

    # ---------------------------------------------------------------- 概要
    lines.append("## 概要")
    lines.append("")
    src = (final or {}).get("source") if final else (generation or {}).get("source")
    model = (final or {}).get("model") if final else (generation or {}).get("model")
    retries = (final or {}).get("retries") if final else (generation or {}).get("retries")
    material = (final or {}).get("material") if final else (generation or {}).get("material")
    assumptions = (final or {}).get("assumptions") if final else (generation or {}).get("assumptions")
    if isinstance(material, dict):
        material_text = f"{_md_inline(material.get('name'))}（id={_md_inline(material.get('id'))}，source={_md_inline(material.get('source'))}）"
    elif material is None:
        material_text = "—"
    else:
        material_text = _md_inline(material)
    lines.append(f"- 来源 (source): {_md_inline(src)}")
    lines.append(f"- 模型 (model): {_md_inline(model)}")
    lines.append(f"- 重试次数 (retries): {_md_inline(retries)}")
    lines.append(f"- 使用材料: {material_text} · 请求材料: {_md_inline(task.get('material_requested'))}")
    ref_url = (final or {}).get("input_image_url") if final else (generation or {}).get("input_image_url")
    ref_meta = (final or {}).get("input_image") if final else (generation or {}).get("input_image")
    if ref_url or isinstance(ref_meta, dict):
        if isinstance(ref_meta, dict):
            ref_text = (
                f"{_md_inline(ref_meta.get('name'))}（{_md_inline(ref_meta.get('width'))}×{_md_inline(ref_meta.get('height'))}，"
                f"{_md_inline(ref_meta.get('bytes'))} bytes，sha256={_md_inline(ref_meta.get('sha256'))}）"
            )
        else:
            ref_text = "—"
        lines.append(f"- 参考图 (input image): {ref_text} · `{_md_inline(ref_url)}`")
    if isinstance(assumptions, list) and assumptions:
        lines.append(f"- 假设 (assumptions, {len(assumptions)} 条):")
        for item in assumptions:
            lines.append(f"  - {_md_inline(item)}")
    else:
        lines.append("- 假设 (assumptions): （无）")

    # Durations derived from trace events.
    total_ms: int | float | None = None
    stage_durations: dict[str, float] = {}
    llm_calls = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t_ms = ev.get("t_ms")
        if isinstance(t_ms, (int, float)) and not isinstance(t_ms, bool):
            total_ms = t_ms if total_ms is None else max(total_ms, t_ms)
        if ev.get("type") == "llm_request":
            llm_calls += 1
        if ev.get("type") == "stage" and isinstance(ev.get("duration_ms"), (int, float)) and not isinstance(ev.get("duration_ms"), bool):
            stage_name = _safe_str(ev.get("stage") or "?")
            stage_durations[stage_name] = stage_durations.get(stage_name, 0) + ev.get("duration_ms")
    if events:
        duration_parts = ", ".join(f"{name}={_format_duration_ms(value)}" for name, value in stage_durations.items())
        lines.append(
            f"- 生成耗时: 总耗时(最后事件) {_format_duration_ms(total_ms)}"
            f" · LLM 调用 {llm_calls} 次" + (f" · 阶段累计: {duration_parts}" if duration_parts else "")
        )
    else:
        lines.append("- 生成耗时: —（无 trace 事件）")
    for ev in events:
        if isinstance(ev, dict) and ev.get("type") == "token_budget":
            lines.append(
                f"- Token 预算调整: 第 {_md_inline(ev.get('attempt_no'))} 次尝试前 max_tokens "
                f"{_md_inline(ev.get('from'))} → {_md_inline(ev.get('to'))}"
                f"（{_md_inline(ev.get('reason'))}：仅返回 reasoning_content / 空内容，自动提高预算）"
            )

    lines.append(f"- 诊断结论 (likely_cause): `{_md_inline(diagnosis.get('likely_cause'))}`")
    for hint in diagnosis.get("hints") or []:
        lines.append(f"  - {_md_inline(hint)}")

    # Artifacts / QA summary.
    if final:
        lines.append("- 产物:")
        for label, key in (
            ("STL/STEP 前缀", None),
            ("DXF", "drawing_dxf_url"),
            ("SVG", "drawing_svg_url"),
            ("PDF", "drawing_pdf_url"),
            ("QA JSON", "drawing_qa_url"),
            ("MBD JSON", "mbd_url"),
        ):
            if key is None:
                continue
            value = final.get(key) if isinstance(final, dict) else None
            if value:
                lines.append(f"  - {label}: `{_md_inline(value)}`")
        for key in ("stl_url", "step_url"):
            value = (generation or {}).get(key) if generation else None
            if value:
                lines.append(f"  - {key}: `{_md_inline(value)}`")
        if final.get("drawing_error"):
            lines.append(f"  - drawing_error: {_md_inline(final.get('drawing_error'))}")
        qa = final.get("drawing_qa")
        if isinstance(qa, dict):
            status = qa.get("status") if qa.get("status") is not None else qa.get("ok")
            lines.append(f"  - QA 状态: {_md_inline(status)}")
        if isinstance(final.get("metrics"), dict):
            metrics = final.get("metrics") or {}
            brief = {key: metrics.get(key) for key in ("triangles", "volume_mm3", "mass_kg", "bbox_mm") if key in metrics}
            if brief:
                lines.append(f"  - 指标: `{json.dumps(brief, ensure_ascii=False)}`")
        if final.get("script_chars") is not None:
            lines.append(f"  - 脚本长度: {_md_inline(final.get('script_chars'))} chars")
    else:
        lines.append("- 产物: （尚无生成的 CAD 结果）")
    if generation is None:
        lines.append("- 说明: 该任务没有已保存的 generate 结果（生成未完成或失败）。")
    lines.append("")

    # ---------------------------------------------------------------- 时间线
    lines.append("## 时间线")
    lines.append("")
    if not events:
        lines.append("> 旧任务或未记录 trace（无 trace.jsonl）：仅能基于数据库中的尝试记录诊断，无法重放流式增量与 LLM 原始请求。")
        lines.append("")
    else:
        total_delta_count = 0
        total_delta_chars = 0
        index = 0
        timeline_lines: list[str] = []
        while index < len(events):
            ev = events[index]
            if not isinstance(ev, dict):
                index += 1
                continue
            if ev.get("type") == "llm_delta":
                attempt_no = ev.get("attempt_no")
                count = 0
                chars = 0
                cursor = index
                while (
                    cursor < len(events)
                    and isinstance(events[cursor], dict)
                    and events[cursor].get("type") == "llm_delta"
                    and events[cursor].get("attempt_no") == attempt_no
                ):
                    count += 1
                    chars += len(_safe_str(events[cursor].get("text") or ""))
                    cursor += 1
                total_delta_count += count
                total_delta_chars += chars
                timeline_lines.append(
                    f"- `+{_md_inline(ev.get('t_ms'))} ms` **llm_delta** × {count}（{chars} chars）"
                    f" · attempt={_md_inline(attempt_no)}"
                )
                index = cursor
                continue
            timeline_lines.append(f"- `+{_md_inline(ev.get('t_ms'))} ms` {_event_summary(ev)}")
            index += 1
        if total_delta_count:
            lines.append(f"- 流式增量总计: llm_delta × {total_delta_count}（{total_delta_chars} chars）")
        lines.extend(timeline_lines)
        lines.append("")

    # ---------------------------------------------------------------- 尝试详情
    lines.append("## 尝试详情")
    lines.append("")
    if not attempts:
        lines.append("（无尝试记录）")
        lines.append("")
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        ok = bool(attempt.get("ok"))
        lines.append(f"### 尝试 {attempt.get('attempt_no')} · {attempt.get('source')} · {'成功' if ok else '失败'}")
        lines.append("")
        meta_parts = [
            f"attempt_no={attempt.get('attempt_no')}",
            f"source={_md_inline(attempt.get('source'))}",
            f"ok={'true' if ok else 'false'}",
            f"duration_ms={_md_inline(attempt.get('duration_ms'))}",
        ]
        if attempt.get("llm_duration_ms") is not None:
            meta_parts.append(f"llm_duration_ms={_md_inline(attempt.get('llm_duration_ms'))}")
        if attempt.get("worker_duration_ms") is not None:
            meta_parts.append(f"worker_duration_ms={_md_inline(attempt.get('worker_duration_ms'))}")
        if attempt.get("model"):
            meta_parts.append(f"model={_md_inline(attempt.get('model'))}")
        if attempt.get("tag"):
            meta_parts.append(f"tag={_md_inline(attempt.get('tag'))}")
        if attempt.get("worker_exit_code") is not None:
            meta_parts.append(f"worker_exit_code={_md_inline(attempt.get('worker_exit_code'))}")
        if attempt.get("first_token_ms") is not None:
            meta_parts.append(f"first_token_ms={_md_inline(attempt.get('first_token_ms'))}")
        if attempt.get("delta_count") is not None:
            meta_parts.append(f"delta_count={_md_inline(attempt.get('delta_count'))}")
        if attempt.get("case_id"):
            meta_parts.append(f"fallback_case={_md_inline(attempt.get('case_id'))}（{_md_inline(attempt.get('case_title'))}）")
        meta_parts.append(f"script_chars={_md_inline(attempt.get('script_chars'))}")
        meta_parts.append(f"raw_reply_chars={_md_inline(attempt.get('raw_reply_chars'))}")
        lines.append("- " + " · ".join(meta_parts))
        messages = attempt.get("messages")
        if isinstance(messages, list):
            msg_chars = sum(len(_safe_str(m.get("content") or "")) for m in messages if isinstance(m, dict))
            lines.append(
                f"- LLM 请求 messages: {len(messages)} 条（{msg_chars} chars；完整内容见 bundle 的 "
                f"`attempts/attempt-{int(attempt.get('attempt_no') or 0):02d}/messages.json`）"
            )
        lines.append("")

        lines.append("**LLM 原始回复**")
        lines.append("")
        raw_reply = attempt.get("raw_reply")
        if isinstance(raw_reply, str) and raw_reply:
            lines.append(_code_block(raw_reply, "text").rstrip("\n"))
        else:
            lines.append("（旧任务未记录原始回复）")
        lines.append("")

        lines.append("**提取的脚本**")
        lines.append("")
        script = attempt.get("script")
        if isinstance(script, str) and script:
            lines.append(_code_block(script, "python").rstrip("\n"))
        else:
            lines.append("（无脚本）")
        lines.append("")

        if attempt.get("validation_error"):
            lines.append("**校验错误（静态检查）**")
            lines.append("")
            lines.append(_code_block(attempt.get("validation_error"), "text").rstrip("\n"))
            lines.append("")

        if attempt.get("error"):
            lines.append("**错误**")
            lines.append("")
            lines.append(_code_block(attempt.get("error"), "text").rstrip("\n"))
            lines.append("")
        if attempt.get("llm_error") and attempt.get("llm_error") != attempt.get("error"):
            lines.append("**LLM 错误**")
            lines.append("")
            lines.append(_code_block(attempt.get("llm_error"), "text").rstrip("\n"))
            lines.append("")
        if attempt.get("worker_error") and attempt.get("worker_error") != attempt.get("error"):
            lines.append("**Worker 错误 / Traceback**")
            lines.append("")
            lines.append(_code_block(attempt.get("worker_error"), "text").rstrip("\n"))
            lines.append("")
        if attempt.get("extract_error"):
            lines.append("**代码提取错误**")
            lines.append("")
            lines.append(_code_block(attempt.get("extract_error"), "text").rstrip("\n"))
            lines.append("")

        if isinstance(attempt.get("stdout"), str) and attempt.get("stdout").strip():
            lines.append("**Worker stdout**")
            lines.append("")
            lines.append(_code_block(attempt.get("stdout"), "text").rstrip("\n"))
            lines.append("")
        if isinstance(attempt.get("stderr"), str) and attempt.get("stderr").strip():
            lines.append("**Worker stderr**")
            lines.append("")
            lines.append(_code_block(attempt.get("stderr"), "text").rstrip("\n"))
            lines.append("")

        if attempt.get("params") is not None:
            lines.append("**PARAMS / 参数 (params)**")
            lines.append("")
            lines.append(_code_block(json.dumps(attempt.get("params"), ensure_ascii=False, indent=2), "json").rstrip("\n"))
            lines.append("")
        if attempt.get("metrics") is not None:
            lines.append("**指标 (metrics)**")
            lines.append("")
            lines.append(_code_block(json.dumps(attempt.get("metrics"), ensure_ascii=False, indent=2), "json").rstrip("\n"))
            lines.append("")
        if attempt.get("retry_feedback"):
            lines.append("**重试反馈（_fix_message，发送给下一次尝试）**")
            lines.append("")
            lines.append(_code_block(attempt.get("retry_feedback"), "text").rstrip("\n"))
            lines.append("")

    # ---------------------------------------------------------------- LLM 配置
    lines.append("## LLM 配置（已脱敏）")
    lines.append("")
    lines.append(f"- 模式 (mode): {_md_inline(llm.get('mode'))}")
    lines.append(f"- Base URL: {_md_inline(llm.get('base_url'))}")
    lines.append(f"- Endpoint: {_md_inline(llm.get('endpoint'))}")
    lines.append(f"- 模型 (model): {_md_inline(llm.get('model'))}")
    lines.append(
        f"- API Key: has_api_key={_md_inline(bool(llm.get('has_api_key')))}"
        f" · hint={_md_inline(llm.get('api_key_hint'))}（完整 Key 不落盘、不导出）"
    )
    lines.append(f"- 配置来源 (source): {_md_inline(llm.get('source'))}")
    lines.append(f"- temperature / max_tokens: {_md_inline(llm.get('temperature'))} / {_md_inline(llm.get('max_tokens'))}")
    lines.append(f"- llm_timeout_s / llm_max_retries: {_md_inline(llm.get('llm_timeout_s'))} / {_md_inline(llm.get('llm_max_retries'))}")
    lines.append(f"- cad_timeout_s / cad_max_script_chars: {_md_inline(llm.get('cad_timeout_s'))} / {_md_inline(llm.get('cad_max_script_chars'))}")
    lines.append("")

    # ---------------------------------------------------------------- 环境
    lines.append("## 环境")
    lines.append("")
    lines.append(f"- 应用: {_md_inline(app.get('name'))} {_md_inline(app.get('version'))}")
    lines.append(f"- Python: {_md_inline(app.get('python'))}")
    lines.append(f"- 平台: {_md_inline(app.get('platform'))}")
    for lib in ("build123d", "reportlab", "ezdxf"):
        version = app.get(lib)
        lines.append(f"- {lib}: {version if version else '未安装（未获取到版本）'}")
    lines.append("")

    # ---------------------------------------------------------------- 工程图 / QA / DFM
    artifact_names = [item.get("name") for item in artifacts if isinstance(item, dict)]
    qa_data = final.get("drawing_qa") if final else None
    mbd_data = final.get("mbd") if final else None
    dfm_data = final.get("dfm") if final else None
    has_qa_json = any(name in artifact_names for name in ("drawing_qa.json", "mbd.json", "dfm.json"))
    has_final_drawing = bool(
        final
        and any(final.get(key) for key in ("drawing_dxf_url", "drawing_svg_url", "drawing_pdf_url", "drawing_qa_url", "mbd_url", "drawing_error"))
    )
    if qa_data is not None or mbd_data is not None or dfm_data is not None or has_qa_json or has_final_drawing:
        lines.append("## 工程图 / QA / DFM")
        lines.append("")
        if final:
            for label, key in (
                ("DXF", "drawing_dxf_url"),
                ("SVG", "drawing_svg_url"),
                ("PDF", "drawing_pdf_url"),
                ("QA JSON", "drawing_qa_url"),
                ("MBD JSON", "mbd_url"),
            ):
                if final.get(key):
                    lines.append(f"- {label}: `{_md_inline(final.get(key))}`")
            if final.get("drawing_error"):
                lines.append(f"- drawing_error: {_md_inline(final.get('drawing_error'))}")
        if isinstance(qa_data, dict):
            status = qa_data.get("status") if qa_data.get("status") is not None else qa_data.get("ok")
            if status is None and qa_data.get("passed") is not None:
                status = qa_data.get("passed")
            lines.append(f"- QA 状态: {_md_inline(status)}")
        elif qa_data is not None:
            lines.append(f"- QA 数据: {_md_inline(qa_data)}")
        sources_for_lookup = [item for item in (qa_data, mbd_data, dfm_data) if isinstance(item, (dict, list))]
        drawing_no = None
        revision = None
        geometry_hash = None
        for source_obj in sources_for_lookup:
            if drawing_no is None:
                drawing_no = _deep_find(source_obj, frozenset({"drawing_no", "drawing_number", "drawing_number_rev", "drawingno", "drawing_id", "part_no", "part_number"}))
            if revision is None:
                revision = _deep_find(source_obj, frozenset({"revision", "rev"}))
            if geometry_hash is None:
                geometry_hash = _deep_find(source_obj, frozenset({"geometry_hash", "geometryhash", "model_hash", "modelhash", "shape_hash", "geometry_sha256", "hash", "sha256"}))
        if drawing_no is not None:
            lines.append(f"- 图号 (drawing no): {_md_inline(drawing_no)}")
        if revision is not None:
            lines.append(f"- 版本 (revision): {_md_inline(revision)}")
        if geometry_hash is not None:
            lines.append(f"- 几何哈希 (geometry hash): `{_md_inline(geometry_hash)}`")
        for label, data in (("QA (drawing_qa)", qa_data), ("MBD (mbd)", mbd_data), ("DFM (dfm)", dfm_data)):
            if isinstance(data, dict):
                summary = _summarize_checks(data)
                if summary:
                    lines.append(f"- {label} 摘要:")
                    lines.extend(f"  {line}" if line.startswith("-") else line for line in summary)
        if has_qa_json or qa_data is not None or mbd_data is not None or dfm_data is not None:
            bundle_refs = []
            if "drawing_qa.json" in artifact_names or qa_data is not None:
                bundle_refs.append("`final/drawing_qa.json`")
            if "mbd.json" in artifact_names or mbd_data is not None:
                bundle_refs.append("`final/mbd.json`")
            if "dfm.json" in artifact_names or dfm_data is not None:
                bundle_refs.append("`final/dfm.json`")
            if bundle_refs:
                lines.append(f"- 完整 JSON 见 bundle 内: {', '.join(bundle_refs)}")
        if artifacts:
            lines.append("- 最终产物文件 (final/):")
            for item in artifacts:
                if isinstance(item, dict):
                    lines.append(f"  - {_md_inline(item.get('name'))}（{_md_inline(item.get('size'))} bytes）")
        lines.append("")

    # ---------------------------------------------------------------- 原始事件
    lines.append("## 原始事件（摘要）")
    lines.append("")
    type_counts: dict[str, int] = {}
    for ev in events:
        if isinstance(ev, dict):
            key = _safe_str(ev.get("type") or "?")
            type_counts[key] = type_counts.get(key, 0) + 1
    lines.append(f"- 事件总数: {len(events)}（trace_available={_md_inline(bool(diag.get('trace_available')))}）")
    if type_counts:
        lines.append("- 事件类型计数: " + ", ".join(f"{key} × {value}" for key, value in type_counts.items()))
    lines.append("- 完整事件流见 bundle 内的 `events.jsonl` 或 `diagnostics.json` 的 `events` 字段。")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- ZIP bundle


_README_TEXT = """Virtual Path AI-Fab · AI 生成诊断包
====================================

本压缩包用于排查 CAD 生成问题（LLM 调用失败、脚本错误、重试、回退、CAD worker 异常、
工程图 / QA 问题）。所有已知 API Key 均已脱敏为 ***。

目录结构
--------
README.txt            本说明
meta.json             导出元数据（schema、task_id、exported_at、app）
diagnostics.json      完整结构化诊断文档（schema: aifab.ai_log.v1，含 events/attempts/final/diagnosis）
report.md             可读的中文 Markdown 报告（时间线、尝试详情、LLM 配置脱敏视图）
events.jsonl          原始 trace 事件流（每行一个 JSON 对象；旧任务可能为空）
attempts/attempt-NN/  每次尝试的明细（仅包含存在的文件）：
  script.py             提取出的 build123d 脚本
  raw_reply.txt         LLM 原始回复全文
  error.txt             错误信息 / worker traceback（完整版）
  validation_error.txt  静态检查拒绝原因
  messages.json         该次尝试发送给 LLM 的完整 messages
  worker_stdout.txt     CAD worker 标准输出
  worker_stderr.txt     CAD worker 标准错误
final/                可选：工程图 QA / MBD / DFM 的 JSON 结果
  drawing_qa.json
  mbd.json
  dfm.json

不包含 STL / STEP / SVG / PDF 等二进制产物；它们可通过任务接口的 URL 获取。
旧任务（本功能上线前生成）没有 trace.jsonl：diagnostics.json 中 trace_available=false，
仅包含数据库中的尝试记录与已保存的生成结果。
"""

_README_ALL_TEXT = """Virtual Path AI-Fab · 全部任务 AI 生成诊断包
============================================

index.json               所有任务摘要（任务 ID、提示词、状态、事件数、疑似原因、目录）
tasks/<task_id>/         单个任务的诊断包（结构同单任务 bundle.zip）
README.txt               本说明

每个任务目录包含 README.txt、meta.json、diagnostics.json、report.md、events.jsonl、
attempts/attempt-NN/… 以及可选的 final/drawing_qa.json、final/mbd.json、final/dfm.json。
所有已知 API Key 均已脱敏为 ***；不包含 STL/STEP/SVG/PDF 二进制文件。
"""


def _attempt_error_text(attempt: dict[str, Any]) -> str:
    candidates: list[str] = []
    for key in ("error", "worker_error", "llm_error", "validation_error", "extract_error"):
        value = attempt.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)
    if not candidates:
        return ""
    candidates.sort(key=len, reverse=True)
    text = candidates[0]
    for extra in candidates[1:]:
        if extra not in text:
            text = f"{text}\n\n{extra}"
    return text


def _bundle_entries(diag: dict[str, Any], settings: Settings, secrets: list[str]) -> dict[str, bytes]:
    task = diag.get("task") if isinstance(diag.get("task"), dict) else {}
    task_id = _safe_str(task.get("id") or "")
    entries: dict[str, bytes] = {}

    def put(name: str, data: str | bytes) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        entries[name] = _redact_bytes(raw, secrets)

    put("README.txt", _README_TEXT)
    put("diagnostics.json", json.dumps(diag, ensure_ascii=False, indent=2))
    put("report.md", render_markdown(diag))
    events = diag.get("events") if isinstance(diag.get("events"), list) else []
    put("events.jsonl", "".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events))

    attempts = diag.get("attempts") if isinstance(diag.get("attempts"), list) else []
    used_folders: dict[str, int] = {}
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        try:
            number = int(attempt.get("attempt_no") if attempt.get("attempt_no") is not None else 0)
        except (TypeError, ValueError):
            number = 0
        folder = f"attempts/attempt-{number:02d}"
        if folder in used_folders:
            used_folders[folder] += 1
            folder = f"{folder}-{attempt.get('source') or 'x'}-{used_folders[folder]}"
        else:
            used_folders[folder] = 1
        script = attempt.get("script")
        if isinstance(script, str) and script:
            put(f"{folder}/script.py", script)
        raw_reply = attempt.get("raw_reply")
        if isinstance(raw_reply, str) and raw_reply:
            put(f"{folder}/raw_reply.txt", raw_reply)
        error_text = _attempt_error_text(attempt)
        if error_text:
            put(f"{folder}/error.txt", error_text)
        validation_error = attempt.get("validation_error")
        if isinstance(validation_error, str) and validation_error:
            put(f"{folder}/validation_error.txt", validation_error)
        messages = attempt.get("messages")
        if isinstance(messages, list) and messages:
            put(f"{folder}/messages.json", json.dumps(messages, ensure_ascii=False, indent=2))
        stdout = attempt.get("stdout")
        if isinstance(stdout, str) and stdout.strip():
            put(f"{folder}/worker_stdout.txt", stdout)
        stderr = attempt.get("stderr")
        if isinstance(stderr, str) and stderr.strip():
            put(f"{folder}/worker_stderr.txt", stderr)

    final_dir = settings.files_dir / task_id / "final"
    for name in ("drawing_qa.json", "mbd.json", "dfm.json"):
        path = final_dir / name
        try:
            if path.is_file():
                put(f"final/{name}", path.read_bytes())
        except OSError:
            pass

    meta = {
        "schema": SCHEMA,
        "task_id": task_id,
        "exported_at": diag.get("exported_at"),
        "app": diag.get("app"),
    }
    put("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
    return entries


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            try:
                info.external_attr = 0o644 << 16
            except Exception:
                pass
            archive.writestr(info, entries[name])
    return buffer.getvalue()


def build_bundle(task_id: str, settings: Settings) -> bytes | None:
    """ZIP bundle (bytes) for one task, or None when the task does not exist."""
    diag = build_diagnostics(task_id, settings)
    if diag is None:
        return None
    secrets = secret_candidates(settings)
    entries = _bundle_entries(diag, settings, secrets)
    return _make_zip(entries)


def build_all_bundle(settings: Settings, limit: int = 50) -> bytes:
    """ZIP bundle (bytes) of the most recent `limit` tasks with an index.json summary."""
    secrets = secret_candidates(settings)
    try:
        tasks = list_tasks(settings.db_path, limit=limit)
    except Exception:
        tasks = []
    entries: dict[str, bytes] = {}
    index_tasks: list[dict[str, Any]] = []
    for summary in tasks:
        if not isinstance(summary, dict) or not isinstance(summary.get("id"), str):
            continue
        task_id = summary["id"]
        diag = build_diagnostics(task_id, settings)
        if diag is None:
            continue
        task_entries = _bundle_entries(diag, settings, secrets)
        for name, data in task_entries.items():
            entries[f"tasks/{task_id}/{name}"] = data
        task_info = diag.get("task") if isinstance(diag.get("task"), dict) else {}
        diagnosis = diag.get("diagnosis") if isinstance(diag.get("diagnosis"), dict) else {}
        index_tasks.append({
            "task_id": task_id,
            "prompt": task_info.get("prompt"),
            "status": task_info.get("status"),
            "created_at": task_info.get("created_at"),
            "updated_at": task_info.get("updated_at"),
            "folder": f"tasks/{task_id}/",
            "trace_available": bool(diag.get("trace_available")),
            "event_count": len(diag.get("events") or []),
            "attempt_count": len(diag.get("attempts") or []),
            "likely_cause": diagnosis.get("likely_cause"),
            "hints": diagnosis.get("hints"),
            "has_generate": bool(task_info.get("has_generate")),
        })
    index = {
        "schema": INDEX_SCHEMA,
        "exported_at": _utc_now(),
        "app": app_info(),
        "task_count": len(index_tasks),
        "tasks": index_tasks,
    }
    index = _json_safe(redact_obj(index, secrets))
    entries["index.json"] = _redact_bytes(json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8"), secrets)
    entries["README.txt"] = _redact_bytes(_README_ALL_TEXT.encode("utf-8"), secrets)
    return _make_zip(entries)
