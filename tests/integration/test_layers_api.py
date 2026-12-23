"""Tier 4 — Explore layers HTTP surface (manifest + GeoJSON).

Exercised over a real ephemeral DuckDB backend — the single v1 persistence
implementation (see ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from cachelib import SimpleCache
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.layers_service import grid_export_values, manifest_schema_version
from ghsci.api.map_generation import MapGeneration, resolve_current_map_generation
from ghsci.api.routes import layers
from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS, LAND_SHARE_KEY
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    RegionFromBounds,
)
from ghsci.spatial.layer_registry import grid_attribute_layers
from ghsci.storage.duckdb._layer_crs import layer_geometry_crs
from ghsci.storage.errors import TileReadTimeout
from ghsci.storage.ids import DataSourceId, FeatureTypeId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.event_loop import record_loop_use
from tests._support.grid import write_grid, write_layer
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
    publish_data_preparation,
)

# VALID unit-square POLYGON((0 0,1 0,1 1,0 1,0 0)) — MVT (ST_AsMVTGeom) validates
# rings, so the self-crossing shared fixture constant can't be used here.
_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


def _lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int, int]:
    """Standard slippy-map tile (XYZ) covering a WGS84 lon/lat at zoom ``z``."""
    import math

    n = 2**z
    xt = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    yt = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return z, xt, yt


def _config() -> Any:
    return make_project_config(
        name="Atlas",
        codename="atlas",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32631"),
        target_year=2024,
        country=CountryReference(code="ES"),
    )


def _write(
    *, ftype_id: FeatureTypeId, slug: str, src_id: DataSourceId, ref: str
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug=slug,
        source_id=src_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _build_generation(
    backend: Any, plane: Any, project_id: ProjectId, *, input_fingerprint: str = "fp"
) -> MapGeneration:
    """Mint a real, resolvable map generation: a config snapshot plus the
    published data-preparation output that produced it — exactly the chain
    ``resolve_current_map_generation`` reads. A ``?v=`` is honoured only when
    it matches this, so tests that want an immutable tile must build one.
    ``input_fingerprint`` is what the output was built from; pass the draft's
    to have it read as current rather than stale."""
    from ghsci.storage.interfaces.workflow import (
        PhaseOutputRow,
        PhaseRunRow,
        WorkflowRunRow,
    )

    snapshot = plane.project_config.create_snapshot(
        project_id, _config(), source="api", code_version="t"
    )
    now = datetime.now(UTC)
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(project_id),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="succeeded",
            config_snapshot_id=str(snapshot.id),
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=now,
        )
    )
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key="data_preparation",
        phase_version=1,
        position=100,
        status="succeeded",
        created_at=now,
    )
    plane.workflow.create_phases([phase])
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=str(project_id),
            scenario_id=None,
            scenario_key="",
            phase_key="data_preparation",
            phase_version=1,
            generation=plane.phase_output.next_generation(
                str(project_id), "", "data_preparation"
            ),
            phase_run_id=phase.id,
            input_fingerprint=input_fingerprint,
            artifact_manifest_json={"files": []},
            created_at=now,
        ),
        invalidates=[],
        now=now,
    )
    return MapGeneration(
        config_hash=str(snapshot.config_hash),
        apply_run_id=UUID(phase.id),
        schema_version=manifest_schema_version(),
    )


def _seed_features(backend: Any, project_id: ProjectId) -> None:
    pb = backend.open_project_backend(project_id)
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    ).id
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    ).id

    def _src(slot: str, role: str) -> DataSourceId:
        return pb.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="custom",
            storage_type="vector",
            integration_role=role,
            loader="region",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "Test",
                "attribution": "Test",
                "license": "CC0-1.0",
                "citations": ["Test"],
            },
        ).id

    region_src = _src("region", "region")
    grid_src = _src("population", "population")
    pb.feature.bulk_insert_features(
        [
            _write(
                ftype_id=region_ft, slug="region", src_id=region_src, ref="region_1"
            ),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_1"),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_2"),
        ]
    )


@pytest.mark.integration
def test_layers_manifest_shape_and_etag(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)

        resp = client.get(f"/api/v1/projects/{pid}/layers")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["has_data"] is True
        by_id = {layer["id"]: layer for layer in body["layers"]}
        assert set(by_id) == {"region", "population"}
        assert by_id["region"]["transport"] == "geojson"
        assert by_id["region"]["geojson_url"].endswith("/layers/region/geojson")
        assert by_id["population"]["transport"] == "raster"
        assert by_id["population"]["count"] == 2

        etag = resp.headers["etag"]
        cached = client.get(
            f"/api/v1/projects/{pid}/layers", headers={"If-None-Match": etag}
        )
        assert cached.status_code == 304


@pytest.mark.integration
@pytest.mark.parametrize("first", ["layers", "workspace"])
def test_layers_and_workspace_list_the_same_layers(tmp_path: Path, first: str) -> None:
    """One stored manifest per generation, whichever of the two was asked first."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        generation = _build_generation(backend, app.state.control_plane, pid)
        client = TestClient(app)

        def read(path: str) -> Any:
            response = client.get(f"/api/v1/projects/{pid}/{path}")
            assert response.status_code == 200, response.text
            return response.json()

        read(first)
        stored = backend.project_layers_manifest.get(pid)
        manifest, workspace = read("layers"), read("workspace")

        assert manifest["version"] == generation.version
        assert workspace["prepared_layers"]["generation"] == generation.version
        assert manifest["layers"] == workspace["prepared_layers"]["items"] != []
        assert stored is not None
        assert backend.project_layers_manifest.get(pid) == stored


