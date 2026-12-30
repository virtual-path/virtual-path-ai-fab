"""Saved LLM model profiles ("saved models" the user can switch back to and edit).

The *effective* LLM configuration still lives in the `settings` table
(`llm_mode`, `llm_base_url`, `llm_model`, `llm_api_key`, plus `llm_active_model_id`).
This module keeps the `llm_models` table in sync so every model the user has saved is
listed, can be re-activated with one call, edited (name / Base URL / model / API key) or
deleted. API keys are stored locally only and are never returned by any view - views expose
`has_api_key` + `api_key_hint` only.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.storage import (
    create_llm_model,
    delete_llm_model,
    get_all_settings,
    get_llm_model,
    list_llm_models,
    llm_now,
    set_settings,
    update_llm_model,
)

ACTIVE_MODEL_SETTING = "llm_active_model_id"
NAME_MAX_LEN = 80


def mask_key(key: str | None) -> str | None:
    """Same masking rule as `llm.client.mask_api_key` (last 4 chars only)."""
    if not key:
        return None
    tail = key[-4:] if len(key) >= 4 else key
    return "****" + tail


def _norm_base(base_url: str | None) -> str:
    return (base_url or "").strip().rstrip("/")


def _provider_label(host: str) -> str:
    host = (host or "").lower()
    if not host:
        return "自定义"
    if "volces" in host or "volcengine" in host or host.endswith("ark.cn") or ".ark." in host:
        return "豆包 Doubao"
    if "deepseek" in host:
        return "DeepSeek"
    if "dashscope" in host or "aliyuncs" in host:
        return "通义千问"
    if "bigmodel" in host or "zhipu" in host:
        return "智谱 GLM"
    if "moonshot" in host:
        return "Kimi"
    if "siliconflow" in host:
        return "硅基流动"
    if "openrouter" in host:
        return "OpenRouter"
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return "本地模型"
    if "ollama" in host:
        return "Ollama"
    if "openai.com" in host:
        return "OpenAI"
    return host


def default_model_name(model: str, base_url: str) -> str:
    """Human-friendly default profile name: `<provider> · <model>` (e.g. `豆包 Doubao · doubao-seed-2.2-turbo`)."""
    model_text = (model or "").strip() or "未命名模型"
    try:
        host = (urlparse(_norm_base(base_url)).hostname or "").strip().lower()
    except ValueError:
        host = ""
    provider = _provider_label(host)
    name = f"{provider} · {model_text}" if provider else model_text
    return name[:NAME_MAX_LEN]


def model_view(row: dict[str, Any], active_id: str | None) -> dict[str, Any]:
    """Public view of a saved model - never includes the API key."""
    key = row.get("api_key") or ""
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "base_url": row.get("base_url") or "",
        "model": row.get("model") or "",
        "has_api_key": bool(key),
        "api_key_hint": mask_key(key),
        "active": bool(active_id and row.get("id") == active_id),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "last_used_at": row.get("last_used_at"),
    }


def _resolve_active_id(rows: list[dict[str, Any]], stored_active: str | None, cfg_base_url: str, cfg_model: str) -> str | None:
    ids = {row.get("id") for row in rows}
    if stored_active and stored_active in ids:
        return stored_active
    base = _norm_base(cfg_base_url)
    model = (cfg_model or "").strip()
    if base and model:
        for row in rows:
            if _norm_base(row.get("base_url")) == base and (row.get("model") or "").strip() == model:
                return row.get("id")
    return None


def saved_models_fields(db_path: Path, cfg_base_url: str, cfg_model: str) -> dict[str, Any]:
    """Read-only `{active_model_id, saved_models}` block added to LLM settings views."""
    rows = list_llm_models(db_path)
    stored = get_all_settings(db_path)
    active_id = _resolve_active_id(rows, stored.get(ACTIVE_MODEL_SETTING), cfg_base_url, cfg_model)
    return {
        "active_model_id": active_id,
        "saved_models": [model_view(row, active_id) for row in rows],
    }


def ensure_saved_models(db_path: Path, cfg: Any) -> None:
    """Seed/fix the saved-model state for the current effective configuration.

    - Table empty and a config exists (DB or env, e.g. after upgrading an existing install):
      remember the current model as the first saved profile and mark it active.
    - Stored active id missing/stale: point it at the saved profile matching the current
      endpoint + model, or clear it when nothing matches.
    Never raises for a missing config: a fresh install simply has no saved models yet.
    """
    rows = list_llm_models(db_path)
    stored = get_all_settings(db_path)
    stored_active = stored.get(ACTIVE_MODEL_SETTING)
    cfg_base = _norm_base(getattr(cfg, "base_url", "") or "")
    cfg_model = (getattr(cfg, "model", "") or "").strip()
    if not rows:
        if cfg_base and cfg_model:
            created = create_llm_model(
                db_path,
                name=default_model_name(cfg_model, cfg_base),
                base_url=cfg_base,
                model=cfg_model,
                api_key=(getattr(cfg, "api_key", "") or "").strip(),
                last_used_at=llm_now(),
            )
            set_settings(db_path, {ACTIVE_MODEL_SETTING: created["id"]})
        return
    ids = {row.get("id") for row in rows}
    if stored_active and stored_active in ids:
        return
    resolved = _resolve_active_id(rows, None, cfg_base, cfg_model)
    if resolved:
        set_settings(db_path, {ACTIVE_MODEL_SETTING: resolved})
    elif stored_active:
        set_settings(db_path, {ACTIVE_MODEL_SETTING: None})


def _find_matching(rows: list[dict[str, Any]], base_url: str, model: str) -> dict[str, Any] | None:
    base = _norm_base(base_url)
    model = (model or "").strip()
    for row in rows:
        if _norm_base(row.get("base_url")) == base and (row.get("model") or "").strip() == model:
            return row
    return None


def upsert_current_model(db_path: Path, cfg: Any) -> dict[str, Any] | None:
    """Remember the effective config after a successful `PUT /api/settings/llm`.

    - Same endpoint + model as an existing saved profile: update its key to mirror the
      effective key (including clearing it), refresh `last_used_at`, keep its name.
    - Otherwise create a new saved profile with a default name.
    In both cases the matching profile becomes the active one (`llm_active_model_id`).
    """
    base = _norm_base(getattr(cfg, "base_url", "") or "")
    model = (getattr(cfg, "model", "") or "").strip()
    if not base or not model:
        set_settings(db_path, {ACTIVE_MODEL_SETTING: None})
        return None
    key = (getattr(cfg, "api_key", "") or "").strip()
    rows = list_llm_models(db_path)
    stored_active = get_all_settings(db_path).get(ACTIVE_MODEL_SETTING)
    row = None
    if stored_active:
        row = next((r for r in rows if r.get("id") == stored_active and _norm_base(r.get("base_url")) == base and (r.get("model") or "").strip() == model), None)
    if row is None:
        row = _find_matching(rows, base, model)
    now = llm_now()
    if row is not None:
        updated = update_llm_model(db_path, row["id"], {"api_key": key, "last_used_at": now})
        assert updated is not None
        row = updated
    else:
        row = create_llm_model(
            db_path,
            name=default_model_name(model, base),
            base_url=base,
            model=model,
            api_key=key,
            last_used_at=now,
        )
    set_settings(db_path, {ACTIVE_MODEL_SETTING: row["id"]})
    return row


def activate_model(db_path: Path, model_id: str) -> dict[str, Any] | None:
    """Apply a saved model to the effective settings (one-click switch).

    The profile's exact endpoint/model/key are written (an empty key clears the effective
    key instead of inheriting an unrelated env key). A `cache` mode is switched to `auto`
    so selecting a model actually uses it; `auto`/`live` are kept. Returns the row or None.
    """
    row = get_llm_model(db_path, model_id)
    if row is None:
        return None
    stored = get_all_settings(db_path)
    mode = (stored.get("llm_mode") or "auto").strip().lower()
    changes: dict[str, str | None] = {
        "llm_base_url": row.get("base_url") or "",
        "llm_model": row.get("model") or "",
        "llm_api_key": row.get("api_key") or "",
        ACTIVE_MODEL_SETTING: row["id"],
    }
    if mode == "cache":
        changes["llm_mode"] = "auto"
    set_settings(db_path, changes)
    updated = update_llm_model(db_path, model_id, {"last_used_at": llm_now()})
    return updated or row


def update_model(db_path: Path, model_id: str, fields: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
    """Edit a saved model (`name`, `base_url`, `model`, `api_key`).

    `api_key` follows the same rule as the LLM settings form: omitted/None keeps the saved
    key, a non-empty string replaces it and an empty string clears it. When the edited
    profile is the active one, the effective settings are updated too so the change applies
    immediately. Returns `(row, endpoint_or_key_changed)` or None when the id is unknown.
    """
    row = get_llm_model(db_path, model_id)
    if row is None:
        return None
    stored = get_all_settings(db_path)
    rows = list_llm_models(db_path)
    active_id = _resolve_active_id(rows, stored.get(ACTIVE_MODEL_SETTING), row.get("base_url") or "", "")
    was_active = active_id == model_id

    old_base = _norm_base(row.get("base_url"))
    old_model = (row.get("model") or "").strip()
    old_key = row.get("api_key") or ""
    new_base = _norm_base(fields["base_url"]) if fields.get("base_url") is not None else old_base
    new_model = (fields["model"] or "").strip() if fields.get("model") is not None else old_model
    if fields.get("api_key") is not None:
        new_key = (fields["api_key"] or "").strip()
    else:
        new_key = old_key

    name_field = fields.get("name")
    if name_field is not None and str(name_field).strip():
        new_name = str(name_field).strip()[:NAME_MAX_LEN]
    elif name_field is not None:
        new_name = default_model_name(new_model, new_base)
    else:
        new_name = row.get("name") or default_model_name(new_model, new_base)

    updates: dict[str, Any] = {
        "name": new_name,
        "base_url": new_base,
        "model": new_model,
        "api_key": new_key,
    }
    if was_active:
        updates["last_used_at"] = llm_now()
    updated = update_llm_model(db_path, model_id, updates)
    assert updated is not None

    if was_active:
        set_settings(
            db_path,
            {
                "llm_base_url": new_base,
                "llm_model": new_model,
                "llm_api_key": new_key,
                ACTIVE_MODEL_SETTING: model_id,
            },
        )
    changed = new_base != old_base or new_model != old_model or new_key != old_key
    return updated, changed


def delete_model(db_path: Path, model_id: str) -> bool:
    """Delete a saved model. Deleting the active one only clears the active marker;
    the effective settings keep working until another saved model is selected."""
    row = get_llm_model(db_path, model_id)
    if row is None:
        return False
    deleted = delete_llm_model(db_path, model_id)
    if deleted:
        stored = get_all_settings(db_path)
        if stored.get(ACTIVE_MODEL_SETTING) == model_id:
            set_settings(db_path, {ACTIVE_MODEL_SETTING: None})
    return deleted
