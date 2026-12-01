"""Ports: the interfaces services depend on. Adapters in `infrastructure/` implement them."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ContextManager, Protocol

from app.domain.models import (
    AuditEvent,
    Classification,
    Draft,
    KBArticle,
    Message,
    Passage,
    Tenant,
    Ticket,
    TicketStatus,
    Triage,
    User,
)


class TenantRepository(Protocol):
    def add(self, tenant: Tenant) -> None: ...
    def get_by_slug(self, slug: str) -> Tenant | None: ...


class UserRepository(Protocol):
    def add(self, user: User) -> None: ...
    def get(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None: ...
    def get_by_email(self, email: str) -> User | None: ...
    def list(self, tenant_id: uuid.UUID) -> list[User]: ...


class TicketRepository(Protocol):
    def add(self, ticket: Ticket) -> None: ...
    def get(self, tenant_id: uuid.UUID, ticket_id: uuid.UUID) -> Ticket | None: ...
    def get_by_idempotency_key(self, tenant_id: uuid.UUID, customer_id: uuid.UUID, key: str) -> Ticket | None: ...
    def list(
        self,
        tenant_id: uuid.UUID,
        *,
        customer_id: uuid.UUID | None = None,
        status: TicketStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Ticket]: ...
    def update(self, ticket: Ticket, expected_version: int) -> None:
        """Persist status/priority/category/triage. Raises Conflict on version mismatch."""
    def add_message(self, tenant_id: uuid.UUID, message: Message) -> None: ...
    def save_triage(self, tenant_id: uuid.UUID, ticket_id: uuid.UUID, triage: Triage) -> None: ...


class KnowledgeRepository(Protocol):
    def add(self, article: KBArticle, chunks: list[str]) -> None: ...
    def list(self, tenant_id: uuid.UUID) -> list[KBArticle]: ...
    def delete(self, tenant_id: uuid.UUID, article_id: uuid.UUID) -> bool: ...
    def all_chunks(self, tenant_id: uuid.UUID) -> list[Passage]: ...


class AuditRepository(Protocol):
    def add(self, event: AuditEvent) -> None: ...
    def list(self, tenant_id: uuid.UUID, limit: int = 100) -> list[AuditEvent]: ...


@dataclass
class OutboxEntry:
    id: uuid.UUID
    job_type: str
    payload: dict


class OutboxRepository(Protocol):
    def add(self, job_type: str, payload: dict) -> None: ...
    def claim_pending(self, limit: int = 100) -> list[OutboxEntry]: ...
    def mark_published(self, ids: list[uuid.UUID]) -> None: ...


class UnitOfWork(Protocol):
    """One transaction. Repos share it; commit() makes all writes atomic."""

    tenants: TenantRepository
    users: UserRepository
    tickets: TicketRepository
    kb: KnowledgeRepository
    audit: AuditRepository
    outbox: OutboxRepository

    def __enter__(self) -> UnitOfWork: ...
    def __exit__(self, *exc) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


UnitOfWorkFactory = Callable[[], ContextManager[UnitOfWork]]


@dataclass
class Job:
    type: str
    payload: dict
    attempts: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    last_error: str | None = None
    receipt: str | None = None  # broker-specific delivery handle used by ack()


class JobQueue(Protocol):
    def enqueue(self, job: Job, delay_seconds: float = 0) -> None: ...
    def dequeue(self, timeout_seconds: float = 1.0) -> Job | None: ...
    def ack(self, job: Job) -> None: ...
    def dead_letter(self, job: Job) -> None: ...
    def dead_letters(self, limit: int = 100) -> list[Job]: ...
    def depth(self) -> int: ...


class Retriever(Protocol):
    def search(self, tenant_id: uuid.UUID, query: str, k: int) -> list[Passage]: ...


class LLMProvider(Protocol):
    name: str

    def classify(self, ticket_text: str) -> Classification: ...
    def draft_reply(self, ticket_text: str, passages: list[Passage]) -> Draft: ...
