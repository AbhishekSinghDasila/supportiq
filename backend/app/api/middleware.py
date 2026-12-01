"""HTTP middleware: request ids, security headers, body-size cap, IP rate limit, metrics, access log."""
from __future__ import annotations

import logging
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.logging import log, request_id_ctx
from app.core.metrics import HTTP_LATENCY, HTTP_REQUESTS

logger = logging.getLogger("access")
_RID = re.compile(r"^[A-Za-z0-9-]{8,64}$")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def install_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def _edge(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _RID.match(incoming) else uuid.uuid4().hex  # don't trust arbitrary header values
        token = request_id_ctx.set(rid)
        start = time.perf_counter()
        c = request.app.state.container
        try:
            # Body-size cap (cheap DoS protection before parsing JSON).
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > c.settings.max_request_bytes:
                response = JSONResponse({"error": {"code": "payload_too_large", "message": "Body too large"}},
                                        status_code=413)
            else:
                # Coarse per-IP limit for unauthenticated traffic; authenticated users also get a per-user bucket.
                ip = request.client.host if request.client else "unknown"
                allowed, retry_after = c.rate_limiter.hit(f"ip:{ip}", c.settings.rate_limit_per_minute * 5)
                if not allowed:
                    response = JSONResponse({"error": {"code": "rate_limited", "message": "Too many requests"}},
                                            status_code=429, headers={"Retry-After": str(retry_after)})
                else:
                    response = await call_next(request)
        finally:
            request_id_ctx.reset(token)

        route = getattr(request.scope.get("route"), "path", "unmatched")
        elapsed = time.perf_counter() - start
        HTTP_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, route).observe(elapsed)
        response.headers["X-Request-ID"] = rid
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if c.settings.is_prod:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        token = request_id_ctx.set(rid)
        log(logger, logging.INFO, "request", method=request.method, route=route,
            status=response.status_code, ms=round(elapsed * 1000, 1))
        request_id_ctx.reset(token)
        return response
