from __future__ import annotations

import json

import httpx
import pytest

from app.llm import client as llm_client
from app.llm.client import (
    ChatResult,
    LLMConfig,
    LLMError,
    chat_completion,
    completion_url,
    llm_settings_view,
    load_llm_config,
    mask_api_key,
    normalize_base_url,
    should_disable_thinking,
    stream_chat_completion,
    test_llm_connection,
)

_REAL_HTTPX_CLIENT = httpx.Client
MESSAGES = [{"role": "user", "content": "hi"}]


# --------------------------------------------------------------------------- helpers


def _cfg(
    base_url: str = "https://api.example.com/v1",
    model: str = "demo-model",
    api_key: str = "sk-test-key",
    *,
    mode: str = "auto",
    source: str = "env",
) -> LLMConfig:
    return LLMConfig(mode=mode, base_url=base_url, model=model, api_key=api_key, source=source)


def _patch_transport(monkeypatch, handler) -> None:
    """Route httpx.Client(...) created inside app.llm.client through an httpx.MockTransport."""

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(llm_client.httpx, "Client", factory)


def _json_response(payload, status: int = 200) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "application/json"}, json=payload)


def _completion(content: str = "hello", *, model: str = "demo-model") -> dict:
    return {"model": model, "choices": [{"message": {"role": "assistant", "content": content}}]}


def _sse_response(body: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, content=body.encode("utf-8"))


# --------------------------------------------------------------------------- URL helpers


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.deepseek.com", "https://api.deepseek.com/chat/completions"),
        ("https://api.deepseek.com/", "https://api.deepseek.com/chat/completions"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1/", "https://api.deepseek.com/v1/chat/completions"),
        ("  https://api.deepseek.com/v1/  ", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1/chat/completions", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1/chat/completions/", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1/Chat/Completions", "https://api.deepseek.com/v1/Chat/Completions"),
        ("http://localhost:11434/v1", "http://localhost:11434/v1/chat/completions"),
        (
            "http://localhost:11434/v1/chat/completions?api-version=2024-06-01",
            "http://localhost:11434/v1/chat/completions?api-version=2024-06-01",
        ),
        (
            "https://gateway.example.com/openai/v1?tenant=abc",
            "https://gateway.example.com/openai/v1/chat/completions?tenant=abc",
        ),
    ],
)
def test_completion_url_variants(raw, expected):
    assert completion_url(raw) == expected


def test_normalize_base_url_strips_whitespace_and_trailing_slashes():
    assert normalize_base_url("  https://api.deepseek.com/v1///  ") == "https://api.deepseek.com/v1"
    assert normalize_base_url("https://api.deepseek.com/v1/chat/completions/") == "https://api.deepseek.com/v1/chat/completions"
    assert normalize_base_url("") == ""
    assert normalize_base_url("   ") == ""


def test_mask_api_key_unchanged():
    assert mask_api_key("") is None
    assert mask_api_key("sk-secret-1234") == "****1234"
    assert mask_api_key("abc") == "****abc"


# --------------------------------------------------------------------------- local / remote detection


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:11434/v1",
        "http://127.8.9.10:8080/v1",
        "http://localhost:11434/v1",
        "http://LOCALHOST:11434/v1",
        "http://192.168.1.50:8000/v1",
        "http://10.0.0.5:8000/v1",
        "http://172.16.0.9:8000/v1",
        "http://172.31.255.1:8000/v1",
        "http://[::1]:11434/v1",
        "http://host.docker.internal:11434/v1",
        "http://0.0.0.0:11434/v1",
    ],
)
def test_local_and_private_lan_endpoints_configured_without_key(base_url):
    cfg = LLMConfig(mode="auto", base_url=base_url, model="qwen", api_key="", source="db")
    assert cfg.configured() is True


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com/v1",
        "https://api.deepseek.com",
        "https://api.example.com/v1",
        "http://8.8.8.8:8000/v1",
        "http://172.32.0.1:8000/v1",
        "http://172.15.0.1:8000/v1",
        "http://192.169.1.1:8000/v1",
        "http://localhost.evil.example.com/v1",
        "http://127.0.0.1.evil.example.com/v1",
    ],
)
def test_remote_endpoints_require_api_key(base_url):
    cfg = LLMConfig(mode="auto", base_url=base_url, model="m", api_key="", source="db")
    assert cfg.configured() is False


def test_configured_respects_mode_and_missing_fields():
    assert LLMConfig(mode="cache", base_url="http://127.0.0.1:11434/v1", model="m", api_key="", source="db").configured() is False
    assert LLMConfig(mode="auto", base_url="", model="m", api_key="k", source="db").configured() is False
    assert LLMConfig(mode="auto", base_url="https://api.example.com/v1", model="", api_key="k", source="db").configured() is False
    assert LLMConfig(mode="auto", base_url="https://api.example.com/v1", model="m", api_key="k", source="db").configured() is True


def test_load_llm_config_normalizes_base_url(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "  https://api.deepseek.com/v1/chat/completions/  ")
    monkeypatch.setenv("LLM_MODEL", "  deepseek-chat  ")
    monkeypatch.setenv("LLM_API_KEY", "  sk-secret-9876  ")
    from app.config import get_settings
    from app.storage import init_db

    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    cfg = load_llm_config(settings, settings.db_path)
    assert cfg.base_url == "https://api.deepseek.com/v1/chat/completions"
    assert cfg.model == "deepseek-chat"
    assert cfg.api_key == "sk-secret-9876"
    assert completion_url(cfg.base_url) == "https://api.deepseek.com/v1/chat/completions"
    view = llm_settings_view(settings, settings.db_path)
    assert view["base_url"] == "https://api.deepseek.com/v1/chat/completions"
    assert view["api_key_hint"] == "****9876"
    assert "sk-secret-9876" not in json.dumps(view)


# --------------------------------------------------------------------------- non-streaming


