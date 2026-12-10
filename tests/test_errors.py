"""Exception formatting (jrun.errors): ApiError / PlatformError messages."""

from jrun.errors import ApiError, PlatformError


class TestApiError:
    def test_legacy_formats_unchanged(self):
        assert str(ApiError("/api/v1/x")) == "/api/v1/x failed"
        assert str(ApiError("/api/v1/x", 400)) == "/api/v1/x failed (HTTP 400)"
        assert str(ApiError("/api/v1/x", message="boom")) == "/api/v1/x failed: boom"
        assert (str(ApiError("/api/v1/x", 400, "boom"))
                == "/api/v1/x failed (HTTP 400): boom")

    def test_method_prefixes_the_url(self):
        error = ApiError("/api/v1/job", 500, "boom", method="POST")
        assert str(error) == "POST /api/v1/job failed (HTTP 500): boom"
        assert error.message == "boom"

    def test_request_id_is_appended_once(self):
        error = ApiError("/api/v1/job", 500, "boom", method="POST",
                         request_id="abc123")
        assert str(error) == (
            "POST /api/v1/job failed (HTTP 500): boom [request-id: abc123]")
        assert str(error).count("request-id") == 1

    def test_request_id_without_message(self):
        assert (str(ApiError("/api/v1/x", request_id="rid"))
                == "/api/v1/x failed [request-id: rid]")


class TestPlatformError:
    def test_legacy_format_unchanged(self):
        error = PlatformError("job run", 400, "quota exceeded")
        assert str(error) == "platform job run failed (rc=400): quota exceeded"

    def test_request_id_is_appended(self):
        error = PlatformError("job run", 400, "quota exceeded", request_id="rid-9")
        assert str(error) == (
            "platform job run failed (rc=400): quota exceeded [request-id: rid-9]")
        assert error.request_id == "rid-9"

    def test_from_api_error_keeps_the_request_id(self):
        source = ApiError("/api/v1/job", 500, "boom", method="POST",
                          request_id="rid-9")
        error = PlatformError.from_api_error("job run", source)
        assert error.request_id == "rid-9"
        assert error.returncode == 500
        assert "boom" in str(error)
        assert str(error).count("request-id") == 1

    def test_from_api_error_without_message_does_not_duplicate_the_framing(self):
        source = ApiError("/api/v1/job", 500, method="POST", request_id="rid-9")
        error = PlatformError.from_api_error("job run", source)
        assert str(error) == (
            "platform job run failed (rc=500): POST /api/v1/job failed"
            " [request-id: rid-9]")
        assert str(error).count("request-id") == 1
