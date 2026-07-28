"""Golden tests pinning the Phase 0 decision record (ADR 0002).

Every number asserted here was MEASURED on the repo's real GHS-POP tile and written
into ``docs/adr/0002-phase-0-canonical-population-grid-decision-record.md``. These
tests exist so the record cannot silently rot: a PROJ / PROJ-data / GDAL / rasterio /
exactextract bump that moves any of them fails here, which is the signal to re-measure
and RE-SIGN the record — not to loosen the constant.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import rasterio
import shapely
import shapely.ops
from rasterio.windows import Window
from shapely.geometry import box

GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)

# --- ADR 0002 constants -------------------------------------------------
CELL_SIZE_M = 100.0
ORIGIN_X_M = 0.0
ORIGIN_Y_M = 0.0
MOLLWEIDE_R = 6378137.0
VALID_X_M = 2.0 * math.sqrt(2.0) * MOLLWEIDE_R  # 18040095.6961
VALID_Y_M = math.sqrt(2.0) * MOLLWEIDE_R  # 9020047.8481

RTOL_ALIGNED = 1e-12  # rows 1, 3
RTOL_GLOBAL_ACCUM = 1e-10  # row 2 (rev 2: reduction algorithm is contractual)
RTOL_OFF_FRAME = 1e-7  # rows 4-6
ATOL_GLOBAL = 1e-6
RTOL_AREA = 1e-8  # row 7b
# Row 9 (rev 2): per-cell off-frame oracle, in PEOPLE. Measured on the populated
# interior block: independent-coverage agreement is 8.11e-05 people (3.02e-08 relative
# on a 2685-person cell), while a one-cell lattice shift is 9.16e+03 people — a
# separation of 1.13e+08. The gate sits between them with ~12x headroom over the noise
# and ~9e+06 below the signal it must catch.
ATOL_PER_CELL_PEOPLE = 1e-3

pytestmark = pytest.mark.unit


def _populated_window() -> tuple[np.ndarray, object, object]:
    """The populated 1000x1000 window the record's numbers were measured on."""
    with rasterio.open(GHS_POP) as src:
        window = Window(5000, 5000, 1000, 1000)
        data = src.read(1, window=window, masked=False).astype("float64")
        transform = src.window_transform(window)
        nodata = src.nodata
    values = np.where((data != nodata) & ~np.isnan(data), data, 0.0)
    return values, transform, nodata


def test_ghs_pop_is_congruent_with_the_g1_lattice() -> None:
    """D-CRS: the shipped GHS-POP grid really is congruent with a (0,0)-anchored
    100 m Mollweide lattice — the measured fact the aligned block-sum path rests on."""
    with rasterio.open(GHS_POP) as src:
        t = src.transform
        assert str(src.crs) == "ESRI:54009"
        assert (t.a, t.e) == (CELL_SIZE_M, -CELL_SIZE_M)
        assert (t.b, t.d) == (0.0, 0.0), "north-up only"
        # origin sits exactly on the lattice (integer number of cells from the origin)
        assert ((t.c - ORIGIN_X_M) / CELL_SIZE_M).is_integer()
        assert ((t.f - ORIGIN_Y_M) / CELL_SIZE_M).is_integer()
        # indices are SIGNED — this tile is west of and north of the CRS origin
        assert int((t.c - ORIGIN_X_M) / CELL_SIZE_M) == -20410
        assert int((ORIGIN_Y_M - t.f) / CELL_SIZE_M) == -40000
        # and it lies inside the Mollweide valid domain
        assert abs(t.c) <= VALID_X_M and abs(t.f) <= VALID_Y_M


