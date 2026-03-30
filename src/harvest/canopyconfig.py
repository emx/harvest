"""CanopyConfig — environment-based configuration for Canopy API access."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

# API endpoints
_SANDBOX_API = "https://api.canopy.prod.umbra-sandbox.space"
_PRODUCTION_API = "https://api.canopy.umbra.space"
_AUTH_ENDPOINT = "https://auth.canopy.umbra.space/oauth/token"

_SANDBOX_AUDIENCE = _SANDBOX_API
_PRODUCTION_AUDIENCE = _PRODUCTION_API

_VALID_MODES = ("sandbox", "production")


class CanopyConfig:
    """Configuration loaded entirely from environment variables.

    Required env vars:
        CANOPY_CLIENT_ID      — OAuth2 client ID
        CANOPY_CLIENT_SECRET  — OAuth2 client secret
        CANOPY_ORG_ID         — Canopy organization ID
        CANOPY_LOCAL_DIR      — local directory for downloaded files

    Optional:
        CANOPY_MODE           — "sandbox" (default) or "production"
    """

    def __init__(self) -> None:
        self.client_id = self._require("CANOPY_CLIENT_ID")
        self.client_secret = self._require("CANOPY_CLIENT_SECRET")
        self.org_id = self._require("CANOPY_ORG_ID")
        self.local_dir = self._require("CANOPY_LOCAL_DIR")

        mode_raw = os.environ.get("CANOPY_MODE", "sandbox").lower()
        if mode_raw not in _VALID_MODES:
            logger.warning(
                "CANOPY_MODE=%r is not valid (%s). Defaulting to 'sandbox'.",
                mode_raw,
                ", ".join(_VALID_MODES),
            )
            mode_raw = "sandbox"
        self.mode = mode_raw

        os.makedirs(self.local_dir, exist_ok=True)

    @staticmethod
    def _require(var: str) -> str:
        value = os.environ.get(var)
        assert value, f"Missing required environment variable: {var}"
        return value

    @property
    def api_base_url(self) -> str:
        return _PRODUCTION_API if self.mode == "production" else _SANDBOX_API

    @property
    def auth_endpoint(self) -> str:
        return _AUTH_ENDPOINT

    @property
    def audience(self) -> str:
        return _PRODUCTION_AUDIENCE if self.mode == "production" else _SANDBOX_AUDIENCE

    @property
    def state_dir(self) -> str:
        """Directory for runtime state files (processed_collects, etc.)."""
        d = os.path.join(self.local_dir, ".harvest")
        os.makedirs(d, exist_ok=True)
        return d

    def log_summary(self) -> None:
        logger.info("Harvest — Canopy Config")
        logger.info("  Mode:      %s", self.mode)
        logger.info("  API:       %s", self.api_base_url)
        logger.info("  Auth:      %s", self.auth_endpoint)
        logger.info("  Audience:  %s", self.audience)
        logger.info("  Org ID:    %s", self.org_id)
        logger.info("  Local dir: %s", self.local_dir)
        logger.info("  State dir: %s", self.state_dir)
