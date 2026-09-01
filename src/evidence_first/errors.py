class AppError(Exception):
    """Safe public error; never contains raw upstream responses or secrets."""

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


class ValidationFailed(AppError):
    code = "validation_failed"
    status_code = 422


class ToolFailed(AppError):
    code = "tool_failed"
    status_code = 422
