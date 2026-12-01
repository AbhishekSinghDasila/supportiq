import pytest
from fastapi.testclient import TestClient

from app.container import Container
from app.core.config import Settings
from app.infrastructure.llm.fake_provider import FakeLLMProvider
from app.main import create_app

PASSWORD = "Correct-Horse-9-Battery"


@pytest.fixture
def settings() -> Settings:
    return Settings(env="test", database_url="sqlite://", run_embedded_worker=False, llm_provider="fake",
                    breaker_failure_threshold=3, breaker_reset_seconds=60, job_max_attempts=3)


@pytest.fixture
def llm() -> FakeLLMProvider:
    return FakeLLMProvider()


@pytest.fixture
def container(settings, llm) -> Container:
    c = Container(settings, llm=llm)
    yield c
    c.shutdown()


@pytest.fixture
def client(settings, container) -> TestClient:
    with TestClient(create_app(settings, container)) as tc:
        yield tc


def auth(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


class Org:
    """Builds a tenant with an admin, an agent and a customer via the public API."""

    def __init__(self, client: TestClient, slug: str):
        self.client = client
        r = client.post("/api/v1/auth/tenants", json={"org_name": slug.title(), "slug": slug,
                                                      "email": f"admin@{slug}.example.com", "password": PASSWORD})
        assert r.status_code == 201, r.text
        self.admin = auth(r.json())
        r = client.post("/api/v1/admin/users", headers=self.admin,
                        json={"email": f"agent@{slug}.example.com", "password": PASSWORD, "role": "agent"})
        assert r.status_code == 201, r.text
        self.agent = self.login(f"agent@{slug}.example.com")
        r = client.post("/api/v1/auth/signup", json={"tenant_slug": slug, "email": f"cust@{slug}.example.com",
                                                     "password": PASSWORD})
        assert r.status_code == 201, r.text
        self.customer = auth(r.json())

    def login(self, email: str) -> dict:
        r = self.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        return auth(r.json())


@pytest.fixture
def org(client) -> Org:
    return Org(client, "acme")
