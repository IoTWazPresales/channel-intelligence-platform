import logging
import math
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.v1.router import api_router, public_router
from app.core.config import get_settings
from app.core.dev_celery_logging import DEV_CELERY_LOGGER
from app.core.logging_setup import RequestTimer, configure_access_log_duration, configure_api_app_logging
from app.db.session import AsyncSessionLocal
from app.query.shared_reads import is_statement_timeout

settings = get_settings()
configure_api_app_logging()
configure_access_log_duration()


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.cip_dev_celery_dispatch == "in_process_thread":
        DEV_CELERY_LOGGER.warning(
            "STARTUP: CIP_DEV_CELERY_DISPATCH=in_process_thread is ACTIVE — DEV ONLY. "
            "Product Master commits run in API daemon threads (no Celery worker/Redis for that path). "
            "Do not use in production. For broker-backed commits unset this and run a worker."
        )
    from app.services.mailbox_ingest_runner import spawn_mailbox_ingest_poller
    from app.services.report_schedule_runner import spawn_report_schedule_poller
    from app.services.cpor.fx_rate_poller import spawn_fx_rate_poller
    from app.services.listing_capture.match_schedule import install_triggers

    install_triggers()
    spawn_report_schedule_poller()
    spawn_mailbox_ingest_poller()
    spawn_fx_rate_poller()
    if s.cip_shipping_mailer_smtp_check:
        from app.services.shipping_digest.smtp_check import smtp_login_check

        smtp_login_check()
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)


def _finite_safe(value: Any) -> Any:
    """A validation error echoes the rejected input. NaN and Infinity are not JSON: the 422 itself would fail as a 500."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _finite_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_error_with_finite_input(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(_finite_safe(exc.errors()))})


@app.exception_handler(DBAPIError)
async def statement_timeout_in_plain_words(_request: Request, exc: DBAPIError) -> JSONResponse:
    """A statement stopped at its time limit is a busy moment, not a crash. Anything else stays a 500."""
    if not is_statement_timeout(exc):
        raise exc
    logging.getLogger("app.main").warning("statement stopped at its time limit: %s %s", _request.method, _request.url.path)
    return JSONResponse(status_code=503, content={"detail": "This took too long to load. Try again in a moment."})


@app.middleware("http")
async def add_no_store_headers(request: Request, call_next):
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        return response  # the live log stream sets its own no-cache, no-transform
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Added last, so it is the outermost layer and times the whole request.
app.add_middleware(RequestTimer)

# public_router (login and invite accept) is mounted first and carries no auth dependency;
# api_router requires get_current_user on every route (see app/api/v1/router.py).
app.include_router(public_router, prefix=settings.api_v1_prefix)
app.include_router(api_router, prefix=settings.api_v1_prefix)


@app.get("/health")
async def health():
    """Liveness — process is up (no dependency checks)."""
    return {"status": "ok", "service": "cip-api"}


@app.get("/health/ready")
async def health_ready():
    """Readiness — Postgres reachable."""
    db_name = None
    try:
        async with AsyncSessionLocal() as session:
            db_name = await session.scalar(text("SELECT current_database()"))
            await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — surface as not-ready
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "database": db_name,
                "error": type(exc).__name__,
            },
        )
    return {
        "status": "ready",
        "database": db_name,
        "ok": True,
    }
