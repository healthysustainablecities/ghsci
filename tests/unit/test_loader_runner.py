"""Tier 2 — LoaderRunner unit tests (DuckDB backend).

Covers two runner contracts that the Tier-3 contract suite
(``tests/contract/test_loader_runner_contract.py``) doesn't reach:

- params returned by a loader's ``resolve_runtime_params`` hook are
  RE-validated against the spec's ``parameters_model`` — an
  injected-key typo fails loud instead of passing through silently;
- a loader whose ``expectation_set`` cannot be constructed with no
  arguments is surfaced as a ``LoaderDefinitionError`` (loader bug),
  not an opaque construction traceback.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ghsci.loaders import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    LoaderRunner,
    source_loader,
)
from ghsci.loaders._ingestion import loader_code_version
from ghsci.loaders.decorator import LoaderDefinitionError
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend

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
def project_backend(tmp_path: Path) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as _db:
        yield _db.open_project_backend(project_id), project_id


def _seed_feature_type_and_source(
    backend: Any, *, type_slug: str, slot_name: str
) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=type_slug,
        name=type_slug.title(),
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name=slot_name,
        provider="x",
        storage_type="vector",
        integration_role="custom",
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


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")

    threshold: int = 1


def _make_runtime_params_loader(
    ftype_id: Any, src_id: Any, injected: dict[str, Any]
) -> tuple[type, dict[str, Any]]:
    """A derived loader whose ``resolve_runtime_params`` merges
    ``injected`` into its params. ``seen`` captures the ctx.params
    the derive step actually received."""
    seen: dict[str, Any] = {}

    @source_loader(
        provider="derived",
        integration_role="runtime_params",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
        parameters=_Params,
    )
    class _Loader:
        @classmethod
        def resolve_runtime_params(
            cls,
            params: dict[str, Any],
            upstreams: dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> dict[str, Any]:
            return {**params, **injected}

        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            seen.update(ctx.params)
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype_id,
                        type_slug="thing",
                        source_id=src_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    return _Loader, seen


def test_runner_revalidates_params_after_resolve_runtime_params(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """An injected-key typo from resolve_runtime_params must fail
    loud at the runner's re-validation, not pass through silently."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="runtime_params"
    )
    loader, seen = _make_runtime_params_loader(
        ftype.id,
        src.id,
        injected={"threshhold": 5},  # typo'd key
    )
    runner = _make_runner(backend, project_id, tmp_path)

    with pytest.raises(LoaderRegistryError, match="params failed validation"):
        runner.run([loader], sources={"runtime_params": src.id})

    # The loader's derive never ran — validation failed first.
    assert seen == {}


def test_runner_passes_valid_runtime_params_to_derive(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A correctly-injected key survives re-validation and reaches
    the loader's ctx.params."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="runtime_params"
    )
    loader, seen = _make_runtime_params_loader(
        ftype.id, src.id, injected={"threshold": 7}
    )
    runner = _make_runner(backend, project_id, tmp_path)

    results = runner.run([loader], sources={"runtime_params": src.id})

    assert seen["threshold"] == 7
    assert list(results.keys()) == ["runtime_params"]


def test_runner_persists_batch_details_on_success(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="run_details"
    )

    @source_loader(
        provider="derived",
        integration_role="run_details",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype.id,
                        type_slug="thing",
                        source_id=src.id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ],
                details_json={"allocation_manifest": {"audit": {"passed": True}}},
            )

    results = _make_runner(backend, project_id, tmp_path).run(
        [_Loader], sources={"run_details": src.id}
    )

    row = backend.ingestion_run.get(results["run_details"].ingestion_run_id)
    assert row.status == "succeeded"
    # The batch's details, plus the code the rows were computed with, by the
    # identity the reuse key hashed.
    assert row.details_json == {
        "allocation_manifest": {"audit": {"passed": True}},
        "loader_code_version": loader_code_version(_Loader),
    }


