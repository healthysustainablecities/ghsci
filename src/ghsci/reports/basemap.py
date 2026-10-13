"""The imagery under the report's maps, fetched once and frozen.

Legacy GHSCI draws its maps over Esri World Imagery, fetched by contextily each
time a figure is drawn (``_utils.py`` :1061-1086, :3840-3866). The report
freezes its imagery instead (R-16): fetched once per data generation from the
deployment's source (``reporting.basemap``; Sentinel-2 cloudless 2025 by
default), at legacy's tile level, warped into the project's CRS over exactly a
map's window, and kept as a JPEG with a STAC Item that records where it came
from. Rendering reads only that file. This is the only report module that
touches the network.

The five maps take it in grey, as legacy shows it: ``0.299 R + 0.587 G +
0.114 B``, at 70% over white (composited here, so the PDF needs no image
transparency). The study-region map takes it in colour.
"""

from __future__ import annotations

import hashlib
import math
import tempfile
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from ghsci.reports.context import ReportBasemap
from ghsci.settings.deployment import BasemapSource

_MERCATOR_HALF = 20037508.342789244
_JPEG_QUALITY = 85
# a server that never completes the handshake (a TLS hello lost in a path-MTU
# black hole) fails each request after this, not after the whole timeout
_CONNECT_TIMEOUT_S = 5


class BasemapUnavailable(RuntimeError):
    """The imagery could not be fetched; the report goes ahead without it."""


def zoom_for(extent: Sequence[float], crs: str, max_zoom: int) -> int:
    """The tile level legacy asks for: contextily's choice for the window
    (``tile._calculate_zoom``: the level at which the window spans at most two
    tiles' worth of degrees) plus one (``zoom_adjust=1``)."""
    from rasterio.warp import transform_bounds

    west, south, east, north = transform_bounds(crs, "EPSG:4326", *extent)
    zoom = min(
        math.ceil(math.log2(720 / (east - west))),
        math.ceil(math.log2(720 / (north - south))),
    )
    return max(0, min(int(zoom) + 1, max_zoom))


def freeze(
    source: BasemapSource,
    extent: Sequence[float],
    crs: str,
    *,
    greyscale: bool,
    timeout_s: int = 30,
    fetched_at: datetime | None = None,
) -> tuple[ReportBasemap, dict[str, Any]]:
    """The imagery of ``extent`` (in ``crs``) as a report basemap, and the STAC
    Item describing the frozen file. Raises ``BasemapUnavailable`` when it
    cannot be fetched."""
    from rasterio.warp import transform_bounds

    zoom = zoom_for(extent, crs, source.max_zoom)
    rgb = _fetch(source, extent, crs, zoom, timeout_s)
    pixels = _grey_over_white(rgb) if greyscale else rgb
    jpeg = _jpeg(pixels)
    bbox = [round(v, 7) for v in transform_bounds(crs, "EPSG:4326", *extent)]
    when = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    item = {
        "type": "Feature",
        "stac_version": "1.1.0",
        "stac_extensions": [
            "https://stac-extensions.github.io/projection/v2.0.0/schema.json",
            "https://stac-extensions.github.io/file/v2.1.0/schema.json",
        ],
        "id": f"basemap-{hashlib.sha256(jpeg).hexdigest()[:16]}",
        "bbox": bbox,
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [
                    [bbox[0], bbox[1]],
                    [bbox[2], bbox[1]],
                    [bbox[2], bbox[3]],
                    [bbox[0], bbox[3]],
                    [bbox[0], bbox[1]],
                ]
            ],
        },
        "properties": {
            "datetime": when.isoformat().replace("+00:00", "Z"),
            "license": source.licence,
            "attribution": source.attribution,
            "proj:code": crs,
            "proj:bbox": list(extent),
            "proj:shape": [int(pixels.shape[-2]), int(pixels.shape[-1])],
            "ghsci:zoom": zoom,
            "ghsci:greyscale": greyscale,
        },
        "links": [{"rel": "via", "href": source.url}],
        "assets": {
            "image": {
                "href": "basemap.jpg",
                "type": "image/jpeg",
                "roles": ["visual"],
                "file:size": len(jpeg),
                "file:checksum": "1220" + hashlib.sha256(jpeg).hexdigest(),
            }
        },
    }
    return ReportBasemap(jpeg=jpeg, attribution=source.attribution), item


