import logging
import signal
import time
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

from ..config import settings
from ..db import teams as _team_models  # noqa: F401
from ..db.jobs import Lease
from ..db.session import get_engine
from ..observability import capture_failure, configure_logging, configure_sentry
from ..pipeline.jobs import run_job
from ..providers.llm import close_llm_provider, get_llm_provider
from ..services import jobs
from ..services.queue import queue

LOGGER = logging.getLogger(__name__)


def work(stop: Event) -> None:
    consumer = str(uuid4())
    busy: dict[Future, Lease] = {}
    next_maintenance = 0.0
    next_scan = 0.0
    heartbeat_interval = min(2, settings.job_lease_seconds / 3)
    LOGGER.info("Worker started with concurrency %d", settings.worker_concurrency)
    with ThreadPoolExecutor(max_workers=settings.worker_concurrency) as executor:
        while not stop.is_set() or busy:
            for future in list(busy):
                if future.done():
                    lease = busy.pop(future)
                    try:
                        future.result()
                    except Exception:
                        LOGGER.exception(
                            "Worker job %s exited unexpectedly", lease.job_id
                        )

            now = time.monotonic()
            try:
                if now >= next_maintenance:
                    jobs.heartbeat(list(busy.values()))
                    if not stop.is_set():
                        jobs.recover_expired()
                    next_maintenance = now + heartbeat_interval

                free = settings.worker_concurrency - len(busy)
                if free and not stop.is_set():
                    candidates = []
                    for raw in queue.receive(consumer, count=free):
                        try:
                            candidates.append(UUID(raw))
                        except ValueError:
                            LOGGER.warning(
                                "Ignoring an invalid job ID in the Redis stream"
                            )
                    if not queue.enabled or now >= next_scan:
                        candidates.extend(jobs.queued_ids(free))
                        next_scan = now + 2
                    for job_id in dict.fromkeys(candidates):
                        lease = jobs.claim(job_id)
                        if lease:
                            busy[executor.submit(run_job, lease)] = lease
                            if len(busy) == settings.worker_concurrency:
                                break
            except Exception as error:
                LOGGER.exception("Could not dispatch or renew job work")
                capture_failure(error)
                next_maintenance = 0
                stop.wait(1.0)
            if stop.is_set():
                time.sleep(0.2)
            else:
                stop.wait(0.2)


def main() -> None:
    get_engine()
    configure_logging()
    configure_sentry()
    stop = Event()

    def shutdown(_signal, _frame):
        stop.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        get_llm_provider()
        work(stop)
    finally:
        close_llm_provider()
        queue.close()


if __name__ == "__main__":
    main()
