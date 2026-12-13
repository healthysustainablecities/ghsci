"""Every fixed nested-checkout path completes on a one-connection pool.

`max_size=1` is a valid configuration, and any helper that borrows a SECOND
pooled connection while its caller holds one deterministically times out on
it. The review confirmed that live on three paths (feature SRID resolution,
result-set duplicate detection, ingestion-run duplicate context); each now
runs on the caller's connection, and this module is the regression net — a
reintroduced nested checkout fails here as a `PoolTimeout` surfaced within
the short pool timeout the fixture sets.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from datetime import UTC, datetime  # noqa: E402

from ghsci.storage.errors import DuplicateIngestionError  # noqa: E402
from ghsci.storage.ids import ConfigSnapshotId, TaskId  # noqa: E402
from ghsci.storage.interfaces.feature import FeatureWrite  # noqa: E402
from ghsci.storage.interfaces.indicator_catalog import (  # noqa: E402
    CatalogManifest,
    IndicatorDefinitionRow,
)
from tests._support.backends import POSTGRES_DSN_ENV, open_project  # noqa: E402

_POINT_WKB_HEX = "010100000000000000000000000000000000000000"


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_pool1_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(
        dsn=dsn, schema=schema, min_size=1, max_size=1, timeout_s=5.0
    )
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def test_sample_point_bulk_insert_resolves_srid_on_the_held_connection(
    backend: Any,
) -> None:
    fixture = open_project(backend)
    project = fixture.backend
    ftype = project.feature_type.upsert_feature_type(
        type_slug="sample_point", name="SP", geometry_family="point"
    )
    source = project.source_catalog.register_or_get_source(
        slot_name="network",
        provider="osm",
        storage_type="vector",
        integration_role="custom",
        loader="t",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    rows = project.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="sample_point",
                source_id=source.id,
                ingestion_run_id=project.contract_ingestion_run_id,
                geometry_wkb_hex=_POINT_WKB_HEX,
                source_record_ref="sp-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    assert len(rows) == 1


def test_duplicate_result_set_detection_reads_the_held_connection(
    backend: Any,
) -> None:
    fixture = open_project(backend)
    project = fixture.backend
    project.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="local_walkability",
                    name="Local Walkability",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="ghsci.indicators:local_walkability",
                    result_grain="feature",
                    value_type="numeric",
                    unit=None,
                    aggregation_method=None,
                    synced_at=datetime.now(UTC),
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="h-reentrancy",
        )
    )
    kwargs: dict[str, Any] = dict(
        indicator_slug="local_walkability",
        scenario_id=None,
        network_mode="walking",
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-reentrancy",
        code_version="test",
    )
    project.indicator_result.open_result_set(
        task_run_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        **kwargs,
    )
    with pytest.raises(Exception, match="fp-reentrancy|duplicate|already"):
        project.indicator_result.open_result_set(
            task_run_id=TaskId(uuid4()),
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            **kwargs,
        )


def test_duplicate_ingestion_run_context_reads_after_the_block(
    backend: Any,
) -> None:
    fixture = open_project(backend)
    project = fixture.backend
    source = project.source_catalog.register_or_get_source(
        slot_name="dup-slot",
        provider="p",
        storage_type="vector",
        integration_role="custom",
        loader="t",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    kwargs: dict[str, Any] = dict(
        source_id=source.id,
        orchestrator="t",
        transformation_step="standardize",
        code_version="v",
        idempotency_key="dup-key",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=fixture.snapshot_id,
    )
    project.ingestion_run.start_ingestion_run(phase_run_id=uuid4(), **kwargs)
    with pytest.raises(DuplicateIngestionError) as exc:
        project.ingestion_run.start_ingestion_run(phase_run_id=uuid4(), **kwargs)
    assert exc.value.context["existing_status"] == "running"


def test_delete_project_completes_under_a_one_connection_pool(
    backend: Any,
) -> None:
    fixture = open_project(backend)
    backend.delete_project_records_if_present(fixture.project_id)
    assert backend.verify_project_absent(fixture.project_id) == []
