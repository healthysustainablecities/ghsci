"""Raster tiles, bounds, and metadata endpoints using rio-tiler.

Supports COGs from local filesystem or S3/MinIO via s3:// URLs.
Server-side colorization with perceptual colormaps (default: viridis).
"""

import base64
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Dict, Literal, Optional, Tuple
from urllib.parse import urlparse


def decode_base64url(encoded: str) -> str:
    """Decode base64url encoded string to original string."""
    # Add padding if needed
    missing_padding = len(encoded) % 4
    if missing_padding:
        encoded += "=" * (4 - missing_padding)
    # Convert base64url to base64
    encoded = encoded.replace("-", "+").replace("_", "/")
    return base64.b64decode(encoded).decode("utf-8")


def validate_file_path(file_path: str) -> Path:
    """Validate and normalize file path with security checks."""
    from pathlib import Path

    from fastapi import HTTPException

    path = Path(file_path).resolve()

    # Must be absolute path
    if not path.is_absolute():
        raise HTTPException(status_code=400, detail="Path must be absolute")

    # Must exist and be a file
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    # Must be within allowed directories (project output dirs)
    from ghsci.settings.loader import get_output_dir

    project_dir = Path(get_output_dir())
    allowed_dirs = [project_dir, project_dir / "cache", project_dir / "data"]

    if not any(path.is_relative_to(allowed_dir) for allowed_dir in allowed_dirs):
        raise HTTPException(status_code=403, detail="Access denied")

    return path


import numpy as np
from fastapi import APIRouter, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from matplotlib import cm, colormaps
from PIL import Image
from rio_tiler.io import COGReader, Reader

from ghsci.api.models import (
    BoundsResponse,
    DatasetMetadata,
    RasterInfo,
    StatisticsResponse,
)
from ghsci.cache import build_key_with_full_hash
from ghsci.cache.keys import build_etag_from_full_hash
from ghsci.cache.unified import get_namespace_cache

# Configure GDAL for HTTP range requests
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "YES")
os.environ.setdefault("GDAL_HTTP_MULTIPLEX", "YES")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.tiff")

router = APIRouter(prefix="/tiles")
logger = logging.getLogger(__name__)

# Unified cache wrapper (we use memory-only for tile bytes here)
_tile_cache = get_namespace_cache("tile_raster")

# Static mount prefix
_STATIC_PREFIX = "/api/v1/static/rasters/"

# Metadata cache
_metadata_cache: Dict[str, Tuple[dict, float]] = {}
_metadata_cache_lock = threading.Lock()

# Global rescale cache: url -> ({"vmin": float, "vmax": float}, timestamp)
_rescale_cache: Dict[str, Tuple[Dict[str, float], float]] = {}
_rescale_cache_lock = threading.Lock()

# Thread pool for tile processing
_tile_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tile-worker")


@router.post("/_cache_clear")
async def clear_cache():
    """Clear tile cache."""
    _tile_cache.clear_memory()
    return JSONResponse(content={"message": "Cache cleared", "cleared_entries": "N/A"})


@router.get("/_selfcheck")
async def selfcheck():
    """Verify rio-tiler/Reader availability for basic COG access."""
    try:
        # Attempt to import modules and construct a no-op reader instance
        _ = COGReader  # reference to ensure import
        return JSONResponse(content={"ok": True})
    except Exception as e:
        return JSONResponse(
            content={"code": "SERVICE_UNAVAILABLE", "message": str(e)}, status_code=503
        )


@router.get("/_cache/stats")
async def get_cache_stats():
    """Return cache metrics for monitoring."""
    try:
        from ghsci.cache.metrics import get_cache_metrics
    except Exception:
        get_cache_metrics = None  # type: ignore
    metrics = get_cache_metrics("tile_raster") if get_cache_metrics else {}
    return JSONResponse(
        content={
            "name": "tile_raster",
            "type": "memory",
            "size": len(_tile_cache),
            "metrics": metrics.get("tile_raster", {})
            if isinstance(metrics, dict)
            else {},
        }
    )


