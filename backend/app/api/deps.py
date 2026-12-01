"""FastAPI dependencies: container access, authentication, RBAC, per-user rate limiting."""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.container import Container
from app.core.errors import Forbidden, RateLimited, Unauthorized
from app.domain.models import Principal, Role

_bearer = HTTPBearer(auto_error=False)


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def current_principal(
    c: ContainerDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise Unauthorized("Missing bearer token")
    principal = c.tokens.verify(creds.credentials, expected_type="access")
    allowed, retry_after = c.rate_limiter.hit(f"user:{principal.user_id}", c.settings.rate_limit_per_minute)
    if not allowed:
        raise RateLimited(retry_after)
    return principal


PrincipalDep = Annotated[Principal, Depends(current_principal)]


def require_roles(*roles: Role) -> Callable[[Principal], Principal]:
    """Deny-by-default RBAC guard: `Depends(require_roles(Role.ADMIN))`."""

    def _guard(p: PrincipalDep) -> Principal:
        if p.role not in roles:
            raise Forbidden("Insufficient role")
        return p

    return _guard


StaffDep = Annotated[Principal, Depends(require_roles(Role.ADMIN, Role.AGENT))]
AdminDep = Annotated[Principal, Depends(require_roles(Role.ADMIN))]


def client_ip(request: Request) -> str:
    # Behind a trusted ingress, configure uvicorn --proxy-headers / --forwarded-allow-ips
    # so request.client reflects the real client; never trust X-Forwarded-For blindly.
    return request.client.host if request.client else "unknown"
