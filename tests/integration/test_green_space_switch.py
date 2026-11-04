"""Green space off, then on again, through real re-applies.

``GreennessLoader`` writes observations only, on features other loaders own, so
switching it off moves no other loader's reuse key: those loaders are reused,
and nothing in the run writes or retires its observations. Provisioning does.
"""

from __future__ import annotations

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
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import Provisioned, provision_apply
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.input_generation import observation_term
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import write_population_raster
from tests._support.stub_chain import isolate_loaders

_OFF = make_project_config()
_ON = _OFF.model_copy(update={"green_space": GreenSpaceConfig(enabled=True)})
_YEAR_2024 = _OFF.model_copy(
    update={"green_space": GreenSpaceConfig(enabled=True, year=2024)}
)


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
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        yield global_backend, project_backend, project_id


def _apply(
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    config: Any,
    scratch: str,
) -> Provisioned:
    """A data preparation of ``config``: provision, then run the plan's loaders."""
    global_backend, project_backend, project_id = backends
    global_backend.project_config.save_intent(project_id, config)
    snapshot = global_backend.project_config.create_snapshot(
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
    green = config.green_space.enabled
    run = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        scratch_dir=tmp_path / scratch,
        code_version="test",
        loader_classes=[
            RegionLoader,
            RasterGridLoader,
            park_loader,
            *([GreennessLoader] if green else []),
        ],
        indicator_slugs=[],
        sources={
            "region": src["region"],
            "raster_grid": src["raster_grid"],
            "open_space": src["open_space"],
            **({"greenness": src["greenness"]} if green else {}),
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
            **(
                {"greenness": {"year": config.green_space.year or 2025}}
                if green
                else {}
            ),
        },
    ).run()
    assert run.status == "succeeded"
    return provisioned


def _current_rows(project_backend: Any) -> dict[str, list[str]]:
    """The ids of what is current: features, then observations by whether
    ``GreennessLoader`` wrote them."""
    con = project_backend._con

    def ids(sql: str) -> list[str]:
        return sorted(str(row[0]) for row in con.execute(sql).fetchall())

    keys = ", ".join(f"'{key}'" for key in OBSERVATION_KEYS)
    current = "FROM curated.observation WHERE is_current = TRUE AND attribute_key"
    return {
        "features": ids("SELECT id FROM curated.feature WHERE is_current = TRUE"),
        "green": ids(f"SELECT id {current} IN ({keys})"),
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
def test_green_space_off_and_on_through_real_reapplies(
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    applies = _count_applies(project_backend, monkeypatch)

    _apply(backends, park_loader, tmp_path, _ON, "on")
    assert len(applies) == 4
    built = _current_rows(project_backend)
    assert built["green"] and built["other"]
    digest = project_backend.observation.digest_current_observations
    ndvi_green = {"attribute_key": "ndvi_green", "feature_type_slug": "open_space"}
    on = digest(**ndvi_green)

    # Off: every other loader is reused, so its rows and observations stay, and
    # only the greenness observations go.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _OFF, "off")
    assert applies == []
    assert _current_rows(project_backend) == {**built, "green": []}
    off = digest(**ndvi_green)
    assert off != on

    # Still off: nothing left to retire, so nothing moves.
    _apply(backends, park_loader, tmp_path, _OFF, "still-off")
    assert applies == []
    assert digest(**ndvi_green) == off

    # On again: its settings are the ones it last ran with, but the store has
    # moved on, so the loader writes them again; the others stay reused.
    _apply(backends, park_loader, tmp_path, _ON, "on-again")
    assert len(applies) == 1 and applies[0].observations
    back = _current_rows(project_backend)
    assert back["features"] == built["features"]
    assert back["other"] == built["other"]
    assert len(back["green"]) == len(built["green"])
    assert not set(back["green"]) & set(built["green"])

    # And an identical re-apply leaves them as they are.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _ON, "on-settled")
    assert applies == []
    assert _current_rows(project_backend) == back


@pytest.mark.integration
def test_an_identical_green_reapply_writes_nothing_and_still_asks_for_scenes(
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    searches: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), searches))
    _apply(backends, park_loader, tmp_path, _ON, "on")
    rows, generations = _current_rows(project_backend), _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)
    searches.clear()

    _apply(backends, park_loader, tmp_path, _ON, "again")

    assert applies == []
    assert len(searches) == 1
    assert _current_rows(project_backend) == rows
    assert _generations(project_backend) == generations


