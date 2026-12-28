"""Download a rendered report (``workspace.reports`` lists them)."""

from __future__ import annotations

import re
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from starlette.responses import FileResponse

from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.downloads import immutable_file
from ghsci.api.openapi import content, problem_responses
from ghsci.api.project_db import (
    ensure_project_readable,
)
from ghsci.api.report_files import report_file
from ghsci.launch.run_launcher import resolve_paths
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["reports"])


@router.get(
    "/{project_id}/reports/{report_run_id}",
    status_code=status.HTTP_200_OK,
    response_class=FileResponse,
    responses={
        200: content("application/pdf", binary=True),
        206: content(
            "application/pdf",
            binary=True,
            description="The byte range a Range header asked for",
        ),
        304: {"description": "Unchanged since the client's ETag"},
        **problem_responses(409),
    },
)
async def download_report(
    project_id: UUID,
    report_run_id: UUID,
    request: Request,
    view: bool = Query(default=False),
) -> Response:
    """One rendered report, as its PDF: an attachment to save, or with
    ``view=true`` shown inline in the browser's own PDF viewer.

    - 404 ``not_found`` for an unknown project, a report that is not this
      project's or did not finish, or one whose file was pruned.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    ensure_project_readable(request, project_id)
    missing = NotFoundError(
        "report unavailable",
        context={"project_id": str(project_id), "report_run_id": str(report_run_id)},
    )

    def _locate() -> tuple[Path, str, str]:
        backend = request.app.state.backend
        pid = ProjectId(project_id)
        project = get_control_plane(request).project_config.get_project(pid)  # 404
        project_backend = backend.open_project_backend(pid)
        run = project_backend.report_run.get_run(str(report_run_id))
        path = report_file(
            project_backend, run, resolve_paths(request, pid).artifact_root
        )
        if path is None or run is None:
            raise missing
        return path, run.language, project.name

    path, language, name = await get_db_gate(request).run(
        _locate, label="reports:download"
    )
    return immutable_file(
        request,
        path,
        "application/pdf",
        filename=f"{_safe(name) or 'ghsci'} - spatial report - {language}.pdf",
        content_disposition_type="inline" if view else "attachment",
    )


def _safe(name: str) -> str:
    """A project name fit for a ``Content-Disposition`` file name."""
    return re.sub(r"[^\w .,()-]+", " ", name).strip()


__all__ = ["router"]
