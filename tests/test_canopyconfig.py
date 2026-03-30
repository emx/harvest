"""Tests for CanopyConfig — sets its own env vars, no pre-set env required."""

from __future__ import annotations

import logging
import os

import pytest

from harvest.canopyconfig import CanopyConfig


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Remove all CANOPY_* env vars before each test."""
    for key in list(os.environ):
        if key.startswith("CANOPY_"):
            monkeypatch.delenv(key, raising=False)


def _set_valid_env(monkeypatch, tmp_path, **overrides):
    """Set the minimum valid env vars for CanopyConfig."""
    defaults = {
        "CANOPY_CLIENT_ID": "test-client-id",
        "CANOPY_CLIENT_SECRET": "test-secret",
        "CANOPY_ORG_ID": "test-org-id",
        "CANOPY_LOCAL_DIR": str(tmp_path / "downloads"),
    }
    defaults.update(overrides)
    for k, v in defaults.items():
        monkeypatch.setenv(k, v)
    return defaults


class TestCanopyConfigLoads:
    def test_loads_with_defaults(self, monkeypatch, tmp_path):
        _set_valid_env(monkeypatch, tmp_path)
        config = CanopyConfig()
        assert config.client_id == "test-client-id"
        assert config.client_secret == "test-secret"
        assert config.mode == "sandbox"

    def test_sandbox_urls(self, monkeypatch, tmp_path):
        _set_valid_env(monkeypatch, tmp_path)
        config = CanopyConfig()
        assert config.api_base_url == "https://api.canopy.prod.umbra-sandbox.space"
        assert config.auth_endpoint == "https://auth.canopy.umbra.space/oauth/token"
        assert config.audience == "https://api.canopy.prod.umbra-sandbox.space"

    def test_production_urls(self, monkeypatch, tmp_path):
        _set_valid_env(monkeypatch, tmp_path, CANOPY_MODE="production")
        config = CanopyConfig()
        assert config.mode == "production"
        assert config.api_base_url == "https://api.canopy.umbra.space"
        assert config.audience == "https://api.canopy.umbra.space"


class TestDirectoryCreation:
    def test_creates_local_dir(self, monkeypatch, tmp_path):
        dl_dir = tmp_path / "new_subdir" / "downloads"
        _set_valid_env(monkeypatch, tmp_path, CANOPY_LOCAL_DIR=str(dl_dir))
        CanopyConfig()
        assert dl_dir.is_dir()


class TestMissingEnvVar:
    @pytest.mark.parametrize(
        "missing_var",
        [
            "CANOPY_CLIENT_ID",
            "CANOPY_CLIENT_SECRET",
            "CANOPY_ORG_ID",
            "CANOPY_LOCAL_DIR",
        ],
    )
    def test_missing_required_var(self, monkeypatch, tmp_path, missing_var):
        _set_valid_env(monkeypatch, tmp_path)
        monkeypatch.delenv(missing_var)
        with pytest.raises(AssertionError, match=missing_var):
            CanopyConfig()


class TestInvalidMode:
    def test_invalid_mode_defaults_to_sandbox(self, monkeypatch, tmp_path, caplog):
        _set_valid_env(monkeypatch, tmp_path, CANOPY_MODE="bogus")
        with caplog.at_level(logging.WARNING):
            config = CanopyConfig()
        assert config.mode == "sandbox"
        assert "bogus" in caplog.text

    def test_case_insensitive_mode(self, monkeypatch, tmp_path):
        _set_valid_env(monkeypatch, tmp_path, CANOPY_MODE="PRODUCTION")
        config = CanopyConfig()
        assert config.mode == "production"


class TestLogSummary:
    def test_logs_summary(self, monkeypatch, tmp_path, caplog):
        _set_valid_env(monkeypatch, tmp_path)
        config = CanopyConfig()
        with caplog.at_level(logging.INFO):
            config.log_summary()
        assert "sandbox" in caplog.text
        assert "Canopy Config" in caplog.text
        assert str(tmp_path / "downloads") in caplog.text


class TestStateDir:
    def test_state_dir_created(self, monkeypatch, tmp_path):
        _set_valid_env(monkeypatch, tmp_path)
        config = CanopyConfig()
        state = config.state_dir
        assert state.endswith(".harvest")
        assert os.path.isdir(state)
