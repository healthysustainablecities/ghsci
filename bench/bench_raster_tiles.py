# ruff: noqa: T201
"""How many map views a second one API process serves from raster value tiles,
and how the rest of the API answers meanwhile (ADR 0027, "Load").

Builds a synthetic project in a temp data dir: a 1175 x 1175 grid of 100 m
Mollweide cells (1.38M, the largest grid production has seen) written as the
pipeline writes it (float32 COG, 256 px blocks, DEFLATE + PREDICTOR=3), once
with the ``mean`` rule (one band) and once ``weighted`` (three bands), with a
round city mask of NaN around it. Then it starts ONE uvicorn process of the
real app (``create_app_from_deployment``, auth disabled, as the release smoke
runs it) and, for each N in ``--users``, runs N simulated users for
``--seconds``:

  view   — one viewport of 1280 x 800 px: its tiles, fetched 6 at a time as a
           browser does over HTTP/1.1. A user opens a fresh layer (its TileJSON),
           then views z10 -> z11 -> z12 -> z13 at a random centre in the city,
           and repeats with the next layer. Every layer is a new hard link of
           the mean or weighted file under a new key, so every tile is a cold
           render (no tile cache hit), the worst case.
  other  — one more client, on its own thread, calls ``GET /api/v1/projects``
           every 100 ms; its latency p50 and max is the "rest of the API stays
           responsive" number.

Prints one JSON line per N, and a table. Nothing is kept: the data dir is
deleted and the server stopped on exit.

Usage (venv python):
  python bench/bench_raster_tiles.py [--users 0,5,10,25] [--seconds 30]
                                     [--port 8765]

``--users 0`` is the baseline: the other call alone, on an idle server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import Affine

REPO = Path(__file__).resolve().parent.parent
MOLLWEIDE = "ESRI:54009"
SIDE = 1175
CELL = 100.0
CENTRE = (12.5, 41.9)  # lon, lat: a Rome-sized city, synthetic values
HALF = 20037508.342789244
VIEWPORT = (1280, 800)
ZOOMS = (10, 11, 12, 13)
PER_USER = 6  # a browser's connections per host over HTTP/1.1


def _grids(rasters: Path) -> dict[str, Path]:
    """The mean and weighted COGs, written as ``orchestration/rasters.py`` does."""
    x, y = Transformer.from_crs("EPSG:4326", MOLLWEIDE, always_xy=True).transform(
        *CENTRE
    )
    west, north = round(x - SIDE * CELL / 2, -2), round(y + SIDE * CELL / 2, -2)
    transform = Affine(CELL, 0.0, west, 0.0, -CELL, north)
    rng = np.random.default_rng(0)
    rows, cols = np.mgrid[0:SIDE, 0:SIDE].astype(np.float32)
    radius = np.hypot(rows - SIDE / 2, cols - SIDE / 2) / (SIDE / 2)
    value = (np.sin(rows / 40) + np.cos(cols / 55) + rng.random((SIDE, SIDE))) * 100
    value = np.where(radius <= 1.0, value, np.nan).astype(np.float32)
    people = np.where(
        rng.random((SIDE, SIDE)) < 0.3, 0.0, rng.gamma(2, 40, value.shape)
    )
    weight = np.where(np.isfinite(value), people, np.nan).astype(np.float32)
    bands = {
        "mean": [value],
        "weighted": [(value * weight).astype(np.float32), weight, value],
    }
    rasters.mkdir(parents=True)
    paths = {}
    for rule, data in bands.items():
        path = rasters / f"{rule}.src"
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=SIDE,
            height=SIDE,
            count=len(data),
            dtype="float32",
            crs=MOLLWEIDE,
            transform=transform,
            nodata=np.nan,
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
            predictor=3,
        ) as dst:
            for i, band in enumerate(data, start=1):
                dst.write(band, i)
            dst.update_tags(GHSCI_RULE=rule)
        paths[rule] = path
    return paths


def _city_box() -> tuple[float, float, float, float]:
    """The inner half of the city in Web Mercator metres: view centres land here."""
    lon, lat = CENTRE
    to_merc = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    cx, cy = to_merc.transform(lon, lat)
    half = SIDE * CELL / 4 / math.cos(math.radians(lat))
    return cx - half, cy - half, cx + half, cy + half


def _viewport_tiles(z: int, mx: float, my: float) -> list[tuple[int, int]]:
    res = 2 * HALF / (256 * 2**z)
    px, py = (mx + HALF) / res, (HALF - my) / res
    w, h = VIEWPORT
    xs = range(int((px - w / 2) // 256), int((px + w / 2) // 256) + 1)
    ys = range(int((py - h / 2) // 256), int((py + h / 2) // 256) + 1)
    return [(x, y) for x in xs for y in ys]


class Stats:
    def __init__(self) -> None:
        self.views = 0
        self.tiles = 0
        self.errors = 0  # the users' event loop only
        self.other_errors = 0  # the other client's thread only
        self.empty = 0
        self.other_ms: list[float] = []


async def _user(
    client: httpx.AsyncClient,
    project: str,
    sources: dict[str, Path],
    rasters: Path,
    stop: float,
    stats: Stats,
    rng: random.Random,
) -> None:
    box = _city_box()
    gate = asyncio.Semaphore(PER_USER)

    async def get(url: str) -> httpx.Response:
        async with gate:
            response = await client.get(url)
        if response.status_code == 204:
            stats.empty += 1
        elif response.status_code != 200:
            stats.errors += 1
        return response

    while time.monotonic() < stop:
        key = uuid.uuid4().hex * 2  # a fresh 64-hex key: a cold layer
        os.link(sources[rng.choice(["mean", "weighted"])], rasters / f"{key}.tif")
        base = f"/api/v1/projects/{project}/rasters/{key}"
        await get(f"{base}.json")
        for z in ZOOMS:
            if time.monotonic() >= stop:
                return
            mx, my = rng.uniform(box[0], box[2]), rng.uniform(box[1], box[3])
            tiles = _viewport_tiles(z, mx, my)
            await asyncio.gather(*(get(f"{base}/{z}/{x}/{y}.png") for x, y in tiles))
            stats.views += 1
            stats.tiles += len(tiles)


def _other(url: str, stop: float, stats: Stats) -> None:
    """On its own thread and connection, so the users' load on this client's event
    loop does not count as server latency."""
    with httpx.Client(base_url=url, timeout=120) as client:
        while time.monotonic() < stop:
            t0 = time.perf_counter()
            response = client.get("/api/v1/projects")
            stats.other_ms.append((time.perf_counter() - t0) * 1000)
            if response.status_code != 200:
                stats.other_errors += 1
            time.sleep(0.1)


async def _run(
    url: str, users: int, seconds: float, sources: dict[str, Path], artifacts: Path
) -> dict[str, float | int]:
    project = str(uuid.uuid4())  # disabled auth: no project row is consulted
    stats = Stats()
    limits = httpx.Limits(max_connections=max(users * PER_USER, 1))
    async with httpx.AsyncClient(base_url=url, limits=limits, timeout=120) as client:
        mine = artifacts / project / "rasters"
        mine.mkdir(parents=True)
        t0 = time.monotonic()
        stop = t0 + seconds
        await asyncio.gather(
            asyncio.to_thread(_other, url, stop, stats),
            *(
                _user(client, project, sources, mine, stop, stats, random.Random(i))  # noqa: S311
                for i in range(users)
            ),
        )
        elapsed = time.monotonic() - t0
    other = stats.other_ms or [math.nan]  # a run too short for one call
    return {
        "users": users,
        "seconds": round(elapsed, 1),
        "views": stats.views,
        "views_per_s": round(stats.views / elapsed, 2),
        "tiles_per_s": round(stats.tiles / elapsed, 1),
        "empty_tiles": stats.empty,
        "other_p50_ms": round(statistics.median(other), 1),
        "other_max_ms": round(max(other), 1),
        "other_calls": len(stats.other_ms),
        "errors": stats.errors + stats.other_errors,
    }


def _serve(data: Path, port: int) -> subprocess.Popen[bytes]:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(data),
        "GHSCI_STORAGE__DATA_DIR": str(data / "data"),
        "GHSCI_STORAGE__UPLOADS_DIR": str(data / "uploads"),
        "GHSCI_STORAGE__REFERENCE_DIR": str(data / "reference"),
        "GHSCI_CACHE__DIR": str(data / "cache"),
        "GHSCI_LINEAGE__FILE_PATH": str(data / "lineage"),
        "GHSCI_AUTH__SENTINEL_PATH": str(data / ".auth-enforced"),
        "GHSCI_SERVER__SERVE_FRONTEND": "false",
    }
    server = subprocess.Popen(
        [
            str(Path(sys.executable).with_name("uvicorn")),
            "ghsci.api:create_app_from_deployment",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=data,
        env=env,
        stdout=(data / "uvicorn.log").open("wb"),
        stderr=subprocess.STDOUT,
    )
    for _ in range(120):
        if server.poll() is not None:
            sys.exit((data / "uvicorn.log").read_text())
        try:
            if httpx.get(f"http://127.0.0.1:{port}/api/v1/health").status_code == 200:
                return server
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    server.terminate()
    sys.exit("server did not start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--users", default="0,5,10,25")
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="bench-raster-") as scratch:
        root = Path(scratch)
        artifacts = root / "data" / "artifacts"
        sources = _grids(artifacts / "_sources")
        server = _serve(root, args.port)
        try:
            rows = []
            for users in (int(n) for n in args.users.split(",")):
                row = asyncio.run(
                    _run(
                        f"http://127.0.0.1:{args.port}",
                        users,
                        args.seconds,
                        sources,
                        artifacts,
                    )
                )
                rows.append(row)
                print(json.dumps(row), flush=True)
        finally:
            server.terminate()
            server.wait(30)
    print("\nusers  views/s  tiles/s  other p50 ms  other max ms  errors")
    for r in rows:
        print(
            f"{r['users']:>5}  {r['views_per_s']:>7}  {r['tiles_per_s']:>7}  "
            f"{r['other_p50_ms']:>12}  {r['other_max_ms']:>12}  {r['errors']:>6}"
        )


if __name__ == "__main__":
    main()
