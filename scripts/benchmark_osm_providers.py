"""A/B benchmark of OSM extract providers for the ghsci acquisition path.

For each (city, provider): resolve the smallest covering extract via QuackOSM,
record its identity + size + whether an ``.md5`` sidecar exists, and — for the
providers in ``--pipeline-sources`` — run the production-shaped pipeline:
download → reference-complete AOI clip (same primitive + threshold as
``OsmLoader``) → QuackOSM parse to GeoParquet. Emits JSONL + a markdown table.

Usage:
    .venv/bin/python scripts/benchmark_osm_providers.py            # resolve-only
    .venv/bin/python scripts/benchmark_osm_providers.py --full     # + pipeline

Downloads are cached under --cache-dir so reruns only re-measure clip/parse.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import shapely.geometry

CITIES: dict[str, tuple[float, float, float, float]] = {
    "turin": (7.578, 45.005, 7.775, 45.135),
    "lyon": (4.771, 45.706, 4.900, 45.810),
    "ljubljana": (14.442, 46.003, 14.577, 46.107),
}

ALL_SOURCES = [
    "Geofabrik",
    "osmfr",
    "BBBike",
    "GEO2Day",
    "Movisda-admin",
    "Movisda-grid",
]


def resolve(source: str, bbox: tuple[float, float, float, float]) -> dict:
    from quackosm.osm_extracts import find_smallest_containing_extracts

    geom = shapely.geometry.box(*bbox)
    t0 = time.monotonic()
    try:
        extracts = find_smallest_containing_extracts(
            geom, source=source, allow_uncovered_geometry=True
        )
    except Exception as exc:  # index download / parse failures are a result too
        return {
            "error": f"{type(exc).__name__}: {exc}",
            "resolve_s": round(time.monotonic() - t0, 2),
        }
    resolve_s = time.monotonic() - t0
    if not extracts:
        return {"error": "no covering extract", "resolve_s": round(resolve_s, 2)}
    ex = extracts[0]
    out = {
        "extract_id": ex.id,
        "url": ex.url,
        "resolve_s": round(resolve_s, 2),
        "candidates": len(extracts),
    }
    try:
        head = httpx.head(ex.url, follow_redirects=True, timeout=30)
        out["size_mb"] = round(int(head.headers.get("content-length", 0)) / 1e6, 1)
        md5 = httpx.head(ex.url + ".md5", follow_redirects=True, timeout=30)
        out["md5_sidecar"] = md5.status_code == 200
    except httpx.HTTPError as exc:
        out["head_error"] = f"{type(exc).__name__}"
    return out


def pipeline(
    url: str, bbox: tuple[float, float, float, float], cache_dir: Path, work: Path
) -> dict:
    from quackosm import convert_pbf_to_parquet

    from ghsci.loaders.builtins._osm_clip import (
        MIN_CLIP_BYTES,
        extract_complete_pbf_to_bbox,
    )

    out: dict = {}
    dest = cache_dir / url.rsplit("/", 1)[-1].replace("/", "_")
    if dest.exists() and dest.stat().st_size > 0:
        out["download_s"] = "cached"
    else:
        t0 = time.monotonic()
        with httpx.stream("GET", url, follow_redirects=True, timeout=600) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(1024 * 1024):
                    f.write(chunk)
        out["download_s"] = round(time.monotonic() - t0, 1)
    out["pbf_mb"] = round(dest.stat().st_size / 1e6, 1)

    # Same branch logic as OsmLoader._prepare_osm_asset.
    parse_src = dest
    if dest.stat().st_size >= MIN_CLIP_BYTES:
        clipped = work / f"{dest.stem}.clip.pbf"
        t0 = time.monotonic()
        try:
            stats = extract_complete_pbf_to_bbox(dest, bbox, clipped)
            out["clip_s"] = round(time.monotonic() - t0, 1)
            out["clip_mb"] = round(stats.output_bytes / 1e6, 1)
            parse_src = clipped
        except Exception as exc:
            out["clip_s"] = f"failed: {type(exc).__name__}"
    else:
        out["clip_s"] = "skipped(<32MB)"

    t0 = time.monotonic()
    result = work / f"{parse_src.stem}.parquet"
    convert_pbf_to_parquet(
        pbf_path=parse_src,
        geometry_filter=shapely.geometry.box(*bbox),
        result_file_path=result,
        keep_all_tags=True,
        verbosity_mode="silent",
        ignore_cache=True,
        working_directory=work / "quackosm",
    )
    out["parse_s"] = round(time.monotonic() - t0, 1)
    import pyarrow.parquet as pq

    out["rows"] = pq.read_metadata(result).num_rows
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--full",
        action="store_true",
        help="run download+clip+parse for --pipeline-sources",
    )
    ap.add_argument("--pipeline-sources", default="Geofabrik,osmfr,Movisda-grid")
    ap.add_argument("--cache-dir", default="cache/bench_osm")
    ap.add_argument("--work-dir", default="cache/bench_osm/work")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    cache_dir = Path(args.cache_dir)
    work = Path(args.work_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    out_path = Path(args.out or f"reports/benchmarks/osm_providers_{stamp}.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pipeline_sources = {s.strip().lower() for s in args.pipeline_sources.split(",")}

    rows = []
    with out_path.open("w") as sink:
        for city, bbox in CITIES.items():
            for source in ALL_SOURCES:
                rec: dict = {"city": city, "source": source, **resolve(source, bbox)}
                too_big = (
                    isinstance(rec.get("size_mb"), float) and rec["size_mb"] > 1500
                )
                if too_big:
                    rec["pipeline_error"] = "skipped: extract > 1.5 GB"
                if (
                    args.full
                    and "url" in rec
                    and not too_big
                    and source.lower() in pipeline_sources
                ):
                    try:
                        rec.update(pipeline(rec["url"], bbox, cache_dir, work))
                    except Exception as exc:
                        rec["pipeline_error"] = f"{type(exc).__name__}: {exc}"
                print(json.dumps(rec), flush=True)
                sink.write(json.dumps(rec) + "\n")
                sink.flush()
                rows.append(rec)

    cols = [
        "city",
        "source",
        "extract_id",
        "size_mb",
        "md5_sidecar",
        "download_s",
        "clip_s",
        "clip_mb",
        "parse_s",
        "rows",
        "error",
        "pipeline_error",
    ]
    print("\n| " + " | ".join(cols) + " |")
    print("|" + "---|" * len(cols))
    for r in rows:
        print("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
