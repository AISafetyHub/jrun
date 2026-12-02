class JrunError(Exception):
    """Base exception for jrun."""
    pass


class PlatformError(JrunError):
    """A platform operation failed (the PlatformClient boundary exception)."""

    def __init__(self, command: str, returncode: int = 1, stderr: str = "", stdout: str = ""):
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout
        detail = stderr.strip() or stdout.strip()
        msg = f"platform {command} failed"
        if returncode:
            msg += f" (rc={returncode})"
        if detail:
            msg += f": {detail}"
        super().__init__(msg)

    @classmethod
    def from_api_error(cls, command: str, error: "ApiError") -> "PlatformError":
        """Wrap a REST ``ApiError`` in the exception the services catch."""
        return cls(command, error.status_code or 1,
                   stderr=error.message or str(error))


class ConfigError(JrunError):
    """Config loading or validation error."""
    pass


class ApiError(JrunError):
    """Platform REST API call failed."""

    def __init__(self, url: str, status_code: int | None = None, message: str = ""):
        self.url = url
        self.status_code = status_code
        self.message = message
        msg = f"{url} failed"
        if status_code is not None:
            msg += f" (HTTP {status_code})"
        if message:
            msg += f": {message}"
        super().__init__(msg)
