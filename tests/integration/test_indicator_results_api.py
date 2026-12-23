"""Tier 4 — the indicator-results values HTTP surface.

``GET /api/v1/projects/{id}/indicator-results/{result_set_id}/values`` is the one
route that returns per-feature indicator numbers (the catalog listing is
status-only). Its values are on the grid, so they come from the result's layer.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.indicator_service import IndicatorListItem, IndicatorListResponse
from ghsci.api.routes import indicator_results as results_routes
from ghsci.api.routes import indicators as indicator_routes
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
)
from ghsci.settings import CountryReference, CRSReference, RegionFromBounds
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    ProjectId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.event_loop import record_loop_use
from tests._support.indicator_results import SLUG as _SLUG
from tests._support.indicator_results import seed_grid_result_set
from tests._support.paging import walk_pages
from tests._support.workflow_plane import make_control_plane, plane_with_project

_NOW = datetime.now(UTC)
# WKB POLYGON((0 0,1 0,1 1,0 1,0 0)).
_BOX_WKB = (
    "01030000000100000005000000"
    "00000000000000000000000000000000"
    "000000000000F03F0000000000000000"
    "000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F"
    "00000000000000000000000000000000"
)


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as b:
        yield b


def _config() -> Any:
    return make_project_config(
        name="Atlas",
        codename="atlas",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32631"),
        target_year=2024,
        country=CountryReference(code="ES"),
    )


def _seed_result_set(
    backend: Any, plane: Any, pid: ProjectId, population: list[float] | None = None
) -> tuple[Any, list[Any]]:
    """Register the project, seed 3 grid cells, and a succeeded result_set with
    values [10, 20, None] over them; with ``population``, each cell's
    ``population_total`` too. Returns (result_set_id, [feature_ids])."""
    seed_project(plane.project_config, pid, _config())
    return seed_grid_result_set(
        backend.open_project_backend(pid), [10.0, 20.0, None], population
    )


def _seed_scoped_sample_point_result_set(
    backend: Any, plane: Any, pid: ProjectId
) -> tuple[Any, list[Any]]:
    """Seed a sample-point result with one analysis-region point and one
    buffer-only point. Public result surfaces should expose only the former."""
    seed_project(plane.project_config, pid, _config())
    pb = backend.open_project_backend(pid)
    slug = "sp_access_test_score"
    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug=slug,
                    name="Sample-point access test score",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests:fake",
                    result_grain="sample_point",
                    value_type="numeric",
                    synced_at=_NOW,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash=f"results_api_scope_{uuid4()}",
        )
    )
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        parent_type_slug="region",
    )
    sample_ft = pb.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        parent_type_slug="grid_cell",
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="accessibility",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="sample_points",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "T",
            "attribution": "T",
            "license": "CC0-1.0",
            "citations": ["T"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"res_api_scope_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    feats = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ft.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=REGION_SOURCE_RECORD_REF,
                valid_from=_NOW,
            ),
            FeatureWrite(
                feature_type_id=region_ft.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=REGION_BUFFERED_SOURCE_RECORD_REF,
                valid_from=_NOW,
            ),
            FeatureWrite(
                feature_type_id=grid_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref="cell_inside",
                valid_from=_NOW,
            ),
            FeatureWrite(
                feature_type_id=sample_ft.id,
                type_slug="sample_point",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref="sp_inside",
                valid_from=_NOW,
            ),
            FeatureWrite(
                feature_type_id=sample_ft.id,
                type_slug="sample_point",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref="sp_buffer_only",
                valid_from=_NOW,
            ),
        ]
    )
    by_ref = {f.source_record_ref: f for f in feats}
    pb.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=by_ref[REGION_SOURCE_RECORD_REF].id,
                child_feature_id=by_ref["cell_inside"].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
            RelationshipWrite(
                parent_feature_id=by_ref["cell_inside"].id,
                child_feature_id=by_ref["sp_inside"].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
        ]
    )
    rs = pb.indicator_result.open_result_set(
        indicator_slug=slug,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="v1",
    )
    sample_ids = [by_ref["sp_inside"].id, by_ref["sp_buffer_only"].id]
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=sample_ids[0],
                value_type="numeric",
                value_numeric=1.0,
                computed_at=_NOW,
            ),
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=sample_ids[1],
                value_type="numeric",
                value_numeric=0.0,
                computed_at=_NOW,
            ),
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    return rs.id, sample_ids


@pytest.mark.integration
def test_values_returns_numeric_map_and_etag(backend: Any, tmp_path: Path) -> None:
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/indicator-results/{rsid}/values")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["indicator_slug"] == _SLUG
    assert body["result_set_id"] == str(rsid)
    # Nulls omitted by default → only the two numeric cells.
    assert body["count"] == 2
    assert body["values"] == {str(fids[0]): 10.0, str(fids[1]): 20.0}
    assert str(fids[2]) not in body["values"]

    with_nulls = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"include_nulls": "true"},
    ).json()
    assert with_nulls["count"] == 3
    assert with_nulls["values"][str(fids[2])] is None

    etag = resp.headers["etag"]
    cached = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304


@pytest.mark.integration
def test_values_are_serialized_off_the_event_loop(
    backend: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = ProjectId(uuid4())
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    rsid, _ = _seed_result_set(backend, app.state.control_plane, pid)
    seen = record_loop_use(
        monkeypatch, results_routes, "ensure_project_readable", "etagged_json"
    )

    response = TestClient(app).get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values"
    )

    assert response.status_code == 200, response.text
    assert seen == {"ensure_project_readable": False, "etagged_json": False}


def test_values_page_in_feature_order(backend: Any, tmp_path: Path) -> None:
    """The one long-format read pages like every other list: ``limit``,
    ``page_token`` and a ``Link`` to the next page, in feature-id order, with
    the request's filter carried to every page."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)
    url = f"/api/v1/projects/{pid}/indicator-results/{rsid}/values"

    pages = walk_pages(
        client, url, {"limit": 2, "include_nulls": "true"}, items="values"
    )

    assert [len(page) for page in pages] == [2, 1]
    walked = [fid for page in pages for fid in page]
    assert walked == sorted(str(fid) for fid in fids)
    first = client.get(url, params={"limit": 2, "include_nulls": "true"}).json()
    assert first["count"] == 2


