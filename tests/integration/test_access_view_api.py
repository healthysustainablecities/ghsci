"""Tier 4 — ``GET /access/{key}/view``: an access view over HTTP.

The tiled synthetic city of ``test_access_view_exactness`` (overlapping areas, a bar
searched to 600 m only), computed, published, then read through the route:

- the published view (no parameters, or the published ones spelled out) is the
  stored figure, ``exploratory: false``; any other is ``exploratory: true``, and a
  client cannot claim the published method (an unknown ``published`` parameter is
  ignored, as every route ignores one);
- a threshold beyond the search horizon is 422, an unknown destination or area file
  404, an access not computed 409;
- all of it under ``legacy_v0`` and ``legacy_v4_16`` alike: the views read the
  per-point distances of the published generation snapshot.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

import numpy as np
import pyarrow.parquet as pq
import pytest
import rasterio
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.routes import access as access_route
from ghsci.indicators import access_views
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.indicators.access_views import AccessView, square_values
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    distance_slug,
    grid_access_slug,
    score_slug,
)
from ghsci.orchestration import rasters
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.interfaces.feature import block_rule
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.access_view_city import KEY as SEEDED_KEY
from tests._support.access_view_city import AccessCity, access_city
from tests._support.backends import open_backend
from tests._support.grid import write_layer
from tests._support.stub_chain import isolate_loaders
from tests._support.workflow_plane import publish_data_preparation
from tests.integration.test_access_view_exactness import (
    AREAS,
    CATEGORIES,
    HORIZON,
    SHORT,
)
from tests.integration.test_custom_areas_add_up import per_point_file, run_city

pytestmark = [pytest.mark.integration, pytest.mark.pipeline]

KEYS = (SHORT, "convenience")
"""``bar``, searched to 600 m, and ``convenience`` at the default 2000 m."""


@dataclasses.dataclass(frozen=True)
class City:
    methodology: str
    client: TestClient
    project_id: str
    project: Any
    current: dict[str, Any]
    file_id: str
    network_mode: str | None
    root: Path
    """The project's artifact root."""
    per_point: Path


