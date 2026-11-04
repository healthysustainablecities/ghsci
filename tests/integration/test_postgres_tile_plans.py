"""Plan-shape regression net for dynamic tiles: the GiST index must drive.

The tile read is fast because `gix_feature_geometry` (partial, WHERE
is_current) serves the `&&` intersect. Nothing asserted that until now — a
migration dropping or reshaping the index, or a predicate change that stops
matching its partial condition, degrades every dynamic tile to a sequential
scan and shows up only as latency. `EXPLAIN (COSTS OFF)` pins the plan shape
on a dense and a sparse layer; a separate `EXPLAIN (ANALYZE, BUFFERS)` smoke
records real numbers without asserting them (timings are machine-local).

The EXPLAIN target mirrors the predicate shape `read_layer_tile` builds
(project/is_current/type_slug + `&&` transformed envelope) rather than
extracting its private SQL; the functional tile reads in the layer-transport
contract keep the two honest. Overview zooms read the stored grid block
pyramid (ADR 0015), whose read is held to an index here too.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.errors import TileReadTimeout  # noqa: E402
from ghsci.storage.interfaces.feature import FeatureWrite  # noqa: E402
from tests._support.backends import (  # noqa: E402
    POSTGRES_DSN_ENV,
    ingestion_run,
    open_project,
)

_DENSE = 2_000

_TILE_PREDICATE = (
    "SELECT f.id::text, f.name FROM feature f "
    "WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s "
    "AND f.geometry && ST_Transform(ST_TileEnvelope(%s, %s, %s, "
    "margin => 0.015625), %s) "
    "ORDER BY hashtextextended(f.id::text, 0) LIMIT 20000"
)


def _grid_wkb_hex(i: int, n_cols: int = 50) -> str:
    """A tiny square near (lon, lat) spread over a ~0.5° patch."""
    import struct

    x0 = (i % n_cols) * 0.01
    y0 = (i // n_cols) * 0.01
    d = 0.009
    ring = [
        (x0, y0),
        (x0 + d, y0),
        (x0 + d, y0 + d),
        (x0, y0 + d),
        (x0, y0),
    ]
    payload = struct.pack("<BII", 1, 3, 1) + struct.pack("<I", len(ring))
    for x, y in ring:
        payload += struct.pack("<dd", x, y)
    return payload.hex()


@pytest.fixture
def rig(tmp_path: Any) -> Iterator[tuple[Any, Any]]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_plan_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    backend = PostgresBackend(dsn=dsn, schema=schema)
    try:
        fixture = open_project(backend)
        handle = fixture.backend
        source = handle.source_catalog.register_or_get_source(
            slot_name="cells",
            provider="t",
            storage_type="vector",
            integration_role="custom",
            loader="t",
            upstream_version="v1",
            citation={"title": "t", "attribution": "a", "license": "l"},
        )
        for slug, count in (("cell", _DENSE), ("sparse_cell", 5)):
            ftype = handle.feature_type.upsert_feature_type(
                type_slug=slug, name=slug, geometry_family="polygon"
            )
            handle.feature.bulk_insert_features(
                [
                    FeatureWrite(
                        feature_type_id=ftype.id,
                        type_slug=slug,
                        source_id=source.id,
                        ingestion_run_id=handle.contract_ingestion_run_id,
                        geometry_wkb_hex=_grid_wkb_hex(i),
                        source_record_ref=f"{slug}-{i}",
                        valid_from=datetime.now(UTC),
                    )
                    for i in range(count)
                ]
            )
        # Fresh statistics, as the post-apply hook provides in production.
        backend._connections.analyze(("feature",))  # noqa: SLF001 - test rig
        yield backend, fixture.project_id
    finally:
        backend.drop_schemas()
        backend.close()


def test_the_dense_tile_intersect_reads_the_gist_index(rig: Any) -> None:
    backend, pid = rig
    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        plan = "\n".join(
            str(row[0])
            for row in conn.execute(
                "EXPLAIN (COSTS OFF) " + _TILE_PREDICATE,
                (pid, "cell", 13, 4096, 4096, 4326),
            ).fetchall()
        )
    # Since 0011 the plan names the PARTITION's copy of the index
    # (`feature_p<uuid>_geometry_idx`), not the parent's `gix_feature_geometry`
    # — an index created on a partitioned parent propagates to each partition
    # and the planner reports the one it actually reads. Both spellings mean the
    # same thing: a GiST index scan on geometry rather than a sequential scan,
    # which is what this test is for. Requiring an Index Scan keeps the guard
    # sharp; matching either name keeps it honest about partitioning.
    assert "Index Scan" in plan, plan
    assert "gix_feature_geometry" in plan or "_geometry_idx" in plan, plan
    assert "Seq Scan on feature" not in plan, plan


def test_the_sparse_tile_query_executes(rig: Any) -> None:
    """No plan-shape assertion at five rows — a planner is free to prefer a
    sequential scan on a tiny table, and that choice is correct. The dense
    fixture above is where the index requirement is load-bearing."""
    backend, pid = rig
    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        rows = conn.execute(
            _TILE_PREDICATE, (pid, "sparse_cell", 13, 4096, 4096, 4326)
        ).fetchall()
    assert isinstance(rows, list)


def test_dense_tile_explain_analyze_smoke(rig: Any) -> None:
    """Real execution numbers, recorded not asserted — the point is that the
    query EXECUTES through the index path at dense-tile scale; timings are
    machine-local noise."""
    backend, pid = rig
    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        plan = "\n".join(
            str(row[0])
            for row in conn.execute(
                "EXPLAIN (ANALYZE, BUFFERS) " + _TILE_PREDICATE,
                (pid, "cell", 13, 4096, 4096, 4326),
            ).fetchall()
        )
    assert "Execution Time" in plan


# The 2,000 dense cells sit in a 0.5° x 0.4° patch north-east of (0, 0): this
# z8 tile holds all of them, so a read has real work to do.
_DENSE_TILE = {"type_slug": "cell", "z": 8, "x": 128, "y": 127}


def test_a_tile_read_past_its_timeout_raises_and_the_next_read_succeeds(
    rig: Any,
) -> None:
    """The timeout is the tile's own, set inside its transaction: it gives up
    with a typed error, and the pooled session it ran on carries nothing over."""
    backend, pid = rig
    connections = backend._connections  # noqa: SLF001 - test rig
    feature = backend.open_project_backend(pid).feature
    connections._tile_statement_timeout_s = 0.0001  # noqa: SLF001 - rounds up to 1 ms
    with pytest.raises(TileReadTimeout):
        feature.read_layer_tile(**_DENSE_TILE)
    connections._tile_statement_timeout_s = 0.0  # noqa: SLF001
    assert feature.read_layer_tile(**_DENSE_TILE)
    with connections.connection() as conn:
        row = conn.execute("SHOW statement_timeout").fetchone()
    assert row is not None and row[0] == "0"


def _seed_dense_grid(backend: Any, pid: Any) -> Any:
    """The rig's project with `_DENSE` current grid cells; returns its handle."""
    handle = backend.open_project_backend(pid)
    source = handle.source_catalog.register_or_get_source(
        slot_name="grid",
        provider="t",
        storage_type="vector",
        integration_role="custom",
        loader="t",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    ftype = handle.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="grid_cell", geometry_family="polygon"
    )
    run = ingestion_run(handle)
    handle.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_grid_wkb_hex(i),
                source_record_ref=f"grid-{i}",
                valid_from=datetime.now(UTC),
            )
            for i in range(_DENSE)
        ]
    )
    return handle