@pytest.mark.integration
def test_a_layer_s_geojson_is_built_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        seen = record_loop_use(
            monkeypatch,
            layers,
            "ensure_project_readable",
            "feature_collection",
            "etagged_json",
        )
        response = TestClient(app).get(f"/api/v1/projects/{pid}/layers/region/geojson")

    assert response.status_code == 200, response.text
    assert seen == {
        "ensure_project_readable": False,
        "feature_collection": False,
        "etagged_json": False,
    }


@pytest.mark.integration
def test_layers_manifest_unknown_project_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )
        resp = client.get(f"/api/v1/projects/{uuid4()}/layers")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


@pytest.mark.integration
def test_pmtiles_archive_supports_immutable_byte_ranges(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        deployment = DeploymentConfig(storage={"data_dir": str(tmp_path)})
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.deployment = deployment
        pid = ProjectId(uuid4())
        run_id = uuid4()
        version = f"{'a' * 64}:{run_id}.{'b' * 12}"
        archive = (
            tmp_path
            / "artifacts"
            / str(pid)
            / "tiles"
            / str(run_id)
            / "network.pmtiles"
        )
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b"PMTiles\x03" + bytes(range(32)))

        response = TestClient(app).get(
            f"/api/v1/projects/{pid}/tile-archives/network.pmtiles",
            params={"v": version},
            headers={"Range": "bytes=0-7", "Accept-Encoding": "gzip"},
        )

        assert response.status_code == 206
        assert response.content == b"PMTiles\x03"
        assert response.headers["content-range"].startswith("bytes 0-7/")
        assert response.headers["cache-control"].endswith("immutable")
        assert response.headers["content-encoding"] == "identity"


