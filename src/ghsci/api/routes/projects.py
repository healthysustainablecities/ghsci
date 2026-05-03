"""``/api/v1/projects`` endpoints.

- ``POST /api/v1/projects/{project_id}`` — save the project's intent.
- ``POST /api/v1/projects/{project_id}/apply`` — snapshot + return id
  (real loader/indicator dispatch lands in M5).
- ``GET  /api/v1/projects/{project_id}/snapshots`` — cursor-paged list,
  newest-first.
- ``GET  /api/v1/projects/{project_id}/snapshots/{snapshot_id}`` —
  single snapshot detail.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.body import parse_project_config
from ghsci.api.dependencies import ProjectConfigRepoDep
from ghsci.api.idempotency import (
    CachedResponse,
    IdempotencyStore,
    get_store,
    validate_key,
)
from ghsci.api.pagination import (
    PageEnvelope,
    decode_cursor,
    encode_cursor,
)
from ghsci.code_version import code_version
from ghsci.settings.serialization import project_config_json_to_yaml
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import ConfigSnapshot

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


class SaveIntentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    codename: str
    name: str
    created_at: datetime


class ApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    snapshot_id: UUID
    config_hash: str
    config_version: int
    code_version: str
    status: Literal["queued"] = "queued"


@router.post("/{project_id}", status_code=status.HTTP_200_OK)
async def save_intent(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> SaveIntentResponse:
    config = await parse_project_config(request)
    record = repo.save_intent(ProjectId(project_id), config)
    return SaveIntentResponse(
        project_id=record.id,
        codename=record.codename,
        name=record.name,
        created_at=record.created_at,
    )


def _apply_response_payload(snapshot: ConfigSnapshot) -> dict[str, object]:
    return ApplyResponse(
        project_id=snapshot.project_id,
        snapshot_id=snapshot.id,
        config_hash=snapshot.config_hash,
        config_version=snapshot.config_version,
        code_version=snapshot.code_version,
    ).model_dump(mode="json")


@router.post("/{project_id}/apply", status_code=status.HTTP_202_ACCEPTED)
async def apply(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    config = await parse_project_config(request)
    # ---- Idempotency-Key short-circuit (per 17_API_DESIGN.md) ----
    idempotency_key = request.headers.get("idempotency-key")
    cache_key: str | None = None
    if idempotency_key is not None:
        validate_key(idempotency_key)
        body_hash = hashlib.sha256(
            config.model_dump_json(by_alias=True).encode("utf-8")
        ).hexdigest()
        cache_key = IdempotencyStore.cache_key(
            request.method, request.url.path, idempotency_key
        )
        store = get_store(request)
        cached = store.begin(cache_key, body_hash)
        if cached is not None:
            replay_headers = dict(cached.headers)
            replay_headers["Idempotent-Replayed"] = "true"
            return Response(
                content=cached.body,
                status_code=cached.status,
                headers=replay_headers,
                media_type=replay_headers.get("content-type", "application/json"),
            )

    try:
        # Save intent so apply against an unknown project becomes a
        # save + snapshot in one call. M5 splits the snapshot creation
        # from the actual run dispatch.
        repo.save_intent(ProjectId(project_id), config)
        snapshot = repo.create_snapshot(
            ProjectId(project_id),
            config,
            source="api",
            code_version=code_version(),
        )
    except Exception:
        if cache_key is not None:
            get_store(request).discard(cache_key)
        raise

    payload = _apply_response_payload(snapshot)
    body = json.dumps(payload).encode("utf-8")
    response = Response(
        content=body,
        status_code=status.HTTP_202_ACCEPTED,
        media_type="application/json",
    )
    if cache_key is not None:
        get_store(request).store(
            cache_key,
            CachedResponse(
                body=body,
                status=status.HTTP_202_ACCEPTED,
                headers={"content-type": "application/json"},
            ),
        )
    return response


class SnapshotSummary(BaseModel):
    """Trimmed snapshot row for list endpoints — omits ``config_json``."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    config_version: int
    config_hash: str
    source: Literal["web_form", "yaml_import", "api", "cli"]
    code_version: str
    created_by: str | None
    created_at: datetime

    @classmethod
    def from_snapshot(cls, snapshot: ConfigSnapshot) -> SnapshotSummary:
        return cls(
            id=snapshot.id,
            project_id=snapshot.project_id,
            config_version=snapshot.config_version,
            config_hash=snapshot.config_hash,
            source=snapshot.source,
            code_version=snapshot.code_version,
            created_by=snapshot.created_by,
            created_at=snapshot.created_at,
        )


@router.get("/{project_id}/snapshots", status_code=status.HTTP_200_OK)
def list_snapshots(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    limit: int = Query(default=50, ge=1, le=200),
    page_token: str | None = Query(default=None),
) -> PageEnvelope[SnapshotSummary]:
    snapshots = repo.list_snapshots(ProjectId(project_id))  # newest-first

    start = 0
    if page_token is not None:
        # Decode errors propagate as typed exceptions; the central
        # exception handlers in ``ghsci.api.errors`` translate them to
        # RFC 9457 problem+json.
        cursor = decode_cursor(page_token)
        after_id = cursor.get("after_id")
        for index, snapshot in enumerate(snapshots):
            if str(snapshot.id) == after_id:
                start = index + 1
                break
        else:
            # Cursor refers to a snapshot we no longer have — treat as
            # exhausted rather than an error so retries on a re-imported
            # project don't loop.
            return PageEnvelope[SnapshotSummary](items=[])

    page = snapshots[start : start + limit]
    next_token: str | None = None
    if len(snapshots) > start + limit:
        next_token = encode_cursor({"after_id": str(page[-1].id)})

    return PageEnvelope[SnapshotSummary](
        items=[SnapshotSummary.from_snapshot(s) for s in page],
        next_page_token=next_token,
        total_estimate=len(snapshots),
    )


@router.get(
    "/{project_id}/snapshots/{snapshot_id}",
    status_code=status.HTTP_200_OK,
)
def get_snapshot(
    project_id: UUID,
    snapshot_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    snapshot = repo.get_snapshot(ConfigSnapshotId(snapshot_id))
    if snapshot.project_id != project_id:
        # Snapshot exists but belongs to a different project; surface as
        # 404 to avoid leaking cross-project ids via timing.
        from ghsci.storage.interfaces.project_config import UnknownSnapshotError

        raise UnknownSnapshotError(str(snapshot_id))

    if "yaml" in request.headers.get("accept", ""):
        return Response(
            content=project_config_json_to_yaml(snapshot.config_json),
            media_type="application/yaml",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="snapshot-{snapshot.id}.yaml"'
                ),
            },
        )
    return Response(
        content=snapshot.model_dump_json(),
        media_type="application/json",
    )
