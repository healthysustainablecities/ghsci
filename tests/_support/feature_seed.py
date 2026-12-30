"""Seeds for the layer contract and manifest tests: the types, one source, one run and a
few polygon features, written through the repositories."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import shapely
from shapely.affinity import translate

from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.storage.ids import DataSourceId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run

# A VALID unit-square polygon in EPSG:4326 — POLYGON((0 0,1 0,1 1,0 1,0 0)).
# (The shared fixture constant elsewhere is a self-crossing ring that
# ST_AsMVTGeom rejects; MVT validates rings, so this layer suite needs a
# geometrically valid polygon.)
POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"

_L_SHAPE = shapely.Polygon(
    [(0, 50), (0.1, 50), (0.1, 50.02), (0.02, 50.02), (0.02, 50.1), (0, 50.1)]
)
#: A region on the edge of two UTM zones: its own centroid is in zone 30, that of its
#: 1,600 m buffer in zone 31.
ZONE_EDGE_REGION = translate(_L_SHAPE, xoff=-_L_SHAPE.centroid.x - 0.0002)


def register_type(backend: Any, *, slug: str) -> FeatureTypeId:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=slug,
        name=slug.replace("_", " ").title(),
        geometry_family="polygon",
    )
    return ftype.id


def seed_source(backend: Any, **fields: Any) -> Any:
    """A source row registered on ``backend``: a vector source at version ``v1``
    with a placeholder credit, unless ``fields`` say otherwise."""
    credit = {
        "title": "x",
        "attribution": "x",
        "license": "CC0-1.0",
        "citations": ["x"],
    }
    return backend.source_catalog.register_or_get_source(
        **{"storage_type": "vector", "upstream_version": "v1", "citation": credit}
        | fields
    )


def register_source(backend: Any, *, slot: str, role: str) -> DataSourceId:
    credit = {
        "title": "Test",
        "attribution": "Test",
        "license": "CC0-1.0",
        "citations": ["Test"],
    }
    source = seed_source(
        backend,
        slot_name=slot,
        provider="custom",
        integration_role=role,
        loader="region",
        citation=credit,
    )
    return source.id


def feature_write(
    *,
    ftype_id: FeatureTypeId,
    slug: str,
    src_id: DataSourceId,
    ref: str,
    run_id: Any,
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug=slug,
        source_id=src_id,
        ingestion_run_id=run_id,
        geometry_wkb_hex=POLY_WKB_HEX,
        source_record_ref=ref,
        attributes_json=(
            {"row": 0, "col": int(ref.removeprefix("cell_"))}
            if slug == "grid_cell"
            else {}
        ),
        valid_from=datetime.now(UTC),
    )


def seed_region_and_cells(backend: Any) -> None:
    """One region feature + two grid_cell features."""
    region_ft = register_type(backend, slug="region")
    grid_ft = register_type(backend, slug="grid_cell")
    region_src = register_source(backend, slot="region", role="region")
    grid_src = register_source(backend, slot="population", role="population")
    # A REAL ingestion run: feature.ingestion_run_id is a foreign key under a
    # shared schema, unenforced on DuckDB only for want of cross-schema keys.
    run = ingestion_run(backend)
    backend.feature.bulk_insert_features(
        [
            feature_write(
                ftype_id=region_ft,
                slug="region",
                src_id=region_src,
                ref="region_1",
                run_id=run,
            ),
            feature_write(
                ftype_id=grid_ft,
                slug="grid_cell",
                src_id=grid_src,
                ref="cell_1",
                run_id=run,
            ),
            feature_write(
                ftype_id=grid_ft,
                slug="grid_cell",
                src_id=grid_src,
                ref="cell_2",
                run_id=run,
            ),
        ]
    )


def seed_raster_layer(backend: Any, *, slug: str, facts: dict[str, Any]) -> None:
    feature_type = register_type(backend, slug=slug)
    source = register_source(backend, slot=slug, role="custom")
    write = feature_write(
        ftype_id=feature_type,
        slug=slug,
        src_id=source,
        ref=slug,
        run_id=ingestion_run(backend),
    )
    backend.feature.bulk_insert_features(
        [write.model_copy(update={"attributes_json": facts})]
    )


def make_region_upstream(backend: Any, aoi_wkb_hex: str) -> LoaderRunResult:
    """What RegionLoader leaves for the loaders after it: one stored ``project_region``
    polygon and the run result that carries it."""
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
                geometry_wkb_hex=aoi_wkb_hex,
                source_record_ref="project_region",
                attributes_json={
                    "metric_crs": resolve_metric_crs(
                        shapely.from_wkb(bytes.fromhex(aoi_wkb_hex)), None
                    )
                },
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
