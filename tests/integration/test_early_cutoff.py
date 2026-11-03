"""Early cutoff: a recompute that stores the same values invalidates nothing.

A consumer indicator used to be keyed on its upstream's result set id and
input fingerprint. Both move whenever the upstream recomputes, and the
fingerprint carries the upstream's code identity, so an edit to one family
module that left its values exactly as they were recomputed every indicator
reading them. Consumers are now keyed on the digest of the values the upstream
stored (``values_sha256``), as build systems such as Bazel do. The digest may
stand in for the upstream's identity and nothing else: a consumer whose own
code, parameters or methodology changed still recomputes, and so does every
consumer of an upstream whose values moved.

Reuse is read from the counters the orchestrator persists on every task
(``reused_result_set`` for an indicator, ``rehydrated_noop`` and
``reused_ingestion`` for a loader), never from timing.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ghsci.indicators import _input_fingerprint, indicator_registry
from ghsci.indicators import worker as worker_module
from ghsci.indicators._values_digest import VALUES_DIGEST_KEY
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.loaders import _ingestion
from ghsci.orchestration import Orchestrator
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import (
    POPULATION_DENSITY_SLUGS,
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)
from tests.integration.test_indicator_worker_m10_4a import (
    _now,
    _seed_minimal_project,
)

pytestmark = pytest.mark.integration

_CELLS = "cutoff_cells"
_DOUBLED = "cutoff_doubled"
_POINTS = "cutoff_points"
_POINT_MEAN = "cutoff_point_mean"
_CHAIN = [_CELLS, _DOUBLED, _POINTS, _POINT_MEAN]
_PRODUCERS = {_CELLS, _POINTS}
_CONSUMERS = {_DOUBLED, _POINT_MEAN}

# What the producers multiply their input by: a test that wants an upstream to
# recompute to OTHER values changes it.
_SCALE = {"factor": 1.0}
# Consumers whose kernel raises: a run that must fail after its producers
# succeeded, leaving their new sets unpublished.
_FAILING: set[str] = set()


class _DoubledParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Changes nothing the kernel computes: only the consumer's own key.
    label: str = "a"


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001
        _SCALE["factor"] = 1.0
        _FAILING.clear()


def _register_chain() -> None:
    """Two producers, each with one consumer: a persisted grid-grain producer
    read as values, and a sample-grain compute intermediate rolled up to the
    grid (the rowless path, keyed through the rollup digests)."""
    indicator_registry.clear()

    @indicator(
        slug=_CELLS,
        name="cell metric",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="cell_metric", feature_type_slug="grid_cell"
            ),
        },
    )
    def cells(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0) * _SCALE["factor"],
            )

    @indicator(
        slug=_DOUBLED,
        name="cell metric doubled",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=100000.0,
        aggregation_method="mean",
        parameters=_DoubledParams,
        inputs={
            "cells": IndicatorResultInput(
                dependency_indicator_slug=_CELLS, projection="values"
            ),
        },
    )
    def doubled(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        if _DOUBLED in _FAILING:
            raise RuntimeError("induced consumer failure")
        for feature_id, value in inputs["cells"].items():
            yield IndicatorResultRow(feature_id=feature_id, value=2.0 * value)

    @indicator(
        slug=_POINTS,
        name="point metric",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric", feature_type_slug="sample_point"
            ),
        },
    )
    def points(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0) * _SCALE["factor"],
            )

    @indicator(
        slug=_POINT_MEAN,
        name="point metric, grid mean",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug=_POINTS,
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )
    def point_mean(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for parent_id, value in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=float(value))


@dataclass
class _Project:
    global_backend: Any
    backend: Any
    project_id: ProjectId
    snapshot_id: Any
    tmp_path: Path
    runs: int = 0

    def run(
        self,
        *,
        methodology: str = "legacy_v0",
        params_by_slug: dict[str, dict[str, Any]] | None = None,
        expect: str = "succeeded",
    ) -> dict[str, dict[str, int]]:
        """Run the chain once; return each indicator's persisted counters
        (none for a run expected not to succeed: the recorder asserts success)."""
        self.runs += 1
        recording = _RecordingBackend(self.global_backend)
        final = Orchestrator(
            global_backend=recording if expect == "succeeded" else self.global_backend,
            project_backend=self.backend,
            project_id=self.project_id,
            config_snapshot_id=self.snapshot_id,
            scratch_dir=self.tmp_path / f"scratch-{self.runs}",
            code_version="test",
            loader_classes=[],
            indicator_slugs=list(_CHAIN),
            sources={},
            methodology=methodology,
            params_by_slug=params_by_slug,
        ).run()
        assert final.status == expect, final
        return recording.task.counters

    def result_set(self, slug: str) -> Any:
        rs = self.backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug=slug, scenario_id=None
        )
        assert rs is not None
        return rs

    def values(self, slug: str) -> dict[Any, float | None]:
        return {
            row.feature_id: row.value_numeric
            for row in self.backend.indicator_result.list_results(
                self.result_set(slug).id
            )
        }


class _RecordingTasks:
    """The task repository, keeping the counters of the metrics the
    orchestrator hands it with every completed task. The workflow control
    plane persists those metrics in production; the DuckDB task table these
    tests run on predates them and drops them."""

    def __init__(self, tasks: Any) -> None:
        self._tasks = tasks
        self.counters: dict[str, dict[str, int]] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tasks, name)

    def complete_task(self, task_id: Any, **kwargs: Any) -> Any:
        row = self._tasks.complete_task(task_id, **kwargs)
        assert row.status == "succeeded", (row.node_ref, row.status, row.error)
        performance = kwargs.get("performance_json")
        assert performance is not None, row.node_ref
        self.counters[row.node_ref] = dict(performance.counters)
        return row


class _RecordingBackend:
    def __init__(self, backend: Any) -> None:
        self._backend = backend
        self.task = _RecordingTasks(backend.task)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._backend, name)


def _reused(counters: dict[str, dict[str, int]]) -> set[str]:
    return {slug for slug in _CHAIN if counters[slug].get("reused_result_set") == 1}


def _digest(result_set: Any) -> str:
    digest: str = result_set.lineage_json[VALUES_DIGEST_KEY]
    return digest


@pytest.fixture
def project(tmp_path: Path) -> Iterator[_Project]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        backend = global_backend.open_project_backend(project_id)
        config = make_project_config()
        global_backend.project_config.save_intent(project_id, config)
        snapshot = global_backend.project_config.create_snapshot(
            project_id, config, source="api", code_version="test"
        )
        _grid_type, _sp_type, grids, sps, src_id, run_id = _seed_minimal_project(
            backend
        )
        backend.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=feature.id,
                    attribute_key=key,
                    value_type="numeric",
                    value_numeric=value,
                    source_id=src_id,
                    ingestion_run_id=run_id,
                    valid_from=_now(),
                )
                for features, key, values in (
                    (sps, "metric", (4.1, 6.7, 10.3, 20.9)),
                    (grids, "cell_metric", (3.5, 8.25)),
                )
                for feature, value in zip(features, values, strict=True)
            ]
        )
        _register_chain()
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        yield _Project(global_backend, backend, project_id, snapshot.id, tmp_path)


def _edit_code(monkeypatch: pytest.MonkeyPatch, slugs: set[str], marker: str) -> None:
    """Give ``slugs`` a new code identity, as an edit to their module would,
    without changing what their kernels compute."""
    current = _input_fingerprint.indicator_code_version

    def edited(spec: Any) -> str:
        identity = current(spec)
        return f"{identity}+{marker}" if spec.slug in slugs else identity

    monkeypatch.setattr(_input_fingerprint, "indicator_code_version", edited)


# The worker keys an indicator on the structural reuse key when it can, and on
# the detailed fingerprint of its resolved inputs otherwise (scenario runs,
# shapes the cheap key cannot digest). Early cutoff must hold on both.
@pytest.fixture(params=["reuse_key", "detailed_fingerprint"])
def keyed_by(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "detailed_fingerprint":
        monkeypatch.setattr(worker_module, "compute_reuse_key", lambda *a, **k: None)
    return str(request.param)


@pytest.mark.usefixtures("keyed_by")
def test_an_upstream_recomputed_to_the_same_values_leaves_its_consumers_reused(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The done-when test: both producers recompute (their code identity moved)
    and store what they stored before, so neither consumer recomputes."""
    first = project.run()
    assert _reused(first) == set()
    before = {slug: project.result_set(slug) for slug in _CHAIN}
    consumer_values = {slug: project.values(slug) for slug in _CONSUMERS}

    assert _reused(project.run()) == set(_CHAIN), "an unchanged rerun reuses all"

    _edit_code(monkeypatch, _PRODUCERS, "refactored")
    after = project.run()

    assert _reused(after) == _CONSUMERS
    for slug in _PRODUCERS:
        recomputed = project.result_set(slug)
        assert recomputed.id != before[slug].id
        assert recomputed.input_fingerprint != before[slug].input_fingerprint
        assert _digest(recomputed) == _digest(before[slug])
    for slug in _CONSUMERS:
        assert project.result_set(slug).id == before[slug].id
        assert project.values(slug) == consumer_values[slug]


