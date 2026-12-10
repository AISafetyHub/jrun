"""Fake urllib opener for REST client tests (no network)."""

import io
import json
import socket
import urllib.error


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeReadTimeoutResponse(FakeResponse):
    """The reported failure: the socket gives up while reading the body."""

    def __init__(self, message="The read operation timed out"):
        super().__init__(None)
        self.message = message

    def read(self):
        raise TimeoutError(self.message)


class FakeReadErrorResponse(FakeResponse):
    """The connection dies mid-response (e.g. a proxy reset)."""

    def __init__(self, error=None):
        super().__init__(None)
        self.error = error or ConnectionResetError(104, "Connection reset by peer")

    def read(self):
        raise self.error


class FakeRawResponse(FakeResponse):
    """Returns pre-encoded bytes, for non-UTF-8 / malformed bodies."""

    def __init__(self, raw: bytes):
        super().__init__(None)
        self.raw = raw

    def read(self):
        return self.raw


class FakeOpener:
    """Returns queued payloads (or raises queued exceptions) per open() call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.timeouts = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, FakeResponse):
            return response
        return FakeResponse(response)


def make_http_error(code, payload):
    return urllib.error.HTTPError(
        url="https://x", code=code, msg="err", hdrs=None,
        fp=io.BytesIO(json.dumps(payload).encode()),
    )


class UnreadableHttpError(urllib.error.HTTPError):
    """An HTTPError whose body cannot be read (times out / resets)."""

    def __init__(self, code=500):
        super().__init__(url="https://x", code=code, msg="err", hdrs=None,
                         fp=io.BytesIO(b""))

    def read(self):
        raise OSError("read timed out")


def make_url_error(reason):
    return urllib.error.URLError(reason)


def make_connect_timeout():
    """What urllib wraps a connect-phase timeout in."""
    return urllib.error.URLError(socket.timeout("timed out"))
