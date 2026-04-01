"""Tests for STAC asset fetcher and aria2 downloader."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from harvest.canopyauth import CanopyAuthManager
from harvest.canopyconfig import CanopyConfig
from harvest.downloader import download_collect, fetch_stac_item


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("CANOPY_"):
            monkeypatch.delenv(key, raising=False)
    # Clear proxy env vars to avoid SOCKS proxy issues in tests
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
    """Mock Aria2RpcManager that succeeds by default."""
    from harvest.downloader import Aria2RpcManager

    mock = MagicMock(spec=Aria2RpcManager)
    mock.download.return_value = True
    return mock


def _stac_item_with_assets(*asset_keys):
    """Build a mock STAC item with given asset keys."""
    assets = {}
    for key in asset_keys:
        assets[key] = {
            "alternate": {"s3_signed": {"href": f"https://s3.example.com/{key}?token=abc"}},
            "file:size": 1024,
        }
    return {"assets": assets}


def _mock_json_response(status_code=200, json_data=None):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "error", request=MagicMock(), response=resp
        )
    return resp


class TestFetchStacItem:
    def test_fetches_stac_item(self, config, auth, client):
        stac_data = _stac_item_with_assets("image.tif")
        client.get.return_value = _mock_json_response(200, stac_data)

        result = fetch_stac_item("collect-1", config, auth, client)

        assert result == stac_data
        call_args = client.get.call_args
        url = call_args[0][0]
        assert "/v2/stac/collections/umbra-sar/items/collect-1" in url

    def test_401_triggers_refresh(self, config, auth, client):
        resp_401 = MagicMock(spec=httpx.Response)
        resp_401.status_code = 401

        resp_ok = _mock_json_response(200, {"assets": {}})

        client.get.side_effect = [resp_401, resp_ok]
        auth.handle_401 = MagicMock(return_value={"Authorization": "Bearer fresh"})

        result = fetch_stac_item("collect-1", config, auth, client)

        assert result == {"assets": {}}
        auth.handle_401.assert_called_once()

    def test_returns_none_on_error(self, config, auth, client):
        client.get.return_value = _mock_json_response(500)

        result = fetch_stac_item("collect-1", config, auth, client)
        assert result is None

    @patch("harvest.downloader.time.sleep")
    def test_404_retries_for_propagation(self, mock_sleep, config, auth, client):
        resp_404 = MagicMock(spec=httpx.Response)
        resp_404.status_code = 404

        resp_ok = _mock_json_response(200, {"assets": {}})

        client.get.side_effect = [resp_404, resp_ok]

        result = fetch_stac_item("collect-1", config, auth, client)

        assert result == {"assets": {}}
        mock_sleep.assert_called_once_with(10.0)
        assert client.get.call_count == 2

    @patch("harvest.downloader.time.sleep")
    def test_404_gives_up_after_max_retries(self, mock_sleep, config, auth, client):
        resp_404 = MagicMock(spec=httpx.Response)
        resp_404.status_code = 404

        client.get.return_value = resp_404

        result = fetch_stac_item("item-1", config, auth, client)

        assert result is None
        assert client.get.call_count == 3
        assert mock_sleep.call_count == 2  # sleeps between attempts, not after last


class TestDownloadCollect:
    def test_downloads_assets_to_correct_path(self, config, auth, client, aria2, tmp_path):
        stac_data = _stac_item_with_assets("image.tif", "metadata.json")
        stac_resp = _mock_json_response(200, stac_data)
        client.get.return_value = stac_resp

        # aria2.download creates the file on disk to simulate success
        def fake_download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * 1024)
            return True

        aria2.download.side_effect = fake_download

        paths = download_collect("collect-abc", config, auth, client, aria2=aria2)

        assert len(paths) == 2
        for p in paths:
            assert Path(p).exists()
            assert "collects/collect-abc" in p

    def test_no_assets_returns_empty(self, config, auth, client, aria2):
        client.get.return_value = _mock_json_response(200, {"assets": {}})

        paths = download_collect("collect-empty", config, auth, client, aria2=aria2)
        assert paths == []

    def test_stac_fetch_failure_returns_empty(self, config, auth, client, aria2):
        client.get.return_value = _mock_json_response(500)

        paths = download_collect("collect-fail", config, auth, client, aria2=aria2)
        assert paths == []

    def test_missing_signed_url_skips_asset(self, config, auth, client, aria2):
        stac_data = {
            "assets": {
                "no_url": {"title": "Missing signed URL"},
            }
        }
        client.get.return_value = _mock_json_response(200, stac_data)

        paths = download_collect("collect-no-url", config, auth, client, aria2=aria2)
        assert paths == []


class TestPresignedUrlExpiry:
    def test_refetches_stac_on_aria2_failure(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)

        # First get → STAC item, second get → STAC re-fetch
        client.get.side_effect = [stac_resp, stac_resp]

        # First download fails (expired URL), second succeeds with fresh URL
        call_count = {"n": 0}

        def download_side_effect(url, dest):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"y" * 1024)
            return True

        aria2.download.side_effect = download_side_effect

        paths = download_collect("collect-expire", config, auth, client, aria2=aria2)

        # Should have re-fetched STAC and downloaded successfully
        assert len(paths) == 1
        assert aria2.download.call_count == 2
        assert client.get.call_count == 2  # initial STAC + re-fetch

    def test_gives_up_when_stac_refetch_fails(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)
        stac_fail = _mock_json_response(500)

        # First get → STAC item, second get → STAC re-fetch fails
        client.get.side_effect = [stac_resp, stac_fail]
        aria2.download.return_value = False

        paths = download_collect("collect-expire2", config, auth, client, aria2=aria2)

        assert paths == []

    def test_gives_up_when_retry_also_fails(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)

        client.get.side_effect = [stac_resp, stac_resp]
        # Both downloads fail
        aria2.download.return_value = False

        paths = download_collect("collect-expire3", config, auth, client, aria2=aria2)

        assert paths == []
        assert aria2.download.call_count == 2


class TestAria2DownloadFailure:
    def test_aria2_failure_returns_empty(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)
        client.get.return_value = stac_resp

        # Both initial and retry fail
        aria2.download.return_value = False

        paths = download_collect("collect-fail", config, auth, client, aria2=aria2)

        assert paths == []


class TestSkipAlreadyDownloaded:
    def test_skips_existing_file(self, config, auth, client, aria2, tmp_path):
        stac_data = _stac_item_with_assets("image.tif")
        client.get.return_value = _mock_json_response(200, stac_data)

        # Pre-create the file
        collect_dir = Path(config.local_dir) / "collects" / "collect-exist"
        collect_dir.mkdir(parents=True)
        (collect_dir / "image.tif").write_bytes(b"already here")

        paths = download_collect("collect-exist", config, auth, client, aria2=aria2)

        assert len(paths) == 1
        # No aria2 download calls — file was skipped
        aria2.download.assert_not_called()


class TestIncludeFilter:
    def test_include_downloads_matching_only(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif", "metadata.json", "data.nitf")
        stac_resp = _mock_json_response(200, stac_data)
        client.get.return_value = stac_resp

        def fake_download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * 1024)
            return True

        aria2.download.side_effect = fake_download

        paths = download_collect(
            "collect-inc", config, auth, client, include_exts=["tif"], aria2=aria2
        )

        # Only image.tif should be downloaded
        assert len(paths) == 1
        assert "image.tif" in paths[0]


class TestExcludeFilter:
    def test_exclude_skips_matching(self, config, auth, client, aria2):
        stac_data = _stac_item_with_assets("image.tif", "data.nitf", "raw.cphd")
        stac_resp = _mock_json_response(200, stac_data)
        client.get.return_value = stac_resp

        def fake_download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * 1024)
            return True

        aria2.download.side_effect = fake_download

        paths = download_collect(
            "collect-exc", config, auth, client, exclude_exts=["nitf", "cphd"], aria2=aria2
        )

        # Only image.tif should be downloaded
        assert len(paths) == 1
        assert "image.tif" in paths[0]


class TestNoExtension:
    def test_file_without_extension_not_filtered_by_include(self, config, auth, client, aria2):
        stac_data = {
            "assets": {
                "noext": {
                    "alternate": {"s3_signed": {"href": "https://s3.example.com/noext?t=1"}},
                }
            }
        }
        client.get.return_value = _mock_json_response(200, stac_data)

        download_collect("collect-noext", config, auth, client, include_exts=["tif"], aria2=aria2)
        aria2.download.assert_not_called()


class TestGetAria2cPath:
    def test_returns_env_path_when_file_exists(self, monkeypatch, tmp_path):
        from harvest.downloader import get_aria2c_path

        fake_bin = tmp_path / "aria2c"
        fake_bin.write_text("#!/bin/sh")
        monkeypatch.setenv("HARVEST_ARIA2C_PATH", str(fake_bin))

        assert get_aria2c_path() == str(fake_bin)

    def test_returns_none_when_env_path_missing(self, monkeypatch):
        from harvest.downloader import get_aria2c_path

        monkeypatch.setenv("HARVEST_ARIA2C_PATH", "/nonexistent/aria2c")

        assert get_aria2c_path() is None

    @patch("harvest.downloader.shutil.which", return_value="/usr/bin/aria2c")
    def test_falls_back_to_which_when_no_env(self, mock_which, monkeypatch):
        from harvest.downloader import get_aria2c_path

        monkeypatch.delenv("HARVEST_ARIA2C_PATH", raising=False)

        assert get_aria2c_path() == "/usr/bin/aria2c"
        mock_which.assert_called_once_with("aria2c")


class TestCheckAria2Available:
    @patch("harvest.downloader.get_aria2c_path", return_value="/usr/bin/aria2c")
    def test_available(self, mock_get_path):
        import harvest.downloader as dl

        dl._aria2_available = None  # reset cache
        assert dl.check_aria2_available() is True

    @patch("harvest.downloader.get_aria2c_path", return_value=None)
    def test_not_available(self, mock_get_path):
        import harvest.downloader as dl

        dl._aria2_available = None  # reset cache
        assert dl.check_aria2_available() is False

    @patch("harvest.downloader.get_aria2c_path", return_value="/usr/bin/aria2c")
    def test_caches_result(self, mock_get_path):
        import harvest.downloader as dl

        dl._aria2_available = None
        dl.check_aria2_available()
        dl.check_aria2_available()
        mock_get_path.assert_called_once()  # only checked once


def _make_alive_manager():
    """Create an Aria2RpcManager with a mock process that looks alive."""
    from harvest.downloader import Aria2RpcManager

    mgr = Aria2RpcManager()
    mgr._client = MagicMock()
    mgr._process = MagicMock()
    mgr._process.poll.return_value = None  # process running
    return mgr


def _version_resp():
    """Mock RPC response for aria2.getVersion."""
    resp = MagicMock()
    resp.json.return_value = {
        "jsonrpc": "2.0", "id": "harvest", "result": {"version": "1.37.0"},
    }
    resp.raise_for_status = MagicMock()
    return resp


class TestAria2RpcManager:
    def test_importable(self):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager(parallel=4, verbose=False)
        assert mgr._parallel == 4

    def test_download_returns_false_on_rpc_error(self, tmp_path):
        mgr = _make_alive_manager()
        # is_alive(getVersion) succeeds, addUri fails
        mgr._client.post.side_effect = [_version_resp(), httpx.ConnectError("refused")]

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)
        assert result is False

    def test_download_success_with_complete_status(self, tmp_path, capsys):
        mgr = _make_alive_manager()

        add_resp = MagicMock()
        add_resp.json.return_value = {
            "jsonrpc": "2.0", "id": "harvest", "result": "abc123",
        }
        add_resp.raise_for_status = MagicMock()

        status_resp = MagicMock()
        status_resp.json.return_value = {
            "jsonrpc": "2.0",
            "id": "harvest",
            "result": {
                "status": "complete",
                "completedLength": "1024",
                "totalLength": "1024",
                "downloadSpeed": "0",
            },
        }
        status_resp.raise_for_status = MagicMock()

        # _ensure_alive(getVersion) → addUri → poll is_alive(getVersion) → tellStatus
        mgr._client.post.side_effect = [
            _version_resp(), add_resp, _version_resp(), status_resp,
        ]

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)
        assert result is True

    def test_shutdown_closes_client(self):
        mgr = _make_alive_manager()
        mgr._process = None  # no daemon to stop
        mgr.shutdown()
        mgr._client.close.assert_called_once()

    def test_stop_does_not_close_client(self):
        mgr = _make_alive_manager()
        mgr._process = None  # no daemon to stop
        mgr.stop()
        mgr._client.close.assert_not_called()


class TestIsAlive:
    def test_alive_when_process_running_and_rpc_responds(self):
        mgr = _make_alive_manager()
        mgr._client.post.return_value = _version_resp()
        assert mgr.is_alive() is True

    def test_dead_when_no_process(self):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager()
        mgr._client = MagicMock()
        assert mgr.is_alive() is False

    def test_dead_when_process_exited(self):
        mgr = _make_alive_manager()
        mgr._process.poll.return_value = 1
        assert mgr.is_alive() is False

    def test_dead_when_rpc_fails(self):
        mgr = _make_alive_manager()
        mgr._client.post.side_effect = httpx.ConnectError("refused")
        assert mgr.is_alive() is False


class TestGetStatus:
    def test_returns_status_when_alive(self):
        mgr = _make_alive_manager()

        stats_resp = MagicMock()
        stats_resp.json.return_value = {
            "jsonrpc": "2.0", "id": "harvest",
            "result": {"numActive": "2", "numWaiting": "0", "downloadSpeed": "5000000"},
        }
        stats_resp.raise_for_status = MagicMock()

        # is_alive(getVersion) → getVersion → getGlobalStat
        mgr._client.post.side_effect = [_version_resp(), _version_resp(), stats_resp]

        status = mgr.get_status()
        assert status["alive"] is True
        assert status["version"] == "1.37.0"
        assert status["active_downloads"] == 2
        assert status["speed"] == 5000000

    def test_returns_not_alive_when_dead(self):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager()
        mgr._client = MagicMock()
        assert mgr.get_status() == {"alive": False}


class TestAutoRestart:
    @patch("harvest.downloader.Aria2RpcManager.start", return_value=True)
    @patch("harvest.downloader.Aria2RpcManager.stop")
    def test_restarts_dead_daemon_before_download(self, mock_stop, mock_start, tmp_path):
        mgr = _make_alive_manager()
        mgr._process.poll.return_value = 1  # dead

        add_resp = MagicMock()
        add_resp.json.return_value = {
            "jsonrpc": "2.0", "id": "harvest", "result": "gid1",
        }
        add_resp.raise_for_status = MagicMock()

        status_resp = MagicMock()
        status_resp.json.return_value = {
            "jsonrpc": "2.0", "id": "harvest",
            "result": {
                "status": "complete",
                "completedLength": "100",
                "totalLength": "100",
                "downloadSpeed": "0",
            },
        }
        status_resp.raise_for_status = MagicMock()

        def start_side_effect():
            mgr._process = MagicMock()
            mgr._process.poll.return_value = None
            return True

        mock_start.side_effect = start_side_effect
        # After restart: addUri → poll is_alive(getVersion) → tellStatus
        mgr._client.post.side_effect = [add_resp, _version_resp(), status_resp]

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)

        assert result is True
        mock_stop.assert_called_once()
        mock_start.assert_called_once()

    @patch("harvest.downloader.Aria2RpcManager.start", return_value=False)
    @patch("harvest.downloader.Aria2RpcManager.stop")
    def test_returns_false_when_restart_fails(self, mock_stop, mock_start, tmp_path):
        mgr = _make_alive_manager()
        mgr._process.poll.return_value = 1  # dead

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)

        assert result is False
        mock_start.assert_called_once()


class TestStructuredProgress:
    def test_emits_json_to_stderr_when_not_tty(self, tmp_path, capsys):
        import json

        mgr = _make_alive_manager()

        with patch("sys.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = False
            mgr._emit_progress(
                tmp_path / "file.tif",
                completed=512, total=1024, speed=1000, connections="4",
            )

        captured = capsys.readouterr()
        data = json.loads(captured.err.strip())
        assert data["type"] == "progress"
        assert data["file"] == "file.tif"
        assert data["pct"] == 50
        assert data["speed_bytes"] == 1000

    def test_emits_complete_json_when_not_tty(self, tmp_path, capsys):
        import json

        mgr = _make_alive_manager()

        with patch("sys.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = False
            mgr._emit_complete(tmp_path / "file.tif", total=2048)

        captured = capsys.readouterr()
        data = json.loads(captured.err.strip())
        assert data["type"] == "complete"
        assert data["total_bytes"] == 2048

    def test_emits_error_json_when_not_tty(self, tmp_path, capsys):
        import json

        mgr = _make_alive_manager()

        with patch("sys.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = False
            mgr._emit_error(tmp_path / "file.tif", error="Connection refused")

        captured = capsys.readouterr()
        data = json.loads(captured.err.strip())
        assert data["type"] == "error"
        assert data["error"] == "Connection refused"
