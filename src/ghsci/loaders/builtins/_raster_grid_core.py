"""Shared substrate for ``RasterGridLoader`` — per-raster + per-pixel + per-cell
primitives, plus the modern (default) pixel-vectorization strategy.

Pulled out of ``raster_grid.py`` so raster-native vectorization and the
allocation strategies share one definition of the raster-read prologue, decoded
value gate, pixel geometry, and per-cell write contract. A private scalar
reference is retained solely as a correctness oracle for the production
vectorized path.

``RasterGridLoaderParams`` stays in ``raster_grid.py`` (the loader's public param
surface); these functions reference it only as a type annotation, imported under
``TYPE_CHECKING`` so this module never imports ``raster_grid`` at runtime (no
import cycle). At runtime they just read ``params`` attributes.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

import shapely.geometry
import shapely.prepared

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._raster_grid_emit import emit_grid_cells_columnar
from ghsci.loaders.builtins._raster_preflight import (
    RasterSourceProfile,
    read_decoded_band,
    validate_raster_source,
)
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    geodesic_area_km2,
    to_4326_densified,
    to_4326_densified_many,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

import logging

_CORE_LOG = logging.getLogger("ghsci.loaders.raster_grid.core")

_MAX_STRIPE_PIXELS = 1_000_000
"""Soft cap on the pixels held in one stripe read by the vectorised pixel path.

