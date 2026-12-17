"""Benchmark fixtures: PostgreSQL by default, explicit DuckDB parity mode."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._ephemeral import RunScopedEphemeralResults
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.worker import IndicatorWorker
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci.testing.synthetic import Scale
from tests._support.backends import POSTGRES_DSN_ENV, open_backend
from tests._support.grid import seed_city_with_layers


@pytest.fixture(scope="session")
def benchmark_scale() -> Scale:
    raw = os.environ.get("GHSCI_BENCH_SCALE", "small").strip().lower()
    if raw not in {"small", "medium", "large"}:
        raise ValueError(f"unknown GHSCI_BENCH_SCALE: {raw!r}")
    return cast(Scale, raw)


@pytest.fixture(scope="session")
def benchmark_backend() -> str:
    kind = os.environ.get("GHSCI_BENCH_BACKEND", "postgres")
    if kind not in {"postgres", "duckdb"}:
        raise ValueError(f"unknown GHSCI_BENCH_BACKEND: {kind!r}")
    if kind == "postgres" and not os.environ.get(POSTGRES_DSN_ENV):
        pytest.fail(f"PostgreSQL benchmark requires {POSTGRES_DSN_ENV}")
    return kind


def seed_backend(backend: Any, scale: Scale, kind: str) -> tuple[Any, ...]:
    """Create real config lineage and the seeded synthetic workload."""
    project_id = ProjectId(uuid4())
    backend.project_anchor.ensure(
        ProjectRecord(
            id=project_id,
            codename=f"bench-{str(project_id)[-12:]}",
            name="Benchmark",
            created_at=datetime.now(UTC),
        )
    )
    # A lineage token: the project tier's snapshot columns carry no foreign key.
    snapshot_id = ConfigSnapshotId(uuid4())
    pb = backend.open_project_backend(project_id)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())
    counts = seed_city_with_layers(pb, scale=scale, config_snapshot_id=snapshot_id)
    if kind == "postgres":
        # Match a prepared analytical fixture, not a race with autovacuum.
        # Explicit owned schemas: never ANALYZE unrelated tables in the test DB.
        from psycopg import sql

        with backend._connections.connection() as conn:
            tables = conn.execute(
                "SELECT schemaname, tablename FROM pg_tables "
                "WHERE schemaname = ANY(%s)",
                (list(backend._connections._names.values()),),
            ).fetchall()
            for schema, table in tables:
                conn.execute(
                    sql.SQL("ANALYZE {}").format(sql.Identifier(schema, table))
                )
    return backend, pb, project_id, snapshot_id, counts


@pytest.fixture(scope="session")
def seeded_project_backend(
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_scale: Scale,
    benchmark_backend: str,
) -> Iterator[tuple[Any, ...]]:
    with open_backend(benchmark_backend, tmp_path_factory.mktemp("bench_db")) as db:
        yield seed_backend(db, benchmark_scale, benchmark_backend)


@pytest.fixture(scope="session")
def benchmark_worker(
    seeded_project_backend: tuple[Any, ...],
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[IndicatorWorker]:
    """Share inputs and rowless intermediates across the topological sweep."""
    _, pb, project_id, snapshot_id, _ = seeded_project_backend
    inputs = RunScopedInputCache()
    artifacts = RunScopedArtifactCache()
    intermediates = RunScopedEphemeralResults()
    try:
        yield IndicatorWorker(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=indicator_registry,
            scratch_dir=tmp_path_factory.mktemp("bench_scratch"),
            input_cache=inputs,
            artifact_cache=artifacts,
            ephemeral_results=intermediates,
        )
    finally:
        inputs.clear()
        artifacts.clear()
        intermediates.clear()


@pytest.fixture
def pipeline_project_backend(
    tmp_path: Any, benchmark_scale: Scale, benchmark_backend: str
) -> Iterator[tuple[Any, ...]]:
    """Each whole-pipeline test starts with fresh canonical data and no results."""
    with open_backend(benchmark_backend, tmp_path) as db:
        yield seed_backend(db, benchmark_scale, benchmark_backend)
