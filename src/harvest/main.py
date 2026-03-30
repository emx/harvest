"""Main entry point — discover collects via STAC search, download, and track."""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import httpx

from harvest.canopyauth import CanopyAuthManager
from harvest.canopyconfig import CanopyConfig
from harvest.downloader import (
    Aria2RpcManager,
    check_aria2_available,
    download_collect,
    fetch_stac_item,
)
from harvest.poller import POLL_INTERVAL_SECONDS, discover_new_collects
from harvest.tracker import (
    get_last_poll_ts,
    load_processed,
    mark_processed,
    save_processed,
    set_last_poll_ts,
)

logger = logging.getLogger(__name__)


def setup_logging(config: CanopyConfig, verbose: bool = False) -> None:
    """Configure logging with console + file handlers."""
    root = logging.getLogger("harvest")
    root.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-5s %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(fmt)
    root.addHandler(console)

    log_path = Path(config.local_dir) / "harvest.log"
    file_handler = logging.FileHandler(log_path)
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    logger.info("Logging to console and %s", log_path)


def _parse_ext_list(value: str | None) -> list[str]:
    """Parse comma-separated extension list into lowercase list."""
    if not value:
        return []
    return [e.strip().lower().lstrip(".") for e in value.split(",") if e.strip()]


def run_cycle(
    config: CanopyConfig,
    auth: CanopyAuthManager,
    client: httpx.Client,
    processed: dict[str, str],
    processed_path: Path,
    include_exts: list[str] | None = None,
    exclude_exts: list[str] | None = None,
    aria2: Aria2RpcManager | None = None,
    verbose: bool = False,
) -> dict[str, str]:
    """Discover new collects, download, and update tracker.

    Returns updated processed dict. last_poll_ts is only advanced if every
    collect was successfully downloaded — failed collects will reappear in
    the next search window.
    """
    last_poll_ts = get_last_poll_ts(config.state_dir)
    collect_ids = discover_new_collects(config, auth, client, last_poll_ts)

    new_collects = 0
    any_download_failed = False
    for collect_id in collect_ids:
        if collect_id in processed:
            logger.info("%s — already processed, skipping", collect_id)
            continue
        paths = download_collect(
            collect_id,
            config,
            auth,
            client,
            include_exts=include_exts,
            exclude_exts=exclude_exts,
            aria2=aria2,
            verbose=verbose,
        )
        if not paths:
            any_download_failed = True
            logger.warning("%s — download failed, will retry next cycle", collect_id)
            continue
        processed = mark_processed(collect_id, processed, processed_path)
        logger.info("%s — marked as processed", collect_id)
        new_collects += 1

    if new_collects == 0:
        logger.info("No new collects to process this cycle.")

    if any_download_failed:
        logger.warning(
            "⏳ Some downloads failed this cycle. last_poll_ts NOT advanced "
            "— will retry the same window next run."
        )
    else:
        set_last_poll_ts(config.state_dir)
    return processed


def run_assets_only() -> None:
    """Discover collects via STAC search and list their assets. No downloads."""
    config = CanopyConfig()
    setup_logging(config)
    config.log_summary()

    client = httpx.Client(timeout=30.0)
    auth = CanopyAuthManager(config, client=client)

    try:
        collect_ids = discover_new_collects(config, auth, client, last_poll_ts=None)

        if not collect_ids:
            logger.info("No collects discovered.")
            return

        logger.info("Discovered %d collect(s). Fetching STAC assets...", len(collect_ids))
        for collect_id in collect_ids:
            stac_item = fetch_stac_item(collect_id, config, auth, client)
            if not stac_item:
                logger.warning("Failed to fetch STAC item for %s", collect_id)
                continue
            assets = stac_item.get("assets", {})
            print(f"\n=== STAC Assets for collect {collect_id} ===")
            for asset_name, asset in assets.items():
                url = asset.get("alternate", {}).get("s3_signed", {}).get("href") or asset.get(
                    "href"
                )
                print(f"  {asset_name:25} → {url or 'NO URL'}")
            print("=== End STAC Assets ===\n")
    finally:
        client.close()