def test_a_pyramid_overview_tile_reads_its_blocks_through_an_index(rig: Any) -> None:
    """An overview tile over a stored pyramid reads its blocks by the tile's
    envelope; a sequential scan of `grid_block` would make every overview tile
    cost the whole pyramid."""
    from ghsci.spatial.grid_pyramid import current_grid_pyramid, ensure_grid_pyramid

    backend, pid = rig
    handle = _seed_dense_grid(backend, pid)
    assert ensure_grid_pyramid(handle) is not None
    key = current_grid_pyramid(handle)
    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        plan = "\n".join(
            str(row[0])
            for row in conn.execute(
                "EXPLAIN (COSTS OFF) SELECT b.id FROM grid_block b "
                "WHERE b.project_id = %s AND b.pyramid_key = %s AND b.z = %s "
                "AND b.geometry && ST_TileEnvelope(%s, %s, %s, margin => 0.015625)",
                (pid, key, 11, 11, 1024, 1023),
            ).fetchall()
        )
    assert "Seq Scan on grid_block" not in plan, plan
    assert "Index" in plan, plan


def test_an_indicator_overview_tile_never_probes_a_value_per_member(rig: Any) -> None:
    """An overview tile's values aggregate every member of its blocks. Probing
    the result set once per member cost 2.2 s per whole-city tile on Rome; the
    read pins a hash join over the result set instead. And the read is never
    server-side prepared, so every tile is planned for its own envelope: a
    prepared form went generic in 2 of 7 executions."""
    from ghsci.spatial.grid_pyramid import current_grid_pyramid, ensure_grid_pyramid
    from ghsci.storage.ids import IndicatorResultSetId
    from ghsci.storage.interfaces.feature import TileIndicator
    from tests.integration.test_layers_api import _seed_indicator

    backend, pid = rig
    handle = _seed_dense_grid(backend, pid)
    rsid = _seed_indicator(handle, slug="walkability", grain="grid_cell", value=1.0)
    assert ensure_grid_pyramid(handle) is not None
    key = current_grid_pyramid(handle)
    assert key is not None
    indicator = TileIndicator(IndicatorResultSetId(rsid), "walkability", "weighted")
    src, params = handle.feature._tiles._indicator_tile_src(  # noqa: SLF001
        indicator=indicator,
        pyramid_key=key,
        z=8,
        x=128,
        y=127,
        extent=4096,
        buffer=64,
        margin=64 / 4096,
        with_population=True,
        aggregate=True,
        src_srid=4326,
    )
    connections = backend._connections  # noqa: SLF001 - test rig
    with connections.connection() as conn, conn.transaction():
        conn.execute("SELECT set_config('enable_nestloop', 'off', true)")
        plan = "\n".join(
            str(row[0])
            for row in conn.execute(
                # The read's own outer query: a bare count(*) would let the planner
                # drop the values join it never reads.
                f"EXPLAIN (COSTS OFF) WITH src AS ({src}) "
                "SELECT ST_AsMVT(src.*, 'grid_cell', 4096, 'geom') FROM src "
                "WHERE geom IS NOT NULL",
                params,
            ).fetchall()
        )
    assert "Nested Loop" not in plan, plan
    assert "Hash Join" in plan, plan

    with connections.unit_of_work():
        for _ in range(12):
            assert handle.feature.read_layer_tile(
                type_slug="grid_cell",
                z=8,
                x=128,
                y=127,
                include_observation="population_total",
                pyramid_key=key,
                indicator=indicator,
            )
        with connections.connection() as conn:
            rows = conn.execute(
                "SELECT generic_plans, custom_plans, left(statement, 140) FROM pg_prepared_statements "
                "WHERE statement LIKE %s",
                ("%indicator_result%",),
            ).fetchall()
    # Unprepared: a prepared form went generic in 2 of 7 executions here.
    assert not [row for row in rows if "grid_cell_block" in row[2]], rows