class _RecordingCache:
    """A cache that reports exactly what the route asked it to store, so a test
    can prove a rejected version never created an entry."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def get(self, key: str) -> Any | None:
        return self.store.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
        self.store[key] = value
        return True


@pytest.mark.integration
def test_dynamic_tile_version_must_be_the_current_generation(tmp_path: Path) -> None:
    """An immutable response is a promise about WHICH build's bytes these are.

    The dynamic route renders from the CURRENT canonical tables, so a version it
    can't honour must never be answered 200 — and must never mint a cache entry,
    or any client could churn the cache with invented versions.
    """
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        cache = _RecordingCache()
        app.state.map_tile_cache = cache
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)
        url = f"/api/v1/projects/{pid}/tiles/region/0/0/0.mvt"

        superseded = _build_generation(backend, app.state.control_plane, pid)
        current = _build_generation(backend, app.state.control_plane, pid)

        # The live generation: served, immutable, cached.
        live = client.get(url, params={"v": current.version})
        assert live.status_code == 200, live.text
        assert live.headers["cache-control"].endswith("immutable")
        assert len(cache.store) == 1

        # A generation this project really built, but no longer serves. The
        # dynamic path cannot reproduce its bytes → 410, not stale data.
        gone = client.get(url, params={"v": superseded.version})
        assert gone.status_code == 410, gone.text
        assert gone.json()["code"] == "superseded_generation"
        assert "immutable" not in gone.headers.get("cache-control", "")

        # Well-formed but naming no run of this project → fiction, 404.
        invented = MapGeneration(
            config_hash="c" * 64, apply_run_id=uuid4(), schema_version="d" * 12
        )
        unknown = client.get(url, params={"v": invented.version})
        assert unknown.status_code == 404, unknown.text

        # Not even well-formed → 404 without touching the database.
        for junk in ("build-test", "", "../../etc/passwd", "a" * 128):
            bad = client.get(url, params={"v": junk})
            assert bad.status_code == 404, (junk, bad.text)
            assert "immutable" not in bad.headers.get("cache-control", "")

        # None of the rejected versions created a cache entry.
        assert len(cache.store) == 1

        # A scenario overlay is mutable independently of the build version, so it
        # never takes a baseline cache key and never goes immutable.
        scenario = client.get(
            url, params={"v": current.version, "scenario_id": str(uuid4())}
        )
        assert scenario.status_code in (200, 204), scenario.text
        assert "immutable" not in scenario.headers["cache-control"]
        assert len(cache.store) == 1


_LIVE_READS = {
    "geojson": ("layers/region/geojson", "list_current_features_geojson"),
    "tile": ("tiles/region/0/0/0.mvt", "read_layer_tile"),
}


@pytest.mark.integration
@pytest.mark.parametrize("reason", ["partial_apply", "project_reset"])
@pytest.mark.parametrize("read", _LIVE_READS)
def test_live_layers_are_refused_after_a_stopped_data_preparation(
    tmp_path: Path, read: str, reason: str
) -> None:
    """A stopped data preparation left its rows under the version it did not
    replace: a live read of them is not that version. What was made before it,
    a cached tile, still is. A reset hides the stop: its reason is the one kept."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.map_tile_cache = _RecordingCache()
        plane = app.state.control_plane
        pid = ProjectId(uuid4())
        seed_project(plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)
        superseded = _build_generation(backend, plane, pid)
        current = _build_generation(backend, plane, pid)
        path, _ = _LIVE_READS[read]
        url = f"/api/v1/projects/{pid}/{path}"
        assert client.get(url, params={"v": current.version}).status_code == 200

        assert plane.phase_output.invalidate_current(
            str(pid),
            "",
            "data_preparation",
            now=datetime.now(UTC),
            reason=reason,
        )

        again = client.get(url, params={"v": current.version})
        assert client.get(url, params={"v": superseded.version}).status_code == 410
        if read == "tile":
            assert again.headers["server-timing"] == 'cache;desc="hit"'
            app.state.map_tile_cache = _RecordingCache()
            again = client.get(url, params={"v": current.version})
        assert again.status_code == 409, again.text
        assert again.json()["code"] == "precondition_failed"
        assert "immutable" not in again.headers.get("cache-control", "")


@pytest.mark.integration
@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
def test_a_preparation_that_ended_unpublished_still_counts_as_running(
    tmp_path: Path, status: str
) -> None:
    """Between a data preparation's end and its publication the old version is still
    the current one and the rows are already the new ones. The manifest says so too,
    so that the page waits for it instead of drawing nothing."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        cache = _RecordingCache()
        app.state.map_tile_cache = cache
        plane = app.state.control_plane
        pid = ProjectId(uuid4())
        seed_project(plane.project_config, pid, _config())
        _seed_features(backend, pid)
        params = {"v": _build_generation(backend, plane, pid).version}
        phase = open_running_data_preparation(plane, pid)
        assert plane.workflow.complete_phase(
            phase.id, status=status, now=datetime.now(UTC)
        )
        client = TestClient(app)

        for path, _ in _LIVE_READS.values():
            response = client.get(f"/api/v1/projects/{pid}/{path}", params=params)
            assert response.status_code == 409, response.text
            assert response.json()["code"] == "pipeline_running"
        assert cache.store == {}
        manifest = client.get(f"/api/v1/projects/{pid}/layers").json()
        assert manifest["pipeline_running"] is True
        # Nor are the new rows stored as the old version's manifest.
        workspace = client.get(f"/api/v1/projects/{pid}/workspace").json()
        assert manifest["layers"] == workspace["prepared_layers"]["items"] == []
        assert backend.project_layers_manifest.get(pid) is None


@pytest.mark.integration
@pytest.mark.parametrize("begun", [True, False])
def test_a_preparation_waiting_to_resume_counts_as_running_once_begun(
    tmp_path: Path, begun: bool
) -> None:
    """A restart puts an interrupted data preparation back to ``ready`` with some of
    its rows written. One that never began wrote none, so the layers still stand."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        cache = _RecordingCache()
        app.state.map_tile_cache = cache
        plane = app.state.control_plane
        pid = ProjectId(uuid4())
        seed_project(plane.project_config, pid, _config())
        _seed_features(backend, pid)
        params = {"v": _build_generation(backend, plane, pid).version}
        phase = open_running_data_preparation(plane, pid)
        assert plane.workflow.reset_phase_for_resume(phase.id)
        if begun:
            assert plane.workflow.claim_phase_start(
                phase.id, now=datetime.now(UTC), fingerprint=None
            )
            assert plane.workflow.reset_phase_for_resume(phase.id)
        client = TestClient(app)

        for path, _ in _LIVE_READS.values():
            response = client.get(f"/api/v1/projects/{pid}/{path}", params=params)
            assert response.status_code == (409 if begun else 200), response.text
        assert bool(cache.store) is not begun


