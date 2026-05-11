"""Session fixtures for the indicator benchmark suite.

Per ``docs/architecture/BENCHMARKS.md``, every benchmark in ``tests/perf``
runs against a single shared DuckDB-backed project seeded once per
pytest invocation. We never re-seed between indicators — each
``IndicatorWorker.run_indicator`` call writes its own
``indicator_result_set`` rows; subsequent composites pick those up
through the worker's natural dependency resolution.

Backend is DuckDB-exclusive (no MemoryBackend parameterisation):
the indicator-result lookups against MemoryBackend are O(N) scans
and the per-benchmark wall-clock cost we measure must reflect the
realistic production path. MemoryBackend's perf is an open finding
documented in CLAUDE.md.

The fixture scale is operator-controlled via the ``GHSCI_BENCH_SCALE``
env var: ``small`` (default, ~200 cells, ~5s seed), ``medium``
(~5 000 cells, ~30s seed; equivalent to Las Palmas), ``large``
(~50 000 cells, ~5 min seed; stress).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.testing.synthetic import Scale, seed_synthetic_city


def _resolve_scale() -> Scale:
    raw = os.environ.get("GHSCI_BENCH_SCALE", "small").strip().lower()
    if raw not in ("small", "medium", "large"):
        raise ValueError(
            f"GHSCI_BENCH_SCALE={raw!r} not in {{'small','medium','large'}}"
        )
    return raw  # type: ignore[return-value]


@pytest.fixture(scope="session")
def benchmark_scale() -> Scale:
    """The scale chosen for this benchmark session. Exposed so
    individual tests can branch on it (e.g. skip ``large`` for slow
    composites that aren't the target of stress)."""
    return _resolve_scale()


@pytest.fixture(scope="session")
def seeded_project_backend(
    tmp_path_factory: pytest.TempPathFactory, benchmark_scale: Scale
) -> Iterator[tuple[Any, Any, ProjectId, ConfigSnapshotId, dict[str, int]]]:
    """Build a DuckDB-backed project and seed it with synthetic city
    data once per pytest session. Yields::

        (backend, project_backend, project_id, config_snapshot_id, counts)

    The ``counts`` dict (from ``seed_synthetic_city``) carries the
    dataset dimensions; individual benchmarks attach it to
    ``benchmark.extra_info`` for trend tracking.
    """
    db_dir: Path = tmp_path_factory.mktemp("bench_db")
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(db_dir),
                "global_db_path": str(db_dir / "global.duckdb"),
                "project_db_dir": str(db_dir / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    pb = backend.open_project_backend(project_id)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())

    # Manufacture a config_snapshot_id directly. The worker only uses
    # it to stamp lineage; no Pydantic-side validation against a real
    # project_config row is performed.
    snapshot_id = ConfigSnapshotId(uuid4())

    counts = seed_synthetic_city(
        pb, scale=benchmark_scale, config_snapshot_id=snapshot_id
    )

    try:
        yield backend, pb, project_id, snapshot_id, counts
    finally:
        # DuckdbBackend opens its own connections; let pytest tmp_path
        # cleanup release the file handles. Explicit close() isn't on
        # the protocol for the backend; the OS handles file cleanup
        # when the temp dir is removed.
        pass
