"""HTTP routes. Thin: parse/validate → call a service → map to a response DTO."""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.api import schemas as s
from app.api.deps import AdminDep, ContainerDep, PrincipalDep, StaffDep, client_ip
from app.core.errors import RateLimited
from app.core.metrics import REGISTRY
from app.domain.models import Principal, Ticket, TicketStatus

# ---------------------------------------------------------------- auth
auth = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _login_throttle(c, request: Request, key: str) -> None:
    allowed, retry_after = c.rate_limiter.hit(f"auth:{client_ip(request)}:{key}",
                                              c.settings.login_rate_limit_per_minute)
    if not allowed:
        raise RateLimited(retry_after)


@auth.post("/tenants", response_model=s.TokenOut, status_code=201)
def register_tenant(body: s.TenantRegisterIn, c: ContainerDep, request: Request):
    _login_throttle(c, request, "register")
    return c.auth.register_tenant(body.org_name, body.slug, body.email, body.password)


@auth.post("/signup", response_model=s.TokenOut, status_code=201)
def signup(body: s.SignupIn, c: ContainerDep, request: Request):
    _login_throttle(c, request, "signup")
    return c.auth.signup_customer(body.tenant_slug, body.email, body.password)


@auth.post("/login", response_model=s.TokenOut)
def login(body: s.LoginIn, c: ContainerDep, request: Request):
    _login_throttle(c, request, body.email.lower())  # slows credential stuffing per account and per IP
    return c.auth.login(body.email, body.password)


@auth.post("/refresh", response_model=s.TokenOut)
def refresh(body: s.RefreshIn, c: ContainerDep):
    return c.auth.refresh(body.refresh_token)


@auth.get("/me", response_model=s.MeOut)
def me(p: PrincipalDep):
    return s.MeOut(user_id=p.user_id, tenant_id=p.tenant_id, role=p.role)


# ---------------------------------------------------------------- tickets
tickets = APIRouter(prefix="/api/v1/tickets", tags=["tickets"])


def _to_out(t: Ticket, p: Principal) -> s.CustomerTicketOut | s.StaffTicketOut:
    msgs = [s.MessageOut(id=m.id, author_id=m.author_id, body=m.body, is_ai_assisted=m.is_ai_assisted,
                         created_at=m.created_at) for m in t.messages]
    base = dict(id=t.id, subject=t.subject, body=t.body, status=t.status, created_at=t.created_at,
                updated_at=t.updated_at, version=t.version, messages=msgs)
    if not p.is_staff:
        return s.CustomerTicketOut(**base)
    triage = None
    if t.triage:
        tr = t.triage
        triage = s.TriageOut(category=tr.category, priority=tr.priority, sentiment=tr.sentiment, summary=tr.summary,
                             confidence=tr.confidence, draft_reply=tr.draft_reply, citations=tr.citations,
                             flags=tr.flags, model=tr.model, input_tokens=tr.input_tokens,
                             output_tokens=tr.output_tokens)
    return s.StaffTicketOut(**base, customer_id=t.customer_id, priority=t.priority, category=t.category,
                            triage=triage)


TicketOut = s.StaffTicketOut | s.CustomerTicketOut


@tickets.post("", response_model=TicketOut, status_code=201)
def create_ticket(
    body: s.TicketCreateIn, p: PrincipalDep, c: ContainerDep,
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
):
    return _to_out(c.tickets.create(p, body.subject, body.body, idempotency_key), p)