@pytest.mark.usefixtures("keyed_by")
def test_an_upstream_recomputed_to_other_values_recomputes_its_consumers(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.run()
    before = {slug: project.values(slug) for slug in _CONSUMERS}

    _SCALE["factor"] = 3.0
    _edit_code(monkeypatch, _PRODUCERS, "rescaled")
    after = project.run()

    assert _reused(after) == set()
    for slug in _CONSUMERS:
        assert project.values(slug) == {
            feature_id: pytest.approx(3.0 * value)
            for feature_id, value in before[slug].items()
        }


@pytest.mark.usefixtures("keyed_by")
def test_a_consumer_whose_own_code_changed_recomputes(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.run()

    _edit_code(monkeypatch, _CONSUMERS, "consumer-edit")
    assert _reused(project.run()) == _PRODUCERS

    # And when its upstream recomputed to identical values in the same deploy.
    _edit_code(monkeypatch, _PRODUCERS | _CONSUMERS, "both")
    assert _reused(project.run()) == set()


@pytest.mark.usefixtures("keyed_by")
def test_a_consumer_whose_parameters_changed_recomputes(project: _Project) -> None:
    project.run()
    counters = project.run(params_by_slug={_DOUBLED: {"label": "b"}})
    assert _reused(counters) == set(_CHAIN) - {_DOUBLED}


@pytest.mark.usefixtures("keyed_by")
def test_a_consumer_whose_methodology_changed_recomputes(project: _Project) -> None:
    """Every indicator's own parameters carry a non-default methodology, so its
    producers recompute, here to identical values. The consumers recompute all
    the same: an unchanged upstream digest stands in for the upstream's identity
    only, never for the consumer's own rules."""
    project.run()
    digests = {slug: _digest(project.result_set(slug)) for slug in _PRODUCERS}

    assert _reused(project.run(methodology="v1")) == set()
    for slug in _PRODUCERS:
        assert _digest(project.result_set(slug)) == digests[slug]


def _published(project: _Project, slug: str) -> Any:
    rs = project.backend.indicator_result.find_current_succeeded_result_set(
        indicator_slug=slug, scenario_id=None
    )
    assert rs is not None
    return rs


def _leave_newer_unpublished_producers(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """Publish the chain, then fail a run after both producers recomputed to
    other values: the newest succeeded producer sets are not the published
    ones. Back on the first run's code, the producers reuse their published
    sets. Returns those sets."""
    project.run()
    published = {slug: _published(project, slug) for slug in _CHAIN}

    original = _input_fingerprint.indicator_code_version
    _SCALE["factor"] = 3.0
    _edit_code(monkeypatch, _PRODUCERS, "rescaled")
    _FAILING.add(_DOUBLED)
    project.run(expect="partial_success")
    for slug in _PRODUCERS:
        newer = project.result_set(slug)
        assert newer.id != published[slug].id
        assert _digest(newer) != _digest(published[slug])
        assert _published(project, slug).id == published[slug].id

    _SCALE["factor"] = 1.0
    monkeypatch.setattr(_input_fingerprint, "indicator_code_version", original)
    _FAILING.clear()
    return published


@pytest.mark.usefixtures("keyed_by")
def test_a_consumer_is_keyed_on_the_upstream_set_of_its_own_run(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not on the newest succeeded one. A failed run leaves newer producer
    sets that were never published; the next run reuses the published ones,
    so its consumers must match the sets they were published with."""
    published = _leave_newer_unpublished_producers(project, monkeypatch)

    assert _reused(project.run()) == set(_CHAIN)
    for slug in _CHAIN:
        assert _published(project, slug).id == published[slug].id


@pytest.mark.usefixtures("keyed_by")
def test_a_recomputed_consumer_reads_the_upstream_set_of_its_own_run(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = _leave_newer_unpublished_producers(project, monkeypatch)
    expected = {
        row.feature_id: 2.0 * (row.value_numeric or 0.0)
        for row in project.backend.indicator_result.list_results(published[_CELLS].id)
    }

    counters = project.run(params_by_slug={_DOUBLED: {"label": "b"}})

    assert _reused(counters) == set(_CHAIN) - {_DOUBLED}
    rs = _published(project, _DOUBLED)
    assert {
        row.feature_id: row.value_numeric
        for row in project.backend.indicator_result.list_results(rs.id)
    } == expected


# ---- the data preparation phase and deploys, on the real chain ---------------

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}
_INDICATOR = "population_per_sqkm"


@dataclass
class _RealChain:
    global_backend: Any
    backend: Any
    orchestrator: Callable[[str, Any], Orchestrator]

    def indicator_set(self) -> Any:
        rs = self.backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug=_INDICATOR, scenario_id=None
        )
        assert rs is not None
        return rs

    def run(self, scratch: str) -> dict[str, dict[str, int]]:
        recording = _RecordingBackend(self.global_backend)
        final = self.orchestrator(scratch, recording).run()
        assert final.status == "succeeded", final
        return recording.task.counters


@pytest.fixture
def real_chain(tmp_path: Path) -> Iterator[_RealChain]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        config = make_project_config(
            name="early cutoff",
            codename="early-cutoff",
            region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
            population=make_population_source(
                preset="ghs_pop_2023a", params={"year": 2020}
            ),
        )
        global_backend.project_config.save_intent(project_id, config)
        snap = global_backend.project_config.create_snapshot(
            project_id, config, source="api", code_version="test"
        )
        seeded = seed_real_chain_backend(project_backend)
        raster = write_population_raster(tmp_path / "pop.tif", **_RASTER)

        def orchestrator(scratch: str, recording: Any) -> Orchestrator:
            return build_real_orchestrator(
                global_backend=recording,
                project_backend=project_backend,
                project_id=project_id,
                config_snapshot_id=snap.id,
                seeded=seeded,
                raster_path=raster,
                scratch_dir=tmp_path / scratch,
                bbox=_BBOX,
            )

        yield _RealChain(global_backend, project_backend, orchestrator)


def _clear_code_identity() -> None:
    """Forget the identities this process computed, as a new deploy starts."""
    _ingestion.loader_code_version.cache_clear()
    _input_fingerprint._shared_core_hash.cache_clear()  # noqa: SLF001
    _input_fingerprint._module_source_hash.cache_clear()  # noqa: SLF001


@pytest.fixture
def fresh_code_identity() -> Iterator[None]:
    _clear_code_identity()
    yield
    _clear_code_identity()


def _loaders(counters: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    # The chain's indicators: the density and the two results it divides.
    return {
        ref: c for ref, c in counters.items() if ref not in POPULATION_DENSITY_SLUGS
    }


_SRC = Path(_ingestion.__file__).resolve().parents[2]
# In both hashed closures: the storage code every loader writes through and
# every indicator reads through.
_STORAGE_MODULE = (_SRC / "ghsci/storage/duckdb/feature.py").resolve()


def _serve_edited(monkeypatch: pytest.MonkeyPatch, edit: Callable[[str], str]) -> None:
    """Make the code identity read ``_STORAGE_MODULE`` as ``edit`` leaves it,
    the way a deploy of that edit would; nothing that runs is changed."""
    read_bytes = Path.read_bytes

    def edited(self: Path) -> bytes:
        data = read_bytes(self)
        if self.resolve() != _STORAGE_MODULE:
            return data
        return edit(data.decode()).encode()

    monkeypatch.setattr(Path, "read_bytes", edited)
    _clear_code_identity()


def _reword_docstrings(text: str) -> str:
    lines = text.splitlines(keepends=True)
    docstrings = [
        node.body[0]
        for node in ast.walk(ast.parse(text))
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    ]
    assert docstrings
    for node in sorted(docstrings, key=lambda n: n.lineno, reverse=True):
        start, end = node.lineno - 1, (node.end_lineno or node.lineno) - 1
        indent = lines[start][: node.col_offset]
        lines[start : end + 1] = [f'{indent}"""Reworded."""  # and commented\n']
    return "".join(lines)


@pytest.mark.usefixtures("fresh_code_identity")
def test_a_docstring_only_deploy_reuses_every_loader_and_indicator(
    real_chain: _RealChain, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = real_chain.run("first")
    assert first[_INDICATOR].get("reused_result_set") is None

    _serve_edited(monkeypatch, _reword_docstrings)
    after = real_chain.run("docstrings")

    loaders = _loaders(after)
    assert loaders and all(c.get("rehydrated_noop") == 1 for c in loaders.values()), (
        loaders
    )
    assert after[_INDICATOR].get("reused_result_set") == 1


@pytest.mark.usefixtures("fresh_code_identity")
def test_a_code_edit_to_shared_storage_code_recomputes_to_the_same_values(
    real_chain: _RealChain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The negative of the docstring deploy, and the parity check: every loader
    and the indicator run again, and the indicator stores the same values."""
    real_chain.run("first")
    before = real_chain.indicator_set()

    _serve_edited(monkeypatch, lambda text: text + "\n_PROBE = 1\n")
    after = real_chain.run("edited")

    loaders = _loaders(after)
    assert loaders and not any(c.get("reused_ingestion") for c in loaders.values())
    assert after[_INDICATOR].get("reused_result_set") is None
    recomputed = real_chain.indicator_set()
    assert recomputed.id != before.id
    assert _digest(recomputed) == _digest(before)


@pytest.mark.usefixtures("fresh_code_identity")
def test_data_preparation_recomputed_to_the_same_rows_leaves_indicators_reused(
    real_chain: _RealChain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upstream phase recomputes: every loader gets a new identity and runs
    its whole data path. It writes the rows already stored, which the canonical
    writes keep as they are, so the indicator is not invalidated."""
    real_chain.run("first")

    monkeypatch.setattr(
        _ingestion, "loader_code_version", lambda cls: f"{cls.__name__}-edited"
    )
    after = real_chain.run("loaders")

    loaders = _loaders(after)
    assert loaders
    for counters in loaders.values():
        assert not counters.get("reused_ingestion"), counters
        assert counters.get("features", 0) > 0, counters
    assert after[_INDICATOR].get("reused_result_set") == 1


@pytest.mark.usefixtures("fresh_code_identity")
def test_an_upstream_loader_recomputed_to_the_same_rows_leaves_its_consumers_reused(
    real_chain: _RealChain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The early-cutoff rule between loaders: a consumer is keyed on what its
    upstream stored, not on the run that stored it. Only the region's code
    moves; it runs its whole data path and writes the rows already stored, so
    the grid's key is as it was and the grid is reused, not recomputed."""
    from ghsci.loaders.builtins.region import RegionLoader

    real_chain.run("first")

    current = _ingestion.loader_code_version
    monkeypatch.setattr(
        _ingestion,
        "loader_code_version",
        lambda cls: "region-edited" if cls is RegionLoader else current(cls),
    )
    after = real_chain.run("region")

    loaders = _loaders(after)
    region = next(c for ref, c in loaders.items() if ".region." in ref)
    grid = next(c for ref, c in loaders.items() if ".raster_grid." in ref)
    assert not region.get("reused_ingestion"), region
    assert grid.get("reused_ingestion") == 1, grid
    assert after[_INDICATOR].get("reused_result_set") == 1
