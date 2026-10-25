"""Rebuild ``src/ghsci/loaders/data/country_boundaries_ne_10m.parquet``.

WorldPop publishes its 100 m population rasters one COUNTRY at a time, so a region
that reaches a border needs the neighbour's raster too. This file is what tells the
fetch which countries a region reaches: outlines from Natural Earth 10m (admin 0 map
units, public domain, https://www.naturalearthdata.com/), keyed by the ISO 3166-1
alpha-3 code WorldPop uses for its directories, and simplified to ~0.005 deg
(~550 m) -- plenty for "which countries does this region touch", which is queried
with a margin anyway.

Run (needs network; geopandas is already a dependency):

    .venv/bin/python scripts/build_country_boundaries.py

Only countries WorldPop publishes a raster for are kept (the directory listing is the
authority), so every code in the file is a code the fetch can request.

MAP UNITS, not countries: Natural Earth's country layer folds French Guiana, Guadeloupe,
Martinique, Mayotte and Reunion into France, Svalbard into Norway, and Bonaire into the
Netherlands, while WorldPop has a raster of its own for each (France's alone is 186 MB of
metropolitan France). A region next to French Guiana then fetched France's raster and
never French Guiana's: the far side was zeros. The map units are the finer partition, and
each is keyed by its own code.

Natural Earth spells a few codes differently, or has areas WorldPop folds into a
neighbour (``RENAMED``): Kosovo is ``KOS`` there and ``XKX`` for WorldPop; northern Cyprus,
the UN buffer zone and the British bases are on the island WorldPop's ``CYP`` covers;
Somaliland is inside Somalia's raster; Jan Mayen is part of ``SJM``; the US minor
outlying islands are ``UMI``.
"""

from __future__ import annotations

import io
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

import geopandas as gpd
import pyarrow as pa
import pyarrow.parquet as pq

NATURAL_EARTH = (
    "https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_map_units.zip"
)
WORLDPOP_LISTING = (
    "https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/2025/"
)
OUT = (
    Path(__file__).resolve().parents[1]
    / "src/ghsci/loaders/data/country_boundaries_ne_10m.parquet"
)
SIMPLIFY_DEG = 0.005
# Natural Earth code -> WorldPop code (areas WorldPop has no raster of its own for).
RENAMED = {
    "KOS": "XKX",
    "CYN": "CYP",  # northern Cyprus
    "CNM": "CYP",  # the UN buffer zone
    "ESB": "CYP",  # Dhekelia
    "WSB": "CYP",  # Akrotiri
    "SOL": "SOM",  # Somaliland
    "USG": "CUB",  # Guantanamo Bay
}
# Map units that carry their sovereign's code but belong to another WorldPop directory:
# Jan Mayen is in SJM, and the US minor outlying islands (Johnston, Midway, Wake...) in UMI.
UNIT_RENAMED = {"NJM": "SJM"}
ADM0_RENAMED = {"UMI": "UMI"}


def _get(url: str) -> bytes:
    with urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URLs above
        return response.read()


def main() -> None:
    codes = set(re.findall(r'href="([A-Z]{3})/"', _get(WORLDPOP_LISTING).decode()))
    # A private directory, not a fixed /tmp path another user could plant first.
    with tempfile.TemporaryDirectory(prefix="ne_10m_admin_0_map_units-") as unpacked:
        with zipfile.ZipFile(io.BytesIO(_get(NATURAL_EARTH))) as archive:
            archive.extractall(unpacked)
        countries = gpd.read_file(f"{unpacked}/ne_10m_admin_0_map_units.shp")

    def iso3(row: gpd.GeoSeries) -> str | None:
        if row.get("GU_A3") in UNIT_RENAMED:
            return UNIT_RENAMED[row["GU_A3"]]
        if row.get("ADM0_A3") in ADM0_RENAMED:
            return ADM0_RENAMED[row["ADM0_A3"]]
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
    print(f"{len(kept)} outlines -> {OUT} ({OUT.stat().st_size / 1e6:.2f} MB)")
    missing = sorted(codes - set(kept["iso3"]))
    print(
        "WorldPop directories with no Natural Earth outline (overseas parts etc.):",
        missing,
    )


if __name__ == "__main__":
    sys.exit(main())
