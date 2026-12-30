"""Virtual Path AI-Fab FastAPI application.

Run locally:  uvicorn app.main:app --port 8000   (from the backend/ directory)
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import Settings, get_settings
from app.llm.client import llm_settings_view
from app.routes import diagnostics as diagnostics_routes
from app.routes import edit as edit_routes
from app.routes import exports as exports_routes
from app.routes import generate as generate_routes
from app.routes import process as process_routes
from app.routes import report as report_routes
from app.routes import settings as settings_routes
from app.routes import simulate as simulate_routes
from app.routes import tasks as tasks_routes
from app.routes import vision as vision_routes
from app.storage import init_db


def create_app() -> FastAPI:
    settings = get_settings()
    settings.ensure_dirs()
    init_db(settings.db_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        current = get_settings()
        current.ensure_dirs()
        init_db(current.db_path)
        yield

    app = FastAPI(
        title="Virtual Path AI-Fab",
        version=__version__,
        description="Natural language -> build123d CAD -> process plan -> virtual-path-sim -> 3D playback.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for router in (
        generate_routes.router,
        process_routes.router,
        simulate_routes.router,
        report_routes.router,
        settings_routes.router,
        vision_routes.router,
        tasks_routes.router,
        edit_routes.router,
        diagnostics_routes.router,
        exports_routes.router,
    ):
        app.include_router(router, prefix="/api")

    # Generated STL/STEP files (read-only static mount).
    app.mount("/files", StaticFiles(directory=str(settings.files_dir)), name="files")

    @app.get("/api/health", tags=["health"])
    def health(current: Settings = Depends(get_settings)) -> dict[str, Any]:
        current.ensure_dirs()
        init_db(current.db_path)
        view = llm_settings_view(current, current.db_path)
        return {
            "status": "ok",
            "service": "virtual-path-ai-fab",
            "version": __version__,
            "llm": {
                "mode": view["mode"],
                "configured": view["configured"],
                "base_url": view["base_url"],
                "model": view["model"],
            },
            "sim_url": current.sim_url,
        }

    # Single-origin desktop package: serve the built frontend when `web_dir/index.html` exists.
    # Mounted LAST so every API route (including /api/health) and /files take precedence.
    if (settings.web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(settings.web_dir), html=True), name="web")

    return app


app = create_app()
