"""POST /api/vision/check — vision-capability probe of the configured (or form) LLM.

Takes the same optional unsaved overrides as ``POST /api/settings/llm/test`` (empty
fields fall back to the saved config, an empty api_key reuses the stored key) and never
persists anything. Probe failures still answer HTTP 200; ``supported`` is:

* ``true``  — the model correctly named the colour of a tiny red probe image
* ``false`` — the provider rejected image input, or the reply did not identify the colour
* ``null``  — capability could not be verified (missing config, auth, rate limit, network, ...)

The API key is never echoed or included in any error text.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.llm import client as llm_client
from app.llm import vision as vision_module
from app.llm.vision import check_vision_support
from app.models import LLMTestRequest
from app.storage import init_db

router = APIRouter(tags=["vision"])

_ORIGINAL_CHECK_VISION_SUPPORT = check_vision_support


def _vision_checker():
    """Resolve the vision-check callable, honoring monkeypatches on either module."""
    if check_vision_support is not _ORIGINAL_CHECK_VISION_SUPPORT:
        return check_vision_support
    return vision_module.check_vision_support


@router.post("/vision/check")
def vision_check(
    request: LLMTestRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Probe the saved LLM config with optional unsaved form overrides (never persisted)."""
    settings.ensure_dirs()
    init_db(settings.db_path)

    saved = llm_client.load_llm_config(settings, settings.db_path)
    overrides: dict[str, str] = {}
    if request is not None:
        if request.base_url:
            overrides["base_url"] = llm_client.normalize_base_url(request.base_url)
        if request.model:
            overrides["model"] = request.model
        # An empty api_key keeps the saved key so the UI can check a form before saving;
        # differing overrides produce a different cache key (base_url/model/key hash).
        if request.api_key:
            overrides["api_key"] = request.api_key
    cfg = replace(saved, **overrides) if overrides else saved
    return _vision_checker()(cfg)
