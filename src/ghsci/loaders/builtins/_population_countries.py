"""Which countries a region reaches.

WorldPop publishes one 100 m raster per COUNTRY, with NoData outside the border. A
region that reaches a border therefore needs the neighbour's raster as well: without
it the far side is NoData, which becomes zero people, silently (Irun / Hendaye: 0
people on the French side under WorldPop against 9,885 under GHSL, which is seamless).

This reads the bundled Natural Earth 10m outlines (public domain;
``scripts/build_country_boundaries.py`` rebuilds the file), keyed by the code WorldPop
uses for its directories. They are Natural Earth's MAP UNITS, so each overseas department
or territory with a raster of its own (French Guiana, Reunion, Svalbard, Bonaire...) has
its own outline and is not part of its sovereign's.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

_DATA = (
    Path(__file__).resolve().parents[1] / "data" / "country_boundaries_ne_10m.parquet"
)

# Natural Earth is generalised (its borders are good to roughly a kilometre) and the
# bundled file is simplified (~550 m). A country within this slack of the region is
# fetched: one that turns out to have no pixels in the clip adds nothing, while one
# wrongly left out would leave a strip of zeros along the border.
_SLACK_M = 2000.0


@functools.cache
def _outlines() -> tuple[tuple[str, ...], list[Any], Any]:
    """``(alpha-3 codes, outlines, STRtree over them)``, read once."""
    import pyarrow.parquet as pq
    import shapely

    table = pq.read_table(_DATA)
    codes = tuple(table.column("iso3").to_pylist())
    outlines = list(shapely.from_wkb(table.column("wkb").to_pylist()))
    return codes, outlines, shapely.STRtree(outlines)


def countries_reaching(region_4326: Any, *, reach_m: float = 0.0) -> list[str]:
    """ISO alpha-3 codes of the countries within ``reach_m`` (plus a small slack for
    the outlines' generalisation) of ``region_4326``, largest overlap first.

    Only countries WorldPop publishes a raster for are in the file, so every code
    returned is one the fetch can request. An empty list means the region is over
    open water or outside every outline."""
    from ghsci.roi._geometry import buffer_polygon

    if region_4326 is None or region_4326.is_empty:
        return []
    codes, outlines, tree = _outlines()
    probe = buffer_polygon(region_4326, reach_m + _SLACK_M)
    hits = tree.query(probe, predicate="intersects")
    return [
        codes[i]
        for i in sorted(hits, key=lambda i: -probe.intersection(outlines[i]).area)
    ]


__all__ = ["countries_reaching"]
