"""Tier 2 — a loader may declare optional upstreams.

``docs/architecture/specs/loaders/*.md`` describe each loader's "Optional
upstreams": roles the loader reads when the project has them and goes without
otherwise. ``upstream_roles(spec, present)`` is the one place that rule lives;
every reader that follows upstreams asks it. Two toy loaders: ``b`` declares
``a`` as an optional upstream.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.assets.graph import build_graph, loader_node
from ghsci.loaders import (
    CuratedWriteBatch,
    LoaderContext,
    LoaderRunner,
    loader_registry,
    source_loader,
    topological_order,
    upstream_roles,
)
from ghsci.loaders.decorator import LoaderDefinitionError
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.dag import build_apply_dag
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

seen_by_hook: list[list[str]] = []


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


def _toy_loaders(*, a_fails: bool = False) -> tuple[type, type, list[dict[str, Any]]]:
    """``a`` (a root) and ``b`` (``a`` optional); ``seen`` records the
    upstreams each ``b.derive`` call received, ``seen_by_hook`` the roles its
    ``resolve_runtime_params`` hook received."""
    seen: list[dict[str, Any]] = []
    seen_by_hook.clear()

    @source_loader(
        provider="derived",
        integration_role="a",
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class A:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            if a_fails:
                raise RuntimeError("simulated failure of the optional upstream")
            return CuratedWriteBatch()

    @source_loader(
        provider="derived",
        integration_role="b",
        optional_upstream_loaders=["a"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class B:
        @classmethod
        def resolve_runtime_params(
            cls,
            params: dict[str, Any],
            upstreams: dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> dict[str, Any]:
            seen_by_hook.append(sorted(upstreams))
            return params

        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            seen.append(dict(upstreams))
            return CuratedWriteBatch()

    return A, B, seen


def _register_source(backend: Any, role: str) -> Any:
    return backend.source_catalog.register_or_get_source(
        slot_name=role,
        provider="x",
        storage_type="vector",
        integration_role="custom",
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    ).id


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        yield (
            global_backend,
            global_backend.open_project_backend(project_id),
            project_id,
        )


def _runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


def test_optional_upstream_absent(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """``a`` is registered but not selected: it is not pulled in, and ``b``
    runs without it."""
    A, B, seen = _toy_loaders()
    assert topological_order([B], registry=loader_registry) == [B]

    _, backend, project_id = backends
    results = _runner(backend, project_id, tmp_path).run(
        [B], sources={"b": _register_source(backend, "b")}
    )

    assert list(results) == ["b"]
    assert seen == [{}]
    assert seen_by_hook == [[]]


def test_optional_upstream_present_orders_and_passes(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    A, B, seen = _toy_loaders()
    assert topological_order([B, A], registry=loader_registry) == [A, B]

    _, backend, project_id = backends
    runner = _runner(backend, project_id, tmp_path)
    results = runner.run(
        [B, A],
        sources={
            "a": _register_source(backend, "a"),
            "b": _register_source(backend, "b"),
        },
    )

    assert list(results) == ["a", "b"]
    assert seen[0]["a"] is results["a"]
    assert seen_by_hook == [["a"]]

    # b's reuse key follows what a stored.
    def key(a_output: str) -> str:
        a_result = SimpleNamespace(output_identity=a_output, ingestion_run_id=None)
        return runner._compose_identity(  # noqa: SLF001
            B,
            spec=B.__loader_spec__,  # type: ignore[attr-defined]
            source_id=_register_source(backend, "b"),
            params={},
            results={"a": a_result},  # type: ignore[dict-item]
            record_span=lambda _name: None,
        ).input_fingerprint

    assert key("a-output-1") != key("a-output-2")


def test_present_optional_upstream_orders_against_the_alphabet() -> None:
    """The edge, not the role names, puts the optional upstream first."""

    @source_loader(
        provider="derived",
        integration_role="z",
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class Z:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    @source_loader(
        provider="derived",
        integration_role="y",
        optional_upstream_loaders=["z"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class Y:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    assert topological_order([Y, Z]) == [Z, Y]
    assert topological_order([Y], registry=loader_registry) == [Y]


def test_absent_optional_upstream_adds_no_identity_term(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Without ``a``, ``b``'s upstream identities are its required roles' alone,
    so a project without the optional source keeps its reuse key."""
    A, B, _ = _toy_loaders()
    _, backend, project_id = backends
    runner = _runner(backend, project_id, tmp_path)

    identity = runner._compose_identity(  # noqa: SLF001
        B,
        spec=B.__loader_spec__,  # type: ignore[attr-defined]
        source_id=_register_source(backend, "b"),
        params={},
        results={},
        record_span=lambda _name: None,
    )

    assert identity.upstream_identities == []
    assert upstream_roles(B.__loader_spec__, {}) == []  # type: ignore[attr-defined]


