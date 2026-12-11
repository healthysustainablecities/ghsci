"""Two synthetic Sentinel-2 L2A scenes over a 400 m square, a fake STAC search and a
fake Earth Engine, for the tests of the imagery loaders (the layer loaders and the
loaders that measure their layers).

Scene A is clear: the west half has NDVI 2/3, the east half 0. Scene B has cloud
over the west half and NDVI 1/3 in the east half. So the composite is 2/3 in the
west (one observation per pixel) and 1/6 in the east (two). Their NDBI comes to -1/4 in
the west and 1/10 in the east.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import geopandas as gpd
import httpx
import numpy as np
import rasterio
import shapely.wkb
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureRow

CRS = "EPSG:32632"
WEST, NORTH, SIZE = 500_000.0, 5_000_400.0, 40  # 400 m square at 10 m
SCALE, OFFSET = 1e-4, -0.1  # Collection 1 reflectance


def utm_box(x0: float, x1: float) -> Any:
    """The square's full height from ``x0`` to ``x1`` metres east of its west
    edge, in EPSG:4326."""
    utm = box(WEST + x0, NORTH - 400, WEST + x1, NORTH)
    return gpd.GeoSeries([utm], crs=CRS).to_crs(4326).iloc[0]


def inside_square(grid: Any) -> np.ndarray:
    """The pixels of ``grid`` (a ``ghsci.imagery.grid.Grid``) whose centre is in the
    square."""
    from pyproj import Transformer

    x, y = Transformer.from_crs(grid.crs, CRS, always_xy=True).transform(
        *np.meshgrid(
            grid.west + (np.arange(grid.width) + 0.5) * grid.res,
            grid.north - (np.arange(grid.height) + 0.5) * grid.res,
        )
    )
    return (x > WEST) & (x < WEST + 400) & (y > NORTH - 400) & (y < NORTH)


def zone33_corner() -> tuple[float, float]:
    """The top-left corner, in EPSG:32633, of a 600 m tile that holds the square with
    100 m to spare: a tile of the next UTM zone, as a pass near a zone's edge has."""
    square = gpd.GeoSeries([box(WEST, NORTH - 400, WEST + 400, NORTH)], crs=CRS)
    west, _, _, north = square.to_crs(32633).total_bounds
    return (
        float(np.floor(west / 20) * 20 - 100),
        float(np.ceil(north / 20) * 20 + 100),
    )


def _tif(
    path: Path,
    pixels: np.ndarray,
    res: float = 10,
    *,
    west: float = WEST,
    north: float = NORTH,
    crs: str = CRS,
    copies: Sequence[int] = (),
) -> str:
    """``pixels`` as a GeoTIFF; with ``copies``, its averages over that many pixels each
    way too, said to be averages, as Earth Search writes a band."""
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=pixels.shape[1],
        height=pixels.shape[0],
        count=1,
        dtype=pixels.dtype,
        crs=crs,
        transform=from_origin(west, north, res, res),
    ) as dst:
        dst.write(pixels, 1)
        if copies:
            dst.build_overviews(list(copies), Resampling.average)
            dst.update_tags(OVR_RESAMPLING_ALG="AVERAGE")
    return str(path)


class Blocks:
    """A ``ghsci.caching.Cache`` of blocks."""

    def __init__(self) -> None:
        self.kept: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.kept.get(key)

    def set(self, key: str, value: bytes, timeout: int | None = None) -> bool:
        self.kept[key] = value
        return True