def run(
    once: bool = False,
    include_exts: list[str] | None = None,
    exclude_exts: list[str] | None = None,
    use_aria2: bool = False,
    parallel: int = 8,
    verbose: bool = False,
) -> None:
    """Main loop."""
    config = CanopyConfig()
    setup_logging(config, verbose=verbose)
    config.log_summary()

    # Set up aria2 RPC manager if requested
    aria2: Aria2RpcManager | None = None
    if use_aria2:
        if check_aria2_available():
            aria2 = Aria2RpcManager(parallel=parallel, verbose=verbose)
            if aria2.start():
                logger.info("Download method: aria2c RPC (%d connections)", parallel)
            else:
                logger.warning("aria2c RPC failed to start — falling back to httpx")
                aria2 = None
        else:
            logger.warning(
                "Download method: aria2c requested but not found on PATH — falling back to httpx"
            )

    if aria2 is None and not use_aria2:
        logger.info("Download method: httpx streaming")
    elif aria2 is None and use_aria2:
        logger.info("Download method: httpx streaming (aria2 fallback)")

    if include_exts:
        logger.info("Include filter: %s", ", ".join(f".{e}" for e in include_exts))
    elif exclude_exts:
        logger.info("Exclude filter: %s", ", ".join(f".{e}" for e in exclude_exts))
    else:
        logger.info("Downloading all asset types (no filter).")

    client = httpx.Client(timeout=30.0)
    auth = CanopyAuthManager(config, client=client)

    processed_path = Path(config.state_dir) / "processed_collects.json"
    processed = load_processed(processed_path)

    logger.info("%d already processed collect(s).", len(processed))
    if once:
        logger.info("Single-cycle mode (--once).")
    else:
        logger.info("Poll interval: %ds. Ctrl+C to stop.", POLL_INTERVAL_SECONDS)

    try:
        while True:
            logger.info("--- Poll cycle at %s ---", time.strftime("%H:%M:%S"))
            processed = run_cycle(
                config,
                auth,
                client,
                processed,
                processed_path,
                include_exts=include_exts,
                exclude_exts=exclude_exts,
                aria2=aria2,
                verbose=verbose,
            )

            if once:
                logger.info("Single cycle complete.")
                break

            logger.info("Next poll in %ds...", POLL_INTERVAL_SECONDS)
            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logger.info("Ctrl+C received. Saving state...")
    finally:
        if aria2 is not None:
            aria2.stop()
        save_processed(processed, processed_path)
        client.close()
        logger.info(
            "Saved %d processed collect(s). Client closed. Goodbye.",
            len(processed),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Harvest — Canopy satellite imagery downloader")
    parser.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    parser.add_argument(
        "--include",
        type=str,
        default=None,
        help="Comma-separated extensions to download (whitelist, e.g. tif,json)",
    )
    parser.add_argument(
        "--exclude",
        type=str,
        default=None,
        help="Comma-separated extensions to skip (blacklist, e.g. nitf,cphd)",
    )
    parser.add_argument(
        "--use-aria2",
        action="store_true",
        default=False,
        help="Use aria2c for downloads if available (multi-connection, resumable)",
    )
    parser.add_argument(
        "--parallel",
        type=int,
        default=8,
        help="Number of connections for aria2c (default: 8)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="Show extra details (URLs, aria2 commands, fallback reasons)",
    )
    parser.add_argument(
        "--assets",
        action="store_true",
        default=False,
        help="List assets for all discovered collects and exit (no downloads)",
    )
    args = parser.parse_args()

    if args.assets:
        run_assets_only()
        return

    run(
        once=args.once,
        include_exts=_parse_ext_list(args.include) or None,
        exclude_exts=_parse_ext_list(args.exclude) or None,
        use_aria2=args.use_aria2,
        parallel=args.parallel,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    main()
