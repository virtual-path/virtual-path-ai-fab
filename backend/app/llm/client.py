"""OpenAI-compatible chat completion client and runtime LLM configuration.

Any endpoint that implements `POST {base_url}/chat/completions` works (OpenAI,
DeepSeek, Zhipu GLM, DashScope/Qwen, Moonshot/Kimi, SiliconFlow, MiniMax,
OpenRouter, Ollama, vLLM, LM Studio, gateways, ...). Runtime settings saved
through `PUT /api/settings/llm` live in SQLite and override env vars; the API
key is never echoed back by the API.

Compatibility notes:
- `base_url` may be a host root (`https://api.deepseek.com`), a versioned prefix
  (`.../v1`) or the full `/chat/completions` endpoint; see `completion_url`.
- Local/private-LAN endpoints (Ollama, vLLM, LM Studio, ...) need no API key.
- A small payload compatibility ladder handles providers that reject
  `max_tokens` (want `max_completion_tokens`) or `temperature`.
- Responses are parsed defensively: list-of-parts content, legacy
  `choices[0].text`, providers that ignore `stream: true`, SSE keepalives, etc.
  Reasoning fields (`reasoning_content` / `reasoning`) are never mixed into the
  answer and the API key is redacted from every error message.
"""
from __future__ import annotations

import ipaddress
import itertools
import json
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx

from app.config import VALID_LLM_MODES, Settings
from app.llm.profiles import saved_models_fields
from app.storage import get_all_settings

LLM_SETTING_KEYS = {"mode": "llm_mode", "base_url": "llm_base_url", "model": "llm_model", "api_key": "llm_api_key"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal", "0.0.0.0"}
USER_AGENT = "virtual-path-ai-fab/0.1"
MAX_ERROR_DETAIL = 300

_PRIVATE_IPV4_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
)
_PRIVATE_IPV6_NETWORKS = tuple(ipaddress.ip_network(net) for net in ("fc00::/7", "fe80::/10"))
_NETWORK_ERRORS = tuple(
    cls
    for cls in (
        httpx.HTTPError,
        getattr(httpx, "InvalidURL", None),
        getattr(httpx, "StreamError", None),
    )
    if isinstance(cls, type)
)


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
    # Provider stop reason from the first choice (`stop`, `length`, ...) when reported.
    # `length` means the reply was cut off by the completion-token limit.
    finish_reason: str | None = None


@dataclass(frozen=True)
class _PayloadVariant:
    include_temperature: bool
    token_field: str | None


# Default first, then up to 3 compatibility fallbacks (never more than 3 retries).
_PAYLOAD_VARIANTS: tuple[_PayloadVariant, ...] = (
    _PayloadVariant(True, "max_tokens"),            # 1. default
    _PayloadVariant(True, "max_completion_tokens"),  # 2. newer OpenAI reasoning/GPT-5 style
    _PayloadVariant(False, "max_completion_tokens"),  # 3. temperature rejected too
    _PayloadVariant(False, None),                    # 4. no token-limit field, no temperature
)


# --------------------------------------------------------------------------- config / URLs


def normalize_base_url(url: str) -> str:
    """Strip surrounding whitespace and trailing slashes from a base URL (display/storage form)."""
    return (url or "").strip().rstrip("/")


def completion_url(base_url: str) -> str:
    """Build the chat-completions endpoint from a user-supplied base URL.

    Accepts a host root (`https://api.deepseek.com`), a versioned prefix
    (`https://api.deepseek.com/v1`), or a full endpoint already ending in
    `/chat/completions` (case-insensitive, trailing slash tolerated).
    """
    base = normalize_base_url(base_url)
    if not base:
        return ""
    parts = urlsplit(base)
    path = parts.path.rstrip("/")
    if path.lower().endswith("/chat/completions"):
        return base
    return urlunsplit((parts.scheme, parts.netloc, path + "/chat/completions", parts.query, parts.fragment))