@pytest.mark.integration
def test_a_green_rederive_of_identical_rows_moves_no_generation(
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The way back when reuse is in doubt: no manifest, so every loader derives
    again, and identical rows leave what reads them with nothing to redo."""
    _, project_backend, _ = backends
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    _apply(backends, park_loader, tmp_path, _ON, "on")
    rows, generations = _current_rows(project_backend), _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)
    monkeypatch.setattr(project_backend.loader_manifest, "get_manifest", lambda _: None)

    _apply(backends, park_loader, tmp_path, _ON, "again")

    assert len(applies) == 4
    assert _current_rows(project_backend) == rows
    assert _generations(project_backend) == generations


@pytest.mark.integration
@pytest.mark.parametrize("found", [1, 0], ids=["one-scene", "no-scene"])
def test_a_new_scene_rebuilds_what_reuse_would_otherwise_keep(
    found: int,
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    scenes = s2.scenes(tmp_path)
    catalogue = scenes[-found:] if found else []
    monkeypatch.setattr(httpx, "post", s2.fake_search(catalogue, []))
    _apply(backends, park_loader, tmp_path, _ON, "on")
    before = _current_rows(project_backend)
    applies = _count_applies(project_backend, monkeypatch)

    catalogue[:] = scenes
    _apply(backends, park_loader, tmp_path, _ON, "new-scene")

    assert len(applies) == 1 and applies[0].observations
    assert applies[0].details_json["scene_ids"] == ["S2A_a", "S2B_b"]
    after = _current_rows(project_backend)
    assert after["green"] and after["green"] != before["green"]
    assert after["features"] == before["features"]
    assert after["other"] == before["other"]


def _fake_search_by_year(catalogue: dict[str, list[dict[str, Any]]]) -> Any:
    """``httpx.post`` against a STAC API holding ``catalogue``'s scenes per year."""

    def search(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
        items = catalogue[json["datetime"][:4]]
        return s2.fake_search(items, [])(url, json=json, timeout=timeout)

    return search


@pytest.mark.integration
@pytest.mark.parametrize("outcome", ["no_scenes", "no_clear_pixel"])
def test_a_year_that_finds_nothing_leaves_no_green_observation(
    outcome: str,
    backends: tuple[Any, Any, ProjectId],
    park_loader: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    scenes = s2.scenes(tmp_path)
    nothing = [] if outcome == "no_scenes" else [s2.cloudy_scene(tmp_path)]
    catalogue = {"2025": scenes, "2024": nothing}
    monkeypatch.setattr(httpx, "post", _fake_search_by_year(catalogue))

    def planned() -> set[str]:
        slugs = resolve_indicator_run_args(_ON, project_backend).indicator_slugs
        return {"green_cover_pct", "grid_green_cover_pct"} & set(slugs)

    provisioned = _apply(backends, park_loader, tmp_path, _ON, "good")
    built = _current_rows(project_backend)
    scopes = project_backend.observation.list_current_observation_scopes(
        source_id=provisioned.sources["greenness"]
    )
    assert scopes == set(OBSERVATION_SCOPES)
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}
    generations = _generations(project_backend)
    applies = _count_applies(project_backend, monkeypatch)

    # The year finds nothing, and the run says so: nothing of the other year stays
    # current, and what read those rows sees them move.
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "nothing")
    assert [a.details_json["outcome"] for a in applies] == [outcome]
    assert _current_rows(project_backend) == {**built, "green": []}
    empty = _generations(project_backend)
    assert {g[:2] for g in set(empty) - set(generations)} == {
        observation_term(*scope) for scope in OBSERVATION_SCOPES
    }
    assert planned() == set()

    # The same again: nothing left to retire, so it is reused as any other run.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "still-nothing")
    assert applies == []
    assert _generations(project_backend) == empty

    # Back to the good year: its run is reused, but the store moved on, so the
    # loader writes the observations again.
    _apply(backends, park_loader, tmp_path, _ON, "good-again")
    assert len(applies) == 1 and applies[0].observations
    assert len(_current_rows(project_backend)["green"]) == len(built["green"])
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}

    # And to the empty year again. That run wrote no row to digest, so only its
    # manifest's record of the empty scopes can show the store moved on.
    applies.clear()
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "nothing-again")
    assert [a.details_json["outcome"] for a in applies] == [outcome]
    assert _current_rows(project_backend) == {**built, "green": []}
    assert planned() == set()

    # The scenes come: the same year writes them.
    applies.clear()
    catalogue["2024"] = scenes
    _apply(backends, park_loader, tmp_path, _YEAR_2024, "scenes-came")
    assert len(applies) == 1 and applies[0].observations
    assert len(_current_rows(project_backend)["green"]) == len(built["green"])
    assert planned() == {"green_cover_pct", "grid_green_cover_pct"}
