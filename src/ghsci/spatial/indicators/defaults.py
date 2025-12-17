"""Utilities to view or export indicator default parameters.

These functions let users see the registry defaults for all indicators and
optionally write them to a YAML file for reference or bootstrapping config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from ghsci.utils.yaml_formatter import format_config_yaml

from .registry import get_indicator_schema, list_indicators


def get_indicator_defaults() -> Dict[str, Dict[str, Any]]:
    """Return a mapping of indicator_id -> default parameters.

    Defaults come from each indicator's Pydantic params model.
    """
    defaults: Dict[str, Dict[str, Any]] = {}
    for indicator_id, schema in list_indicators().items():
        # Registry stores defaults in schema.parameters (dict, may be None)
        defaults[indicator_id] = dict(schema.parameters) if schema.parameters else {}
    return defaults


def render_indicator_defaults_yaml(include_metadata: bool = True) -> str:
    """Render a YAML string showing indicator defaults (and optional metadata)."""
    catalog = list_indicators()
    defaults = get_indicator_defaults()

    data: Dict[str, Any] = {
        "indicators": {iid: defaults[iid] for iid in defaults},
    }
    if include_metadata:
        # Include schema information from catalog
        data["indicators_catalog"] = {
            indicator_id: {
                "id": schema.id,
                "name": schema.name,
                "description": schema.description,
                "version": schema.version,
                "output_type": schema.output_type,
                "output_format": schema.output_format,
            }
            for indicator_id, schema in catalog.items()
        }
    return format_config_yaml(data, add_blank_lines=True)


def write_indicator_defaults_yaml(
    path: str | Path, include_metadata: bool = True
) -> Path:
    """Write the indicator defaults YAML to a file and return the path."""
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        render_indicator_defaults_yaml(include_metadata=include_metadata)
    )
    return output_path


def get_consolidated_schema() -> Dict[str, Any]:
    """Return a consolidated JSON Schema that merges all indicators' schemas.

    Uses the public registry API to fetch each indicator's schema.
    """
    indicator_ids = list(list_indicators().keys())
    return {
        "title": "ghsci indicators",
        "type": "object",
        "properties": {iid: get_indicator_schema(iid) for iid in indicator_ids},
    }
