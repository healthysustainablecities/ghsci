"""Urban heat's imagery from the real scenes: its seconds, its bytes and its squares.

    heat_probe.py REGION [--year 2025] [--res 40|20|10] [--store DIR] [--out FILE.npz]

``REGION`` is a city of ``tests/fixtures/legacy_ee`` (``lp``, ``tll``, ...) or a file
GeoPandas reads. The season and both scene lists are the two hot-season layer loaders'
own. The composites are built from those loaders' parts: at ``--res 40`` as the layer
loaders build them, at ``--res 20`` the same read one stored level finer
(the classification's own pixels), at ``--res 10`` Sentinel-2 as it was built before it
read the averages (a 10 m grid, short-wave infrared warped). Each is then averaged over
the 1 km squares, land only, by the loader's own functions.

Prints one JSON line: the seconds of each step, the blocks downloaded by asset, their
megabytes on the wire and in the store, and the ``.npz`` of the squares. ``--store`` is
a block store to read and fill (default: an empty one, deleted after).

A script, not a test: it reads a season of scenes. ``test_urban_heat_40m_live.py`` calls
its functions for the proofs of the design of 2026-11-13.
"""

from __future__ import annotations

import argparse
import collections
import json
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from rasterio.warp import transform_bounds

from ghsci.imagery import composite, landsat, planetary, read, sentinel2
from ghsci.imagery.grid import Grid
from ghsci.imagery.layers import Layer
from ghsci.imagery.scl import SCL_EXCLUDED
from ghsci.imagery.stac import item_crs
from ghsci.loaders.builtins.hot_season import (
    _SCL_WATER,
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
)
from ghsci.loaders.builtins.urban_heat import _block_mean, _land, _land_pixels
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.spatial.geo import reproject_many
from tests._support import sentinel2 as s2
from tests.perf.composite_probe import Recorded, _region, _wire_bytes

PAIRS = [("nir", "red"), ("swir16", "nir")]
MASKED = SCL_EXCLUDED | {_SCL_WATER}
#: The keys of ``squares``: Sentinel-2's two, then Landsat's two and the land share.
PAIRS_KEYS = ("ndvi_hot", "ndbi")
SQUARE_KEYS = (*PAIRS_KEYS, "lst_c", "albedo", "heat_land_share")


