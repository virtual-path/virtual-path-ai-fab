"""LLM settings + saved-model profile routes.

- ``GET / PUT /api/settings/llm`` - effective runtime LLM configuration (key never echoed;
  the view also lists the saved-model profiles).
- ``POST /api/settings/llm/test`` - connection probe with optional unsaved overrides; a
  saved profile id can supply its stored key/base_url/model without activating it.
- ``GET /api/settings/llm/models`` - saved model profiles.
- ``PUT /api/settings/llm/models/{model_id}`` - edit a saved model (name / base_url /
  model / api_key; empty api_key clears, omitted keeps).
- ``DELETE /api/settings/llm/models/{model_id}`` - delete a saved model.
- ``POST /api/settings/llm/models/{model_id}/activate`` - switch the effective config to a
  saved model.

Saving the effective config via ``PUT /api/settings/llm`` automatically remembers it as a
saved model (matched by endpoint + model, otherwise created) and marks it active; the first
settings read after an upgrade seeds the currently configured model as the first profile.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.llm import client as llm_client
from app.llm import profiles
from app.llm.client import llm_settings_view, test_llm_connection
from app.llm.vision import clear_vision_cache
from app.models import LLMModelUpdate, LLMSettingsUpdate, LLMTestRequest
from app.storage import get_llm_model, init_db, set_settings

router = APIRouter(tags=["settings"])

_ORIGINAL_TEST_LLM_CONNECTION = test_llm_connection


def _connection_tester():
    """Resolve the connection-test callable, honoring monkeypatches on either module."""
    if test_llm_connection is not _ORIGINAL_TEST_LLM_CONNECTION:
        return test_llm_connection
    return llm_client.test_llm_connection


def _prepare(settings: Settings) -> None:
    settings.ensure_dirs()
    init_db(settings.db_path)


def _current_view(settings: Settings) -> dict[str, Any]:
    return llm_settings_view(settings, settings.db_path)


def _sync_saved_models(settings: Settings) -> dict[str, Any]:
    """Load the effective config, seed/fix the saved-profile state, return the public view."""
    cfg = llm_client.load_llm_config(settings, settings.db_path)
    profiles.ensure_saved_models(settings.db_path, cfg)
    return _current_view(settings)


def _require_saved_model(settings: Settings, model_id: str) -> dict[str, Any]:
    row = get_llm_model(settings.db_path, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="saved model not found")
    return row


@router.get("/settings/llm")
def get_llm_settings(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    _prepare(settings)
    return _sync_saved_models(settings)


@router.put("/settings/llm")
def put_llm_settings(update: LLMSettingsUpdate, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    _prepare(settings)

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
    # Remember the saved configuration as a profile and mark it active (an empty
    # endpoint/model clears the active marker but keeps the saved profiles).
    cfg = llm_client.load_llm_config(settings, settings.db_path)
    profiles.upsert_current_model(settings.db_path, cfg)
    return _current_view(settings)


@router.post("/settings/llm/test")
def test_llm_settings(
    request: LLMTestRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Test the saved LLM config with optional unsaved form overrides (never persisted)."""
    _prepare(settings)

    saved = llm_client.load_llm_config(settings, settings.db_path)
    overrides: dict[str, str] = {}
    if request is not None and request.model_id:
        # Testing a saved profile without activating it: use its endpoint/model/key as the
        # base (an empty profile key must not inherit the current saved key).
        row = get_llm_model(settings.db_path, request.model_id)
        if row is not None:
            overrides["base_url"] = llm_client.normalize_base_url(row.get("base_url") or "")
            overrides["model"] = row.get("model") or ""
            overrides["api_key"] = row.get("api_key") or ""
    if request is not None:
        if request.base_url:
            overrides["base_url"] = llm_client.normalize_base_url(request.base_url)
        if request.model:
            overrides["model"] = request.model
        # An empty api_key keeps the saved/profile key so the UI can test a form before saving.
        if request.api_key:
            overrides["api_key"] = request.api_key
    cfg = replace(saved, **overrides) if overrides else saved
    return _connection_tester()(cfg)


# --------------------------------------------------------------------------- saved models


@router.get("/settings/llm/models")
def list_saved_models(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    _prepare(settings)
    view = _sync_saved_models(settings)
    models = view.get("saved_models") or []
    return {"models": models, "active_model_id": view.get("active_model_id"), "count": len(models)}


@router.put("/settings/llm/models/{model_id}")
def update_saved_model(
    model_id: str,
    request: LLMModelUpdate,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    _prepare(settings)
    _require_saved_model(settings, model_id)
    # Make the active marker authoritative before editing (so active-profile sync applies).
    _sync_saved_models(settings)
    fields = {key: value for key, value in request.model_dump(exclude_unset=True).items() if value is not None}
    if not fields:
        return _current_view(settings)
    result = profiles.update_model(settings.db_path, model_id, fields)
    if result is None:
        raise HTTPException(status_code=404, detail="saved model not found")
    # Endpoint/model/key edits change what the provider sees: invalidate cached vision probes.
    clear_vision_cache()
    return _current_view(settings)


@router.delete("/settings/llm/models/{model_id}")
def delete_saved_model(model_id: str, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    _prepare(settings)
    _require_saved_model(settings, model_id)
    if not profiles.delete_model(settings.db_path, model_id):
        raise HTTPException(status_code=404, detail="saved model not found")
    return _current_view(settings)


@router.post("/settings/llm/models/{model_id}/activate")
def activate_saved_model(model_id: str, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    _prepare(settings)
    _require_saved_model(settings, model_id)
    _sync_saved_models(settings)
    row = profiles.activate_model(settings.db_path, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="saved model not found")
    clear_vision_cache()
    return _current_view(settings)
