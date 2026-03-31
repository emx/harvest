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


class TestAria2RpcManager:
    def test_importable(self):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager(parallel=4, verbose=False)
        assert mgr._parallel == 4

    def test_download_returns_false_on_rpc_error(self, tmp_path):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager()
        mgr._client = MagicMock()
        mgr._client.post.side_effect = httpx.ConnectError("refused")

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)
        assert result is False

    def test_download_success_with_complete_status(self, tmp_path, capsys):
        from harvest.downloader import Aria2RpcManager

        mgr = Aria2RpcManager()
        mock_client = MagicMock()
        mgr._client = mock_client

        # addUri returns gid
        add_resp = MagicMock()
        add_resp.json.return_value = {"jsonrpc": "2.0", "id": "harvest", "result": "abc123"}
        add_resp.raise_for_status = MagicMock()

        # tellStatus returns complete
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

        mock_client.post.side_effect = [add_resp, status_resp]

        dest = tmp_path / "output" / "file.tif"
        result = mgr.download("https://example.com/file.tif", dest)
        assert result is True
