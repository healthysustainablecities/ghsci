"""A project whose grid layers are gone is out of date, and the ordinary run makes
them again (ADR 0028, decision 12). Through the real server on both editions; only
the loaders are small ones."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

import ghsci
import ghsci.loaders.builtins.urban_heat  # noqa: F401 - before the registry is set aside
from ghsci.api import create_app_from_deployment
from ghsci.indicators import IndicatorWorker
from ghsci.loaders import CuratedWriteBatch, LoaderContext, source_loader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver import ResolvedApplyArgs
from ghsci.settings import RegionFromBounds
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial.snapshots import published_result_sets
from ghsci.storage import grid_layers
from ghsci.storage.ids import IndicatorResultGenerationId, ProjectId
from ghsci.testing import make_population_source, make_project_config
from tests._support.backends import POSTGRES_DSN_ENV, _unique_schema
from tests._support.geotiff import tiny_geotiff
from tests._support.grid import grid_batch, grid_source, layer_write
from tests._support.progress import plane_progress
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_loader_chain,
)
from tests._support.workflow_http import (
    phase_of,
    seed_draft,
    start_workflow,
    wait_for_workflow,
)

pytestmark = pytest.mark.integration

DATA, INDICATORS = "data_preparation", "indicator_computation"
LAYER = "lst_c"
TARGET = {"target_phase": INDICATORS}
AGAIN = {**TARGET, "recompute_policy": "always"}


# Minutes of CI time an edition. They differ only in the repositories, which have
# contract tests, so a pull request runs the server edition and nightly both.
@pytest.fixture(params=[pytest.param("duckdb", marks=pytest.mark.slow), "postgres"])
def kind(request: pytest.FixtureRequest) -> str:
    if request.param == "postgres" and not os.environ.get(POSTGRES_DSN_ENV):
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    return str(request.param)


class Server:
    """The app over one data directory."""

    def __init__(self, kind: str, home: Path) -> None:
        self.kind, self.home = kind, home
        storage = {"data_dir": str(home), "uploads_dir": str(home / "uploads")}
        self.schema = _unique_schema(home)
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
                # As the real grid declares it, which the regional figures need.
                chain.backend.feature_type.upsert_feature_type(
                    type_slug="grid_cell",
                    name="Grid cell",
                    geometry_family="polygon",
                    parent_type_slug="region",
                )
                squares = replace(batch.features, ingestion_run_id=ctx.ingestion_run_id)
                people = dict(zip(squares.ids, (10.0, 20.0), strict=True))
                layer = layer_write(chain.backend, "population_total", people)
                return replace(batch, features=squares, grid_layers=[layer])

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
                    return CuratedWriteBatch(retired_grid_layers=[LAYER])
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
    raster.write_bytes(tiny_geotiff())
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


def _heat_files(server: Server, client: TestClient, pid: str) -> list[Path]:
    """The file the heat layer's row names, if it is there."""
    row = _layers(client, pid).input(LAYER)
    return [file for file in _files(server, pid) if row and file.stem == row.digest]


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

        [file] = _heat_files(server, client, pid)
        file.unlink()

        _assert_rebuilt_once(client, pid)
        assert _heat_files(server, client, pid) == [file]


def test_a_lost_result_file_is_computed_again(server: Server, chain: Chain) -> None:
    """The file of a published result: the data stands, the indicators do not."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        backend = client.app.state.backend  # type: ignore[attr-defined]
        project = backend.open_project_backend(ProjectId(UUID(pid)))

        [before] = [
            s
            for s in published_result_sets(project)
            if s.indicator_slug == "population_per_sqkm"
        ]
        values = project.grid_layers.result_values(before)
        assert values
        [file] = [f for f in _files(server, pid) if f.stem == before.grid_layer_digest]
        file.unlink()

        assert _freshness(client, pid) == {DATA: "current", INDICATORS: "stale"}
        assert _ordinary_run(client, pid) == [INDICATORS]

        # The same values: nothing was withdrawn to make the file again.
        assert before in published_result_sets(project)
        assert project.grid_layers.result_values(before) == values
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def _serve_only(client: TestClient, pid: str, slug: str) -> None:
    """Of the published results, only the one of ``slug``."""
    backend = client.app.state.backend  # type: ignore[attr-defined]
    project = backend.open_project_backend(ProjectId(UUID(pid)))
    [kept] = [s for s in published_result_sets(project) if s.indicator_slug == slug]
    project.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=None,
        network_mode=kept.network_mode,
        config_snapshot_id=kept.config_snapshot_id,
        result_set_ids=[kept.id],
        published_at=datetime.now(UTC),
    )
    assert published_result_sets(project) == [kept]


def _break(patched: pytest.MonkeyPatch, broken: str) -> None:
    """The indicator ``broken`` fails."""
    run = IndicatorWorker.run_indicator

    def run_indicator(self: Any, slug: str, **options: Any) -> Any:
        if slug == broken:
            raise RuntimeError("a bug")
        return run(self, slug, **options)

    patched.setattr(IndicatorWorker, "run_indicator", run_indicator)


@pytest.mark.parametrize(
    "before",
    ["no results", "results of another grid", "city results of another grid"],
)
def test_a_failed_indicator_does_not_hide_the_others(
    server: Server, chain: Chain, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """There is nothing of this grid to keep showing, and the phase is done: no later
    run would bring the others back."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        if before != "no results":
            _ordinary_run(client, pid)
            if before.startswith("city"):
                _serve_only(client, pid, "region_population")
            chain.squares = {"a": (0, 0), "b": (1, 1)}
            _forget_reuse(server, client, pid)

        with monkeypatch.context() as patched:
            _break(patched, "region_population")
            assert _ordinary_run(client, pid, **AGAIN) == [DATA, INDICATORS]

        assert _listed(client, pid, "grid_population")["computed"]
        assert "grid_population" in _mapped(client, pid)
        assert not _listed(client, pid, "region_population")["computed"]
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


