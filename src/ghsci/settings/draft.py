"""Forward-migration of stored project *drafts* across schema changes.

Drafts are permissive JSON (``projects.draft_config_json``) authored
incrementally, then strict-validated into a ``ProjectConfig`` at apply (and to
compute the freshness hash). When a config field is **renamed or removed**, an
older draft can carry a key the strict (``extra="forbid"``) model now rejects —
which silently turns the project "incomplete". This is NOT backward-compat
(running old + new in parallel); it is a one-time *forward* migration of stale
data, applied at the draft read boundary so existing projects self-heal (the
frontend re-saves the normalized draft on the next edit).

Keep this list tiny and only for genuine renames/removals.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import cast

from ghsci.settings.project_config import ProjectConfig

_log = logging.getLogger("ghsci.settings.draft")

# Top-level draft keys removed from ``ProjectConfig`` (rename/removal → drop).
# - ``accessibility``: the shared AccessibilityConfig section was removed; its
#   knobs are now per-indicator under ``indicators.overrides`` (modern defaults
#   apply when absent, so dropping it falls back to modern — acceptable).
_OBSOLETE_DRAFT_KEYS: frozenset[str] = frozenset({"accessibility"})

# ``StreetNetworkConfig`` used to expose the transport implementation as user
# intent. The canonical network pipeline now always acquires a PBF and passes
# the same filtered OSM elements through OSMnx, so these backend-selection and
# backend-specific tuning fields no longer exist in the strict public schema.
#
# Keep this an explicit allowlist: recursively dropping every unknown key would
# hide misspellings and make ``extra="forbid"`` ineffective.
_OBSOLETE_STREET_NETWORK_KEYS: frozenset[str] = frozenset(
    {
        "reader",
        "builder_backend",
        "fallback_to_legacy_on_compatibility_error",
        "overpass_date",
        "overpass_max_age_days",
        "edge_filter_overrides",
        "overpass_filter_override",
    }
)

# Every project now measures green space, so its on/off switch went: dropping a
# stored ``false`` is the intent of the change.
_OBSOLETE_GREEN_SPACE_KEYS: frozenset[str] = frozenset({"enabled"})

# ``indicators.disabled`` (a slug list) became ``indicators.display`` (a choice per
# published metric). Every draft the web app saved carries ``disabled: []``; a
# non-empty list named slugs, not metrics, so it is dropped and the metric
# follows its default until the project chooses again.
_OBSOLETE_INDICATORS_KEYS: frozenset[str] = frozenset({"disabled"})

# Urban heat's switch went the same way: every project measures it. The reviewed
# method's settings went with it: heat runs legacy's method, which has none of them.
_OBSOLETE_URBAN_HEAT_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "season",
        "season_start_month",
        "scale_m",
        "normalisation",
        "min_land_share",
    }
)

_OBSOLETE_SECTION_KEYS: tuple[tuple[str, frozenset[str]], ...] = (
    ("street_network", _OBSOLETE_STREET_NETWORK_KEYS),
    ("green_space", _OBSOLETE_GREEN_SPACE_KEYS),
    ("urban_heat", _OBSOLETE_URBAN_HEAT_KEYS),
    ("indicators", _OBSOLETE_INDICATORS_KEYS),
)

# The analysis-grid knobs moved from ``population`` to the top-level
# ``aggregation`` discriminated union (the lattice is a project-level choice,
# not a population-processing detail). Discriminator values kept the legacy
# ``grid_method`` strings, so the move is a pure key relocation: only the keys
# valid for the selected variant are carried, and only when non-None — an old
# draft legitimately holds ``grid_size_m: null`` (the deleted validator nulled
# it off-metric) where the new field is non-optional, and an orphan
# ``active_grid_name`` under a non-canonical method was carried-but-unused.
_LEGACY_POPULATION_GRID_KEYS: tuple[str, ...] = (
    "grid_method",
    "grid_size_m",
    "grid_crs",
    "active_grid_name",
)
_AGGREGATION_VARIANT_KEYS: dict[object, tuple[str, ...]] = {
    "metric_regular": ("grid_size_m", "grid_crs"),
    "canonical": ("active_grid_name",),
    "raster_pixels": (),
}


def _drop_obsolete_top_level(
    draft: dict[str, object],
) -> tuple[dict[str, object], bool]:
    present = _OBSOLETE_DRAFT_KEYS.intersection(draft)
    if not present:
        return draft, False
    return {k: v for k, v in draft.items() if k not in present}, True


def _drop_obsolete_section_keys(
    draft: dict[str, object],
) -> tuple[dict[str, object], bool]:
    updated: dict[str, object] | None = None
    for section, obsolete in _OBSOLETE_SECTION_KEYS:
        stored = draft.get(section)
        if not isinstance(stored, Mapping):
            continue
        present = obsolete.intersection(stored)
        if not present:
            continue
        if updated is None:
            updated = dict(draft)
        updated[section] = {k: v for k, v in stored.items() if k not in present}
    if updated is None:
        return draft, False
    return updated, True


def _migrate_population_grid(
    draft: dict[str, object],
) -> tuple[dict[str, object], bool]:
    population = draft.get("population")
    if not isinstance(population, Mapping):
        return draft, False
    legacy = {
        key: population[key]
        for key in _LEGACY_POPULATION_GRID_KEYS
        if key in population
    }
    if not legacy:
        return draft, False
    updated = dict(draft)
    updated["population"] = {
        k: v for k, v in population.items() if k not in _LEGACY_POPULATION_GRID_KEYS
    }
    if "aggregation" not in updated:
        method = legacy.get("grid_method")
        if method is None:
            method = "metric_regular"  # the old field's default
        aggregation: dict[str, object] = {"method": method}
        variant_keys = (
            _AGGREGATION_VARIANT_KEYS.get(method, ()) if isinstance(method, str) else ()
        )
        for key in variant_keys:
            if legacy.get(key) is not None:
                aggregation[key] = legacy[key]
        updated["aggregation"] = aggregation
    return updated, True


def _drop_worldpop_variant(
    draft: dict[str, object],
) -> tuple[dict[str, object], bool]:
    """WorldPop is one product now: its constrained estimates. A project that had
    chosen the other release moves to it at its next run."""
    path = ("sources", "population", "params", "fetch")
    fetch: object = draft
    for key in path:
        fetch = fetch.get(key) if isinstance(fetch, Mapping) else None
    if not isinstance(fetch, Mapping) or "variant" not in fetch:
        return draft, False
    # Copy each level on the way down, so the caller's draft is left alone.
    updated = dict(draft)
    level = updated
    for key in path:
        copied = dict(cast("Mapping[str, object]", level[key]))
        level[key] = copied
        level = copied
    del level["variant"]
    return updated, True


_MigrationStep = Callable[[dict[str, object]], tuple[dict[str, object], bool]]

_MIGRATIONS: tuple[tuple[str, _MigrationStep], ...] = (
    ("drop_obsolete_top_level", _drop_obsolete_top_level),
    ("drop_obsolete_section_keys", _drop_obsolete_section_keys),
    ("migrate_population_grid", _migrate_population_grid),
    ("drop_worldpop_variant", _drop_worldpop_variant),
)


def normalize_draft(draft: dict[str, object]) -> dict[str, object]:
    """Heal known obsolete shapes so an older draft validates again.

    Pure (never mutates ``draft`` or its nested section dicts in place): returns
    ``draft`` untouched when clean, or a new normalized dict when one or more
    named migration steps apply. Logs which steps fired so operators can see
    when legacy shapes have drained.

    Malformed sections and unknown keys are intentionally preserved for strict
    validation to report; this is a forward migration, not a general sanitizer.
    (A garbage legacy ``grid_method`` value flows through as a ``method`` the
    aggregation union's tag rejects — a loud failure, by design.)
    """
    current = draft
    applied: list[str] = []
    for name, step in _MIGRATIONS:
        current, changed = step(current)
        if changed:
            applied.append(name)
    if applied:
        _log.debug("normalized legacy project draft via steps=%s", ",".join(applied))
    return current


def project_config_from_stored_json(config_json: str) -> ProjectConfig:
    """Validate persisted config JSON after applying forward migrations.

    Snapshots and queued jobs are immutable audit records, so their stored bytes
    are never rewritten. Reading them through this boundary nevertheless lets a
    workflow created on the previous application version resume after deploy.
    External JSON/YAML imports deliberately do not use this helper and remain
    strict against obsolete fields.
    """
    raw: object = json.loads(config_json)
    if isinstance(raw, dict):
        return ProjectConfig.model_validate(normalize_draft(raw))
    return ProjectConfig.model_validate(raw)
