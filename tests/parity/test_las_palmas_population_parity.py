"""M10.6.4 — Las Palmas population parity, algorithm-level.

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: legacy v0
publishes per-cell population in the ``indicators_100m_2020`` GPKG
layer (3,821 cells, ``pop_est`` column). Their region-level
"Population estimate" = 333,051 (raster-sum within urban-intersected
region); their grid-level pop sum = 315,122 (after grid filtering).

These tests bypass v2's GhsPopLoader scaffolding and probe the
**algorithm** directly: given legacy's exact published grid, what
does each candidate v2 aggregation produce?

**Major finding (M10.6.4)**: legacy uses **centroid sampling**, not
exactextract zonal sum. With legacy's grid:

- centroid-sample → round → matches **3,678 / 3,821 (96.3%)** of
  legacy's per-cell ``pop_est`` *exactly*; total 314,405 vs
  legacy 315,122 (Δ -0.23%, well under 1%).
- exactextract ``sum`` → matches **127 / 3,821 (3.3%)** exactly;
  total 335,243 vs legacy 315,122 (Δ +6.39%).

The architecture doc (``05_DATA_PIPELINE.md``) currently mandates
exactextract for "pixel-area-weighted overlap (the geospatial
standard for accurate raster-vector aggregation)". That's the right
choice for *modern* indicators but means GhsPopLoader cannot achieve
sub-1% parity against legacy without a centroid-sample variant.
Recommended: add a ``__legacy`` variant to the population loader
mirroring the duplication pattern already used for indicators (slug
encodes the formula 1:1).
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.parity


# Legacy grid sum from `pop_est` column (`indicators_100m_2020`
# layer of the buffer GPKG). 3,821 cells. Each pop_est value =
# round(pop_per_sqkm × area_sqkm) per cell, derivable; the source
# of `pop_per_sqkm` is the algorithmic question this test answers.
_LEGACY_GRID_POP_SUM = 315122


def _load_legacy_grid_in_raster_crs(reference: Any, raster_path: Any) -> Any:
    """Read legacy's published 100m grid and reproject to the
    raster CRS (the legacy chain reprojects cell geometry to raster
    CRS for the overlay; raster is never reprojected)."""
    import geopandas as gpd
    import rasterio

    g = gpd.read_file(reference.buffer_gpkg, layer="indicators_100m_2020")
    with rasterio.open(raster_path) as src:
        return g.to_crs(src.crs)


def _centroid_sample_population(grid_in_raster_crs: Any, raster_path: Any) -> int:
    """Per-cell population by centroid sampling: read the raster
    value at each cell's centroid; round to int; sum.

    Reproduces legacy v0's per-cell ``pop_est`` derivation. The
    nearest-pixel value at the centroid stands in for the cell's
    population total (cell ≈ 1 raster pixel by construction).
    """
    import numpy as np
    import rasterio

    with rasterio.open(raster_path) as src:
        coords = [(p.x, p.y) for p in grid_in_raster_crs.geometry.centroid]
        samples = np.array([s[0] for s in src.sample(coords)], dtype=float)
    samples[samples < 0] = 0.0
    return int(np.round(samples).sum())


def _exactextract_sum_population(grid_in_raster_crs: Any, raster_path: Any) -> float:
    """Per-cell population by exactextract zonal sum (area-weighted
    pixel-fraction inclusion). The v2 architecture's chosen method.
    Diverges from legacy because cells ≠ pixels under the
    EPSG:5635 → ESRI:54009 reprojection — area-weighting captures
    the cell's geometric overlap with raster pixels."""
    from exactextract import exact_extract

    res = exact_extract(
        str(raster_path),
        grid_in_raster_crs,
        ["sum"],
        output="pandas",
        include_geom=False,
    )
    return float(res["sum"].sum())


def test_centroid_sample_reproduces_legacy_within_1_pct(
    las_palmas_inputs: Any, las_palmas_reference: Any
) -> None:
    """Centroid sampling on legacy's exact grid should reproduce
    legacy's grid-level total to within 1% (measured: 0.23%).

    This is the load-bearing test. If it ever drifts above 1%,
    legacy's algorithm has changed (or our centroid-sampling
    implementation has diverged from rasterio's nearest-pixel
    semantics)."""
    grid = _load_legacy_grid_in_raster_crs(
        las_palmas_reference, las_palmas_inputs.population_raster_tif
    )
    v2_total = _centroid_sample_population(
        grid, las_palmas_inputs.population_raster_tif
    )
    diff = v2_total - _LEGACY_GRID_POP_SUM
    diff_pct = abs(diff) / _LEGACY_GRID_POP_SUM * 100.0
    print(
        f"\ncentroid-sample total: {v2_total:>10,}"
        f"\nlegacy grid total:     {_LEGACY_GRID_POP_SUM:>10,}"
        f"\ndelta:                 {diff:>+10,} ({diff_pct:.2f}%)"
    )
    assert diff_pct < 1.0, (
        f"centroid-sample diverges from legacy by {diff_pct:.2f}%; "
        "expected under 1%. Legacy's algorithm or our sampling has changed."
    )


@pytest.mark.xfail(
    reason=(
        "M10.6.4 finding: exactextract zonal sum diverges from legacy "
        "by ~+6.4% on the same grid because legacy uses centroid "
        "sampling, not area-weighted exactextract. xfails intentionally "
        "to document the architectural gap; flips to xpass if "
        "GhsPopLoader gains a centroid-sample legacy variant."
    ),
    strict=False,
)
def test_exactextract_diverges_from_legacy_documenting_algorithm_choice(
    las_palmas_inputs: Any, las_palmas_reference: Any
) -> None:
    """exactextract zonal sum is the v2 architecture's chosen method
    (per ``05_DATA_PIPELINE.md``). On legacy's grid it produces
    ~335,243 vs legacy's 315,122 — a +6.4% divergence that's
    structural, not a bug. Documents the algorithmic gap between
    v2's "area-weighted modern" approach and legacy's "centroid-
    sample" approach."""
    grid = _load_legacy_grid_in_raster_crs(
        las_palmas_reference, las_palmas_inputs.population_raster_tif
    )
    v2_total = _exactextract_sum_population(
        grid, las_palmas_inputs.population_raster_tif
    )
    diff = v2_total - _LEGACY_GRID_POP_SUM
    diff_pct = abs(diff) / _LEGACY_GRID_POP_SUM * 100.0
    print(
        f"\nexactextract total:    {v2_total:>12,.1f}"
        f"\nlegacy grid total:     {_LEGACY_GRID_POP_SUM:>12,}"
        f"\ndelta:                 {diff:>+12,.1f} ({diff_pct:.2f}%)"
    )
    assert diff_pct < 1.0


def test_v2_population_raster_metadata_matches_legacy_yaml(
    las_palmas_inputs: Any,
) -> None:
    """Sanity check that the raster file is what legacy's YAML
    expected: 100m resolution, ESRI:54009 (Mollweide), single
    band."""
    import rasterio

    with rasterio.open(las_palmas_inputs.population_raster_tif) as src:
        x_res = abs(src.transform.a)
        y_res = abs(src.transform.e)
        assert 99.0 < x_res < 101.0
        assert 99.0 < y_res < 101.0
        assert src.count == 1
        crs_str = str(src.crs).lower()
        assert "mollweide" in crs_str or "esri:54009" in crs_str
