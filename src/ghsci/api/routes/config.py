"""``/api/v1/config`` endpoints — stateless config helpers (no project state).

- ``POST /validate``: parse a JSON/YAML body through the ``ProjectConfig``
  validation pipeline, return the normalized payload (JSON or YAML per ``Accept``).
- ``POST /annotate``: render a (possibly partial) config to readable, commented
  YAML for the edit/download surface.
- ``GET /schema``: the generated ``ProjectConfig`` JSON Schema — the UI contract
  for the YAML editor (and future schema-driven forms).
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Body, Request, status
from fastapi.responses import Response

from ghsci.api.body import YAML_CONTENT_TYPES, parse_project_config
from ghsci.api.dependencies import get_gtfs_link_keys
from ghsci.api.etag import NOT_MODIFIED, PUBLIC_SHORT, etagged_json
from ghsci.api.openapi import content
from ghsci.api.vocabulary import LocaleDep, localized_schema
from ghsci.settings.gtfs_links import without_link_keys
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.serialization import (
    project_config_to_annotated_yaml,
    project_config_to_yaml,
)

router = APIRouter(prefix="/api/v1/config", tags=["config"])


@lru_cache(maxsize=1)
def _project_config_schema() -> dict[str, object]:
    """``ProjectConfig.model_json_schema()`` is a pure function of the class
    definition, but Pydantic rebuilds it on every call (~4.4 ms). The result is
    frozen at import time, so cache it. ``etagged_json`` only serializes the
    payload, never mutates it, so a shared dict is safe."""
    return ProjectConfig.model_json_schema()


def _prefers_yaml(accept: str) -> bool:
    """Return True when the client's ``Accept`` header prefers YAML over JSON.

    Follows RFC 9110 §12.4.2 specificity (exact media type > ``type/*`` > ``*/*``)
    and ``q=`` quality weights in ``[0.0, 1.0]``, defaulting to JSON on ties.
    """
    exact_json: float | None = None
    exact_yaml: float | None = None
    app_wildcard: float | None = None
    any_wildcard: float | None = None

    for raw_part in accept.split(","):
        part = raw_part.strip()
        if not part:
            continue
        media, *params = (segment.strip() for segment in part.split(";"))
        q = 1.0
        for param in params:
            if param.lower().startswith("q="):
                try:
                    parsed = float(param[2:].strip())
                    q = (
                        parsed
                        if math.isfinite(parsed) and 0.0 <= parsed <= 1.0
                        else 0.0
                    )
                except ValueError:
                    q = 0.0
        media_lower = media.lower()
        if media_lower in YAML_CONTENT_TYPES:
            exact_yaml = q if exact_yaml is None else max(exact_yaml, q)
        elif media_lower == "application/json":
            exact_json = q if exact_json is None else max(exact_json, q)
        elif media_lower == "application/*":
            app_wildcard = q if app_wildcard is None else max(app_wildcard, q)
        elif media_lower == "*/*":
            any_wildcard = q if any_wildcard is None else max(any_wildcard, q)

    if exact_yaml is None or exact_yaml <= 0.0:
        return False
    if exact_json is not None:
        return exact_yaml > exact_json
    wildcard_q = (
        app_wildcard
        if app_wildcard is not None
        else any_wildcard
        if any_wildcard is not None
        else 0.0
    )
    return exact_yaml >= wildcard_q


@router.post(
    "/validate",
    status_code=status.HTTP_200_OK,
    # The normalized config, as JSON or YAML per `Accept`.
    response_class=Response,
    responses={200: content("application/json", "application/yaml")},
    # This endpoint deliberately CANNOT take a typed body parameter: it
    # accepts JSON or YAML by Content-Type. openapi_extra documents the
    # request shape so the generated client carries a body type instead of
    # `never`. ProjectConfig is not a component schema anywhere in the spec
    # (no typed route consumes it whole), so the body is documented as a
    # free-form object; GET /api/v1/config/schema serves the authoritative
    # JSON Schema.
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "A ProjectConfig document; the authoritative "
                            "JSON Schema is served by GET /api/v1/config/schema."
                        ),
                    }
                },
                "application/yaml": {"schema": {"type": "string"}},
            },
        }
    },
)
async def validate_config(request: Request) -> Response:
    """Stateless validation. JSON or YAML in, JSON or YAML out per ``Accept``."""

    config = await parse_project_config(request)
    if _prefers_yaml(request.headers.get("accept", "")):
        return Response(
            content=project_config_to_yaml(config),
            media_type="application/yaml",
        )
    return Response(
        content=config.model_dump_json(by_alias=True),
        media_type="application/json",
    )


@router.post(
    "/annotate",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={200: content("application/yaml")},
)
async def annotate_config(
    request: Request,
    # Deliberately an arbitrary partial dict: the draft is permissive by design.
    data: Annotated[dict[str, Any] | None, Body()] = None,
) -> Response:
    """Render a (possibly partial) config to readable, commented YAML — the
    "edit / download config as YAML" surface. Stateless and permissive (no
    completeness validation; the draft is partial). Comments come from the single
    ``CONFIG_YAML_COMMENTS`` catalog, with a blank line before each section.

    A pasted link is rendered without its query string (its key) when the server
    keeps link keys apart: the page may still hold the link as pasted, and its
    key is the project's, kept by the save. Without a ring, a link saved with its
    key before is the one copy of it, so the YAML edited here keeps it."""

    data = data or {}
    if get_gtfs_link_keys(request).kept:
        data = without_link_keys(data)[0]
    try:
        rendered = project_config_to_annotated_yaml(data)
    except ValueError as exc:
        from fastapi.exceptions import RequestValidationError

        raise RequestValidationError(
            [{"loc": ("body",), "msg": str(exc), "type": "value_error"}]
        ) from exc
    return Response(
        content=rendered,
        media_type="application/yaml",
    )


@router.get("/schema", status_code=status.HTTP_200_OK, responses=NOT_MODIFIED)
def config_schema(request: Request, locale: LocaleDep) -> Response:
    """The generated JSON Schema (2020-12) for ``ProjectConfig`` — the single UI
    contract for the YAML editor (validation/autocomplete) and the schema-driven
    forms, whose field titles and descriptions arrive in the reader's language.
    Generated from the typed model, never hand-authored
    (per 04_CONFIGURATION_MANAGEMENT.md). ETag-cached."""

    return etagged_json(
        localized_schema(_project_config_schema(), locale),
        request,
        cache_control=PUBLIC_SHORT,
        language=locale,
    )
