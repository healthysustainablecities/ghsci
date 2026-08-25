"""Shared seams for the FeatureRelationship contract test.

Consolidates the feature-seeding + containment-write helpers the relationship
contract test grew locally, so they live in one place (and the contract test
exercises only the public ``FeatureRelationshipRepository`` surface).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from tests._support.backends import ingestion_run

# A unit-square polygon (EPSG:4326) — geometry content is irrelevant to the
# relationship/closure logic under test; only feature identity matters.
POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"

_CITATION = {
    "title": "x",
    "attribution": "x",
    "license": "x",
    "citations": ["x"],
}


def seed_group(
    backend: Any, handles: Sequence[str], *, type_slug: str
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    """Insert one feature per ``handle`` under a per-slug ``feature_type`` and a
    shared source; return ids in handle order plus the (ftype, source, run)
    context (needed to re-apply/orphan that group later)."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=type_slug,
        name=type_slug,
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION,
    )
    # A REAL ingestion run: feature.ingestion_run_id is a foreign key under a
    # shared schema, unenforced on DuckDB only because it has no cross-schema
    # foreign keys.
    run = ingestion_run(backend)
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug=type_slug,
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=POLY_WKB_HEX,
                source_record_ref=h,
                valid_from=datetime.now(UTC),
            )
            for h in handles
        ]
    )
    return [r.id for r in rows], ftype.id, source.id, run


def seed_features(
    backend: Any, *, count: int = 4, type_slug: str = "grid_cell"
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    """Back-compat shim for the contract test: seed ``count`` ``f_<i>`` features."""
    return seed_group(backend, [f"f_{i}" for i in range(count)], type_slug=type_slug)


def containment(
    parent: FeatureId, child: FeatureId, *, run_id: IngestionRunId
) -> RelationshipWrite:
    return RelationshipWrite(
        parent_feature_id=parent,
        child_feature_id=child,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run_id,
        valid_from=datetime.now(UTC),
    )