def test_chat_completion_plain_string_content(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["headers"] = {key.lower(): value for key, value in request.headers.items()}
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return _json_response(
            {
                "model": "demo-model-2026",
                "choices": [{"message": {"role": "assistant", "content": "hello world"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            }
        )

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(), MESSAGES, timeout_s=5.0, temperature=0.3, max_tokens=123)

    assert result == ChatResult(
        content="hello world",
        model="demo-model-2026",
        usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    )
    assert seen["url"] == "https://api.example.com/v1/chat/completions"
    assert seen["method"] == "POST"
    assert seen["headers"]["content-type"] == "application/json"
    assert seen["headers"]["accept"] == "application/json"
    assert seen["headers"]["user-agent"] == "virtual-path-ai-fab/0.1"
    assert seen["headers"]["authorization"] == "Bearer sk-test-key"
    assert seen["body"] == {
        "model": "demo-model",
        "messages": MESSAGES,
        "temperature": 0.3,
        "max_tokens": 123,
        "stream": False,
    }


def test_chat_completion_accepts_full_endpoint_url_without_double_append(monkeypatch):
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return _json_response(_completion("ok"))

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(base_url="https://api.deepseek.com/v1/chat/completions/"), MESSAGES, timeout_s=5.0)
    assert result.content == "ok"
    assert result.model == "demo-model"
    assert result.usage is None
    assert urls == ["https://api.deepseek.com/v1/chat/completions"]


def test_local_endpoint_sends_no_authorization_header(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return _json_response(_completion("local ok", model="llama3"))

    _patch_transport(monkeypatch, handler)
    result = chat_completion(
        _cfg(base_url="http://127.0.0.1:11434/v1", model="llama3", api_key=""),
        MESSAGES,
        timeout_s=5.0,
    )
    assert result.content == "local ok"
    assert seen["auth"] is None
    assert seen["url"] == "http://127.0.0.1:11434/v1/chat/completions"


@pytest.mark.parametrize(
    ("choice", "expected"),
    [
        ({"message": {"content": "plain"}}, "plain"),
        (
            {"message": {"content": [{"type": "text", "text": "part1 "}, {"text": "part2"}, "part3"]}},
            "part1 part2part3",
        ),
        ({"message": {"content": [{"type": "text", "text": "only"}]}}, "only"),
        ({"text": "legacy completion"}, "legacy completion"),
        ({"message": {"content": None}, "text": "legacy fallback"}, "legacy fallback"),
        ({"message": {"content": "   "}, "text": "legacy after blank"}, "legacy after blank"),
    ],
)
def test_chat_completion_content_variants(monkeypatch, choice, expected):
    _patch_transport(monkeypatch, lambda request: _json_response({"choices": [choice]}))
    result = chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert result.content == expected
    assert result.model == "demo-model"
    assert result.usage is None


@pytest.mark.parametrize("reasoning_key", ["reasoning_content", "reasoning"])
def test_chat_completion_ignores_reasoning_when_content_present(monkeypatch, reasoning_key):
    payload = {
        "model": "deepseek-reasoner",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    reasoning_key: "SECRET CHAIN OF THOUGHT",
                    "content": "final answer",
                }
            }
        ],
    }
    _patch_transport(monkeypatch, lambda request: _json_response(payload))
    result = chat_completion(_cfg(model="deepseek-reasoner"), MESSAGES, timeout_s=5.0)
    assert result.content == "final answer"
    assert "SECRET" not in result.content
    assert result.model == "deepseek-reasoner"


def test_chat_completion_reasoning_only_raises_helpful_error(monkeypatch):
    payload = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "reasoning_content": "thinking forever...",
                    "content": "",
                }
            }
        ]
    }
    _patch_transport(monkeypatch, lambda request: _json_response(payload))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(model="deepseek-reasoner"), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "LLM returned an unexpected response shape (ValueError)" in message
    assert "reasoning_content" in message
    assert "max_tokens" in message
    assert "thinking forever" not in message


def test_chat_completion_empty_content_error(monkeypatch):
    _patch_transport(monkeypatch, lambda request: _json_response({"choices": [{"message": {"content": "   "}}]}))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert "empty content" in str(excinfo.value)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"error": {"message": "quota exhausted for project", "code": "insufficient_quota", "type": "insufficient_quota"}},
            "quota exhausted for project",
        ),
        ({"error": "plain provider failure"}, "plain provider failure"),
        ({"error": {"code": "invalid_api_key", "type": "authentication_error"}}, "invalid_api_key"),
    ],
)
def test_chat_completion_200_error_object_raises_provider_message(monkeypatch, payload, expected):
    _patch_transport(monkeypatch, lambda request: _json_response(payload))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert expected in message
    assert "unexpected response shape" not in message


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"error": {"message": "provider says nope", "code": "invalid_request_error", "type": "invalid_request_error"}},
            "provider says nope",
        ),
        ({"error": "string error detail"}, "string error detail"),
        ({"message": "top-level message error"}, "top-level message error"),
        ({"msg": "top-level msg error"}, "top-level msg error"),
    ],
)
def test_http_error_body_shapes(monkeypatch, body, expected):
    _patch_transport(monkeypatch, lambda request: _json_response(body, status=400))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert message.startswith("LLM HTTP 400: ")
    assert expected in message


def test_http_error_body_redacts_api_key(monkeypatch):
    key = "sk-super-secret-key-1234"
    body = {"error": {"message": f"Invalid API key {key} provided", "code": "invalid_api_key"}}
    _patch_transport(monkeypatch, lambda request: _json_response(body, status=401))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(api_key=key), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert message.startswith("LLM HTTP 401: ")
    assert "Invalid API key" in message
    assert key not in message
    assert "***" in message


def test_http_error_plain_text_truncation_and_format(monkeypatch):
    _patch_transport(monkeypatch, lambda request: httpx.Response(401, text="denied: " + "x" * 600))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert message.startswith("LLM HTTP 401: denied: ")
    assert len(message) <= len("LLM HTTP 401: ") + 300


