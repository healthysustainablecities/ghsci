"""How a generation scope is NAMED — shared by every storage adapter.

Split out of ``storage.duckdb.input_generation`` when the Postgres adapter
needed the same names: a scope key written in one format is simply never found
by a lookup in another, so the format cannot live inside one adapter while a
second one reimplements it. The adapters keep their own bump/read, which are
engine-specific; only the vocabulary is here.
"""

from __future__ import annotations

import json
from typing import Any, Literal

Domain = Literal["feature", "observation", "relationship", "scenario"]
GenerationTerm = tuple[Domain, str]

__all__ = [
    "Domain",
    "GenerationTerm",
    "feature_term",
    "observation_term",
    "relationship_term",
    "scenario_term",
    "scope_key",
]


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