@pytest.mark.parametrize("scenario", [False, True])
def test_a_run_that_fails_in_part_serves_what_it_computed(
    server: Server,
    chain: Chain,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scenario: bool,
) -> None:
    """Never a mix with the run before it. One in which everything failed leaves
    the results on show."""
    everything = ["grid_population", "grid_area_sqkm", "region_population"]
    with server.open() as client:
        pid = _new_project(client, server.home)
        _data_preparation(client, pid)
        project_id = ProjectId(UUID(pid))
        state = client.app.state  # type: ignore[attr-defined]
        project = state.backend.open_project_backend(project_id)
        snapshot = state.control_plane.project_config.list_snapshots(project_id)[0].id
        scenario_id = (
            project.scenario.create_scenario(
                project_id=project_id, name="greener", config_snapshot_id=snapshot
            )
            if scenario
            else None
        )

        def run(slugs: list[str], broken: str | None = None) -> dict[str, Any]:
            """The run's indicators, then what is served."""
            with monkeypatch.context() as patched:
                if broken is not None:
                    _break(patched, broken)
                Orchestrator(
                    global_backend=plane_progress(
                        state.control_plane, project_id, INDICATORS
                    ),
                    project_backend=project,
                    project_id=project_id,
                    config_snapshot_id=snapshot,
                    scratch_dir=tmp_path / "scratch",
                    code_version=str(uuid4()),
                    loader_classes=[],
                    indicator_slugs=slugs,
                    sources={},
                    params_by_role={},
                    scenario_id=scenario_id,
                ).run()
            return {
                slug: found.id
                for slug, found in (
                    project.indicator_result.current_succeeded_sets_by_slug(
                        network_mode=None, scenario_id=scenario_id
                    ).items()
                )
            }

        first = run(everything, broken="region_population")
        assert first.keys() == {"grid_population", "grid_area_sqkm"}
        served = run(everything)
        assert served.keys() == set(everything)

        partly = run(everything, broken="region_population")
        assert partly.keys() == {"grid_population", "grid_area_sqkm"}
        assert run(["region_population"], broken="region_population") == partly


@pytest.mark.parametrize("in_a_worker", [False, True])
def test_a_partly_failed_run_resumes_after_it_published(
    server: Server, chain: Chain, monkeypatch: pytest.MonkeyPatch, in_a_worker: bool
) -> None:
    """The app stops between the results going live and the map's files. What was
    published cannot change, so the indicator that failed stays failed when the run
    is taken up again, also when it would now succeed."""

    class Stopped(BaseException):
        pass

    stopped = threading.Event()

    def stop(_: Any) -> None:
        stopped.set()
        raise Stopped

    failed = "region_population"
    with server.open() as client:
        pid = _new_project(client, server.home)
        _data_preparation(client, pid)
        with monkeypatch.context() as patched:
            _break(patched, failed)
            patched.setattr(Orchestrator, "_publish_rasters", stop)
            status, created = start_workflow(client, pid, **TARGET)
            assert status == 202, created
            run = created["workflow_run_id"]
            assert stopped.wait(30)

    monkeypatch.setattr(
        "ghsci.workflow.launchers.should_use_worker",
        lambda _deployment, **_: in_a_worker,
    )
    # The worker runs this checkout, also where another one is installed.
    monkeypatch.setenv("PYTHONPATH", str(Path(ghsci.__file__).parents[1]))
    with server.open() as client:
        state = wait_for_workflow(client, run)
        phase = phase_of(state, INDICATORS)
        assert (state["status"], phase["status"]) == ("succeeded", "succeeded"), phase
        assert phase["error"] == f"{failed}: a bug"
        assert "grid_population" in _mapped(client, pid)
        assert not _listed(client, pid, failed)["computed"]
        _ordinary_run(
            client,
            pid,
            scope="phase_only",
            start_phase=INDICATORS,
            target_phase=INDICATORS,
        )
        assert _listed(client, pid, failed)["computed"]