def test_http_error_200_style_error_redacts_api_key_and_collapses_newlines(monkeypatch):
    key = "sk-json-secret-5678"
    body = {"error": {"message": f"line one\nline two with key {key}\nline three"}}
    _patch_transport(monkeypatch, lambda request: _json_response(body, status=400))
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(api_key=key), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "\n" not in message
    assert key not in message
    assert "line one line two with key *** line three" == message.split(": ", 1)[1]


def test_chat_completion_timeout_and_network_errors(monkeypatch):
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _patch_transport(monkeypatch, timeout)
    with pytest.raises(LLMError, match="LLM request timed out after 5s"):
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused for sk-test-key", request=request)

    _patch_transport(monkeypatch, network)
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert str(excinfo.value) == "LLM network error: ConnectError"
    assert "sk-test-key" not in str(excinfo.value)


# --------------------------------------------------------------------------- compatibility ladder


def test_compat_ladder_retries_max_tokens_with_max_completion_tokens(monkeypatch):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            return _json_response(
                {
                    "error": {
                        "message": "Unsupported parameter: 'max_tokens' is not supported with this model. "
                        "Use 'max_completion_tokens' instead.",
                        "type": "invalid_request_error",
                        "param": "max_tokens",
                        "code": "unsupported_parameter",
                    }
                },
                status=400,
            )
        return _json_response(_completion("ok", model="gpt-5"))

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(model="gpt-5"), MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=200)

    assert result.content == "ok"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 200 and calls[0]["temperature"] == 0.2
    assert calls[1]["max_completion_tokens"] == 200
    assert "max_tokens" not in calls[1]
    assert calls[1]["temperature"] == 0.2
    assert calls[1]["model"] == "gpt-5"
    assert calls[1]["messages"] == MESSAGES
    assert calls[1]["stream"] is False


def test_compat_ladder_retries_temperature_rejection(monkeypatch):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            return _json_response(
                {
                    "error": {
                        "message": "Unsupported value: 'temperature' does not support 0.2 with this model. "
                        "Only the default (1) value is supported.",
                        "type": "invalid_request_error",
                        "param": "temperature",
                        "code": "unsupported_value",
                    }
                },
                status=400,
            )
        return _json_response(_completion("ok after temperature"))

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(model="o3"), MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=64)

    assert result.content == "ok after temperature"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 64 and calls[0]["temperature"] == 0.2
    assert "temperature" not in calls[1]
    assert calls[1]["max_completion_tokens"] == 64


def test_compat_ladder_422_with_both_params_referenced(monkeypatch):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        if len(calls) == 1:
            return _json_response({"detail": "max_tokens and temperature are not supported for this model"}, status=422)
        return _json_response(_completion("ok"))

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(), MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=64)

    assert result.content == "ok"
    assert len(calls) == 2
    assert "temperature" not in calls[1]
    assert "max_tokens" not in calls[1]
    assert calls[1]["max_completion_tokens"] == 64


def test_compat_ladder_never_retries_more_than_three_times(monkeypatch):
    calls: list[dict] = []
    errors = [
        "max_tokens is not supported",
        "temperature is not supported",
        "max_completion_tokens is not supported",
        "still rejected",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        index = len(calls) - 1
        return _json_response({"error": {"message": errors[min(index, len(errors) - 1)]}}, status=400)

    _patch_transport(monkeypatch, handler)
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=50)

    assert str(excinfo.value) == "LLM HTTP 400: still rejected"
    assert len(calls) == 4
    assert calls[0]["max_tokens"] == 50 and calls[0]["temperature"] == 0.2
    assert calls[1]["max_completion_tokens"] == 50
    assert calls[1]["temperature"] == 0.2 and "max_tokens" not in calls[1]
    assert calls[2]["max_completion_tokens"] == 50 and "temperature" not in calls[2]
    assert "max_tokens" not in calls[3]
    assert "max_completion_tokens" not in calls[3]
    assert "temperature" not in calls[3]


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_compat_ladder_does_not_retry_non_parameter_errors(monkeypatch, status):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        return _json_response({"error": {"message": "temperature and max_tokens rejected by gateway"}}, status=status)

    _patch_transport(monkeypatch, handler)
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert len(calls) == 1
    assert str(excinfo.value).startswith(f"LLM HTTP {status}: ")
    assert "temperature and max_tokens rejected by gateway" in str(excinfo.value)


def test_compat_ladder_does_not_retry_unrelated_400(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _json_response({"error": {"message": "model foo does not exist"}}, status=400)

    _patch_transport(monkeypatch, handler)
    with pytest.raises(LLMError) as excinfo:
        chat_completion(_cfg(model="foo"), MESSAGES, timeout_s=5.0)
    assert len(calls) == 1
    assert str(excinfo.value) == "LLM HTTP 400: model foo does not exist"


def test_stream_compat_ladder_retries_after_inspecting_400_body(monkeypatch):
    calls: list[dict] = []
    responses: list[httpx.Response] = []
    sse = 'data: {"model":"gpt-5","choices":[{"delta":{"content":"stream ok"}}]}\n\ndata: [DONE]\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            response = _json_response(
                {
                    "error": {
                        "message": "Unsupported parameter: max_tokens. Use max_completion_tokens instead.",
                        "param": "max_tokens",
                        "code": "unsupported_parameter",
                    }
                },
                status=400,
            )
        else:
            response = _sse_response(sse)
        responses.append(response)
        return response

    _patch_transport(monkeypatch, handler)
    deltas: list[str] = []
    result = stream_chat_completion(
        _cfg(model="gpt-5"),
        MESSAGES,
        timeout_s=5.0,
        temperature=0.2,
        max_tokens=200,
        on_delta=deltas.append,
    )

    assert result.content == "stream ok"
    assert deltas == ["stream ok"]
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 200 and calls[0]["temperature"] == 0.2 and calls[0]["stream"] is True
    assert calls[1]["max_completion_tokens"] == 200
    assert "max_tokens" not in calls[1]
    assert calls[1]["temperature"] == 0.2 and calls[1]["stream"] is True
    assert all(response.is_closed for response in responses)


