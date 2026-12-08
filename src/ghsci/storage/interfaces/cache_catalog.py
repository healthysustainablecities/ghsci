"""Typed control-plane contract for durable cache coordination."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

CacheArtifactState = Literal["ready", "corrupt", "evicting"]


@dataclass(frozen=True)
class CacheSourceRecord:
    id: str
    provider: str
    source_key: str
    source_uri: str
    selector_fingerprint: str
    upstream_validator: str | None
    checked_at: datetime | None
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ProjectSourcePin:
    project_id: str
    loader_role: str
    provider: str
    source_key: str
    identity_sha256: str
    selected_at: datetime
    content_sha256: str | None = None
    """SHA-256 of the raw bytes the pinned identity resolved to, when known.
    The identity names an upstream snapshot; this names its bytes, which is what
    finds the snapshot's derived artifacts once the payload left the cache."""
    source_part: str = ""
    """Which part of the loader's source this pins: ``""`` for a loader with one
    source, the feed id for each timetable."""
    resolved_json: str | None = None
    """The pinned ``ResolvedSource`` as JSON, handed back to a rerun."""


@dataclass(frozen=True)
class CacheArtifactMember:
    member_name: str
    content_sha256: str
    size_bytes: int
    role: str = "data"


@dataclass(frozen=True)
class CacheArtifactRecord:
    artifact_key: str
    generation_id: str
    artifact_kind: str
    producer: str
    producer_version: str
    landing_path: str
    input_manifest: dict[str, Any]
    state: CacheArtifactState
    size_bytes: int
    created_at: datetime
    verified_at: datetime | None
    last_accessed_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)
    members: tuple[CacheArtifactMember, ...] = ()


@dataclass(frozen=True)
class CacheGenerationRecord:
    artifact_key: str
    generation_id: str
    landing_path: str
    size_bytes: int
    created_at: datetime
    retired_at: datetime | None
    last_accessed_at: datetime
    is_active: bool


class CacheCatalogRepository(Protocol):
    def forget_payloads_under(self, root: str) -> None:
        """Forget selections and artifacts removed by explicit cache cleanup."""
        ...

    def get_source(
        self, provider: str, source_key: str
    ) -> CacheSourceRecord | None: ...

    def upsert_source(self, source: CacheSourceRecord) -> None: ...

    def get_project_source(
        self, project_id: str, loader_role: str, source_part: str = ""
    ) -> ProjectSourcePin | None: ...

    def list_project_sources(
        self, project_id: str, loader_role: str
    ) -> list[ProjectSourcePin]: ...

    def list_pins_of_source(
        self, loader_role: str, source_key: str, *, owner_of: str | None = None
    ) -> list[ProjectSourcePin]: ...

    def list_replaced_in_place_pins(
        self,
    ) -> list[tuple[ProjectSourcePin, str]]: ...

    def project_owner(self, project_id: str) -> str | None: ...

    def pin_project_source(self, pin: ProjectSourcePin) -> None: ...

    def drop_project_source(
        self, project_id: str, loader_role: str, source_part: str
    ) -> None: ...

    def pinned_content_sha256(
        self, provider: str, identity_sha256: str
    ) -> str | None: ...

    def list_retained_artifacts(self) -> list[CacheArtifactRecord]: ...

    def get_artifact(self, artifact_key: str) -> CacheArtifactRecord | None: ...

    def acquire_lease(
        self,
        cache_key: str,
        owner_id: str,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> bool: ...

    def heartbeat_lease(
        self,
        cache_key: str,
        owner_id: str,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> bool: ...

    def release_lease(self, cache_key: str, owner_id: str) -> None: ...

    def publish_artifact(self, artifact: CacheArtifactRecord) -> None: ...

    def mark_artifact_corrupt(self, artifact_key: str, *, now: datetime) -> None: ...

    def touch_artifact(self, artifact_key: str, *, now: datetime) -> None: ...

    def touch_artifact_at_path(self, landing_path: str, *, now: datetime) -> bool: ...

    def mark_artifact_verified(self, artifact_key: str, *, now: datetime) -> None: ...

    def list_generations(
        self, artifact_key: str | None = None
    ) -> list[CacheGenerationRecord]: ...


__all__ = [
    "CacheArtifactMember",
    "CacheArtifactRecord",
    "CacheGenerationRecord",
    "CacheArtifactState",
    "CacheCatalogRepository",
    "CacheSourceRecord",
    "ProjectSourcePin",
]
