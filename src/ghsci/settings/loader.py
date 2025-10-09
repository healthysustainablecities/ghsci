import json
import logging
import os
from pathlib import Path

import yaml
from pydantic import ValidationError as PydanticValidationError

from ghsci.spatial.region.RegionFactory import RegionFactory

from .config import UserConfig
from .core_config import CoreConfig

logger = logging.getLogger(__name__)

# Allow override via environment variables and active project selection
_core = CoreConfig()


def _meta_path() -> Path:
    return _core.projects_root / ".meta.json"


def get_active_project() -> str | None:
    """Resolve active project using precedence: CONFIG_PATH > ACTIVE_PROJECT > .meta.json.

    Note: If CONFIG_PATH is set, we return None to indicate explicit path is used.
    """
    if os.environ.get("CONFIG_PATH"):
        return None
    env_active = os.environ.get("ACTIVE_PROJECT")
    if env_active:
        return env_active
    try:
        meta_file = _meta_path()
        if meta_file.exists():
            data = json.loads(meta_file.read_text() or "{}")
            active = data.get("activeProject")
            if isinstance(active, str) and active.strip():
                return active
    except Exception as e:
        logger.warning(f"Failed to read projects meta file {_meta_path()}: {e}")
    return None


def set_active_project(name: str | None) -> None:
    """Persist the active project to .meta.json."""
    meta_file = _meta_path()
    meta = {"activeProject": name}
    try:
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    except Exception as e:
        logger.error(f"Failed to write projects meta file {meta_file}: {e}")
        raise


def get_projects_root() -> Path:
    return _core.projects_root


def _resolve_config_path() -> Path:
    # Highest precedence: explicit CONFIG_PATH
    explicit = os.environ.get("CONFIG_PATH")
    if explicit:
        return Path(explicit)

    active = get_active_project()
    if not active:
        # No active project set yet; point to a non-existing default under projects_root
        # UI can detect missing file and drive first-run flow
        return _core.projects_root / "default" / "config.yaml"
    return _core.projects_root / active / "config.yaml"


CONFIG_PATH = _resolve_config_path()
SCHEMA_PATH = Path(
    os.environ.get("CONFIG_SCHEMA_PATH", _core.PROJECT_ROOT / "config_schema.json")
)


def load_user_config(config_path: Path = CONFIG_PATH) -> UserConfig:
    """
    Load and validate user config from YAML using Pydantic only.
    """
    try:
        if not config_path.exists():
            # Missing file: return defaults for UI-led setup
            return UserConfig()
        raw = yaml.safe_load(config_path.read_text())

        # Backward-compat shim: infer region.type if missing
        if isinstance(raw, dict):
            region_val = raw.get("region")
            if isinstance(region_val, dict) and "type" not in region_val:
                inferred_type = "bounds"
                if isinstance(region_val.get("polygon_file"), str) and region_val.get(
                    "polygon_file"
                ):
                    inferred_type = "polygon_file"
                elif isinstance(region_val.get("place_name"), str) and region_val.get(
                    "place_name"
                ):
                    inferred_type = "place_name"
                region_val["type"] = inferred_type  # mutate in-place
                raw["region"] = region_val

        cfg = UserConfig(**(raw or {}))
        # Eagerly validate region by constructing it (will raise on invalid)
        try:
            region_dict = cfg.region.model_dump()
            # If polygon_file type, resolve path relative to project directory
            if region_dict.get("type") == "polygon_file" and region_dict.get(
                "polygon_file"
            ):
                polygon_path = Path(region_dict["polygon_file"])
                if not polygon_path.is_absolute():
                    # Resolve relative to project directory (where config.yaml lives)
                    project_dir = config_path.parent
                    resolved_path = project_dir / polygon_path
                    region_dict["polygon_file"] = str(resolved_path)

            RegionFactory.from_settings(region_dict)
        except Exception as e:
            logger.error(f"Invalid region configuration: {e}")
            raise
        return cfg
    except PydanticValidationError as e:
        logger.error(f"Config validation error in {config_path}:\n{e}")
        raise RuntimeError(f"Config validation error in {config_path}:\n{e}") from e


def bootstrap_default_project(default_name: str = "default") -> Path | None:
    """Create a default project if none exist and set it active.

    Returns the created config path or None if not created.
    """
    root = get_projects_root()
    try:
        # If any project with config.yaml exists, do nothing
        if root.exists():
            for child in root.iterdir():
                if child.is_dir() and (child / "config.yaml").exists():
                    return None

        # Create default project structure
        project_dir = root / default_name
        data_dir = project_dir / "data"
        (data_dir / "osm").mkdir(parents=True, exist_ok=True)
        (data_dir / "population").mkdir(parents=True, exist_ok=True)
        (project_dir / "output").mkdir(parents=True, exist_ok=True)

        cfg_path = project_dir / "config.yaml"
        if not cfg_path.exists():
            template = {
                "region": {
                    "type": "bounds",
                    "name": default_name,
                    "bounds": [0.0, 0.0, 1.0, 1.0],
                    "crs": "EPSG:4326",
                },
                "network": {},
                "raster": {},
                "population": {"type": "ghspop", "year": 2025, "resolution": "3ss"},
                "osm": {"extract_file": "extract.pbf"},
                "pois": {"pois_file": "osm_pois_definition.csv"},
            }
            cfg_path.write_text(
                yaml.safe_dump(template, sort_keys=False, allow_unicode=True)
            )

        # Set active and refresh CONFIG_PATH
        set_active_project(default_name)
        global CONFIG_PATH
        CONFIG_PATH = _resolve_config_path()
        return cfg_path
    except Exception as e:
        logger.error(f"Failed to bootstrap default project in {root}: {e}")
        return None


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