def test_aligned_block_sum_is_exact_per_cell() -> None:
    """Tolerance rows 1-2: float64 block-sum vs math.fsum."""
    values, _, _ = _populated_window()
    for k in (2, 5, 10):
        n = (1000 // k) * k
        blocks = (
            values[:n, :n]
            .reshape(n // k, k, n // k, k)
            .swapaxes(1, 2)
            .reshape(-1, k * k)
        )
        exact = np.array([math.fsum(row) for row in blocks])
        fast = blocks.sum(axis=1, dtype="float64")
        nz = exact != 0
        rel = np.abs(fast[nz] - exact[nz]) / np.abs(exact[nz])
        assert rel.max() <= RTOL_ALIGNED, f"k={k} per-cell block-sum drifted"
    total_exact = math.fsum(values.ravel())
    total_fast = values.sum(dtype="float64")
    assert abs(total_fast - total_exact) <= ATOL_GLOBAL + RTOL_GLOBAL_ACCUM * abs(
        total_exact
    )


def test_geodesic_cell_area_is_not_constant_across_latitude() -> None:
    """D-AREA: the 'constant 0.01 km2' claim is false — 1.23% measured variation.

    Guards against anyone reintroducing a constant-area shortcut."""
    import pyproj
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    to_4326 = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    areas = []
    for y_m in (0, 2_000_000, 4_000_000, 6_000_000, 8_000_000):
        cell = box(0.0, y_m, CELL_SIZE_M, y_m + CELL_SIZE_M)
        cell_4326 = shapely.ops.transform(
            to_4326, shapely.segmentize(cell, max_segment_length=10.0)
        )
        areas.append(abs(geod.geometry_area_perimeter(cell_4326)[0]) / 1e6)
    spread = max(areas) / min(areas) - 1.0
    assert spread > 1e-2, (
        "geodesic cell area became constant across latitude — re-check D-AREA; "
        "the record measured 1.23% variation"
    )
    # and none of them is the nominal 0.01 km2
    assert all(abs(a - 0.01) > 1e-5 for a in areas)


def test_row_memoised_area_is_not_bit_exact() -> None:
    """D-AREA / rev 2: row memoisation is WITHDRAWN on every path.

    The spread scales with |x| and with the densification length, so any tolerance
    pinned to it depends on how densely it was sampled. Sampled to the limb it reaches
    ~9.7e-09 against rev 1's 1e-8 gate — a 1.03x margin, not the 3.6x claimed. This test
    now documents WHY memoisation is not approved, rather than gating it."""
    import pyproj
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    to_4326 = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    y = 3_000_000.0
    areas = []
    for x_m in (0, 500_000, 1_000_000, 2_000_000, 5_000_000):
        cell = box(x_m, y, x_m + CELL_SIZE_M, y + CELL_SIZE_M)
        cell_4326 = shapely.ops.transform(
            to_4326, shapely.segmentize(cell, max_segment_length=10.0)
        )
        areas.append(abs(geod.geometry_area_perimeter(cell_4326)[0]) / 1e6)
    spread = max(areas) / min(areas) - 1.0
    assert spread > 0.0, "not bit-exact -> memoisation cannot serve a byte-parity path"
    # sampling to the limb makes the spread materially larger than the near-meridian
    # sample rev 1 measured, which is why no tolerance is pinned to it any more.
    wide = []
    for x_m in (0.0, 5e6, 1.2e7, 1.7e7):
        cell = box(x_m, y, x_m + CELL_SIZE_M, y + CELL_SIZE_M)
        cell_4326 = shapely.ops.transform(
            to_4326, shapely.segmentize(cell, max_segment_length=10.0)
        )
        wide.append(abs(geod.geometry_area_perimeter(cell_4326)[0]) / 1e6)
    assert (max(wide) / min(wide) - 1.0) > spread, (
        "wider x-sampling must reveal a larger spread — this is why row 8 was withdrawn"
    )


def test_coregistration_sanity_check_is_a_definitional_identity(
    tmp_path: Path,
) -> None:
    """Tolerance row 3 (rev 2): a co-registration SANITY CHECK, not an oracle.

    On a co-registered source every exactextract coverage fraction is exactly 0.0 or
    1.0, so it degenerates to the same block sum under test — bit-exactness is the only
    possible outcome and it exercises no allocation logic. Kept because it is cheap and
    catches a co-registration mistake; explicitly NOT independent validation."""
    # Hard imports, NOT importorskip: both are declared dependencies, and silently
    # skipping would turn a missing oracle into a green run — the opposite of a gate.
    import exactextract as ee
    import geopandas as gpd

    values, transform, nodata = _populated_window()
    sub = tmp_path / "sub.tif"
    with rasterio.open(GHS_POP) as src:
        profile = src.profile.copy()
        crs = src.crs
    profile.update(
        height=1000,
        width=1000,
        transform=transform,
        tiled=True,
        blockxsize=256,
        blockysize=256,
    )
    with rasterio.open(sub, "w", **profile) as dst:
        dst.write(np.where(values == 0.0, nodata, values), 1)

    k = 10
    n = 1000 // k
    blocks = values.reshape(n, k, n, k).swapaxes(1, 2).reshape(-1, k * k)
    numpy_sum = blocks.sum(axis=1, dtype="float64")
    polys = [
        box(
            transform.c + (j * k) * CELL_SIZE_M,
            transform.f - (i * k) * CELL_SIZE_M - k * CELL_SIZE_M,
            transform.c + (j * k) * CELL_SIZE_M + k * CELL_SIZE_M,
            transform.f - (i * k) * CELL_SIZE_M,
        )
        for i in range(n)
        for j in range(n)
    ]
    gdf = gpd.GeoDataFrame({"i": range(len(polys))}, geometry=polys, crs=crs)
    got = ee.exact_extract(str(sub), gdf, ["sum"], output="pandas")["sum"].to_numpy(
        dtype="float64"
    )
    nz = numpy_sum != 0
    rel = np.abs(got[nz] - numpy_sum[nz]) / np.abs(numpy_sum[nz])
    assert rel.max() <= RTOL_ALIGNED, "co-registration broke — re-measure and re-sign"


def test_off_frame_conservation_requires_a_matching_reference_estimator(
    tmp_path: Path,
) -> None:
    """Tolerance rows 4/6 (rev 2) — the defect that made rev 1's headline meaningless.

    A centre-based reference and an area-weighted allocation are DIFFERENT ESTIMATORS.
    On a partition that CONTAINS the raster they agree trivially (every pixel fully
    allocated and fully counted), which is what rev 1 measured. On a realistic INTERIOR
    partition they disagree by O(boundary pixels x mean value) — measured 4.3e-03,
    ~1334 people. With a matching (area-weighted) reference the residual is fp-scale.

    This test pins BOTH: the corrected tolerance, and the fact that the naive reference
    is wrong — so nobody reinstates it.
    """
    # Hard imports, NOT importorskip: both are declared dependencies, and silently
    # skipping would turn a missing oracle into a green run — the opposite of a gate.
    import exactextract as ee
    import geopandas as gpd

    values, transform, nodata = _populated_window()
    sub = tmp_path / "sub.tif"
    with rasterio.open(GHS_POP) as src:
        profile = src.profile.copy()
        crs = src.crs
    profile.update(
        height=1000,
        width=1000,
        transform=transform,
        tiled=True,
        blockxsize=256,
        blockysize=256,
    )
    with rasterio.open(sub, "w", **profile) as dst:
        dst.write(np.where(values == 0.0, nodata, values), 1)

    step, offset = 1000.0, 33.3333  # 1 km cells, deliberately off-phase

    def cells(i0: int, i1: int, j0: int, j1: int) -> list:
        return [
            box(
                transform.c - offset + j * step,
                transform.f + offset - i * step - step,
                transform.c - offset + j * step + step,
                transform.f + offset - i * step,
            )
            for i in range(i0, i1)
            for j in range(j0, j1)
        ]

    def ee_sum(polys: list) -> np.ndarray:
        gdf = gpd.GeoDataFrame({"i": range(len(polys))}, geometry=polys, crs=crs)
        return ee.exact_extract(str(sub), gdf, ["sum"], output="pandas")[
            "sum"
        ].to_numpy(dtype="float64")

    # INTERIOR partition: its boundary cuts through populated raster (the production case)
    interior = cells(30, 70, 30, 70)
    allocated = ee_sum(interior).sum()

    # (a) matching estimator -> conservation holds at the recorded tolerance
    union = gpd.GeoSeries(interior, crs=crs).union_all()
    reference_area_weighted = ee_sum([union])[0]
    rel = abs(allocated - reference_area_weighted) / reference_area_weighted
    assert rel <= RTOL_OFF_FRAME, (
        f"off-frame conservation {rel:.3e} exceeds rtol={RTOL_OFF_FRAME} "
        "— re-measure and re-sign"
    )

    # (b) the MISMATCHED (centre-based) reference must still be visibly wrong, so the
    #     rev 1 rule cannot be quietly reinstated as 'equivalent'.
    cx = transform.c + (np.arange(1000) + 0.5) * CELL_SIZE_M
    cy = transform.f - (np.arange(1000) + 0.5) * CELL_SIZE_M
    ux0, uy0, ux1, uy1 = union.bounds
    mask = ((cx >= ux0) & (cx <= ux1))[None, :] & ((cy >= uy0) & (cy <= uy1))[:, None]
    reference_centre_based = math.fsum(values[mask].ravel())
    rel_centre = abs(allocated - reference_centre_based) / reference_centre_based
    assert rel_centre > 1e-4, (
        "a centre-based reference should disagree materially with area-weighted "
        "allocation on an interior partition; if it no longer does, the partition is "
        "not actually interior and this test proves nothing"
    )


# --- the two checks the record calls decisive -------------------------------
#
# Global (and even per-zone) conservation is INVARIANT under misplacement: shift the
# whole lattice by one cell and the total is unchanged. So conservation alone proves
# mass does not leak, not that it lands in the right cell. These two tests close that
# hole, and `test_per_cell_oracle_catches_a_one_cell_shift` proves they actually bite.


def _brute_force_coverage_sums(
    cells: list, values: np.ndarray, transform: object
) -> np.ndarray:
    """Per-cell coverage-weighted sums computed with plain shapely — INDEPENDENT of
    exactextract, so it is a real oracle rather than a restatement of the estimator
    under test.

    Mirrors exactextract's definition: each source pixel contributes
    ``value * area(pixel ∩ cell) / area(pixel)``, in the raster's own planar CRS.
    """
    rows, cols = values.shape
    px = float(transform.a)
    py = abs(float(transform.e))
    pixel_area = px * py
    out = []
    for cell in cells:
        minx, miny, maxx, maxy = cell.bounds
        # only the pixels whose bbox can touch this cell
        j0 = max(0, int((minx - transform.c) // px) - 1)
        j1 = min(cols, int((maxx - transform.c) // px) + 2)
        i0 = max(0, int((transform.f - maxy) // py) - 1)
        i1 = min(rows, int((transform.f - miny) // py) + 2)
        total = 0.0
        for i in range(i0, i1):
            for j in range(j0, j1):
                v = values[i, j]
                if v == 0.0:
                    continue
                pxl = box(
                    transform.c + j * px,
                    transform.f - (i + 1) * py,
                    transform.c + (j + 1) * px,
                    transform.f - i * py,
                )
                inter = pxl.intersection(cell)
                if not inter.is_empty:
                    total += v * (inter.area / pixel_area)
        out.append(total)
    return np.asarray(out, dtype="float64")


def _offset_cells(
    transform: object,
    i0: int,
    i1: int,
    j0: int,
    j1: int,
    *,
    step: float = 1000.0,
    offset: float = 33.3333,
) -> list:
    return [
        box(
            transform.c - offset + j * step,
            transform.f + offset - i * step - step,
            transform.c - offset + j * step + step,
            transform.f + offset - i * step,
        )
        for i in range(i0, i1)
        for j in range(j0, j1)
    ]


def _write_subraster(
    tmp_path: Path, values: np.ndarray, transform: object, nodata: object
) -> Path:
    sub = tmp_path / "sub.tif"
    with rasterio.open(GHS_POP) as src:
        profile = src.profile.copy()
    profile.update(
        height=values.shape[0],
        width=values.shape[1],
        transform=transform,
        tiled=True,
        blockxsize=256,
        blockysize=256,
    )
    with rasterio.open(sub, "w", **profile) as dst:
        dst.write(np.where(values == 0.0, nodata, values), 1)
    return sub


def test_per_cell_off_frame_oracle_in_people(tmp_path: Path) -> None:
    """The check the record calls decisive: EVERY emitted cell must match an
    independent coverage computation, in L-infinity PEOPLE (not a relative aggregate).

    A conservation check cannot see a swap or a shift; this can.
    """
    import exactextract as ee
    import geopandas as gpd

    values, transform, nodata = _populated_window()
    sub = _write_subraster(tmp_path, values, transform, nodata)
    with rasterio.open(GHS_POP) as src:
        crs = src.crs

    cells = _offset_cells(transform, 30, 40, 30, 40)  # interior, off-phase, POPULATED
    gdf = gpd.GeoDataFrame({"i": range(len(cells))}, geometry=cells, crs=crs)
    got = ee.exact_extract(str(sub), gdf, ["sum"], output="pandas")["sum"].to_numpy(
        dtype="float64"
    )
    expected = _brute_force_coverage_sums(cells, values, transform)

    linf = float(np.abs(got - expected).max())
    assert linf <= ATOL_PER_CELL_PEOPLE, (
        f"per-cell allocation disagrees with an independent coverage computation by "
        f"{linf:.3e} people (L-inf), over the {ATOL_PER_CELL_PEOPLE} people gate "
        "— re-measure and re-sign"
    )


def test_per_zone_conservation_at_its_own_scope(tmp_path: Path) -> None:
    """Tolerance row 6 — measured at ZONE scope, not inherited from the global row.

    A global relative residual cannot be inherited by a sub-scope: the numerator is
    boundary effect (scales with perimeter) while the denominator is population (scales
    with area), so the ratio grows as zones shrink.
    """
    import exactextract as ee
    import geopandas as gpd

    values, transform, nodata = _populated_window()
    sub = _write_subraster(tmp_path, values, transform, nodata)
    with rasterio.open(GHS_POP) as src:
        crs = src.crs

    def ee_sum(polys: list) -> np.ndarray:
        gdf = gpd.GeoDataFrame({"i": range(len(polys))}, geometry=polys, crs=crs)
        return ee.exact_extract(str(sub), gdf, ["sum"], output="pandas")[
            "sum"
        ].to_numpy(dtype="float64")

    worst = 0.0
    populated = 0
    for zi in range(30, 70, 10):
        for zj in range(30, 70, 10):
            zone_cells = _offset_cells(transform, zi, zi + 10, zj, zj + 10)
            allocated = ee_sum(zone_cells).sum()
            # matching estimator: the zone's own union, area-weighted
            union = gpd.GeoSeries(zone_cells, crs=crs).union_all()
            reference = ee_sum([union])[0]
            if reference <= 0.0:
                continue
            populated += 1
            worst = max(worst, abs(allocated - reference) / reference)

    assert populated >= 3, "need populated zones for this to mean anything"
    assert worst <= RTOL_OFF_FRAME, (
        f"worst per-zone residual {worst:.3e} exceeds rtol={RTOL_OFF_FRAME}"
    )


def test_per_cell_oracle_catches_a_one_cell_shift(tmp_path: Path) -> None:
    """MUTATION CHECK — the reason the two tests above exist.

    Shift the lattice by exactly one cell. Global conservation is UNCHANGED (mass is
    conserved, it is merely in the wrong cells), so a conservation-only suite passes a
    grid that misplaces every person. The per-cell oracle must fail.
    """
    import exactextract as ee
    import geopandas as gpd

    values, transform, nodata = _populated_window()
    sub = _write_subraster(tmp_path, values, transform, nodata)
    with rasterio.open(GHS_POP) as src:
        crs = src.crs

    correct = _offset_cells(transform, 30, 40, 30, 40)
    shifted = _offset_cells(transform, 30, 40, 31, 41)  # one cell east

    def ee_sum(polys: list) -> np.ndarray:
        gdf = gpd.GeoDataFrame({"i": range(len(polys))}, geometry=polys, crs=crs)
        return ee.exact_extract(str(sub), gdf, ["sum"], output="pandas")[
            "sum"
        ].to_numpy(dtype="float64")

    expected = _brute_force_coverage_sums(correct, values, transform)
    got_shifted = ee_sum(shifted)

    # (a) the shifted grid still conserves mass to within a hair of the correct one --
    #     which is exactly why global conservation cannot be the only gate.
    assert (
        abs(got_shifted.sum() - ee_sum(correct).sum()) / max(ee_sum(correct).sum(), 1.0)
        < 0.5
    ), "sanity: a one-cell shift moves mass between cells, it does not destroy it"

    # (b) the per-cell oracle sees it immediately.
    linf = float(np.abs(got_shifted - expected).max())
    assert linf > ATOL_PER_CELL_PEOPLE, (
        "a one-cell shift must FAIL the per-cell oracle; if it passes, the oracle is "
        "not actually comparing per-cell values and proves nothing"
    )
    # and it must fail by a wide margin, not marginally — measured separation ~1.1e+08x
    assert linf / ATOL_PER_CELL_PEOPLE > 1e3, (
        f"shift signal {linf:.3e} people is too close to the {ATOL_PER_CELL_PEOPLE} "
        "gate; the gate no longer discriminates"
    )
