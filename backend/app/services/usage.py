import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import ROUND_HALF_UP
from functools import wraps
from time import monotonic_ns
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from ..config import settings
from ..db.session import get_engine, write_session
from ..db.usage import UsageRecord
from ..models import Meeting

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageScope:
    team_id: UUID
    stage: str
    job_id: UUID | None = None
    meeting_id: UUID | None = None


_scope: ContextVar[UsageScope | None] = ContextVar("usage_scope", default=None)


@contextmanager
def usage_scope(
    team_id: UUID,
    stage: str,
    *,
    job_id: UUID | None = None,
    meeting_id: UUID | None = None,
):
    old = _scope.set(UsageScope(team_id, stage, job_id, meeting_id))
    try:
        yield
    finally:
        _scope.reset(old)


def measure_meeting(stage: str):
    def decorate(function):
        @wraps(function)
        def measured(meeting_id_str: str, *args, **kwargs):
            meeting_id = UUID(meeting_id_str)
            with Session(get_engine()) as db:
                meeting = db.get(Meeting, meeting_id)
                team_id = meeting.team_id if meeting else None
            if team_id is None:
                return function(meeting_id_str, *args, **kwargs)
            with usage_scope(team_id, stage, meeting_id=meeting_id):
                return function(meeting_id_str, *args, **kwargs)

        return measured

    return decorate


def _tokens(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2_147_483_647 else None


@contextmanager
def provider_call(provider: str, model: str):
    scope = _scope.get()
    fields: dict = {}
    started = monotonic_ns()
    status = "OK"
    try:
        yield fields
    except Exception:
        status = "ERROR"
        raise
    finally:
        if scope is not None:
            elapsed = (monotonic_ns() - started) // 1_000_000
            LOGGER.info("Provider call completed", extra={"provider": provider, "duration_ms": elapsed, "status": status})
            prompt = _tokens(fields.get("prompt_tokens"))
            completion = _tokens(fields.get("completion_tokens"))
            cost = None
            if provider == "faster-whisper":
                cost = 0
            elif prompt is not None and completion is not None:
                rate_in = settings.llm_input_usd_per_million_tokens
                rate_out = settings.llm_output_usd_per_million_tokens
                if rate_in is not None and rate_out is not None:
                    cost = int(
                        (prompt * rate_in + completion * rate_out).to_integral_value(
                            rounding=ROUND_HALF_UP
                        )
                    )
            try:
                with write_session(get_engine()) as db:
                    db.add(
                        UsageRecord(
                            team_id=scope.team_id,
                            job_id=scope.job_id,
                            meeting_id=scope.meeting_id,
                            stage=scope.stage,
                            provider=provider,
                            model=model,
                            status=status,
                            duration_ms=elapsed,
                            input_tokens=prompt,
                            output_tokens=completion,
                            audio_ms=fields.get("audio_ms"),
                            cost_microusd=cost,
                        )
                    )
            except SQLAlchemyError:
                LOGGER.exception(
                    "Could not record %s usage for workspace %s",
                    provider,
                    scope.team_id,
                )