@pytest.mark.parametrize("failing", ["another indicator", "the layer's write"])
def test_a_lost_result_comes_back_when_a_run_goes_badly(
    server: Server, chain: Chain, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """A failure elsewhere does not keep it from coming back. When it is the lost
    result that fails, it is not computed, like any other, until a run succeeds."""
    slug = "population_per_sqkm"
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        result = _listed(client, pid, slug)["result_set_id"]
        backend = client.app.state.backend  # type: ignore[attr-defined]
        project = backend.open_project_backend(ProjectId(UUID(pid)))
        lost = project.indicator_result.get_result_set(UUID(result)).grid_layer_digest
        [file] = [f for f in _files(server, pid) if f.stem == lost]
        file.unlink()

        with monkeypatch.context() as patched:
            if failing == "another indicator":
                _break(patched, "region_population")
            else:

                def full(*_: Any) -> None:
                    raise OSError("is the disk full?")

                patched.setattr(grid_layers, "write_grid_file", full)
            assert _ordinary_run(client, pid) == [INDICATORS]

        if failing == "the layer's write":
            assert not _listed(client, pid, slug)["computed"]
            assert _freshness(client, pid) == CURRENT
            assert _ordinary_run(client, pid, **AGAIN) == [DATA, INDICATORS]
        assert file.is_file()
        assert _listed(client, pid, slug)["result_set_id"] == result
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_a_damaged_layer_is_named_repaired_and_made_again(
    server: Server, chain: Chain
) -> None:
    """A damaged file leaves its phase current, so no run would make it again: the
    repair removes it, and the ordinary run does the rest."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        integrity = f"/api/v1/projects/{pid}/curated-integrity"

        def unreadable(response: Any) -> dict[str, str]:
            assert response.status_code == 200, response.text
            layers = response.json()["unreadable_grid_layers"]
            return {layer["name"]: layer["problem"] for layer in layers}

        assert unreadable(client.get(integrity)) == {}

        [heat] = _heat_files(server, client, pid)
        heat.write_bytes(heat.read_bytes()[:-100])
        slug = "population_per_sqkm"
        result = _listed(client, pid, slug)["result_set_id"]
        project = client.app.state.backend.open_project_backend(  # type: ignore[attr-defined]
            ProjectId(UUID(pid))
        )
        found = project.indicator_result.get_result_set(UUID(result))
        [lost] = [f for f in _files(server, pid) if f.stem == found.grid_layer_digest]
        lost.unlink()
        assert _freshness(client, pid)[DATA] == "current"

        seen = unreadable(client.get(integrity))
        assert seen[LAYER] == "damaged"
        assert seen[f"{slug} ({found.network_mode})"] == "missing"
        others = set(_files(server, pid)) - {heat}

        assert set(unreadable(client.post(f"{integrity}/repair")).values()) == {
            "missing"
        }
        assert set(_files(server, pid)) == others
        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert unreadable(client.get(integrity)) == {}
        assert _heat_files(server, client, pid) == [heat]


def test_the_repair_keeps_a_file_it_may_not_read(server: Server, chain: Chain) -> None:
    """Restored with another owner, say: the values may well be good."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        damaged, *_ = files = _files(server, pid)
        [heat] = _heat_files(server, client, pid)
        if damaged == heat:
            damaged = files[1]
        damaged.write_bytes(b"cut")
        heat.chmod(0)
        try:
            repaired = client.post(f"/api/v1/projects/{pid}/curated-integrity/repair")
        finally:
            heat.chmod(0o644)

        assert repaired.status_code == 200, repaired.text
        left = repaired.json()["unreadable_grid_layers"]
        assert {"name": LAYER, "problem": "damaged"} in left
        assert set(_files(server, pid)) == set(files) - {damaged}
        assert set(_layers(client, pid).values(LAYER).values()) == {30.0}


def test_cleared_results_leave_no_file(server: Server, chain: Chain) -> None:
    """The rows, the files that held the values and the map's records go together;
    the inputs and their maps stay."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _data_preparation(client, pid)
        root = server.home / "artifacts" / pid

        def on_disk() -> set[str]:
            return {
                str(p.relative_to(root))
                for d in ("grid", "rasters")
                for p in (root / d).iterdir()
            }

        prepared = on_disk()
        _ordinary_run(client, pid)
        assert on_disk() > prepared

        response = client.delete(f"/api/v1/projects/{pid}/indicator-results")

        assert response.status_code == 204, response.text
        assert on_disk() == prepared


def _listed(client: TestClient, pid: str, slug: str) -> dict[str, Any]:
    items = client.get(f"/api/v1/projects/{pid}/indicators").json()["items"]
    [item] = [i for i in items if i["slug"] == slug]
    return dict(item)


def _mapped(client: TestClient, pid: str) -> set[str]:
    """The indicators of the grid the workspace offers the map."""
    manifest = client.get(f"/api/v1/projects/{pid}/workspace").json()
    return {i["slug"] for i in manifest["map_indicators"]["items"]}


def test_the_api_reads_a_grid_result_from_its_layer(
    server: Server, chain: Chain
) -> None:
    """The same numbers in both editions, in every format."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        result = _listed(client, pid, "grid_population")["result_set_id"]
        squares = {
            f["properties"]["feature_id"]: f["properties"]["value"]
            for f in client.get(
                f"/api/v1/projects/{pid}/indicator-results/{result}/export",
                params={"format": "geojson"},
            ).json()["features"]
        }
        assert sorted(squares.values()) == [10.0, 20.0]

        def read(what: str, **params: Any) -> Any:
            response = client.get(
                f"/api/v1/projects/{pid}/indicator-results/{result}/{what}",
                params=params,
            )
            assert response.status_code == 200, response.text
            return response

        assert read("values").json()["values"] == squares
        rows = [
            line.split(",")[:2]
            for line in read("export", format="csv").text.splitlines()[1:]
        ]
        assert {fid: float(value) for fid, value in rows} == squares
        summary = read("values", format="summary").json()
        assert (summary["finite_count"], summary["min"], summary["max"]) == (2, 10, 20)
        classes = read("values", format="classes", breaks=[15.0]).json()
        assert (classes["cells"], classes["population"]) == ([1, 1], [10.0, 20.0])
        assert "grid_population" in _mapped(client, pid)


def test_results_of_an_old_grid_are_not_shown(server: Server, chain: Chain) -> None:
    """The data is prepared again with other squares; the indicators have not run."""
    slug = "grid_population"
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        result = _listed(client, pid, slug)["result_set_id"]
        city = _listed(client, pid, "region_population")
        assert city["computed"]

        chain.squares = {"a": (0, 0), "b": (1, 1)}
        _forget_reuse(server, client, pid)
        _data_preparation(client, pid)

        item = _listed(client, pid, slug)
        assert (item["computed"], item["result_set_id"]) == (False, None)
        assert _listed(client, pid, "region_population") == city  # it has its rows
        assert _mapped(client, pid) == set()
        for what in ("values", "export"):
            response = client.get(
                f"/api/v1/projects/{pid}/indicator-results/{result}/{what}"
            )
            assert response.status_code == 409, response.text
            assert response.json()["code"] == "grid_layer_unavailable"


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
    no layer, no result, no loader manifest, and an output that says nothing of its files."""
    backend = client.app.state.backend  # type: ignore[attr-defined]
    project = backend.open_project_backend(ProjectId(UUID(pid)))
    project.indicator_result.delete_all()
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
    """The update writes other squares, so the stopped run dropped the heat layer; the
    files it recorded are still there and no setting changed."""
    release("one/1")
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        recorded = set(_files(server, pid))

    release("two/1")
    chain.squares = {"a": (0, 0), "b": (1, 1)}
    with server.open() as client:
        _forget_reuse(server, client, pid)
        _cancelled_after_the_grid(client, chain, pid)

        assert _layers(client, pid).keys() == ["population_total"]
        assert recorded <= set(_files(server, pid))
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
def test_a_project_without_heat_is_current(
    server: Server, chain: Chain, heat: bool | None
) -> None:
    """Heat never selected, or a step that ran and found nothing to write."""
    chain.heat = heat
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)

        assert _heat_files(server, client, pid) == []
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
        [file] = _heat_files(server, client, pid)
        file.unlink()

        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert _heat_files(server, client, pid) == []
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_a_retired_layer_does_not_make_a_run(server: Server, chain: Chain) -> None:
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        [file] = _heat_files(server, client, pid)
        file.unlink()
        chain.heat = False

        assert _ordinary_run(client, pid) == [DATA, INDICATORS]
        assert _layers(client, pid).keys() == ["population_total"]
        assert _freshness(client, pid) == CURRENT
        assert _ordinary_run(client, pid) == []


def test_the_answer_needs_no_project_database(
    server: Server, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polled while a worker holds it: on the desktop the file is locked."""
    with server.open() as client:
        pid = _new_project(client, server.home)
        _ordinary_run(client, pid)
        [file] = _heat_files(server, client, pid)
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
