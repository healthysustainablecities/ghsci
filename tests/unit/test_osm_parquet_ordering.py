"""Tier 2 — the Standardized parquet is read in a deterministic order.

Nothing guarantees a parquet's physical row order. QuackOSM's ``sort_result``
does not sort by ``feature_id``, so the same rows arrive in a different sequence
after an AOI pre-clip, a QuackOSM upgrade, or a row-group size change.

That would be harmless if the consumers were order-independent. They are not:
``OpenSpaceLoader`` accumulates ``unary_union`` over clustered polygons, and
float addition is not associative, so a different order moves an area in the last
bit — enough to flip a polygon across the ``min_public_ha`` or 1.5 ha gates.
Observed for real on Ljubljana: 1,346 open-space features from one parse and
1,345 from another, over an identical row *set*.

So the read is ordered, and this pins it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders.builtins._osm_parquet import iter_osm_rows

pytestmark = pytest.mark.unit


def _aoi_hex() -> str:
    """A square comfortably containing every fixture point."""
    import shapely.geometry

    return shapely.geometry.box(0.0, 0.0, 100.0, 100.0).wkb_hex.upper()


def _write_parquet(path: Path, feature_ids: list[str]) -> None:
    """A minimal stand-in for a QuackOSM Standardized parquet, written in the
    caller's row order so the test can shuffle it."""
    from ghsci.storage.duckdb.spatial_session import spatial_session

    values = ",\n".join(
        f"('{fid}', MAP {{'amenity': 'cafe'}}, ST_Point({i + 1}.0, {i + 1}.0))"
        for i, fid in enumerate(feature_ids)
    )
    with spatial_session() as con:
        con.execute(
            f"COPY (SELECT * FROM (VALUES {values}) "
            f"AS t(feature_id, tags, geometry)) TO '{path}' (FORMAT PARQUET)"
        )


def _read_ids(path: Path) -> list[str]:
    return [
        f"{element_type}/{element_id}"
        for element_type, element_id, *_ in iter_osm_rows(
            path, _aoi_hex(), select_sql="tags"
        )
    ]


def test_rows_come_back_sorted_regardless_of_physical_order(tmp_path: Path) -> None:
    """Two parquets with the same rows in different physical order must read
    back identically — that is the whole guarantee."""
    ids = ["way/300", "node/100", "relation/200", "way/40"]

    forward = tmp_path / "forward.parquet"
    reversed_ = tmp_path / "reversed.parquet"
    _write_parquet(forward, ids)
    _write_parquet(reversed_, list(reversed(ids)))

    from_forward = _read_ids(forward)
    from_reversed = _read_ids(reversed_)

    assert from_forward == from_reversed, (
        "the same rows in a different physical order read back differently; "
        "downstream union/conflation results would diverge in the last bit"
    )
    assert from_forward == sorted(from_forward)
