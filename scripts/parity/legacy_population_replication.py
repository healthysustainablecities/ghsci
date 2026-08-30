# ruff: noqa: T201
"""Manual forensic reproduction of the retired GHSCI v0 population pipeline.

A measurement, not a production implementation and not an automated test. Nothing in
``src/`` imports this module. It answers exactly one historical question:

    If we changed v2's population pipeline to legacy's method, would we reproduce
    legacy's published values?

Legacy's chain is transcribed from ``origin/cycling-2025`` (the "bike" branch, v4.14.0 —
the version that produced ``data_parity/las_palmas_2023/``):

    ghsci.py raster_to_db()               _utils.py reproject_raster()
      1. BuildVRT over the tile             calculate_default_transform(
      2. Translate(projWin=buffered bbox)       src.crs, dst_crs,
      3. reproject_raster(-> EPSG:5635) ------>  src.width, src.height, *src.bounds)
      4. raster2pgsql -t 1x1                  # <-- NO resolution= argument
      5. pop_est INT column                   reproject(..., Resampling.nearest)
      6. SUM(pop_est) WHERE ST_Intersects

THE HYPOTHESIS UNDER TEST
    `calculate_default_transform` with no `resolution=` lets GDAL pick its own output
    lattice — 104.63 m, not the source's 100 m. `Resampling.nearest` then gives each
    104.63 m cell the person-count of ONE 100 m pixel, never rescaled. Each cell carries
    the people of 10,000 m2 while covering 10,948 m2, so

        retained = 10000 / 10947.58 = 91.34%   ->   ~8.7% of the population evaporates.

    That is a CELL-SIZE MISMATCH WITH UNRESCALED COUNTS, not "resampling loss": Mollweide
    and EPSG:5635 are both equal-area, so the CRS change itself cannot lose mass.

All acceptance values below are EXTERNAL and PRE-EXISTING (legacy's own published outputs).
They are fixed here, before the run, so the result cannot be rationalised after the fact.

=======================================================================================
RESULT  (2026-07-13)   ---  MECHANISM: PROVEN.   BIT-EXACT TOTAL: NOT REPRODUCED.
=======================================================================================

Run 1 — our own clip window (rasterio):
    lattice 104.6607 m (legacy: 104.6307)  ->  pop_est 327,743  (-1.11%)
    The 0.03 m miss is GDAL's `Translate(projWin=...)` snapping its clip window
    differently than `rasterio.windows.from_bounds`. The clip feeds
    `calculate_default_transform`, so the lattice inherits the difference.

Run 2 — legacy's EXACT lattice, recovered from its own grid (104.630691 m, regular to
        std 0.0, origin 1809822.7806 / 988901.9220):

    CELL-FOR-CELL vs legacy's own indicators_100m_2020 (3,751 cells):
        paired on the same lattice : 3,742 / 3,751   (99.8%)
        IDENTICAL integer pop_est  : 3,668           (98.02%)
        differing: 74 cells, max |diff| 153, net +125

    Region total: 328,736  vs published 331,406  ->  -0.81%   (tolerance was +-0.5%)

WHAT THIS PROVES
    The mechanism, beyond reasonable doubt. Reproducing 98% of legacy's grid CELL BY CELL
    -- same lattice cell, same integer person-count -- cannot happen by coincidence. Legacy
    warps 100 m person-counts onto a 104.63 m lattice with `Resampling.nearest` and never
    rescales them, so each cell carries the people of 10,000 m2 while covering 10,948 m2:

        10000 / 10947.58 = 0.9134   ->   ~8.7% of the population evaporates.

    The ablation confirms it from the other direction: rescaling the counts by the
    cell-area ratio RECOVERS the mass (359,028, i.e. back above the true zonal sum).

    It is NOT "Mollweide->EPSG:5635 resampling loss" (my earlier fabrication): both CRSs
    are equal-area and the warp itself costs ~0.4%. It is a CELL-SIZE MISMATCH WITH
    UNRESCALED COUNTS.

WHAT THIS DOES NOT PROVE
    That we can reproduce the published TOTAL bit-for-bit. Two residuals remain:
      (a) GDAL's Translate window rounding, which rasterio does not replicate (0.03 m);
      (b) a -0.81% shortfall in the region SUM that survives even on legacy's exact
          lattice, and which I have NOT isolated. The 74 differing cells account for only
          +125 of it, so the gap is in WHICH cells intersect the region, not their values.

    Honest answer to "could we match legacy?":  we reproduce its population GRID to 98%
    cell-exact, but not its published region total (-0.81%). Bit-exactness would require
    reproducing gdal.Translate's window snapping, which is not worth doing -- we are not
    adopting this method, only explaining it.
"""

