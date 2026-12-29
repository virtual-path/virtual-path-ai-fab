"""OpenAI-compatible chat completion client and runtime LLM configuration.

Any endpoint that implements `POST {base_url}/chat/completions` works (OpenAI,
DeepSeek, Zhipu GLM, Moonshot, DashScope, Ollama, vLLM, ...). Runtime settings
saved through `PUT /api/settings/llm` live in SQLite and override env vars;
the API key is never echoed back by the API.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from app.config import VALID_LLM_MODES, Settings
from app.storage import get_all_settings

LLM_SETTING_KEYS = {"mode": "llm_mode", "base_url": "llm_base_url", "model": "llm_model", "api_key": "llm_api_key"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal", "0.0.0.0"}


class LLMError(RuntimeError):
    """Raised for any LLM transport/HTTP/response-shape failure (message is safe to log)."""


@dataclass(frozen=True)
class LLMConfig:
    mode: str
    base_url: str
    model: str
    api_key: str
    source: str  # 'db' | 'env' | 'default'

    def configured(self) -> bool:
        if self.mode == "cache" or not self.base_url or not self.model:
            return False
        return bool(self.api_key) or _is_local_endpoint(self.base_url)


@dataclass(frozen=True)
class ChatResult:
    content: str
    model: str
    usage: dict[str, Any] | None = None


def _is_local_endpoint(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


def mask_api_key(key: str) -> str | None:
    if not key:
        return None
    tail = key[-4:] if len(key) >= 4 else key
    return "****" + tail


def load_llm_config(settings: Settings, db_path: Path) -> LLMConfig:
    stored = get_all_settings(db_path)
    db_mode = stored.get("llm_mode")
    db_base = stored.get("llm_base_url")
    db_model = stored.get("llm_model")
    db_key = stored.get("llm_api_key")

    mode = (db_mode if db_mode is not None else settings.llm_mode or "auto").lower()
    if mode not in VALID_LLM_MODES:
        mode = "auto"
    base_url = (db_base if db_base is not None else settings.llm_base_url).strip().rstrip("/")
    model = (db_model if db_model is not None else settings.llm_model).strip()
    api_key = (db_key if db_key is not None else settings.llm_api_key).strip()

    if any(value is not None for value in (db_mode, db_base, db_model, db_key)):
        source = "db"
    elif settings.llm_base_url or settings.llm_model or settings.llm_api_key or settings.llm_mode != "auto":
        source = "env"
    else:
        source = "default"
    return LLMConfig(mode=mode, base_url=base_url, model=model, api_key=api_key, source=source)


def llm_settings_view(settings: Settings, db_path: Path) -> dict[str, Any]:
    """Public view of the effective LLM settings (never includes the key)."""
    cfg = load_llm_config(settings, db_path)
    return {
        "mode": cfg.mode,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "has_api_key": bool(cfg.api_key),
        "api_key_hint": mask_api_key(cfg.api_key),
        "source": cfg.source,
        "configured": cfg.configured(),
    }


def chat_completion(
    cfg: LLMConfig,
    messages: list[dict[str, str]],
    *,
    timeout_s: float,
    temperature: float = 0.2,
    max_tokens: int = 2500,
) -> ChatResult:
    """Call an OpenAI-compatible `/chat/completions` endpoint once."""
    if not cfg.base_url or not cfg.model:
        raise LLMError("LLM is not configured (base_url/model missing)")
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        with httpx.Client(timeout=timeout_s) as client:
            response = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise LLMError(f"LLM request timed out after {timeout_s:.0f}s") from None
    except httpx.HTTPError as exc:
        raise LLMError(f"LLM network error: {exc.__class__.__name__}") from None

    if response.status_code >= 400:
        body = response.text[:300].replace("\n", " ")
        raise LLMError(f"LLM HTTP {response.status_code}: {body}")

    try:
        data = response.json()
        message = data["choices"][0]["message"]
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty content")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM returned an unexpected response shape ({exc.__class__.__name__})") from None

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    return ChatResult(content=content, model=str(data.get("model") or cfg.model), usage=usage)


def _iter_sse_data(lines: Iterable[str]) -> Iterator[str]:
    """Yield the payload of each `data:` line of an SSE stream until `[DONE]`."""
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line or line.startswith(":"):
            continue  # blank separator line or comment/keepalive
        if not line.startswith("data:"):
            continue  # event:/id:/retry: fields are not needed here
        payload = line[5:].strip()
        if not payload:
            continue
        if payload == "[DONE]":
            return
        yield payload


def _stream_sse_content(
    lines: Iterable[str],
    cfg: LLMConfig,
    on_delta: Callable[[str], None] | None,
) -> tuple[str, str]:
    """Parse OpenAI-compatible SSE lines and return (full_content, model)."""
    parts: list[str] = []
    model: str | None = None
    try:
        for payload in _iter_sse_data(lines):
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise TypeError("stream chunk is not an object")
            chunk_model = data.get("model")
            if isinstance(chunk_model, str) and chunk_model:
                model = chunk_model
            choices = data["choices"]
            if not isinstance(choices, list):
                raise TypeError("choices is not a list")
            if not choices:
                continue  # e.g. trailing usage-only chunk
            choice = choices[0]
            if not isinstance(choice, dict):
                raise TypeError("choice is not an object")
            delta = choice.get("delta")
            if delta is None:
                continue
            if not isinstance(delta, dict):
                raise TypeError("delta is not an object")
            # Only `delta.content` is the answer; `reasoning_content`/other fields are ignored.
            content = delta.get("content")
            if isinstance(content, list):
                content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
            if isinstance(content, str) and content:
                parts.append(content)
                if on_delta is not None:
                    try:
                        on_delta(content)
                    except Exception:
                        pass  # a faulty listener must not abort the stream
        full = "".join(parts)
        if not full.strip():
            raise ValueError("empty content")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM returned an unexpected response shape ({exc.__class__.__name__})") from None
    return full, model or cfg.model


def _completion_from_json(data: Any) -> tuple[str, str | None]:
    """Extract (content, model) from a regular non-streaming chat completion object."""
    try:
        message = data["choices"][0]["message"]
        if not isinstance(message, dict):
            raise TypeError("message is not an object")
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty content")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM returned an unexpected response shape ({exc.__class__.__name__})") from None
    model = data.get("model")
    return content, str(model) if model else None


def _non_stream_content(
    text: str,
    cfg: LLMConfig,
    on_delta: Callable[[str], None] | None,
) -> tuple[str, str]:
    """Handle an endpoint that ignored `stream: true` and answered with a whole body."""
    try:
        data = json.loads(text)
    except ValueError:
        # Some gateways mislabel an SSE body as JSON; parse the body as SSE lines instead.
        return _stream_sse_content(text.splitlines(), cfg, on_delta)
    content, model = _completion_from_json(data)
    if on_delta is not None:
        try:
            on_delta(content)
        except Exception:
            pass
    return content, model or cfg.model


def stream_chat_completion(
    cfg: LLMConfig,
    messages: list[dict[str, str]],
    *,
    timeout_s: float,
    temperature: float = 0.2,
    max_tokens: int = 2500,
    on_delta: Callable[[str], None] | None = None,
) -> ChatResult:
    """Call `/chat/completions` with `stream: true`, forwarding text deltas to `on_delta`.

    Parses OpenAI-compatible SSE (`data: {...}` / `data: [DONE]`), ignores reasoning
    fields and calls `on_delta(chunk)` for every non-empty `choices[0].delta.content`
    piece. If the endpoint ignores `stream` and returns a normal JSON completion, the
    content is returned as-is and `on_delta` is called once with the full content.
    Transport/HTTP/shape failures raise `LLMError` (safe message, never the API key).
    Callback exceptions are ignored so a faulty listener cannot abort the stream.
    `usage` is always `None` for streamed responses.
    """
    if not cfg.base_url or not cfg.model:
        raise LLMError("LLM is not configured (base_url/model missing)")
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    try:
        with httpx.Client(timeout=timeout_s) as client:
            with client.stream("POST", url, json=payload, headers=headers) as response:
                if response.status_code >= 400:
                    body = response.text[:300].replace("\n", " ")
                    raise LLMError(f"LLM HTTP {response.status_code}: {body}")
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" in content_type:
                    content, model = _stream_sse_content(response.iter_lines(), cfg, on_delta)
                else:
                    content, model = _non_stream_content(response.text, cfg, on_delta)
    except httpx.TimeoutException:
        raise LLMError(f"LLM request timed out after {timeout_s:.0f}s") from None
    except httpx.HTTPError as exc:
        raise LLMError(f"LLM network error: {exc.__class__.__name__}") from None
    return ChatResult(content=content, model=model or cfg.model, usage=None)
