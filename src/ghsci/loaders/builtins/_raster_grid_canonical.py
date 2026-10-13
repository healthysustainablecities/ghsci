"""Canonical-lattice grid construction (``grid_method="canonical"``).

Allocates the source raster onto a registered, content-addressed lattice
(``_grid_registry``) instead of onto whatever tessellation the raster happens to
carry. The point is identity: a canonical cell's ``cell_key`` names a piece of the
earth, so it survives a product swap, a vintage bump and a CRS change, none of which
``px_{row}_{col}`` does.

Two allocation paths, chosen by a **measured** test rather than by a claim about the
product (``GridDefinition.congruence``, run on two affines before a pixel is read):

- **Aligned** — the raster is an exact integer sub-division of the lattice AND shares its
  phase. Each cell is a whole *k×k* block of source pixels: an integer block-sum, no
  resampling, no fractional weights. GHS-POP R2023A at 100 m in ESRI:54009 satisfies this
  against ``g1`` at *k*=1, which is the measurement that made Mollweide the lattice.
- **Off-frame** — anything else. Cells are reprojected into the raster's CRS and given the
  coverage-fraction-weighted aggregate (``exactextract``).

The gate is binary on purpose. There is no "close enough" branch, because a source half a
pixel off phase passes a *global* conservation check while assigning every total to the
wrong cell — conservation is invariant under misplacement, so it cannot be the thing that
catches this. Congruence is; the per-cell oracle in the ADR is the other half.

Boundary treatment matches the other modes exactly: the cell's value is that of the
**complete** cell, and the share of that population inside the analysis region
(``analysis_region_overlap_fraction``, measured on the source pixels) does the
discounting downstream.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import shapely
import shapely.geometry

from ghsci._hashing import tagged_digest
from ghsci.loaders.builtins._grid_allocation import (
    MAX_MATERIALIZED_GRID_CELLS,
    CellAllocation,
    allocate_block,
    allocate_off_frame,
    coverage_reference_sums,
    population_shares,
)
from ghsci.loaders.builtins._grid_candidates import intersecting_grid_cells
from ghsci.loaders.builtins._grid_registry import GridDefinition, get_grid
from ghsci.loaders.builtins._population_dataset_registry import (
    get_population_dataset,
)
from ghsci.loaders.builtins._raster_audit import (
    AllocationConservationError,
    build_allocation_audit,
    zone_key,
)
from ghsci.loaders.builtins._raster_grid_core import (
    open_region_window,
    representative_cells,
)
from ghsci.loaders.builtins._raster_grid_emit import emit_grid_cells_columnar
from ghsci.loaders.builtins._raster_preflight import (
    RasterSourceProfile,
    decoded_band_sha256,
    raster_runtime_versions,
    validate_authoritative_stac,
    validate_canonical_aoi,
    validate_raster_source,
)
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    to_4326_densified,
    to_4326_densified_many,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

_REGION_DENSIFY_DEG = 0.01
"""Segment length used to densify the region before projecting it to the lattice CRS.