@tickets.get("", response_model=list[TicketOut])
def list_tickets(
    p: PrincipalDep, c: ContainerDep,
    status_: Annotated[TicketStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return [_to_out(t, p) for t in c.tickets.list(p, status_, limit, offset)]


@tickets.get("/{ticket_id}", response_model=TicketOut)
def get_ticket(ticket_id: uuid.UUID, p: PrincipalDep, c: ContainerDep):
    return _to_out(c.tickets.get(p, ticket_id), p)


@tickets.post("/{ticket_id}/approve", response_model=s.StaffTicketOut)
def approve(ticket_id: uuid.UUID, body: s.ApproveIn, p: StaffDep, c: ContainerDep):
    return _to_out(c.tickets.approve_draft(p, ticket_id, body.expected_version, body.edited_reply), p)


@tickets.post("/{ticket_id}/reject", response_model=s.StaffTicketOut)
def reject(ticket_id: uuid.UUID, body: s.RejectIn, p: StaffDep, c: ContainerDep):
    return _to_out(c.tickets.reject_draft(p, ticket_id, body.expected_version, body.reason), p)


@tickets.post("/{ticket_id}/replies", response_model=TicketOut)
def reply(ticket_id: uuid.UUID, body: s.ReplyIn, p: PrincipalDep, c: ContainerDep):
    return _to_out(c.tickets.reply(p, ticket_id, body.body, body.expected_version), p)


# ---------------------------------------------------------------- knowledge base
kb = APIRouter(prefix="/api/v1/kb", tags=["knowledge-base"])


@kb.post("", response_model=s.KBOut, status_code=201)
def create_article(body: s.KBCreateIn, p: AdminDep, c: ContainerDep):
    a = c.kb.create(p, body.title, body.body)
    return s.KBOut(id=a.id, title=a.title, body=a.body, created_at=a.created_at)


@kb.get("", response_model=list[s.KBOut])
def list_articles(p: StaffDep, c: ContainerDep):
    return [s.KBOut(id=a.id, title=a.title, body=a.body, created_at=a.created_at) for a in c.kb.list(p)]


@kb.delete("/{article_id}", status_code=204)
def delete_article(article_id: uuid.UUID, p: AdminDep, c: ContainerDep):
    c.kb.delete(p, article_id)
    return Response(status_code=204)


# ---------------------------------------------------------------- admin
admin = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@admin.post("/users", response_model=s.UserOut, status_code=201)
def create_user(body: s.UserCreateIn, p: AdminDep, c: ContainerDep):
    u = c.auth.create_user(p, body.email, body.password, body.role)
    return s.UserOut(id=u.id, email=u.email, role=u.role, is_active=u.is_active, created_at=u.created_at)


@admin.get("/users", response_model=list[s.UserOut])
def list_users(p: AdminDep, c: ContainerDep):
    return [s.UserOut(id=u.id, email=u.email, role=u.role, is_active=u.is_active, created_at=u.created_at)
            for u in c.auth.list_users(p)]


@admin.get("/audit", response_model=list[s.AuditOut])
def audit_log(p: AdminDep, c: ContainerDep, limit: Annotated[int, Query(ge=1, le=500)] = 100):
    with c.uow_factory() as uow:
        events = uow.audit.list(p.tenant_id, limit)
    return [s.AuditOut(id=e.id, actor_id=e.actor_id, action=e.action, resource=e.resource, details=e.details,
                       at=e.at) for e in events]


@admin.get("/dead-letters", response_model=list[s.DeadLetterOut])
def dead_letters(p: AdminDep, c: ContainerDep):
    # Only this tenant's jobs: the DLQ is shared infrastructure.
    return [s.DeadLetterOut(id=j.id, type=j.type, attempts=j.attempts, last_error=j.last_error)
            for j in c.queue.dead_letters() if j.payload.get("tenant_id") == str(p.tenant_id)]


# ---------------------------------------------------------------- ops
ops = APIRouter(tags=["ops"])


@ops.get("/healthz")
def liveness():
    """Process is alive. Deliberately checks nothing external (avoid restart storms)."""
    return {"status": "ok"}


@ops.get("/readyz")
def readiness(c: ContainerDep, response: Response):
    """Ready to take traffic: DB (and Redis if configured) reachable."""
    checks: dict[str, str] = {}
    try:
        with c.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:  # noqa: BLE001
        checks["database"] = "fail"
    if c.redis is not None:
        try:
            c.redis.ping()
            checks["redis"] = "ok"
        except Exception:  # noqa: BLE001
            checks["redis"] = "fail"
    checks["llm_circuit"] = c.breaker.state.value  # informational: API doesn't need the LLM
    ok = all(v == "ok" for k, v in checks.items() if k != "llm_circuit")
    response.status_code = status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ok else "not_ready", "checks": checks, "queue_depth": c.queue.depth()}


@ops.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
