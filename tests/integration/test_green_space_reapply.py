"""Green space through real re-applies.

``GreennessLoader`` writes values only, on features other loaders own, so a
change of its settings or its scenes moves no other loader's reuse key.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import shapely.wkb

from ghsci.indicators import indicator_registry
from ghsci.indicators.planner import resolve_indicator_run_args
from ghsci.loaders import CuratedWriteBatch, LoaderContext, source_loader
from ghsci.loaders.builtins.greenness import (
    OBSERVATION_KEYS,
    OBSERVATION_SCOPES,
    GreennessLoader,
)
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import Provisioned, provision_apply
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.input_generation import feature_term, observation_term
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.control_plane import register_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import phase_tasks, plane_progress, run_status
from tests._support.real_chain import write_population_raster
from tests._support.stub_chain import isolate_loaders

_CONFIG = make_project_config()
_YEAR_2024 = _CONFIG.model_copy(update={"green_space": GreenSpaceConfig(year=2024)})


@pytest.fixture
def park_loader() -> Iterator[type]:
    """One park on the scenes' green half, for ``GreennessLoader`` to read, in
    place of the OSM chain."""
    with isolate_loaders():

        @source_loader(
            provider="derived",
            integration_role="open_space",
            upstream_loaders=["region"],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
            produces_feature_types=["open_space"],
        )
        class Park:
            def derive(
                self, ctx: LoaderContext, upstreams: dict[str, Any]
            ) -> CuratedWriteBatch:
                park = shapely.wkb.dumps(s2.utm_box(50, 150)).hex().upper()
                return CuratedWriteBatch(
                    features=[
                        FeatureWrite(
                            feature_type_id=ctx.params["feature_type_id"],
                            type_slug="open_space",
                            source_id=ctx.source_id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            geometry_wkb_hex=park,
                            source_record_ref="park",
                            valid_from=datetime.now(UTC),
                        )
                    ]
                )

        yield Park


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
    park_loader: type,
    tmp_path: Path,
    config: Any,
    scratch: str,
    *,
    expect: str = "succeeded",
    cache_catalog_path: Path | None = None,
    extra_loaders: tuple[type, ...] = (),
) -> Provisioned:
    """A data preparation of ``config``: provision, then run the plan's loaders."""
    global_backend, project_backend, project_id, plane = backends
    extra_roles = [c.__loader_spec__.integration_role for c in extra_loaders]  # type: ignore[attr-defined]
    plane.project_config.save_intent(project_id, config)
    snapshot = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    with project_backend.unit_of_work():
        provisioned = provision_apply(config, project_backend)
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
            park_loader,
            NdviYearLoader,
            GreennessLoader,
            *extra_loaders,
        ],
        indicator_slugs=[],
        sources={
            "region": src["region"],
            "raster_grid": src["raster_grid"],
            "open_space": src["open_space"],
            "ndvi_year": src["ndvi_year"],
            "greenness": src["greenness"],
            **{role: src["greenness"] for role in extra_roles},
        },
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
            "open_space": {"feature_type_id": str(ft["open_space"])},
            "ndvi_year": {
                "method": "reviewed",  # the synthetic scenes are served by STAC
                "year": config.green_space.year or 2025,
                "feature_type_id": str(ft["ndvi_year"]),
            },
            "greenness": {},
        },
    ).run()
    assert run_status(plane, run) == expect
    _RUNS.append(run)
    return provisioned


#: Each ``_apply``'s run, for the tests that read its tasks.
_RUNS: list[Any] = []


def _task_outcomes(plane: SqliteControlPlane) -> dict[str, tuple[str, str | None]]:
    """The last run's loader tasks: status and error, by role."""
    return {
        task.node_ref.split(".")[1]: (task.status, task.error)
        for task in phase_tasks(plane, _RUNS[-1].id)
        if task.kind == "loader_step"
    }


def _layer_path(project_backend: Any) -> Path:
    (attributes,) = project_backend._con.execute(
        "SELECT f.attributes_json FROM curated.feature f JOIN curated.feature_type t "
        "ON t.id = f.feature_type_id "
        "WHERE f.is_current = TRUE AND t.type_slug = 'ndvi_year'"
    ).fetchone()
    return Path(json.loads(attributes)["path"])


