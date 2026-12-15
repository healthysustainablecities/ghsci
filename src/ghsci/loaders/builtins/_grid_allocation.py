"""Population-count allocation shared by aligned and off-frame grid paths.

This module deliberately implements one scientific quantity: an **extensive count**.
Counts sum across source pixels and must conserve their total. Density, continuous
fields, and categorical rasters require different estimators and validation contracts;
allocated-grid configuration rejects them instead of carrying speculative, unused
implementations here.

Everything about *missing* data is shared across semantics, and the distinctions are not
interchangeable:

- **Extent shortfall** — the cell reaches outside the raster's footprint. Nobody modelled
  that ground. For an analysis-participating cell this **raises**: a provisioning failure,
  not a partial value.
- **NoData inside the raster** — the product modelled that ground and recorded "no data".
  What that means is ``nodata_policy``'s decision (ocean → zero, hole → unknown).
- **Buffer-only cells** — no analysis-region overlap, so they never enter a regional
  total and their missing data never fails a run. They still matter: a sample point
  near the boundary reaches them in its neighbourhood densities. So their NoData follows
  the same ``nodata_policy`` as an analysis cell's (NoData is decided once), except that
  a strict policy records "unknown" plus a diagnostic instead of raising. They are
  always emitted. Which cells exist is a property of the lattice and the region, never
  of the dataset. A buffer cell that hangs off the raster is unknown, never the partial
  sum of its covered part.

A partial edge block is an **extent** failure, not NoData. Conflating the two is how a
coastline turns into a data hole.

Two allocators, one contract. ``allocate_block`` is the exact integer path for a source
that is congruent with the lattice; ``allocate_off_frame`` is the coverage-fraction path
for one that is not. They return the same ``CellAllocation`` and apply the same
missing-data rules through the same helpers, deliberately: the aligned/off-frame split is
about *how much of a pixel* a cell gets, and must never become a second, quieter set of
policy decisions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ghsci.loaders.builtins._raster_grid_core import resolve_partial_nodata_value
from ghsci.loaders.builtins._raster_preflight import (
    RasterSourceProfile,
    read_decoded_band,
    validate_raster_source,
)
from ghsci.roi._geometry import (
    coerce_to_polygonal,
    transform_densified,
)

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


MAX_MATERIALIZED_GRID_CELLS = 500_000
"""Safety ceiling for list-returning grid strategies.

The loader contract retains a feature, observation, and usually a relationship object
per cell until one transaction can persist the batch. A measured 25,921-cell canonical
run retained about 194 MB (~7.5 kB/cell), so the old 2,000,000-cell limit admitted a
roughly 15 GB result before transient geometry/allocation memory and storage copies.

500k puts the retained result near 3.7 GB at that measured rate. The previous 250k
(~2 GB) was chosen against the repository's 4 GB DuckDB budget, which is a
CONFIGURED limit rather than a machine one: the deployment has 90 GB of RAM, and
real city regions were landing just over the old ceiling — Las Palmas at a 100 m
grain is 694x442 = 306,748 cells, refused for a result that fits several times
over on the host actually running it. A ceiling that rejects the workload it
exists to serve is measuring the wrong thing.

