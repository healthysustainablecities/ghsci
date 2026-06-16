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


# ---- 6. Stale-row defense (codex M10 follow-ups round-1 finding) -----


def _benchmark_feature_with_obs(
    backend: Any,
    *,
    record_ref: str,
    value_type: str,
    value_json: Any | None = None,
    value_numeric: float | None = None,
    run: Any | None = None,
) -> Any:
    """Helper: create a second benchmark feature with one current
    observation at attribute_key='walkability_z_reference'.

    ``run`` shares the drift feature's ingestion run with the canonical
    bootstrap one. Orphan retirement keys on the ingestion run (the apply's
    run is authoritative for its source), so two coexisting benchmark
    features of the same source MUST share a run — a fresh run would mark the
    bootstrap one a prior-apply orphan and retire it. Defaults to a fresh
    run for callers that only write a single benchmark feature."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import FeatureWrite
    from ghsci.storage.interfaces.observation import ObservationWrite

    benchmark_type = backend.feature_type.upsert_feature_type(
        type_slug="benchmark",
        name="benchmark",
        geometry_family="point",
    )
    src = next(
        s
        for s in backend.source_catalog.list()
        if s.integration_role == "reference_benchmark"
    )
    run = run if run is not None else IngestionRunId(uuid4())
    [feat] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=benchmark_type.id,
                type_slug="benchmark",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex="010100000000000000000000000000000000000000",
                source_record_ref=record_ref,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=feat.id,
                attribute_key="walkability_z_reference",
                value_type=value_type,
                value_numeric=value_numeric,
                value_json=value_json,
                source_id=src.id,
                ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return feat


def test_kernel_filters_stale_numeric_row_keeps_composite(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """A stale current numeric row left over from a pre-refactor
    bootstrap (or operator drift) on a SECOND benchmark feature
    must NOT be consumed by the kernel — value_type/value_json
    shape filtering keeps only the canonical composite row.
    Verifies the defensive read added in M10 follow-ups round-1.
    """
    from ghsci.indicators.builtins._kernels import (
        z_score_sum_against_benchmark,
    )
    from ghsci.indicators.builtins._params import WalkabilityParams

    backend, _, _ = project_backend
    canonical = bootstrap_walkability_benchmark(backend)
    # Drift feature shares the canonical one's ingestion run so both stay
    # current (orphan retirement keys on the run — see _benchmark_feature_with_obs).
    _benchmark_feature_with_obs(
        backend,
        record_ref="walkability_25city_v0_legacy",
        value_type="numeric",
        value_numeric=0.123,
        run=canonical.ingestion_run_id,
    )
    obs = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(obs) == 2  # both rows present; kernel must filter

    # Build dummy upstream rows so the kernel reaches the benchmark
    # parsing path (we don't care about the z-sum value here, just
    # that the kernel runs without picking the stale numeric row).
    from uuid import uuid4 as _uuid4

    from ghsci.storage.ids import FeatureId

    sp = FeatureId(_uuid4())

    class _MinRow:
        def __init__(self, fid: Any, v: float) -> None:
            self.feature_id = fid
            self.value_numeric = v

    rows = list(
        z_score_sum_against_benchmark(
            {
                "pop_density": [_MinRow(sp, 11093.1)],
                "intersection_density": [_MinRow(sp, 98.44)],
                "daily_living": [_MinRow(sp, 1.028)],
            },
            benchmark_obs=obs,
            component_aliases=dict(WalkabilityParams().component_aliases),
        )
    )
    # Inputs match the bundled means exactly → z-sum is ~0.
    assert len(rows) == 1
    assert rows[0].value == pytest.approx(0.0, abs=1e-9)


def test_kernel_rejects_two_composite_benchmark_rows(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """If two current composite benchmark observations exist (e.g.,
    a duplicate benchmark feature each with its own composite row),
    the kernel must fail loud with an unambiguous error rather
    than silently picking one. Verifies the >1 valid-rows branch.
    """
    from ghsci.indicators.builtins._kernels import (
        z_score_sum_against_benchmark,
    )
    from ghsci.indicators.builtins._params import WalkabilityParams

    backend, _, _ = project_backend
    canonical = bootstrap_walkability_benchmark(backend)
    # Duplicate feature shares the canonical one's ingestion run so both stay
    # current (orphan retirement keys on the run — see _benchmark_feature_with_obs).
    _benchmark_feature_with_obs(
        backend,
        record_ref="walkability_25city_duplicate",
        value_type="object",
        value_json={
            "pop_density": {"mean": 1.0, "sd": 1.0},
            "intersection_density": {"mean": 1.0, "sd": 1.0},
            "daily_living": {"mean": 1.0, "sd": 1.0},
        },
        run=canonical.ingestion_run_id,
    )
    obs = backend.observation.list_current_observations(
        attribute_key="walkability_z_reference",
        feature_type_slug="benchmark",
        scenario_id=None,
    )
    assert len(obs) == 2

    with pytest.raises(ValueError, match="ambiguous benchmark"):
        list(
            z_score_sum_against_benchmark(
                {
                    "pop_density": [],
                    "intersection_density": [],
                    "daily_living": [],
                },
                benchmark_obs=obs,
                component_aliases=dict(WalkabilityParams().component_aliases),
            )
        )
