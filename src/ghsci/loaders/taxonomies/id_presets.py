"""Vendored ``openstreetmap/id-tagging-schema`` loader (M8 slice 3
Layer 1).

Per ``docs/architecture/M8_PLAN.md`` "Two-layer POI taxonomy":
Layer 1 is the OSM-native preset library used by iD, Rapid,
Vespucci, StreetComplete (~1,000+ presets, ISC license,
machine-readable JSON, weekly community updates). We **vendor** a
pinned upstream release under
``src/ghsci/loaders/data/taxonomies/id_presets/<release>/`` —
NOT runtime-fetched. Schedule the *update* via PR-based release
bumps (humans review the diff); never the *load*.

Reproducibility: the loaded preset version is recorded in
``PresetRegistry.version`` and threaded into every curated POI's
lineage_json so two cities computed under different upstream
preset releases are visibly distinguishable in the result row.

A vendored release is a directory containing:
- ``presets_version.txt`` — the upstream release tag (one line).
- ``presets/<category>/<id>.json`` — the iD preset JSON files
  (mirrors the upstream layout).

The loader walks the ``presets/`` tree and indexes by preset id
(``<category>/<id>``). For slice 3 the preset's tag predicate is
extracted from its ``tags`` dict (e.g. ``{"amenity": "school"}``
→ ``And([TagEq("amenity", "school")])``); upstream's match
syntax is more elaborate (``addTags``, ``aliases``,
``terms``) but slice 3 only consumes the ``tags`` predicate
(other fields land when v1.x needs them).
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ghsci.loaders.taxonomies.match_expression import (
    And,
    MatchExpression,
    Not,
    Or,
    SelectPreset,
    TagEq,
)


class PresetEntry(BaseModel):
    """One vendored preset, indexed by ``preset_id``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset_id: str  # e.g. "amenity/school"
    name: str  # human-readable label
    tags: dict[str, str]  # the OSM tag predicate
    geometry: list[str]  # ["point", "area", "line"]


class PresetRegistry(BaseModel):
    """Loaded vendored Layer 1.

    ``version`` is the upstream release tag (from
    ``presets_version.txt``); recorded on every curated POI so
    two cities computed under different preset releases stay
    distinguishable in the indicator result.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    version: str
    presets: dict[str, PresetEntry]

    def get(self, preset_id: str) -> PresetEntry:
        """Look up a preset by id; raise ``KeyError`` with a clear
        message if absent. The error wording mentions vendoring so
        operators land on the right doc when their YAML references
        a preset id the vendored release doesn't carry."""
        try:
            return self.presets[preset_id]
        except KeyError:
            raise KeyError(
                f"PresetRegistry: preset {preset_id!r} not found in "
                f"vendored release {self.version!r}. Either fix the "
                f"id (run-time-introspect via PresetRegistry.presets) "
                f"or bump the vendored release to one that includes "
                "the preset."
            ) from None

    def resolve(self, expr: MatchExpression) -> MatchExpression:
        """Walk a MatchExpression and substitute every
        ``SelectPreset`` with the preset's tag predicate. Idempotent
        — running ``resolve()`` on an already-resolved expression
        returns the same expression.

        After ``resolve()``, the expression is safe to evaluate via
        ``.matches(tags)`` and to translate via ``.to_sql_clause()``.
        """
        if isinstance(expr, SelectPreset):
            entry = self.get(expr.preset_id)
            return _preset_tags_to_expression(entry.tags)
        if isinstance(expr, And):
            return And(clauses=[self.resolve(c) for c in expr.clauses])
        if isinstance(expr, Or):
            return Or(clauses=[self.resolve(c) for c in expr.clauses])
        if isinstance(expr, Not):
            return Not(clause=self.resolve(expr.clause))
        # TagEq / TagIn / TagPresent / TagMatches — leaf, unchanged.
        return expr


def _preset_tags_to_expression(tags: dict[str, str]) -> MatchExpression:
    """Turn a preset's ``tags`` dict into a MatchExpression.

    iD presets carry tags as a dict where values may be ``"*"``
    (wildcard, meaning the key must be present) or a literal value
    (must equal). Multi-key dicts are conjunctions.
    """
    clauses: list[MatchExpression] = []
    for key, value in tags.items():
        if value == "*":
            from ghsci.loaders.taxonomies.match_expression import TagPresent

            clauses.append(TagPresent(key=key))
        else:
            clauses.append(TagEq(key=key, value=value))
    if len(clauses) == 1:
        return clauses[0]
    return And(clauses=clauses)


def load_preset_registry(release_dir: Path) -> PresetRegistry:
    """Load a vendored release into a ``PresetRegistry``.

    ``release_dir`` is a directory containing ``presets_version.txt``
    + a ``presets/`` subdirectory. The walk is non-recursive on the
    expected ``presets/<category>/<id>.json`` layout — invalid
    layouts raise ``FileNotFoundError`` / ``ValueError`` loud.
    """
    if not release_dir.is_dir():
        raise FileNotFoundError(
            f"PresetRegistry: vendored release dir {release_dir!s} not "
            "found. Vendor a release per "
            "src/ghsci/loaders/data/taxonomies/id_presets/README.md "
            "(or omit Layer 1 use entirely from your destinations YAML)."
        )

    version_file = release_dir / "presets_version.txt"
    if not version_file.is_file():
        raise FileNotFoundError(
            f"PresetRegistry: missing {version_file!s} — vendoring is incomplete."
        )
    version = version_file.read_text(encoding="utf-8").strip()

    presets_dir = release_dir / "presets"
    if not presets_dir.is_dir():
        raise FileNotFoundError(
            f"PresetRegistry: missing {presets_dir!s}/ subdirectory."
        )

    presets: dict[str, PresetEntry] = {}
    for category_dir in sorted(p for p in presets_dir.iterdir() if p.is_dir()):
        category = category_dir.name
        for preset_file in sorted(category_dir.glob("*.json")):
            preset_id = f"{category}/{preset_file.stem}"
            try:
                raw = json.loads(preset_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"PresetRegistry: invalid JSON in {preset_file!s}: {exc}"
                ) from exc
            tags = raw.get("tags", {})
            if not isinstance(tags, dict) or not tags:
                # Skip presets without a tag predicate (some upstream
                # categories are pure UI groupings).
                continue
            geometry = raw.get("geometry", ["point"])
            entry = PresetEntry(
                preset_id=preset_id,
                name=raw.get("name", preset_id),
                tags={str(k): str(v) for k, v in tags.items()},
                geometry=list(geometry),
            )
            presets[preset_id] = entry

    return PresetRegistry(version=version, presets=presets)


__all__ = [
    "PresetEntry",
    "PresetRegistry",
    "load_preset_registry",
]
