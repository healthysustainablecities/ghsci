"""Timestamp utilities for consistent datetime handling across the API.

Best Practice Pattern:
- DB Storage: Store timestamps as naive UTC (using to_naive_utc())
- Application Layer: Use timezone-aware UTC (using as_aware_utc())
- API Response: Pydantic automatically serializes timezone-aware datetime to ISO 8601 with timezone (e.g., 2025-01-01T12:00:00Z)

This ensures:
- Consistent timezone handling across all API endpoints
- ISO 8601 format with timezone in JSON responses (modern API best practice)
- No timezone ambiguity in application code
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Convert a datetime to naive UTC for storage in database.

    Database stores timestamps as naive UTC (no timezone info).
    This function ensures consistent storage format.

    - If None, return None
    - If timezone-aware, convert to UTC and drop tzinfo
    - If naive, assume it's already UTC and return as-is
    """
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def as_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime is timezone-aware UTC for application use.

    API responses use timezone-aware UTC timestamps.
    Pydantic automatically serializes these to ISO 8601 with timezone (e.g., 2025-01-01T12:00:00Z).

    - If None, return None
    - If naive, assume UTC and set tzinfo=UTC
    - If tz-aware, convert to UTC
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