def test_failed_optional_upstream_does_not_block(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    A, B, seen = _toy_loaders(a_fails=True)
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="optional upstream",
        codename="optional-upstream",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    global_backend.project_config.save_intent(project_id, config)
    snap = global_backend.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )

    final = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[A, B],
        indicator_slugs=[],
        sources={
            "a": _register_source(project_backend, "a"),
            "b": _register_source(project_backend, "b"),
        },
        params_by_role={},
    ).run()

    by_role = {
        t.node_ref.split(".")[1]: t for t in global_backend.task.list_for_run(final.id)
    }
    assert by_role["a"].status == "failed"
    assert by_role["b"].status == "succeeded"
    assert seen == [{}]


def test_optional_and_required_must_be_disjoint() -> None:
    with pytest.raises(LoaderDefinitionError, match="optional"):

        @source_loader(
            provider="derived",
            integration_role="c",
            upstream_loaders=["a"],
            optional_upstream_loaders=["a"],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        )
        class C:
            def derive(self, ctx: object, upstreams: object) -> object:
                raise NotImplementedError


def test_optional_upstream_cannot_be_the_loader_itself() -> None:
    with pytest.raises(LoaderDefinitionError, match="itself"):

        @source_loader(
            provider="derived",
            integration_role="c",
            optional_upstream_loaders=["c"],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        )
        class C:
            def derive(self, ctx: object, upstreams: object) -> object:
                raise NotImplementedError


def test_asset_graph_edge_only_when_present() -> None:
    A, B, _ = _toy_loaders()
    a_spec = A.__loader_spec__  # type: ignore[attr-defined]
    b_spec = B.__loader_spec__  # type: ignore[attr-defined]

    with_a = build_graph({"a": a_spec, "b": b_spec}, {}, [])
    without_a = build_graph({"b": b_spec}, {}, [])

    assert with_a.parents[loader_node("b")] == {loader_node("a")}
    assert without_a.parents[loader_node("b")] == frozenset()


def test_download_task_waits_for_a_present_optional_upstream() -> None:
    A, B, _ = _toy_loaders()
    plan = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[A, B],
        indicator_slugs=[],
        downloads_source=lambda cls: cls is B,
    )
    download = next(t for t in plan.tasks if t.node_ref.endswith("b.download"))
    a_tid = plan.loader_task_ids[plan.loader_classes.index(A)]

    assert download.depends_on_task_ids == [a_tid]


@pytest.mark.parametrize("a_planned", [True, False])
def test_download_starts_once_a_planned_optional_upstream_ran(
    a_planned: bool,
) -> None:
    """The source download of ``b`` waits for ``a`` only when ``a`` is
    planned, and receives ``a``'s result. If ``a`` fails it never starts, and
    ``b`` fetches inline."""
    import concurrent.futures as cf

    A, B, _ = _toy_loaders()
    run_id = RunId(uuid4())
    plan = build_apply_dag(
        run_id=run_id,
        loader_classes=[A, B] if a_planned else [B],
        indicator_slugs=[],
        downloads_source=lambda cls: cls is B,
    )
    orch = Orchestrator(
        global_backend=object(),  # type: ignore[arg-type]
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        params_by_role={},
    )
    received: list[dict[str, Any]] = []
    orch._run_download = (  # type: ignore[method-assign]  # noqa: SLF001
        lambda run_id, cls, tid, params, upstreams: (
            received.append(upstreams) or "succeeded"
        )
    )
    started: dict[str, Any] = {}
    with cf.ThreadPoolExecutor(1) as pool:
        orch._start_downloads(run_id, plan, {}, started, pool)  # noqa: SLF001
        assert ("b" in started) is not a_planned
        a_result = object()
        orch._start_downloads(  # noqa: SLF001
            run_id, plan, {"a": a_result}, started, pool
        )
    assert received == [{"a": a_result} if a_planned else {}]
