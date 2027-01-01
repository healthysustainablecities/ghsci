"""The heat loaders through real re-applies, under ``legacy_open`` with every read
offline (``tests._support.legacy_heat_offline``).

``heat_season`` and the two hot-season layers each write one feature, and
``UrbanHeatLoader`` values only, on features other loaders keep. Reuse skips
``derive``: what a loader reads there has to be in its key, or new imagery goes unseen.
A failed heat step must not fail the run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
from ghsci.loaders.builtins.hot_season import (
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.builtins.urban_heat import (
    CELL_KEYS,
    SEASON_KEYS,
    UrbanHeatLoader,
)
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import (
    HEAT_FEATURE_TYPES,
    _retire_heat_of_other_method,
    provision_apply,
)
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.legacy_heat_offline import offline
from tests._support.progress import phase_tasks, plane_progress, run_status
from tests._support.real_chain import write_population_raster

_ON = make_project_config(urban_heat=UrbanHeatConfig(method="legacy_open"))
_LAYERS = ("landsat_hot_season", "s2_hot_season")
_HEAT = ("heat_season", *_LAYERS, "urban_heat")
_ROLES = ("region", "raster_grid", *_HEAT)
_METHOD = {"method": "legacy_open"}
#: Every run of the test in progress, so its tasks can be read back.
_RUNS: list[Any] = []


@pytest.fixture(autouse=True)
def _no_runs() -> None:
    _RUNS.clear()


@pytest.fixture
def backends(
    tmp_path: Path, plane: SqliteControlPlane
) -> Iterator[tuple[Any, Any, ProjectId, SqliteControlPlane]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        yield global_backend, project_backend, project_id, plane


def _apply(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    scratch: str,
    expect: str = "succeeded",
    *,
    cache: Path | None = None,
) -> None:
    global_backend, project_backend, project_id, plane = backends
    seed_project(plane.project_config, project_id, _ON)
    snapshot = plane.project_config.create_snapshot(
        project_id, _ON, source="api", code_version="test"
    )
    with project_backend.unit_of_work():
        provisioned = provision_apply(_ON, project_backend)
    ft, src = provisioned.feature_type_ids, provisioned.sources
    west, south, east, north = s2.utm_box(0, 400).bounds
    raster = write_population_raster(
        tmp_path / "pop.tif",
        shape=(2, 2),
        origin=(west, north),
        pixel=max(east - west, north - south) / 2,
    )
    run = Orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        scratch_dir=tmp_path / scratch,
        code_version="test",
        # durable, as every real run has it
        artifact_dir=tmp_path / "art",
        cache_dir=cache,
        cache_catalog_path=plane.path if cache else None,
        loader_classes=[
            RegionLoader,
            RasterGridLoader,
            HeatSeasonLoader,
            LandsatHotSeasonLoader,
            S2HotSeasonLoader,
            UrbanHeatLoader,
        ],
        indicator_slugs=[],
        sources={role: src[role] for role in _ROLES},
        params_by_role={
            "region": {
                "bounds": {"bbox": (west, south, east, north)},
                "feature_type_id": str(ft["region"]),
                "buffer_m": 0.0,
            },
            "raster_grid": {
                "feature_type_id": str(ft["grid_cell"]),
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
            "heat_season": _METHOD
            | {
                "feature_type_id": str(ft["heat_season"]),
                "year": 2025,
                "metric_crs": s2.CRS,
            },
            **{
                layer: _METHOD | {"feature_type_id": str(ft[layer])}
                for layer in _LAYERS
            },
            "urban_heat": _METHOD | ({"fetch_cache_dir": str(cache)} if cache else {}),
        },
    ).run()
    _RUNS.append(run)
    assert run_status(plane, run) == expect


def _task_outcomes(plane: SqliteControlPlane) -> dict[str, tuple[str, str | None]]:
    """The last run's loader tasks: status and error, by role."""
    return {
        task.node_ref.split(".")[1]: (task.status, task.error)
        for task in phase_tasks(plane, _RUNS[-1].id)
        if task.kind == "loader_step"
    }


def _layer(project_backend: Any, slug: str) -> dict[str, Any]:
    """The current feature of a layer: its id and attributes."""
    ((feature_id, attributes),) = project_backend._con.execute(
        "SELECT f.id, f.attributes_json FROM curated.feature f "
        "JOIN curated.feature_type t ON t.id = f.feature_type_id "
        "WHERE f.is_current = TRUE AND t.type_slug = ?",
        [slug],
    ).fetchall()
    return {"id": str(feature_id)} | json.loads(attributes)