def averaged_band(path: Path, size: int = 512, *, declared: bool = True) -> str:
    """A 10 m band of ``size`` square pixels in 256 px blocks, with 20 m and 40 m
    average copies in 64 px blocks, said to be averages when ``declared``. Pixel
    ``(row, col)`` holds ``16 * (1 + (7 * row + 3 * col) % 4000)``: both copies are
    whole numbers, and no pixel is 0."""
    row, col = np.indices((size, size))
    pixels = (16 * (1 + (7 * row + 3 * col) % 4000)).astype(np.uint16)
    with (
        rasterio.Env(GDAL_TIFF_OVR_BLOCKSIZE=64),
        rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=size,
            height=size,
            count=1,
            dtype="uint16",
            crs=CRS,
            transform=from_origin(WEST, NORTH, 10, 10),
            nodata=0,
            tiled=True,
            blockxsize=256,
            blockysize=256,
        ) as dst,
    ):
        dst.write(pixels, 1)
        dst.build_overviews([2, 4], Resampling.average)
        if declared:
            dst.update_tags(OVR_RESAMPLING_ALG="AVERAGE")
    return str(path)


def blank(href: str) -> None:
    """Zeros in band 1 of ``href`` and in whatever smaller copies it has."""
    with rasterio.open(href, "r+") as dst:
        dst.write(np.zeros(dst.shape, dst.dtypes[0]), 1)
        if dst.overviews(1):
            dst.build_overviews(dst.overviews(1), Resampling.average)


def _dn(reflectance: np.ndarray) -> np.ndarray:
    return np.round((reflectance - OFFSET) / SCALE).astype(np.uint16)


def _item(
    tmp: Path,
    name: str,
    scl: np.ndarray,
    nir: np.ndarray,
    red: np.ndarray,
    swir16: np.ndarray,
    *,
    west: float = WEST,
    north: float = NORTH,
    crs: str = CRS,
) -> dict[str, Any]:
    """A scene as Earth Search holds it. All four arrays are per 10 m pixel; the
    classification and short-wave infrared are kept at 20 m (``[::2, ::2]``: give values
    constant over each 20 m pixel), and every band with its average copies down to
    40 m."""

    def asset(
        key: str, pixels: np.ndarray, res: int, copies: Sequence[int] = ()
    ) -> dict[str, Any]:
        href = _tif(
            tmp / f"{name}_{key}.tif",
            pixels,
            res,
            west=west,
            north=north,
            crs=crs,
            copies=copies,
        )
        return {
            "href": href,
            "proj:transform": [res, 0, west, 0, -res, north],
            "proj:shape": list(pixels.shape),
        }

    band = {"raster:bands": [{"scale": SCALE, "offset": OFFSET}]}
    return {
        "id": name,
        "properties": {
            "proj:code": crs,
            "eo:cloud_cover": 10.0,
            "datetime": "2025-06-01T10:00:00Z",
            "s2:product_uri": product_uri(name),
        },
        "assets": {
            "scl": asset("scl", scl[::2, ::2].astype(np.uint8), 20),
            "nir": asset("nir", _dn(nir), 10, (2, 4)) | band,
            "red": asset("red", _dn(red), 10, (2, 4)) | band,
            "swir16": asset("swir16", _dn(swir16)[::2, ::2], 20, (2,)) | band,
        },
    }


def clear_strip(
    tmp: Path, name: str, west: int, east: int, nir: float
) -> dict[str, Any]:
    """A tile clear from 10 m column ``west`` to ``east`` of the square, cloud
    elsewhere, in one datatake. NDVI is ``(nir - 0.1) / (nir + 0.1)``."""
    scl = np.full((SIZE, SIZE), 9)
    scl[:, west:east] = 4
    full = np.ones((SIZE, SIZE))
    item = _item(tmp, name, scl, nir * full, 0.1 * full, full)
    item["properties"]["s2:datatake_id"] = "take"
    return item


def product_uri(name: str) -> str:
    return f"S2A_MSIL2A_20250601T100000_N0511_R022_T32TQM_{name}.SAFE"


