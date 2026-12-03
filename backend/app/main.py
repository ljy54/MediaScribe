import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from time import monotonic_ns
from uuid import uuid4

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .api import (
    accounts,
    actions,
    browser,
    glossaries,
    insights,
    jobs,
    knowledge,
    meetings,
    shares,
    telemetry,
)
from .api.access import READ_METHODS, authenticated_user, editor, workspace
from .config import settings
from .db.session import get_engine
from .observability import (
    capture_failure,
    configure_logging,
    configure_sentry,
    log_context,
)
from .pipeline.legacy import set_executor
from .providers.llm import close_llm_provider, get_llm_provider
from .services import exports, maintenance, video_exports
from .services.job_state import JobError
from .services.knowledge_index import sync_workspaces
from .services.queue import queue
from .services.readiness import readiness

LOGGER = logging.getLogger(__name__)
UPLOAD_PATH = re.compile(r"^/api/(v1/assets|chunks|meetings/[^/]+/upload)$")


def _authorize_upload(request: Request) -> None:
    editor(workspace(request, authenticated_user(request)))


configure_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_engine()
    configure_sentry()
    with ThreadPoolExecutor(max_workers=settings.worker_threads) as executor:
        set_executor(executor)
        get_llm_provider()
        scheduler = BackgroundScheduler()
        scheduler.add_job(maintenance.cleanup_stuck_meetings, "interval", minutes=15)
        scheduler.add_job(maintenance.sweep_expired_shares, "interval", minutes=5)
        scheduler.add_job(exports.sweep_expired_exports, "interval", minutes=30)
        scheduler.add_job(video_exports.sweep_render_files, "interval", minutes=30)
        scheduler.add_job(maintenance.purge_old_meetings, "cron", hour=3)
        scheduler.add_job(maintenance.backup_database, "cron", hour=0)
        scheduler.add_job(
            sync_workspaces,
            "interval",
            seconds=settings.kb_index_interval_seconds,
            max_instances=1,
            coalesce=True,
        )
        scheduler.start()
        executor.submit(maintenance.cleanup_stuck_meetings)
        try:
            yield
        finally:
            scheduler.shutdown(wait=True)
    set_executor(None)
    close_llm_provider()
    queue.close()


app = FastAPI(title="MediaScribe", lifespan=lifespan)
app.add_exception_handler(JobError, jobs.job_error_response)


@app.exception_handler(RequestValidationError)
async def validation_response(_request: Request, error: RequestValidationError):
    # Validation failures can contain submitted passwords, share tokens or transcript data.
    return JSONResponse(
        {
            "detail": [
                {key: err[key] for key in ("loc", "msg", "type")}
                for err in error.errors()
            ]
        },
        status_code=422,
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin.rstrip("/")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def api_response_policy(request: Request, call_next):
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    if request.method not in READ_METHODS:
        origin = request.headers.get("origin")
        if (origin is not None and origin != settings.frontend_origin.rstrip("/")) or (
            origin is None and request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse(
                {"detail": "Untrusted request origin."}, status_code=403
            )
    if request.method == "POST" and UPLOAD_PATH.fullmatch(request.url.path.rstrip("/")):
        try:
            await run_in_threadpool(_authorize_upload, request)
        except HTTPException as error:
            return JSONResponse(
                {"detail": error.detail},
                status_code=error.status_code,
                headers={"Cache-Control": "no-store"},
            )
        length = request.headers.get("content-length", "")
        if length and (
            not length.isascii() or not length.isdecimal() or len(length) > 20
        ):
            return JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)
        if length and int(length) > settings.max_upload_bytes + 2 * 1024**2:
            return JSONResponse(
                {"detail": "The file exceeds the upload limit."}, status_code=413
            )
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.middleware("http")
async def correlate_request(request: Request, call_next):
    identifier = uuid4().hex
    started = monotonic_ns()
    with log_context(trace_id=identifier):
        try:
            response = await call_next(request)
        except Exception as error:
            LOGGER.exception("Request failed unexpectedly")
            capture_failure(error)
            return JSONResponse(
                {"detail": "Internal server error."},
                status_code=500,
                headers={"X-Request-ID": identifier, "Cache-Control": "no-store"},
            )
        response.headers["X-Request-ID"] = identifier
        if (
            request.url.path not in {"/healthz", "/readyz"}
            or response.status_code >= 400
        ):
            route = request.scope.get("route")
            LOGGER.info(
                "Request handled",
                extra={
                    "method": request.method,
                    "route": getattr(route, "path", "(unmatched)"),
                    "status": response.status_code,
                    "duration_ms": (monotonic_ns() - started) // 1_000_000,
                },
            )
        return response


for router in (
    accounts.router,
    shares.router,
    meetings.router,
    insights.router,
    browser.router,
    jobs.router,
    glossaries.router,
    knowledge.router,
    actions.router,
    telemetry.router,
):
    app.include_router(router)


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def ready() -> JSONResponse:
    checks = readiness()
    return JSONResponse(
        checks,
        status_code=200 if checks["status"] == "ok" else 503,
        headers={"Cache-Control": "no-store"},
    )