def test_stream_does_not_retry_401_even_if_body_mentions_params(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _json_response({"error": {"message": "invalid api key; max_tokens temperature rejected"}}, status=401)

    _patch_transport(monkeypatch, handler)
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert len(calls) == 1
    assert str(excinfo.value).startswith("LLM HTTP 401: ")


# --------------------------------------------------------------------------- streaming parser


def test_stream_standard_sse_chunks(monkeypatch):
    sse = "".join(
        [
            'data: {"model":"deepseek-reasoner","choices":[{"delta":{"role":"assistant","content":""}}]}\n\n',
            'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"private thinking"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"from build123d "}}]}\n\n',
            'data: {"choices":[]}\n\n',
            'data: {"choices":[{"delta":{"content":"import *\\n"}}]}\n\n',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            'data: {"choices":[],"usage":{"total_tokens":42}}\n\n',
            "data: [DONE]\n\n",
            'data: {"choices":[{"delta":{"content":"IGNORED AFTER DONE"}}]}\n\n',
        ]
    )
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        seen["accept"] = request.headers.get("accept")
        seen["auth"] = request.headers.get("authorization")
        return _sse_response(sse)

    _patch_transport(monkeypatch, handler)
    deltas: list[str] = []
    result = stream_chat_completion(
        _cfg(model="deepseek-reasoner"),
        MESSAGES,
        timeout_s=5.0,
        on_delta=deltas.append,
    )

    assert deltas == ["from build123d ", "import *\n"]
    assert result.content == "from build123d import *\n"
    assert result.model == "deepseek-reasoner"
    assert result.usage is None
    assert seen["body"]["stream"] is True
    assert seen["body"]["model"] == "deepseek-reasoner"
    assert seen["accept"] == "text/event-stream"
    assert seen["auth"] == "Bearer sk-test-key"


def test_stream_sse_parser_edge_cases(monkeypatch):
    sse = (
        "\ufeff: keep-alive comment\r\n"
        "\r\n"
        "event: message\r\n"
        "id: 1\r\n"
        "retry: 1500\r\n"
        'data:{"choices":[{"delta":{"content":"Hel"}}]}\r\n'
        "\r\n"
        "data: ping\r\n"
        "\r\n"
        'data: {"choices":\r\n'
        'data: [{"delta":{"content":"lo "}}]}\r\n'
        "\r\n"
        ": another comment\r\n"
        'data: {"choices":[{"delta":{"content":[{"type":"text","text":"wor"},{"text":"ld"},"!"]}}]}\r\n'
        "\r\n"
        'data: {"choices":[{"delta":{"content":null}}],"usage":{"total_tokens":9}}\r\n'
        "\r\n"
        'data: {"choices":[{"text":" legacy"}]}\n'
        "\n"
        'data: {"choices":[{"delta":null,"message":{"role":"assistant","content":" whole"}}]}\n'
        "\n"
        'data: {"choices":[{"delta":{"content":" tail"}}]}'
    )
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)

    assert result.content == "Hello world! legacy whole tail"
    assert deltas == ["Hel", "lo ", "world!", " legacy", " whole", " tail"]
    assert result.model == "demo-model"
    assert result.usage is None


def test_stream_message_content_fallback_dedup(monkeypatch):
    sse = (
        'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
        'data: {"choices":[{"delta":null,"message":{"content":"Hello world"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)
    assert result.content == "Hello world"
    assert deltas == ["Hello ", "world"]


def test_stream_single_chunk_whole_message_content(monkeypatch):
    sse = 'data: {"choices":[{"message":{"role":"assistant","content":"whole answer"}}]}\n\n'
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)
    assert result.content == "whole answer"
    assert deltas == ["whole answer"]


def test_stream_event_error_raises_provider_message(monkeypatch):
    sse = 'event: error\ndata: {"error":{"message":"upstream overloaded","type":"server_error"}}\n\n'
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "upstream overloaded" in message
    assert "unexpected response shape" not in message


def test_stream_event_error_plain_text(monkeypatch):
    sse = "event: error\ndata: rate limited, slow down\n\n"
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert "rate limited, slow down" in str(excinfo.value)


@pytest.mark.parametrize(
    ("chunk", "expected"),
    [
        ({"error": {"message": "rate limit exceeded", "code": "rate_limit_exceeded"}}, "rate limit exceeded"),
        ({"error": "plain stream error"}, "plain stream error"),
    ],
)
def test_stream_json_error_chunk_raises(monkeypatch, chunk, expected):
    sse = "data: " + json.dumps(chunk) + "\n\n"
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert expected in message
    assert "unexpected response shape" not in message


def test_stream_json_error_chunk_redacts_api_key(monkeypatch):
    key = "sk-stream-secret-4321"
    chunk = {"error": {"message": f"token {key} is revoked"}}
    sse = 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\ndata: ' + json.dumps(chunk) + "\n\n"
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(api_key=key), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "is revoked" in message
    assert key not in message
    assert "***" in message


def test_stream_handles_non_sse_json_completion(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        return _json_response(
            {
                "model": "fallback-model",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "whole json answer"}],
                        }
                    }
                ],
            }
        )

    _patch_transport(monkeypatch, handler)
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)
    assert deltas == ["whole json answer"]
    assert result.content == "whole json answer"
    assert result.model == "fallback-model"
    assert result.usage is None


def test_stream_handles_plain_text_json_completion(monkeypatch):
    payload = {"choices": [{"message": {"content": "plain json answer"}}]}
    _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/plain; charset=utf-8"},
            content=json.dumps(payload).encode("utf-8"),
        ),
    )
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)
    assert result.content == "plain json answer"
    assert deltas == ["plain json answer"]


def test_stream_sse_content_type_but_json_body_completion(monkeypatch):
    payload = {"model": "mislabeled", "choices": [{"message": {"content": "json under sse header"}}]}
    _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=json.dumps(payload).encode("utf-8"),
        ),
    )
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=deltas.append)
    assert result.content == "json under sse header"
    assert deltas == ["json under sse header"]
    assert result.model == "mislabeled"


