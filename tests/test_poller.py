"""Tests for STAC search discovery."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import httpx
import pytest

from harvest.canopyauth import CanopyAuthManager
from harvest.canopyconfig import CanopyConfig
from harvest.poller import _parse_stac_features, discover_new_collects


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


def _mock_response(status_code: int = 200, json_data=None):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data if json_data is not None else {}
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "error", request=MagicMock(), response=resp
        )
    return resp


def _stac_search_response(*item_ids):
    """Build a STAC search response with features using real STAC Item IDs."""
    features = []
    for item_id in item_ids:
        features.append(
            {
                "id": item_id,
                "properties": {"updated": "2026-03-27T00:00:00Z"},
            }
        )
    return {"features": features}


class TestDiscoverNewCollects:
    def test_discovers_collects(self, config, auth, client):
        client.post.return_value = _mock_response(200, _stac_search_response("c-001", "c-002"))

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        assert result == ["c-001", "c-002"]

    def test_empty_results(self, config, auth, client):
        client.post.return_value = _mock_response(200, {"features": []})

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")
        assert result == []

    def test_first_run_no_timestamp(self, config, auth, client):
        client.post.return_value = _mock_response(200, {"features": []})

        result = discover_new_collects(config, auth, client, None)
        assert result == []
        # Should have posted with a default lookback
        call_args = client.post.call_args
        body = call_args.kwargs.get("json") or call_args[1].get("json")
        assert body["filter"]["op"] == ">"

    def test_uses_v2_stac_search_url(self, config, auth, client):
        client.post.return_value = _mock_response(200, {"features": []})

        discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        url = client.post.call_args[0][0]
        assert "/v2/stac/search" in url

    def test_sends_cql2_filter(self, config, auth, client):
        client.post.return_value = _mock_response(200, {"features": []})

        discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        body = client.post.call_args.kwargs.get("json") or client.post.call_args[1].get("json")
        assert body["filter-lang"] == "cql2-json"
        assert body["filter"]["op"] == ">"
        assert body["filter"]["args"][1] == "2026-03-26T00:00:00Z"


class TestDiscoverAuth:
    def test_401_triggers_refresh(self, config, auth, client):
        resp_401 = MagicMock(spec=httpx.Response)
        resp_401.status_code = 401

        resp_ok = _mock_response(200, _stac_search_response("c-1"))

        client.post.side_effect = [resp_401, resp_ok]
        auth.handle_401 = MagicMock(return_value={"Authorization": "Bearer fresh"})

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        assert result == ["c-1"]
        auth.handle_401.assert_called_once()


class TestDiscoverErrors:
    def test_http_error_returns_empty(self, config, auth, client):
        client.post.return_value = _mock_response(500)

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")
        assert result == []

    @patch("harvest.poller.time.sleep")
    def test_network_error_retries(self, mock_sleep, config, auth, client):
        resp_ok = _mock_response(200, _stac_search_response("c-1"))
        client.post.side_effect = [httpx.ConnectError("refused"), resp_ok]

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        assert result == ["c-1"]
        mock_sleep.assert_called_once_with(2.0)

    @patch("harvest.poller.time.sleep")
    def test_network_error_gives_up(self, mock_sleep, config, auth, client):
        client.post.side_effect = httpx.ConnectError("down")

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")
        assert result == []
        assert client.post.call_count == 3


class TestRateLimit400InSearch:
    @patch("harvest.poller.time.sleep")
    def test_400_with_embedded_rate_limit_retries(self, mock_sleep, config, auth, client):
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

        resp_ok = _mock_response(200, _stac_search_response("c-1"))
        client.post.side_effect = [rate_limited, resp_ok]

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")

        assert result == ["c-1"]
        assert mock_sleep.call_count == 1
        sleep_arg = mock_sleep.call_args[0][0]
        assert sleep_arg > 0

    def test_genuine_400_returns_empty(self, config, auth, client):
        bad_request = MagicMock(spec=httpx.Response)
        bad_request.status_code = 400
        bad_request.json.return_value = {
            "error": "invalid_request",
            "error_description": "Malformed query",
        }
        bad_request.raise_for_status.side_effect = httpx.HTTPStatusError(
            "400", request=MagicMock(), response=bad_request
        )

        client.post.return_value = bad_request

        result = discover_new_collects(config, auth, client, "2026-03-26T00:00:00Z")
        assert result == []


class TestParseStacFeatures:
    def test_extracts_item_ids_from_features(self):
        data = _stac_search_response("item-1", "item-2")
        assert _parse_stac_features(data) == ["item-1", "item-2"]

    def test_uses_feature_id_not_collect_id(self):
        """feature["id"] is used even when umbra:collect_id differs."""
        data = {
            "features": [
                {
                    "id": "stac-item-abc",
                    "properties": {"umbra:collect_id": "legacy-uuid-xyz"},
                }
            ]
        }
        assert _parse_stac_features(data) == ["stac-item-abc"]

    def test_empty_features(self):
        assert _parse_stac_features({"features": []}) == []