def classi(west_flagged: bool) -> bytes:
    """A 60 m ``MSK_CLASSI_B00.jp2`` of the square: opaque, cirrus and snow bands; cloud
    over its west half when ``west_flagged``. 60 m pixels straddle the 200 m line, so
    the last flagged column ends at 180 m."""
    size = 7  # 420 m
    opaque, cirrus = np.zeros((2, size, size), np.uint8)
    if west_flagged:
        opaque[:, :2] = 1  # 0-120 m
        cirrus[:, 2] = 1  # 120-180 m
    with rasterio.MemoryFile() as memory:
        with memory.open(
            driver="JP2OpenJPEG",
            width=size,
            height=size,
            count=3,
            dtype="uint8",
            crs=CRS,
            transform=from_origin(WEST, NORTH, 60, 60),
            QUALITY=100,
            REVERSIBLE=True,
        ) as dst:
            dst.write(np.stack([opaque, cirrus, np.zeros_like(opaque)]))
        return bytes(memory.read())


def classi_key(name: str) -> str:
    """Where the public bucket holds a scene's ``MSK_CLASSI``."""
    granule = "GRANULE/L2A_T32TQM/QI_DATA/MSK_CLASSI_B00.jp2"
    return f"L2/tiles/32/T/QM/{product_uri(name)}/{granule}"


def fake_bucket(objects: dict[str, bytes]) -> Any:
    """``httpx.get`` against the public bucket holding ``objects`` by key."""

    def get(url: str, *, timeout: float, params: Any = None) -> httpx.Response:
        request = httpx.Request("GET", url)
        if params is None:
            key = url.split("gcp-public-data-sentinel-2/")[1]
            return httpx.Response(200, content=objects[key], request=request)
        names = [{"name": k} for k in objects if k.startswith(params["prefix"])]
        return httpx.Response(200, json={"items": names}, request=request)

    return get


