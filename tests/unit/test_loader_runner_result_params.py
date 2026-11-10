"""A loader's run result carries its params as resolved in this apply and the digest
of its source content, fresh or reused: a consumer reads the file its upstream read,
and keys on the bytes it read (the custom-areas loader reads the grid's raster)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ghsci.loaders import (
    CuratedWriteBatch,
    LoaderContext,
    LoaderRunner,
    source_loader,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str | None = None
    fetch: str | None = None


def test_fresh_and_reused_results_carry_resolved_params_and_digest(
    tmp_path: Path,
) -> None:
    project_id = ProjectId(uuid4())
    landed = tmp_path / "landed.tif"
    landed.write_bytes(b"raster bytes")

    with duckdb_backend(tmp_path) as db:
        backend = db.open_project_backend(project_id)
        ftype = backend.feature_type.upsert_feature_type(
            type_slug="thing", name="Thing", geometry_family="polygon"
        )
        source = backend.source_catalog.register_or_get_source(
            slot_name="fetched",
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

        @source_loader(
            provider="derived",
            integration_role="fetched",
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
                # As the grid's fetch does: the file it landed, named in params.
                return {**params, "source_path": str(landed)}

            @classmethod
            def source_fingerprint(cls, params: dict[str, Any]) -> str:
                return "digest-of-landed"

            def derive(
                self, ctx: LoaderContext, upstreams: dict[str, Any]
            ) -> CuratedWriteBatch:
                return CuratedWriteBatch(
                    features=[
                        FeatureWrite(
                            feature_type_id=ftype.id,
                            type_slug="thing",
                            source_id=source.id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            geometry_wkb_hex=_POLY_WKB_HEX,
                            source_record_ref="t0",
                            valid_from=datetime.now(UTC),
                        )
                    ]
                )

        from ghsci.loaders import loader_registry

        def run() -> Any:
            return LoaderRunner(
                project_backend=backend,
                project_id=project_id,
                config_snapshot_id=ConfigSnapshotId(uuid4()),
                phase_run_id=RunId(uuid4()),
                scratch_dir=tmp_path / "scratch",
                registry=loader_registry,
            ).run(
                [_Loader],
                sources={"fetched": source.id},
                params_by_role={"fetched": {"fetch": "ghs"}},
            )["fetched"]

        fresh = run()
        reused = run()

    assert reused.ingestion_run_id == fresh.ingestion_run_id
    assert reused.batch is not fresh.batch  # rehydrated, not re-derived
    for result in (fresh, reused):
        assert result.params == {"source_path": str(landed), "fetch": "ghs"}
        assert result.source_content_sha256 == "digest-of-landed"