@pytest.mark.integration
def test_layers_are_served_while_the_run_that_published_them_computes(
    tmp_path: Path,
) -> None:
    """Its data preparation ended too, and is the published one."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.map_tile_cache = _RecordingCache()
        plane = app.state.control_plane
        pid = ProjectId(uuid4())
        seed_project(plane.project_config, pid, _config())
        _seed_features(backend, pid)
        snapshot = plane.project_config.create_snapshot(
            pid, _config(), source="api", code_version="t"
        )
        publish_data_preparation(
            plane,
            str(pid),
            workflow_status="running",
            config_snapshot_id=str(snapshot.id),
        )
        generation = resolve_current_map_generation(plane, pid)
        assert generation is not None
        for path, _ in _LIVE_READS.values():
            response = TestClient(app).get(
                f"/api/v1/projects/{pid}/{path}", params={"v": generation.version}
            )
            assert response.status_code == 200, response.text


@pytest.mark.integration
@pytest.mark.parametrize("read", _LIVE_READS)
def test_a_layer_replaced_during_the_read_is_not_served_as_immutable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """The version was current when the read began and is not when it ends: its rows
    may be either's, so they are neither marked immutable nor cached."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        cache = _RecordingCache()
        app.state.map_tile_cache = cache
        plane = app.state.control_plane
        pid = ProjectId(uuid4())
        seed_project(plane.project_config, pid, _config())
        _seed_features(backend, pid)
        generation = _build_generation(backend, plane, pid)
        path, method = _LIVE_READS[read]
        features = backend.open_project_backend(pid).feature
        original = getattr(features, method)

        def replaced_meanwhile(**kwargs: Any) -> Any:
            rows = original(**kwargs)
            _build_generation(backend, plane, pid)
            return rows

        monkeypatch.setattr(features, method, replaced_meanwhile)
        response = TestClient(app).get(
            f"/api/v1/projects/{pid}/{path}", params={"v": generation.version}
        )

        assert response.status_code == 410, response.text
        assert "immutable" not in response.headers.get("cache-control", "")
        assert cache.store == {}


@pytest.mark.integration
def test_a_tile_read_timeout_is_a_retryable_503_that_is_never_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tile that runs past its timeout must not be remembered as an answer —
    the next pan asks again and gets the real tile. And every computed tile says
    where its time went, so a slow one can be told from a slow network."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        cache = _RecordingCache()
        app.state.map_tile_cache = cache
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)
        generation = _build_generation(backend, app.state.control_plane, pid)
        url = f"/api/v1/projects/{pid}/tiles/region/0/0/0.mvt?v={generation.version}"

        feature_repo = backend.open_project_backend(pid).feature
        original_read = feature_repo.read_layer_tile

        def _timed_out(**kwargs: Any) -> bytes | None:
            raise TileReadTimeout("tile region/0/0/0 exceeded 1 ms")

        monkeypatch.setattr(feature_repo, "read_layer_tile", _timed_out)
        slow = client.get(url)
        assert slow.status_code == 503, slow.text
        assert slow.json()["code"] == "tile_read_timeout"
        assert slow.headers["retry-after"] == "2"
        assert "immutable" not in slow.headers.get("cache-control", "")
        assert cache.store == {}

        monkeypatch.setattr(feature_repo, "read_layer_tile", original_read)
        computed = client.get(url)
        assert computed.status_code == 200, computed.text
        assert computed.headers["server-timing"].startswith("db;dur=")
        assert len(cache.store) == 1
        hit = client.get(url)
        assert hit.content == computed.content
        assert hit.headers["server-timing"] == 'cache;desc="hit"'


