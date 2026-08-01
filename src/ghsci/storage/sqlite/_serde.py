"""Canonical value serialization for the control plane.

SQLite ``STRICT`` tables allow only INT, INTEGER, REAL, TEXT, BLOB and ANY, so
the three types the schema actually cares about — UUID, timestamp, JSON — all
land in TEXT. That makes their *encoding* a schema decision rather than an
adapter detail, and ADR 0003 §5.3 requires it frozen before the repositories
are written: two adapters that disagree about whether a UUID is upper- or
lower-case produce a foreign key that never matches and an index that never hits.

The rules, once:

* **UUID** — lowercase hex with dashes, the ``str(uuid.UUID(...))`` form.
* **Timestamp** — UTC, ISO-8601, *always* six fractional digits. Fixed width is
  the point: these columns are ordered by ``ORDER BY`` and compared by ``<``, so
  lexical order has to equal chronological order. Python's default
  ``isoformat()`` omits ``.000000`` when microseconds are zero, which happens to
  sort correctly today but only by the accident that ``+`` sorts below ``.``.
  Pinning the width removes the accident.
* **JSON** — :func:`ghsci.canonical_json`, the same sorted-key, tight-separator
  form the config hashes already use, so a JSON column can be compared as text.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ghsci._hashing import canonical_json

_TIMESTAMP_FORMAT = "microseconds"


def to_uuid_text(value: Any) -> str | None:
    """Canonical lowercase UUID text, or ``None``."""

    if value is None:
        return None
    if isinstance(value, UUID):
        return str(value)
    # Round-trips through UUID so a caller passing an upper-case or
    # brace-wrapped string still lands on the canonical form rather than
    # inserting a value that will never match a lookup.
    return str(UUID(str(value)))


def to_timestamp_text(value: datetime | None) -> str | None:
    """Fixed-width UTC ISO-8601 text, or ``None``.

    A naive datetime is *assumed* UTC rather than rejected: the codebase's
    convention is UTC everywhere (``storage/duckdb/_shared.py:aware`` re-attaches
    it on the way out), and rejecting here would turn a benign
    ``datetime.utcnow()`` into a runtime failure deep inside a write.
    """

    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat(timespec=_TIMESTAMP_FORMAT)


def from_timestamp_text(value: Any) -> datetime | None:
    """Parse a stored timestamp back to an aware UTC ``datetime``."""

    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def to_json_text(value: Any) -> str | None:
    """Canonical JSON text, or ``None``."""

    if value is None:
        return None
    return canonical_json(value)


def from_json_text(value: Any) -> Any:
    """Parse a stored JSON column; passes through already-parsed values."""

    if value is None:
        return None
    return json.loads(value) if isinstance(value, str | bytes) else value


def require_timestamp(value: Any, *, column: str) -> datetime:
    """:func:`from_timestamp_text` for a ``NOT NULL`` column.

    The reader mirrors the schema: a NULL arriving from a column declared NOT
    NULL means the row was written by something that bypassed the repository,
    and a typed model would otherwise reject it with a Pydantic error naming the
    *model* field rather than the column that is actually wrong.
    """

    parsed = from_timestamp_text(value)
    if parsed is None:
        raise ValueError(f"NULL in NOT NULL timestamp column {column!r}")
    return parsed


def require_bool(value: Any, *, column: str) -> bool:
    """:func:`from_bool_int` for a ``NOT NULL`` column."""

    parsed = from_bool_int(value)
    if parsed is None:
        raise ValueError(f"NULL in NOT NULL boolean column {column!r}")
    return parsed


def to_bool_int(value: bool | None) -> int | None:
    """SQLite has no boolean type; STRICT tables want a real INTEGER."""

    return None if value is None else int(bool(value))


def from_bool_int(value: Any) -> bool | None:
    """Read a stored boolean back."""

    return None if value is None else bool(value)


def scenario_key(scenario_id: Any) -> str:
    """The non-null scenario discriminator required by ADR 0003 D15.

    SQLite treats NULLs as distinct in unique indexes, so a nullable
    ``scenario_id`` cannot carry uniqueness — every baseline row would look
    unique and the one-active-workflow guarantee would silently not hold. The
    empty string stands for baseline.
    """

    return "" if scenario_id is None else str(to_uuid_text(scenario_id))


def placeholders(n: int) -> str:
    """``?`` placeholders for an ``IN (...)`` clause."""

    return ",".join(["?"] * n)


__all__ = [
    "from_bool_int",
    "from_json_text",
    "from_timestamp_text",
    "placeholders",
    "require_bool",
    "require_timestamp",
    "scenario_key",
    "to_bool_int",
    "to_json_text",
    "to_timestamp_text",
    "to_uuid_text",
]
