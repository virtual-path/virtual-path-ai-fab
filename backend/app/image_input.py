"""Reference-image preprocessing for image -> CAD generation.

Validates a base64 data URL (PNG / JPEG / WebP only, original bytes <= 8 MB), decodes
it safely with Pillow (pixel/dimension caps against decompression bombs), applies EXIF
orientation, flattens transparency onto white, downscales so the longest side is at
most 1280 px and re-encodes it as a canonical optimized PNG data URL.

The module also owns the on-disk reference image copies:

* published copy (successful image generation): ``files/<task_id>/final/input.png``
  served read-only at ``/files/<task_id>/final/input.png``
* diagnostics copy (failed image generation only):
  ``<data_dir>/diagnostics/<task_id>/input.png`` (never published to ``final/``)

Nothing here talks to the network.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import re
import threading
from pathlib import Path
from typing import Any, TypedDict

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings

MAX_IMAGE_BYTES = 8 * 1024 * 1024  # decoded original bytes
MAX_IMAGE_DIMENSION = 12000  # longest side of the uploaded image (px)
MAX_IMAGE_PIXELS = 48_000_000  # decoded pixel cap (~48 MP, keeps decompression bombs out)
MAX_OUTPUT_SIDE = 1280  # longest side of the canonical PNG sent to the LLM
MAX_NAME_CHARS = 120
DEFAULT_IMAGE_NAME = "reference.png"
CANONICAL_MIME = "image/png"

_DATA_URL_RE = re.compile(r"^data:image/(png|jpe?g|webp);base64,", re.IGNORECASE)
_ANY_IMAGE_MIME_RE = re.compile(r"^data:image/([a-z0-9.+-]+);base64,", re.IGNORECASE)
_ALLOWED_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})


class ImageInputError(ValueError):
    """Invalid reference image input; the message is safe to return as HTTP 422 detail."""


class PreparedImage(TypedDict):
    """Canonical preprocessed reference image (plain dict at runtime)."""

    bytes: bytes  # processed PNG bytes
    data_url: str  # data:image/png;base64,... of the processed PNG
    mime: str  # always "image/png"
    width: int
    height: int
    bytes_len: int
    sha256: str
    name: str  # sanitized basename, default "reference.png"


def safe_image_name(name: str | None) -> str:
    """Basename-only, control-character-free file name (max 120 chars), default 'reference.png'."""
    if not isinstance(name, str):
        return DEFAULT_IMAGE_NAME
    base = name.replace("\\", "/").split("/")[-1]
    base = "".join(ch for ch in base if ord(ch) >= 32 and ord(ch) != 127)
    base = base.strip().strip(".").strip()
    if not base or base in (".", ".."):
        return DEFAULT_IMAGE_NAME
    if len(base) > MAX_NAME_CHARS:
        stem, dot, ext = base.rpartition(".")
        if dot and stem and ext and len(ext) <= 10 and ext.isalnum():
            keep = MAX_NAME_CHARS - len(ext) - 1
            base = stem[: max(1, keep)] + "." + ext
        else:
            base = base[:MAX_NAME_CHARS]
    return base


def _decode_data_url(image_data_url: Any) -> tuple[bytes, str]:
    """Validate the data URL envelope and decode base64 strict; returns (raw_bytes, declared_mime)."""
    if not isinstance(image_data_url, str) or not image_data_url.strip():
        raise ImageInputError("未提供图片数据（image_data_url 为空）")
    raw_url = image_data_url.strip()
    match = _DATA_URL_RE.match(raw_url)
    if not match:
        other = _ANY_IMAGE_MIME_RE.match(raw_url)
        if other:
            raise ImageInputError(
                f"不支持的图片格式（{other.group(1)}），仅支持 PNG / JPEG / WebP 图片"
            )
        raise ImageInputError(
            "图片数据格式无效：需要 data:image/png、data:image/jpeg 或 data:image/webp 的 Base64 Data URL"
        )
    declared = match.group(1).lower()
    declared_mime = "image/jpeg" if declared in ("jpg", "jpeg") else f"image/{declared}"
    payload = re.sub(r"\s+", "", raw_url[match.end():])
    if not payload:
        raise ImageInputError("图片数据为空：Base64 内容缺失")
    remainder = len(payload) % 4
    if remainder == 1:
        raise ImageInputError("图片数据损坏：Base64 编码无效")
    if remainder:
        payload += "=" * (4 - remainder)  # tolerate missing '=' padding
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise ImageInputError("图片数据损坏：Base64 解码失败") from None
    if not raw:
        raise ImageInputError("图片数据为空：解码后没有任何字节")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ImageInputError(
            f"图片过大（{len(raw) / (1024 * 1024):.1f} MB），最大支持 {MAX_IMAGE_BYTES // (1024 * 1024)} MB"
        )
    return raw, declared_mime


def _to_rgb_on_white(image: Image.Image) -> Image.Image:
    """Flatten alpha/transparency onto white and return an RGB image."""
    if image.mode == "RGB":
        return image.copy()
    has_alpha = image.mode in ("RGBA", "LA", "PA", "RGBa") or (
        image.mode == "P" and "transparency" in image.info
    )
    if has_alpha:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    try:
        return image.convert("RGB")
    except (OSError, ValueError):
        # 16-bit / float scientific images: fall back to luminance then RGB.
        return image.convert("L").convert("RGB")


def prepare_image(image_data_url: str, image_name: str | None = None) -> PreparedImage:
    """Validate, decode, normalize and downscale a reference image into a canonical PNG.

    Raises :class:`ImageInputError` (Chinese, user-safe message) for any invalid input:
    missing/empty data, non png/jpeg/webp MIME, malformed base64, > 8 MB original,
    non-image bytes, unsupported actual format, invalid/corrupt image or > 12000 px /
    48 MP dimensions.
    """
    raw, _declared_mime = _decode_data_url(image_data_url)
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            fmt = (probe.format or "").upper()
            width, height = probe.size
            if fmt not in _ALLOWED_FORMATS:
                raise ImageInputError(
                    f"不支持的图片格式（{fmt or '未知'}），仅支持 PNG / JPEG / WebP 图片"
                )
            if width <= 0 or height <= 0:
                raise ImageInputError("图片尺寸无效")
            if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
                raise ImageInputError(
                    f"图片尺寸过大（{width}×{height}），最长边不能超过 {MAX_IMAGE_DIMENSION} 像素"
                )
            if width * height > MAX_IMAGE_PIXELS:
                raise ImageInputError(
                    f"图片像素过多（{width}×{height}），最多支持约 {MAX_IMAGE_PIXELS // 1_000_000} 百万像素"
                )
            probe.verify()
    except ImageInputError:
        raise
    except Image.DecompressionBombError:
        raise ImageInputError(
            f"图片像素尺寸过大，无法安全解码（最长边不能超过 {MAX_IMAGE_DIMENSION} 像素）"
        ) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        raise ImageInputError("图片文件无效或已损坏，无法解码") from None

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            oriented = ImageOps.exif_transpose(img)
            rgb = _to_rgb_on_white(oriented)
    except ImageInputError:
        raise
    except Exception:  # noqa: BLE001 - any Pillow decode failure is invalid user input
        raise ImageInputError("图片文件无效或已损坏，无法解码") from None

    width, height = rgb.size
    if max(width, height) > MAX_OUTPUT_SIDE:
        scale = MAX_OUTPUT_SIDE / max(width, height)
        new_width = max(1, int(round(width * scale)))
        new_height = max(1, int(round(height * scale)))
        rgb = rgb.resize((new_width, new_height), Image.Resampling.LANCZOS)

    buffer = io.BytesIO()
    rgb.save(buffer, format="PNG", optimize=True)
    png = buffer.getvalue()
    data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    return PreparedImage(
        bytes=png,
        data_url=data_url,
        mime=CANONICAL_MIME,
        width=rgb.width,
        height=rgb.height,
        bytes_len=len(png),
        sha256=hashlib.sha256(png).hexdigest(),
        name=safe_image_name(image_name),
    )


def image_meta(image: Any) -> dict[str, Any] | None:
    """Persistable metadata block for a prepared image (no bytes, no data URL).

    Accepts either a :class:`PreparedImage` or an already-persisted metadata dict.
    """
    if not isinstance(image, dict):
        return None
    png = image.get("bytes")
    if isinstance(png, (bytes, bytearray)):
        raw = bytes(png)
        if not raw:
            return None
        return {
            "name": image.get("name") if isinstance(image.get("name"), str) and image.get("name") else DEFAULT_IMAGE_NAME,
            "mime": image.get("mime") if isinstance(image.get("mime"), str) and image.get("mime") else CANONICAL_MIME,
            "width": int(image.get("width") or 0),
            "height": int(image.get("height") or 0),
            "bytes": len(raw),
            "sha256": image.get("sha256") if isinstance(image.get("sha256"), str) and image.get("sha256") else hashlib.sha256(raw).hexdigest(),
        }
    if all(key in image for key in ("name", "mime", "width", "height", "bytes", "sha256")):
        return {key: image.get(key) for key in ("name", "mime", "width", "height", "bytes", "sha256")}
    return None


def _atomic_write(target: Path, data: bytes) -> bool:
    tmp: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.{os.getpid()}-{threading.get_ident()}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return True
    except OSError:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def publish_reference_image(settings: Settings, task_id: str, image: Any) -> str | None:
    """Write the prepared PNG to ``files/<task_id>/final/input.png`` atomically; return its URL."""
    png = image.get("bytes") if isinstance(image, dict) else None
    if not isinstance(png, (bytes, bytearray)) or not png:
        return None
    target = settings.files_dir / task_id / "final" / "input.png"
    if not _atomic_write(target, bytes(png)):
        return None
    return f"/files/{task_id}/final/input.png"


def remove_reference_image(settings: Settings, task_id: str) -> None:
    """Remove a stale published reference image (text-only generation reusing the task)."""
    try:
        (settings.files_dir / task_id / "final" / "input.png").unlink(missing_ok=True)
    except OSError:
        pass


def save_diagnostics_image(settings: Settings, task_id: str, image: Any) -> Path | None:
    """Keep a failed image-run's reference PNG under ``data/diagnostics/<task_id>/`` for debugging."""
    png = image.get("bytes") if isinstance(image, dict) else None
    if not isinstance(png, (bytes, bytearray)) or not png:
        return None
    target = settings.data_dir / "diagnostics" / task_id / "input.png"
    if not _atomic_write(target, bytes(png)):
        return None
    return target
