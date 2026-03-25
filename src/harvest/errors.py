"""Exception hierarchy for harvest."""

from __future__ import annotations


class HarvestError(Exception):
    """Base exception for all harvest errors."""


class ConfigError(HarvestError):
    """Raised when configuration is invalid or missing."""


class ParseError(HarvestError):
    """Raised when input parsing fails."""
