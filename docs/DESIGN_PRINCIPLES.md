# Software design principles applied

## SOLID

| Principle | Where |
|-----------|-------|
| **Single responsibility** | `AuthService` only authenticates; `Guardrails` only inspects text; `TriagePipeline` only orchestrates; repositories only persist. |
| **Open/closed** | New LLM provider, queue, or retriever = new adapter class implementing the port; no service code changes. |
| **Liskov substitution** | `InMemoryJobQueue` and `RedisJobQueue` are interchangeable; tests run the full pipeline on the in-memory one. |
| **Interface segregation** | Small ports (`JobQueue`, `Retriever`, `LLMProvider`) instead of one "infrastructure" god-interface. |
| **Dependency inversion** | Services take ports in their constructors; `container.py` is the only place that knows concrete classes. |

## Other principles

* **Hexagonal architecture / ports & adapters** — domain has zero framework imports.
* **Fail safe, degrade gracefully** — LLM down → rule-based triage + human queue, never a lost ticket.
* **Secure by default** — deny-by-default RBAC, tenant id from token only, prod refuses insecure config.
* **Idempotency everywhere** — job handlers and ticket creation can be retried safely.
* **12-Factor** — config from environment, stateless processes, logs to stdout, dev/prod parity via containers.
* **Explicit over implicit** — typed domain models, Pydantic schemas at the API edge, no dict-passing between layers.
* **Testability** — every external dependency is behind a port, so unit and API tests run in < 5 s with no network.

## Design patterns

| Pattern | Use |
|---------|-----|
| Repository | `SqlTicketRepository`, `SqlUserRepository`, ... |
| Strategy | `LLMProvider`, `Retriever` implementations |
| Circuit breaker | `infrastructure/circuit_breaker.py` around LLM calls |
| Transactional outbox | `outbox` table + relay → queue |
| Unit of work | SQLAlchemy session per request / per job |
| Dependency injection | FastAPI `Depends` + `Container` composition root |
| Chain of responsibility | Guardrail checks run in sequence in the pipeline |
