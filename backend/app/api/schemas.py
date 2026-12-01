"""Request/response DTOs. Validation at the edge; domain objects never leak raw."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.domain.models import Priority, Role, Sentiment, TicketStatus

_STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)  # reject unknown fields (mass assignment)


class TenantRegisterIn(BaseModel):
    model_config = _STRICT
    org_name: str = Field(min_length=2, max_length=200)
    slug: str = Field(min_length=3, max_length=64)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class SignupIn(BaseModel):
    model_config = _STRICT
    tenant_slug: str = Field(min_length=3, max_length=64)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginIn(BaseModel):
    model_config = _STRICT
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(BaseModel):
    model_config = _STRICT
    refresh_token: str = Field(max_length=4096)


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int


class MeOut(BaseModel):
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role


class UserCreateIn(BaseModel):
    model_config = _STRICT
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    role: Role


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role
    is_active: bool
    created_at: datetime


class TicketCreateIn(BaseModel):
    model_config = _STRICT
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=10, max_length=10_000)


class MessageOut(BaseModel):
    id: uuid.UUID
    author_id: uuid.UUID
    body: str
    is_ai_assisted: bool
    created_at: datetime


class TriageOut(BaseModel):
    category: str
    priority: Priority
    sentiment: Sentiment
    summary: str
    confidence: float
    draft_reply: str | None
    citations: list[str]
    flags: list[str]
    model: str
    input_tokens: int
    output_tokens: int


class CustomerTicketOut(BaseModel):
    """What a customer may see: no AI internals, no unapproved drafts."""

    id: uuid.UUID
    subject: str
    body: str
    status: TicketStatus
    created_at: datetime
    updated_at: datetime
    version: int
    messages: list[MessageOut]


class StaffTicketOut(CustomerTicketOut):
    customer_id: uuid.UUID
    priority: Priority
    category: str | None
    triage: TriageOut | None


class ApproveIn(BaseModel):
    model_config = _STRICT
    expected_version: int
    edited_reply: str | None = Field(default=None, max_length=5000)


class RejectIn(BaseModel):
    model_config = _STRICT
    expected_version: int
    reason: str = Field(min_length=3, max_length=500)


class ReplyIn(BaseModel):
    model_config = _STRICT
    expected_version: int
    body: str = Field(min_length=1, max_length=5000)


class KBCreateIn(BaseModel):
    model_config = _STRICT
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=20, max_length=50_000)


class KBOut(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    created_at: datetime


class AuditOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    resource: str
    details: dict
    at: datetime


class DeadLetterOut(BaseModel):
    id: str
    type: str
    attempts: int
    last_error: str | None
