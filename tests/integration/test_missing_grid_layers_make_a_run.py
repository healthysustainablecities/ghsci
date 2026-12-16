"""A project whose grid layers are gone is out of date, and the ordinary run makes
them again (ADR 0028, decision 12). Through the real server on both editions; only
the loaders are small ones."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient

import ghsci.code_version
import ghsci.loaders.builtins.urban_heat  # noqa: F401 - before the registry is set aside
from ghsci.api import create_app_from_deployment
from ghsci.loaders import CuratedWriteBatch, LoaderContext, source_loader
from ghsci.loaders.columnar import ColumnarObservations
from ghsci.orchestration.resolver import ResolvedApplyArgs
from ghsci.settings import RegionFromBounds
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_population_source, make_project_config
from tests._support.backends import CONTRACT_BACKENDS, POSTGRES_DSN_ENV
from tests._support.grid import grid_batch, grid_source, layer_write
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_loader_chain,
)
from tests._support.workflow_http import (
    seed_draft,
    start_workflow,
    wait_for_workflow,
)

pytestmark = pytest.mark.integration

DATA, INDICATORS = "data_preparation", "indicator_computation"
LAYER = "lst_c"
TARGET = {"target_phase": INDICATORS}


@pytest.fixture(params=CONTRACT_BACKENDS)
def kind(request: pytest.FixtureRequest) -> str:
    if request.param == "postgres" and not os.environ.get(POSTGRES_DSN_ENV):
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    return str(request.param)


class Server:
    """The app over one data directory."""

    def __init__(self, kind: str, home: Path) -> None:
        self.kind, self.home = kind, home
        storage = {"data_dir": str(home), "uploads_dir": str(home / "uploads")}
        self.schema = "ghsci_gap_" + hashlib.sha256(str(home).encode()).hexdigest()[:16]
        if kind == "postgres":
            storage |= {
                "backend": "postgres",
                "dsn": os.environ[POSTGRES_DSN_ENV],
                "schema_name": self.schema,
            }
        self.deployment = DeploymentConfig.model_validate(
            {
                "edition": "server" if kind == "postgres" else "community",
                "storage": storage,
                "cache": {"dir": str(home / "cache")},
                "executor": {
                    "worker_memory_limit_bytes": 0,
                    "worker_scratch_limit_bytes": 0,
                },
                "lineage": {"transport": "file", "file_path": str(home / "lineage")},
                "reporting": {"basemap": None},
            }
        )

    @contextmanager
    def open(self) -> Iterator[TestClient]:
        with TestClient(create_app_from_deployment(self.deployment)) as client:
            yield client

    def drop(self) -> None:
        if self.kind != "postgres":
            return
        import psycopg

        with psycopg.connect(os.environ[POSTGRES_DSN_ENV], autocommit=True) as admin:
            for suffix in ("_serving", "_curated", "_catalog", ""):
                admin.execute(f'DROP SCHEMA IF EXISTS "{self.schema}{suffix}" CASCADE')


@pytest.fixture
def server(kind: str, tmp_path: Path) -> Iterator[Server]:
    server = Server(kind, tmp_path)
    try:
        yield server
    finally:
        server.drop()


class Chain:
    """The loaders a run uses: the region, a grid of two squares with their people,
    and urban heat.
    ``heat`` is ``None`` for a project without it; ``False`` for a step that finds
    nothing and retires its layer."""

    def __init__(self) -> None:
        self.heat: float | bool | None = 30.0
        self.squares = {"a": (0, 0), "b": (0, 1)}
        self.before_heat: Callable[[], None] = lambda: None
        self.backend: Any = None
        self._args: dict[str, Any] | None = None

    def resolve(self, _config: Any, backend: Any, **_: Any) -> ResolvedApplyArgs:
        self.backend = backend
        if self._args is None:
            seeded = seed_backend_for_stub_chain(backend)
            region, _grid = stub_loader_chain(seeded)
            self._args = {
                "sources": {
                    "region": seeded["region_src"],
                    "raster_grid": grid_source(backend).id,
                    "urban_heat": grid_source(backend).id,
                },
                "loaders": [region, *self._loaders()],
            }
        loaders = self._args["loaders"]
        return ResolvedApplyArgs(
            loader_classes=loaders if self.heat is not None else loaders[:2],
            sources=self._args["sources"],
            params_by_role={"region": {}, "raster_grid": {}, "urban_heat": {}},
            network_mode="walking",
        )

    def _loaders(self) -> list[type]:
        chain = self

        @source_loader(
            provider="derived",
            integration_role="raster_grid",
            upstream_loaders=["region"],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
            produces_feature_types=["grid_cell"],
        )
        class _Grid:
            def derive(self, ctx: LoaderContext, upstreams: dict[str, Any]) -> Any:
                batch = grid_batch(chain.backend, chain.squares)
                squares = replace(batch.features, ingestion_run_id=ctx.ingestion_run_id)
                people = ColumnarObservations(
                    feature_idx=np.arange(2),
                    value_numeric=[10.0, 20.0],
                    quality_flag=["ok", "ok"],
                    lineage_json=[{}, {}],
                    attribute_key="population_total",
                    unit="people",
                    source_id=squares.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    valid_from=squares.valid_from,
                )
                return replace(batch, features=squares, observations=people)

        @source_loader(
            provider="derived",
            integration_role="urban_heat",
            upstream_loaders=["region", "raster_grid"],
            transformation_steps=["derive"],
            standardized_contract="raster_v1",
            produces_observation_keys=[LAYER],
            required=False,
        )
        class _Heat:
            def derive(
                self, ctx: LoaderContext, upstreams: dict[str, Any]
            ) -> CuratedWriteBatch:
                chain.before_heat()
                if not chain.heat:
                    return CuratedWriteBatch(
                        retired_observation_scopes=[("grid_cell", LAYER)]
                    )
                squares = chain.backend.feature.list_current_feature_ids(
                    feature_type_slug="grid_cell"
                )
                return CuratedWriteBatch(
                    grid_layers=[
                        layer_write(
                            chain.backend, LAYER, dict.fromkeys(squares, chain.heat)
                        )
                    ]
                )

        return [_Grid, _Heat]


@pytest.fixture
def chain(monkeypatch: pytest.MonkeyPatch) -> Iterator[Chain]:
    chain = Chain()
    with isolate_loaders():
        monkeypatch.setattr(
            "ghsci.orchestration.resolver.resolve_apply_args", chain.resolve
        )
        monkeypatch.setattr(
            "ghsci.workflow.launchers.should_use_worker", lambda _deployment, **_: False
        )
        yield chain


def _new_project(client: TestClient, home: Path) -> str:
    raster = home / "uploads" / "pop.tif"
    raster.parent.mkdir(parents=True, exist_ok=True)
    raster.write_bytes(b"never read")
    config = make_project_config(
        name="Gap",
        codename="gap",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        target_year=2024,
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False}
        ),
    )
    pid = str(uuid4())
    seed_draft(client, pid, config.model_dump(mode="json", by_alias=True))
    return pid


def _ordinary_run(client: TestClient, pid: str, **body: Any) -> list[str]:
    """The phases the run executed; none when there was nothing to do."""
    status, created = start_workflow(client, pid, **(body or TARGET))
    if status == 200:
        assert created["status"] == "nothing_to_do"
        return []
    assert status == 202, created
    state = wait_for_workflow(client, created["workflow_run_id"])
    errors = [(p["phase_key"], p["status"], p["error"]) for p in state["phases"]]
    assert state["status"] == "succeeded", errors
    return [p["phase_key"] for p in state["phases"] if p["in_run"]]


def _freshness(client: TestClient, pid: str) -> dict[str, str]:
    response = client.get(f"/api/v1/projects/{pid}/workflow-state")
    assert response.status_code == 200, response.text
    return {p["phase_key"]: p["freshness"] for p in response.json()["phases"]}


def _data_preparation(client: TestClient, pid: str) -> list[str]:
    return _ordinary_run(
        client, pid, scope="phase_only", start_phase=DATA, target_phase=DATA
    )


def _layers(client: TestClient, pid: str) -> Any:
    backend = client.app.state.backend  # type: ignore[attr-defined]
    return backend.open_project_backend(ProjectId(UUID(pid))).grid_layers


def _files(server: Server, pid: str) -> list[Path]:
    return sorted((server.home / "artifacts" / pid / "grid").glob("*.tif"))


CURRENT = {DATA: "current", INDICATORS: "current"}
OUT_OF_DATE = {DATA: "stale", INDICATORS: "blocked"}


def _assert_rebuilt_once(
    client: TestClient, pid: str, *, because: str = "missing_map_layers"
) -> None:
    assert _freshness(client, pid) == OUT_OF_DATE
    reasons = client.get(f"/api/v1/projects/{pid}/analysis/state").json()
    assert reasons["map_layers"]["reason_codes"] == [because]
    assert _ordinary_run(client, pid) == [DATA, INDICATORS]
    assert set(_layers(client, pid).values(LAYER).values()) == {30.0}
    assert _freshness(client, pid) == CURRENT
    assert _ordinary_run(client, pid) == []


def test_a_deleted_layer_file_is_made_again(server: Server, chain: Chain) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)
        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []

        [file] = _files(server, pid)
        file.unlink()

        _assert_rebuilt_once(client, pid)
        assert _files(server, pid) == [file]


def _forget_reuse(server: Server, client: TestClient, pid: str) -> None:
    """No loader finds its earlier result: each works again."""
    backend = client.app.state.backend  # type: ignore[attr-defined]
    project = backend.open_project_backend(ProjectId(UUID(pid)))
    if server.kind == "postgres":
        with project._connections.connection() as conn:
            conn.execute("DELETE FROM loader_output_manifest")
    else:
        project._con.execute("DELETE FROM catalog.loader_output_manifest")


def _back_to_before_the_layers(server: Server, client: TestClient, pid: str) -> None:
    """Leave ``pid`` as the migration to grid layers leaves a project: no grid record,
    no layer, no loader manifest, and an output that says nothing of its files."""
    backend = client.app.state.backend  # type: ignore[attr-defined]
    project = backend.open_project_backend(ProjectId(UUID(pid)))
    project.grid_layers._records.delete_inputs()
    project.grid_layers._records.put_grid(None)
    _forget_reuse(server, client, pid)
    for file in _files(server, pid):
        file.unlink()
    plane = client.app.state.control_plane._con  # type: ignore[attr-defined]
    plane.execute("UPDATE phase_outputs SET artifact_manifest_json = '{}'")


def test_an_upgraded_project_is_asked_to_run(server: Server, chain: Chain) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)

        _back_to_before_the_layers(server, client, pid)

        _assert_rebuilt_once(client, pid)


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Name the app's version; a server opened after it is that version."""
    current = ghsci.code_version.code_version

    def install(version: str) -> None:
        monkeypatch.setenv(ghsci.code_version.CODE_VERSION_ENV, version)
        current.cache_clear()

    yield install
    monkeypatch.undo()
    current.cache_clear()