@pytest.fixture(scope="module", params=["legacy_v0", "legacy_v4_16"])
def city(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[City]:
    methodology = request.param
    tmp = tmp_path_factory.mktemp(f"view-api-{methodology}")
    slugs = [
        slug
        for key in (*KEYS, "fresh_food_market", "pt_any")
        for slug in (
            access_share_slug(key),
            area_slug(access_share_slug(key)),
            *([distance_slug(key)] if key != "pt_any" else []),
        )
    ]
    # Whose own scoring ``pt_any``'s squares take.
    slugs.append(grid_access_slug("pt_osm_any"))
    with isolate_loaders(), open_backend("duckdb", tmp / "backend") as backend:
        project, current, network_mode = run_city(
            backend,
            tmp,
            methodology,
            slugs=slugs,
            areas=AREAS,
            categories=CATEGORIES,
            indicator_overrides=HORIZON,
            snapshots=True,
        )
        plane = SqliteControlPlane(tmp / "control.sqlite")
        try:
            [record] = plane.project_config.list_projects()
            [snapshot] = plane.project_config.list_snapshots(record.id)
            # The run's generation snapshot is the published data preparation's,
            # where the deployment looks for the project's artifacts.
            phase_run_id = str(uuid4())
            (tmp / "data" / "artifacts").mkdir(parents=True)
            (tmp / "data" / "artifacts" / str(record.id)).symlink_to(tmp / "artifacts")
            per_point = per_point_file(tmp)
            generation = per_point.parent
            # The deployment's artifact root holds the grid layers, as in production.
            [grid_dir] = (tmp / "backend" / "artifacts").glob("*/grid")
            (tmp / "artifacts" / "grid").symlink_to(grid_dir)
            (generation.parent / phase_run_id).symlink_to(generation)
            publish_data_preparation(
                plane,
                str(record.id),
                config_snapshot_id=str(snapshot.id),
                phase_run_id=phase_run_id,
            )
            [area] = project.feature.list_current_features(
                feature_type_slug="custom_area", limit=1
            )
            app = create_app(backend, control_plane=plane)
            # Spanish is a preview language: offered where a deployment lists it.
            app.state.deployment = DeploymentConfig.model_validate(
                {
                    "i18n": {"preview_languages": ["es"]},
                    "storage": {"data_dir": str(tmp / "data")},
                }
            )
            client = TestClient(app)
            yield City(
                methodology,
                client,
                str(record.id),
                project,
                current,
                str(area.source_id),
                network_mode,
                tmp / "artifacts",
                per_point,
            )
        finally:
            plane.close()


def _get(city: City, key: str, **params: Any) -> Any:
    return city.client.get(
        f"/api/v1/projects/{city.project_id}/access/{key}/view", params=params
    )


def _ok(city: City, key: str, **params: Any) -> dict[str, Any]:
    response = _get(city, key, **params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _classes(city: City, key: str, breaks: list[float]) -> dict[str, Any]:
    """The classes of the stored squares' share (``format=classes``)."""
    result_set = city.current[grid_access_slug(key)]
    response = city.client.get(
        f"/api/v1/projects/{city.project_id}/indicator-results/{result_set.id}/values",
        params={"format": "classes", "breaks": breaks},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _medians(city: City, key: str) -> dict[Any, float | None]:
    return square_values(
        city.project,
        key,
        _share(500).model_copy(update={"statistic": "median_distance"}),
        network_mode=city.network_mode,
        per_point=city.per_point,
    )


def _no_result_squares(city: City, key: str) -> int:
    """The squares whose median walk is ``None`` or past the search."""
    horizon = _ok(city, key)["horizon_m"]
    return sum(m is None or m > horizon for m in _medians(city, key).values())


def _squares_with_a_point(city: City, key: str) -> int:
    """The squares with a street point that the methodology analyses, whether the
    point reaches ``key`` or not: those the map draws."""
    return len(_medians(city, key))


def _figures(body: dict[str, Any]) -> dict[str, float | None]:
    return {group["feature_id"]: group["value"] for group in body["groups"]}


def _stored(city: City, slug: str, unit: str) -> dict[str, float]:
    values = dict(
        city.project.indicator_result.list_values_for_set(city.current[slug].id)
    )
    if unit == "region":
        scope = reporting_scope_feature_ids(city.project, "region")
        return {str(f): v for f, v in values.items() if scope is None or f in scope}
    areas = {
        row.id
        for row in city.project.feature.list_current_features(
            feature_type_slug="custom_area"
        )
        if str(row.source_id) == unit.removeprefix("area:")
    }
    return {str(f): v for f, v in values.items() if f in areas}


def _units(city: City) -> list[str]:
    return ["region", f"area:{city.file_id}"]


def _slug(key: str, unit: str) -> str:
    share = access_share_slug(key)
    return share if unit == "region" else area_slug(share)


@pytest.mark.parametrize("key", KEYS)
def test_the_published_view_is_the_stored_figure(city: City, key: str) -> None:
    for unit in _units(city):
        for params in ({}, {"threshold_m": 500, "scoring": "binary"}):
            body = _ok(city, key, unit=unit, **params)
            assert body["published"] == {
                "threshold_m": 500,
                "scoring": "binary",
                "slope": None,
                "statistic": "share_within",
            }
            assert body["exploratory"] is False
            assert body["key"] == key and body["unit"] == unit
            assert _figures(body) == _stored(city, _slug(key, unit), unit)


def test_another_threshold_is_exploratory(city: City) -> None:
    for unit in _units(city):
        body = _ok(city, "convenience", unit=unit, threshold_m=800)
        stored = _stored(city, _slug("convenience", unit), unit)
        assert set(_figures(body)) == set(stored)
        assert body["exploratory"] is True
        # a farther threshold reaches at least as many people
        assert all(
            v is not None and v >= stored[fid] - 1e-9
            for fid, v in _figures(body).items()
        )


def test_the_client_cannot_claim_the_published_method(city: City) -> None:
    body = _ok(city, SHORT, threshold_m=400, published="true")
    assert body["exploratory"] is True
    assert _figures(body) != _stored(city, access_share_slug(SHORT), "region")


def test_the_median_distance(city: City) -> None:
    body = _ok(city, "convenience", statistic="median_distance")
    assert body["exploratory"] is True
    values = [v for v in _figures(body).values() if v is not None]
    assert values and all(0 <= v <= 1500 for v in values)


def test_a_soft_view_without_a_slope_takes_the_default(city: City) -> None:
    implicit = _ok(city, SHORT, scoring="soft_threshold")
    explicit = _ok(city, SHORT, scoring="soft_threshold", slope=5)
    assert implicit["exploratory"] is True
    assert _figures(implicit) == _figures(explicit)


def test_a_threshold_beyond_the_horizon_is_422(city: City) -> None:
    response = _get(city, SHORT, threshold_m=800)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert "600" in response.json()["detail"]


def test_errors(city: City) -> None:
    assert _get(city, "nowhere").status_code == 404
    assert _get(city, SHORT, unit="area:nowhere").status_code == 404
    assert _get(city, SHORT, unit="district").status_code == 400
    assert _get(city, SHORT, threshold_m=10).status_code == 400
    # computable, but not computed by this analysis
    response = _get(city, "pt_gtfs_any")
    assert response.status_code == 409
    assert response.json()["code"] == "precondition_failed"


def test_the_city_summary_says_the_share_is_per_person(city: City) -> None:
    response = city.client.get(f"/api/v1/projects/{city.project_id}/city-summary")
    assert response.status_code == 200, response.text
    notes = {f["slug"]: f["basis_note"] for f in response.json()["figures"]}
    assert notes[access_share_slug(SHORT)] == BASIS_NOTES["per_person"]


def test_the_city_summary_says_which_walk_a_share_was_scored_with(city: City) -> None:
    body = city.client.get(f"/api/v1/projects/{city.project_id}/city-summary").json()
    walks = {f["slug"]: f["walk"] for f in body["figures"]}
    assert walks[access_share_slug("pt_any")] == {
        "distances_m": [500],
        "gradual": False,
    }
    assert not any(walk for slug, walk in walks.items() if "access" not in slug)


# --- A small city seeded at the repositories: states a run does not reach. ---


def _region_figure(city: AccessCity) -> float:
    response = city.client.get(
        f"/api/v1/projects/{city.project_id}/access/{SEEDED_KEY}/view",
        params={"threshold_m": 800},
    )
    assert response.status_code == 200, response.text
    [group] = response.json()["groups"]
    value: float = group["value"]
    return value


def test_missing_per_point_distances_are_409(tmp_path: Path) -> None:
    """A project whose published generation holds no per-point walking distances has
    its city share but nothing to re-read: not an unknown destination, an analysis
    to run."""
    with access_city(
        tmp_path, squares=200, columns=20, areas=2, distance=False
    ) as city:
        response = city.client.get(
            f"/api/v1/projects/{city.project_id}/access/{SEEDED_KEY}/view"
        )
    assert response.status_code == 409, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "precondition_failed"
    assert "snapshot" in body["detail"]


def test_a_new_data_preparation_is_read_afresh(tmp_path: Path) -> None:
    """The view keeps its canonical reads while the data preparation stays the
    published one, and reads the people again once a new one is published."""
    with access_city(tmp_path, squares=200, columns=20, areas=2) as city:
        before = _region_figure(city)
        assert city.distances is not None
        distances = city.distances
        # Everyone moves to the squares within 800 m: the share becomes 100.
        write_layer(
            city.project,
            "population_total",
            {
                fid: 10.0 if d is not None and d <= 800 else 0.0
                for fid, d in distances.items()
            },
        )
        assert _region_figure(city) == before  # same data preparation, kept reads
        city.publish_data_preparation(generation=2)
        after = _region_figure(city)
    assert before < 99
    assert after == pytest.approx(100.0)


def test_new_results_are_read_into_a_cache_of_their_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept reads of a view go with the results they were of: a re-computed
    analysis under the same data preparation does not add to them."""
    caches: list[Any] = []

    def recorded(*args: Any, **kwargs: Any) -> Any:
        caches.append(kwargs["input_cache"])
        return access_views.region_view(*args, **kwargs)

    monkeypatch.setattr(access_route, "region_view", recorded)
    with access_city(tmp_path, squares=200, columns=20, areas=2) as city:
        _region_figure(city)
        _region_figure(city)
        plane = city.client.app.state.control_plane  # type: ignore[attr-defined]
        original = plane.phase_output.get_current

        def recomputed(project_id: str, scenario_key: str, phase_key: str) -> Any:
            if phase_key == "indicator_computation":
                return SimpleNamespace(current_output_id="second")
            return original(project_id, scenario_key, phase_key)

        monkeypatch.setattr(plane.phase_output, "get_current", recomputed)
        _region_figure(city)

    first, again, second = caches
    assert first is again
    assert second is not first


def test_the_view_names_its_horizon_and_area_files(city: City) -> None:
    """What the Explore controls are built from: the slider's top (each key's search
    horizon) and the area files a unit can name."""
    assert _ok(city, SHORT)["horizon_m"] == 600
    body = _ok(city, "convenience")
    assert body["horizon_m"] == 2000
    [area_file] = body["area_files"]
    assert area_file["source_id"] == city.file_id
    assert "name" in area_file


# --- The square map at the view's threshold: a value raster written on demand. ---


def _share(threshold_m: int) -> AccessView:
    return AccessView(
        threshold_m=threshold_m, scoring="binary", statistic="share_within"
    )


def _view_key(city: City, threshold_m: int) -> str:
    return rasters.view_raster_key(
        city.project,
        city.root,
        "convenience",
        _share(threshold_m),
        network_mode=city.network_mode,
        per_point=city.per_point,
    )


def _drawn(city: City, path: Path) -> dict[Any, float]:
    """The squares the raster at ``path`` has a value for."""
    with rasterio.open(path) as src:
        value = src.read(1)
    index = city.project.grid_layers._need_index()
    return {
        fid: float(v)
        for fid, v in zip(index.ids, value[index.rows, index.cols], strict=True)
        if not np.isnan(v)
    }


def _views(city: City) -> list[Path]:
    return list((city.root / "rasters" / "views").glob("*.tif"))


def test_view_threshold_beyond_limit_is_422(city: City) -> None:
    assert _ok(city, SHORT)["horizon_m"] == 600
    assert _get(city, SHORT, threshold_m=650).status_code == 422


def test_view_threshold_off_step_is_422(city: City) -> None:
    response = _get(city, "convenience", threshold_m=525)
    assert response.status_code == 422
    assert "multiple of 50" in response.json()["detail"]


def test_view_raster_matches_cell_values(city: City) -> None:
    body = _ok(city, "convenience", threshold_m=800)
    assert _ok(city, "convenience", unit=f"area:{city.file_id}")["raster_key"] is None
    files = rasters.raster_files(city.root, body["raster_key"])
    assert files is not None and files.rule == "weighted"
    drawn = _drawn(city, files.value)
    expected = square_values(
        city.project,
        "convenience",
        _share(800),
        network_mode=city.network_mode,
        per_point=city.per_point,
    )
    expected = {fid: v for fid, v in expected.items() if v is not None}
    assert drawn and drawn == pytest.approx(expected, abs=1e-6)
    tilejson = city.client.get(
        f"/api/v1/projects/{city.project_id}/rasters/{body['raster_key']}.json"
    )
    assert tilejson.status_code == 200, tilejson.text


def test_view_raster_is_reused_and_pruned(
    city: City, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _view_key(city, 700)
    before = _views(city)
    assert _view_key(city, 700) == key
    assert _views(city) == before
    assert rasters.raster_files(city.root, "view-../x") is None
    monkeypatch.setattr(rasters, "VIEW_RASTERS_KEPT", 3)
    keys = [_view_key(city, t) for t in (1000, 1050, 1100, 1150)]
    assert {p.stem for p in _views(city)} == {k.removeprefix("view-") for k in keys[1:]}


def test_a_new_gtfs_threshold_gives_the_pt_any_squares_a_new_key(
    city: City, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The published ``pt_any`` scores each source at its own stored parameters; the
    view holds OpenStreetMap's alone. Rescored at another timetable threshold, on the
    same distances, its squares are another file. A client's own view scores both
    sources at its threshold, so it keeps its file."""
    results = city.project.indicator_result
    sets = results.current_succeeded_sets_by_slug(network_mode=city.network_mode)
    [square] = city.project.feature.list_current_features(
        feature_type_slug="grid_cell", limit=1
    )
    # The names are under test, not the values: this city has no timetable.
    monkeypatch.setattr(access_views, "square_values", lambda *_, **__: {square.id: 1})

    def key(gtfs_threshold_m: int, *, published: bool) -> str | None:
        stop = sets[score_slug("pt_osm_any")]
        gtfs = stop.model_copy(
            update={
                "parameters_json": stop.parameters_json
                | {"threshold_m": gtfs_threshold_m}
            }
        )
        held = sets | {
            distance_slug("pt_gtfs_any"): sets[distance_slug("pt_osm_any")],
            score_slug("pt_gtfs_any"): gtfs,
        }
        monkeypatch.setattr(results, "current_succeeded_sets_by_slug", lambda **_: held)
        return rasters.view_raster_key(
            city.project,
            city.root,
            "pt_any",
            _share(500),
            network_mode=city.network_mode,
            per_point=city.per_point,
            published=published,
        )

    assert key(500, published=True) is not None
    assert key(500, published=True) == key(500, published=True)
    assert key(400, published=True) != key(500, published=True)
    assert key(400, published=False) == key(500, published=False)


def test_new_population_gives_the_squares_a_new_key(tmp_path: Path) -> None:
    """The squares are blended by their people when zoomed out, so new people are a
    new image; the plain-mean distance squares hold none and keep their name."""
    with access_city(tmp_path, squares=200, columns=20, areas=2) as city:

        def keys() -> tuple[str, str]:
            response = city.client.get(
                f"/api/v1/projects/{city.project_id}/access/{SEEDED_KEY}/view"
            )
            assert response.status_code == 200, response.text
            body = response.json()
            return body["raster_key"], body["distance_raster_key"]

        before = keys()
        assert None not in before
        assert keys() == before
        write_layer(
            city.project, "population_total", dict.fromkeys(city.distances or {}, 3.0)
        )
        after = keys()
    assert after[0] != before[0]
    assert after[1] == before[1]


@pytest.mark.parametrize("key", ["convenience", "pt_any"])
def test_view_raster_blocks_like_the_published_map(city: City, key: str) -> None:
    """At the published threshold the view's raster is the published one: the same
    squares, scope, block rule and people, so it looks the same at every zoom. The
    Analysis page counts on it: at that distance it keeps the published raster."""
    result_set = city.current[grid_access_slug(key)]
    definition = city.project.indicator_catalog.get(result_set.indicator_slug)
    rule = block_rule(definition.unit, definition.aggregation_method)
    assert rule == "weighted"
    rasters.publish_rasters(city.project, city.root)
    [published_key] = rasters.grid_raster_keys(
        city.project, [(result_set, rule)]
    ).values()
    published = rasters.raster_files(city.root, published_key)
    view = rasters.raster_files(city.root, _ok(city, key)["raster_key"])
    assert published is not None and view is not None
    assert (view.rule, view.people, view.scope) == (
        published.rule,
        published.people,
        published.scope,
    )
    with rasterio.open(published.value) as a, rasterio.open(view.value) as b:
        assert a.transform == b.transform and a.shape == b.shape
        np.testing.assert_allclose(b.read(1), a.read(1), atol=1e-9, equal_nan=True)


def test_published_threshold_off_step_is_not_422(tmp_path: Path) -> None:
    """A per-slug override off the 50 m step is the published view, never refused;
    a client asking for it by name is."""
    with access_city(
        tmp_path, squares=200, columns=20, areas=2, threshold_m=525
    ) as city:
        url = f"/api/v1/projects/{city.project_id}/access/{SEEDED_KEY}/view"
        response = city.client.get(url)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["published"]["threshold_m"] == 525
        assert body["exploratory"] is False
        assert city.client.get(url, params={"threshold_m": 525}).status_code == 422


def test_the_view_names_its_destination_in_the_reader_s_language(city: City) -> None:
    english = _ok(city, "convenience")
    assert english["destination"] == "convenience store"
    assert english["destination_indefinite"] == "a convenience store"
    spanish = city.client.get(
        f"/api/v1/projects/{city.project_id}/access/convenience/view",
        headers={"Accept-Language": "es"},
    ).json()
    assert spanish["destination"] == "tienda de barrio"
    assert spanish["destination_indefinite"] == "una tienda de barrio"


def test_daily_needs_is_the_longest_of_its_walks(city: City) -> None:
    body = _ok(city, "daily_needs")
    assert body["key"] == "daily_needs"
    assert body["raster_key"] is not None
    assert body["groups"]
    assert _ok(city, "daily_needs", statistic="median_distance")["groups"]
    # Backend level: a square whose longest walk is within reach has each walk so.
    view = AccessView(threshold_m=500, scoring="binary", statistic="share_within")

    def squares(key: str) -> dict[Any, float | None]:
        return square_values(
            city.project,
            key,
            view,
            network_mode=city.network_mode,
            per_point=city.per_point,
        )

    needs = squares("daily_needs")
    food, convenience = squares("fresh_food_market"), squares("convenience")
    for square, value in needs.items():
        assert value is not None
        assert value <= min(food[square] or 0.0, convenience[square] or 0.0) + 1e-9


def test_daily_needs_names_its_three_walks_in_the_reader_s_language(city: City) -> None:
    english = _ok(city, "daily_needs")
    assert english["destination"] == (
        "fresh food market, convenience store and public transport stop"
    )
    spanish = city.client.get(
        f"/api/v1/projects/{city.project_id}/access/daily_needs/view",
        headers={"Accept-Language": "es"},
    ).json()
    assert spanish["destination"] == (
        "mercado de alimentos, tienda de barrio y parada de transporte público"
    )


def test_access_view_returns_distance_and_no_result_rasters(city: City) -> None:
    body = _ok(city, "daily_needs")
    # The city reaches every point, so no square lacks a result: no raster to draw.
    assert body["distance_raster_key"] != body["raster_key"]
    assert body["no_result_raster_key"] is None
    response = city.client.get(
        f"/api/v1/projects/{city.project_id}/rasters/{body['distance_raster_key']}.json"
    )
    assert response.status_code == 200, response.text
    area = _ok(city, "convenience", unit=f"area:{city.file_id}")
    assert area["distance_raster_key"] is None and area["no_result_raster_key"] is None


def test_distance_and_no_result_rasters_do_not_follow_the_threshold(
    city: City,
) -> None:
    """They hold distances, not shares: another threshold writes neither again."""
    near, far = (
        [
            rasters.view_raster_key(
                city.project,
                city.root,
                "bar",
                _share(threshold_m),
                network_mode=city.network_mode,
                per_point=city.per_point,
                published=published,
                raster=raster,
            )
            for raster in ("distance", "no_result", None)
        ]
        for threshold_m, published in ((500, True), (400, False))
    )
    assert near[:2] == far[:2] and near[0] is not None
    assert near[2] != far[2]


def test_a_square_with_no_distance_is_drawn_only_in_the_no_result_raster(
    city: City, tmp_path: Path
) -> None:
    import pyarrow as pa
    import pyarrow.compute as pc

    # The published per-point file, with every distance of one square left out.
    table = pq.read_table(city.per_point)
    target = table["grid_id"][0].as_py()
    mask = pc.equal(table["grid_id"], target)
    columns = {
        name: (
            pc.if_else(mask, pa.scalar(None, table[name].type), table[name])
            if name == distance_slug("convenience")
            else table[name]
        )
        for name in table.column_names
    }
    edited = tmp_path / "per_point.parquet"
    pq.write_table(pa.table(columns, schema=table.schema), edited)
    kwargs: dict[str, Any] = {
        "network_mode": city.network_mode,
        "per_point": edited,
    }
    view = AccessView(threshold_m=500, scoring="binary", statistic="share_within")
    key = rasters.view_raster_key(
        city.project, city.root, "convenience", view, raster="no_result", **kwargs
    )
    assert key is not None
    response = city.client.get(f"/api/v1/projects/{city.project_id}/rasters/{key}.json")
    assert response.status_code == 200, response.text
    files = rasters.raster_files(city.root, key)
    assert files is not None and files.rule == "mean"
    drawn = _drawn(city, files.value)
    [square] = drawn
    assert drawn[square] == 1.0 and str(square) == target
    medians = square_values(
        city.project,
        "convenience",
        view.model_copy(update={"statistic": "median_distance"}),
        **kwargs,
    )
    assert [fid for fid, m in medians.items() if m is None] == [square]


def test_the_two_rasters_draw_the_median_of_all_points(city: City) -> None:
    """A street point that reaches nothing counts as the farthest: a square with too
    many of them is past the search, though some of its points reach a bar."""
    kwargs: dict[str, Any] = {
        "network_mode": city.network_mode,
        "per_point": city.per_point,
    }

    def drawn(raster: Literal["distance", "no_result"]) -> dict[Any, float]:
        key = rasters.view_raster_key(
            city.project, city.root, SHORT, _share(500), raster=raster, **kwargs
        )
        assert key is not None, f"no {raster} raster: the city has no such square"
        return _drawn(city, rasters._view_path(city.root, key.removeprefix("view-")))

    distance, no_result = drawn("distance"), drawn("no_result")
    medians = square_values(
        city.project,
        SHORT,
        _share(500).model_copy(update={"statistic": "median_distance"}),
        **kwargs,
    )
    within = {fid: m for fid, m in medians.items() if m is not None and m <= 600}
    assert distance and distance == pytest.approx(within, abs=1e-3)
    assert no_result == dict.fromkeys(medians.keys() - within.keys(), 1.0)

    points = pq.read_table(
        city.per_point, columns=["grid_id", distance_slug(SHORT)]
    ).to_pylist()
    reached = {p["grid_id"] for p in points if p[distance_slug(SHORT)] is not None}
    assert reached & {str(fid) for fid in no_result}


# --- The squares and residents in each class of the map. ---


def test_the_view_counts_its_squares_at_the_limits_asked(city: City) -> None:
    breaks: list[float] = [20, 40, 60, 80]
    view = _ok(city, SHORT, breaks=breaks)["classes"]
    stored = _classes(city, SHORT, breaks)
    assert view["breaks"] == breaks
    assert view["cells"] == stored["cells"]
    # Sums of the same fractions in another order.
    assert view["population"] == pytest.approx(stored["population"])
    assert sum(view["population"]) > 0


def test_squares_that_reach_nothing_are_in_the_last_class(city: City) -> None:
    near = _ok(city, SHORT, statistic="median_distance", breaks=[500, 1000])["classes"]
    assert near["breaks"] == [500, 1000]
    assert near["cells"][-1] >= _no_result_squares(city, SHORT) > 0
    assert sum(near["cells"]) == _squares_with_a_point(city, SHORT)


def test_the_residents_of_a_class_are_those_of_its_squares(city: City) -> None:
    """The last class also holds the residents of the squares past the search."""
    horizon = _ok(city, SHORT)["horizon_m"]
    medians = _medians(city, SHORT)
    people = city.project.grid_layers.values("population_total")
    last = {fid for fid, m in medians.items() if m is None or m >= 500}
    past = {fid for fid in last if (m := medians[fid]) is None or m > horizon}
    counts = _ok(city, SHORT, statistic="median_distance", breaks=[250, 500])["classes"]
    assert sum(counts["population"]) == pytest.approx(sum(people[f] for f in medians))
    assert counts["population"][-1] == pytest.approx(sum(people[f] for f in last))
    # Both parts of the last class have residents, so neither can go missing unseen.
    assert 0 < sum(people[f] for f in past) < counts["population"][-1]


def test_a_square_without_a_share_is_in_no_class(
    city: City, monkeypatch: pytest.MonkeyPatch
) -> None:
    breaks: list[float] = [20, 40, 60, 80]
    before = _ok(city, SHORT, breaks=breaks)["classes"]
    shares = square_values(
        city.project,
        SHORT,
        _share(500),
        network_mode=city.network_mode,
        per_point=city.per_point,
    )
    # One of the first class, so that it cannot pass for one of the last.
    blank = next(fid for fid, share in shares.items() if share == 0)
    monkeypatch.setattr(
        access_route,
        "square_values",
        lambda *args, **kwargs: square_values(*args, **kwargs) | {blank: None},
    )
    after = _ok(city, SHORT, breaks=breaks)["classes"]
    assert after["cells"] == [before["cells"][0] - 1, *before["cells"][1:]]
    people = city.project.grid_layers.values("population_total")[blank]
    assert after["population"] == pytest.approx(
        [before["population"][0] - people, *before["population"][1:]]
    )


def test_the_squares_counted_are_the_squares_coloured(city: City) -> None:
    """Those of the distance raster and of the no-result one together."""
    body = _ok(city, SHORT, statistic="median_distance", breaks=[250, 500])
    drawn: list[set[Any]] = []
    for raster in ("distance", "no_result"):
        name = f"{raster}_raster_key"
        assert body[name] is not None, (
            f"no {raster} raster: the city has no such square"
        )
        files = rasters.raster_files(city.root, body[name])
        assert files is not None, name
        # A tile colours a value inside the reporting scope only.
        assert files.scope is not None
        scope = _drawn(city, files.scope)
        drawn.append({f for f in _drawn(city, files.value) if scope[f] == 1})
    distance, no_result = drawn
    assert distance and no_result and not distance & no_result
    assert sum(body["classes"]["cells"]) == len(distance) + len(no_result)


def test_only_squares_in_the_reporting_scope_count(
    city: City, monkeypatch: pytest.MonkeyPatch
) -> None:
    squares = list(_medians(city, SHORT))
    half = set(squares[: len(squares) // 2])

    def scope(backend: Any, grain: str) -> Any:
        if grain == "grid_cell":
            return half
        return reporting_scope_feature_ids(backend, grain)

    monkeypatch.setattr(access_route, "reporting_scope_feature_ids", scope)
    body = _ok(city, SHORT, statistic="median_distance", breaks=[500])
    assert sum(body["classes"]["cells"]) == len(half) < len(squares)


def test_no_limits_no_counts(city: City) -> None:
    assert _ok(city, SHORT)["classes"] is None


@pytest.mark.parametrize("breaks", [[2, 1], [1, 1], list(range(25))])
def test_bad_limits_are_422(city: City, breaks: list[float]) -> None:
    assert _get(city, SHORT, breaks=breaks).status_code == 422


def test_limits_are_of_the_whole_city_only(city: City) -> None:
    """An area view has no squares of its own."""
    response = _get(city, SHORT, unit=f"area:{city.file_id}", breaks=[50])
    assert response.status_code == 422
