"""STAC asset fetcher and streaming downloader for Canopy collects."""

from __future__ import annotations

import contextlib
import json as _json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from harvest.canopyauth import CanopyAuthManager
    from harvest.canopyconfig import CanopyConfig

logger = logging.getLogger(__name__)

# STAC v2 requires /v2/stac/ prefix + collection=umbra-sar (confirmed in docs.canopy.umbra.space)
_STAC_COLLECTION = "umbra-sar"

# STAC propagation retry: sandbox can lag after task is DELIVERED
_STAC_PROPAGATION_RETRIES = 3
_STAC_PROPAGATION_SLEEP = 10.0

# aria2 availability cache
_aria2_available: bool | None = None

# aria2 RPC constants
_ARIA2_RPC_PORT = 6800
_ARIA2_RPC_SECRET = "harvest123"
_ARIA2_RPC_URL = f"http://localhost:{_ARIA2_RPC_PORT}/jsonrpc"
_ARIA2_POLL_INTERVAL = 0.8


def get_aria2c_path() -> str | None:
    """Resolve the aria2c binary path.

    If HARVEST_ARIA2C_PATH is set and the file exists, use that.
    Otherwise fall back to shutil.which("aria2c").
    """
    env_path = os.environ.get("HARVEST_ARIA2C_PATH")
    if env_path:
        if Path(env_path).is_file():
            return env_path
        logger.warning("[aria2] HARVEST_ARIA2C_PATH=%s does not exist", env_path)
        return None
    return shutil.which("aria2c")


def check_aria2_available() -> bool:
    """Check if aria2c is available. Caches result after first check."""
    global _aria2_available
    if _aria2_available is None:
        _aria2_available = get_aria2c_path() is not None
    return _aria2_available


def _format_speed(bps: int) -> str:
    """Format bytes-per-second as human-readable speed."""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f}MiB/s"
    if bps >= 1024:
        return f"{bps / 1024:.1f}KiB/s"
    return f"{bps}B/s"


def _format_size(size_bytes: int) -> str:
    """Format byte count as human-readable size."""
    if size_bytes >= 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f}GiB"
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f}MiB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f}KiB"
    return f"{size_bytes}B"


