"""Check every corpus region's upstreams before the matrix spends hours on them.

Run as::

    python -m tests.sweep.preflight --base-url http://127.0.0.1:8000

This is the network-vs-code discriminator, and it is the reason a red sweep can
be triaged in five minutes instead of six hours. If Geofabrik has republished
its planet index, or a GHSL tile has moved, or a place no longer resolves to a
boundary, the sweep will fail in ways that look exactly like a code regression.
Finding that out first, cheaply, is the whole point.

Every check calls the code the loaders actually call — ``_resolve_auto_extract``
for the Geofabrik extract and its ``.md5`` sidecar, the GHSL tile URL builders
for population. A preflight that constructed its own URLs would stop testing
the real path the moment either changed, which is precisely when you need it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import httpx

from ghsci.loaders.builtins._population_fetch import (
    ghsl_tile_url,
    ghsl_tiles_for_bbox,
    nearest_ghsl_epoch,
)
from ghsci.loaders.builtins.osm import _resolve_auto_extract
from tests.sweep.driver import CORPUS_PATH, load_corpus
from tests.sweep.models import CorpusRegion
from tests.sweep.variants import SWEEP_TARGET_YEAR


class CheckFailed(Exception):
    """One upstream check failed. Never fatal — the other regions still run."""


IMPLAUSIBLE_CITY_AREA_SQKM = 1000.0
"""Above this, a `place` query has probably resolved to a district, province or
country rather than the city meant. Reykjavík (500) and Ljubljana (444) are
legitimately large municipalities, so this warns rather than fails — but it
warns loudly, because the difference is hours of wall clock and a region that
tests something other than what its corpus comment claims. Both `luxembourg`
(3080, the whole country) and `nicosia` (2396, the district) were caught this
way."""


def region_preview(client: httpx.Client, region: CorpusRegion) -> dict[str, Any]:
    """The buffered AOI, via the same preview endpoint the UI uses."""
    response = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "place",
                "query": region.query,
                "country_code": region.country_code,
                "osm_type": region.osm_type,
                "osm_id": region.osm_id,
            },
            "include_geometry": False,
        },
    )
    if response.status_code != 200:
        raise CheckFailed(f"preview {response.status_code}: {response.text[:200]}")
    payload: dict[str, Any] = response.json()
    bbox = payload.get("bbox")
    if not bbox or len(bbox) != 4:
        raise CheckFailed(f"preview returned no usable bbox: {str(payload)[:200]}")
    return payload


def check_osm_extract(bbox: tuple[float, float, float, float]) -> str:
    """Resolve the AOI to a Geofabrik extract and verify its md5 sidecar."""
    try:
        resolution = _resolve_auto_extract(bbox, "Geofabrik")
    except Exception as exc:  # noqa: BLE001 — reported, not raised
        raise CheckFailed(f"extract resolution failed: {exc}") from exc
    if resolution.validator.kind != "md5":
        raise CheckFailed(
            f"{resolution.extract_id}: no md5 sidecar at {resolution.url}"
        )
    return f"{resolution.extract_id} ({resolution.url.rsplit('/', 1)[-1]})"


def check_population_tiles(bbox: tuple[float, float, float, float]) -> str:
    """HEAD every GHSL tile the AOI needs."""
    epoch = nearest_ghsl_epoch(SWEEP_TARGET_YEAR)
    tiles = ghsl_tiles_for_bbox(bbox)
    if not tiles:
        raise CheckFailed(f"no GHSL tiles cover {bbox}")
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        for row, col in tiles:
            url = ghsl_tile_url(epoch, row, col)
            try:
                response = client.head(url)
            except Exception as exc:  # noqa: BLE001
                raise CheckFailed(f"tile R{row}_C{col}: {exc}") from exc
            if response.status_code >= 400:
                raise CheckFailed(f"tile R{row}_C{col}: HTTP {response.status_code}")
    return f"epoch {epoch}, {len(tiles)} tile(s)"


def check_region(client: httpx.Client, region: CorpusRegion) -> list[tuple[str, str]]:
    """``(check, detail)`` for one region; raises ``CheckFailed`` on the first
    failure, since every later check needs the bbox the first one produces."""
    if not region.is_pinned:
        raise CheckFailed("no osm_type/osm_id pin — run scripts/pin_corpus.py")
    preview = region_preview(client, region)
    raw = preview["bbox"]
    bbox = (float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3]))

    area = float(preview.get("area_sqkm") or 0.0)
    resolved = str((preview.get("provenance") or {}).get("display_name") or "")
    area_note = f"{area:.1f} km2 — {resolved}" if resolved else f"{area:.1f} km2"
    if area > IMPLAUSIBLE_CITY_AREA_SQKM:
        area_note += "  <-- CHECK: probably a district/country, not the city"

    return [
        ("area", area_note),
        ("bbox", f"{tuple(round(v, 3) for v in bbox)}"),
        ("osm", check_osm_extract(bbox)),
        ("population", check_population_tiles(bbox)),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS_PATH)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--tier", choices=["A", "B", "C"], default=None)
    args = parser.parse_args(argv)

    regions = [
        region
        for region in load_corpus(args.corpus)
        if not args.tier or region.tier == args.tier
    ]
    if not regions:
        print("no regions selected", file=sys.stderr)
        return 2

    failures: list[str] = []
    with httpx.Client(base_url=args.base_url, timeout=120.0) as client:
        for region in regions:
            print(f"{region.key} ({region.tier})", file=sys.stderr, flush=True)
            try:
                for check, detail in check_region(client, region):
                    print(f"    {check:12} {detail}", file=sys.stderr, flush=True)
            except CheckFailed as exc:
                failures.append(f"{region.key}: {exc}")
                print(f"    ! {exc}", file=sys.stderr, flush=True)

    ok = len(regions) - len(failures)
    print(f"\n{ok}/{len(regions)} region(s) ready", file=sys.stderr)
    if failures:
        print("\nUpstream problems (NOT code regressions):", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
