"""The heat inputs through real re-applies.

The two hot-season layers each write one feature, and ``UrbanHeatLoader`` observations
only, on features other loaders keep. Reuse skips ``derive``: what a loader reads there
has to be in its key, or new imagery goes unseen.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ghsci.imagery import chelsa, planetary
from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins import hot_season
from ghsci.loaders.builtins.hot_season import (
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.control_plane import register_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import phase_tasks, plane_progress, run_status
from tests._support.real_chain import write_population_raster

_ON = make_project_config()
_LAYERS = ("landsat_hot_season", "s2_hot_season")
_ROLES = ("region", "raster_grid", *_LAYERS, "urban_heat")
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
    cache_catalog_path: Path | None = None,
    year: int = 2025,
    season: dict[str, Any] | None = None,
) -> None:
    global_backend, project_backend, project_id, plane = backends
    global_backend.project_config.save_intent(project_id, _ON)
    snapshot = global_backend.project_config.create_snapshot(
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
        # durable, as every real run has it: a layer kept in a run's scratch
        # would move with each run, and its sentinel with it
        artifact_dir=tmp_path / "art",
        cache_catalog_path=cache_catalog_path,
        loader_classes=[
            RegionLoader,
            RasterGridLoader,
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
            **{
                layer: {
                    "feature_type_id": str(ft[layer]),
                    "year": year,
                    **(season or {"season": "fixed"}),
                }
                for layer in _LAYERS
            },
            "urban_heat": {"year": year, "scale_m": 200.0, "metric_crs": s2.CRS},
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


def _observation_ids(project_backend: Any) -> list[str]:
    """The ids of every current observation: a rewritten one has a new id."""
    return sorted(
        str(row[0])
        for row in project_backend._con.execute(
            "SELECT id FROM curated.observation WHERE is_current = TRUE"
        ).fetchall()
    )


def _count_applies(project_backend: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    applies: list[Any] = []
    apply = project_backend.apply_curated_write_batch

    def counted(batch: Any) -> Any:
        applies.append(batch)
        return apply(batch)

    monkeypatch.setattr(project_backend, "apply_curated_write_batch", counted)
    return applies


def _online(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Both catalogues and the static layers offline; the scenes each one answers."""
    catalogue = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    monkeypatch.setattr(httpx, "post", s2.fake_search([], [], catalogue))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    return catalogue


@pytest.mark.integration
def test_an_identical_reapply_writes_nothing_and_a_new_scene_rebuilds(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    scenes = s2.scenes(tmp_path)
    catalogue = {
        "sentinel-2-c1-l2a": scenes[-1:],
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    searches: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search([], searches, catalogue))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "first")

    applies = _count_applies(project_backend, monkeypatch)

    searches.clear()
    _apply(backends, tmp_path, "again")
    assert applies == []
    assert len(searches) == 2  # each sensor is asked once, reused or not

    landsat = _layer(project_backend, "landsat_hot_season")
    catalogue["sentinel-2-c1-l2a"] = scenes
    _apply(backends, tmp_path, "new-scene")
    # the Sentinel-2 layer and heat; Landsat's, with no new scene, is left alone
    layer, heat = applies
    assert [f.type_slug for f in layer.features] == ["s2_hot_season"]
    assert heat.observations and not heat.features
    assert heat.details_json["sentinel2_scene_ids"] == ["S2A_a", "S2B_b"]
    assert _layer(project_backend, "landsat_hot_season") == landsat

    # a copy of GRDI put on the server after the first run is seen, not skipped:
    # it is heat's own source, so no layer runs again
    s2.grdi_copy(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "grdi")
    assert len(applies) == 3 and not applies[2].features
    assert {"shdi", "imr"} <= set(applies[2].details_json["keys_written"])


