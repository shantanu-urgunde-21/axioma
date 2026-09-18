"""Headless FastAPI application factory and lifespan manager."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from src.api.jobs import JobManager
from src.api.routes import atlas, ingest, review, system, tutor, vault
from src.atlas.authority import AuthorityResolver
from src.atlas.extractor import AtlasExtractor
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.ingest.pipeline import IngestionPipeline
from src.log import configure_logging
from src.tutor.engine import TutorEngine
from src.tutor.vector_store import LocalVectorStore
from src.vault.reader import VaultReader


def _default_pipeline_factory(ocr_mode: Optional[str] = None) -> IngestionPipeline:
    if ocr_mode == "handwriting":
        from src.ingest.handwriting_ocr import HandwritingOCRProvider

        return IngestionPipeline(ocr_provider=HandwritingOCRProvider())
    if ocr_mode == "gemini":
        from src.ingest.gemini_ocr import GeminiOCRProvider

        return IngestionPipeline(ocr_provider=GeminiOCRProvider())
    return IngestionPipeline()


def create_app(
    *,
    store: Optional[AtlasStore] = None,
    projections: Optional[AtlasProjections] = None,
    vault_reader: Optional[VaultReader] = None,
    vector_store: Optional[LocalVectorStore] = None,
    extractor: Optional[AtlasExtractor] = None,
    tutor_engine: Optional[TutorEngine] = None,
    job_manager: Optional[JobManager] = None,
    pipeline_factory: Optional[Callable[[Optional[str]], IngestionPipeline]] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """Builds the FastAPI app with optional dependency injection for isolated tests."""

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        configure_logging(stderr=True)
        active_store = store or AtlasStore()
        active_store.init_db()
        active_projections = projections or AtlasProjections(active_store)
        active_vault = vault_reader or VaultReader()
        active_vector = vector_store or LocalVectorStore()
        active_resolver = AuthorityResolver(active_store)
        active_extractor = extractor or AtlasExtractor(
            active_store, resolver=active_resolver
        )
        active_tutor = tutor_engine or TutorEngine(
            active_store, active_projections, active_vector
        )
        active_jobs = job_manager or JobManager(max_workers=2)

        app_instance.state.store = active_store
        app_instance.state.projections = active_projections
        app_instance.state.vault = active_vault
        app_instance.state.vector_store = active_vector
        app_instance.state.extractor = active_extractor
        app_instance.state.tutor = active_tutor
        app_instance.state.jobs = active_jobs
        app_instance.state.pipeline_factory = pipeline_factory or _default_pipeline_factory
        try:
            yield
        finally:
            if job_manager is None:
                active_jobs.shutdown(wait=False)

    app_instance = FastAPI(
        title="Comeback Helper — Mathematical Concept & Relation Atlas API",
        version="0.2.0",
        lifespan=lifespan,
    )

    repo_root = Path(__file__).resolve().parent.parent.parent
    resolved_static = static_dir or (repo_root / "ui" if (repo_root / "ui").exists() else repo_root / "static")
    if resolved_static.exists():
        app_instance.mount(
            "/static", StaticFiles(directory=str(resolved_static)), name="static"
        )

    app_instance.include_router(atlas.router)
    app_instance.include_router(review.router)
    app_instance.include_router(vault.router)
    app_instance.include_router(ingest.router)
    app_instance.include_router(tutor.router)
    app_instance.include_router(system.router)

    @app_instance.get("/", response_class=HTMLResponse)
    def read_root():
        index_file = resolved_static / "index.html"
        if index_file.exists():
            return HTMLResponse(index_file.read_text(encoding="utf-8"))
        return HTMLResponse(
            "<h1>Comeback Helper Atlas API v1</h1><p>Open <a href='/docs'>/docs</a>.</p>"
        )

    return app_instance


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.api.app:app", host="127.0.0.1", port=8000, reload=True)
