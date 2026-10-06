"""Rebuild ``src/ghsci/loaders/data/country_boundaries_ne_10m.parquet``.

WorldPop publishes its 100 m population rasters one COUNTRY at a time, so a region
that reaches a border needs the neighbour's raster too. This file is what tells the
fetch which countries a region reaches: country outlines from Natural Earth 10m
(admin 0, public domain, https://www.naturalearthdata.com/), keyed by the ISO 3166-1
alpha-3 code WorldPop uses for its directories, and simplified to ~0.005 deg
(~550 m) -- plenty for "which countries does this region touch", which is queried
with a margin anyway.

Run (needs network; geopandas is already a dependency):

    .venv/bin/python scripts/build_country_boundaries.py

Only countries WorldPop publishes a raster for are kept (the directory listing is the
authority), so every code in the file is a code the fetch can request. Natural Earth
spells two of them differently: Kosovo is ``KOS`` there and ``XKX`` for WorldPop, and
northern Cyprus has no code of its own (WorldPop's ``CYP`` covers the island).
"""

from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen

import geopandas as gpd
import pyarrow as pa
import pyarrow.parquet as pq

NATURAL_EARTH = (
    "https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_countries.zip"
)
WORLDPOP_LISTING = (
    "https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/2025/"
)
OUT = (
    Path(__file__).resolve().parents[1]
    / "src/ghsci/loaders/data/country_boundaries_ne_10m.parquet"
)
SIMPLIFY_DEG = 0.005
# Natural Earth code -> WorldPop code.
RENAMED = {"KOS": "XKX", "CYN": "CYP"}


def _get(url: str) -> bytes:
    with urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URLs above
        return response.read()


def main() -> None:
    codes = set(re.findall(r'href="([A-Z]{3})/"', _get(WORLDPOP_LISTING).decode()))
    with zipfile.ZipFile(io.BytesIO(_get(NATURAL_EARTH))) as archive:
        archive.extractall("/tmp/ne_10m_admin_0")
    countries = gpd.read_file("/tmp/ne_10m_admin_0/ne_10m_admin_0_countries.shp")

    def iso3(row: gpd.GeoSeries) -> str | None:
        for key in ("ISO_A3_EH", "ISO_A3", "ADM0_A3"):  # -99 marks "none"
            value = row.get(key)
            if value and value != "-99":
                return RENAMED.get(value, value)
        return None

    countries["iso3"] = countries.apply(iso3, axis=1)
    kept = countries[countries["iso3"].isin(codes)][["iso3", "geometry"]]
    kept = kept.dissolve(by="iso3", as_index=False)
    kept["geometry"] = kept.geometry.simplify(SIMPLIFY_DEG, preserve_topology=True)

    table = pa.table(
        {
            "iso3": pa.array(kept["iso3"].tolist(), pa.string()),
            "wkb": pa.array([g.wkb for g in kept.geometry], pa.binary()),
        }
    )
    pq.write_table(table, OUT, compression="zstd")
    print(f"{len(kept)} countries -> {OUT} ({OUT.stat().st_size / 1e6:.2f} MB)")
    missing = sorted(codes - set(kept["iso3"]))
    print(
        "WorldPop directories with no Natural Earth outline (overseas parts etc.):",
        missing,
    )


if __name__ == "__main__":
    sys.exit(main())
