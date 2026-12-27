from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Importing app.main at collection time must never touch the real ./data directory.
os.environ.setdefault("AIFAB_DATA_DIR", str(Path(os.environ.get("TEMP", "/tmp")) / "aifab-test-import"))
os.environ.setdefault("SIM_SERVICE_URL", "http://127.0.0.1:9")
os.environ.setdefault("LLM_MODE", "cache")

BASE_ENV = {
    "SIM_SERVICE_URL": "http://127.0.0.1:9",
    "SIM_TIMEOUT_S": "0.5",
    "LLM_MODE": "cache",
    "LLM_BASE_URL": "",
    "LLM_API_KEY": "",
    "LLM_MODEL": "",
    "CAD_TIMEOUT_S": "10",
}


def _apply_env(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    monkeypatch.setenv("AIFAB_DATA_DIR", str(data_dir))
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    _apply_env(monkeypatch, tmp_path / "data")
    from app.config import get_settings

    current = get_settings()
    current.ensure_dirs()
    return current


@pytest.fixture()
def client(tmp_path, monkeypatch):
    _apply_env(monkeypatch, tmp_path / "data")
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
