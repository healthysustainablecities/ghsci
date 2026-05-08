"""Tier 3 — OpenSpaceLoader end-to-end against project_backend.

Synthesizes a tiny QuackOSM-shaped GeoParquet via DuckDB-spatial,
exercises OpenSpaceLoader.derive() end-to-end on both backends, and
asserts the two packaged YAMLs (v2 + legacy_v0) BOTH produce sane
output on the same input — the bit-exact-replication contract."""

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
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, StandardizedAsset
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path / "data"),
                    "global_db_path": str(tmp_path / "data" / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "data" / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


def _make_synthetic_parquet(parquet_path: Path) -> None:
    """A few OSM polygons covering the typical cascade paths:

    - way/1: leisure=park, no exclusionary tags → should pass cascade
    - way/2: leisure=park, access=private → hard_exclusion drops it
    - way/3: leisure=garden → matches inclusion but downgrades pub_access
    - way/4: natural=water → not a park (used for water_subtraction)
    - way/5: a public park overlapping the lake (for water_subtraction)
    - way/6: leisure=park, amenity=school → public_access_cascade drops to XA
    """
    from ghsci.storage.duckdb.spatial_session import spatial_session

    with spatial_session() as con:
        con.execute(
            """
            CREATE TABLE osm_features AS
            SELECT
                feature_id::VARCHAR AS feature_id,
                tags::MAP(VARCHAR, VARCHAR) AS tags,
                ST_GeomFromText(wkt) AS geometry
            FROM (VALUES
                ('way/1', MAP(['leisure', 'name'], ['park', 'Central Park']),
                 'POLYGON ((0.001 0.001, 0.002 0.001, 0.002 0.002, 0.001 0.002, 0.001 0.001))'),
                ('way/2', MAP(['leisure', 'access'], ['park', 'private']),
                 'POLYGON ((0.003 0.003, 0.004 0.003, 0.004 0.004, 0.003 0.004, 0.003 0.003))'),
                ('way/3', MAP(['leisure'], ['garden']),
                 'POLYGON ((0.005 0.005, 0.006 0.005, 0.006 0.006, 0.005 0.006, 0.005 0.005))'),
                ('way/4', MAP(['natural'], ['water']),
                 'POLYGON ((0.007 0.0070, 0.0080 0.0070, 0.0080 0.0080, 0.007 0.0080, 0.007 0.0070))'),
                ('way/5', MAP(['leisure', 'name'], ['park', 'East Park']),
                 'POLYGON ((0.011 0.011, 0.012 0.011, 0.012 0.012, 0.011 0.012, 0.011 0.011))'),
                ('way/6', MAP(['leisure', 'amenity'], ['park', 'school']),
                 'POLYGON ((0.009 0.009, 0.0095 0.009, 0.0095 0.0095, 0.009 0.0095, 0.009 0.009))')
            ) AS t(feature_id, tags, wkt)
            """
        )
        con.execute(f"COPY osm_features TO '{parquet_path}' (FORMAT 'parquet')")


def _seed_open_space_feature_type_and_source(
    backend: Any,
) -> tuple[Any, Any]:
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


_AOI = sg.box(0.0, 0.0, 0.02, 0.02)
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
        integration_role="urban_region",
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
                ingestion_run_id=IngestionRunId(uuid4()),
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
    base_taxonomy: str,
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
        params=OpenSpaceLoaderParams(
            feature_type_id=feature_type_id,
            base_taxonomy=base_taxonomy,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------
# v2 path.
# ---------------------------------------------------------------------


@pytest.mark.contract
def test_open_space_loader_v2_emits_expected_kinds_and_pub_access(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=os_source.id,
        work_root=tmp_path,
        base_taxonomy="v2",
        feature_type_id=str(os_ftype.id),
    )
    batch = OpenSpaceLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )

    # Ways 1, 3, 5, 6 match `inclusion` (leisure=*); way/2 trips
    # hard_exclusion (access=private); way/4 fails inclusion entirely
    # (no leisure/beach/place=square/highway=pedestrian).
    # Each surviving candidate emits one feature under the
    # `public_park_or_garden` kind (the only v2 kind ACTIVE).
    by_element = {f.attributes_json["osm_element_id"]: f for f in batch.features}
    assert "1" in by_element  # leisure=park, public
    assert "2" not in by_element  # access=private dropped
    assert "3" in by_element  # leisure=garden (kept; v2 garden=>RA)
    assert "4" not in by_element  # natural=water (no leisure tag)
    assert "5" in by_element
    assert "6" in by_element  # leisure=park, but amenity=school

    # pub_access classification:
    # - way/1 leisure=park, no school/golf/etc → OA
    # - way/3 leisure=garden → RA via the restricted_access cascade
    # - way/6 leisure=park + amenity=school → XA
    assert by_element["1"].attributes_json["pub_access"] == "OA"
    assert by_element["3"].attributes_json["pub_access"] == "RA"
    assert by_element["6"].attributes_json["pub_access"] == "XA"

    # function field is set from the kind id (or override).
    assert by_element["1"].attributes_json["function"] == "public_park_or_garden"

    # area_ha is computed (v2 attrs-before-cluster ordering).
    assert "area_ha" in by_element["1"].attributes_json
    assert by_element["1"].attributes_json["area_ha"] > 0


@pytest.mark.contract
def test_open_space_loader_v2_round_trips_through_backend(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=os_source.id,
        work_root=tmp_path,
        base_taxonomy="v2",
        feature_type_id=str(os_ftype.id),
    )
    batch = OpenSpaceLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    backend.apply_curated_write_batch(batch)

    rows = backend.feature.list_current_features(feature_type_slug="open_space")
    assert len(rows) >= 1
    # Each curated row has the function + pub_access fields.
    for row in rows:
        assert row.attributes_json["function"] == "public_park_or_garden"
        assert row.attributes_json["pub_access"] in {"OA", "RA", "XA", "UK"}


# ---------------------------------------------------------------------
# Legacy path (bit-exact v0 replication).
# ---------------------------------------------------------------------


@pytest.mark.contract
def test_open_space_loader_legacy_replicates_v0_aos_kind(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Legacy mode emits the single anonymous v0 ``aos`` kind, mapped
    via function_override to ``public_park_or_garden`` so the curated
    rows are still v2-shape."""
    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=os_source.id,
        work_root=tmp_path,
        base_taxonomy="legacy_v0",
        feature_type_id=str(os_ftype.id),
    )
    batch = OpenSpaceLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    # All emitted features carry kind_id=aos AND function=public_park_or_garden.
    for f in batch.features:
        assert f.attributes_json["kind_id"] == "aos"
        assert f.attributes_json["function"] == "public_park_or_garden"

    # Legacy is binary OA/XA — no RA values in legacy output.
    pub_accesses = {f.attributes_json["pub_access"] for f in batch.features}
    assert "RA" not in pub_accesses


@pytest.mark.contract
def test_open_space_loader_legacy_school_park_classified_xa(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The way/6 fixture has leisure=park + amenity=school. Both v2
    and legacy must classify it as NOT publicly accessible (the
    legacy NOT-IN cascade includes amenity=school)."""
    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=os_source.id,
        work_root=tmp_path,
        base_taxonomy="legacy_v0",
        feature_type_id=str(os_ftype.id),
    )
    batch = OpenSpaceLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    school_park = next(
        (f for f in batch.features if f.attributes_json["osm_element_id"] == "6"),
        None,
    )
    assert school_park is not None
    assert school_park.attributes_json["pub_access"] == "XA"


@pytest.mark.contract
def test_v2_and_legacy_both_drop_private_park(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """way/2 has access=private — the hard_exclusion cascade
    drops it in BOTH v2 and legacy modes (same tag list)."""
    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_parquet(parquet_path)
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    os_ftype, os_source = _seed_open_space_feature_type_and_source(backend)

    for taxonomy in ("v2", "legacy_v0"):
        ctx = _make_ctx(
            project_id=project_id,
            source_id=os_source.id,
            work_root=tmp_path / taxonomy,
            base_taxonomy=taxonomy,
            feature_type_id=str(os_ftype.id),
        )
        batch = OpenSpaceLoader().derive(
            ctx, {"region": region_upstream, "osm": osm_upstream}
        )
        ids = {f.attributes_json["osm_element_id"] for f in batch.features}
        assert "2" not in ids, (
            f"taxonomy={taxonomy!r} did not drop access=private way/2"
        )