A straight edge in EPSG:4326 is a curve in Mollweide, so the bbox of the *projected
vertices* can fall inside the bbox of the projected *edge* — and a candidate window
derived from it would silently omit boundary cells. 0.01° is ~1.1 km, ~11 lattice cells
at the 100 m grain: far finer than the bulge it has to bound, far coarser than anything
that would cost measurable time."""


_ALLOCATION_ALGORITHM_VERSION = "canonical-count-v1"


# The canonical lattice (the Aggregation settings page's "Custom" grid) accepts the
# certified dataset's own CRS and resolution (an upload must be GHS-POP R2023A on the
# lattice); any other count raster goes on the page's "Standard" grid (`legacy_grid`).
_NOT_THIS_RASTER = (
    "Use a raster in that CRS and resolution, or choose the Standard grid "
    "(aggregation method 'legacy_grid'), which accepts any population raster."
)


def certification_mismatch(
    certification: Any, crs: str, transform: Sequence[float]
) -> str | None:
    """Why a raster with this CRS and affine is not the dataset ``certification``
    describes, as a sentence; ``None`` when it is (or the certification promises nothing
    about the shape of the raster)."""
    import pyproj

    if certification.expected_crs is not None:
        expected = pyproj.CRS.from_user_input(certification.expected_crs)
        actual = pyproj.CRS.from_user_input(crs)
        if not actual.equals(expected):
            return (
                f"dataset {certification.dataset_id!r} is certified for CRS "
                f"{certification.expected_crs!r}, but the raster uses {crs!r}."
            )
    if certification.expected_resolution is not None:
        actual_resolution = (abs(float(transform[0])), abs(float(transform[4])))
        if any(
            not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
            for actual, expected in zip(
                actual_resolution,
                certification.expected_resolution,
                strict=True,
            )
        ):
            return (
                f"dataset {certification.dataset_id!r} is certified for resolution "
                f"{certification.expected_resolution!r}, but the raster uses "
                f"{actual_resolution!r}."
            )
    return None


def _validate_certified_source(
    certification: Any, profile: RasterSourceProfile
) -> None:
    """Enforce the source-shape promises carried by a built-in certification."""
    mismatch = certification_mismatch(certification, profile.crs, profile.transform)
    if mismatch is not None:
        raise ValueError(f"RasterGridLoader: {mismatch} {_NOT_THIS_RASTER}")


def _unverified_citation_warnings(certification: Any) -> list[str]:
    """Warn when a built-in citation is not fully bound to the raster.

    ``asdict(certification)`` goes into the allocation manifest verbatim —
    ``title``, ``attribution``, ``license``, ``provider``, ``product``,
    ``release``, ``unit`` — but every one of those is keyed off ``dataset_id``
    alone and no code path reads them back. ``_validate_certified_source`` is
    what binds a certification to the bytes, and it only checks what the
    certification declares.

    The gate is ``expected_resolution`` because CRS alone barely narrows
    anything: the WorldPop fetch arrives as EPSG:4326 by contract, so a CRS check
    separates it from a Mollweide file and from nothing else — not from any other
    4326 population product at a different grain. Grain is what identifies the
    product. The manifest sits beside a true ``source_content_sha256``, so a
    citation bound this loosely must not read as verified.

    ``operator_declared`` needs no warning: its ``dataset_id`` carries a content
    digest that is checked against the source bytes, and its citation fields say
    ``operator-declared`` rather than naming a provider.
    """
    if certification.certification_kind != "builtin":
        return []
    if certification.expected_resolution is not None:
        return []
    bound_by = "CRS alone" if certification.expected_crs is not None else "nothing"
    return [
        f"the {certification.dataset_id!r} citation (title, attribution, license, "
        f"provider) is bound to this raster by {bound_by} — the certification "
        "declares no expected_resolution, and grain is what distinguishes one "
        "population product from another"
    ]


def _candidate_rows_cols(grid: GridDefinition, region_grid: Any) -> tuple[range, range]:
    """Lattice index ranges covering ``region_grid``'s bounds (inclusive)."""
    min_x, min_y, max_x, max_y = region_grid.bounds
    top_row, left_col = grid.indices_for(min_x, max_y)
    bottom_row, right_col = grid.indices_for(max_x, min_y)
    return range(top_row, bottom_row + 1), range(left_col, right_col + 1)


def _check_lattice_extent(
    grid: GridDefinition, grid_name: str, rows: range, cols: range
) -> None:
    """Reject a lattice that is too big to materialise, or that runs off the map.

    The domain check is on the four **corner** cells rather than every cell: the valid
    domain is the projection's inscribed ellipse, whose interior is convex, so a bounding
    box with all four corners inside is entirely inside. Testing each cell would be
    ``len(rows) * len(cols)`` pyproj round-trips to learn the same thing.
    """
    count = len(rows) * len(cols)
    if count > MAX_MATERIALIZED_GRID_CELLS:
        raise ValueError(
            f"RasterGridLoader: the analysis region spans {len(rows)}×{len(cols)} = "
            f"{count:,} cells of grid {grid_name!r} ({grid.cell_size_m:g} m), over the "
            f"{MAX_MATERIALIZED_GRID_CELLS:,} ceiling. grid_method='canonical' is "
            "city-scale in "
            "Phase 2: the grid is held in memory and written in one transaction. Check "
            "the region is the one you meant (a whole-country or wrongly-projected AOI "
            "lands here), or use grid_method='raster_pixels'."
        )
    for row, col in (
        (rows.start, cols.start),
        (rows.start, cols[-1]),
        (rows[-1], cols.start),
        (rows[-1], cols[-1]),
    ):
        if not grid.contains_cell(row, col):
            raise ValueError(
                f"RasterGridLoader: lattice cell ({row}, {col}) of grid {grid_name!r} "
                f"falls outside the valid domain of {grid.crs}. The analysis region "
                "reaches past the projection's limb; that is not a cell on the earth."
            )


