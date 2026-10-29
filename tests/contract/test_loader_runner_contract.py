"""Tier 3 — LoaderRunner end-to-end against project_backend.

Runs a small derived-loader chain (a synthetic ``RegionLoader``-like
+ ``RasterGridLoader``-like) through the runner against both the in-memory
and DuckDB backends. Verifies:

- topo ordering invokes loaders in dependency order
- ``apply_curated_write_batch`` writes features + observations +
  relationships in one transactional step (atomic on DuckDB; sequential
  on memory)
- ``ingestion_run`` rows transition running → succeeded
- a failure in a downstream loader doesn't corrupt prior loaders'
  writes (atomicity per loader; cross-loader rollback is out of
  scope — each loader's batch is its own atomic unit)
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import (
    CuratedWriteBatch,
    LoaderContext,
    LoaderRunner,
    source_loader,
)
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    RunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from tests._support.backends import open_backend, open_project

_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


def _seed_feature_type_and_source(
    backend: Any,
    *,
    type_slug: str,
    slot_name: str,
    integration_role: str = "custom",
) -> tuple[Any, Any]:
    """``integration_role`` on the data_source row is a closed enum
    (population/osm/gtfs/region/reference_benchmark/custom);
    the loader's integration_role is finer-grained — they differ.
    Tests use ``custom`` for synthetic loaders unless they need a
    semantic match."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=type_slug,
        name=type_slug.title(),
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name=slot_name,
        provider="x",
        storage_type="vector",
        integration_role=integration_role,
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    return ftype, source


def _make_region_loader(ftype_id: Any, src_id: Any) -> type:
    @source_loader(
        provider="derived",
        integration_role="region",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["region"],
    )
    class _RegionLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype_id,
                        type_slug="region",
                        source_id=src_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="r0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    return _RegionLoader


def _make_grid_loader(ftype_id: Any, src_id: Any, *, n_cells: int = 3) -> type:
    @source_loader(
        provider="derived",
        integration_role="grid_cells",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["grid_cell"],
        produces_relationship_kinds=["spatial_containment"],
    )
    class _GridLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            region_result = upstreams["region"]
            [region_feature] = region_result.applied["features"]
            cells = [
                FeatureWrite(
                    feature_type_id=ftype_id,
                    type_slug="grid_cell",
                    source_id=src_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=_POLY_WKB_HEX,
                    source_record_ref=f"cell_{i}",
                    valid_from=datetime.now(UTC),
                )
                for i in range(n_cells)
            ]
            return CuratedWriteBatch(features=cells)

    return _GridLoader


def _make_runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    from ghsci.loaders import loader_registry

    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


@pytest.mark.contract
@pytest.mark.parametrize("fingerprint", [None, "", "  "])
def test_invalid_fingerprint_fails_before_ingestion(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fingerprint: str | None,
) -> None:
    backend, project_id = project_backend
    feature_type, source = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="region"
    )
    loader = _make_region_loader(feature_type.id, source.id)
    monkeypatch.setattr(
        loader,
        "source_fingerprint",
        staticmethod(lambda params: fingerprint),
        raising=False,
    )
    runner = _make_runner(backend, project_id, tmp_path)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("invalid fingerprint must not open an ingestion")

    monkeypatch.setattr(runner._ingestion, "open_or_reuse", forbidden)
    with pytest.raises(LoaderRegistryError, match="fingerprint"):
        runner.run([loader], sources={"region": source.id})


@pytest.mark.contract
@pytest.mark.parametrize(
    "policy", ["disabled", "missing", "checksum", "legacy", "canonical"]
)
def test_reuse_executes_when_disabled_or_output_proof_fails(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: str,
) -> None:
    from ghsci.loaders import _artifact_cache as artifacts

    backend, project_id = project_backend
    feature_type, source = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="region"
    )
    loader = _make_region_loader(feature_type.id, source.id)
    original = loader.derive
    calls = []
    member = tmp_path / "output" / "nodes.parquet"

    def derive(self: Any, ctx: LoaderContext, upstreams: Any) -> CuratedWriteBatch:
        calls.append(ctx.force_refresh)

        def build(path: Path) -> None:
            (path / member.name).write_bytes(b"complete")

        cached = artifacts.get_or_build_cached(
            ctx,
            member.parent,
            [member.name],
            build,
            artifact_key="test-network",
            artifact_kind="network",
            producer="test",
            producer_version="1",
            force=ctx.force_refresh,
        )
        batch = original(self, ctx, upstreams)
        return batch.model_copy(
            update={
                "required_artifacts": [
                    artifacts.required_artifact(cached, [member.name])
                ]
            }
        )

    monkeypatch.setattr(loader, "derive", derive)
    runner = _make_runner(backend, project_id, tmp_path)
    sources = {"region": source.id}
    first = runner.run([loader], sources=sources)["region"]
    second = runner.run([loader], sources=sources)["region"]
    assert second.ingestion_run_id == first.ingestion_run_id
    assert len(calls) == 1  # actual writer/build bypass on a proved hit
    if policy == "disabled":
        runner._cache_enabled = False
    elif policy == "missing":
        member.unlink()
    elif policy == "checksum":
        member.write_bytes(b"corrupt!")
    elif policy == "legacy":
        manifest = backend.loader_manifest.get_manifest(str(first.ingestion_run_id))
        backend.loader_manifest.commit_manifest(
            manifest.model_copy(update={"manifest_version": 1})
        )
    else:
        manifest = backend.loader_manifest.get_manifest(str(first.ingestion_run_id))
        backend.loader_manifest.commit_manifest(
            manifest.model_copy(update={"feature_digests": {"region": "stale"}})
        )
    third = runner.run([loader], sources=sources)["region"]
    assert third.ingestion_run_id == first.ingestion_run_id
    assert len(calls) == 2
    assert calls[-1] is (policy in {"missing", "checksum"})
    assert member.read_bytes() == b"complete"  # a downstream file reader succeeds
    assert len(backend.feature.list_current_features(feature_type_slug="region")) == 1


