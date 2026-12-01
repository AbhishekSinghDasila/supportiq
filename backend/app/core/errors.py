"""Domain-level error hierarchy. The API layer maps these to HTTP responses."""


class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str = "An internal error occurred"):
        super().__init__(message)
        self.message = message


class ValidationFailed(AppError):
    status_code, code = 422, "validation_failed"


class Unauthorized(AppError):
    status_code, code = 401, "unauthorized"


class Forbidden(AppError):
    status_code, code = 403, "forbidden"


class NotFound(AppError):
    status_code, code = 404, "not_found"


class Conflict(AppError):
    status_code, code = 409, "conflict"


class RateLimited(AppError):
    status_code, code = 429, "rate_limited"

    def __init__(self, retry_after: int):
        super().__init__("Too many requests")
        self.retry_after = retry_after


class DependencyUnavailable(AppError):
    """An external dependency (e.g. the LLM) is unavailable; callers should degrade gracefully."""

    status_code, code = 503, "dependency_unavailable"
