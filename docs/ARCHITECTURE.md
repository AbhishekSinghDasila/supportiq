# SupportIQ — Architecture

> AI-assisted customer-support platform: tickets come in, get triaged by an LLM,
> grounded reply drafts are generated from the company knowledge base (RAG), and
> a human agent approves before anything reaches the customer.

## 1. Problem statement

Support teams drown in repetitive tickets. Manual triage (category, priority,
routing) is slow and inconsistent; agents spend most of their time re-typing
answers that already exist in the knowledge base. Naive "let the chatbot answer"
approaches are risky: hallucinations, prompt injection, leaked PII, and no audit
trail.

**Goal:** cut time-to-first-response and handling time while keeping a human in
the loop, every AI decision auditable, and customer data protected.

### Functional requirements

| # | Requirement |
|---|-------------|
| F1 | Multi-tenant: each organization's data is fully isolated. |
| F2 | Roles: `admin` (manage org + KB), `agent` (work tickets), `customer` (own tickets only). |
| F3 | Customers create tickets and see replies. |
| F4 | Each new ticket is triaged automatically: category, priority, sentiment, summary. |
| F5 | A reply draft is generated **only from KB content**, with citations. |
| F6 | Agents approve / edit / reject drafts. Nothing AI-generated is sent unreviewed. |
| F7 | Admins manage KB articles; articles are chunked and indexed for retrieval. |
| F8 | All security-relevant actions are written to an append-only audit log. |

### Non-functional requirements

| Quality | Target |
|---------|--------|
| Availability | 99.9 % for the API; ticket intake never depends on LLM availability. |
| Latency | p95 < 200 ms for CRUD endpoints; triage completes async within 30 s p95. |
| Scalability | Stateless API + worker tiers scale horizontally; 1k tickets/min per worker pool. |
| Security | OWASP ASVS L2, OWASP LLM Top-10 mitigations, tenant isolation enforced in the data layer. |
| Cost | LLM spend tracked per tenant; prompt caching on the static system prompt. |
| Operability | Structured logs with request IDs, Prometheus metrics, liveness/readiness probes. |

## 2. High-level architecture

```mermaid
flowchart LR
    subgraph Client
      UI[Web UI / API clients]
    end
    subgraph Edge
      LB[Ingress / Load balancer<br/>TLS, WAF]
    end
    subgraph API["API tier (stateless, N replicas)"]
      MW[Middleware:<br/>request-id, security headers,<br/>rate limit, metrics]
      R[Routers] --> S[Application services]
      S --> P[(Ports / interfaces)]
    end
    subgraph Worker["Worker tier (N replicas)"]
      W[Job consumer] --> PL[Triage pipeline]
      PL --> G[Guardrails:<br/>PII redaction, injection scan,<br/>output validation]
      PL --> RET[Retriever]
      PL --> CB[Circuit breaker] --> LLM[LLM provider adapter]
    end
    DB[(PostgreSQL<br/>tickets, KB, audit)]
    Q[(Redis Streams<br/>job queue + DLQ)]
    RL[(Redis<br/>rate-limit buckets)]
    CL[Claude API]

    UI --> LB --> MW --> R
    P --> DB
    S -- enqueue triage job --> Q
    Q --> W
    W --> DB
    RET --> DB
    LLM --> CL
    MW --> RL
```

### Why this shape

* **Intake is decoupled from AI.** Creating a ticket is a DB insert plus an
  enqueue (transactional outbox). If Claude is slow or down, tickets are still
  accepted; triage catches up when the provider recovers.
* **Stateless API.** No session affinity: JWTs carry identity, rate-limit state
  lives in Redis. Any replica can serve any request → horizontal scaling.
* **Worker tier is separately scalable.** LLM calls are slow (seconds) and
  bursty. Scaling them independently of the API avoids head-of-line blocking.

## 3. Layered (hexagonal) design

```
app/
├── domain/          # Entities, enums, value objects, port interfaces. No framework imports.
├── services/        # Use cases: AuthService, TicketService, KnowledgeService, TriagePipeline, Guardrails
├── infrastructure/  # Adapters: SQLAlchemy repos, queues, LLM providers, retriever, circuit breaker
├── api/             # FastAPI routers, request/response schemas, dependency wiring
├── core/            # Cross-cutting: config, security primitives, logging, metrics, errors, rate limiting
└── worker.py        # Worker process entry point
```

Dependency rule: `api → services → domain ← infrastructure`. Services depend on
**ports** (`TicketRepository`, `LLMProvider`, `JobQueue`, `Retriever`), never on
concrete adapters. The composition root (`app/container.py`) picks adapters from
config — SQLite + in-memory queue + fake LLM for tests, Postgres + Redis +
Claude in production.

## 4. Ticket lifecycle

