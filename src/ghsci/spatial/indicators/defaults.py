"""Utilities to view or export indicator default parameters.

These functions let users see the registry defaults for all indicators and
optionally write them to a YAML file for reference or bootstrapping config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml

from .registry import (
    export_catalog_schema,
    get_indicator,
    get_indicator_schema,
    list_indicators,
)


def get_indicator_defaults() -> Dict[str, Dict[str, Any]]:
    """Return a mapping of indicator_id -> default parameters.

    Defaults come from each indicator's Pydantic params model.
    """
    defaults: Dict[str, Dict[str, Any]] = {}
    for meta in list_indicators():
        spec = get_indicator(meta["id"])  # type: ignore[index]
        # Registry now stores defaults in metadata.parameters (dict)
        defaults[spec.metadata.id] = dict(spec.metadata.parameters)
    return defaults


def render_indicator_defaults_yaml(include_metadata: bool = True) -> str:
    """Render a YAML string showing indicator defaults (and optional metadata)."""
    catalog = list_indicators()
    defaults = get_indicator_defaults()

    data: Dict[str, Any] = {
        "indicators": {iid: defaults[iid] for iid in defaults},
    }
    if include_metadata:
        # Prefer using export_catalog_schema to avoid duplication
        data["indicators_catalog"] = export_catalog_schema()["indicators"]
    return yaml.safe_dump(data, sort_keys=True, allow_unicode=True)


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
    ids = [meta["id"] for meta in list_indicators()]
    return {
        "title": "ghsci indicators",
        "type": "object",
        "properties": {iid: get_indicator_schema(iid) for iid in ids},
    }
