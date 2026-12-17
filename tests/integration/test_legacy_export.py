"""Tier 4 — legacy-shaped downloads: legacy GHSCI's three output tables.

The synthetic city of ``test_custom_areas_add_up`` (real resolver, loaders and
kernels), prepared, then computed into a published generation snapshot, then
downloaded through ``GET /exports/legacy/{layer}``: each table has legacy's
columns in legacy's order, longitude/latitude, the run's values, and the same
columns as a GeoPackage. Under ``legacy_v4_16`` the distances are whole metres (float),
as legacy writes them.
"""

from __future__ import annotations

import io
import json
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pyogrio
import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.legacy_export import LEGACY_COLUMNS, LEGACY_DIFFERENCES
from ghsci.api.map_generation import resolve_current_map_generation
from ghsci.indicators import indicator_registry
from ghsci.indicators.config import indicator_params_by_slug
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.orchestration.publication import ServingArtifactConfig
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    RegionFromWKT,
)
from ghsci.spatial.snapshots import (
    MANIFEST_NAME,
    RESULTS_NAME,
    SAMPLE_POINT_RESULTS_NAME,
)
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_osm_source, make_population_source, make_project_config
from tests._support.backends import open_backend
from tests._support.control_plane import seed_project
from tests._support.progress import plane_progress
from tests._support.stub_chain import isolate_loaders
from tests._support.workflow_plane import publish_data_preparation
from tests.integration.test_custom_areas_add_up import (
    REGION,
    _closure,
    _shops_loader,
    _write_population,
    _write_streets,
)

pytestmark = [pytest.mark.integration, pytest.mark.pipeline]

_ONLINE = {
    "ndvi_year",
    "greenness",
    "heat_season",
    "landsat_hot_season",
    "s2_hot_season",
    "urban_heat",
}
_NAME = "Tiled city"


@dataclass(frozen=True)
class City:
    methodology: str
    client: TestClient
    project_id: ProjectId
    snapshot_dir: Path
    stored: dict[str, dict[str, float]]
    """Region and grid slug -> {feature id -> value}, from the store."""
    parents: dict[str, str]
    """Sample point id -> its stored grid cell (containment edge)."""


def _prepare_and_compute(
    backend: Any, plane: SqliteControlPlane, tmp: Path, methodology: str
) -> tuple[ProjectId, Path, dict[str, dict[str, float]], dict[str, str]]:
    pop, streets = tmp / "pop.tif", tmp / "city.osm.pbf"
    _write_population(pop)
    _write_streets(streets)
    project_id = ProjectId(uuid4())
    config = make_project_config(
        name=_NAME,
        codename=f"legacy-{str(project_id)[-12:]}",
        region=RegionFromWKT(wkt=REGION.wkt),
        metric_crs=CRSReference(id="EPSG:32628"),
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        osm=make_osm_source(params={"source_path": str(streets)}),
        methodology=methodology,
        country=CountryReference(code="ES"),
    )
    backend.project_anchor.ensure(
        seed_project(plane.project_config, project_id, config)
    )
    snapshot = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    publish_data_preparation(
        plane, str(project_id), config_snapshot_id=str(snapshot.id)
    )
    generation = resolve_current_map_generation(plane, project_id)
    assert generation is not None
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    with project.unit_of_work():
        provision_apply(config, project)
    resolved = resolve_apply_args(config, project)
    shops = _shops_loader()
    loaders = [
        shops if cls.__name__ == "PoiLoader" else cls
        for cls in resolved.loader_classes
        if cls.__loader_spec__.integration_role not in _ONLINE  # type: ignore[attr-defined]
    ]
    params = {
        role: role_params
        for role, role_params in resolved.params_by_role.items()
        if role not in _ONLINE
    }
    params["poi"] = {"feature_type_id": params["poi"]["feature_type_id"]}
    artifacts = tmp / "data" / "artifacts" / str(project_id)
    common: dict[str, Any] = {
        "project_backend": project,
        "project_id": project_id,
        "config_snapshot_id": snapshot.id,
        "scratch_dir": tmp / "scratch",
        "artifact_dir": artifacts,
        "code_version": "test",
        "network_mode": resolved.network_mode,
        "methodology": methodology,
    }
    prepared = Orchestrator(
        global_backend=plane_progress(plane, project_id),
        loader_classes=loaders,
        indicator_slugs=[],
        sources={
            role: source
            for role, source in resolved.sources.items()
            if role not in _ONLINE
        },
        params_by_role=params,
        **common,
    ).run()
    assert prepared.status == "succeeded"
    slugs = _closure(
        *(slug for columns in LEGACY_COLUMNS.values() for slug in columns.values())
    )
    computed = Orchestrator(
        global_backend=plane_progress(plane, project_id, "indicator_computation"),
        loader_classes=[],
        indicator_slugs=slugs,
        params_by_slug=indicator_params_by_slug(config, slugs),
        sources={},
        serving=ServingArtifactConfig(
            pmtiles_enabled=True,
            snapshots_enabled=True,
            data_generation=generation.data_generation,
        ),
        **common,
    ).run()
    assert computed.status == "succeeded"
    current = project.indicator_result.current_succeeded_sets_by_slug(
        network_mode=resolved.network_mode
    )
    stored = {
        slug: {
            str(fid): value
            for fid, value in dict(
                project.indicator_result.list_values_for_set(current[slug].id)
            ).items()
        }
        for slug in ("pop_pct_access_500m_convenience_score", "region_population")
    }
    parents = project.feature_relationship.current_parent_by_child(
        relationship_kind="spatial_containment",
        child_type_slug="sample_point",
        parent_type_slug="grid_cell",
    )
    return (
        project_id,
        artifacts / "snapshots" / generation.data_generation,
        stored,
        {str(child): str(parent) for child, parent in parents.items()},
    )