class Aria2RpcManager:
    """Manages an aria2c daemon via JSON-RPC for download operations."""

    def __init__(self, parallel: int = 8, verbose: bool = False) -> None:
        self._parallel = parallel
        self._verbose = verbose
        self._process: subprocess.Popen | None = None
        self._client = httpx.Client(timeout=5.0)

    def start(self) -> bool:
        """Start the aria2c daemon and wait for it to be ready. Returns True on success."""
        aria2c_bin = get_aria2c_path()
        if aria2c_bin is None:
            logger.warning("[aria2-rpc] aria2c not found")
            return False

        cmd = [
            aria2c_bin,
            "--enable-rpc",
            f"--rpc-listen-port={_ARIA2_RPC_PORT}",
            f"--rpc-secret={_ARIA2_RPC_SECRET}",
            "--rpc-listen-all=false",
            f"--max-connection-per-server={self._parallel}",
            f"--split={self._parallel}",
            "--min-split-size=1M",
            "--auto-file-renaming=false",
            "--continue=true",
            "--quiet=true",
            "--no-conf=true",
        ]

        try:
            self._process = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except FileNotFoundError:
            logger.warning("[aria2-rpc] aria2c binary not found at %s", aria2c_bin)
            return False

        # Wait for daemon readiness
        for _ in range(15):
            time.sleep(0.2)
            try:
                result = self._rpc_call("aria2.getVersion", [])
                if result:
                    logger.info(
                        "[aria2-rpc] Daemon ready (version %s)", result.get("version", "?")
                    )
                    return True
            except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError):
                continue
            except Exception:
                continue

        # Daemon didn't respond — clean up
        logger.warning("[aria2-rpc] Daemon failed to start within timeout")
        self.stop()
        return False

    def stop(self) -> None:
        """Stop the aria2c daemon process. Does NOT close the httpx client."""
        if self._process is not None:
            with contextlib.suppress(Exception):
                self._rpc_call("aria2.shutdown", [])

            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

            self._process = None

    def shutdown(self) -> None:
        """Stop daemon and close the httpx client. Call once at final cleanup."""
        self.stop()
        self._client.close()

    def _rpc_call(self, method: str, params: list) -> dict:
        """Make a JSON-RPC 2.0 call to the aria2c daemon."""
        payload = {
            "jsonrpc": "2.0",
            "id": "harvest",
            "method": method,
            "params": [f"token:{_ARIA2_RPC_SECRET}", *params],
        }
        resp = self._client.post(_ARIA2_RPC_URL, json=payload)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"aria2 RPC error: {data['error']}")
        return data.get("result", {})

    def is_alive(self) -> bool:
        """Check if the aria2c daemon process is running and responsive."""
        if self._process is None or self._process.poll() is not None:
            return False
        try:
            self._rpc_call("aria2.getVersion", [])
            return True
        except Exception:
            return False

    def _ensure_alive(self) -> bool:
        """Check daemon health and auto-restart if dead. Returns True if alive."""
        if self.is_alive():
            return True
        logger.warning("[aria2-rpc] Daemon died, restarting...")
        self.stop()
        if not self.start():
            logger.error("[aria2-rpc] Daemon restart failed")
            return False
        logger.info("[aria2-rpc] Daemon restarted successfully")
        return True

    def get_status(self) -> dict:
        """Return aria2 daemon status for health checks."""
        if not self.is_alive():
            return {"alive": False}
        try:
            version = self._rpc_call("aria2.getVersion", [])
            stats = self._rpc_call("aria2.getGlobalStat", [])
            return {
                "alive": True,
                "version": version.get("version", "?"),
                "active_downloads": int(stats.get("numActive", 0)),
                "waiting_downloads": int(stats.get("numWaiting", 0)),
                "speed": int(stats.get("downloadSpeed", 0)),
            }
        except Exception:
            return {"alive": False}

    def _emit_progress(
        self, dest: Path, completed: int, total: int, speed: int, connections: str
    ) -> None:
        """Emit download progress — TTY gets \\r lines, piped gets JSON on stderr."""
        pct = completed * 100 // total
        eta_s = (total - completed) // speed if speed > 0 else 0
        if sys.stdout.isatty():
            eta_m, eta_sec = divmod(eta_s, 60)
            eta_str = f"{eta_m}m{eta_sec:02d}s" if eta_m else f"{eta_sec}s"
            spd = _format_speed(speed)
            line = (
                f"\r  {dest.name}  {pct}%  {spd}  {connections} conn"
                f"  ETA {eta_str}"
            )
            print(line, end="", flush=True)
        else:
            print(
                _json.dumps({
                    "type": "progress",
                    "file": dest.name,
                    "pct": pct,
                    "speed_bytes": speed,
                    "connections": int(connections),
                    "eta_seconds": eta_s,
                    "completed_bytes": completed,
                    "total_bytes": total,
                }),
                file=sys.stderr,
                flush=True,
            )

    def _emit_complete(self, dest: Path, total: int) -> None:
        """Emit download completion."""
        if sys.stdout.isatty():
            if total > 0:
                print(
                    f"\r  {dest.name}  100%  {_format_size(total)}",
                    end="",
                    flush=True,
                )
            print(file=sys.stdout)
        else:
            print(
                _json.dumps({"type": "complete", "file": dest.name, "total_bytes": total}),
                file=sys.stderr,
                flush=True,
            )

    def _emit_error(self, dest: Path, error: str) -> None:
        """Emit download error."""
        if sys.stdout.isatty():
            print(file=sys.stdout)
        else:
            print(
                _json.dumps({"type": "error", "file": dest.name, "error": error}),
                file=sys.stderr,
                flush=True,
            )

    def download(self, url: str, dest: Path) -> bool:
        """Download a file via aria2 RPC. Returns True on success, False on failure."""
        dest.parent.mkdir(parents=True, exist_ok=True)

        if not self._ensure_alive():
            return False

        try:
            result = self._rpc_call(
                "aria2.addUri",
                [[url], {"dir": str(dest.parent), "out": dest.name}],
            )
            gid = result if isinstance(result, str) else result.get("gid", result)
        except Exception as e:
            logger.warning("[aria2-rpc] addUri failed: %s", e)
            return False

        # Poll for completion
        while True:
            time.sleep(_ARIA2_POLL_INTERVAL)

            if not self.is_alive():
                logger.warning("[aria2-rpc] Daemon died during download of %s", dest.name)
                self._emit_error(dest, "Daemon crashed")
                return False

            try:
                status = self._rpc_call("aria2.tellStatus", [gid])
            except Exception:
                logger.warning("[aria2-rpc] tellStatus failed for %s", dest.name)
                return False

            state = status.get("status", "")
            completed = int(status.get("completedLength", 0))
            total = int(status.get("totalLength", 0))
            speed = int(status.get("downloadSpeed", 0))
            connections = status.get("connections", "0")

            if state == "active":
                if total > 0:
                    self._emit_progress(dest, completed, total, speed, connections)
            elif state == "complete":
                self._emit_complete(dest, total)
                control_file = dest.with_suffix(dest.suffix + ".aria2")
                control_file.unlink(missing_ok=True)
                return True
            elif state == "error":
                error_code = status.get("errorCode", "?")
                error_msg = status.get("errorMessage", "unknown")
                logger.warning(
                    "[aria2-rpc] Download error for %s: %s (%s)",
                    dest.name, error_msg, error_code,
                )
                self._emit_error(dest, f"{error_msg} ({error_code})")
                return False
            elif state == "removed":
                logger.warning("[aria2-rpc] Download removed for %s", dest.name)
                return False


