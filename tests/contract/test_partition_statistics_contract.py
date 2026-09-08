"""A bulk apply refreshes its partitions' statistics INSIDE the transaction.

Postgres-only by nature. The foreign-key checks that every observation-lineage
row runs against ``observation`` reuse a plan cached per session; planned while
the project's partition was empty, that plan scans the partition per row and
the persist goes quadratic (2802 s for a 183k-cell city on the deployment).
The post-commit ANALYZE is too late — the checks run inside the apply — so the
apply must analyze its own partition between the parent insert and the
dependent insert. ``reltuples`` is the planner's view of that: ``-1``/``0``
before, the row count after, read while the transaction is still open.
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pytest

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarObservations,
)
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


def test_apply_analyzes_partitions_inside_transaction(
    backend_kind: str, tmp_path: Path
) -> None:
    if backend_kind != "postgres":
        pytest.skip("partition statistics are a Postgres-edition concern")
    with open_backend(backend_kind, tmp_path) as b:
        handle = open_project(b).backend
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
        n = 50
        now = datetime.now(UTC)
        batch = ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=[uuid5(NAMESPACE_URL, f"partition-stats/{i}") for i in range(n)],
                geometry_wkb=[
                    struct.pack("<BIdd", 1, 1, i * 0.001, 0.0) for i in range(n)
                ],
                source_record_ref=[f"r-{i}" for i in range(n)],
                attributes_json=[{} for _ in range(n)],
                feature_type_id=ftype.id,
                type_slug="cell",
                source_id=source.id,
                ingestion_run_id=handle.contract_ingestion_run_id,
                valid_from=now,
            ),
            observations=ColumnarObservations(
                feature_idx=np.arange(n, dtype=np.int64),
                value_numeric=[1.0] * n,
                quality_flag=["ok"] * n,
                lineage_json=[{"band": 1}] * n,
                attribute_key="population_total",
                unit="people",
                source_id=source.id,
                ingestion_run_id=handle.contract_ingestion_run_id,
                valid_from=now,
            ),
            materialize_applied_rows=False,
        )
        assert _reltuples(handle, "feature") <= 0
        assert _reltuples(handle, "observation") <= 0
        with handle.unit_of_work():
            handle.apply_curated_write_batch(batch)
            # Still inside the transaction: the post-commit ANALYZE has not run,
            # so any statistics here came from the apply itself.
            assert _reltuples(handle, "feature") == n
            assert _reltuples(handle, "observation") == n
