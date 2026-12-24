"""Tier 3 — OpenSpaceLoader end-to-end against project_backend.

Synthesizes a tiny QuackOSM-shaped GeoParquet via DuckDB-spatial, runs
OpenSpaceLoader.derive() on both backends, and asserts the legacy algorithm's
public-AOS output: only publicly-accessible parks survive, geometry round-trips
to EPSG:4326, and ``area_ha`` is present for the accessibility size gate.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci.loaders.builtins.open_space import OpenSpaceLoader, OpenSpaceLoaderParams
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, StandardizedAsset
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


# Polygons placed at a real lon/lat (Las Palmas-ish: ~-15.4, 28.1) so the
# auto-UTM pick is a sensible local zone; ~0.001° boxes ≈ 100 m ≈ 1 ha.
_LON, _LAT = -15.43, 28.10


def _box(i: int, j: int, *, size: float = 0.001) -> str:
    x0, y0 = _LON + i * 0.002, _LAT + j * 0.002
    x1, y1 = x0 + size, y0 + size
    return f"POLYGON (({x0} {y0}, {x1} {y0}, {x1} {y1}, {x0} {y1}, {x0} {y0}))"


def _make_synthetic_parquet(parquet_path: Path) -> None:
    """OSM polygons exercising the legacy public-AOS rules:

    - way/1: leisure=park, public          → emitted
    - way/2: leisure=park, access=private   → excluded (subtracted away)
    - way/3: leisure=garden                 → included but NOT public
    - way/4: natural=water                  → fails inclusion
    - way/5: leisure=park, public           → emitted (separate AOS)
    - way/6: leisure=park, amenity=school   → included but NOT public
    """
    from ghsci.storage.duckdb.spatial_session import spatial_session

    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    with spatial_session() as con:
        con.execute(
            f"""
            CREATE TABLE osm_features AS
            SELECT
                feature_id::VARCHAR AS feature_id,
                tags::MAP(VARCHAR, VARCHAR) AS tags,
                ST_GeomFromText(wkt) AS geometry
            FROM (VALUES
                ('way/1', MAP(['leisure','name'], ['park','Central Park']),
                 '{_box(0, 0)}'),
                ('way/2', MAP(['leisure','access'], ['park','private']),
                 '{_box(2, 2)}'),
                ('way/3', MAP(['leisure'], ['garden']),
                 '{_box(3, 3)}'),
                ('way/4', MAP(['natural'], ['water']),
                 '{_box(4, 4)}'),
                ('way/5', MAP(['leisure','name'], ['park','East Park']),
                 '{_box(6, 6)}'),
                ('way/6', MAP(['leisure','amenity'], ['park','school']),
                 '{_box(8, 8)}')
            ) AS t(feature_id, tags, wkt)
            """
        )
        con.execute(f"COPY osm_features TO '{parquet_path}' (FORMAT 'parquet')")


def _seed_open_space_feature_type_and_source(backend: Any) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="open_space",
        name="Public Open Space",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="osm_open_space",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="OpenSpaceLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "OpenStreetMap",
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0",
            "citations": ["https://www.openstreetmap.org/copyright"],
        },
    )
    return ftype, source


_AOI = sg.box(_LON - 0.005, _LAT - 0.005, _LON + 0.03, _LAT + 0.03)
_AOI_WKB_HEX = shapely.wkb.dumps(_AOI).hex().upper()


def _make_region_upstream(backend: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    region_source = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="x",
        storage_type="vector",
        integration_role="region",
        loader="RegionLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    [region_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=region_source.id,
                ingestion_run_id=ingestion_run(backend),
                geometry_wkb_hex=_AOI_WKB_HEX,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=region_feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [region_feature]},
    )


def _make_osm_upstream(parquet_path: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch", "standardize", "to_curated"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        standardized_asset=StandardizedAsset(
            path=parquet_path,
            contract="vector_v1",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
    )


def _make_ctx(
    *,
    project_id: ProjectId,
    source_id: DataSourceId,
    work_root: Path,
    feature_type_id: str,
) -> LoaderContext:
    return LoaderContext(
        project_id=project_id,
        source_id=source_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=work_root / "raw",
        standardized_dir=work_root / "std",
        work_dir=work_root / "work",
        params=OpenSpaceLoaderParams(feature_type_id=feature_type_id).model_dump(),
        started_at=datetime.now(UTC),
    )


def _derive(backend: Any, project_id: ProjectId, tmp_path: Path) -> CuratedWriteBatch:
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=os_source.id,
        work_root=tmp_path,
        feature_type_id=str(os_ftype.id),
    )
    return OpenSpaceLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )


@pytest.mark.contract
def test_only_public_parks_become_aos_and_round_trip_through_backend(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    batch = _derive(backend, project_id, tmp_path)

    refs = {f.source_record_ref for f in batch.features}
    # way/1 + way/5 are the only public parks → 2 disjoint AOS.
    assert refs == {"open_space_way_1", "open_space_way_5"}, refs
    # Private (2), garden (3), water (4), school-park (6) → no public AOS.

    for f in batch.features:
        assert f.type_slug == "open_space"
        assert f.attributes_json["area_ha"] > 0
        assert f.attributes_json["num_osm_elements"] == 1
        # geometry round-trips and is valid lon/lat (EPSG:4326).
        geom = shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex))
        minx, miny, maxx, maxy = geom.bounds
        assert -180 <= minx <= 180 and -90 <= miny <= 90

    backend.apply_curated_write_batch(batch)
    rows = backend.feature.list_current_features(feature_type_slug="open_space")
    assert len(rows) == 2
    assert all(row.attributes_json["area_ha"] > 0 for row in rows)


@pytest.mark.contract
def test_bounded_reprojection_batches_preserve_open_space_output(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crossing multiple geometry batches must not change scientific output, and a
    second derive of the same source gives the same feature ids."""
    import ghsci.loaders.builtins.open_space as open_space_module

    backend, project_id = project_backend
    baseline = _derive(backend, project_id, tmp_path / "baseline")
    monkeypatch.setattr(open_space_module, "_GEOMETRY_BATCH_ROWS", 2)
    streamed = _derive(backend, project_id, tmp_path / "streamed")

    def canonical(batch: CuratedWriteBatch) -> dict[str, tuple[bytes, dict[str, Any]]]:
        return {
            feature.source_record_ref: (
                shapely.normalize(
                    shapely.wkb.loads(bytes.fromhex(feature.geometry_wkb_hex))
                ).wkb,
                feature.attributes_json,
            )
            for feature in batch.features
        }

    assert canonical(streamed) == canonical(baseline)
    assert {f.id for f in streamed.features} == {f.id for f in baseline.features}
    assert streamed.details_json["performance"]["counts"]["source_polygons"] > 2


