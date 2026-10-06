"""Raster decoding, fail-fast metadata checks, and canonical provenance."""

from __future__ import annotations

import hashlib
import math
import platform
import struct
from collections import OrderedDict
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

import numpy as np

_DECODED_FINGERPRINT_CACHE: OrderedDict[tuple[str, int], str] = OrderedDict()
_DECODED_FINGERPRINT_CACHE_SIZE = 32
_FINGERPRINT_STRIPE_PIXELS = 1_000_000


@dataclass(frozen=True)
class RasterSourceProfile:
    crs: str
    width: int
    height: int
    band: int
    dtype: str
    transform: tuple[float, ...]
    nodata: float | None
    mask_flags: tuple[str, ...]
    scale: float
    offset: float
    block_shape: tuple[int, int]

    def manifest(self) -> dict[str, Any]:
        return {
            "crs": self.crs,
            "shape": [self.height, self.width],
            "band": self.band,
            "dtype": self.dtype,
            "transform": list(self.transform),
            "nodata": self.nodata,
            "mask_flags": list(self.mask_flags),
            "scale": self.scale,
            "offset": self.offset,
            "block_shape": list(self.block_shape),
        }


def validate_raster_source(
    src: Any, *, band: int, source_path: str
) -> RasterSourceProfile:
    """Validate source metadata before any band-indexed access or geometry work."""
    if not 1 <= band <= int(src.count):
        raise ValueError(
            f"RasterGridLoader: band={band} is out of range for {source_path!r} "
            f"(band_count={src.count})."
        )
    if src.crs is None:
        raise ValueError(f"RasterGridLoader: source {source_path!r} has no CRS.")
    if int(src.width) <= 0 or int(src.height) <= 0:
        raise ValueError(
            f"RasterGridLoader: source {source_path!r} has invalid shape "
            f"{src.height}×{src.width}."
        )
    coeffs = tuple(float(v) for v in src.transform[:6])
    if not all(math.isfinite(v) for v in coeffs):
        raise ValueError(
            f"RasterGridLoader: source {source_path!r} has a non-finite "
            f"affine transform {coeffs!r}."
        )
    a, b, c, d, e, f = coeffs
    determinant = a * e - b * d
    if determinant == 0.0:
        raise ValueError(
            f"RasterGridLoader: source {source_path!r} has a degenerate "
            f"affine transform {coeffs!r}."
        )
    if b != 0.0 or d != 0.0:
        raise ValueError(
            f"RasterGridLoader: source {source_path!r} is rotated/sheared "
            f"(b={b}, d={d}). Reproject to a north-up grid first."
        )
    if a <= 0.0 or e >= 0.0:
        raise ValueError(
            f"RasterGridLoader: source {source_path!r} must use an east-positive, "
            "north-up "
            f"raster transform; got a={a}, e={e}."
        )

    flags = tuple(flag.name for flag in src.mask_flag_enums[band - 1])
    scale = float(src.scales[band - 1])
    offset = float(src.offsets[band - 1])
    if not math.isfinite(scale) or not math.isfinite(offset):
        raise ValueError(
            f"RasterGridLoader: band {band} of {source_path!r} has non-finite "
            f"scale/offset metadata ({scale!r}, {offset!r})."
        )
    raw_block_shape = src.block_shapes[band - 1]
    block_shape = (int(raw_block_shape[0]), int(raw_block_shape[1]))
    if block_shape[0] <= 0 or block_shape[1] <= 0:
        raise ValueError(
            f"RasterGridLoader: band {band} of {source_path!r} has invalid block "
            f"shape {block_shape!r}."
        )
    nodatavals = getattr(src, "nodatavals", None)
    band_nodata = nodatavals[band - 1] if nodatavals is not None else src.nodata
    return RasterSourceProfile(
        crs=str(src.crs),
        width=int(src.width),
        height=int(src.height),
        band=band,
        dtype=str(src.dtypes[band - 1]),
        transform=coeffs,
        nodata=None if band_nodata is None else float(band_nodata),
        mask_flags=flags,
        scale=scale,
        offset=offset,
        block_shape=block_shape,
    )


