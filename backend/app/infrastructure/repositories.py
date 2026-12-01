"""SQLAlchemy repository adapters. Every tenant-owned query is filtered by tenant_id."""
from __future__ import annotations

import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.errors import Conflict
from app.domain.models import (
    AuditEvent,
    KBArticle,
    Message,
    Passage,
    Priority,
    Role,
    Sentiment,
    Tenant,
    Ticket,
    TicketStatus,
    Triage,
    User,
    utcnow,
)
from app.domain.ports import OutboxEntry
from app.infrastructure.orm import (
    AuditRow,
    KBArticleRow,
    KBChunkRow,
    MessageRow,
    OutboxRow,
    TenantRow,
    TicketRow,
    TriageRow,
    UserRow,
)


class SqlTenantRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, tenant: Tenant) -> None:
        self.s.add(TenantRow(id=tenant.id, name=tenant.name, slug=tenant.slug, created_at=tenant.created_at))
        self.s.flush()  # dependent rows (users, audit) reference it within the same transaction

    def get_by_slug(self, slug: str) -> Tenant | None:
        r = self.s.scalar(select(TenantRow).where(TenantRow.slug == slug))
        return Tenant(id=r.id, name=r.name, slug=r.slug, created_at=r.created_at) if r else None


def _user(r: UserRow) -> User:
    return User(
        id=r.id, tenant_id=r.tenant_id, email=r.email, password_hash=r.password_hash,
        role=Role(r.role), is_active=r.is_active, created_at=r.created_at,
    )


class SqlUserRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, user: User) -> None:
        self.s.add(UserRow(
            id=user.id, tenant_id=user.tenant_id, email=user.email, password_hash=user.password_hash,
            role=user.role.value, is_active=user.is_active, created_at=user.created_at,
        ))

    def get(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None:
        r = self.s.scalar(select(UserRow).where(UserRow.tenant_id == tenant_id, UserRow.id == user_id))
        return _user(r) if r else None

    def get_by_email(self, email: str) -> User | None:
        r = self.s.scalar(select(UserRow).where(UserRow.email == email))
        return _user(r) if r else None

    def list(self, tenant_id: uuid.UUID) -> list[User]:
        rows = self.s.scalars(select(UserRow).where(UserRow.tenant_id == tenant_id).order_by(UserRow.created_at))
        return [_user(r) for r in rows]


def _triage(r: TriageRow | None) -> Triage | None:
    if r is None:
        return None
    return Triage(
        category=r.category, priority=Priority(r.priority), sentiment=Sentiment(r.sentiment), summary=r.summary,
        confidence=r.confidence, draft_reply=r.draft_reply, citations=list(r.citations or []), model=r.model,
        input_tokens=r.input_tokens, output_tokens=r.output_tokens, flags=list(r.flags or []),
        created_at=r.created_at,
    )


def _ticket(r: TicketRow) -> Ticket:
    return Ticket(
        id=r.id, tenant_id=r.tenant_id, customer_id=r.customer_id, subject=r.subject, body=r.body,
        status=TicketStatus(r.status), priority=Priority(r.priority), category=r.category, version=r.version,
        idempotency_key=r.idempotency_key, triage=_triage(r.triage),
        messages=[
            Message(id=m.id, ticket_id=m.ticket_id, author_id=m.author_id, body=m.body,
                    is_ai_assisted=m.is_ai_assisted, created_at=m.created_at)
            for m in r.messages
        ],
        created_at=r.created_at, updated_at=r.updated_at,
    )


class SqlTicketRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, t: Ticket) -> None:
        self.s.add(TicketRow(
            id=t.id, tenant_id=t.tenant_id, customer_id=t.customer_id, subject=t.subject, body=t.body,
            status=t.status.value, priority=t.priority.value, category=t.category, version=t.version,
            idempotency_key=t.idempotency_key, created_at=t.created_at, updated_at=t.updated_at,
        ))

    def get(self, tenant_id: uuid.UUID, ticket_id: uuid.UUID) -> Ticket | None:
        r = self.s.scalar(select(TicketRow).where(TicketRow.tenant_id == tenant_id, TicketRow.id == ticket_id))
        return _ticket(r) if r else None

    def get_by_idempotency_key(self, tenant_id, customer_id, key) -> Ticket | None:
        r = self.s.scalar(select(TicketRow).where(
            TicketRow.tenant_id == tenant_id, TicketRow.customer_id == customer_id, TicketRow.idempotency_key == key
        ))
        return _ticket(r) if r else None

    def list(self, tenant_id, *, customer_id=None, status=None, limit=50, offset=0) -> list[Ticket]:
        q = select(TicketRow).where(TicketRow.tenant_id == tenant_id)
        if customer_id is not None:
            q = q.where(TicketRow.customer_id == customer_id)
        if status is not None:
            q = q.where(TicketRow.status == status.value)
        q = q.order_by(TicketRow.created_at.desc()).limit(limit).offset(offset)
        return [_ticket(r) for r in self.s.scalars(q)]

    def update(self, t: Ticket, expected_version: int) -> None:
        """Optimistic concurrency: the UPDATE only matches if nobody else changed the row."""
        res = self.s.execute(
            update(TicketRow)
            .where(TicketRow.tenant_id == t.tenant_id, TicketRow.id == t.id, TicketRow.version == expected_version)
            .values(status=t.status.value, priority=t.priority.value, category=t.category,
                    version=expected_version + 1, updated_at=utcnow())
        )
        if res.rowcount != 1:
            raise Conflict("Ticket was modified by someone else; reload and retry")
        t.version = expected_version + 1

    def add_message(self, tenant_id: uuid.UUID, m: Message) -> None:
        self.s.add(MessageRow(
            id=m.id, tenant_id=tenant_id, ticket_id=m.ticket_id, author_id=m.author_id, body=m.body,
            is_ai_assisted=m.is_ai_assisted, created_at=m.created_at,
        ))

    def save_triage(self, tenant_id: uuid.UUID, ticket_id: uuid.UUID, tr: Triage) -> None:
        self.s.merge(TriageRow(
            ticket_id=ticket_id, tenant_id=tenant_id, category=tr.category, priority=tr.priority.value,
            sentiment=tr.sentiment.value, summary=tr.summary, confidence=tr.confidence, draft_reply=tr.draft_reply,
            citations=tr.citations, flags=tr.flags, model=tr.model, input_tokens=tr.input_tokens,
            output_tokens=tr.output_tokens, created_at=tr.created_at,
        ))


class SqlKnowledgeRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, a: KBArticle, chunks: list[str]) -> None:
        self.s.add(KBArticleRow(id=a.id, tenant_id=a.tenant_id, title=a.title, body=a.body,
                                created_by=a.created_by, created_at=a.created_at))
        self.s.flush()
        for i, text in enumerate(chunks):
            self.s.add(KBChunkRow(id=uuid.uuid4(), tenant_id=a.tenant_id, article_id=a.id, position=i, text=text))

    def list(self, tenant_id: uuid.UUID) -> list[KBArticle]:
        rows = self.s.scalars(select(KBArticleRow).where(KBArticleRow.tenant_id == tenant_id)
                              .order_by(KBArticleRow.created_at.desc()))
        return [KBArticle(id=r.id, tenant_id=r.tenant_id, title=r.title, body=r.body,
                          created_by=r.created_by, created_at=r.created_at) for r in rows]

    def delete(self, tenant_id: uuid.UUID, article_id: uuid.UUID) -> bool:
        self.s.execute(delete(KBChunkRow).where(KBChunkRow.tenant_id == tenant_id,
                                                KBChunkRow.article_id == article_id))
        res = self.s.execute(delete(KBArticleRow).where(KBArticleRow.tenant_id == tenant_id,
                                                        KBArticleRow.id == article_id))
        return res.rowcount == 1

    def all_chunks(self, tenant_id: uuid.UUID) -> list[Passage]:
        rows = self.s.execute(
            select(KBChunkRow.id, KBChunkRow.article_id, KBArticleRow.title, KBChunkRow.text)
            .join(KBArticleRow, KBArticleRow.id == KBChunkRow.article_id)
            .where(KBChunkRow.tenant_id == tenant_id)
        )
        return [Passage(chunk_id=str(cid), article_id=str(aid), title=title, text=text, score=0.0)
                for cid, aid, title, text in rows]


class SqlAuditRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, e: AuditEvent) -> None:
        self.s.add(AuditRow(id=e.id, tenant_id=e.tenant_id, actor_id=e.actor_id, action=e.action,
                            resource=e.resource, details=e.details, at=e.at))

    def list(self, tenant_id: uuid.UUID, limit: int = 100) -> list[AuditEvent]:
        rows = self.s.scalars(select(AuditRow).where(AuditRow.tenant_id == tenant_id)
                              .order_by(AuditRow.at.desc()).limit(limit))
        return [AuditEvent(id=r.id, tenant_id=r.tenant_id, actor_id=r.actor_id, action=r.action,
                           resource=r.resource, details=r.details, at=r.at) for r in rows]


class SqlOutboxRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, job_type: str, payload: dict) -> None:
        self.s.add(OutboxRow(id=uuid.uuid4(), job_type=job_type, payload=payload))

    def claim_pending(self, limit: int = 100) -> list[OutboxEntry]:
        # SKIP LOCKED lets several relay replicas drain the outbox concurrently (Postgres).
        rows = self.s.scalars(
            select(OutboxRow).where(OutboxRow.published_at.is_(None)).order_by(OutboxRow.created_at)
            .limit(limit).with_for_update(skip_locked=True)
        )
        return [OutboxEntry(id=r.id, job_type=r.job_type, payload=r.payload) for r in rows]

    def mark_published(self, ids: list[uuid.UUID]) -> None:
        if ids:
            self.s.execute(update(OutboxRow).where(OutboxRow.id.in_(ids)).values(published_at=utcnow()))