@pytest.mark.integration
def test_the_sqlite_tile_store_serves_the_tile_the_file_cache_served(
    tmp_path: Path,
) -> None:
    """Moving ``map_tiles`` from cachelib's file cache to the SQLite store moves
    where the bytes live, not what is served: a real tile and an empty one,
    computed and then cached, come back byte-identical with the same headers."""
    from cachelib import FileSystemCache

    from ghsci.storage.sqlite.tile_cache import SqliteTileStore

    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)
        generation = _build_generation(backend, app.state.control_plane, pid)
        urls = [
            f"/api/v1/projects/{pid}/tiles/region/{tile}.mvt?v={generation.version}"
            for tile in ("0/0/0", "5/0/0")
        ]

        served: dict[str, list[tuple[Any, ...]]] = {}
        for name, cache in (
            ("cachelib", FileSystemCache(str(tmp_path / "cachelib"), threshold=16)),
            (
                "store",
                SqliteTileStore(
                    tmp_path / "tiles.sqlite",
                    max_entries=16,
                    max_bytes=1 << 20,
                    ttl_s=60,
                ),
            ),
        ):
            app.state.map_tile_cache = cache
            served[name] = []
            for url in urls:
                for response in (client.get(url), client.get(url)):
                    timing = response.headers["server-timing"]
                    served[name].append(
                        (
                            response.status_code,
                            response.content,
                            response.headers.get("content-type"),
                            response.headers.get("cache-control"),
                            response.headers.get("etag"),
                            "db" if timing.startswith("db;dur=") else timing,
                        )
                    )

        assert served["store"] == served["cachelib"]
        statuses = [row[0] for row in served["store"]]
        assert statuses == [200, 200, 204, 204]
        assert served["store"][0][1]  # a real, non-empty MVT
        assert [row[5] for row in served["store"]] == ["db", 'cache;desc="hit"'] * 2


@pytest.mark.integration
def test_layer_geojson_returns_feature_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        # This test targets concurrent DuckDB cursor safety, not overload rejection
        # (DbExecutionGate has dedicated unit/e2e coverage). Match the request pool and
        # give queued calls enough time to run under the process-wide statement lock;
        # otherwise scheduler jitter around the production 2 s admission deadline turns
        # a cursor-safety regression into a flaky 503 assertion.
        app = attach_workflow_plane(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                db_admission_timeout_s=10.0,
                db_max_concurrent_execution=12,
            )
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)

        resp = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/geojson")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["type"] == "FeatureCollection"
        assert body["count"] == 2
        assert body["truncated"] is False
        assert len(body["features"]) == 2
        assert body["features"][0]["geometry"]["type"] == "Polygon"

        unknown = client.get(f"/api/v1/projects/{pid}/layers/not_a_layer/geojson")
        assert unknown.status_code == 404
        assert unknown.json()["code"] == "not_found"

        # --- Concurrency regression (a map viewport fires many requests at once;
        # the shared DuckDB connection isn't thread-safe → these reads must each
        # run on a per-call cursor). Without the fix this raises "No open result
        # set" (or segfaults). ---
        from concurrent.futures import ThreadPoolExecutor

        def _manifest() -> int:
            r = client.get(f"/api/v1/projects/{pid}/layers")
            assert r.status_code == 200, r.text
            return r.status_code

        def _geojson() -> int:
            r = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/geojson")
            assert r.status_code == 200, r.text
            return r.status_code

        def _tile() -> int:
            r = client.get(f"/api/v1/projects/{pid}/tiles/region/0/0/0.mvt")
            assert r.status_code in (200, 204), r.text
            return r.status_code

        ops = [_manifest, _geojson, _tile] * 16  # 48 interleaved concurrent reads
        with ThreadPoolExecutor(max_workers=12) as pool:
            for fut in [pool.submit(op) for op in ops]:
                fut.result()  # re-raises any worker error

        # --- MVT tile endpoint (same backend) ---
        # z0/0/0 covers the whole world → the seeded unit-square cells.
        tile = client.get(f"/api/v1/projects/{pid}/tiles/region/0/0/0.mvt")
        assert tile.status_code == 200, tile.text
        assert tile.headers["content-type"] == "application/vnd.mapbox-vector-tile"
        assert len(tile.content) > 0

        # Versioned baseline tiles are immutable and generated once. A second
        # request for the same build/tile must not enter DuckDB again.
        tile_cache = SimpleCache(threshold=8, default_timeout=60)
        app.state.map_tile_cache = tile_cache
        feature_repo = backend.open_project_backend(pid).feature
        original_read = feature_repo.read_layer_tile
        read_calls = 0

        def _counted_read(**kwargs: Any) -> bytes | None:
            nonlocal read_calls
            read_calls += 1
            return original_read(**kwargs)

        monkeypatch.setattr(feature_repo, "read_layer_tile", _counted_read)
        generation = _build_generation(backend, app.state.control_plane, pid)
        versioned_url = (
            f"/api/v1/projects/{pid}/tiles/region/0/0/0.mvt?v={generation.version}"
        )
        first_versioned = client.get(versioned_url)
        second_versioned = client.get(versioned_url)
        assert first_versioned.status_code == 200
        assert second_versioned.content == first_versioned.content
        assert read_calls == 1
        assert first_versioned.headers["cache-control"].endswith("immutable")

        # A far tile has no features → 204.
        empty = client.get(f"/api/v1/projects/{pid}/tiles/region/5/0/0.mvt")
        assert empty.status_code == 204
        # Unknown layer → 404 problem+json.
        bad = client.get(f"/api/v1/projects/{pid}/tiles/not_a_layer/0/0/0.mvt")
        assert bad.status_code == 404
        assert bad.json()["code"] == "not_found"
        # Population is drawn from its value raster, never as vector tiles.
        raster = client.get(f"/api/v1/projects/{pid}/tiles/grid_cell/0/0/0.mvt")
        assert raster.status_code == 404
        assert raster.json()["code"] == "not_found"
    finally:
        backend.close()


