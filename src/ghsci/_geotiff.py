"""Proof that a GeoTIFF was written whole, for whoever keeps or reads one back."""

from __future__ import annotations

from pathlib import Path


def require_whole_geotiff(path: Path) -> None:
    """Raise unless ``path`` holds the blocks its own index lists.

    GDAL writes a GeoTIFF's last blocks and its index when the file closes, and
    rasterio drops the error a full disk gives there. The file left behind does not
    open, ends before one of its blocks, or lists none and reads as an empty raster.
    Only the index is read, never a pixel. A block missing among others is a sparse
    file, which a download may be.
    """
    import rasterio
    from rasterio.errors import RasterioIOError

    try:
        with rasterio.open(path) as src:
            end = max(
                int(src.get_tag_item(f"BLOCK_OFFSET_{x}_{y}", "TIFF", bidx=band) or 0)
                + int(src.get_tag_item(f"BLOCK_SIZE_{x}_{y}", "TIFF", bidx=band) or 0)
                for band in src.indexes
                for (y, x), _ in src.block_windows(band)
            )
    except RasterioIOError as exc:
        raise OSError(
            f"{path.name} does not open as a GeoTIFF (disk full?): {exc}"
        ) from exc
    if not 0 < end <= path.stat().st_size:
        raise OSError(f"{path.name} was cut short while it was written: disk full?")