def test_runner_persists_structured_failure_details(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    _, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="failed_run_details"
    )

    class _ConservationError(ValueError):
        def __init__(self) -> None:
            super().__init__("allocation conservation failed")
            self.details_json = {"allocation_manifest": {"audit": {"passed": False}}}

    @source_loader(
        provider="derived",
        integration_role="failed_run_details",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            raise _ConservationError

    with pytest.raises(_ConservationError):
        _make_runner(backend, project_id, tmp_path).run(
            [_Loader], sources={"failed_run_details": src.id}
        )

    rows = backend.ingestion_run.list_by_source(src.id, status="failed")
    assert len(rows) == 1
    assert rows[0].details_json == {"allocation_manifest": {"audit": {"passed": False}}}
    assert rows[0].error == "allocation conservation failed"


class _BrokenExpectations(ExpectationSet):
    """No-arg construction raises: ``required_min`` has no default."""

    required_min: int


def test_broken_expectation_set_raises_loader_definition_error(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """expectation_set() that is not constructible with no arguments
    is a loader bug — surfaced as LoaderDefinitionError, chained from
    the construction failure."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="broken_expectations"
    )

    @source_loader(
        provider="derived",
        integration_role="broken_expectations",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
        expectation_set=_BrokenExpectations,
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype.id,
                        type_slug="thing",
                        source_id=src.id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    runner = _make_runner(backend, project_id, tmp_path)

    with pytest.raises(
        LoaderDefinitionError,
        match="expectation_set\\(\\) must be constructible",
    ) as excinfo:
        runner.run([_Loader], sources={"broken_expectations": src.id})

    # Chained from the underlying construction failure.
    assert excinfo.value.__cause__ is not None


# ---- raw-zone file_asset recording (the Data-page inventory) --------------


def _make_external_file_loader(
    ftype_id: Any, src_id: Any, file_path: Path, *, failing: bool = False
) -> type:
    """A derived loader that declares ``external_file_reports`` over one
    real on-disk file (mirrors RasterGrid/Gtfs/Region kind=file)."""
    from ghsci.loaders.types import ExternalFileReport

    @source_loader(
        provider="derived",
        integration_role="ext_files",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Loader:
        @classmethod
        def external_file_reports(
            cls, params: dict[str, Any]
        ) -> list[ExternalFileReport]:
            return [
                ExternalFileReport(
                    path=file_path, format="tif", metadata_json={"note": "test"}
                )
            ]

        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            if failing:
                raise RuntimeError("forced loader failure")
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype_id,
                        type_slug="thing",
                        source_id=src_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    return _Loader


def test_runner_records_raw_file_asset_from_external_file_reports(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A successful run registers one raw-zone file_asset per reported file,
    with the streamed sha256, byte size, source + ingestion ids, and the
    report's metadata + original file name."""
    import hashlib

    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="ext_files"
    )
    payload = b"raster bytes for the inventory test"
    file_path = tmp_path / "pop.tif"
    file_path.write_bytes(payload)
    loader = _make_external_file_loader(ftype.id, src.id, file_path)
    runner = _make_runner(backend, project_id, tmp_path)

    results = runner.run([loader], sources={"ext_files": src.id})

    rows = backend.file_asset.list_assets(zone="raw")
    assert len(rows) == 1
    (row,) = rows
    assert row.storage_uri == str(file_path)
    assert row.sha256 == hashlib.sha256(payload).hexdigest()
    assert row.size_bytes == len(payload)
    assert row.format == "tif"
    assert row.source_id == src.id
    assert row.ingestion_run_id == results["ext_files"].ingestion_run_id
    assert row.metadata_json == {"note": "test", "original_name": "pop.tif"}


def test_runner_skips_recording_on_reused_ingestion_run(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """An identical re-apply reuses the ingestion run and must not grow the
    inventory (registration is idempotent on storage_uri anyway)."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="ext_files"
    )
    file_path = tmp_path / "pop.tif"
    file_path.write_bytes(b"stable bytes")
    loader = _make_external_file_loader(ftype.id, src.id, file_path)

    _make_runner(backend, project_id, tmp_path).run(
        [loader], sources={"ext_files": src.id}
    )
    _make_runner(backend, project_id, tmp_path).run(
        [loader], sources={"ext_files": src.id}
    )

    assert len(backend.file_asset.list_assets(zone="raw")) == 1


def test_runner_records_nothing_when_loader_fails(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A failed derive never reaches the recording step — no inventory rows
    for data that never landed."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="ext_files"
    )
    file_path = tmp_path / "pop.tif"
    file_path.write_bytes(b"bytes")
    loader = _make_external_file_loader(ftype.id, src.id, file_path, failing=True)

    with pytest.raises(RuntimeError, match="forced loader failure"):
        _make_runner(backend, project_id, tmp_path).run(
            [loader], sources={"ext_files": src.id}
        )

    assert backend.file_asset.list_assets() == []


def test_runner_records_raw_asset_from_external_fetch_loader(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """External-fetch loaders (the OsmLoader shape) hand back a RawAsset —
    the runner registers it directly, reusing the fetch's sha256."""
    from ghsci.loaders.types import RawAsset, StandardizedAsset

    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="fetcher"
    )
    payload = b"fetched extract bytes"
    fetched = tmp_path / "extract.osm.pbf"
    fetched.write_bytes(payload)

    @source_loader(
        provider="geofabrik",
        integration_role="fetcher",
        upstream_loaders=[],
        transformation_steps=["raw_fetch", "standardize", "to_curated"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Fetcher:
        def fetch_raw(self, ctx: LoaderContext) -> RawAsset:
            import hashlib

            return RawAsset(
                path=fetched,
                content_sha256=hashlib.sha256(payload).hexdigest(),
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                original_name="monaco-latest.osm.pbf",
                metadata_json={"format": "osm.pbf"},
            )

        def standardize(self, ctx: LoaderContext, raw: RawAsset) -> StandardizedAsset:
            return StandardizedAsset(
                path=fetched,
                contract="vector_v1",
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
            )

        def to_curated(
            self, ctx: LoaderContext, std: StandardizedAsset, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype.id,
                        type_slug="thing",
                        source_id=src.id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    runner = _make_runner(backend, project_id, tmp_path)
    runner.run([_Fetcher], sources={"fetcher": src.id})

    rows = backend.file_asset.list_assets(zone="raw")
    assert len(rows) == 1
    (row,) = rows
    import hashlib

    assert row.storage_uri == str(fetched)
    assert row.sha256 == hashlib.sha256(payload).hexdigest()
    assert row.size_bytes == len(payload)
    assert row.format == "osm.pbf"
    assert row.metadata_json["original_name"] == "monaco-latest.osm.pbf"


# ---- cache_dir / input_fingerprint / force_refresh plumbing ----------------


def _make_ctx_capturing_loader(ftype_id: Any, src_id: Any, sink: dict[str, Any]):
    @source_loader(
        provider="derived",
        integration_role="capture",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            sink["cache_dir"] = ctx.cache_dir
            sink["input_fingerprint"] = ctx.input_fingerprint
            sink["force_refresh"] = ctx.force_refresh
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype_id,
                        type_slug="thing",
                        source_id=src_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="c0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    return _Loader


def test_runner_threads_cache_dir_fingerprint_and_force_to_context(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The runner exposes the cross-project cache root, the per-loader input
    fingerprint, and the force-refresh flag on every LoaderContext."""
    from ghsci.loaders import loader_registry

    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="capture"
    )
    sink: dict[str, Any] = {}
    loader = _make_ctx_capturing_loader(ftype.id, src.id, sink)
    cache_root = tmp_path / "cache"

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        cache_dir=cache_root,
        registry=loader_registry,
        force_refresh=True,
    )
    runner.run([loader], sources={"capture": src.id})

    assert sink["cache_dir"] == cache_root
    assert (
        isinstance(sink["input_fingerprint"], str)
        and len(sink["input_fingerprint"]) == 64
    )
    assert sink["force_refresh"] is True


def test_input_fingerprint_changes_with_params_and_is_stable_otherwise(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The input fingerprint (the Tier-2 cache key) is stable across runs with
    identical inputs and changes when a param changes — the invalidation
    guarantee. The loader is registered once; only ``params_by_role`` varies."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="runtime_params"
    )
    sink: dict[str, str] = {}

    @source_loader(
        provider="derived",
        integration_role="runtime_params",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
        parameters=_Params,
    )
    class _L:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            assert ctx.input_fingerprint is not None
            sink["fp"] = ctx.input_fingerprint
            return CuratedWriteBatch(features=[])

    def _fp_for(threshold: int) -> str:
        _make_runner(backend, project_id, tmp_path).run(
            [_L],
            sources={"runtime_params": src.id},
            params_by_role={"runtime_params": {"threshold": threshold}},
        )
        return sink["fp"]

    fp1 = _fp_for(1)
    fp1_again = _fp_for(1)
    fp2 = _fp_for(2)
    assert fp1 == fp1_again  # stable for identical inputs
    assert fp1 != fp2  # a param change invalidates


# ---------------------------------------------------------------------
# Empty-batch reporting.
#
# Several loaders declare ``expected_min_features=0`` for good reasons —
# a GTFS ``route_types`` filter with no matching service, an AOI with
# genuinely no open space — which means the declared-minimum check is
# SKIPPED and a run that produced nothing looks exactly like one that
# produced thousands of rows. A floor would turn those legitimate zeros
# into failed runs, so the runner warns instead.
# ---------------------------------------------------------------------


def _empty_batch_loader(role: str) -> type:
    @source_loader(
        provider="derived",
        integration_role=role,
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch()

    return _Loader


def test_runner_warns_when_a_loader_produces_an_empty_batch(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend, project_id = project_backend
    _ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="empty_batch"
    )
    loader = _empty_batch_loader("empty_batch")

    with caplog.at_level(logging.WARNING, logger="ghsci.loaders.runner"):
        _make_runner(backend, project_id, tmp_path).run(
            [loader], sources={"empty_batch": src.id}
        )

    empties = [
        r for r in caplog.records if getattr(r, "event", None) == "loader_empty_batch"
    ]
    assert len(empties) == 1, "an empty batch must be reported exactly once"
    assert empties[0].levelno == logging.WARNING
    assert empties[0].loader_role == "empty_batch"
    assert empties[0].feature_count == 0


def test_runner_does_not_warn_when_a_loader_produces_rows(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The negative half. Without it the warning could fire unconditionally and
    the test above would still pass."""
    backend, project_id = project_backend
    ftype, src = _seed_feature_type_and_source(
        backend, type_slug="thing", slot_name="non_empty_batch"
    )

    @source_loader(
        provider="derived",
        integration_role="non_empty_batch",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["thing"],
    )
    class _Loader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype.id,
                        type_slug="thing",
                        source_id=src.id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="t0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    with caplog.at_level(logging.WARNING, logger="ghsci.loaders.runner"):
        _make_runner(backend, project_id, tmp_path).run(
            [_Loader], sources={"non_empty_batch": src.id}
        )

    assert [
        r for r in caplog.records if getattr(r, "event", None) == "loader_empty_batch"
    ] == []