@pytest.mark.integration
def test_sample_point_tile_transforms_from_network_metric_crs(tmp_path: Path) -> None:
    """Regression: ``sample_point`` geometry is stored in the network's metric
    CRS, NOT the EPSG:4326 every other curated layer uses (SamplePointLoader
    generates points by walking the projected network). ``read_layer_tile`` must
    transform FROM that CRS — resolved off the network sentinel's ``target_crs``
    — or the tile-intersect (UTM metres vs a 4326 tile envelope) matches nothing
    and every sample_point tile silently 204s: 40k points exist but never render.
    """
    import shapely.geometry
    import shapely.wkb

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
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(
            app.state.control_plane.project_config, pid, _config()
        )  # metric_crs EPSG:32631
        pb = backend.open_project_backend(pid)

        net_ft = pb.feature_type.upsert_feature_type(
            type_slug="network", name="Network", geometry_family="polygon"
        ).id
        sp_ft = pb.feature_type.upsert_feature_type(
            type_slug="sample_point", name="Sample Point", geometry_family="point"
        ).id

        def _src(slot: str, role: str) -> DataSourceId:
            return pb.source_catalog.register_or_get_source(
                slot_name=slot,
                provider="custom",
                storage_type="vector",
                integration_role=role,
                loader="custom",
                upstream_version="v1",
                preset_id=None,
                citation={
                    "title": "Test",
                    "attribution": "Test",
                    "license": "CC0-1.0",
                    "citations": ["Test"],
                },
            ).id

        # Network sentinel carrying the metric target_crs (the CRS sample points
        # are generated in). Only its attributes matter for the CRS lookup.
        pb.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=net_ft,
                    type_slug="network",
                    source_id=_src("network", "custom"),
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=_POLY_WKB_HEX,
                    source_record_ref="net_sentinel",
                    attributes_json={"target_crs": "EPSG:32631"},
                    valid_from=datetime.now(UTC),
                )
            ]
        )
        # Sample point stored in EPSG:32631 metres. (500000, 5000000) is UTM 31N
        # central meridian at ~lat 45 → ~lon 3.0, lat 45.1 in WGS84.
        pt_wkb = (
            shapely.wkb.dumps(shapely.geometry.Point(500000.0, 5000000.0)).hex().upper()
        )
        pb.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=sp_ft,
                    type_slug="sample_point",
                    source_id=_src("sample_points", "custom"),
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=pt_wkb,
                    source_record_ref="sp_1",
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        # The shared resolver (used by both the geojson and MVT read paths)
        # resolves the metric CRS from the network sentinel for sample_point, and
        # the canonical EPSG:4326 for every other layer (no sentinel lookup).
        assert layer_geometry_crs(pb.feature._con, "sample_point") == "EPSG:32631"
        assert layer_geometry_crs(pb.feature._con, "region") == "EPSG:4326"

        client = TestClient(app)

        # geojson now emits WGS84 lon/lat (~3, ~45), not raw UTM metres.
        gj = client.get(f"/api/v1/projects/{pid}/layers/sample_point/geojson")
        assert gj.status_code == 200, gj.text
        lon, lat = gj.json()["features"][0]["geometry"]["coordinates"]
        assert 2.5 < lon < 3.5, lon
        assert 44.5 < lat < 45.5, lat

        # The slippy tile covering the point's true (4326) location must now
        # return it. Under the old 4326 assumption the stored UTM metres were
        # reinterpreted as lon/lat → no intersect → COUNT 0 → silent 204. (A
        # realistic zoom: a world-spanning z0 envelope can't be transformed into
        # a UTM zone, but real viewport tiles near the zone — like the Las Palmas
        # z11 tiles in the bug report — transform cleanly.)
        z, tx, ty = _lonlat_to_tile(lon, lat, 12)
        tile = client.get(
            f"/api/v1/projects/{pid}/tiles/sample_point/{z}/{tx}/{ty}.mvt"
        )
        assert tile.status_code == 200, tile.text
        assert tile.headers["content-type"] == "application/vnd.mapbox-vector-tile"
        assert len(tile.content) > 0

        # A neighbouring tile (same zone, no point) → 204.
        empty = client.get(
            f"/api/v1/projects/{pid}/tiles/sample_point/{z}/{tx + 5}/{ty}.mvt"
        )
        assert empty.status_code == 204
    finally:
        backend.close()