def _to_local_path_if_static(url: str) -> str:
    """If the URL points to our own static rasters mount, convert to local filesystem path.

    This avoids self-HTTP and range requests tying up the server.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.path.startswith(
            _STATIC_PREFIX
        ):
            rel = parsed.path[len(_STATIC_PREFIX) :].lstrip("/")
            from ghsci.settings.loader import get_output_dir

            project_output_dir = get_output_dir()
            local = Path(project_output_dir) / rel
            return str(local)
    except Exception:
        pass
    return url


def _get_cmap(name: str):
    try:
        try:
            return colormaps.get_cmap(name)
        except AttributeError:
            return cm.get_cmap(name)
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid colormap '{name}'"
        ) from exc


def _compute_range(band: np.ndarray, base_valid: np.ndarray) -> tuple[float, float]:
    if not np.any(base_valid):
        return 0.0, 1.0
    vmin = float(np.nanpercentile(band[base_valid], 2))
    vmax = float(np.nanpercentile(band[base_valid], 98))
    if np.isclose(vmin, vmax):
        vmax = vmin + 1e-6
    return vmin, vmax


def _normalize_and_colorize(
    data: np.ndarray,
    mask: np.ndarray,
    vmin: Optional[float],
    vmax: Optional[float],
    cmap_name: str,
) -> np.ndarray:
    """Normalize data to 0-1 and apply colormap -> RGBA uint8."""
    if data.ndim != 3 or data.shape[0] != 1:
        raise HTTPException(
            status_code=400, detail="Expected single-band raster for colorization"
        )

    raw = data[0].astype("float32")
    base_valid = mask > 0
    finite = np.isfinite(raw)

    # determine vmin/vmax on finite valid samples
    stats_valid = base_valid & finite
    vmin_calc, vmax_calc = _compute_range(raw, stats_valid)
    if vmin is None or vmax is None:
        vmin, vmax = vmin_calc, vmax_calc

    # Fill NaNs with vmin so they render at the low end instead of transparent
    band = raw.copy()
    band[~finite] = vmin

    # Use base validity mask AND exclude NaN values from rendering
    # (Zero values are now converted to NaN in the population indicator)
    valid = base_valid & finite

    if not np.any(valid):
        rgba = np.zeros((band.shape[0], band.shape[1], 4), dtype=np.uint8)
        return rgba

    norm = (band - vmin) / (vmax - vmin)
    norm = np.clip(norm, 0.0, 1.0)

    cmap = _get_cmap(cmap_name)
    rgba = (cmap(norm) * 255).astype(np.uint8)

    # Set invalid positions to transparent (zero RGB and alpha)
    rgba[..., 3] = np.where(valid, rgba[..., 3], 0)  # Alpha
    rgba[..., 0] = np.where(valid, rgba[..., 0], 0)  # Red
    rgba[..., 1] = np.where(valid, rgba[..., 1], 0)  # Green
    rgba[..., 2] = np.where(valid, rgba[..., 2], 0)  # Blue

    return rgba


def _encode_image(rgba: np.ndarray, ext: Literal["png", "webp"]) -> bytes:
    image = Image.fromarray(rgba, mode="RGBA")
    buf = BytesIO()
    if ext == "png":
        image.save(buf, format="PNG", optimize=True)
        media = "image/png"
    else:
        image.save(buf, format="WEBP", quality=90, method=6)
        media = "image/webp"
    return buf.getvalue(), media


def _compute_global_rescale_from_reader(cog: COGReader | Reader) -> Tuple[float, float]:
    """Compute robust global rescale (p2/p98) using rio-tiler statistics or preview.

    Falls back gracefully if statistics API isn't available.
    """
    # Try the statistics API (preferred, more robust)
    try:
        stats = getattr(cog, "statistics", None)
        if callable(stats):
            # rio-tiler expects percentiles or pmin/pmax args depending on version
            try:
                s = stats(percentiles=(2, 98))  # type: ignore[call-arg]
            except TypeError:
                # Older signature
                s = stats()  # type: ignore[call-arg]
            # stats result shapes vary by version; handle simple 1-band case
            if s:
                # Common shapes:
                # - {1: {"percentiles": {"2": vmin, "98": vmax}, ...}}
                # - {1: {"p2": vmin, "p98": vmax, ...}}
                band_key = 1 if 1 in s else next(iter(s.keys()))
                band_stats = s[band_key]
                if "percentiles" in band_stats:
                    p = band_stats["percentiles"]
                    vmin = float(p.get("2") or p.get(2))
                    vmax = float(p.get("98") or p.get(98))
                else:
                    vmin = float(band_stats.get("p2"))
                    vmax = float(band_stats.get("p98"))
                if vmin is not None and vmax is not None and vmin < vmax:
                    return vmin, vmax
    except Exception:
        pass

    # Fallback: use preview percentiles over finite + mask>0
    try:
        arr, mask = cog.preview()
        valid = (mask > 0) & np.isfinite(arr[0])
        if np.any(valid):
            vals = arr[0][valid]
            vmin = float(np.nanpercentile(vals, 2))
            vmax = float(np.nanpercentile(vals, 98))
            if vmin < vmax:
                return vmin, vmax
    except Exception:
        pass

    # Last resort
    return 0.0, 1.0


def _get_global_rescale(url: str, ttl_seconds: int = 86400) -> Tuple[float, float]:
    """Get or compute dataset-wide vmin/vmax for a given raster URL."""
    now = time.time()
    key = f"stats:{url}"
    with _rescale_cache_lock:
        cached = _rescale_cache.get(key)
        if cached and (now - cached[1]) < ttl_seconds:
            stats = cached[0]
            return stats["vmin"], stats["vmax"]

    src = _to_local_path_if_static(url)
    vmin, vmax = 0.0, 1.0
    try:
        try:
            with COGReader(src) as cog:
                vmin, vmax = _compute_global_rescale_from_reader(cog)
        except Exception:
            with Reader(src) as cog:
                vmin, vmax = _compute_global_rescale_from_reader(cog)
    except Exception:
        # Keep fallback
        pass

    with _rescale_cache_lock:
        _rescale_cache[key] = ({"vmin": float(vmin), "vmax": float(vmax)}, now)
    return vmin, vmax


def _get_geographic_bounds(
    reader: COGReader | Reader,
) -> Tuple[float, float, float, float]:
    """Return dataset bounds in EPSG:4326 when possible."""
    # rio-tiler readers may expose geographic_bounds already
    try:
        geo = getattr(reader, "geographic_bounds", None)
        if geo:
            return float(geo[0]), float(geo[1]), float(geo[2]), float(geo[3])
    except Exception:
        pass

    # Fallback: reproject bounds using rasterio if CRS is known
    try:
        from rasterio.warp import transform_bounds

        ds = reader.dataset
        if ds is not None and ds.crs is not None:
            left, bottom, right, top = reader.bounds
            west, south, east, north = transform_bounds(
                ds.crs, "EPSG:4326", left, bottom, right, top, densify_pts=21
            )
            return float(west), float(south), float(east), float(north)
    except Exception:
        pass

    # Last resort: return raw bounds
    left, bottom, right, top = reader.bounds
    return float(left), float(bottom), float(right), float(top)


@router.get("/tilejson.json")
def get_raster_tilejson(
    url: str = Query(..., description="Absolute file path to COG"),
    ext: Literal["png", "webp"] = Query("webp", description="Tile image format"),
    tilesize: int = Query(512, ge=64, le=1024, description="Tile size in pixels"),
    colormap: str = Query("viridis", description="Matplotlib colormap name"),
    rescale: Optional[str] = Query(None, description="min,max for linear rescale"),
    minzoom: Optional[int] = Query(None, description="Override default minzoom"),
    maxzoom: Optional[int] = Query(None, description="Override default maxzoom"),
    buffer: float = Query(0.5, ge=0, description="Default tile buffer"),
    padding: int = Query(1, ge=0, le=8, description="Default tile padding"),
    resampling: str = Query("bilinear", description="Default resampling method"),
    reproject: str = Query("bilinear", description="Default reproject method"),
):
    """Return a minimal TileJSON document for the raster tile endpoint.

    This enables easy consumption by web map libraries (Leaflet/MapLibre).
    """
    # Validate absolute file path
    file_path = validate_file_path(url)
    url = str(file_path)

    from urllib.parse import urlencode

    src = _to_local_path_if_static(url)

    # Defaults if reader doesn't expose zoom hints
    computed_minzoom: int = 0
    computed_maxzoom: int = 24
    bounds = None

    try:
        try:
            with COGReader(src) as cog:
                # Prefer geographic bounds if available, fallback to dataset bounds
                b = getattr(cog, "geographic_bounds", None) or cog.bounds
                bounds = [float(b[0]), float(b[1]), float(b[2]), float(b[3])]
                # Try to read minzoom/maxzoom if present on the reader
                mz = getattr(cog, "minzoom", None)
                xz = getattr(cog, "maxzoom", None)
                if isinstance(mz, int):
                    computed_minzoom = mz
                if isinstance(xz, int):
                    computed_maxzoom = xz
        except Exception:
            with Reader(src) as cog:
                b = getattr(cog, "geographic_bounds", None) or cog.bounds
                bounds = [float(b[0]), float(b[1]), float(b[2]), float(b[3])]
                mz = getattr(cog, "minzoom", None)
                xz = getattr(cog, "maxzoom", None)
                if isinstance(mz, int):
                    computed_minzoom = mz
                if isinstance(xz, int):
                    computed_maxzoom = xz
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to inspect dataset: {exc}")

    if bounds is None:
        # Fallback to world bounds in WGS84
        bounds = [-180.0, -85.0511, 180.0, 85.0511]

    if minzoom is not None:
        computed_minzoom = int(minzoom)
    if maxzoom is not None:
        computed_maxzoom = int(maxzoom)

    # Build tile URL template with z/x/y placeholders and query params for the dataset
    route_path = f"/api/v1/tiles/{{z}}/{{x}}/{{y}}.{ext}"
    qs_items = [("url", url)]
    if colormap:
        qs_items.append(("colormap", colormap))
    if rescale:
        qs_items.append(("rescale", rescale))
    if tilesize:
        qs_items.append(("tilesize", str(tilesize)))
    # Include defaults so clients reproduce server rendering
    qs_items.extend(
        [
            ("buffer", str(buffer)),
            ("padding", str(padding)),
            ("resampling", resampling),
            ("reproject", reproject),
        ]
    )
    tiles_url = route_path + "?" + urlencode(qs_items, doseq=True)

    doc = {
        "tilejson": "2.2.0",
        "name": "raster",
        "format": ext,
        "bounds": bounds,
        "minzoom": computed_minzoom,
        "maxzoom": computed_maxzoom,
        "tiles": [tiles_url],
    }

    return JSONResponse(content=doc, headers={"Cache-Control": "public, max-age=300"})


@router.get("/{z}/{x}/{y}.{ext}")
async def get_tile(
    z: int,
    x: int,
    y: int,
    ext: Literal["png", "webp"] = "webp",
    url: str = Query(..., description="Absolute file path to COG"),
    colormap: str = Query("viridis", description="Matplotlib colormap name"),
    rescale: Optional[str] = Query(
        None, description="min,max for linear rescale (e.g., 0,5000)"
    ),
    tilesize: int = Query(512, ge=64, le=1024),
    buffer: Optional[float] = Query(
        0.5,
        ge=0,
        description="Tile buffer in tile units (e.g., 0.5 adds one pixel border)",
    ),
    padding: Optional[int] = Query(
        1, ge=0, le=8, description="Extra padding in pixels to reduce edge artefacts"
    ),
    resampling: str = Query(
        "bilinear",
        description="Resampling method for read (e.g., nearest,bilinear,cubic)",
    ),
    reproject: str = Query(
        "bilinear",
        description="Reproject method for warping (e.g., nearest,bilinear,cubic)",
    ),
    if_none_match: Optional[str] = Header(None),
):
    """Return a colorized raster tile at z/x/y."""
    # Validate absolute file path
    file_path = validate_file_path(url)
    url = str(file_path)

    # Debug logging
    logger.info(f"Tile request: colormap={colormap}, url={url}")

    # Generate ETag from request parameters
    # If auto-rescale, include dataset-wide vmin/vmax in cache/etag seed
    auto_vmin = auto_vmax = None
    if not rescale:
        try:
            auto_vmin, auto_vmax = _get_global_rescale(url)
        except Exception:
            auto_vmin = auto_vmax = None

    # Build cache key using new system
    params = {
        "url": url,
        "z": z,
        "x": x,
        "y": y,
        "colormap": colormap,
        "rescale": rescale or "auto",
        "tilesize": tilesize,
        "ext": ext,
        "buffer": buffer,
        "padding": padding,
        "resampling": resampling,
        "reproject": reproject,
    }
    # Include auto-rescale stats in the cache key/ETag to avoid stale colorization.
    if rescale is None and auto_vmin is not None and auto_vmax is not None:
        params["auto_vmin"] = float(auto_vmin)
        params["auto_vmax"] = float(auto_vmax)
    cache_key, full_hash = build_key_with_full_hash(
        domain="tile_raster", params=params, version="1"
    )
    # Build ETag from full hash (Base64 URL-safe encoded, strong validator)
    etag = build_etag_from_full_hash(full_hash)

    # Conditional request handling (support multiple ETags in If-None-Match)
    if if_none_match:
        # Parse If-None-Match header (may contain multiple ETags, weak/strong validators)
        etags = [e.strip().strip('"') for e in if_none_match.split(",")]
        # Check if our ETag matches (compare without quotes)
        etag_value = etag.strip('"')
        if any(
            e == etag_value or e.startswith("W/") and e[2:] == etag_value for e in etags
        ):
            return Response(
                status_code=304,
                headers={
                    "ETag": etag,
                    "Cache-Control": "public, max-age=300, must-revalidate",
                    "Vary": "Accept-Encoding",
                },
            )

    # Check cache first
    cached_data = _tile_cache.peek_memory(cache_key)
    if cached_data:
        logger.info(f"Cache HIT for tile {z}/{x}/{y}")
        return Response(
            content=cached_data,
            media_type=f"image/{ext}",
            headers={
                "Cache-Control": "public, max-age=300, must-revalidate",
                "Vary": "Accept-Encoding",
                "X-Cache": "HIT",
                "ETag": etag,
            },
        )
    else:
        # Log cache miss with current cache size for visibility
        try:
            cache_size = _tile_cache.memory_size()
        except Exception:
            cache_size = -1
        logger.info(f"Cache MISS for tile {z}/{x}/{y} (cache_size={cache_size})")

    src = _to_local_path_if_static(url)

    # COGReader expects XYZ coordinates directly, no conversion needed
    logger.info(f"Tile request: XYZ({x},{y},{z}), URL: {src}")

    try:
        try:
            with COGReader(src) as cog:
                # Log COG info once when we have the reader open
                bounds = cog.bounds
                logger.info(
                    f"COG bounds: {bounds}, COG shape: {cog.dataset.width}x{cog.dataset.height}"
                )
                # Pass buffer/padding/resampling with safe fallback for versions without support
                try:
                    data, mask = cog.tile(
                        x,
                        y,
                        z,
                        tilesize=tilesize,
                        buffer=buffer,
                        padding=padding,
                        resampling_method=resampling,
                        reproject_method=reproject,
                    )
                except TypeError:
                    try:
                        data, mask = cog.tile(
                            x,
                            y,
                            z,
                            tilesize=tilesize,
                            buffer=buffer,
                            resampling_method=resampling,
                        )
                    except TypeError:
                        data, mask = cog.tile(x, y, z, tilesize=tilesize)
                logger.info(
                    f"COGReader success: data shape {data.shape}, mask shape {mask.shape}"
                )
        except Exception as e:
            # Check if it's an out-of-bounds error before logging
            if "outside bounds" in str(e):
                logger.debug(
                    f"Tile {x},{y},{z} is outside COG bounds, returning transparent tile"
                )
                # Return a transparent tile instead of error
                rgba = np.zeros((tilesize, tilesize, 4), dtype=np.uint8)
                body, media = _encode_image(rgba, ext)

                # Cache the transparent tile to avoid repeated processing
                try:
                    _tile_cache.set_memory(cache_key, body)
                except Exception as e:
                    logger.warning(f"Failed to cache transparent tile: {e}")

                return Response(
                    content=body,
                    media_type=media,
                    headers={
                        "Cache-Control": "public, max-age=300, must-revalidate",
                        "Vary": "Accept-Encoding",
                        "X-Cache": "MISS",
                        "ETag": etag,
                    },
                )
            else:
                logger.warning(
                    "COGReader failed for %s; falling back to Reader. Error: %s", src, e
                )
                with Reader(src) as cog:
                    bounds = cog.bounds
                    logger.info(
                        f"Reader bounds: {bounds}, Reader shape: {cog.dataset.width}x{cog.dataset.height}"
                    )
                    try:
                        data, mask = cog.tile(
                            x,
                            y,
                            z,
                            tilesize=tilesize,
                            buffer=buffer,
                            padding=padding,
                            resampling_method=resampling,
                            reproject_method=reproject,
                        )
                    except TypeError:
                        try:
                            data, mask = cog.tile(
                                x,
                                y,
                                z,
                                tilesize=tilesize,
                                buffer=buffer,
                                resampling_method=resampling,
                            )
                        except TypeError:
                            data, mask = cog.tile(x, y, z, tilesize=tilesize)
                    logger.info(
                        f"Reader success: data shape {data.shape}, mask shape {mask.shape}"
                    )
    except Exception as exc:
        # Check if it's an out-of-bounds error - return transparent tile instead of error
        if "outside bounds" in str(exc):
            logger.debug(
                f"Tile {x},{y},{z} is outside COG bounds, returning transparent tile"
            )
            # Return a transparent tile instead of error
            rgba = np.zeros((tilesize, tilesize, 4), dtype=np.uint8)
            body, media = _encode_image(rgba, ext)

            # Cache the transparent tile to avoid repeated processing
            try:
                _tile_cache.set_memory(cache_key, body)
            except Exception as e:
                logger.warning(f"Failed to cache transparent tile: {e}")

            return Response(
                content=body,
                media_type=media,
                headers={
                    "Cache-Control": "public, max-age=300, must-revalidate",
                    "Vary": "Accept-Encoding",
                    "X-Cache": "MISS",
                    "ETag": etag,
                },
            )
        else:
            raise HTTPException(
                status_code=400, detail=f"Failed to read tile: {exc}"
            ) from exc

    vmin = vmax = None
    if rescale:
        try:
            parts = [p.strip() for p in rescale.split(",")]
            vmin, vmax = float(parts[0]), float(parts[1])
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="Invalid rescale format; expected 'min,max'"
            ) from exc
    else:
        # Use dataset-wide global rescale by default
        if auto_vmin is not None and auto_vmax is not None:
            vmin, vmax = auto_vmin, auto_vmax

    rgba = _normalize_and_colorize(data, mask, vmin, vmax, colormap)

    # Log data statistics for debugging
    if np.any(mask):
        valid_data = data[0][mask > 0]
        if len(valid_data) > 0:
            logger.info(
                f"Tile data stats: min={valid_data.min():.3f}, max={valid_data.max():.3f}, mean={valid_data.mean():.3f}, colormap={colormap}"
            )
            # Log some sample RGBA values for debugging
            logger.info(f"Sample RGBA values for colormap {colormap}: {rgba[0, 0, :]}")

    body, media = _encode_image(rgba, ext)

    # Cache the generated tile
    try:
        _tile_cache.set_memory(cache_key, body)
    except Exception as e:
        logger.warning(f"Failed to cache tile: {e}")

    return Response(
        content=body,
        media_type=f"image/{ext}",
        headers={
            "Cache-Control": "public, max-age=300, must-revalidate",
            "Vary": "Accept-Encoding",
            "X-Cache": "MISS",
            "ETag": etag,
        },
    )


@router.get("/bounds")
def get_bounds(url: str = Query(..., description="Absolute file path to COG")):
    """Return dataset bounds (left, bottom, right, top). If data is in EPSG:4326 these are lon/lat."""
    # Validate absolute file path
    file_path = validate_file_path(url)
    url = str(file_path)

    src = _to_local_path_if_static(url)
    try:
        try:
            with COGReader(src) as cog:
                left, bottom, right, top = _get_geographic_bounds(cog)
        except Exception as e:
            logger.warning(
                "COGReader bounds failed for %s; falling back to Reader. Error: %s",
                src,
                e,
            )
            with Reader(src) as cog:
                left, bottom, right, top = _get_geographic_bounds(cog)
        return {"west": left, "south": bottom, "east": right, "north": top}
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Failed to read bounds: {exc}"
        ) from exc


@router.get("/info")
def get_info(url: str = Query(..., description="Absolute file path to COG")):
    """Return basic info and statistics for the first band."""
    # Validate absolute file path
    file_path = validate_file_path(url)
    url = str(file_path)

    src = _to_local_path_if_static(url)
    try:
        try:
            with COGReader(src) as cog:
                ds = cog.dataset
                info = {
                    "bounds": cog.bounds,
                    "crs": ds.crs.to_string() if ds.crs else None,
                    "width": int(ds.width),
                    "height": int(ds.height),
                    "count": int(ds.count),
                    "dtype": str(ds.dtypes[0]) if ds.dtypes else None,
                }
                arr, mask = cog.preview()
        except Exception as e:
            logger.warning(
                "COGReader info failed for %s; falling back to Reader. Error: %s",
                src,
                e,
            )
            with Reader(src) as cog:
                ds = cog.dataset
                info = {
                    "bounds": cog.bounds,
                    "crs": ds.crs.to_string() if ds.crs else None,
                    "width": int(ds.width),
                    "height": int(ds.height),
                    "count": int(ds.count),
                    "dtype": str(ds.dtypes[0]) if ds.dtypes else None,
                }
                arr, mask = cog.preview()
        valid = (mask > 0) & np.isfinite(arr[0])
        if np.any(valid):
            vals = arr[0][valid]
            info["statistics"] = {
                "min": float(np.nanmin(vals)),
                "max": float(np.nanmax(vals)),
                "p2": float(np.nanpercentile(vals, 2)),
                "p98": float(np.nanpercentile(vals, 98)),
                "mean": float(np.nanmean(vals)),
            }
        else:
            info["statistics"] = None
        return info
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Failed to read info: {exc}"
        ) from exc


@router.get("/metadata", response_model=DatasetMetadata)
async def get_metadata(
    url: str = Query(..., description="Absolute file path to COG"),
    cache_seconds: int = Query(
        3600, ge=60, le=86400, description="Cache TTL in seconds"
    ),
):
    """Return unified metadata for raster dataset with server-side caching."""
    # Validate absolute file path
    file_path = validate_file_path(url)
    url = str(file_path)

    cache_key = f"metadata:{url}"

    # Check cache
    with _metadata_cache_lock:
        if cache_key in _metadata_cache:
            data, timestamp = _metadata_cache[cache_key]
            if time.time() - timestamp < cache_seconds:
                return JSONResponse(
                    content=data,
                    headers={
                        "X-Cache": "HIT",
                        "Cache-Control": f"public, max-age={cache_seconds}",
                    },
                )

    src = _to_local_path_if_static(url)
    try:
        with COGReader(src) as cog:
            ds = cog.dataset
            bounds = cog.bounds
            arr, mask = cog.preview()

            stats_obj: dict[str, StatisticsResponse] | None = None
            valid = (mask > 0) & np.isfinite(arr[0])
            if np.any(valid):
                vals = arr[0][valid]
                stats_obj = {
                    "band_1": StatisticsResponse(
                        min=float(np.nanmin(vals)),
                        max=float(np.nanmax(vals)),
                        mean=float(np.nanmean(vals)),
                        p2=float(np.nanpercentile(vals, 2)),
                        p98=float(np.nanpercentile(vals, 98)),
                    ).model_dump()
                }

            result = DatasetMetadata(
                bounds=BoundsResponse(
                    west=float(bounds[0]),
                    south=float(bounds[1]),
                    east=float(bounds[2]),
                    north=float(bounds[3]),
                ),
                crs=ds.crs.to_string() if ds.crs else "EPSG:4326",
                crs_wkt=None,
                type="raster",
                raster_info=RasterInfo(
                    width=int(ds.width),
                    height=int(ds.height),
                    band_count=int(ds.count),
                    dtype=str(ds.dtypes[0]) if ds.dtypes else "unknown",
                    statistics=stats_obj,
                ),
                vector_info=None,
            ).model_dump()

            # Cache result
            with _metadata_cache_lock:
                _metadata_cache[cache_key] = (result, time.time())

            return JSONResponse(
                content=result,
                headers={
                    "X-Cache": "MISS",
                    "Cache-Control": f"public, max-age={cache_seconds}",
                },
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
