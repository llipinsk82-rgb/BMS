import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from .scheduler import Scheduler


def create_app(scheduler: Scheduler) -> FastAPI:
    """Sandbox health-only API. No authenticated operator interface or production listener yet."""
    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(scheduler.run())
        try:
            yield
        finally:
            scheduler.stop()
            await task

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def health():
        ok = scheduler.healthy()
        return JSONResponse({"ok": ok, "scheduler": "OK" if ok else "UNKNOWN",
                             "configured_checks": len(scheduler.checks),
                             "monitoring_configured": bool(scheduler.checks)}, status_code=200 if ok else 503)

    return app
