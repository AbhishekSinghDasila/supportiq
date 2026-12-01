"""Security primitives: password hashing (scrypt) and JWT issuance/verification."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import Settings
from app.core.errors import Unauthorized, ValidationFailed
from app.domain.models import Principal, Role

# scrypt parameters (OWASP: N=2^17 recommended for interactive logins on modern HW;
# 2^14 keeps tests fast while still memory-hard. Tune via deployment profiling.)
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _KEY_LEN = 2**14, 8, 1, 32


def validate_password_policy(password: str) -> None:
    if len(password) < 12:
        raise ValidationFailed("Password must be at least 12 characters")
    classes = [r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"]
    if sum(bool(re.search(c, password)) for c in classes) < 3:
        raise ValidationFailed("Password must mix at least 3 of: lowercase, uppercase, digits, symbols")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_KEY_LEN)
    enc = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${enc(salt)}${enc(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


# A pre-computed hash so login does the same work whether or not the user exists
# (prevents user enumeration via response timing).
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


class TokenService:
    def __init__(self, settings: Settings):
        self._s = settings

    def _issue(self, principal: Principal, token_type: str, ttl: timedelta) -> str:
        now = datetime.now(UTC)
        claims = {
            "sub": str(principal.user_id),
            "tid": str(principal.tenant_id),
            "role": principal.role.value,
            "type": token_type,
            "iss": self._s.jwt_issuer,
            "aud": self._s.jwt_audience,
            "iat": now,
            "nbf": now,
            "exp": now + ttl,
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(claims, self._s.jwt_secret, algorithm="HS256")

    def issue_pair(self, principal: Principal) -> dict[str, str | int]:
        return {
            "access_token": self._issue(principal, "access", timedelta(minutes=self._s.access_token_ttl_minutes)),
            "refresh_token": self._issue(principal, "refresh", timedelta(days=self._s.refresh_token_ttl_days)),
            "token_type": "bearer",  # nosec B105 — OAuth token type, not a secret
            "expires_in": self._s.access_token_ttl_minutes * 60,
        }

    def verify(self, token: str, expected_type: str = "access") -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._s.jwt_secret,
                algorithms=["HS256"],  # pin the algorithm: blocks alg=none / key-confusion attacks
                audience=self._s.jwt_audience,
                issuer=self._s.jwt_issuer,
                options={"require": ["exp", "iat", "sub", "tid", "role", "type"]},
            )
        except jwt.PyJWTError as exc:
            raise Unauthorized("Invalid or expired token") from exc
        if claims.get("type") != expected_type:
            raise Unauthorized("Wrong token type")
        try:
            return Principal(
                user_id=uuid.UUID(claims["sub"]), tenant_id=uuid.UUID(claims["tid"]), role=Role(claims["role"])
            )
        except ValueError as exc:
            raise Unauthorized("Malformed token claims") from exc
