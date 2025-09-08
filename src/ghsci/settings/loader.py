import json
import logging
import os
from pathlib import Path

import yaml
from pydantic import ValidationError as PydanticValidationError

from .config import UserConfig
from .core_config import CoreConfig

logger = logging.getLogger(__name__)

# Allow override via environment variables
_core = CoreConfig()
CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", _core.PROJECT_ROOT / "config.yaml"))
SCHEMA_PATH = Path(
    os.environ.get("CONFIG_SCHEMA_PATH", _core.PROJECT_ROOT / "config_schema.json")
)


def load_user_config(config_path: Path = CONFIG_PATH) -> UserConfig:
    """
    Load and validate user config from YAML using Pydantic only.
    """
    try:
        raw = yaml.safe_load(config_path.read_text())
        return UserConfig(**(raw or {}))
    except PydanticValidationError as e:
        logger.error(f"Config validation error in {config_path}:\n{e}")
        raise RuntimeError(f"Config validation error in {config_path}:\n{e}") from e


def validate_config(config_path: Path = CONFIG_PATH) -> None:
    """Validate the config file using Pydantic only. Raises on error."""
    _ = load_user_config(config_path)


def get_config_schema() -> dict:
    """Return the Pydantic-generated JSON schema for UI generation."""
    return UserConfig.model_json_schema()


def materialize_indicator_defaults(
    config_path: Path = CONFIG_PATH, overwrite: bool = False
) -> Path:
    """
    Ensure config.yaml lists all registered indicators with their default parameters.

    - Reads the current YAML (or creates a new structure).
    - Adds an `indicators:` mapping if missing.
    - For each registered indicator id, inserts a mapping of its default
      parameters from the registry, unless already present (unless overwrite=True).
    - Writes the merged YAML back to disk and returns the path.
    """
    try:
        try:
            data = yaml.safe_load(config_path.read_text()) or {}
        except FileNotFoundError:
            data = {}

        # Import lazily to avoid heavy imports during normal config loads
        from ghsci.spatial.indicators.registry import get_indicator, list_indicators

        # Ensure shared namespaces exist with sensible defaults, without overwriting
        shared_defaults = {
            "network": {
                "neighbourhood_distance_m": 1000,
                "timeout_s": 60,
                "retries": 2,
                "network_type": "walk",
            },
            "grid": {
                "cell_size_m": 100,
            },
            "population": {
                "year": 2025,
            },
        }

        for section, defaults in shared_defaults.items():
            section_map = data.get(section) or {}
            if overwrite:
                section_map = {**defaults, **section_map}
            else:
                # Only fill missing keys
                for k, v in defaults.items():
                    section_map.setdefault(k, v)
            data[section] = section_map

        indicators_section = data.get("indicators") or {}

        for meta in list_indicators():
            spec = get_indicator(meta["id"])  # type: ignore[index]
            if overwrite or spec.id not in indicators_section:
                indicators_section[spec.id] = spec.params_model().model_dump()

        data["indicators"] = indicators_section
        config_path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        )
        return config_path
    except Exception as e:
        logger.error(
            f"Failed to materialize indicator defaults into {config_path}: {e}"
        )
        raise
