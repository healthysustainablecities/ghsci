"""``/api/v1/config`` endpoints — stateless config helpers.

Currently houses ``POST /api/v1/config/validate``: parses a JSON or
YAML body, runs the ``ProjectConfig`` validation pipeline, and returns
the normalized payload (in JSON or YAML, per ``Accept``). Useful for
the YAML editor + form-preview surfaces in M11.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import Response

from ghsci.api.body import parse_project_config
from ghsci.settings.serialization import project_config_to_yaml

router = APIRouter(prefix="/api/v1/config", tags=["config"])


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