def _is_local_endpoint(url: str) -> bool:
    """True for loopback / private-LAN endpoints where no API key is required."""
    try:
        host = (urlparse(normalize_base_url(url)).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in network for network in _PRIVATE_IPV4_NETWORKS)
    return ip.is_loopback or ip.is_unspecified or any(ip in network for network in _PRIVATE_IPV6_NETWORKS)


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
    base_url = normalize_base_url(db_base if db_base is not None else settings.llm_base_url)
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
    """Public view of the effective LLM settings (never includes the key).

    Includes the saved-model profiles (round 7): `active_model_id` and `saved_models`
    (each with `has_api_key` / `api_key_hint`, never the key itself). Read-only: seeding
    the first profile from the current config is done by the settings routes.
    """
    cfg = load_llm_config(settings, db_path)
    view: dict[str, Any] = {
        "mode": cfg.mode,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "has_api_key": bool(cfg.api_key),
        "api_key_hint": mask_api_key(cfg.api_key),
        "source": cfg.source,
        "configured": cfg.configured(),
    }
    try:
        view.update(saved_models_fields(db_path, cfg.base_url, cfg.model))
    except Exception:  # pragma: no cover - defensive: never break /api/health on an odd DB
        view.setdefault("active_model_id", None)
        view.setdefault("saved_models", [])
    return view


# --------------------------------------------------------------------------- sanitizing / error bodies


def _redact(text: str, api_key: str | None) -> str:
    """Replace any occurrence of the API key (and its trimmed form) with `***`."""
    if not text:
        return ""
    candidates = {(api_key or "").strip(), api_key or ""}
    for candidate in candidates:
        if len(candidate) >= 3 and candidate in text:
            text = text.replace(candidate, "***")
    return text


def _clean_detail(text: Any, api_key: str | None, *, limit: int = MAX_ERROR_DETAIL) -> str:
    raw = "" if text is None else str(text)
    raw = _redact(raw, api_key)
    collapsed = " ".join(raw.split())
    if len(collapsed) > limit:
        collapsed = collapsed[:limit]
    return collapsed