def _fetch(
    source: BasemapSource, extent: Sequence[float], crs: str, zoom: int, timeout_s: int
) -> np.ndarray:
    """The source's pixels over ``extent``, warped into ``crs`` (bilinear, as
    contextily warps tiles) at the tile level's ground resolution."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import transform_bounds

    _, south, _, north = transform_bounds(crs, "EPSG:4326", *extent)
    resolution = (
        2 * _MERCATOR_HALF / 256 / 2**zoom * math.cos(math.radians((south + north) / 2))
    )
    width = max(1, round((extent[2] - extent[0]) / resolution))
    height = max(1, round((extent[3] - extent[1]) / resolution))
    path = (
        _tile_source(source.url, zoom, timeout_s) if "{z}" in source.url else source.url
    )
    env = {
        "GDAL_ENABLE_WMS_CACHE": "NO",
        "GDAL_HTTP_TIMEOUT": str(timeout_s),
        "GDAL_HTTP_CONNECTTIMEOUT": str(min(_CONNECT_TIMEOUT_S, timeout_s)),
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
    }
    try:
        with rasterio.Env(**env), rasterio.open(path) as src:
            bands = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
            with WarpedVRT(
                src,
                crs=crs,
                transform=from_bounds(*extent, width, height),
                width=width,
                height=height,
                resampling=Resampling.bilinear,
            ) as vrt:
                return np.asarray(vrt.read(indexes=bands), dtype=np.uint8)
    except rasterio.errors.RasterioError as error:
        raise BasemapUnavailable(f"basemap {source.url}: {error}") from error


def _tile_source(template: str, zoom: int, timeout_s: int) -> str:
    """GDAL's TMS reader for Web Mercator XYZ tiles, at one tile level."""
    url = template.replace("{z}", "${z}").replace("{x}", "${x}").replace("{y}", "${y}")
    h = _MERCATOR_HALF
    return (
        f'<GDAL_WMS><Service name="TMS"><ServerUrl>{url}</ServerUrl></Service>'
        f"<DataWindow><UpperLeftX>{-h}</UpperLeftX><UpperLeftY>{h}</UpperLeftY>"
        f"<LowerRightX>{h}</LowerRightX><LowerRightY>{-h}</LowerRightY>"
        f"<TileLevel>{zoom}</TileLevel><TileCountX>1</TileCountX><TileCountY>1</TileCountY>"
        "<YOrigin>top</YOrigin></DataWindow><Projection>EPSG:3857</Projection>"
        "<BlockSizeX>256</BlockSizeX><BlockSizeY>256</BlockSizeY><BandsCount>3</BandsCount>"
        f"<MaxConnections>4</MaxConnections><Timeout>{timeout_s}</Timeout></GDAL_WMS>"
    )


def _grey_over_white(rgb: np.ndarray) -> np.ndarray:
    """Legacy's greyscale basemap at 70% over the white figure."""
    grey = rgb[0] * 0.299 + rgb[1] * 0.587 + rgb[2] * 0.114
    composite: np.ndarray = np.rint(0.7 * grey + 0.3 * 255).astype(np.uint8)
    return composite[np.newaxis]


def _jpeg(pixels: np.ndarray) -> bytes:
    """``pixels`` (bands, rows, columns) as a JPEG; the same pixels give the
    same bytes (no metadata or side files written)."""
    import rasterio
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.shutil import copy

    count, height, width = pixels.shape
    with (
        tempfile.TemporaryDirectory(prefix="ghsci-basemap-") as tmp,
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore", NotGeoreferencedWarning)  # pixels only
        out = Path(tmp) / "basemap.jpg"
        with rasterio.Env(GDAL_PAM_ENABLED="NO"), rasterio.MemoryFile() as memory:
            with memory.open(
                driver="GTiff", width=width, height=height, count=count, dtype="uint8"
            ) as dataset:
                dataset.write(pixels)
            with memory.open() as dataset:
                copy(dataset, out, driver="JPEG", QUALITY=str(_JPEG_QUALITY))
        return out.read_bytes()


__all__ = ["BasemapUnavailable", "freeze", "zoom_for"]
