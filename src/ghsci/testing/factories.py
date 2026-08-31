"""Pydantic factory functions for tests.

The config + source builders (``make_project_config`` / ``make_project_sources``
/ ``make_osm_source`` / ``make_population_source``) are the single authoritative
way to build a valid ``ProjectConfig`` and its mandatory sources in tests,
without touching the DB, the network, or any I/O — kernel tests must run in
≤ 100 ms each.
"""

from __future__ import annotations

from typing import Any

from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    RegionFromBounds,
    SourceSelection,
)
from ghsci.settings.metadata import OSM_DATASET_METADATA
from ghsci.settings.population import PopulationConfig

# ---------------------------------------------------------------------------
# Project-config builders (Test Data Builder pattern).
#
# The single authoritative way to build a valid ``ProjectConfig`` in tests.
# It fills EVERY mandatory source with valid defaults, so when a source becomes
# mandatory (most do), tests built on this factory keep working — the only edit
# is one line here. No test should hand-inline a full ``ProjectConfig`` with
# hardcoded sources.
# ---------------------------------------------------------------------------

# OSM provenance is fixed and universal; preset-less sources must carry metadata
# (``SourceSelection`` validator), so the factory always attaches the canonical
# constant — the same one the resolver fallback uses (and the UI mirrors).
OSM_TEST_METADATA = OSM_DATASET_METADATA


def make_osm_source(**overrides: Any) -> SourceSelection:
    """A valid OSM ``SourceSelection`` (Mode B download by default, no PBF file
    needed). ``**overrides`` shallow-merge over the defaults."""
    defaults: dict[str, Any] = {
        "loader": "osm_loader",
        "preset": None,
        "metadata": OSM_TEST_METADATA,
        "params": {"osm_extract_source": "Geofabrik"},
    }
    return SourceSelection(**{**defaults, **overrides})


def make_population_source(**overrides: Any) -> SourceSelection:
    """A valid population ``SourceSelection`` (raster). Default params carry a
    placeholder ``source_path`` so the config is apply-valid; override with a
    real raster path for tests that actually run the loader."""
    defaults: dict[str, Any] = {
        "loader": "raster_grid_loader",
        "preset": "ghs_pop_2023a",
        "params": {"source_path": "pop.tif", "validate_as_cog": False},
    }
    return SourceSelection(**{**defaults, **overrides})


def make_project_sources(
    *,
    population: SourceSelection | None = None,
    osm: SourceSelection | None = None,
    gtfs: list[SourceSelection] | None = None,
    **overrides: Any,
) -> ProjectSources:
    """``ProjectSources`` with all mandatory sources filled. Pass a source to
    override its default; ``**overrides`` covers any other field (e.g. ``gtfs``,
    ``custom_data``). (Processing config — ``street_network`` and the
    accessibility-pipeline sections ``sample_points`` / ``accessibility`` /
    ``poi`` — lives on ``ProjectConfig``, not here; pass it to
    ``make_project_config``.)"""
    defaults: dict[str, Any] = {
        "population": population or make_population_source(),
        "osm": osm or make_osm_source(),
        "gtfs": gtfs if gtfs is not None else [],
    }
    return ProjectSources(**{**defaults, **overrides})


def make_project_config(
    *,
    region: Any | None = None,
    buffer_m: float = 0.0,
    population: SourceSelection | None = None,
    population_config: PopulationConfig | None = None,
    osm: SourceSelection | None = None,
    gtfs: list[SourceSelection] | None = None,
    sources: ProjectSources | None = None,
    **overrides: Any,
) -> ProjectConfig:
    """A complete, apply-valid ``ProjectConfig`` for tests.

    Defaults: a ``bounds`` region (no place-pin, so it passes apply
    validation), a raster population source, and a Mode-B OSM source with
    provenance metadata. Override the region, individual sources, or population
    processing config via the keyword args, hand a fully-built ``sources`` to
    replace the bundle, or pass any other top-level field through ``**overrides``.

    ``buffer_m`` sets ``region.buffer_m`` (the acquisition buffer). It is a
    **test seam**: the shipped product default is 1600 m, but synthetic fixtures
    use tiny bboxes a 1600 m buffer would balloon (changing counts / slowing
    runs), so the factory defaults it to 0. Tests exercising the buffer pass
    ``buffer_m=1600`` explicitly.

    This is the *only* place mandatory sources are enumerated for tests — adding
    a future mandatory source is a one-line change to ``make_project_sources``.
    """
    if sources is None:
        sources = make_project_sources(population=population, osm=osm, gtfs=gtfs)
    region_obj = (region or RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5))).model_copy(
        update={"buffer_m": buffer_m}
    )
    defaults: dict[str, Any] = {
        "name": "test-project",
        "codename": "test",
        "region": region_obj,
        "metric_crs": CRSReference(id="EPSG:32633"),
        "target_year": 2024,
        "country": CountryReference(code="ES"),
        "sources": sources,
        "population": population_config or PopulationConfig(),
    }
    return ProjectConfig(**{**defaults, **overrides})
