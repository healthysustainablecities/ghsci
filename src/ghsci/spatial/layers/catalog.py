from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Optional

import yaml

from ghsci.utils.yaml_formatter import format_config_yaml

from .core import Layer
from .io import load_layer, save_layer

logger = logging.getLogger(__name__)


_CATALOG: Dict[str, Layer] = {}


def register_layer(name: str, layer: Layer) -> None:
    _CATALOG[name] = layer


def get_layer(name: str) -> Optional[Layer]:
    return _CATALOG.get(name)


def list_layers() -> Dict[str, str]:
    return {name: layer.kind for name, layer in _CATALOG.items()}


def load_manifest(manifest_path: str | Path) -> int:
    """Load a YAML manifest mapping names to files and register them.

    YAML schema:
      layers:
        name:
          path: /abs/or/relative.parquet|.tif|.graphml
          kind: vector|raster|network
          schema: optional_schema_name
          name: optional_logical_name
    """
    p = Path(manifest_path)
    if not p.exists():
        return 0
    data = yaml.safe_load(p.read_text()) or {}
    layers = data.get("layers", {}) or {}
    count = 0
    for lname, spec in layers.items():
        try:
            path = spec.get("path")
            kind = spec.get("kind")
            schema = spec.get("schema")
            title = spec.get("name", lname)
            layer = load_layer(path, kind=kind, schema=schema, name=title)
            register_layer(lname, layer)
            count += 1
        except Exception as e:
            logger.warning(f"Failed to load layer '{lname}' from manifest: {e}")
    return count


def save_manifest(
    manifest_path: str | Path, *, base_dir: str | Path, formats: Dict[str, str]
) -> Path:
    """Save current in-memory catalog to a YAML manifest and write files.

    - base_dir: directory to write files
    - formats: mapping name -> extension (parquet/tif/graphml)
    """
    base_dir = Path(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    obj = {"layers": {}}
    for name, layer in _CATALOG.items():
        ext = formats.get(name)
        if not ext:
            continue
        out = base_dir / f"{name}.{ext}"
        try:
            save_layer(layer, out)
            obj["layers"][name] = {
                "path": str(out),
                "kind": layer.kind,
                "schema": None,
                "name": layer.name or name,
            }
        except Exception as e:
            logger.warning(f"Failed to save layer '{name}' to {out}: {e}")
    p = Path(manifest_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        format_config_yaml(obj, add_blank_lines=False)
    )  # No blank lines for manifests
    return p


__all__ = [
    "register_layer",
    "get_layer",
    "list_layers",
    "load_manifest",
    "save_manifest",
]
