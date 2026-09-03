"""Contract tests for the canonical analysis-grid registry (ADR 0002).

The load-bearing assertions here are the ones that would let a silent scientific error
through if they broke: ``grid_id`` stability (a drifting id orphans every persisted cell),
signed indices (the shipped GHS-POP tile is at negative row/col), and the congruence gate
(a near-miss source must NOT take the block-sum path).
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
import rasterio
from rasterio.transform import Affine

from ghsci.loaders.builtins._grid_registry import (
    G1_MOLLWEIDE_100M,
    GridDefinition,
    get_grid,
    registered_grids,
)

GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)

pytestmark = pytest.mark.unit


# ---- identity --------------------------------------------------------


def test_grid_id_is_a_full_sha256_digest() -> None:
    gid = G1_MOLLWEIDE_100M.grid_id
    assert len(gid) == 64, "must persist the FULL digest, not a truncated prefix"
    assert int(gid, 16) >= 0


def test_grid_id_is_stable_across_equivalent_declarations() -> None:
    """Float drift from a config round-trip must not mint a new grid identity."""
    a = GridDefinition(crs="ESRI:54009", cell_size_m=100.0)
    b = GridDefinition(crs="ESRI:54009", cell_size_m=100.000000000000001)
    c = GridDefinition(crs="ESRI:54009", cell_size_m=100.0, origin_x_m=0.0 + 0.0)
    assert a.grid_id == b.grid_id == c.grid_id


def test_grid_id_changes_when_any_geometry_field_changes() -> None:
    base = G1_MOLLWEIDE_100M
    variants = [
        GridDefinition(crs="EPSG:6933", cell_size_m=100.0),
        GridDefinition(crs="ESRI:54009", cell_size_m=250.0),
        GridDefinition(crs="ESRI:54009", cell_size_m=100.0, origin_x_m=50.0),
        GridDefinition(crs="ESRI:54009", cell_size_m=100.0, origin_y_m=50.0),
    ]
    ids = {base.grid_id} | {v.grid_id for v in variants}
    assert len(ids) == len(variants) + 1, "a geometry change must change grid_id"


def test_grid_id_ignores_non_geometry_bookkeeping() -> None:
    """A schema/version bump must NOT re-key geometrically identical cells.

    Hashing them would invalidate every scenario delta (which carries
    source_record_ref by value), cached tile and stored indicator join, for no
    geometric reason."""
    base = GridDefinition(crs="ESRI:54009", cell_size_m=100.0)
    assert (
        base.grid_id
        == GridDefinition(crs="ESRI:54009", cell_size_m=100.0, schema_version=2).grid_id
    )
    assert (
        base.grid_id
        == GridDefinition(crs="ESRI:54009", cell_size_m=100.0, version=7).grid_id
    )
    assert "schema_version" not in base.canonical
    assert "version" not in base.canonical


def test_grid_id_ignores_crs_spelling() -> None:
    """Same CRS declared differently is the same grid — identity is the CRS, not its text."""
    assert (
        GridDefinition(crs="ESRI:54009", cell_size_m=100.0).grid_id
        == GridDefinition(crs="esri:54009", cell_size_m=100.0).grid_id
    )


def test_cell_key_and_record_ref_forms() -> None:
    g = G1_MOLLWEIDE_100M
    assert g.cell_key(-40000, -20410) == f"{g.grid_id}:-40000:-20410"
    assert g.record_ref(-40000, -20410) == f"g{g.grid_id}_-40000_-20410"


def test_rejects_degenerate_definitions() -> None:
    for kwargs in (
        {"cell_size_m": 0.0},
        {"cell_size_m": -100.0},
        {"cell_size_m": math.inf},
        {"cell_size_m": 100.0, "origin_x_m": math.nan},
    ):
        with pytest.raises(ValueError):
            GridDefinition(crs="ESRI:54009", **kwargs)  # type: ignore[arg-type]


# ---- geometry --------------------------------------------------------


def test_indices_are_signed_and_round_trip() -> None:
    """Anchored at the CRS origin, so west/north of it indexes negative (ADR 0002)."""
    g = G1_MOLLWEIDE_100M
    # a point west of Greenwich and north of the equator, as Las Palmas is
    row, col = g.indices_for(-2_041_000.0, 4_000_000.0)
    assert (row, col) == (-40000, -20410)
    minx, miny, maxx, maxy = g.cell_bounds(row, col)
    assert (minx, maxy) == (-2_041_000.0, 4_000_000.0)
    assert maxx - minx == pytest.approx(100.0)
    assert maxy - miny == pytest.approx(100.0)
    # and the point falls back into the same cell
    assert g.indices_for(minx + 1.0, maxy - 1.0) == (row, col)


def test_row_increases_southward_and_col_eastward() -> None:
    g = G1_MOLLWEIDE_100M
    r0, c0 = g.indices_for(0.0, 0.0)
    r_south, _ = g.indices_for(0.0, -1000.0)
    _, c_east = g.indices_for(1000.0, 0.0)
    assert r_south > r0, "row must increase southward"
    assert c_east > c0, "col must increase eastward"


def test_valid_domain_rejects_points_off_the_mollweide_ellipse() -> None:
    g = G1_MOLLWEIDE_100M
    domain = g.valid_domain
    assert domain is not None
    max_x, max_y = domain
    assert max_x == pytest.approx(2.0 * math.sqrt(2.0) * 6378137.0)
    assert max_y == pytest.approx(math.sqrt(2.0) * 6378137.0)
    with pytest.raises(ValueError, match="valid domain"):
        g.indices_for(max_x * 1.01, 0.0)
    with pytest.raises(ValueError, match="valid domain"):
        g.indices_for(0.0, max_y * 1.01)


@pytest.mark.parametrize(("x", "y"), [(12e6, 7e6), (17e6, 8e6), (-12e6, -7e6)])
def test_domain_is_the_ellipse_not_the_bounding_box(x: float, y: float) -> None:
    """Corner regions satisfy |x|<=XMAX and |y|<=YMAX but are OFF THE MAP.

    Each point below inverse-projects to (inf, inf); a box test would accept them."""
    import pyproj

    inverse = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    max_x, max_y = G1_MOLLWEIDE_100M.valid_domain  # type: ignore[misc]
    assert abs(x) <= max_x and abs(y) <= max_y, "must be inside the bounding box"
    assert not math.isfinite(inverse(x, y)[0]), "must be un-invertible"
    assert not G1_MOLLWEIDE_100M.contains_point(x, y), "ellipse test must reject it"


def test_contains_cell_checks_all_four_corners() -> None:
    """A cell whose centre is inside but whose corner is past the limb is excluded."""
    g = G1_MOLLWEIDE_100M
    max_x, _ = g.valid_domain  # type: ignore[misc]
    interior_row, interior_col = g.indices_for(0.0, 0.0)
    assert g.contains_cell(interior_row, interior_col)
    # a cell straddling the limb on the equator: centre inside, outer corner past it
    edge_col = math.floor(max_x / g.cell_size_m)
    assert not g.contains_cell(0, edge_col)


def test_non_mollweide_grid_has_no_domain_constraint() -> None:
    assert GridDefinition(crs="EPSG:6933", cell_size_m=1000.0).valid_domain is None


# ---- the congruence gate (the scientifically load-bearing one) -------


def test_real_ghs_pop_tile_is_congruent_with_g1() -> None:
    """The measured fact ADR 0002 rests on: GHS-POP takes the exact block-sum path."""
    with rasterio.open(GHS_POP) as src:
        result = G1_MOLLWEIDE_100M.congruence(src.crs, src.transform)
    assert result.ok, result.reasons
    assert (result.block_rows, result.block_cols) == (
        1,
        1,
    )  # 100 m grid on 100 m pixels
    assert result.residual_x_m == pytest.approx(0.0, abs=1e-9)
    assert result.residual_y_m == pytest.approx(0.0, abs=1e-9)


def test_coarser_grid_over_ghs_pop_is_congruent_with_integer_blocks() -> None:
    with rasterio.open(GHS_POP) as src:
        crs, transform = src.crs, src.transform
    result = GridDefinition(crs="ESRI:54009", cell_size_m=1000.0).congruence(
        crs, transform
    )
    assert result.ok, result.reasons
    assert (result.block_rows, result.block_cols) == (10, 10)


def test_half_pixel_offset_source_is_rejected() -> None:
    """The failure this gate exists for: a source that is off-phase would still pass a
    global conservation check while assigning every total to the wrong cell."""
    off_phase = Affine(100.0, 0.0, -2_041_050.0, 0.0, -100.0, 4_000_000.0)
    result = G1_MOLLWEIDE_100M.congruence("ESRI:54009", off_phase)
    assert not result.ok
    assert any("phase" in r for r in result.reasons)
    assert result.residual_x_m == pytest.approx(50.0)


def test_non_integer_resolution_ratio_is_rejected() -> None:
    # 3-arcsec-ish source that does not divide the 100 m cell
    result = G1_MOLLWEIDE_100M.congruence(
        "ESRI:54009", Affine(30.0, 0.0, 0.0, 0.0, -30.0, 0.0)
    )
    assert not result.ok
    assert any("not a positive integer" in r for r in result.reasons)


def test_source_coarser_than_target_is_rejected() -> None:
    """Block-sum only means anything when the target is built of whole source pixels."""
    result = G1_MOLLWEIDE_100M.congruence(
        "ESRI:54009", Affine(1000.0, 0.0, 0.0, 0.0, -1000.0, 0.0)
    )
    assert not result.ok


def test_wrong_crs_is_rejected() -> None:
    result = G1_MOLLWEIDE_100M.congruence(
        "EPSG:6933", Affine(100.0, 0.0, 0.0, 0.0, -100.0, 0.0)
    )
    assert not result.ok
    assert any("not equivalent" in r for r in result.reasons)


def test_rotated_source_is_rejected() -> None:
    result = G1_MOLLWEIDE_100M.congruence(
        "ESRI:54009", Affine(100.0, 0.1, 0.0, 0.1, -100.0, 0.0)
    )
    assert not result.ok
    assert any("rotated/sheared" in r for r in result.reasons)


def test_south_up_source_is_rejected() -> None:
    result = G1_MOLLWEIDE_100M.congruence(
        "ESRI:54009", Affine(100.0, 0.0, 0.0, 0.0, 100.0, 0.0)
    )
    assert not result.ok
    assert any("axis directions" in r for r in result.reasons)


# ---- registry --------------------------------------------------------


def test_registry_lookup_and_unknown_name() -> None:
    assert get_grid("g1_mollweide_100m") is G1_MOLLWEIDE_100M
    with pytest.raises(KeyError, match="immutable"):
        get_grid("g2_nope")


def test_registered_grids_copy_cannot_corrupt_the_registry() -> None:
    registered_grids()["g1_mollweide_100m"] = GridDefinition(
        crs="EPSG:6933", cell_size_m=1.0
    )
    assert get_grid("g1_mollweide_100m") is G1_MOLLWEIDE_100M


@pytest.mark.parametrize("x", [1234500.0, 500000.0, -2041000.0, 0.0])
def test_indices_survive_a_crs_round_trip(x: float) -> None:
    """floor() is discontinuous at every cell boundary, so a coordinate 2 ULP low would
    land in the PREVIOUS cell. Measured before the fix: 500000.0 round-tripped to
    499999.99999999994 and flipped col 5000 -> 4999 — a silent misassignment."""
    import pyproj

    g = G1_MOLLWEIDE_100M
    y = 3_000_000.0
    to_4326 = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    to_moll = pyproj.Transformer.from_crs(
        "EPSG:4326", "ESRI:54009", always_xy=True
    ).transform
    lon, lat = to_4326(x, y)
    x_round_trip, y_round_trip = to_moll(lon, lat)
    assert g.indices_for(x, y) == g.indices_for(x_round_trip, y_round_trip)


def test_quantisation_cannot_move_a_real_point_across_a_boundary() -> None:
    """The nanometre snap repairs round-trip noise only — a genuine interior point
    stays in its own cell, and a genuine boundary still starts the next one."""
    g = G1_MOLLWEIDE_100M
    assert g.indices_for(1_234_500.0, 0.0)[1] == 12345  # exactly on the boundary
    assert g.indices_for(1_234_599.9, 0.0)[1] == 12345  # just inside
    assert g.indices_for(1_234_600.0, 0.0)[1] == 12346  # next boundary
    assert g.indices_for(1_234_499.9, 0.0)[1] == 12344  # previous cell, genuinely


def test_deferred_grains_must_stay_congruent_with_a_100m_source() -> None:
    """A deferred grain that is not an integer multiple of the source pixel would send
    EVERY GHS-POP allocation down the fractional path — defeating the whole reason
    D-CRS chose Mollweide. 250 m (ratio 2.5) is therefore NOT a usable grain."""
    with rasterio.open(GHS_POP) as src:
        crs, transform = src.crs, src.transform
    for size in (200.0, 500.0, 1000.0):
        assert (
            GridDefinition(crs="ESRI:54009", cell_size_m=size)
            .congruence(crs, transform)
            .ok
        ), f"{size} m must nest in a 100 m source"
    assert (
        not GridDefinition(crs="ESRI:54009", cell_size_m=250.0)
        .congruence(crs, transform)
        .ok
    ), "250 m does not nest in 100 m — it must not be offered as a grain"


def test_the_g1_grain_ladder_nests_exactly(  # ADR 0009
) -> None:
    """The ladder shares g1's CRS and origin at integer multiples of 100 m, so
    every coarse cell is an exact k x k block of 100 m cells — the nesting rule
    ADR 0002 requires of deferred grains. Distinct geometry ⇒ distinct ids."""
    ladder = {
        "g1_mollweide_100m": 100.0,
        "g1_mollweide_200m": 200.0,
        "g1_mollweide_500m": 500.0,
        "g1_mollweide_1000m": 1000.0,
    }
    registered = registered_grids()
    ids = set()
    for name, size in ladder.items():
        grid = registered[name]
        assert grid.crs == "ESRI:54009"
        assert grid.cell_size_m == size
        assert (grid.origin_x_m, grid.origin_y_m) == (0.0, 0.0)
        assert size % 100.0 == 0.0
        ids.add(grid.grid_id)
    assert len(ids) == len(ladder)
