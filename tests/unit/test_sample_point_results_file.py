"""The per-point results file: one wide Parquet in the generation snapshot.

Sample-grain results are never stored as rows (``indicators/_ephemeral``). The
run holds them in memory, and at its end writes them once to
``sample_point_results.parquet``: ``feature_id`` plus one column per
sample-grain slug, the file's metadata naming each column's result set. A run
that reuses a set never recomputes it for the file: its column is copied from
the file that already holds it, and a file whose sets are all unchanged is kept.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorContext, IndicatorResultRow, ObservationInput
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.publication import ServingArtifactConfig
from ghsci.spatial.snapshots import (
    MANIFEST_NAME,
    RESULTS_NAME,
    SAMPLE_POINT_RESULTS_NAME,
    snapshots_root,
)
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.backends import open_backend
from tests._support.control_plane import seed_project
from tests._support.progress import plane_progress
from tests.integration.test_indicator_worker_m10_4a import _now, _seed_minimal_project

_SLUGS = {"spr_a": "metric_a", "spr_b": "metric_b"}
_GENERATION = "22222222-2222-2222-2222-222222222222"

calls: Counter[str] = Counter()


@pytest.fixture(autouse=True)
def _registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    calls.clear()
    # The tile build is not what is under test, and needs tippecanoe.
    monkeypatch.setattr(
        "ghsci.spatial.pmtiles.materialize_pmtiles", lambda **_kwargs: None
    )
    try:
        indicator_registry.clear()
        for slug, key in _SLUGS.items():
            _register(slug, key)
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


def _register(slug: str, key: str) -> None:
    @indicator(
        slug=slug,
        name=slug,
        computation_kind="direct",
        result_grain="sample_point",
        result_storage="intermediate",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(attribute_key=key, feature_type_slug="sample_point")
        },
    )
    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        calls[slug] += 1
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=obs.value_numeric,
                quality_flag="ok" if obs.value_numeric is not None else "null",
            )


class _Project:
    """A project with four sample points, two observations each, run by
    indicator-only orchestrator runs that publish a snapshot generation."""

    def __init__(self, backend: Any, plane: SqliteControlPlane, tmp: Path) -> None:
        self.tmp = tmp
        self.plane = plane
        self.generation = _GENERATION
        self.project_id = ProjectId(uuid4())
        config = make_project_config()
        backend.project_anchor.ensure(
            seed_project(plane.project_config, self.project_id, config)
        )
        self.snapshot = plane.project_config.create_snapshot(
            self.project_id, config, source="api", code_version="test"
        )
        self.project = backend.open_project_backend(self.project_id)
        _grid_type, _sp_type, _grids, self.points, self.source, self.run_id = (
            _seed_minimal_project(self.project)
        )
        self.project.indicator_catalog.sync(indicator_registry.to_manifest())
        self.observe("metric_a", [1.5, 2.5, 3.5, None])
        self.observe("metric_b", [10.0, 20.0, 30.0, 40.0])

    def observe(self, key: str, values: list[float | None]) -> None:
        self.project.observation.write_current_observations(
            [
                ObservationWrite(
                    feature_id=point.id,
                    attribute_key=key,
                    value_type="numeric",
                    value_numeric=value,
                    quality_flag="ok" if value is not None else "null",
                    source_id=self.source,
                    ingestion_run_id=self.run_id,
                    valid_from=_now(),
                )
                for point, value in zip(self.points, values, strict=True)
            ]
        )

    def run(self, bus: Any | None = None) -> str:
        final = Orchestrator(
            global_backend=plane_progress(
                self.plane, self.project_id, "indicator_computation"
            ),
            project_backend=self.project,
            project_id=self.project_id,
            config_snapshot_id=self.snapshot.id,
            scratch_dir=self.tmp / "scratch",
            artifact_dir=self.tmp / "artifacts",
            code_version="test",
            loader_classes=[],
            indicator_slugs=sorted(_SLUGS),
            sources={},
            event_bus=bus,
            serving=ServingArtifactConfig(
                pmtiles_enabled=True,
                snapshots_enabled=True,
                data_generation=self.generation,
            ),
        ).run()
        return str(final.status)

    @property
    def directory(self) -> Path:
        return snapshots_root(self.tmp / "artifacts") / self.generation

    def entry(self) -> Any:
        manifest = json.loads((self.directory / MANIFEST_NAME).read_text())
        return manifest["files"].get(SAMPLE_POINT_RESULTS_NAME)

    def table(self) -> dict[str, dict[str, float | None]]:
        """Column -> {feature id -> value}."""
        rows = pq.read_table(self.directory / SAMPLE_POINT_RESULTS_NAME).to_pylist()
        return {slug: {row["feature_id"]: row[slug] for row in rows} for slug in _SLUGS}

    def result_sets(self) -> dict[str, str]:
        metadata = pq.read_schema(self.directory / SAMPLE_POINT_RESULTS_NAME).metadata
        return {
            key.decode(): value.decode()
            for key, value in (metadata or {}).items()
            if key.decode() in _SLUGS
        }


@pytest.fixture
def project(plane: SqliteControlPlane, tmp_path: Path) -> Iterator[_Project]:
    with open_backend("duckdb", tmp_path / "home") as backend:
        yield _Project(backend, plane, tmp_path)


def test_a_fresh_run_writes_one_row_per_point_and_one_column_per_slug(
    project: _Project,
) -> None:
    assert project.run() == "succeeded"

    entry = project.entry()
    assert entry is not None and entry.get("identity")
    schema = pq.read_schema(project.directory / SAMPLE_POINT_RESULTS_NAME)
    assert schema.names == ["feature_id", "grid_id", "spr_a", "spr_b"]
    assert [str(f.type) for f in schema][1:] == ["string", "double", "double"]
    # each point's grid cell: its stored containment edge
    rows = pq.read_table(project.directory / SAMPLE_POINT_RESULTS_NAME).to_pylist()
    parents = project.project.feature_relationship.current_parent_by_child(
        relationship_kind="spatial_containment",
        child_type_slug="sample_point",
        parent_type_slug="grid_cell",
    )
    assert {r["feature_id"]: r["grid_id"] for r in rows} == {
        str(c): str(p) for c, p in parents.items()
    }
    ids = [str(point.id) for point in project.points]
    assert project.table() == {
        "spr_a": dict(zip(ids, [1.5, 2.5, 3.5, None], strict=True)),
        "spr_b": dict(zip(ids, [10.0, 20.0, 30.0, 40.0], strict=True)),
    }
    current = {
        slug: str(
            project.project.indicator_result.find_current_succeeded_result_set(
                indicator_slug=slug, scenario_id=None
            ).id
        )
        for slug in _SLUGS
    }
    assert project.result_sets() == current


def test_a_fully_reused_run_calls_no_kernel_and_keeps_the_file(
    project: _Project,
) -> None:
    project.run()
    before = (project.directory / SAMPLE_POINT_RESULTS_NAME).stat()
    calls.clear()

    assert project.run() == "succeeded"

    assert sum(calls.values()) == 0
    after = (project.directory / SAMPLE_POINT_RESULTS_NAME).stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_partly_reused_run_copies_the_reused_column(project: _Project) -> None:
    project.run()
    first = project.result_sets()
    project.observe("metric_b", [11.0, 21.0, 31.0, 41.0])
    calls.clear()

    assert project.run() == "succeeded"

    assert calls == Counter({"spr_b": 1}), "spr_a must be reused, not recomputed"
    second = project.result_sets()
    assert second["spr_a"] == first["spr_a"]
    assert second["spr_b"] != first["spr_b"]
    ids = [str(point.id) for point in project.points]
    assert project.table() == {
        "spr_a": dict(zip(ids, [1.5, 2.5, 3.5, None], strict=True)),
        "spr_b": dict(zip(ids, [11.0, 21.0, 31.0, 41.0], strict=True)),
    }


def test_a_reused_column_is_copied_from_an_earlier_generation(
    project: _Project,
) -> None:
    project.run()
    earlier = project.directory
    first = project.result_sets()
    project.generation = "33333333-3333-3333-3333-333333333333"
    project.observe("metric_b", [11.0, 21.0, 31.0, 41.0])
    calls.clear()

    assert project.run() == "succeeded"

    assert calls == Counter({"spr_b": 1}), "spr_a must be reused, not recomputed"
    assert project.directory != earlier
    assert (earlier / SAMPLE_POINT_RESULTS_NAME).exists()
    assert project.result_sets()["spr_a"] == first["spr_a"]
    ids = [str(point.id) for point in project.points]
    assert project.table()["spr_a"] == dict(
        zip(ids, [1.5, 2.5, 3.5, None], strict=True)
    )


def test_a_per_point_write_failure_keeps_the_rest_of_the_snapshot(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(_backend: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr("ghsci.spatial.snapshots._point_cells", _boom)

    assert project.run() == "succeeded"

    manifest = json.loads((project.directory / MANIFEST_NAME).read_text())
    assert RESULTS_NAME in manifest["files"]
    assert "OSError" in project.entry()["missing_reason"]
    assert not (project.directory / SAMPLE_POINT_RESULTS_NAME).exists()


def test_a_reused_column_no_file_holds_is_reported_missing(project: _Project) -> None:
    project.run()
    (project.directory / SAMPLE_POINT_RESULTS_NAME).unlink()
    project.observe("metric_b", [11.0, 21.0, 31.0, 41.0])
    calls.clear()

    assert project.run() == "succeeded"

    assert calls == Counter({"spr_b": 1})
    assert not (project.directory / SAMPLE_POINT_RESULTS_NAME).exists()
    assert "spr_a" in project.entry()["missing_reason"]


def test_a_cancelled_run_writes_no_file(project: _Project) -> None:
    class _CancelAfterFirstKernel:
        def request_cancel(self, run_id: Any) -> None:  # pragma: no cover
            pass

        def is_cancelled(self, run_id: Any) -> bool:
            return sum(calls.values()) > 0

        def __getattr__(self, name: str) -> Any:
            return lambda *args, **kwargs: None

    assert project.run(_CancelAfterFirstKernel()) == "cancelled"

    assert not (project.directory / SAMPLE_POINT_RESULTS_NAME).exists()