def _current_rows(project_backend: Any) -> dict[str, list[str]]:
    """The ids of what is current: features (the NDVI layer's own apart), then
    observations by whether ``GreennessLoader`` wrote them, its grid layers by key and
    digest."""
    con = project_backend._con

    def ids(sql: str) -> list[str]:
        return sorted(str(row[0]) for row in con.execute(sql).fetchall())

    layers = project_backend.grid_layers
    keys = ", ".join(f"'{key}'" for key in OBSERVATION_KEYS)
    current = "FROM curated.observation WHERE is_current = TRUE AND attribute_key"
    return {
        "features": ids(
            "SELECT f.id FROM curated.feature f JOIN curated.feature_type t "
            "ON t.id = f.feature_type_id "
            "WHERE f.is_current = TRUE AND t.type_slug <> 'ndvi_year'"
        ),
        "layer": ids(
            "SELECT f.id FROM curated.feature f JOIN curated.feature_type t "
            "ON t.id = f.feature_type_id "
            "WHERE f.is_current = TRUE AND t.type_slug = 'ndvi_year'"
        ),
        "green": ids(f"SELECT id {current} IN ({keys})"),
        "grid": [f"{k}:{layers.digest(k)}" for k in layers.keys()],  # noqa: SIM118
        "other": ids(f"SELECT id {current} NOT IN ({keys})"),
    }


def _generations(project_backend: Any) -> list[Any]:
    """Every generation the store holds, which anything reading it keys on."""
    return sorted(
        project_backend._con.execute(
            "SELECT domain, scope_key, generation::VARCHAR "
            "FROM catalog.input_generation"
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


@pytest.mark.integration
def test_an_identical_green_reapply_writes_nothing_and_still_asks_for_scenes(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    searches: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), searches))
    _apply(backends, park_loader, tmp_path, _CONFIG, "on")
    rows, generations = _current_rows(project_backend), _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)
    searches.clear()

    _apply(backends, park_loader, tmp_path, _CONFIG, "again")

    assert applies == []
    assert len(searches) == 1
    assert _current_rows(project_backend) == rows
    assert _generations(project_backend) == generations


