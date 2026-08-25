"""Tier 3 — contract tests for the four simple per-project ports.

Parametrized over the registered storage backends per ``15_TESTING.md``. The
fixture yields a fresh project backend on each test so state is
isolated.

Ports covered:
    * DatasetPresetRepository — read-only over the in-process registry.
    * SourceCatalogRepository — register_or_get_source / get / list /
      update_provenance with (slot_name, upstream_version) uniqueness.
    * FileAssetRepository — register / get / list_by_run; idempotent on
      ``storage_uri``.
    * FeatureTypeRepository — upsert / get_by_slug / list; idempotent
      on ``type_slug``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    DataSourceId,
    FileAssetId,
)
from tests._support.backends import open_backend, open_project


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        fixture = open_project(b)
        # Tests reach the snapshot id through the handle rather than a second
        # fixture: only one of them needs it, and threading a tuple through
        # nineteen signatures to serve that one would be worse.
        fixture.backend.contract_snapshot_id = fixture.snapshot_id
        yield fixture.backend


# ---- DatasetPresetRepository ----


@pytest.mark.contract
def test_dataset_preset_get(project_backend: Any) -> None:
    row = project_backend.dataset_preset.get("ghs_pop_2023a")
    assert row.id == "ghs_pop_2023a"
    assert row.loader == "raster_grid_loader"


@pytest.mark.contract
def test_dataset_preset_unknown_id_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.dataset_preset.get("not_a_real_preset")


@pytest.mark.contract
def test_dataset_preset_list_filterable_by_loader(project_backend: Any) -> None:
    rows = project_backend.dataset_preset.list(loader="raster_grid_loader")
    assert all(r.loader == "raster_grid_loader" for r in rows)
    assert any(r.id == "ghs_pop_2023a" for r in rows)


# ---- SourceCatalogRepository ----


_VALID_CITATION = {
    "title": "GHS-POP",
    "attribution": "© JRC",
    "license": "CC-BY-4.0",
    "citations": ["Schiavina et al., 2023"],
}


def _register(
    repo: Any,
    *,
    slot_name: str = "population",
    upstream_version: str | None = "v1",
    **overrides: Any,
) -> Any:
    return repo.register_or_get_source(
        slot_name=slot_name,
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version=upstream_version,
        preset_id=None,
        citation=_VALID_CITATION,
        **overrides,
    )


@pytest.mark.contract
def test_source_register_and_get(project_backend: Any) -> None:
    row = _register(project_backend.source_catalog)
    fetched = project_backend.source_catalog.get(row.id)
    assert fetched.id == row.id
    assert fetched.slot_name == "population"


@pytest.mark.contract
def test_source_register_idempotent_on_slot_and_version(
    project_backend: Any,
) -> None:
    a = _register(project_backend.source_catalog)
    b = _register(project_backend.source_catalog)
    assert a.id == b.id


@pytest.mark.contract
def test_source_register_distinct_versions_distinct_rows(
    project_backend: Any,
) -> None:
    a = _register(project_backend.source_catalog, upstream_version="v1")
    b = _register(project_backend.source_catalog, upstream_version="v2")
    assert a.id != b.id


@pytest.mark.contract
def test_source_register_multi_instance_distinct_slots(
    project_backend: Any,
) -> None:
    """Multi-instance loaders pass distinct slot_names (gtfs.0, gtfs.1)."""
    a = _register(project_backend.source_catalog, slot_name="gtfs.0")
    b = _register(project_backend.source_catalog, slot_name="gtfs.1")
    assert a.id != b.id


@pytest.mark.contract
def test_source_register_rejects_missing_citation_fields(
    project_backend: Any,
) -> None:
    with pytest.raises(PreconditionFailedError):
        project_backend.source_catalog.register_or_get_source(
            slot_name="population",
            provider="GHS-POP",
            storage_type="raster",
            integration_role="population",
            loader="raster_grid_loader",
            upstream_version="v1",
            preset_id=None,
            citation={"title": "x"},  # missing attribution + license
        )


@pytest.mark.contract
def test_source_get_unknown_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.source_catalog.get(DataSourceId(uuid4()))


@pytest.mark.contract
def test_source_update_provenance(project_backend: Any) -> None:
    row = _register(project_backend.source_catalog)
    updated = project_backend.source_catalog.update_provenance(
        row.id,
        retrieved_at=datetime.now(UTC),
        storage_uri="file:///tmp/pop.tif",
    )
    assert updated.retrieved_at is not None
    assert updated.storage_uri == "file:///tmp/pop.tif"


@pytest.mark.contract
def test_source_list_returns_all(project_backend: Any) -> None:
    _register(project_backend.source_catalog, slot_name="gtfs.0")
    _register(project_backend.source_catalog, slot_name="gtfs.1")
    rows = project_backend.source_catalog.list()
    slot_names = {r.slot_name for r in rows}
    assert {"gtfs.0", "gtfs.1"} <= slot_names


def _ingestion_run(project_backend: Any) -> Any:
    """An ingestion run to hang assets off, created through the port."""
    source = project_backend.source_catalog.register_or_get_source(
        slot_name=f"assets-{uuid4().hex[:8]}",
        provider="test",
        storage_type="vector",
        integration_role="custom",
        loader="test_loader",
        upstream_version="v1",
        citation={"title": "T", "attribution": "A", "license": "L"},
    )
    return project_backend.ingestion_run.start_ingestion_run(
        source_id=source.id,
        orchestrator="test",
        phase_run_id=uuid4(),
        transformation_step="standardize",
        code_version="ghsci/0.1.0",
        idempotency_key=f"key-{uuid4().hex[:8]}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=project_backend.contract_snapshot_id,
    ).id


# ---- FileAssetRepository ----


@pytest.mark.contract
def test_file_asset_register_and_get(project_backend: Any) -> None:
    row = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="standardized",
        storage_uri="file:///tmp/x.cog",
        format="cog",
    )
    assert project_backend.file_asset.get(row.id).storage_uri == "file:///tmp/x.cog"


@pytest.mark.contract
def test_file_asset_register_idempotent_on_uri(project_backend: Any) -> None:
    a = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="standardized",
        storage_uri="file:///tmp/y.cog",
        format="cog",
    )
    b = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="standardized",
        storage_uri="file:///tmp/y.cog",
        format="cog",
    )
    assert a.id == b.id


@pytest.mark.contract
def test_file_asset_get_unknown_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.file_asset.get(FileAssetId(uuid4()))


@pytest.mark.contract
def test_file_asset_list_by_run(project_backend: Any) -> None:
    # A REAL ingestion run, not a bare uuid. The bare uuid worked on DuckDB
    # because nothing enforced the reference; the Postgres schema makes
    # file_asset.ingestion_run_id a foreign key, so an asset attached to a run
    # that does not exist is refused — and it was only ever unreachable from
    # list_by_run's own caller, which starts from a run it just created.
    run_id = _ingestion_run(project_backend)
    a = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=run_id,
        zone="raw",
        storage_uri="file:///tmp/raw1.tif",
        format="tif",
    )
    b = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=run_id,
        zone="standardized",
        storage_uri="file:///tmp/std1.cog",
        format="cog",
    )
    project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=_ingestion_run(project_backend),  # different run
        zone="raw",
        storage_uri="file:///tmp/other.tif",
        format="tif",
    )
    listed = project_backend.file_asset.list_by_run(run_id)
    ids = {r.id for r in listed}
    assert ids == {a.id, b.id}


@pytest.mark.contract
def test_file_asset_list_assets_zone_filter_newest_first(project_backend: Any) -> None:
    """``list_assets`` is the Data-page read: project-wide, newest-first,
    optionally filtered to one zone."""
    raw1 = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="raw",
        storage_uri="file:///tmp/inv_raw1.tif",
        format="tif",
    )
    std = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="standardized",
        storage_uri="file:///tmp/inv_std.cog",
        format="cog",
    )
    raw2 = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="raw",
        storage_uri="file:///tmp/inv_raw2.zip",
        format="gtfs.zip",
    )

    everything = project_backend.file_asset.list_assets()
    assert {r.id for r in everything} >= {raw1.id, std.id, raw2.id}
    created = [r.created_at for r in everything]
    assert created == sorted(created, reverse=True)

    raw_only = project_backend.file_asset.list_assets(zone="raw")
    raw_ids = {r.id for r in raw_only}
    assert {raw1.id, raw2.id} <= raw_ids
    assert std.id not in raw_ids


# ---- FeatureTypeRepository ----


@pytest.mark.contract
def test_feature_type_upsert_creates_and_idempotent(project_backend: Any) -> None:
    a = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid",
        geometry_family="polygon",
    )
    b = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid (renamed)",  # name changed; row updated, id stable
        geometry_family="polygon",
    )
    assert a.id == b.id
    assert b.name == "Grid (renamed)"


@pytest.mark.contract
def test_feature_type_get_unknown_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.feature_type.get_by_slug("does_not_exist")


@pytest.mark.contract
def test_feature_type_list_orders_by_slug(project_backend: Any) -> None:
    project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid", geometry_family="polygon"
    )
    slugs = [r.type_slug for r in project_backend.feature_type.list()]
    assert slugs == sorted(slugs)
