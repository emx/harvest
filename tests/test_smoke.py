"""Smoke tests — verify seed exemplars are valid and importable."""

from __future__ import annotations


class TestPackageImports:
    """Verify core package modules are importable."""

    def test_errors_importable(self) -> None:
        from harvest.errors import HarvestError

        assert issubclass(HarvestError, Exception)

    def test_config_importable(self) -> None:
        from harvest.config import load_config

        assert callable(load_config)
