import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import Settings
from app.core.errors import Unauthorized, ValidationFailed
from app.core.security import TokenService, hash_password, validate_password_policy, verify_password
from app.domain.models import Principal, Role


def test_password_hash_roundtrip_and_salting():
    h1, h2 = hash_password("S3cure-Passw0rd!"), hash_password("S3cure-Passw0rd!")
    assert h1 != h2  # unique salt per hash
    assert verify_password("S3cure-Passw0rd!", h1)
    assert not verify_password("wrong-password", h1)
    assert not verify_password("x", "garbage")


@pytest.mark.parametrize("pw", ["short1A!", "alllowercaseletters", "ALLUPPERCASE12"])
def test_password_policy_rejects_weak(pw):
    with pytest.raises(ValidationFailed):
        validate_password_policy(pw)


@pytest.fixture
def tokens():
    return TokenService(Settings(env="test"))


@pytest.fixture
def principal():
    return Principal(uuid.uuid4(), uuid.uuid4(), Role.AGENT)


def test_token_roundtrip(tokens, principal):
    pair = tokens.issue_pair(principal)
    assert tokens.verify(pair["access_token"]) == principal


def test_refresh_token_cannot_be_used_as_access(tokens, principal):
    pair = tokens.issue_pair(principal)
    with pytest.raises(Unauthorized):
        tokens.verify(pair["refresh_token"], expected_type="access")


def test_tampered_and_unsigned_tokens_rejected(tokens, principal):
    access = tokens.issue_pair(principal)["access_token"]
    # Privilege escalation attempt: re-sign with a different key and role=admin.
    claims = jwt.decode(access, options={"verify_signature": False})
    claims["role"] = "admin"
    with pytest.raises(Unauthorized):
        tokens.verify(jwt.encode(claims, "attacker-key-attacker-key-attacker-key", algorithm="HS256"))
    # alg=none
    unsigned = jwt.encode(claims, key=None, algorithm="none")
    with pytest.raises(Unauthorized):
        tokens.verify(unsigned)


def test_expired_token_rejected(principal):
    s = Settings(env="test")
    now = datetime.now(UTC)
    expired = jwt.encode({"sub": str(principal.user_id), "tid": str(principal.tenant_id), "role": "agent",
                          "type": "access", "iss": s.jwt_issuer, "aud": s.jwt_audience,
                          "iat": now - timedelta(hours=2), "exp": now - timedelta(hours=1)},
                         s.jwt_secret, algorithm="HS256")
    with pytest.raises(Unauthorized):
        TokenService(s).verify(expired)


def test_prod_refuses_insecure_config():
    with pytest.raises(ValueError):
        Settings(env="prod")