# Counts of people cannot be negative. A value below this is not rounding noise: it is a
# NoData sentinel (-1, -999, -9999, -3.4e38) whose tag was lost, and summing it would
# silently subtract people from every cell it lands in.
_NEGATIVE_COUNT_FLOOR = -0.5


def read_decoded_band(
    src: Any,
    *,
    profile: RasterSourceProfile,
    window: Any,
    nodata_override: float | None = None,
    counts: bool = False,
) -> np.ndarray:
    """Read one window with mask, scale, offset, and finite-value rules unified.

    Invalid samples are represented as ``NaN``. Every raster strategy consumes
    this function, so source alignment cannot change which pixels are valid or
    whether scale/offset metadata is applied.

    ``counts`` says the band holds counts of things (population): a negative value
    then raises instead of being summed.
    """
    raw = np.asarray(src.read(profile.band, window=window, masked=False))
    valid = np.asarray(src.read_masks(profile.band, window=window) > 0, dtype=bool)
    valid &= np.isfinite(raw)
    if nodata_override is not None:
        override = float(nodata_override)
        valid &= ~np.isnan(raw) if math.isnan(override) else raw != override
    decoded = raw.astype("float64", copy=False)
    decoded = decoded * profile.scale + profile.offset
    valid &= np.isfinite(decoded)
    decoded = np.where(valid, decoded, np.nan)
    if counts:
        negative = decoded < _NEGATIVE_COUNT_FLOOR  # NaN compares False: NoData is fine
        if negative.any():
            raise ValueError(
                f"RasterGridLoader: {int(negative.sum())} pixel(s) of band {profile.band} "
                f"hold negative values (lowest {float(np.nanmin(decoded)):g}), but a "
                "population count cannot be negative. If that is the raster's NoData "
                "value, set it in the file (gdal_edit.py -a_nodata <value>) so it is "
                "skipped instead of summed."
            )
    return decoded


def validate_canonical_aoi(geometry_4326: Any) -> None:
    """Reject invalid/unsupported AOIs before projecting them to Mollweide."""
    if geometry_4326 is None or geometry_4326.is_empty:
        raise ValueError("RasterGridLoader: canonical analysis region is empty.")
    if geometry_4326.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError(
            "RasterGridLoader: canonical analysis region must be Polygon or "
            f"MultiPolygon, got {geometry_4326.geom_type!r}."
        )
    if not geometry_4326.is_valid:
        raise ValueError(
            "RasterGridLoader: canonical analysis region is topologically invalid; "
            "repair it before allocation so candidate membership is unambiguous."
        )

    def rings(geom: Any) -> list[Any]:
        polygons = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
        return [
            ring
            for polygon in polygons
            for ring in (polygon.exterior, *polygon.interiors)
        ]

    # RFC-7946-style antimeridian geometry has consecutive longitudes separated by
    # more than 180 degrees.  Ordinary bounds cannot distinguish it from a polygon
    # intentionally spanning most of the world.
    for ring in rings(geometry_4326):
        coordinates = [(float(coord[0]), float(coord[1])) for coord in ring.coords]
        if any(
            not math.isfinite(x)
            or not math.isfinite(y)
            or not -180.0 <= x <= 180.0
            or not -90.0 <= y <= 90.0
            for x, y in coordinates
        ):
            raise ValueError(
                "RasterGridLoader: canonical analysis-region coordinates must be "
                "finite RFC 7946 longitude/latitude values within "
                "[-180, 180] × [-90, 90]."
            )
        xs = [x for x, _ in coordinates]
        if any(
            abs(right - left) > 180.0 for left, right in zip(xs, xs[1:], strict=False)
        ):
            raise ValueError(
                "RasterGridLoader: canonical Phase 2 does not support an analysis "
                "region crossing the antimeridian (±180°). Split/wrap handling is "
                "deferred to the global-grid phase."
            )


