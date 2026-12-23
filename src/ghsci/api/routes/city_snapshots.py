"""Save, list and delete a project's snapshots (``ghsci.api.city_snapshots``).

Not ``/snapshots``, which lists the versions of a project's settings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, StringConstraints

from ghsci.api.city_snapshots import (
    CitySnapshot,
    CitySnapshotContents,
    SnapshotPlan,
    delete_snapshot,
    list_snapshots,
    plan_snapshot,
    read_snapshot,
    save_snapshot,
)
from ghsci.api.dependencies import DbGateDep, get_control_plane
from ghsci.api.openapi import problem_responses
from ghsci.api.project_db import assert_not_busy, open_project_backend_or_404
from ghsci.launch.run_launcher import resolve_paths
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["city-snapshots"])


class SaveCitySnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]


def _artifacts(request: Request, project_id: UUID) -> Path:
    get_control_plane(request).project_config.get_project(ProjectId(project_id))  # 404
    return Path(resolve_paths(request, ProjectId(project_id)).artifact_root)


@router.get("/{project_id}/city-snapshots", status_code=status.HTTP_200_OK)
async def list_city_snapshots(
    project_id: UUID, request: Request, gate: DbGateDep
) -> list[CitySnapshot]:
    """The project's saved snapshots, newest first."""
    artifacts = await gate.run(
        lambda: _artifacts(request, project_id), label="city-snapshots:list"
    )
    return await run_in_threadpool(list_snapshots, artifacts)


@router.post(
    "/{project_id}/city-snapshots",
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses(409),
)
async def save_city_snapshot(
    project_id: UUID,
    body: SaveCitySnapshotRequest,
    request: Request,
    gate: DbGateDep,
) -> CitySnapshot:
    """Keep the results on show, what they were made from, and their input files.

    - 409 ``snapshot_not_ready`` without finished results of the current data.
    - 409 ``snapshot_inputs_missing`` when input files are gone; nothing is saved.
    - 409 ``project_in_use`` while an analysis runs.
    """

    def _plan() -> tuple[Path, SnapshotPlan]:
        artifacts = _artifacts(request, project_id)
        assert_not_busy(request, project_id)
        return artifacts, plan_snapshot(
            get_control_plane(request),
            open_project_backend_or_404(request, project_id),
            project_id=ProjectId(project_id),
            artifacts=artifacts,
        )

    artifacts, plan = await gate.run(_plan, label="city-snapshots:plan")
    # Outside the gate: hashing a large city's files takes seconds.
    return await run_in_threadpool(save_snapshot, artifacts, plan, label=body.label)


@router.get(
    "/{project_id}/city-snapshots/{snapshot_id}", status_code=status.HTTP_200_OK
)
async def get_city_snapshot(
    project_id: UUID, snapshot_id: UUID, request: Request, gate: DbGateDep
) -> CitySnapshotContents:
    """What one snapshot holds: each input with the time it describes, its release and
    the day it was retrieved, and every file with its SHA-256."""
    artifacts = await gate.run(
        lambda: _artifacts(request, project_id), label="city-snapshots:get"
    )
    return await run_in_threadpool(read_snapshot, artifacts, snapshot_id)


@router.delete(
    "/{project_id}/city-snapshots/{snapshot_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_city_snapshot(
    project_id: UUID, snapshot_id: UUID, request: Request, gate: DbGateDep
) -> None:
    """Delete one snapshot for good, with the files no other snapshot holds."""
    artifacts = await gate.run(
        lambda: _artifacts(request, project_id), label="city-snapshots:delete"
    )
    await run_in_threadpool(delete_snapshot, artifacts, snapshot_id)


__all__ = ["router"]