def test_stream_sse_content_type_but_json_error_body(monkeypatch):
    payload = {"error": {"message": "bad gateway upstream"}}
    _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=json.dumps(payload).encode("utf-8"),
        ),
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert "bad gateway upstream" in str(excinfo.value)


def test_stream_non_json_non_sse_body_raises_redacted_preview(monkeypatch):
    key = "sk-stream-secret-key"
    body = f"<html><body>Bad Gateway for key {key} on upstream proxy</body></html>"
    _patch_transport(
        monkeypatch,
        lambda request: httpx.Response(200, headers={"content-type": "text/html"}, text=body),
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(api_key=key), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "non-JSON response" in message
    assert "Bad Gateway" in message
    assert key not in message
    assert "***" in message
    assert len(message) < 250


def test_stream_callback_exception_is_ignored(monkeypatch):
    sse = (
        'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"b"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    seen: list[str] = []

    def bad_listener(chunk: str) -> None:
        seen.append(chunk)
        raise RuntimeError("listener exploded")

    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0, on_delta=bad_listener)
    assert result.content == "ab"
    assert seen == ["a", "b"]


@pytest.mark.parametrize(
    "body",
    [
        "",
        ": ping\n\n",
        "data: [DONE]\n\n",
        'data: {"choices":[]}\n\ndata: [DONE]\n\n',
        'data: {"choices":[{"delta":{"content":""}}]}\n\ndata: [DONE]\n\n',
    ],
)
def test_stream_with_no_content_raises(monkeypatch, body):
    _patch_transport(monkeypatch, lambda request: _sse_response(body))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert "empty content" in str(excinfo.value)


def test_stream_reasoning_only_raises_helpful_error(monkeypatch):
    sse = 'data: {"choices":[{"delta":{"reasoning_content":"deep thoughts"}}]}\n\ndata: [DONE]\n\n'
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(model="deepseek-reasoner"), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "LLM returned an unexpected response shape (ValueError)" in message
    assert "reasoning_content" in message
    assert "max_tokens" in message
    assert "deep thoughts" not in message


def test_stream_malformed_json_chunk_raises(monkeypatch):
    key = "sk-malformed-secret"
    sse = 'data: {"choices":[{"delta":{"content":"broken"}},"key":"' + key + '"\n\ndata: [DONE]\n\n'
    _patch_transport(monkeypatch, lambda request: _sse_response(sse))
    with pytest.raises(LLMError) as excinfo:
        stream_chat_completion(_cfg(api_key=key), MESSAGES, timeout_s=5.0)
    message = str(excinfo.value)
    assert "LLM returned an unexpected response shape" in message
    assert "malformed JSON chunk" in message
    assert key not in message
    assert "***" in message


def test_stream_timeout_and_network_errors(monkeypatch):
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _patch_transport(monkeypatch, timeout)
    with pytest.raises(LLMError, match="LLM request timed out after 5s"):
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope", request=request)

    _patch_transport(monkeypatch, network)
    with pytest.raises(LLMError, match="LLM network error: ConnectError"):
        stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)


# --------------------------------------------------------------------------- test_llm_connection


