"""Las Palmas parity harness fixtures.

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md`` §1+§4:

- The legacy reference checkout lives at
  ``/Users/rschifan/Desktop/projects/ghsci-example/``.
- All inputs (OSM PBF, GHS-POP raster, GTFS feed, region GeoJSON)
  are under ``global-indicators/process/data/.../Example/``.
- All outputs (CSV + GPKG layers) are under
  ``example_ES_Las_Palmas_2023/``.

These fixtures provide:
1. ``ghsci_example_root`` — the checkout root (skips tests if
   missing, so the parity suite never breaks CI on a fresh dev
   machine).
2. ``las_palmas_inputs`` — paths to every input file, validated
   to exist.
3. Loaders for each legacy reference output — ``load_legacy_*``
   helpers that return pandas DataFrames keyed for comparison.

Tests use these by depending on the named fixtures — no global
state, no module-level imports of the legacy data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

_GHSCI_EXAMPLE_ROOT = Path("/Users/rschifan/Desktop/projects/ghsci-example")


@dataclass(frozen=True)
class LasPalmasInputs:
    """Resolved paths to every input the v2 pipeline needs.

    All paths are absolute and validated by the fixture (the test
    body can ``Path.exists()`` again, but the fixture failed
    early if anything is missing).
    """

    region_geojson: Path
    osm_pbf: Path
    population_raster_dir: Path
    population_raster_tif: Path
    gtfs_zip: Path
    urban_region_gpkg: Path

    @property
    def bbox_epsg4326(self) -> tuple[float, float, float, float]:
        """Las Palmas de Gran Canaria bounding box in WGS84.
        Hand-computed from the region GeoJSON; cached here so the
        v2 ProjectConfig build doesn't have to re-read the file."""
        # Approximate bbox of Las Palmas de Gran Canaria municipality
        # (Canary Islands, Spain). Confirmed against the legacy
        # processing log + region GeoJSON envelope.
        return (-15.473, 27.998, -15.331, 28.196)


@dataclass(frozen=True)
class LasPalmasReferenceOutputs:
    """Resolved paths to every legacy reference output v2 must
    match (within tolerance)."""

    output_dir: Path
    indicators_region_csv: Path
    indicators_grid_csv: Path
    buffer_gpkg: Path  # 12 layers of intermediate + per-SP results
    runtime_parameters_yml: Path
    processing_log_txt: Path


@pytest.fixture(scope="session")
def ghsci_example_root() -> Path:
    """Root of the legacy reference checkout. Skips the test
    session if not present (parity suite is opt-in)."""
    if not _GHSCI_EXAMPLE_ROOT.exists():
        pytest.skip(
            f"Las Palmas parity suite requires the ghsci-example "
            f"checkout at {_GHSCI_EXAMPLE_ROOT!s}. See "
            "docs/architecture/M10_LEGACY_PARITY_PLAN.md §1.",
            allow_module_level=True,
        )
    return _GHSCI_EXAMPLE_ROOT


@pytest.fixture(scope="session")
def las_palmas_inputs(ghsci_example_root: Path) -> LasPalmasInputs:
    """Resolve + validate every input the v2 pipeline needs."""
    data_root = ghsci_example_root / "global-indicators" / "process" / "data"
    pop_dir = (
        data_root
        / "population_grids"
        / "Example"
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17"
    )
    inputs = LasPalmasInputs(
        region_geojson=(
            data_root
            / "region_boundaries"
            / "Example"
            / "Las Palmas de Gran Canaria - Centro Nacional de Información Geográfica - WGS84 - EPSG4326.geojson"
        ),
        osm_pbf=(
            data_root
            / "OpenStreetMap"
            / "Example"
            / "example_las_palmas_2023_osm_20230221.pbf"
        ),
        population_raster_dir=pop_dir,
        population_raster_tif=pop_dir
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif",
        gtfs_zip=(
            data_root
            / "transit_feeds"
            / "Example"
            / "gtfs_es_las_palmas_de_gran_canaria_guaguas_20230222.zip"
        ),
        urban_region_gpkg=(
            data_root
            / "urban_regions"
            / "Example"
            / "Las Palmas de Gran Canaria - GHS_STAT_UCDB2015MT_GLOBE_R2019A_V1_2.gpkg"
        ),
    )
    missing = [
        p
        for p in (
            inputs.region_geojson,
            inputs.osm_pbf,
            inputs.population_raster_tif,
            inputs.gtfs_zip,
            inputs.urban_region_gpkg,
        )
        if not p.exists()
    ]
    if missing:
        pytest.skip(
            "Las Palmas parity suite missing required inputs:\n  - "
            + "\n  - ".join(str(p) for p in missing)
        )
    return inputs