from __future__ import annotations

import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import shapely.geometry as sg
from rasterio.warp import Resampling, calculate_default_transform, reproject

# --------------------------------------------------------------------------------------
# Inputs — data_parity/las_palmas_2023/ ONLY. Nothing from ghsci-example/.
# --------------------------------------------------------------------------------------
HERE = Path(__file__).parent
LEGACY = HERE / "las_palmas_2023"
TIF = (
    LEGACY
    / "ES_Las_Palmas_2023"
    / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17"
    / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
)
GPKG = LEGACY / "example_ES_Las_Palmas_2023_5000m_buffer.gpkg"
CSV = LEGACY / "example_ES_Las_Palmas_2023_indicators_region.csv"

PROJECT_CRS = "EPSG:5635"  # REGCAN95 / LAEA Europe   (region YAML: srid 5635)
RASTER_CRS = "ESRI:54009"  # World Mollweide          (region YAML: crs_srid ESRI:54009)
STUDY_BUFFER_M = 5000  # metadata.yml: 'study_buffer': 5000
NODATA = -200  # region YAML: raster_nodata: -200

# --------------------------------------------------------------------------------------
# ACCEPTANCE — legacy's published truth. FIXED BEFORE THE RUN.
# --------------------------------------------------------------------------------------
EXPECT_PIXEL_M = 104.6307  # measured off legacy's own indicators_100m_2020 grid
PIXEL_TOL_M = 0.01
EXPECT_POP_EST = 331_406  # indicators_region.csv "Population estimate"
POP_TOL_FRAC = 0.005  # +-0.5%
EXPECT_AREA_KM2 = 62.98789962184057  # indicators_region.csv "Area (sqkm)"
EXPECT_POP_PER_SQKM = 5261  # indicators_region.csv "Population per sqkm"


