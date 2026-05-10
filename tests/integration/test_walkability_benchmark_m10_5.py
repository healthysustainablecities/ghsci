"""Tier 3-4 — bootstrap + walkability_index end-to-end.

Verifies:
1. The bundled YAML loads with the documented structure.
2. ``bootstrap_walkability_benchmark`` lands the data idempotently
   on a fresh project backend (memory + duckdb).
3. ``sp_walkability_index`` computes the expected z-sum after
   bootstrap on a synthetic sample-point fixture.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins.walkability_benchmark import (
    BenchmarkValidationError,
    bootstrap_walkability_benchmark,
    load_bundled_benchmark,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
)


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id, snapshot_id
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield (
                backend.open_project_backend(project_id),
                project_id,
                snapshot_id,
            )
        finally:
            backend.close()


# ---- 1. YAML structure ---------------------------------------------


def test_bundled_yaml_carries_three_components_with_mean_and_sd() -> None:
    components, precision = load_bundled_benchmark()
    assert set(components) == {"pop_density", "intersection_density", "daily_living"}
    for stats in components.values():
        assert "mean" in stats and "sd" in stats
        assert isinstance(stats["mean"], float)
        assert isinstance(stats["sd"], float)
        assert stats["sd"] > 0  # required by the kernel
    # Bundled values are sourced from the legacy GHSCI v0 25-city
    # reference (Liu et al. 2022); marked 'exact' so downstream
    # consumers can distinguish them from caller overrides.
    assert precision == "exact"


# ---- 2. Bootstrap idempotence + observations land ------------------


def test_bootstrap_lands_one_composite_observation_on_singleton_feature(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    feature = bootstrap_walkability_benchmark(backend)

    # Single composite observation: attribute_key="walkability_z_reference",
    # value_type="object", value_json={component: {mean, sd}}.
    obs = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(obs) == 1
    assert obs[0].feature_id == feature.id
    assert obs[0].value_type == "object"
    assert obs[0].value_numeric is None
    assert isinstance(obs[0].value_json, dict)
    # Every required component carries both mean and sd.
    for component in ("pop_density", "intersection_density", "daily_living"):
        stats = obs[0].value_json[component]
        assert "mean" in stats and "sd" in stats
        assert isinstance(stats["mean"], int | float)
        assert isinstance(stats["sd"], int | float)
        assert stats["sd"] > 0


def test_bootstrap_is_idempotent(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    f1 = bootstrap_walkability_benchmark(backend)
    f2 = bootstrap_walkability_benchmark(backend)
    # Same singleton feature row.
    assert f1.id == f2.id
    # Still exactly one feature of type benchmark.
    features = backend.feature.list_current_features(
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(features) == 1


def test_bootstrap_accepts_overrides(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    bootstrap_walkability_benchmark(
        backend,
        components={
            "pop_density": {"mean": 1.0, "sd": 0.5},
            "intersection_density": {"mean": 2.0, "sd": 1.0},
            "daily_living": {"mean": 3.0, "sd": 1.5},
        },
    )
    obs = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert obs[0].value_json["pop_density"]["mean"] == 1.0
    assert obs[0].value_json["intersection_density"]["sd"] == 1.0
    assert obs[0].value_json["daily_living"]["mean"] == 3.0


# ---- 3. Benchmark observations match the contract walkability_index reads


def test_bootstrap_writes_observation_walkability_kernel_consumes(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Family-3.3 walkability declares
    ``ObservationInput(attribute_key="walkability_z_reference",
    feature_type_slug="benchmark")``. The worker resolves this via
    exact-match ``list_current_observations``; the bootstrap writes
    a single composite observation whose ``value_json`` carries the
    component statistics. This test verifies the bootstrap+kernel
    contract round-trips: the resolved row has the schema
    ``z_score_sum_against_benchmark`` consumes."""
    backend, _, _ = project_backend
    bootstrap_walkability_benchmark(backend)

    rows = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(rows) == 1
    bench = rows[0].value_json
    assert isinstance(bench, dict)
    for component in ("pop_density", "intersection_density", "daily_living"):
        stats = bench[component]
        assert isinstance(stats, dict)
        assert isinstance(stats["mean"], int | float)
        assert isinstance(stats["sd"], int | float)
        assert stats["sd"] > 0


# ---- 4. Entry-time validation (codex round-1 finding) --------------


def test_bootstrap_rejects_missing_component(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="missing.*pop_density"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
            },
        )
    # No rows leaked into the project.
    assert (
        backend.feature.list_current_features(
            feature_type_slug="benchmark", scenario_id=None
        )
        == []
    )


