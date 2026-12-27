"""OpenAI-compatible chat completion client and runtime LLM configuration.

Any endpoint that implements `POST {base_url}/chat/completions` works (OpenAI,
DeepSeek, Zhipu GLM, Moonshot, DashScope, Ollama, vLLM, ...). Runtime settings
saved through `PUT /api/settings/llm` live in SQLite and override env vars;
the API key is never echoed back by the API.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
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
