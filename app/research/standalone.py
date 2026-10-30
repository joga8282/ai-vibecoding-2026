"""Standalone localhost research API; intentionally excludes the trading app."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.research.api import router as research_router
from app.research.repository import ResearchRepository
from app.research.worker import ResearchWorker


def create_research_app(
    database_path: Path | None = None,
    documents_path: Path | None = None,
) -> FastAPI:
    selected_db = Path(database_path or os.environ.get(
        "RESEARCH_DATABASE_PATH", "data/research/research.db"
    )).resolve()
    selected_docs = Path(documents_path or os.environ.get(
        "RESEARCH_DOCUMENTS_PATH", "data/research/documents"
    )).resolve()
    forbidden = {
        Path("data/auto_trader.db").resolve(),
        Path("data/live_trader.db").resolve(),
    }
    for variable in ("DATABASE_PATH", "LIVE_DATABASE_PATH"):
        configured_path = os.environ.get(variable)
        if configured_path:
            forbidden.add(Path(configured_path).resolve())
    if selected_db in forbidden:
        raise RuntimeError("Research service cannot use a trading database path.")

    repository = ResearchRepository(selected_db)
    worker = ResearchWorker(repository, selected_docs)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await repository.initialize()
        app.state.research_repository = repository
        app.state.research_worker = worker
        app.state.settings = type("ResearchSettings", (), {"research_documents_path": selected_docs})()
        worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(
        title="Local Research Workspace",
        description="Loopback only. PDF and local time-series research; no broker or trading routes.",
        lifespan=lifespan,
    )
    app.include_router(research_router)
    static_path = Path(__file__).with_name("static")
    app.mount("/research-assets", StaticFiles(directory=static_path, check_dir=True), name="research-assets")

    @app.get("/", response_class=FileResponse, include_in_schema=False)
    async def research_home():
        return FileResponse(static_path / "index.html")

    return app


app = create_research_app()
