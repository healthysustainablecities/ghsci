"""The imagery under the report's maps, fetched once and frozen.

Legacy GHSCI draws its maps over Esri World Imagery, fetched by contextily each
time a figure is drawn (``_utils.py`` :1061-1086, :3840-3866). The report
freezes its imagery instead (R-16): fetched once per data generation from the
deployment's source (``reporting.basemap``; by default Copernicus Sentinel-2
from Earth Search, one clear day), at legacy's tile level, warped into the
project's CRS over exactly a map's window, and kept as a JPEG with a STAC Item
that records where it came from. Rendering reads only that file. This is the
only report module that touches the network.

A STAC source (``BasemapSource.stac_collection``) draws one day's scenes. The
candidates are the last year's days whose scenes (each under 10% cloud) cover
the window, taken in order: every scene under 1% cloud first, then the
highest sun (short shadows, the greenest season). A scene's cloud is counted
over its whole 110 km tile, and a tile almost free of cloud can still have
its few clouds over the city, so the first candidates are checked over the
window itself, by the scenes' own classification (``scl``: cloud, cirrus or
cloud shadow): the first day under 0.5% of the window is drawn, or, of the
first ten, the least cloudy. The scenes' true-colour asset (``visual``) is
warped into the window, the clearest first. One day for the whole report: a
window takes the day another window chose when that day covers it too.

The five maps take it in grey, as legacy shows it: ``0.299 R + 0.587 G +
0.114 B``, at 70% over white (composited here, so the PDF needs no image
transparency). The study-region map takes it in colour.
"""

from __future__ import annotations

import hashlib
import math
import tempfile
import warnings
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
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
# a STAC source's day: the window's share of cloud that counts as clear, and
# how many days are checked over the window (about a second each)
_CLEAR_SHARE = 0.005
_DAYS_CHECKED = 10
# scene classification (Sentinel-2 L2A): cloud shadow, cloud medium and high
# probability, thin cirrus
_CLOUD_CLASSES = (3, 8, 9, 10)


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
    day: str | None = None,
) -> tuple[ReportBasemap, dict[str, Any]]:
    """The imagery of ``extent`` (in ``crs``) as a report basemap, and the STAC
    Item describing the frozen file. ``day`` (YYYY-MM-DD) is the day a STAC
    source draws when it covers the window. Raises ``BasemapUnavailable`` when
    it cannot be fetched."""
    from rasterio.warp import transform_bounds

    bbox = [round(v, 7) for v in transform_bounds(crs, "EPSG:4326", *extent)]
    when = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    zoom = zoom_for(extent, crs, source.max_zoom)
    if source.stac_collection:
        scenes = _scenes(source, bbox, when, timeout_s, day)
        paths = [s["assets"]["visual"]["href"] for s in scenes]
        acquired = scenes[0]["properties"]["datetime"]
    else:
        scenes = []
        paths = [
            _tile_source(source.url, zoom, timeout_s)
            if "{z}" in source.url
            else source.url
        ]
        acquired = when.isoformat().replace("+00:00", "Z")
    rgb = _fetch(source, paths, extent, crs, zoom, timeout_s)
    pixels = _grey_over_white(rgb) if greyscale else rgb
    jpeg = _jpeg(pixels)
    attribution = source.attribution.replace("{year}", acquired[:4]).replace(
        "{date}", acquired[:10]
    )
    links = [{"rel": "via", "href": source.url}]
    if source.licence_url:
        links.append({"rel": "license", "href": source.licence_url})
    links += [
        {
            "rel": "derived_from",
            "href": f"{source.url.rstrip('/')}/collections/{source.stac_collection}"
            f"/items/{scene['id']}",
            "type": "application/geo+json",
        }
        for scene in scenes
    ]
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
            "datetime": acquired,
            "created": when.isoformat().replace("+00:00", "Z"),
            "license": source.licence,
            "attribution": attribution,
            "proj:code": crs,
            "proj:bbox": list(extent),
            "proj:shape": [int(pixels.shape[-2]), int(pixels.shape[-1])],
            "ghsci:zoom": zoom,
            "ghsci:greyscale": greyscale,
        },
        "links": links,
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
    return ReportBasemap(jpeg=jpeg, attribution=attribution), item


