"""Resolve every sweep corpus region to a stable OSM pin, in place.

Usage::

    python scripts/pin_corpus.py                 # fill missing pins
    python scripts/pin_corpus.py --repin monaco  # re-resolve one region
    python scripts/pin_corpus.py --base-url http://127.0.0.1:8000

Run rarely; commit the result. Apply refuses an unpinned ``place`` region, and
a pinned corpus means the sweep itself makes essentially no geocoding calls —
Nominatim is rate-limited to one request per second and is a shared public
service.

Resolution goes through ``POST /api/v1/regions/place/resolve`` rather than a
direct Nominatim client, so the pins come out of the same code path a tester's
region search takes. If that path regresses, this script notices.

The file is rewritten with ruamel round-trip mode, NOT PyYAML: corpus.yml is
mostly comments explaining why each region earns its slot, and ``yaml.safe_dump``
would silently discard all of them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import httpx
from ruamel.yaml import YAML

CORPUS_PATH = Path(__file__).resolve().parents[1] / "tests" / "sweep" / "corpus.yml"


def _yaml() -> YAML:
    yaml = YAML()  # round-trip mode: preserves comments, order and quoting
    yaml.preserve_quotes = True
    yaml.width = 4096  # never re-wrap a comment or a long scalar
    return yaml


def resolve_pin(client: httpx.Client, entry: dict[str, Any]) -> dict[str, Any]:
    """The pinned region block for one corpus entry."""
    response = client.post(
        "/api/v1/regions/place/resolve",
        json={
            "query": entry["query"],
            "country_code": entry.get("country_code"),
            "include_geometry": False,
        },
    )
    response.raise_for_status()
    region = response.json().get("region") or {}
    if not region.get("osm_type") or region.get("osm_id") is None:
        raise RuntimeError(
            f"{entry['key']}: resolver returned no osm_type/osm_id for "
            f"{entry['query']!r}. A place that resolves to a point rather than "
            "a boundary cannot be used as a study region."
        )
    return region


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS_PATH)
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="a running GHSCI API (make run / make dev)",
    )
    parser.add_argument(
        "--repin",
        default=None,
        help="region key to re-resolve even though it already has a pin",
    )
    args = parser.parse_args(argv)

    yaml = _yaml()
    entries: list[dict[str, Any]] = yaml.load(args.corpus.read_text())
    if not entries:
        print(f"no regions in {args.corpus}", file=sys.stderr)
        return 2

    changed = 0
    with httpx.Client(base_url=args.base_url, timeout=60.0) as client:
        for entry in entries:
            key = entry["key"]
            pinned = entry.get("osm_type") and entry.get("osm_id") is not None
            if pinned and args.repin != key:
                print(f"  = {key} already pinned", file=sys.stderr)
                continue
            try:
                region = resolve_pin(client, entry)
            except Exception as exc:  # noqa: BLE001 — one bad region, not all
                print(f"  ! {key}: {exc}", file=sys.stderr)
                continue
            entry["osm_type"] = region["osm_type"]
            entry["osm_id"] = region["osm_id"]
            if region.get("country_code"):
                entry["country_code"] = region["country_code"]
            changed += 1
            print(
                f"  + {key} -> {region['osm_type']}/{region['osm_id']}",
                file=sys.stderr,
            )

    if changed:
        with args.corpus.open("w") as sink:
            yaml.dump(entries, sink)
        print(f"\nwrote {changed} pin(s) to {args.corpus} — commit it", file=sys.stderr)
    else:
        print("\nnothing to do", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
