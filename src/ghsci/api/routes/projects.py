"""``/api/v1/projects`` endpoints.

- ``POST /api/v1/projects/{project_id}`` — save the project's intent.
- ``POST /api/v1/projects/{project_id}/apply`` — snapshot the config
  and launch an orchestrator run; returns ``run_id`` immediately.
- ``GET  /api/v1/projects/{project_id}/snapshots`` — cursor-paged list,
  newest-first.
- ``GET  /api/v1/projects/{project_id}/snapshots/{snapshot_id}`` —
  single snapshot detail.

Per ``12_ORCHESTRATION.md`` "API surface": apply is project-level
idempotent — a second POST while one is in-flight returns the
existing run rather than starting a new one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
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
from ghsci.indicators import indicator_registry
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.settings.serialization import project_config_json_to_yaml
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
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
    run_id: UUID
    status: Literal["pending", "running", "succeeded", "partial_success", "failed"]
    idempotent_replayed: bool = False


def _scratch_dir_for_run(request: Request, run_id: RunId) -> Path:
    """Per-run scratch directory under ``deployment.storage.data_dir``
    when available, falling back to a per-process tempdir for tests
    using ``create_app(backend)`` directly."""
    deployment = getattr(request.app.state, "deployment", None)
    if deployment is not None:
        base = Path(deployment.storage.data_dir) / "scratch" / str(run_id)
    else:
        import tempfile

        base = Path(tempfile.gettempdir()) / "ghsci-scratch" / str(run_id)
    base.mkdir(parents=True, exist_ok=True)
    return base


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


def _build_apply_payload(
    snapshot: ConfigSnapshot, run_id: UUID, run_status: str
) -> dict[str, object]:
    return ApplyResponse(
        project_id=snapshot.project_id,
        snapshot_id=snapshot.id,
        config_hash=snapshot.config_hash,
        config_version=snapshot.config_version,
        code_version=snapshot.code_version,
        run_id=run_id,
        status=run_status,  # type: ignore[arg-type]
    ).model_dump(mode="json")


def _parse_wait_seconds(prefer: str | None) -> float:
    """Parse the RFC 7240 ``Prefer: wait=N`` token. Returns 0.0 when
    absent or unparseable. Used by tests to block until the run
    terminates so polling isn't required for deterministic
    assertions."""
    if not prefer:
        return 0.0
    for tok in (t.strip() for t in prefer.split(",")):
        if tok.startswith("wait="):
            try:
                return max(0.0, min(300.0, float(tok.removeprefix("wait="))))
            except ValueError:
                return 0.0
    return 0.0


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

    backend = request.app.state.backend
    project_pid = ProjectId(project_id)

    try:
        repo.save_intent(project_pid, config)
        snapshot = repo.create_snapshot(
            project_pid, config, source="api", code_version=code_version()
        )

        # Project-level apply idempotency (per 12_ORCHESTRATION.md
        # "API surface"): a second POST while one is in-flight
        # returns the existing run.
        in_flight = backend.run.find_in_flight(project_pid, scenario_id=None)
        if in_flight is not None:
            payload = _build_apply_payload(snapshot, in_flight.id, in_flight.status)
            body = json.dumps(payload).encode("utf-8")
            headers = {
                "content-type": "application/json",
                "Location": f"/api/v1/runs/{in_flight.id}",
            }
            response = Response(
                content=body,
                status_code=status.HTTP_202_ACCEPTED,
                headers=headers,
                media_type="application/json",
            )
            if cache_key is not None:
                get_store(request).store(
                    cache_key,
                    CachedResponse(
                        body=body, status=status.HTTP_202_ACCEPTED, headers=headers
                    ),
                )
            return response

        project_backend = backend.open_project_backend(project_pid)
        # Idempotent on manifest_hash; safe to call on every apply so
        # newly-shipped indicators land without an explicit sync step.
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        args = resolve_apply_args(config, project_backend)

        orch = Orchestrator(
            global_backend=backend,
            project_backend=project_backend,
            project_id=project_pid,
            config_snapshot_id=snapshot.id,
            scratch_dir=_scratch_dir_for_run(request, RunId(UUID(int=0))),
            code_version=code_version(),
            loader_classes=args.loader_classes,
            indicator_slugs=args.indicator_slugs,
            sources=args.sources,
            params_by_role=args.params_by_role,
            created_by="api",
            trace_context=request.headers.get("traceparent"),
        )
        run_row = orch.prepare()
        # Re-point scratch_dir now that we have the real run_id.
        orch._scratch_dir = _scratch_dir_for_run(request, run_row.id)  # noqa: SLF001
    except Exception:
        if cache_key is not None:
            get_store(request).discard(cache_key)
        raise

    # Background dispatch — run sync execution off the event loop.
    loop = asyncio.get_running_loop()
    dispatch_future = loop.run_in_executor(None, orch.dispatch)

    wait_s = _parse_wait_seconds(request.headers.get("prefer"))
    final_status = run_row.status
    if wait_s > 0:
        try:
            terminal = await asyncio.wait_for(dispatch_future, timeout=wait_s)
            final_status = terminal.status
        except TimeoutError:
            # Run is still in flight; the response carries 'running'
            # and the caller polls via GET /runs/{id}.
            pass

    payload = _build_apply_payload(snapshot, run_row.id, final_status)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "content-type": "application/json",
        "Location": f"/api/v1/runs/{run_row.id}",
    }
    if wait_s > 0 and final_status != "running":
        headers["Preference-Applied"] = f"wait={int(wait_s)}"

    response = Response(
        content=body,
        status_code=status.HTTP_202_ACCEPTED,
        headers=headers,
        media_type="application/json",
    )
    if cache_key is not None:
        get_store(request).store(
            cache_key,
            CachedResponse(body=body, status=status.HTTP_202_ACCEPTED, headers=headers),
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
