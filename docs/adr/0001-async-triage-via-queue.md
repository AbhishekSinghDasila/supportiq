# ADR 0001 — Triage runs asynchronously through a queue

**Status:** accepted

## Context
LLM calls take seconds and the provider can rate-limit or fail. Running triage
inside the `POST /tickets` request would tie API latency and availability to the
provider.

## Decision
Ticket creation writes the ticket and an outbox row in one transaction and
returns `201` immediately. A relay publishes outbox rows to the job queue (Redis
Streams in prod, in-memory in dev/tests). Workers consume, process idempotently,
retry with backoff, and dead-letter after 5 attempts.

## Consequences
+ Intake availability is independent of the LLM.
+ API and worker tiers scale independently.
− Triage results are eventually consistent; the UI polls / shows "triaging…".
− One more piece of infrastructure (Redis).
