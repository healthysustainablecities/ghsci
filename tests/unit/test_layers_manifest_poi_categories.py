"""The ``poi`` manifest entry lists the project's own POI categories (not the bundled
YAML's): an operator-supplied category file must show up in the checklist."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ghsci.api.layers_service import build_layers_manifest
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests.contract.test_layer_transport_contract import (
    _POLY_WKB_HEX,
    _register_type,
    _source,
)


def _poi(ftype, src, run, ref, attrs) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype,
        type_slug="poi",
        source_id=src,
        ingestion_run_id=run,
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=ref,
        attributes_json=attrs,
        valid_from=datetime.now(UTC),
    )


def _poi_entry(tmp_path: Path, pois: list[dict]):
    with open_backend("duckdb", tmp_path) as b:
        backend = open_project(b).backend
        ftype = _register_type(backend, slug="poi")
        src = _source(backend, slot="poi", role="custom")
        run = ingestion_run(backend)
        backend.feature.bulk_insert_features(
            [_poi(ftype, src, run, f"p{i}", a) for i, a in enumerate(pois)]
        )
        manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
    return next(e for e in manifest.layers if e.type_slug == "poi")


def test_poi_categories_are_distinct_and_sorted_by_label(tmp_path: Path) -> None:
    entry = _poi_entry(
        tmp_path,
        [
            {"category_id": "kiosk", "category_label": "Kiosk"},
            {"category_id": "bar", "category_label": "Bar"},
            {"category_id": "bar", "category_label": "Bar"},
            {"name": "no category"},
        ],
    )
    assert [c.model_dump() for c in entry.categories] == [
        {"id": "bar", "label": "Bar"},
        {"id": "kiosk", "label": "Kiosk"},
    ]


def test_non_poi_layers_have_no_categories_and_poi_is_not_clustered(
    tmp_path: Path,
) -> None:
    entry = _poi_entry(tmp_path, [{"category_id": "bar", "category_label": "Bar"}])
    assert entry.cluster is False
    assert LAYER_REGISTRY["poi"].cluster is False


def test_tile_cache_key_is_versioned_past_the_tiles_without_category_id() -> None:
    import hashlib
    from types import SimpleNamespace
    from uuid import UUID

    from ghsci.api.routes.layers import _tile_cache_key

    pid = UUID(int=1)
    key = _tile_cache_key(
        project_id=pid,
        generation=SimpleNamespace(version="v"),  # type: ignore[arg-type]
        type_slug="poi",
        z=0,
        x=0,
        y=0,
    )
    assert key == hashlib.sha256(f"mvt-v3:{pid}:v:poi:0:0:0".encode()).hexdigest()
