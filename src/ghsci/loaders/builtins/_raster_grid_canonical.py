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
**complete** cell, and the analysis-region fraction does the discounting downstream.
"""

from __future__ import annotations

import math
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import shapely
import shapely.geometry

from ghsci._hashing import tagged_digest
from ghsci.indicators._abort import raise_if_aborted
from ghsci.loaders.builtins._grid_allocation import (
    MAX_MATERIALIZED_GRID_CELLS,
    CellAllocation,
    allocate_block,
    allocate_off_frame,
    coverage_reference_sums,
)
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
    emit_cell,
    open_region_window,
    representative_cells,
)
from ghsci.loaders.builtins._raster_preflight import (
    RasterSourceProfile,
    decoded_band_sha256,
    raster_runtime_versions,
    validate_authoritative_stac,
    validate_canonical_aoi,
    validate_raster_source,
)
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    to_4326_densified,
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


def _validate_certified_source(
    certification: Any, profile: RasterSourceProfile
) -> None:
    """Enforce the source-shape promises carried by a built-in certification."""
    import pyproj

    if certification.expected_crs is not None:
        expected = pyproj.CRS.from_user_input(certification.expected_crs)
        actual = pyproj.CRS.from_user_input(profile.crs)
        if not actual.equals(expected):
            raise ValueError(
                f"RasterGridLoader: dataset {certification.dataset_id!r} is certified "
                f"for CRS {certification.expected_crs!r}, but the raster uses "
                f"{profile.crs!r}."
            )
    if certification.expected_resolution is not None:
        actual_resolution = (
            abs(float(profile.transform[0])),
            abs(float(profile.transform[4])),
        )
        if any(
            not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
            for actual, expected in zip(
                actual_resolution,
                certification.expected_resolution,
                strict=True,
            )
        ):
            raise ValueError(
                f"RasterGridLoader: dataset {certification.dataset_id!r} is certified "
                f"for resolution {certification.expected_resolution!r}, but the raster "
                f"uses {actual_resolution!r}."
            )


def _unverified_citation_warnings(certification: Any) -> list[str]:
    """Warn when a built-in citation is not fully bound to the raster.

    ``asdict(certification)`` goes into the allocation manifest verbatim —
    ``title``, ``attribution``, ``license``, ``provider``, ``product``,
    ``release``, ``unit`` — but every one of those is keyed off ``dataset_id``
    alone and no code path reads them back. ``_validate_certified_source`` is
    what binds a certification to the bytes, and it only checks what the
    certification declares.

    The gate is ``expected_resolution`` because CRS alone barely narrows
    anything: the two fetch-backed presets both arrive as EPSG:4326 by contract,
    so a CRS check separates them from a Mollweide file and from nothing else —
    not from each other, and not from any other 4326 population product at a
    different grain. Grain is what identifies the product. The manifest sits
    beside a true ``source_content_sha256``, so a citation bound this loosely
    must not read as verified.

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

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []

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
        candidates: list[tuple[int, int, Any]] = []
        acquisition_fractions: list[float] = []
        for row in rows:
            # Once per lattice ROW, not per cell: a row is this loop's natural
            # block, and a metro bounding box is hundreds of thousands of cells
            # — long enough that a cancel arriving here used to wait for the
            # whole scan. Checking per cell would put a contextvar read on the
            # inner path for no extra responsiveness.
            raise_if_aborted()
            for col in cols:
                cell = shapely.geometry.box(*grid.cell_bounds(row, col))
                intersection_area = cell.intersection(region_grid).area
                if intersection_area > 0.0:
                    candidates.append((row, col, cell))
                    acquisition_fractions.append(intersection_area / cell.area)
        if not candidates:
            return cells, observations, relationships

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

        # Batched: one geodesic pass for both fractions and areas (Track A's `evaluate`).
        cells_4326 = [
            to_4326_densified(cell, source_crs=grid.crs, max_segment_m=cell_densify_m)
            for _, _, cell in candidates
        ]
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
        vintage = params.fetch.year if params.fetch is not None else None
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
                "runtime_versions": raster_runtime_versions(),
            }

        # The emit loop is the other long stretch: one feature, observation and
        # usually a relationship per candidate, and nothing in it yields.
        emitted_since_abort_check = 0
        for (
            (row, col, _cell),
            cell_4326,
            analysis_overlap,
            area_km2,
            allocation,
            record_ref,
            acquisition_overlap,
        ) in zip(
            candidates,
            cells_4326,
            fractions,
            areas_km2,
            allocations,
            # Reuse the refs already built for the allocators rather than recomputing:
            # `record_ref` re-hashes the full grid_id digest on every call (~6.4 us), and
            # the copy the allocators name in their error messages must be the same string
            # that lands in storage.
            record_refs,
            acquisition_fractions,
            strict=True,
        ):
            # Every 1024 cells, matching the accessibility kernels' cadence: far
            # more responsive than the once-per-task poll this replaces, and the
            # contextvar read is amortised to nothing against the emit work.
            if emitted_since_abort_check == 0:
                raise_if_aborted()
            emitted_since_abort_check = (emitted_since_abort_check + 1) % 1024
            feature, observation, relationship = emit_cell(
                ctx,
                params,
                feature_type_id=feature_type_id,
                analysis_region_id=analysis_id,
                record_ref=record_ref,
                cell_geom_4326=cell_4326,
                value=allocation.value,
                row=row,
                col=col,
                acquisition_region_overlap_fraction=acquisition_overlap,
                analysis_region_overlap_fraction=analysis_overlap,
                # Intrinsic grid attributes only: no dataset, vintage, band or value.
                extra_attrs={
                    "grid_method": "canonical",
                    "grid_id": grid_id,
                    "cell_key": grid.cell_key(row, col),
                    "grid_size_m": grid.cell_size_m,
                },
                lineage_extra={
                    "grid_method": "canonical",
                    "grid_id": grid_id,
                    "allocation_id": allocation_id,
                    # Which estimator produced this number. Not cosmetic: the two are
                    # only comparable to each other under a matching reference, so a
                    # conservation check that cannot tell them apart is checking nothing.
                    "allocation": allocation_kind,
                    "block_shape": (
                        [congruence.block_rows, congruence.block_cols]
                        if congruence.ok
                        else None
                    ),
                    # Stamped whether or not the source was congruent — a product that
                    # drifts off-frame between vintages should be visible in the data,
                    # not merely rerouted.
                    "congruence_residual_m": [
                        congruence.residual_x_m,
                        congruence.residual_y_m,
                    ],
                    "congruence_reasons": list(congruence.reasons) or None,
                    "valid_pixels": allocation.valid_pixels,
                    "nodata_pixels": allocation.nodata_pixels,
                    # A buffer-only cell hanging off the raster edge is emitted from the
                    # covered part alone (only a PARTICIPATING cell raises). Without this
                    # the record cannot distinguish that truncated value from a complete
                    # one: `valid_pixels < 1` is also normal for a coarser source, so it
                    # is not readable as a warning on its own.
                    "outside_pixels": allocation.outside_pixels,
                    **(
                        {"diagnostic": allocation.diagnostic}
                        if allocation.diagnostic
                        else {}
                    ),
                },
                precomputed_area_km2=area_km2,
                # Feature content must not depend on the dataset — see emit_cell.
                stamp_value_attr=False,
            )
            cells.append(feature)
            observations.append(observation)
            if relationship is not None:
                relationships.append(relationship)

    return cells, observations, relationships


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


__all__ = ["emit_canonical_grid"]
