class AppError(Exception):
    """Safe public error: a short message, never a raw upstream body or a secret."""

    code = "internal_error"
    status_code = 500

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class UpstreamError(AppError):
    code = "upstream_error"
    status_code = 502


class UpstreamTimeout(AppError):
    code = "upstream_timeout"
    status_code = 504


class BudgetExceeded(AppError):
    code = "budget_exhausted"
    status_code = 429


class SourceError(AppError):
    """A public data source failed or returned something unusable."""

    code = "source_error"
    status_code = 502


class NotConfigured(AppError):
    code = "not_configured"
    status_code = 409


class NotFound(AppError):
    code = "not_found"
    status_code = 404


class PermissionDenied(AppError):
    code = "permission_denied"
    status_code = 403


class AccessRequired(AppError):
    """Public demo: no valid access-code session."""

    code = "access_required"
    status_code = 401


class DemoLimit(AppError):
    """Public demo: a per-code, per-IP or spending cap was reached."""

    code = "demo_limit"
    status_code = 429