Bounds peak raster memory to ~8 MB of float64 per stripe (plus its transient Shapely
arrays) irrespective of window size, while staying large enough that a city-scale AOI
(Las Palmas is ~51k pixels) is still a single stripe and pays nothing for the loop.
Rounded down to a whole number of the raster's block height — see ``stripe_height``.
"""

# ``geodesic_area_km2`` is reused at emit time to stash ``area_km2`` per pixel
# cell on ``FeatureWrite.attributes_json``. Per Slice 5 of the profiling plan
# (population_per_sqkm), precomputing area at insert time turns the downstream
# kernel's per-row pyproj call into a dict lookup.


def resolve_region_window(
    src: Any,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    *,
    window_polygon_4326: Any | None = None,
    source_profile: RasterSourceProfile | None = None,
) -> tuple[Any, Any]:
    """Resolve the read window WITHOUT reading it: validate the band, reject
    rotated/sheared rasters, resolve nodata, project the region into the raster's CRS
    and compute the (clamped, outward-rounded) ``Window``.

    Split out of ``open_region_window`` so a caller can read the window in bounded
    pieces (``iter_region_stripes``) instead of materialising the whole thing. See
    ``open_region_window`` for the parameter and rounding semantics.

    Returns ``(window, region_in_src)``. NoData is not returned: every caller reads
    through :func:`read_decoded_band`, which has already normalised invalid samples to
    NaN. Carrying the raw sentinel beyond that boundary invites an incorrect second
    comparison against decoded/scaled values.
    """
    import pyproj
    import shapely.ops as sops
    from rasterio.windows import Window, from_bounds

    if source_profile is None:
        validate_raster_source(
            src,
            band=params.band,
            source_path=str(params.source_path),
        )
    to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform
    region_in_src = sops.transform(to_src, region_polygon_4326)
    window_in_src = (
        region_in_src
        if window_polygon_4326 is None
        else sops.transform(to_src, window_polygon_4326)
    )
    try:
        requested = from_bounds(*window_in_src.bounds, transform=src.transform)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"RasterGridLoader: region bounds {window_in_src.bounds} "
            f"don't intersect raster {params.source_path!r}."
        ) from exc
    # Round outward (floor the offsets, ceil the far edge) so no partially-covered
    # pixel is dropped, then clamp into the raster. Doing the integer arithmetic here
    # rather than via round_offsets/round_lengths keeps the offsets and the lengths
    # consistent with each other — rounding them independently can shave the last row
    # or column, and `src.window_transform` would then disagree with `band_data`.
    col_off = max(0, math.floor(requested.col_off))
    row_off = max(0, math.floor(requested.row_off))
    col_end = min(src.width, math.ceil(requested.col_off + requested.width))
    row_end = min(src.height, math.ceil(requested.row_off + requested.height))
    if col_end <= col_off or row_end <= row_off:
        raise ValueError(
            f"RasterGridLoader: region bounds {window_in_src.bounds} "
            f"don't intersect raster {params.source_path!r} "
            f"(raster bounds {tuple(src.bounds)})."
        )
    window = Window(col_off, row_off, col_end - col_off, row_end - row_off)
    return window, region_in_src


def require_raster_covers_region(
    src: Any, analysis_polygon_4326: Any, params: RasterGridLoaderParams
) -> None:
    """``raster_pixels`` makes one cell per pixel the analysis region touches, so a
    region that extends past the raster is a silently SHORT count: the pixels that do
    not exist simply produce no cells. The lattice methods raise per cell for the same
    situation, and the spec promises "never a short count", so this one raises too.

    The raster's footprint is a rectangle in its own CRS, so the region lies inside it
    exactly when its bounds do; a millionth of a pixel absorbs the reprojection's
    rounding (about 1e-9 m), no more: a strip of the region missing from a raster that
    a clip tool shaved by half a pixel is a short count too. Buffer-only area (outside
    the analysis region) may hang off the raster: it is not analytical."""
    import pyproj
    import shapely.ops as sops

    to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform
    min_x, min_y, max_x, max_y = sops.transform(to_src, analysis_polygon_4326).bounds
    left, bottom, right, top = src.bounds
    slack_x, slack_y = abs(src.transform.a) * 1e-6, abs(src.transform.e) * 1e-6
    if (
        min_x < left - slack_x
        or max_x > right + slack_x
        or min_y < bottom - slack_y
        or max_y > top + slack_y
    ):
        raise ValueError(
            "RasterGridLoader: the analysis region extends beyond the source raster's "
            f"extent (region bounds {(min_x, min_y, max_x, max_y)}, raster bounds "
            f"{tuple(src.bounds)}), so the grid would be a short count: pixels the "
            f"raster does not have produce no cells. Supply a raster that covers the "
            f"analysis region ({params.source_path!r} does not); a clip made to the "
            "region's bounds can lose half a pixel at each edge, so clip with a margin."
        )


def stripe_height(
    src: Any, window: Any, *, band: int = 1, max_stripe_pixels: int
) -> int:
    """Rows per stripe: a whole number of the raster's own block height, sized so a
    stripe holds at most ``max_stripe_pixels`` cells.

    Aligning to the block height means each stripe read lands on the COG's internal
    tiling instead of straddling it; a full-AOI-width stripe (rather than one block)
    is what keeps the emitted order globally row-major.
    """
    block_h = 1
    try:
        # block_shapes is (rows, cols) per band; band is 1-indexed.
        block_h = max(1, int(src.block_shapes[band - 1][0]))
    except (AttributeError, IndexError, TypeError):  # pragma: no cover - defensive
        block_h = 1
    width = max(1, int(window.width))
    rows_budget = max(1, max_stripe_pixels // width)
    if rows_budget <= block_h:
        return block_h
    return block_h * (rows_budget // block_h)


def iter_region_stripes(
    src: Any,
    params: RasterGridLoaderParams,
    window: Any,
    *,
    max_stripe_pixels: int,
    source_profile: RasterSourceProfile | None = None,
) -> Iterator[tuple[Any, Any, Any]]:
    """Yield ``(band_data, stripe_window, stripe_transform)`` for the read window, in
    **full-AOI-width horizontal stripes, top to bottom**.

    Bounded memory: only one stripe of the raster is resident at a time, so a
    continental window no longer has to fit in RAM. Full-width stripes in increasing
    global row order (rather than per-block iteration, which would emit block-major)
    preserve the row-major emission order and therefore the deterministic
    "first offending pixel" of ``nodata_policy="error"``.
    """
    from rasterio.windows import Window

    profile = source_profile or validate_raster_source(
        src,
        band=params.band,
        source_path=str(params.source_path),
    )
    rows = stripe_height(
        src,
        window,
        band=params.band,
        max_stripe_pixels=max_stripe_pixels,
    )
    row_off = int(window.row_off)
    row_end = row_off + int(window.height)
    for start in range(row_off, row_end, rows):
        height = min(rows, row_end - start)
        stripe = Window(int(window.col_off), start, int(window.width), height)
        yield (
            read_decoded_band(
                src,
                profile=profile,
                window=stripe,
                nodata_override=params.nodata,
                counts=params.value_semantics == "count",
            ),
            stripe,
            src.window_transform(stripe),
        )


def open_region_window(
    src: Any,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    *,
    window_polygon_4326: Any | None = None,
    source_profile: RasterSourceProfile | None = None,
) -> tuple[Any, Any, Any, Any]:
    """Shared Rasterio read prologue for scalar-reference and aligned allocation paths:
    validate the band,
    resolve nodata (param override beats raster metadata), project the region into the
    raster's CRS, and read ONLY the window that matters (avoid full raster reads on
    continent-scale tiles).

    ``window_polygon_4326`` extends the *read window* beyond the acquisition region
    without widening the region itself. ``metric_regular`` needs this: a fishnet cell
    straddling the acquisition boundary draws pixels from outside it, and reading only
    the region's own bounds would silently short-count that cell. It defaults to
    ``region_polygon_4326``, which is what ``raster_pixels`` wants (its cells *are*
    pixels, so they never reach past the window).

    The window is clamped to the raster's own extent, so a candidate polygon hanging
    off the edge of the data yields a smaller read rather than a shape/transform
    mismatch. Cells that end up only partially covered are caught downstream, where
    the caller can tell "outside the raster" from "nodata inside the raster".

    Returns ``(band_data, window, window_transform, region_in_src)`` where
    ``region_in_src`` is ``region_polygon_4326`` in the source raster's CRS. Invalid
    samples in ``band_data`` are NaN; the raw NoData sentinel deliberately does not
    escape the decoding boundary.

    Reads the window in one call for the private scalar reference. The vectorized pixel
    path instead uses ``resolve_region_window`` + ``iter_region_stripes`` so its peak
    memory is one stripe rather than the whole window.
    """
    window, region_in_src = resolve_region_window(
        src,
        params,
        region_polygon_4326,
        window_polygon_4326=window_polygon_4326,
        source_profile=source_profile,
    )
    profile = source_profile or validate_raster_source(
        src,
        band=params.band,
        source_path=str(params.source_path),
    )
    band_data = read_decoded_band(
        src,
        profile=profile,
        window=window,
        nodata_override=params.nodata,
        counts=params.value_semantics == "count",
    )
    return band_data, window, src.window_transform(window), region_in_src


def accept_value(raw: float, params: RasterGridLoaderParams) -> float | None:
    """The decoded-value gate shared by scalar and vectorized raster-pixel paths.

    Returns the pixel's (optionally rounded) value, or ``None`` when the decoded pixel
    carries **no data** (NaN).

    ``None`` means "no data here", *not* "skip this pixel" and emphatically not "zero".
    What no-data means for the emitted cell is ``params.nodata_policy``'s decision, and
    it belongs to the caller: for a population product nodata may be ocean (zero
    people), but for another raster it may be a hole in the data (unknown people), and
    conflating those is how a regional total quietly loses population.

    Configurable value *thresholds* are not applied here — they run in the ingestion
    Filter phase (``loaders/filters.py``) over the built cells, so the grid is produced
    complete and policy filtering is one uniform mechanism.
    """
    if not math.isfinite(raw):
        return None
    return round(raw) if params.round_value else raw


def resolve_partial_nodata_value(
    params: RasterGridLoaderParams,
    *,
    valid_value_sum: float,
    record_ref: str,
    detail: str,
) -> float | None:
    """Apply ``nodata_policy`` to a cell that is short of valid raster data but *does*
    lie (partly) inside the analysis region.

    ``valid_value_sum`` is what the cell's **valid** pixels already contributed.

    Under ``"zero"`` the answer is ``valid_value_sum``, **not** ``0.0``. The NoData
    *portion* of the cell contributes nothing; the rest of the cell is untouched. This
    is the whole point, and getting it wrong is not a subtle error: returning zero for
    a cell that is 90 % populated and 10 % NoData would *delete* real population, which
    is a worse failure than the boundary rule this change replaced — that one
    mis-apportioned people at the edge, this one would erase them outright.

    ``"missing"`` yields ``None`` (the caller writes a null observation): the cell's
    population is *unknown*, because nobody can say how many people the un-modelled
    part holds. ``"error"`` never returns.

    Only ever called for cells with positive analysis-region overlap — a cell out in
    the buffer contributes nothing analytically, so its missing data is not an error.
    The scalar reference passes ``valid_value_sum=0.0``: there, the cell *is* the pixel,
    so a NoData pixel has no valid data at all.
    """
    if params.nodata_policy == "zero":
        return valid_value_sum
    if params.nodata_policy == "missing":
        return None
    raise ValueError(
        f"RasterGridLoader: grid cell {record_ref!r} lies inside the analysis region "
        f"but {detail}. Under nodata_policy='error' (the default) that is a data "
        "provisioning failure, not a zero: summing it as zero would understate the "
        "regional population silently. Either supply a raster that covers the analysis "
        "region, or declare what this product's NoData means — nodata_policy='zero' if "
        "its documentation says NoData is unpopulated area (ocean, outside the modelled "
        "extent), or nodata_policy='missing' to record the cell as unknown and make the "
        "regional aggregate refuse to compute."
    )


def pixel_box(
    r: int,
    c: int,
    *,
    origin_x: float,
    origin_y: float,
    px_size_x: float,
    px_size_y: float,
) -> Any:
    """The pixel polygon for raster cell ``(r, c)`` given the window's pixel size
    and origin (north-up: y decreases with row). Shared by all three
    strategies."""
    minx = origin_x + c * px_size_x
    maxx = minx + px_size_x
    maxy = origin_y - r * px_size_y
    miny = maxy - px_size_y
    return shapely.geometry.box(minx, miny, maxx, maxy)


def representative_cells(
    candidate_cells: Sequence[tuple[int, int, Any]],
) -> list[Any]:
    """Return cells at a lattice's extrema and middle for curvature calibration.

    Projection curvature varies with position, so calibrating densification from the
    first candidate does not bound the rest of the grid. Sparse, non-rectangular
    lattices may not contain every bounding-box corner; at least one candidate is
    always returned.
    """
    if not candidate_cells:
        return []
    first_indices = [first for first, _second, _geom in candidate_cells]
    second_indices = [second for _first, second, _geom in candidate_cells]
    min_first, max_first = min(first_indices), max(first_indices)
    min_second, max_second = min(second_indices), max(second_indices)
    middle = ((min_first + max_first) // 2, (min_second + max_second) // 2)
    wanted = {
        (min_first, min_second),
        (min_first, max_second),
        (max_first, min_second),
        (max_first, max_second),
        middle,
    }
    by_index = {(first, second): geom for first, second, geom in candidate_cells}
    sampled = [by_index[key] for key in wanted if key in by_index]
    return sampled or [candidate_cells[0][2]]


def emit_cell(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    *,
    feature_type_id: FeatureTypeId,
    analysis_region_id: FeatureId,
    record_ref: str,
    cell_geom_4326: Any,
    value: float | None,
    row: int,
    col: int,
    acquisition_region_overlap_fraction: float,
    analysis_region_overlap_fraction: float,
    extra_attrs: dict[str, Any],
    lineage_extra: dict[str, Any],
    precomputed_area_km2: float | None = None,
    stamp_value_attr: bool = True,
) -> tuple[FeatureWrite, ObservationWrite, RelationshipWrite | None]:
    """Build the per-cell ``FeatureWrite`` + ``ObservationWrite`` +
    ``spatial_containment`` ``RelationshipWrite`` triple shared by both
    ``grid_method`` modes.

    The feature id is the deterministic UUID5 of ``record_ref``. Raster-native
    references use global pixel indices; allocated-grid references include the
    normalized grid digest plus lattice indices.

    Two overlap fractions, and they are not interchangeable:

    - ``acquisition_region_overlap_fraction`` — planar, in the mode's working CRS,
      against the *buffered acquisition* polygon. A diagnostic: it says how much of the
      pixel the vectoriser had to reach for. In production, with a buffer, it is ~1.0
      for essentially every cell and carries no boundary information.
    - ``analysis_region_overlap_fraction`` — the share of the cell's population inside
      the *unbuffered ``project_region``*. **The** analytical quantity: population is
      extensive, so a boundary cell contributes its people in proportion to this.
      Regional population, regional density and every population-weighted rollup are
      resolved from it. Here a cell is one source pixel, so the share is its geodesic
      area fraction (``analysis_region_area_fraction``, stamped alongside).

    ``value`` is ``None`` only under ``nodata_policy="missing"``, where the cell is
    real but its population is unknown: the observation is then written with
    ``quality_flag="null"`` rather than a fabricated zero.

    ``area_km2`` is the geodesic area of the *stored* footprint, so
    ``geodesic_area_km2(stored_geometry)`` and the stamped area always agree.

    ``stamp_value_attr`` controls whether the cell's value is copied into
    ``attributes_json`` alongside the observation. It must stay ``True`` for the
    raster-native modes: the Filter phase reads the stamped value
    (``filters.ThresholdFilter``), and byte parity depends on it. Canonical cells set
    it ``False`` — their feature content is required to be dataset-, vintage- and
    band-independent (ADR 0002 attribute contract), so a population value in the
    feature would re-key the cell on every new vintage. Canonical mode rejects an
    enabled ingestion threshold rather than letting it silently degrade.
    """
    cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
    # ``precomputed_area_km2`` lets the vectorised path reuse the geodesic area
    # ``AnalysisRegionOverlap.evaluate`` already computed (the fraction denominator),
    # instead of paying a second per-cell ``Geod`` call here. For a valid single-polygon
    # cell — every cell the pixel path builds — it equals ``geodesic_area_km2`` exactly.
    area_km2 = (
        geodesic_area_km2(cell_geom_4326)
        if precomputed_area_km2 is None
        else precomputed_area_km2
    )
    feature = FeatureWrite(
        id=cell_id,
        feature_type_id=feature_type_id,
        type_slug="grid_cell",
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        geometry_wkb_hex=wkb_hex(cell_geom_4326),
        source_record_ref=record_ref,
        attributes_json={
            "row": row,
            "col": col,
            "acquisition_region_overlap_fraction": acquisition_region_overlap_fraction,
            "analysis_region_overlap_fraction": analysis_region_overlap_fraction,
            "analysis_region_area_fraction": analysis_region_overlap_fraction,
            # Cells are pixels of the raster read: the area fraction is the share.
            # A resampled run is restamped in ``derive_columnar``.
            "population_share_basis": "area",
            "area_km2": area_km2,
            # Stamp the cell value so the Filter phase can threshold on it
            # without re-reading the observation (e.g. population_total).
            **({params.attribute_key: value} if stamp_value_attr else {}),
            **extra_attrs,
        },
        valid_from=ctx.started_at,
    )
    observation = ObservationWrite(
        feature_id=cell_id,
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        attribute_key=params.attribute_key,
        value_type="numeric",
        value_numeric=value,
        # A missing value is flagged, never defaulted. Downstream, a participating
        # cell with a null population makes the regional aggregate refuse rather than
        # quietly drop the cell (which would understate the total).
        quality_flag="ok" if value is not None else "null",
        unit=params.unit,
        valid_from=ctx.started_at,
        lineage_json={
            "band": params.band,
            "nodata_policy": params.nodata_policy,
            **lineage_extra,
        },
    )
    relationship = (
        RelationshipWrite(
            parent_feature_id=analysis_region_id,
            child_feature_id=cell_id,
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ctx.ingestion_run_id,
            valid_from=ctx.started_at,
        )
        if analysis_region_overlap_fraction > 0.0
        else None
    )
    return feature, observation, relationship


def _iterate_pixels_scalar_reference(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Test oracle for ``iterate_pixels_vectorized``; never called by the loader.

    The deliberately simple single-read loop
    Reproject the acquisition region into the raster CRS once, walk the raster's
    window, emit the pixels it covers. Each pixel becomes one ``grid_cell``; cells
    inherit the raster's native tessellation and carry the raster's exact value.

    Cells here *are* pixels, so they are always inside the raster by construction —
    the only way to be short of data is a nodata pixel, which ``nodata_policy``
    settles.
    """
    import pyproj
    import rasterio
    import shapely.ops as sops

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    with rasterio.open(params.source_path) as src:
        raster_crs = src.crs
        band_data, window, window_transform, region_in_raster = open_region_window(
            src, params, region_polygon_4326
        )
        to_raster = pyproj.Transformer.from_crs(
            "EPSG:4326", raster_crs, always_xy=True
        ).transform
        # A cheap raster-CRS gate for nodata pixels. Most of a coastal city's buffered
        # window is ocean, i.e. nodata; a nodata pixel out there is not an error and
        # not a cell, but proving that needs the analysis region, and reprojecting
        # every ocean pixel to 4326 just to discard it is wasted work. Prepared
        # `intersects` in the raster's own CRS answers it without any transform.
        analysis_in_raster = shapely.prepared.prep(
            sops.transform(to_raster, analysis_polygon)
        )

        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        origin_x = window_transform.c
        origin_y = window_transform.f
        # row/col offsets so we can convert window-local indices back to
        # raster-global coordinates. Required for stable deterministic feature
        # IDs across runs with different region windows over the same raster —
        # without this, the same physical pixel gets a new UUID5 every time the
        # region polygon shifts. Codex M10.6.4 finding #3.
        row_off = int(window.row_off)
        col_off = int(window.col_off)

        # A pixel is a rectangle in the *raster's* CRS; in EPSG:4326 its edges curve.
        # Decide the subdivision once for the whole window, but sample it at several
        # positions: inverse-projection curvature varies across the raster, so the
        # centre pixel and a corner pixel need not agree, and one sample would not
        # establish what the rest of the grid requires. The strictest answer wins. For a
        # 100 m pixel under any sane projection every sample comes back `None` (the
        # corners already converge), so the per-pixel path pays nothing.
        rows_n, cols_n = band_data.shape[0], band_data.shape[1]
        densify_m = densify_segment_length_m(
            (
                pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                for r, c in {
                    (0, 0),
                    (0, cols_n - 1),
                    (rows_n - 1, 0),
                    (rows_n - 1, cols_n - 1),
                    (rows_n // 2, cols_n // 2),
                }
            ),
            source_crs=str(raster_crs),
        )

        for r in range(band_data.shape[0]):
            for c in range(band_data.shape[1]):
                # ``open_region_window`` already decoded mask/NoData/scale/offset and
                # normalised invalid samples to NaN. Comparing the decoded value with
                # the raw NoData sentinel again could discard a legitimate scaled value.
                value = accept_value(float(band_data[r, c]), params)
                pixel_raster = pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                if value is None and not analysis_in_raster.intersects(pixel_raster):
                    # Nodata out in the buffer: contributes nothing analytically, so
                    # it is neither an error nor worth storing.
                    continue

                # Acquisition-side boundary policy: which pixels are worth
                # vectorising at all. Not a boundary *weighting* rule — that is
                # fractional, and lives in analysis_overlap below.
                if params.pixel_inclusion == "centroid":
                    if not region_in_raster.contains(pixel_raster.centroid):
                        continue
                    acquisition_overlap = 1.0
                else:
                    inter = pixel_raster.intersection(region_in_raster)
                    if inter.is_empty or inter.area <= 0.0:
                        continue
                    if pixel_raster.area > 0:
                        acquisition_overlap = inter.area / pixel_raster.area
                    else:
                        acquisition_overlap = 0.0
                    if (
                        params.min_intersection_pct is not None
                        and acquisition_overlap < params.min_intersection_pct
                    ):
                        continue

                pixel_4326 = to_4326_densified(
                    pixel_raster, source_crs=str(raster_crs), max_segment_m=densify_m
                )
                analysis_overlap = overlap.fraction(pixel_4326)

                if value is None:
                    if analysis_overlap <= 0.0:
                        continue
                    value = resolve_partial_nodata_value(
                        params,
                        # The cell IS the pixel here, so a NoData pixel has no valid
                        # data at all — there is nothing for "zero" to preserve.
                        valid_value_sum=0.0,
                        record_ref=f"px_{row_off + r}_{col_off + c}",
                        detail=(
                            "the source raster has no data there (the pixel is NaN or "
                            "at the NoData value)"
                        ),
                    )

                # Raster-global pixel coordinates (NOT window-local). Stable
                # across runs irrespective of which sub-window the loader chose
                # to read.
                row_global = row_off + r
                col_global = col_off + c
                feature, observation, relationship = emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    analysis_region_id=analysis_id,
                    record_ref=f"px_{row_global}_{col_global}",
                    cell_geom_4326=pixel_4326,
                    value=value,
                    row=row_global,
                    col=col_global,
                    acquisition_region_overlap_fraction=acquisition_overlap,
                    analysis_region_overlap_fraction=analysis_overlap,
                    extra_attrs={},
                    lineage_extra={
                        "row": row_global,
                        "col": col_global,
                        "raster_crs": str(raster_crs),
                    },
                )
                cells.append(feature)
                observations.append(observation)
                # Analytical containment: every cell with *any* overlap is in the
                # region, weighted by how much. The old >= 0.1 membership test is
                # gone — it made a 9.9% cell contribute nothing and a 10.1% cell
                # contribute everything.
                if relationship is not None:
                    relationships.append(relationship)

    return cells, observations, relationships


