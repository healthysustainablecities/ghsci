"""The sweep's base config and its named variants.

**The base is derived, never transcribed.** The config a beta tester actually
gets is ``defaultProjectDraft()`` in
``svelte/src/lib/stores/project/defaults.ts``, and that file says outright that
its values are "Backend defaults mirrored once". So the authoritative copy is
already here in Python: construct ``ProjectConfig`` with only the fields that
have no default and let ``StreetNetworkConfig()``, ``SamplePointsConfig()``,
``IndicatorSettings()``, ``PoiConfig()`` fill themselves in. Nothing is copied
from the TypeScript, so nothing can drift from it.

Two things this base deliberately does NOT do:

- **It is not built on ``las_palmas_example_config()``.** That is a frozen-study
  reproduction: a ``RegionFromFile`` with no place pin, ``buffer_m=5000``,
  ``metric_crs=EPSG:5635`` (Canary Islands), an ``overpass_date`` pinned to 2023
  and bundled Mode-A source paths. Mutating axes off it would analyse every
  corpus city in a Canary Islands projection against a 2023 extract. Its
  codename is also the built-in-example reconcile key.
- **It does not pin ``overpass_date``.** With it unset and
  ``overpass_max_age_days=30``, the resolver already derives a deterministic
  epoch-anchored cache-window token. Setting it instead switches osmnx to an
  *attic* query, which is slow by its own admission and the first thing public
  Overpass rate-limits.

Variants are built by constructing the real settings models, so their
cross-field rules (``Threshold`` requires a value when enabled;
``PopulationConfig`` constrains ``grid_method``) are enforced by the config
layer rather than re-encoded here as a second, weaker copy.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ghsci.settings.project_config import CountryReference, ProjectConfig
from ghsci.settings.region import RegionFromPlace
from ghsci.settings.sources import ProjectSources
from ghsci.testing.factories import make_osm_source, make_population_source
from tests.sweep.models import CorpusRegion

SWEEP_TARGET_YEAR = 2026
"""Matches the frontend's new-project default. ``target_year`` has no model
default — it is one of the five fields a caller must supply."""

POPULATION_PRESET = "ghsl_ghs_pop_r2023a"
"""The frontend's default population source. The preset's own
``default_params`` already carry ``{"fetch": {"provider": "ghsl"}}``, so the
selection needs no params of its own — auto-fetch, no file to stage."""


def sweep_base(region: CorpusRegion, *, variant: str) -> ProjectConfig:
    """The baseline config for one corpus region.

    Every processing section is left to its model default, which is the whole
    point: that is what a tester's project looks like.
    """
    return ProjectConfig(
        name=f"Sweep {region.key} ({variant})",
        codename=case_codename(region.key, variant),
        region=RegionFromPlace(
            query=region.query,
            country_code=region.country_code,
            osm_type=region.osm_type,
            osm_id=region.osm_id,
        ),
        target_year=SWEEP_TARGET_YEAR,
        country=CountryReference(code=region.country_code),
        sources=ProjectSources(
            # Reused rather than rebuilt: `make_osm_source` already produces the
            # Mode B download selection (no PBF to stage) carrying the generic
            # OSM metadata constant the resolver fallback and the UI both use.
            osm=make_osm_source(),
            population=make_population_source(preset=POPULATION_PRESET, params={}),
        ),
    )


def case_codename(region_key: str, variant: str) -> str:
    """A codename unique per case.

    Never reuse ``las-palmas-example``: it is the built-in-example reconcile
    key, and a deployment that seeds fixtures would overwrite the draft and can
    call ``reset_project`` on drift. Codenames are also UNIQUE in the DB and are
    silently uniquified on collision, so a per-case one keeps the read-back
    honest.
    """
    return f"sweep-{region_key}-{variant}".replace("_", "-").lower()


#: variant name -> config transform. ``baseline`` is the identity: it is the
#: path every tester takes, and step 2 of the build order only needs that one.
VARIANTS: dict[str, Callable[[ProjectConfig], ProjectConfig]] = {
    "baseline": lambda config: config,
}


def build_config(region: CorpusRegion, variant: str) -> dict[str, Any]:
    """The draft body for one case, as JSON-ready dict."""
    if variant not in VARIANTS:
        raise KeyError(f"unknown variant {variant!r}; known: {sorted(VARIANTS)}")
    config = VARIANTS[variant](sweep_base(region, variant=variant))
    return config.model_dump(mode="json", by_alias=True)