@pytest.mark.integration
def test_values_one_page_by_default(backend: Any, tmp_path: Path) -> None:
    """The default page is the ceiling, so a result set that fitted the old
    unpaged answer still arrives whole, with no next page."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)
    url = f"/api/v1/projects/{pid}/indicator-results/{rsid}/values"

    response = client.get(url)

    assert response.json()["next_page_token"] is None
    assert "link" not in response.headers
    assert client.get(url, params={"limit": 50_001}).status_code == 400
    summary = client.get(url, params={"format": "summary", "limit": 1})
    assert summary.status_code == 422


@pytest.mark.integration
def test_values_filter_buffer_only_results_to_analysis_region(
    backend: Any, tmp_path: Path
) -> None:
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, sample_ids = _seed_scoped_sample_point_result_set(
        backend, app.state.control_plane, pid
    )
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/indicator-results/{rsid}/values")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 1
    assert body["values"] == {str(sample_ids[0]): 1.0}
    assert str(sample_ids[1]) not in body["values"]


@pytest.mark.integration
def test_values_unknown_result_set_or_project_404(backend: Any, tmp_path: Path) -> None:
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    for project in (pid, uuid4()):
        resp = client.get(
            f"/api/v1/projects/{project}/indicator-results/{uuid4()}/values"
        )
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


@pytest.mark.integration
def test_values_summary_is_bounded_scoped_and_filterable(
    backend: Any, tmp_path: Path
) -> None:
    """Tile-backed consumers receive a fixed-size distribution, never columns."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    response = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "summary"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result_set_id"] == str(rsid)
    assert body["indicator_slug"] == _SLUG
    assert body["grain"] == "grid_cell"
    assert body["count"] == 3
    assert body["finite_count"] == 2
    assert len(body["percentiles"]) == 101
    assert body["percentiles"][0] == body["min"] == 10.0
    assert body["percentiles"][-1] == body["max"] == 20.0
    assert len(response.content) < 4_096

    filtered = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "summary", "minimum": 15},
    ).json()
    assert filtered["count"] == 3
    assert filtered["finite_count"] == 1
    assert filtered["percentiles"] == [20.0] * 101

    invalid = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "json", "minimum": 15},
    )
    assert invalid.status_code == 422
    # The positional binary columns went with the map's feature-state join.
    gone = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "arrays"},
    )
    assert gone.status_code == 400

    non_finite = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "summary", "minimum": "nan"},
    )
    assert non_finite.status_code == 422