def test_connection_success(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return _json_response({"model": "provider-model", "choices": [{"message": {"content": "  OK \n"}}]})

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(base_url="https://api.deepseek.com/v1", model="deepseek-chat", api_key="sk-conn-key")
    out = test_llm_connection(cfg)

    assert set(out) == {"ok", "model", "latency_ms", "reply", "error"}
    assert out["ok"] is True
    assert out["model"] == "provider-model"
    assert isinstance(out["latency_ms"], int) and out["latency_ms"] >= 0
    assert out["reply"] == "OK"
    assert out["error"] is None
    assert seen["url"] == "https://api.deepseek.com/v1/chat/completions"
    assert seen["body"]["model"] == "deepseek-chat"
    assert seen["body"]["messages"] == [{"role": "user", "content": "Reply with exactly: OK"}]
    assert seen["body"]["max_tokens"] == 512
    assert seen["body"]["temperature"] == 0.0
    assert seen["body"]["stream"] is False


def test_connection_retries_reasoning_only_with_larger_budget(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(int(body["max_tokens"]))
        if len(calls) == 1:
            # Reasoning-only reply: empty content, only reasoning_content (like Doubao with a small budget).
            return _json_response({"model": "demo-model", "choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "thinking..."}}]})
        return _json_response({"model": "demo-model", "choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    _patch_transport(monkeypatch, handler)
    out = test_llm_connection(_cfg())

    assert calls == [512, 2048]
    assert out["ok"] is True and out["reply"] == "OK" and out["error"] is None


def test_connection_does_not_retry_auth_failures(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _json_response({"error": {"message": "invalid api key"}}, status=401)

    _patch_transport(monkeypatch, handler)
    out = test_llm_connection(_cfg())

    assert calls == [1]
    assert out["ok"] is False and out["error"].startswith("LLM HTTP 401:")


def test_connection_failure_returns_sanitized_error(monkeypatch):
    key = "sk-conn-secret-key"
    _patch_transport(
        monkeypatch,
        lambda request: _json_response({"error": {"message": f"invalid api key {key}"}}, status=401),
    )
    out = test_llm_connection(_cfg(api_key=key))

    assert out["ok"] is False
    assert out["model"] == "demo-model"
    assert out["reply"] is None
    assert isinstance(out["latency_ms"], int) and out["latency_ms"] >= 0
    assert out["error"].startswith("LLM HTTP 401: ")
    assert "invalid api key" in out["error"]
    assert key not in out["error"]
    assert "***" in out["error"]


def test_connection_timeout_returns_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("boom", request=request)

    _patch_transport(monkeypatch, handler)
    out = test_llm_connection(_cfg(), timeout_s=3.0)
    assert out["ok"] is False
    assert out["reply"] is None
    assert isinstance(out["latency_ms"], int) and out["latency_ms"] >= 0
    assert "LLM request timed out after 3s" in out["error"]


def test_connection_missing_config_and_remote_without_key_do_not_call_network(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network must not be called")

    _patch_transport(monkeypatch, handler)
    cases = [
        (_cfg(base_url="", model="m", api_key="k"), "m"),
        (_cfg(base_url="https://api.example.com/v1", model="", api_key="k"), None),
        (_cfg(base_url="https://api.example.com/v1", model="m", api_key=""), "m"),
    ]
    for cfg, expected_model in cases:
        out = test_llm_connection(cfg)
        assert out["ok"] is False
        assert out["model"] == expected_model
        assert out["latency_ms"] is None
        assert out["reply"] is None
        assert out["error"]
        assert "sk-" not in out["error"]


def test_connection_local_endpoint_needs_no_key(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return _json_response(_completion("OK"))

    _patch_transport(monkeypatch, handler)
    out = test_llm_connection(_cfg(base_url="http://192.168.1.20:11434/v1", model="qwen2.5", api_key=""))
    assert out["ok"] is True
    assert out["reply"] == "OK"
    assert out["error"] is None
    assert seen["url"] == "http://192.168.1.20:11434/v1/chat/completions"
    assert seen["auth"] is None


def test_connection_survives_compat_ladder(monkeypatch):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "max_tokens" in body:
            return _json_response({"error": {"message": "max_tokens is not supported, use max_completion_tokens"}}, status=400)
        return _json_response(_completion("OK"))

    _patch_transport(monkeypatch, handler)
    out = test_llm_connection(_cfg(model="gpt-5"))
    assert out["ok"] is True and out["reply"] == "OK"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 512
    assert calls[1]["max_completion_tokens"] == 512


# --------------------------------------------------------------------------- settings route


def test_settings_llm_test_uses_saved_config(client, monkeypatch):
    from app.routes import settings as settings_routes

    put = client.put(
        "/api/settings/llm",
        json={
            "mode": "auto",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-saved-key",
            "model": "saved-model",
        },
    )
    assert put.status_code == 200
    calls: list[LLMConfig] = []

    def fake_test(cfg, *, timeout_s=20.0):
        calls.append(cfg)
        return {"ok": True, "model": cfg.model, "latency_ms": 12, "reply": "OK", "error": None}

    monkeypatch.setattr(settings_routes, "test_llm_connection", fake_test)

    response = client.post("/api/settings/llm/test", json={})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "model": "saved-model", "latency_ms": 12, "reply": "OK", "error": None}
    cfg = calls[-1]
    assert cfg.base_url == "https://api.example.com/v1"
    assert cfg.model == "saved-model"
    assert cfg.api_key == "sk-saved-key"
    assert cfg.source == "db"

    # GET after the test is unchanged and never leaks the key.
    fetched = client.get("/api/settings/llm")
    assert fetched.status_code == 200
    assert fetched.json()["base_url"] == "https://api.example.com/v1"
    assert fetched.json()["model"] == "saved-model"
    assert fetched.json()["has_api_key"] is True
    assert "sk-saved-key" not in fetched.text


def test_settings_llm_test_overrides_without_persisting(client, monkeypatch):
    from app.routes import settings as settings_routes

    client.put(
        "/api/settings/llm",
        json={
            "mode": "auto",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-saved-key",
            "model": "saved-model",
        },
    )
    captured: list[LLMConfig] = []

    def fake_test(cfg, *, timeout_s=20.0):
        captured.append(cfg)
        return {"ok": True, "model": cfg.model, "latency_ms": 1, "reply": "OK", "error": None}

    monkeypatch.setattr(settings_routes, "test_llm_connection", fake_test)

    response = client.post(
        "/api/settings/llm/test",
        json={
            "base_url": " https://api.deepseek.com/v1/chat/completions/ ",
            "model": " deepseek-chat ",
            "api_key": " sk-temp-key ",
        },
    )
    assert response.status_code == 200
    assert response.json()["model"] == "deepseek-chat"
    cfg = captured[-1]
    assert cfg.base_url == "https://api.deepseek.com/v1/chat/completions"
    assert cfg.model == "deepseek-chat"
    assert cfg.api_key == "sk-temp-key"
    assert cfg.source == "db"
    assert "sk-temp-key" not in response.text

    fetched = client.get("/api/settings/llm")
    assert fetched.status_code == 200
    assert "sk-temp-key" not in fetched.text
    body = fetched.json()
    assert body["base_url"] == "https://api.example.com/v1"
    assert body["model"] == "saved-model"
    assert body["api_key_hint"] == "****-key"


def test_settings_llm_test_empty_fields_reuse_saved_config(client, monkeypatch):
    from app.routes import settings as settings_routes

    client.put(
        "/api/settings/llm",
        json={
            "mode": "auto",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-saved-key",
            "model": "saved-model",
        },
    )
    captured: list[LLMConfig] = []

    def fake_test(cfg, *, timeout_s=20.0):
        captured.append(cfg)
        return {"ok": False, "model": cfg.model, "latency_ms": 5, "reply": None, "error": "LLM HTTP 401: nope"}

    monkeypatch.setattr(settings_routes, "test_llm_connection", fake_test)

    response = client.post("/api/settings/llm/test", json={"base_url": "", "model": "", "api_key": ""})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    cfg = captured[-1]
    assert (cfg.base_url, cfg.model, cfg.api_key) == ("https://api.example.com/v1", "saved-model", "sk-saved-key")

    response = client.post(
        "/api/settings/llm/test",
        json={"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5", "api_key": ""},
    )
    assert response.status_code == 200
    cfg = captured[-1]
    assert (cfg.base_url, cfg.model, cfg.api_key) == ("http://127.0.0.1:11434/v1", "qwen2.5", "sk-saved-key")

    view = client.get("/api/settings/llm").json()
    assert view["base_url"] == "https://api.example.com/v1"
    assert view["model"] == "saved-model"


def test_settings_llm_test_without_body_uses_saved_config(client, monkeypatch):
    from app.routes import settings as settings_routes

    captured: list[LLMConfig] = []

    def fake_test(cfg, *, timeout_s=20.0):
        captured.append(cfg)
        return {"ok": False, "model": cfg.model or None, "latency_ms": None, "reply": None, "error": "LLM is not configured"}

    monkeypatch.setattr(settings_routes, "test_llm_connection", fake_test)
    response = client.post("/api/settings/llm/test")
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert len(captured) == 1
    assert captured[0].base_url == ""
    assert captured[0].model == ""


def test_settings_llm_test_rejects_bad_base_url_shape(client, monkeypatch):
    from app.routes import settings as settings_routes

    called: list[LLMConfig] = []
    monkeypatch.setattr(settings_routes, "test_llm_connection", lambda cfg, **kwargs: called.append(cfg))
    response = client.post("/api/settings/llm/test", json={"base_url": "ftp://example.com/v1"})
    assert response.status_code == 422
    assert called == []


def test_settings_llm_test_end_to_end_with_chat_completion_monkeypatch(client, monkeypatch):
    from app.llm import client as client_mod

    captured: list[dict] = []

    def fake_chat(cfg, messages, **kwargs):
        captured.append({"cfg": cfg, "messages": messages, "kwargs": kwargs})
        return ChatResult(content="OK", model=cfg.model or "m")

    monkeypatch.setattr(client_mod, "chat_completion", fake_chat)
    client.put(
        "/api/settings/llm",
        json={
            "mode": "cache",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-saved-key",
            "model": "saved-model",
        },
    )
    response = client.post("/api/settings/llm/test", json={"model": "override-model"})
    assert response.status_code == 200
    body = response.json()
    assert body == {"ok": True, "model": "override-model", "latency_ms": body["latency_ms"], "reply": "OK", "error": None}
    assert isinstance(body["latency_ms"], int) and body["latency_ms"] >= 0
    call = captured[-1]
    assert call["cfg"].base_url == "https://api.example.com/v1"
    assert call["cfg"].model == "override-model"
    assert call["cfg"].api_key == "sk-saved-key"
    assert call["messages"] == [{"role": "user", "content": "Reply with exactly: OK"}]
    assert call["kwargs"]["max_tokens"] == 512
    assert call["kwargs"]["temperature"] == 0.0
    assert "sk-saved-key" not in response.text


# --------------------------------------------------------------------------- thinking suppression (Ark / Doubao)


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        ("https://ark.cn-beijing.volces.com/api/plan/v3", "doubao-seed-2.2-turbo"),
        ("https://ark.cn-beijing.volces.com/api/v3", "ep-2026-custom-endpoint"),
        ("https://open.volcengineapi.com/v1", "seed-1.6-flash"),
        ("https://ark.cn/v1", "any-model"),
        ("https://gateway.example.com/v1", "doubao-pro-32k"),
        ("https://api.example.com/v1", "seed-1.6"),
    ],
)
def test_thinking_disable_detection_for_ark_and_doubao(base_url, model):
    assert should_disable_thinking(_cfg(base_url=base_url, model=model)) is True


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        ("https://api.deepseek.com/v1", "deepseek-chat"),
        ("https://api.openai.com/v1", "gpt-4o"),
        ("https://api.openai.com/v1", "o3"),
        ("http://localhost:11434/v1", "qwen2.5vl"),
        ("http://127.0.0.1:8000/v1", "vllm-model"),
        ("https://api.example.com/v1", "seedream-3"),
        ("https://notvolces.com/v1", "chat-model"),
        ("https://volces.com.evil.example/v1", "chat-model"),
        ("https://ark.cn.example.com/v1", "chat-model"),
    ],
)
def test_thinking_disable_detection_is_narrow_for_other_providers(base_url, model):
    assert should_disable_thinking(_cfg(base_url=base_url, model=model)) is False


def test_doubao_chat_and_stream_payloads_include_thinking_disabled(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if body["stream"]:
            return _sse_response(
                'data: {"model":"doubao-seed-2.2-turbo","choices":[{"delta":{"content":"stream ok"}}]}\n\n'
                "data: [DONE]\n\n"
            )
        return _json_response(_completion("ok", model="doubao-seed-2.2-turbo"))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(
        base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
        model="doubao-seed-2.2-turbo",
        api_key="ark-key",
    )
    chat = chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)
    assert chat.content == "ok"
    assert len(bodies) == 1
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert bodies[0]["max_tokens"] == 4096 and bodies[0]["stream"] is False
    assert bodies[0]["messages"] == MESSAGES

    streamed = stream_chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)
    assert streamed.content == "stream ok"
    assert len(bodies) == 2
    assert bodies[1]["thinking"] == {"type": "disabled"}
    assert bodies[1]["stream"] is True and bodies[1]["messages"] == MESSAGES

    # multimodal content lists pass through untouched alongside the thinking field
    multimodal = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "What color?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }]
    chat_completion(cfg, multimodal, timeout_s=5.0, temperature=0.0, max_tokens=256)
    assert bodies[-1]["messages"] == multimodal
    assert bodies[-1]["thinking"] == {"type": "disabled"}


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        ("https://api.deepseek.com/v1", "deepseek-chat"),
        ("https://api.openai.com/v1", "gpt-5"),
        ("http://localhost:11434/v1", "qwen2.5vl"),
    ],
)
def test_non_doubao_payloads_do_not_include_thinking(monkeypatch, base_url, model):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if body["stream"]:
            return _sse_response('data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
        return _json_response(_completion("ok"))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(base_url=base_url, model=model)
    chat_completion(cfg, MESSAGES, timeout_s=5.0)
    stream_chat_completion(cfg, MESSAGES, timeout_s=5.0)
    assert len(bodies) == 2
    assert all("thinking" not in body for body in bodies)


@pytest.mark.parametrize("status", [400, 422])
def test_thinking_rejected_retries_once_without_thinking_then_succeeds(monkeypatch, status):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            return _json_response(
                {"error": {"message": "Unsupported parameter: thinking is not supported for this model"}},
                status=status,
            )
        return _json_response(_completion("ok without thinking", model="doubao-seed-2.2-turbo"))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(
        base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
        model="doubao-seed-2.2-turbo",
        api_key="ark-key",
    )
    result = chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)

    assert result.content == "ok without thinking"
    assert len(bodies) == 2
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert bodies[0]["max_tokens"] == 4096 and bodies[0]["temperature"] == 0.2
    assert "thinking" not in bodies[1]
    # retry keeps the same payload variant (compat ladder position unchanged)
    assert bodies[1]["max_tokens"] == 4096 and bodies[1]["temperature"] == 0.2
    assert bodies[1]["messages"] == MESSAGES


def test_stream_thinking_rejected_retries_once_without_thinking_then_succeeds(monkeypatch):
    bodies: list[dict] = []
    responses: list[httpx.Response] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            response = _json_response({"error": {"message": "thinking.type is not supported"}}, status=400)
        else:
            response = _sse_response('data: {"choices":[{"delta":{"content":"stream ok"}}]}\n\ndata: [DONE]\n\n')
        responses.append(response)
        return response

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        model="doubao-seed-2.2-turbo",
        api_key="ark-key",
    )
    deltas: list[str] = []
    result = stream_chat_completion(
        cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096, on_delta=deltas.append
    )

    assert result.content == "stream ok" and deltas == ["stream ok"]
    assert len(bodies) == 2
    assert bodies[0]["thinking"] == {"type": "disabled"} and bodies[0]["stream"] is True
    assert "thinking" not in bodies[1]
    assert bodies[1]["max_tokens"] == 4096 and bodies[1]["stream"] is True
    assert all(response.is_closed for response in responses)