@pytest.mark.integration
def test_layer_geometry_crs_falls_back_to_4326_without_network_sentinel(
    tmp_path: Path,
) -> None:
    """Defensive fallback: ``layer_geometry_crs(con, 'sample_point')`` returns
    EPSG:4326 when there is no network sentinel (an impossible production
    state — sample points require a network upstream — but the branch must not
    crash or pick a wrong CRS)."""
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
        pid = ProjectId(uuid4())
        pb = backend.open_project_backend(pid)
        # No features at all → no network sentinel.
        assert layer_geometry_crs(pb.feature._con, "sample_point") == "EPSG:4326"
        assert layer_geometry_crs(pb.feature._con, "grid_cell") == "EPSG:4326"
    finally:
        backend.close()


@pytest.mark.integration
def test_a_layer_downloads_whole_as_geojson(tmp_path: Path) -> None:
    """The Download tool's input layers: every current feature, as an attachment,
    never the drawing feed's cap."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)

        resp = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/export")

        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("application/geo+json")
        assert 'filename="grid_cell.geojson"' in resp.headers["content-disposition"]
        body = resp.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) == 2
        assert body["truncated"] is False

        assert (
            client.get(f"/api/v1/projects/{pid}/layers/nope/export").status_code == 404
        )


PEOPLE = "population_total"
HEAT_KEYS = {key for key, _ in INPUT_COLUMNS.values()} - {LAND_SHARE_KEY}


class _GridCity:
    """A project with two squares, and the app over it."""

    def __init__(self, backend: Any, tmp_path: Path) -> None:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        self.backend = backend.open_project_backend(pid)
        self.client = TestClient(app)
        self.layers = f"/api/v1/projects/{pid}/layers"
        self.squares = write_grid(self.backend, {"a": (0, 0), "b": (0, 1)})

    def write(self, key: str, a: float, b: float | None) -> None:
        write_layer(self.backend, key, {self.squares["a"]: a, self.squares["b"]: b})

    def get(self, path: str) -> tuple[dict[str, Any], dict[str, dict[str, float]]]:
        """The collection, and each square's grid values by square name."""
        response = self.client.get(f"{self.layers}/{path}")
        assert response.status_code == 200, response.text
        body = response.json()
        of = {f["id"]: f["properties"] for f in body["features"]}
        known = {PEOPLE, LAND_SHARE_KEY, *HEAT_KEYS}
        return body, {
            name: {k: v for k, v in of[str(fid)].items() if k in known}
            for name, fid in self.squares.items()
        }


@pytest.fixture
def grid_city(tmp_path: Path) -> Iterator[_GridCity]:
    with duckdb_backend(tmp_path) as backend:
        yield _GridCity(backend, tmp_path)


