"""Image upload -> CAD generation with a mandatory vision-capability preflight.

Covers:
- reference image preprocessing (`app.image_input.prepare_image`)
- real vision probe + memory cache (`app.llm.vision.check_vision_support`)
- `POST /api/vision/check` (saved config, unsaved overrides, redaction, cache)
- `generate_cad(..., image=...)` (multimodal request, retries, trace sanitising, persistence,
  no fallback on image failures, stale image removal for text-only runs)
- `/api/generate` + `/api/generate/stream` preflight 422 JSON, success payloads, failures
- edits preserving `input_image_url` / `input_image` + `final/input.png`
- report builder `part.input_image_url` + HTML "参考图" link
- diagnostics JSON / Markdown / ZIP never embed base64 image bytes or API keys
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import zipfile
from dataclasses import replace

import httpx
import pytest
from PIL import Image

from app.cad import fallbacks
from app.cad.fallbacks import FALLBACK_UNMATCHED_MESSAGE, match_fallback, match_fallback_with_score
from app.cad.runner import CadRunResult
from app.config import get_settings
from app.diagnostics import GenerationTrace, build_bundle, build_diagnostics, render_markdown, trace_path
from app.image_input import (
    MAX_IMAGE_BYTES,
    ImageInputError,
    image_meta,
    prepare_image,
    safe_image_name,
)
from app.llm import cad_generator
from app.llm import client as llm_client
from app.llm import vision as vision_module
from app.llm.cad_generator import generate_cad
from app.llm.client import ChatResult, LLMConfig, LLMError, stream_chat_completion
from app.llm.vision import (
    check_vision_support,
    clear_vision_cache,
    ensure_vision_support,
    probe_image_data_url,
)
from app.models import GenerateRequest
from app.report.builder import build_report, render_report_html
from app.storage import create_task, get_task, init_db, list_attempts, save_task_stage

PROMPT = "方形法兰盘，中心孔30mm，四角4个M8安装孔"
GOOD_SCRIPT = fallbacks.FLANGE_SCRIPT
BAD_SCRIPT = "from build123d import *\n\nPARAMS = {'shape': 'broken'}\n\npart = 1 / 0\n"
SECRET = "sk-vision-secret-9876"
SAVED_KEY = "sk-saved-key-1234"
OTHER_KEY = "sk-other-key-4321"
REAL_HTTPX_CLIENT = httpx.Client
RESULT_KEYS = {
    "task_id", "prompt", "script", "stl_url", "step_url",
    "drawing_dxf_url", "drawing_svg_url", "drawing_pdf_url", "drawing_qa_url", "mbd_url",
    "drawing_error", "drawing_qa", "drawing_views", "drawing_edit",
    "revision", "edit_history", "edit", "params",
    "retries", "source", "model", "metrics", "attempts",
    "material", "assumptions", "input_image_url", "input_image",
}
IMAGE_CACHE_MODE_DETAIL = (
    "按图片生成需要调用支持视觉的 LLM：当前为离线缓存模式，请在「设置 → 模型」切换为自动/实时并配置视觉模型"
    "（如 Qwen-VL / GLM-4V / GPT-4o / 豆包视觉）"
)


@pytest.fixture(autouse=True)
def _fresh_vision_cache():
    clear_vision_cache()
    yield
    clear_vision_cache()


# --------------------------------------------------------------------------- helpers


def _encode(img: Image.Image, fmt: str = "PNG", **save_kwargs) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kwargs)
    return buf.getvalue()


def _data_url(raw: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _tiny_png_data_url(color=(200, 30, 30), size=(16, 16)) -> str:
    return _data_url(_encode(Image.new("RGB", size, color), "PNG"))


def _cfg(
    *,
    base_url: str = "https://api.example.com/v1",
    model: str = "demo-vl",
    api_key: str = SECRET,
    mode: str = "auto",
) -> LLMConfig:
    return LLMConfig(mode=mode, base_url=base_url, model=model, api_key=api_key, source="env")


def _patch_transport(monkeypatch, handler) -> None:
    """Route httpx.Client(...) created inside app.llm.client through an httpx.MockTransport."""

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(llm_client.httpx, "Client", factory)


def _completion(content, model: str = "demo-vl") -> dict:
    return {"model": model, "choices": [{"message": {"role": "assistant", "content": content}}]}


def _json_response(payload, status: int = 200) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "application/json"}, json=payload)


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        event: str | None = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
        assert event is not None, f"frame without event: {block!r}"
        frames.append((event, json.loads("\n".join(data_lines))))
    return frames


def _live_settings(tmp_path, monkeypatch, *, retries: int = 3):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", SECRET)
    monkeypatch.setenv("LLM_MODEL", "demo-vl")
    monkeypatch.setenv("LLM_MAX_RETRIES", str(retries))
    current = get_settings()
    current.ensure_dirs()
    init_db(current.db_path)
    return current


def _fake_stream_llm(monkeypatch, responses):
    """Replace cad_generator.stream_chat_completion with a fake that streams in two chunks."""
    calls: list[dict] = []

    def fake_stream(cfg, messages, *, timeout_s=None, temperature=None, max_tokens=None, on_delta=None):
        index = len(calls)
        calls.append({
            "messages": copy.deepcopy(messages),
            "cfg": cfg,
            "timeout_s": timeout_s,
            "kwargs": {"temperature": temperature, "max_tokens": max_tokens},
        })
        item = responses[min(index, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if on_delta is not None:
            for chunk in (item[:24], item[24:]):
                if chunk:
                    on_delta(chunk)
        return ChatResult(content=item, model="demo-vl")

    monkeypatch.setattr(cad_generator, "stream_chat_completion", fake_stream)
    return calls


def _fake_cad_run(monkeypatch, *, fail_first: bool = False, image_assumption: str | None = None):
    """Keep CAD execution deterministic and fast (no sandbox subprocess)."""
    tags: list[str] = []
    assumption = image_assumption or "未注明外形尺寸：根据参考图假定120×120×12mm。"

    def fake_run(script, task_id, tag, settings_arg, material=None):
        tags.append(tag)
        if fail_first and tag == "a1":
            return CadRunResult(
                ok=False,
                error="ZeroDivisionError: division by zero",
                params={"shape": "square_flange"},
                metrics={},
                duration_ms=4,
            )
        return CadRunResult(
            ok=True,
            params={"shape": "square_flange", "material": "45钢", "assumptions": [assumption]},
            metrics={"triangles": 42, "volume_mm3": 1000.0},
            stl_url=f"/files/{task_id}/final/part.stl",
            step_url=f"/files/{task_id}/final/part.step",
            drawing_dxf_url=f"/files/{task_id}/final/drawing.dxf",
            drawing_svg_url=f"/files/{task_id}/final/drawing.svg",
            duration_ms=5,
        )

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    return tags


def _saved_settings(client, *, mode: str = "auto", base_url: str = "https://api.example.com/v1",
                    model: str = "demo-vl", api_key: str = SAVED_KEY) -> dict:
    response = client.put(
        "/api/settings/llm",
        json={"mode": mode, "base_url": base_url, "model": model, "api_key": api_key},
    )
    assert response.status_code == 200, response.text
    return response.json()


# =========================================================================== A. prepare_image


def test_prepare_image_valid_png_canonicalizes_hashes_and_sanitizes_name():
    raw = _encode(Image.new("RGB", (64, 48), (12, 34, 56)), "PNG")
    prepared = prepare_image("  " + _data_url(raw) + "  ", "C:\\Users\\me\\照片 1.PNG")
    assert set(prepared) == {"bytes", "data_url", "mime", "width", "height", "bytes_len", "sha256", "name"}
    assert prepared["mime"] == "image/png"
    assert prepared["name"] == "照片 1.PNG"
    assert (prepared["width"], prepared["height"]) == (64, 48)
    assert prepared["data_url"].startswith("data:image/png;base64,")
    decoded = base64.b64decode(prepared["data_url"].split(",", 1)[1], validate=True)
    assert decoded == prepared["bytes"] and decoded.startswith(b"\x89PNG\r\n\x1a\n")
    assert prepared["bytes_len"] == len(prepared["bytes"])
    assert prepared["sha256"] == hashlib.sha256(prepared["bytes"]).hexdigest()
    with Image.open(io.BytesIO(prepared["bytes"])) as out:
        assert out.format == "PNG" and out.size == (64, 48) and out.getpixel((0, 0)) == (12, 34, 56)
    assert image_meta(prepared) == {
        "name": "照片 1.PNG", "mime": "image/png", "width": 64, "height": 48,
        "bytes": len(prepared["bytes"]), "sha256": prepared["sha256"],
    }
    # default name
    assert prepare_image(_data_url(raw))["name"] == "reference.png"
    # missing '=' padding in the data URL payload is tolerated
    unpadded = base64.b64encode(raw).decode("ascii").rstrip("=")
    from_unpadded = prepare_image(f"data:image/png;base64,{unpadded}", "padded.png")
    assert from_unpadded["bytes"] == prepared["bytes"] and from_unpadded["sha256"] == prepared["sha256"]


def test_prepare_image_downscales_large_images_to_max_side_1280():
    landscape = prepare_image(_data_url(_encode(Image.new("RGB", (3000, 1500), (10, 120, 200)), "PNG")))
    assert (landscape["width"], landscape["height"]) == (1280, 640)
    assert max(landscape["width"], landscape["height"]) == 1280
    portrait = prepare_image(_data_url(_encode(Image.new("RGB", (1000, 2000), (10, 120, 200)), "PNG")))
    assert (portrait["width"], portrait["height"]) == (640, 1280)
    with Image.open(io.BytesIO(portrait["bytes"])) as out:
        assert out.size == (640, 1280)
    # small images are never upscaled
    small = prepare_image(_data_url(_encode(Image.new("RGB", (32, 20), (1, 2, 3)), "PNG")))
    assert (small["width"], small["height"]) == (32, 20)


def test_prepare_image_accepts_jpeg_and_webp_outputs_png():
    jpeg = prepare_image(_data_url(_encode(Image.new("RGB", (48, 36), (220, 10, 10)), "JPEG"), "image/jpeg"), "part.jpg")
    assert jpeg["mime"] == "image/png" and jpeg["name"] == "part.jpg"
    assert (jpeg["width"], jpeg["height"]) == (48, 36)
    assert jpeg["bytes"].startswith(b"\x89PNG")
    # image/jpg alias is accepted as well
    jpg_alias = prepare_image(_data_url(_encode(Image.new("RGB", (24, 24), (0, 128, 0)), "JPEG"), "image/jpg"))
    assert (jpg_alias["width"], jpg_alias["height"]) == (24, 24)
    webp = prepare_image(_data_url(_encode(Image.new("RGB", (40, 30), (5, 50, 150)), "WEBP"), "image/webp"), "scan.webp")
    assert webp["mime"] == "image/png" and webp["name"] == "scan.webp"
    assert (webp["width"], webp["height"]) == (40, 30)
    assert webp["bytes"].startswith(b"\x89PNG")


def test_prepare_image_flattens_alpha_and_palette_transparency_onto_white():
    rgba = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    rgba.putdata([(0, 0, 255, 0) if i % 2 == 0 else (255, 0, 0, 255) for i in range(64)])
    out = prepare_image(_data_url(_encode(rgba, "PNG")))
    with Image.open(io.BytesIO(out["bytes"])) as img:
        assert img.mode == "RGB"
        assert img.getpixel((0, 0)) == (255, 255, 255)  # transparent blue -> white
        assert img.getpixel((1, 0)) == (255, 0, 0)  # opaque red stays red
    la = Image.new("LA", (4, 4), (0, 0))
    out_la = prepare_image(_data_url(_encode(la, "PNG")))
    with Image.open(io.BytesIO(out_la["bytes"])) as img:
        assert img.mode == "RGB" and img.getpixel((0, 0)) == (255, 255, 255)
    palette = Image.new("P", (8, 8), 0)
    palette.putpalette([255, 0, 0, 0, 0, 255] + [0] * (256 * 3 - 6))
    out_p = prepare_image(_data_url(_encode(palette, "PNG", transparency=0)))
    with Image.open(io.BytesIO(out_p["bytes"])) as img:
        assert img.mode == "RGB" and img.getpixel((3, 3)) == (255, 255, 255)


def test_prepare_image_applies_exif_orientation():
    img = Image.new("RGB", (40, 20), (90, 160, 20))
    exif = Image.Exif()
    exif[274] = 6  # rotate 90° CW -> portrait
    raw = _encode(img, "JPEG", exif=exif.tobytes())
    prepared = prepare_image(_data_url(raw, "image/jpeg"), "phone.jpg")
    assert (prepared["width"], prepared["height"]) == (20, 40)


def test_prepare_image_rejects_invalid_inputs():
    valid_png = _data_url(_encode(Image.new("RGB", (8, 8), (1, 2, 3)), "PNG"))
    for bad in ("", "   ", None, "not a data url", "data:text/plain;base64,aGVsbG8="):
        with pytest.raises(ImageInputError):
            prepare_image(bad)  # type: ignore[arg-type]
    # wrong MIME: svg / gif rejected (only png/jpeg/webp allowed)
    for mime in ("image/svg+xml", "image/gif"):
        with pytest.raises(ImageInputError, match="仅支持 PNG / JPEG / WebP"):
            prepare_image(_data_url(b"<svg></svg>", mime))
    with pytest.raises(ImageInputError, match="不支持的图片格式"):
        prepare_image(_data_url(b"GIF89a", "image/gif"))
    # malformed base64 / bad length / empty payload
    for bad in (
        "data:image/png;base64,@@@@",
        "data:image/png;base64,AAAAA",
        "data:image/png;base64,",
    ):
        with pytest.raises(ImageInputError):
            prepare_image(bad)
    # non-image bytes under a valid image MIME
    with pytest.raises(ImageInputError, match="无法解码"):
        prepare_image(_data_url(b"hello world, not an image", "image/png"))
    # truncated PNG bytes
    truncated = _encode(Image.new("RGB", (64, 64), (10, 20, 30)), "PNG")[:24]
    with pytest.raises(ImageInputError):
        prepare_image(_data_url(truncated))
    # actual GIF content disguised as PNG is rejected by the format check
    gif_bytes = _encode(Image.new("RGB", (8, 8), (255, 0, 0)), "GIF")
    with pytest.raises(ImageInputError, match="不支持的图片格式"):
        prepare_image(_data_url(gif_bytes, "image/png"))
    # > 8 MB original bytes
    oversized = _data_url(b"\x00" * (MAX_IMAGE_BYTES + 1), "image/png")
    with pytest.raises(ImageInputError, match="8 MB"):
        prepare_image(oversized)
    # dimension cap (> 12000 px on a side)
    wide = _encode(Image.new("RGB", (12001, 1), (0, 0, 0)), "PNG")
    with pytest.raises(ImageInputError, match="12000"):
        prepare_image(_data_url(wide))
    # pixel cap (> 48 MP) even when each side is <= 12000
    dense = _encode(Image.new("1", (8000, 7000), 1), "PNG")
    with pytest.raises(ImageInputError, match="像素过多"):
        prepare_image(_data_url(dense))
    # valid image still accepted after all rejections
    assert prepare_image(valid_png)["mime"] == "image/png"


def test_safe_image_name_sanitizes_basenames():
    assert safe_image_name(None) == "reference.png"
    assert safe_image_name("") == "reference.png"
    assert safe_image_name("   ") == "reference.png"
    assert safe_image_name(".") == "reference.png"
    assert safe_image_name("..") == "reference.png"
    assert safe_image_name("/a/b/") == "reference.png"
    assert safe_image_name("C:\\Users\\x\\photo.jpg") == "photo.jpg"
    assert safe_image_name("../../etc/passwd") == "passwd"
    assert safe_image_name("bad\nname\x00.png") == "badname.png"
    assert len(safe_image_name("a" * 200 + ".png")) == 120
    assert safe_image_name("a" * 200 + ".png").endswith(".png")
    assert len(safe_image_name("b" * 300)) == 120
    assert safe_image_name("零件 图 (1).JPEG") == "零件 图 (1).JPEG"


# =========================================================================== B. vision probe


def test_vision_probe_success_sends_multimodal_probe_and_caches(monkeypatch):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization"), "body": body})
        return _json_response(_completion("Red."))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg()
    first = check_vision_support(cfg)
    assert set(first) == {"supported", "configured", "mode", "model", "reason", "latency_ms", "cached"}
    assert first["supported"] is True and first["configured"] is True and first["mode"] == "auto"
    assert first["model"] == "demo-vl" and first["reason"] is None
    assert isinstance(first["latency_ms"], int) and first["latency_ms"] >= 0
    assert first["cached"] is False
    assert len(seen) == 1
    assert seen[0]["url"] == "https://api.example.com/v1/chat/completions"
    assert seen[0]["auth"] == f"Bearer {SECRET}"
    body = seen[0]["body"]
    assert body["model"] == "demo-vl" and body["temperature"] == 0 and body["max_tokens"] == 256
    assert body["stream"] is False
    messages = body["messages"]
    assert len(messages) == 1 and messages[0]["role"] == "user"
    content = messages[0]["content"]
    assert isinstance(content, list) and len(content) == 2
    assert content[0] == {
        "type": "text",
        "text": "What is the dominant color of this image? Reply with one English word.",
    }
    assert content[1]["type"] == "image_url" and content[1]["image_url"]["url"] == probe_image_data_url()
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    probe_png = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1], validate=True)
    with Image.open(io.BytesIO(probe_png)) as img:
        assert img.size == (32, 32) and img.mode == "RGB"
        assert img.getpixel((5, 5)) == (255, 0, 0) and img.getpixel((31, 31)) == (255, 0, 0)

    # second call is served from the in-memory cache without network
    second = check_vision_support(cfg)
    assert len(seen) == 1
    assert second["supported"] is True and second["cached"] is True
    assert second["latency_ms"] == first["latency_ms"] and second["model"] == first["model"]
    # mode is reported per call, never baked into the cached result
    cache_mode_cfg = replace(cfg, mode="cache")
    cached_as_cache = check_vision_support(cache_mode_cfg)
    assert cached_as_cache["mode"] == "cache" and cached_as_cache["cached"] is True
    assert cached_as_cache["supported"] is True and len(seen) == 1
    assert ensure_vision_support(cfg)["cached"] is True
    # clearing the cache forces a fresh network probe
    clear_vision_cache()
    third = check_vision_support(cfg)
    assert len(seen) == 2 and third["cached"] is False and third["supported"] is True


def test_vision_probe_accepts_chinese_red_and_flags_unrelated_reply(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body["model"])
        if body["model"] == "zh-vl":
            return _json_response(_completion("红色", model="zh-vl"))
        return _json_response(_completion("I cannot see any image here.", model=body["model"]))

    _patch_transport(monkeypatch, handler)
    zh = check_vision_support(_cfg(model="zh-vl"))
    assert zh["supported"] is True and zh["model"] == "zh-vl" and zh["reason"] is None
    blind = check_vision_support(_cfg(model="blind-model"))
    assert blind["supported"] is False and blind["configured"] is True
    assert blind["reason"] == "模型未能识别测试图片颜色，疑似不支持视觉输入"
    assert blind["cached"] is False
    # heuristic False is definitive for the cache: second call does not hit the network
    again = check_vision_support(_cfg(model="blind-model"))
    assert again["supported"] is False and again["cached"] is True
    assert calls.count("blind-model") == 1


def test_vision_probe_unsupported_400_422_is_definitive_false_and_redacted(monkeypatch):
    cases = [
        (400, {"error": {"message": "Invalid content type. image_url is only supported by certain models."}}, "image_url"),
        (422, "multimodal content not supported for this model", "multimodal"),
        (400, {"error": {"message": "this model does not support vision input"}}, "vision"),
        (400, {"error": {"message": f"image input not supported; echoed key {SECRET}"}}, "image"),
    ]
    for index, (status, payload, keyword) in enumerate(cases):
        seen: list[int] = []

        def handler(request: httpx.Request, _status=status, _payload=payload, _seen=seen) -> httpx.Response:
            _seen.append(1)
            if isinstance(_payload, dict):
                return _json_response(_payload, _status)
            return httpx.Response(_status, headers={"content-type": "text/plain"}, text=_payload)

        monkeypatch.undo()
        _patch_transport(monkeypatch, handler)
        clear_vision_cache()
        model = f"no-vision-{index}"
        result = check_vision_support(_cfg(model=model))
        assert result["supported"] is False, result
        assert result["configured"] is True and result["reason"].startswith("模型不支持图片输入：")
        assert keyword in result["reason"]
        assert SECRET not in json.dumps(result, ensure_ascii=False)
        if "echoed key" in str(payload):
            assert "***" in result["reason"]
        # definitive False is cached: no extra network call
        cached = check_vision_support(_cfg(model=model))
        assert cached["cached"] is True and cached["supported"] is False and len(seen) == 1


def test_vision_probe_400_without_vision_keywords_is_inconclusive(monkeypatch):
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        return _json_response({"error": {"message": "invalid request parameter: bad top_p"}}, 400)

    _patch_transport(monkeypatch, handler)
    result = check_vision_support(_cfg(model="odd-400"))
    assert result["supported"] is None and result["configured"] is True
    assert result["reason"].startswith("无法完成视觉能力检查：LLM HTTP 400:")
    # transient / inconclusive results are never cached
    again = check_vision_support(_cfg(model="odd-400"))
    assert again["supported"] is None and again["cached"] is False and len(seen) == 2


def test_vision_probe_auth_failure_is_none_redacts_key_and_is_not_cached(monkeypatch):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"auth": request.headers.get("authorization")})
        return _json_response(
            {"error": {"message": f"Incorrect API key provided: {SECRET}. Check your key."}}, 401
        )

    _patch_transport(monkeypatch, handler)
    result = check_vision_support(_cfg())
    assert result["supported"] is None and result["configured"] is True
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    assert result["reason"].startswith("无法完成视觉能力检查：LLM HTTP 401:")
    assert "***" in result["reason"]
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert result["cached"] is False
    # 401 is not definitive -> not cached, a second call probes again
    second = check_vision_support(_cfg())
    assert second["supported"] is None and second["cached"] is False and len(seen) == 2


@pytest.mark.parametrize("status", [403, 429, 500, 503])
def test_vision_probe_other_http_failures_are_none(monkeypatch, status):
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"error": {"message": "provider failure"}}, status)

    _patch_transport(monkeypatch, handler)
    result = check_vision_support(_cfg(model=f"http-{status}"))
    assert result["supported"] is None and result["configured"] is True
    assert f"LLM HTTP {status}" in result["reason"]
    assert result["cached"] is False


def test_vision_probe_timeout_and_network_errors_are_none(monkeypatch):
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _patch_transport(monkeypatch, timeout_handler)
    timed = check_vision_support(_cfg(model="timeout-model"), timeout_s=5.0)
    assert timed["supported"] is None and timed["cached"] is False
    assert "timed out after 5s" in timed["reason"]

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope", request=request)

    monkeypatch.undo()
    _patch_transport(monkeypatch, network_handler)
    clear_vision_cache()
    net = check_vision_support(_cfg(model="network-model"))
    assert net["supported"] is None and net["cached"] is False
    assert "LLM network error: ConnectError" in net["reason"]


def test_vision_probe_reasoning_only_empty_reply_retries_with_larger_budget(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if len(bodies) == 1:
            return _json_response(
                {"model": "reason-vl", "choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "thinking..."}}]}
            )
        return _json_response(_completion("Red", model="reason-vl"))

    _patch_transport(monkeypatch, handler)
    result = check_vision_support(_cfg(model="reason-vl"))
    assert result["supported"] is True and result["configured"] is True and result["cached"] is False
    assert [b["max_tokens"] for b in bodies] == [256, 1024]
    # the retry resends the same multimodal user message with the probe image
    for body in bodies:
        assert body["messages"][0]["content"][1]["image_url"]["url"] == probe_image_data_url()


def test_vision_probe_missing_config_is_none_configured_false_without_network(monkeypatch):
    calls: list[int] = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _json_response(_completion("Red."))

    _patch_transport(monkeypatch, forbidden)
    empty = check_vision_support(LLMConfig(mode="cache", base_url="", model="", api_key="", source="default"))
    assert empty == {
        "supported": None, "configured": False, "mode": "cache", "model": None,
        "reason": empty["reason"], "latency_ms": None, "cached": False,
    }
    assert empty["reason"].startswith("未配置 LLM") and "Base URL" in empty["reason"] and "模型" in empty["reason"]

    no_url = check_vision_support(LLMConfig(mode="auto", base_url="", model="m", api_key=SECRET, source="db"))
    assert no_url["supported"] is None and no_url["configured"] is False and no_url["model"] == "m"
    assert no_url["reason"].startswith("未配置 LLM") and "缺少 Base URL" in no_url["reason"] and no_url["latency_ms"] is None

    no_model = check_vision_support(LLMConfig(mode="auto", base_url="https://api.example.com/v1", model="", api_key=SECRET, source="db"))
    assert no_model["configured"] is False and no_model["model"] is None
    assert "缺少模型名称" in no_model["reason"]

    remote_no_key = check_vision_support(LLMConfig(mode="auto", base_url="https://api.example.com/v1", model="m", api_key="", source="db"))
    assert remote_no_key["supported"] is None and remote_no_key["configured"] is False
    assert remote_no_key["reason"].startswith("未配置 LLM") and "API Key" in remote_no_key["reason"]
    assert SECRET not in json.dumps(remote_no_key, ensure_ascii=False)
    assert calls == []  # none of the missing-config branches touched the network


def test_vision_probe_local_endpoint_without_key_probes_and_cache_mode_still_probes(monkeypatch):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization")})
        return _json_response(_completion("Red.", model="qwen2.5vl"))

    _patch_transport(monkeypatch, handler)
    local = LLMConfig(mode="auto", base_url="http://127.0.0.1:11434/v1", model="qwen2.5vl", api_key="", source="db")
    result = check_vision_support(local)
    assert result["supported"] is True and result["configured"] is True and result["mode"] == "auto"
    assert result["model"] == "qwen2.5vl" and seen[0]["auth"] is None
    assert seen[0]["url"] == "http://127.0.0.1:11434/v1/chat/completions"

    # cache mode with a complete endpoint still probes the real model (mode is reported separately)
    clear_vision_cache()
    cache_cfg = _cfg(mode="cache", model="cache-mode-vl")
    before = len(seen)
    cached_mode = check_vision_support(cache_cfg)
    assert cached_mode["supported"] is True and cached_mode["configured"] is True
    assert cached_mode["mode"] == "cache" and cached_mode["cached"] is False
    assert len(seen) == before + 1


def test_vision_probe_cache_key_distinguishes_model_key_and_normalized_url(monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body["model"])
        return _json_response(_completion("Red.", model=body["model"]))

    _patch_transport(monkeypatch, handler)
    first = check_vision_support(_cfg(model="model-a", api_key=SAVED_KEY))
    assert first["cached"] is False and len(seen) == 1
    other_model = check_vision_support(_cfg(model="model-b", api_key=SAVED_KEY))
    assert other_model["cached"] is False and len(seen) == 2
    other_key = check_vision_support(_cfg(model="model-a", api_key=OTHER_KEY))
    assert other_key["cached"] is False and len(seen) == 3
    # trailing slash on base_url normalizes to the same cache entry (model-a + SAVED_KEY)
    same_again = check_vision_support(_cfg(base_url="https://api.example.com/v1/", model="model-a", api_key=SAVED_KEY))
    assert same_again["cached"] is True and len(seen) == 3


def test_stream_chat_completion_passes_multimodal_messages_through(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        sse = (
            'data: {"model":"demo-vl","choices":[{"delta":{"content":"from build123d "}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"import *\\n"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    _patch_transport(monkeypatch, handler)
    data_url = probe_image_data_url()
    messages = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "make this part"},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        },
    ]
    deltas: list[str] = []
    result = stream_chat_completion(_cfg(), messages, timeout_s=5.0, on_delta=deltas.append)
    assert seen["body"]["messages"] == messages
    assert seen["body"]["messages"][1]["content"][1]["image_url"]["url"] == data_url
    assert result.content == "from build123d import *\n"
    assert deltas == ["from build123d ", "import *\n"]


def test_vision_probe_sends_thinking_disabled_for_ark_doubao(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return _json_response(_completion("Red.", model="doubao-seed-2.2-turbo"))

    _patch_transport(monkeypatch, handler)
    cfg = _cfg(
        base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
        model="doubao-seed-2.2-turbo",
        api_key=SECRET,
    )
    result = check_vision_support(cfg)
    assert result["supported"] is True and result["model"] == "doubao-seed-2.2-turbo"
    assert seen["body"]["thinking"] == {"type": "disabled"}
    assert seen["body"]["messages"][0]["content"][1]["image_url"]["url"] == probe_image_data_url()
    assert SECRET not in json.dumps(result, ensure_ascii=False)


def test_vision_probe_omits_thinking_for_non_doubao_and_retries_once_if_rejected(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        bodies.append(body)
        if body["model"] == "doubao-seed-2.2-turbo":
            # first probe request (with thinking) rejected; retry without thinking succeeds
            if len(bodies) == 1:
                return _json_response({"error": {"message": "thinking parameter not supported"}}, status=400)
            return _json_response(_completion("Red.", model="doubao-seed-2.2-turbo"))
        return _json_response(_completion("Red.", model=body["model"]))

    _patch_transport(monkeypatch, handler)
    ark = check_vision_support(
        _cfg(base_url="https://ark.cn-beijing.volces.com/api/v3", model="doubao-seed-2.2-turbo")
    )
    assert ark["supported"] is True
    assert len(bodies) == 2
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert "thinking" not in bodies[1]

    clear_vision_cache()
    other = check_vision_support(_cfg(base_url="https://api.deepseek.com/v1", model="deepseek-chat"))
    assert other["supported"] is True
    assert bodies[-1]["model"] == "deepseek-chat" and "thinking" not in bodies[-1]


def test_generate_cad_trace_records_thinking_disabled_for_ark_doubao(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/plan/v3")
    monkeypatch.setenv("LLM_API_KEY", SECRET)
    monkeypatch.setenv("LLM_MODEL", "doubao-seed-2.2-turbo")
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    _fake_stream_llm(monkeypatch, [GOOD_SCRIPT])
    _fake_cad_run(monkeypatch)
    task = create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)

    result = generate_cad(PROMPT, task["id"], settings, on_event=lambda e: None, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["model"] == "demo-vl"
    events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    req = next(e for e in events if e["type"] == "llm_request")
    assert req["thinking_disabled"] is True and req["thinking"] == "disabled"
    diag = build_diagnostics(task["id"], settings)
    assert diag["events"] and "thinking=disabled" in render_markdown(diag)


# =========================================================================== C. /api/vision/check


def test_vision_check_endpoint_saved_config_probe_cache_and_no_key_leak(client, monkeypatch):
    saved = _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    assert saved["has_api_key"] is True and "sk-saved" not in json.dumps(saved)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization"), "body": body})
        return _json_response(_completion("Red.", model=body["model"]))

    _patch_transport(monkeypatch, handler)
    first = client.post("/api/vision/check")
    assert first.status_code == 200
    body = first.json()
    assert set(body) == {"supported", "configured", "mode", "model", "reason", "latency_ms", "cached"}
    assert body["supported"] is True and body["configured"] is True and body["mode"] == "auto"
    assert body["model"] == "demo-vl" and body["reason"] is None and body["cached"] is False
    assert isinstance(body["latency_ms"], int) and "sk-saved-key" not in first.text
    assert len(seen) == 1
    assert seen[0]["url"] == "https://api.example.com/v1/chat/completions"
    assert seen[0]["auth"] == f"Bearer {SAVED_KEY}"
    assert seen[0]["body"]["messages"][0]["content"][1]["image_url"]["url"] == probe_image_data_url()

    second = client.post("/api/vision/check", json={})
    assert second.status_code == 200
    assert second.json()["cached"] is True and second.json()["supported"] is True
    assert len(seen) == 1
    assert "sk-saved-key" not in second.text


def test_vision_check_endpoint_overrides_do_not_persist_and_cache_respects_key(client, monkeypatch):
    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="saved-model", api_key=SAVED_KEY)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization"), "model": body["model"]})
        return _json_response(_completion("Red.", model=body["model"]))

    _patch_transport(monkeypatch, handler)
    # 1) saved config (no body) -> cache entry under saved key
    base = client.post("/api/vision/check")
    assert base.status_code == 200 and base.json()["supported"] is True
    assert seen[-1]["url"] == "https://api.example.com/v1/chat/completions"
    assert seen[-1]["auth"] == f"Bearer {SAVED_KEY}" and seen[-1]["model"] == "saved-model"
    assert len(seen) == 1

    # 2) api_key override with the same base/model must NOT reuse the saved cache entry
    other = client.post("/api/vision/check", json={"api_key": OTHER_KEY})
    assert other.status_code == 200
    other_body = other.json()
    assert other_body["supported"] is True and other_body["cached"] is False
    assert other_body["model"] == "saved-model" and other_body["configured"] is True
    assert len(seen) == 2 and seen[-1]["auth"] == f"Bearer {OTHER_KEY}"
    assert OTHER_KEY not in other.text and SAVED_KEY not in other.text

    # 3) explicit same saved key -> same cache key as the saved probe -> cached hit, no network
    same = client.post("/api/vision/check", json={"api_key": SAVED_KEY})
    assert same.status_code == 200 and same.json()["cached"] is True and len(seen) == 2

    # 4) base_url/model override; empty api_key reuses the saved key; nothing is persisted
    override = client.post(
        "/api/vision/check",
        json={"base_url": "  https://override.example/v1/  ", "model": " override-vl ", "api_key": "   "},
    )
    assert override.status_code == 200
    override_body = override.json()
    assert override_body["supported"] is True and override_body["model"] == "override-vl"
    assert override_body["cached"] is False and len(seen) == 3
    assert seen[-1]["url"] == "https://override.example/v1/chat/completions"
    assert seen[-1]["auth"] == f"Bearer {SAVED_KEY}" and seen[-1]["model"] == "override-vl"
    assert OTHER_KEY not in override.text and SAVED_KEY not in override.text

    fetched = client.get("/api/settings/llm")
    assert fetched.status_code == 200
    view = fetched.json()
    assert view["base_url"] == "https://api.example.com/v1" and view["model"] == "saved-model"
    assert view["has_api_key"] is True and view["api_key_hint"] == "****1234" and view["source"] == "db"
    assert SAVED_KEY not in fetched.text and OTHER_KEY not in fetched.text


def test_vision_check_endpoint_returns_200_for_probe_failures_and_422_for_bad_body(client, monkeypatch):
    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["model"] == "unsupported-model":
            return _json_response(
                {"error": {"message": f"image_url is not supported by this model; key={SAVED_KEY}"}}, 400
            )
        return _json_response({"error": {"message": "unauthorized"}}, 401)

    _patch_transport(monkeypatch, handler)

    unsupported = client.post("/api/vision/check", json={"model": "unsupported-model"})
    assert unsupported.status_code == 200
    data = unsupported.json()
    assert data["supported"] is False and data["configured"] is True
    assert data["reason"].startswith("模型不支持图片输入：LLM HTTP 400:") and "image_url" in data["reason"]
    assert "***" in data["reason"] and SAVED_KEY not in unsupported.text

    auth_fail = client.post("/api/vision/check", json={"model": "auth-fail-model"})
    assert auth_fail.status_code == 200
    failure = auth_fail.json()
    assert failure["supported"] is None and failure["configured"] is True
    assert failure["reason"].startswith("无法完成视觉能力检查：LLM HTTP 401:")
    assert failure["cached"] is False and SAVED_KEY not in auth_fail.text

    # Pydantic shape errors are still 422
    assert client.post("/api/vision/check", json={"base_url": "ftp://example.com"}).status_code == 422
    assert client.post("/api/vision/check", json={"model": 123}).status_code == 422
    assert client.post("/api/vision/check", json={"api_key": ["not", "a", "string"]}).status_code == 422
    assert client.post("/api/vision/check", json={"base_url": "https://x.example/v1", "model": "m" * 201}).status_code == 422


def test_vision_check_endpoint_cache_mode_config_complete_still_probes(client, monkeypatch):
    # Saved mode is cache, endpoint is complete: the probe must still report truthfully and expose mode=cache.
    _saved_settings(client, mode="cache", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        return _json_response(_completion("Red."))

    _patch_transport(monkeypatch, handler)
    result = client.post("/api/vision/check")
    assert result.status_code == 200
    data = result.json()
    assert data["supported"] is True and data["configured"] is True and data["mode"] == "cache"
    assert data["cached"] is False and len(seen) == 1
    # incomplete cache-mode config -> supported None / configured False without network
    saved = _saved_settings(client, mode="cache", base_url="", model="", api_key="")
    assert saved["configured"] is False
    missing = client.post("/api/vision/check")
    assert missing.status_code == 200
    assert missing.json()["supported"] is None and missing.json()["configured"] is False
    assert missing.json()["reason"].startswith("未配置 LLM") and len(seen) == 1


def test_put_settings_clears_vision_cache(client, monkeypatch):
    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        return _json_response(_completion("Red."))

    _patch_transport(monkeypatch, handler)
    assert client.post("/api/vision/check").json()["cached"] is False and len(seen) == 1
    assert client.post("/api/vision/check").json()["cached"] is True and len(seen) == 1
    # Any PUT (even re-saving the same model) invalidates cached probe results.
    updated = client.put("/api/settings/llm", json={"model": "demo-vl"})
    assert updated.status_code == 200
    after = client.post("/api/vision/check")
    assert after.json()["cached"] is False and len(seen) == 2


# =========================================================================== D. cad_generator with image


def test_generate_cad_with_image_streams_multimodal_request_and_publishes_input_png(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch)
    prepared = prepare_image(_tiny_png_data_url(), "C:\\photos\\bracket.png")
    calls = _fake_stream_llm(monkeypatch, [GOOD_SCRIPT])
    _fake_cad_run(monkeypatch, image_assumption="根据参考图假定外形120×120×12mm。")
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []

    result = generate_cad(PROMPT, task["id"], settings, on_event=events.append, material="6061", image=prepared)

    assert set(result) == RESULT_KEYS
    assert result["source"] == "llm" and result["retries"] == 0 and result["model"] == "demo-vl"
    assert result["assumptions"] == ["根据参考图假定外形120×120×12mm。"]
    assert result["input_image_url"] == f"/files/{task['id']}/final/input.png"
    assert result["input_image"] == image_meta(prepared)
    assert result["input_image"]["name"] == "bracket.png"
    assert result["input_image"]["bytes"] == len(prepared["bytes"])
    assert result["input_image"]["sha256"] == prepared["sha256"]
    serialized = json.dumps(result, ensure_ascii=False)
    assert "data:image" not in serialized and prepared["data_url"].split(",", 1)[1][:32] not in serialized

    final_png = settings.files_dir / task["id"] / "final" / "input.png"
    assert final_png.is_file() and final_png.read_bytes() == prepared["bytes"]
    # diagnostics copy is only for failures
    assert not (settings.data_dir / "diagnostics" / task["id"] / "input.png").exists()

    # LLM request is multimodal: text part (prompt + image instructions + material) then image_url
    assert len(calls) == 1
    messages = calls[0]["messages"]
    assert messages[0]["role"] == "system" and messages[0]["content"] == cad_generator.SYSTEM_PROMPT
    user = messages[1]
    assert user["role"] == "user" and isinstance(user["content"], list) and len(user["content"]) == 2
    text_part, image_part = user["content"]
    assert text_part["type"] == "text"
    assert PROMPT in text_part["text"]
    assert "The user supplied a reference photo/drawing of the part." in text_part["text"]
    assert "Infer geometry, features, material and approximate dimensions from the image" in text_part["text"]
    assert "PARAMS[\"assumptions\"]" in text_part["text"]
    assert "honor the user's text prompt as well" in text_part["text"]
    assert "Material: 6061-T6 铝合金" in text_part["text"] and "GB/T 3191-2019" in text_part["text"]
    assert image_part == {"type": "image_url", "image_url": {"url": prepared["data_url"]}}

    # streamed events stay the same frames/keys (llm_delta never carries image data)
    stages = [(e["data"]["stage"], e["data"]["status"]) for e in events if e["event"] == "stage"]
    assert stages == [
        ("understand", "start"), ("understand", "done"),
        ("llm", "start"), ("llm", "done"),
        ("validate", "start"), ("validate", "done"),
        ("run", "start"), ("run", "done"),
    ]
    assert all("data:image" not in e["data"]["text"] for e in events if e["event"] == "llm_delta")
    deltas = "".join(e["data"]["text"] for e in events if e["event"] == "llm_delta")
    assert deltas == GOOD_SCRIPT


def test_generate_cad_with_image_retry_keeps_multimodal_content_list(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=3)
    prepared = prepare_image(_tiny_png_data_url(), "part.jpg")
    calls = _fake_stream_llm(monkeypatch, [BAD_SCRIPT, GOOD_SCRIPT])
    tags = _fake_cad_run(monkeypatch, fail_first=True)
    task = create_task(settings.db_path, PROMPT)

    result = generate_cad(PROMPT, task["id"], settings, on_event=lambda e: None, image=prepared)

    assert result["source"] == "llm" and result["retries"] == 1 and result["model"] == "demo-vl"
    assert len(calls) == 2 and tags == ["a1", "a2"]
    first_user = calls[0]["messages"][1]
    assert isinstance(first_user["content"], list)
    assert first_user["content"][1]["image_url"]["url"] == prepared["data_url"]
    second = calls[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    # the original multimodal user content list is preserved verbatim across the retry
    assert second[1]["content"] == first_user["content"]
    assert second[2]["content"] == BAD_SCRIPT[:8000]
    assert isinstance(second[3]["content"], str)
    assert "ZeroDivisionError" in second[3]["content"] and "The script failed. Fix it" in second[3]["content"]
    assert "data:image" not in second[2]["content"] and "data:image" not in second[3]["content"]
    assert result["attempts"][0]["ok"] is False and result["attempts"][1]["ok"] is True
    assert "ZeroDivisionError" in result["attempts"][0]["error"]
    assert result["input_image_url"] == f"/files/{task['id']}/final/input.png"
    assert result["input_image"] == image_meta(prepared)
    assert (settings.files_dir / task["id"] / "final" / "input.png").read_bytes() == prepared["bytes"]


def test_image_generation_trace_and_diagnostics_never_embed_base64_or_key(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=2)
    prepared = prepare_image(_tiny_png_data_url(size=(48, 32)), "drawing.png")
    b64_payload = prepared["data_url"].split(",", 1)[1]
    _fake_stream_llm(monkeypatch, [BAD_SCRIPT, GOOD_SCRIPT])
    _fake_cad_run(monkeypatch, fail_first=True)
    task = create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT, None)

    result = generate_cad(PROMPT, task["id"], settings, on_event=lambda e: None, trace=trace, image=prepared)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 1
    assert result["input_image_url"] == f"/files/{task['id']}/final/input.png"
    trace_text = trace_file.read_text(encoding="utf-8")
    for forbidden in ("data:image", "base64,", b64_payload[:32], SECRET):
        assert forbidden not in trace_text
    events = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
    types = [e["type"] for e in events]
    assert types[0] == "run_start" and types[-1] == "run_done"
    for expected in ("llm_request", "llm_delta", "llm_response", "extract", "validate", "cad_run", "retry_feedback"):
        assert expected in types, expected
    run_start = events[0]
    assert run_start["input_image"] == image_meta(prepared)
    assert "drawing.png" in json.dumps(run_start, ensure_ascii=False)
    assert b64_payload[:16] not in json.dumps(run_start)

    placeholder = f"<image:image/png, {len(prepared['bytes']) / 1024:.1f} KB>"
    requests_ = [e for e in events if e["type"] == "llm_request"]
    assert len(requests_) == 2
    for req in requests_:
        snapshot = req["messages"]
        assert snapshot[0]["content"] == cad_generator.SYSTEM_PROMPT
        user = snapshot[1]
        assert user["role"] == "user" and isinstance(user["content"], list)
        assert user["content"][0]["type"] == "text" and PROMPT in user["content"][0]["text"]
        assert user["content"][1] == {"type": "image_url", "image_url": {"url": placeholder}}
        assert "data:image" not in json.dumps(req, ensure_ascii=False)
        assert isinstance(req["message_chars"], int) and req["message_chars"] > 0
        # non-Ark/Doubao endpoints never get thinking suppression
        assert req["thinking_disabled"] is False and req["thinking"] == "default"
    # after a retry the snapshot still holds the sanitised multimodal initial user + text-only fix
    second = requests_[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    assert isinstance(second[1]["content"], list) and second[1]["content"][1]["image_url"]["url"] == placeholder
    assert isinstance(second[2]["content"], str) and isinstance(second[3]["content"], str)
    run_done = events[-1]
    assert run_done["input_image_url"] == result["input_image_url"]
    assert run_done["input_image"] == image_meta(prepared)

    # diagnostics document / Markdown / ZIP bundle
    save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    diag = build_diagnostics(task["id"], settings)
    assert diag["final"]["input_image_url"] == result["input_image_url"]
    assert diag["final"]["input_image"] == image_meta(prepared)
    assert diag["generation"]["input_image"] == image_meta(prepared)
    assert len(diag["attempts"]) == 2
    for attempt in diag["attempts"]:
        assert attempt["messages"] is not None
        assert "data:image" not in json.dumps(attempt["messages"], ensure_ascii=False)
        assert placeholder in json.dumps(attempt["messages"], ensure_ascii=False)
    diag_text = json.dumps(diag, ensure_ascii=False)
    markdown = render_markdown(diag)
    assert "<image:image/png," in diag_text
    assert "参考图 (input image)" in markdown and result["input_image_url"] in markdown and "drawing.png" in markdown
    for blob in (diag_text, markdown):
        for forbidden in ("data:image", "base64,", b64_payload[:32], SECRET):
            assert forbidden not in blob

    bundle = build_bundle(task["id"], settings)
    assert isinstance(bundle, bytes) and len(bundle) > 100
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        names = archive.namelist()
        assert "diagnostics.json" in names and "report.md" in names and "events.jsonl" in names
        assert "attempts/attempt-01/messages.json" in names and "attempts/attempt-02/messages.json" in names
        assert not any(name.endswith("input.png") for name in names)  # binary image not bundled
        for name in names:
            text = archive.read(name).decode("utf-8", errors="ignore")
            for forbidden in ("data:image", "base64,", b64_payload[:32], SECRET):
                assert forbidden not in text, f"{forbidden!r} leaked in {name}"
        messages_json = json.loads(archive.read("attempts/attempt-01/messages.json").decode("utf-8"))
        assert messages_json[1]["content"][1]["image_url"]["url"] == placeholder


def test_image_generation_failure_retries_transient_errors_then_raises_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=2)
    prepared = prepare_image(_tiny_png_data_url(), "part.png")
    calls = _fake_stream_llm(monkeypatch, [LLMError("LLM HTTP 500: provider down")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("CAD worker / cached fallback must not run for a failed image generation")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, on_event=events.append, trace=trace, image=prepared)
    trace.close()

    message = str(excinfo.value)
    assert message.startswith("按图片生成失败：")
    assert "LLM 多次尝试未能生成可用脚本" in message and "未使用离线缓存兜底" in message
    assert "共 3 次尝试" in message and "LLM HTTP 500: provider down" in message
    # 1 initial + 2 retries = 3 LLM attempts for a non-definitive error, no extra fallback call
    assert len(calls) == 3
    assert not any(e["event"] == "stage" and e["data"]["stage"] == "fallback" for e in events)
    assert not any(e["event"] == "attempt" and e["data"]["source"] == "fallback" for e in events)
    attempts = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts) == 3 and all(a["source"] == "llm" and a["ok"] is False for a in attempts)
    assert [a["attempt_no"] for a in attempts] == [1, 2, 3]
    db_attempts = list_attempts(settings.db_path, task["id"])
    assert len(db_attempts) == 3 and all(row["source"] == "llm" and row["ok"] is False for row in db_attempts)

    # nothing published to final/; the reference PNG is kept only in the diagnostics directory
    assert not (settings.files_dir / task["id"] / "final" / "input.png").exists()
    assert not (settings.files_dir / task["id"] / "final").exists()
    diag_png = settings.data_dir / "diagnostics" / task["id"] / "input.png"
    assert diag_png.is_file() and diag_png.read_bytes() == prepared["bytes"]
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    trace_types = [e["type"] for e in trace_events]
    assert "run_error" in trace_types and "fallback" not in trace_types
    assert trace_types[-1] == "run_error"
    assert "按图片生成失败" in trace_events[-1]["error"]
    assert "data:image" not in trace_file.read_text(encoding="utf-8")
    # diagnostics bundle/report never include the image bytes either
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None and diag["generation"] is None
    # server-side trace snapshot has the placeholder, not raw base64
    req = next(e for e in trace_events if e["type"] == "llm_request")
    assert req["messages"][1]["content"][1]["image_url"]["url"].startswith("<image:image/png,")


def test_image_generation_auth_failure_fails_fast_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=3)
    prepared = prepare_image(_tiny_png_data_url(), "part.png")
    calls = _fake_stream_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no CAD worker or fallback may run for a failed image generation")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []
    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, on_event=events.append, image=prepared)
    message = str(excinfo.value)
    assert message.startswith("按图片生成失败：")
    assert "共 1 次尝试" in message and "LLM HTTP 401: unauthorized" in message and "未使用离线缓存兜底" in message
    assert len(calls) == 1  # definitive auth error: fail fast, no identical retries
    assert not any(e["event"] == "stage" and e["data"]["stage"] == "fallback" for e in events)
    assert not (settings.files_dir / task["id"] / "final" / "input.png").exists()
    assert (settings.data_dir / "diagnostics" / task["id"] / "input.png").is_file()


def test_image_generation_without_usable_llm_raises_without_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "cache")
    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)
    prepared = prepare_image(_tiny_png_data_url(), "ref.png")

    def forbidden_run(*args, **kwargs):
        raise AssertionError("cached fallback must never run for image generation")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, image=prepared)
    message = str(excinfo.value)
    assert message.startswith("按图片生成失败：LLM 不可用")
    assert "未使用离线缓存兜底" in message
    assert not (settings.files_dir / task["id"] / "final" / "input.png").exists()
    assert (settings.data_dir / "diagnostics" / task["id"] / "input.png").is_file()
    assert list_attempts(settings.db_path, task["id"]) == []


def test_generate_cad_with_image_sync_path_uses_multimodal_chat_completion(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=0)
    prepared = prepare_image(_tiny_png_data_url(), "ref.png")
    calls: list[dict] = []

    def fake_chat(cfg, messages, *, timeout_s=None, temperature=None, max_tokens=None):
        calls.append({"messages": copy.deepcopy(messages), "cfg": cfg})
        return ChatResult(content=GOOD_SCRIPT, model="demo-vl")

    def forbidden_stream(*args, **kwargs):
        raise AssertionError("stream_chat_completion must not be used without on_event")

    monkeypatch.setattr(cad_generator, "chat_completion", fake_chat)
    monkeypatch.setattr(cad_generator, "stream_chat_completion", forbidden_stream)
    _fake_cad_run(monkeypatch)
    task = create_task(settings.db_path, PROMPT)

    result = generate_cad(PROMPT, task["id"], settings, image=prepared)

    assert result["source"] == "llm" and result["model"] == "demo-vl" and result["retries"] == 0
    assert len(calls) == 1 and isinstance(calls[0]["messages"][1]["content"], list)
    assert calls[0]["messages"][1]["content"][1]["image_url"]["url"] == prepared["data_url"]
    assert result["input_image_url"] == f"/files/{task['id']}/final/input.png"
    assert result["input_image"] == image_meta(prepared)
    assert (settings.files_dir / task["id"] / "final" / "input.png").read_bytes() == prepared["bytes"]


def test_text_only_generation_removes_stale_reference_image_and_sets_null_fields(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=0)
    prepared = prepare_image(_tiny_png_data_url(), "ref.png")
    calls = _fake_stream_llm(monkeypatch, [GOOD_SCRIPT])
    _fake_cad_run(monkeypatch)
    task = create_task(settings.db_path, PROMPT)
    stale = settings.files_dir / task["id"] / "final" / "input.png"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(prepared["bytes"])

    result = generate_cad(PROMPT, task["id"], settings, on_event=lambda e: None)

    assert result["source"] == "llm" and result["input_image_url"] is None and result["input_image"] is None
    assert set(result) == RESULT_KEYS
    assert not stale.exists()
    # LLM request for text-only runs stays a plain string (unchanged behaviour)
    assert len(calls) == 1 and isinstance(calls[0]["messages"][1]["content"], str)
    assert "image_url" not in calls[0]["messages"][1]["content"]

    # Fallback (cache-mode) success on the same task also drops a stale reference image.
    stale.write_bytes(prepared["bytes"])
    monkeypatch.setenv("LLM_MODE", "cache")
    cache_settings = get_settings()
    cache_settings.ensure_dirs()
    init_db(cache_settings.db_path)
    fallback_result = generate_cad(PROMPT, task["id"], cache_settings)
    assert fallback_result["source"] == "fallback"
    assert fallback_result["input_image_url"] is None and fallback_result["input_image"] is None
    assert not stale.exists()


# =========================================================================== E. API routes


def test_generate_request_image_field_validation():
    req = GenerateRequest(prompt="  make part  ", image_data_url="   ", image_name="  ")
    assert req.prompt == "make part" and req.image_data_url is None and req.image_name is None
    req2 = GenerateRequest(prompt="p", image_data_url="  data:image/png;base64,AAAA  ", image_name="  ref.png  ")
    assert req2.image_data_url == "data:image/png;base64,AAAA" and req2.image_name == "ref.png"
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        GenerateRequest(prompt="p", image_name="a" * 121)
    with pytest.raises(ValidationError):
        GenerateRequest(prompt="p", image_data_url="x" * 12_000_001)


def test_generate_with_image_in_cache_mode_returns_422_json_before_creating_task(client):
    url = _tiny_png_data_url()
    before = client.get("/api/tasks").json()["tasks"]
    for path in ("/api/generate", "/api/generate/stream"):
        response = client.post(path, json={"prompt": PROMPT, "image_data_url": url, "image_name": "ref.png"})
        assert response.status_code == 422, response.text[:500]
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()
        assert body["detail"] == IMAGE_CACHE_MODE_DETAIL
        assert "离线缓存模式" in body["detail"] and "设置 → 模型" in body["detail"]
        assert "Qwen-VL" in body["detail"] and "豆包视觉" in body["detail"]
    after = client.get("/api/tasks").json()["tasks"]
    assert len(after) == len(before)  # preflight failure never creates a task


def test_generate_with_invalid_image_returns_422_detail_before_mode_check(client):
    before = client.get("/api/tasks").json()["tasks"]
    for path in ("/api/generate", "/api/generate/stream"):
        svg = client.post(path, json={"prompt": PROMPT, "image_data_url": "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4="})
        assert svg.status_code == 422 and svg.headers["content-type"].startswith("application/json")
        assert "仅支持 PNG / JPEG / WebP" in svg.json()["detail"]
        assert "离线缓存模式" not in svg.json()["detail"]  # image validation happens first

        garbled = client.post(path, json={"prompt": PROMPT, "image_data_url": "data:image/png;base64,@@@not-base64"})
        assert garbled.status_code == 422
        assert "Base64" in garbled.json()["detail"]

        not_image = client.post(path, json={"prompt": PROMPT, "image_data_url": _data_url(b"plain text", "image/png")})
        assert not_image.status_code == 422 and "无法解码" in not_image.json()["detail"]

    assert len(client.get("/api/tasks").json()["tasks"]) == len(before)


def test_generate_preflight_unconfigured_llm_returns_422(client, monkeypatch):
    # auto mode, remote base_url, model set, but NO api key -> not configured
    response = client.put(
        "/api/settings/llm",
        json={"mode": "auto", "base_url": "https://api.example.com/v1", "model": "demo-vl", "api_key": ""},
    )
    assert response.status_code == 200 and response.json()["configured"] is False
    url = _tiny_png_data_url()
    for path in ("/api/generate", "/api/generate/stream"):
        resp = client.post(path, json={"prompt": PROMPT, "image_data_url": url})
        assert resp.status_code == 422 and resp.headers["content-type"].startswith("application/json")
        detail = resp.json()["detail"]
        assert detail.startswith("按图片生成需要调用支持视觉的 LLM：当前 LLM 未配置完整")
        assert "Base URL" in detail and "API Key" in detail and "Qwen-VL" in detail
    assert client.get("/api/tasks").json()["tasks"] == []


def test_generate_preflight_non_vision_model_returns_422_without_creating_task(client, monkeypatch):
    from app.routes import generate as generate_routes

    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="text-only-model", api_key=SAVED_KEY)
    url = _tiny_png_data_url()
    seen_cfgs: list[LLMConfig] = []
    check_result = {
        "supported": False, "configured": True, "mode": "auto", "model": "text-only-model",
        "reason": "模型不支持图片输入：LLM HTTP 400: Invalid content type image_url", "latency_ms": 12, "cached": False,
    }

    def fake_check(cfg):
        seen_cfgs.append(cfg)
        return dict(check_result)

    monkeypatch.setattr(generate_routes, "check_vision_support", fake_check)
    response = client.post("/api/generate", json={"prompt": PROMPT, "image_data_url": url})
    assert response.status_code == 422 and response.headers["content-type"].startswith("application/json")
    assert response.json()["detail"] == (
        "当前模型 text-only-model 未通过视觉能力检查，无法根据图片生成："
        "模型不支持图片输入：LLM HTTP 400: Invalid content type image_url。"
        "请在「设置 → 模型」改用支持视觉输入的模型"
    )
    assert len(seen_cfgs) == 1 and seen_cfgs[0].model == "text-only-model" and seen_cfgs[0].configured() is True
    assert SAVED_KEY not in response.text
    assert client.get("/api/tasks").json()["tasks"] == []

    # Inconclusive probe (supported=None) via monkeypatch on the vision module -> stream route 422 JSON.
    monkeypatch.setattr(generate_routes, "check_vision_support", generate_routes._ORIGINAL_CHECK_VISION_SUPPORT)

    def fake_check_none(cfg):
        return {
            "supported": None, "configured": True, "mode": "auto", "model": "text-only-model",
            "reason": "无法完成视觉能力检查：LLM HTTP 401: unauthorized", "latency_ms": 30, "cached": False,
        }

    monkeypatch.setattr(vision_module, "check_vision_support", fake_check_none)
    stream_resp = client.post("/api/generate/stream", json={"prompt": PROMPT, "image_data_url": url})
    assert stream_resp.status_code == 422
    assert stream_resp.headers["content-type"].startswith("application/json")
    assert stream_resp.json()["detail"] == (
        "当前模型 text-only-model 未通过视觉能力检查，无法根据图片生成："
        "无法完成视觉能力检查：LLM HTTP 401: unauthorized。"
        "请在「设置 → 模型」改用支持视觉输入的模型"
    )
    assert client.get("/api/tasks").json()["tasks"] == []


def test_generate_with_image_success_sync_and_stream(client, monkeypatch):
    from app.routes import generate as generate_routes

    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    raw_url = _tiny_png_data_url(size=(24, 18), color=(255, 0, 0))
    expected_image = prepare_image(raw_url, "C:\\drop\\bracket.png")
    seen: list[dict] = []
    vision_calls: list[LLMConfig] = []

    def fake_check(cfg):
        vision_calls.append(cfg)
        return {
            "supported": True, "configured": True, "mode": "auto", "model": "demo-vl",
            "reason": None, "latency_ms": 7, "cached": False,
        }

    def fake_generate(prompt, task_id, settings_arg, on_event=None, material=None, trace=None, image=None):
        seen.append({"prompt": prompt, "task_id": task_id, "material": material,
                     "stream": on_event is not None, "trace": trace is not None, "image": image})
        if on_event is not None:
            on_event({"event": "llm_delta", "data": {"attempt": 1, "text": "ok"}})
        return {
            "task_id": task_id, "prompt": prompt, "script": GOOD_SCRIPT,
            "stl_url": f"/files/{task_id}/final/part.stl", "step_url": f"/files/{task_id}/final/part.step",
            "drawing_dxf_url": f"/files/{task_id}/final/drawing.dxf",
            "drawing_svg_url": f"/files/{task_id}/final/drawing.svg",
            "drawing_error": None, "params": {"shape": "square_flange"},
            "retries": 0, "source": "llm", "model": "demo-vl", "metrics": {}, "attempts": [],
            "material": {"id": "45", "name": "45钢", "source": "default"}, "assumptions": [],
            "input_image_url": f"/files/{task_id}/final/input.png",
            "input_image": image_meta(image),
        }

    monkeypatch.setattr(generate_routes, "check_vision_support", fake_check)
    monkeypatch.setattr(generate_routes, "generate_cad", fake_generate)

    # ---- sync /api/generate
    sync_resp = client.post(
        "/api/generate",
        json={"prompt": PROMPT, "material": "6061", "image_data_url": "  " + raw_url + "  ", "image_name": "C:\\drop\\bracket.png"},
    )
    assert sync_resp.status_code == 200, sync_resp.text[:800]
    payload = sync_resp.json()
    task_id = payload["task_id"]
    assert payload["input_image_url"] == f"/files/{task_id}/final/input.png"
    assert payload["input_image"] == image_meta(expected_image)
    assert payload["input_image"]["name"] == "bracket.png" and payload["input_image"]["width"] == 24
    assert set(payload["input_image"]) == {"name", "mime", "width", "height", "bytes", "sha256"}
    assert "data:image" not in sync_resp.text and SAVED_KEY not in sync_resp.text
    assert len(seen) == 1
    captured = seen[0]
    assert captured["stream"] is False and captured["trace"] is True and captured["material"] == "6061"
    assert captured["prompt"] == PROMPT
    assert captured["image"]["name"] == "bracket.png" and captured["image"]["mime"] == "image/png"
    assert captured["image"]["data_url"] == expected_image["data_url"]
    assert captured["image"]["bytes"] == expected_image["bytes"]
    assert captured["image"]["width"] == 24 and captured["image"]["height"] == 18
    assert len(vision_calls) == 1 and vision_calls[0].model == "demo-vl" and vision_calls[0].mode == "auto"

    stored = client.get(f"/api/tasks/{task_id}").json()
    assert stored["generate"] == payload and stored["status"] == "generated"
    trace_file = get_settings().data_dir / "diagnostics" / task_id / "trace.jsonl"
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [e["type"] for e in trace_events] == ["vision_check"]
    assert trace_events[0]["supported"] is True and trace_events[0]["model"] == "demo-vl"
    assert trace_events[0]["latency_ms"] == 7 and trace_events[0]["cached"] is False
    assert raw_url.split(",", 1)[1][:24] not in trace_file.read_text(encoding="utf-8")

    # ---- streaming /api/generate/stream
    stream_resp = client.post(
        "/api/generate/stream",
        json={"prompt": PROMPT, "image_data_url": raw_url, "image_name": "bracket.png"},
    )
    assert stream_resp.status_code == 200
    assert stream_resp.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream_resp.text)
    stream_task_id = frames[0][1]["task_id"]
    assert frames[0][0] == "task" and stream_task_id != task_id
    assert frames[0][0] == "task" and any(name == "llm_delta" for name, _ in frames)
    assert frames[-1][0] == "result"
    result = frames[-1][1]
    assert result["task_id"] == stream_task_id
    assert result["input_image_url"] == f"/files/{stream_task_id}/final/input.png"
    assert result["input_image"] == image_meta(expected_image)
    assert len(seen) == 2
    assert seen[1]["stream"] is True and seen[1]["trace"] is True and seen[1]["task_id"] == stream_task_id
    assert seen[1]["image"]["name"] == "bracket.png" and seen[1]["image"]["data_url"] == expected_image["data_url"]
    assert "data:image" not in stream_resp.text
    stored_stream = client.get(f"/api/tasks/{stream_task_id}").json()
    assert stored_stream["generate"]["input_image_url"] == result["input_image_url"]


def test_generate_with_image_llm_failure_returns_500_and_sse_error_frame(client, monkeypatch):
    from app.routes import generate as generate_routes

    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    url = _tiny_png_data_url()
    failure_message = (
        "按图片生成失败：LLM 多次尝试未能生成可用脚本（共 4 次尝试，末次错误：LLM HTTP 401: unauthorized）；"
        "未使用离线缓存兜底"
    )

    def fake_check(cfg):
        return {"supported": True, "configured": True, "mode": "auto", "model": "demo-vl",
                "reason": None, "latency_ms": 5, "cached": False}

    def failing_generate(prompt, task_id, settings_arg, on_event=None, material=None, trace=None, image=None):
        raise RuntimeError(failure_message)

    monkeypatch.setattr(generate_routes, "check_vision_support", fake_check)
    monkeypatch.setattr(generate_routes, "generate_cad", failing_generate)

    sync_resp = client.post("/api/generate", json={"prompt": PROMPT, "image_data_url": url})
    assert sync_resp.status_code == 500
    assert sync_resp.json() == {"detail": f"CAD generation failed: {failure_message}"}
    task_id = next(t["id"] for t in client.get("/api/tasks").json()["tasks"] if t["has_generate"] is False)
    assert client.get(f"/api/tasks/{task_id}").json()["generate"] is None

    stream_resp = client.post("/api/generate/stream", json={"prompt": PROMPT, "image_data_url": url})
    assert stream_resp.status_code == 200
    assert stream_resp.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream_resp.text)
    stream_task_id = frames[0][1]["task_id"]
    assert frames[-1] == ("error", {"detail": f"CAD generation failed: {failure_message}"})
    detail = client.get(f"/api/tasks/{stream_task_id}").json()
    assert detail["generate"] is None and detail["status"] == "created"


# =========================================================================== F. edits + report


def test_edit_preserves_reference_image_fields_and_final_input_png(client):
    gen = client.post("/api/generate", json={"prompt": PROMPT}).json()
    task_id = gen["task_id"]
    assert set(gen) == RESULT_KEYS and gen["input_image_url"] is None and gen["input_image"] is None
    settings = get_settings()
    expected_meta = image_meta(prepare_image(_tiny_png_data_url(), "ref.png"))
    png_bytes = prepare_image(_tiny_png_data_url(), "ref.png")["bytes"]
    final_png = settings.files_dir / task_id / "final" / "input.png"
    final_png.write_bytes(png_bytes)

    # emulate a stored image-generation payload for this task (same DB row + final/input.png)
    task = get_task(settings.db_path, task_id)
    stored = dict(task["generate"])
    stored["input_image_url"] = f"/files/{task_id}/final/input.png"
    stored["input_image"] = dict(expected_meta)
    save_task_stage(settings.db_path, task_id, "generate", stored, "generated")

    edited = client.post(f"/api/tasks/{task_id}/edit", json={"kind": "cad", "params": {"center_bore_d_mm": 35.0}})
    assert edited.status_code == 200, edited.text[:1500]
    after = edited.json()
    assert set(after) == RESULT_KEYS
    assert after["params"]["center_bore_d_mm"] == 35.0
    # reference image provenance survives the edit; the PNG file is untouched
    assert after["input_image_url"] == f"/files/{task_id}/final/input.png"
    assert after["input_image"] == expected_meta
    assert final_png.is_file() and final_png.read_bytes() == png_bytes
    served = client.get(after["input_image_url"])
    assert served.status_code == 200 and served.content == png_bytes
    persisted = client.get(f"/api/tasks/{task_id}").json()["generate"]
    assert persisted["input_image_url"] == after["input_image_url"] and persisted["input_image"] == expected_meta
    report = client.get(f"/api/report/{task_id}")
    assert report.status_code == 409  # report still requires simulation, unrelated to the image


def _report_task(*, image_url: str | None = None, image_meta_value: dict | None = None) -> dict:
    return {
        "id": "tsk_ref01",
        "prompt": PROMPT,
        "generate": {
            "source": "llm",
            "retries": 0,
            "model": "demo-vl",
            "stl_url": "/files/tsk_ref01/final/part.stl",
            "step_url": "/files/tsk_ref01/final/part.step",
            "params": {"center_bore_d_mm": 30.0},
            "metrics": {"triangles": 100},
            "input_image_url": image_url,
            "input_image": image_meta_value,
        },
        "process": {"steps": [], "summary": ""},
        "simulate": {
            "steps": [],
            "kpi": {
                "cycle_time": 60.0, "ng_rate": 0.0, "bottleneck": "S1", "throughput_units": 10,
                "scrap_units": 0, "lead_time_s": 100.0, "lead_time_p95_s": 120.0,
                "max_utilization": 0.2, "stations": [],
            },
            "trace": [],
            "meta": {"source": "local-fallback", "workpieces": 10},
        },
    }


def test_report_exposes_reference_image_url_metadata_and_html_link():
    meta = {"name": "bracket.png", "mime": "image/png", "width": 24, "height": 18, "bytes": 150, "sha256": "a" * 64}
    report = build_report(_report_task(image_url="/files/tsk_ref01/final/input.png", image_meta_value=meta))
    assert report["part"]["input_image_url"] == "/files/tsk_ref01/final/input.png"
    assert report["part"]["input_image"] == meta
    html = render_report_html(report)
    assert 'href="/files/tsk_ref01/final/input.png"' in html
    assert "参考图" in html and "input.png" in html

    legacy = build_report(_report_task())
    assert legacy["part"]["input_image_url"] is None and legacy["part"]["input_image"] is None
    legacy_html = render_report_html(legacy)
    assert "参考图" not in legacy_html and "input.png" not in legacy_html


# =========================================================================== G. unmatched cached fallback


def _cache_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_MODE", "cache")
    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    monkeypatch.setenv("LLM_MAX_RETRIES", "3")
    current = get_settings()
    current.ensure_dirs()
    init_db(current.db_path)
    return current


@pytest.mark.parametrize(
    ("prompt", "expected_id"),
    [
        ("方形法兰盘，中心孔30mm，四角4个M8安装孔", "square_flange"),
        ("方形法兰盘，中心孔30mm，四角4个M8安装孔，材料 304 不锈钢", "square_flange"),
        ("L 型支架，底板 80×60×8mm，立板高 50mm", "l_bracket"),
        ("L型安装支架 100x60", "l_bracket"),
        ("圆柱轴套，外径 50mm，内径 25mm，长 40mm", "bushing"),
        ("阶梯轴，总长 120mm，中间直径 30mm，带键槽", "stepped_shaft"),
        ("铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm", "heat_sink"),
        ("轴承座，中心孔 30mm，底板 120×40×12mm", "bearing_block"),
    ],
)
def test_match_fallback_with_score_matches_all_six_examples(prompt, expected_id):
    case, score = match_fallback_with_score(prompt)
    assert case is not None and case.id == expected_id and score > 0
    # match_fallback keeps its best-match behaviour for direct callers
    assert match_fallback(prompt).id == expected_id


@pytest.mark.parametrize(
    "prompt",
    ["生成一个高端显卡外壳", "做个鼠标", "机械臂关节", "", "   ", "hello world", "显卡背板"],
)
def test_match_fallback_with_score_unmatched_returns_none_zero(prompt):
    case, score = match_fallback_with_score(prompt)
    assert case is None and score == 0
    # backwards compatibility: direct callers of match_fallback still get the default flange
    assert match_fallback(prompt).id == "square_flange"


def test_cache_mode_unmatched_prompt_raises_instead_of_flange_fallback(tmp_path, monkeypatch):
    settings = _cache_settings(tmp_path, monkeypatch)
    prompt = "生成一个高端显卡外壳"
    prepared_error = FALLBACK_UNMATCHED_MESSAGE

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached script (flange or otherwise) may run for an unmatched prompt")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)
    events: list[dict] = []

    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(prompt, task["id"], settings, on_event=events.append, trace=trace)
    trace.close()

    message = str(excinfo.value)
    assert message == prepared_error
    assert message.startswith("离线缓存兜底无法匹配当前需求")
    assert "仅支持 6 个内置示例零件" in message and "请在「设置 → 模型」配置并启用 LLM" in message

    # stages: understand -> fallback start -> fallback error (no fallback done, no validate/run/llm)
    stages = [(e["data"]["stage"], e["data"]["status"]) for e in events if e["event"] == "stage"]
    assert stages == [("understand", "start"), ("understand", "done"), ("fallback", "start"), ("fallback", "error")]
    fallback_error = next(
        e["data"] for e in events
        if e["event"] == "stage" and e["data"]["stage"] == "fallback" and e["data"]["status"] == "error"
    )
    assert set(fallback_error) == {"stage", "status", "duration_ms", "triangles", "error"}
    assert fallback_error["triangles"] is None and fallback_error["error"] == message
    assert isinstance(fallback_error["duration_ms"], int)
    attempts_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts_events) == 1
    assert set(attempts_events[0]) == {"attempt_no", "source", "ok", "error", "duration_ms"}
    assert attempts_events[0]["attempt_no"] == 1 and attempts_events[0]["source"] == "fallback"
    assert attempts_events[0]["ok"] is False and attempts_events[0]["error"] == message

    # DB attempt recorded as failed fallback with no script
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1
    assert rows[0]["source"] == "fallback" and rows[0]["ok"] is False
    assert rows[0]["error"] == message and rows[0]["script"] is None

    # trace: failed fallback event, no cad_run/run_done, run_error via existing wrapper
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_error"
    assert "fallback" in types and "cad_run" not in types and "run_done" not in types
    fallback_event = next(e for e in trace_events if e["type"] == "fallback")
    assert fallback_event["attempt_no"] == 1 and fallback_event["ok"] is False
    assert fallback_event["case_id"] is None and fallback_event["script"] is None and fallback_event["script_chars"] == 0
    assert fallback_event["matched_score"] == 0 and fallback_event["error"] == message
    assert trace_events[-1]["error"] == message

    # nothing published to final/
    assert not (settings.files_dir / task["id"] / "final").exists()
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()
    assert not (settings.files_dir / task["id"] / "final" / "drawing.svg").exists()

    # diagnostics: failed fallback attempt + error + trace events, no generation payload
    diag = build_diagnostics(task["id"], settings)
    assert diag is not None and diag["generation"] is None and diag["final"] is None
    assert diag["trace_available"] is True
    assert len(diag["attempts"]) == 1
    attempt = diag["attempts"][0]
    assert attempt["source"] == "fallback" and attempt["ok"] is False
    assert attempt["error"] == message and attempt["script"] is None
    assert any(e["type"] == "fallback" and e["ok"] is False for e in diag["events"])
    assert any(e["type"] == "run_error" and e["error"] == message for e in diag["events"])
    assert diag["diagnosis"]["likely_cause"] == "fallback_failed"
    markdown = render_markdown(diag)
    assert "离线缓存兜底无法匹配当前需求" in markdown and message in json.dumps(diag, ensure_ascii=False)


def _expected_model_failure(model: str, attempts: int, last_error: str) -> str:
    return (
        f"模型调用失败，未生成模型：当前模型 {model} 无法完成本次生成（已尝试 {attempts} 次）。"
        "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。"
        f"\n最近错误：{last_error}"
    )


_UNSAFE_SCRIPT = "import os\n\nPARAMS = {}\n\npart = os.system('calc')\n"


@pytest.mark.parametrize("prompt", [PROMPT, "生成一个高端显卡外壳"])
def test_configured_llm_auth_failure_fails_fast_and_reports_model_error_without_fallback(tmp_path, monkeypatch, prompt):
    settings = _live_settings(tmp_path, monkeypatch, retries=3)
    calls = _fake_stream_llm(monkeypatch, [LLMError("LLM HTTP 401: unauthorized")])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached fallback script may run when the configured LLM fails")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)
    events: list[dict] = []

    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(prompt, task["id"], settings, on_event=events.append, trace=trace)
    trace.close()

    message = str(excinfo.value)
    expected = _expected_model_failure("demo-vl", 1, "LLM HTTP 401: unauthorized")
    assert message == expected
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-vl 无法完成本次生成（已尝试 1 次）。")
    assert "请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。" in message
    assert message.endswith("\n最近错误：LLM HTTP 401: unauthorized")
    assert len(calls) == 1  # fail fast: no identical retries after a definitive 401

    stages = [(e["data"]["stage"], e["data"]["status"]) for e in events if e["event"] == "stage"]
    assert stages == [("understand", "start"), ("understand", "done"), ("llm", "start"), ("llm", "error")]
    assert not any(e["event"] == "stage" and e["data"]["stage"] in ("fallback", "validate", "run") for e in events)
    attempts_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts_events) == 1
    assert attempts_events[0]["attempt_no"] == 1 and attempts_events[0]["source"] == "llm"
    assert attempts_events[0]["ok"] is False and attempts_events[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False and rows[0]["script"] is None
    assert rows[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"

    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_error"
    assert "llm_request" in types and "llm_error" in types
    for forbidden in ("fallback", "cad_run", "run_done", "retry_feedback"):
        assert forbidden not in types, forbidden
    assert types.count("llm_request") == 1
    assert trace_events[-1]["error"] == expected and trace_events[-1]["error_type"] == "RuntimeError"
    assert not (settings.files_dir / task["id"] / "final").exists()

    diag = build_diagnostics(task["id"], settings)
    assert diag is not None and diag["generation"] is None and diag["final"] is None
    assert len(diag["attempts"]) == 1
    attempt = diag["attempts"][0]
    assert attempt["source"] == "llm" and attempt["ok"] is False
    assert attempt["llm_error"] == "LLM HTTP 401: unauthorized"
    assert attempt["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    diagnosis = diag["diagnosis"]
    assert diagnosis["likely_cause"] == "llm_auth_failed"
    assert "LLM 鉴权失败" in " ".join(diagnosis["hints"])
    markdown = render_markdown(diag)
    assert "模型调用失败，未生成模型" in markdown and "LLM HTTP 401" in markdown


@pytest.mark.parametrize(
    ("error_text", "expected_calls"),
    [
        ("LLM is not configured (base_url/model missing)", 1),
        ("LLM HTTP 401: unauthorized", 1),
        ("LLM HTTP 403: forbidden", 1),
        ("LLM HTTP 404: model not found", 1),
        ("LLM HTTP 429: rate limited", 3),
        ("LLM HTTP 500: provider down", 3),
        ("LLM request timed out after 60s", 3),
        ("LLM network error: ConnectError", 3),
    ],
)
def test_fail_fast_vs_retry_policy_for_llm_errors_without_fallback(tmp_path, monkeypatch, error_text, expected_calls):
    settings = _live_settings(tmp_path, monkeypatch, retries=2)  # 1 initial + 2 retries = 3 max attempts
    calls = _fake_stream_llm(monkeypatch, [LLMError(error_text)])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no cached fallback script may run after LLM attempts failed")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)

    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, on_event=events.append, trace=trace)
    trace.close()

    message = str(excinfo.value)
    assert message == _expected_model_failure("demo-vl", expected_calls, error_text)
    assert len(calls) == expected_calls
    assert not any(e["event"] == "stage" and e["data"]["stage"] in ("fallback", "validate", "run") for e in events)
    attempts_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts_events) == expected_calls
    assert [a["attempt_no"] for a in attempts_events] == list(range(1, expected_calls + 1))
    assert all(a["source"] == "llm" and a["ok"] is False for a in attempts_events)
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == expected_calls and all(r["source"] == "llm" and r["ok"] is False for r in rows)
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types.count("llm_request") == expected_calls
    assert types.count("retry_feedback") == expected_calls - 1
    assert types[-1] == "run_error" and trace_events[-1]["error"] == message
    assert "fallback" not in types and "cad_run" not in types and "run_done" not in types
    assert not (settings.files_dir / task["id"] / "final").exists()


def test_llm_script_worker_failures_exhaust_retries_then_report_model_error_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=1)
    calls = _fake_stream_llm(monkeypatch, [BAD_SCRIPT])
    # every attempt fails at the worker (runtime error) so retries are exhausted
    monkeypatch.setattr(
        cad_generator,
        "run_cad_script",
        lambda script, task_id, tag, settings_arg, material=None: CadRunResult(
            ok=False, error=f"ZeroDivisionError: division by zero ({tag})", params={"shape": "square_flange"},
            metrics={}, duration_ms=3,
        ),
    )
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []
    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, on_event=events.append)
    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-vl 无法完成本次生成（已尝试 2 次）。")
    assert "ZeroDivisionError" in message and "\n最近错误：" in message
    assert len(calls) == 2
    assert not any(e["event"] == "stage" and e["data"]["stage"] == "fallback" for e in events)
    attempts_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts_events) == 2 and all(a["source"] == "llm" and a["ok"] is False for a in attempts_events)
    assert not (settings.files_dir / task["id"] / "final" / "part.stl").exists()


def test_llm_static_reject_exhausts_retries_then_reports_model_error_without_fallback(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=1)
    calls = _fake_stream_llm(monkeypatch, [_UNSAFE_SCRIPT])

    def forbidden_run(*args, **kwargs):
        raise AssertionError("static-rejected scripts never reach the CAD worker or fallback")

    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    task = create_task(settings.db_path, PROMPT)
    events: list[dict] = []
    with pytest.raises(RuntimeError) as excinfo:
        generate_cad(PROMPT, task["id"], settings, on_event=events.append)
    message = str(excinfo.value)
    assert message.startswith("模型调用失败，未生成模型：当前模型 demo-vl 无法完成本次生成（已尝试 2 次）。")
    assert "ScriptRejected" in message and "\n最近错误：" in message
    assert len(calls) == 2
    assert not any(e["event"] == "stage" and e["data"]["stage"] in ("fallback", "run") for e in events)
    assert not any(e["event"] == "attempt" and e["data"]["source"] == "fallback" for e in events)
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 2 and all(r["source"] == "llm" and r["ok"] is False and "ScriptRejected" in r["error"] for r in rows)
    assert not (settings.files_dir / task["id"] / "final").exists()


def test_cache_mode_matched_prompt_uses_score_matched_fallback_without_llm(tmp_path, monkeypatch):
    settings = _cache_settings(tmp_path, monkeypatch)

    def forbidden_llm(*args, **kwargs):
        raise AssertionError("cache mode must never call the LLM")

    monkeypatch.setattr(cad_generator, "chat_completion", forbidden_llm)
    monkeypatch.setattr(cad_generator, "stream_chat_completion", forbidden_llm)
    tags = _fake_cad_run(monkeypatch)
    task = create_task(settings.db_path, PROMPT)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], PROMPT)
    events: list[dict] = []

    result = generate_cad(PROMPT, task["id"], settings, on_event=events.append, trace=trace)
    trace.close()

    assert result["source"] == "fallback" and result["retries"] == 0
    assert result["params"]["shape"] == "square_flange"
    assert result["input_image_url"] is None and result["input_image"] is None
    assert tags == ["fb"]
    stages = [(e["data"]["stage"], e["data"]["status"]) for e in events if e["event"] == "stage"]
    assert stages == [("understand", "start"), ("understand", "done"), ("fallback", "start"), ("fallback", "done")]
    attempts_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempts_events) == 1 and attempts_events[0]["source"] == "fallback" and attempts_events[0]["ok"] is True
    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_done"
    fallback_event = next(e for e in trace_events if e["type"] == "fallback")
    assert fallback_event["ok"] is True and fallback_event["case_id"] == "square_flange"
    assert fallback_event["matched_score"] >= 1 and fallback_event["script"] == fallbacks.FLANGE_SCRIPT
    rows = list_attempts(settings.db_path, task["id"])
    assert len(rows) == 1 and rows[0]["source"] == "fallback" and rows[0]["ok"] is True
    assert rows[0]["script"] == fallbacks.FLANGE_SCRIPT
    save_task_stage(settings.db_path, task["id"], "generate", result, "generated")
    diag = build_diagnostics(task["id"], settings)
    assert diag["final"]["source"] == "fallback" and len(diag["attempts"]) == 1
    assert diag["attempts"][0]["source"] == "fallback" and diag["attempts"][0]["ok"] is True


def test_configured_llm_failure_api_returns_500_and_sse_error_without_fallback_artifacts(client, monkeypatch):
    _saved_settings(client, mode="auto", base_url="https://api.example.com/v1", model="demo-vl", api_key=SAVED_KEY)
    settings = get_settings()

    def fail_chat(cfg, messages, **kwargs):
        raise LLMError("LLM HTTP 401: unauthorized")

    def fail_stream(cfg, messages, **kwargs):
        raise LLMError("LLM HTTP 401: unauthorized")

    def forbidden_run(*args, **kwargs):
        raise AssertionError("no CAD worker or cached fallback may run when the configured LLM fails")

    monkeypatch.setattr(cad_generator, "chat_completion", fail_chat)
    monkeypatch.setattr(cad_generator, "stream_chat_completion", fail_stream)
    monkeypatch.setattr(cad_generator, "run_cad_script", forbidden_run)
    expected = _expected_model_failure("demo-vl", 1, "LLM HTTP 401: unauthorized")

    # ---- sync /api/generate (prompt even matches a cached example: it must NOT fall back)
    response = client.post("/api/generate", json={"prompt": PROMPT})
    assert response.status_code == 500
    assert response.json() == {"detail": f"CAD generation failed: {expected}"}
    tasks = client.get("/api/tasks").json()["tasks"]
    assert len(tasks) == 1
    task_id = tasks[0]["id"]
    detail = client.get(f"/api/tasks/{task_id}").json()
    assert detail["status"] == "created" and detail["generate"] is None
    final_dir = settings.files_dir / task_id / "final"
    assert not (final_dir / "part.stl").exists() and not (final_dir / "drawing.svg").exists()
    trace_events = [json.loads(line) for line in trace_path(settings, task_id).read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_error"
    assert "llm_request" in types and "llm_error" in types
    for forbidden in ("fallback", "cad_run", "run_done"):
        assert forbidden not in types, forbidden
    assert trace_events[-1]["error"] == expected and trace_events[-1]["error_type"] == "RuntimeError"
    rows = list_attempts(settings.db_path, task_id)
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False and rows[0]["script"] is None
    assert rows[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    diag_response = client.get(f"/api/tasks/{task_id}/diagnostics")
    assert diag_response.status_code == 200
    diag = diag_response.json()
    assert diag["generation"] is None and diag["final"] is None and diag["trace_available"] is True
    assert len(diag["attempts"]) == 1
    assert diag["attempts"][0]["source"] == "llm" and diag["attempts"][0]["ok"] is False
    assert diag["attempts"][0]["llm_error"] == "LLM HTTP 401: unauthorized"
    assert diag["attempts"][0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    assert diag["diagnosis"]["likely_cause"] == "llm_auth_failed"
    assert "LLM 鉴权失败" in " ".join(diag["diagnosis"]["hints"])
    assert "模型调用失败，未生成模型" in diag_response.text

    # ---- streaming /api/generate/stream -> SSE error frame, no fallback frames/artifacts
    stream_response = client.post("/api/generate/stream", json={"prompt": PROMPT})
    assert stream_response.status_code == 200
    assert stream_response.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream_response.text)
    stream_task_id = frames[0][1]["task_id"]
    assert frames[0][0] == "task" and stream_task_id != task_id
    stages = [(d["stage"], d["status"]) for name, d in frames if name == "stage"]
    assert stages == [("understand", "start"), ("understand", "done"), ("llm", "start"), ("llm", "error")]
    assert not any(name == "stage" and d["stage"] == "fallback" for name, d in frames)
    attempts = [d for name, d in frames if name == "attempt"]
    assert len(attempts) == 1 and attempts[0]["source"] == "llm" and attempts[0]["ok"] is False
    assert attempts[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    assert not any(name == "result" for name, _ in frames)
    assert frames[-1] == ("error", {"detail": f"CAD generation failed: {expected}"})
    stream_detail = client.get(f"/api/tasks/{stream_task_id}").json()
    assert stream_detail["generate"] is None and stream_detail["status"] == "created"
    assert not (settings.files_dir / stream_task_id / "final" / "part.stl").exists()
    assert not (settings.files_dir / stream_task_id / "final" / "drawing.svg").exists()
    rows = list_attempts(settings.db_path, stream_task_id)
    assert len(rows) == 1 and rows[0]["source"] == "llm" and rows[0]["ok"] is False and rows[0]["script"] is None
    assert rows[0]["error"] == "LLM call failed: LLM HTTP 401: unauthorized"
    stream_trace = trace_path(settings, stream_task_id).read_text(encoding="utf-8")
    stream_events = [json.loads(line) for line in stream_trace.splitlines() if line.strip()]
    stream_types = [e["type"] for e in stream_events]
    assert stream_types[-1] == "run_error" and stream_events[-1]["error"] == expected
    assert "fallback" not in stream_types and "cad_run" not in stream_types and "run_done" not in stream_types


def test_cache_mode_unmatched_prompt_api_returns_500_and_sse_error_without_publishing(client):
    prompt = "生成一个高端显卡外壳"
    message = FALLBACK_UNMATCHED_MESSAGE
    settings = get_settings()

    # ---- sync /api/generate -> 500 JSON detail with the Chinese explanation
    response = client.post("/api/generate", json={"prompt": prompt})
    assert response.status_code == 500
    assert response.json() == {"detail": f"CAD generation failed: {message}"}
    tasks = client.get("/api/tasks").json()["tasks"]
    assert len(tasks) == 1
    task_id = tasks[0]["id"]
    detail = client.get(f"/api/tasks/{task_id}").json()
    assert detail["status"] == "created" and detail["generate"] is None
    assert detail["prompt"] == prompt
    final_dir = settings.files_dir / task_id / "final"
    assert not (final_dir / "part.stl").exists() and not (final_dir / "drawing.svg").exists()
    trace_events = [json.loads(line) for line in trace_path(settings, task_id).read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in trace_events]
    assert types[0] == "run_start" and types[-1] == "run_error" and "run_done" not in types
    assert "cad_run" not in types and "fallback" in types
    fallback_event = next(e for e in trace_events if e["type"] == "fallback")
    assert fallback_event["ok"] is False and fallback_event["error"] == message and fallback_event["case_id"] is None
    assert trace_events[-1]["error"] == message
    diag_response = client.get(f"/api/tasks/{task_id}/diagnostics")
    assert diag_response.status_code == 200
    diag = diag_response.json()
    assert diag["generation"] is None and diag["final"] is None and diag["trace_available"] is True
    assert len(diag["attempts"]) == 1
    assert diag["attempts"][0]["source"] == "fallback" and diag["attempts"][0]["ok"] is False
    assert diag["attempts"][0]["error"] == message and diag["attempts"][0]["script"] is None
    assert diag["diagnosis"]["likely_cause"] == "fallback_failed"
    assert "离线缓存兜底无法匹配当前需求" in diag_response.text
    # report is still 409 (no CAD result) and no artifacts exist
    assert client.get(f"/api/report/{task_id}").status_code == 409

    # ---- streaming /api/generate/stream -> SSE error frame (after fallback error stage/attempt)
    stream_response = client.post("/api/generate/stream", json={"prompt": "做个鼠标"})
    assert stream_response.status_code == 200
    assert stream_response.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream_response.text)
    stream_task_id = frames[0][1]["task_id"]
    assert frames[0][0] == "task" and stream_task_id != task_id
    stages = [(d["stage"], d["status"]) for name, d in frames if name == "stage"]
    assert stages == [("understand", "start"), ("understand", "done"), ("fallback", "start"), ("fallback", "error")]
    fallback_error = next(
        d for name, d in frames if name == "stage" and d["stage"] == "fallback" and d["status"] == "error"
    )
    assert fallback_error["error"] == message and fallback_error["triangles"] is None
    attempts = [d for name, d in frames if name == "attempt"]
    assert len(attempts) == 1 and attempts[0]["source"] == "fallback" and attempts[0]["ok"] is False
    assert attempts[0]["error"] == message
    assert frames[-1] == ("error", {"detail": f"CAD generation failed: {message}"})
    stream_detail = client.get(f"/api/tasks/{stream_task_id}").json()
    assert stream_detail["generate"] is None and stream_detail["status"] == "created"
    assert not (settings.files_dir / stream_task_id / "final" / "part.stl").exists()
    assert not (settings.files_dir / stream_task_id / "final" / "drawing.svg").exists()
    rows = list_attempts(settings.db_path, stream_task_id)
    assert len(rows) == 1 and rows[0]["source"] == "fallback" and rows[0]["ok"] is False and rows[0]["error"] == message
    assert rows[0]["script"] is None


def test_generate_cad_streaming_qa_gate_feedback_retries_and_emits_events(tmp_path, monkeypatch):
    settings = _live_settings(tmp_path, monkeypatch, retries=3)
    prompt = "生成一个高端显卡外壳"
    failure = "DFM-SEVERITY: HOLE_SPACING (HOLE_SPACING: Ø11 vs Ø3.4 center distance 6.26 mm, ligament -0.94 mm)"
    revised = "# QA-fixed hole layout\n" + GOOD_SCRIPT
    calls = _fake_stream_llm(monkeypatch, [GOOD_SCRIPT, revised])
    tags: list[str] = []

    def blocked_run(task_id: str) -> CadRunResult:
        return CadRunResult(
            ok=True,
            params={"shape": "gpu_shroud", "material": "45钢", "assumptions": ["未注明外形：按300×128×43.2mm假定。"]},
            metrics={"triangles": 9276, "volume_mm3": 500_000.0},
            stl_url=f"/files/{task_id}/final/part.stl",
            step_url=f"/files/{task_id}/final/part.step",
            mbd_url=f"/files/{task_id}/final/mbd.json",
            drawing_qa_url=f"/files/{task_id}/final/drawing_qa.json",
            drawing_dxf_url=None, drawing_svg_url=None, drawing_pdf_url=None,
            drawing_error=f"QA 门禁未通过：{failure}",
            drawing_qa={
                "publishable": False, "status": "failed", "errors": [failure],
                "dfm": {
                    "items": [{"rule_id": "HOLE_SPACING", "severity": "error",
                               "message": "Ø11 vs Ø3.4 center distance 6.26 mm, ligament -0.94 mm"}],
                    "summary": {"error": 1, "warn": 0, "info": 0},
                },
            },
            duration_ms=12,
        )

    def good_run(task_id: str) -> CadRunResult:
        return CadRunResult(
            ok=True,
            params={"shape": "gpu_shroud", "material": "45钢", "assumptions": ["修正孔间距，满足韧带 ≥0.5mm。"]},
            metrics={"triangles": 9276, "volume_mm3": 500_000.0},
            stl_url=f"/files/{task_id}/final/part.stl",
            step_url=f"/files/{task_id}/final/part.step",
            mbd_url=f"/files/{task_id}/final/mbd.json",
            drawing_qa_url=f"/files/{task_id}/final/drawing_qa.json",
            drawing_dxf_url=f"/files/{task_id}/final/drawing.dxf",
            drawing_svg_url=f"/files/{task_id}/final/drawing.svg",
            drawing_pdf_url=f"/files/{task_id}/final/drawing.pdf",
            drawing_error=None,
            drawing_qa={
                "publishable": True, "status": "passed", "errors": [], "warnings": [], "checks": [],
                "summary": {"pass": 14, "warn": 0, "fail": 0},
                "dfm": {"items": [], "summary": {"error": 0, "warn": 0, "info": 0}},
            },
            duration_ms=8,
        )

    def fake_run(script, task_id, tag, settings_arg, material=None):
        tags.append(tag)
        return blocked_run(task_id) if tag == "a1" else good_run(task_id)

    monkeypatch.setattr(cad_generator, "run_cad_script", fake_run)
    task = create_task(settings.db_path, prompt)
    trace_file = trace_path(settings, task["id"])
    trace = GenerationTrace(trace_file, task["id"], prompt)
    events: list[dict] = []

    result = generate_cad(prompt, task["id"], settings, on_event=events.append, trace=trace)
    trace.close()

    assert result["source"] == "llm" and result["retries"] == 1 and result["model"] == "demo-vl"
    assert tags == ["a1", "a2"] and len(calls) == 2
    assert [a["ok"] for a in result["attempts"]] == [False, True]
    assert result["attempts"][0]["source"] == "llm" and result["attempts"][0]["error"].startswith(
        "CAD 已生成但工程图 QA 门禁未通过："
    )
    assert "HOLE_SPACING" in result["attempts"][0]["error"] and len(result["attempts"][0]["error"]) <= 800
    assert result["attempts"][1]["ok"] is True and result["attempts"][1]["error"] is None
    assert result["drawing_qa"]["publishable"] is True and result["drawing_qa"]["status"] == "passed"
    assert result["drawing_error"] is None
    assert result["drawing_svg_url"] == f"/files/{task['id']}/final/drawing.svg"
    assert result["mbd_url"] == f"/files/{task['id']}/final/mbd.json"

    second_messages = calls[1]["messages"]
    assert [m["role"] for m in second_messages] == ["system", "user", "assistant", "user"]
    assert second_messages[2]["content"] == GOOD_SCRIPT[:8000]
    qa_feedback = second_messages[3]["content"]
    assert "The CAD script built a valid solid, but it failed the automatic drawing/DFM QA gate." in qa_feedback
    assert "QA/DFM failures:" in qa_feedback and "HOLE_SPACING" in qa_feedback
    assert "ligaments must be positive and ≥0.5 mm" in qa_feedback
    assert "keep ≥2×max diameter spacing where possible" in qa_feedback
    assert "Previous script:" in qa_feedback and "≤200 lines" in qa_feedback

    # attempt/stage events: run done for attempt 1, then attempt event ok False, then attempt 2 via LLM
    stages = [(e["data"]["stage"], e["data"]["status"], e["data"].get("attempt")) for e in events if e["event"] == "stage"]
    assert stages == [
        ("understand", "start", None), ("understand", "done", None),
        ("llm", "start", 1), ("llm", "done", 1),
        ("validate", "start", 1), ("validate", "done", 1), ("run", "start", 1), ("run", "done", 1),
        ("llm", "start", 2), ("llm", "done", 2),
        ("validate", "start", 2), ("validate", "done", 2), ("run", "start", 2), ("run", "done", 2),
    ]
    attempt_events = [e["data"] for e in events if e["event"] == "attempt"]
    assert len(attempt_events) == 2
    assert attempt_events[0]["attempt_no"] == 1 and attempt_events[0]["source"] == "llm" and attempt_events[0]["ok"] is False
    assert "CAD 已生成但工程图 QA 门禁未通过：" in attempt_events[0]["error"]
    assert "HOLE_SPACING" in attempt_events[0]["error"]
    assert attempt_events[1] == {
        "attempt_no": 2, "source": "llm", "ok": True, "error": None, "duration_ms": attempt_events[1]["duration_ms"],
    }
    run1_done_i = next(
        i for i, e in enumerate(events)
        if e["event"] == "stage" and e["data"]["stage"] == "run" and e["data"]["status"] == "done" and e["data"]["attempt"] == 1
    )
    attempt1_i = next(i for i, e in enumerate(events) if e["event"] == "attempt" and e["data"]["attempt_no"] == 1)
    llm2_start_i = next(
        i for i, e in enumerate(events)
        if e["event"] == "stage" and e["data"]["stage"] == "llm" and e["data"]["status"] == "start" and e["data"]["attempt"] == 2
    )
    assert run1_done_i < attempt1_i < llm2_start_i

    trace_events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    cad_runs = [e for e in trace_events if e["type"] == "cad_run"]
    assert [(e["attempt_no"], e["tag"], e["ok"]) for e in cad_runs] == [(1, "a1", True), (2, "a2", True)]
    feedback_events = [e for e in trace_events if e["type"] == "retry_feedback"]
    assert len(feedback_events) == 1
    assert feedback_events[0]["attempt_no"] == 1 and feedback_events[0]["next_attempt"] == 2
    assert feedback_events[0]["message"] == qa_feedback
    assert feedback_events[0]["history_len"] == 4 and feedback_events[0]["reason"] == "qa_gate_blocked"
    requests_ = [e for e in trace_events if e["type"] == "llm_request"]
    assert len(requests_) == 2 and len(requests_[1]["messages"]) == 4
    assert "HOLE_SPACING" in requests_[1]["messages"][-1]["content"]
    assert trace_events[-1]["type"] == "run_done" and "run_error" not in [e["type"] for e in trace_events]