@pytest.mark.integration
def test_the_data_page_lists_the_scenes_each_layer_read(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No file is kept of a scene, so the file inventory says nothing of it."""
    from ghsci.api.routes.assets import asset_reads

    _, project_backend, _, _ = backends
    catalogue = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    monkeypatch.setattr(httpx, "post", s2.fake_search([], [], catalogue))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "first")

    reads = {
        read.layer: read
        for read in asset_reads(project_backend)
        if read.scenes_found is not None
    }
    assert set(reads) >= {"landsat_hot_season", "s2_hot_season"}
    for slug, dataset in (
        ("landsat_hot_season", "Landsat Collection 2 Level-2"),
        ("s2_hot_season", "Sentinel-2 L2A"),
    ):
        layer, read = _layer(project_backend, slug), reads[slug]
        assert read.dataset == dataset
        assert read.scenes_found == len(layer["scene_ids"]) >= 1
        start, end = (date.fromisoformat(day) for day in layer["period"])
        assert (read.period_from, read.period_to) == (start, end - timedelta(days=1))
        assert read.ingest is not None and read.ingest.status == "succeeded"
    # and what urban heat read besides the images: the zones map at least (the
    # fixture has no country file and no copy of GRDI unless a test puts one)
    heat = {
        r.dataset: r for r in asset_reads(project_backend) if r.layer == "urban_heat"
    }
    assert "Global map of local climate zones" in heat
    assert heat["Global map of local climate zones"].release
    assert all(r.scenes_found is None for r in heat.values())


def _current_keys(project_backend: Any) -> set[str]:
    rows = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    return {row.attribute_key for row in rows}


@pytest.mark.integration
def test_a_sensor_that_finds_nothing_retires_what_it_wrote(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    catalogue = _online(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "first")
    assert {"lst_c", "ndvi_hot"} <= _current_keys(project_backend)

    catalogue["landsat-c2-l2"] = []
    _apply(backends, tmp_path, "no-landsat")
    keys = _current_keys(project_backend)
    assert not {"lst_c", "albedo"} & keys
    assert "ndvi_hot" in keys


def _unreachable(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
    raise httpx.ConnectError("the catalogue is down")


def _current_values(project_backend: Any) -> dict[tuple[Any, str], Any]:
    rows = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    return {(row.feature_id, row.attribute_key): row.value_numeric for row in rows}


@pytest.mark.integration
def test_an_outage_keeps_the_values_and_costs_the_next_run_nothing(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every project measures heat, so a catalogue being down must not fail a run. The
    layers fail and heat is skipped: it never runs without them, so "no layer" cannot be
    read as "no scene", which would retire its observations."""
    _, project_backend, _, plane = backends
    catalogue = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    search = s2.fake_search([], [], catalogue)
    monkeypatch.setattr(httpx, "post", search)
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "good")
    values = _current_values(project_backend)
    assert {"lst_c", "ndvi_hot"} <= {key for _, key in values}

    applies = _count_applies(project_backend, monkeypatch)

    monkeypatch.setattr(httpx, "post", _unreachable)
    _apply(backends, tmp_path, "outage", expect="partial_success")
    outcomes = _task_outcomes(plane)
    assert {outcomes[layer][0] for layer in _LAYERS} == {"failed"}
    assert outcomes["urban_heat"] == (
        "skipped",
        "upstream task failed: ['landsat_hot_season', 's2_hot_season']",
    )
    assert {outcomes[role][0] for role in ("region", "raster_grid")} == {"succeeded"}
    assert applies == []
    assert _current_values(project_backend) == values

    monkeypatch.setattr(httpx, "post", search)
    _apply(backends, tmp_path, "back")
    assert applies == []
    assert _current_values(project_backend) == values


