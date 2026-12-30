"""FastAPI application factory."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.clients.hospital_api import HospitalAPIClient
from app.config import Settings, get_settings
from app.services.job_store import JobStore
from app.services.processor import BulkProcessor
from app.services.seed import seed_demo_data

STATIC_DIR = Path(__file__).parent / "static"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Optional[Settings] = None, client: Optional[HospitalAPIClient] = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        api_client = client or HospitalAPIClient(settings)
        store = JobStore(max_jobs=settings.max_jobs_retained)
        app.state.settings = settings
        app.state.processor = BulkProcessor(api_client, store, settings)
        seed_task = None
        if settings.seed_demo_data:
            # Background so a slow/cold upstream never blocks startup. Rebuilds demo jobs
            # from hospitals already in the Directory API, so restarts add no duplicates.
            seed_task = asyncio.create_task(seed_demo_data(app.state.processor, reuse_existing=True))
        yield
        if seed_task and not seed_task.done():
            seed_task.cancel()
        await api_client.aclose()

    app = FastAPI(
        title="Hospital Bulk Processing System",
        description=(
            "Bulk CSV ingestion on top of the Hospital Directory API. "
            "Concurrent creation, batch activation, real-time progress (WebSocket + polling), "
            "resume of failed batches, rollback and CSV pre-validation."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def ui() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/health", tags=["meta"])
    async def health(request: Request):
        upstream_ok = await request.app.state.processor.client.health()
        return {
            "status": "ok",
            "upstream": settings.hospital_api_base_url,
            "upstream_reachable": upstream_ok,
            "max_rows": settings.max_csv_rows,
            "max_concurrency": settings.max_concurrency,
        }

    return app


app = create_app()
