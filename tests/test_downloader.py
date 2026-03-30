"""Tests for STAC asset fetcher and streaming downloader."""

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


class _FakeStream:
    """Context manager that simulates httpx streaming response."""

    def __init__(self, data: bytes = b"fake-file-content", status_code: int = 200):
        self._data = data
        self.status_code = status_code
        self.headers = {"content-length": str(len(data))}
        self.raise_for_status = MagicMock()
        if status_code >= 400:
            self.raise_for_status.side_effect = httpx.HTTPStatusError(
                "error", request=MagicMock(), response=MagicMock(status_code=status_code)
            )

    def iter_bytes(self, chunk_size=8192):
        yield self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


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
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_downloads_assets_to_correct_path(self, _mock_tqdm, config, auth, client, tmp_path):
        stac_data = _stac_item_with_assets("image.tif", "metadata.json")
        stac_resp = _mock_json_response(200, stac_data)

        stream = _FakeStream(b"x" * 1024)
        client.get.return_value = stac_resp
        client.stream.return_value = stream

        paths = download_collect("collect-abc", config, auth, client)

        assert len(paths) == 2
        for p in paths:
            assert Path(p).exists()
            assert "collects/collect-abc" in p

    def test_no_assets_returns_empty(self, config, auth, client):
        client.get.return_value = _mock_json_response(200, {"assets": {}})

        paths = download_collect("collect-empty", config, auth, client)
        assert paths == []

    def test_stac_fetch_failure_returns_empty(self, config, auth, client):
        client.get.return_value = _mock_json_response(500)

        paths = download_collect("collect-fail", config, auth, client)
        assert paths == []

    def test_missing_signed_url_skips_asset(self, config, auth, client):
        stac_data = {
            "assets": {
                "no_url": {"title": "Missing signed URL"},
            }
        }
        client.get.return_value = _mock_json_response(200, stac_data)

        paths = download_collect("collect-no-url", config, auth, client)
        assert paths == []


class TestPresignedUrlExpiry:
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_refetches_stac_on_403(self, _mock_tqdm, config, auth, client):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)

        # First stream: 403 (expired), second: success
        expired_stream = _FakeStream(status_code=403)
        ok_stream = _FakeStream(b"y" * 1024)

        # First get → STAC item, second get → STAC re-fetch
        client.get.side_effect = [stac_resp, stac_resp]
        client.stream.side_effect = [expired_stream, ok_stream]

        paths = download_collect("collect-expire", config, auth, client)

        # Should have re-fetched and downloaded
        assert len(paths) == 1


class TestPartialDownloadCleanup:
    @patch("harvest.downloader.time.sleep")
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_cleans_up_partial_on_network_error(
        self, _mock_tqdm, mock_sleep, config, auth, client, tmp_path
    ):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)
        client.get.return_value = stac_resp

        # All stream attempts fail with network error
        client.stream.side_effect = httpx.ConnectError("network down")

        paths = download_collect("collect-partial", config, auth, client)

        assert paths == []
        # Verify no partial files remain
        collect_dir = Path(config.local_dir) / "collects" / "collect-partial"
        if collect_dir.exists():
            partials = list(collect_dir.glob("*.partial"))
            assert len(partials) == 0


class TestSkipAlreadyDownloaded:
    def test_skips_existing_file(self, config, auth, client, tmp_path):
        stac_data = _stac_item_with_assets("image.tif")
        client.get.return_value = _mock_json_response(200, stac_data)

        # Pre-create the file
        collect_dir = Path(config.local_dir) / "collects" / "collect-exist"
        collect_dir.mkdir(parents=True)
        (collect_dir / "image.tif").write_bytes(b"already here")

        paths = download_collect("collect-exist", config, auth, client)

        assert len(paths) == 1
        # No stream calls — file was skipped
        client.stream.assert_not_called()


class TestIncludeFilter:
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_include_downloads_matching_only(self, _mock_tqdm, config, auth, client):
        stac_data = _stac_item_with_assets("image.tif", "metadata.json", "data.nitf")
        stac_resp = _mock_json_response(200, stac_data)

        stream = _FakeStream(b"x" * 1024)
        client.get.return_value = stac_resp
        client.stream.return_value = stream

        paths = download_collect("collect-inc", config, auth, client, include_exts=["tif"])

        # Only image.tif should be downloaded
        assert len(paths) == 1
        assert "image.tif" in paths[0]


class TestExcludeFilter:
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_exclude_skips_matching(self, _mock_tqdm, config, auth, client):
        stac_data = _stac_item_with_assets("image.tif", "data.nitf", "raw.cphd")
        stac_resp = _mock_json_response(200, stac_data)

        stream = _FakeStream(b"x" * 1024)
        client.get.return_value = stac_resp
        client.stream.return_value = stream

        paths = download_collect(
            "collect-exc", config, auth, client, exclude_exts=["nitf", "cphd"]
        )

        # Only image.tif should be downloaded
        assert len(paths) == 1
        assert "image.tif" in paths[0]


class TestNoExtension:
    def test_file_without_extension_not_filtered_by_include(self, config, auth, client):
        stac_data = {
            "assets": {
                "noext": {
                    "alternate": {"s3_signed": {"href": "https://s3.example.com/noext?t=1"}},
                }
            }
        }
        client.get.return_value = _mock_json_response(200, stac_data)

        download_collect("collect-noext", config, auth, client, include_exts=["tif"])
        client.stream.assert_not_called()


class TestCheckAria2Available:
    @patch("harvest.downloader.shutil.which", return_value="/usr/bin/aria2c")
    def test_available(self, mock_which):
        import harvest.downloader as dl

        dl._aria2_available = None  # reset cache
        assert dl.check_aria2_available() is True
        mock_which.assert_called_once_with("aria2c")

    @patch("harvest.downloader.shutil.which", return_value=None)
    def test_not_available(self, mock_which):
        import harvest.downloader as dl

        dl._aria2_available = None  # reset cache
        assert dl.check_aria2_available() is False

    @patch("harvest.downloader.shutil.which", return_value="/usr/bin/aria2c")
    def test_caches_result(self, mock_which):
        import harvest.downloader as dl

        dl._aria2_available = None
        dl.check_aria2_available()
        dl.check_aria2_available()
        mock_which.assert_called_once()  # only checked once


def _mock_popen(returncode=0, stdout_lines=None):
    """Create a mock Popen instance with iterable stdout and wait()."""
    mock_proc = MagicMock()
    mock_proc.stdout = iter(stdout_lines or ["Download complete\n"])
    mock_proc.wait.return_value = returncode
    return mock_proc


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


class TestAria2Fallback:
    @patch(
        "harvest.downloader.tqdm",
        side_effect=lambda *a, **kw: MagicMock(
            __enter__=MagicMock(return_value=MagicMock(update=MagicMock())),
            __exit__=MagicMock(return_value=False),
        ),
    )
    def test_falls_back_to_httpx_when_no_aria2(self, _mock_tqdm, config, auth, client):
        stac_data = _stac_item_with_assets("image.tif")
        stac_resp = _mock_json_response(200, stac_data)

        stream = _FakeStream(b"x" * 1024)
        client.get.return_value = stac_resp
        client.stream.return_value = stream

        # aria2=None means httpx fallback
        download_collect("collect-fb", config, auth, client, aria2=None)

        # Should use httpx (stream called)
        assert client.stream.call_count >= 1
