"""Declarative tag-match grammar for ``PoiLoader`` (M8 slice 3).

Per ``docs/architecture/M8_PLAN.md`` "Two-layer POI taxonomy":
Layer 2 destination rules are written in YAML with declarative
operators that are Pydantic-validated at load time. NO Lua /
Python scripting hooks — audit-diffability + reproducibility
across cities require the rules be plain data the runner can
type-check. (Industry precedent: Pelias categories,
OpenPOIService categories.yml, OpenMapTiles class.sql, Mapbox
Streets v8 class field — all declarative.)

The grammar (a discriminated union of expression types):

- ``tag_eq``: ``{key, value}`` → ``tags[key] == value``
- ``tag_in``: ``{key, values: [list]}`` → ``tags[key] IN values``
- ``tag_present``: ``{key}`` → ``key IN tags``
- ``tag_matches``: ``{key, pattern}`` → ``re.fullmatch(pattern, tags[key])`` (small escape hatch for stable regex needs; reproducibility-friendly)
- ``and_``: ``{type: "and", clauses: [...]}`` → conjunction
- ``or_``: ``{type: "or", clauses: [...]}`` → disjunction
- ``not_``: ``{type: "not", clause: ...}`` → negation
- ``select_preset``: ``{preset_id}`` → resolve via vendored Layer 1; reuses the iD preset's tag predicate

The loader runs each rule by translating the expression to a
DuckDB SQL clause; ``MatchExpression.to_sql_clause(table_alias)``
produces the predicate against an OSM-tags-as-MAP-column.
``MatchExpression.matches(tags_dict)`` evaluates the same logic
in Python (used by tests and the operator-CSV custom_destinations
path that doesn't go through DuckDB).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _BaseExpr(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TagEq(_BaseExpr):
    """``tags[key] == value`` (string equality)."""

    type: Literal["tag_eq"] = "tag_eq"
    key: str
    value: str

    def matches(self, tags: dict[str, Any]) -> bool:
        return tags.get(self.key) == self.value

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        return f"{alias}.tags[?] = ?", [self.key, self.value]


class TagIn(_BaseExpr):
    """``tags[key] IN [values...]``."""

    type: Literal["tag_in"] = "tag_in"
    key: str
    values: list[str]

    def matches(self, tags: dict[str, Any]) -> bool:
        return tags.get(self.key) in self.values

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        placeholders = ",".join(["?"] * len(self.values))
        return (
            f"{alias}.tags[?] IN ({placeholders})",
            [self.key, *self.values],
        )


class TagPresent(_BaseExpr):
    """``key IN tags`` (presence check, value-agnostic)."""

    type: Literal["tag_present"] = "tag_present"
    key: str

    def matches(self, tags: dict[str, Any]) -> bool:
        return self.key in tags and tags[self.key] is not None

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        return f"{alias}.tags[?] IS NOT NULL", [self.key]


class TagNotIn(_BaseExpr):
    """``tags.get(key) NOT IN values`` (with NULL counting as "not in" —
    matches the SQL semantics used in the GHSCI v0 public-access
    cascade where ``"amenity" IS NULL OR "amenity" NOT IN (...)`` is
    written as a single conjunctive clause). The "or NULL" branch is
    folded in here so YAML rules don't have to spell it out — the
    overwhelmingly common reading of "this tag must NOT be one of
    these values" includes the absent-tag case."""

    type: Literal["tag_not_in"] = "tag_not_in"
    key: str
    values: list[str]

    def matches(self, tags: dict[str, Any]) -> bool:
        v = tags.get(self.key)
        return v is None or v not in self.values

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        placeholders = ",".join(["?"] * len(self.values))
        return (
            f"({alias}.tags[?] IS NULL OR {alias}.tags[?] NOT IN ({placeholders}))",
            [self.key, self.key, *self.values],
        )


class TagNotPresent(_BaseExpr):
    """``key NOT IN tags`` (absence check). Cleaner YAML for "the
    feature must NOT carry this tag at all" than nesting ``Not(TagPresent)``."""

    type: Literal["tag_not_present"] = "tag_not_present"
    key: str

    def matches(self, tags: dict[str, Any]) -> bool:
        return self.key not in tags or tags[self.key] is None

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        return f"{alias}.tags[?] IS NULL", [self.key]