def scenes(tmp: Path) -> list[dict[str, Any]]:
    """The two scenes as STAC items, out of id order (the loader sorts them)."""
    west = np.zeros((SIZE, SIZE), bool)
    west[:, : SIZE // 2] = True
    full = np.full((SIZE, SIZE), 1.0)
    a = _item(
        tmp,
        "S2A_a",
        np.full((SIZE, SIZE), 4),
        np.where(west, 0.5, 0.2),
        np.where(west, 0.1, 0.2),
        0.3 * full,
    )
    b = _item(tmp, "S2B_b", np.where(west, 9, 4), 0.4 * full, 0.2 * full, 0.4 * full)
    return [b, a]


def cloudy_scene(tmp: Path) -> dict[str, Any]:
    """A scene as a STAC item with cloud over every pixel."""
    full = np.full((SIZE, SIZE), 1.0)
    return _item(
        tmp, "S2C_c", np.full((SIZE, SIZE), 9), 0.4 * full, 0.2 * full, 0.2 * full
    )


def fake_search(
    items: list[dict[str, Any]],
    bodies: list[dict[str, Any]],
    others: dict[str, list[dict[str, Any]]] | None = None,
) -> Any:
    """``httpx.post`` against a STAC API that answers ``items`` in one page, or the
    ``others`` of the collection asked for; a search by ``ids`` answers those it
    holds."""

    def search(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
        bodies.append(json)
        found = (others or {}).get(json["collections"][0], items)
        if "ids" in json:
            found = [item for item in found if item["id"] in json["ids"]]
        return httpx.Response(
            200,
            json={"features": found, "links": []},
            request=httpx.Request("POST", url),
        )

    return search


def feature(slug: str, ref: str, geometry: Any) -> FeatureRow:
    return FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug=slug,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(geometry).hex().upper(),
        name=None,
        source_record_ref=ref,
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )


def upstream(role: str, features: list[FeatureRow]) -> LoaderRunResult:
    return LoaderRunResult(
        loader_cls=type(f"Fake{role}", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role=role,
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": features},
    )


def context(
    tmp_path: Path,
    *,
    cache_dir: Path | None = None,
    cache_catalog_path: Path | None = None,
    **params: Any,
) -> LoaderContext:
    return LoaderContext(
        cache_dir=cache_dir,
        cache_catalog_path=cache_catalog_path,
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params={"year": 2025} | params,
        started_at=datetime.now(UTC),
    )


LANDSAT_SIZE = 14  # 420 m at 30 m
LANDSAT_LST_DN = 48000  # about 39.9 °C
LANDSAT_SR_DN = 14545  # surface reflectance 0.2


def lcz_map(tmp: Path) -> str:
    """The square in zones of 100 m: compact midrise in the west, water in the east."""
    zones = np.zeros((4, 4), np.uint8)
    zones[:, :2], zones[:, 2:] = 2, 17
    return _tif(tmp / "lcz_map.tif", zones, res=100)


#: A WorldPop pixel of 100 people, by the first age of each band: 10 under 5, 20 aged 5
#: to 14, 40 aged 15 to 64 and 30 aged 65 and over.
AGE_PEOPLE = {
    **dict.fromkeys((0, 1), 5.0),
    **dict.fromkeys((5, 10), 10.0),
    **dict.fromkeys(range(15, 65, 5), 4.0),
    **dict.fromkeys(range(65, 95, 5), 5.0),
}


def _west_pixel(dest: Path, value: float) -> None:
    """Two pixels of 0.01 degrees that meet in the middle of the square, ``value`` in
    the west and no value in the east."""
    with rasterio.open(
        dest,
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        nodata=-99999.0,
        transform=from_origin(
            utm_box(200, 400).bounds[0] - 0.01,
            utm_box(0, 200).bounds[3] + 0.005,
            0.01,
            0.01,
        ),
    ) as dst:
        dst.write(np.array([[value, -99999.0]], np.float32), 1)


def worldpop_download(urls: list[str]) -> Any:
    """Stands for the download of a WorldPop file, recording its URL: people in the
    west of the square and none in the east."""

    def download(url: str, dest: Path, *, timeout_s: float) -> None:
        urls.append(url)
        age = re.search(r"_t_(\d\d)_", url)
        if age is None:  # the total population
            assert "_pop_" in url
            _west_pixel(dest, sum(AGE_PEOPLE.values()))
            return
        _west_pixel(dest, AGE_PEOPLE[int(age[1])])

    return download


GRDI_SHDI, GRDI_IMR = 30.0, 60.0


def grdi_copy(tmp: Path, monkeypatch: Any) -> Path:
    """A deployment's GRDI copy: values in the west of the square, none in the east."""
    from ghsci.loaders.builtins import _grdi

    root = tmp / "reference" / "grdi"
    root.mkdir(parents=True)
    layers = {}
    for key, value in (("shdi", GRDI_SHDI), ("imr", GRDI_IMR)):
        name = f"{key}.tif"
        _west_pixel(root / name, value)
        with (root / name).open("rb") as file:
            layers[key] = (name, hashlib.file_digest(file, "sha256").hexdigest())
    monkeypatch.setattr(_grdi, "LAYERS", layers)
    monkeypatch.setattr(_grdi, "directory", lambda: root)
    return root


def static_layers(tmp: Path, monkeypatch: Any) -> list[str]:
    """The zones and the age structure offline, on a deployment with no GRDI copy;
    returns the URLs asked for."""
    from ghsci.imagery import lcz
    from ghsci.loaders.builtins import _age_structure, _grdi

    urls: list[str] = []
    monkeypatch.setattr(lcz, "URL", lcz_map(tmp))
    monkeypatch.setattr(_grdi, "directory", lambda: tmp / "reference" / "grdi")
    monkeypatch.setattr(
        _age_structure, "_download_worldpop_member", worldpop_download(urls)
    )
    return urls


def landsat_scene(
    tmp: Path,
    *,
    qa: np.ndarray | None = None,
    radsat: np.ndarray | None = None,
    thermal: np.ndarray | None = None,
    category: str = "T1",
    west: float = WEST,
    north: float = NORTH,
    crs: str = CRS,
    size: int = LANDSAT_SIZE,
    platform: str = "landsat-9",
) -> dict[str, Any]:
    """A Landsat scene of the square, by default clear, one temperature and one
    reflectance everywhere; its grid on the item, as Planetary Computer gives it."""
    shape = (size, size)
    bands = {
        "qa_pixel": np.zeros(shape, np.uint16) if qa is None else qa,
        "qa_radsat": np.zeros(shape, np.uint16) if radsat is None else radsat,
        "lwir11": np.full(shape, LANDSAT_LST_DN, np.uint16)
        if thermal is None
        else thermal,
        **{
            band: np.full(shape, LANDSAT_SR_DN, np.uint16)
            for band in ("blue", "red", "nir08", "swir16", "swir22")
        },
    }
    scene = f"LC0{platform[-1]}_{category}"
    return {
        "id": scene,
        "properties": {
            "platform": platform,
            "proj:code": crs,
            "proj:transform": [30, 0, west, 0, -30, north],
            "proj:shape": [size, size],
            "landsat:collection_category": category,
            "landsat:correction": "L2SP",
        },
        "assets": {
            band: {
                "href": _tif(
                    tmp / f"{scene}_{band}.tif",
                    pixels.astype(np.uint16),
                    30,
                    west=west,
                    north=north,
                    crs=crs,
                )
            }
            for band, pixels in bands.items()
        },
    }


def chelsa_months(tmp: Path, hottest_first: int) -> str:
    """Twelve months of a world of one temperature each, warmest in the four months
    from ``hottest_first``, and a nodata sea west of 0°; the URL template to read them."""
    for month in range(1, 13):
        warm = (month - hottest_first) % 12 < 4
        pixels = np.full((180, 360), 3100 if warm else 2900, np.int16)
        pixels[:, :180] = -32768
        with rasterio.open(
            tmp / f"tasmax_{month:02d}.tif",
            "w",
            driver="GTiff",
            width=360,
            height=180,
            count=1,
            dtype="int16",
            crs="EPSG:4326",
            transform=from_origin(-180, 90, 1, 1),
            nodata=-32768,
        ) as dst:
            dst.write(pixels, 1)
    return str(tmp / "tasmax_{month:02d}.tif")


# ---- Shared set-ups and the value pins (tests/unit/test_imagery_value_pins.py) ----


def green_setup(tmp_path: Path, monkeypatch: Any) -> dict[str, Any]:
    """The two scenes behind a fake search, and a region, a park and two cells."""
    items = scenes(tmp_path)
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", fake_search(items, bodies))
    region = feature("region", "project_region", utm_box(0, 400))
    park = feature("open_space", "open_space_1", utm_box(50, 150))
    west_cell = feature("grid_cell", "px_0_0", utm_box(0, 200))
    east_cell = feature("grid_cell", "px_0_1", utm_box(200, 400))
    return {
        "items": items,
        "bodies": bodies,
        "upstreams": {
            "region": upstream("region", [region]),
            "open_space": upstream("open_space", [park]),
            "raster_grid": upstream("raster_grid", [west_cell, east_cell]),
        },
        "ids": {
            "region": region.id,
            "park": park.id,
            "west": west_cell.id,
            "east": east_cell.id,
        },
    }


class FakeEarthEngine:
    """Earth Engine as the loaders see it (``ghsci.imagery.green_ee``): a scene list,
    and a composite of the square on the grid asked for, 2/3 in the west half (one
    observation), 1/6 in the east (two), no data outside the region. An Earth Engine
    expression cannot be built without a session, so ``build`` is faked whole."""

    def __init__(self) -> None:
        self.ids = ["S2A_x"]
        self.builds = 0
        self.masks: list[str] = []
        self.bounds: list[tuple[float, ...]] = []
        self.built_ids: list[list[str]] = []

    def scene_ids(
        self, year: int, bounds: tuple[float, ...], max_cloud_pct: float
    ) -> list[str]:
        self.bounds.append(bounds)
        return list(self.ids)

    def images_by_product_id(
        self, year: int, bounds: tuple[float, ...], ids: list[str]
    ) -> list[str]:
        self.bounds.append(bounds)
        return [i for i in ids if i in self.ids]

    def build(
        self,
        year: int,
        bounds: tuple[float, ...],
        scene_ids: list[str],
        region_metric: Any,
        g: Any,
        mask: str,
        dest: Path,
    ) -> None:
        from ghsci.imagery import green_ee

        self.builds += 1
        self.masks.append(mask)
        self.bounds.append(bounds)
        self.built_ids.append(list(scene_ids))
        centres = g.west + (np.arange(g.width) + 0.5) * g.res
        west = np.broadcast_to(centres < WEST + 200, g.shape)
        ndvi = np.where(west, 2 / 3, 1 / 6)
        ndvi = np.where(green_ee.inside(region_metric, g), ndvi, np.nan)
        with rasterio.open(dest, "w", **g.profile(2, "float32", None)) as out:
            out.write(ndvi.astype("float32"), 1)
            out.write(np.where(west, 1, 2).astype("float32"), 2)


def fake_earth_engine(monkeypatch: Any) -> FakeEarthEngine:
    """``FakeEarthEngine`` in place of ``green_ee``'s scene list and build."""
    from ghsci.imagery import green_ee

    fake = FakeEarthEngine()
    monkeypatch.setattr(green_ee, "scene_ids", fake.scene_ids)
    monkeypatch.setattr(green_ee, "images_by_product_id", fake.images_by_product_id)
    monkeypatch.setattr(green_ee, "build", fake.build)
    return fake


class PopulationObservation:
    def __init__(self, feature_id: Any, value: float) -> None:
        self.feature_id, self.attribute_key = feature_id, "population_total"
        self.value_numeric = value


def heat_setup(tmp_path: Path, monkeypatch: Any) -> dict[str, Any]:
    """Sentinel-2 and Landsat scenes, the static layers, a region and two cells."""
    from ghsci.imagery import planetary

    found = {
        "sentinel-2-c1-l2a": scenes(tmp_path),
        "landsat-c2-l2": [landsat_scene(tmp_path)],
    }
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", fake_search([], bodies, found))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    urls = static_layers(tmp_path, monkeypatch)
    region = feature("region", "project_region", utm_box(0, 400))
    west = feature("grid_cell", "px_0_0", utm_box(0, 200))
    east = feature("grid_cell", "px_0_1", utm_box(200, 400))
    raster_grid = upstream("raster_grid", [west, east])
    raster_grid.applied["observations"] = [PopulationObservation(west.id, 80.0)]  # type: ignore[index]
    return {
        "scenes": found,
        "bodies": bodies,
        "urls": urls,
        "upstreams": {
            "region": upstream("region", [region]),
            "raster_grid": raster_grid,
        },
        "region": region.id,
        "west": west.id,
        "east": east.id,
    }


def split(params: dict[str, Any], *models: Any) -> list[dict[str, Any]]:
    """``params`` shared out to the loaders that declare them, one dict per model. A
    parameter none declares is refused, as the loaders refuse it."""
    unknown = set(params) - {name for model in models for name in model.model_fields}
    if unknown:
        raise TypeError(f"no loader takes {sorted(unknown)}")
    return [
        {k: v for k, v in params.items() if k in model.model_fields} for model in models
    ]


def green_context(tmp_path: Path, **params: Any) -> LoaderContext:
    """``context`` with green's own parameters only: ``context`` always adds the
    year, which is the layer's."""
    from ghsci.loaders.builtins.greenness import GreennessLoaderParams

    own = {k: v for k, v in params.items() if k in GreennessLoaderParams.model_fields}
    return context(tmp_path).model_copy(update={"params": own})


def run_green_with_layer(
    tmp_path: Path,
    upstreams: dict[str, Any],
    *,
    cache_dir: Path | None = None,
    **params: Any,
) -> tuple[CuratedWriteBatch, CuratedWriteBatch]:
    """The year's NDVI layer, then green on it: each loader gets its own parameters
    out of ``params``. Returns the two batches, the layer's first."""
    from ghsci.loaders.builtins.greenness import GreennessLoader, GreennessLoaderParams
    from ghsci.loaders.builtins.ndvi_year import NdviYearLoader, NdviYearLoaderParams

    own, of_layer = split(params, GreennessLoaderParams, NdviYearLoaderParams)
    layer = NdviYearLoader().derive(
        ndvi_year_context(
            tmp_path, cache_dir=cache_dir, region=upstreams["region"], **of_layer
        ),
        {"region": upstreams["region"]},
    )
    green = GreennessLoader().derive(
        green_context(tmp_path, **own),
        upstreams | {"ndvi_year": layer_upstream(layer)},
    )
    return layer, green


def run_green(
    tmp_path: Path,
    upstreams: dict[str, Any],
    *,
    cache_dir: Path | None = None,
    **params: Any,
) -> CuratedWriteBatch:
    """Green's observations for ``upstreams``: the one call the pins go through."""
    return run_green_with_layer(tmp_path, upstreams, cache_dir=cache_dir, **params)[1]


def run_heat_with_layers(
    tmp_path: Path,
    upstreams: dict[str, Any],
    *,
    cache_dir: Path | None = None,
    update: dict[str, Any] | None = None,
    **params: Any,
) -> tuple[dict[str, CuratedWriteBatch], CuratedWriteBatch]:
    """The two hot-season layers, then heat on them: each loader gets its own
    parameters out of ``params``, and every context ``update`` (a forced refresh,
    an update mode). Returns the layers' batches by role, and heat's."""
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader, UrbanHeatLoaderParams

    loaders = hot_season_loaders()
    own, *of_layers = split(
        params, UrbanHeatLoaderParams, *(loader.PARAMS for loader in loaders.values())
    )
    layers = {
        role: loader().derive(
            hot_season_context(
                tmp_path, role, cache_dir=cache_dir, **of_layer
            ).model_copy(update=update or {}),
            {"region": upstreams["region"]},
        )
        for (role, loader), of_layer in zip(loaders.items(), of_layers, strict=True)
    }
    heat = UrbanHeatLoader().derive(
        context(tmp_path, cache_dir=cache_dir, **own).model_copy(update=update or {}),
        upstreams | {role: layer_upstream(batch) for role, batch in layers.items()},
    )
    return layers, heat


def run_heat(
    tmp_path: Path, upstreams: dict[str, Any], **params: Any
) -> CuratedWriteBatch:
    """Heat's observations for ``upstreams``: the one call the pins go through."""
    return run_heat_with_layers(tmp_path, upstreams, **params)[1]


def pinned(
    batch: CuratedWriteBatch,
    upstreams: dict[str, Any],
    *,
    layers: Iterable[CuratedWriteBatch] = (),
) -> dict[str, Any]:
    """Everything ``batch`` writes, in a form a file can hold, with the files of the
    ``layers`` it read. Features are named by their ``source_record_ref``: their ids
    are drawn anew on every run."""
    refs = {
        f.id: f.source_record_ref
        for result in upstreams.values()
        for f in result.applied.get("features", [])
    }
    return {
        "observations": dict(
            sorted(
                (
                    f"{refs[o.feature_id]}/{o.attribute_key}",
                    [
                        o.value_numeric if o.value_type == "numeric" else o.value_text,
                        o.unit,
                        o.quality_flag,
                        o.lineage_json,
                    ],
                )
                for o in batch.observations
            )
        ),
        "retired": [list(scope) for scope in batch.retired_observation_scopes],
        "details": batch.details_json,
        # without a cache catalog a folder is named by its key's first 16 characters
        "artifacts": sorted(
            f"{member.member_name}:{a.root_path.name}"
            for written in (batch, *layers)
            for a in written.required_artifacts
            for member in a.members
        ),
    }


# ---- The year's NDVI layer, as green's upstream ----

NDVI_YEAR_TYPE_ID = FeatureTypeId(UUID(int=0x4E445649))


def ndvi_year_context(
    tmp_path: Path,
    *,
    cache_dir: Path | None = None,
    cache_catalog_path: Path | None = None,
    region: LoaderRunResult | None = None,
    **params: Any,
) -> LoaderContext:
    """``context`` for ``NdviYearLoader``: its feature type is a parameter, and the
    method the synthetic scenes are served for (``reviewed``) unless given. With
    ``region``, the parameters are resolved on it, as the runner resolves them."""
    from ghsci.loaders.builtins.ndvi_year import NdviYearLoader

    ctx = context(
        tmp_path,
        cache_dir=cache_dir,
        cache_catalog_path=cache_catalog_path,
        feature_type_id=str(NDVI_YEAR_TYPE_ID),
        **{"method": "reviewed"} | params,
    )
    if region is None:
        return ctx
    resolved = NdviYearLoader.resolve_runtime_params(ctx.params, {"region": region})
    return ctx.model_copy(update={"params": resolved})


def layer_upstream(batch: CuratedWriteBatch) -> LoaderRunResult:
    """A layer loader's result as the loader downstream receives it."""
    (write,) = batch.features
    slug = write.type_slug
    row = feature(slug, slug, box(0, 0, 1, 1)).model_copy(
        update={
            "geometry_wkb_hex": write.geometry_wkb_hex,
            "attributes_json": write.attributes_json,
        }
    )
    return upstream(slug, [row])


def run_ndvi_year(
    tmp_path: Path, upstreams: dict[str, Any], **params: Any
) -> LoaderRunResult:
    from ghsci.loaders.builtins.ndvi_year import NdviYearLoader

    ctx = ndvi_year_context(tmp_path, region=upstreams["region"], **params)
    batch = NdviYearLoader().derive(ctx, upstreams)
    return layer_upstream(batch)


# ---- The two hot-season layers, as heat's upstreams ----

HOT_SEASON_TYPE_IDS = {
    "landsat_hot_season": FeatureTypeId(UUID(int=0x4C414E44)),
    "s2_hot_season": FeatureTypeId(UUID(int=0x53324853)),
}


def hot_season_loaders() -> dict[str, Any]:
    from ghsci.loaders.builtins.hot_season import (
        LandsatHotSeasonLoader,
        S2HotSeasonLoader,
    )

    return {
        "landsat_hot_season": LandsatHotSeasonLoader,
        "s2_hot_season": S2HotSeasonLoader,
    }


def hot_season_context(
    tmp_path: Path,
    role: str,
    *,
    cache_dir: Path | None = None,
    cache_catalog_path: Path | None = None,
    **params: Any,
) -> LoaderContext:
    """``context`` for one hot-season layer loader: its feature type is a parameter."""
    return context(
        tmp_path,
        cache_dir=cache_dir,
        cache_catalog_path=cache_catalog_path,
        feature_type_id=str(HOT_SEASON_TYPE_IDS[role]),
        **params,
    )


def run_hot_season(
    tmp_path: Path, upstreams: dict[str, Any], **params: Any
) -> dict[str, CuratedWriteBatch]:
    """Both hot-season layers, by role, on parameters both take."""
    return {
        role: loader().derive(
            hot_season_context(tmp_path, role, **params),
            {"region": upstreams["region"]},
        )
        for role, loader in hot_season_loaders().items()
    }
