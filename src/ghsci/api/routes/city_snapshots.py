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
from starlette.responses import StreamingResponse

from ghsci.api.auth_dependencies import request_owner_id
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
from ghsci.api.downloads import content_disposition
from ghsci.api.openapi import content, problem_responses
from ghsci.api.project_db import assert_not_busy, open_project_backend_or_404
from ghsci.api.snapshot_comparison import CityComparison, SnapshotComparisons
from ghsci.api.snapshot_export import export_snapshot
from ghsci.api.snapshot_rerun import RerunState, SnapshotReruns, rerun_state
from ghsci.api.vocabulary import LocaleDep, localized_poi_category
from ghsci.launch.run_launcher import resolve_paths
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["city-snapshots"])


class SaveCitySnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]


class CitySnapshotDetails(CitySnapshotContents):
    """A saved snapshot, what its results were made from, and how running it again
    came out."""

    rerun: RerunState | None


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
    - 409 ``conflict`` while an analysis runs.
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
) -> CitySnapshotDetails:
    """What one snapshot holds: each input with the time it describes, its release and
    the day it was retrieved, and every file with its SHA-256. ``rerun`` is its re-run
    under way, else its latest."""
    artifacts = await gate.run(
        lambda: _artifacts(request, project_id), label="city-snapshots:get"
    )

    def _read() -> CitySnapshotDetails:
        held = read_snapshot(artifacts, snapshot_id)
        return CitySnapshotDetails(
            **held.model_dump(),
            rerun=rerun_state(
                get_control_plane(request),
                ProjectId(project_id),
                snapshot_id,
                artifacts,
            ),
        )

    return await run_in_threadpool(_read)


@router.get(
    "/{project_id}/city-snapshots/{snapshot_id}/export",
    status_code=status.HTTP_200_OK,
    response_class=StreamingResponse,
    responses={
        200: content("application/zip", binary=True),
        **problem_responses(409),
    },
)
async def export_city_snapshot(
    project_id: UUID, snapshot_id: UUID, request: Request, gate: DbGateDep
) -> StreamingResponse:
    """The snapshot as one zip: its results, input files, settings and record, with a
    description of each file in RO-Crate 1.3. A timetable or a population file without
    a known open licence is listed with its SHA-256 and left out.

    - 409 ``snapshot_unusable`` when a kept file is missing or damaged.
    """
    artifacts = await gate.run(
        lambda: _artifacts(request, project_id), label="city-snapshots:export"
    )
    name, chunks = await run_in_threadpool(export_snapshot, artifacts, snapshot_id)
    return StreamingResponse(
        chunks,
        media_type="application/zip",
        # Compressed already.
        headers={
            "Content-Disposition": content_disposition(name),
            "Content-Encoding": "identity",
        },
    )


def _reruns(request: Request) -> SnapshotReruns:
    return request.app.state.snapshot_reruns  # type: ignore[no-any-return]


@router.post(
    "/{project_id}/city-snapshots/{snapshot_id}/rerun",
    status_code=status.HTTP_202_ACCEPTED,
    responses=problem_responses(409),
)
def rerun_city_snapshot(project_id: UUID, snapshot_id: UUID, request: Request) -> None:
    """Compute the snapshot's results again from the files it keeps, with this
    version of the software, and compare them with those it holds. Poll the
    snapshot's ``rerun`` for the outcome. The project itself is not touched.

    - 409 ``snapshot_unusable`` when a kept file is damaged, or this version cannot
      read the snapshot's settings.
    - 409 ``conflict`` while a snapshot of the project is being run again.
    """
    _reruns(request).start(
        ProjectId(project_id), snapshot_id, by=request_owner_id(request) or "api"
    )


@router.delete(
    "/{project_id}/city-snapshots/{snapshot_id}/rerun",
    status_code=status.HTTP_204_NO_CONTENT,
)
def stop_city_snapshot_rerun(
    project_id: UUID, snapshot_id: UUID, request: Request
) -> None:
    """Stop the snapshot's re-run. 404 when there is none under way."""
    _reruns(request).stop(ProjectId(project_id), snapshot_id)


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


_COMPARISON = "/{project_id}/city-snapshots/{older_id}/compared-with/{newer_id}"


def _comparisons(request: Request) -> SnapshotComparisons:
    return request.app.state.snapshot_comparisons  # type: ignore[no-any-return]


@router.get(_COMPARISON, status_code=status.HTTP_200_OK)
def get_city_comparison(
    project_id: UUID,
    older_id: UUID,
    newer_id: UUID,
    request: Request,
    locale: LocaleDep,
) -> CityComparison | None:
    """How the city changed between two snapshots: each figure as published, on the
    terms both were put on, and which part of the difference is revision; and what was
    added to and removed from OpenStreetMap. ``null`` when they were never compared."""
    _artifacts(request, project_id)
    found = _comparisons(request).state(ProjectId(project_id), older_id, newer_id)
    for row in (found.osm if found else None) or []:
        if row.label is not None:
            row.label = localized_poi_category(row.layer, row.label, locale)
    return found


@router.post(
    _COMPARISON,
    status_code=status.HTTP_202_ACCEPTED,
    responses=problem_responses(409),
)
def compare_city_snapshots(
    project_id: UUID, older_id: UUID, newer_id: UUID, request: Request
) -> None:
    """Compute the older snapshot again with the settings of the newer, over the area
    both cover, and compare the two. The newer one is computed again too when other
    software made it. A download is needed only when the two read different releases
    of the population data. Poll the same address for the outcome.

    - 409 ``snapshot_unusable`` when a kept file is damaged, this version cannot read
      the settings, or the study areas do not overlap.
    - 409 ``conflict`` while a snapshot of the project is being run again.
    """
    _artifacts(request, project_id)
    _comparisons(request).start(
        ProjectId(project_id),
        older_id,
        newer_id,
        by=request_owner_id(request) or "api",
    )


@router.delete(_COMPARISON, status_code=status.HTTP_204_NO_CONTENT)
def stop_city_comparison(
    project_id: UUID, older_id: UUID, newer_id: UUID, request: Request
) -> None:
    """Stop the comparison. 404 when it is not under way."""
    _comparisons(request).stop(ProjectId(project_id), older_id, newer_id)


__all__ = ["router"]
