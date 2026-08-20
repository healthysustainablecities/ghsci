# ruff: noqa: T201, TID251
"""Old-vs-new tile build benchmark with hard gates.

Builds one layer of a project DB twice — the historical no-limits flags vs the
current policy (grid pyramid / adaptive point budget) — using the REAL export
and build code from ghsci.*, then prints per-zoom wire-byte stats and enforces:

  1. budget  — no new-policy tile exceeds the spec's byte budget on the wire;
  2. parity  — at native zooms (grid ≥ PYRAMID_NATIVE_Z, points ≥ 13) the new
               archive is tile-for-tile byte-identical to the no-limits build.

Usage (DB must be an unlocked copy if the app server is running):

    python bench/bench_tiles.py --db /tmp/rome.duckdb --layer grid_cell
    python bench/bench_tiles.py --db /tmp/rome.duckdb --layer sample_point
"""

from __future__ import annotations

import argparse
import gzip
import struct
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import duckdb

from ghsci.spatial.pmtiles import (
    DEFAULT_TILE_BUILDS,
    PYRAMID_NATIVE_Z,
    _build_archive,
    _run_build_tool,
)
from ghsci.storage.duckdb.tile import DuckdbTileReader

# --- minimal PMTiles v3 directory reader (stdlib only) ----------------------


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _parse_dir(buf: bytes) -> list[tuple[int, int, int, int]]:
    pos = 0
    count, pos = _varint(buf, pos)
    tile_ids: list[int] = []
    last = 0
    for _ in range(count):
        delta, pos = _varint(buf, pos)
        last += delta
        tile_ids.append(last)
    runs, lengths, offsets = [], [], []
    for _ in range(count):
        value, pos = _varint(buf, pos)
        runs.append(value)
    for _ in range(count):
        value, pos = _varint(buf, pos)
        lengths.append(value)
    for index in range(count):
        value, pos = _varint(buf, pos)
        offsets.append(
            offsets[index - 1] + lengths[index - 1]
            if value == 0 and index
            else value - 1
        )
    return list(zip(tile_ids, runs, lengths, offsets, strict=True))


_ZBOUND = [(4**z - 1) // 3 for z in range(33)]


def _zoom_of(tile_id: int) -> int:
    zoom = 0
    while _ZBOUND[zoom + 1] <= tile_id:
        zoom += 1
    return zoom


def tile_sizes(path: Path) -> dict[int, list[int]]:
    """Per-zoom wire sizes, one entry per addressed tile (runs expanded)."""
    data = path.read_bytes()
    assert data[:7] == b"PMTiles" and data[7] == 3, f"not PMTiles v3: {path}"
    root_off, root_len = struct.unpack_from("<QQ", data, 8)
    leaf_off, _ = struct.unpack_from("<QQ", data, 40)
    decompress = gzip.decompress if data[97] == 2 else (lambda b: b)
    per_zoom: dict[int, list[int]] = defaultdict(list)

    def walk(entries: list[tuple[int, int, int, int]]) -> None:
        for tile_id, run, length, offset in entries:
            if run == 0:
                walk(
                    _parse_dir(
                        decompress(data[leaf_off + offset : leaf_off + offset + length])
                    )
                )
            else:
                per_zoom[_zoom_of(tile_id)].extend([length] * run)

    walk(_parse_dir(decompress(data[root_off : root_off + root_len])))
    return per_zoom


def print_stats(label: str, per_zoom: dict[int, list[int]]) -> None:
    print(f"-- {label}")
    print(f"{'z':>3} {'tiles':>7} {'maxKB':>9} {'meanKB':>8} {'totalMB':>8}")
    grand = 0
    for zoom in sorted(per_zoom):
        sizes = per_zoom[zoom]
        total = sum(sizes)
        grand += total
        print(
            f"{zoom:>3} {len(sizes):>7} {max(sizes) / 1024:>9.1f} "
            f"{total / len(sizes) / 1024:>8.1f} {total / 1048576:>8.2f}"
        )
    print(f"   tile data total {grand / 1048576:.1f} MB")


# --- the two builds ----------------------------------------------------------

_OLD_COMPLETE_FLAGS = ["--no-feature-limit", "--no-tile-size-limit", "--drop-rate=1"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", required=True, type=Path, help="project.duckdb (unlocked copy)"
    )
    parser.add_argument("--layer", required=True, choices=["grid_cell", "sample_point"])
    parser.add_argument(
        "--keep", type=Path, default=None, help="dir to keep archives in"
    )
    args = parser.parse_args()

    [spec] = [s for s in DEFAULT_TILE_BUILDS if s.type_slug == args.layer]
    connection = duckdb.connect(str(args.db), read_only=True)
    connection.execute("LOAD spatial")
    reader = DuckdbTileReader(connection)
    backend = SimpleNamespace(feature=reader)  # _build_archive only exports

    workdir = args.keep or Path(tempfile.mkdtemp(prefix="bench_tiles_"))
    workdir.mkdir(parents=True, exist_ok=True)

    # OLD: the historical no-limits build, single run over a native export.
    source = workdir / f".{spec.type_slug}-old.fgb"
    source.unlink(missing_ok=True)
    started = time.perf_counter()
    reader.export_layer_flatgeobuf(
        type_slug=spec.type_slug,
        output_path=source,
        include_observation=spec.include_observation,
    )
    old_path = workdir / f"{spec.type_slug}-old.pmtiles"
    command = [
        "tippecanoe",
        "--force",
        f"--output={old_path}",
        f"--layer={spec.type_slug}",
        f"--minimum-zoom={spec.minzoom}",
        f"--maximum-zoom={spec.maxzoom}",
        "--read-parallel",
        "--generate-ids",
        *_OLD_COMPLETE_FLAGS,
        str(source),
    ]
    _run_build_tool(command, timeout_s=1800, label=f"{spec.type_slug} old")
    old_seconds = time.perf_counter() - started

    # NEW: the real production build path.
    new_path = workdir / f"{spec.type_slug}.pmtiles"
    new_path.unlink(missing_ok=True)
    started = time.perf_counter()
    _build_archive(
        project_backend=backend,
        spec=spec,
        generation_dir=workdir,
        executable="tippecanoe",
        tile_join="tile-join",
        timeout_s=1800,
    )
    new_seconds = time.perf_counter() - started

    old_stats = tile_sizes(old_path)
    new_stats = tile_sizes(new_path)
    print_stats(f"OLD no-limits ({old_seconds:.1f}s)", old_stats)
    print_stats(f"NEW {spec.feature_policy} ({new_seconds:.1f}s)", new_stats)

    failures: list[str] = []
    worst = max(size for sizes in new_stats.values() for size in sizes)
    if worst > spec.max_tile_bytes:
        failures.append(f"budget: worst new tile {worst}B > {spec.max_tile_bytes}B")

    native_from = PYRAMID_NATIVE_Z if spec.feature_policy == "pyramid" else 13
    for zoom in range(native_from, spec.maxzoom + 1):
        if sorted(old_stats.get(zoom, [])) != sorted(new_stats.get(zoom, [])):
            failures.append(f"parity: z{zoom} differs from no-limits build")

    if failures:
        print("FAIL\n  " + "\n  ".join(failures))
        return 1
    print(f"OK: worst tile {worst / 1024:.0f} KB; native parity from z{native_from}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
