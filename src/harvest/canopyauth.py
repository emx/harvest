"""CanopyAuthManager — OAuth2 client_credentials token lifecycle."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from harvest.canopyconfig import CanopyConfig

logger = logging.getLogger(__name__)

# Retry / caching constants
_TOKEN_BUFFER_SECONDS = 300  # refresh 5 minutes before expiry
_MAX_RETRIES = 3
_BASE_BACKOFF_SECONDS = 2.0
_RATE_LIMIT_SLEEP_SECONDS = 60
_RATE_LIMIT_MIN_SLEEP = 5.0


def _parse_rate_limit_from_400(resp: httpx.Response) -> float | None:
    """Check if an HTTP 400 response is actually a rate limit with embedded 429.

    Umbra's auth returns rate limits as HTTP 400 with body:
    {"error": "invalid_request", "error_description": {"code": 429, "message": "rate_limit",
     "rate_limit_refresh": "2026-04-01T18:12:23.284Z"}}

    Returns seconds to sleep, or None if this is not a rate limit.
    """
    try:
        data = resp.json()
        desc = data.get("error_description", {})
        if not isinstance(desc, dict):
            return None
        if desc.get("code") != 429 and desc.get("message") != "rate_limit":
            return None

        refresh_ts = desc.get("rate_limit_refresh")
        if refresh_ts:
            reset_time = datetime.fromisoformat(refresh_ts.replace("Z", "+00:00"))
            delta = (reset_time - datetime.now(UTC)).total_seconds()
            return max(delta, _RATE_LIMIT_MIN_SLEEP)

        return float(_RATE_LIMIT_SLEEP_SECONDS)
    except Exception:
        return None


class CanopyAuthManager:
    """Manages OAuth2 client_credentials tokens for the Canopy API.

    Features:
        - Token caching with 5-minute expiry buffer
        - Auto-refresh on 401
        - Rate-limit handling (429 → sleep 60s)
        - Network error retry with exponential backoff (2s, 4s, 8s)
    """

    def __init__(self, config: CanopyConfig, client: httpx.Client | None = None) -> None:
        self.config = config
        self.api_base = config.api_base_url
        self.audience = config.audience
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._client = client or httpx.Client(timeout=30.0)

    def _refresh_token(self) -> None:
        """Fetch a new token from the auth endpoint with retry logic."""
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "audience": self.audience,
        }

        last_error: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            try:
                resp = self._client.post(self.config.auth_endpoint, data=payload)

                if resp.status_code == 429:
                    logger.warning(
                        "Rate limited (429). Sleeping %ds (token quota is 50/24h).",
                        _RATE_LIMIT_SLEEP_SECONDS,
                    )
                    time.sleep(_RATE_LIMIT_SLEEP_SECONDS)
                    continue

                if resp.status_code == 400:
                    sleep_secs = _parse_rate_limit_from_400(resp)
                    if sleep_secs is not None:
                        logger.warning(
                            "Rate limited (400-wrapped). Sleeping %.0fs...",
                            sleep_secs,
                        )
                        time.sleep(sleep_secs)
                        continue

                resp.raise_for_status()
                data = resp.json()
                self._token = data["access_token"]
                expires_in = data.get("expires_in", 3600)
                self._expires_at = time.time() + expires_in
                logger.info(
                    "Token acquired. Valid for %ds (expires at %s).",
                    expires_in,
                    time.strftime("%H:%M:%S", time.localtime(self._expires_at)),
                )
                return

            except httpx.HTTPStatusError:
                raise  # Non-retryable HTTP errors (except 429 handled above)
            except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError) as e:
                last_error = e
                backoff = _BASE_BACKOFF_SECONDS * (2**attempt)
                logger.warning(
                    "Network error (attempt %d/%d): %s. Retrying in %ss...",
                    attempt + 1,
                    _MAX_RETRIES,
                    e,
                    backoff,
                )
                time.sleep(backoff)

        raise ConnectionError(
            f"Failed to refresh token after {_MAX_RETRIES} attempts: {last_error}"
        )

    def get_token(self) -> str:
        """Return a valid token, refreshing if needed."""
        if self._token and time.time() < (self._expires_at - _TOKEN_BUFFER_SECONDS):
            return self._token
        self._refresh_token()
        assert self._token is not None
        return self._token

    def get_headers(self) -> dict[str, str]:
        """Return Authorization headers with a valid bearer token."""
        return {"Authorization": f"Bearer {self.get_token()}"}

    def handle_401(self) -> dict[str, str]:
        """Clear cached token, refresh, and return new headers.

        Call this when an API request returns 401.
        """
        logger.warning("Received 401. Refreshing token...")
        self._token = None
        self._expires_at = 0.0
        return self.get_headers()