def _iterate_pixels_stripewise_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> ColumnarCuratedBatch:
    """Byte-identical, faster ``raster_pixels`` path (Track A).

    Produces a columnar batch that materializes to the exact same
    ``(cells, observations, relationships)`` triple as the scalar reference —
    same row-major order, values, WKB, and ids — by
    replacing the per-pixel Python loop with Shapely-2 array operations for the bulk
    work (value gate, pixel-box construction, the nodata pre-gate, and the
    acquisition-region intersection) and a single batched geodesic pass
    (``AnalysisRegionOverlap.evaluate``). Only the pixels that survive the gates are
    reprojected and emitted, in row-major order, so ``nodata_policy="error"`` still
    raises on the first qualifying pixel.

    The reprojection stays per-cell (``to_4326_densified``) so the stored geometry is
    bit-for-bit what the scalar path produced; it is not the hot path.

    Memory is bounded to one **stripe** of the raster (``iter_region_stripes``), not the
    whole window. Stripes are full-AOI-width and walked top-to-bottom, so emission stays
    globally row-major and ``nodata_policy="error"`` still raises on the first offending
    pixel in row-major order.
    """
    import numpy as np
    import pyproj
    import rasterio
    import shapely
    import shapely.ops as sops

    geometries: list[Any] = []
    record_refs: list[str] = []
    values: list[float | None] = []
    rows: list[int] = []
    cols: list[int] = []
    acquisition_fractions: list[float] = []
    analysis_fractions: list[float] = []
    areas_km2: list[float] = []
    lineage_extras: list[dict[str, Any]] = []
    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    with rasterio.open(params.source_path) as src:
        raster_crs = src.crs
        raster_crs_str = str(raster_crs)
        source_profile = validate_raster_source(
            src,
            band=params.band,
            source_path=str(params.source_path),
        )
        window, region_in_raster = resolve_region_window(
            src,
            params,
            region_polygon_4326,
            source_profile=source_profile,
        )
        require_raster_covers_region(src, analysis_polygon, params)
        window_transform = src.window_transform(window)
        to_raster = pyproj.Transformer.from_crs(
            "EPSG:4326", raster_crs, always_xy=True
        ).transform
        analysis_in_raster = sops.transform(to_raster, analysis_polygon)
        shapely.prepare(analysis_in_raster)

        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        col_off = int(window.col_off)
        rows_n, cols_n = int(window.height), int(window.width)

        # Densification is calibrated once over the WHOLE window (its corners + centre),
        # exactly as the scalar path does — never per stripe, which would sample
        # different geometry and could pick a different subdivision.
        densify_m = densify_segment_length_m(
            (
                pixel_box(
                    r,
                    c,
                    origin_x=window_transform.c,
                    origin_y=window_transform.f,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                for r, c in {
                    (0, 0),
                    (0, cols_n - 1),
                    (rows_n - 1, 0),
                    (rows_n - 1, cols_n - 1),
                    (rows_n // 2, cols_n // 2),
                }
            ),
            source_crs=raster_crs_str,
        )

        for band_data, stripe, stripe_transform in iter_region_stripes(
            src,
            params,
            window,
            max_stripe_pixels=_MAX_STRIPE_PIXELS,
            source_profile=source_profile,
        ):
            origin_x = stripe_transform.c
            origin_y = stripe_transform.f
            stripe_row_off = int(stripe.row_off)
            s_rows, s_cols = band_data.shape[0], band_data.shape[1]

            # ``read_decoded_band`` has already normalized invalid pixels to NaN.
            raw = band_data.astype("float64", copy=False)
            is_none_flat = (~np.isfinite(raw)).ravel()

            # --- bulk pixel boxes in row-major order (identical to pixel_box) ---
            rr = np.repeat(np.arange(s_rows), s_cols)
            cc = np.tile(np.arange(s_cols), s_rows)
            minx = origin_x + cc * px_size_x
            maxx = minx + px_size_x
            maxy = origin_y - rr * px_size_y
            miny = maxy - px_size_y
            boxes = shapely.box(minx, miny, maxx, maxy)

            # --- pre-gate: a NoData pixel outside the analysis region is discarded ---
            keep = (~is_none_flat) | shapely.intersects(analysis_in_raster, boxes)
            pre_kept_idx = np.flatnonzero(keep)
            if pre_kept_idx.size == 0:
                continue

            # Acquisition geometry is often much larger than the analysis polygon
            # (buffered coastal projects are the common case). Do not intersect the
            # acquisition polygon with NoData ocean pixels the pre-gate has already
            # rejected. Full-stripe arrays preserve stable row-major indexing.
            acquisition = np.zeros(boxes.shape, dtype="float64")
            gated_boxes = boxes[pre_kept_idx]

            # --- acquisition-region gate + planar overlap fraction ---
            if params.pixel_inclusion == "centroid":
                contains = shapely.contains(
                    region_in_raster, shapely.centroid(gated_boxes)
                )
                acquisition[pre_kept_idx] = np.where(contains, 1.0, 0.0)
                keep[pre_kept_idx] = contains
            else:
                inter = shapely.intersection(gated_boxes, region_in_raster)
                box_area = shapely.area(gated_boxes)
                inter_area = shapely.area(inter)
                with np.errstate(invalid="ignore", divide="ignore"):
                    gated_acquisition = np.where(
                        box_area > 0.0, inter_area / box_area, 0.0
                    )
                acquisition[pre_kept_idx] = gated_acquisition
                gated_keep = inter_area > 0.0
                if params.min_intersection_pct is not None:
                    gated_keep &= gated_acquisition >= params.min_intersection_pct
                keep[pre_kept_idx] = gated_keep

            kept_idx = np.nonzero(keep)[0]
            if kept_idx.size == 0:
                continue

            # Reproject only the survivors, batched — same arithmetic on the same
            # vertices as the scalar helper, so the stored footprint is byte-identical.
            # evaluate() then returns the overlap fraction AND the geodesic area in
            # one pass.
            pixel_4326 = to_4326_densified_many(
                [boxes[k] for k in kept_idx],
                source_crs=raster_crs_str,
                max_segment_m=densify_m,
            )
            fractions, areas = overlap.evaluate(pixel_4326)

            for i, k in enumerate(kept_idx):
                r = int(rr[k])
                c = int(cc[k])
                # Exact scalar value (Python round → int under round_value), never a
                # vectorised approximation.
                value = accept_value(float(band_data[r, c]), params)
                analysis_overlap = fractions[i]
                row_global = stripe_row_off + r
                col_global = col_off + c

                if value is None:
                    if analysis_overlap <= 0.0:
                        continue
                    value = resolve_partial_nodata_value(
                        params,
                        valid_value_sum=0.0,
                        record_ref=f"px_{row_global}_{col_global}",
                        detail=(
                            "the source raster has no data there (the pixel is NaN or "
                            "at the NoData value)"
                        ),
                    )

                geometries.append(pixel_4326[i])
                record_refs.append(f"px_{row_global}_{col_global}")
                values.append(value)
                rows.append(row_global)
                cols.append(col_global)
                acquisition_fractions.append(float(acquisition[k]))
                analysis_fractions.append(analysis_overlap)
                areas_km2.append(areas[i])
                lineage_extras.append(
                    {
                        "row": row_global,
                        "col": col_global,
                        "raster_crs": raster_crs_str,
                    }
                )

    return emit_grid_cells_columnar(
        ctx,
        params,
        feature_type_id=feature_type_id,
        analysis_region_id=analysis_id,
        record_refs=record_refs,
        geometries_4326=geometries,
        values=values,
        rows=rows,
        cols=cols,
        acquisition_overlap_fractions=acquisition_fractions,
        analysis_overlap_fractions=analysis_fractions,
        areas_km2=areas_km2,
        extra_attributes=None,
        lineage_extras=lineage_extras,
    )


def _as_rows(
    batch: ColumnarCuratedBatch,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """The pydantic row triple of a columnar batch — the row views' contract."""
    rows = batch.materialize()
    return list(rows.features), list(rows.observations), list(rows.relationships)


def _iterate_pixels_stripewise(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Compatibility row view over the projected-raster columnar path."""
    batch = _iterate_pixels_stripewise_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
    )
    return _as_rows(batch)


def iterate_pixels_vectorized(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """``raster_pixels`` entry point: array-ops fast path for north-up
    EPSG:4326 rasters (every shipped population preset), the stripewise
    per-cell path for everything else.

    The dispatch is a correctness guard, not just a perf split: the fast
    path's row-cached geodesic area is exact only on a geographic north-up
    lattice (cell shape is longitude-translation invariant along a row). So
    the stripewise route is NOT legacy — it is the required path for any
    raster that is not north-up 4326, and it stays. The choice is logged
    either way so task telemetry can attribute a regression to the path that
    actually ran.

    Thin row view over ``iterate_pixels_vectorized_columnar`` (one dispatch,
    one emit source — plan P5, decision D3): the stripewise fallback already
    yields rows; the array-ops path materializes its columns.
    """
    batch = iterate_pixels_vectorized_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
    )
    return _as_rows(batch)


def iterate_pixels_vectorized_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> ColumnarCuratedBatch:
    """Columnar twin of ``iterate_pixels_vectorized`` for every source CRS.

    North-up EPSG:4326 uses the row-area-cached array path; projected sources
    use the correctness-required stripewise geometry path. Both emit the same
    grid-neutral ``ColumnarCuratedBatch`` contract.
    """
    import rasterio

    with rasterio.open(params.source_path) as probe:
        epsg = probe.crs.to_epsg() if probe.crs is not None else None
    if epsg != 4326:
        _CORE_LOG.info(
            "raster_pixels: source CRS EPSG:%s is not 4326 -> stripewise path",
            epsg,
        )
        return _iterate_pixels_stripewise_columnar(
            ctx,
            params,
            region_polygon_4326,
            feature_type_id,
            region_id,
            analysis_region_polygon_4326=analysis_region_polygon_4326,
            analysis_region_id=analysis_region_id,
        )
    return _iterate_pixels_arrayops_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
    )


def _iterate_pixels_arrayops(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Row-materialized view of the array-ops path (test/oracle surface and
    the ``iterate_pixels_vectorized`` row contract). The single emit source is
    ``_iterate_pixels_arrayops_columnar``; this wrapper materializes its
    columns into the exact pydantic triple stage-1 produced — parity between
    the two forms is by construction (plan P5, decision D3)."""
    batch = _iterate_pixels_arrayops_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
    )
    return _as_rows(batch)


def _iterate_pixels_arrayops_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> ColumnarCuratedBatch:
    """Array-ops ``raster_pixels`` path for north-up EPSG:4326 rasters.

    Same outputs as ``_iterate_pixels_stripewise`` — same row-major order,
    values, WKB, fractions, areas, ids — with the per-cell Python replaced by
    Shapely-2/numpy array operations:

    - pixel boxes, value gates and the NoData pre-gate as whole-stripe arrays;
    - acquisition + analysis overlap resolved by bulk prepared ``covers`` /
      ``intersects``; only true boundary cells pay a geodesic intersection;
    - the geodesic cell area computed ONCE PER RASTER ROW (exact on this
      lattice — longitude-translation invariance; measured delta 0.0 against
      the per-cell computation on the GHS-POP tile) and reused as both the
      fraction denominator and the ``area_km2`` stamp;
    - EPSG:4326 source means the stored footprint IS the pixel box — no
      densify/reproject step exists on this lattice (``to_4326_densified``
      short-circuits identically in the stripewise path).

    ``nodata_policy`` semantics are preserved exactly, including the
    row-major "first offending pixel" determinism of ``"error"`` (stripes are
    walked top-to-bottom; within a stripe the offending mask is scanned in
    flat row-major order).
    """
    import numpy as np
    import rasterio
    import shapely as _sh

    col_wkb: list[bytes] = []
    col_ref: list[str] = []
    col_value: list[float | None] = []
    col_rows: list[int] = []
    col_cols: list[int] = []
    col_acquisition_overlap: list[float] = []
    col_analysis_overlap: list[float] = []
    col_area_km2: list[float] = []
    col_lineage_extra: list[dict[str, Any]] = []
    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    # Prepared copy for the bulk covers/intersects pre-gates. The authoritative
    # boundary fractions still come from ``overlap`` so make_valid/polygonal
    # coercion semantics stay identical to the stripewise path.
    analysis_prepared = _sh.make_valid(analysis_polygon)
    _sh.prepare(analysis_prepared)

    with rasterio.open(params.source_path) as src:
        raster_crs_str = str(src.crs)
        source_profile = validate_raster_source(
            src,
            band=params.band,
            source_path=str(params.source_path),
        )
        window, region_in_raster = resolve_region_window(
            src,
            params,
            region_polygon_4326,
            source_profile=source_profile,
        )
        require_raster_covers_region(src, analysis_polygon, params)
        _sh.prepare(region_in_raster)
        window_transform = src.window_transform(window)
        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        col_off = int(window.col_off)

        # Geodesic area per GLOBAL raster row, filled lazily per stripe.
        row_area_km2: dict[int, float] = {}

        for band_data, stripe, stripe_transform in iter_region_stripes(
            src,
            params,
            window,
            max_stripe_pixels=_MAX_STRIPE_PIXELS,
            source_profile=source_profile,
        ):
            origin_x = stripe_transform.c
            origin_y = stripe_transform.f
            stripe_row_off = int(stripe.row_off)
            s_rows, s_cols = band_data.shape[0], band_data.shape[1]

            flat = band_data.astype("float64", copy=False).ravel()
            finite = np.isfinite(flat)

            rr = np.repeat(np.arange(s_rows), s_cols)
            cc = np.tile(np.arange(s_cols), s_rows)
            minx = origin_x + cc * px_size_x
            maxx = minx + px_size_x
            maxy = origin_y - rr * px_size_y
            miny = maxy - px_size_y
            boxes = _sh.box(minx, miny, maxx, maxy)

            # Pre-gate: NoData pixels survive only when they intersect the
            # analysis region (source CRS == 4326 == analysis CRS here).
            keep = finite | _sh.intersects(analysis_prepared, boxes)
            keep_idx = np.flatnonzero(keep)
            if keep_idx.size == 0:
                continue

            kept_boxes = boxes[keep_idx]

            # Acquisition gate + planar overlap fraction (stripewise semantics).
            if params.pixel_inclusion == "centroid":
                inside = _sh.contains(region_in_raster, _sh.centroid(kept_boxes))
                acq = inside.astype("float64")
                sub = inside
            else:
                covered = _sh.covers(region_in_raster, kept_boxes)
                touching = ~covered & _sh.intersects(region_in_raster, kept_boxes)
                acq = covered.astype("float64")
                if touching.any():
                    t_idx = np.flatnonzero(touching)
                    inter = _sh.intersection(kept_boxes[t_idx], region_in_raster)
                    box_area = _sh.area(kept_boxes[t_idx])
                    inter_area = _sh.area(inter)
                    with np.errstate(invalid="ignore", divide="ignore"):
                        acq[t_idx] = np.where(
                            box_area > 0.0, inter_area / box_area, 0.0
                        )
                sub = acq > 0.0
                if params.min_intersection_pct is not None:
                    sub &= acq >= params.min_intersection_pct
            keep_idx = keep_idx[sub]
            if keep_idx.size == 0:
                continue
            acq = acq[sub]
            kept_boxes = kept_boxes[sub]

            # Analysis fraction: bulk short-circuit for covered/disjoint, the
            # authoritative geodesic ratio (via ``overlap``) only for true
            # boundary cells, with the denominator row-cached.
            covered_a = _sh.covers(analysis_prepared, kept_boxes)
            intersects_a = _sh.intersects(analysis_prepared, kept_boxes)
            ana = covered_a.astype("float64")
            boundary = ~covered_a & intersects_a

            rows_glob = stripe_row_off + rr[keep_idx]
            cols_glob = col_off + cc[keep_idx]

            areas = np.empty(keep_idx.size, dtype="float64")
            for rg in np.unique(rows_glob):
                mask = rows_glob == rg
                key = int(rg)
                if key not in row_area_km2:
                    first = int(np.flatnonzero(mask)[0])
                    row_area_km2[key] = geodesic_area_km2(kept_boxes[first])
                areas[mask] = row_area_km2[key]

            for b in np.flatnonzero(boundary):
                ana[b] = overlap.fraction_given_area(kept_boxes[b], areas[b])

            values = flat[keep_idx]

            # Pre-emit threshold (plan D4): when the ingest threshold is
            # enabled, drop sub-threshold cells BEFORE the per-cell emit loop
            # — the exact numpy mirror of ``ThresholdFilter.keep`` over the
            # value that WOULD be stamped, so
            # ``emit(mask(pixels)) == filter(emit(pixels))`` (property-tested).
            # The Filter phase still runs afterwards as an idempotent second
            # pass. NoData pixels resolve exactly as the loop would:
            # ``"zero"`` inside the analysis region compares 0.0 numerically;
            # ``"missing"`` inside the region follows ``on_missing``;
            # ``"error"`` keeps the offending pixel so the loop still raises
            # on the first one in row-major order. NaN outside the analysis
            # region is dropped by the loop either way.
            t = params.threshold
            if t.enabled and t.value is not None:
                finite_v = np.isfinite(values)
                cmp = np.round(values) if params.round_value else values
                keep_thr = np.zeros(keep_idx.size, dtype=bool)
                keep_thr[finite_v] = cmp[finite_v] >= t.value
                nan_inside = ~finite_v & (ana > 0.0)
                if params.nodata_policy == "zero":
                    keep_thr[nan_inside] = 0.0 >= t.value
                elif params.nodata_policy == "missing":
                    keep_thr[nan_inside] = t.on_missing == "keep"
                else:  # "error": must reach the loop and raise
                    keep_thr[nan_inside] = True
                if not keep_thr.all():
                    keep_idx = keep_idx[keep_thr]
                    kept_boxes = kept_boxes[keep_thr]
                    acq = acq[keep_thr]
                    ana = ana[keep_thr]
                    areas = areas[keep_thr]
                    values = values[keep_thr]
                    rows_glob = rows_glob[keep_thr]
                    cols_glob = cols_glob[keep_thr]
                if keep_idx.size == 0:
                    continue

            stripe_wkb = _sh.to_wkb(kept_boxes, hex=False)
            for i in range(keep_idx.size):
                value = accept_value(float(values[i]), params)
                analysis_overlap = float(ana[i])
                row_global = int(rows_glob[i])
                col_global = int(cols_glob[i])

                if value is None:
                    if analysis_overlap <= 0.0:
                        continue
                    value = resolve_partial_nodata_value(
                        params,
                        valid_value_sum=0.0,
                        record_ref=f"px_{row_global}_{col_global}",
                        detail=(
                            "the source raster has no data there (the pixel is "
                            "NaN or at the NoData value)"
                        ),
                    )

                # Column appends — the exact fields (and attribute insertion
                # order) ``emit_cell`` stamps, minus the per-cell pydantic.
                record_ref = f"px_{row_global}_{col_global}"
                wkb = stripe_wkb[i]
                col_wkb.append(bytes(wkb))
                col_ref.append(record_ref)
                col_value.append(value)
                col_rows.append(row_global)
                col_cols.append(col_global)
                col_acquisition_overlap.append(float(acq[i]))
                col_analysis_overlap.append(analysis_overlap)
                col_area_km2.append(float(areas[i]))
                col_lineage_extra.append(
                    {
                        "row": row_global,
                        "col": col_global,
                        "raster_crs": raster_crs_str,
                    }
                )

    return emit_grid_cells_columnar(
        ctx,
        params,
        feature_type_id=feature_type_id,
        analysis_region_id=analysis_id,
        record_refs=col_ref,
        geometry_wkb=col_wkb,
        values=col_value,
        rows=col_rows,
        cols=col_cols,
        acquisition_overlap_fractions=col_acquisition_overlap,
        analysis_overlap_fractions=col_analysis_overlap,
        areas_km2=col_area_km2,
        extra_attributes=None,
        lineage_extras=col_lineage_extra,
    )


__all__ = [
    "accept_value",
    "emit_cell",
    "iter_region_stripes",
    "iterate_pixels_vectorized",
    "iterate_pixels_vectorized_columnar",
    "_iterate_pixels_stripewise",
    "open_region_window",
    "resolve_region_window",
    "stripe_height",
    "pixel_box",
    "representative_cells",
    "resolve_partial_nodata_value",
]
