import json
import logging
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

import sentry_sdk
from sentry_sdk.utils import BadDsn

from .config import settings

_CONTEXT: ContextVar[dict] = ContextVar("observability_context", default={})


@contextmanager
def log_context(**fields):
    context = _CONTEXT.set({**_CONTEXT.get(), **fields})
    try:
        yield
    finally:
        _CONTEXT.reset(context)


def trace_id() -> str | None:
    return _CONTEXT.get().get("trace_id")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **{
                key: str(value)
                for key, value in _CONTEXT.get().items()
                if value is not None
            },
        }
        for key in ("method", "route", "status", "duration_ms", "provider", "attempt"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info and record.exc_info[0]:
            # Exception messages may contain database parameters or provider response bodies.
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> None:
    if settings.log_json or settings.app_env == "production":
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    else:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _scrub_event(event, _hint):
    for key in ("request", "user", "breadcrumbs", "extra", "logentry"):
        event.pop(key, None)
    for exception in event.get("exception", {}).get("values", ()):
        exception.pop("value", None)
    tags = event.setdefault("tags", {})
    for key in ("trace_id", "job_id", "stage"):
        if (value := _CONTEXT.get().get(key)) is not None:
            tags[key] = str(value)
    return event


def configure_sentry() -> None:
    if settings.sentry_dsn:
        _initialize_sentry()


def _initialize_sentry() -> None:
    try:
        sentry_sdk.init(
            dsn=settings.sentry_dsn.get_secret_value(),
            release=settings.release_version,
            environment=settings.app_env,
            send_default_pii=False,
            include_local_variables=False,
            include_source_context=False,
            max_request_body_size="never",
            traces_sample_rate=0,
            default_integrations=False,
            auto_enabling_integrations=False,
            before_send=_scrub_event,
        )
    except BadDsn:
        raise RuntimeError("SENTRY_DSN is invalid.") from None


def capture_failure(error: BaseException) -> None:
    if settings.sentry_dsn:
        sentry_sdk.capture_exception(error)