def emit_canonical_grid_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
    details_out: dict[str, Any] | None = None,
) -> ColumnarCuratedBatch:
    """Emit the complete candidate lattice over the acquisition region.

    "Complete" is load-bearing: valid zero-population cells, NoData-as-zero cells and
    buffer cells are all emitted. Emitting only populated cells would make the grid's
    membership depend on the dataset, which is the property the canonical lattice exists
    to remove — and would drop cells out of the choropleth, out of the region's
    containment descendants and out of grid-grain density.
    """
    import rasterio
    import shapely.ops as sops

    if (
        params.active_grid_name is None
    ):  # pragma: no cover - params validator guards this
        raise ValueError(
            "grid_method='canonical' requires active_grid_name (the params validator "
            "should have rejected this before derive)"
        )
    grid = get_grid(params.active_grid_name)
    grid_id = grid.grid_id

    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    validate_canonical_aoi(region_polygon_4326)
    validate_canonical_aoi(analysis_polygon)
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    # One bounded AOI window is read for the city-scale aligned path. Continental
    # processing requires a separate streaming writer contract; this loader deliberately
    # rejects such candidate counts before reaching the read.
    with rasterio.open(params.source_path) as src:
        source_profile = validate_raster_source(
            src, band=params.band, source_path=str(params.source_path)
        )
        certification = get_population_dataset(str(params.dataset_id))
        _validate_certified_source(certification, source_profile)
        decoded_value_sha256 = (
            decoded_band_sha256(
                src,
                band=params.band,
                source_content_sha256=ctx.source_content_sha256,
                profile=source_profile,
            )
            if ctx.source_content_sha256 is not None
            else None
        )
        stac_validation = (
            validate_authoritative_stac(
                params.stac_metadata,
                profile=source_profile,
            )
            if params.stac_metadata is not None
            else {"status": "not_supplied"}
        )
        # Decided from two affines, before any pixel is read: is this source an exact
        # integer sub-division of the lattice sharing its phase (→ block-sum, no
        # resampling, no fractional weights), or not (→ coverage-fraction allocation)?
        # Never "close enough": a half-pixel-off source passes a global conservation
        # check while assigning every total to the wrong cell.
        congruence = grid.congruence(src.crs, src.transform)
        from ghsci.spatial.geo import _transformer

        to_grid = _transformer("EPSG:4326", grid.crs).transform
        region_grid = sops.transform(
            to_grid,
            shapely.segmentize(
                region_polygon_4326, max_segment_length=_REGION_DENSIFY_DEG
            ),
        )

        rows, cols = _candidate_rows_cols(grid, region_grid)
        _check_lattice_extent(grid, params.active_grid_name, rows, cols)
        candidates, acquisition_fractions = intersecting_grid_cells(
            grid, rows, cols, region_grid
        )
        if not candidates:
            return emit_grid_cells_columnar(
                ctx,
                params,
                feature_type_id=feature_type_id,
                analysis_region_id=analysis_id,
                record_refs=[],
                geometries_4326=[],
                values=[],
                rows=[],
                cols=[],
                acquisition_overlap_fractions=[],
                analysis_overlap_fractions=[],
                areas_km2=[],
                extra_attributes=[],
                lineage_extras=[],
                stamp_value_attr=False,
                details_json=details_out,
            )

        # Read window: the candidate lattice's own extent, NOT the region's. A cell
        # straddling the acquisition boundary draws pixels from beyond it, and a window
        # stopping at the region would short-count exactly the cells the full-cell rule
        # exists to protect.
        lattice_bounds = shapely.geometry.box(
            min(c.bounds[0] for _, _, c in candidates),
            min(c.bounds[1] for _, _, c in candidates),
            max(c.bounds[2] for _, _, c in candidates),
            max(c.bounds[3] for _, _, c in candidates),
        )
        # Sampled at the extents plus the middle, not at candidates[0]: inverse-projection
        # curvature varies across the lattice, so one cell's requirement bounds only itself.
        # (``representative_cells`` keys on ``(a, b, geom)`` positionally — which axis is
        # which does not matter, it wants the bbox corners and the centre either way.)
        cell_densify_m = densify_segment_length_m(
            representative_cells([(col, row, cell) for row, col, cell in candidates]),
            source_crs=grid.crs,
        )
        window_polygon_4326 = to_4326_densified(
            lattice_bounds, source_crs=grid.crs, max_segment_m=grid.cell_size_m
        )

        # Batched: one reprojection pass for the footprints, then one geodesic pass
        # for both fractions and areas (Track A's `evaluate`).
        cells_4326 = to_4326_densified_many(
            [cell for _, _, cell in candidates],
            source_crs=grid.crs,
            max_segment_m=cell_densify_m,
        )
        fractions, areas_km2 = overlap.evaluate(cells_4326)
        record_refs = [grid.record_ref(row, col) for row, col, _ in candidates]

        if congruence.ok:
            allocations = _allocate_aligned(
                src,
                params,
                grid,
                candidates,
                congruence,
                fractions,
                record_refs,
                region_polygon_4326=region_polygon_4326,
                window_polygon_4326=window_polygon_4326,
                source_profile=source_profile,
            )
            allocation_kind = "aligned_block_sum"
        else:
            allocations = allocate_off_frame(
                [cell for _, _, cell in candidates],
                src=src,
                grid_crs=grid.crs,
                params=params,
                analysis_overlaps=fractions,
                record_refs=record_refs,
                source_profile=source_profile,
            )
            allocation_kind = "off_frame_coverage_fraction"

        # Both paths, not just off-frame. The aligned audit used to compare two sums
        # over the same array and validity mask, differing only in summation algorithm,
        # so it was a float-accumulation check wearing a conservation check's name.
        # Measured: a finite validity error fired it zero times across the whole suite.
        #
        # What it catches, precisely: a cell whose value was aggregated from the wrong
        # pixels. Reading one pixel east for 1-in-7 cells shows up at 3.7e-02 relative
        # against a 1e-10 gate.
        #
        # What it does NOT catch, and must not be described as catching:
        #   - an OMITTED cell. `zone_unions` below is built from `candidates`, the same
        #     list `allocations` comes from, so a cell missing from the lattice is missing
        #     from both sides and cancels. Lattice membership is guarded separately, by
        #     `test_every_candidate_cell_is_emitted`, whose oracle enumerates from
        #     `cell_bounds` rather than from what was emitted.
        #   - a UNIFORM lattice shift. Conservation is invariant under it.
        #   - a DECODER error. Both sides now decode through `read_decoded_band`.
        # That division is deliberate — ADR 0002 assigns independent per-cell coverage to
        # CI and leaves runtime the structural gate — but it is narrower than "catches an
        # omitted, duplicated or misassigned cell", which is what this comment used to say.
        zone_cells: dict[tuple[int, int], list[Any]] = {}
        for row, col, cell in candidates:
            zone_cells.setdefault(zone_key(row, col), []).append(cell)
        zone_unions = {
            key: shapely.union_all(geometries) for key, geometries in zone_cells.items()
        }
        zone_references = coverage_reference_sums(
            zone_unions,
            src=src,
            grid_crs=grid.crs,
            params=params,
            cell_size_m=grid.cell_size_m,
            source_profile=source_profile,
        )
        audit = build_allocation_audit(
            allocation_path=allocation_kind,
            rows_cols=[(row, col) for row, col, _ in candidates],
            allocations=allocations,
            analysis_overlaps=fractions,
            zone_references=zone_references,
        )
        if not audit.passed:
            raise AllocationConservationError(audit)
        # A boundary cell's people are apportioned by where the source pixels put
        # them, not spread evenly over the cell. When a cell IS one source pixel
        # (GHS-POP on the 100 m level) the two are the same number, so the geodesic
        # area fraction stands as the share and nothing is recomputed.
        cells_are_pixels = congruence.ok and (
            congruence.block_rows,
            congruence.block_cols,
        ) == (1, 1)
        shares = (
            None
            if cells_are_pixels
            else population_shares(
                cells_4326,
                fractions,
                allocations,
                region_4326=overlap.region,
                src=src,
                params=params,
                source_profile=source_profile,
            )
        )
        # The vintage of the data, not the year the project asked for: a GHSL request
        # for 2026 returns epoch 2025, and an unconstrained WorldPop one is clamped to
        # 2020. A raster that was not fetched has no vintage to claim.
        vintage = (
            params.fetch_resolved["year"] if params.fetch_resolved is not None else None
        )
        allocation_spec_id = tagged_digest(
            "ghsci.allocation-spec.v1",
            {
                "grid_id": grid_id,
                "dataset_id": params.dataset_id,
                "vintage": vintage,
                "band": params.band,
                "value_semantics": params.value_semantics,
                "nodata_policy": params.nodata_policy,
                "nodata_override": params.nodata,
                "algorithm_version": _ALLOCATION_ALGORITHM_VERSION,
            },
        )
        allocation_id = tagged_digest(
            "ghsci.allocation.v1",
            allocation_spec_id,
            ctx.source_content_sha256,
            source_profile.manifest(),
        )
        if details_out is not None:
            details_out["allocation_manifest"] = {
                "schema_version": 1,
                "certification": asdict(certification),
                "dataset_id": params.dataset_id,
                "vintage": vintage,
                "value_semantics": params.value_semantics,
                "grid_name": params.active_grid_name,
                "grid_id": grid_id,
                "allocation_algorithm_version": _ALLOCATION_ALGORITHM_VERSION,
                "allocation_spec_id": allocation_spec_id,
                "allocation_id": allocation_id,
                "source_content_sha256": ctx.source_content_sha256,
                "decoded_value_sha256": decoded_value_sha256,
                "stac_validation": stac_validation,
                "provenance_warnings": [
                    *(
                        []
                        if decoded_value_sha256 is not None
                        else [
                            "decoded-value fingerprint unavailable because this call "
                            "did not originate from LoaderRunner"
                        ]
                    ),
                    *(
                        []
                        if params.stac_metadata is not None
                        else ["authoritative STAC metadata was not supplied"]
                    ),
                    *_unverified_citation_warnings(certification),
                ],
                "source_profile": source_profile.manifest(),
                "congruence": {
                    "ok": congruence.ok,
                    "reasons": list(congruence.reasons),
                    "residual_x_m": congruence.residual_x_m,
                    "residual_y_m": congruence.residual_y_m,
                },
                "audit": audit.manifest(),
                "boundary_apportioning": (
                    "area_fraction_cells_are_source_pixels"
                    if cells_are_pixels
                    else "source_pixel_population_share"
                ),
                "runtime_versions": raster_runtime_versions(),
            }

    return emit_grid_cells_columnar(
        ctx,
        params,
        feature_type_id=feature_type_id,
        analysis_region_id=analysis_id,
        record_refs=record_refs,
        geometries_4326=cells_4326,
        values=[allocation.value for allocation in allocations],
        rows=[row for row, _col, _cell in candidates],
        cols=[col for _row, col, _cell in candidates],
        acquisition_overlap_fractions=acquisition_fractions,
        analysis_overlap_fractions=fractions,
        areas_km2=areas_km2,
        extra_attributes=[
            {
                "grid_method": "canonical",
                "grid_id": grid_id,
                "cell_key": grid.cell_key(row, col),
                "grid_size_m": grid.cell_size_m,
            }
            for row, col, _cell in candidates
        ],
        lineage_extras=[
            {
                "grid_method": "canonical",
                "grid_id": grid_id,
                "allocation_id": allocation_id,
                "allocation": allocation_kind,
                "block_shape": (
                    [congruence.block_rows, congruence.block_cols]
                    if congruence.ok
                    else None
                ),
                "congruence_residual_m": [
                    congruence.residual_x_m,
                    congruence.residual_y_m,
                ],
                "congruence_reasons": list(congruence.reasons) or None,
                "valid_pixels": allocation.valid_pixels,
                "nodata_pixels": allocation.nodata_pixels,
                "outside_pixels": allocation.outside_pixels,
                **(
                    {"diagnostic": allocation.diagnostic}
                    if allocation.diagnostic
                    else {}
                ),
            }
            for allocation in allocations
        ],
        stamp_value_attr=False,
        details_json=details_out,
        population_shares=shares,
    )