def fetch_stac_item(
    stac_item_id: str,
    config: CanopyConfig,
    auth: CanopyAuthManager,
    client: httpx.Client,
) -> dict | None:
    """Fetch a STAC item by its Item ID. Returns parsed JSON or None on failure.

    Retries on 404/403 up to 3 times with 10s sleep to handle
    propagation lag after a task is DELIVERED.
    """
    url = f"{config.api_base_url}/v2/stac/collections/{_STAC_COLLECTION}/items/{stac_item_id}"

    for attempt in range(_STAC_PROPAGATION_RETRIES):
        try:
            resp = client.get(url, headers=auth.get_headers())

            if resp.status_code == 401:
                logger.warning("[STAC] 401 on %s — refreshing token...", stac_item_id)
                headers = auth.handle_401()
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                return resp.json()

            if resp.status_code in (403, 404):
                if attempt < _STAC_PROPAGATION_RETRIES - 1:
                    logger.warning(
                        "[STAC] %d on %s (attempt %d/%d) — propagation lag? Retrying in %ds...",
                        resp.status_code,
                        stac_item_id,
                        attempt + 1,
                        _STAC_PROPAGATION_RETRIES,
                        int(_STAC_PROPAGATION_SLEEP),
                    )
                    time.sleep(_STAC_PROPAGATION_SLEEP)
                    continue
                logger.error(
                    "[STAC] Persistent 404 on item %s "
                    "— confirm this is the real STAC Item ID from search",
                    stac_item_id,
                )
                return None

            resp.raise_for_status()
            return resp.json()

        except httpx.HTTPStatusError as e:
            logger.error(
                "[STAC] HTTP %d fetching %s: %s",
                e.response.status_code,
                stac_item_id,
                e,
            )
            return None
        except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError) as e:
            logger.error("[STAC] Network error fetching %s: %s", stac_item_id, e)
            return None

    return None


def _do_download(
    href: str,
    dest: Path,
    aria2: Aria2RpcManager,
    verbose: bool = False,
) -> bool:
    """Download a single file via aria2 RPC."""
    if verbose:
        logger.info("[download] URL: %s", href)
    return aria2.download(href, dest)


def download_collect(
    collect_id: str,
    config: CanopyConfig,
    auth: CanopyAuthManager,
    client: httpx.Client,
    aria2: Aria2RpcManager,
    include_exts: list[str] | None = None,
    exclude_exts: list[str] | None = None,
    verbose: bool = False,
) -> list[str]:
    """Download all assets for a collect. Returns list of downloaded file paths.

    Args:
        include_exts: If set, only download files with these extensions (whitelist).
        exclude_exts: If set, skip files with these extensions (blacklist).
        aria2: Aria2 RPC manager for downloads.
        verbose: Show extra details (URLs).
    """
    logger.info("[download] Fetching STAC item for %s...", collect_id)
    stac_item = fetch_stac_item(collect_id, config, auth, client)
    if not stac_item:
        logger.error("[download] Failed to fetch STAC item for %s", collect_id)
        return []

    assets = stac_item.get("assets", {})
    if not assets:
        logger.warning("[download] No assets found for %s", collect_id)
        return []

    collect_dir = Path(config.local_dir) / "collects" / collect_id
    collect_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[str] = []

    for asset_key, asset_data in assets.items():
        try:
            href = asset_data["alternate"]["s3_signed"]["href"]
        except (KeyError, TypeError):
            logger.warning("[download] No signed URL for asset '%s', skipping", asset_key)
            continue

        # Determine filename from asset key
        filename = asset_key
        if "." not in filename:
            href_name = href.split("?")[0].rsplit("/", 1)[-1]
            if "." in href_name:
                filename = href_name

        # Filter by extension
        ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
        if include_exts and ext not in include_exts:
            logger.debug(
                "[download] Skipping %s (extension .%s not in include list)", filename, ext
            )
            continue
        if exclude_exts and ext in exclude_exts:
            logger.debug("[download] Skipping %s (extension .%s in exclude list)", filename, ext)
            continue

        dest = collect_dir / filename
        control_file = dest.with_suffix(dest.suffix + ".aria2")
        if dest.exists():
            if control_file.exists():
                logger.info("[download] %s is incomplete (control file found), resuming", filename)
            else:
                logger.info("[download] %s already exists, skipping", filename)
                downloaded.append(str(dest))
                continue

        success = _do_download(href, dest, aria2=aria2, verbose=verbose)

        # If aria2 download failed, try re-fetching STAC for a fresh pre-signed URL
        if not success:
            logger.warning(
                "[download] Download failed for %s. Re-fetching STAC for fresh URL...", filename
            )
            stac_item = fetch_stac_item(collect_id, config, auth, client)
            if not stac_item:
                logger.error("[download] STAC re-fetch failed for %s", collect_id)
                continue
            try:
                fresh_asset = stac_item["assets"][asset_key]
                href = fresh_asset["alternate"]["s3_signed"]["href"]
            except (KeyError, TypeError):
                logger.error("[download] No signed URL after re-fetch for '%s'", asset_key)
                continue
            success = _do_download(href, dest, aria2=aria2, verbose=verbose)

        if success:
            size = dest.stat().st_size
            logger.info("[download] Saved %s (%s bytes) -> %s", filename, f"{size:,}", dest)
            downloaded.append(str(dest))

    logger.info("[download] %s: %d/%d assets downloaded", collect_id, len(downloaded), len(assets))
    return downloaded