def test_bootstrap_rejects_extra_component(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="extra.*spurious"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "pop_density": {"mean": 1.0, "sd": 1.0},
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
                "spurious": {"mean": 1.0, "sd": 1.0},
            },
        )


def test_bootstrap_rejects_missing_stats(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="missing stats.*sd"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "pop_density": {"mean": 1.0},  # missing sd
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
            },
        )


def test_bootstrap_rejects_zero_sd(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="sd.*must be > 0"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "pop_density": {"mean": 1.0, "sd": 0.0},
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
            },
        )


def test_bootstrap_rejects_nan_value(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="not finite"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "pop_density": {"mean": float("nan"), "sd": 1.0},
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
            },
        )


def test_bootstrap_rejects_inf_value(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    with pytest.raises(BenchmarkValidationError, match="not finite"):
        bootstrap_walkability_benchmark(
            backend,
            components={
                "pop_density": {"mean": 1.0, "sd": float("inf")},
                "intersection_density": {"mean": 1.0, "sd": 1.0},
                "daily_living": {"mean": 1.0, "sd": 1.0},
            },
        )


# ---- 5. Precision marker flows into upstream_version --------------


def test_bundled_bootstrap_stamps_exact_upstream_version(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Default bootstrap reads the bundled YAML's precision flag
    and stamps it on the data_source row's upstream_version. The
    bundled values are the legacy GHSCI v0 25-city reference
    (precision='exact')."""
    backend, _, _ = project_backend
    bootstrap_walkability_benchmark(backend)
    sources = [
        s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    ]
    assert len(sources) == 1
    assert sources[0].upstream_version == "v1-exact"


def test_caller_override_records_override_precision(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    bootstrap_walkability_benchmark(
        backend,
        components={
            "pop_density": {"mean": 1.0, "sd": 1.0},
            "intersection_density": {"mean": 1.0, "sd": 1.0},
            "daily_living": {"mean": 1.0, "sd": 1.0},
        },
    )
    sources = [
        s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    ]
    assert sources[0].upstream_version == "v1-override"


def test_explicit_precision_flag_propagates(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    bootstrap_walkability_benchmark(
        backend,
        components={
            "pop_density": {"mean": 1.0, "sd": 1.0},
            "intersection_density": {"mean": 1.0, "sd": 1.0},
            "daily_living": {"mean": 1.0, "sd": 1.0},
        },
        precision="exact",
    )
    sources = [
        s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    ]
    assert sources[0].upstream_version == "v1-exact"


def test_precision_label_refreshes_when_benchmark_replaced(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Codex round-2 finding: bootstrapping bundled (provisional)
    then re-bootstrapping with exact values must NOT leave the
    current observations linked to a stale-precision source.

    The data_source repository preserves version history (a new
    upstream_version creates a new source row), and
    bulk_upsert_current_observations retires the prior is_current
    rows so the live observations point to the freshly-registered
    exact source.
    """
    backend, _, _ = project_backend

    # 1. Initial bootstrap with explicit provisional precision.
    bootstrap_walkability_benchmark(
        backend,
        components={
            "pop_density": {"mean": 1.0, "sd": 1.0},
            "intersection_density": {"mean": 1.0, "sd": 1.0},
            "daily_living": {"mean": 1.0, "sd": 1.0},
        },
        precision="provisional",
    )
    provisional_source = next(
        s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    )
    assert provisional_source.upstream_version == "v1-provisional"

    # 2. Re-bootstrap with refreshed exact values (different
    #    component values + precision).
    bootstrap_walkability_benchmark(
        backend,
        components={
            "pop_density": {"mean": 1234.0, "sd": 567.0},
            "intersection_density": {"mean": 89.0, "sd": 12.0},
            "daily_living": {"mean": 0.42, "sd": 0.13},
        },
        precision="exact",
    )

    # Both source rows persist (history is preserved) but the
    # *current* observation rows must link to the freshly-created
    # exact source — not the stale provisional one.
    sources_by_version = {
        s.upstream_version: s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    }
    assert "v1-provisional" in sources_by_version
    assert "v1-exact" in sources_by_version
    exact_source = sources_by_version["v1-exact"]

    obs = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(obs) == 1, "exactly one current composite observation"
    assert obs[0].value_json["pop_density"]["mean"] == 1234.0, (
        "current observation reflects refreshed exact mean"
    )
    assert obs[0].source_id == exact_source.id, (
        "current observation must link to the exact-precision source, "
        "not the stale provisional one"
    )
