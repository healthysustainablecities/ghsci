"""Tier 2 — ``grid_method="canonical"``: allocation onto the registered ``g1`` lattice.

Exercises the Phase 2 wiring end to end on the real GHS-POP tile: project config field →
declared loader transport field → registry lookup → congruence gate → allocation →
stamped ``grid_id`` → ``derive`` self-validation. Both allocation paths are covered: the
aligned block-sum (GHS-POP as shipped, congruent with ``g1`` at *k*=1) and the off-frame
coverage-fraction path (the same tile rewritten 30 m off phase).

Every oracle here is deliberately **independent of the code under test**, because two
earlier "oracles" in this project turned out to be tautologies:

- aligned values are checked against ``rasterio.DatasetReader.index`` — rasterio's own
  answer to "which pixel is this?", so a systematic off-by-one in the strategy's block
  arithmetic cannot agree with it;
- off-frame values are checked against a plain-shapely coverage computation, not against
  exactextract, which would be circular;
- off-frame conservation uses an **area-weighted** reference over the union polygon,
  matching the estimator under test. A centre-based reference is a *different estimator*
  and mis-states an interior partition by ~1,300 people (ADR 0002, rev 1's defect).

And because global conservation is invariant under misplacement, the per-cell oracle has
its own mutation test proving a one-cell shift fails it.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pyproj
import pytest
import rasterio
import shapely.ops as sops
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry import box

from ghsci.loaders.builtins._grid_registry import get_grid, registered_grids
from ghsci.loaders.builtins._raster_grid_canonical import emit_canonical_grid
from ghsci.loaders.builtins.raster_grid import RasterGridLoader, RasterGridLoaderParams
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.settings.aggregation import CanonicalGridAggregation
from ghsci.settings.population import PopulationConfig
from ghsci.settings.threshold import Threshold
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureRow

# The ADR's tolerances and its independent coverage oracle live with the decision record's
# own measurements. Imported rather than restated: a second copy of a gate is a gate that
# drifts, and a second copy of an oracle stops being independent of the first.
from tests.unit.test_phase0_grid_decision_record import (
    ATOL_PER_CELL_PEOPLE,
    RTOL_OFF_FRAME,
    _brute_force_coverage_sums,
)

GRID_NAME = "g1_mollweide_100m"
GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)


#: Offsets (metres east / south of the tile's north-west corner) of the densest 2 km
#: block in the fixture — 57,047 people over 400 pixels, no NoData. Located by scanning
#: the tile, not guessed: an arbitrary interior window over this tile is ocean, where
#: every value is NoData and a conservation test is vacuously true.
_DENSE_EAST_M = 940_000.0
_DENSE_SOUTH_M = 752_000.0


def _aoi_4326(
    *,
    east_m: float = _DENSE_EAST_M,
    south_m: float = _DENSE_SOUTH_M,
    size_m: float = 2000.0,
) -> Any:
    """An interior AOI over the GHS-POP tile, expressed in EPSG:4326.

    Interior on purpose: a tile-edge AOI would test extent shortfall, which
    ``test_grid_allocation`` already covers, and would mask the value check here.
    """
    with rasterio.open(GHS_POP) as src:
        bounds = src.bounds
        to_4326 = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform
    min_x = bounds.left + east_m
    max_y = bounds.top - south_m
    return sops.transform(to_4326, box(min_x, max_y - size_m, min_x + size_m, max_y))


def _source_pixel(src: Any, grid: Any, row: int, col: int) -> float | None:
    """The single GHS-POP pixel under lattice cell ``(row, col)``, or ``None`` if NoData.

    Independent oracle: ``src.index`` is rasterio's own answer to "which pixel is this
    coordinate in?", so it cannot agree with a systematic off-by-one in the strategy's
    block offsets. Reads one pixel rather than the 10000×10000 band — the full read is
    400 MB and this runs once per cell.
    """
    min_x, min_y, max_x, max_y = grid.cell_bounds(row, col)
    src_row, src_col = src.index((min_x + max_x) / 2, (min_y + max_y) / 2)
    value = float(
        src.read(1, window=((src_row, src_row + 1), (src_col, src_col + 1)))[0, 0]
    )
    return None if value == src.nodata else value


def _ctx(tmp_path: Path, params: dict[str, Any]) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params=params,
        started_at=datetime.now(UTC),
    )


def _canonical_params(source_path: str | Path = GHS_POP, **overrides: Any) -> dict:
    base: dict[str, Any] = {
        "source_path": str(source_path),
        "feature_type_id": str(uuid4()),
        "grid_method": "canonical",
        "active_grid_name": GRID_NAME,
        "dataset_id": "ghs_pop_2023a",
        "value_semantics": "count",
        "attribute_key": "population_total",
        "unit": "people",
        "nodata_policy": "zero",
        "validate_as_cog": False,
    }
    base.update(overrides)
    return base


def _run(
    tmp_path: Path, aoi: Any, _analysis: Any | None = None, **overrides: Any
) -> tuple[Any, Any, Any]:
    """``aoi`` is the ACQUISITION region; ``_analysis`` narrows the analysis region.

    Passing ``_analysis`` is what creates buffer-only cells — cells inside the acquisition
    region with no analysis overlap, whose missing data is never an error. Left ``None``
    the two coincide and every cell participates, which is the right default for the value
    oracles but exercises none of the buffer branches.
    """
    params_dict = _canonical_params(**overrides)
    ctx = _ctx(tmp_path, params_dict)
    params = RasterGridLoaderParams.model_validate(params_dict)
    return emit_canonical_grid(
        ctx,
        params,
        aoi,
        FeatureTypeId(uuid4()),
        DataSourceId(uuid4()),  # type: ignore[arg-type]
        analysis_region_polygon_4326=_analysis,
        analysis_region_id=DataSourceId(uuid4()) if _analysis is not None else None,  # type: ignore[arg-type]
    )


# ---- config → loader transport -----------------------------------


@pytest.mark.unit
def test_aggregation_config_transports_active_grid_name() -> None:
    """The resolver threads the typed sections by ``model_dump()`` spreads into an
    ``extra="forbid"`` model — so the fields must exist on BOTH sides (with one
    ``method`` → ``grid_method`` rename) or apply fails. Mirrors the exact
    spread in ``apply_resolution.raster_grid_params``."""
    aggregation = CanonicalGridAggregation(
        method="canonical", active_grid_name=GRID_NAME
    )
    dumped = {
        "grid_method": aggregation.method,
        **aggregation.model_dump(mode="json", exclude={"method"}),
        **PopulationConfig().model_dump(mode="json", exclude={"threshold"}),
    }
    assert dumped["active_grid_name"] == GRID_NAME
    params = RasterGridLoaderParams(
        source_path="/x.tif",
        feature_type_id=str(uuid4()),
        dataset_id="ghs_pop_2023a",
        value_semantics="count",
        nodata_policy="zero",
        **dumped,
    )
    assert params.active_grid_name == GRID_NAME
    assert params.grid_method == "canonical"
    assert params.round_value is False


@pytest.mark.unit
def test_canonical_requires_active_grid_name() -> None:
    with pytest.raises(ValidationError, match="requires active_grid_name"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="canonical",
            dataset_id="ghs_pop_2023a",
            value_semantics="count",
            nodata_policy="zero",
        )


@pytest.mark.unit
def test_unknown_grid_name_is_a_config_error() -> None:
    with pytest.raises(ValidationError, match="Unknown grid 'not_a_grid'"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="canonical",
            active_grid_name="not_a_grid",
            dataset_id="ghs_pop_2023a",
            value_semantics="count",
            nodata_policy="zero",
        )


@pytest.mark.unit
def test_active_grid_name_without_canonical_is_rejected() -> None:
    """A silently ignored grid id is how a project comes to believe it is canonical."""
    with pytest.raises(ValidationError, match="is set but grid_method"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            active_grid_name=GRID_NAME,
        )


@pytest.mark.unit
def test_canonical_rejects_enabled_ingestion_threshold() -> None:
    """Canonical features carry no value attribute, so the Filter phase would find
    nothing to compare and degrade to ``on_missing`` instead of thresholding."""
    with pytest.raises(
        ValidationError, match="does not support an ingestion threshold"
    ):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="canonical",
            active_grid_name=GRID_NAME,
            threshold=Threshold(enabled=True, value=1.0),
        )


@pytest.mark.unit
def test_canonical_rejects_uncertified_or_non_count_semantics() -> None:
    with pytest.raises(ValidationError, match="requires dataset_id"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="canonical",
            active_grid_name=GRID_NAME,
            value_semantics="count",
        )
    with pytest.raises(ValidationError, match="requires value_semantics='count'"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="canonical",
            active_grid_name=GRID_NAME,
            dataset_id="ghs_pop_2023a",
            value_semantics="density",
            nodata_policy="zero",
        )


def test_custom_dataset_requires_a_full_lowercase_sha256_identity() -> None:
    base = _canonical_params(
        dataset_id="custom:not-a-content-sha256",
        nodata_policy="error",
    )
    with pytest.raises(ValidationError, match="lowercase-64-character-sha256"):
        RasterGridLoaderParams.model_validate(base)


def test_custom_dataset_identity_is_bound_to_runtime_source_bytes(
    tmp_path: Path,
) -> None:
    params_dict = _canonical_params(
        dataset_id=f"custom:{'a' * 64}",
        nodata_policy="error",
    )
    params = RasterGridLoaderParams.model_validate(params_dict)
    ctx = _ctx(tmp_path, params.model_dump(mode="json")).model_copy(
        update={"source_content_sha256": "b" * 64}
    )

    with pytest.raises(ValueError, match="not bound to the raster"):
        RasterGridLoader().derive(ctx, {})


@pytest.mark.unit
def test_canonical_rejects_rounding_and_foreign_grid_knobs() -> None:
    base = _canonical_params()
    with pytest.raises(ValidationError, match="round_value=True"):
        RasterGridLoaderParams.model_validate({**base, "round_value": True})
    with pytest.raises(ValidationError, match="grid_size_m/grid_crs"):
        RasterGridLoaderParams.model_validate({**base, "grid_size_m": 100.0})


# ---- emission ------------------------------------------------------


@pytest.mark.unit
def test_canonical_stamps_grid_identity_on_every_cell(tmp_path: Path) -> None:
    cells, observations, relationships = _run(tmp_path, _aoi_4326())
    grid = get_grid(GRID_NAME)

    assert cells, "the interior AOI must produce cells"
    assert len(observations) == len(cells)
    assert len(relationships) <= len(cells)
    for cell in cells:
        attrs = cell.attributes_json
        assert attrs["grid_id"] == grid.grid_id
        assert attrs["grid_method"] == "canonical"
        assert attrs["grid_size_m"] == 100.0
        assert attrs["cell_key"] == grid.cell_key(attrs["row"], attrs["col"])
        assert cell.source_record_ref == grid.record_ref(attrs["row"], attrs["col"])


@pytest.mark.unit
def test_canonical_feature_attributes_carry_no_dataset_value(tmp_path: Path) -> None:
    """ADR 0002 attribute contract: feature content must be stable across vintages.

    A stamped ``population_total`` would change the feature's bytes every release, so
    SCD-2 would mint a new row version for a cell whose geometry never moved."""
    cells, observations, _ = _run(tmp_path, _aoi_4326())
    for cell in cells:
        assert "population_total" not in cell.attributes_json
    # The value still exists — on the observation, where vintage belongs.
    assert any(obs.value_numeric is not None for obs in observations)
    assert all(obs.attribute_key == "population_total" for obs in observations)


@pytest.mark.unit
def test_canonical_values_match_rasterio_own_pixel_lookup(tmp_path: Path) -> None:
    """At k=1 every canonical cell is exactly one GHS-POP pixel.

    The oracle is ``rasterio.DatasetReader.index`` on the cell centre — an independent
    implementation of "which pixel is this?", so a systematic off-by-one in the block
    offsets cannot agree with it by construction.
    """
    cells, observations, _ = _run(tmp_path, _aoi_4326())
    grid = get_grid(GRID_NAME)

    checked = 0
    with rasterio.open(GHS_POP) as src:
        for cell, obs in zip(cells, observations, strict=True):
            row, col = cell.attributes_json["row"], cell.attributes_json["col"]
            expected = _source_pixel(src, grid, row, col)
            if expected is None:
                continue
            assert obs.value_numeric == pytest.approx(expected, abs=0.0), (
                f"cell ({row}, {col}) allocated {obs.value_numeric} but its source "
                f"pixel holds {expected}"
            )
            checked += 1
    assert checked > 100, f"only {checked} cells checked — the AOI is too small to bite"


@pytest.mark.unit
def test_canonical_conserves_the_aoi_total(tmp_path: Path) -> None:
    """Σ(cells) == Σ(the source pixels they cover), exactly — k=1 block-sums are a
    permutation of the source, so anything but exact equality means cells were dropped,
    duplicated or misindexed."""
    cells, observations, _ = _run(tmp_path, _aoi_4326())
    grid = get_grid(GRID_NAME)

    with rasterio.open(GHS_POP) as src:
        source_total = sum(
            _source_pixel(
                src, grid, cell.attributes_json["row"], cell.attributes_json["col"]
            )
            or 0.0
            for cell in cells
        )

    allocated = sum(obs.value_numeric or 0.0 for obs in observations)
    assert allocated == pytest.approx(source_total, rel=1e-12)
    assert allocated > 0.0, "a zero-population AOI would make this test vacuous"


@pytest.mark.unit
def test_cell_geometry_area_matches_stamped_area(tmp_path: Path) -> None:
    """The stored footprint and the stamped ``area_km2`` must agree — density divides
    by the stamped value and would otherwise be quietly wrong."""
    from ghsci.roi._geometry import geodesic_area_km2

    cells, _, _ = _run(tmp_path, _aoi_4326())
    for cell in cells[:20]:
        geom = shapely.wkb.loads(bytes.fromhex(cell.geometry_wkb_hex))
        assert cell.attributes_json["area_km2"] == pytest.approx(
            geodesic_area_km2(geom), rel=1e-9
        )


# ---- the congruence gate + the off-frame path ----------------------

#: Phase offset applied to the off-frame fixture, in metres. Not a half pixel: 30/100
#: gives asymmetric 0.7/0.3 coverage fractions per axis, so a transposed or 0.5-assuming
#: implementation cannot pass by symmetry.
_PHASE_OFFSET_M = 30.0

#: Both allocation paths, from the same bytes. Every decoding test runs under both:
#: asserting them on the aligned path alone is how a mask that only the aligned path
#: honoured passed for a whole release.
_BOTH_PATHS = pytest.mark.parametrize(
    "phase_offset_m", [0.0, _PHASE_OFFSET_M], ids=["aligned", "off_frame"]
)

#: Pre-scanned non-zero pixel, comfortably interior to ``_off_phase_aoi`` at both phases.
_EDGE_CASE_PIXEL = (133, 213)


def _total(observations: Any) -> float:
    return math.fsum(o.value_numeric or 0.0 for o in observations)


def _off_phase_raster(
    tmp_path: Path,
    *,
    size: int = 400,
    name: str = "off_phase.tif",
    phase_offset_m: float = _PHASE_OFFSET_M,
    mask_pixel: tuple[int, int] | None = None,
    scales: tuple[float, ...] | None = None,
    inf_pixel: tuple[int, int] | None = None,
    nodata_pixel: tuple[int, int] | None = None,
) -> tuple[Path, Any, Any]:
    """Real GHS-POP values on a lattice shifted ``_PHASE_OFFSET_M`` off ``g1``'s phase.

    Same CRS, same 100 m grain, same numbers — only the phase differs, so congruence
    fails on exactly one clause and the off-frame path is what gets exercised. Synthetic
    values would not do: the conservation residual scales with the population in the
    boundary pixels, so a uniform raster makes the check pass for the wrong reason.

    ``mask_pixel`` / ``scales`` / ``inf_pixel`` / ``nodata_pixel`` inject decoding edge
    cases used to prove that alignment does not change masks, physical values, or
    finite-value rules. Pass ``phase_offset_m=0.0`` for the aligned path — but only ever
    alongside the off-phase case, because the whole point of these inputs is that the two
    paths must agree, and every one of them was once asserted on the aligned path alone.

    ``nodata_pixel`` exists because the GHS-POP window this copies has **no** NoData
    pixels at all (measured: 0 of 160,000), so scale-times-NoData — where exactextract
    reports no NoData sentinel and the raw value leaks — could not otherwise be reached.
    """
    from rasterio.windows import Window

    path = tmp_path / name
    with rasterio.open(GHS_POP) as src:
        window = Window(9200, 7400, size, size)  # over the dense block
        data = src.read(1, window=window, masked=False)
        base = src.window_transform(window)
        profile = src.profile.copy()
        crs = src.crs
        nodata = src.nodata
    transform = rasterio.Affine(
        base.a,
        base.b,
        base.c + phase_offset_m,
        base.d,
        base.e,
        base.f - phase_offset_m,
    )
    block = 16 * max(1, min(16, size // 16))  # TIFF blocks must be multiples of 16
    profile.update(
        height=size,
        width=size,
        transform=transform,
        tiled=True,
        blockxsize=block,
        blockysize=block,
    )
    if inf_pixel is not None:
        data = data.astype("float64")
        data[inf_pixel] = np.inf
        profile.update(dtype="float64")
    if nodata_pixel is not None:
        data = data.astype("float64")
        data[nodata_pixel] = nodata
        profile.update(dtype="float64")
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data, 1)
        if scales is not None:
            dst.scales = scales
        if mask_pixel is not None:
            mask = np.full((size, size), 255, dtype="uint8")
            mask[mask_pixel] = 0
            dst.write_mask(mask)
    values = np.where((data != nodata) & ~np.isnan(data), data, 0.0).astype("float64")
    return path, transform, (values, crs)


def _off_phase_aoi(
    transform: Any,
    *,
    row_inset: int = 112,
    col_inset: int = 192,
    span: int = 48,
) -> Any:
    """An AOI strictly INTERIOR to the off-phase raster, in EPSG:4326.

    Interior matters. On a partition that *contains* the raster, every pixel is both fully
    allocated and fully counted, so any reference agrees and the test proves nothing — that
    is precisely the mistake ADR 0002 rev 1 made. An interior boundary cuts through
    populated pixels, which is where the two estimators can disagree.

    The 48×48 window surrounds ``_EDGE_CASE_PIXEL`` in the same real 400×400 GHS-POP
    block used by the original 160×160 fixture. It retains heterogeneous populated
    boundary pixels and more than 1,000 candidate cells, while avoiding 11× redundant
    exactextract and geometry work in every decoding-policy test.
    """
    with rasterio.open(GHS_POP) as src:
        to_4326 = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform
    x0 = transform.c + col_inset * 100.0
    y0 = transform.f - row_inset * 100.0
    return sops.transform(to_4326, box(x0, y0 - span * 100.0, x0 + span * 100.0, y0))


@pytest.mark.unit
def test_congruent_and_off_frame_take_different_paths(tmp_path: Path) -> None:
    """Lineage must name the estimator that produced each number.

    The two are only comparable under a matching reference, so a downstream conservation
    check that cannot tell them apart is checking nothing."""
    _, observations, _ = _run(tmp_path, _aoi_4326())
    assert {o.lineage_json["allocation"] for o in observations} == {"aligned_block_sum"}
    assert all(o.lineage_json["block_shape"] == [1, 1] for o in observations)

    path, transform, _ = _off_phase_raster(tmp_path)
    _, off_obs, _ = _run(tmp_path, _off_phase_aoi(transform), source_path=path)
    assert {o.lineage_json["allocation"] for o in off_obs} == {
        "off_frame_coverage_fraction"
    }
    # The residual that routed it is stamped, so a product drifting off-frame between
    # vintages is visible in the data rather than merely rerouted.
    for obs in off_obs:
        assert obs.lineage_json["congruence_residual_m"] == pytest.approx(
            [_PHASE_OFFSET_M, _PHASE_OFFSET_M], abs=1e-6
        )
    assert all(o.lineage_json["block_shape"] is None for o in off_obs)


@pytest.mark.unit
def test_off_frame_conserves_against_a_matching_reference(tmp_path: Path) -> None:
    """ADR 0002 tolerance row 4, at the loader level.

    The reference MUST be computed with the same estimator as the cells — area-weighted
    over the union polygon. Rev 1 of the record used a centre-based reference against
    area-weighted allocation and called the difference a conservation error; on an
    interior partition that mis-states 1,334 people (4.3e-03), 43,388x the gate.
    """
    import geopandas as gpd
    from exactextract import exact_extract

    path, transform, (_values, crs) = _off_phase_raster(tmp_path)
    cells, observations, _ = _run(tmp_path, _off_phase_aoi(transform), source_path=path)
    grid = get_grid(GRID_NAME)

    allocated = math.fsum(o.value_numeric or 0.0 for o in observations)
    assert allocated > 0.0, "an empty AOI would make this vacuous"

    footprints = [
        box(*grid.cell_bounds(c.attributes_json["row"], c.attributes_json["col"]))
        for c in cells
    ]
    union = gpd.GeoSeries(footprints, crs=grid.crs).union_all()
    reference = exact_extract(
        str(path),
        gpd.GeoDataFrame({"i": [0]}, geometry=[union], crs=grid.crs),
        ["sum"],
        output="pandas",
    )["sum"].to_numpy(dtype="float64")[0]

    rel = abs(allocated - reference) / reference
    assert rel <= RTOL_OFF_FRAME, (
        f"off-frame conservation {rel:.3e} exceeds rtol={RTOL_OFF_FRAME}"
    )


@pytest.mark.unit
def test_off_frame_per_cell_oracle_in_people(tmp_path: Path) -> None:
    """ADR 0002 tolerance row 9 — the check that actually catches misplacement.

    Global conservation is INVARIANT under a whole-lattice shift, so it cannot tell
    "allocated correctly" from "allocated consistently into the wrong cells". This can:
    every cell is compared against an independent plain-shapely coverage computation, in
    absolute people. Checking exactextract against exactextract would be circular.
    """
    path, transform, (values, _crs) = _off_phase_raster(tmp_path)
    cells, observations, _ = _run(tmp_path, _off_phase_aoi(transform), source_path=path)
    grid = get_grid(GRID_NAME)

    footprints = [
        box(*grid.cell_bounds(c.attributes_json["row"], c.attributes_json["col"]))
        for c in cells
    ]
    oracle = _brute_force_coverage_sums(footprints, values, transform)
    got = np.array([o.value_numeric or 0.0 for o in observations], dtype="float64")

    worst = float(np.abs(got - oracle).max())
    assert worst <= ATOL_PER_CELL_PEOPLE, (
        f"worst per-cell off-frame disagreement {worst:.3e} people exceeds "
        f"{ATOL_PER_CELL_PEOPLE}"
    )
    assert oracle.max() > 1.0, "an all-zero AOI would make this vacuous"


@pytest.mark.unit
def test_off_frame_oracle_catches_a_one_cell_shift(tmp_path: Path) -> None:
    """The oracle must actually bite — a gate nothing can fail is not a gate.

    Compares the emitted values against the oracle for the cell ONE COLUMN over. Global
    conservation is unmoved by that shift; the per-cell oracle must reject it loudly."""
    path, transform, (values, _crs) = _off_phase_raster(tmp_path)
    cells, observations, _ = _run(tmp_path, _off_phase_aoi(transform), source_path=path)
    grid = get_grid(GRID_NAME)

    shifted = [
        box(*grid.cell_bounds(c.attributes_json["row"], c.attributes_json["col"] + 1))
        for c in cells
    ]
    oracle = _brute_force_coverage_sums(shifted, values, transform)
    got = np.array([o.value_numeric or 0.0 for o in observations], dtype="float64")
    worst = float(np.abs(got - oracle).max())
    assert worst > ATOL_PER_CELL_PEOPLE * 1e3, (
        f"a one-cell shift only moved the worst cell by {worst:.3e} people — the oracle "
        "has no separation and proves nothing"
    )


@pytest.mark.unit
def test_off_frame_densification_is_converged() -> None:
    """Pins ``_DENSIFY_DIVISOR``. A lattice cell is a rectangle in the GRID's CRS; in the
    raster's CRS its edges curve, and transforming only the corners hands exactextract a
    polygon that is not the cell — biasing every boundary pixel's coverage fraction.

    Asserts the divisor is past convergence for the CRSs and latitudes the record covers,
    so a coarser grid or a wilder raster projection fails here rather than silently
    shaving boundary cells."""
    import shapely

    from ghsci.loaders.builtins._grid_allocation import _DENSIFY_DIVISOR

    grid = get_grid(GRID_NAME)
    for row, col in ((0, -20410), (-37000, -11010), (-68000, -5000)):  # ~0°, 33°, 61°N
        cell = box(*grid.cell_bounds(row, col))
        for target in ("EPSG:4326", "EPSG:6933", "EPSG:3857"):
            to_target = pyproj.Transformer.from_crs(
                grid.crs, target, always_xy=True
            ).transform
            chosen = sops.transform(
                to_target,
                shapely.segmentize(
                    cell, max_segment_length=grid.cell_size_m / _DENSIFY_DIVISOR
                ),
            ).area
            finer = sops.transform(
                to_target,
                shapely.segmentize(
                    cell, max_segment_length=grid.cell_size_m / (_DENSIFY_DIVISOR * 8)
                ),
            ).area
            # Measured worst case across these nine combinations: 2.107e-12 relative —
            # float64 noise on a degree²-scale area, at the ULP level. The gate sits ~47x
            # above that and four orders below the 1e-6 extent tolerance that consumes it.
            assert abs(chosen - finer) / finer < 1e-10, (
                f"{target} at cell ({row}, {col}) is not converged at "
                f"cell/{_DENSIFY_DIVISOR}"
            )


@pytest.mark.unit
@_BOTH_PATHS
def test_a_nodata_override_means_the_same_thing_on_both_paths(
    tmp_path: Path, phase_offset_m: float
) -> None:
    """``params.nodata`` masks the same pixels whichever allocator runs.

    This replaces a test that asserted the off-frame path REJECTS an override. That
    rejection was correct while exactextract read the sentinel from the raster's own
    metadata — an override honoured on one path and ignored on the other is worse than
    an error. Since the two paths share one decoder the override is applied before
    exactextract sees a sample, so rejecting it would itself make the same config
    succeed on-phase and fail off-phase, which is the asymmetry the guard existed to
    prevent.

    The fixture's own NoData sentinel is -200.0, so overriding to a value that is present
    in the data is what makes this bite: the override must remove population, not merely
    be accepted.
    """
    path, transform, (values, _) = _off_phase_raster(
        tmp_path, name="override.tif", phase_offset_m=phase_offset_m
    )
    aoi = _off_phase_aoi(transform)
    _, plain, _ = _run(tmp_path, aoi, source_path=path)

    # Override to a value the raster actually contains, so it has work to do.
    present = float(values[_EDGE_CASE_PIXEL])
    _, overridden, _ = _run(tmp_path, aoi, source_path=path, nodata=present)

    assert _total(overridden) < _total(plain), (
        f"overriding nodata to {present}, a value present in the band, removed nothing "
        "— the override never reached the allocator"
    )


@pytest.mark.unit
@pytest.mark.parametrize(("policy", "over_nodata"), [("zero", 0.0), ("missing", None)])
def test_off_frame_zero_coverage_follows_the_policy(
    tmp_path: Path, policy: str, over_nodata: float | None
) -> None:
    """A buffer cell with nothing valid under it follows ``nodata_policy`` (and is never
    a dead run); one off the raster is ``None`` whatever the policy.

    ``sum`` returns 0.0 for no valid coverage, so validity must be resolved from the
    separately measured area rather than inferred from the aggregate value: under
    ``missing`` the cell over the NoData pixel must come back unknown, not 0.0.
    """
    from ghsci.loaders.builtins._grid_allocation import allocate_off_frame

    path = tmp_path / "intensive.tif"
    data = np.full((4, 4), 300.0)
    data[3, 3] = -200.0  # the only NoData pixel
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float64",
        crs="ESRI:54009",
        transform=rasterio.Affine(100.0, 0.0, 0.0, 0.0, -100.0, 400.0),
        nodata=-200.0,
    ) as dst:
        dst.write(data, 1)

    cells = [
        box(0.0, 300.0, 100.0, 400.0),  # participating, fully valid
        box(300.0, 0.0, 400.0, 100.0),  # buffer-only, over the NoData pixel
        box(5000.0, 5000.0, 5100.0, 5100.0),  # buffer-only, off the raster
    ]
    with rasterio.open(path) as src:
        got = allocate_off_frame(
            cells,
            src=src,
            grid_crs="ESRI:54009",
            params=RasterGridLoaderParams(
                source_path=str(path),
                feature_type_id=str(uuid4()),
                nodata_policy=policy,
            ),
            analysis_overlaps=[1.0, 0.0, 0.0],
            record_refs=["inside", "over_nodata", "off_raster"],
        )

    assert [a.value for a in got] == [300.0, over_nodata, None]
    assert got[2].outside_pixels == pytest.approx(1.0)


@pytest.mark.unit
def test_off_frame_extent_shortfall_raises_for_a_participating_cell(
    tmp_path: Path,
) -> None:
    """The raster stopping short is a provisioning failure, not a partial value — and it
    is not NoData. Aggregating the covered part alone understates the cell in silence."""
    path, transform, _ = _off_phase_raster(tmp_path, size=60)
    # An AOI deliberately hanging off the raster's eastern edge.
    with rasterio.open(GHS_POP) as src:
        to_4326 = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform
    x1 = transform.c + 60 * 100.0
    y0 = transform.f - 1000.0
    aoi = sops.transform(to_4326, box(x1 - 1000.0, y0 - 1000.0, x1 + 1000.0, y0))
    with pytest.raises(ValueError, match="extends beyond the source raster"):
        _run(tmp_path, aoi, source_path=path)


# ---- a genuinely geographic source (ADR 0002 row 5) -----------------

#: WorldPop's actual grain. Chosen over a round number so the lattice cannot land on a
#: whole multiple of it by luck.
_ARCSEC3 = 1.0 / 1200.0


def _worldpop_style_raster(tmp_path: Path) -> tuple[Path, Any, Any]:
    """A WorldPop-shaped EPSG:4326 count raster over the GHS-POP dense block.

    Every other off-frame fixture in this file shares ``g1``'s CRS, which makes
    ``allocate_off_frame``'s ``to_raster`` the identity and ``shapely.segmentize`` a no-op
    on the result — so deleting the reprojection and the densification outright left the
    whole suite green. Nothing here measured what the module docstring calls the load-
    bearing step: in a geographic plane a Mollweide square's edges are *curves*, and a
    straight-chord approximation misstates the footprint (measured: 3.5e-07 of a 100 m
    cell's area at 26.6°N). That error is per-cell and cancels across shared interior
    edges, so it takes the per-cell oracle to see it — conservation never will.

    Values are resampled real GHS-POP numbers, not a constant: coverage-fraction error
    scales with the population in the boundary pixels, so a uniform raster would pass a
    conservation check for the wrong reason. The interior NoData rectangle is what gives
    the ``count(coverage_weight=area_cartesian)`` accounting something to be wrong about.

    Returns the path, the affine, the NoData rectangle and the populated block, each as
    ``(lon0, lat0, lon1, lat1)``. Both are derived, not measured off the output: an AOI
    chosen by scanning the fixture for population would drift with the fixture.
    """
    from rasterio.windows import Window

    with rasterio.open(GHS_POP) as src:
        window = Window(9200, 7400, 400, 400)
        block = src.read(1, window=window, masked=False).astype("float64")
        base = src.window_transform(window)
        to_4326 = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform
        source_nodata = src.nodata

    footprint = sops.transform(
        to_4326, box(base.c, base.f - 40_000.0, base.c + 40_000.0, base.f)
    )
    lon0, _, lon1, lat1 = footprint.bounds
    # Snap the origin onto the 3-arcsec graticule, the way a real WorldPop tile sits.
    lon0 = math.floor(lon0 / _ARCSEC3) * _ARCSEC3
    lat1 = math.ceil(lat1 / _ARCSEC3) * _ARCSEC3
    width = int(math.ceil((lon1 - lon0) / _ARCSEC3))
    height = int(math.ceil((lat1 - footprint.bounds[1]) / _ARCSEC3))

    rows = (np.arange(height) * block.shape[0] // height).clip(0, block.shape[0] - 1)
    cols = (np.arange(width) * block.shape[1] // width).clip(0, block.shape[1] - 1)
    data = block[rows[:, None], cols[None, :]].copy()
    data[data == source_nodata] = 0.0

    nodata = -200.0
    r0, r1 = height // 3, height // 3 + height // 6
    c0, c1 = width // 3, width // 3 + width // 6
    data[r0:r1, c0:c1] = nodata

    transform = rasterio.Affine(_ARCSEC3, 0.0, lon0, 0.0, -_ARCSEC3, lat1)
    path = tmp_path / "worldpop_style_4326.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float64",
        crs="EPSG:4326",
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(data, 1)

    def bbox(row_lo: int, row_hi: int, col_lo: int, col_hi: int) -> tuple[float, ...]:
        return (
            lon0 + col_lo * _ARCSEC3,
            lat1 - row_hi * _ARCSEC3,
            lon0 + col_hi * _ARCSEC3,
            lat1 - row_lo * _ARCSEC3,
        )

    # The dense 2 km block sits 200 px east and 120 px south of this window's origin
    # (``_DENSE_EAST_M``/``_DENSE_SOUTH_M`` minus the window offset), carried through the
    # resample. Everything else in the window is ocean, where a conservation check is
    # vacuously true — the same trap ``_aoi_4326`` documents.
    dense = bbox(
        120 * height // 400,
        140 * height // 400,
        200 * width // 400,
        220 * width // 400,
    )
    return path, transform, bbox(r0, r1, c0, c1), dense


@pytest.mark.unit
def test_off_frame_allocates_a_geographic_source(tmp_path: Path) -> None:
    """ADR 0002 tolerance row 5, measured through the loader for the first time.

    Row 5 was argued from unit-level reasoning about the degree plane and never run
    end to end, so the reprojection into the raster's CRS had no test that could fail.
    Deleting ``sops.transform(to_raster, ...)`` hands exactextract polygons in Mollweide
    metres (x ~= -1.16e6) against a raster bounded in degrees (-11.99..-11.55): every
    cell scores zero coverage and every participating one raises. That is what this
    catches — before a WorldPop ingestion catches it in production.

    The reference is the same estimator over the union of the emitted footprints,
    reprojected and densified the same way. A reference computed in a different plane
    would be a different estimator, which is ADR rev 1's defect.
    """
    import geopandas as gpd
    from exactextract import exact_extract

    path, _transform, _hole, dense = _worldpop_style_raster(tmp_path)

    cells, observations, _ = _run(
        tmp_path,
        box(*dense),
        source_path=path,
        dataset_id=f"custom:{'a' * 64}",
    )
    grid = get_grid(GRID_NAME)

    assert {o.lineage_json["allocation"] for o in observations} == {
        "off_frame_coverage_fraction"
    }
    allocated = math.fsum(o.value_numeric or 0.0 for o in observations)
    assert allocated > 0.0, "an empty AOI would make this vacuous"

    footprints = [
        box(*grid.cell_bounds(c.attributes_json["row"], c.attributes_json["col"]))
        for c in cells
    ]
    to_4326 = pyproj.Transformer.from_crs(
        grid.crs, "EPSG:4326", always_xy=True
    ).transform
    union = gpd.GeoSeries(footprints, crs=grid.crs).union_all()
    union_4326 = sops.transform(
        to_4326, shapely.segmentize(union, max_segment_length=25.0)
    )
    reference = exact_extract(
        str(path),
        gpd.GeoDataFrame({"i": [0]}, geometry=[union_4326], crs="EPSG:4326"),
        ["sum"],
        output="pandas",
    )["sum"].to_numpy(dtype="float64")[0]

    rel = abs(allocated - reference) / reference
    assert rel <= RTOL_OFF_FRAME, (
        f"ADR row 5: geographic-source conservation {rel:.3e} exceeds "
        f"rtol={RTOL_OFF_FRAME} ({allocated:.3f} allocated vs {reference:.3f} reference)"
    )


@pytest.mark.unit
def test_off_frame_per_cell_oracle_on_a_geographic_source(tmp_path: Path) -> None:
    """Conservation cannot see the reprojection's shape error — a per-cell oracle can.

    Measured: dropping densification entirely (transforming only the four corners)
    perturbs a 100 m cell's reprojected footprint by 3.5e-07 of its area, yet leaves
    conservation at 2.2e-09 against a 1e-07 gate. Interior cell edges are shared, so
    every error one cell gains its neighbour loses and the union total is untouched.
    That is why the no-densification mutant survived every conservation test in this
    file and had to be caught here instead.

    The reference densifies at ``cell/256`` — 32x finer than ``_DENSIFY_DIVISOR`` — so it
    is a converged footprint rather than a restatement of the estimator's own
    approximation, and the per-pixel coverage sum is plain shapely, not exactextract.
    """
    path, transform, _hole, dense = _worldpop_style_raster(tmp_path)

    cells, observations, _ = _run(
        tmp_path,
        box(*dense),
        source_path=path,
        dataset_id=f"custom:{'a' * 64}",
    )
    grid = get_grid(GRID_NAME)
    with rasterio.open(path) as src:
        values = src.read(1, masked=False).astype("float64")
        values[values == src.nodata] = 0.0

    to_4326 = pyproj.Transformer.from_crs(
        grid.crs, "EPSG:4326", always_xy=True
    ).transform
    converged = [
        sops.transform(
            to_4326,
            shapely.segmentize(
                box(
                    *grid.cell_bounds(
                        c.attributes_json["row"], c.attributes_json["col"]
                    )
                ),
                max_segment_length=grid.cell_size_m / 256.0,
            ),
        )
        for c in cells
    ]
    expected = _brute_force_coverage_sums(converged, values, transform)
    got = np.array([o.value_numeric or 0.0 for o in observations], dtype="float64")

    linf = float(np.abs(got - expected).max())
    assert linf <= ATOL_PER_CELL_PEOPLE, (
        f"per-cell allocation on a geographic source disagrees with a converged "
        f"independent coverage computation by {linf:.3e} people (L-inf), over the "
        f"{ATOL_PER_CELL_PEOPLE} people gate"
    )


@pytest.mark.unit
def test_off_frame_coverage_accounting_holds_in_the_degree_plane(
    tmp_path: Path,
) -> None:
    """The ``count(coverage_weight=area_cartesian)`` -> valid/nodata -> pixel chain, on a
    source where a degree is not a metre.

    No off-frame fixture contained a single NoData pixel, and ``nodata_policy="zero"``
    makes the cell *value* insensitive to one, so three separate mutations to this chain
    all shipped green: unweighted ``count`` (a sum of coverage fractions, not an area),
    ``nodata_area = 0.0``, and ``pixel_area = 1.0``. In a geographic plane the gap is
    enormous — a 3-arcsec pixel is ~6.9e-7 deg^2 against ~1e4 m^2 — so the stamped
    pixel counts are where it has to be caught.

    The oracle is geodesic, not planar: ``Geod`` measures the pixel's true ground size at
    this latitude and the expected count follows from 100 m / that. It never divides one
    degree-space area by another, so it cannot agree with a broken degree-plane ratio.
    """
    path, _transform, hole, _dense = _worldpop_style_raster(tmp_path)
    lon_w, _lat_s, _lon_e, lat_n = hole
    # Straddle the hole's north-west corner: some cells all-valid, some part NoData.
    aoi = box(lon_w - 0.012, lat_n - 0.012, lon_w + 0.012, lat_n + 0.012)

    _cells, observations, _ = _run(
        tmp_path,
        aoi,
        source_path=path,
        dataset_id=f"custom:{'a' * 64}",
    )

    lat_mid = lat_n
    geod = pyproj.Geod(ellps="WGS84")
    _, _, px_lon_m = geod.inv(0.0, lat_mid, _ARCSEC3, lat_mid)
    _, _, px_lat_m = geod.inv(0.0, lat_mid, 0.0, lat_mid + _ARCSEC3)
    expected = (100.0 / px_lon_m) * (100.0 / px_lat_m)

    interior = [
        o
        for o in observations
        if o.lineage_json["outside_pixels"] < 1e-9
        and o.lineage_json["nodata_pixels"] < 1e-9
    ]
    assert len(interior) > 50, f"only {len(interior)} all-valid cells — AOI too small"
    for obs in interior:
        assert obs.lineage_json["valid_pixels"] == pytest.approx(expected, rel=0.02), (
            f"a fully valid cell covers {obs.lineage_json['valid_pixels']} source pixels; "
            f"a 100 m cell over a {px_lon_m:.1f} x {px_lat_m:.1f} m pixel covers "
            f"{expected:.4f}. The degree-plane area chain is not measuring pixels."
        )

    holed = [o for o in observations if o.lineage_json["nodata_pixels"] > 1e-9]
    assert len(holed) > 5, (
        f"only {len(holed)} cells see the NoData hole — the accounting is unexercised, "
        "which is exactly how `nodata_area = 0.0` shipped green"
    )
    for obs in holed:
        total = obs.lineage_json["valid_pixels"] + obs.lineage_json["nodata_pixels"]
        assert total == pytest.approx(expected, rel=0.02), (
            f"valid+nodata = {total} but the cell covers {expected:.4f} pixels — the "
            "NoData portion is not being accounted against the same denominator"
        )


# ---- the two paths must not disagree about the same bytes -----------


@pytest.mark.unit
@_BOTH_PATHS
def test_canonical_honours_a_mask_band_source(
    tmp_path: Path, phase_offset_m: float
) -> None:
    """A dataset mask is a first-class validity signal, not an unsupported encoding.

    The assertion is the masked pixel's *exact* value, not merely "less than": a
    ``masked < base`` test passes on any under-count, including one that drops the wrong
    pixel. Measured on the off-frame path before the fix, the difference was 0.0 — the
    mask was ignored outright, and 6,956 people were allocated that no longer exist.
    """
    base, transform, (values, _) = _off_phase_raster(
        tmp_path, name="unmasked.tif", phase_offset_m=phase_offset_m
    )
    masked, _, _ = _off_phase_raster(
        tmp_path,
        name="masked.tif",
        phase_offset_m=phase_offset_m,
        mask_pixel=_EDGE_CASE_PIXEL,
    )
    aoi = _off_phase_aoi(transform)
    _, base_observations, _ = _run(tmp_path, aoi, source_path=base)
    _, masked_observations, _ = _run(tmp_path, aoi, source_path=masked)

    removed = _total(base_observations) - _total(masked_observations)
    assert removed == pytest.approx(float(values[_EDGE_CASE_PIXEL]), rel=RTOL_OFF_FRAME)


@pytest.mark.unit
@_BOTH_PATHS
def test_canonical_applies_scale_metadata(
    tmp_path: Path, phase_offset_m: float
) -> None:
    """Stored integers are decoded to physical values before either allocation path.

    The NoData pixel is load-bearing. exactextract reports **no** NoData sentinel for a
    scaled band, so NoData then rides on the mask alone — and masked-array arithmetic
    leaves the raw sentinel in the data buffer, so a dropped mask allocates ``-200``
    people rather than none. Without it this test passes on both paths and proves nothing.
    """
    base, transform, _ = _off_phase_raster(
        tmp_path,
        name="unscaled.tif",
        phase_offset_m=phase_offset_m,
        nodata_pixel=_EDGE_CASE_PIXEL,
    )
    scaled, _, _ = _off_phase_raster(
        tmp_path,
        name="scaled.tif",
        phase_offset_m=phase_offset_m,
        scales=(0.5,),
        nodata_pixel=_EDGE_CASE_PIXEL,
    )
    aoi = _off_phase_aoi(transform)
    _, base_observations, _ = _run(tmp_path, aoi, source_path=base)
    _, scaled_observations, _ = _run(tmp_path, aoi, source_path=scaled)

    assert _total(scaled_observations) == pytest.approx(
        _total(base_observations) * 0.5, rel=1e-12
    )


@pytest.mark.unit
def test_the_two_paths_remove_the_same_masked_pixel(tmp_path: Path) -> None:
    """The invariant this section is named for, asserted across the paths rather than
    within one.

    Compare the *deltas*, not the totals: the two phases carve different pixels at the
    AOI edge, so their totals legitimately differ by ~2.8e-07 relative. What must not
    depend on phase is how much the mask removed.
    """
    deltas = []
    for phase in (0.0, _PHASE_OFFSET_M):
        base, transform, _ = _off_phase_raster(
            tmp_path, name=f"base_{phase}.tif", phase_offset_m=phase
        )
        masked, _, _ = _off_phase_raster(
            tmp_path,
            name=f"masked_{phase}.tif",
            phase_offset_m=phase,
            mask_pixel=_EDGE_CASE_PIXEL,
        )
        aoi = _off_phase_aoi(transform)
        _, base_observations, _ = _run(tmp_path, aoi, source_path=base)
        _, masked_observations, _ = _run(tmp_path, aoi, source_path=masked)
        deltas.append(_total(base_observations) - _total(masked_observations))

    aligned, off_frame = deltas
    assert off_frame == pytest.approx(aligned, rel=RTOL_OFF_FRAME), (
        f"the aligned path removed {aligned} people for the masked pixel and the "
        f"off-frame path removed {off_frame} — the same bytes decoded differently "
        "depending only on where the lattice happens to fall"
    )


@pytest.mark.unit
def test_builtin_certification_rejects_unexpected_resolution(tmp_path: Path) -> None:
    path, transform, _ = _off_phase_raster(
        tmp_path, name="wrong-resolution.tif", phase_offset_m=0.0
    )
    with rasterio.open(path) as src:
        profile = src.profile.copy()
        data = src.read(1)
    profile["transform"] = rasterio.Affine(
        200.0,
        transform.b,
        transform.c,
        transform.d,
        -200.0,
        transform.f,
    )
    wrong = tmp_path / "wrong-resolution-rewritten.tif"
    with rasterio.open(wrong, "w", **profile) as dst:
        dst.write(data, 1)
    with pytest.raises(ValueError, match="certified for resolution.*Standard grid"):
        _run(
            tmp_path,
            _off_phase_aoi(transform),
            source_path=wrong,
        )


@pytest.mark.unit
def test_builtin_certification_rejects_unexpected_crs_and_says_what_to_do(
    tmp_path: Path,
) -> None:
    path, transform, _ = _off_phase_raster(
        tmp_path, name="wrong-crs.tif", phase_offset_m=0.0
    )
    with rasterio.open(path) as src:
        profile = src.profile.copy()
        data = src.read(1)
    profile["crs"] = "EPSG:4326"
    wrong = tmp_path / "wrong-crs-rewritten.tif"
    with rasterio.open(wrong, "w", **profile) as dst:
        dst.write(data, 1)
    with pytest.raises(ValueError, match="certified for CRS.*Standard grid"):
        _run(tmp_path, _off_phase_aoi(transform), source_path=wrong)


@pytest.mark.unit
@_BOTH_PATHS
def test_infinity_is_missing_data_on_both_paths(
    tmp_path: Path, phase_offset_m: float
) -> None:
    """``allocate_block`` has always counted +/-inf as missing data (``~np.isfinite``).
    The off-frame path now decodes through the same function, so it agrees.

    This replaces a test that asserted an infinity RAISES. That guard existed because
    exactextract summed inf as a real observation and would have written it as a cell
    value; it was a result-level check standing in for a source-level rule the off-frame
    path could not apply. Now ``read_decoded_band`` normalises inf to NaN before
    aggregation on both paths, so the rule is the same rule and there is nothing to
    reject — which is the alignment-independence invariant, not a weakening of it.

    The pixel must carry real population or the assertion is vacuous: the old test used
    ``(130, 130)``, which holds 0.0, so it would have passed against almost any behaviour.
    """
    base, transform, (values, _) = _off_phase_raster(
        tmp_path, name="finite.tif", phase_offset_m=phase_offset_m
    )
    infinite, _, _ = _off_phase_raster(
        tmp_path,
        name="inf.tif",
        phase_offset_m=phase_offset_m,
        inf_pixel=_EDGE_CASE_PIXEL,
    )
    aoi = _off_phase_aoi(transform)
    _, base_observations, _ = _run(tmp_path, aoi, source_path=base)
    _, inf_observations, _ = _run(tmp_path, aoi, source_path=infinite)

    removed = _total(base_observations) - _total(inf_observations)
    assert removed == pytest.approx(float(values[_EDGE_CASE_PIXEL]), rel=RTOL_OFF_FRAME)
    assert math.isfinite(_total(inf_observations))


# ---- lattice membership --------------------------------------------


def _expected_cell_indices(aoi_4326: Any, grid: Any) -> set[tuple[int, int]]:
    """Lattice cells with positive-area region overlap, from ``cell_bounds`` alone.

    Independent of the emission loop on purpose: every *value* oracle in this file builds
    its reference by iterating the **emitted** cells and reading each cell's own row/col,
    so a dropped cell vanishes from both sides of the comparison and cannot fail them.
    Membership needs a reference that does not know what was emitted.
    """
    import shapely

    from ghsci.loaders.builtins._raster_grid_canonical import _REGION_DENSIFY_DEG

    to_grid = pyproj.Transformer.from_crs(
        "EPSG:4326", grid.crs, always_xy=True
    ).transform
    region = sops.transform(
        to_grid, shapely.segmentize(aoi_4326, max_segment_length=_REGION_DENSIFY_DEG)
    )
    min_x, min_y, max_x, max_y = region.bounds
    top_row, left_col = grid.indices_for(min_x, max_y)
    bottom_row, right_col = grid.indices_for(max_x, min_y)
    return {
        (row, col)
        for row in range(top_row, bottom_row + 1)
        for col in range(left_col, right_col + 1)
        if box(*grid.cell_bounds(row, col)).intersection(region).area > 0.0
    }


@pytest.mark.unit
@pytest.mark.parametrize("off_phase", [False, True], ids=["aligned", "off_frame"])
def test_every_candidate_cell_is_emitted(tmp_path: Path, off_phase: bool) -> None:
    """Emitted cells must be exactly those with positive-area overlap, on both paths.

    Without this, dropping cells is invisible: inserting ``if (row + col) % 3: continue``
    into the emission loop leaves all 21 other tests in this file green, because each
    builds its reference from the surviving cells' own row/col. That gap is how the
    membership defects in this file's history shipped.

    Both AOIs sit over a fully-valid interior window, so 'complete' is unambiguous here —
    what a NoData-only buffer cell should do is a separate contract question.
    """
    grid = get_grid(GRID_NAME)
    if off_phase:
        path, transform, _ = _off_phase_raster(tmp_path)
        aoi = _off_phase_aoi(transform)
        cells, _, _ = _run(tmp_path, aoi, source_path=path)
    else:
        # Wider than the value tests' AOI: membership is a counting property, so it wants
        # enough cells that a proportional drop cannot hide in the rounding.
        aoi = _aoi_4326(size_m=6000.0)
        cells, _, _ = _run(tmp_path, aoi)

    emitted = {(c.attributes_json["row"], c.attributes_json["col"]) for c in cells}
    expected = _expected_cell_indices(aoi, grid)
    assert emitted == expected, (
        f"{len(expected - emitted)} candidate cells were dropped and "
        f"{len(emitted - expected)} unexpected cells were emitted"
    )
    assert len(emitted) > 1_000, "too few cells for the comparison to bite"


def _ringed_raster(tmp_path: Path, *, name: str, ring_value: float) -> Path:
    """Lattice-aligned raster: a populated core inside a ring of ``ring_value``."""
    size, core = 80, 24
    origin_x, _, _, origin_y = get_grid(GRID_NAME).cell_bounds(-32480, -11010)
    transform = rasterio.Affine(100.0, 0.0, origin_x, 0.0, -100.0, origin_y)
    data = np.full((size, size), ring_value, dtype="float64")
    mid = size // 2
    data[mid - core : mid + core, mid - core : mid + core] = 5.0
    path = tmp_path / name
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="float64",
        crs=get_grid(GRID_NAME).crs,
        transform=transform,
        nodata=-200.0,
    ) as dst:
        dst.write(data, 1)
    return path


@pytest.mark.unit
def test_membership_does_not_depend_on_how_empty_ground_is_encoded(
    tmp_path: Path,
) -> None:
    """The canonical lattice's whole purpose: ``cell_key`` names a piece of the earth.

    Same ground, same grid, same acquisition and analysis regions — only the *encoding*
    of the empty buffer ring differs (NoData sentinel vs 0.0). If membership tracked the
    encoding, a vintage that reclassified ocean would have the source-scoped orphan sweep
    retire those cells and SCD-2 re-insert them with fresh uuids, breaking every stored
    scenario delta keyed on them. Measured before the fix: 22,081 of 36,481 cells.

    This is also the only test in this file with a buffer region — analysis ⊂ acquisition
    — so it is what exercises the buffer-only branches at loader level at all.
    """
    to_4326 = pyproj.Transformer.from_crs(
        get_grid(GRID_NAME).crs, "EPSG:4326", always_xy=True
    ).transform

    def emitted_for(ring_value: float, name: str) -> set[tuple[int, int]]:
        path = _ringed_raster(tmp_path, name=name, ring_value=ring_value)
        with rasterio.open(path) as src:
            centre_x = (src.bounds.left + src.bounds.right) / 2.0
            centre_y = (src.bounds.bottom + src.bounds.top) / 2.0

        def rect(half_m: float) -> Any:
            return sops.transform(
                to_4326,
                box(
                    centre_x - half_m,
                    centre_y - half_m,
                    centre_x + half_m,
                    centre_y + half_m,
                ),
            )

        cells, _, _ = _run(
            tmp_path,
            rect(3_500.0),  # acquisition: out into the ring
            source_path=path,
            _analysis=rect(1_900.0),  # analysis: the populated core only
        )
        return {(c.attributes_json["row"], c.attributes_json["col"]) for c in cells}

    as_nodata = emitted_for(-200.0, "ring_nodata.tif")
    as_zero = emitted_for(0.0, "ring_zero.tif")
    assert as_nodata == as_zero, (
        f"{len(as_zero - as_nodata)} cells exist only when the ring is encoded as 0.0 "
        f"and {len(as_nodata - as_zero)} only when it is NoData — membership is tracking "
        "the dataset, not the lattice"
    )
    assert len(as_zero) > 4_000, "too few cells for the comparison to bite"


@pytest.mark.unit
@pytest.mark.parametrize("overhang", ["west", "north"])
def test_aligned_cells_off_the_window_edge_come_back_empty_not_slabbed(
    tmp_path: Path, overhang: str
) -> None:
    """A cell with no source pixels under it must slice to nothing, not wrap the window.

    ``resolve_region_window`` floors the read window at the raster, so an acquisition
    buffer hanging off the *west* or *north* edge yields cells at strongly negative
    ``r0``/``c0``. Clamping only the slice START left the stop negative, which Python
    reads as "N from the end": on an all-ones k=1 raster — where a cell can only ever be
    1.0 or None — 819 of 2,911 cells came back holding up to 51.0, with ``outside_pixels``
    stamped as far as -50. That negative ``outside`` also walked straight past the
    ``if outside > 0`` extent guard, and buffer-only cells never raise, so the fabricated
    population shipped silently into the choropleth. East and south were always clamped
    by the ``min(..., win_cols/win_rows)`` term, which is why only these two regress.
    """
    grid = get_grid(GRID_NAME)
    size = 200
    origin_x, _, _, origin_y = grid.cell_bounds(-32480, -11010)
    path = tmp_path / f"ones_{overhang}.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="float64",
        crs=grid.crs,
        transform=rasterio.Affine(100.0, 0.0, origin_x, 0.0, -100.0, origin_y),
        nodata=-200.0,
    ) as dst:
        dst.write(np.ones((size, size), dtype="float64"), 1)

    to_4326 = pyproj.Transformer.from_crs(
        grid.crs, "EPSG:4326", always_xy=True
    ).transform
    # Acquisition overhangs the raster by 2 km on the named side; analysis stays strictly
    # inside, so every off-raster cell is buffer-only — the branch that cannot raise.
    west = origin_x - (2_000.0 if overhang == "west" else 0.0)
    north = origin_y + (2_000.0 if overhang == "north" else 0.0)
    acquisition = box(west, origin_y - 6_000.0, origin_x + 6_000.0, north)
    analysis = box(
        origin_x + 1_000.0, origin_y - 5_000.0, origin_x + 5_000.0, origin_y - 1_000.0
    )

    cells, observations, _ = _run(
        tmp_path,
        sops.transform(to_4326, acquisition),
        source_path=path,
        _analysis=sops.transform(to_4326, analysis),
    )

    bogus = [
        (c.attributes_json["row"], c.attributes_json["col"], o.value_numeric)
        for c, o in zip(cells, observations, strict=True)
        if o.value_numeric is not None and o.value_numeric > 1.0
    ]
    assert not bogus, (
        f"{len(bogus)} of {len(cells)} cells hold more than one pixel's worth of people "
        f"on an all-ones k=1 raster (max {max(v for *_, v in bogus)}) — the block slice "
        f"wrapped: {bogus[:3]}"
    )
    worst = min(o.lineage_json["outside_pixels"] for o in observations)
    assert worst >= 0, (
        f"outside_pixels went to {worst}: a block covered MORE than it was asked for, "
        "which lets the `outside > 0` extent guard pass on a short read"
    )


@pytest.mark.unit
def test_the_two_overlap_fractions_are_not_interchangeable(tmp_path: Path) -> None:
    """``analysis_region_overlap_fraction`` is the analytical weight; the acquisition
    fraction is a diagnostic. No canonical test read either, and swapping the two keyword
    arguments at the emit site survived 128 tests while quadrupling regional population.

    Every population-weighted rollup resolves through the analysis fraction, so the swap
    is not a cosmetic mix-up: on a buffered fixture it took Sum(population x fraction)
    from 4,500 to 18,000 and pulled buffer-only cells into the containment edge set.

    The oracle is the region geometry, not the emitted set: buffer-only cells are those
    outside the analysis rect, and their analytical weight must be exactly 0 no matter how
    much acquisition-region they cover. A swap makes those cells weigh ~1.0.
    """
    grid = get_grid(GRID_NAME)
    to_4326 = pyproj.Transformer.from_crs(
        grid.crs, "EPSG:4326", always_xy=True
    ).transform

    path = _ringed_raster(tmp_path, name="fractions.tif", ring_value=1.0)
    with rasterio.open(path) as src:
        centre_x = (src.bounds.left + src.bounds.right) / 2.0
        centre_y = (src.bounds.bottom + src.bounds.top) / 2.0

    def rect(half_m: float) -> Any:
        return sops.transform(
            to_4326,
            box(
                centre_x - half_m,
                centre_y - half_m,
                centre_x + half_m,
                centre_y + half_m,
            ),
        )

    cells, _observations, relationships = _run(
        tmp_path,
        rect(3_500.0),  # acquisition: the buffered region
        source_path=path,
        _analysis=rect(1_900.0),  # analysis: the unbuffered one
    )

    analysis_4326 = rect(1_900.0)
    buffer_only = 0
    for cell in cells:
        attrs = cell.attributes_json
        footprint = sops.transform(
            to_4326, box(*grid.cell_bounds(attrs["row"], attrs["col"]))
        )
        touches_analysis = footprint.intersects(analysis_4326)
        analysis_fraction = attrs["analysis_region_overlap_fraction"]
        if not touches_analysis:
            buffer_only += 1
            assert analysis_fraction == 0.0, (
                f"cell ({attrs['row']}, {attrs['col']}) lies wholly outside the analysis "
                f"region but carries analysis weight {analysis_fraction} — the analytical "
                "and diagnostic fractions have been swapped"
            )
        assert 0.0 <= analysis_fraction <= 1.0
        assert 0.0 <= attrs["acquisition_region_overlap_fraction"] <= 1.0

    assert buffer_only > 100, (
        f"only {buffer_only} buffer-only cells — the acquisition and analysis regions are "
        "too close for the swap to be visible"
    )
    # A containment edge means "this cell participates in the analysis region". Under the
    # swap every buffer-only cell gains one, which is how the 4x overstatement propagates
    # into the region's descendants rather than staying inside one attribute.
    # Membership is geometric: any cell whose AREA reaches into the region.
    assert len(relationships) == sum(
        1 for c in cells if c.attributes_json["analysis_region_area_fraction"] > 0.0
    )


@pytest.mark.unit
def test_a_coarse_cell_brings_the_people_its_pixels_put_inside_the_region(
    tmp_path: Path,
) -> None:
    """At the 1000 m level a boundary cell is 100 source pixels, and its people are
    wherever those pixels put them, not spread evenly over the cell. The region's
    population must therefore come out the same at every level of the ladder (the
    levels nest exactly); apportioning by the cell's AREA put a coastal city's people
    in the sea and lost 11.9% of Las Palmas at 1000 m."""
    import shapely.affinity

    acquisition = _aoi_4326(
        east_m=_DENSE_EAST_M - 3000.0, south_m=_DENSE_SOUTH_M - 3000.0, size_m=8000.0
    )
    # Edges through the populated block, at an angle to the lattice, so they cut
    # populated cells at every level.
    analysis = shapely.affinity.rotate(
        shapely.affinity.scale(_aoi_4326(), 0.8, 0.8), 27.0
    )

    totals: dict[str, float] = {}
    by_area: dict[str, float] = {}
    for grid_name in ("g1_mollweide_100m", "g1_mollweide_1000m"):
        cells, observations, _ = _run(
            tmp_path, acquisition, analysis, active_grid_name=grid_name
        )
        population = {o.feature_id: o.value_numeric or 0.0 for o in observations}
        totals[grid_name] = math.fsum(
            population[c.id] * c.attributes_json["analysis_region_overlap_fraction"]
            for c in cells
        )
        by_area[grid_name] = math.fsum(
            population[c.id] * c.attributes_json["analysis_region_area_fraction"]
            for c in cells
        )

    fine, coarse = totals["g1_mollweide_100m"], totals["g1_mollweide_1000m"]
    assert fine > 1000.0, "a near-empty region would make this test vacuous"
    # 100 m cells ARE the source pixels: their share is their area fraction.
    assert by_area["g1_mollweide_100m"] == fine
    assert coarse == pytest.approx(fine, rel=1e-6)
    # ...and the test has teeth: the area fraction misplaces people at 1000 m.
    assert abs(by_area["g1_mollweide_1000m"] / fine - 1.0) > 1e-3


@pytest.mark.unit
def test_oversized_aoi_fails_fast_instead_of_hanging(tmp_path: Path) -> None:
    """City-scale is what Phase 2 claims — the whole grid is held in memory and written
    in one transaction. A country-sized AOI must say so, not grind."""
    with pytest.raises(ValueError, match="over the .* ceiling"):
        _run(tmp_path, _aoi_4326(size_m=400_000.0))


# ---- derive() self-validation ---------------------------------------


def _region_upstream(polygon: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    feature = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(polygon).hex().upper(),
        name=None,
        source_record_ref="project_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feature]},
    )


@pytest.mark.unit
def test_derive_emits_canonical_batch(tmp_path: Path) -> None:
    params = _canonical_params()
    ctx = _ctx(tmp_path, params)
    upstreams = {"region": _region_upstream(_aoi_4326())}
    batch = RasterGridLoader().derive(ctx, upstreams)
    grid = get_grid(GRID_NAME)
    assert batch.features
    assert {f.attributes_json["grid_id"] for f in batch.features} == {grid.grid_id}
    assert all("dataset_id" not in f.attributes_json for f in batch.features)
    assert all("population_total" not in f.attributes_json for f in batch.features)
    manifest = batch.details_json["allocation_manifest"]
    assert manifest["dataset_id"] == "ghs_pop_2023a"
    assert manifest["grid_id"] == grid.grid_id
    assert manifest["allocation_id"]
    assert manifest["audit"]["passed"] is True
    assert manifest["runtime_versions"]["exactextract"]
    assert {
        observation.lineage_json["allocation_id"] for observation in batch.observations
    } == {manifest["allocation_id"]}

    columnar = RasterGridLoader().derive_columnar(ctx, upstreams)
    assert isinstance(columnar, ColumnarCuratedBatch)
    materialized = columnar.materialize()
    assert materialized.features == batch.features
    assert materialized.observations == batch.observations
    assert materialized.relationships == batch.relationships
    assert materialized.details_json == batch.details_json


@pytest.mark.unit
def test_the_manifest_records_the_vintage_that_was_fetched_not_the_year_asked_for(
    tmp_path: Path,
) -> None:
    """A GHSL request for 2026 returns epoch 2025, a projection. The manifest (and
    the run-level source block every grid method gets) said 2026. The request itself is
    not recorded on the run: it is reused when the same product recurs, so a recorded
    request would go stale at the next target-year change."""
    resolved = {
        "provider": "ghsl",
        "variant": None,
        "year": 2025,
        "release": "R2023A",
        "dataset_id": "ghs_pop_2023a",
        "projection": True,
    }
    params = _canonical_params(
        fetch={"provider": "ghsl", "year": 2026}, fetch_resolved=resolved
    )
    ctx = _ctx(tmp_path, params)
    upstreams = {"region": _region_upstream(_aoi_4326())}

    for batch in (
        RasterGridLoader().derive(ctx, upstreams),
        RasterGridLoader().derive_columnar(ctx, upstreams),
    ):
        assert batch.details_json["allocation_manifest"]["vintage"] == 2025
        source = batch.details_json["population_source"]
        assert source["fetch"] == resolved
        assert source["certified"] is True, "a fetch builds the raster from the product"
        assert source["warnings"] == ["2025 is a projection, not an observation"]
        assert "requested_year" not in source["fetch"]


@pytest.mark.unit
def test_an_uploaded_raster_claims_no_vintage_and_no_fetch(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, _canonical_params())
    batch = RasterGridLoader().derive(ctx, {"region": _region_upstream(_aoi_4326())})

    assert batch.details_json["allocation_manifest"]["vintage"] is None
    # The Standard grid refused anything that was not that dataset, so it is proven.
    assert batch.details_json["population_source"] == {
        "dataset_id": "ghs_pop_2023a",
        "certified": True,
    }


@pytest.mark.unit
def test_derive_rejects_a_batch_mixing_lattices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two current lattices for one project means the source-scoped orphan sweep
    retires neither, and every population rollup double-counts."""
    import ghsci.loaders.builtins.raster_grid as raster_grid

    real = raster_grid.emit_canonical_grid

    def corrupt(*args: Any, **kwargs: Any) -> Any:
        cells, observations, relationships = real(*args, **kwargs)
        cells[0].attributes_json["grid_id"] = "0" * 64
        return cells, observations, relationships

    monkeypatch.setattr(raster_grid, "emit_canonical_grid", corrupt)
    with pytest.raises(ValueError, match="distinct grid_id value"):
        RasterGridLoader().derive(
            _ctx(tmp_path, _canonical_params()),
            {"region": _region_upstream(_aoi_4326())},
        )


# ---- the g1 grain ladder (ADR 0009) --------------------------------

_LADDER = pytest.mark.parametrize(
    "grid_name",
    sorted(name for name in registered_grids() if name != "g1_mollweide_100m"),
)


@pytest.mark.unit
@_LADDER
def test_ladder_grain_aligned_block_sum_conserves_exactly(
    tmp_path: Path, grid_name: str
) -> None:
    """ADR 0009's per-grain gate, aligned path: a coarser g1 cell is an exact
    k x k block-sum of GHS-POP pixels (k = 2/5/10), so conservation against
    rasterio's own window read must be exact — anything else means cells were
    dropped, duplicated or misindexed at that grain."""
    grid = get_grid(grid_name)
    k = int(round(grid.cell_size_m / 100.0))
    cells, observations, _ = _run(
        tmp_path, _aoi_4326(size_m=4000.0), active_grid_name=grid_name
    )

    assert cells
    for cell in cells:
        assert cell.attributes_json["grid_id"] == grid.grid_id
        assert cell.attributes_json["grid_size_m"] == grid.cell_size_m

    with rasterio.open(GHS_POP) as src:
        source_total = 0.0
        for cell in cells:
            row, col = cell.attributes_json["row"], cell.attributes_json["col"]
            min_x, _min_y, _max_x, max_y = grid.cell_bounds(row, col)
            r0, c0 = src.index(min_x + 50.0, max_y - 50.0)
            block = src.read(1, window=((r0, r0 + k), (c0, c0 + k)))
            source_total += float(np.where(block == src.nodata, 0.0, block).sum())

    allocated = sum(obs.value_numeric or 0.0 for obs in observations)
    assert allocated == pytest.approx(source_total, rel=1e-12)
    assert allocated > 0.0, "a zero-population AOI would make this test vacuous"


@pytest.mark.unit
@_LADDER
def test_ladder_grain_off_frame_conserves_within_tolerance(
    tmp_path: Path, grid_name: str
) -> None:
    """Off-frame (coverage-fraction) allocation at a coarser grain must agree
    with the 100 m run's total for the same AOI and bytes — both are estimates
    of the same population, each within the pinned off-frame tolerance, so the
    cross-grain relative difference is bounded by a small multiple of it.
    Exactness is deliberately NOT claimed here (this is not a block-sum)."""
    path, transform, _ = _off_phase_raster(tmp_path)
    aoi = _off_phase_aoi(transform)

    _, baseline_obs, _ = _run(tmp_path, aoi, source_path=path)
    _, ladder_obs, _ = _run(tmp_path, aoi, source_path=path, active_grid_name=grid_name)

    baseline = sum(obs.value_numeric or 0.0 for obs in baseline_obs)
    ladder = sum(obs.value_numeric or 0.0 for obs in ladder_obs)
    assert baseline > 0.0
    assert ladder == pytest.approx(baseline, rel=10 * RTOL_OFF_FRAME)
