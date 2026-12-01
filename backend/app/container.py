"""Composition root: the only place that knows which concrete adapters are used."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.rate_limit import InMemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.core.security import TokenService
from app.domain.ports import JobQueue, LLMProvider
from app.infrastructure.circuit_breaker import CircuitBreaker
from app.infrastructure.db import SqlUnitOfWork, create_schema, make_engine
from app.infrastructure.queue import InMemoryJobQueue, RedisJobQueue
from app.infrastructure.retrieval import BM25Retriever
from app.services.auth_service import AuthService
from app.services.job_runner import JobRunner
from app.services.kb_service import KnowledgeService
from app.services.ticket_service import TRIAGE_JOB, OutboxRelay, TicketService
from app.services.triage_pipeline import PipelineConfig, TriagePipeline


def _build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "anthropic":
        from app.infrastructure.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(settings.llm_model, settings.llm_timeout_seconds, settings.llm_max_retries)
    from app.infrastructure.llm.fake_provider import FakeLLMProvider

    return FakeLLMProvider()


@dataclass
class Container:
    settings: Settings
    llm: LLMProvider | None = None  # injectable for tests
    _stop: threading.Event = field(default_factory=threading.Event)
    _worker_thread: threading.Thread | None = None

    def __post_init__(self) -> None:
        s = self.settings
        self.engine = make_engine(s.database_url)
        if s.env != "prod":
            create_schema(self.engine)
        session_factory = sessionmaker(self.engine, expire_on_commit=False)
        self.uow_factory = lambda: SqlUnitOfWork(session_factory)

        redis_client = None
        if s.redis_url:
            import redis

            redis_client = redis.Redis.from_url(s.redis_url)
        self.redis = redis_client
        self.queue: JobQueue = RedisJobQueue(redis_client) if redis_client else InMemoryJobQueue()
        self.rate_limiter: RateLimiter = RedisRateLimiter(redis_client) if redis_client else InMemoryRateLimiter()

        self.tokens = TokenService(s)
        self.llm = self.llm or _build_llm(s)
        self.breaker = CircuitBreaker("llm", s.breaker_failure_threshold, s.breaker_reset_seconds)
        self.retriever = BM25Retriever(self.uow_factory)
        self.relay = OutboxRelay(self.uow_factory, self.queue)

        self.auth = AuthService(self.uow_factory, self.tokens)
        self.tickets = TicketService(self.uow_factory, self.relay)
        self.kb = KnowledgeService(self.uow_factory)
        self.pipeline = TriagePipeline(self.uow_factory, self.llm, self.retriever, self.breaker,
                                       PipelineConfig(top_k=s.retrieval_top_k, min_score=s.retrieval_min_score))
        self.runner = JobRunner(self.queue, {TRIAGE_JOB: self.pipeline.handle}, s.job_max_attempts,
                                relay_flush=self.relay.flush)

    # Dev convenience: run the worker loop inside the API process.
    def start_embedded_worker(self) -> None:
        self._stop.clear()
        self._worker_thread = threading.Thread(
            target=self.runner.run_forever, args=(self._stop, self.settings.worker_concurrency),
            name="embedded-worker", daemon=True,
        )
        self._worker_thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._worker_thread:
            self._worker_thread.join(timeout=5)
        self.engine.dispose()