```mermaid
stateDiagram-v2
    [*] --> NEW: customer creates ticket
    NEW --> TRIAGING: worker picks job
    TRIAGING --> AWAITING_REVIEW: triage + draft OK
    TRIAGING --> NEEDS_HUMAN: injection suspected / LLM unavailable / low confidence
    AWAITING_REVIEW --> RESOLVED: agent approves (optionally edits) draft
    AWAITING_REVIEW --> NEEDS_HUMAN: agent rejects draft
    NEEDS_HUMAN --> RESOLVED: agent writes reply manually
    RESOLVED --> [*]
```

## 5. Triage pipeline (worker)

```mermaid
sequenceDiagram
    participant Q as Queue
    participant W as Worker
    participant G as Guardrails
    participant R as Retriever
    participant L as LLM (Claude)
    participant DB as Database

    Q->>W: triage_ticket(ticket_id, tenant_id)
    W->>DB: load ticket (tenant-scoped)
    W->>G: redact PII (emails, phones, cards, SSNs)
    W->>G: scan for prompt injection
    alt injection suspected
        W->>DB: status=NEEDS_HUMAN, flag, audit
    else clean
        W->>L: classify (structured output → Pydantic schema)
        W->>R: top-k KB chunks (tenant-scoped)
        W->>L: draft reply grounded in chunks, cite [n]
        W->>G: validate output (citations ⊆ provided chunks, no PII, length)
        W->>DB: save triage + draft, status=AWAITING_REVIEW
    end
    Note over W,L: Circuit breaker + retries with jitter.<br/>Breaker open → rule-based fallback classifier,<br/>no draft, status=NEEDS_HUMAN.
```

Failed jobs retry with exponential backoff (max 5 attempts) and then move to a
**dead-letter queue** that operators can inspect and replay.

## 6. Data model

```mermaid
erDiagram
    TENANT ||--o{ USER : has
    TENANT ||--o{ TICKET : has
    TENANT ||--o{ KB_ARTICLE : has
    KB_ARTICLE ||--o{ KB_CHUNK : "split into"
    TICKET ||--o{ MESSAGE : thread
    TICKET ||--o| AI_TRIAGE : "triaged by"
    TENANT ||--o{ AUDIT_EVENT : records
    TICKET { uuid id; uuid tenant_id; uuid customer_id; string subject; text body; enum status; enum priority; string category; int version }
    AI_TRIAGE { uuid ticket_id; string category; enum priority; string sentiment; text summary; text draft_reply; json citations; float confidence; string model; int input_tokens; int output_tokens }
    AUDIT_EVENT { uuid id; uuid tenant_id; uuid actor_id; string action; string resource; json details; datetime at }
```

Every tenant-owned table carries `tenant_id`, and every repository method takes
the tenant id as a required argument — there is no "unscoped" query path.
`ticket.version` provides optimistic concurrency so two agents can't
overwrite each other's approval.

## 7. Scalability & reliability

| Concern | Mechanism |
|---------|-----------|
| Horizontal scale | Stateless API pods behind HPA (CPU + RPS); worker pods behind HPA on queue lag. |
| Back-pressure | Bounded queue consumer concurrency; 429 + `Retry-After` from the token-bucket limiter. |
| LLM outages | Circuit breaker (closed → open → half-open), retries with full jitter, graceful degradation to rule-based triage. |
| Duplicate work | Idempotent jobs (status check before processing), `Idempotency-Key` header on ticket creation. |
| Lost jobs | Transactional outbox: job row written in same DB transaction as ticket; relay publishes. At-least-once delivery + idempotent consumers. |
| Poison messages | Max attempts → DLQ. |
| Database | Connection pooling, indexes on `(tenant_id, status, created_at)`, read replicas for reporting, partition `audit_events` by month. |
| Retrieval | Pluggable `Retriever` port. Default BM25 (no extra infra); swap to pgvector / OpenSearch at scale without touching services. |
| Cost | Prompt caching on the static system prompt; per-tenant token metering; effort tuned per call (`low` for classification, `medium` for drafting). |
| Deploys | Rolling updates, readiness probe gates traffic, `PodDisruptionBudget`, DB migrations are expand/contract. |

## 8. Capacity estimate (back-of-envelope)

* 1,000 tenants × 2,000 tickets/day = 2 M tickets/day ≈ **23 tickets/s avg, ~100/s peak**.
* Two LLM calls/ticket at ~3 s each, async. At 100/s peak we need ~600 concurrent
  LLM calls → ~30 worker pods × 20 concurrent jobs each. Provider rate limits,
  not compute, are the binding constraint, so the queue absorbs bursts.
* Storage: ~4 KB/ticket incl. triage → 8 GB/day → partition + archive after 1 year.

See also: [SECURITY.md](SECURITY.md), [LLM_DESIGN.md](LLM_DESIGN.md),
[DESIGN_PRINCIPLES.md](DESIGN_PRINCIPLES.md), [adr/](adr/).
