"""Expected failures at the database and provider boundaries."""


class AppError(Exception):
    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


class QueryRejected(Exception):
    """A query did not pass the read-only policy."""


class QueryFailed(Exception):
    """A permitted query could not produce a bounded result."""
