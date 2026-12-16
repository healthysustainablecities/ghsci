"""A small grid with a lattice, and layers on it (ADR 0028)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import numpy as np
import shapely

from ghsci.indicators import indicator_registry
from ghsci.indicators.idl import ObservationInput
from ghsci.loaders.columnar import ColumnarCuratedBatch, ColumnarFeatures
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.spatial.lattice import Lattice
from ghsci.storage.grid_layers import GridLayerWrite
from ghsci.storage.ids import ConfigSnapshotId, FeatureId, new_row_id
from ghsci.testing.synthetic import Scale, seed_synthetic_city
from tests._support.backends import ingestion_run

LATTICE = Lattice("EPSG:3035", (100.0, 0.0, 4_500_000.0, 0.0, -100.0, 2_100_000.0))


def grid_source(backend: Any) -> Any:
    return backend.source_catalog.register_or_get_source(
        slot_name="grid-fixture",
        provider="contract",
        storage_type="raster",
        integration_role="custom",
        loader="contract_loader",
        upstream_version="v1",
        citation={"title": "T", "attribution": "A", "license": "L"},
    )


def grid_batch(
    backend: Any,
    cells: Mapping[str, tuple[int, int]],
    lattice: Lattice | None = LATTICE,
) -> ColumnarCuratedBatch:
    """The batch a grid loader writes: each square by name, row and column."""
    squares = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid cell", geometry_family="polygon"
    )
    details = {}
    if lattice is not None:
        details["lattice"] = {
            "crs": lattice.crs,
            "transform": list(lattice.transform),
        }
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[FeatureId(new_row_id()) for _ in cells],
            geometry_wkb=[
                shapely.to_wkb(shapely.box(c, -r, c + 1, 1 - r))
                for r, c in cells.values()
            ],
            source_record_ref=list(cells),
            attributes_json=[{"row": r, "col": c} for r, c in cells.values()],
            feature_type_id=squares.id,
            type_slug="grid_cell",
            source_id=grid_source(backend).id,
            ingestion_run_id=ingestion_run(backend),
            valid_from=datetime.now(UTC),
        ),
        details_json=details,
    )


def write_grid(
    backend: Any, cells: Mapping[str, tuple[int, int]]
) -> dict[str, FeatureId]:
    """Make ``cells`` (name to row and column) the project's grid."""
    backend.apply_curated_write_batch(grid_batch(backend, cells))
    return {
        square.source_record_ref: square.id
        for square in backend.feature.list_current_features(
            feature_type_slug="grid_cell"
        )
    }


def layer_write(
    backend: Any, key: str, values: Mapping[FeatureId, float | None]
) -> GridLayerWrite:
    return GridLayerWrite(
        attribute_key=key,
        unit="u",
        lineage_json={"method": "contract"},
        source_id=grid_source(backend).id,
        ingestion_run_id=ingestion_run(backend),
        feature_ids=list(values),
        values=np.array([math.nan if v is None else v for v in values.values()]),
    )


def write_layer(
    backend: Any, key: str, values: Mapping[FeatureId, float | None]
) -> None:
    """Store ``values`` as the layer ``key``; ``None`` is a null."""
    backend.grid_layers.put(layer_write(backend, key, values))


def seed_city_with_layers(
    backend: Any, *, scale: Scale, config_snapshot_id: ConfigSnapshotId
) -> dict[str, int | str]:
    """The synthetic city, ready for the whole catalog: every layer the catalog reads is
    stored. All but the population are null: the city has no heat or greenness values,
    and a layer that is not stored fails its indicators."""
    counts = seed_synthetic_city(
        backend, scale=scale, config_snapshot_id=config_snapshot_id
    )
    squares = backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    keys = {
        i.attribute_key
        for spec in indicator_registry.all_specs()
        for i in spec.inputs.values()
        if isinstance(i, ObservationInput) and i.feature_type_slug == "grid_cell"
    } - {"population_total"}
    for key in sorted(keys):
        write_layer(backend, key, dict.fromkeys(squares))
    return counts


def batch_values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], float | None]:
    """Every number ``batch`` writes, by feature and key: its rows and its layers."""
    layers = {
        (fid, layer.attribute_key): None if math.isnan(value) else float(value)
        for layer in batch.grid_layers
        for fid, value in zip(layer.feature_ids, layer.values, strict=True)
    }
    return layers | {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }


def grid_rows(
    batch: ColumnarCuratedBatch,
) -> tuple[list[Any], list[float | None], list[Any]]:
    """A grid batch's squares, the value of each (``None`` is a null) and its edges."""
    rows = batch.materialize()
    [layer] = batch.grid_layers
    assert list(layer.feature_ids) == [f.id for f in rows.features]
    values = [None if math.isnan(v) else v for v in layer.values.tolist()]
    return rows.features, values, rows.relationships
