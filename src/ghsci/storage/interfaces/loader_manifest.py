"""Backend-neutral proof of a loader's published rows and required artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, field_validator

from ghsci.storage.interfaces.cache_catalog import CacheArtifactMember


class RequiredArtifact(BaseModel):
    """One complete generation required to consume a file-backed loader output."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    root_path: Path
    members: tuple[CacheArtifactMember, ...]
    catalog_key: str | None = None

    @field_validator("members")
    @classmethod
    def _relative_members(
        cls, members: tuple[CacheArtifactMember, ...]
    ) -> tuple[CacheArtifactMember, ...]:
        if not members:
            raise ValueError("a required artifact must declare its members")
        for member in members:
            path = Path(member.member_name)
            if path.is_absolute() or ".." in path.parts or not path.name:
                raise ValueError("artifact member names must stay inside their root")
            if member.size_bytes < 0 or (
                len(member.content_sha256) != 64
                or any(c not in "0123456789abcdef" for c in member.content_sha256)
            ):
                raise ValueError("artifact members require a size and SHA-256")
        if len({member.member_name for member in members}) != len(members):
            raise ValueError("duplicate required artifact members")
        return members


class LoaderOutputManifest(BaseModel):
    """Versioned, reusable proof; old manifests rebuild once without file proof."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ingestion_run_id: str
    integration_role: str
    produced_feature_types: list[str] = []
    feature_digests: dict[str, str] = {}
    feature_count: int = 0
    observation_count: int = 0
    relationship_count: int = 0
    batch_details_json: dict[str, Any] = {}
    standardized_asset_json: dict[str, Any] | None = None
    raw_asset_json: dict[str, Any] | None = None
    manifest_version: int = 2
    required_artifacts: list[RequiredArtifact] = []


class LoaderManifestRepository(Protocol):
    """``catalog.loader_output_manifest``: one manifest per ingestion run."""

    def commit_manifest(self, manifest: LoaderOutputManifest) -> None: ...

    def get_manifest(self, ingestion_run_id: str) -> LoaderOutputManifest | None: ...
