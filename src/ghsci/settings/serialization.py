"""YAML import/export for ``ProjectConfig``.

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md`` "Configuration
surfaces": YAML, web forms, and the YAML editor all flow through one
validation path. The helpers here are the YAML edge of that path.

PyYAML's ``safe_load`` rejects arbitrary tags (no Python object
construction); strict-mode ``ProjectConfig`` rejects unknown fields.
Together that means a YAML file that round-trips through these helpers
is, by construction, a normalized config that the rest of the system
can rely on.
"""

from __future__ import annotations

import json
from typing import Any

import yaml

from ghsci.settings.project_config import ProjectConfig


class YamlParseError(ValueError):
    """Raised when YAML bytes cannot be parsed (separate from validation)."""

    code = "yaml_parse_error"


def project_config_from_yaml(text: str) -> ProjectConfig:
    """Parse + validate a YAML string into a ``ProjectConfig``."""

    try:
        raw: Any = yaml.safe_load(text) if text.strip() else None
    except yaml.YAMLError as exc:
        raise YamlParseError(str(exc)) from exc
    if raw is None:
        raise YamlParseError("empty YAML document")
    if not isinstance(raw, dict):
        raise YamlParseError("top-level YAML node must be a mapping")
    return ProjectConfig.model_validate(raw)


def project_config_to_yaml(config: ProjectConfig) -> str:
    """Serialize a validated ``ProjectConfig`` to deterministic YAML.

    Field order follows the model declaration (``sort_keys=False``);
    block style only (no inline JSON-like flow style) so the output is
    diff-friendly under version control.
    """

    payload: Any = json.loads(config.model_dump_json(by_alias=True))
    return str(
        yaml.safe_dump(
            payload,
            sort_keys=False,
            default_flow_style=False,
            allow_unicode=True,
        )
    )


def project_config_json_to_yaml(config_json: str) -> str:
    """Render a snapshot's already-canonical JSON as YAML for export."""

    payload: Any = json.loads(config_json)
    return str(
        yaml.safe_dump(
            payload,
            sort_keys=False,
            default_flow_style=False,
            allow_unicode=True,
        )
    )
