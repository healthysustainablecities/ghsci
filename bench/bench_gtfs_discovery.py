# ruff: noqa: T201, E501
"""Acceptance benchmark of the public transport settings, on the 22 cities of the
2026-10-13 GTFS review.

It takes the path the settings page takes, against the live Mobility Database
catalogue and files (keyless):
1. the ranked list (``catalogue_rows`` + ``rank_candidates``), with no download;
2. each listed row's quick check (``quick_check``: range reads, a 10 s deadline,
   four at a time), the national and international rows included.

For each city it records how long the list took, the slowest check, how many
checks failed, the process's peak memory, how many rows the page shows (a row is
listed once its check finds stops in the area; one that cannot be checked folds
into "can't be checked until added"), and whether the city's main operator is
shown, and where (the list, the expired group, the folded national feeds, or
"unchecked"), with its stops inside the city. A feed with no catalogue box is
found by search only (Melbourne's PTV).

Each city runs in its own process, so its peak memory is its own. The city boxes
are the review's (``ghsci-gtfs-review-evidence-2026-10-13/cities.py``).

Usage::

    PYTHONPATH=src .venv/bin/python -m bench.bench_gtfs_discovery --out gtfs-bench.json
    PYTHONPATH=src .venv/bin/python -m bench.bench_gtfs_discovery --cities "Milan IT,Parma IT"
"""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# (west, south, east, north), ISO country
CITIES: dict[str, tuple[tuple[float, float, float, float], str]] = {
    "Las Palmas ES": ((-15.47, 28.05, -15.39, 28.18), "ES"),
    "Turin IT": ((7.58, 45.00, 7.77, 45.14), "IT"),
    "Milan IT": ((9.04, 45.39, 9.28, 45.54), "IT"),
    "Parma IT": ((10.26, 44.76, 10.37, 44.84), "IT"),
    "Rome IT": ((12.35, 41.79, 12.62, 41.99), "IT"),
    "Valencia ES": ((-0.43, 39.42, -0.31, 39.52), "ES"),
    "Lisbon PT": ((-9.23, 38.69, -9.09, 38.80), "PT"),
    "London GB": ((-0.51, 51.28, 0.33, 51.69), "GB"),
    "Paris FR": ((2.22, 48.81, 2.47, 48.91), "FR"),
    "Berlin DE": ((13.08, 52.33, 13.76, 52.68), "DE"),
    "Amsterdam NL": ((4.73, 52.28, 5.07, 52.43), "NL"),
    "Zurich CH": ((8.45, 47.32, 8.63, 47.44), "CH"),
    "Olomouc CZ": ((17.18, 49.55, 17.33, 49.64), "CZ"),
    "New York US": ((-74.26, 40.49, -73.70, 40.92), "US"),
    "Mexico City MX": ((-99.36, 19.18, -98.94, 19.59), "MX"),
    "Bogota CO": ((-74.22, 4.47, -74.00, 4.83), "CO"),
    "Sao Paulo BR": ((-46.83, -23.80, -46.36, -23.36), "BR"),
    "Nairobi KE": ((36.66, -1.44, 37.10, -1.16), "KE"),
    "Melbourne AU": ((144.59, -38.10, 145.25, -37.60), "AU"),
    "Hong Kong HK": ((113.83, 22.15, 114.41, 22.56), "HK"),
    "Auckland NZ": ((174.60, -37.05, 174.95, -36.75), "NZ"),
    "Ghent BE": ((3.63, 51.00, 3.81, 51.11), "BE"),
}

# The network the review looked for, as a substring of its catalogue operator
# (or feed id). Parma's TEP is in no catalogue, and London's TfL has no current
# copy in it: there the page's answer is the upload and the link. Zurich's is
# the Swiss national feed (SKI).
MAIN: dict[str, str | None] = {
    "Las Palmas ES": "Guaguas",
    "Turin IT": "GTT",
    "Milan IT": "ATM",
    "Parma IT": None,
    "Valencia ES": "EMT",
    "Lisbon PT": "Carris",
    "Amsterdam NL": "mdb-1077",
    "Ghent BE": "De Lijn",
    "Melbourne AU": "PTV",
    "Mexico City MX": "Sistema de Transporte",
    "Nairobi KE": "DigitalMatatus",
    "Rome IT": "Roma Servizi",
    "Paris FR": "Île-de-France Mobilités",
    "Berlin DE": "Verkehrsverbund Berlin",
    "New York US": "MTA",
    "Olomouc CZ": "Olomouce",
    "Zurich CH": "mdb-2898",
    "Bogota CO": "SIMUR",
    "Sao Paulo BR": "SPTrans",
    "Hong Kong HK": "Hong Kong",
    "Auckland NZ": "Auckland",
}


