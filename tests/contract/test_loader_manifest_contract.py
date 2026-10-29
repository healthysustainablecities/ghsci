"""Contract: the loader output manifest round-trips identically on both engines.

The manifest is the reuse path's memory — written best-effort after a
succeeded ingestion run, trusted only after the caller re-validates the stored
digests. These tests pin the repository half of that bargain: what
``commit_manifest`` stores, ``get_manifest`` returns byte-for-byte equal on
DuckDB and Postgres, absence is ``None`` rather than an error, and a second
commit for the same run replaces the first — the baseline's INSERT OR REPLACE
and the server's ON CONFLICT DO UPDATE are the same promise.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ghsci.storage.interfaces.cache_catalog import CacheArtifactMember
from ghsci.storage.interfaces.loader_manifest import (
    LoaderOutputManifest,
    RequiredArtifact,
)
from tests._support.backends import ingestion_run, open_backend, open_project


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _manifest(run_id: str, **overrides: Any) -> LoaderOutputManifest:
    base: dict[str, Any] = {
        "ingestion_run_id": run_id,
        "integration_role": "population",
        "produced_feature_types": ["grid_cell", "region"],
        "feature_digests": {"grid_cell": "d1", "region": "d2"},
        "feature_count": 7,
        "observation_count": 3,
        "relationship_count": 2,
        "batch_details_json": {"source": "contract", "rows": [1, 2]},
        "standardized_asset_json": {"path": "std.parquet"},
        "raw_asset_json": {"path": "raw.zip"},
    }
    base.update(overrides)
    return LoaderOutputManifest(**base)


@pytest.mark.contract
def test_absent_manifest_is_none_not_an_error(project_backend: Any) -> None:
    run_id = ingestion_run(project_backend)
    assert project_backend.loader_manifest.get_manifest(str(run_id)) is None


@pytest.mark.contract
def test_manifest_round_trips_exactly(project_backend: Any, tmp_path: Path) -> None:
    """The model is frozen pydantic, so one equality covers every field —
    container types included, which is where an engine difference would hide
    (JSONB hands back parsed values, DuckDB hands back text to parse)."""
    run_id = ingestion_run(project_backend)
    written = _manifest(
        str(run_id),
        required_artifacts=[
            RequiredArtifact(
                root_path=tmp_path / "generation",
                catalog_key="project:network:123",
                members=(
                    CacheArtifactMember(
                        member_name="nodes.parquet",
                        content_sha256="a" * 64,
                        size_bytes=123,
                    ),
                ),
            )
        ],
    )

    project_backend.loader_manifest.commit_manifest(written)

    assert project_backend.loader_manifest.get_manifest(str(run_id)) == written


@pytest.mark.contract
def test_null_assets_stay_null(project_backend: Any) -> None:
    """The two asset payloads are the only nullable fields; ``None`` must not
    come back as ``{}`` or the reuse path would rehydrate an asset that never
    existed."""
    run_id = ingestion_run(project_backend)
    written = _manifest(str(run_id), standardized_asset_json=None, raw_asset_json=None)

    project_backend.loader_manifest.commit_manifest(written)

    got = project_backend.loader_manifest.get_manifest(str(run_id))
    assert got is not None
    assert got.standardized_asset_json is None
    assert got.raw_asset_json is None


@pytest.mark.contract
def test_recommit_replaces_the_manifest(project_backend: Any) -> None:
    """One manifest per run: a re-persisted run overwrites its own row.
    Duplicate rows or a surviving first write would hand the reuse path a
    stale digest that happens to validate."""
    run_id = ingestion_run(project_backend)
    project_backend.loader_manifest.commit_manifest(_manifest(str(run_id)))
    second = _manifest(
        str(run_id),
        integration_role="network",
        produced_feature_types=["network"],
        feature_digests={"network": "d9"},
        feature_count=99,
        batch_details_json={},
    )

    project_backend.loader_manifest.commit_manifest(second)

    assert project_backend.loader_manifest.get_manifest(str(run_id)) == second
