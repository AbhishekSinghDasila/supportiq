"""Generic job runner: dispatch, retry with exponential backoff + full jitter, dead-lettering."""
from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.core.logging import log
from app.core.metrics import JOB_LATENCY, JOBS_PROCESSED
from app.domain.ports import Job, JobQueue

logger = logging.getLogger(__name__)
Handler = Callable[[Job, bool], None]  # (job, final_attempt)


def backoff_seconds(attempt: int, base: float = 2.0, cap: float = 300.0) -> float:
    """Full jitter (AWS architecture blog): spreads retries out so failures don't synchronise."""
    return random.uniform(0, min(cap, base * 2 ** attempt))  # noqa: S311 # nosec B311 — jitter, not crypto


class JobRunner:
    def __init__(self, queue: JobQueue, handlers: dict[str, Handler], max_attempts: int = 5,
                 relay_flush: Callable[[], int] | None = None):
        self._q = queue
        self._handlers = handlers
        self._max = max_attempts
        self._relay_flush = relay_flush

    def process(self, job: Job) -> str:
        handler = self._handlers.get(job.type)
        start = time.perf_counter()
        if handler is None:
            self._q.dead_letter(job)
            self._q.ack(job)
            JOBS_PROCESSED.labels(job.type, "unknown_type").inc()
            return "dead_lettered"
        try:
            handler(job, job.attempts + 1 >= self._max)
        except Exception as exc:  # noqa: BLE001 — any handler failure is retried / dead-lettered
            job.attempts += 1
            job.last_error = f"{type(exc).__name__}: {exc}"[:500]
            if job.attempts >= self._max:
                self._q.dead_letter(job)
                outcome = "dead_lettered"
                log(logger, logging.ERROR, "job dead-lettered", job_id=job.id, type=job.type, error=job.last_error)
            else:
                self._q.enqueue(job, delay_seconds=backoff_seconds(job.attempts))
                outcome = "retried"
                log(logger, logging.WARNING, "job retry scheduled", job_id=job.id, attempt=job.attempts,
                    error=job.last_error)
            self._q.ack(job)
            JOBS_PROCESSED.labels(job.type, outcome).inc()
            return outcome
        self._q.ack(job)
        JOBS_PROCESSED.labels(job.type, "ok").inc()
        JOB_LATENCY.labels(job.type).observe(time.perf_counter() - start)
        return "ok"

    def drain(self, max_jobs: int = 1000) -> int:
        """Process everything currently due (tests / CLI). Returns number of jobs handled."""
        n = 0
        while n < max_jobs and (job := self._q.dequeue(timeout_seconds=0)) is not None:
            self.process(job)
            n += 1
        return n

    def run_forever(self, stop: threading.Event, concurrency: int = 4) -> None:
        log(logger, logging.INFO, "worker started", concurrency=concurrency)
        sem = threading.Semaphore(concurrency)  # bounded concurrency = back-pressure on the LLM
        last_relay = 0.0
        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="job") as pool:
            while not stop.is_set():
                if self._relay_flush and time.monotonic() - last_relay > 1.0:
                    try:
                        self._relay_flush()
                    except Exception:  # noqa: BLE001
                        logger.exception("outbox relay failed")
                    last_relay = time.monotonic()
                if not sem.acquire(timeout=0.5):
                    continue
                job = self._q.dequeue(timeout_seconds=0.5)
                if job is None:
                    sem.release()
                    continue
                pool.submit(self._run_and_release, job, sem)
        log(logger, logging.INFO, "worker stopped")

    def _run_and_release(self, job: Job, sem: threading.Semaphore) -> None:
        try:
            self.process(job)
        finally:
            sem.release()
