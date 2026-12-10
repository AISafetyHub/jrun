class JrunError(Exception):
    """Base exception for jrun."""
    pass


class PlatformError(JrunError):
    """A platform operation failed (the PlatformClient boundary exception)."""

    def __init__(self, command: str, returncode: int = 1, stderr: str = "",
                 stdout: str = "", request_id: str | None = None):
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout
        self.request_id = request_id
        detail = stderr.strip() or stdout.strip()
        msg = f"platform {command} failed"
        if returncode:
            msg += f" (rc={returncode})"
        if detail:
            msg += f": {detail}"
        if request_id:
            msg += f" [request-id: {request_id}]"
        super().__init__(msg)

    @classmethod
    def from_api_error(cls, command: str, error: "ApiError") -> "PlatformError":
        """Wrap a REST ``ApiError`` in the exception the services catch.

        The request id travels in its own field so the message carries it
        exactly once (``error.message`` is the id-free "what went wrong" half).
        """
        if error.message:
            detail = error.message
        else:  # no body message: keep the "which call" framing, but id-free
            where = f"{error.method} {error.url}" if error.method else error.url
            detail = f"{where} failed"
        return cls(command, error.status_code or 1,
                   stderr=detail, request_id=error.request_id)


class ConfigError(JrunError):
    """Config loading or validation error."""
    pass


class ApiError(JrunError):
    """Platform REST API call failed.

    ``method`` and ``request_id`` are optional extras that make a failure
    traceable: the id is the ``X-Request-Id`` sent with the call, so it can be
    looked up in the platform gateway logs.
    """

    def __init__(self, url: str, status_code: int | None = None, message: str = "",
                 *, method: str | None = None, request_id: str | None = None):
        self.url = url
        self.status_code = status_code
        self.message = message
        self.method = method
        self.request_id = request_id
        where = f"{method} {url}" if method else url
        msg = f"{where} failed"
        if status_code is not None:
            msg += f" (HTTP {status_code})"
        if message:
            msg += f": {message}"
        if request_id:
            msg += f" [request-id: {request_id}]"
        super().__init__(msg)
