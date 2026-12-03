import logging
import time

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError, ResponseError
from redis.retry import Retry

from ..config import settings

LOGGER = logging.getLogger(__name__)


class JobQueue:
    """Redis signals wake workers. The database keeps each job and its lease."""

    def __init__(self):
        self._redis = (
            Redis.from_url(
                settings.redis_url.get_secret_value(),
                decode_responses=True,
                socket_connect_timeout=0.7,
                socket_timeout=1,
                retry=Retry(NoBackoff(), 0),
            )
            if settings.redis_url
            else None
        )
        self._stream = settings.redis_stream
        self._group = "mediascribe-workers"
        self._ready = False
        self._retry_at = 0.0

    @property
    def enabled(self) -> bool:
        return self._redis is not None

    def health(self) -> str:
        if self._redis is None:
            return "disabled"
        try:
            return "ok" if self._redis.ping() else "unavailable"
        except RedisError:
            return "unavailable"

    def close(self) -> None:
        if self._redis:
            self._redis.close()

    def publish(self, job_id) -> None:
        if self._redis is None:
            return
        try:
            self._redis.xadd(
                self._stream, {"job_id": str(job_id)}, maxlen=10_000, approximate=True
            )
        except RedisError as exc:
            LOGGER.warning(
                "Redis publish failed (%s). The database will dispatch the job.",
                type(exc).__name__,
            )

    def receive(self, consumer: str, count: int) -> list[str]:
        if self._redis is None or time.monotonic() < self._retry_at:
            return []
        try:
            if not self._ready:
                try:
                    self._redis.xgroup_create(self._stream, self._group, id="0-0", mkstream=True)
                except ResponseError as exc:
                    if "BUSYGROUP" not in str(exc):
                        raise
                self._ready = True
            # These messages only wake the worker. A missed signal is recovered
            # by scanning QUEUED jobs, so pending entries need no Redis lease.
            streams = self._redis.xreadgroup(
                self._group,
                consumer,
                {self._stream: ">"},
                count=count,
                noack=True,
            )
            return [
                fields["job_id"]
                for _, entries in streams
                for _, fields in entries
                if "job_id" in fields
            ]
        except RedisError as exc:
            self._ready = False
            self._retry_at = time.monotonic() + 3
            LOGGER.warning(
                "Redis read failed (%s). Falling back to the database.",
                type(exc).__name__,
            )
            return []


queue = JobQueue()