def _cancelled_after_the_grid(client: TestClient, chain: Chain, pid: str) -> None:
    """Everything again, cancelled once the grid step has written its squares."""

    def cancel() -> None:
        active = client.get(f"/api/v1/projects/{pid}/workflow-state").json()
        run = active["workflow_run_id"]
        assert client.post(f"/api/v1/workflow-runs/{run}/cancel").status_code < 300
        raise RuntimeError("cancelled")

    chain.before_heat = cancel
    status, created = start_workflow(client, pid, **TARGET, recompute_policy="always")
    assert status == 202, created
    state = wait_for_workflow(client, created["workflow_run_id"])
    assert state["status"] == "cancelled"
    chain.before_heat = lambda: None


def test_a_rerun_by_an_updated_app_that_stops_is_out_of_date(
    server: Server, chain: Chain, release: Callable[[str], None]
) -> None:
    """The update writes other squares, so the stopped run dropped every layer; the
    files it recorded are still there and no setting changed."""
    release("one/1")
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)

    release("two/1")
    chain.squares = {"a": (0, 0), "b": (1, 1)}
    with server.open() as client:
        _forget_reuse(server, client, pid)
        _cancelled_after_the_grid(client, chain, pid)

        assert _layers(client, pid).keys() == []
        assert len(_files(server, pid)) == 1
        _assert_rebuilt_once(client, pid, because="previous_run_failed")


