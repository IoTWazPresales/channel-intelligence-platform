"""Give the API's own loggers a timestamp and level (N-0089 log view).

Before this the API had no logging configuration: ``app.*`` messages went through Python's last-resort handler,
so only WARNING and above appeared in ``api.err.log``, bare, with no time or level. The ``app`` logger now writes
INFO and above to stderr in the same shape Celery uses in ``worker.err.log``::

    [2026-10-22 21:51:22,858: INFO/app.services.imports.cst_apply_sync] message

uvicorn's access lines keep their shape and get the time the request took at the end::

    INFO:     127.0.0.1:0 - "GET /api/v1/brief/signals HTTP/1.1" 200 OK 412ms

That is the time until the answer was ready to send. Not applied under pytest, so test output and ``caplog`` stay as they were.
"""

from __future__ import annotations

import logging
import sys
import time
from contextvars import ContextVar
from typing import Any

from app.core.job_log_context import install_job_log_tagging

APP_LOG_FORMAT = "[%(asctime)s: %(levelname)s/%(name)s] %(message)s"
_HANDLER_FLAG = "_cip_app_log_handler"


_request_started: ContextVar[float | None] = ContextVar("cip_request_started", default=None)


class RequestTimer:
    """Outermost ASGI layer: notes when a request came in, for the access line."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = _request_started.set(time.perf_counter())
        try:
            await self.app(scope, receive, send)
        finally:
            _request_started.reset(token)


def request_duration() -> str:
    started = _request_started.get()
    return "" if started is None else f" {round((time.perf_counter() - started) * 1000)}ms"


def configure_access_log_duration() -> int:
    """Add the duration to uvicorn's access lines. Returns how many handlers were changed."""
    from uvicorn.logging import AccessFormatter

    class _TimedAccessFormatter(AccessFormatter):
        def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 - logging's own name
            return super().formatMessage(record) + request_duration()

    changed = 0
    for handler in logging.getLogger("uvicorn.access").handlers:
        old = handler.formatter
        if type(old) is AccessFormatter:
            handler.setFormatter(_TimedAccessFormatter(old._fmt, old.datefmt, use_colors=old.use_colors))
            changed += 1
    return changed


def configure_api_app_logging(*, force: bool = False) -> bool:
    """Attach the stderr handler to the ``app`` logger once. Returns True when it did."""
    install_job_log_tagging()
    if "pytest" in sys.modules and not force:
        return False
    app_logger = logging.getLogger("app")
    if any(getattr(h, _HANDLER_FLAG, False) for h in app_logger.handlers):
        return False
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(APP_LOG_FORMAT))
    setattr(handler, _HANDLER_FLAG, True)
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)
    return True