def _parquet_without_parks(parquet_path: Path) -> None:
    from ghsci.storage.duckdb.spatial_session import spatial_session

    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    with spatial_session() as con:
        con.execute(
            "CREATE TABLE osm_features AS SELECT feature_id::VARCHAR AS feature_id, "
            "tags::MAP(VARCHAR, VARCHAR) AS tags, ST_GeomFromText(wkt) AS geometry "
            f"FROM (VALUES ('way/4', MAP(['natural'], ['water']), '{_box(4, 4)}')) "
            "AS t(feature_id, tags, wkt)"
        )
        con.execute(f"COPY osm_features TO '{parquet_path}' (FORMAT 'parquet')")


@pytest.mark.contract
def test_a_run_that_finds_no_open_space_retires_the_earlier_ones(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A batch retires the features it replaces, so an empty one retired none:
    the open spaces of an earlier OSM snapshot or study area stayed current, and
    the distances to open space were measured to them."""
    from ghsci.loaders import LoaderRunner, loader_registry
    from ghsci.storage.ids import RunId

    backend, project_id = project_backend
    ftype, source = _seed_open_space_feature_type_and_source(backend)
    region = _make_region_upstream(backend)
    params = OpenSpaceLoaderParams(feature_type_id=str(ftype.id)).model_dump(
        mode="json"
    )

    def apply(parquet: Path) -> LoaderRunResult:
        runner = LoaderRunner(
            project_backend=backend,
            project_id=project_id,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            phase_run_id=RunId(uuid4()),
            scratch_dir=tmp_path / "scratch",
            registry=loader_registry,
        )
        return runner.run_one(
            OpenSpaceLoader,
            results={"region": region, "osm": _make_osm_upstream(parquet)},
            sources={"open_space": source.id},
            params_by_role={"open_space": params},
        )["open_space"]

    _make_synthetic_parquet(tmp_path / "a" / "osm.parquet")
    apply(tmp_path / "a" / "osm.parquet")
    assert (
        len(backend.feature.list_current_features(feature_type_slug="open_space")) == 2
    )

    _parquet_without_parks(tmp_path / "b" / "osm.parquet")
    assert apply(tmp_path / "b" / "osm.parquet").batch.features == []
    assert backend.feature.list_current_features(feature_type_slug="open_space") == []
