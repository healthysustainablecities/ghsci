"""Tier 4 -- ``POST /projects/{id}/address-lookup``: one address against the published
analysis. A stub stands in for the geocoder (no network); the snapshot's sample points
are exported by the real writer, in a metric CRS, as in production."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import shapely
from fastapi.testclient import TestClient
from pyproj import Transformer

from ghsci.api import create_app
from ghsci.geocoding import AddressPoint, GeocodingUnavailable
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins.destinations import DESTINATIONS, distance_slug
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial.snapshots import MANIFEST_NAME, SAMPLE_POINT_RESULTS_NAME
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.backends import ingestion_run, open_backend
from tests._support.control_plane import seed_project
from tests._support.grid import grid_source
from tests._support.indicator_results import open_set, publish
from tests._support.workflow_plane import publish_data_preparation

pytestmark = pytest.mark.integration

MODE = "ghsci_pedestrian"
CRS = "EPSG:32628"
TO_METRIC = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
NAN = math.nan

# (lon, lat) of the three sample points, and what each walks to (NaN: beyond reach).
POINTS = [(-15.430, 28.130), (-15.429, 28.130), (-15.435, 28.135)]
DISTANCES: dict[str, list[float]] = {
    "fresh_food_market": [300.0, 900.0, 100.0],
    "convenience": [150.0, 100.0, 100.0],
    "pt_osm_any": [200.0, 100.0, 100.0],
    "pt_gtfs_any": [400.0, 50.0, 100.0],
    "pt_gtfs_freq_20": [NAN, 700.0, 100.0],
    "public_open_space_any": [100.0, 100.0, 100.0],
    "public_open_space_large": [650.0, 100.0, 100.0],
    "large_public_green_space": [900.0, 100.0, 100.0],
    "restaurant": [250.0, 100.0, 100.0],
    "cafe": [350.0, 100.0, 100.0],
}
HORIZONS = {"pt_gtfs_any": 3000.0, "pt_gtfs_freq_20": 1500.0}
"""How far a search went, where not the default 2000 m."""
UNBUFFERED = (-15.44, 28.12, -15.42, 28.14)
BUFFERED = (-15.46, 28.10, -15.40, 28.16)
ADDRESS = "Calle Mayor de Triana 50"


@dataclass
class Stub:
    point: AddressPoint | None = None
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    gate: Any = None
    in_gate: int | None = None

    def locate_address(
        self, query: str, *, viewbox: tuple[float, float, float, float]
    ) -> AddressPoint | None:
        self.calls.append({"query": query, "viewbox": viewbox})
        self.in_gate = self.gate.snapshot["in_gate"]
        if self.error is not None:
            raise self.error
        return self.point


@dataclass
class City:
    client: TestClient
    project_id: str
    stub: Stub

    def post(self, address: str = ADDRESS, **stub: Any) -> Any:
        for name, value in stub.items():
            setattr(self.stub, name, value)
        return self.client.post(
            f"/api/v1/projects/{self.project_id}/address-lookup",
            json={"address": address},
        )

    def at(self, lon: float, lat: float) -> Any:
        return self.post(point=AddressPoint(label="Triana 50", lon=lon, lat=lat))


@pytest.fixture
def make_city(tmp_path: Path) -> Iterator[Any]:
    planes: list[SqliteControlPlane] = []
    stack: list[Any] = []

    def build(
        keys: tuple[str, ...] = tuple(DISTANCES),
        published: bool = True,
        region_ref: str = "project_region",
    ) -> City:
        plane = SqliteControlPlane(tmp_path / "control.sqlite")
        planes.append(plane)
        backend_cm = open_backend("duckdb", tmp_path / "backend")
        backend = backend_cm.__enter__()
        stack.append(backend_cm)
        project_id = ProjectId(uuid4())
        config = make_project_config(codename=f"addr-{str(project_id)[-12:]}")
        backend.project_anchor.ensure(
            seed_project(plane.project_config, project_id, config)
        )
        snapshot = plane.project_config.create_snapshot(
            project_id, config, source="api", code_version="test"
        )
        pb = backend.open_project_backend(project_id)
        pb.indicator_catalog.sync(indicator_registry.to_manifest())
        generation = str(uuid4())
        _seed(
            pb,
            tmp_path / "data" / "artifacts" / str(project_id),
            generation,
            keys,
            region_ref,
        )
        if published:
            publish_data_preparation(
                plane,
                str(project_id),
                config_snapshot_id=str(snapshot.id),
                phase_run_id=generation,
            )
        app = create_app(backend, control_plane=plane)
        app.state.deployment = DeploymentConfig.model_validate(
            {"storage": {"data_dir": str(tmp_path / "data")}}
        )
        stub = Stub(gate=app.state.db_gate)
        app.state.geocoder = stub
        return City(TestClient(app), str(project_id), stub)

    yield build
    for cm in stack:
        cm.__exit__(None, None, None)
    for plane in planes:
        plane.close()


def _seed(
    pb: Any, root: Path, generation: str, keys: tuple[str, ...], region_ref: str
) -> None:
    now = datetime.now(UTC)
    run = ingestion_run(pb)
    source = grid_source(pb)
    for slug, family in (
        ("region", "polygon"),
        ("network", "linestring"),
        ("sample_point", "point"),
    ):
        pb.feature_type.upsert_feature_type(
            type_slug=slug, name=slug, geometry_family=family
        )

    def write(slug: str, wkb_hex: str, ref: str, **attrs: Any) -> Any:
        return FeatureWrite(
            feature_type_id=pb.feature_type.get_by_slug(slug).id,
            type_slug=slug,
            source_id=source.id,
            ingestion_run_id=run,
            geometry_wkb_hex=wkb_hex,
            source_record_ref=ref,
            attributes_json=attrs,
            valid_from=now,
        )

    metric = [shapely.Point(*TO_METRIC.transform(lon, lat)) for lon, lat in POINTS]
    written = pb.feature.bulk_insert_features(
        [
            write("region", shapely.box(*UNBUFFERED).wkb_hex, region_ref),
            write("region", shapely.box(*BUFFERED).wkb_hex, "project_region_buffered"),
            write(
                "network",
                shapely.LineString([(0, 0), (1, 1)]).wkb_hex,
                "network",
                target_crs=CRS,
            ),
            *(
                write("sample_point", p.wkb_hex, f"sp_{i}")
                for i, p in enumerate(metric)
            ),
        ]
    )
    by_ref = {row.source_record_ref: row.id for row in written}
    directory = root / "snapshots" / generation
    directory.mkdir(parents=True)
    pb.feature.export_layer_geoparquet(
        type_slug="sample_point", output_path=directory / "sample_point.parquet"
    )
    sets = {}
    for key in keys:
        rs = open_set(
            pb,
            distance_slug(key),
            network_mode=MODE,
            parameters_json={"accessibility_distance_m": HORIZONS.get(key, 2000.0)},
        )
        sets[distance_slug(key)] = pb.indicator_result.complete_result_set(
            rs.id, status="succeeded", completed_at=datetime.now(UTC)
        )
    publish(pb, *sets.values())
    table = pa.table(
        {
            "feature_id": pa.array([str(by_ref[f"sp_{i}"]) for i in range(3)]),
            "grid_id": pa.array([str(new_row_id()) for _ in range(3)]),
            **{
                slug: pa.array(DISTANCES[key], pa.float64())
                for key in keys
                for slug in [distance_slug(key)]
            },
        }
    ).replace_schema_metadata({slug: str(rs.id) for slug, rs in sets.items()})
    pq.write_table(table, directory / SAMPLE_POINT_RESULTS_NAME)
    (directory / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "data_generation": generation,
                "files": {SAMPLE_POINT_RESULTS_NAME: {}, "sample_point.parquet": {}},
                "network": {"target_crs": CRS, "edges_path": "x"},
            }
        )
    )


def _rows(body: dict[str, Any]) -> dict[str, float | None]:
    return {row["key"]: row["distance_m"] for row in body["rows"]}


def test_lookup_returns_distances_of_nearest_point(make_city: Any) -> None:
    city = make_city()
    r = city.at(-15.4300, 28.1302)  # ~22 m north of the first point
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["snap_m"] < 200
    assert body["label"] == "Triana 50"
    rows = _rows(body)
    assert rows == {
        "fresh_food_market": 300.0,
        "convenience": 150.0,
        "pt_any": 200.0,  # nearer of OSM (200) and GTFS (400)
        "pt_gtfs_freq_20": None,  # beyond the horizon: null, never NaN
        "public_open_space_any": 100.0,
        "public_open_space_large": 650.0,
        "large_public_green_space": 900.0,
        "restaurant": 250.0,
        "cafe": 350.0,
    }
    # As each destination's access view says it: the farther of the two stop searches.
    assert {row["key"]: row["horizon_m"] for row in body["rows"]} == {
        **dict.fromkeys(rows, 2000.0),
        "pt_any": 3000.0,
        "pt_gtfs_freq_20": 1500.0,
    }
    assert "NaN" not in r.text
    assert city.stub.calls[0]["viewbox"] == pytest.approx(UNBUFFERED)


def test_answers_every_computed_category(make_city: Any) -> None:
    keys = list(_rows(make_city().at(-15.4300, 28.1302).json()))
    assert {"restaurant", "cafe"} <= set(keys)
    assert "pt_osm_any" not in keys and "pt_gtfs_any" not in keys


def test_rows_follow_the_destinations_table(make_city: Any) -> None:
    keys = list(_rows(make_city().at(-15.4300, 28.1302).json()))
    order = [d.key for d in DESTINATIONS if d.published]
    answered = [k for k in keys if k != "pt_any"]
    assert answered == [k for k in order if k in answered]
    # pt_any stands where the OpenStreetMap stops do in the table.
    assert keys[keys.index("pt_any") - 1] == "convenience"


def test_lookup_without_gtfs_still_has_pt_any(make_city: Any) -> None:
    keys = tuple(k for k in DISTANCES if "gtfs" not in k)
    body = make_city(keys).at(-15.4300, 28.1302).json()
    rows = _rows(body)
    assert rows["pt_any"] == 200.0 and "pt_gtfs_freq_20" not in rows


def test_lookup_in_buffer_ring_is_outside(make_city: Any) -> None:
    body = make_city().at(-15.405, 28.13).json()
    assert body["status"] == "outside"
    assert body["rows"] == []
    assert body["snap_m"] is None


def test_lookup_far_from_street_points_is_no_street_point(make_city: Any) -> None:
    body = make_city().at(-15.4205, 28.121).json()
    assert body["status"] == "no_street_point"
    assert body["rows"] == []


def test_lookup_not_found(make_city: Any) -> None:
    body = make_city().post(point=None).json()
    assert body["status"] == "not_found" and body["rows"] == []


def test_lookup_geocoder_down_is_503_without_the_address(make_city: Any) -> None:
    r = make_city().post(error=GeocodingUnavailable("busy"))
    assert r.status_code == 503
    assert "Triana" not in r.text


def test_lookup_before_publication_is_409(make_city: Any) -> None:
    r = make_city(published=False).at(-15.43, 28.13)
    assert r.status_code == 409


def test_lookup_rejects_empty_and_long_addresses_without_echo(make_city: Any) -> None:
    city = make_city()
    assert city.post("").status_code == 400
    long = "Triana " * 40
    r = city.post(long)
    assert r.status_code == 400 and "Triana" not in r.text
    assert city.stub.calls == []


def test_lookup_never_logs_the_address(
    make_city: Any, caplog: pytest.LogCaptureFixture
) -> None:
    city = make_city()
    caplog.set_level(logging.DEBUG)
    city.at(-15.43, 28.13)
    city.post(point=None)
    city.post(error=GeocodingUnavailable("busy"))
    assert "Triana" not in caplog.text


def test_the_db_gate_is_free_while_geocoding(make_city: Any) -> None:
    city = make_city()
    assert city.at(-15.43, 28.13).status_code == 200
    assert city.stub.in_gate == 0


def test_lookup_without_an_unbuffered_region_is_409_never_figures(
    make_city: Any,
) -> None:
    city = make_city(region_ref="some_other_region")
    r = city.at(-15.405, 28.13)  # in the buffer ring
    assert r.status_code == 409 and "rows" not in r.json()
    assert city.stub.calls == []


def test_lookup_while_a_run_holds_the_project_db_is_409(
    make_city: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    city = make_city()
    monkeypatch.setattr("ghsci.api.project_db.project_db_locked", lambda *a: True)
    r = city.at(-15.43, 28.13)
    assert r.status_code == 409 and r.json()["code"] == "pipeline_running"
    assert city.stub.calls == []
