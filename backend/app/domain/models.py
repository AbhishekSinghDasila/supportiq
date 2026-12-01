"""Domain entities and value objects. Pure Python: no framework or ORM imports."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum


def utcnow() -> datetime:
    return datetime.now(UTC)


class Role(str, Enum):
    ADMIN = "admin"
    AGENT = "agent"
    CUSTOMER = "customer"


class TicketStatus(str, Enum):
    NEW = "new"
    TRIAGING = "triaging"
    AWAITING_REVIEW = "awaiting_review"
    NEEDS_HUMAN = "needs_human"
    RESOLVED = "resolved"


class Priority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class Sentiment(str, Enum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


CATEGORIES = ("billing", "technical", "account", "shipping", "feature_request", "other")


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. Built only from a verified token."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role

    @property
    def is_staff(self) -> bool:
        return self.role in (Role.ADMIN, Role.AGENT)


@dataclass
class Tenant:
    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class User:
    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    password_hash: str
    role: Role
    is_active: bool = True
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class Message:
    id: uuid.UUID
    ticket_id: uuid.UUID
    author_id: uuid.UUID
    body: str
    is_ai_assisted: bool = False
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class Triage:
    category: str
    priority: Priority
    sentiment: Sentiment
    summary: str
    confidence: float
    draft_reply: str | None = None
    citations: list[str] = field(default_factory=list)  # KB chunk ids used by the draft
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    flags: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class Ticket:
    id: uuid.UUID
    tenant_id: uuid.UUID
    customer_id: uuid.UUID
    subject: str
    body: str
    status: TicketStatus = TicketStatus.NEW
    priority: Priority = Priority.MEDIUM
    category: str | None = None
    version: int = 1
    idempotency_key: str | None = None
    triage: Triage | None = None
    messages: list[Message] = field(default_factory=list)
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)


@dataclass
class KBArticle:
    id: uuid.UUID
    tenant_id: uuid.UUID
    title: str
    body: str
    created_by: uuid.UUID
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class Passage:
    """A retrieved KB chunk handed to the LLM."""

    chunk_id: str
    article_id: str
    title: str
    text: str
    score: float


@dataclass(frozen=True)
class Classification:
    category: str
    priority: Priority
    sentiment: Sentiment
    summary: str
    confidence: float
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


@dataclass(frozen=True)
class Draft:
    text: str
    citations: list[str]
    grounded: bool  # False when the model said the KB doesn't cover the question
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


@dataclass
class AuditEvent:
    tenant_id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    resource: str
    details: dict = field(default_factory=dict)
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    at: datetime = field(default_factory=utcnow)
