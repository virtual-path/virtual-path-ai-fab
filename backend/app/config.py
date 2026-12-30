"""Environment-driven application settings.

`get_settings()` reads the environment on every call so tests and runtime
overrides can change configuration without reloading modules. Runtime LLM
overrides stored in SQLite are layered on top in `app.llm.client`.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://localhost:8080"
VALID_LLM_MODES = ("auto", "live", "cache")


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    sim_url: str
    sim_timeout_s: float
    cad_timeout_s: float
    cad_max_script_chars: int
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_mode: str
    llm_timeout_s: float
    llm_max_retries: int
    llm_temperature: float
    llm_max_tokens: int
    cors_origins: tuple[str, ...]
    web_dir: Path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "aifab.sqlite3"

    @property
    def files_dir(self) -> Path:
        """Generated STL/STEP files, served read-only at `/files`."""
        return self.data_dir / "files"

    @property
    def temp_dir(self) -> Path:
        """Scratch directory for generated scripts (never served)."""
        return self.data_dir / "tmp"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.files_dir, self.temp_dir):
            path.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    mode = _env("LLM_MODE", "auto").lower()
    if mode not in VALID_LLM_MODES:
        mode = "auto"
    origins = tuple(
        part.strip()
        for part in _env("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",")
        if part.strip()
    )
    # Always absolute: the CAD worker runs with cwd = its output directory, so relative
    # data paths (e.g. the default `./data`) would otherwise not resolve inside it.
    data_dir = Path(_env("AIFAB_DATA_DIR", "./data")).expanduser().resolve()
    web_dir = Path(
        _env("AIFAB_WEB_DIR", str(Path(__file__).resolve().parents[1] / "web"))
    ).expanduser().resolve()
    return Settings(
        data_dir=data_dir,
        sim_url=_env("SIM_SERVICE_URL", "http://localhost:8090").rstrip("/"),
        sim_timeout_s=_env_float("SIM_TIMEOUT_S", 20.0),
        # 30 s default: the sandboxed worker imports OpenCascade (slow on a cold disk), runs the
        # generated script and exports STL/STEP + the 2D engineering drawing. Warm runs are much
        # faster; still a hard, bounded timeout (the desktop launcher passes 45 s).
        cad_timeout_s=max(1.0, _env_float("CAD_TIMEOUT_S", 60.0)),
        cad_max_script_chars=max(500, _env_int("CAD_MAX_SCRIPT_CHARS", 20000)),
        llm_base_url=_env("LLM_BASE_URL", ""),
        llm_api_key=_env("LLM_API_KEY", ""),
        llm_model=_env("LLM_MODEL", ""),
        llm_mode=mode,
        llm_timeout_s=max(5.0, _env_float("LLM_TIMEOUT_S", 60.0)),
        llm_max_retries=max(0, min(5, _env_int("LLM_MAX_RETRIES", 3))),
        llm_temperature=_env_float("LLM_TEMPERATURE", 0.2),
        # 8192 default: thinking is disabled for Ark/Doubao, so the output budget belongs to the
        # script itself. Complex assemblies (e.g. a V8 engine, ~9000 chars) exceed 4096 tokens;
        # truncated replies escalate further automatically (up to 16384 tokens).
        llm_max_tokens=max(256, _env_int("LLM_MAX_TOKENS", 8192)),
        cors_origins=origins or ("http://localhost:5173",),
        # Built frontend bundle for single-origin serving (desktop package: backend/web).
        web_dir=web_dir,
    )