def decoded_band_sha256(
    src: Any,
    *,
    band: int,
    source_content_sha256: str,
    profile: RasterSourceProfile | None = None,
) -> str:
    """Hash decoded values and validity in canonical full-width stripe order.

    The byte hash remains the authoritative source identity. This second digest
    detects decoding changes across GDAL/rasterio stacks while keeping the
    working set bounded. It deliberately ignores the GeoTIFF's internal block
    layout: re-tiling identical decoded pixels must not change a semantic
    fingerprint. Invalid samples are normalized to zero and represented by a
    separate validity byte, so NaN payload bits cannot perturb the result.
    """
    cache_key = (source_content_sha256, band)
    cached = _DECODED_FINGERPRINT_CACHE.get(cache_key)
    if cached is not None:
        _DECODED_FINGERPRINT_CACHE.move_to_end(cache_key)
        return cached

    digest = hashlib.sha256()
    digest.update(b"ghsci.decoded-raster-band.v1\0")
    digest.update(
        struct.pack(
            ">QQQdd",
            int(src.height),
            int(src.width),
            band,
            float(src.scales[band - 1]),
            float(src.offsets[band - 1]),
        )
    )
    from rasterio.windows import Window

    profile = profile or validate_raster_source(
        src, band=band, source_path=str(src.name)
    )
    rows_per_stripe = max(
        1,
        min(
            profile.height,
            _FINGERPRINT_STRIPE_PIXELS // max(profile.width, 1),
        ),
    )
    for row_off in range(0, profile.height, rows_per_stripe):
        height = min(rows_per_stripe, profile.height - row_off)
        window = Window(0, row_off, profile.width, height)
        values = read_decoded_band(src, profile=profile, window=window)
        valid = np.asarray(np.isfinite(values), dtype=np.uint8)
        canonical_values = np.where(valid.astype(bool), values, 0.0).astype(
            "<f8", copy=False
        )
        digest.update(
            struct.pack(
                ">QQ",
                row_off,
                height,
            )
        )
        digest.update(valid.tobytes(order="C"))
        digest.update(canonical_values.tobytes(order="C"))

    result = digest.hexdigest()
    _DECODED_FINGERPRINT_CACHE[cache_key] = result
    if len(_DECODED_FINGERPRINT_CACHE) > _DECODED_FINGERPRINT_CACHE_SIZE:
        _DECODED_FINGERPRINT_CACHE.popitem(last=False)
    return result