@pytest.mark.integration
def test_a_green_rederive_of_identical_rows_moves_no_generation(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The way back when reuse is in doubt: no manifest, so every loader derives
    again, and identical rows leave what reads them with nothing to redo."""
    _, project_backend, _, _ = backends
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "on")
    rows, generations = _current_rows(project_backend), _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)
    monkeypatch.setattr(project_backend.loader_manifest, "get_manifest", lambda _: None)

    _apply(backends, park_loader, tmp_path, _CONFIG, "again")

    assert len(applies) == 5  # region, grid, park, the layer, green
    assert _current_rows(project_backend) == rows
    assert _generations(project_backend) == generations


@pytest.mark.integration
@pytest.mark.parametrize("found", [1, 0], ids=["one-scene", "no-scene"])
def test_a_new_scene_rebuilds_what_reuse_would_otherwise_keep(
    found: int,
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    scenes = s2.scenes(tmp_path)
    catalogue = scenes[-found:] if found else []
    monkeypatch.setattr(httpx, "post", s2.fake_search(catalogue, []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "on")
    before = _current_rows(project_backend)
    applies = _count_applies(project_backend, monkeypatch)

    catalogue[:] = scenes
    _apply(backends, park_loader, tmp_path, _CONFIG, "new-scene")

    # the layer first, then green on it
    assert [bool(a.features) for a in applies] == [True, False]
    assert applies[1].observations
    assert applies[1].details_json["scene_ids"] == ["S2A_a", "S2B_b"]
    after = _current_rows(project_backend)
    assert after["green"] and after["green"] != before["green"]
    assert len(after["grid"]) == 3  # with the population
    assert after["grid"] != before["grid"]
    assert after["layer"] != before["layer"]
    assert after["features"] == before["features"]
    assert after["other"] == before["other"]


def _unreachable(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
    raise httpx.ConnectError("the catalogue is down")


@pytest.mark.integration
def test_an_outage_keeps_the_values_and_costs_the_next_run_nothing(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    search = s2.fake_search(s2.scenes(tmp_path), [])
    monkeypatch.setattr(httpx, "post", search)
    _apply(backends, park_loader, tmp_path, _CONFIG, "good")
    rows, generations = _current_rows(project_backend), _generations(project_backend)
    assert rows["green"]
    applies = _count_applies(project_backend, monkeypatch)

    monkeypatch.setattr(httpx, "post", _unreachable)
    _apply(backends, park_loader, tmp_path, _CONFIG, "outage", expect="partial_success")
    assert applies == []
    assert _current_rows(project_backend) == rows
    assert _generations(project_backend) == generations

    monkeypatch.setattr(httpx, "post", search)
    _apply(backends, park_loader, tmp_path, _CONFIG, "back")
    assert applies == []
    assert _current_rows(project_backend) == rows


@pytest.mark.integration
def test_a_first_run_in_an_outage_prepares_the_rest_and_the_next_writes_green(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    monkeypatch.setattr(httpx, "post", _unreachable)
    _apply(backends, park_loader, tmp_path, _CONFIG, "outage", expect="partial_success")
    rows = _current_rows(project_backend)
    assert rows["features"] and rows["other"] and not rows["green"]

    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "back")
    assert _current_rows(project_backend)["green"]


def _fake_search_by_year(catalogue: dict[str, list[dict[str, Any]]]) -> Any:
    """``httpx.post`` against a STAC API holding ``catalogue``'s scenes per year."""

    def search(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
        # a search by id (a pinned list read again) is answered from every year
        items = (
            [i for year in catalogue.values() for i in year]
            if "ids" in json
            else catalogue[json["datetime"][:4]]
        )
        return s2.fake_search(items, [])(url, json=json, timeout=timeout)

    return search


@pytest.mark.integration
@pytest.mark.parametrize("outcome", ["no_scenes", "no_clear_pixel"])
def test_a_year_that_finds_nothing_leaves_no_green_observation(
    outcome: str,
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _, _ = backends
    scenes = s2.scenes(tmp_path)
    nothing = [] if outcome == "no_scenes" else [s2.cloudy_scene(tmp_path)]
    catalogue = {"2025": scenes, "2024": nothing}
    monkeypatch.setattr(httpx, "post", _fake_search_by_year(catalogue))

    def planned() -> set[str]:
        slugs = resolve_indicator_run_args(_CONFIG, project_backend).indicator_slugs
        return {"green_cover_pct", "grid_green_cover_pct"} & set(slugs)

    # the layer's run, then green's: a year with no scene has no file to measure,
    # one with no clear pixel has a file that shows none
    outcomes = ["no_scenes"] * 2 if outcome == "no_scenes" else ["ok", outcome]

    def _kept(backend: Any) -> dict[str, list[str]]:
        """Current rows but the layer's sentinel, which each year replaces."""
        return {k: v for k, v in _current_rows(backend).items() if k != "layer"}

    provisioned = _apply(backends, park_loader, tmp_path, _CONFIG, "good")
    built = _kept(project_backend)
    scopes = project_backend.observation.list_current_observation_scopes(
        source_id=provisioned.sources["greenness"]
    )
    # No custom areas in this project, so none of their green_share; the grid's are
    # layers.
    written = {
        s for s in OBSERVATION_SCOPES if s[0] not in ("custom_area", "grid_cell")
    }
    assert scopes == written
    people = [k for k in built["grid"] if k.startswith("population_total:")]
    assert len(built["grid"]) == 3 and len(people) == 1
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}
    generations = _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)

    # The year finds nothing, and the run says so: nothing of the other year stays
    # current, and what read those rows sees them move.
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "nothing")
    assert [a.details_json["outcome"] for a in applies] == outcomes
    assert _kept(project_backend) == {**built, "green": [], "grid": people}
    empty = _generations(project_backend)
    assert {g[:2] for g in set(empty) - set(generations)} == {
        observation_term(*scope) for scope in written
    } | {feature_term("ndvi_year")}  # and the layer's sentinel, another year's now
    assert planned() == set()

    # The same again: nothing left to retire, so it is reused as any other run.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "still-nothing")
    assert applies == []
    assert _generations(project_backend) == empty

    # Back to the good year: its run is reused, but the store moved on, so the
    # loader writes the observations again.
    _apply(backends, park_loader, tmp_path, _CONFIG, "good-again")
    assert len(applies) == 2 and applies[1].observations
    assert len(_current_rows(project_backend)["green"]) == len(built["green"])
    assert _current_rows(project_backend)["grid"] == built["grid"]
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}

    # And to the empty year again. That run wrote no row to digest, so only its
    # manifest's record of the empty scopes can show the store moved on.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "nothing-again")
    assert [a.details_json["outcome"] for a in applies] == outcomes
    assert _kept(project_backend) == {**built, "green": [], "grid": people}
    assert planned() == set()

    # The scenes come: the same year writes them.
    applies.clear()
    catalogue["2024"] = scenes
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "scenes-came")
    assert len(applies) == 2 and applies[1].observations
    assert len(_current_rows(project_backend)["green"]) == len(built["green"])
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}


