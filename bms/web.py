import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from .scheduler import Scheduler
from .delivery import Outbox, delivery_once, watchdog_once, worker_loop
from .panel import install_panel
from .version import __version__, release


def create_app(scheduler: Scheduler) -> FastAPI:
    """Sandbox health-only API. No authenticated operator interface or production listener yet."""
    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(scheduler.run())
        stop_workers=asyncio.Event()
        workers=[]
        app.state.channels={}
        if (telegram := scheduler.settings.telegram) is not None:
            outbox=Outbox(scheduler.store,scheduler.incident_policies)
            outbox.recover_interrupted()
            workers.append(asyncio.create_task(worker_loop(stop_workers,telegram.interval,
                lambda: delivery_once(outbox,telegram),app.state.channels,key="telegram")))
        if (watchdog := scheduler.settings.watchdog) is not None:
            workers.append(asyncio.create_task(worker_loop(stop_workers,watchdog.interval,
                lambda: watchdog_once(scheduler,watchdog),app.state.channels,key="watchdog")))
        try:
            yield
        finally:
            stop_workers.set()
            scheduler.stop()
            await asyncio.gather(task,*workers)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def health():
        ok = scheduler.healthy()
        return JSONResponse({"ok": ok, "scheduler": "OK" if ok else "UNKNOWN",
                             "configured_checks": len(scheduler.checks),
                             "monitoring_configured": bool(scheduler.checks),
                             "version": __version__, "release": release()}, status_code=200 if ok else 503)

    install_panel(app,scheduler)
    return app
