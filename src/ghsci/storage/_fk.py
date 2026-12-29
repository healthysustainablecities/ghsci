"""Shared application-layer foreign-key validation.

The SQL FKs on ``curated.observation.feature_id``,
``curated.indicator_result.feature_id`` and
``curated.feature_relationship.{parent,child}_feature_id`` were dropped
(DuckDB v1.x blocks UPDATEs on FK-referenced parents — migrations 0002 /
0006 / 0003), so referential integrity against ``curated.feature`` is
enforced in the application layer instead.

The duckdb adapter performs that check and raises this error. This module is the
single source of that error message — a backend-neutral SSOT every adapter
(duckdb today, any future backend) shares (the same rationale as
``codenames.free_codename`` and ``scenario_overlay``).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.storage.errors import NotFoundError, PreconditionFailedError


def unknown_feature_ids_error(entity: str, missing: set[Any]) -> NotFoundError:
    """Build the ``NotFoundError`` raised when ``entity`` rows reference
    feature_ids absent from ``curated.feature``.

    ``entity`` is the referencing table name (``"observation"``,
    ``"indicator_result"``, ``"feature_relationship"``); ``missing`` is the
    non-empty set of offending ids. Callers check ``if missing:`` themselves
    so the empty case never reaches here.
    """
    return NotFoundError(
        f"{entity} references {len(missing)} unknown feature_id(s); "
        f"first: {next(iter(missing))!r}",
    )


def require_current_features(
    entity: str, ids: set[str], rows: Iterable[tuple[Any, bool]]
) -> None:
    """Raise unless every one of ``ids`` is among ``rows``, the ``(id, is_current)``
    of those found, and is current."""
    current = {str(fid): is_current for fid, is_current in rows}
    missing = ids - current.keys()
    if missing:
        raise unknown_feature_ids_error(entity, missing)
    inactive = {fid for fid, is_current in current.items() if not is_current}
    if inactive:
        raise inactive_feature_ids_error(entity, inactive)


def reject_duplicate_results(
    result_set_id: Any, feature_ids: Iterable[Any], seen: set[str]
) -> None:
    """Raise when a feature has two results in one set. ``seen`` holds the ids of the
    chunks before this one, and takes this one's."""
    duplicates: set[str] = set()
    for feature_id in feature_ids:
        fid = str(feature_id)
        if fid in seen:
            duplicates.add(fid)
        else:
            seen.add(fid)
    if duplicates:
        examples = sorted(duplicates)[:5]
        raise PreconditionFailedError(
            "indicator_result rows must be unique per "
            f"(result_set_id, feature_id); duplicate feature_id(s): {examples}",
            context={
                "result_set_id": str(result_set_id),
                "duplicate_feature_ids": examples,
                "duplicate_count": len(duplicates),
            },
        )


def grid_rows_error() -> PreconditionFailedError:
    """Raised when an ``indicator_result`` row is on a grid square (ADR 0028)."""
    return PreconditionFailedError(
        "a result on the grid is a layer, not rows: store it with GridLayers.put_result"
    )


def inactive_feature_ids_error(
    entity: str, inactive: set[Any]
) -> PreconditionFailedError:
    """Build the error raised when current rows reference retired features."""
    return PreconditionFailedError(
        f"{entity} references {len(inactive)} non-current feature_id(s); "
        f"first: {next(iter(inactive))!r}",
    )
