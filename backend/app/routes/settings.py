"""GET / PUT /api/settings/llm — runtime LLM configuration (key never echoed)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.llm.client import llm_settings_view
from app.models import LLMSettingsUpdate
from app.storage import init_db, set_settings

router = APIRouter(tags=["settings"])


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
    return llm_settings_view(settings, settings.db_path)
