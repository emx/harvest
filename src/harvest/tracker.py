"""Idempotency tracker — prevents re-downloading already-processed collects."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def load_processed(path: Path) -> dict[str, str]:
    """Load the set of already-processed collect IDs with timestamps.

    Returns a dict mapping collect_id -> ISO timestamp.
    If the file is corrupted, recreates it empty and logs a warning.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        return data
    except (json.JSONDecodeError, ValueError) as e:
        logger.warning("Corrupted %s: %s. Recreating empty tracker.", path.name, e)
        path.write_text("{}\n")
        return {}


def save_processed(processed: dict[str, str], path: Path) -> None:
    """Save the processed collects dict to JSON."""
    path.write_text(json.dumps(processed, indent=2) + "\n")


def mark_processed(
    collect_id: str,
    processed: dict[str, str],
    path: Path,
) -> dict[str, str]:
    """Mark a collect ID as processed with current timestamp and save."""
    processed[collect_id] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    save_processed(processed, path)
    return processed


def get_last_poll_ts(state_dir: str) -> str | None:
    """Read last poll timestamp from state_dir/last_poll.json."""
    path = Path(state_dir) / "last_poll.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return data.get("last_poll_ts")
    except (json.JSONDecodeError, KeyError):
        return None


def set_last_poll_ts(state_dir: str, ts: str | None = None) -> str:
    """Save current timestamp as last poll time. Returns the timestamp."""
    if ts is None:
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path = Path(state_dir) / "last_poll.json"
    path.write_text(json.dumps({"last_poll_ts": ts}, indent=2) + "\n")
    logger.info("Updated last poll timestamp: %s", ts)
    return ts
