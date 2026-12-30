"""Vision-capability preflight for the user's configured LLM.

No hardcoded model-name allowlist decides capability: one tiny real multimodal request
is sent through the existing OpenAI-compatible client (`chat_completion`) with a 32×32
pure red PNG (embedded as a data URL, generated locally with Pillow) and the prompt
"What is the dominant color of this image? Reply with one English word."

Result classification (`check_vision_support` never raises for probe failures and never
returns or logs the API key):

* reply contains "red" (case-insensitive) or "红"      -> supported=True
* HTTP 400/422 whose sanitized message mentions image /
  image_url / vision / multimodal / content / support   -> supported=False (definitive)
* HTTP 200 but reply does not mention red / 红          -> supported=False (heuristic:
                                                           the model likely did not see the image)
* missing config, 401/403/429/5xx, timeout, network,
  empty/reasoning-only after budget escalation          -> supported=None (cannot verify)

Only definitive True/False outcomes are cached in memory (TTL 600 s, keyed by normalized
base_url + model + sha256 of the API key), so repeated clicks / preflights do not keep
paying for probe requests. Transient failures are never cached.

This probe reflects the configured endpoint's real behaviour at probe time; the
text-reply heuristic cannot distinguish a model that truly saw the red image from one
that guessed "red" by chance, and a provider-side gateway may silently strip images.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import io
import re
import threading
import time
from typing import Any

from PIL import Image

from app.llm.client import (
    LLMConfig,
    LLMError,
    _clean_detail,
    _is_local_endpoint,
    chat_completion,
    normalize_base_url,
)

VISION_CACHE_TTL_S = 600.0
VISION_PROBE_TIMEOUT_S = 25.0
VISION_PROBE_BUDGETS = (256, 1024)
VISION_PROBE_TEXT = "What is the dominant color of this image? Reply with one English word."

_UNSUPPORTED_KEYWORDS = (
    "image",
    "image_url",
    "vision",
    "multimodal",
    "multi-modal",
    "content",
    "not support",
    "unsupported",
    "support",
)
_HTTP_400_422_RE = re.compile(r"LLM HTTP (400|422)\b", re.IGNORECASE)
_DATA_URL_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")

_CACHE_LOCK = threading.Lock()
_VISION_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


# --------------------------------------------------------------------------- probe image / messages


@functools.lru_cache(maxsize=1)
def probe_image_data_url() -> str:
    """Tiny 32×32 solid pure red (#FF0000) PNG as a data URL (built locally, no network)."""
    image = Image.new("RGB", (32, 32), (255, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def build_image_message(text: str, data_url: str, *, role: str = "user") -> dict[str, Any]:
    """OpenAI-compatible multimodal chat message: a text part followed by the image part."""
    return {
        "role": role,
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": data_url}},
        ],
    }


def build_vision_probe_messages() -> list[dict[str, Any]]:
    """The single deterministic multimodal probe message used by the vision check."""
    return [build_image_message(VISION_PROBE_TEXT, probe_image_data_url())]


# --------------------------------------------------------------------------- cache helpers


def clear_vision_cache() -> None:
    """Drop all cached probe results (tests, or after LLM settings are updated)."""
    with _CACHE_LOCK:
        _VISION_CACHE.clear()


def _cache_key(cfg: LLMConfig) -> str:
    """Normalized base_url + model + sha256(api key) — never stores the raw key."""
    key_digest = hashlib.sha256((cfg.api_key or "").encode("utf-8")).hexdigest()[:24]
    return "|".join((normalize_base_url(cfg.base_url), (cfg.model or "").strip(), key_digest))


def _cache_get(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _VISION_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _VISION_CACHE.pop(key, None)
            return None
        result = dict(value)
        result["cached"] = True
        return result


def _cache_put(key: str, value: dict[str, Any]) -> None:
    """Cache definitive True/False outcomes only; transient None results are never cached."""
    if value.get("supported") not in (True, False):
        return
    stored = dict(value)
    stored["cached"] = False
    now = time.monotonic()
    with _CACHE_LOCK:
        for stale_key in [k for k, (expires_at, _v) in _VISION_CACHE.items() if expires_at <= now]:
            _VISION_CACHE.pop(stale_key, None)
        _VISION_CACHE[key] = (now + VISION_CACHE_TTL_S, stored)


# --------------------------------------------------------------------------- helpers


def endpoint_ready_for_probe(cfg: LLMConfig) -> bool:
    """True when base_url + model (+ key for remote endpoints) allow a real probe.

    Unlike ``LLMConfig.configured()`` this ignores ``mode`` so the vision check can tell
    the truth about the configured model even while generation runs in ``cache`` mode.
    """
    if not cfg.base_url or not (cfg.model or "").strip():
        return False
    return bool(cfg.api_key) or _is_local_endpoint(cfg.base_url)


def _result(
    cfg: LLMConfig,
    *,
    supported: bool | None,
    configured: bool,
    model: str | None = None,
    reason: str | None = None,
    latency_ms: int | None = None,
    cached: bool = False,
) -> dict[str, Any]:
    resolved_model = (model or "").strip() if isinstance(model, str) else ""
    if not resolved_model:
        resolved_model = (cfg.model or "").strip() if isinstance(cfg.model, str) else ""
    return {
        "supported": supported,
        "configured": configured,
        "mode": cfg.mode,
        "model": resolved_model or None,
        "reason": reason,
        "latency_ms": latency_ms,
        "cached": cached,
    }


def _sanitize_detail(text: Any, api_key: str | None, *, limit: int = 300) -> str:
    """Redact the API key, collapse whitespace, cap length and strip inline image data URLs."""
    cleaned = _clean_detail(text, api_key, limit=limit)
    return _DATA_URL_RE.sub("<image_data_url>", cleaned)


def _reasoning_only(detail: str) -> bool:
    lowered = (detail or "").lower()
    return "only reasoning_content" in lowered or ("reasoning" in lowered and "empty content" in lowered)


def _mentions_red(content: str) -> bool:
    lowered = (content or "").lower()
    return "red" in lowered or "红" in (content or "")


def _mentions_unsupported_vision(detail: str) -> bool:
    lowered = (detail or "").lower()
    return any(word in lowered for word in _UNSUPPORTED_KEYWORDS)


def _classify_probe_error(
    detail: str,
    cfg: LLMConfig,
    model_name: str | None,
    latency_ms: int,
) -> dict[str, Any]:
    """Map a sanitized LLMError string to a probe result (False only for definitive 400/422)."""
    if _HTTP_400_422_RE.search(detail) and _mentions_unsupported_vision(detail):
        return _result(
            cfg,
            supported=False,
            configured=True,
            model=model_name,
            reason=f"模型不支持图片输入：{detail}",
            latency_ms=latency_ms,
        )
    return _result(
        cfg,
        supported=None,
        configured=True,
        model=model_name,
        reason=f"无法完成视觉能力检查：{detail}",
        latency_ms=latency_ms,
    )


# --------------------------------------------------------------------------- public API


def check_vision_support(cfg: LLMConfig, *, timeout_s: float = VISION_PROBE_TIMEOUT_S) -> dict[str, Any]:
    """Probe whether the configured LLM can actually understand an image.

    Returns ``{"supported", "configured", "mode", "model", "reason", "latency_ms", "cached"}``.
    Never raises for provider/network/config failures and never includes the API key.
    """
    model_name = (cfg.model or "").strip() if isinstance(cfg.model, str) else ""
    model_name = model_name or None

    # ---- configuration preconditions (no network) --------------------------
    if not cfg.base_url or not model_name:
        if not cfg.base_url and not model_name:
            missing = "缺少 Base URL 与模型名称"
        elif not cfg.base_url:
            missing = "缺少 Base URL"
        else:
            missing = "缺少模型名称"
        return _result(
            cfg,
            supported=None,
            configured=False,
            model=model_name,
            reason=f"未配置 LLM：{missing}，请在「设置 → 模型」中填写",
            latency_ms=None,
        )
    if not cfg.api_key and not _is_local_endpoint(cfg.base_url):
        return _result(
            cfg,
            supported=None,
            configured=False,
            model=model_name,
            reason="未配置 LLM API Key：远程端点需要 API Key，请在「设置 → 模型」中填写（本地/内网端点可留空）",
            latency_ms=None,
        )

    # ---- cache (the probe itself is independent of generation mode) ---------
    key = _cache_key(cfg)
    hit = _cache_get(key)
    if hit is not None:
        hit["mode"] = cfg.mode  # mode is reported per call, never baked into the cache
        return hit

    started = time.perf_counter()
    messages = build_vision_probe_messages()
    result = None
    for budget in VISION_PROBE_BUDGETS:
        try:
            result = chat_completion(
                cfg,
                messages,
                timeout_s=timeout_s,
                temperature=0.0,
                max_tokens=budget,
            )
            break
        except LLMError as exc:
            detail = _sanitize_detail(str(exc), cfg.api_key) or "LLM request failed"
            if _reasoning_only(detail) and budget != VISION_PROBE_BUDGETS[-1]:
                # Reasoning-capable models can spend a tiny budget entirely on hidden
                # reasoning_content; retry once with a larger completion budget.
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            outcome = _classify_probe_error(detail, cfg, model_name, latency_ms)
            _cache_put(key, outcome)
            return outcome
        except Exception as exc:  # noqa: BLE001 - defensive: never crash the endpoint
            detail = _sanitize_detail(f"{exc.__class__.__name__}: {exc}", cfg.api_key) or "LLM request failed"
            latency_ms = int((time.perf_counter() - started) * 1000)
            return _result(
                cfg,
                supported=None,
                configured=True,
                model=model_name,
                reason=f"无法完成视觉能力检查：{detail}",
                latency_ms=latency_ms,
            )

    latency_ms = int((time.perf_counter() - started) * 1000)
    content = (result.content or "").strip() if result is not None else ""
    returned_model = (
        result.model.strip()
        if result is not None and isinstance(result.model, str) and result.model.strip()
        else model_name
    )
    if _mentions_red(content):
        outcome = _result(
            cfg,
            supported=True,
            configured=True,
            model=returned_model,
            reason=None,
            latency_ms=latency_ms,
        )
    else:
        outcome = _result(
            cfg,
            supported=False,
            configured=True,
            model=returned_model,
            reason="模型未能识别测试图片颜色，疑似不支持视觉输入",
            latency_ms=latency_ms,
        )
    _cache_put(key, outcome)
    return outcome


def ensure_vision_support(cfg: LLMConfig, *, timeout_s: float = VISION_PROBE_TIMEOUT_S) -> dict[str, Any]:
    """Preflight helper for generation routes: returns the check dict (never raises)."""
    return check_vision_support(cfg, timeout_s=timeout_s)
