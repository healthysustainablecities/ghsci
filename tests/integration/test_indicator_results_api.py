"""Tier 4 — the indicator-results values HTTP surface.

``GET /api/v1/projects/{id}/indicator-results/{result_set_id}/values`` is the one
route that returns per-feature indicator numbers (the catalog listing is
status-only). Exercised over BOTH backends so the thin route + the underlying
``list_values_for_set`` agree on memory and DuckDB.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
)
from ghsci.settings import CountryReference, CRSReference, RegionFromBounds
from ghsci.storage.ids import (
    ConfigSnapshotId,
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
from tests._support.duckdb_backend import duckdb_backend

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
_SLUG = "population_per_sqkm"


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


def _seed_result_set(backend: Any, pid: ProjectId) -> tuple[Any, list[Any]]:
    """Register the project, seed 3 grid cells, and a succeeded result_set with
    values [10, 20, None] over them. Returns (result_set_id, [feature_ids])."""
    backend.project_config.save_intent(pid, _config())
    pb = backend.open_project_backend(pid)
    # DuckDB enforces result_set.indicator_slug → indicator definition FK.
    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug=_SLUG,
                    name="Population per sqkm",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests:fake",
                    result_grain="grid_cell",
                    value_type="numeric",
                    synced_at=_NOW,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="results_api_contract",
        )
    )
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="synthetic",
        storage_type="vector",
        integration_role="population",
        loader="region",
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
        idempotency_key=f"res_api_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    feats = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=f"cell_{i}",
                valid_from=_NOW,
            )
            for i in range(3)
        ]
    )
    fids = [f.id for f in feats]
    rs = pb.indicator_result.open_result_set(
        indicator_slug=_SLUG,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="v1",
    )
    values: list[float | None] = [10.0, 20.0, None]
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=fid,
                value_type="numeric",
                value_numeric=v,
                quality_flag="ok" if v is not None else "null",
                computed_at=_NOW,
            )
            for fid, v in zip(fids, values, strict=True)
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    return rs.id, fids


def _seed_scoped_sample_point_result_set(
    backend: Any, pid: ProjectId
) -> tuple[Any, list[Any]]:
    """Seed a sample-point result with one analysis-region point and one
    buffer-only point. Public result surfaces should expose only the former."""
    backend.project_config.save_intent(pid, _config())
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
def test_values_returns_numeric_map_and_etag(backend: Any) -> None:
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, pid)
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

    etag = resp.headers["etag"]
    cached = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304


@pytest.mark.integration
def test_values_include_nulls_keeps_null_rows(backend: Any) -> None:
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"include_nulls": "true"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 3
    assert body["values"][str(fids[2])] is None


@pytest.mark.integration
def test_values_filter_buffer_only_results_to_analysis_region(backend: Any) -> None:
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, sample_ids = _seed_scoped_sample_point_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/indicator-results/{rsid}/values")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 1
    assert body["values"] == {str(sample_ids[0]): 1.0}
    assert str(sample_ids[1]) not in body["values"]


@pytest.mark.integration
def test_values_unknown_result_set_404(backend: Any) -> None:
    app = create_app(backend)
    pid = ProjectId(uuid4())
    _seed_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/indicator-results/{uuid4()}/values")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


@pytest.mark.integration
def test_values_unknown_project_404(backend: Any) -> None:
    client = TestClient(create_app(backend))
    resp = client.get(f"/api/v1/projects/{uuid4()}/indicator-results/{uuid4()}/values")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


def _decode_octets(body: bytes) -> tuple[dict[str, Any], bytes]:
    """Decode the shared binary framing: u32le header-length + header JSON + payload."""
    (hlen,) = struct.unpack_from("<I", body)
    header = json.loads(body[4 : 4 + hlen])
    return header, body[4 + hlen :]


@pytest.mark.integration
def test_values_arrays_positional_against_feature_ids(backend: Any) -> None:
    """``format=arrays`` values are positional against ``/feature-ids`` for the
    grain: same order, NaN where JSON has no entry, digest pairing the two."""
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, pid)
    client = TestClient(app)

    ids_resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/feature-ids",
        params={"grain": "grid_cell"},
    )
    assert ids_resp.status_code == 200, ids_resp.text
    assert ids_resp.headers["content-type"].startswith("application/octet-stream")
    ids_header, ids_blob = _decode_octets(ids_resp.content)
    assert ids_header["grain"] == "grid_cell"
    assert ids_header["count"] == 3
    ids = [str(UUID(bytes=ids_blob[i * 16 : i * 16 + 16])) for i in range(3)]
    # Canonical order: sorted by string form; digest pins the exact blob.
    assert ids == sorted(str(f) for f in fids)
    assert ids_header["digest"] == hashlib.sha256(ids_blob).hexdigest()[:32]

    vals_resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "arrays"},
    )
    assert vals_resp.status_code == 200, vals_resp.text
    header, payload = _decode_octets(vals_resp.content)
    assert header["indicator_slug"] == _SLUG
    assert header["result_set_id"] == str(rsid)
    assert header["count"] == 3
    assert header["ids_digest"] == ids_header["digest"]
    values = struct.unpack(f"<{header['count']}d", payload)
    by_id = dict(zip(ids, values, strict=True))
    assert by_id[str(fids[0])] == 10.0
    assert by_id[str(fids[1])] == 20.0
    assert math.isnan(by_id[str(fids[2])])  # NULL row → NaN positionally

    # include_nulls must not change the bytes: NULL and missing are both NaN.
    with_nulls = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "arrays", "include_nulls": "true"},
    )
    assert with_nulls.content == vals_resp.content

    # The binary body is ETagged like the JSON one.
    etag = vals_resp.headers["etag"]
    cached = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "arrays"},
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304


@pytest.mark.integration
def test_values_summary_is_bounded_scoped_and_filterable(backend: Any) -> None:
    """Tile-backed consumers receive a fixed-size distribution, never columns."""
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, pid)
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
        params={"format": "arrays", "minimum": 15},
    )
    assert invalid.status_code == 422

    non_finite = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "summary", "minimum": "nan"},
    )
    assert non_finite.status_code == 422


@pytest.mark.integration
def test_values_arrays_scoped_to_analysis_region(backend: Any) -> None:
    """The id basis is the reporting scope: buffer-only features appear in
    neither ``/feature-ids`` nor the value array."""

    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, sample_ids = _seed_scoped_sample_point_result_set(backend, pid)
    client = TestClient(app)

    ids_resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/feature-ids",
        params={"grain": "sample_point"},
    )
    ids_header, ids_blob = _decode_octets(ids_resp.content)
    assert ids_header["count"] == 1
    assert str(UUID(bytes=ids_blob[:16])) == str(sample_ids[0])

    vals_resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/values",
        params={"format": "arrays"},
    )
    header, payload = _decode_octets(vals_resp.content)
    assert header["count"] == 1
    assert struct.unpack("<1d", payload) == (1.0,)


@pytest.mark.integration
def test_feature_ids_no_build_is_never_immutable(backend: Any) -> None:
    """Without a built map generation there is no identity to pin ``?v=``
    against, so even a v-addressed read must revalidate."""
    app = create_app(backend)
    pid = ProjectId(uuid4())
    _seed_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/feature-ids",
        params={"grain": "grid_cell", "v": "anything"},
    )
    assert resp.status_code == 200, resp.text
    assert "immutable" not in resp.headers["cache-control"]
    header, _ = _decode_octets(resp.content)
    assert header["generation"] is None


@pytest.mark.integration
def test_export_csv(backend: Any) -> None:
    """CSV export is backend-agnostic (a plain values dump)."""
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, fids = _seed_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "csv"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    lines = resp.text.strip().splitlines()
    assert lines[0] == "feature_id,value"
    # All three features (export keeps NULLs); the null row has an empty value.
    assert len(lines) == 4
    assert f"{fids[0]},10.0" in resp.text
    assert f"{fids[1]},20.0" in resp.text
    assert f"{fids[2]}," in resp.text  # NULL → trailing empty value


@pytest.mark.integration
def test_export_csv_filters_buffer_only_results(backend: Any) -> None:
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, sample_ids = _seed_scoped_sample_point_result_set(backend, pid)
    client = TestClient(app)

    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "csv"},
    )
    assert resp.status_code == 200, resp.text
    lines = resp.text.strip().splitlines()
    assert lines == ["feature_id,value", f"{sample_ids[0]},1.0"]
    assert str(sample_ids[1]) not in resp.text


@pytest.mark.integration
def test_export_bad_format_rejected(backend: Any) -> None:
    """An unsupported format is a client error (the app maps request-validation
    failures to a 400 RFC 9457 problem, not FastAPI's default 422)."""
    app = create_app(backend)
    pid = ProjectId(uuid4())
    rsid, _ = _seed_result_set(backend, pid)
    client = TestClient(app)
    resp = client.get(
        f"/api/v1/projects/{pid}/indicator-results/{rsid}/export",
        params={"format": "xml"},
    )
    assert resp.status_code == 400, resp.text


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
        app = create_app(backend)
        pid = ProjectId(uuid4())
        rsid, fids = _seed_result_set(backend, pid)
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
def test_city_summary_before_any_run_is_empty(backend: Any) -> None:
    # Nothing ingested, nothing computed: the Overview shows no city summary.
    pid = ProjectId(uuid4())
    _seed_result_set(backend, pid)
    client = TestClient(create_app(backend))

    resp = client.get(f"/api/v1/projects/{pid}/city-summary")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"computed_at": None, "methodology": None, "figures": []}

    unknown = client.get(f"/api/v1/projects/{uuid4()}/city-summary")
    assert unknown.status_code == 404


@pytest.mark.integration
def test_city_card_needs_whole_city_results(backend: Any) -> None:
    # No figures, no card: a blank card would be worse than none.
    pid = ProjectId(uuid4())
    _seed_result_set(backend, pid)
    client = TestClient(create_app(backend))

    for fmt in ("png", "pdf"):
        resp = client.get(f"/api/v1/projects/{pid}/city-card", params={"format": fmt})
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"
    bad = client.get(f"/api/v1/projects/{pid}/city-card", params={"format": "svg"})
    assert bad.status_code == 400
