"""Tests for saved LLM model profiles (round 7): auto-save, select/activate, edit, delete.

Covers the API + storage contract behind Settings -> 模型: saved models list, one-click
selection, editing name / Base URL / model / key, deletion, upgrade seeding and key hygiene
(the raw API key must never appear in any response body).
"""
from __future__ import annotations

import json

import pytest

from app import storage
from app.routes import settings as settings_routes
from app.llm.client import LLMConfig

DOUBAO = {
    "mode": "auto",
    "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
    "model": "doubao-seed-2.2-turbo",
    "api_key": "sk-doubao-key-1168",
}
DEEPSEEK = {
    "mode": "auto",
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "api_key": "sk-deepseek-key-9999",
}
CARD_KEYS = {
    "id", "name", "base_url", "model", "has_api_key", "api_key_hint",
    "active", "created_at", "updated_at", "last_used_at",
}


def _save(client, payload: dict) -> dict:
    res = client.put("/api/settings/llm", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def _cards(body: dict) -> list[dict]:
    return body["saved_models"]


def test_fresh_install_has_no_saved_models(client):
    res = client.get("/api/settings/llm")
    assert res.status_code == 200
    body = res.json()
    assert body["saved_models"] == []
    assert body["active_model_id"] is None
    assert body["configured"] is False
    listing = client.get("/api/settings/llm/models").json()
    assert listing == {"models": [], "active_model_id": None, "count": 0}


def test_saving_settings_remembers_model_and_never_echoes_key(client, settings):
    body = _save(client, DOUBAO)
    assert "sk-doubao-key-1168" not in json.dumps(body)
    cards = _cards(body)
    assert len(cards) == 1
    card = cards[0]
    assert card["id"] == body["active_model_id"] and card["id"].startswith("llm_")
    assert card["active"] is True
    assert card["name"] == "豆包 Doubao · doubao-seed-2.2-turbo"
    assert card["base_url"] == DOUBAO["base_url"] and card["model"] == DOUBAO["model"]
    assert card["has_api_key"] is True and card["api_key_hint"] == "****1168"
    assert set(card) == CARD_KEYS
    assert "sk-doubao-key" not in json.dumps(body)
    # The real key lives only in SQLite.
    assert storage.get_llm_model(settings.db_path, card["id"])["api_key"] == "sk-doubao-key-1168"
    # The dedicated list route returns the same profile (also without the key).
    listing = client.get("/api/settings/llm/models")
    assert listing.status_code == 200 and "sk-doubao-key" not in listing.text
    data = listing.json()
    assert data["count"] == 1 and data["active_model_id"] == card["id"]
    assert data["models"] == cards


def test_second_model_is_saved_and_activate_switches_back(client, settings):
    first = _save(client, DOUBAO)
    id1 = first["active_model_id"]
    second = _save(client, DEEPSEEK)
    id2 = second["active_model_id"]
    assert id1 and id2 and id1 != id2
    cards = _cards(second)
    assert len(cards) == 2
    assert {c["id"] for c in cards} == {id1, id2}
    assert [c["id"] for c in cards if c["active"]] == [id2]
    assert second["base_url"] == DEEPSEEK["base_url"] and second["model"] == DEEPSEEK["model"]
    # most recently used first
    assert cards[0]["id"] == id2

    activated = client.post(f"/api/settings/llm/models/{id1}/activate")
    assert activated.status_code == 200
    assert "sk-doubao-key" not in activated.text and "sk-deepseek-key" not in activated.text
    body = activated.json()
    assert body["active_model_id"] == id1
    assert body["base_url"] == DOUBAO["base_url"] and body["model"] == DOUBAO["model"]
    assert body["has_api_key"] is True and body["api_key_hint"] == "****1168"
    assert body["mode"] == "auto"
    assert [c["id"] for c in _cards(body) if c["active"]] == [id1]
    # Effective settings + stored key now belong to the first model again.
    assert storage.get_all_settings(settings.db_path)["llm_api_key"] == "sk-doubao-key-1168"
    assert storage.get_all_settings(settings.db_path)["llm_model"] == "doubao-seed-2.2-turbo"


def test_activate_switches_cache_mode_to_auto_but_keeps_live(client):
    first = _save(client, DOUBAO)
    id1 = first["active_model_id"]
    second = _save(client, {**DEEPSEEK, "mode": "cache"})
    id2 = second["active_model_id"]
    assert second["mode"] == "cache"
    # Selecting a model while in offline cache mode enables auto so the model is actually used.
    body = client.post(f"/api/settings/llm/models/{id1}/activate").json()
    assert body["mode"] == "auto" and body["active_model_id"] == id1
    # live is a user preference and is preserved when switching models.
    live = _save(client, {"mode": "live"})
    assert live["mode"] == "live"
    switched = client.post(f"/api/settings/llm/models/{id2}/activate").json()
    assert switched["mode"] == "live" and switched["active_model_id"] == id2


def test_edit_non_active_profile_keeps_current_configuration(client, settings):
    id1 = _save(client, DOUBAO)["active_model_id"]
    body2 = _save(client, DEEPSEEK)
    id2 = body2["active_model_id"]

    edited = client.put(
        f"/api/settings/llm/models/{id1}",
        json={
            "name": "  主力豆包  ",
            "base_url": "https://ark.cn-beijing.volces.com/api/v3/",
            "model": "doubao-seed-2.2-pro",
        },
    )
    assert edited.status_code == 200, edited.text
    assert "sk-doubao-key" not in edited.text and "sk-deepseek-key" not in edited.text
    body = edited.json()
    card1 = next(c for c in _cards(body) if c["id"] == id1)
    assert card1["name"] == "主力豆包"
    assert card1["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert card1["model"] == "doubao-seed-2.2-pro"
    # omitted api_key keeps the profile's own key
    assert card1["has_api_key"] is True and card1["api_key_hint"] == "****1168"
    assert storage.get_llm_model(settings.db_path, id1)["api_key"] == "sk-doubao-key-1168"
    # non-active edit never touches the effective configuration or the active marker
    assert body["active_model_id"] == id2
    assert body["base_url"] == DEEPSEEK["base_url"] and body["model"] == DEEPSEEK["model"]
    assert body["api_key_hint"] == "****9999"

    # Activating the edited profile applies the edited endpoint/model and its preserved key.
    activated = client.post(f"/api/settings/llm/models/{id1}/activate").json()
    assert activated["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert activated["model"] == "doubao-seed-2.2-pro"
    assert activated["api_key_hint"] == "****1168"
    assert storage.get_all_settings(settings.db_path)["llm_api_key"] == "sk-doubao-key-1168"


def test_edit_active_profile_applies_immediately_and_key_rules(client, settings):
    id1 = _save(client, DOUBAO)["active_model_id"]

    # Replace the key -> the active profile's change applies to the effective settings at once.
    res = client.put(f"/api/settings/llm/models/{id1}", json={"api_key": "sk-new-key-4321"})
    assert res.status_code == 200 and "sk-new-key-4321" not in res.text
    body = res.json()
    assert body["active_model_id"] == id1
    assert body["has_api_key"] is True and body["api_key_hint"] == "****4321"
    assert storage.get_all_settings(settings.db_path)["llm_api_key"] == "sk-new-key-4321"
    assert storage.get_llm_model(settings.db_path, id1)["api_key"] == "sk-new-key-4321"

    # Rename only (whitespace trimmed); endpoint/key stay identical.
    renamed = client.put(f"/api/settings/llm/models/{id1}", json={"name": "  改名模型  "}).json()
    card = _cards(renamed)[0]
    assert card["name"] == "改名模型" and card["api_key_hint"] == "****4321"
    assert renamed["model"] == DOUBAO["model"] and renamed["base_url"] == DOUBAO["base_url"]

    # Edit endpoint/model of the active profile -> effective settings follow.
    moved = client.put(
        f"/api/settings/llm/models/{id1}",
        json={"base_url": "https://ark.cn-beijing.volces.com/api/plan/v3/", "model": "doubao-seed-2.2-lite"},
    ).json()
    assert moved["base_url"] == "https://ark.cn-beijing.volces.com/api/plan/v3"
    assert moved["model"] == "doubao-seed-2.2-lite"
    assert storage.get_all_settings(settings.db_path)["llm_model"] == "doubao-seed-2.2-lite"

    # Empty name falls back to the default provider · model label after the model edit.
    auto_named = client.put(f"/api/settings/llm/models/{id1}", json={"name": "   "}).json()
    assert _cards(auto_named)[0]["name"] == "豆包 Doubao · doubao-seed-2.2-lite"

    # Empty api_key clears both the profile key and the effective key.
    cleared = client.put(f"/api/settings/llm/models/{id1}", json={"api_key": ""}).json()
    card = _cards(cleared)[0]
    assert card["has_api_key"] is False and card["api_key_hint"] is None
    assert cleared["has_api_key"] is False and cleared["api_key_hint"] is None
    assert storage.get_llm_model(settings.db_path, id1)["api_key"] == ""
    assert storage.get_all_settings(settings.db_path)["llm_api_key"] == ""


def test_edit_validation_and_unknown_model(client):
    id1 = _save(client, DOUBAO)["active_model_id"]
    assert client.put(f"/api/settings/llm/models/{id1}", json={"base_url": "ftp://example.com"}).status_code == 422
    assert client.put(f"/api/settings/llm/models/{id1}", json={"base_url": ""}).status_code == 422
    assert client.put(f"/api/settings/llm/models/{id1}", json={"model": "   "}).status_code == 422
    # unknown id -> 404 on every profile route
    assert client.put("/api/settings/llm/models/llm_doesnotexist", json={"name": "x"}).status_code == 404
    assert client.post("/api/settings/llm/models/llm_doesnotexist/activate").status_code == 404
    assert client.delete("/api/settings/llm/models/llm_doesnotexist").status_code == 404
    # explicit nulls / empty payload are harmless no-ops
    noop = client.put(f"/api/settings/llm/models/{id1}", json={"name": None})
    assert noop.status_code == 200 and noop.json()["saved_models"][0]["name"].startswith("豆包 Doubao")


def test_delete_saved_models_and_active_marker(client, settings):
    id1 = _save(client, DOUBAO)["active_model_id"]
    body2 = _save(client, DEEPSEEK)
    id2 = body2["active_model_id"]

    deleted = client.delete(f"/api/settings/llm/models/{id1}")
    assert deleted.status_code == 200
    body = deleted.json()
    assert [c["id"] for c in _cards(body)] == [id2]
    assert body["active_model_id"] == id2

    # Deleting the active profile clears the active marker but keeps the effective config.
    gone = client.delete(f"/api/settings/llm/models/{id2}").json()
    assert gone["saved_models"] == [] and gone["active_model_id"] is None
    assert gone["base_url"] == DEEPSEEK["base_url"] and gone["model"] == DEEPSEEK["model"]
    assert gone["has_api_key"] is True and gone["api_key_hint"] == "****9999"
    assert storage.get_all_settings(settings.db_path)["llm_api_key"] == "sk-deepseek-key-9999"

    # Saving the same config again recreates a saved profile with a fresh id.
    again = _save(client, DEEPSEEK)
    assert len(_cards(again)) == 1 and again["active_model_id"] != id2


def test_get_seeds_saved_model_from_existing_config_once(client, settings):
    # Simulate an install upgraded from round 6: settings exist, llm_models is empty.
    storage.init_db(settings.db_path)
    storage.set_settings(
        settings.db_path,
        {
            "llm_mode": "auto",
            "llm_base_url": DOUBAO["base_url"],
            "llm_model": DOUBAO["model"],
            "llm_api_key": DOUBAO["api_key"],
        },
    )
    assert storage.list_llm_models(settings.db_path) == []

    res = client.get("/api/settings/llm")
    assert res.status_code == 200 and "sk-doubao-key" not in res.text
    body = res.json()
    cards = _cards(body)
    assert len(cards) == 1
    card = cards[0]
    assert card["active"] is True and card["id"] == body["active_model_id"]
    assert card["name"] == "豆包 Doubao · doubao-seed-2.2-turbo"
    assert card["has_api_key"] is True and card["api_key_hint"] == "****1168"
    stored = storage.get_all_settings(settings.db_path)
    assert stored["llm_active_model_id"] == card["id"]
    assert stored["llm_api_key"] == DOUBAO["api_key"]
    # Repeated reads do not duplicate the seeded profile.
    again = client.get("/api/settings/llm").json()
    assert len(_cards(again)) == 1 and again["active_model_id"] == card["id"]


def test_put_same_endpoint_updates_same_profile_and_clearing_key_mirrors(client, settings):
    id1 = _save(client, DOUBAO)["active_model_id"]
    updated = _save(client, {**DOUBAO, "api_key": "sk-doubao-rotated-5555"})
    cards = _cards(updated)
    assert len(cards) == 1 and cards[0]["id"] == id1
    assert cards[0]["api_key_hint"] == "****5555"
    assert storage.get_llm_model(settings.db_path, id1)["api_key"] == "sk-doubao-rotated-5555"
    # Mode-only saves keep the same profile and key.
    mode_only = _save(client, {"mode": "live"})
    assert [c["id"] for c in _cards(mode_only)] == [id1]
    assert _cards(mode_only)[0]["api_key_hint"] == "****5555"
    # PUT with an empty key clears the matched profile's key as well.
    cleared = _save(client, {"api_key": ""})
    card = _cards(cleared)[0]
    assert card["id"] == id1 and card["has_api_key"] is False and card["api_key_hint"] is None
    assert cleared["has_api_key"] is False
    assert storage.get_llm_model(settings.db_path, id1)["api_key"] == ""


def test_saved_model_test_endpoint_uses_profile_key_without_activating(client, monkeypatch):
    id1 = _save(client, DOUBAO)["active_model_id"]
    active = _save(client, DEEPSEEK)
    id2 = active["active_model_id"]
    captured: list[LLMConfig] = []

    def fake_test(cfg, *, timeout_s=20.0):
        captured.append(cfg)
        return {"ok": True, "model": cfg.model or "", "latency_ms": 1, "reply": "OK", "error": None}

    monkeypatch.setattr(settings_routes, "test_llm_connection", fake_test)

    # Probe a non-active saved profile: uses its own key, never the active profile's key.
    res = client.post("/api/settings/llm/test", json={"model_id": id1})
    assert res.status_code == 200 and "sk-doubao-key" not in res.text and "sk-deepseek-key" not in res.text
    cfg = captured[-1]
    assert (cfg.base_url, cfg.model, cfg.api_key) == (DOUBAO["base_url"], DOUBAO["model"], "sk-doubao-key-1168")
    # ... and does not change the active configuration.
    view = client.get("/api/settings/llm").json()
    assert view["active_model_id"] == id2 and view["model"] == DEEPSEEK["model"]
    assert view["api_key_hint"] == "****9999"

    # Form overrides on top of the saved profile still win.
    client.post(
        "/api/settings/llm/test",
        json={"model_id": id1, "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5", "api_key": "sk-typed-key"},
    )
    cfg = captured[-1]
    assert (cfg.base_url, cfg.model, cfg.api_key) == ("http://127.0.0.1:11434/v1", "qwen2.5", "sk-typed-key")

    # A keyless saved profile must not inherit the active profile's key while testing.
    assert client.put(f"/api/settings/llm/models/{id1}", json={"api_key": ""}).status_code == 200
    client.post("/api/settings/llm/test", json={"model_id": id1})
    cfg = captured[-1]
    assert cfg.model == DOUBAO["model"] and cfg.api_key == ""

    # Unknown model_id falls back to the saved config (still no persistence, no key echo).
    client.post("/api/settings/llm/test", json={"model_id": "llm_missing"})
    cfg = captured[-1]
    assert (cfg.base_url, cfg.model, cfg.api_key) == (DEEPSEEK["base_url"], DEEPSEEK["model"], "sk-deepseek-key-9999")
