"""Tier 5 — ``/api/v1/catalog/*`` endpoints + ETag round-trip."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


@pytest.mark.e2e
def test_enums_endpoint_returns_static_vocabularies(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/enums")
    assert response.status_code == 200
    body = response.json()
    assert "spatial_containment" in body["relationship_kinds"]
    assert "annual" in body["update_frequencies"]
    assert any(c["code"] == "AU" for c in body["countries"])
    assert any(c["code"] == "IT" and c["name"] == "Italy" for c in body["countries"])
    assert len(body["countries"]) > 150
    assert any(crs["id"] == "EPSG:4326" for crs in body["crs"])
    assert response.headers["cache-control"] == ("public, max-age=300, must-revalidate")
    assert response.headers["etag"].startswith('"')


@pytest.mark.e2e
def test_etag_round_trip_returns_304(client: TestClient) -> None:
    initial = client.get("/api/v1/catalog/enums")
    etag = initial.headers["etag"]
    follow_up = client.get("/api/v1/catalog/enums", headers={"If-None-Match": etag})
    assert follow_up.status_code == 304
    assert follow_up.headers["etag"] == etag


@pytest.mark.e2e
def test_presets_endpoint_lists_bundled_entries(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/presets")
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    assert {"ghs_pop_2023a", "osm_geofabrik_planet_latest"} <= ids


@pytest.mark.e2e
def test_presets_endpoint_filterable_by_loader(client: TestClient) -> None:
    response = client.get(
        "/api/v1/catalog/presets", params={"loader": "raster_grid_loader"}
    )
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    # All three population presets ride RasterGridLoader (upload + the two
    # auto-fetch providers); the filter must return exactly these.
    assert ids == {"ghs_pop_2023a", "worldpop_r2025a", "ghsl_ghs_pop_r2023a"}


@pytest.mark.e2e
def test_metrics_endpoint_publishes_portal_grains_with_copy(
    client: TestClient,
) -> None:
    """The portal catalog over the wire: portal grains only, dressed in reader copy.

    The registry is the source for structure and ``_metric_labels`` for wording; this
    checks the two arrive joined, ordered, and free of the sample-point grain."""
    response = client.get("/api/v1/catalog/metrics")
    assert response.status_code == 200
    items = response.json()["items"]
    metrics = {item["key"]: item for item in items}

    # An access metric publishes its map surface (the walking distance) and its city
    # figure (the share) — never the sample-point producer they are both derived from.
    access = metrics["sp_access_fresh_food_market_score"]
    assert [(g["grain"], g["slug"]) for g in access["grains"]] == [
        ("grid_cell", "grid_distance_fresh_food_market_m"),
        ("region", "pop_pct_access_500m_fresh_food_market_score"),
    ]
    # Copy a reader can act on: the concept, the 500 m threshold, the unit in words.
    assert access["label"] == "Access to a fresh food market"
    assert "500 m" in access["summary"]
    assert access["unit_label"] == "% with access"
    assert access["topic_label"] == "Access to destinations"
    # The city figure states how it was formed — the panel renders this instead of a
    # row count, so it has to travel with the grain.
    grid = next(g for g in access["grains"] if g["grain"] == "grid_cell")
    assert grid["unit_label"] == "metres to the nearest"
    region = next(g for g in access["grains"] if g["grain"] == "region")
    assert region["label"] == "Whole city"
    assert "weighted by where people live" in region["basis_note"]

    # Population density groups two direct grains via its explicit tag.
    assert [g["grain"] for g in metrics["population_density"]["grains"]] == [
        "grid_cell",
        "region",
    ]

    # Compute intermediates are not portal objects.
    assert not [k for k in metrics if k.startswith("sp_distance_")]
    assert not [
        g for item in items for g in item["grains"] if g["grain"] == "sample_point"
    ]

    # The topic's stable key travels with its heading: a client groups and draws
    # icons by the key, whatever language the heading is in.
    assert access["topic"] == "access"

    assert response.headers["cache-control"] == "public, max-age=300, must-revalidate"
    assert response.headers["etag"].startswith('"')


@pytest.mark.e2e
def test_languages_offer_previews_only_where_the_deployment_lists_them(
    tmp_path: Path,
) -> None:
    from ghsci.settings.deployment import DeploymentConfig, I18nSettings

    with duckdb_backend(tmp_path) as backend:
        default = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        ).get("/api/v1/catalog/languages")
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        # As the composition root does (``create_app_from_deployment``).
        app.state.deployment = DeploymentConfig(
            i18n=I18nSettings(preview_languages=["es"])
        )
        preview = TestClient(app).get("/api/v1/catalog/languages")

    assert default.status_code == 200
    assert default.json()["items"] == [
        {"tag": "en", "name": "English", "dir": "ltr", "status": "stable"}
    ]
    assert preview.json()["items"][1] == {
        "tag": "es",
        "name": "español",
        "dir": "ltr",
        "status": "preview",
    }
    assert default.headers["etag"] != preview.headers["etag"]


@pytest.mark.e2e
def test_english_catalogues_are_unchanged_byte_for_byte(client: TestClient) -> None:
    from ghsci._hashing import canonical_blob
    from ghsci.catalog import enums_payload
    from ghsci.indicators.metrics import PublishedMetricsResponse, published_metrics

    # Spanish is a preview language this deployment does not offer.
    metrics = client.get("/api/v1/catalog/metrics", headers={"Accept-Language": "es"})
    enums = client.get("/api/v1/catalog/enums?lang=es")

    assert metrics.content == canonical_blob(
        PublishedMetricsResponse(items=published_metrics()).model_dump(mode="json")
    )
    assert enums.content == canonical_blob(enums_payload().model_dump(mode="json"))
    assert metrics.headers["content-language"] == "en"
    assert "Accept-Language" in metrics.headers["vary"]


@pytest.mark.e2e
def test_catalogues_answer_in_the_request_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.settings.deployment import DeploymentConfig, I18nSettings

    monkeypatch.setattr(
        "ghsci.api.vocabulary._translations",
        lambda tag: (
            {
                # Reverses the English order of two access metrics.
                "metric.sp_access_fresh_food_market_score.label": "Acceso a un mercado",
                "metric.sp_access_convenience_score.label": "Tienda de conveniencia",
                "metric.sp_access_fresh_food_market_score.grid_unit_label": "puntuación",
                "topic.access": "Acceso a destinos",
                "grain.region": "Toda la ciudad",
            }
            if tag == "es"
            else {}
        ),
    )
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        app.state.deployment = DeploymentConfig(
            i18n=I18nSettings(preview_languages=["es"])
        )
        client = TestClient(app)
        english = client.get("/api/v1/catalog/metrics")
        spanish = client.get(
            "/api/v1/catalog/metrics", headers={"Accept-Language": "es-MX"}
        )
        revalidated = client.get(
            "/api/v1/catalog/metrics",
            headers={
                "Accept-Language": "es-MX",
                "If-None-Match": spanish.headers["etag"],
            },
        )
        countries = client.get("/api/v1/catalog/enums?lang=es").json()["countries"]

    assert spanish.headers["content-language"] == "es"
    assert "Accept-Language" in spanish.headers["vary"]
    assert spanish.headers["etag"] != english.headers["etag"]
    assert revalidated.status_code == 304

    keys = [item["key"] for item in spanish.json()["items"]]
    english_keys = [item["key"] for item in english.json()["items"]]
    fresh, convenience = (
        "sp_access_fresh_food_market_score",
        "sp_access_convenience_score",
    )
    assert english_keys.index(convenience) < english_keys.index(fresh)
    assert keys.index(fresh) < keys.index(convenience)

    access = next(i for i in spanish.json()["items"] if i["key"] == fresh)
    assert access["label"] == "Acceso a un mercado"
    assert access["topic_label"] == "Acceso a destinos"
    assert access["topic"] == "access"
    assert (
        access["summary"]
        == next(i for i in english.json()["items"] if i["key"] == fresh)["summary"]
    ), "an untranslated string reads in English"
    grid, region = access["grains"]
    assert grid["unit_label"] == "puntuación"
    assert region["label"] == "Toda la ciudad"
    assert region["unit_label"] == "% with access"

    names = {c["code"]: c["name"] for c in countries}
    assert names["ES"] == "España"
    assert names["DE"] == "Alemania"
    # Accents only break ties: Bélgica sorts before Belice, not after Bután.
    order = [c["name"] for c in countries]
    assert order.index("Bélgica") < order.index("Belice") < order.index("Bután")
