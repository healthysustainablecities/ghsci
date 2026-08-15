"""``PopulationSurface`` — raster-native population reads (plan P6, decision D8).

Consumers that only need *values from* the population COG — per-origin
populations, regional totals — can read the raster directly instead of
materializing (or scanning) the vector grid. The API is deliberately tiny:

- ``values_at(points_xy_4326)`` — the population value of the pixel under
  each point, in bulk. Assignment agrees with the curated grid's STRtree
  containment for every point off a pixel edge (verified 100 % on random
  probes). ON an edge, the "shared" boundary is not one line: adjacent cells
  compute it through different float groupings, so it differs by ulps
  (gaps or overlaps ~1e-15 degrees) and which neighbour ``covers()`` the
  point is an artifact of that noise — unspecifiable and physically
  meaningless (sub-micrometre bands). The guarantee there is that the
  assigned pixel IS one of the covering cells (gate-tested on constructed
  edge/corner probes), so the stamp is always a legitimate containment
  answer.
- ``regional_total(region_4326)`` — the fraction-weighted population sum
  the vector grid would report: fully-covered pixels contribute whole
  values, boundary pixels contribute ``value x geodesic overlap fraction``
  with the SAME geodesic arithmetic the grid path uses
  (``AnalysisRegionOverlap.fraction_given_area`` + per-row cached cell
  areas), so agreement with ``sum(population_total x
  analysis_region_overlap_fraction)`` is by construction, not approximation.

Scope (guarded, not assumed): north-up EPSG:4326 rasters with identity
scale/offset — the shipped population presets (GHS-POP 3-arcsec). NoData is
treated per ``nodata_as`` (the population presets' documented meaning is
"no people here", so totals use 0.0; ``values_at`` defaults to NaN so a
caller can distinguish "no data" from "zero people").
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

#: Pixels per read block in ``regional_total`` / banded ``values_at`` reads.
#: Bounds peak raster memory (~80 MB float64 + transient shapely arrays).
_MAX_BLOCK_PIXELS = 10_000_000


class PopulationSurface:
    """Bulk reads over a certified population raster (see module docstring)."""

    def __init__(self, raster_path: str) -> None:
        import rasterio

        self._path = str(raster_path)
        with rasterio.open(self._path) as src:
            crs = src.crs
            if crs is None or crs.to_epsg() != 4326:
                raise ValueError(
                    "PopulationSurface supports north-up EPSG:4326 rasters "
                    f"(the shipped population presets); got CRS {crs}."
                )
            t = src.transform
            if t.b != 0 or t.d != 0 or t.a <= 0 or t.e >= 0:
                raise ValueError(
                    "PopulationSurface requires a north-up, unrotated raster "
                    f"transform; got {t!r}."
                )
            scales = getattr(src, "scales", (1.0,))
            offsets = getattr(src, "offsets", (0.0,))
            if scales[0] != 1.0 or offsets[0] != 0.0:
                raise ValueError(
                    "PopulationSurface reads raw band values; rasters with "
                    "scale/offset encoding are out of scope "
                    f"(scale={scales[0]}, offset={offsets[0]})."
                )
            self._nodata = src.nodata
            self._transform = t
            self._width = src.width
            self._height = src.height

    # ------------------------------------------------------------ values_at

    def values_at(
        self,
        points_xy_4326: np.ndarray,
        *,
        nodata_as: float = np.nan,
    ) -> np.ndarray:
        """Population value of the pixel under each ``(x, y)`` point.

        Points outside the raster return NaN; NoData pixels return
        ``nodata_as``. Reads are windowed to the points' bounding box and
        split into horizontal bands when that window exceeds the block
        budget, so a metro-wide origin set never materializes a continent.
        """
        import rasterio
        from rasterio.windows import Window

        pts = np.asarray(points_xy_4326, dtype="float64")
        if pts.ndim != 2 or pts.shape[1] != 2:
            raise ValueError("points_xy_4326 must be an (N, 2) array")
        n = len(pts)
        out = np.full(n, np.nan)
        if n == 0:
            return out

        rows, cols = self._point_rowcol(pts[:, 0], pts[:, 1])
        inside = (
            (rows >= 0) & (rows < self._height) & (cols >= 0) & (cols < self._width)
        )
        if not inside.any():
            return out

        r_in = rows[inside]
        c_in = cols[inside]
        vals = np.full(int(inside.sum()), np.nan)

        r_min, r_max = int(r_in.min()), int(r_in.max())
        c_min, c_max = int(c_in.min()), int(c_in.max())
        width = c_max - c_min + 1
        band_rows = max(1, _MAX_BLOCK_PIXELS // max(1, width))

        with rasterio.open(self._path) as src:
            for band_start in range(r_min, r_max + 1, band_rows):
                band_end = min(r_max + 1, band_start + band_rows)
                sel = (r_in >= band_start) & (r_in < band_end)
                if not sel.any():
                    continue
                block = src.read(
                    1,
                    window=Window(c_min, band_start, width, band_end - band_start),
                ).astype("float64")
                if self._nodata is not None:
                    block[block == self._nodata] = np.nan
                vals[sel] = block[r_in[sel] - band_start, c_in[sel] - c_min]

        if not math.isnan(nodata_as):
            vals = np.where(np.isnan(vals), nodata_as, vals)
        out[inside] = vals
        return out

    def _point_rowcol(
        self, xs: np.ndarray, ys: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Global (row, col) per point, by plain floor of the fractional index.

        Boundary consistency with the curated grid's STRtree containment is a
        property of SHARED ARITHMETIC, not a tie table: cell edges are
        ``origin + k * px`` in float64, and adjacent cells compute their
        shared edge through different groupings, so "the same" edge differs
        by ulps between neighbours (gaps or overlaps ~1e-15 degrees). A point
        constructed from cell C's own edge coordinate round-trips through
        ``(coord - origin) / px`` to land on C's side of the fractional
        integer in the gap case, and in the overlap case the containment
        oracle's lowest-index pick coincides with floor for the same
        round-trip reason — verified against the oracle on constructed
        edge/corner probes in the gate suite. Bit-exact integer fractions
        (which would tie truly) require ``px`` to divide the coordinate
        exactly — impossible for the 3-arcsecond population lattices this
        surface is scoped to.
        """
        t = self._transform
        fx = (xs - t.c) / t.a
        fy = (ys - t.f) / t.e  # e < 0: rows grow downward
        return (
            np.floor(fy).astype(np.int64),
            np.floor(fx).astype(np.int64),
        )

    # -------------------------------------------------------- regional_total

    def regional_total(
        self,
        region_4326: Any,
        *,
        nodata_as: float = 0.0,
    ) -> float:
        """Fraction-weighted population inside ``region_4326`` — the exact sum
        the curated grid reports (``population_total x
        analysis_region_overlap_fraction`` over its cells), computed from the
        raster in bounded row blocks without materializing cells.

        ``nodata_as`` follows the population presets' certified NoData
        meaning (zero people). Pass ``float('nan')`` to make any NoData
        pixel inside the region poison the total instead (the caller's
        "refuse to compute" policy).
        """
        import rasterio
        import shapely
        from rasterio.windows import Window, from_bounds

        from ghsci.roi._geometry import AnalysisRegionOverlap, geodesic_area_km2

        overlap = AnalysisRegionOverlap(region_4326)
        region = shapely.make_valid(region_4326)
        shapely.prepare(region)

        t = self._transform
        px_x, px_y = t.a, -t.e

        with rasterio.open(self._path) as src:
            requested = from_bounds(*region.bounds, transform=t)
            col_off = max(0, math.floor(requested.col_off))
            row_off = max(0, math.floor(requested.row_off))
            col_end = min(self._width, math.ceil(requested.col_off + requested.width))
            row_end = min(self._height, math.ceil(requested.row_off + requested.height))
            if col_end <= col_off or row_end <= row_off:
                return 0.0
            width = col_end - col_off
            band_rows = max(1, _MAX_BLOCK_PIXELS // width)

            total = 0.0
            row_area_km2: dict[int, float] = {}
            for band_start in range(row_off, row_end, band_rows):
                band_end = min(row_end, band_start + band_rows)
                block = src.read(
                    1,
                    window=Window(col_off, band_start, width, band_end - band_start),
                ).astype("float64")
                if self._nodata is not None:
                    block[block == self._nodata] = np.nan
                flat = block.ravel()
                s_rows = band_end - band_start

                rr = np.repeat(np.arange(s_rows), width)
                cc = np.tile(np.arange(width), s_rows)
                minx = t.c + (col_off + cc) * px_x
                maxy = t.f - (band_start + rr) * px_y
                boxes = shapely.box(minx, maxy - px_y, minx + px_x, maxy)

                covered = shapely.covers(region, boxes)
                boundary = ~covered & shapely.intersects(region, boxes)
                vals = np.where(np.isnan(flat), nodata_as, flat)

                total += float(vals[covered].sum())
                for b in np.flatnonzero(boundary):
                    rg = int(band_start + rr[b])
                    if rg not in row_area_km2:
                        row_area_km2[rg] = geodesic_area_km2(boxes[b])
                    frac = overlap.fraction_given_area(boxes[b], row_area_km2[rg])
                    total += float(vals[b]) * frac
            return total


__all__ = ["PopulationSurface"]