@pytest.mark.integration
def test_a_removed_layer_file_is_rebuilt_and_heat_runs_again(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the cache catalog bound, as every real run has it, a rebuild lands in a
    new folder: the layer's path moves, heat runs again on the new file, and its
    identical values are not rewritten. The other layer is left alone."""
    _, project_backend, project_id, _ = backends
    catalog = tmp_path / "cache.sqlite"
    register_project(catalog, project_id)
    _online(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "one", cache_catalog_path=catalog)
    before = {slug: _layer(project_backend, slug) for slug in _LAYERS}
    observations = _observation_ids(project_backend)
    Path(before["s2_hot_season"]["path"]).unlink()
    applies = _count_applies(project_backend, monkeypatch)

    _apply(backends, tmp_path, "two", cache_catalog_path=catalog)

    after = {slug: _layer(project_backend, slug) for slug in _LAYERS}
    assert Path(after["s2_hot_season"]["path"]).is_file()
    assert after["s2_hot_season"]["path"] != before["s2_hot_season"]["path"]
    assert after["landsat_hot_season"] == before["landsat_hot_season"]
    # the Sentinel-2 layer wrote its new feature, and heat ran on it
    layer, heat = applies
    assert [f.type_slug for f in layer.features] == ["s2_hot_season"]
    assert heat.observations
    assert _observation_ids(project_backend) == observations


class _Clock(datetime):
    """``datetime`` whose ``now`` a test sets: the season is the last that has ended."""

    at: datetime

    @classmethod
    def now(cls, tz: Any = None) -> _Clock:  # type: ignore[override]
        return cls.fromtimestamp(cls.at.timestamp(), tz)


@pytest.mark.integration
def test_a_season_that_ends_moves_the_period_and_builds_nothing(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The project asks for a year whose season is under way, so the last one that
    ended is read. Once it ends, the window moves; the catalogue here answers the same
    scenes, so the same files stand for the new season: each layer's feature is
    rewritten with it, heat runs again and stores it, and no composite is built."""
    _, project_backend, _, _ = backends
    _online(tmp_path, monkeypatch)
    monkeypatch.setattr(hot_season, "datetime", _Clock)
    _Clock.at = datetime(2026, 9, 30, tzinfo=UTC)
    _apply(backends, tmp_path, "under-way", year=2026)
    before = {slug: _layer(project_backend, slug) for slug in _LAYERS}
    assert before["s2_hot_season"]["period"] == ["2025-06-01", "2025-10-01"]
    applies = _count_applies(project_backend, monkeypatch)

    _Clock.at = datetime(2026, 10, 1, tzinfo=UTC)
    _apply(backends, tmp_path, "ended", year=2026)

    season = ["2026-06-01", "2026-10-01"]
    for slug in _LAYERS:
        after = _layer(project_backend, slug)
        assert after["period"] == season
        assert after["path"] == before[slug]["path"]
    layers, heat = applies[:2], applies[2]
    assert [b.details_json["composite_cache"] for b in layers] == ["hit", "hit"]
    assert heat.details_json["hot_season"] == season
    rows = project_backend.observation.list_current_observations(
        feature_type_slug="region"
    )
    assert {r.attribute_key: r.value_text for r in rows} == {
        "hot_season_start": season[0],
        "hot_season_end": season[1],
    }


@pytest.mark.integration
def test_the_climates_season_is_stable_from_run_to_run(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The twelve means go on each layer's feature and into its key. Kept, read back
    or read again, they must come out the same numbers, or heat would recompute on
    every run."""
    _, project_backend, _, _ = backends
    _online(tmp_path, monkeypatch)
    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=6))
    kept = {
        "season": "chelsa_tasmax",
        "fetch_cache_dir": str(tmp_path / "climate"),
        "fetch_cache_catalog_path": str(tmp_path / "cache.sqlite"),
    }
    _apply(backends, tmp_path, "one", season=kept)
    layer = _layer(project_backend, "s2_hot_season")
    assert layer["season"]["start_month"] == 6
    assert len(layer["season"]["monthly_tasmax"]) == 12
    applies = _count_applies(project_backend, monkeypatch)

    _apply(backends, tmp_path, "from-the-store", season=kept)
    # with no store the means are read from the files again: the same numbers
    _apply(backends, tmp_path, "read-again", season={"season": "chelsa_tasmax"})

    assert applies == []
    assert _layer(project_backend, "s2_hot_season") == layer