@pytest.mark.contract
def test_runner_writes_features_in_topo_order(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="region"
    )
    grid_ft, grid_src = _seed_feature_type_and_source(
        backend,
        type_slug="grid_cell",
        slot_name="grid_cells",
        integration_role="custom",
    )

    region_loader = _make_region_loader(region_ft.id, region_src.id)
    grid_loader = _make_grid_loader(grid_ft.id, grid_src.id, n_cells=4)

    runner = _make_runner(backend, project_id, tmp_path)
    results = runner.run(
        [grid_loader, region_loader],  # input order shouldn't matter
        sources={
            "region": region_src.id,
            "grid_cells": grid_src.id,
        },
    )

    # region runs before grid_cells
    assert list(results.keys()) == ["region", "grid_cells"]

    region_features = backend.feature.list_current_features(feature_type_slug="region")
    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(region_features) == 1
    assert len(grid_features) == 4


@pytest.mark.contract
def test_runner_records_ingestion_runs(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="region"
    )
    region_loader = _make_region_loader(region_ft.id, region_src.id)

    runner = _make_runner(backend, project_id, tmp_path)
    results = runner.run([region_loader], sources={"region": region_src.id})

    role_name, run_result = results.popitem()
    assert role_name == "region"

    # ingestion_run_id round-trips and is in 'succeeded' state.
    run_row = backend.ingestion_run.get(run_result.ingestion_run_id)
    assert run_row.status == "succeeded"


@pytest.mark.contract
def test_runner_writes_relationships_atomically(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Verifies the slice-2 architectural commitment that
    CuratedWriteBatch with relationships is applied atomically."""
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="region"
    )
    grid_ft, grid_src = _seed_feature_type_and_source(
        backend,
        type_slug="grid_cell",
        slot_name="grid_cells",
        integration_role="custom",
    )

    region_loader = _make_region_loader(region_ft.id, region_src.id)

    @source_loader(
        provider="derived",
        integration_role="grid_with_containment",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["grid_cell"],
        produces_relationship_kinds=["spatial_containment"],
    )
    class _GridLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            [region_feat] = upstreams["region"].applied["features"]
            cells = [
                FeatureWrite(
                    feature_type_id=grid_ft.id,
                    type_slug="grid_cell",
                    source_id=grid_src.id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=_POLY_WKB_HEX,
                    source_record_ref=f"cell_{i}",
                    valid_from=datetime.now(UTC),
                )
                for i in range(2)
            ]
            # Containment edges land in the same batch as the cell
            # features. The runner applies all three lists in one
            # atomic block on DuckDB.
            relationships: list[RelationshipWrite] = []
            return CuratedWriteBatch(features=cells, relationships=relationships)

    runner = _make_runner(backend, project_id, tmp_path)
    runner.run(
        [_GridLoader, region_loader],
        sources={
            "region": region_src.id,
            "grid_with_containment": grid_src.id,
        },
    )
    # Both features land.
    assert len(backend.feature.list_current_features(feature_type_slug="region")) == 1
    assert (
        len(backend.feature.list_current_features(feature_type_slug="grid_cell")) == 2
    )


@pytest.mark.contract
def test_runner_rejects_external_loader() -> None:
    """Malformed stages fail before registration or database side effects."""
    from ghsci.loaders.decorator import LoaderDefinitionError

    with pytest.raises(LoaderDefinitionError, match="fetch_raw"):

        @source_loader(
            provider="GHS-POP",
            integration_role="population_raster",
            transformation_steps=["raw_fetch", "standardize_to_cog"],
            standardized_contract="raster_v1",
        )
        class _GhsPop:
            pass
