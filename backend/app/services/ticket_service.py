"""Ticket use cases: intake, listing, human review of AI drafts, replies."""
from __future__ import annotations

import logging
import uuid

from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.logging import log
from app.domain.models import AuditEvent, Message, Principal, Ticket, TicketStatus, utcnow
from app.domain.ports import Job, JobQueue, UnitOfWorkFactory

logger = logging.getLogger(__name__)
TRIAGE_JOB = "triage_ticket"


class OutboxRelay:
    """Moves committed outbox rows onto the job queue (transactional outbox pattern).

    Publishing happens *before* rows are marked, so a crash in between causes a duplicate
    publish, never a lost job. Consumers are idempotent, which makes duplicates harmless.
    """

    def __init__(self, uow_factory: UnitOfWorkFactory, queue: JobQueue):
        self._uow = uow_factory
        self._queue = queue

    def flush(self, batch: int = 100) -> int:
        with self._uow() as uow:
            entries = uow.outbox.claim_pending(batch)
            for e in entries:
                self._queue.enqueue(Job(type=e.job_type, payload=e.payload))
            uow.outbox.mark_published([e.id for e in entries])
            uow.commit()
        return len(entries)


class TicketService:
    def __init__(self, uow_factory: UnitOfWorkFactory, relay: OutboxRelay):
        self._uow = uow_factory
        self._relay = relay

    def create(self, actor: Principal, subject: str, body: str, idempotency_key: str | None = None) -> Ticket:
        subject, body = subject.strip(), body.strip()
        if not subject or not body:
            raise ValidationFailed("Subject and body are required")
        with self._uow() as uow:
            if idempotency_key:
                existing = uow.tickets.get_by_idempotency_key(actor.tenant_id, actor.user_id, idempotency_key)
                if existing:
                    return existing  # safe client retry: same request → same ticket
            ticket = Ticket(id=uuid.uuid4(), tenant_id=actor.tenant_id, customer_id=actor.user_id,
                            subject=subject, body=body, idempotency_key=idempotency_key)
            uow.tickets.add(ticket)
            # Same transaction as the ticket: the triage job can't be lost if we crash after commit.
            uow.outbox.add(TRIAGE_JOB, {"tenant_id": str(actor.tenant_id), "ticket_id": str(ticket.id)})
            uow.audit.add(AuditEvent(tenant_id=actor.tenant_id, actor_id=actor.user_id, action="ticket.created",
                                     resource=f"ticket:{ticket.id}"))
            uow.commit()
        try:
            self._relay.flush()  # fast path; the worker's relay loop is the safety net
        except Exception:  # noqa: BLE001 — intake must not fail because the queue hiccuped
            log(logger, logging.WARNING, "outbox fast-path flush failed", ticket_id=str(ticket.id))
        return ticket

    def list(self, actor: Principal, status: TicketStatus | None = None, limit: int = 50, offset: int = 0):
        with self._uow() as uow:
            return uow.tickets.list(actor.tenant_id, customer_id=None if actor.is_staff else actor.user_id,
                                    status=status, limit=min(limit, 100), offset=offset)

    def get(self, actor: Principal, ticket_id: uuid.UUID) -> Ticket:
        with self._uow() as uow:
            return self._load_visible(uow, actor, ticket_id)

    @staticmethod
    def _load_visible(uow, actor: Principal, ticket_id: uuid.UUID) -> Ticket:
        t = uow.tickets.get(actor.tenant_id, ticket_id)
        # Same 404 for "doesn't exist" and "not yours" so IDs can't be probed.
        if t is None or (not actor.is_staff and t.customer_id != actor.user_id):
            raise NotFound("Ticket not found")
        return t

    def approve_draft(self, actor: Principal, ticket_id: uuid.UUID, expected_version: int,
                      edited_text: str | None = None) -> Ticket:
        if not actor.is_staff:
            raise Forbidden("Only agents can approve drafts")
        with self._uow() as uow:
            t = self._load_visible(uow, actor, ticket_id)
            if t.status is not TicketStatus.AWAITING_REVIEW or not (t.triage and t.triage.draft_reply):
                raise Conflict(f"Ticket is not awaiting review (status={t.status.value})")
            body = (edited_text or t.triage.draft_reply).strip()
            if not body:
                raise ValidationFailed("Reply cannot be empty")
            msg = Message(id=uuid.uuid4(), ticket_id=t.id, author_id=actor.user_id, body=body, is_ai_assisted=True)
            t.status = TicketStatus.RESOLVED
            uow.tickets.update(t, expected_version)
            uow.tickets.add_message(t.tenant_id, msg)
            uow.audit.add(AuditEvent(tenant_id=t.tenant_id, actor_id=actor.user_id, action="draft.approved",
                                     resource=f"ticket:{t.id}", details={"edited": edited_text is not None}))
            uow.commit()
            t.messages.append(msg)
            return t

    def reject_draft(self, actor: Principal, ticket_id: uuid.UUID, expected_version: int, reason: str) -> Ticket:
        if not actor.is_staff:
            raise Forbidden("Only agents can reject drafts")
        with self._uow() as uow:
            t = self._load_visible(uow, actor, ticket_id)
            if t.status is not TicketStatus.AWAITING_REVIEW:
                raise Conflict(f"Ticket is not awaiting review (status={t.status.value})")
            t.status = TicketStatus.NEEDS_HUMAN
            uow.tickets.update(t, expected_version)
            uow.audit.add(AuditEvent(tenant_id=t.tenant_id, actor_id=actor.user_id, action="draft.rejected",
                                     resource=f"ticket:{t.id}", details={"reason": reason[:500]}))
            uow.commit()
            return t

    def reply(self, actor: Principal, ticket_id: uuid.UUID, body: str, expected_version: int) -> Ticket:
        body = body.strip()
        if not body:
            raise ValidationFailed("Reply cannot be empty")
        with self._uow() as uow:
            t = self._load_visible(uow, actor, ticket_id)
            msg = Message(id=uuid.uuid4(), ticket_id=t.id, author_id=actor.user_id, body=body)
            if actor.is_staff:
                t.status = TicketStatus.RESOLVED
            elif t.status is TicketStatus.RESOLVED:
                t.status = TicketStatus.NEEDS_HUMAN  # customer follow-up re-opens the ticket
            uow.tickets.update(t, expected_version)
            uow.tickets.add_message(t.tenant_id, msg)
            uow.audit.add(AuditEvent(tenant_id=t.tenant_id, actor_id=actor.user_id, action="ticket.replied",
                                     resource=f"ticket:{t.id}"))
            uow.commit()
            t.messages.append(msg)
            t.updated_at = utcnow()
            return t