def validate_authoritative_stac(
    metadata: dict[str, Any], *, profile: RasterSourceProfile
) -> dict[str, Any]:
    """Cross-check supplied STAC Projection/Raster extension fields."""
    import pyproj

    required = {"proj:code", "proj:shape", "proj:transform"}
    missing = sorted(required.difference(metadata))
    if missing:
        raise ValueError(
            "RasterGridLoader: supplied authoritative STAC metadata is incomplete; "
            f"missing {missing}."
        )

    try:
        stac_crs = pyproj.CRS.from_user_input(metadata["proj:code"])
        raster_crs = pyproj.CRS.from_user_input(profile.crs)
    except Exception as exc:
        raise ValueError(
            "RasterGridLoader: supplied STAC proj:code is not a valid CRS."
        ) from exc
    if not stac_crs.equals(raster_crs):
        raise ValueError(
            "RasterGridLoader: STAC proj:code disagrees with the opened raster CRS."
        )

    shape = metadata["proj:shape"]
    if not isinstance(shape, (list, tuple)) or list(shape) != [
        profile.height,
        profile.width,
    ]:
        raise ValueError(
            "RasterGridLoader: STAC proj:shape disagrees with the opened raster "
            f"shape: {shape!r} != {[profile.height, profile.width]!r}."
        )

    transform = [float(value) for value in metadata["proj:transform"]]
    if len(transform) not in {6, 9}:
        raise ValueError(
            "RasterGridLoader: STAC proj:transform must contain 6 or 9 numbers."
        )
    transform_tolerance = (
        max(abs(profile.transform[0]), abs(profile.transform[4])) * 1e-9
    )
    if any(
        not math.isclose(
            actual,
            expected,
            rel_tol=1e-12,
            abs_tol=transform_tolerance,
        )
        for actual, expected in zip(transform[:6], profile.transform, strict=True)
    ):
        raise ValueError(
            "RasterGridLoader: STAC proj:transform disagrees with the opened "
            "raster affine transform."
        )

    legacy_bands = metadata.get("raster:bands")
    current_bands = metadata.get("bands")
    if legacy_bands is not None and current_bands is not None:
        raise ValueError(
            "RasterGridLoader: STAC metadata supplies both legacy 'raster:bands' "
            "and STAC 1.1 'bands'; provide one unambiguous representation."
        )
    bands = legacy_bands if legacy_bands is not None else current_bands
    if not isinstance(bands, list) or len(bands) < profile.band:
        raise ValueError(
            "RasterGridLoader: STAC metadata must describe selected band "
            f"{profile.band} via legacy 'raster:bands' or STAC 1.1 'bands'."
        )
    band_metadata = bands[profile.band - 1]
    if not isinstance(band_metadata, dict):
        raise ValueError(
            "RasterGridLoader: the selected STAC band entry must be an object."
        )
    stac_nodata = band_metadata.get("nodata", metadata.get("nodata"))
    if stac_nodata is not None:
        stac_nodata_value = float(stac_nodata)
        nodata_matches = profile.nodata is not None and (
            (math.isnan(stac_nodata_value) and math.isnan(profile.nodata))
            or math.isclose(
                stac_nodata_value,
                profile.nodata,
                rel_tol=0.0,
                abs_tol=0.0,
            )
        )
        if not nodata_matches:
            raise ValueError(
                "RasterGridLoader: STAC band nodata disagrees with the opened raster."
            )
    stac_dtype = band_metadata.get("data_type", metadata.get("data_type"))
    if stac_dtype is not None:
        try:
            dtype_matches = np.dtype(str(stac_dtype)) == np.dtype(profile.dtype)
        except TypeError as exc:
            raise ValueError(
                f"RasterGridLoader: STAC data_type {stac_dtype!r} is invalid."
            ) from exc
        if not dtype_matches:
            raise ValueError(
                "RasterGridLoader: STAC data_type disagrees with the selected raster "
                "band."
            )
    raw_scale = band_metadata.get("raster:scale", band_metadata.get("scale"))
    raw_offset = band_metadata.get("raster:offset", band_metadata.get("offset"))
    stac_scale = profile.scale if raw_scale is None else float(raw_scale)
    stac_offset = profile.offset if raw_offset is None else float(raw_offset)
    if not math.isclose(float(stac_scale), profile.scale, rel_tol=0.0, abs_tol=0.0):
        raise ValueError(
            "RasterGridLoader: STAC scale disagrees with the selected raster band."
        )
    if not math.isclose(float(stac_offset), profile.offset, rel_tol=0.0, abs_tol=0.0):
        raise ValueError(
            "RasterGridLoader: STAC offset disagrees with the selected raster band."
        )
    return {
        "status": "validated",
        "extensions": ["projection", "raster"],
        "raster_metadata_version": (
            "legacy-raster-bands" if legacy_bands is not None else "stac-1.1-bands"
        ),
        "selected_band": profile.band,
    }


def raster_runtime_versions() -> dict[str, str]:
    """Exact numerical stack persisted with every canonical allocation."""
    import pyproj
    import rasterio
    import shapely

    return {
        "python": platform.python_version(),
        "exactextract": version("exactextract"),
        "rasterio": rasterio.__version__,
        "gdal": rasterio.__gdal_version__,
        "pyproj": pyproj.__version__,
        "proj": pyproj.proj_version_str,
        "proj_data": pyproj.database.get_database_metadata("PROJ_DATA.VERSION")
        or "unknown",
        "epsg_database": pyproj.database.get_database_metadata("EPSG.VERSION")
        or "unknown",
        "shapely": shapely.__version__,
        "geos": shapely.geos_version_string,
    }


__all__ = [
    "RasterSourceProfile",
    "decoded_band_sha256",
    "read_decoded_band",
    "raster_runtime_versions",
    "validate_authoritative_stac",
    "validate_canonical_aoi",
    "validate_raster_source",
]
