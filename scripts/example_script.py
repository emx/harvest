#!/usr/bin/env python3
"""Example CLI script for harvest.

Usage:
    python scripts/example_script.py --name World
"""

from __future__ import annotations

import argparse
import logging
import sys

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="harvest example script")
    parser.add_argument("--name", default="World", help="Name to greet")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    logger.info("Hello, %s!", args.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