def _first_text(mapping: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return None


def _extract_provider_message(data: Any) -> str | None:
    """Pull a readable message out of common provider error JSON shapes."""
    if isinstance(data, str):
        value = data.strip()
        return value or None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if isinstance(error, dict):
        message = _first_text(error, ("message", "msg", "detail", "error"))
        if message:
            return message
        return _first_text(error, ("code", "type"))
    if isinstance(error, str) and error.strip():
        return error.strip()
    for key in ("message", "msg", "detail"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            inner = _first_text(value, ("message", "msg"))
            if inner:
                return inner
        if isinstance(value, list) and value:
            first = value[0]
            if isinstance(first, dict):
                inner = _first_text(first, ("msg", "message"))
                if inner:
                    return inner
    return _first_text(data, ("code", "type"))


def _provider_error_detail(data: dict[str, Any], api_key: str | None) -> str:
    message = _extract_provider_message(data)
    if not message:
        error = data.get("error")
        if error is not None:
            message = _extract_provider_message(error)
            if not message:
                try:
                    message = json.dumps(error, ensure_ascii=False)
                except (TypeError, ValueError):
                    message = str(error)
    detail = _clean_detail(message, api_key)
    return detail or "unknown provider error"


def _error_detail_from_text(text: str, api_key: str | None) -> str:
    raw = (text or "").lstrip("\ufeff").strip()
    message: str | None = None
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            message = _extract_provider_message(data)
            if not message and data.get("error"):
                try:
                    message = json.dumps(data.get("error"), ensure_ascii=False)
                except (TypeError, ValueError):
                    message = str(data.get("error"))
        elif isinstance(data, str) and data.strip():
            message = data.strip()
    if not message:
        message = raw
    detail = _clean_detail(message, api_key)
    return detail or "empty error response"


def _http_error(status_code: int, text: str, api_key: str | None) -> LLMError:
    return LLMError(f"LLM HTTP {status_code}: {_error_detail_from_text(text, api_key)}")


def _empty_content_error(reasoning_seen: bool) -> LLMError:
    if reasoning_seen:
        return LLMError(
            "LLM returned an unexpected response shape (ValueError): empty content — "
            "only reasoning_content was returned (the reasoning likely consumed max_tokens; "
            "increase max_tokens or use a non-reasoning model)"
        )
    return LLMError(
        "LLM returned an unexpected response shape (ValueError): empty content "
        "(the model returned no text)"
    )


# --------------------------------------------------------------------------- request building / retry ladder


def _next_variant(current: int, status_code: int, probe: str) -> int | None:
    """Return the next payload variant index, or None when no safe retry applies."""
    if status_code not in (400, 422):
        return None
    text = (probe or "").lower()
    mentions_tokens = any(
        token in text
        for token in (
            "max_tokens",
            "max_completion_tokens",
            "max tokens",
            "max completion tokens",
            "max_output_tokens",
            "token limit",
            "maximum tokens",
        )
    )
    mentions_temperature = "temperature" in text
    if not mentions_tokens and not mentions_temperature:
        return None
    if current == 0:
        if mentions_tokens and mentions_temperature:
            return 2
        if mentions_tokens:
            return 1
        return 2  # temperature-only rejection: next ladder step without temperature
    if current == 1:
        if mentions_tokens:
            return 3
        if mentions_temperature:
            return 2
        return None
    if current == 2:
        if mentions_tokens:
            return 3
        return None
    return None


# --------------------------------------------------------------------------- thinking suppression (Ark / Doubao)

_THINKING_HOST_SUFFIXES = ("volces.com", "volcengineapi.com", "ark.cn")


def should_disable_thinking(cfg: LLMConfig) -> bool:
    """True for Volcengine Ark / Doubao endpoints or models that accept `thinking: {type: ...}`.

    Deliberately narrow: only Ark hosts (``volces.com``, ``volcengineapi.com``, ``ark.cn``
    and their subdomains) or Doubao/Seed model names (contains ``doubao`` or starts with
    ``seed-``) get the extra ``"thinking": {"type": "disabled"}`` payload field. Generic
    OpenAI / DeepSeek / Ollama / vLLM endpoints never receive it. If the provider rejects
    the parameter (HTTP 400/422 mentioning ``thinking``) both call paths retry once
    without it.
    """
    try:
        host = (urlparse(normalize_base_url(cfg.base_url)).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        host = ""
    host_match = any(host == suffix or host.endswith("." + suffix) for suffix in _THINKING_HOST_SUFFIXES)
    model = (cfg.model or "").strip().lower()
    model_match = "doubao" in model or model.startswith("seed-")
    return host_match or model_match


def _mentions_thinking_param(text: str) -> bool:
    return "thinking" in (text or "").lower()


def _build_payload(
    cfg: LLMConfig,
    messages: list[dict[str, Any]],
    *,
    stream: bool,
    temperature: float | None,
    max_tokens: int | None,
    variant_index: int,
    include_thinking: bool = False,
) -> dict[str, Any]:
    variant = _PAYLOAD_VARIANTS[variant_index]
    payload: dict[str, Any] = {"model": cfg.model, "messages": messages}
    if variant.include_temperature and temperature is not None:
        payload["temperature"] = temperature
    if variant.token_field is not None and max_tokens is not None:
        payload[variant.token_field] = max_tokens
    payload["stream"] = bool(stream)
    if include_thinking:
        payload["thinking"] = {"type": "disabled"}
    return payload


def _request_headers(cfg: LLMConfig, *, stream: bool) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "User-Agent": USER_AGENT,
    }
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    return headers


def _decode_json_body(text: str) -> Any:
    try:
        return json.loads((text or "").lstrip("\ufeff").strip())
    except ValueError as exc:
        raise LLMError(f"LLM returned an unexpected response shape ({exc.__class__.__name__})") from None


# --------------------------------------------------------------------------- non-streaming


def _content_to_text(value: Any) -> str:
    """Normalize message content: string, list of text parts (dicts/strings), or None."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks: list[str] = []
        for part in value:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    chunks.append(text)
                elif isinstance(text, dict):
                    inner = text.get("value")
                    if isinstance(inner, str):
                        chunks.append(inner)
        return "".join(chunks)
    return ""


def _has_reasoning_field(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    for key in ("reasoning_content", "reasoning"):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, (list, dict)) and value:
            return True
    return False


def _completion_from_json(data: Any, cfg_model: str, api_key: str | None) -> ChatResult:
    """Parse a regular non-streaming chat completion object (or raise a safe LLMError)."""
    if not isinstance(data, dict):
        raise LLMError("LLM returned an unexpected response shape (TypeError)")
    if data.get("error"):
        raise LLMError(f"LLM provider error: {_provider_error_detail(data, api_key)}")
    try:
        choices = data["choices"]
        if not isinstance(choices, list):
            raise TypeError("choices is not a list")
        choice = choices[0]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM returned an unexpected response shape ({exc.__class__.__name__})") from None
    if not isinstance(choice, dict):
        raise LLMError("LLM returned an unexpected response shape (TypeError)")

    reasoning_seen = _has_reasoning_field(choice)
    content = ""
    message = choice.get("message")
    if isinstance(message, dict):
        if _has_reasoning_field(message):
            reasoning_seen = True
        content = _content_to_text(message.get("content"))
    if not content.strip():
        # Legacy completions shape: choices[0].text
        legacy = choice.get("text")
        if isinstance(legacy, str) and legacy.strip():
            content = legacy
    if not content.strip():
        raise _empty_content_error(reasoning_seen)

    model = data.get("model")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    finish_reason = choice.get("finish_reason")
    return ChatResult(
        content=content,
        model=str(model) if isinstance(model, str) and model.strip() else cfg_model,
        usage=usage,
        finish_reason=finish_reason.strip() if isinstance(finish_reason, str) and finish_reason.strip() else None,
    )


def chat_completion(
    cfg: LLMConfig,
    messages: list[dict[str, Any]],
    *,
    timeout_s: float,
    temperature: float = 0.2,
    max_tokens: int = 2500,
) -> ChatResult:
    """Call an OpenAI-compatible `/chat/completions` endpoint (with a bounded compat ladder).

    `messages` is passed through to the provider unchanged, so OpenAI-style multimodal
    content lists (`[{"type": "text", ...}, {"type": "image_url", ...}]`) work as-is.
    """
    if not cfg.base_url or not cfg.model:
        raise LLMError("LLM is not configured (base_url/model missing)")
    url = completion_url(cfg.base_url)
    headers = _request_headers(cfg, stream=False)
    variant = 0
    include_thinking = should_disable_thinking(cfg)
    while True:
        payload = _build_payload(
            cfg,
            messages,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
            variant_index=variant,
            include_thinking=include_thinking,
        )
        try:
            with httpx.Client(timeout=timeout_s) as client:
                response = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise LLMError(f"LLM request timed out after {timeout_s:.0f}s") from None
        except _NETWORK_ERRORS as exc:
            raise LLMError(f"LLM network error: {exc.__class__.__name__}") from None

        if response.status_code >= 400:
            raw_text = response.text
            if include_thinking and response.status_code in (400, 422) and _mentions_thinking_param(raw_text):
                # Provider rejected the optional thinking field: retry once without it,
                # keeping the same payload variant / compat ladder position.
                include_thinking = False
                continue
            next_variant = _next_variant(variant, response.status_code, raw_text)
            if next_variant is not None:
                variant = next_variant
                continue
            raise _http_error(response.status_code, raw_text, cfg.api_key)

        data = _decode_json_body(response.text)
        return _completion_from_json(data, cfg.model, cfg.api_key)


# --------------------------------------------------------------------------- streaming (SSE)


def _iter_sse_events(lines: Iterable[str]) -> Iterator[tuple[str | None, str]]:
    """Yield `(event_type, joined_data)` per SSE event (blank-line delimited)."""
    event_type: str | None = None
    data_lines: list[str] = []
    first_line = True
    for raw in lines:
        line = str(raw).rstrip("\r\n")
        if first_line:
            line = line.lstrip("\ufeff")
            first_line = False
        if line == "":
            if data_lines:
                yield event_type, "\n".join(data_lines)
            event_type = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue  # comment / keepalive
        if ":" in line:
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""
        field = field.strip()
        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event_type = value.strip() or None
        # id:, retry: and unknown fields are ignored
    if data_lines:  # final event without trailing blank line
        yield event_type, "\n".join(data_lines)


def _iter_sse_data(lines: Iterable[str]) -> Iterator[str]:
    """Yield the data payload of each SSE event until `[DONE]` (kept for compatibility)."""
    for _event_type, payload in _iter_sse_events(lines):
        stripped = payload.strip().lstrip("\ufeff").strip()
        if not stripped:
            continue
        if stripped == "[DONE]":
            return
        yield stripped


def _stream_sse_content(
    lines: Iterable[str],
    *,
    model_fallback: str,
    api_key: str | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> tuple[str, str, str | None]:
    """Parse OpenAI-compatible SSE events and return (full_content, model, finish_reason)."""
    parts: list[str] = []
    model: str | None = None
    reasoning_seen = False
    finish_reason: str | None = None
    for event_type, payload in _iter_sse_events(lines):
        event_name = (event_type or "").strip().lower()
        if event_name in ("ping", "heartbeat", "keepalive", "keep-alive"):
            continue
        stripped = payload.strip().lstrip("\ufeff").strip()
        if event_name == "error":
            detail = _error_detail_from_text(stripped or payload, api_key)
            raise LLMError(f"LLM provider error: {detail}")
        if not stripped:
            continue
        if stripped == "[DONE]":
            break
        try:
            data = json.loads(stripped)
        except ValueError:
            preview = _clean_detail(stripped, api_key, limit=160)
            if stripped.startswith(("{", "[")):
                raise LLMError(
                    "LLM returned an unexpected response shape (JSONDecodeError): "
                    f"malformed JSON chunk: {preview}"
                ) from None
            if len(stripped) <= 64 and "\n" not in stripped:
                continue  # short non-JSON keepalive such as `data: ping`
            raise LLMError(f"LLM stream returned non-JSON data: {preview}") from None
        if not isinstance(data, dict):
            raise LLMError("LLM returned an unexpected response shape (TypeError)")
        if data.get("error"):
            raise LLMError(f"LLM provider error: {_provider_error_detail(data, api_key)}")
        chunk_model = data.get("model")
        if isinstance(chunk_model, str) and chunk_model.strip():
            model = chunk_model.strip()
        choices = data.get("choices")
        if choices is None:
            continue  # usage-only or role-only chunk
        if not isinstance(choices, list):
            raise LLMError("LLM returned an unexpected response shape (TypeError)")
        if not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            raise LLMError("LLM returned an unexpected response shape (TypeError)")
        raw_finish = choice.get("finish_reason")
        if isinstance(raw_finish, str) and raw_finish.strip():
            finish_reason = raw_finish.strip()
        if _has_reasoning_field(choice):
            reasoning_seen = True
        content_text = ""
        delta = choice.get("delta")
        if isinstance(delta, dict):
            if _has_reasoning_field(delta):
                reasoning_seen = True
            content_text = _content_to_text(delta.get("content"))
        elif delta is not None:
            raise LLMError("LLM returned an unexpected response shape (TypeError)")
        if not content_text:
            message = choice.get("message")
            if isinstance(message, dict):
                if _has_reasoning_field(message):
                    reasoning_seen = True
                message_text = _content_to_text(message.get("content"))
                if message_text:
                    accumulated = "".join(parts)
                    if accumulated and message_text.startswith(accumulated):
                        content_text = message_text[len(accumulated):]
                    elif accumulated and message_text.strip() == accumulated.strip():
                        content_text = ""
                    else:
                        content_text = message_text
        if not content_text:
            legacy = choice.get("text")
            if isinstance(legacy, str) and legacy:
                content_text = legacy
        if content_text:
            parts.append(content_text)
            if on_delta is not None:
                try:
                    on_delta(content_text)
                except Exception:
                    pass  # a faulty listener must never abort the stream
    full = "".join(parts)
    if not full.strip():
        raise _empty_content_error(reasoning_seen)
    return full, model or model_fallback, finish_reason


def _looks_like_sse(text: str) -> bool:
    for raw in (text or "").splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        if line.startswith(":"):
            return True
        field = line.split(":", 1)[0].strip().lower()
        return field in ("data", "event", "id", "retry")
    return False


def _non_stream_content(
    text: str,
    cfg: LLMConfig,
    on_delta: Callable[[str], None] | None,
) -> tuple[str, str, str | None]:
    """Handle an endpoint that ignored `stream: true` and answered with a whole body."""
    stripped = (text or "").lstrip("\ufeff").strip()
    if not stripped:
        raise _empty_content_error(False)
    try:
        data = json.loads(stripped)
    except ValueError:
        if _looks_like_sse(text):
            # Some gateways mislabel an SSE body as JSON/plain text; parse it as SSE.
            return _stream_sse_content(
                text.splitlines(),
                model_fallback=cfg.model,
                api_key=cfg.api_key,
                on_delta=on_delta,
            )
        preview = _clean_detail(stripped, cfg.api_key, limit=160)
        raise LLMError(f"LLM returned a non-JSON response: {preview}") from None
    result = _completion_from_json(data, cfg.model, cfg.api_key)
    if on_delta is not None:
        try:
            on_delta(result.content)
        except Exception:
            pass
    return result.content, result.model, result.finish_reason


def _read_stream_completion(
    response: httpx.Response,
    cfg: LLMConfig,
    on_delta: Callable[[str], None] | None,
) -> tuple[str, str, str | None]:
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" in content_type:
        line_iter = iter(response.iter_lines())
        first = next(line_iter, None)
        if first is None:
            return _stream_sse_content(
                (),
                model_fallback=cfg.model,
                api_key=cfg.api_key,
                on_delta=on_delta,
            )
        first_clean = first.lstrip("\ufeff").lstrip()
        if first_clean.startswith(("{", "[")):
            # A gateway mislabeled a plain JSON body as SSE; handle it as non-stream.
            body = "\n".join(itertools.chain((first,), line_iter))
            return _non_stream_content(body, cfg, on_delta)
        lines = itertools.chain((first,), line_iter)
        return _stream_sse_content(
            lines,
            model_fallback=cfg.model,
            api_key=cfg.api_key,
            on_delta=on_delta,
        )
    response.read()
    return _non_stream_content(response.text, cfg, on_delta)


def stream_chat_completion(
    cfg: LLMConfig,
    messages: list[dict[str, Any]],
    *,
    timeout_s: float,
    temperature: float = 0.2,
    max_tokens: int = 2500,
    on_delta: Callable[[str], None] | None = None,
) -> ChatResult:
    """Call `/chat/completions` with `stream: true`, forwarding text deltas to `on_delta`.

    `messages` is passed through unchanged (multimodal content lists are supported).

    Parses OpenAI-compatible SSE (`data: {...}` / `data: [DONE]`), ignores reasoning
    fields (`reasoning_content` / `reasoning`) and calls `on_delta(chunk)` for every
    non-empty piece of answer text. If the endpoint ignores `stream` and returns a
    normal JSON completion (even with `text/plain` or a misleading SSE content type),
    the content is returned as-is and `on_delta` is called once with the full content.
    HTTP 400/422 parameter-compatibility errors are retried with a bounded payload
    ladder (max 3 extra attempts); every stream context is closed before retrying.
    Transport/HTTP/shape failures raise `LLMError` (safe message, never the API key).
    Callback exceptions are ignored so a faulty listener cannot abort the stream.
    `usage` is always `None` for streamed responses.
    """
    if not cfg.base_url or not cfg.model:
        raise LLMError("LLM is not configured (base_url/model missing)")
    url = completion_url(cfg.base_url)
    headers = _request_headers(cfg, stream=True)
    variant = 0
    include_thinking = should_disable_thinking(cfg)
    while True:
        payload = _build_payload(
            cfg,
            messages,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            variant_index=variant,
            include_thinking=include_thinking,
        )
        next_variant: int | None = None
        retry_without_thinking = False
        try:
            with httpx.Client(timeout=timeout_s) as client:
                with client.stream("POST", url, json=payload, headers=headers) as response:
                    if response.status_code >= 400:
                        response.read()
                        raw_body = response.text
                        if include_thinking and response.status_code in (400, 422) and _mentions_thinking_param(raw_body):
                            # Provider rejected the optional thinking field: retry once without it.
                            include_thinking = False
                            retry_without_thinking = True
                        else:
                            next_variant = _next_variant(variant, response.status_code, raw_body)
                            if next_variant is None:
                                raise _http_error(response.status_code, raw_body, cfg.api_key)
                    else:
                        content, model, finish_reason = _read_stream_completion(response, cfg, on_delta)
                        return ChatResult(
                            content=content,
                            model=model or cfg.model,
                            usage=None,
                            finish_reason=finish_reason,
                        )
        except httpx.TimeoutException:
            raise LLMError(f"LLM request timed out after {timeout_s:.0f}s") from None
        except _NETWORK_ERRORS as exc:
            raise LLMError(f"LLM network error: {exc.__class__.__name__}") from None
        if retry_without_thinking:
            continue
        if next_variant is None:
            raise LLMError("LLM returned an unexpected response shape (RuntimeError)")
        variant = next_variant


# --------------------------------------------------------------------------- connection test


def test_llm_connection(cfg: LLMConfig, *, timeout_s: float = 20.0) -> dict[str, Any]:
    """Send one tiny completion to verify the effective configuration.

    Never raises for provider/network failures and never returns the API key:
    `{"ok", "model", "latency_ms", "reply", "error"}`.
    """
    if not cfg.base_url or not cfg.model:
        return {
            "ok": False,
            "model": cfg.model or None,
            "latency_ms": None,
            "reply": None,
            "error": "LLM is not configured (base_url/model missing)",
        }
    if not cfg.api_key and not _is_local_endpoint(cfg.base_url):
        return {
            "ok": False,
            "model": cfg.model or None,
            "latency_ms": None,
            "reply": None,
            "error": "API key is required for non-local LLM endpoints (set an API key or use a local/private-LAN base_url)",
        }

    started = time.perf_counter()
    # Reasoning-capable models (e.g. doubao-seed-2.2-turbo) can spend a tiny budget entirely on
    # reasoning_content and return empty content. Start with enough room for a short answer and,
    # only when the error indicates reasoning-only/empty content, retry once with a larger budget.
    result: ChatResult | None = None
    for budget in (512, 2048):
        try:
            result = chat_completion(
                cfg,
                [{"role": "user", "content": "Reply with exactly: OK"}],
                timeout_s=timeout_s,
                temperature=0.0,
                max_tokens=budget,
            )
            break
        except LLMError as exc:
            detail = str(exc)
            lowered = detail.lower()
            reasoning_only = "reasoning_content" in lowered or ("reasoning" in lowered and "empty content" in lowered)
            if reasoning_only and budget != 2048:
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "model": cfg.model or None,
                "latency_ms": latency_ms,
                "reply": None,
                "error": _clean_detail(detail, cfg.api_key) or "LLM request failed",
            }
        except Exception as exc:  # defensive: never let a provider/URL quirk crash the endpoint
            latency_ms = int((time.perf_counter() - started) * 1000)
            message = _clean_detail(f"{exc.__class__.__name__}: {exc}", cfg.api_key)
            return {
                "ok": False,
                "model": cfg.model or None,
                "latency_ms": latency_ms,
                "reply": None,
                "error": message or f"LLM request failed ({exc.__class__.__name__})",
            }
    assert result is not None
    latency_ms = int((time.perf_counter() - started) * 1000)
    return {
        "ok": True,
        "model": result.model or cfg.model or None,
        "latency_ms": latency_ms,
        "reply": (result.content or "").strip()[:120],
        "error": None,
    }


# Despite the `test_` prefix this is a public API helper, not a pytest test.
test_llm_connection.__test__ = False  # type: ignore[attr-defined]
