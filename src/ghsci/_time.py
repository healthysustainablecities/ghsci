"""Time values as the application keeps them: UTC, and always timezone-aware."""

from __future__ import annotations

from datetime import UTC, datetime


def as_utc(moment: datetime) -> datetime:
    """``moment`` made aware. A naive value is UTC: DuckDB hands back naive
    timestamps where Postgres hands back aware ones, and every value stored is
    UTC. Aware values pass through unchanged."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


__all__ = ["as_utc"]
