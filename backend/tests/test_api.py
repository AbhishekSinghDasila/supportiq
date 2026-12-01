from tests.conftest import PASSWORD, Org

KB_ARTICLE = {
    "title": "Duplicate charges",
    "body": "If you were charged twice, the duplicate payment is refunded automatically within 5 business days.",
}
TICKET = {"subject": "Charged twice", "body": "I was charged twice this month for my subscription."}


def test_end_to_end_ticket_flow(client, container, org):
    assert client.post("/api/v1/kb", headers=org.admin, json=KB_ARTICLE).status_code == 201

    r = client.post("/api/v1/tickets", headers=org.customer, json=TICKET)
    assert r.status_code == 201
    tid = r.json()["id"]
    assert r.json()["status"] == "new"

    container.runner.drain()  # worker processes the outbox → queue → pipeline

    staff_view = client.get(f"/api/v1/tickets/{tid}", headers=org.agent).json()
    assert staff_view["status"] == "awaiting_review"
    assert staff_view["triage"]["category"] == "billing"
    assert staff_view["triage"]["draft_reply"]

    r = client.post(f"/api/v1/tickets/{tid}/approve", headers=org.agent,
                    json={"expected_version": staff_view["version"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "resolved"

    customer_view = client.get(f"/api/v1/tickets/{tid}", headers=org.customer).json()
    assert customer_view["status"] == "resolved"
    assert customer_view["messages"][0]["is_ai_assisted"] is True
    assert "triage" not in customer_view  # AI internals never exposed to customers

    actions = [e["action"] for e in client.get("/api/v1/admin/audit", headers=org.admin).json()]
    assert {"ticket.created", "ticket.triaged", "draft.approved", "kb.created"} <= set(actions)


def test_tenant_isolation(client, org):
    other = Org(client, "globex")
    tid = client.post("/api/v1/tickets", headers=org.customer, json=TICKET).json()["id"]
    # Another tenant's staff cannot see or act on it — and can't even tell it exists.
    assert client.get(f"/api/v1/tickets/{tid}", headers=other.agent).status_code == 404
    assert client.post(f"/api/v1/tickets/{tid}/approve", headers=other.admin,
                       json={"expected_version": 1}).status_code == 404
    assert client.get("/api/v1/tickets", headers=other.agent).json() == []


def test_customers_only_see_their_own_tickets(client, org):
    tid = client.post("/api/v1/tickets", headers=org.customer, json=TICKET).json()["id"]
    r = client.post("/api/v1/auth/signup", json={"tenant_slug": "acme", "email": "other@acme.example.com",
                                                 "password": PASSWORD})
    other_customer = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get(f"/api/v1/tickets/{tid}", headers=other_customer).status_code == 404


def test_rbac(client, org):
    assert client.post("/api/v1/kb", headers=org.customer, json=KB_ARTICLE).status_code == 403
    assert client.post("/api/v1/kb", headers=org.agent, json=KB_ARTICLE).status_code == 403
    assert client.get("/api/v1/admin/audit", headers=org.agent).status_code == 403
    tid = client.post("/api/v1/tickets", headers=org.customer, json=TICKET).json()["id"]
    assert client.post(f"/api/v1/tickets/{tid}/approve", headers=org.customer,
                       json={"expected_version": 1}).status_code == 403
    assert client.get("/api/v1/tickets").status_code == 401


def test_optimistic_locking(client, container, org):
    client.post("/api/v1/kb", headers=org.admin, json=KB_ARTICLE)
    tid = client.post("/api/v1/tickets", headers=org.customer, json=TICKET).json()["id"]
    container.runner.drain()
    v = client.get(f"/api/v1/tickets/{tid}", headers=org.agent).json()["version"]
    assert client.post(f"/api/v1/tickets/{tid}/approve", headers=org.agent,
                       json={"expected_version": v - 1}).status_code == 409


def test_idempotency_key(client, org):
    h = {**org.customer, "Idempotency-Key": "abc-123"}
    a = client.post("/api/v1/tickets", headers=h, json=TICKET).json()
    b = client.post("/api/v1/tickets", headers=h, json=TICKET).json()
    assert a["id"] == b["id"]
    assert len(client.get("/api/v1/tickets", headers=org.customer).json()) == 1


def test_login_is_rate_limited_and_does_not_enumerate(client, org):
    bad = {"email": "admin@acme.example.com", "password": "wrong-password"}
    unknown = client.post("/api/v1/auth/login", json={"email": "nobody@acme.example.com", "password": "x"})
    wrong = client.post("/api/v1/auth/login", json=bad)
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json()
    statuses = [client.post("/api/v1/auth/login", json=bad).status_code for _ in range(15)]
    assert 429 in statuses
    assert "Retry-After" in client.post("/api/v1/auth/login", json=bad).headers


def test_validation_errors_do_not_echo_input(client):
    r = client.post("/api/v1/auth/tenants", json={"org_name": "X", "slug": "ab", "email": "nope",
                                                  "password": "short-secret", "is_admin": True})
    assert r.status_code == 422
    assert "short-secret" not in r.text
    assert any("is_admin" in str(d["loc"]) for d in r.json()["error"]["details"])  # unknown fields rejected


def test_security_headers_and_request_id(client):
    r = client.get("/healthz", headers={"X-Request-ID": "trace-abc-12345"})
    assert r.headers["X-Request-ID"] == "trace-abc-12345"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert client.get("/healthz", headers={"X-Request-ID": "bad\nvalue"}).headers["X-Request-ID"] != "bad\nvalue"


def test_body_size_limit(client, org):
    huge = {"subject": "big", "body": "x" * 70_000}
    assert client.post("/api/v1/tickets", headers=org.customer, json=huge).status_code == 413


def test_ops_endpoints(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["checks"]["database"] == "ok"
    assert "supportiq_http_requests_total" in client.get("/metrics").text


def test_ui_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "SupportIQ" in r.text
