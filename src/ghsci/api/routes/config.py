"""``/api/v1/config`` endpoints — stateless config helpers (no project state).

- ``POST /validate``: parse a JSON/YAML body through the ``ProjectConfig``
  validation pipeline, return the normalized payload (JSON or YAML per ``Accept``).
- ``POST /annotate``: render a (possibly partial) config to readable, commented
  YAML for the edit/download surface.
- ``GET /schema``: the generated ``ProjectConfig`` JSON Schema — the UI contract
  for the YAML editor (and future schema-driven forms).
"""

from __future__ import annotations

import json
from functools import lru_cache

from fastapi import APIRouter, Request, status
from fastapi.responses import Response

from ghsci.api.body import JsonParseError, parse_project_config
from ghsci.api.etag import etagged_json
from ghsci.settings.examples import las_palmas_example_config
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.serialization import (
    project_config_to_annotated_yaml,
    project_config_to_yaml,
)

router = APIRouter(prefix="/api/v1/config", tags=["config"])

# Like the catalog surface: the schema changes only on app release, so a short
# public cache + ETag is generous (per 17_API_DESIGN.md).
_SCHEMA_CACHE_CONTROL = "public, max-age=300, must-revalidate"


@lru_cache(maxsize=1)
def _project_config_schema() -> dict[str, object]:
    """``ProjectConfig.model_json_schema()`` is a pure function of the class
    definition, but Pydantic rebuilds it on every call (~4.4 ms). The result is
    frozen at import time, so cache it. ``etagged_json`` only serializes the
    payload, never mutates it, so a shared dict is safe."""
    return ProjectConfig.model_json_schema()


@router.post("/validate", status_code=status.HTTP_200_OK)
async def validate_config(request: Request) -> Response:
    """Stateless validation. JSON or YAML in, JSON or YAML out per ``Accept``."""

    config = await parse_project_config(request)
    if "yaml" in request.headers.get("accept", ""):
        return Response(
            content=project_config_to_yaml(config),
            media_type="application/yaml",
        )
    return Response(
        content=config.model_dump_json(by_alias=True),
        media_type="application/json",
    )


@router.post("/annotate", status_code=status.HTTP_200_OK)
async def annotate_config(request: Request) -> Response:
    """Render a (possibly partial) config to readable, commented YAML — the
    "edit / download config as YAML" surface. Stateless and permissive (no
    completeness validation; the draft is partial). Comments come from the single
    ``CONFIG_YAML_COMMENTS`` catalog, with a blank line before each section."""

    body = await request.body()
    try:
        data = json.loads(body) if body else {}
    except json.JSONDecodeError as exc:
        raise JsonParseError(str(exc)) from exc
    if not isinstance(data, dict):
        raise JsonParseError("config body must be a JSON object")
    return Response(
        content=project_config_to_annotated_yaml(data),
        media_type="application/yaml",
    )


@router.get("/schema", status_code=status.HTTP_200_OK)
def config_schema(request: Request) -> Response:
    """The generated JSON Schema (2020-12) for ``ProjectConfig`` — the single UI
    contract for the YAML editor (validation/autocomplete) and future
    schema-driven forms. Generated from the typed model, never hand-authored
    (per 04_CONFIGURATION_MANAGEMENT.md). ETag-cached."""

    return etagged_json(
        _project_config_schema(),
        request,
        cache_control=_SCHEMA_CACHE_CONTROL,
    )


@router.get("/example", status_code=status.HTTP_200_OK)
def example_config(request: Request) -> Response:
    """The canonical bundled Las Palmas example config — the single source of
    truth the web "Open example" flow seeds its draft from. A real,
    current-schema ``ProjectConfig`` by construction (``extra="forbid"``), so it
    can never drift from the model the way the former duplicated TS factory did.
    ETag-cached like ``/schema``."""

    return etagged_json(
        las_palmas_example_config().model_dump(mode="json", by_alias=True),
        request,
        cache_control=_SCHEMA_CACHE_CONTROL,
    )
