"""Example integration tests — demonstrates integration test patterns for harvest."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.integration
class TestFileOperations:
    """Example integration test using tmp_path for filesystem operations."""

    def test_write_and_read(self, tmp_path: Path) -> None:
        target = tmp_path / "output.txt"
        target.write_text("integration test data")
        assert target.read_text() == "integration test data"

    def test_directory_creation(self, tmp_path: Path) -> None:
        nested = tmp_path / "a" / "b" / "c"
        nested.mkdir(parents=True)
        assert nested.is_dir()
