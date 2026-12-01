"""Prometheus metrics (scraped from /metrics)."""
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "supportiq_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY
)
HTTP_LATENCY = Histogram(
    "supportiq_http_request_seconds", "HTTP request latency", ["method", "route"], registry=REGISTRY
)
JOBS_PROCESSED = Counter("supportiq_jobs_total", "Jobs processed", ["type", "outcome"], registry=REGISTRY)
JOB_LATENCY = Histogram("supportiq_job_seconds", "Job processing latency", ["type"], registry=REGISTRY)
LLM_CALLS = Counter("supportiq_llm_calls_total", "LLM calls", ["operation", "outcome"], registry=REGISTRY)
LLM_TOKENS = Counter("supportiq_llm_tokens_total", "LLM tokens", ["tenant", "direction"], registry=REGISTRY)
BREAKER_STATE = Gauge("supportiq_circuit_breaker_open", "1 if the LLM circuit breaker is open", registry=REGISTRY)
TICKETS_FLAGGED = Counter(
    "supportiq_tickets_flagged_total", "Tickets flagged by guardrails", ["reason"], registry=REGISTRY
)