def _scenes(
    source: BasemapSource,
    bbox: Sequence[float],
    until: datetime,
    timeout_s: int,
    day: str | None,
) -> list[dict[str, Any]]:
    """The STAC items of the day the window is drawn from (the module
    docstring), clearest first."""
    import httpx
    from shapely.geometry import box, shape
    from shapely.ops import unary_union

    url: str | None = f"{source.url.rstrip('/')}/search"
    body: dict[str, Any] | None = {
        "collections": [source.stac_collection],
        "bbox": list(bbox),
        "datetime": f"{until - timedelta(days=365):%Y-%m-%dT%H:%M:%SZ}/"
        f"{until:%Y-%m-%dT%H:%M:%SZ}",
        "query": {"eo:cloud_cover": {"lt": 10}},
        "limit": 100,
    }
    items: list[dict[str, Any]] = []
    try:
        while url:  # every page
            page = httpx.post(url, json=body, timeout=timeout_s)
            page.raise_for_status()
            found = page.json()
            items += found["features"]
            more = [link for link in found.get("links", []) if link["rel"] == "next"]
            url, body = (more[0]["href"], more[0].get("body")) if more else (None, None)
    except (httpx.HTTPError, ValueError, KeyError) as error:
        raise BasemapUnavailable(f"basemap {source.url}: {error}") from error
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_day[item["properties"]["datetime"][:10]].append(item)
    west, south, east, north = bbox
    window = box(west, south, east, north)
    covering = {
        d: scenes
        for d, scenes in by_day.items()
        if unary_union([shape(s["geometry"]) for s in scenes]).covers(window)
    }
    if not covering:
        raise BasemapUnavailable(
            f"basemap {source.url}: no clear day in the last year covers the window"
        )

    def rank(d: str) -> tuple[bool, float, str]:
        props = [s["properties"] for s in covering[d]]
        return (
            max(p["eo:cloud_cover"] for p in props) >= 1,
            -min(p.get("view:sun_elevation", 0.0) for p in props),
            d,
        )

    if day in covering:
        chosen = day
    else:
        checked = []
        for d in sorted(covering, key=rank)[:_DAYS_CHECKED]:
            checked.append((_cloud_share(covering[d], bbox, timeout_s), d))
            if checked[-1][0] < _CLEAR_SHARE:
                break
        chosen = min(checked, key=lambda c: c[0])[1]
    return sorted(covering[chosen], key=lambda s: s["properties"]["eo:cloud_cover"])


def _cloud_share(
    scenes: list[dict[str, Any]], bbox: Sequence[float], timeout_s: int
) -> float:
    """The share of the window (``bbox``, CRS84) the scenes classify as cloud
    or cloud shadow; 0 when they carry no classification."""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, WindowError, from_bounds

    cloudy = seen = 0
    try:
        with rasterio.Env(**_gdal_env(timeout_s)):
            for scene in scenes:
                if "scl" not in scene["assets"]:
                    continue
                with rasterio.open(scene["assets"]["scl"]["href"]) as src:
                    bounds = transform_bounds("EPSG:4326", src.crs, *bbox)
                    try:
                        window = from_bounds(*bounds, transform=src.transform)
                        window = window.intersection(
                            Window(0, 0, src.width, src.height)
                        )
                    except WindowError:  # this scene misses the window
                        continue
                    classes = src.read(1, window=window)
                seen += int(np.count_nonzero(classes))  # 0: no data
                cloudy += int(np.isin(classes, _CLOUD_CLASSES).sum())
    except rasterio.errors.RasterioError as error:
        raise BasemapUnavailable(f"scene classification: {error}") from error
    return cloudy / seen if seen else 0.0


def _fetch(
    source: BasemapSource,
    paths: Sequence[str],
    extent: Sequence[float],
    crs: str,
    zoom: int,
    timeout_s: int,
) -> np.ndarray:
    """The pixels of ``paths`` over ``extent``, warped into ``crs`` (bilinear,
    as contextily warps tiles) at the tile level's ground resolution; a later
    path fills only what the earlier ones left empty."""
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
    rgb = np.zeros((3, height, width), dtype=np.uint8)
    try:
        with rasterio.Env(**_gdal_env(timeout_s)):
            for path in paths:
                with rasterio.open(path) as src:
                    bands = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
                    with WarpedVRT(
                        src,
                        crs=crs,
                        transform=from_bounds(*extent, width, height),
                        width=width,
                        height=height,
                        resampling=Resampling.bilinear,
                    ) as vrt:
                        part = np.asarray(vrt.read(indexes=bands), dtype=np.uint8)
                empty = ~rgb.any(axis=0)
                rgb[:, empty] = part[:, empty]
        return rgb
    except rasterio.errors.RasterioError as error:
        raise BasemapUnavailable(f"basemap {source.url}: {error}") from error


def _gdal_env(timeout_s: int) -> dict[str, str]:
    """GDAL's settings for reading the imagery over HTTP."""
    return {
        "GDAL_ENABLE_WMS_CACHE": "NO",
        "GDAL_HTTP_TIMEOUT": str(timeout_s),
        "GDAL_HTTP_CONNECTTIMEOUT": str(min(_CONNECT_TIMEOUT_S, timeout_s)),
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
        # a COG's directory is never listed (an S3 prefix holds thousands)
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    }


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
