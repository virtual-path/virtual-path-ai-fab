"""GET / PUT /api/settings/llm and POST /api/settings/llm/test — runtime LLM configuration.

The API key is never echoed back. The test endpoint takes optional unsaved overrides
(empty fields fall back to the saved config) and never persists them.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.llm import client as llm_client
from app.llm.client import llm_settings_view, test_llm_connection
from app.llm.vision import clear_vision_cache
from app.models import LLMSettingsUpdate, LLMTestRequest
from app.storage import init_db, set_settings

router = APIRouter(tags=["settings"])

_ORIGINAL_TEST_LLM_CONNECTION = test_llm_connection


def _connection_tester():
    """Resolve the connection-test callable, honoring monkeypatches on either module."""
    if test_llm_connection is not _ORIGINAL_TEST_LLM_CONNECTION:
        return test_llm_connection
    return llm_client.test_llm_connection


@router.get("/settings/llm")
def get_llm_settings(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)
    return llm_settings_view(settings, settings.db_path)


@router.put("/settings/llm")
def put_llm_settings(update: LLMSettingsUpdate, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    settings.ensure_dirs()
    init_db(settings.db_path)

    changes: dict[str, str | None] = {}
    if update.mode is not None:
        changes["llm_mode"] = update.mode
    if update.base_url is not None:
        # Empty string clears the stored override so the env var applies again.
        changes["llm_base_url"] = update.base_url or None
    if update.model is not None:
        changes["llm_model"] = update.model or None
    if update.api_key is not None:
        changes["llm_api_key"] = update.api_key or None
    if changes:
        set_settings(settings.db_path, changes)
        # A changed endpoint/model/key invalidates cached vision-probe results.
        clear_vision_cache()
    return llm_settings_view(settings, settings.db_path)


@router.post("/settings/llm/test")
def test_llm_settings(
    request: LLMTestRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Test the saved LLM config with optional unsaved form overrides (never persisted)."""
    settings.ensure_dirs()
    init_db(settings.db_path)

    saved = llm_client.load_llm_config(settings, settings.db_path)
    overrides: dict[str, str] = {}
    if request is not None:
        if request.base_url:
            overrides["base_url"] = llm_client.normalize_base_url(request.base_url)
        if request.model:
            overrides["model"] = request.model
        # An empty api_key keeps the saved key so the UI can test a form before saving.
        if request.api_key:
            overrides["api_key"] = request.api_key
    cfg = replace(saved, **overrides) if overrides else saved
    return _connection_tester()(cfg)
