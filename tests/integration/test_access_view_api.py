"""Tier 4 — ``GET /access/{key}/view``: an access view over HTTP.

The tiled synthetic city of ``test_access_view_exactness`` (overlapping areas, a bar
searched to 600 m only), computed, published, then read through the route:

- the published view (no parameters, or the published ones spelled out) is the
  stored figure, ``exploratory: false``; any other is ``exploratory: true``, and a
  client cannot claim the published method (an unknown ``published`` parameter is
  ignored, as every route ignores one);
- a threshold beyond the search horizon is 422, an unknown destination or area file
  404, an access not computed 409;
- under ``legacy_v4_16`` views are unavailable: the reason in the reader's language,
  the published figures, and the city summary's basis note says the map and the
  share use different points (``metrics.mixed_support``, the same rule).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.vocabulary import translate
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.indicators.access_views import VIEWS_UNAVAILABLE_REASON
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    grid_distance_slug,
)
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.settings.deployment import DeploymentConfig, I18nSettings
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.access_view_city import KEY as SEEDED_KEY
from tests._support.access_view_city import MODE as SEEDED_MODE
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
from tests.integration.test_custom_areas_add_up import run_city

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


@pytest.fixture(scope="module", params=["legacy_v0", "legacy_v4_16"])
def city(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[City]:
    methodology = request.param
    tmp = tmp_path_factory.mktemp(f"view-api-{methodology}")
    slugs = [
        slug
        for key in KEYS
        for slug in (
            access_share_slug(key),
            area_slug(access_share_slug(key)),
            grid_distance_slug(key),
        )
    ]
    with isolate_loaders(), open_backend("duckdb", tmp / "backend") as backend:
        project, current, _ = run_city(
            backend,
            tmp,
            methodology,
            slugs=slugs,
            areas=AREAS,
            categories=CATEGORIES,
            indicator_overrides=HORIZON,
        )
        plane = SqliteControlPlane(tmp / "control.sqlite")
        try:
            [record] = plane.project_config.list_projects()
            [snapshot] = plane.project_config.list_snapshots(record.id)
            publish_data_preparation(
                plane, str(record.id), config_snapshot_id=str(snapshot.id)
            )
            [area] = project.feature.list_current_features(
                feature_type_slug="custom_area", limit=1
            )
            app = create_app(backend, control_plane=plane)
            # Spanish is a preview language: offered where a deployment lists it.
            app.state.deployment = DeploymentConfig(
                i18n=I18nSettings(preview_languages=["es"])
            )
            client = TestClient(app)
            yield City(
                methodology,
                client,
                str(record.id),
                project,
                current,
                str(area.source_id),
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
        if city.methodology == "legacy_v4_16":
            assert body["exploratory"] is False
            assert _figures(body) == stored
            continue
        assert body["exploratory"] is True
        # a farther threshold reaches at least as many people
        assert all(
            v is not None and v >= stored[fid] - 1e-9
            for fid, v in _figures(body).items()
        )


def test_the_client_cannot_claim_the_published_method(city: City) -> None:
    if city.methodology == "legacy_v4_16":
        pytest.skip("no views to claim")
    body = _ok(city, SHORT, threshold_m=400, published="true")
    assert body["exploratory"] is True
    assert _figures(body) != _stored(city, access_share_slug(SHORT), "region")


def test_the_median_distance(city: City) -> None:
    if city.methodology == "legacy_v4_16":
        pytest.skip("no views")
    body = _ok(city, "convenience", statistic="median_distance")
    assert body["exploratory"] is True
    values = [v for v in _figures(body).values() if v is not None]
    assert values and all(0 <= v <= 1500 for v in values)


def test_a_soft_view_without_a_slope_takes_the_default(city: City) -> None:
    if city.methodology == "legacy_v4_16":
        pytest.skip("no views")
    implicit = _ok(city, SHORT, scoring="soft_threshold")
    explicit = _ok(city, SHORT, scoring="soft_threshold", slope=5)
    assert implicit["exploratory"] is True
    assert _figures(implicit) == _figures(explicit)


def test_a_threshold_beyond_the_horizon_is_422(city: City) -> None:
    if city.methodology == "legacy_v4_16":
        pytest.skip("no views: the published figures, whatever the threshold")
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


def test_views_are_unavailable_under_a_mixed_support_method(city: City) -> None:
    body = _ok(city, SHORT)
    if city.methodology == "legacy_v0":
        assert body["views_available"] is True and body["reason"] is None
        return
    assert body["views_available"] is False
    assert body["reason"] == VIEWS_UNAVAILABLE_REASON
    spanish = city.client.get(
        f"/api/v1/projects/{city.project_id}/access/{SHORT}/view",
        headers={"Accept-Language": "es"},
    ).json()["reason"]
    assert spanish == translate("es", "access.views_unavailable", "")
    assert spanish and spanish != VIEWS_UNAVAILABLE_REASON


def test_the_city_summary_says_when_the_supports_differ(city: City) -> None:
    response = city.client.get(f"/api/v1/projects/{city.project_id}/city-summary")
    assert response.status_code == 200, response.text
    notes = {f["slug"]: f["basis_note"] for f in response.json()["figures"]}
    expected = "mixed_support" if city.methodology == "legacy_v4_16" else "per_person"
    assert notes[access_share_slug(SHORT)] == BASIS_NOTES[expected]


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


def test_a_missing_measurement_is_409_naming_it(tmp_path: Path) -> None:
    """A project computed before the walking distance existed has its city share but
    no ``grid_distance_<key>_m``: not an unknown destination, an analysis to run."""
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
    assert grid_distance_slug(SEEDED_KEY) in body["detail"]


def test_a_new_data_preparation_is_read_afresh(tmp_path: Path) -> None:
    """The view keeps its canonical reads while the data preparation stays the
    published one, and reads the people again once a new one is published."""
    with access_city(tmp_path, squares=200, columns=20, areas=2) as city:
        before = _region_figure(city)
        distances = city.project.grid_layers.result_values(
            city.project.indicator_result.current_succeeded_sets_by_slug(
                network_mode=SEEDED_MODE
            )[grid_distance_slug(SEEDED_KEY)],
            include_nulls=True,
        )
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


def test_the_view_names_its_horizon_and_area_files(city: City) -> None:
    """What the Explore controls are built from: the slider's top (each key's search
    horizon) and the area files a unit can name."""
    assert _ok(city, SHORT)["horizon_m"] == 600
    body = _ok(city, "convenience")
    assert body["horizon_m"] == 2000
    [area_file] = body["area_files"]
    assert area_file["source_id"] == city.file_id
    assert "name" in area_file