@pytest.mark.integration
def test_grid_export_carries_heat_inputs(grid_city: _GridCity) -> None:
    """The grid's file has every stored input of the heat index; the drawing feed
    keeps Population only."""
    assert len(HEAT_KEYS) == 10
    grid_city.write(PEOPLE, 5.0, None)
    grid_city.write(LAND_SHARE_KEY, 1.0, 1.0)  # not one of the index's inputs
    expected = {key: float(i) for i, key in enumerate(sorted(HEAT_KEYS))}
    for key, value in expected.items():
        grid_city.write(key, value, None if key == "imr" else value + 0.5)

    body, values = grid_city.get("grid_cell/export")

    assert values["a"] == {PEOPLE: 5.0, **expected}
    # A square with no value omits it.
    assert values["b"] == {k: v + 0.5 for k, v in expected.items() if k != "imr"}
    assert "missing_layers" not in body
    assert grid_city.get("grid_cell/geojson")[1] == {"a": {PEOPLE: 5.0}, "b": {}}


@pytest.mark.integration
def test_grid_export_carries_every_grid_layer_of_the_map(grid_city: _GridCity) -> None:
    shown = {style.choropleth_attribute for _, style in grid_attribute_layers()}
    for key in shown:
        assert key is not None
        grid_city.write(key, 1.0, 2.0)

    values, missing = grid_export_values(grid_city.backend)

    assert shown <= set(values)
    assert missing == []


@pytest.mark.integration
def test_grid_export_without_heat(grid_city: _GridCity) -> None:
    grid_city.write(PEOPLE, 5.0, 6.0)

    body, values = grid_city.get("grid_cell/export")

    assert values == {"a": {PEOPLE: 5.0}, "b": {PEOPLE: 6.0}}
    assert "missing_layers" not in body


@pytest.mark.integration
def test_grid_export_names_the_stored_layers_it_cannot_read(
    grid_city: _GridCity,
) -> None:
    """A file that is gone and one that is damaged are named; a layer the project never
    stored is not."""
    grid_city.write("lst_c", 30.0, 31.0)
    store = grid_city.backend.grid_layers
    [kept] = store.files()
    grid_city.write(PEOPLE, 5.0, 6.0)
    [gone] = set(store.files()) - {kept}
    grid_city.write("imr", 50.0, 51.0)
    [damaged] = set(store.files()) - {kept, gone}
    gone.unlink()
    damaged.write_bytes(b"damaged")

    body, values = grid_city.get("grid_cell/export")

    assert values == {"a": {"lst_c": 30.0}, "b": {"lst_c": 31.0}}
    assert body["missing_layers"] == [PEOPLE, "imr"]


@pytest.mark.integration
def test_layer_routes_by_feature_type(grid_city: _GridCity) -> None:
    """Data URLs name a feature type; several layers can share it, so a layer's id is
    no address."""
    for path in ("landsat_hot_season/geojson", "grid_cell/export"):
        response = grid_city.client.get(f"{grid_city.layers}/{path}")
        assert response.status_code == 200, response.text
    for layer_id in ("heat_lst", "population"):
        for route in ("export", "geojson"):
            response = grid_city.client.get(f"{grid_city.layers}/{layer_id}/{route}")
            assert response.status_code == 404, response.text


@pytest.mark.integration
def test_the_layer_feed_takes_an_ogc_bbox(tmp_path: Path) -> None:
    """``bbox`` in OGC API Features syntax: ``minx,miny,maxx,maxy`` in CRS84
    (longitude, latitude), keeping the features that intersect the box."""
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)
        url = f"/api/v1/projects/{pid}/layers/grid_cell/geojson"

        inside = client.get(url, params={"bbox": "0.2,0.2,0.4,0.4"})
        outside = client.get(url, params={"bbox": "5,5,6.5,6.5"})

        assert inside.status_code == 200, inside.text
        assert inside.json()["count"] == 2
        assert outside.json()["count"] == 0
        assert inside.headers["etag"] != outside.headers["etag"]
        for bad in (
            "1,2,3",
            "1,0,0,1",
            "0,1,1,0",
            "0,0,1,91",
            "a,b,c,d",
            "0,0,1,1,2,2",
        ):
            refused = client.get(url, params={"bbox": bad})
            assert refused.status_code == 400, bad
            assert refused.json()["code"] == "request_validation_failed", bad
        too_many = client.get(url, params={"limit": 50_001})
        assert too_many.status_code == 400
