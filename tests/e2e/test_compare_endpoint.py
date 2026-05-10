"""Tier 5 — scenario comparison endpoint (M6 slice 6).

Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 19 + M5_ACCEPTANCE.md
deferred-to-M6. Wraps ``serving.indicator_result_compare_v`` (M4
slice 6) so the SvelteKit frontend can render baseline-vs-scenario
maps via HTTP.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _csv(tmp_path: Path) -> Path:
    """Tiny GeoTIFF for the population source. Helper kept named
    ``_csv`` to minimise diff churn after the GhsPopLoader removal —
    population is now a raster source consumed by RasterGridLoader.
    2×2 pixels covering bbox (0, 0)→(0.2, 0.2), one population value
    per pixel — produces exactly 4 grid_cell features (matching what
    the legacy 4-row CSV produced via GridLoader)."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    p = tmp_path / "pop.tif"
    transform = from_origin(0.0, 0.2, 0.1, 0.1)
    profile = {
        "driver": "GTiff",
        "height": 2,
        "width": 2,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
    }
    pixels = np.array([[100.0, 200.0], [300.0, 400.0]], dtype="float32")
    with rasterio.open(p, "w", **profile) as dst:
        dst.write(pixels, 1)
    return p


def _payload(csv: Path) -> dict:
    return {
        "name": "Mini",
        "codename": "mini",
        "region": {"kind": "bounds", "bbox": [0.0, 0.0, 0.2, 0.2]},
        "metric_crs": {"id": "EPSG:32633"},
        "target_year": 2024,
        "country": {"code": "IT"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {"source_path": str(csv), "validate_as_cog": False},
            }
        },
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


@pytest.mark.e2e
def test_compare_endpoint_returns_baseline_and_scenario_rows(
    client: TestClient, tmp_path: Path
) -> None:
    """End-to-end: baseline apply + scenario apply with population
    overrides → GET /compare returns one row per cell with both
    values + delta."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    # Baseline apply.
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    assert response.json()["status"] == "succeeded"
    snapshot_id = response.json()["snapshot_id"]

    # Build a scenario in the project backend with an override on
    # one cell's population. Then run the indicator under that
    # scenario via the worker directly (the API doesn't expose a
    # scenario-tagged apply yet — that's M6 surface but slice-2 only
    # implements baseline apply).
    backend = client.app.state.backend
    from ghsci.indicators import IndicatorWorker, indicator_registry
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, ScenarioDeltaId
    from ghsci.storage.interfaces.scenario import ScenarioDelta

    project_pid = ProjectId(uuid4().__class__(pid))
    snap_id = ConfigSnapshotId(uuid4().__class__(snapshot_id))
    project_backend = backend.open_project_backend(project_pid)
    cells = project_backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(cells) == 4

    scenario_id = project_backend.scenario.create_scenario(
        project_id=project_pid,
        name="double_cell_0_0",
        config_snapshot_id=snap_id,
    )
    # RasterGridLoader names cells by raster pixel coords ("px_R_C")
    # rather than GridLoader's region-tessellation coords
    # ("cell_R_C"). The 2x2 raster top-left pixel is px_0_0.
    target = next(c for c in cells if c.source_record_ref == "px_0_0")
    project_backend.scenario.add_delta(
        scenario_id,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=scenario_id,
            delta_kind="observation_override",
            target_feature_id=target.id,
            target_attribute_key="population_total",
            payload_json={
                "value_type": "numeric",
                "value_numeric": 1000.0,
                "unit": "people",
            },
            derived_from_ingestion_run_id=None,
            created_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
        ),
    )

    # Compute the indicator under this scenario (different fingerprint).
    worker = IndicatorWorker(
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "scratch_scenario",
    )
    rs = worker.run_indicator("population_per_sqkm", scenario_id=scenario_id)
    assert rs.status == "succeeded"

    # Now hit the comparison endpoint.
    response = client.get(
        f"/api/v1/projects/{pid}/indicators/compare",
        params={
            "indicator_slug": "population_per_sqkm",
            "scenario_id": str(scenario_id),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    items = body["items"]
    assert len(items) == 4

    # Every row carries both baseline and scenario values, and the
    # scenario_id matches what we asked for.
    for row in items:
        assert row["scenario_id"] == str(scenario_id)
        assert row["indicator_slug"] == "population_per_sqkm"
        assert row["baseline_value_numeric"] is not None
        assert row["scenario_value_numeric"] is not None

    # cell_0_0 has the override → larger scenario value.
    overridden = next(r for r in items if r["feature_id"] == str(target.id))
    assert overridden["scenario_value_numeric"] > overridden["baseline_value_numeric"]
    assert overridden["delta_numeric"] is not None
    assert overridden["delta_numeric"] > 0


@pytest.mark.e2e
def test_compare_endpoint_baseline_only_when_scenario_has_no_results(
    client: TestClient, tmp_path: Path
) -> None:
    """When a scenario hasn't been applied yet, the serving view
    still emits union rows: baseline values present,
    ``scenario_value_numeric=None``, ``delta_numeric=None``. The
    UX is "here's what the scenario WOULD change if you applied
    it" — the architecture's design choice (see
    ``serving/memory/serving.py::list_indicator_compare``)."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    snapshot_id = response.json()["snapshot_id"]

    from ghsci.storage.ids import ConfigSnapshotId, ProjectId

    backend = client.app.state.backend
    project_pid = ProjectId(uuid4().__class__(pid))
    snap_id = ConfigSnapshotId(uuid4().__class__(snapshot_id))
    project_backend = backend.open_project_backend(project_pid)
    scenario_id = project_backend.scenario.create_scenario(
        project_id=project_pid,
        name="empty",
        config_snapshot_id=snap_id,
    )

    response = client.get(
        f"/api/v1/projects/{pid}/indicators/compare",
        params={
            "indicator_slug": "population_per_sqkm",
            "scenario_id": str(scenario_id),
        },
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 4
    for row in items:
        assert row["baseline_value_numeric"] is not None
        assert row["scenario_value_numeric"] is None
        assert row["delta_numeric"] is None
        assert row["scenario_id"] == str(scenario_id)


@pytest.mark.e2e
def test_compare_endpoint_validates_required_query_params(
    client: TestClient,
) -> None:
    """Both ``indicator_slug`` and ``scenario_id`` are required."""
    pid = str(uuid4())
    response = client.get(f"/api/v1/projects/{pid}/indicators/compare")
    assert response.status_code == 422


@pytest.mark.e2e
def test_compare_endpoint_returns_404_for_unknown_project(
    client: TestClient,
) -> None:
    """Regression: previously, ``open_project_backend`` would create
    a fresh per-project handle on demand, so an unknown project_id
    silently returned a 200 with an empty page. Now the endpoint
    consults the projects table first and returns 404 problem+json
    if the project doesn't exist."""
    response = client.get(
        f"/api/v1/projects/{uuid4()}/indicators/compare",
        params={"indicator_slug": "x", "scenario_id": str(uuid4())},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"
    assert response.headers["content-type"].startswith("application/problem+json")