What has NOT changed is the shape of the risk, so treat this as headroom, not as
permission to grow. The batch is still held in memory and written in one
transaction, so cost is linear in cells and the failure at the top is an OOM
rather than a slow run. Anything beyond this wants the streaming batch writer,
not a third larger integer here — and a deployment configured near the 4 GB
DuckDB budget should lower it again rather than inherit this.
"""


def estimate_retained_cells(
    area_m2: float, perimeter_m: float, cell_size_m: float
) -> int:
    """Upper-bound estimate of the grid cells a region polygon retains.

    What the ceiling protects is the retained batch — one object trio per cell
    that *intersects* the polygon — not the bounding-box lattice the fishnet
    loop scans. Interior cells are ``area / cell²``; boundary-crossing cells
    are bounded by the perimeter (each cell-length of boundary opens at most a
    few new cells; ``4·(perimeter/cell + 1)`` over-counts safely). An estimate
    above the true count only ever fails a run early, never admits an
    oversized one.

    Shared by the loader guard and the region-preview API so both quote the
    same number for the same region.
    """
    interior = area_m2 / (cell_size_m * cell_size_m)
    boundary = 4.0 * (perimeter_m / cell_size_m + 1.0)
    return int(math.ceil(interior + boundary))


@dataclass(frozen=True)
class CellAllocation:
    """One cell's aggregated value plus the diagnostics reporting/validation needs.

    ``value is None`` means *unknown* (``nodata_policy="missing"``, a buffer-only cell
    under a strict policy, or a buffer cell hanging off the raster) — never "zero".

    There is no "skipped" outcome: **every** candidate cell gets an allocation, and one
    with nothing under it gets ``value=None``. Dropping those made lattice membership a
    function of the dataset — the exact property the canonical lattice exists to remove.
    Measured before the fix: encoding a buffer ring as NoData rather than 0.0 changed the
    emitted lattice by 22,081 of 36,481 cells, same ground and same ``grid_id``, which on
    a vintage bump would have the source-scoped orphan sweep retire and re-mint them all.

    Pixel counts are ``float`` because the two allocators count differently and both
    answers are exact for their path: the aligned path contributes whole pixels, the
    off-frame path contributes *coverage-weighted* pixels (a pixel half inside the cell
    counts 0.5). Rounding the off-frame figures to integers would discard precisely the
    fractional coverage that distinguishes the two estimators.
    """

    value: float | None
    #: Source pixels carrying real data that contributed to ``value``.
    valid_pixels: float
    #: Pixels inside the raster footprint but flagged NoData.
    nodata_pixels: float
    #: Pixels the raster does not cover at all (extent shortfall).
    outside_pixels: float
    #: Numeric contribution from valid source pixels, independent of whether the
    #: public value is null under ``nodata_policy="missing"``. Conservation audits
    #: compare this quantity with a reference that excludes NoData identically.
    valid_value: float = 0.0
    #: Set when a buffer-only cell could not be resolved under a strict policy.
    diagnostic: str | None = None


def _buffer_only_partial_nodata(
    params: RasterGridLoaderParams, *, record_ref: str, missing_detail: str
) -> tuple[bool, str | None]:
    """Policy for a **buffer-only** cell with NoData under it (some or all of it).

    Shared by both allocators on purpose: this is the one rule where the obvious
    implementation differs from the correct one, so two copies would drift. NoData means
    what ``nodata_policy`` says it means wherever the raster covers the cell, so ``zero``
    keeps what the valid pixels hold (nothing, when none are valid). A buffer cell has no
    analysis-region overlap, so a strict policy must **not** fail the regional ingestion
    over it: it records "unknown" plus a diagnostic instead, consistent with
    ``resolve_partial_nodata_value``, which guards on positive analysis overlap for the
    same reason.

    Returns ``(keep_the_computed_value, diagnostic)``.
    """
    if params.nodata_policy == "zero":
        return True, None
    if params.nodata_policy == "missing":
        return False, None
    return False, (
        f"buffer-only cell {record_ref} {missing_detail}; recorded as unknown rather "
        f"than failing the run (nodata_policy={params.nodata_policy!r} applies to "
        "analysis-participating cells)"
    )


def _sum_valid(values: Any, valid: Any) -> float:
    """Sum valid count pixels using float64 accumulation."""
    import numpy as np

    # Measured against math.fsum on real GHS-POP blocks.
    return float(np.where(valid, values, 0.0).sum(dtype="float64"))


def allocate_block(
    block: Any,
    *,
    params: RasterGridLoaderParams,
    nodata: float | None,
    expected_shape: tuple[int, int],
    analysis_overlap: float,
    record_ref: str,
) -> CellAllocation:
    """Aggregate one analysis cell from its aligned *k×k* source block.

    ``block`` is the source window for this cell, already clipped to the raster — so a
    block smaller than ``expected_shape`` (or empty) is precisely how an extent shortfall
    presents. ``analysis_overlap`` is the cell's geodesic analysis-region fraction, which
    decides whether missing data is an error or merely a buffer cell's business.

    Values are extensive counts and therefore sum. Other raster semantics require
    separate, explicit allocation contracts.
    """
    import numpy as np

    expected_rows, expected_cols = expected_shape
    expected_total = expected_rows * expected_cols
    got_rows, got_cols = (
        (int(block.shape[0]), int(block.shape[1])) if block.size else (0, 0)
    )
    covered = got_rows * got_cols
    outside = expected_total - covered

    participates = analysis_overlap > 0.0
    # A buffer-only cell that hangs off the raster is part unmodelled: whatever the
    # covered part holds is NOT the cell's value, so the cell is unknown (the covered
    # sum is still reported as ``valid_value``, which is what conservation checks).
    truncated = outside > 0 and not participates

    # --- extent shortfall (NOT NoData) --------------------------------
    if outside > 0:
        if participates:
            raise ValueError(
                f"RasterGridLoader: grid cell {record_ref!r} lies inside the analysis "
                f"region but extends beyond the source raster's extent "
                f"({covered}/{expected_total} source pixels covered). That is a data "
                "provisioning failure, not a partial value: aggregating it from the "
                "covered part alone would silently misstate the cell. Supply a raster "
                "that covers the analysis region (or a mosaic/VRT of the adjacent tiles)."
            )
        if covered == 0:
            # Nothing under it to aggregate — but the cell still exists on the lattice.
            return CellAllocation(
                value=None,
                valid_pixels=0,
                nodata_pixels=0,
                outside_pixels=outside,
                valid_value=0.0,
            )

    values = np.asarray(block, dtype="float64")
    invalid = ~np.isfinite(values)
    if nodata is not None:
        invalid = invalid | (values == float(nodata))
    valid = ~invalid
    valid_count = int(valid.sum())
    nodata_count = int(invalid.sum())

    if valid_count == 0:
        # No data at all here: policy's business, in the buffer as in the region. A
        # product may spell unpopulated ground NoData (WorldPop's constrained rasters do
        # for unsettled land), and `zero` reads it as such wherever the raster covers the
        # cell; only a cell hanging off the raster stays unknown.
        if not participates:
            keep, diagnostic = (
                (False, None)
                if truncated
                else _buffer_only_partial_nodata(
                    params, record_ref=record_ref, missing_detail="has no valid pixels"
                )
            )
            return CellAllocation(
                value=0.0 if keep else None,
                valid_pixels=0,
                nodata_pixels=nodata_count,
                outside_pixels=outside,
                valid_value=0.0,
                diagnostic=diagnostic,
            )
        value = resolve_partial_nodata_value(
            params,
            # Nothing valid contributed, under any semantics.
            valid_value_sum=0.0,
            record_ref=record_ref,
            detail=(
                "the source raster has no data anywhere in that cell (every pixel is "
                "NaN or at the NoData value)"
            ),
        )
        return CellAllocation(
            value=value,
            valid_pixels=0,
            nodata_pixels=nodata_count,
            outside_pixels=outside,
            valid_value=0.0,
        )

    combined = _sum_valid(values, valid)

    if nodata_count == 0:
        return CellAllocation(
            value=None if truncated else combined,
            valid_pixels=valid_count,
            nodata_pixels=0,
            outside_pixels=outside,
            valid_value=combined,
        )

    # --- partially NoData ---------------------------------------------
    if participates:
        # ``zero`` preserves what valid pixels contributed; it must never return 0.0 for
        # a 90%-populated cell with a 10% hole.
        value = resolve_partial_nodata_value(
            params,
            valid_value_sum=combined,
            record_ref=record_ref,
            detail=(
                f"the source raster has no data for {nodata_count} of "
                f"{valid_count + nodata_count} pixels in that cell"
            ),
        )
        return CellAllocation(
            value=value,
            valid_pixels=valid_count,
            nodata_pixels=nodata_count,
            outside_pixels=outside,
            valid_value=combined,
        )

    keep, diagnostic = _buffer_only_partial_nodata(
        params,
        record_ref=record_ref,
        missing_detail=f"has {nodata_count} NoData pixels",
    )
    return CellAllocation(
        value=combined if keep and not truncated else None,
        valid_pixels=valid_count,
        nodata_pixels=nodata_count,
        outside_pixels=outside,
        valid_value=combined,
        diagnostic=diagnostic,
    )


#: Cell edges are subdivided to ``cell_size_m / _DENSIFY_DIVISOR`` before being reprojected
#: into the raster's CRS.
#:
#: A lattice cell is a rectangle in the GRID's CRS; in the raster's CRS its edges are
#: curves, and transforming only the four corners hands exactextract a polygon that is not
#: the cell — biasing every boundary pixel's coverage fraction. Measured convergence of the
#: reprojected planar area, halving from the full edge: a 100 m ``g1`` cell converges to
#: <1.2e-10 relative after ONE halving (``cell/2``) for EPSG:4326, EPSG:6933 and EPSG:3857
#: at 0°N, 33°N and 61°N. 8 is four halvings past that — cheap insurance against a coarser
#: grid or a wilder projection, pinned by ``test_off_frame_densification_is_converged``.
#:
#: Removing densification entirely is invisible to CONSERVATION: the shape error is
#: per-cell (3.5e-07 of a 100 m cell's area at 26.6°N in EPSG:4326) and cancels across
#: shared interior edges, so the union total stays at 2.2e-09 against a 1e-07 gate. It is
#: ``test_off_frame_per_cell_oracle_on_a_geographic_source`` that catches it — a
#: conservation test alone would let this constant be deleted.
_DENSIFY_DIVISOR = 8

#: Slack on ratios of two planar areas in the same plane. Float noise, not a policy knob.
_EXTENT_RTOL = 1e-6


def allocate_off_frame(
    cells_grid_crs: Sequence[Any],
    *,
    src: Any,
    grid_crs: str,
    params: RasterGridLoaderParams,
    analysis_overlaps: Sequence[float],
    record_refs: Sequence[str],
    source_profile: RasterSourceProfile | None = None,
) -> list[CellAllocation]:
    """Allocate cells from a source that is **not** congruent with the lattice.

    Each cell is reprojected into the raster's CRS and given the coverage-fraction-weighted
    aggregate of the pixels it overlaps (``exactextract``). Conservative over a complete,
    non-overlapping partition — **under an explicit assumption**: that each source pixel's
    quantity is uniformly distributed within it. That assumption is what makes the
    arithmetic conserve; it does not recover sub-pixel distribution, and no amount of
    agreement in a conservation test says otherwise.

    Batched in one ``exact_extract`` call rather than one per cell. That is not only faster:
    exactextract's own grid handling is per-call, so a per-cell loop would give each cell an
    independently-derived read window and make an off-by-one impossible to spot.

    **Every area here is planar, in the RASTER's coordinate plane** — cell area, raster
    intersection and valid coverage alike. Mixing planes (say, a geodesic cell area against
    a planar coverage) produces a ratio of two different quantities that still looks like a
    fraction. For a geographic raster these planar degree-space areas measure *coverage
    completeness only* and are never reported as scientific area; the cell's real area comes
    from the geodesic pass in the caller.
    """
    import geopandas as gpd
    import numpy as np
    import shapely.geometry
    from exactextract import exact_extract

    # `params.nodata` needs no guard here. It used to: exactextract read the sentinel from
    # the raster's own metadata, so an override could be honoured on the aligned path and
    # silently ignored here. `_decoded_source` ended that — the override is applied by
    # `read_decoded_band` and reaches exactextract already baked into the array as NaN.
    n = len(cells_grid_crs)
    if not (n == len(analysis_overlaps) == len(record_refs)):
        raise ValueError(
            "allocate_off_frame: cells, analysis_overlaps and record_refs must be the "
            f"same length; got {n}, {len(analysis_overlaps)}, {len(record_refs)}"
        )
    if n == 0:
        return []

    to_raster = _transform_to(grid_crs, src.crs)
    segment = _cell_size_of(cells_grid_crs[0]) / _DENSIFY_DIVISOR
    cells_raster = transform_densified(
        cells_grid_crs, transform=to_raster, max_segment_m=segment
    )

    value_op = "sum"
    # `count` weighted by cell area is the VALID area (exactextract skips NoData and NaN
    # alike), in the raster plane. Unweighted `count` would be a sum of coverage
    # FRACTIONS — a pixel count, not an area — and dividing it by an area would silently
    # scale the result by the pixel size.
    source = _decoded_source(src, cells_raster, params=params, profile=source_profile)
    if source is None:
        # Every cell lies off the raster. `_resolve_off_frame_cell` already owns that
        # case; give it zeros rather than asking exactextract about an empty window.
        values = np.zeros(n, dtype="float64")
        valid_areas = np.zeros(n, dtype="float64")
        frame = None
    else:
        frame = exact_extract(
            source,
            gpd.GeoDataFrame(
                {"i": range(n)}, geometry=cells_raster, crs=src.crs
            ),  # crs= IS the "verify the cells match the raster" step
            [value_op, "count(coverage_weight=area_cartesian)"],
            include_cols=["i"],
            # Traversal order only — the source is already an in-memory array, so this
            # no longer avoids re-decoding anything. Measured neutral (2.269 s vs 2.330 s
            # over 25,921 cells); pinned so a future source change cannot quietly move it.
            strategy="raster-sequential",
            output="pandas",
        )
        # Results are zipped back to cells POSITIONALLY, so a reordering would give every
        # cell another cell's people — and global conservation would still pass, because
        # the total is invariant under a permutation. Carrying the index through and
        # checking it costs one column and closes the only failure mode conservation
        # cannot see.
        if list(frame["i"]) != list(range(n)):
            raise AssertionError(
                "exactextract returned features out of input order; allocation is "
                "matched to cells by position. This is a hard failure rather than a "
                "re-sort because it means the library's contract changed under us and "
                "the rest of the mapping assumptions need re-checking."
            )
        values = frame[value_op].to_numpy(dtype="float64")
        valid_areas = frame["count"].to_numpy(dtype="float64")

    # ``read_decoded_band`` already normalises +/-inf to NaN, so an infinity cannot reach
    # a pixel here — but a finite sum can still overflow to one. Cheap post-condition:
    # writing inf as a cell value would poison every downstream total in silence.
    if np.isinf(values).any():
        bad = int(np.isinf(values).sum())
        raise ValueError(
            f"RasterGridLoader: off-frame allocation summed to a non-finite value for "
            f"{bad} of {n} cells. Source pixels are decoded before aggregation, so this "
            "is an overflow in the accumulation rather than an infinity in the raster."
        )

    raster_extent = shapely.geometry.box(*src.bounds)
    pixel_area = abs(
        float(src.transform.a) * float(src.transform.e)
        - float(src.transform.b) * float(src.transform.d)
    )

    return [
        _resolve_off_frame_cell(
            value=float(values[i]),
            valid_area=float(valid_areas[i]),
            cell_raster=cells_raster[i],
            raster_extent=raster_extent,
            pixel_area=pixel_area,
            analysis_overlap=float(analysis_overlaps[i]),
            record_ref=record_refs[i],
            params=params,
        )
        for i in range(n)
    ]


def coverage_reference_sums(
    zones_grid_crs: dict[tuple[int, int], Any],
    *,
    src: Any,
    grid_crs: str,
    params: RasterGridLoaderParams,
    cell_size_m: float,
    source_profile: RasterSourceProfile | None = None,
) -> dict[tuple[int, int], float]:
    """Area-weighted count reference over disjoint canonical audit-zone unions.

    This is a structural runtime oracle: it catches omitted cells, partition
    leakage, and wrong zone membership. Independent Shapely per-cell coverage
    remains the scientific CI oracle because this reference intentionally uses
    the same documented estimator as the allocation under test — and, since both
    now decode through ``read_decoded_band``, the same view of which pixels are
    valid. It cannot disagree with the allocation about what a pixel *means*.
    """
    import geopandas as gpd
    from exactextract import exact_extract

    if not zones_grid_crs:
        return {}
    keys = sorted(zones_grid_crs)
    to_raster = _transform_to(grid_crs, src.crs)
    transformed = transform_densified(
        [zones_grid_crs[key] for key in keys],
        transform=to_raster,
        max_segment_m=cell_size_m / _DENSIFY_DIVISOR,
    )
    source = _decoded_source(src, transformed, params=params, profile=source_profile)
    if source is None:
        return dict.fromkeys(keys, 0.0)
    frame = exact_extract(
        source,
        gpd.GeoDataFrame({"i": range(len(keys))}, geometry=transformed, crs=src.crs),
        ["sum"],
        include_cols=["i"],
        strategy="raster-sequential",
        output="pandas",
    )
    if list(frame["i"]) != list(range(len(keys))):
        raise AssertionError("exactextract reordered canonical audit zones")
    values = frame["sum"].to_numpy(dtype="float64")
    return {
        key: 0.0 if math.isnan(float(values[i])) else float(values[i])
        for i, key in enumerate(keys)
    }


#: Segment length, in degrees, for densifying a cell's in-region piece before it is
#: reprojected into the raster's CRS: about 11 m, finer than the cell edges' own
#: densification (cell/8) at every registered grain. The region's edges are straight
#: in lon/lat (as the area fraction measures them) and curve in a projected raster.
_PIECE_DENSIFY_DEG = 1e-4


def population_shares(
    cells_4326: Sequence[Any],
    area_fractions: Sequence[float],
    cell_people: Sequence[float],
    *,
    boundary_4326: Any,
    src: Any,
    params: RasterGridLoaderParams,
    source_profile: RasterSourceProfile | None = None,
) -> list[float]:
    """The share of each cell's modelled population that lies inside the boundary.

    A boundary cell's people are not spread evenly over the cell: the raster says where
    they are, at its own pixel size. So the share is measured on the source pixels with
    the estimator that gives a cell its value, numerator and denominator alike,

        share = P(cell ∩ boundary) / P(cell),  P(g) = sum(v x |pixel ∩ g| / |pixel|)

    both from ONE ``pieces_population`` call over the cells' in-boundary pieces and the
    same cells' whole footprints, clipped to [0, 1]. It assumes uniformity only inside
    a source pixel. Assuming it inside the analysis cell instead (the area fraction)
    put a coastal city's people in the sea: 11.9% of Las Palmas at the 1000 m level,
    3.8% at 500 m, 0.2% on a 100 m fishnet or with WorldPop at 100 m.

    The denominator is the cell's pixel people, not its stored value: a stored value
    can be rounded or come from another estimator (a resampled raster), and a share is a
    fraction of the people the pixels place in the cell. ``cell_people`` (the stored
    values) only selects the cells that hold people (> 0). Custom areas apportion a
    cell by the same rule (``loaders.builtins.custom_areas._cell_shares``), so the areas tiling the
    region add up to its share.

    Cells wholly inside or outside keep 1 or 0. A cell holding no population (stored,
    or on its pixels) keeps its area fraction: there are no people to locate, and a
    scenario that puts some there has nothing better to apportion them by. So does
    every cell when no piece reaches the raster (no coverage). Callers whose cells ARE
    source pixels skip this, because there the two shares are one and the same number;
    a resampled ``raster_pixels`` run (legacy GHSCI's Standard grid) is restamped
    against the ORIGINAL raster in ``RasterGridLoader.derive_columnar``.
    """
    shares = [float(fraction) for fraction in area_fractions]
    boundary = [
        i
        for i, fraction in enumerate(shares)
        if is_split_with_people(fraction, cell_people[i])
    ]
    if not boundary:
        return shares
    pieces = [
        coerce_to_polygonal(
            cells_4326[i].intersection(boundary_4326),
            context="cell inside the region",
        )
        for i in boundary
    ]
    fractions = pixel_people_fractions(
        pieces,
        boundary,
        cells_4326,
        src=src,
        params=params,
        source_profile=source_profile,
    )
    if fractions is None:
        return shares
    for i, fraction in zip(boundary, fractions, strict=True):
        if fraction is not None:
            shares[i] = fraction
    return shares


def is_split_with_people(area_fraction: float, people: float) -> bool:
    """Whether a cell's people share must be measured on the pixels: the boundary
    splits it (0 < area fraction < 1) and its stored value says it holds people."""
    return 0.0 < area_fraction < 1.0 and people > 0.0


def pixel_people_fractions(
    pieces_4326: Sequence[Any],
    owners: Sequence[int],
    cells_4326: Sequence[Any],
    *,
    src: Any,
    params: RasterGridLoaderParams,
    source_profile: RasterSourceProfile | None = None,
) -> list[float | None] | None:
    """Each piece's share of its cell's pixel people, ``P(piece) / P(cells_4326[owners[k]])``
    clipped to [0, 1], the one people-share rule (ADR 0021) for the region
    (``population_shares``) and custom areas (``loaders.builtins.custom_areas._cell_shares``).

    One ``pieces_population`` call over the pieces and each owning cell's footprint
    once, so numerator and denominator are measured alike. ``None`` for a piece whose
    cell holds no pixel people (nothing to locate); ``None`` overall when no piece
    reaches the raster (no coverage). The caller keeps its area share either way."""
    cells = sorted(set(owners))
    measured = pieces_population(
        [*pieces_4326, *(cells_4326[i] for i in cells)],
        src=src,
        params=params,
        source_profile=source_profile,
    )
    if measured is None:
        return None
    whole = dict(zip(cells, measured[len(pieces_4326) :], strict=True))
    return [
        min(1.0, max(0.0, held / whole[i])) if whole[i] > 0.0 else None
        for held, i in zip(measured[: len(pieces_4326)], owners, strict=True)
    ]


def pieces_population(
    pieces_4326: Sequence[Any],
    *,
    src: Any,
    params: RasterGridLoaderParams,
    source_profile: RasterSourceProfile | None = None,
) -> list[float] | None:
    """The people on the source pixels inside each piece of a cell, in order:
    ``sum(v x |pixel ∩ piece| / |pixel|)``, the estimator that gave the cell its value.

    One ``exact_extract`` over every piece, so the region's pieces and every custom
    area's pieces are measured by the same call (ADR 0021). Each piece is densified in
    lon/lat before it is reprojected to the raster's CRS, where its straight edges
    curve. ``None`` when no piece reaches the raster: no coverage, and the caller keeps
    its area shares. The decision is per batch, over the window of every piece."""
    import geopandas as gpd
    from exactextract import exact_extract

    if not pieces_4326:
        return []
    pieces_raster = transform_densified(
        list(pieces_4326),
        transform=_transform_to("EPSG:4326", src.crs),
        max_segment_m=_PIECE_DENSIFY_DEG,
    )
    source = _decoded_source(src, pieces_raster, params=params, profile=source_profile)
    if source is None:  # per batch: no piece reaches the raster
        return None
    frame = exact_extract(
        source,
        gpd.GeoDataFrame(
            {"i": range(len(pieces_raster))}, geometry=pieces_raster, crs=src.crs
        ),
        ["sum"],
        include_cols=["i"],
        strategy="raster-sequential",
        output="pandas",
    )
    if list(frame["i"]) != list(range(len(pieces_raster))):
        raise AssertionError("exactextract reordered the cell pieces")
    return [
        0.0 if math.isnan(value) else value
        for value in frame["sum"].to_numpy(dtype="float64").tolist()
    ]


def _resolve_off_frame_cell(
    *,
    value: float,
    valid_area: float,
    cell_raster: Any,
    raster_extent: Any,
    pixel_area: float,
    analysis_overlap: float,
    record_ref: str,
    params: RasterGridLoaderParams,
) -> CellAllocation:
    """The per-cell rules, in the order the missing-data distinctions require."""
    participates = analysis_overlap > 0.0
    cell_area = float(cell_raster.area)
    if cell_area <= 0.0:
        raise ValueError(
            f"RasterGridLoader: cell {record_ref!r} has zero area in the raster's CRS "
            f"({cell_raster.wkt[:80]}). Every coverage fraction below divides by it, so "
            "there is no meaningful allocation to make."
        )
    in_raster_area = float(cell_raster.intersection(raster_extent).area)
    outside_area = max(cell_area - in_raster_area, 0.0)
    # Same rule as the aligned path: a buffer-only cell hanging off the raster is part
    # unmodelled, so it is unknown rather than a partial value flagged ok.
    truncated = not participates and in_raster_area < cell_area * (1.0 - _EXTENT_RTOL)
    # NoData is what the raster covers but declines to answer for; anything past the
    # footprint was never modelled and is a different failure entirely.
    nodata_area = max(in_raster_area - valid_area, 0.0)

    def allocated(
        value: float | None,
        *,
        valid_value: float = 0.0,
        diagnostic: str | None = None,
    ) -> CellAllocation:
        """Every return below carries the same coverage accounting, in pixel units."""
        return CellAllocation(
            value=value,
            valid_pixels=valid_area / pixel_area,
            nodata_pixels=nodata_area / pixel_area,
            outside_pixels=outside_area / pixel_area,
            valid_value=valid_value,
            diagnostic=diagnostic,
        )

    # 1. Extent shortfall. NOT NoData, and not negotiable for a participating cell.
    if in_raster_area < cell_area * (1.0 - _EXTENT_RTOL):
        if participates:
            raise ValueError(
                f"RasterGridLoader: grid cell {record_ref!r} lies inside the analysis "
                f"region but extends beyond the source raster's extent (only "
                f"{in_raster_area / cell_area:.1%} of the cell is covered). That is a data "
                "provisioning failure, not a partial value: aggregating it from the "
                "covered part alone would silently misstate the cell. Supply a raster that "
                "covers the analysis region (or a mosaic/VRT of the adjacent tiles)."
            )
        if in_raster_area <= 0.0:
            # Outside the raster entirely — unknown, but still a cell on the lattice.
            return allocated(None)

    # 2. Nothing valid under the cell at all: policy's business, as on the aligned path.
    if valid_area <= 0.0:
        if not participates:
            if truncated:
                return allocated(None)
            keep, diagnostic = _buffer_only_partial_nodata(
                params, record_ref=record_ref, missing_detail="has no valid pixels"
            )
            return allocated(0.0 if keep else None, diagnostic=diagnostic)
        return allocated(
            resolve_partial_nodata_value(
                params,
                valid_value_sum=0.0,
                record_ref=record_ref,
                detail=(
                    "the source raster has no data anywhere in that cell (every "
                    "overlapping pixel is NaN or at the NoData value)"
                ),
            )
        )

    # Past here the cell HAS valid coverage, so the estimator owes a real number. NaN is
    # allowed to reach this function precisely because it is how `mean` spells "no valid
    # coverage" — steps 1 and 2 above are its home. Arriving here with one means coverage
    # and value disagree, which no branch below can express: `zero` would keep it, and a
    # NaN written as a cell value propagates silently through every downstream total.
    if not math.isfinite(value):
        raise ValueError(
            f"RasterGridLoader: cell {record_ref!r} has {valid_area:.4g} units^2 of valid "
            f"coverage but the aggregator returned {value!r}. A non-finite value is only "
            "meaningful for a cell with no valid coverage at all, so this is an "
            "unmodelled disagreement between the value and the coverage weights rather "
            "than a property of the data."
        )

    # 3. Fully covered by valid data — the ordinary case.
    if nodata_area <= in_raster_area * _EXTENT_RTOL:
        return allocated(None if truncated else value, valid_value=value)

    # 4. Part valid, part NoData.
    missing_detail = f"is {nodata_area / in_raster_area:.1%} NoData by area"
    if participates:
        return allocated(
            resolve_partial_nodata_value(
                params,
                # What the VALID pixels contributed. Under "zero" this survives untouched:
                # only the NoData portion contributes nothing. Returning 0.0 here would
                # delete real population from every part-NoData cell.
                valid_value_sum=value,
                record_ref=record_ref,
                detail=f"the source raster {missing_detail} over that cell",
            ),
            valid_value=value,
        )
    keep, diagnostic = _buffer_only_partial_nodata(
        params, record_ref=record_ref, missing_detail=missing_detail
    )
    return allocated(
        value if keep and not truncated else None,
        valid_value=value,
        diagnostic=diagnostic,
    )


def _cell_size_of(cell: Any) -> float:
    """The cell's larger side in grid-CRS units — what the densification is a fraction of."""
    min_x, min_y, max_x, max_y = cell.bounds
    return float(max(max_x - min_x, max_y - min_y))


def _decoded_source(
    src: Any,
    geometries_raster_crs: Sequence[Any],
    *,
    params: RasterGridLoaderParams,
    profile: RasterSourceProfile | None = None,
) -> Any | None:
    """An exactextract source over the **same decoded array the aligned path uses**.

    ``RasterioRasterSource`` hands exactextract the file and lets it read. That read
    silently drops the band's validity mask for any window smaller than the whole raster
    — which is every real AOI. Measured on one masked pixel: the aligned path removed
    6,956 people and the off-frame path removed none, from the same bytes, differing only
    in where the lattice happened to fall. On a *scaled* band it is worse: exactextract
    reports no NoData sentinel at all, so NoData rides on the mask alone, and masked-array
    arithmetic leaves the raw sentinel in the buffer — the dropped mask then allocates
    ``-200`` people.

    So decode first, exactly once, through ``read_decoded_band`` — the same function the
    aligned path uses — and hand exactextract the result. Invalid samples arrive as NaN,
    which exactextract skips. Validity then cannot depend on alignment, by construction
    rather than by assertion.

    A ``np.ma`` array would reintroduce the same bug: the mask is dropped exactly as it is
    for a file source. NaN is the only channel that survives. Returns ``None`` when the
    cells fall entirely outside the raster, which the caller must treat as no coverage.
    """
    import rasterio.windows
    from exactextract.raster import NumPyRasterSource

    if profile is None:
        profile = validate_raster_source(
            src, band=params.band, source_path=str(params.source_path)
        )

    min_x = min(geom.bounds[0] for geom in geometries_raster_crs)
    min_y = min(geom.bounds[1] for geom in geometries_raster_crs)
    max_x = max(geom.bounds[2] for geom in geometries_raster_crs)
    max_y = max(geom.bounds[3] for geom in geometries_raster_crs)
    requested = rasterio.windows.from_bounds(
        min_x, min_y, max_x, max_y, transform=src.transform
    )
    # Round outward, then clamp — the same integer arithmetic as `resolve_region_window`.
    # `round_offsets`/`round_lengths` round the offset and the length independently, which
    # can shave a row off one edge and leave the window transform describing a different
    # rectangle than the array.
    col_off = max(0, math.floor(requested.col_off))
    row_off = max(0, math.floor(requested.row_off))
    col_end = min(src.width, math.ceil(requested.col_off + requested.width))
    row_end = min(src.height, math.ceil(requested.row_off + requested.height))
    if col_end <= col_off or row_end <= row_off:
        return None

    window = rasterio.windows.Window(
        col_off, row_off, col_end - col_off, row_end - row_off
    )
    values = read_decoded_band(
        src,
        profile=profile,
        window=window,
        nodata_override=params.nodata,
        counts=params.value_semantics == "count",
    )
    left, bottom, right, top = rasterio.windows.bounds(window, src.transform)
    # `NumPyRasterSource` takes OUTER pixel edges, and row 0 is the north row — the same
    # convention `windows.bounds` returns, so there is no half-pixel adjustment to make.
    # `srs_wkt` is not decoration: exactextract's CRS check passes silently when either
    # side is None, so omitting it would delete the cells-match-the-raster guard.
    return NumPyRasterSource(
        values,
        left,
        bottom,
        right,
        top,
        srs_wkt=src.crs.wkt,
    )


def _transform_to(source_crs: str, target_crs: Any) -> Any:
    """Transform callable via the shared per-pair Transformer cache in
    ``spatial.geo`` — building a PROJ pipeline per call would dominate the
    runtime of a lattice with thousands of cells. ``target_crs`` is the raster's
    own CRS object: the cache keys it by WKT, never an EPSG database search."""
    from ghsci.spatial.geo import transformer

    return transformer(source_crs, target_crs).transform


__all__ = [
    "MAX_MATERIALIZED_GRID_CELLS",
    "CellAllocation",
    "allocate_block",
    "allocate_off_frame",
    "coverage_reference_sums",
    "estimate_retained_cells",
    "is_split_with_people",
    "pieces_population",
    "pixel_people_fractions",
    "population_shares",
]
