"""Scoped generation tokens for constant-time indicator input identity.

Tiny metadata. Writers bump a scope inside the same transaction as the canonical
mutation it describes; readers compose the tokens into version vectors. A missing
generation deliberately reads as ``None`` so a database that predates the table
falls back to legacy row digests.

The scope-key FORMAT is shared with the DuckDB adapter and must stay byte-exact —
a key written in one format is never found by a lookup in the other — so it lives
in ``ghsci.storage.input_generation`` and both adapters import it rather than
each spelling out ``json.dumps(..., separators=(",", ":"))``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.storage.ids import ProjectId
from ghsci.storage.input_generation import (
    Domain,
    GenerationTerm,
    feature_term,
    observation_term,
    relationship_term,
    scenario_term,
    scope_key,
)

__all__ = [
    "Domain",
    "GenerationTerm",
    "bump_generations",
    "feature_term",
    "observation_term",
    "read_generation",
    "relationship_term",
    "scenario_term",
    "scope_key",
]


def bump_generations(
    conn: Any, project_id: ProjectId, terms: Iterable[GenerationTerm]
) -> None:
    """Give each distinct scope a fresh token, in the caller's transaction.

    `gen_random_uuid()` rather than a UUIDv7: this is a change TOKEN compared for
    equality, never a key inserted into an index, so time-ordering buys nothing
    and would leak when the underlying data last changed.
    """
    unique = sorted(set(terms))
    if not unique:
        return
    conn.cursor().executemany(
        "INSERT INTO input_generation (project_id, domain, scope_key, generation, "
        "changed_at) VALUES (%s, %s, %s, gen_random_uuid(), CURRENT_TIMESTAMP) "
        "ON CONFLICT (project_id, domain, scope_key) DO UPDATE SET "
        "generation = EXCLUDED.generation, changed_at = EXCLUDED.changed_at",
        [(project_id, domain, key) for domain, key in unique],
    )


def read_generation(
    conn: Any, project_id: ProjectId, term: GenerationTerm
) -> str | None:
    row = conn.execute(
        "SELECT generation::text FROM input_generation "
        "WHERE project_id = %s AND domain = %s AND scope_key = %s",
        (project_id, *term),
    ).fetchone()
    return None if row is None else str(row[0])