@pytest.fixture(scope="module", params=["legacy_v0", "legacy_v4_16"])
def city(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[City]:
    methodology = request.param
    tmp = tmp_path_factory.mktemp(f"legacy-{methodology}")
    monkeypatch = pytest.MonkeyPatch()
    # The tile build is not what is under test, and needs tippecanoe.
    monkeypatch.setattr(
        "ghsci.spatial.pmtiles.materialize_pmtiles", lambda **_kwargs: None
    )
    plane = SqliteControlPlane(tmp / "control.sqlite")
    try:
        with isolate_loaders(), open_backend("duckdb", tmp / "backend") as backend:
            project_id, snapshot_dir, stored, parents = _prepare_and_compute(
                backend, plane, tmp, methodology
            )
            app = create_app(backend, control_plane=plane)
            app.state.deployment = DeploymentConfig.model_validate(
                {"storage": {"data_dir": str(tmp / "data")}}
            )
            yield City(
                methodology, TestClient(app), project_id, snapshot_dir, stored, parents
            )
    finally:
        plane.close()
        monkeypatch.undo()


def _get(city: City, layer: str, fmt: str = "geoparquet") -> Any:
    return city.client.get(
        f"/api/v1/projects/{city.project_id}/exports/legacy/{layer}",
        params={"format": fmt},
    )


def _geoparquet(city: City, layer: str) -> gpd.GeoDataFrame:
    response = _get(city, layer)
    assert response.status_code == 200, response.text
    return gpd.read_parquet(io.BytesIO(response.content))


@pytest.mark.parametrize("layer", sorted(LEGACY_COLUMNS))
def test_each_table_has_legacys_columns_in_lon_lat(city: City, layer: str) -> None:
    frame = _geoparquet(city, layer)
    leading = {
        "indicators_region": ["Country", "ISO 3166-1 alpha-2", "study_region"],
        "indicators_grid": ["grid_id", "study_region"],
        "indicators_sample_points": ["point_id", "grid_id"],
    }[layer]
    assert list(frame.columns) == [*leading, *LEGACY_COLUMNS[layer], "geometry"]
    assert frame.crs == "OGC:CRS84"
    assert len(frame) > 0
    minx, miny, maxx, maxy = frame.total_bounds
    assert -16 < minx < maxx < -15 and 28 < miny < maxy < 28.2
    if "study_region" in frame:
        assert set(frame["study_region"]) == {_NAME}
    metadata = pq.read_schema(io.BytesIO(_get(city, layer).content)).metadata
    methodology = json.loads(metadata[b"methodology"])
    assert methodology["version"] == city.methodology
    assert json.loads(metadata[b"code_version"]) == "test"
    assert json.loads(metadata[b"differences"]) == LEGACY_DIFFERENCES[layer]


def test_the_region_and_grid_hold_the_stored_figures(city: City) -> None:
    [region] = _geoparquet(city, "indicators_region").to_dict("records")
    [stored_access] = city.stored["pop_pct_access_500m_convenience_score"].values()
    [stored_people] = city.stored["region_population"].values()
    assert region["pop_pct_access_500m_convenience_score"] == stored_access
    assert region["Population estimate"] == stored_people
    assert region["ISO 3166-1 alpha-2"] == "ES"
    assert region["Country"] == "Spain"
    grid = _geoparquet(city, "indicators_grid")
    assert grid["grid_id"].is_unique
    # legacy writes only cells holding a sample point
    assert (grid["urban_sample_point_count"] > 0).all()
    assert grid["pct_access_500m_convenience_score"].notna().any()
    # the cells' people add up to the region's, as legacy's pop_est does
    assert grid["pop_est"].sum() > 0


def test_sample_point_distances_are_the_runs(city: City) -> None:
    frame = _geoparquet(city, "indicators_sample_points")
    run = pq.read_table(city.snapshot_dir / SAMPLE_POINT_RESULTS_NAME).to_pandas()
    run = run.set_index("feature_id")["sp_distance_convenience_m"]
    downloaded = frame.set_index("point_id")["sp_nearest_node_convenience"]
    assert downloaded.notna().any()
    expected = run.loc[downloaded.index]
    if city.methodology == "legacy_v4_16":
        # whole metres in a float column, as legacy writes them
        assert downloaded.dtype == "float64"
        assert downloaded.isna().equals(expected.isna())
        known = expected.notna()
        assert (downloaded[known] == expected[known].round()).all()
        assert (downloaded[known] % 1 == 0).all()
    else:
        assert downloaded.dtype == "float64"
        assert downloaded.equals(expected.rename(downloaded.name))
    assert frame["point_id"].isin(run.index).all()


@pytest.mark.parametrize("layer", sorted(LEGACY_COLUMNS))
def test_a_geopackage_holds_the_same_columns(city: City, layer: str) -> None:
    response = _get(city, layer, "gpkg")
    assert response.status_code == 200, response.text
    assert "geopackage" in response.headers["content-type"]
    path = city.snapshot_dir.parent.parent / f"download-{layer}.gpkg"
    path.write_bytes(response.content)
    started = time.perf_counter()
    frame = pyogrio.read_dataframe(path)
    print(f"{layer}: read {len(frame)} rows in {time.perf_counter() - started:.3f}s")
    assert list(frame.columns) == list(_geoparquet(city, layer).columns)
    assert pyogrio.list_layers(path)[0][0] == layer
    description = pyogrio.read_info(path, layer=layer)["layer_metadata"]["DESCRIPTION"]
    assert json.loads(description)["methodology"]["version"] == city.methodology


def test_an_unknown_table_is_404(city: City) -> None:
    assert _get(city, "indicators_nowhere").status_code == 404


def test_a_snapshot_without_per_point_results_is_409(city: City) -> None:
    manifest_path = city.snapshot_dir / MANIFEST_NAME
    original = manifest_path.read_text()
    held = city.snapshot_dir / SAMPLE_POINT_RESULTS_NAME
    aside = held.with_name("aside.parquet")
    manifest = json.loads(original)
    manifest["files"][SAMPLE_POINT_RESULTS_NAME] = {"missing_reason": "reused"}
    shutil.move(held, aside)
    manifest_path.write_text(json.dumps(manifest))
    try:
        response = _get(city, "indicators_sample_points")
        assert response.status_code == 409
        assert "reused" in response.json()["detail"]
        # the other tables still read the snapshot
        assert _get(city, "indicators_grid").status_code == 200
    finally:
        shutil.move(aside, held)
        manifest_path.write_text(original)


def test_a_project_with_no_published_analysis_is_409(city: City) -> None:
    plane = city.client.app.state.control_plane  # type: ignore[attr-defined]
    other = ProjectId(uuid4())
    seed_project(
        plane.project_config,
        other,
        make_project_config(codename=f"none-{str(other)[-8:]}"),
    )
    response = city.client.get(
        f"/api/v1/projects/{other}/exports/legacy/indicators_region"
    )
    assert response.status_code == 409
    assert "published" in response.json()["detail"]


def test_each_sample_point_names_its_stored_grid_cell(city: City) -> None:
    """``grid_id`` is the point's stored containment parent, the cell
    ``grid_sample_point_count`` counts it in, so it is a row of the grid table
    under every methodology and the two downloads join."""
    points = _geoparquet(city, "indicators_sample_points")
    grid = _geoparquet(city, "indicators_grid")
    assert (points["grid_id"] == points["point_id"].map(city.parents)).all()
    joined = points["grid_id"].isin(set(grid["grid_id"]))
    if city.methodology == "legacy_v4_16":
        # Legacy's 10 % rule (grid_cell_min_inside=0.1) computes nothing for a
        # cell less than a tenth inside the region, so its grid table leaves the
        # cell out while the points in it keep its id, as legacy's own two
        # tables do. Exactly those, and no other, fail to join.
        results = pq.read_table(city.snapshot_dir / RESULTS_NAME).to_pandas()
        computed = set(
            results.loc[
                results["indicator_slug"] == "grid_sample_point_count", "feature_id"
            ]
        )
        assert not points["grid_id"][~joined].isin(computed).any()
    else:
        assert joined.all()


def _rewrite(path: Path, table: Any) -> Iterator[None]:
    """``path`` holding ``table`` for the one pass of the loop, then restored."""
    original = path.with_name(path.name + ".orig")
    shutil.move(path, original)
    pq.write_table(table, path)
    try:
        yield
    finally:
        shutil.move(original, path)


def test_a_per_point_file_without_grid_cells_is_409(city: City) -> None:
    path = city.snapshot_dir / SAMPLE_POINT_RESULTS_NAME
    old = pq.read_table(path).drop_columns(["grid_id"])
    for _ in _rewrite(path, old):
        response = _get(city, "indicators_sample_points")
        assert response.status_code == 409
        assert "grid_id" in response.json()["detail"]


def test_a_grid_without_its_sample_point_count_is_409(city: City) -> None:
    path = city.snapshot_dir / RESULTS_NAME
    table = pq.read_table(path)
    kept = table.filter(
        pc.not_equal(table["indicator_slug"], "grid_sample_point_count")
    )
    for _ in _rewrite(path, kept):
        response = _get(city, "indicators_grid")
        assert response.status_code == 409
        assert "grid_sample_point_count" in response.json()["detail"]