class TagMatches(_BaseExpr):
    """``re.fullmatch(pattern, tags[key])``. Small escape hatch
    for stable regex needs (e.g. matching a family of related
    tag values like ``shop=^(supermarket|hypermarket)$``). Pure
    Python at evaluation time; the SQL translation falls back
    to a regex via DuckDB ``regexp_full_match``."""

    type: Literal["tag_matches"] = "tag_matches"
    key: str
    pattern: str

    def matches(self, tags: dict[str, Any]) -> bool:
        value = tags.get(self.key)
        if value is None:
            return False
        return re.fullmatch(self.pattern, str(value)) is not None

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        # DuckDB's regexp_full_match anchors implicitly.
        return (
            f"regexp_full_match({alias}.tags[?], ?)",
            [self.key, self.pattern],
        )


class SelectPreset(_BaseExpr):
    """Reuse a vendored iD-tagging-schema preset's tag predicate
    by id (e.g. ``"amenity/school"``). The preset is resolved at
    YAML-load time against the vendored Layer 1; the resulting
    tag predicate is substituted in. Operators write
    ``select_preset: amenity/school`` instead of restating the
    preset's tag rules."""

    type: Literal["select_preset"] = "select_preset"
    preset_id: str

    def matches(self, tags: dict[str, Any]) -> bool:
        raise NotImplementedError(
            "SelectPreset must be resolved via PresetRegistry "
            "before evaluation; call .resolve() at config-load."
        )

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        raise NotImplementedError(
            "SelectPreset must be resolved via PresetRegistry "
            "before SQL translation; call .resolve() at config-load."
        )


class And(_BaseExpr):
    """Conjunction over a list of clauses."""

    type: Literal["and"] = "and"
    clauses: list[MatchExpression]

    def matches(self, tags: dict[str, Any]) -> bool:
        return all(c.matches(tags) for c in self.clauses)

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        if not self.clauses:
            return "TRUE", []
        parts: list[str] = []
        binds: list[Any] = []
        for c in self.clauses:
            sql, b = c.to_sql_clause(alias)
            parts.append(f"({sql})")
            binds.extend(b)
        return " AND ".join(parts), binds


class Or(_BaseExpr):
    """Disjunction over a list of clauses."""

    type: Literal["or"] = "or"
    clauses: list[MatchExpression]

    def matches(self, tags: dict[str, Any]) -> bool:
        return any(c.matches(tags) for c in self.clauses)

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        if not self.clauses:
            return "FALSE", []
        parts: list[str] = []
        binds: list[Any] = []
        for c in self.clauses:
            sql, b = c.to_sql_clause(alias)
            parts.append(f"({sql})")
            binds.extend(b)
        return " OR ".join(parts), binds


class Not(_BaseExpr):
    """Negation of a single clause."""

    type: Literal["not"] = "not"
    clause: MatchExpression

    def matches(self, tags: dict[str, Any]) -> bool:
        return not self.clause.matches(tags)

    def to_sql_clause(self, alias: str) -> tuple[str, list[Any]]:
        sql, binds = self.clause.to_sql_clause(alias)
        return f"NOT ({sql})", binds


# Discriminated union — Pydantic dispatches on the ``type``
# literal at validation time so YAML rules like
# ``{type: "and", clauses: [...]}`` parse into the right class.
MatchExpression = Annotated[
    TagEq
    | TagIn
    | TagPresent
    | TagMatches
    | TagNotIn
    | TagNotPresent
    | SelectPreset
    | And
    | Or
    | Not,
    Field(discriminator="type"),
]


# Required for the recursive ``And.clauses`` / ``Or.clauses`` /
# ``Not.clause`` self-references.
And.model_rebuild()
Or.model_rebuild()
Not.model_rebuild()


__all__ = [
    "And",
    "MatchExpression",
    "Not",
    "Or",
    "SelectPreset",
    "TagEq",
    "TagIn",
    "TagMatches",
    "TagNotIn",
    "TagNotPresent",
    "TagPresent",
]