def _count_applies(project_backend: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    applies: list[Any] = []
    apply = project_backend.apply_curated_write_batch

    def counted(batch: Any) -> Any:
        applies.append(batch)
        return apply(batch)

    monkeypatch.setattr(project_backend, "apply_curated_write_batch", counted)
    return applies


def _current_values(project_backend: Any) -> dict[tuple[Any, str], Any]:
    """Every heat value on the grid, and the season on the region."""
    layers = project_backend.grid_layers
    season = project_backend.observation.list_current_observations(
        feature_type_slug="region"
    )
    return {(row.feature_id, row.attribute_key): row.value_text for row in season} | {
        (fid, key): value
        for key in layers.keys()  # noqa: SIM118 - not a dict
        for fid, value in layers.values(key, include_nulls=True).items()
    }


@pytest.mark.integration
def test_an_identical_reapply_writes_nothing_and_a_new_scene_rebuilds(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    state = offline(monkeypatch)
    _apply(backends, tmp_path, "first")
    assert {"lst_c", "legacy_guhvi"} <= {k for _, k in _current_values(project_backend)}

    applies = _count_applies(project_backend, monkeypatch)
    _apply(backends, tmp_path, "again")
    assert applies == []

    landsat = _layer(project_backend, "landsat_hot_season")
    state["sentinel2"] = ["S2B_A", "S2A_B"]
    _apply(backends, tmp_path, "new-scene")
    # the Sentinel-2 layer and heat; Landsat's, with no new scene, is left alone
    layer, heat = applies
    assert [f.type_slug for f in layer.features] == ["s2_hot_season"]
    assert heat.grid_layers and not heat.features
    assert _layer(project_backend, "landsat_hot_season") == landsat


@pytest.mark.integration
@pytest.mark.parametrize(
    ("down", "failed"),
    [("sentinel2", ("s2_hot_season",)), ("modis", ("heat_season",))],
)
def test_an_outage_keeps_the_values_and_costs_the_next_run_nothing(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    down: str,
    failed: tuple[str, ...],
) -> None:
    """Every project measures heat, so a catalogue being down must not fail a run:
    the step that reads it fails, what depends on it is skipped, the run ends partial,
    and no stored value is retired."""
    _, project_backend, _, plane = backends
    state = offline(monkeypatch)
    _apply(backends, tmp_path, "good")
    values = _current_values(project_backend)
    applies = _count_applies(project_backend, monkeypatch)

    good = state[down]
    state[down] = ConnectionError("the catalogue is down")
    _apply(backends, tmp_path, "outage", expect="partial_success")
    outcomes = _task_outcomes(plane)
    for role in failed:
        assert outcomes[role][0] == "failed"
    assert outcomes["urban_heat"][0] == "skipped"
    assert {outcomes[role][0] for role in ("region", "raster_grid")} == {"succeeded"}
    assert applies == []
    assert _current_values(project_backend) == values

    state[down] = good
    _apply(backends, tmp_path, "back")
    assert applies == []
    assert _current_values(project_backend) == values


# ---- A method change retires the other method's heat (spec §6.2) -----------------


def _heat_current(project_backend: Any) -> bool:
    return bool(
        {k for _, k in _current_values(project_backend)} & {*CELL_KEYS, *SEASON_KEYS}
    ) or any(
        project_backend.feature.list_current_features(feature_type_slug=t, limit=1)
        for t in HEAT_FEATURE_TYPES
    )


@pytest.mark.integration
def test_a_method_change_retires_heat_once(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    offline(monkeypatch)
    _apply(backends, tmp_path, "open")
    assert _retire_heat_of_other_method(project_backend, "legacy_open") is False
    assert _heat_current(project_backend)
    assert _retire_heat_of_other_method(project_backend, "legacy_ee") is True
    assert not _heat_current(project_backend)
    assert _retire_heat_of_other_method(project_backend, "legacy_ee") is False
    _apply(backends, tmp_path, "open-again")
    assert _heat_current(project_backend)
    assert _retire_heat_of_other_method(project_backend, "legacy_open") is False


@pytest.mark.integration
def test_a_method_change_leaves_no_layer_of_the_old_one(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Told by the layers alone, with no season; and the way back makes them again,
    though every loader's settings are ones it has run with."""
    _, project_backend, _, _ = backends
    offline(monkeypatch)
    _apply(backends, tmp_path, "open")
    values = _current_values(project_backend)
    people = project_backend.grid_layers.values("population_total")
    for slug in HEAT_FEATURE_TYPES:
        project_backend.feature.retire_current_features_of_type(slug)

    assert _retire_heat_of_other_method(project_backend, "legacy_ee") is True
    assert project_backend.grid_layers.keys() == ["population_total"]
    assert people and people == project_backend.grid_layers.values("population_total")
    assert {key for _, key in _current_values(project_backend)} == {"population_total"}

    _apply(backends, tmp_path, "open-again")
    assert _current_values(project_backend) == values


@pytest.mark.integration
def test_a_season_without_an_index_is_retired_on_a_change(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The season and the layers ran, heat failed: the layers still go."""
    _, project_backend, _, _ = backends
    offline(monkeypatch)

    def fails(*a: Any, **k: Any) -> Any:
        raise RuntimeError("heat failed")

    from ghsci.loaders.builtins import _urban_heat_legacy

    monkeypatch.setattr(_urban_heat_legacy, "gather", fails)
    _apply(backends, tmp_path, "no-index", expect="partial_success")
    assert _retire_heat_of_other_method(project_backend, "legacy_ee") is True
    for slug in HEAT_FEATURE_TYPES:
        assert not project_backend.feature.list_current_features(
            feature_type_slug=slug, limit=1
        )


@pytest.mark.integration
def test_a_run_that_names_no_method_counts_as_another(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The method is the one of the run that wrote the first layer, when there is no
    season to say it."""
    _, project_backend, _, _ = backends
    offline(monkeypatch)
    _apply(backends, tmp_path, "open")
    run = project_backend.grid_layers.input("lst_c").ingestion_run_id
    for slug in HEAT_FEATURE_TYPES:
        project_backend.feature.retire_current_features_of_type(slug)
    assert _retire_heat_of_other_method(project_backend, "legacy_open") is False
    project_backend._con.execute(
        "UPDATE catalog.ingestion_run SET details_json = '{}' WHERE id = ?", [str(run)]
    )
    assert _retire_heat_of_other_method(project_backend, "legacy_open") is True
    assert not _heat_current(project_backend)


@pytest.mark.integration
def test_no_heat_retires_nothing(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
) -> None:
    _, project_backend, _, _ = backends
    assert _retire_heat_of_other_method(project_backend, "legacy_ee") is False


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["duckdb", "postgres"])
@pytest.mark.parametrize(
    "case", ["slow", "water_failure", "scene_failure", "cancel", "corrupt", "retry"]
)
def test_optional_water_overlap(
    tmp_path: Path,
    plane: SqliteControlPlane,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    case: str,
) -> None:
    import threading
    import time

    import httpx

    from ghsci.imagery import legacy_heat
    from ghsci.loaders._download import download_to_file
    from ghsci.loaders.builtins import _legacy_heat_files as water
    from ghsci.retrying import RetryPolicy
    from tests._support.backends import open_backend, open_project
    from tests._support.legacy_heat_offline import water_archive

    offline(monkeypatch)
    # Provide the normal download pool without needing a remote population grid.
    monkeypatch.setattr(RasterGridLoader, "downloads", lambda params, **kw: True)
    monkeypatch.setattr(RasterGridLoader, "prefetch_source", lambda *a, **kw: None)
    exhausted = threading.Event()
    started = threading.Event()
    scene = threading.Event()
    cancelled = threading.Event()
    original = legacy_heat.landsat_season
    calls = []

    def landsat(*args: Any, **kw: Any) -> Any:
        assert started.wait(5)
        scene.set()
        if case == "scene_failure":
            raise ValueError("no scenes")
        return original(*args, **kw)

    fixture = tmp_path / "source.zip"
    water_archive(fixture, bytes(256 * 1024))
    body = fixture.read_bytes()

    class Stream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            started.set()
            yield body[:64]
            assert scene.wait(5)
            if case == "retry" and len(calls) == 1:
                raise httpx.ReadError("interrupted")
            if case == "cancel":
                cancelled.set()
            if case in {"cancel", "scene_failure"}:
                for _ in range(500):
                    time.sleep(0.01)
                    yield b"x"
                exhausted.set()
                return
            if case == "corrupt":
                return
            for offset in range(64, len(body), 32768):
                time.sleep(0.02)
                yield body[offset : offset + 32768]

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(threading.current_thread().name)
        if case == "water_failure":
            started.set()
            return httpx.Response(503)
        return httpx.Response(200, stream=Stream())

    def transfer(url: str, dest: Path, **kw: Any) -> None:
        download_to_file(url, dest, transport=httpx.MockTransport(respond), **kw)

    monkeypatch.setattr(
        water, "_RETRY", RetryPolicy(max_attempts=2, initial_delay_seconds=0)
    )
    monkeypatch.setattr(legacy_heat, "landsat_season", landsat)
    monkeypatch.setattr(water, "download_to_file", transfer)
    monkeypatch.setattr(
        Orchestrator, "_is_cancelled", lambda self, run_id: cancelled.is_set()
    )
    with open_backend(kind, tmp_path) as backend:
        project, pid, _ = open_project(backend)
        project.indicator_catalog.sync(indicator_registry.to_manifest())
        expected = {
            "slow": "succeeded",
            "retry": "succeeded",
            "cancel": "cancelled",
        }.get(case, "partial_success")
        _apply(
            (backend, project, pid, plane),
            tmp_path,
            "work",
            expected,
            cache=tmp_path / "cache",
        )
        assert len(calls) == (2 if case == "retry" else 1)
        assert calls[0].startswith("download")
        assert scene.is_set()
        assert not exhausted.is_set(), (
            "the abandoned transfer must abort between chunks"
        )
        assert bool(list((tmp_path / "cache").rglob("*.zip"))) == (
            expected == "succeeded"
        )
        assert not list((tmp_path / "cache").rglob("*.part-*"))
        if case in {"water_failure", "corrupt"}:
            assert _task_outcomes(plane)["urban_heat"][0] == "failed"
        if case == "scene_failure":
            assert _task_outcomes(plane)["urban_heat"][0] == "skipped"