@pytest.mark.integration
def test_values_classes_count_cells_and_people_per_class(
    backend: Any, tmp_path: Path
) -> None:
    """The legend's classes: the cells and people in each, for the breaks the
    browser classed the map with. A value at a break is in the class above it,
    as the map's ``step`` paints it; a cell with no value is in none."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(
        backend, app.state.control_plane, pid, population=[100.0, 300.0, 50.0]
    )
    client = TestClient(app)
    url = f"/api/v1/projects/{pid}/indicator-results/{rsid}/values"

    response = client.get(url, params={"format": "classes", "breaks": [10, 15]})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "result_set_id": str(rsid),
        "indicator_slug": _SLUG,
        "grain": "grid_cell",
        "breaks": [10.0, 15.0],
        "cells": [0, 1, 1],
        "population": [0.0, 100.0, 300.0],
    }
    assert response.headers["etag"]

    # The display floor the summary takes, so the classes count what is painted.
    floored = client.get(
        url, params={"format": "classes", "breaks": [10, 15], "minimum": 15}
    ).json()
    assert floored["cells"] == [0, 0, 1]
    assert floored["population"] == [0.0, 0.0, 300.0]

    # The floor is the map's, of float32 values: 10 is painted under this one.
    for fmt, count in (("classes", "cells"), ("summary", "finite_count")):
        painted = client.get(url, params={"format": fmt, "minimum": 10.0000000001})
        assert painted.json()[count] == ([2] if fmt == "classes" else 2)

    # A scale with no breaks is one class.
    single = client.get(url, params={"format": "classes"}).json()
    assert single["breaks"] == []
    assert single["cells"] == [2]
    assert single["population"] == [400.0]

    for bad in ([15, 10], [10, 10], ["nan"], ["inf"], list(range(25))):
        refused = client.get(url, params={"format": "classes", "breaks": bad})
        assert refused.status_code == 422, bad
    most = client.get(url, params={"format": "classes", "breaks": list(range(24))})
    assert most.status_code == 200, most.text
    assert len(most.json()["cells"]) == 25
    assert (
        client.get(url, params={"format": "summary", "breaks": [10]}).status_code == 422
    )


@pytest.mark.integration
def test_values_classes_without_population_counts_cells_only(
    backend: Any, tmp_path: Path
) -> None:
    """A grain with no population observation has cells to count but no people."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, app.state.control_plane, pid)
    body = (
        TestClient(app)
        .get(
            f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
            params={"format": "classes", "breaks": [15]},
        )
        .json()
    )
    assert body["cells"] == [1, 1]
    assert body["population"] is None


