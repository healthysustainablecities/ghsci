"""Transactional, scoped generations for constant-time input identity.

The table is tiny metadata. Writers call :func:`bump_generations` inside the
same ``atomic`` block as a canonical mutation; readers compose the returned
UUIDs into indicator version vectors. Missing generations deliberately return
``None`` so upgraded/custom databases can fall back to legacy row digests.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, Literal

Domain = Literal["feature", "observation", "relationship", "scenario"]
GenerationTerm = tuple[Domain, str]


def scope_key(*parts: str) -> str:
    """Unambiguous compact key for a multi-part generation scope."""
    return json.dumps(list(parts), separators=(",", ":"), ensure_ascii=True)


def feature_term(type_slug: str) -> GenerationTerm:
    return ("feature", type_slug)


def observation_term(type_slug: str, attribute_key: str) -> GenerationTerm:
    return ("observation", scope_key(type_slug, attribute_key))


def relationship_term(type_slug: str, relationship_kind: str) -> GenerationTerm:
    return ("relationship", scope_key(type_slug, relationship_kind))


def scenario_term(scenario_id: Any) -> GenerationTerm:
    return ("scenario", str(scenario_id))


def bump_generations(con: Any, terms: Iterable[GenerationTerm]) -> None:
    """Give each distinct scope a fresh UUID in the caller's transaction."""
    unique = sorted(set(terms))
    if not unique:
        return
    con.executemany(
        "INSERT INTO catalog.input_generation "
        "(domain, scope_key, generation, changed_at) "
        "VALUES (?, ?, uuid(), CURRENT_TIMESTAMP) "
        "ON CONFLICT (domain, scope_key) DO UPDATE SET "
        "generation = excluded.generation, changed_at = excluded.changed_at",
        unique,
    )


def read_generation(con: Any, term: GenerationTerm) -> str | None:
    row = con.execute(
        "SELECT generation::VARCHAR FROM catalog.input_generation "
        "WHERE domain = ? AND scope_key = ?",
        list(term),
    ).fetchone()
    return str(row[0]) if row is not None else None


def feature_types_for_ids(con: Any, feature_ids: Iterable[Any]) -> dict[str, str]:
    """Return ``{feature_id: type_slug}`` with one set-based Arrow join."""
    ids = sorted({str(feature_id) for feature_id in feature_ids})
    if not ids:
        return {}
    import pyarrow as pa

    con.register("_generation_feature_ids", pa.table({"id": ids}))
    try:
        rows = con.execute(
            "SELECT f.id::VARCHAR, f.type_slug FROM curated.feature f "
            "JOIN _generation_feature_ids i ON f.id = CAST(i.id AS UUID)"
        ).fetchall()
    finally:
        con.unregister("_generation_feature_ids")
    return {str(feature_id): str(type_slug) for feature_id, type_slug in rows}


__all__ = [
    "Domain",
    "GenerationTerm",
    "bump_generations",
    "feature_term",
    "feature_types_for_ids",
    "observation_term",
    "read_generation",
    "relationship_term",
    "scenario_term",
    "scope_key",
]
