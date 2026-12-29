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

from ghsci.api.dependencies import get_control_plane
from ghsci.api.map_generation import published_snapshot
from ghsci.catalog.attribution import Credit, read_credits
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import stored_project_config
from ghsci.storage.errors import PreconditionFailedError


def published_generation(
    request: Request, project_id: UUID
) -> tuple[str, ProjectConfig] | None:
    """The current data generation and the settings it was computed with, or
    None before one is published."""
    found = published_snapshot(get_control_plane(request), project_id)
    if found is None:
        return None
    published, snapshot = found
    return published.output.phase_run_id, stored_project_config(snapshot.config_json)


def require_published_generation(
    request: Request, project_id: UUID
) -> tuple[str, ProjectConfig]:
    """``published_generation``, or 409 before one is published."""
    found = published_generation(request, project_id)
    if found is None:
        raise PreconditionFailedError(
            "the project has no published analysis yet",
            context={"project_id": str(project_id)},
        )
    return found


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


__all__ = [
    "credit_links",
    "published_credits",
    "published_generation",
    "require_published_generation",
]
