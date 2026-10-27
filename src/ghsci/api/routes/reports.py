"""Download a rendered report (``workspace.reports`` lists them)."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from starlette.responses import FileResponse

from ghsci.api.dependencies import get_db_gate
from ghsci.api.errors import PipelineRunningError
from ghsci.api.etag import not_modified
from ghsci.api.openapi import content
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked
from ghsci.launch.run_launcher import resolve_paths
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FileAssetId, ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["reports"])

# A report run names one rendering, whose file is named by its inputs: its bytes
# never change, and a new rendering is a new run.
_CACHE_CONTROL = "private, max-age=31536000, immutable"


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
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    missing = NotFoundError(
        "report unavailable",
        context={"project_id": str(project_id), "report_run_id": str(report_run_id)},
    )

    def _locate() -> tuple[Path, str, str]:
        project_backend = open_project_backend_or_404(request, project_id)
        run = project_backend.report_run.get_run(str(report_run_id))
        if run is None or run.status != "succeeded" or run.output_asset_id is None:
            raise missing
        asset = project_backend.file_asset.get(FileAssetId(UUID(run.output_asset_id)))
        project = request.app.state.backend.project_config.get_project(
            ProjectId(project_id)
        )
        path = Path(url2pathname(urlsplit(asset.storage_uri).path))
        return path, run.language, project.name

    path, language, name = await get_db_gate(request).run(
        _locate, label="reports:download"
    )
    # Only the project's own rendered reports leave through this route.
    reports = resolve_paths(request, ProjectId(project_id)).artifact_root / "reports"
    path = path.resolve()
    if not path.is_relative_to(reports.resolve()) or not path.is_file():
        raise missing
    response = FileResponse(
        path,
        # Stat now, so the ETag exists before If-None-Match is read.
        stat_result=path.stat(),
        media_type="application/pdf",
        filename=f"{_safe(name) or 'ghsci'} - spatial report - {language}.pdf",
        content_disposition_type="inline" if view else "attachment",
        headers={
            "Cache-Control": _CACHE_CONTROL,
            # already compressed: gzip would only cost time and drop the
            # Content-Length a download's progress needs
            "Content-Encoding": "identity",
        },
    )
    return not_modified(request, response.headers) or response


def _safe(name: str) -> str:
    """A project name fit for a ``Content-Disposition`` file name."""
    return re.sub(r"[^\w .,()-]+", " ", name).strip()


__all__ = ["router"]