def test_a_rerun_by_the_same_app_that_stops_needs_no_other_run(
    server: Server, chain: Chain, release: Callable[[str], None]
) -> None:
    release("one/1")
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        _forget_reuse(server, client, pid)
        _cancelled_after_the_grid(client, chain, pid)

        assert set(_layers(client, pid).values(LAYER).values()) == {30.0}
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_a_new_project_has_never_run(server: Server, chain: Chain) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)

        assert client.get(f"/api/v1/projects/{pid}/workflow-state").json() is None
        state = client.get(f"/api/v1/projects/{pid}/analysis/state").json()
        assert state["map_layers"]["status"] == "missing"


@pytest.mark.parametrize("heat", [None, False])
def test_a_project_with_no_layer_is_current(
    server: Server, chain: Chain, heat: bool | None
) -> None:
    """Heat never selected, or a step that ran and found nothing to write."""
    chain.heat = heat
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)

        assert _files(server, pid) == []
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_a_layer_no_step_writes_any_more_is_not_asked_for_twice(
    server: Server, chain: Chain
) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        chain.heat = None
        _data_preparation(client, pid)
        [file] = _files(server, pid)
        file.unlink()

        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert _files(server, pid) == []
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_a_retired_layer_does_not_make_a_run(server: Server, chain: Chain) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        [file] = _files(server, pid)
        file.unlink()
        chain.heat = False

        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert _layers(client, pid).keys() == []
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_the_answer_needs_no_project_database(
    server: Server, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polled while a worker holds it: on the desktop the file is locked."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        [file] = _files(server, pid)
        backend = client.app.state.backend  # type: ignore[attr-defined]
        backend.close_project_backend(ProjectId(UUID(pid)))

        def refuse(*_: Any) -> Any:
            raise AssertionError("the project database was opened")

        with _held_by_another_process(server, pid), monkeypatch.context() as patched:
            patched.setattr(type(backend), "open_project_backend", refuse)
            assert _freshness(client, pid) == CURRENT
            assert _ordinary_run(client, pid) == []
            file.unlink()
            assert _freshness(client, pid) == OUT_OF_DATE


@contextmanager
def _held_by_another_process(server: Server, pid: str) -> Iterator[None]:
    if server.kind != "duckdb":
        yield
        return
    [path] = (server.home / "projects" / pid).glob("*.duckdb")
    worker = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys\n"
            "con = duckdb.connect(sys.argv[1])\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()",
            str(path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert worker.stdout is not None
        assert worker.stdout.readline() == "held\n"
        yield
    finally:
        worker.communicate()