@pytest.mark.integration
def test_export_csv(backend: Any, tmp_path: Path) -> None:
    """CSV export is backend-agnostic (a plain values dump)."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "csv"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    lines = resp.text.strip().splitlines()
    assert lines[0] == "feature_id,value,methodology,methodology_sha256"
    # All three features (export keeps NULLs); the null row has an empty value.
    # The seeded set predates the methodology record: it names its version (no
    # key in its parameters is legacy_v0) and no digest is guessed for it.
    assert len(lines) == 4
    assert f"{fids[0]},10.0,legacy_v0," in resp.text
    assert f"{fids[1]},20.0,legacy_v0," in resp.text
    assert f"{fids[2]},,legacy_v0," in resp.text  # NULL → empty value

    # The app maps request-validation failures to a 400 problem, not FastAPI's 422.
    unsupported = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "xml"},
    )
    assert unsupported.status_code == 400, unsupported.text


@pytest.mark.integration
def test_export_csv_filters_buffer_only_results(backend: Any, tmp_path: Path) -> None:
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, sample_ids = _seed_scoped_sample_point_result_set(
        backend, app.state.control_plane, pid
    )
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "csv"},
    )
    assert resp.status_code == 200, resp.text
    lines = resp.text.strip().splitlines()
    assert lines == [
        "feature_id,value,methodology,methodology_sha256",
        f"{sample_ids[0]},1.0,legacy_v0,",
    ]
    assert str(sample_ids[1]) not in resp.text


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["csv", "geojson"])
def test_export_refuses_a_compute_intermediate(
    backend: Any, fmt: str, tmp_path: Path
) -> None:
    """A rowless sample-grain intermediate exports as a 404, as ``/values``
    reads it: an empty 200 would pass for an indicator that produced nothing."""
    from ghsci.indicators._ephemeral import EPHEMERAL_LINEAGE_KEY

    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    _seed_result_set(backend, app.state.control_plane, pid)
    results = backend.open_project_backend(pid).indicator_result
    rs = results.open_result_set(
        indicator_slug=_SLUG,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-intermediate",
        code_version="v1",
    )
    results.complete_result_set(
        rs.id,
        status="succeeded",
        completed_at=_NOW,
        lineage_json={EPHEMERAL_LINEAGE_KEY: "sample_point"},
    )
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rs.id}/export",
        params={"format": fmt},
    )

    assert resp.status_code == 404, resp.text
    assert "compute intermediate" in resp.json()["detail"]


@pytest.mark.integration
def test_export_geojson(tmp_path: Path) -> None:
    """GeoJSON export joins values onto feature geometry — DuckDB only
    (ST_AsGeoJSON is DuckDB-native; the memory double raises NotImplementedError)."""
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        pid = ProjectId(uuid4())
        rsid, fids = _seed_result_set(backend, app.state.control_plane, pid)
        client = TestClient(app)

        resp = client.get(
            f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
            params={"format": "geojson"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("application/geo+json")
        assert "attachment" in resp.headers["content-disposition"]
        fc = resp.json()
        assert fc["type"] == "FeatureCollection"
        assert len(fc["features"]) == 3
        by_id = {f["properties"]["feature_id"]: f for f in fc["features"]}
        assert by_id[str(fids[0])]["properties"]["value"] == 10.0
        assert by_id[str(fids[1])]["properties"]["value"] == 20.0
        # The NULL-valued feature is still exported, with a null value.
        assert by_id[str(fids[2])]["properties"]["value"] is None
        assert fc["features"][0]["geometry"]["type"] == "Polygon"
    finally:
        backend.close()


@pytest.mark.integration
def test_downloads_carry_the_credits_the_map_reads(
    backend: Any, tmp_path: Path
) -> None:
    """One registry: the attribution the map reads is the one each download
    carries, the way its format allows (GeoJSON in a member, CSV in a header)."""
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, app.state.control_plane, pid)
    backend.open_project_backend(pid).source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="osm_loader",
        upstream_version="v1",
        citation={"title": "OSM", "attribution": "OSM", "license": "ODbL"},
    )
    client = TestClient(app)
    export = f"/api/v1/projects/{pid}/indicator-results/{rsid}/export"

    attribution = client.get(f"/api/v1/projects/{pid}/attribution")
    assert attribution.status_code == 200, attribution.text
    credits = attribution.json()["credits"]
    # the population run never succeeded, so only OpenStreetMap can be named
    assert [c["role"] for c in credits] == ["osm"]
    assert credits[0]["attribution"] == "© OpenStreetMap contributors"
    assert credits[0]["licence_url"] == "https://opendatacommons.org/licenses/odbl/1-0/"

    link = client.get(export, params={"format": "csv"}).headers["link"]
    assert link == (
        '<https://opendatacommons.org/licenses/odbl/1-0/>; rel="license"; '
        "title*=UTF-8''%C2%A9%20OpenStreetMap%20contributors%20%28ODbL-1.0%29, "
        f'</api/v1/projects/{pid}/attribution>; rel="describedby"; '
        'type="application/json"'
    )
    geojson = client.get(export, params={"format": "geojson"}).json()
    assert geojson["attribution"] == credits
    layer = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/export")
    assert layer.status_code == 200, layer.text
    assert layer.json()["attribution"] == credits


@pytest.mark.integration
def test_city_summary_before_any_run_is_empty(backend: Any, tmp_path: Path) -> None:
    # Nothing ingested, nothing computed: the Overview shows no city summary.
    pid = ProjectId(uuid4())
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/city-summary")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "computed_at": None,
        "methodology": None,
        "heat_window": None,
        "figures": [],
    }

    unknown = client.get(f"/api/v1/projects/{uuid4()}/city-summary")
    assert unknown.status_code == 404


@pytest.mark.integration
def test_city_card_needs_whole_city_results(backend: Any, tmp_path: Path) -> None:
    # No figures, no card: a blank card would be worse than none.
    pid = ProjectId(uuid4())
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    _seed_result_set(backend, app.state.control_plane, pid)
    client = TestClient(app)

    for fmt in ("png", "pdf"):
        resp = client.get(f"/api/v1/projects/{pid}/city-card", params={"format": fmt})
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"
    bad = client.get(f"/api/v1/projects/{pid}/city-card", params={"format": "svg"})
    assert bad.status_code == 400


def _seed_area_populations(
    backend: Any,
    pid: ProjectId,
    *,
    region_people: float | None,
    area_people: list[float],
    region_computed: bool = True,
    methodology: str = "legacy_v0",
) -> list[IndicatorListItem]:
    """A region and a buffered region, one custom area per entry of ``area_people``
    with a succeeded ``area_population`` result, and, with ``region_people``, a
    ``region_population`` result (the buffered region carries a different value:
    only the analysis region's counts). Each result set records ``methodology``. Returns the catalog listing's items for
    them: the route's listing needs a published build, which is not the subject."""
    pb = backend.open_project_backend(pid)

    def definition(slug: str, grain: str) -> IndicatorDefinitionRow:
        return IndicatorDefinitionRow(
            slug=slug,
            name=slug,
            version="v1",
            status="active",
            computation_kind="direct",
            implementation_ref="tests:fake",
            result_grain=grain,
            value_type="numeric",
            synced_at=_NOW,
        )

    definitions = [definition("area_population", "custom_area")]
    if region_people is not None:
        definitions.append(definition("region_population", "region"))
    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=definitions,
            inputs=[],
            dependencies=[],
            manifest_hash=f"area_summary_{uuid4()}",
        )
    )
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    area_ft = pb.feature_type.upsert_feature_type(
        type_slug="custom_area", name="Area", geometry_family="polygon"
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="areas",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="custom_areas",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "T",
            "attribution": "T",
            "license": "CC0-1.0",
            "citations": ["T"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"area_summary_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )

    def feature(ft: Any, type_slug: str, ref: str, **ids: Any) -> FeatureWrite:
        return FeatureWrite(
            **ids,
            feature_type_id=ft.id,
            type_slug=type_slug,
            source_id=src.id,
            ingestion_run_id=run.id,
            geometry_wkb_hex=_BOX_WKB,
            source_record_ref=ref,
            valid_from=_NOW,
        )

    regions = pb.feature.bulk_insert_features(
        [
            feature(
                region_ft,
                "region",
                REGION_SOURCE_RECORD_REF,
                id=FeatureId(UUID(int=2)),
            ),
            feature(
                region_ft,
                "region",
                REGION_BUFFERED_SOURCE_RECORD_REF,
                id=FeatureId(UUID(int=1)),
            ),
        ]
    )
    # The buffered region sorts first: a reader that ignores the scope and takes the
    # first value would read it, and fail.
    assert min(f.id for f in regions) == next(
        f.id
        for f in regions
        if f.source_record_ref == REGION_BUFFERED_SOURCE_RECORD_REF
    )
    areas = pb.feature.bulk_insert_features(
        [feature(area_ft, "custom_area", f"area:{n}") for n in range(len(area_people))]
    )

    def write(slug: str, values: list[tuple[Any, float]], *, succeeded: bool) -> Any:
        rs = pb.indicator_result.open_result_set(
            indicator_slug=slug,
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={"methodology": methodology},
            input_fingerprint="fp",
            code_version="v1",
        )
        pb.indicator_result.write_indicator_results(
            rs.id,
            [
                IndicatorResultRow(
                    result_set_id=rs.id,
                    feature_id=f.id,
                    value_type="numeric",
                    value_numeric=v,
                    quality_flag="ok",
                    computed_at=_NOW,
                )
                for f, v in values
            ],
        )
        pb.indicator_result.complete_result_set(
            rs.id, status="succeeded" if succeeded else "failed", completed_at=_NOW
        )
        return rs.id

    def item(slug: str, grain: str, result_set_id: Any) -> IndicatorListItem:
        return IndicatorListItem(
            slug=slug,
            name=slug,
            result_grain=grain,
            computation_kind="direct",
            value_type="numeric",
            unit="people",
            execution_order=1,
            computed=result_set_id is not None,
            result_set_id=result_set_id,
        )

    items = [
        item(
            "area_population",
            "custom_area",
            write(
                "area_population",
                list(zip(areas, area_people, strict=True)),
                succeeded=True,
            ),
        )
    ]
    if region_people is not None:
        by_ref = {f.source_record_ref: f for f in regions}
        region_set = write(
            "region_population",
            [
                (by_ref[REGION_SOURCE_RECORD_REF], region_people),
                (by_ref[REGION_BUFFERED_SOURCE_RECORD_REF], region_people * 10),
            ],
            succeeded=region_computed,
        )
        items.append(
            item("region_population", "region", region_set if region_computed else None)
        )
    return items


def _area_summary(
    backend: Any,
    monkeypatch: pytest.MonkeyPatch,
    pid: ProjectId,
    items: list[IndicatorListItem],
    listing_methodology: str | None = None,
) -> dict[str, Any]:
    monkeypatch.setattr(
        indicator_routes,
        "_listing",
        lambda *_: IndicatorListResponse.model_construct(
            items=items, methodology=listing_methodology
        ),
    )
    with TemporaryDirectory() as scratch:
        plane = plane_with_project(Path(scratch), pid)
        try:
            resp = TestClient(create_app(backend, control_plane=plane)).get(
                f"/api/v1/projects/{pid}/area-summary"
            )
        finally:
            plane.close()
    assert resp.status_code == 200, resp.text
    return resp.json()


def _adds_up(
    backend: Any,
    monkeypatch: pytest.MonkeyPatch,
    pid: ProjectId,
    items: list[IndicatorListItem],
) -> bool:
    return _area_summary(backend, monkeypatch, pid, items)["adds_up_to_region"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("region_people", "area_people", "region_computed", "expected"),
    [
        (100.0, [60.0, 40.0], True, True),
        (100.0, [60.0, 30.0], True, False),
        (100.0, [60.0, 40.0], False, False),
        (None, [100.0], True, False),
    ],
    ids=["sums", "short", "region-not-computed", "no-region-item"],
)
def test_area_summary_adds_up_reads_the_regions_population(
    backend: Any,
    monkeypatch: pytest.MonkeyPatch,
    region_people: float | None,
    area_people: list[float],
    region_computed: bool,
    expected: bool,
) -> None:
    """The route reads ``region_population`` at the analysis region, as the city
    summary does, and compares it with the areas' people."""
    pid = ProjectId(uuid4())
    items = _seed_area_populations(
        backend,
        pid,
        region_people=region_people,
        area_people=area_people,
        region_computed=region_computed,
    )
    assert _adds_up(backend, monkeypatch, pid, items) is expected


@pytest.mark.integration
@pytest.mark.parametrize(
    ("methodology", "expected"),
    [("legacy_v4_16", "border_cells_whole"), ("legacy_v0", "partial")],
)
def test_area_summary_shortfall_reads_the_methodology_the_results_record(
    backend: Any,
    monkeypatch: pytest.MonkeyPatch,
    methodology: str,
    expected: str,
) -> None:
    """Short of the region's people, the route says why under the methodology the
    results record, not the one the listing names (the last data preparation's)."""
    pid = ProjectId(uuid4())
    items = _seed_area_populations(
        backend,
        pid,
        region_people=100.0,
        area_people=[60.0, 30.0],
        region_computed=True,
        methodology=methodology,
    )
    other = "legacy_v0" if methodology == "legacy_v4_16" else "legacy_v4_16"
    summary = _area_summary(backend, monkeypatch, pid, items, other)
    assert summary["shortfall"] == expected