@pytest.fixture(scope="session")
def las_palmas_reference(ghsci_example_root: Path) -> LasPalmasReferenceOutputs:
    """Resolve + validate every legacy reference output."""
    out_dir = ghsci_example_root / "example_ES_Las_Palmas_2023"
    refs = LasPalmasReferenceOutputs(
        output_dir=out_dir,
        indicators_region_csv=(
            out_dir / "example_ES_Las_Palmas_2023_indicators_region.csv"
        ),
        indicators_grid_csv=(
            out_dir / "example_ES_Las_Palmas_2023_indicators_100m_2020.csv"
        ),
        buffer_gpkg=(out_dir / "example_ES_Las_Palmas_2023_1600m_buffer.gpkg"),
        runtime_parameters_yml=(out_dir / "_parameters_2026-03-31_1655.yml"),
        processing_log_txt=(
            out_dir
            / "__Las Palmas de Gran Canaria__example_ES_Las_Palmas_2023_processing_log.txt"
        ),
    )
    missing = [
        p
        for p in (
            refs.indicators_region_csv,
            refs.indicators_grid_csv,
            refs.buffer_gpkg,
        )
        if not p.exists()
    ]
    if missing:
        pytest.skip(
            "Las Palmas parity suite missing reference outputs:\n  - "
            + "\n  - ".join(str(p) for p in missing)
        )
    return refs


# ---- Reference output loaders -----------------------------------


def load_legacy_sample_points(reference: LasPalmasReferenceOutputs) -> Any:
    """Read the legacy ``indicators_sample_points`` GPKG layer
    into a pandas DataFrame keyed by ``point_id``.

    33,613 rows × 25 columns covering every per-sample-point
    indicator legacy emitted (sp_access_*_score binary; sp_local_nh_*
    densities; sp_daily_living_score sum-of-3; sp_walkability_index
    within-city z-sum). This is the gold standard for Family 1 +
    Family 2 + Family 3 parity.
    """
    import geopandas as gpd

    gdf = gpd.read_file(reference.buffer_gpkg, layer="indicators_sample_points")
    return gdf.set_index("point_id")


def load_legacy_grid_indicators(reference: LasPalmasReferenceOutputs) -> Any:
    """Read the legacy 100m grid indicators CSV.

    3,821 rows × 21 columns covering Family 4 outputs
    (pct_access_500m_*_score 0-100, local_walkability z-sum,
    local_nh_*_density). Keyed by ``grid_id``.
    """
    import pandas as pd

    return pd.read_csv(reference.indicators_grid_csv).set_index("grid_id")


def load_legacy_region_indicators(reference: LasPalmasReferenceOutputs) -> Any:
    """Read the legacy region-level indicators CSV.

    1 row × 35 columns covering Family 5 outputs
    (pop_pct_access_*_score, pop_nh_*_density, pop_walkability)
    + region covariates.
    """
    import pandas as pd

    return pd.read_csv(reference.indicators_region_csv).iloc[0]


def load_legacy_intermediate_layer(
    reference: LasPalmasReferenceOutputs, layer: str
) -> Any:
    """Read one intermediate-spatial-artifact layer from the GPKG.

    Available layers:
        nodes (14,617)              — pedestrian network nodes
        edges (20,739)              — pedestrian network edges
        intersections_osmnx_12m (7,126)  — intersections (12m cleanup)
        destinations (2,214)        — categorised POIs
        dest_type                   — POI category metadata
        aos_public (733)            — areas of open space
        pt_stops_headway (792)      — GTFS stops with headway
        indicators_100m_2020 (3,821)— grid-cell indicators
        indicators_region           — region-level indicator
        indicators_sample_points (33,613) — per-SP indicators

    Returns a GeoDataFrame.
    """
    import geopandas as gpd

    return gpd.read_file(reference.buffer_gpkg, layer=layer)


@pytest.fixture(scope="session")
def legacy_sample_points(las_palmas_reference: LasPalmasReferenceOutputs) -> Any:
    """Cached load of the per-sample-point reference (33k rows)."""
    return load_legacy_sample_points(las_palmas_reference)


@pytest.fixture(scope="session")
def legacy_grid_indicators(las_palmas_reference: LasPalmasReferenceOutputs) -> Any:
    """Cached load of the grid-cell reference (3,821 rows)."""
    return load_legacy_grid_indicators(las_palmas_reference)


@pytest.fixture(scope="session")
def legacy_region_indicators(
    las_palmas_reference: LasPalmasReferenceOutputs,
) -> Any:
    """Cached load of the region-level reference (1 row)."""
    return load_legacy_region_indicators(las_palmas_reference)
