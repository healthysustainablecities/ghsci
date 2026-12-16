"""A bulk write refreshes its project's partition statistics before anything reads them.

Postgres-only by nature. The foreign-key checks that every observation-lineage
row runs against ``observation`` reuse a plan cached per session; planned while
the project's partition was empty, that plan scans the partition per row and
the persist goes quadratic (2802 s for a 183k-cell city on the deployment).
The post-commit ANALYZE is too late — the checks run inside the apply — so the
apply must analyze its own partition between the parent insert and the
dependent insert. ``reltuples`` is the planner's view of that: ``-1``/``0``
before, the row count after, read while the transaction is still open.

The indicator persist has the same exposure with a different reader: the tile
bake queries these rows the instant the indicator phase ends, so a partition
the planner still believes is empty produces a plan that is right for zero rows
and catastrophic for a city's worth. On the deployment that hung the map for
4m40s on a statement that takes 193 ms with statistics present.
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
)
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import open_backend, open_project

pytestmark = pytest.mark.contract


def _reltuples(handle: Any, table: str) -> float:
    from ghsci_server.storage_postgres._partitions import partition_name

    with handle._connections.connection() as conn:  # noqa: SLF001 - contract probe
        row = conn.execute(
            "SELECT reltuples FROM pg_class WHERE relname = %s",
            (partition_name(table, handle.project_id),),
        ).fetchone()
    assert row is not None
    return float(row[0])


def _cell_batch(handle: Any, n: int) -> ColumnarCuratedBatch:
    """One uniform batch of places."""
    ftype = handle.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="point"
    )
    source = handle.source_catalog.register_or_get_source(
        slot_name="population",
        provider="contract",
        storage_type="raster",
        integration_role="population",
        loader="contract",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    now = datetime.now(UTC)
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[uuid5(NAMESPACE_URL, f"partition-stats/{i}") for i in range(n)],
            geometry_wkb=[struct.pack("<BIdd", 1, 1, i * 0.001, 0.0) for i in range(n)],
            source_record_ref=[f"r-{i}" for i in range(n)],
            attributes_json=[{} for _ in range(n)],
            feature_type_id=ftype.id,
            type_slug="cell",
            source_id=source.id,
            ingestion_run_id=handle.contract_ingestion_run_id,
            valid_from=now,
        ),
        materialize_applied_rows=False,
    )


def _act_as_runtime_role(conn: Any) -> None:
    """Switch this transaction to the restricted runtime role, or skip the test.

    Switching is a privilege this test's own login may not hold. A development
    database usually connects as a superuser, which can SET ROLE to anything;
    the deploy gate's database connects as an ordinary owner, which cannot. The
    COPY/unnest parity contract skips there for the same reason. Failing instead
    blocks every deployment while passing everywhere else.
    """
    import psycopg

    try:
        conn.execute("SET LOCAL ROLE ghsci_app")
    except psycopg.errors.InsufficientPrivilege:
        pytest.skip(
            "this login cannot SET ROLE ghsci_app, so the restricted-role "
            "statistics path cannot be exercised here"
        )
    conn.execute("SELECT set_config('ghsci.principal', 'stats-test', true)")


@pytest.mark.parametrize("restricted", [False, True])
def test_apply_analyzes_partitions_inside_transaction(
    backend_kind: str, tmp_path: Path, restricted: bool
) -> None:
    if backend_kind != "postgres":
        pytest.skip("partition statistics are a Postgres-edition concern")
    with open_backend(backend_kind, tmp_path) as b:
        handle = open_project(b).backend
        n = 50
        batch = _cell_batch(handle, n)
        assert _reltuples(handle, "feature") <= 0
        assert _reltuples(handle, "observation") <= 0
        with handle.unit_of_work():
            if restricted:
                with handle._connections.connection() as conn:
                    _act_as_runtime_role(conn)
                    assert conn.execute(
                        "SELECT row_security_active('feature'::regclass)"
                    ).fetchone()[0]
            handle.apply_curated_write_batch(batch)
            handle.apply_curated_write_batch(
                CuratedWriteBatch(
                    observations=[
                        ObservationWrite(
                            feature_id=fid,
                            source_id=batch.features.source_id,
                            ingestion_run_id=batch.features.ingestion_run_id,
                            attribute_key="share",
                            value_type="numeric",
                            value_numeric=1.0,
                            lineage_json={"band": 1},
                            valid_from=batch.features.valid_from,
                        )
                        for fid in batch.features.ids
                    ]
                )
            )
            # Still inside the transaction: the post-commit ANALYZE has not run,
            # so any statistics here came from the apply itself.
            assert _reltuples(handle, "feature") == n
            assert _reltuples(handle, "observation") == n


def _probe_result_set(handle: Any, n: int) -> tuple[Any, list[Any]]:
    """A synced probe indicator, ``n`` cells, and an open result set over them."""
    from uuid import uuid4

    from ghsci.storage.ids import ConfigSnapshotId, TaskId
    from ghsci.storage.interfaces.indicator_catalog import (
        CatalogManifest,
        IndicatorDefinitionRow,
    )

    handle.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="partition_stats_probe",
                    name="Partition statistics probe",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests.contract.fake:probe",
                    result_grain="grid_cell",
                    value_type="numeric",
                    synced_at=datetime.now(UTC),
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="partition_stats_probe",
        )
    )
    handle.apply_curated_write_batch(_cell_batch(handle, n))
    feature_ids = [
        row.id for row in handle.feature.list_current_features(feature_type_slug="cell")
    ]
    assert len(feature_ids) == n
    result_set = handle.indicator_result.open_result_set(
        indicator_slug="partition_stats_probe",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="test",
    )
    return result_set, feature_ids


@pytest.mark.parametrize("restricted", [False, True])
def test_indicator_persist_analyzes_its_partition(
    backend_kind: str, tmp_path: Path, restricted: bool
) -> None:
    """Writing a result batch leaves the project's ``indicator_result``
    partition with statistics the planner can use, so the bake that reads it
    next does not plan against an empty relation."""
    if backend_kind != "postgres":
        pytest.skip("partition statistics are a Postgres-edition concern")
    from ghsci.storage.interfaces.indicator_result import IndicatorResultBatch

    with open_backend(backend_kind, tmp_path) as b:
        handle = open_project(b).backend
        n = 200
        result_set, feature_ids = _probe_result_set(handle, n)
        assert _reltuples(handle, "indicator_result") <= 0

        now = datetime.now(UTC)
        batch = IndicatorResultBatch(
            result_set_id=result_set.id,
            feature_ids=feature_ids,
            values=[float(i) for i in range(n)],
            value_type="numeric",
            unit="count",
            quality_flags="ok",
            confidence=None,
            lineage_json={"execution": "contract"},
            computed_at=now,
        )
        with handle.unit_of_work():
            if restricted:
                with handle._connections.connection() as conn:
                    _act_as_runtime_role(conn)
            handle.indicator_result.write_batch_and_complete(
                result_set.id, batch, completed_at=now
            )

        # The persist analyzed its own partition; no autoanalyze has had the
        # chance to, so this number can only have come from the write itself.
        assert _reltuples(handle, "indicator_result") == n


def test_row_persist_analyzes_once_after_its_last_chunk(
    backend_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row path writes in chunks and refreshes the statistics once, after
    the last one: the planner sees every chunk, and a 160k-row set no longer
    samples the whole partition 17 times."""
    if backend_kind != "postgres":
        pytest.skip("partition statistics are a Postgres-edition concern")
    import ghsci_server.storage_postgres._partitions as partitions
    import ghsci_server.storage_postgres.indicator_result as indicator_result_module
    from ghsci.storage.interfaces.indicator_result import IndicatorResultRow

    analyzed: list[str] = []
    real_analyze = partitions.analyze_project_partition

    def counting_analyze(conn: Any, project_id: Any, table: str) -> None:
        analyzed.append(table)
        real_analyze(conn, project_id, table)

    monkeypatch.setattr(partitions, "analyze_project_partition", counting_analyze)
    monkeypatch.setattr(indicator_result_module, "_RESULT_WRITE_CHUNK_SIZE", 50)
    with open_backend(backend_kind, tmp_path) as b:
        handle = open_project(b).backend
        n = 200
        result_set, feature_ids = _probe_result_set(handle, n)
        analyzed.clear()
        now = datetime.now(UTC)
        handle.indicator_result.write_results_and_complete(
            result_set.id,
            (
                IndicatorResultRow(
                    result_set_id=result_set.id,
                    feature_id=feature_id,
                    value_type="numeric",
                    value_numeric=float(i),
                    computed_at=now,
                )
                for i, feature_id in enumerate(feature_ids)
            ),
            completed_at=now,
        )

        assert analyzed == ["indicator_result"]  # four chunks, one ANALYZE
        assert _reltuples(handle, "indicator_result") == n
