"""Tests for CanopyAuthManager — mocks httpx, no real API calls needed."""

from __future__ import annotations

import os
import time
from unittest.mock import MagicMock, patch

import httpx
import pytest

from harvest.canopyauth import CanopyAuthManager
from harvest.canopyconfig import CanopyConfig


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Remove all CANOPY_* and proxy env vars before each test."""
    for key in list(os.environ):
        if key.startswith("CANOPY_"):
            monkeypatch.delenv(key, raising=False)
    for key in (
        "ALL_PROXY",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "all_proxy",
        "https_proxy",
        "http_proxy",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def config(monkeypatch, tmp_path):
    """Create a valid CanopyConfig for testing."""
    monkeypatch.setenv("CANOPY_CLIENT_ID", "test-id")
    monkeypatch.setenv("CANOPY_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("CANOPY_ORG_ID", "test-org")
    monkeypatch.setenv("CANOPY_LOCAL_DIR", str(tmp_path / "downloads"))
    return CanopyConfig()


def _mock_token_response(token: str = "test-token-abc", expires_in: int = 3600):
    """Build a mock httpx.Response for a successful token request."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.json.return_value = {"access_token": token, "expires_in": expires_in}
    resp.raise_for_status = MagicMock()
    return resp


class TestTokenFetch:
    def test_get_token_fetches_on_first_call(self, config):
        auth = CanopyAuthManager(config)
        mock_resp = _mock_token_response()
        auth._client = MagicMock()
        auth._client.post.return_value = mock_resp

        token = auth.get_token()

        assert token == "test-token-abc"
        auth._client.post.assert_called_once()
        call_kwargs = auth._client.post.call_args
        assert "client_credentials" in str(call_kwargs)

    def test_get_token_uses_cache_on_second_call(self, config):
        auth = CanopyAuthManager(config)
        mock_resp = _mock_token_response()
        auth._client = MagicMock()
        auth._client.post.return_value = mock_resp

        token1 = auth.get_token()
        token2 = auth.get_token()

        assert token1 == token2
        # Only one POST — second call used cache
        assert auth._client.post.call_count == 1

    def test_token_refresh_when_near_expiry(self, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()
        auth._client.post.return_value = _mock_token_response("fresh-token")

        # Seed an expired token
        auth._token = "old-token"
        auth._expires_at = time.time() + 60  # within 5-min buffer

        token = auth.get_token()
        assert token == "fresh-token"
        assert auth._client.post.call_count == 1


class TestGetHeaders:
    def test_returns_bearer_header(self, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()
        auth._client.post.return_value = _mock_token_response("header-token")

        headers = auth.get_headers()
        assert headers == {"Authorization": "Bearer header-token"}


class TestHandle401:
    def test_401_clears_cache_and_refreshes(self, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        # First call: original token
        auth._client.post.return_value = _mock_token_response("original")
        auth.get_token()

        # Simulate 401: clear and refresh
        auth._client.post.return_value = _mock_token_response("refreshed")
        headers = auth.handle_401()

        assert headers == {"Authorization": "Bearer refreshed"}
        assert auth._client.post.call_count == 2


class TestRateLimit:
    @patch("harvest.canopyauth.time.sleep")
    def test_429_sleeps_and_retries(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        rate_limited = MagicMock(spec=httpx.Response)
        rate_limited.status_code = 429

        success_resp = _mock_token_response("after-wait")

        auth._client.post.side_effect = [rate_limited, success_resp]

        token = auth.get_token()
        assert token == "after-wait"
        mock_sleep.assert_called_once_with(60)


class TestRateLimit400Wrapped:
    @patch("harvest.canopyauth.time.sleep")
    def test_400_with_embedded_429_sleeps_and_retries(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        rate_limited = MagicMock(spec=httpx.Response)
        rate_limited.status_code = 400
        rate_limited.json.return_value = {
            "error": "invalid_request",
            "error_description": {
                "code": 429,
                "message": "rate_limit",
                "rate_limit": 50,
                "rate_limit_refresh": "2099-01-01T00:00:00.000Z",
            },
        }

        success_resp = _mock_token_response("after-rate-limit")
        auth._client.post.side_effect = [rate_limited, success_resp]

        token = auth.get_token()
        assert token == "after-rate-limit"
        assert mock_sleep.call_count == 1
        # Should sleep > 0 seconds (until the far-future reset time)
        sleep_arg = mock_sleep.call_args[0][0]
        assert sleep_arg > 0

    @patch("harvest.canopyauth.time.sleep")
    def test_genuine_400_raises_immediately(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        bad_request = MagicMock(spec=httpx.Response)
        bad_request.status_code = 400
        bad_request.json.return_value = {
            "error": "invalid_client",
            "error_description": "Bad client credentials",
        }
        bad_request.raise_for_status.side_effect = httpx.HTTPStatusError(
            "400", request=MagicMock(), response=bad_request
        )

        auth._client.post.return_value = bad_request

        with pytest.raises(httpx.HTTPStatusError):
            auth.get_token()
        mock_sleep.assert_not_called()

    @patch("harvest.canopyauth.time.sleep")
    def test_400_rate_limit_with_message_field(self, mock_sleep, config):
        """Detects rate limit when message=rate_limit even without code=429."""
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        rate_limited = MagicMock(spec=httpx.Response)
        rate_limited.status_code = 400
        rate_limited.json.return_value = {
            "error": "invalid_request",
            "error_description": {
                "message": "rate_limit",
                "rate_limit": 50,
            },
        }

        success_resp = _mock_token_response("recovered")
        auth._client.post.side_effect = [rate_limited, success_resp]

        token = auth.get_token()
        assert token == "recovered"
        assert mock_sleep.call_count == 1
        # Falls back to default sleep (60s) when no rate_limit_refresh
        assert mock_sleep.call_args[0][0] == 60.0


class TestNetworkRetry:
    @patch("harvest.canopyauth.time.sleep")
    def test_retries_on_connect_error(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        auth._client.post.side_effect = [
            httpx.ConnectError("connection refused"),
            _mock_token_response("recovered"),
        ]

        token = auth.get_token()
        assert token == "recovered"
        assert auth._client.post.call_count == 2
        mock_sleep.assert_called_once_with(2.0)  # first backoff

    @patch("harvest.canopyauth.time.sleep")
    def test_raises_after_max_retries(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        auth._client.post.side_effect = httpx.ConnectError("down")

        with pytest.raises(ConnectionError, match="Failed to refresh token"):
            auth.get_token()
        assert auth._client.post.call_count == 3

    @patch("harvest.canopyauth.time.sleep")
    def test_retries_on_timeout(self, mock_sleep, config):
        auth = CanopyAuthManager(config)
        auth._client = MagicMock()

        auth._client.post.side_effect = [
            httpx.TimeoutException("timeout"),
            httpx.TimeoutException("timeout"),
            _mock_token_response("finally"),
        ]

        token = auth.get_token()
        assert token == "finally"
        assert auth._client.post.call_count == 3


class TestSharedClient:
    def test_uses_passed_client(self, config):
        mock_client = MagicMock(spec=httpx.Client)
        auth = CanopyAuthManager(config, client=mock_client)
        assert auth._client is mock_client

    def test_creates_own_client_if_none(self, config):
        auth = CanopyAuthManager(config)
        assert isinstance(auth._client, httpx.Client)


class TestModeUrls:
    def test_sandbox_mode_urls(self, config):
        auth = CanopyAuthManager(config)
        assert auth.api_base == "https://api.canopy.prod.umbra-sandbox.space"
        assert auth.audience == "https://api.canopy.prod.umbra-sandbox.space"

    def test_production_mode_urls(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CANOPY_CLIENT_ID", "test-id")
        monkeypatch.setenv("CANOPY_CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CANOPY_ORG_ID", "test-org")
        monkeypatch.setenv("CANOPY_LOCAL_DIR", str(tmp_path / "dl"))
        monkeypatch.setenv("CANOPY_MODE", "production")
        prod_config = CanopyConfig()
        auth = CanopyAuthManager(prod_config)
        assert auth.api_base == "https://api.canopy.umbra.space"
        assert auth.audience == "https://api.canopy.umbra.space"
