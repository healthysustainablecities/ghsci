"""Build the deterministic e2e tier's grid PMTiles fixture.

The archive is built the way the server builds a baked grid layer
(``ghsci.spatial.pmtiles._build_archive``): one tippecanoe stage per overview
zoom, from cells grouped into that zoom's Web-Mercator blocks (the lowest member
id, averaged values, the union of the members), a native stage from
``PYRAMID_NATIVE_Z``, and tile-join over them coarsest first. Only the inputs
differ: they come from this script, not a project database, so the fixture
needs no pipeline run.

A second archive, ``grid_cell_dynamic.pmtiles``, stands in for the dynamic
tile route (``?indicator=``): the same cells and blocks, carrying every grid
metric the fixture serves, including one the baked archive lacks. The e2e
fixture answers ``.mvt`` requests from it.

The sidecar JSON written next to the archives is the only place the tests read
its constants from. CI never runs this: tippecanoe output is not
byte-reproducible, so the three files are regenerated and committed together.

Usage: python scripts/make_grid_pmtiles_fixture.py [--side N] [--cell-m M] [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

import geopandas as gpd
from pyproj import Transformer
from shapely.geometry import box, mapping

from ghsci.spatial.pmtiles import (
    DEFAULT_TILE_BUILDS,
    PYRAMID_NATIVE_Z,
    _run_build_tool,
    _tippecanoe_command,
    pyramid_block_m,
)

SPEC = next(spec for spec in DEFAULT_TILE_BUILDS if spec.type_slug == "grid_cell")
CELL_M = 2_000.0
"""The committed fixture's cell: big enough to hover each cell at the zoom the
study area fits to (~z12). The qualification grids use a city's 100 m."""
CENTER = (7.65, 45.05)
"""The middle of the deterministic fixture's study area."""
BAKED = {
    "access_to_fresh_food": lambda i, n: 10.0 * (i + 1),
    "access_to_public_transport": lambda i, n: 10.0 * (n - i),
}
DYNAMIC = {**BAKED, "access_to_healthcare": lambda i, n: 25.0 * (i + 1)}
"""What the dynamic route serves: the baked metrics and one the archive lacks."""
OUT = Path(__file__).resolve().parents[1] / "svelte/tests/e2e/deterministic/fixtures"


def cells(side: int, cell_m: float) -> list[dict]:
    to_merc = Transformer.from_crs(4326, 3857, always_xy=True)
    x0, y0 = to_merc.transform(*CENTER)
    x0 = math.floor(x0 / cell_m) * cell_m - cell_m * side / 2
    y0 = math.floor(y0 / cell_m) * cell_m - cell_m * side / 2
    n = side * side
    out = []
    for row in range(side):
        for col in range(side):
            i = row * side + col
            out.append(
                {
                    "id": f"00000000-0000-4000-8000-{i + 1:012x}",
                    "row": row,
                    "col": col,
                    "geometry": box(
                        x0 + col * cell_m,
                        y0 + row * cell_m,
                        x0 + (col + 1) * cell_m,
                        y0 + (row + 1) * cell_m,
                    ),
                    "population_total": 100.0 * (i + 1),
                    **{slug: value(i, n) for slug, value in DYNAMIC.items()},
                }
            )
    return out


def overview(members: list[dict], block: float, slugs: list[str]) -> list[dict]:
    """One feature per block, as `_export_overview_level` aggregates them."""
    groups: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for cell in members:
        centroid = cell["geometry"].centroid
        groups[(math.floor(centroid.x / block), math.floor(centroid.y / block))].append(
            cell
        )
    out = []
    for group in groups.values():
        merged = group[0]["geometry"]
        for cell in group[1:]:
            merged = merged.union(cell["geometry"])
        out.append(
            {
                "id": min(cell["id"] for cell in group),
                "geometry": merged,
                **{
                    key: sum(cell[key] for cell in group) / len(group)
                    for key in ("population_total", *slugs)
                },
            }
        )
    return out


