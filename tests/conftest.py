"""Shared test fixtures for harvest."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def sample_dir(tmp_path: Path) -> Path:
    """Create a temporary directory with sample project files."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "example.txt").write_text("hello")
    return tmp_path
