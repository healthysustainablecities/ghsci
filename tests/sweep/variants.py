"""The sweep's base config and its named variants.

**The base is the backend defaults: the Custom grid.** Projects created in the app
start on Standard since 2026-12-23 (``applyGrid`` in the file below), a path this
sweep does not run.

**The base is derived, never transcribed.** Before that grid is applied, the
config a beta tester gets is ``defaultProjectDraft()`` in
``svelte/src/lib/stores/project/defaults.ts``, and that file says outright that
its values are "Backend defaults mirrored once". So the authoritative copy is
already here in Python: construct ``ProjectConfig`` with only the fields that
have no default and let ``StreetNetworkConfig()``, ``SamplePointsConfig()``,
``IndicatorSettings()``, ``PoiConfig()`` fill themselves in. Nothing is copied
from the TypeScript, so nothing can drift from it.

Two things this base deliberately does NOT do:

- **It is not built on ``las_palmas_template()``.** That example pins a
  Las Palmas boundary, 1600 m buffer, metric CRS, population and transit inputs.
  Mutating axes off it would analyse every corpus city in a Canary Islands CRS.
- **It uses the canonical PBF-to-OSMnx network path.** Each corpus region
  resolves a containing PBF from its configured OSM source.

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
    point: that is what a tester's project on Custom looks like.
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
            osm=(
                make_osm_source(
                    params={"osm_extract_source": region.osm_extract_source}
                )
                if region.osm_extract_source
                else make_osm_source()
            ),
            population=make_population_source(preset=POPULATION_PRESET, params={}),
        ),
    )


def case_codename(region_key: str, variant: str) -> str:
    """A codename unique per case.

    Codenames are UNIQUE per owner in the DB and are silently uniquified on
    collision, so a per-case one keeps the read-back honest — a case that
    collided would assert against a project the suffix renamed out from under
    it. (``las-palmas`` is always taken: the server seeds and reconciles the
    built-in example fixture under it on every boot, the sweep's included.)
    """
    return f"sweep-{region_key}-{variant}".replace("_", "-").lower()


#: variant name -> config transform. ``baseline`` is the identity: it is the
#: path every tester takes, and step 2 of the build order only needs that one.
VARIANTS: dict[str, Callable[[ProjectConfig], ProjectConfig]] = {
    "baseline": lambda config: config,
}


def build_config(
    region: CorpusRegion,
    variant: str,
    *,
    methodology: str | None = None,
    grid_size_m: float | None = None,
) -> dict[str, Any]:
    """The draft body for one case, as JSON-ready dict.

    ``methodology`` overrides ``ProjectConfig.methodology`` and is deliberately
    NOT part of the variant: a variant changes the case key, and therefore the
    project, and therefore every feature id — which would leave two arms with
    nothing to align on. Keeping it a plain override runs both arms against the
    SAME project, so a v0→v1 comparison is a comparison of methodologies rather
    than of two unrelated ingests.
    """
    if variant not in VARIANTS:
        raise KeyError(f"unknown variant {variant!r}; known: {sorted(VARIANTS)}")
    config = VARIANTS[variant](sweep_base(region, variant=variant))
    if methodology is not None:
        config = config.model_copy(update={"methodology": methodology})
    if grid_size_m is not None:
        # Resolution sensitivity: the analysis grain is a methodology choice in
        # its own right, and the review asked how much the published figures
        # depend on it. Changing it re-tessellates the region, so the CELLS are
        # different features and no per-cell delta exists — the region-grain
        # figures are the comparable quantity.
        config = config.model_copy(
            update={
                "population": config.population.model_copy(
                    update={"grid_size_m": grid_size_m}
                )
            }
        )
    return config.model_dump(mode="json", by_alias=True)
