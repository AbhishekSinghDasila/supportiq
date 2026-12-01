"""The AI triage pipeline, executed by workers for each new ticket.

redact PII → screen for injection → classify (LLM) → retrieve KB → draft (LLM) → validate → persist

Failure policy
* Transient LLM failure (timeout, 429, 5xx, breaker open): raise so the job retries with backoff;
  on the final attempt degrade to rule-based triage and route to a human instead.
* Permanent LLM failure or refusal: degrade immediately (retrying won't help).
* Guardrail hit: never call the LLM / never surface the draft; route to a human.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass

from app.core.errors import AppError, Conflict, DependencyUnavailable
from app.core.logging import log
from app.core.metrics import LLM_CALLS, LLM_TOKENS, TICKETS_FLAGGED
from app.domain.models import AuditEvent, Classification, Draft, Priority, TicketStatus, Triage
from app.domain.ports import Job, LLMProvider, Retriever, UnitOfWorkFactory
from app.infrastructure.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.rule_based import rule_based_classify
from app.services.guardrails import redact_pii, scan_for_injection, validate_draft

logger = logging.getLogger(__name__)

MIN_CONFIDENCE = 0.5


@dataclass
class PipelineConfig:
    top_k: int = 4
    min_score: float = 0.5


class TriagePipeline:
    def __init__(self, uow_factory: UnitOfWorkFactory, llm: LLMProvider, retriever: Retriever,
                 breaker: CircuitBreaker, config: PipelineConfig | None = None):
        self._uow = uow_factory
        self._llm = llm
        self._retriever = retriever
        self._breaker = breaker
        self._cfg = config or PipelineConfig()

    # -- LLM calls wrapped in the circuit breaker --------------------------------------
    def _call(self, operation: str, fn):
        start = time.perf_counter()
        try:
            result = self._breaker.call(fn, is_failure=lambda e: isinstance(e, DependencyUnavailable))
        except DependencyUnavailable:
            LLM_CALLS.labels(operation, "unavailable").inc()
            raise
        except AppError:
            LLM_CALLS.labels(operation, "error").inc()
            raise
        LLM_CALLS.labels(operation, "ok").inc()
        log(logger, logging.INFO, "llm call", operation=operation, ms=round((time.perf_counter() - start) * 1000))
        return result

    # -- Job handler -------------------------------------------------------------------
    def handle(self, job: Job, final_attempt: bool) -> None:
        tenant_id = uuid.UUID(job.payload["tenant_id"])
        ticket_id = uuid.UUID(job.payload["ticket_id"])

        with self._uow() as uow:
            ticket = uow.tickets.get(tenant_id, ticket_id)
            # Idempotency: duplicates or late retries for already-processed tickets are no-ops.
            if ticket is None or ticket.status not in (TicketStatus.NEW, TicketStatus.TRIAGING):
                return
            if ticket.status is TicketStatus.NEW:
                ticket.status = TicketStatus.TRIAGING
                uow.tickets.update(ticket, ticket.version)
                uow.commit()

        raw = f"Subject: {ticket.subject}\n\n{ticket.body}"
        redaction = redact_pii(raw)
        text = redaction.text  # nothing below this line ever sees raw PII
        flags: list[str] = [f"pii_redacted:{k}" for k in sorted(redaction.counts)]

        verdict = scan_for_injection(raw)
        if verdict.suspicious:
            TICKETS_FLAGGED.labels("prompt_injection").inc()
            flags.append("prompt_injection_suspected")
            log(logger, logging.WARNING, "injection suspected", ticket_id=str(ticket_id), matches=verdict.matches)
            self._finish(ticket, rule_based_classify(text), None, flags, TicketStatus.NEEDS_HUMAN)
            return

        # 1) Classify
        try:
            classification = self._call("classify", lambda: self._llm.classify(text))
        except DependencyUnavailable:
            if not final_attempt:
                raise  # let the job runner retry with backoff
            flags.append("llm_unavailable")
            self._finish(ticket, rule_based_classify(text), None, flags, TicketStatus.NEEDS_HUMAN)
            return
        except AppError as exc:  # refusal / permanent error
            flags.append(f"llm_{exc.code}")
            self._finish(ticket, rule_based_classify(text), None, flags, TicketStatus.NEEDS_HUMAN)
            return

        # 2) Retrieve grounded context (tenant-scoped)
        passages = [p for p in self._retriever.search(tenant_id, text, self._cfg.top_k)
                    if p.score >= self._cfg.min_score]

        # 3) Draft
        draft: Draft | None = None
        try:
            draft = self._call("draft", lambda: self._llm.draft_reply(text, passages))
        except DependencyUnavailable:
            if not final_attempt:
                raise
            flags.append("llm_unavailable")
        except AppError as exc:
            flags.append(f"llm_{exc.code}")

        status = TicketStatus.AWAITING_REVIEW
        if draft is None:
            status = TicketStatus.NEEDS_HUMAN
        else:
            context = "\n".join(p.text for p in passages)
            check = validate_draft(draft.text, draft.citations, {p.chunk_id for p in passages}, len(passages),
                                   context_text=context)
            if not check.ok:
                flags.extend(f"output_{p}" for p in check.problems)
                TICKETS_FLAGGED.labels("output_validation").inc()
                status = TicketStatus.NEEDS_HUMAN
            if not draft.grounded:
                flags.append("kb_gap")
                status = TicketStatus.NEEDS_HUMAN
        if classification.confidence < MIN_CONFIDENCE:
            flags.append("low_confidence")
            status = TicketStatus.NEEDS_HUMAN

        self._finish(ticket, classification, draft, flags, status)

    def _finish(self, ticket, c: Classification, draft: Draft | None, flags: list[str], status: TicketStatus):
        triage = Triage(
            category=c.category, priority=c.priority, sentiment=c.sentiment, summary=c.summary,
            confidence=c.confidence,
            draft_reply=draft.text if draft else None,
            citations=draft.citations if draft else [],
            model=(draft.model if draft else c.model) or c.model,
            input_tokens=c.input_tokens + (draft.input_tokens if draft else 0),
            output_tokens=c.output_tokens + (draft.output_tokens if draft else 0),
            flags=flags,
        )
        with self._uow() as uow:
            current = uow.tickets.get(ticket.tenant_id, ticket.id)
            if current is None or current.status is not TicketStatus.TRIAGING:
                return  # an agent already took over; don't clobber their work
            current.category = c.category
            current.priority = c.priority if isinstance(c.priority, Priority) else Priority(c.priority)
            current.status = status
            try:
                uow.tickets.update(current, current.version)
            except Conflict:
                return
            uow.tickets.save_triage(current.tenant_id, current.id, triage)
            uow.audit.add(AuditEvent(
                tenant_id=current.tenant_id, actor_id=None, action="ticket.triaged", resource=f"ticket:{current.id}",
                details={"status": status.value, "category": c.category, "priority": c.priority.value,
                         "flags": flags, "model": triage.model},
            ))
            uow.commit()
        LLM_TOKENS.labels(str(ticket.tenant_id), "input").inc(triage.input_tokens)
        LLM_TOKENS.labels(str(ticket.tenant_id), "output").inc(triage.output_tokens)
        log(logger, logging.INFO, "ticket triaged", ticket_id=str(ticket.id), status=status.value, flags=flags)