def test_thinking_rejected_is_retried_only_once_then_error_propagates(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        return _json_response({"error": {"message": "thinking parameter rejected by gateway"}}, status=400)

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(base_url="https://ark.cn-beijing.volces.com/api/v3", model="doubao-seed-2.2-turbo", api_key="ark-key")
    with pytest.raises(LLMError) as excinfo:
        chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)

    assert str(excinfo.value) == "LLM HTTP 400: thinking parameter rejected by gateway"
    assert len(bodies) == 2
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert "thinking" not in bodies[1]


def test_compat_ladder_keeps_thinking_param_across_variants(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            return _json_response(
                {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported. "
                                      "Use 'max_completion_tokens' instead."}},
                status=400,
            )
        if len(bodies) == 2:
            return _json_response(
                {"error": {"message": "Unsupported value: 'temperature' does not support 0.2 with this model."}},
                status=400,
            )
        return _json_response(_completion("ok ladder", model="doubao-seed-2.2-turbo"))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(base_url="https://ark.cn-beijing.volces.com/api/v3", model="doubao-seed-2.2-turbo", api_key="ark-key")
    result = chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)

    assert result.content == "ok ladder"
    assert len(bodies) == 3
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert bodies[0]["max_tokens"] == 4096 and bodies[0]["temperature"] == 0.2
    assert bodies[1]["thinking"] == {"type": "disabled"}
    assert bodies[1]["max_completion_tokens"] == 4096 and bodies[1]["temperature"] == 0.2
    assert "max_tokens" not in bodies[1]
    assert bodies[2]["thinking"] == {"type": "disabled"}
    assert bodies[2]["max_completion_tokens"] == 4096 and "temperature" not in bodies[2]