def write_stage(features: list[dict], path: Path, slugs: list[str]) -> None:
    keys = ["id", "population_total", *slugs]
    frame = gpd.GeoDataFrame(
        [{key: feature[key] for key in keys} for feature in features],
        geometry=[feature["geometry"] for feature in features],
        crs=3857,
    ).to_crs(4326)
    frame.to_file(path, driver="FlatGeobuf")


def build(
    grid: list[dict], slugs: list[str], archive: Path, tippecanoe: str, tile_join: str
) -> None:
    """One archive the way the server bakes one: a stage per overview zoom and
    the native stage, tile-joined coarsest first."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        native = (work / "native.fgb", work / "native.pmtiles")
        write_stage(grid, native[0], slugs)
        stages = [(native, (PYRAMID_NATIVE_Z, SPEC.maxzoom))]
        overviews = []
        for zoom in range(PYRAMID_NATIVE_Z - 1, SPEC.minzoom - 1, -1):
            stage = (work / f"z{zoom}.fgb", work / f"z{zoom}.pmtiles")
            write_stage(overview(grid, pyramid_block_m(zoom), slugs), stage[0], slugs)
            overviews.append(stage)
            stages.append((stage, (zoom, zoom)))
        for (source, part), zoom_range in stages:
            _run_build_tool(
                _tippecanoe_command(
                    executable=tippecanoe,
                    source=source,
                    output=part,
                    spec=SPEC,
                    zoom_range=zoom_range,
                ),
                timeout_s=120,
                label=f"fixture {part.name}",
            )
        parts = [part for _, part in reversed(overviews)] + [native[1]]
        _run_build_tool(
            [tile_join, "--force", "--no-tile-size-limit", f"--output={archive}"]
            + [str(part) for part in parts],
            timeout_s=120,
            label="fixture tile-join",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--side", type=int, default=2, help="cells per side")
    parser.add_argument(
        "--cell-m", type=float, default=CELL_M, help="cell size, metres"
    )
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()

    tippecanoe = shutil.which("tippecanoe")
    tile_join = shutil.which("tile-join")
    if tippecanoe is None or tile_join is None:
        raise SystemExit("tippecanoe and tile-join must be on PATH")

    grid = cells(args.side, args.cell_m)
    args.out.mkdir(parents=True, exist_ok=True)
    archive = args.out / f"{SPEC.type_slug}.pmtiles"
    build(grid, list(BAKED), archive, tippecanoe, tile_join)
    build(
        grid,
        list(DYNAMIC),
        args.out / f"{SPEC.type_slug}_dynamic.pmtiles",
        tippecanoe,
        tile_join,
    )

    to_lnglat = Transformer.from_crs(3857, 4326, always_xy=True)
    west, south = to_lnglat.transform(*grid[0]["geometry"].bounds[:2])
    east, north = to_lnglat.transform(*grid[-1]["geometry"].bounds[2:])
    sidecar = {
        "type_slug": SPEC.type_slug,
        "bbox": [west, south, east, north],
        "native_min_zoom": PYRAMID_NATIVE_Z,
        "baked": list(BAKED),
        "dynamic": list(DYNAMIC),
        "cells": [
            {
                "id": cell["id"],
                "row": cell["row"],
                "col": cell["col"],
                "center": list(
                    to_lnglat.transform(
                        *mapping(cell["geometry"].centroid)["coordinates"]
                    )
                ),
                "population_total": cell["population_total"],
                "values": {slug: cell[slug] for slug in DYNAMIC},
            }
            for cell in grid
        ],
    }
    (args.out / f"{SPEC.type_slug}.json").write_text(
        json.dumps(sidecar, indent=2) + "\n"
    )
    print(
        f"wrote {archive} ({archive.stat().st_size} B), its dynamic twin and the sidecar"
    )


if __name__ == "__main__":
    main()