@pytest.mark.integration
def test_an_outage_skips_green_and_does_not_retire_it(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The layer fails, green is skipped and never runs without it: so "no layer"
    cannot be read as "no scene", which would retire every green observation. Both
    are optional, so the run is partial, not failed."""
    _, project_backend, _, plane = backends
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "good")
    rows = _current_rows(project_backend)

    monkeypatch.setattr(httpx, "post", _unreachable)
    _apply(backends, park_loader, tmp_path, _CONFIG, "outage", expect="partial_success")

    outcomes = _task_outcomes(plane)
    assert outcomes["ndvi_year"][0] == "failed"
    assert outcomes["greenness"] == ("skipped", "upstream task failed: ['ndvi_year']")
    assert {outcomes[role][0] for role in ("region", "raster_grid", "open_space")} == {
        "succeeded"
    }
    assert _current_rows(project_backend) == rows


@pytest.mark.integration
def test_a_removed_layer_file_is_rebuilt_and_green_runs_again(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the cache catalog bound, as every real run has it, a rebuild lands in a
    new folder: the sentinel's path moves, green runs again on the new file, and
    its identical values are not rewritten."""
    _, project_backend, project_id, _ = backends
    catalog = tmp_path / "cache.sqlite"
    register_project(catalog, project_id)
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "one", cache_catalog_path=catalog)
    before, rows = _layer_path(project_backend), _current_rows(project_backend)
    before.unlink()
    applies = _count_applies(project_backend, monkeypatch)

    _apply(backends, park_loader, tmp_path, _CONFIG, "two", cache_catalog_path=catalog)

    after = _layer_path(project_backend)
    assert after.is_file() and after != before
    # the layer wrote its new sentinel, and green ran on it
    assert [bool(a.features) for a in applies] == [True, False]
    assert applies[1].observations
    now = _current_rows(project_backend)
    assert now["layer"] != rows["layer"]
    assert now["green"] == rows["green"] and now["other"] == rows["other"]
    assert now["grid"] == rows["grid"]


@pytest.mark.integration
def test_two_loaders_naming_one_layer_build_it_once(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sharing a layer is naming the same upstream: nothing else is needed."""
    from ghsci.imagery import composite
    from ghsci.imagery.layers import Layer

    seen: list[str | None] = []

    @source_loader(
        provider="derived",
        integration_role="greenness_twin",
        upstream_loaders=["region", "ndvi_year"],
        transformation_steps=["derive"],
        standardized_contract="raster_v1",
        required=False,
    )
    class Twin:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            seen.append(Layer.from_upstream(upstreams["ndvi_year"], "ndvi_year").key)
            return CuratedWriteBatch()

    builds: list[int] = []
    build = composite.build_composite

    def counted(*args: Any, **kwargs: Any) -> Any:
        builds.append(1)
        return build(*args, **kwargs)

    monkeypatch.setattr(composite, "build_composite", counted)
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _CONFIG, "on", extra_loaders=(Twin,))

    assert builds == [1]
    assert len(seen) == 1 and seen[0] is not None
    assert _current_rows(backends[1])["green"]
