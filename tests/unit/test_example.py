"""Example unit tests — demonstrates test conventions for harvest."""

from __future__ import annotations

import pytest


@pytest.mark.unit
class TestExample:
    """Example test class showing naming and structure conventions."""

    def test_addition(self) -> None:
        assert 1 + 1 == 2

    @pytest.mark.parametrize(
        ("input_val", "expected"),
        [
            ("hello", 5),
            ("", 0),
            ("world", 5),
        ],
    )
    def test_string_length(self, input_val: str, expected: int) -> None:
        assert len(input_val) == expected