def scenes(region: Any, year: int) -> dict[str, Any]:
    """The hot season that has ended and its two scene lists, as the two layer loaders
    find them."""
    upstreams = {
        "region": s2.upstream(
            "region", [s2.feature("region", "project_region", region)]
        )
    }
    found: dict[str, Any] = {}
    for role, loader in s2.hot_season_loaders().items():
        params = loader.resolve_runtime_params(
            {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": year},
            upstreams,
        )
        p = loader.PARAMS.model_validate(params)
        source = loader._source(p, date.today())
        found[loader.SENSOR] = loader._items(p, source.metadata["scene_ids"])
        season = source.metadata["season"]
        found["hot_season"] = [season["start"], season["end"]]
    return found


def sentinel2_composite(
    items: list[dict[str, Any]],
    bounds: tuple[float, float, float, float],
    res: float,
    out: Path,
    blocks: Any,
) -> None:
    """NDVI and NDBI over the season: at 40 m the loader's build, at 20 m the same from
    the finer stored level, at 10 m its build before it read the averages each file
    keeps."""
    if res > 10.0:
        grid = sentinel2.covering_grid(items, bounds, res)
        reader = sentinel2.index_pass_on_tiles(grid, PAIRS, MASKED, blocks=blocks)
    else:
        crs = collections.Counter(item_crs(i) for i in items).most_common(1)[0][0]
        grid = Grid.covering(crs, transform_bounds("EPSG:4326", crs, *bounds), res)
        reader = sentinel2.index_pass(grid, PAIRS, MASKED, blocks=blocks)
    composite.build_composite(
        sentinel2.passes(items),
        grid,
        reader,
        out,
        layers=2,
        reads=sentinel2.MAX_READS,
    )


def landsat_composite(
    items: list[dict[str, Any]],
    bounds: tuple[float, float, float, float],
    out: Path,
    blocks: Any,
) -> None:
    """Land surface temperature and albedo over the season, as the loader builds them."""
    grid = landsat.covering_grid(items, bounds)
    composite.build_composite(
        items, grid, landsat.scene_reader(grid, blocks=blocks), out, layers=2
    )


def lattice_of(region: Any, scale_m: float = 1000.0) -> Grid:
    """The loader's squares over ``region``: in its own UTM zone."""
    crs = resolve_metric_crs(region, None)
    return Grid.covering(
        crs, transform_bounds("EPSG:4326", crs, *region.bounds), scale_m
    )


def squares(region: Any, sentinel2_tif: Path, landsat_tif: Path) -> dict[str, Any]:
    """Each layer on the loader's squares, from land pixels alone, and ``in_region``:
    the squares that touch the region."""
    lattice = lattice_of(region)
    crs = lattice.crs
    sentinel2_layer = Layer(
        meta={"path": str(sentinel2_tif), "bands": S2HotSeasonLoader.BANDS}
    )
    landsat_layer = Layer(
        meta={"path": str(landsat_tif), "bands": LandsatHotSeasonLoader.BANDS}
    )
    land = _land(sentinel2_layer)
    ndvi, ndbi = (
        _block_mean(band, sentinel2_layer.profile, lattice)
        for band in _land_pixels(sentinel2_layer, ("ndvi", "ndbi"), land)
    )
    lst, albedo = (
        _block_mean(band, landsat_layer.profile, lattice)
        for band in _land_pixels(landsat_layer, ("lst_c", "albedo"), land)
    )
    [outline] = reproject_many([region], src_crs="EPSG:4326", dst_crs=crs)
    touching = shapely.intersects(np.array(lattice.squares(), dtype=object), outline)
    return {
        "ndvi_hot": ndvi,
        "ndbi": ndbi,
        "lst_c": lst,
        "albedo": albedo,
        "heat_land_share": _block_mean(*land, lattice),
        "in_region": touching.reshape(lattice.shape),
    }


def by_asset(keys: set[str]) -> dict[str, int]:
    """How many of the block ``keys`` each asset has: ``B04``, ``SCL``, ``ST_B10``."""
    names = (Path(key.split("|")[0]).name for key in keys)
    counted = collections.Counter(n.split("_T1_")[-1].split(".")[0] for n in names)
    return dict(sorted(counted.items()))


def _signed(key: str) -> str:
    """``key`` with its file's address signed, where the file is Planetary Computer's."""
    href, rest = key.split("|", 1)
    if "blob.core.windows.net" in href:
        href = planetary.signed(href)
    return f"{href}|{rest}"


def run(region: Any, year: int, res: float, store: Path | None) -> dict[str, Any]:
    found = scenes(region, year)
    keys: set[str] = set()
    seconds: dict[str, float] = {}

    def timed(step: str, began: float) -> None:
        seconds[step] = round(time.perf_counter() - began, 1)

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        context = s2.context(folder / "run", cache_dir=store or folder / "cache")
        with read.block_store(context) as kept:
            blocks = Recorded(kept, keys)
            began = time.perf_counter()
            landsat_composite(
                found["landsat"], region.bounds, folder / "landsat.tif", blocks
            )
            timed("landsat", began)
            began = time.perf_counter()
            sentinel2_composite(
                found["sentinel2"],
                region.bounds,
                res,
                folder / "sentinel2.tif",
                blocks,
            )
            timed("sentinel2", began)
        began = time.perf_counter()
        values = squares(region, folder / "sentinel2.tif", folder / "landsat.tif")
        timed("squares", began)
        kept_bytes = sum(
            f.stat().st_size for f in context.cache_dir.rglob("blocks.sqlite*")
        )
    return {
        "hot_season": found["hot_season"],
        "landsat_scenes": len(found["landsat"]),
        "sentinel2_scenes": len(found["sentinel2"]),
        "seconds": seconds | {"all": round(sum(seconds.values()), 1)},
        "blocks_downloaded": by_asset(keys),
        "wire_mb": round(_wire_bytes({_signed(key) for key in keys}) / 1e6, 1),
        "store_mb": round(kept_bytes / 1e6, 1),
        "values": values,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("region")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--res", type=float, default=40.0, choices=[40.0, 20.0, 10.0])
    parser.add_argument("--store", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = run(_region(args.region), args.year, args.res, args.store)
    name = f"heat_{Path(args.region).stem}_{args.res:g}m.npz"
    out = args.out or Path(tempfile.gettempdir()) / name
    np.savez(out, **result.pop("values"))
    print(
        json.dumps(
            {"region": args.region, "res": args.res} | result | {"npz": str(out)}
        )
    )


if __name__ == "__main__":
    main()
