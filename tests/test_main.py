"""Tests for the main loop — STAC discovery + download + tracking."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import httpx
import pytest

from harvest.canopyauth import CanopyAuthManager
from harvest.canopyconfig import CanopyConfig
from harvest.main import run_assets_only, run_cycle
from harvest.tracker import get_last_poll_ts, load_processed, mark_processed, set_last_poll_ts


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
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
    monkeypatch.setenv("CANOPY_CLIENT_ID", "test-id")
    monkeypatch.setenv("CANOPY_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("CANOPY_ORG_ID", "test-org")
    monkeypatch.setenv("CANOPY_LOCAL_DIR", str(tmp_path / "downloads"))
    return CanopyConfig()


@pytest.fixture
def auth(config):
    a = CanopyAuthManager(config)
    a._token = "mock-token"
    a._expires_at = 9999999999.0
    return a


@pytest.fixture
def client():
    return MagicMock(spec=httpx.Client)


@pytest.fixture
def aria2():
    """Mock Aria2RpcManager for run_cycle tests."""
    from harvest.downloader import Aria2RpcManager

    return MagicMock(spec=Aria2RpcManager)


@pytest.fixture
def processed_path(tmp_path):
    return tmp_path / "processed.json"


class TestRunCycleProcessesCollects:
    @patch("harvest.main.download_collect", return_value=["/fake/file.tif"])
    @patch("harvest.main.discover_new_collects", return_value=["c-001", "c-002"])
    def test_processes_new_collects(
        self, mock_discover, mock_dl, config, auth, client, aria2, processed_path
    ):
        processed: dict[str, str] = {}
        processed = run_cycle(config, auth, client, processed, processed_path, aria2)

        assert "c-001" in processed
        assert "c-002" in processed
        assert mock_dl.call_count == 2

    @patch("harvest.main.download_collect", return_value=["/fake/file.tif"])
    @patch("harvest.main.discover_new_collects", return_value=["c-001", "c-002"])
    def test_skips_already_processed(
        self, mock_discover, mock_dl, config, auth, client, aria2, processed_path
    ):
        processed = {"c-001": "2026-01-01T00:00:00Z"}
        processed = run_cycle(config, auth, client, processed, processed_path, aria2)

        assert mock_dl.call_count == 1  # only c-002

    @patch("harvest.main.download_collect", return_value=[])
    @patch("harvest.main.discover_new_collects", return_value=["c-fail"])
    def test_failed_download_not_marked(
        self, mock_discover, mock_dl, config, auth, client, aria2, processed_path
    ):
        processed: dict[str, str] = {}
        processed = run_cycle(config, auth, client, processed, processed_path, aria2)
        assert "c-fail" not in processed


class TestRunCycleIdempotent:
    @patch("harvest.main.download_collect", return_value=["/fake/file.tif"])
    @patch("harvest.main.discover_new_collects", return_value=["c-001"])
    def test_second_run_skips_all(
        self, mock_discover, mock_dl, config, auth, client, aria2, processed_path
    ):
        processed: dict[str, str] = {}
        processed = run_cycle(config, auth, client, processed, processed_path, aria2)
        assert "c-001" in processed

        processed = run_cycle(config, auth, client, processed, processed_path, aria2)
        assert mock_dl.call_count == 1


class TestRunCycleNoResults:
    @patch("harvest.main.discover_new_collects", return_value=[])
    def test_no_results_no_downloads(
        self, mock_discover, config, auth, client, aria2, processed_path
    ):
        processed: dict[str, str] = {}
        processed = run_cycle(config, auth, client, processed, processed_path, aria2)
        assert len(processed) == 0


class TestLastPollTimestamp:
    def test_get_returns_none_when_missing(self, tmp_path):
        assert get_last_poll_ts(str(tmp_path)) is None

    def test_set_and_get(self, tmp_path):
        ts = set_last_poll_ts(str(tmp_path), "2026-03-27T00:00:00Z")
        assert ts == "2026-03-27T00:00:00Z"
        assert get_last_poll_ts(str(tmp_path)) == "2026-03-27T00:00:00Z"

    def test_set_defaults_to_now(self, tmp_path):
        ts = set_last_poll_ts(str(tmp_path))
        assert ts is not None
        assert "T" in ts

    @patch("harvest.main.download_collect", return_value=[])
    @patch("harvest.main.discover_new_collects", return_value=[])
    def test_run_cycle_updates_timestamp(
        self, mock_discover, mock_dl, config, auth, client, aria2, processed_path
    ):
        assert get_last_poll_ts(config.state_dir) is None
        processed: dict[str, str] = {}
        run_cycle(config, auth, client, processed, processed_path, aria2)
        assert get_last_poll_ts(config.state_dir) is not None


class TestTrackerCorruption:
    def test_corrupted_json_recreated(self, tmp_path):
        path = tmp_path / "processed.json"
        path.write_text("not valid json!!!")
        result = load_processed(path)
        assert result == {}
        assert json.loads(path.read_text()) == {}


class TestTrackerMarkProcessed:
    def test_mark_and_reload(self, tmp_path):
        path = tmp_path / "processed.json"
        processed: dict[str, str] = {}
        processed = mark_processed("collect-abc", processed, path)
        assert "collect-abc" in processed
        assert "collect-abc" in load_processed(path)


class TestRunAssetsOnly:
    @patch("harvest.main.fetch_stac_item")
    @patch("harvest.main.discover_new_collects", return_value=["c-001", "c-002"])
    @patch("harvest.main.CanopyAuthManager")
    @patch("harvest.main.CanopyConfig")
    def test_lists_assets_and_no_downloads(
        self,
        mock_config_cls,
        mock_auth_cls,
        mock_discover,
        mock_fetch,
        capsys,
        tmp_path,
        monkeypatch,
    ):
        monkeypatch.setenv("CANOPY_CLIENT_ID", "test-id")
        monkeypatch.setenv("CANOPY_CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CANOPY_ORG_ID", "test-org")

        cfg = MagicMock()
        cfg.local_dir = str(tmp_path / "downloads")
        cfg.state_dir = str(tmp_path / "state")
        (tmp_path / "downloads").mkdir()
        (tmp_path / "state").mkdir()
        mock_config_cls.return_value = cfg

        mock_fetch.return_value = {
            "assets": {
                "image.tif": {
                    "alternate": {
                        "s3_signed": {"href": "https://s3.example.com/image.tif?token=abc"}
                    },
                },
                "metadata.json": {
                    "href": "https://s3.example.com/metadata.json",
                },
            }
        }

        run_assets_only()

        out = capsys.readouterr().out
        assert "image.tif" in out
        assert "metadata.json" in out
        assert "=== STAC Assets for collect c-001 ===" in out
        assert "=== STAC Assets for collect c-002 ===" in out
        assert mock_fetch.call_count == 2

    @patch("harvest.main.download_collect")
    @patch("harvest.main.fetch_stac_item")
    @patch("harvest.main.discover_new_collects", return_value=["c-001"])
    @patch("harvest.main.CanopyAuthManager")
    @patch("harvest.main.CanopyConfig")
    def test_no_download_called(
        self,
        mock_config_cls,
        mock_auth_cls,
        mock_discover,
        mock_fetch,
        mock_dl,
        tmp_path,
        monkeypatch,
    ):
        monkeypatch.setenv("CANOPY_CLIENT_ID", "test-id")
        monkeypatch.setenv("CANOPY_CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CANOPY_ORG_ID", "test-org")

        cfg = MagicMock()
        cfg.local_dir = str(tmp_path / "downloads")
        cfg.state_dir = str(tmp_path / "state")
        (tmp_path / "downloads").mkdir()
        (tmp_path / "state").mkdir()
        mock_config_cls.return_value = cfg

        mock_fetch.return_value = {"assets": {}}

        run_assets_only()

        mock_dl.assert_not_called()
