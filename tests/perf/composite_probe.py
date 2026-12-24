"""One composite from the real scenes: its digest, its seconds and its bytes on the wire.

    composite_probe.py green REGION [--res 40] [--year 2025]

``REGION`` is a city of ``tests/fixtures/legacy_ee`` (``lp``, ``tll``, ...) or a file
GeoPandas reads. Prints one JSON line: a cold run of the loader's own composite
(``reviewed``).

A script, not a test: it reads a year of scenes. Run against an earlier checkout
(``PYTHONPATH=<checkout>/src:.``), two digests can be compared; before
``ghsci.imagery.grid`` and ``ghsci.imagery.scl`` existed, ``Grid`` was imported from
``read`` and ``SCL_EXCLUDED`` from ``composite``. On a checkout that
warps the scene classification, ``wire_mb`` leaves those bytes out: the block store
never saw them.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import hashlib
import json
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import geopandas as gpd
import rasterio

from ghsci.imagery import composite, read
from ghsci.imagery.stac import gdal_env
from tests._support import sentinel2 as s2

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"


def _region(name: str) -> Any:
    fixture = FIXTURES / f"{name}_inputs.gpkg"
    frame = (
        gpd.read_file(fixture, layer="region")
        if fixture.is_file()
        else gpd.read_file(name)
    )
    return frame.to_crs(4326).geometry.union_all()


def _digest(path: Path) -> tuple[str, list[int]]:
    with rasterio.open(path) as src:
        return hashlib.sha256(src.read().tobytes()).hexdigest(), [src.width, src.height]


def _wire_bytes(keys: set[str]) -> int:
    """The compressed size of every block kept, as each file records it."""
    by_file: dict[tuple[str, int | None], list[tuple[int, int]]] = (
        collections.defaultdict(list)
    )
    for key in keys:
        href, *numbers = key.split("|")
        *level, row, col = (int(n) for n in numbers)
        by_file[href, level[0] if level else None].append((row, col))

    def size(found: tuple[tuple[str, int | None], list[tuple[int, int]]]) -> int:
        (href, level), blocks = found
        options = {} if level is None else {"overview_level": level}
        with rasterio.Env(**gdal_env(120)), rasterio.open(href, **options) as src:
            height, width = src.block_shapes[0]
            return sum(
                int(
                    src.get_tag_item(
                        f"BLOCK_SIZE_{col // width}_{row // height}", "TIFF", bidx=1
                    )
                )
                for row, col in blocks
            )

    with cf.ThreadPoolExecutor(16) as pool:
        return sum(pool.map(size, by_file.items()))


class Recorded:
    """A block store that adds to ``keys`` every block it is given: one downloaded."""

    def __init__(self, kept: Any, keys: set[str]) -> None:
        self.kept, self.keys = kept, keys

    def get(self, key: str) -> bytes | None:
        return self.kept.get(key)

    def set(self, key: str, value: bytes, timeout: int | None = None) -> bool:
        self.keys.add(key)
        return bool(self.kept.set(key, value, timeout))


def green(region: Any, res: float, year: int) -> dict[str, Any]:
    keys: set[str] = set()
    seconds: list[float] = []
    store, build = read.block_store, composite.build_composite

    @contextmanager
    def recording(ctx: Any) -> Any:
        with store(ctx) as kept:
            yield Recorded(kept, keys)

    def timed(*args: Any, **kwargs: Any) -> int:
        start = time.perf_counter()
        try:
            return build(*args, **kwargs)
        finally:
            seconds.append(time.perf_counter() - start)

    read.block_store, composite.build_composite = recording, timed
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        upstreams = {
            "region": s2.upstream(
                "region", [s2.feature("region", "project_region", region)]
            ),
            "open_space": s2.upstream("open_space", []),
            "raster_grid": s2.upstream("raster_grid", []),
        }
        batch = s2.run_green(
            folder / "run",
            upstreams,
            cache_dir=folder / "cache",
            resolution_m=res,
            year=year,
        )
        sha256, grid = _digest(next(folder.rglob("ndvi.tif")))
        # what the blocks take on disk, where they are kept as pixels
        kept = sum(f.stat().st_size for f in folder.rglob("blocks.sqlite*"))
    return {
        "scenes": batch.details_json["scenes_found"],
        "grid": grid,
        "seconds": round(seconds[0], 1),
        "blocks": len(keys),
        "wire_mb": round(_wire_bytes(keys) / 1e6, 1),
        "store_mb": round(kept / 1e6, 1),
        "sha256": sha256,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["green"])
    parser.add_argument("region")
    parser.add_argument("--res", type=float, default=40.0)
    parser.add_argument("--year", type=int, default=2025)
    args = parser.parse_args()
    region = _region(args.region)
    result = green(region, args.res, args.year)
    print(
        json.dumps({"mode": args.mode, "region": args.region, "res": args.res} | result)
    )


if __name__ == "__main__":
    main()
