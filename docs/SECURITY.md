# Security design

## Threat model (STRIDE summary)

| Threat | Example | Mitigation |
|--------|---------|------------|
| **S**poofing | Stolen / forged token | Short-lived JWT access tokens (15 min) signed HS256 with a ≥32-byte secret (RS256 + KMS in prod), refresh-token rotation, `iss`/`aud`/`exp`/`type` claims verified. |
| **T**ampering | Agent edits another tenant's ticket | Tenant id comes **only** from the verified token, never from the request body; every repository call is tenant-scoped; optimistic locking via `version`. |
| **R**epudiation | "I never approved that reply" | Append-only `audit_events` table: actor, action, resource, timestamp, request id. |
| **I**nformation disclosure | PII sent to LLM; cross-tenant RAG leakage | PII redaction before any LLM call; retriever filters by tenant id; error responses never include stack traces or internals. |
| **D**enial of service | Ticket flood; token-burning prompts | Token-bucket rate limiting per user + per IP; request body size cap; max ticket length; LLM `max_tokens` caps; per-tenant token metering. |
| **E**levation of privilege | Customer calls agent endpoint | Role-based access control enforced by a `require_roles(...)` dependency on every route; deny by default. |

## Authentication

* Passwords hashed with **scrypt** (n=2¹⁴, r=8, p=1, 16-byte salt) — memory-hard,
  stdlib, constant-time comparison via `hmac.compare_digest`.
* Password policy: ≥ 12 chars, mixed character classes.
* Login failures return a single generic message (no user enumeration) and
  are rate-limited more aggressively than other endpoints.
* Access token 15 min; refresh token 7 days, distinct `type` claim so one can't
  be used as the other.

## Authorization

| Endpoint group | customer | agent | admin |
|----------------|:-------:|:-----:|:-----:|
| Create ticket / view own tickets | ✅ | ✅ | ✅ |
| View all tenant tickets | ❌ | ✅ | ✅ |
| Approve / reject AI draft | ❌ | ✅ | ✅ |
| Manage KB articles | ❌ | ❌ | ✅ |
| View audit log, DLQ | ❌ | ❌ | ✅ |
| Create users | ❌ | ❌ | ✅ |

Customers only see **customer-visible** fields: AI internals (confidence,
injection flags, draft before approval) are never returned to them.

## OWASP Top-10 (web) coverage

| Risk | Control |
|------|---------|
| A01 Broken access control | RBAC dependency + tenant-scoped repositories; tests assert cross-tenant access returns 404. |
| A02 Cryptographic failures | scrypt hashing; secrets from env / secret manager; TLS terminated at ingress; HSTS header. |
| A03 Injection | SQLAlchemy parameterized queries only; Pydantic validation on all input; output encoding in the UI (`textContent`, never `innerHTML` with user data). |
| A04 Insecure design | Threat model above; human-in-the-loop for AI output. |
| A05 Security misconfiguration | Security headers middleware (CSP, X-Frame-Options, nosniff, Referrer-Policy); `/docs` disabled in production; app refuses to start in prod with the default JWT secret. |
| A06 Vulnerable components | Pinned dependencies, `pip-audit` + Bandit in CI, Dependabot. |
| A07 Auth failures | See authentication section. |
| A08 Integrity failures | Signed container images, CI runs on protected branches. |
| A09 Logging failures | Structured JSON logs + audit log; secrets & PII never logged. |
| A10 SSRF | The service makes no outbound requests to user-supplied URLs; the LLM provider endpoint is fixed by config. |

## OWASP Top-10 for LLM applications

| Risk | Control |
|------|---------|
| LLM01 Prompt injection | Heuristic injection scanner flags tickets → routed to a human; user content wrapped in `<ticket>` tags and the system prompt instructs the model to treat it as data; **the model has no tools and no authority** — its output is a draft that a human approves. |
| LLM02 Sensitive info disclosure | PII redaction before the call; output scanned for PII before storage; tenant-scoped retrieval. |
| LLM05 Improper output handling | Classification uses **structured outputs** validated against a Pydantic schema; citations validated against provided chunk ids; drafts rendered as text, never HTML. |
| LLM06 Excessive agency | No tool use, no autonomous sending. |
| LLM09 Misinformation | Grounding: draft must cite KB chunks; if retrieval finds nothing relevant, the model is told to say so and the ticket goes to a human. |
| LLM10 Unbounded consumption | `max_tokens` caps, per-tenant metering, rate limits, circuit breaker. |

## Secrets management

* Local: `.env` (git-ignored); `.env.example` documents keys without values.
* Kubernetes: `Secret` objects populated by External Secrets Operator from a cloud
  secret manager; never baked into images.
* `ANTHROPIC_API_KEY` is only mounted into worker pods — the API tier never calls the LLM.