def run_city(name: str, cache_dir: Path) -> dict[str, object]:
    from shapely.geometry import box

    from ghsci.loaders.builtins._gtfs_check import quick_check
    from ghsci.loaders.builtins._gtfs_fetch import (
        GtfsFetchSpec,
        catalogue_rows,
        download_url_for,
        rank_candidates,
    )

    bbox, _country = CITIES[name]
    area = box(*bbox)
    started = time.perf_counter()
    rows = catalogue_rows(cache_dir=cache_dir)
    feeds, wide = rank_candidates(rows, area)
    listed_s = time.perf_counter() - started

    def check(candidate: object) -> dict[str, object]:
        feed_id = candidate.feed_id  # type: ignore[attr-defined]
        t0 = time.perf_counter()
        try:
            url = download_url_for(
                GtfsFetchSpec(provider="mobilitydatabase", feed_id=feed_id),
                api_key=None,
                cache_dir=cache_dir,
                transport=None,
            )
            facts = quick_check(url, area, feed_id=feed_id)
            return {
                "feed_id": feed_id,
                "seconds": time.perf_counter() - t0,
                "stops_in_area": facts.stops_in_area,
                "error": None,
            }
        except Exception as exc:  # each row fails on its own, as on the page
            return {
                "feed_id": feed_id,
                "seconds": time.perf_counter() - t0,
                "stops_in_area": None,
                "error": type(exc).__name__,
            }

    everyone = [c for c in [*feeds, *wide] if c.downloadable]
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = list(pool.map(check, everyone))
    by_id = {c["feed_id"]: c for c in checks}

    # What the page shows: a row once its check finds stops in the area; one that
    # cannot be checked folds into "can't be checked until added".
    def shown(candidate: object) -> bool:
        stops = by_id.get(candidate.feed_id, {}).get("stops_in_area")  # type: ignore[attr-defined]
        return bool(stops)

    unchecked = sum(
        1
        for c in checks
        if c["stops_in_area"] is None and c["feed_id"] in {f.feed_id for f in feeds}
    )
    wanted = MAIN.get(name)
    found, where, stops = None, None, None
    if wanted:
        for group, rows_ in (("list", feeds), ("national", wide)):
            for candidate in rows_:
                if wanted in candidate.operator or wanted == candidate.feed_id:
                    found = candidate.operator
                    stops = by_id.get(candidate.feed_id, {}).get("stops_in_area")
                    where = (
                        ("expired" if candidate.status == "expired" else group)
                        if shown(candidate)
                        else "unchecked"
                    )
                    break
            if found:
                break
    seconds = [c["seconds"] for c in checks]
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "city": name,
        "candidates": len(feeds),
        "listed": sum(1 for c in feeds if shown(c)),
        "unchecked": unchecked,
        "national": len(wide),
        "national_listed": sum(1 for c in wide if shown(c)),
        "list_seconds": round(listed_s, 2),
        "checks": len(checks),
        # A server that sends the file whole is checked on Add: not a failure.
        "checked_on_add": sum(1 for c in checks if c["error"] == "RangesUnsupported"),
        "check_errors": sum(
            1 for c in checks if c["error"] and c["error"] != "RangesUnsupported"
        ),
        "errors_by_kind": dict(Counter(c["error"] for c in checks if c["error"])),
        "slowest_check_seconds": round(max(seconds), 1) if seconds else None,
        "median_check_seconds": round(statistics.median(seconds), 1)
        if seconds
        else None,
        "peak_mb": round(peak / (2**20 if sys.platform == "darwin" else 2**10)),
        "main": wanted,
        "main_found": found,
        "main_where": where,
        "main_stops_in_area": stops,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cities", default=",".join(CITIES))
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--one", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--cache", type=Path, default=None)
    args = parser.parse_args()
    cache = args.cache or Path(tempfile.gettempdir()) / "ghsci-gtfs-bench"
    cache.mkdir(parents=True, exist_ok=True)
    if args.one:
        print(json.dumps(run_city(args.one, cache)))
        return
    results = []
    for name in [c.strip() for c in args.cities.split(",") if c.strip()]:
        child = subprocess.run(
            [
                sys.executable,
                "-m",
                "bench.bench_gtfs_discovery",
                "--one",
                name,
                "--cache",
                str(cache),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        result = json.loads(child.stdout.strip().splitlines()[-1])
        results.append(result)
        print(
            f"{name:16} list {result['list_seconds']:>5}s  listed {result['listed']:>3}/{result['candidates']:<3} "
            f"unchecked {result['unchecked']:>2}  national {result['national_listed']:>2}/{result['national']:<3} "
            f"slowest {result['slowest_check_seconds']}s  errors {result['errors_by_kind']}  "
            f"peak {result['peak_mb']} MB  main {result['main_where'] or '-'} "
            f"({result['main_stops_in_area']})",
            flush=True,
        )
    if args.out:
        args.out.write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
