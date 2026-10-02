"""At most one current grid cell per logical cell.

A cell's row id names one temporal version; its ``cell_key`` names the logical
cell. Two sources each keeping a current copy of the same lattice would count
the same people twice, so a second current copy of a key is refused (an index
in the Postgres edition, a check inside the apply in the embedded one).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely

from ghsci.loaders.columnar import ColumnarCuratedBatch, ColumnarFeatures
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import FeatureId
from tests._support.backends import ingestion_run, open_backend, open_project

_WKB = bytes(shapely.to_wkb(shapely.box(0, 0, 1, 1), hex=False))


def _source(backend: Any, slot: str) -> Any:
    return backend.source_catalog.register_or_get_source(
        slot_name=slot,
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="contract",
        upstream_version="v1",
        preset_id=None,
        citation={"title": "T", "attribution": "A", "license": "CC0-1.0"},
    )


def _cells(
    feature_type: Any, source: Any, run: Any, keys: list[str], marker: str = ""
) -> ColumnarCuratedBatch:
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[FeatureId(uuid4()) for _ in keys],
            geometry_wkb=[_WKB] * len(keys),
            source_record_ref=[f"g{k}" for k in keys],
            attributes_json=[{"cell_key": k, "marker": marker} for k in keys],
            feature_type_id=feature_type.id,
            type_slug="grid_cell",
            source_id=source.id,
            ingestion_run_id=run,
            valid_from=datetime.now(UTC),
        )
    )


def test_a_second_current_copy_of_a_cell_is_refused(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path / "cells") as b:
        backend = open_project(b).backend
        cell = backend.feature_type.upsert_feature_type(
            type_slug="grid_cell", name="Grid cell", geometry_family="polygon"
        )
        first, second = _source(backend, "grid_a"), _source(backend, "grid_b")
        backend.apply_curated_write_batch(
            _cells(cell, first, ingestion_run(backend), ["g1:0:0", "g1:0:1"])
        )

        # Re-issuing a cell within its own source (new content, new id) retires
        # the old version first, so it is never a second current copy.
        backend.apply_curated_write_batch(
            _cells(cell, first, ingestion_run(backend), ["g1:0:0", "g1:0:1"], "v2")
        )

        with pytest.raises(PreconditionFailedError):
            backend.apply_curated_write_batch(
                _cells(cell, second, ingestion_run(backend), ["g1:0:1"])
            )
        current = backend.feature.list_current_features(feature_type_slug="grid_cell")
        assert sorted(f.attributes_json["cell_key"] for f in current) == [
            "g1:0:0",
            "g1:0:1",
        ]
        assert {str(f.source_id) for f in current} == {str(first.id)}