def test_stream_compat_ladder_keeps_thinking_param_across_variants(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            return _json_response(
                {"error": {"message": "max_tokens is not supported, use max_completion_tokens"}}, status=400
            )
        if len(bodies) == 2:
            return _json_response({"error": {"message": "temperature is not supported with this model"}}, status=422)
        return _sse_response('data: {"choices":[{"delta":{"content":"stream ladder ok"}}]}\n\ndata: [DONE]\n\n')

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(base_url="https://ark.cn-beijing.volces.com/api/v3", model="doubao-seed-2.2-turbo", api_key="ark-key")
    result = stream_chat_completion(cfg, MESSAGES, timeout_s=5.0, temperature=0.2, max_tokens=4096)

    assert result.content == "stream ladder ok"
    assert len(bodies) == 3
    assert all(body["thinking"] == {"type": "disabled"} for body in bodies)
    assert all(body["stream"] is True for body in bodies)
    assert bodies[0]["max_tokens"] == 4096 and bodies[0]["temperature"] == 0.2
    assert bodies[1]["max_completion_tokens"] == 4096 and bodies[1]["temperature"] == 0.2 and "max_tokens" not in bodies[1]
    assert bodies[2]["max_completion_tokens"] == 4096 and "temperature" not in bodies[2]


def test_connection_sends_thinking_disabled_for_ark_doubao(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return _json_response(
            {"model": "doubao-seed-2.2-turbo", "choices": [{"message": {"content": "OK"}}]}
        )

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(
        base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
        model="doubao-seed-2.2-turbo",
        api_key="ark-key",
    )
    out = test_llm_connection(cfg)

    assert out["ok"] is True and out["reply"] == "OK"
    assert seen["body"]["thinking"] == {"type": "disabled"}
    assert seen["body"]["max_tokens"] == 512 and seen["body"]["temperature"] == 0.0


def test_default_llm_max_tokens_is_8192(monkeypatch):
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    from app.config import get_settings

    assert get_settings().llm_max_tokens == 8192


def test_chat_completion_records_finish_reason(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "model": "demo-model",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "partial"},
                        "finish_reason": "length",
                    }
                ],
            }
        )

    _patch_transport(monkeypatch, handler)
    result = chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert result.content == "partial" and result.finish_reason == "length"


def test_stream_chat_completion_records_finish_reason(monkeypatch):
    sse = "".join(
        [
            'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
            'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n',
            "data: [DONE]\n\n",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(sse)

    _patch_transport(monkeypatch, handler)
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert result.content == "partial" and result.finish_reason == "length"


def test_stream_chat_completion_finish_reason_defaults_to_none(monkeypatch):
    sse = 'data: {"choices":[{"delta":{"content":"done"}}]}\n\ndata: [DONE]\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(sse)

    _patch_transport(monkeypatch, handler)
    result = stream_chat_completion(_cfg(), MESSAGES, timeout_s=5.0)
    assert result.content == "done" and result.finish_reason is None
