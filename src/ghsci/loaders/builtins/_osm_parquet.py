"""Shared DuckDB scaffolding for reading OsmLoader's Standardized
GeoParquet from derived loaders (``PoiLoader``, ``OpenSpaceLoader``).

Both derived loaders stream rows out of the same QuackOSM parquet with
the same skeleton — ``spatial_session`` (the TID251-sanctioned seam; no
direct ``import duckdb`` outside ``ghsci.storage.duckdb``),
``read_parquet(?)``, the ``tags IS NOT NULL`` + AOI ``ST_Intersects``
gate, and the QuackOSM composite ``feature_id`` ("node/12345") split
with malformed-row skip — but materially different projections (point
extraction vs polygon pass-through). This module owns the skeleton;
each caller supplies its projection and extra filtering.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any


def iter_osm_rows(
    parquet_path: Path,
    aoi_wkb_hex: str,
    *,
    select_sql: str,
    derived_sql: str = "",
    derived_binds: Sequence[Any] = (),
    extra_where: str = "",
    where_binds: Sequence[Any] = (),
) -> Iterator[tuple[Any, ...]]:
    """Stream rows from a QuackOSM Standardized GeoParquet.

    The query shape is::

        SELECT feature_id, {select_sql}
        FROM (
            SELECT feature_id, tags, geometry, {derived_sql}
            FROM read_parquet(?)
            WHERE tags IS NOT NULL
                {extra_where}
                AND ST_Intersects(geometry, ST_GeomFromHEXWKB(?))
        ) sub
        ORDER BY feature_id

    **The ``ORDER BY`` is load-bearing, not cosmetic.** Nothing guarantees the
    parquet's physical row order: QuackOSM's ``sort_result`` does not sort by
    ``feature_id`` (verified — neither a whole-country nor an AOI-pre-clipped
    parse comes out in that order), so the same rows can arrive in a different
    sequence after a clip, a QuackOSM upgrade, or a row-group change.

    Both consumers are sensitive to that. ``OpenSpaceLoader`` accumulates
    ``unary_union`` over clustered polygons, and floating-point addition is not
    associative — a different order moves an area in the last bit, which is
    enough to flip a polygon across the ``min_public_ha`` or 1.5 ha gates. Seen
    for real: Ljubljana produced 1,346 open-space features from one parse and
    1,345 from another, over an identical row *set*. ``PoiLoader``'s conflation
    walks candidates in read order too.

    Ordering here rather than in each caller keeps the guarantee in one place,
    and the sort is over AOI-filtered rows, not the whole extract.

    - ``select_sql``: the caller's projection over ``sub`` (everything
      after the always-selected ``feature_id``).
    - ``derived_sql``: optional extra computed columns added to ``sub``
      alongside ``feature_id, tags, geometry`` (the leading comma is
      added here); ``derived_binds`` are their ``?`` bind values.
    - ``extra_where``: optional additional filter, written as a full
      ``AND ...`` clause; ``where_binds`` are its ``?`` bind values.

    Yields ``(element_type, element_id, *projected_columns)`` per row,
    splitting QuackOSM's composite ``feature_id`` on ``"/"``. Rows
    whose ``feature_id`` lacks the canonical ``type/id`` shape are
    skipped (defensive — never emit a malformed feature).
    """
    from ghsci.storage.duckdb.spatial_session import spatial_session

    derived = f",\n                {derived_sql}" if derived_sql else ""
    sql = f"""
        SELECT
            feature_id,
            {select_sql}
        FROM (
            SELECT
                feature_id,
                tags,
                geometry{derived}
            FROM read_parquet(?)
            WHERE
                tags IS NOT NULL
                {extra_where}
                AND ST_Intersects(geometry, ST_GeomFromHEXWKB(?))
        ) sub
        ORDER BY feature_id
    """  # noqa: S608 - callers' fragments are code; values bound
    # Bind order follows ``?`` appearance in the SQL text: derived
    # columns (inner SELECT list) precede the parquet path (FROM),
    # then the extra-where binds, then the AOI intersect.
    binds = [*derived_binds, str(parquet_path), *where_binds, aoi_wkb_hex]

    with spatial_session() as con:
        cursor = con.execute(sql, binds)
        # ``fetchall`` duplicates the complete AOI result into Python memory.
        # Keep a bounded working set while retaining the load-bearing SQL order.
        while rows := cursor.fetchmany(65_536):
            for row in rows:
                element_type, _, element_id = str(row[0]).partition("/")
                if not element_type or not element_id:
                    continue
                yield (element_type, element_id, *row[1:])


__all__ = ["iter_osm_rows"]
