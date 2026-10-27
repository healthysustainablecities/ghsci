"""The credits of a project's published figures, for the API's readers.

The registry is ``ghsci.catalog.attribution``; this module only finds what it
reads for the map and the downloads: the current data generation (the
data-preparation output the map is built from) and the settings it was computed
with, read from the workflow publication chain as the indicator list reads
them. Before any generation is published the registry reads the project
database alone, which names no timetable.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import Request

from ghsci.catalog.attribution import Credit, read_credits
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId


def published_generation(
    request: Request, project_id: UUID
) -> tuple[str, ProjectConfig] | None:
    """The current data generation and the settings it was computed with, or
    None before one is published."""
    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return None
    state = plane.phase_output.get_current(str(project_id), "", "data_preparation")
    output = plane.phase_output.get_output(state.current_output_id) if state else None
    phase = plane.workflow.get_phase(output.phase_run_id) if output else None
    workflow = plane.workflow.get_workflow(phase.workflow_run_id) if phase else None
    if output is None or workflow is None or workflow.config_snapshot_id is None:
        return None
    try:
        snapshot = request.app.state.backend.project_config.get_snapshot(
            ConfigSnapshotId(UUID(workflow.config_snapshot_id))
        )
    except NotFoundError:
        return None
    return output.phase_run_id, project_config_from_stored_json(snapshot.config_json)


def published_credits(
    request: Request, project_id: UUID, project_backend: Any
) -> list[Credit]:
    """The credits of the figures the project publishes now."""
    published = published_generation(request, project_id)
    generation, project = published if published else (None, None)
    return read_credits(project_backend, data_generation=generation, project=project)


def credit_links(credits: list[Credit], project_id: UUID) -> str:
    """An HTTP ``Link`` header (RFC 8288) for a download whose format has no
    place for metadata (CSV): each licence that has an address, titled with the
    credit it belongs to, and the project's credits in full as the file's
    ``describedby`` (the way CSV on the Web points a table to its metadata)."""
    links = [
        f'<{c.licence_url}>; rel="license"; '
        f"title*=UTF-8''{quote(f'{c.attribution} ({c.licence})', safe='')}"
        for c in credits
        if c.licence_url
    ]
    links.append(
        f'</api/v1/projects/{project_id}/attribution>; rel="describedby"; '
        'type="application/json"'
    )
    return ", ".join(links)


__all__ = ["credit_links", "published_credits", "published_generation"]
