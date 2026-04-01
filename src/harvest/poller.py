"""Polling engine — discovers new collects via STAC v2 search."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta

import httpx

from harvest.canopyauth import CanopyAuthManager, _parse_rate_limit_from_400
from harvest.canopyconfig import CanopyConfig

logger = logging.getLogger(__name__)

# Polling constants
POLL_INTERVAL_SECONDS = 300  # 5 minutes between full poll cycles
_MAX_RETRIES = 3
_BASE_BACKOFF_SECONDS = 2.0
_DEFAULT_LOOKBACK_DAYS = 30


def discover_new_collects(
    config: CanopyConfig,
    auth: CanopyAuthManager,
    client: httpx.Client,
    last_poll_ts: str | None,
) -> list[str]:
    """Search for new collects via POST /v2/stac/search with CQL2 time filter.

    Returns a list of collect IDs found since last_poll_ts.
    If last_poll_ts is None, looks back 30 days.
    """
    url = f"{config.api_base_url}/v2/stac/search"

    if last_poll_ts is None:
        cutoff = datetime.now(UTC) - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
        last_poll_ts = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
        logger.info(
            "[search] First run — looking back %d days (since %s)",
            _DEFAULT_LOOKBACK_DAYS,
            last_poll_ts,
        )

    body = {
        "filter-lang": "cql2-json",
        "filter": {
            "op": ">",
            "args": [{"property": "updated"}, last_poll_ts],
        },
        "limit": 50,
    }

    last_error: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = client.post(url, json=body, headers=auth.get_headers())

            if resp.status_code == 401:
                logger.warning("[search] 401 — refreshing token and retrying...")
                headers = auth.handle_401()
                resp = client.post(url, json=body, headers=headers)
                resp.raise_for_status()
                return _parse_stac_features(resp.json())

            if resp.status_code == 429:
                backoff = _BASE_BACKOFF_SECONDS * (2**attempt)
                logger.warning("[search] 429 — rate limited. Backing off %ss...", backoff)
                time.sleep(backoff)
                continue

            if resp.status_code == 400:
                sleep_secs = _parse_rate_limit_from_400(resp)
                if sleep_secs is not None:
                    logger.warning(
                        "[search] Rate limited (400-wrapped). Sleeping %.0fs...",
                        sleep_secs,
                    )
                    time.sleep(sleep_secs)
                    continue

            resp.raise_for_status()
            return _parse_stac_features(resp.json())

        except httpx.HTTPStatusError as e:
            logger.error("[search] HTTP %d: %s", e.response.status_code, e)
            return []
        except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError) as e:
            last_error = e
            backoff = _BASE_BACKOFF_SECONDS * (2**attempt)
            logger.warning(
                "[search] Network error (attempt %d/%d): %s. Retrying in %ss...",
                attempt + 1,
                _MAX_RETRIES,
                e,
                backoff,
            )
            time.sleep(backoff)

    logger.error("[search] Failed after %d attempts: %s", _MAX_RETRIES, last_error)
    return []


def _parse_stac_features(data: dict) -> list[str]:
    """Extract STAC Item IDs from search response features.

    Always uses feature["id"] — the real STAC Item ID used by the /items/ endpoint.
    Never uses umbra:collect_id (legacy UUID that differs in production).
    """
    features = data.get("features", [])
    item_ids: list[str] = []

    for feature in features:
        item_id = feature.get("id")
        if item_id:
            item_ids.append(item_id)

    logger.info("[search] Found %d item(s) from STAC search.", len(item_ids))
    return item_ids
