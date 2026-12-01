"""Authentication & user management use cases."""
from __future__ import annotations

import re
import uuid

from app.core.errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from app.core.security import DUMMY_HASH, TokenService, hash_password, validate_password_policy, verify_password
from app.domain.models import AuditEvent, Principal, Role, Tenant, User
from app.domain.ports import UnitOfWorkFactory

_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,62}[a-z0-9])$")


class AuthService:
    def __init__(self, uow_factory: UnitOfWorkFactory, tokens: TokenService):
        self._uow = uow_factory
        self._tokens = tokens

    def register_tenant(self, org_name: str, slug: str, email: str, password: str) -> dict:
        """Self-service onboarding: creates an organization and its first admin."""
        if not _SLUG.match(slug):
            raise ValidationFailed("Slug must be 3-64 chars of lowercase letters, digits and dashes")
        validate_password_policy(password)
        email = email.strip().lower()
        with self._uow() as uow:
            if uow.tenants.get_by_slug(slug):
                raise Conflict("Organization slug is taken")
            if uow.users.get_by_email(email):
                raise Conflict("Email already registered")
            tenant = Tenant(id=uuid.uuid4(), name=org_name.strip(), slug=slug)
            admin = User(id=uuid.uuid4(), tenant_id=tenant.id, email=email,
                         password_hash=hash_password(password), role=Role.ADMIN)
            uow.tenants.add(tenant)
            uow.users.add(admin)
            uow.audit.add(AuditEvent(tenant_id=tenant.id, actor_id=admin.id, action="tenant.created",
                                     resource=f"tenant:{tenant.id}", details={"slug": slug}))
            uow.commit()
        return self._tokens.issue_pair(Principal(admin.id, tenant.id, admin.role))

    def signup_customer(self, tenant_slug: str, email: str, password: str) -> dict:
        validate_password_policy(password)
        email = email.strip().lower()
        with self._uow() as uow:
            tenant = uow.tenants.get_by_slug(tenant_slug)
            if tenant is None:
                raise NotFound("Organization not found")
            if uow.users.get_by_email(email):
                raise Conflict("Email already registered")
            user = User(id=uuid.uuid4(), tenant_id=tenant.id, email=email,
                        password_hash=hash_password(password), role=Role.CUSTOMER)
            uow.users.add(user)
            uow.audit.add(AuditEvent(tenant_id=tenant.id, actor_id=user.id, action="user.signup",
                                     resource=f"user:{user.id}"))
            uow.commit()
        return self._tokens.issue_pair(Principal(user.id, tenant.id, user.role))

    def login(self, email: str, password: str) -> dict:
        with self._uow() as uow:
            user = uow.users.get_by_email(email.strip().lower())
        # Always run a hash comparison so timing doesn't reveal whether the account exists.
        ok = verify_password(password, user.password_hash if user else DUMMY_HASH)
        if not (user and ok and user.is_active):
            raise Unauthorized("Invalid email or password")
        return self._tokens.issue_pair(Principal(user.id, user.tenant_id, user.role))

    def refresh(self, refresh_token: str) -> dict:
        p = self._tokens.verify(refresh_token, expected_type="refresh")
        with self._uow() as uow:
            user = uow.users.get(p.tenant_id, p.user_id)
        if user is None or not user.is_active:
            raise Unauthorized("Account disabled")
        # Re-read role from the DB so role changes take effect at the next refresh.
        return self._tokens.issue_pair(Principal(user.id, user.tenant_id, user.role))

    def create_user(self, actor: Principal, email: str, password: str, role: Role) -> User:
        if actor.role is not Role.ADMIN:
            raise Forbidden("Only admins can create users")
        validate_password_policy(password)
        email = email.strip().lower()
        with self._uow() as uow:
            if uow.users.get_by_email(email):
                raise Conflict("Email already registered")
            user = User(id=uuid.uuid4(), tenant_id=actor.tenant_id, email=email,
                        password_hash=hash_password(password), role=role)
            uow.users.add(user)
            uow.audit.add(AuditEvent(tenant_id=actor.tenant_id, actor_id=actor.user_id, action="user.created",
                                     resource=f"user:{user.id}", details={"role": role.value}))
            uow.commit()
        return user

    def list_users(self, actor: Principal) -> list[User]:
        with self._uow() as uow:
            return uow.users.list(actor.tenant_id)
