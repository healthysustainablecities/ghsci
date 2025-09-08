"""Raster tiles, bounds, and metadata endpoints using rio-tiler.

Supports COGs from local filesystem or S3/MinIO via s3:// URLs.
Server-side colorization with perceptual colormaps (default: viridis).
"""

import logging
from io import BytesIO
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Response
from matplotlib import cm
from PIL import Image
from rio_tiler.io import COGReader, Reader

from ghsci.settings import settings

router = APIRouter(prefix="/tiles")
logger = logging.getLogger(__name__)

# Static mount prefix
_STATIC_PREFIX = "/api/v1/static/rasters/"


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
            local = Path(settings.core.output_dir) / rel
            return str(local)
    except Exception:
        pass
    return url


def _get_cmap(name: str):
    try:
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

    # Use base validity mask - show all data including zeros
    valid = base_valid

    if not np.any(valid):
        rgba = np.zeros((band.shape[0], band.shape[1], 4), dtype=np.uint8)
        return rgba

    norm = (band - vmin) / (vmax - vmin)
    norm = np.clip(norm, 0.0, 1.0)

    cmap = _get_cmap(cmap_name)
    rgba = (cmap(norm) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(valid, rgba[..., 3], 0)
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


@router.get("/{z}/{x}/{y}.{ext}")
def get_tile(
    z: int,
    x: int,
    y: int,
    ext: Literal["png", "webp"] = "webp",
    url: str = Query(..., description="COG URL (file://, http://, https://, or s3://)"),
    colormap: str = Query("viridis", description="Matplotlib colormap name"),
    rescale: Optional[str] = Query(
        None, description="min,max for linear rescale (e.g., 0,5000)"
    ),
    tilesize: int = Query(512, ge=64, le=1024),
):
    """Return a colorized raster tile at z/x/y."""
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
                data, mask = cog.tile(x, y, z, tilesize=tilesize)
                logger.info(
                    f"COGReader success: data shape {data.shape}, mask shape {mask.shape}"
                )
        except Exception as e:
            logger.warning(
                "COGReader failed for %s; falling back to Reader. Error: %s", src, e
            )
            with Reader(src) as cog:
                bounds = cog.bounds
                logger.info(
                    f"Reader bounds: {bounds}, Reader shape: {cog.dataset.width}x{cog.dataset.height}"
                )
                data, mask = cog.tile(x, y, z, tilesize=tilesize)
                logger.info(
                    f"Reader success: data shape {data.shape}, mask shape {mask.shape}"
                )
    except Exception as exc:
        # Check if it's an out-of-bounds error - return transparent tile instead of error
        if "outside bounds" in str(exc):
            logger.info(
                f"Tile {x},{y},{z} is outside COG bounds, returning transparent tile"
            )
            # Return a transparent tile instead of error
            rgba = np.zeros((tilesize, tilesize, 4), dtype=np.uint8)
            body, media = _encode_image(rgba, ext)
            return Response(
                content=body,
                media_type=media,
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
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

    rgba = _normalize_and_colorize(data, mask, vmin, vmax, colormap)

    # Log data statistics for debugging
    if np.any(mask):
        valid_data = data[0][mask > 0]
        if len(valid_data) > 0:
            logger.info(
                f"Tile data stats: min={valid_data.min():.3f}, max={valid_data.max():.3f}, mean={valid_data.mean():.3f}"
            )

    body, media = _encode_image(rgba, ext)
    return Response(
        content=body,
        media_type=media,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.get("/bounds")
def get_bounds(
    url: str = Query(..., description="COG URL (file://, http://, https://, or s3://)")
):
    """Return dataset bounds (left, bottom, right, top). If data is in EPSG:4326 these are lon/lat."""
    src = _to_local_path_if_static(url)
    try:
        try:
            with COGReader(src) as cog:
                left, bottom, right, top = cog.bounds
        except Exception as e:
            logger.warning(
                "COGReader bounds failed for %s; falling back to Reader. Error: %s",
                src,
                e,
            )
            with Reader(src) as cog:
                left, bottom, right, top = cog.bounds
        return {"west": left, "south": bottom, "east": right, "north": top}
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Failed to read bounds: {exc}"
        ) from exc


@router.get("/info")
def get_info(
    url: str = Query(..., description="COG URL (file://, http://, https://, or s3://)")
):
    """Return basic info and statistics for the first band."""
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