def emit_canonical_grid(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
    details_out: dict[str, Any] | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Compatibility row view over the single columnar implementation."""
    rows = emit_canonical_grid_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
        details_out=details_out,
    ).materialize()
    return list(rows.features), list(rows.observations), list(rows.relationships)


def _allocate_aligned(
    src: Any,
    params: RasterGridLoaderParams,
    grid: GridDefinition,
    candidates: list[tuple[int, int, Any]],
    congruence: Any,
    analysis_overlaps: list[float],
    record_refs: list[str],
    *,
    region_polygon_4326: Any,
    window_polygon_4326: Any,
    source_profile: RasterSourceProfile,
) -> list[CellAllocation]:
    """Exact integer block-sum: each cell is a whole *k×k* set of source pixels.

    The city-scale source window is read once. Larger-than-city operation belongs behind
    a streaming persistence contract; splitting this list-returning loader into stripes
    would merely move, rather than bound, its memory use.
    """
    block_rows, block_cols = congruence.block_rows, congruence.block_cols
    band_data, _window, window_transform, _region_in_raster = open_region_window(
        src,
        params,
        region_polygon_4326,
        window_polygon_4326=window_polygon_4326,
        source_profile=source_profile,
    )
    src_x = abs(float(window_transform.a))
    src_y = abs(float(window_transform.e))
    win_origin_x = float(window_transform.c)
    win_origin_y = float(window_transform.f)
    win_rows, win_cols = int(band_data.shape[0]), int(band_data.shape[1])

    allocations: list[CellAllocation] = []
    for (row, col, _cell), analysis_overlap, record_ref in zip(
        candidates, analysis_overlaps, record_refs, strict=True
    ):
        min_x, _min_y, _max_x, max_y = grid.cell_bounds(row, col)
        # Congruence guarantees these land on whole source pixels; round rather than
        # floor so float noise cannot shift a block by one pixel.
        r0 = round((win_origin_y - max_y) / src_y)
        c0 = round((min_x - win_origin_x) / src_x)
        # Clamp BOTH ends into the window. Clamping only the start left the stop free to
        # stay negative, which Python reads as "N from the end": a cell wholly west or
        # north of the window sliced `[0:-30]` and summed thousands of pixels into itself
        # instead of coming back empty. `resolve_region_window` floors the window origin
        # at the raster, so any acquisition buffer hanging off the west or north edge
        # reaches this with r0/c0 well below zero. A short block is how extent shortfall
        # must present; an empty one is how "no source pixels here" must present.
        r_stop = min(max(r0 + block_rows, 0), win_rows)
        c_stop = min(max(c0 + block_cols, 0), win_cols)
        block = band_data[max(r0, 0) : r_stop, max(c0, 0) : c_stop]
        allocations.append(
            allocate_block(
                block,
                params=params,
                # The shared read has already normalised mask/NoData to NaN.
                nodata=None,
                expected_shape=(block_rows, block_cols),
                analysis_overlap=analysis_overlap,
                record_ref=record_ref,
            )
        )
    return allocations


__all__ = ["emit_canonical_grid", "emit_canonical_grid_columnar"]