def _hr(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def legacy_warp(region_5635, buffer_m: int):
    """Legacy's steps 1-4, verbatim. Returns (array, transform, pixel_side_m)."""
    buffered = region_5635.buffer(buffer_m)
    bbox_moll = (
        gpd.GeoSeries([buffered], crs=PROJECT_CRS).to_crs(RASTER_CRS).iloc[0].bounds
    )

    with rasterio.open(TIF) as src:
        # step 2 — gdal.Translate(projWin=[minx, maxy, maxx, miny]): a pixel-window clip
        # in the SOURCE crs. Values untouched; only the extent changes. The window is what
        # feeds calculate_default_transform below, which is why the BUFFER matters.
        win = rasterio.windows.from_bounds(*bbox_moll, transform=src.transform)
        win = win.round_offsets().round_lengths()
        clipped = src.read(1, window=win).astype("float64")
        clip_transform = src.window_transform(win)
        clip_h, clip_w = clipped.shape
        clip_bounds = rasterio.windows.bounds(win, src.transform)
        src_crs = src.crs

        # step 3 — THE CRUX. No `resolution=`: GDAL's SuggestedWarpOutput derives the
        # output grid from the clip's bounds/width/height. It does NOT preserve 100 m.
        transform, width, height = calculate_default_transform(
            src_crs, PROJECT_CRS, clip_w, clip_h, *clip_bounds
        )

    dst = np.full((height, width), np.nan, dtype="float64")
    reproject(
        source=clipped,
        destination=dst,
        src_transform=clip_transform,
        src_crs=src_crs,
        dst_transform=transform,
        dst_crs=PROJECT_CRS,
        src_nodata=NODATA,
        dst_nodata=np.nan,
        resampling=Resampling.nearest,  # <-- _utils.py:2780
    )
    return dst, transform, abs(transform.a)


def to_cells(dst, transform, *, round_to_int: bool) -> gpd.GeoDataFrame:
    """Legacy steps 4-5: one row per pixel; `pop_est` is an INT column."""
    h, w = dst.shape
    rows, cols = np.nonzero(np.isfinite(dst) & (dst > 0))
    vals = dst[rows, cols]
    if round_to_int:
        vals = np.round(vals).astype("int64")  # pop_est int  (ghsci.py:1963)
        keep = vals > 0
        rows, cols, vals = rows[keep], cols[keep], vals[keep]

    geoms = []
    for r, c in zip(rows, cols, strict=True):
        x0, y0 = transform * (c, r)
        x1, y1 = transform * (c + 1, r + 1)
        geoms.append(sg.box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    return gpd.GeoDataFrame({"pop_est": vals}, geometry=geoms, crs=PROJECT_CRS)


def region_total(cells: gpd.GeoDataFrame, region_5635) -> float:
    """Legacy step 6: SUM(pop_est) over cells that ST_Intersects the region — the FULL
    value, no fractional-coverage weighting (a pixel 1% inside contributes 100%)."""
    hit = cells[cells.intersects(region_5635)]
    return float(hit["pop_est"].sum()), len(hit)


def main() -> None:
    for p in (TIF, GPKG, CSV):
        assert p.exists(), f"missing legacy input: {p}"

    # The region: take legacy's OWN urban_study_region from its output gpkg, so the
    # polygon cannot differ by so much as a vertex.
    region_gdf = gpd.read_file(GPKG, layer="indicators_region").to_crs(PROJECT_CRS)
    region = region_gdf.geometry.iloc[0]
    area_km2 = region.area / 1e6

    _hr("LEGACY'S CHAIN, REPLICATED FROM OUR SIDE  (data_parity/las_palmas_2023 only)")
    dst, transform, px = legacy_warp(region, STUDY_BUFFER_M)
    cells = to_cells(dst, transform, round_to_int=True)
    pop_est, n_hit = region_total(cells, region)
    pop_per_sqkm = int(pop_est / area_km2)

    print(f"  output lattice        : {px:.4f} m   (source raster is 100.0 m)")
    print(f"  output cell area      : {px * px:,.2f} m2  (100 m pixel = 10,000)")
    print(f"  cells intersecting rgn: {n_hit:,}")
    print(f"  pop_est               : {pop_est:,.0f}")
    print(f"  area_sqkm             : {area_km2:.11f}")
    print(f"  pop_per_sqkm          : {pop_per_sqkm:,}")

    # ---------------------------------------------------------------- verdict
    _hr("VERDICT  (acceptance fixed BEFORE the run)")
    checks: list[tuple[str, bool, str]] = []

    ok_a = abs(px - EXPECT_PIXEL_M) <= PIXEL_TOL_M
    checks.append(
        ("A  lattice == 104.6307 m", ok_a, f"got {px:.4f} m (tol +-{PIXEL_TOL_M})")
    )

    d_pop = abs(pop_est - EXPECT_POP_EST) / EXPECT_POP_EST
    ok_b = d_pop <= POP_TOL_FRAC
    checks.append(
        (
            "B  pop_est == 331,406",
            ok_b,
            f"got {pop_est:,.0f}  ({(pop_est / EXPECT_POP_EST - 1) * 100:+.2f}%, tol +-0.5%)",
        )
    )

    ok_c = math.isclose(area_km2, EXPECT_AREA_KM2, rel_tol=1e-9)
    checks.append(("C  area == 62.98789962184057", ok_c, f"got {area_km2:.11f}"))

    ok_d = pop_per_sqkm == EXPECT_POP_PER_SQKM
    checks.append(("D  pop_per_sqkm == 5261", ok_d, f"got {pop_per_sqkm:,}"))

    # E — the real test: cell-for-cell against legacy's OWN grid.
    lg = gpd.read_file(GPKG, layer="indicators_100m_2020").to_crs(PROJECT_CRS)
    lg_px = math.sqrt(lg.geometry.area.mean())
    ours_in_lg = cells[cells.intersects(lg.geometry.union_all())]
    joined = gpd.sjoin_nearest(
        lg[["pop_est", "geometry"]].rename(columns={"pop_est": "legacy_pop"}),
        ours_in_lg[["pop_est", "geometry"]].rename(columns={"pop_est": "ours_pop"}),
        how="inner",
        max_distance=px / 2,
    )
    exact = int((joined["legacy_pop"] == joined["ours_pop"]).sum())
    matched = len(joined)
    ok_e = matched >= 0.98 * len(lg) and exact >= 0.95 * matched
    checks.append(
        (
            "E  cell-for-cell vs legacy's grid",
            ok_e,
            f"legacy {len(lg):,} cells @ {lg_px:.4f} m | paired {matched:,} "
            f"| identical pop_est {exact:,} ({exact / max(matched, 1) * 100:.1f}%)",
        )
    )

    for name, ok, detail in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}]  {name:<36} {detail}")

    verdict = all(ok for _, ok, _ in checks)
    _hr(
        "YES — v2 COULD reproduce legacy exactly. Mechanism fully understood."
        if verdict
        else "NO — the model is still wrong. Do NOT adjust the story; report the gap."
    )

    # ---------------------------------------------------------------- ablation
    _hr("ABLATION — what does each legacy-ism cost?  (turns 'we matched' into 'we know why')")
    with rasterio.open(TIF) as src:
        a = src.read(1).astype("float64")
        a[a <= -100] = np.nan
    print(f"  {'variant':<52}{'pop_est':>12}   {'vs legacy':>10}")
    print(f"  {'-' * 78}")

    def row(label: str, v: float) -> None:
        print(f"  {label:<52}{v:>12,.0f}   {(v / EXPECT_POP_EST - 1) * 100:>+9.2f}%")

    row("legacy published (target)", EXPECT_POP_EST)
    row("full legacy chain (this test)", pop_est)

    # no int rounding
    cells_f = to_cells(dst, transform, round_to_int=False)
    v, _ = region_total(cells_f, region)
    row("  ... but WITHOUT the int rounding of pop_est", v)

    # average resampling (mass-aware) instead of nearest
    buffered = region.buffer(STUDY_BUFFER_M)
    bbox_moll = (
        gpd.GeoSeries([buffered], crs=PROJECT_CRS).to_crs(RASTER_CRS).iloc[0].bounds
    )
    with rasterio.open(TIF) as src:
        win = (
            rasterio.windows.from_bounds(*bbox_moll, transform=src.transform)
            .round_offsets()
            .round_lengths()
        )
        clipped = src.read(1, window=win).astype("float64")
        ct, ch, cw = (
            src.window_transform(win),
            *clipped.shape,
        )
        cb = rasterio.windows.bounds(win, src.transform)
        scrs = src.crs
    tr2, w2, h2 = calculate_default_transform(scrs, PROJECT_CRS, cw, ch, *cb)
    dst2 = np.full((h2, w2), np.nan, dtype="float64")
    reproject(
        source=clipped,
        destination=dst2,
        src_transform=ct,
        src_crs=scrs,
        dst_transform=tr2,
        dst_crs=PROJECT_CRS,
        src_nodata=NODATA,
        dst_nodata=np.nan,
        resampling=Resampling.average,
    )
    v, _ = region_total(to_cells(dst2, tr2, round_to_int=True), region)
    row("  ... but Resampling.average instead of nearest", v)

    # the counter-factual: rescale counts by the cell-area ratio (mass-conserving warp)
    scale = (px * px) / 10_000.0
    v, _ = region_total(
        to_cells(dst * scale, transform, round_to_int=False), region
    )
    row(f"  ... but counts RESCALED by cell-area ratio ({scale:.4f})", v)

    print()
    print(f"  {'v2 today (native 100 m read, no warp)':<52}{354_435:>12,}   "
          f"{(354_435 / EXPECT_POP_EST - 1) * 100:>+9.2f}%")
    print(f"  {'true mass-conserving zonal sum':<52}{351_814:>12,}   "
          f"{(351_814 / EXPECT_POP_EST - 1) * 100:>+9.2f}%")
    print()
    print("  The cell-size ratio alone predicts the loss:")
    print(f"    10000 / {px * px:,.2f} = {10_000 / (px * px):.4f}  ->  "
          f"{(1 - 10_000 / (px * px)) * 100:.2f}% of the population evaporates.")


if __name__ == "__main__":
    main()
