"""Content-type-aware ``ProjectConfig`` body parser.

JSON and YAML both produce the same validated ``ProjectConfig`` (per
``04_CONFIGURATION_MANAGEMENT.md`` "Configuration surfaces"). The
parser picks the deserializer from ``Content-Type`` and lets the
underlying ``ValidationError`` / ``YamlParseError`` propagate so the
central RFC 9457 handlers render them.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

from ghsci.settings import ProjectConfig
from ghsci.settings.serialization import project_config_from_yaml


class JsonParseError(ValueError):
    """Raised when a request claims JSON but the body isn't decodable. Answered
    as ``request_validation_failed`` (``errors._STATIC_PROBLEMS``)."""


YAML_CONTENT_TYPES = frozenset(
    {"application/yaml", "application/x-yaml", "text/yaml", "text/x-yaml"}
)


def _content_type(request: Request) -> str:
    raw = request.headers.get("content-type", "application/json")
    return raw.split(";", 1)[0].strip().lower()


async def parse_project_config(request: Request) -> ProjectConfig:
    """Decode the request body as ``ProjectConfig``.

    Honors ``Content-Type``; defaults to JSON. Raises:

    - :class:`YamlParseError` for malformed YAML.
    - :class:`pydantic.ValidationError` for any structural problem.
    """

    content_type = _content_type(request)
    body = await request.body()
    try:
        text = body.decode("utf-8") if body else ""
    except UnicodeDecodeError as exc:
        raise JsonParseError("config body is not valid UTF-8") from exc

    if content_type in YAML_CONTENT_TYPES:
        return project_config_from_yaml(text)

    # JSON path. Empty body becomes an empty dict; Pydantic will then
    # produce a normal request_validation_failed error.
    try:
        raw: Any = json.loads(text) if text else {}
    except (ValueError, RecursionError) as exc:
        raise JsonParseError(str(exc)) from exc
    return ProjectConfig.model_validate(raw)
