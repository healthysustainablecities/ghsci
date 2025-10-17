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
    """Resolve active project UUID using precedence: CONFIG_PATH > ACTIVE_PROJECT > .meta.json.

    Returns:
        UUID string of active project, or None if no active project set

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
            active = data.get("activeProjectId")  # Changed from "activeProject"
            # Treat "None" string or empty string as None
            if isinstance(active, str) and active.strip() and active.lower() != "none":
                return active
    except Exception as e:
        logger.warning(f"Failed to read projects meta file {_meta_path()}: {e}")
    return None


def set_active_project(project_id: str | None) -> None:
    """Persist the active project UUID to .meta.json.

    Args:
        project_id: UUID of the project to set as active, or None to clear
    """
    meta_file = _meta_path()
    # Store None as actual None, not string "None"
    meta = {"activeProjectId": project_id if project_id else None}
    try:
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    except Exception as e:
        logger.error(f"Failed to write projects meta file {meta_file}: {e}")
        raise


def get_projects_root() -> Path:
    return _core.projects_root


def get_active_project_name() -> str | None:
    """Get the name of the active project by looking up its UUID.

    Returns:
        Name string of active project, or None if no active project or not found
    """
    project_id = get_active_project()
    if not project_id:
        return None

    try:
        from ghsci.spatial.storage.connection_manager import (
            configure_connection,
            execute,
        )

        # Configure the projects connection
        configure_connection(
            "projects",
            db_url=str(_core.db_url),
            max_memory="2GB",
            threads=2,
            auto_load_spatial=True,
        )

        sql = "SELECT name FROM projects WHERE id = ?"
        result = execute(sql, (project_id,), name="projects", fetchdf=True)

        if result.empty:
            logger.warning(
                f"Active project UUID '{project_id}' not found in projects table"
            )
            return None

        return str(result.iloc[0]["name"])
    except Exception as e:
        logger.error(f"Failed to get project name for UUID '{project_id}': {e}")
        return None


def get_project_id_by_name(project_name: str) -> str | None:
    """Look up project UUID from project name.

    Args:
        project_name: Name of the project

    Returns:
        UUID string of project, or None if not found
    """
    try:
        from ghsci.spatial.storage.connection_manager import (
            configure_connection,
            execute,
        )

        # Configure the projects connection
        configure_connection(
            "projects",
            db_url=str(_core.db_url),
            max_memory="2GB",
            threads=2,
            auto_load_spatial=True,
        )

        sql = "SELECT id FROM projects WHERE name = ?"
        result = execute(sql, (project_name,), name="projects", fetchdf=True)

        if result.empty:
            logger.warning(f"Project '{project_name}' not found in projects table")
            return None

        return str(result.iloc[0]["id"])
    except Exception as e:
        logger.error(f"Failed to get project ID for name '{project_name}': {e}")
        return None


def _resolve_config_path() -> Path:
    # Highest precedence: explicit CONFIG_PATH
    explicit = os.environ.get("CONFIG_PATH")
    if explicit:
        return Path(explicit)

    active_project_id = get_active_project()
    if not active_project_id:
        return _core.projects_root / "NO_ACTIVE_PROJECT" / "config.yaml"

    # Look up project name from UUID
    active_project_name = get_active_project_name()
    if not active_project_name:
        return _core.projects_root / "PROJECT_NOT_FOUND" / "config.yaml"

    return _core.projects_root / active_project_name / "config.yaml"


def get_config_path() -> Path:
    """Get the current config path, resolving it dynamically each time."""
    return _resolve_config_path()


def get_project_output_dir() -> Path:
    """Get the project-specific output directory for the active project."""
    try:
        project_id = get_active_project()
        if project_id:
            project_name = get_active_project_name()
            if project_name:
                projects_root = get_projects_root()
                return projects_root / project_name / "output"
    except Exception:
        pass
    raise RuntimeError("No active project selected. Cannot determine output directory.")


# Keep CONFIG_PATH for backward compatibility, but it's now a function call
CONFIG_PATH = get_config_path()
SCHEMA_PATH = Path(
    os.environ.get("CONFIG_SCHEMA_PATH", _core.PROJECT_ROOT / "config_schema.json")
)


def load_user_config(config_path: Path = None) -> UserConfig:
    """
    Load and validate user config from YAML using Pydantic only.
    """
    try:
        # Use dynamic config path if none provided
        if config_path is None:
            config_path = get_config_path()

        # Promote to info so it appears in runtime logs
        logger.info(f"Loading user config from: {config_path}")
        logger.info(f"Active project: {get_active_project()}")
        logger.info(f"Active project name: {get_active_project_name()}")

        if not config_path.exists():
            # Missing file: return defaults for UI-led setup
            return UserConfig()
        raw = yaml.safe_load(config_path.read_text())

        # Backward-compat shim: infer region.type if missing
        if isinstance(raw, dict):
            region_val = raw.get("region")
            if isinstance(region_val, dict) and "type" not in region_val:
                inferred_type = "bounds"
                if isinstance(region_val.get("file"), str) and region_val.get("file"):
                    inferred_type = "file"
                elif isinstance(region_val.get("place"), str) and region_val.get(
                    "place"
                ):
                    inferred_type = "place"
                region_val["type"] = inferred_type  # mutate in-place
                raw["region"] = region_val

        # Fix null values in string fields that should be empty strings
        if isinstance(raw, dict):
            # Fix region place field - only set default if missing entirely
            region_val = raw.get("region")
            if isinstance(region_val, dict) and region_val.get("type") == "place":
                if "place" not in region_val:
                    region_val[
                        "place"
                    ] = "Turin, Italy"  # Use default instead of empty string

        cfg = UserConfig(**(raw or {}))
        # Eagerly validate region by constructing it (will raise on invalid)
        try:
            region_dict = cfg.region.model_dump()
            # If file type, resolve path relative to project directory
            if region_dict.get("type") == "file" and region_dict.get("file"):
                file_path = Path(region_dict["file"])
                if not file_path.is_absolute():
                    # Resolve relative to project directory (where config.yaml lives)
                    project_dir = config_path.parent
                    resolved_path = project_dir / file_path
                    region_dict["file"] = str(resolved_path)

            RegionFactory.from_settings(region_dict)
        except Exception as e:
            logger.error(f"Invalid region configuration: {e}")
            raise
        return cfg
    except PydanticValidationError as e:
        logger.error(f"Config validation error in {config_path}:\n{e}")
        raise RuntimeError(f"Config validation error in {config_path}:\n{e}") from e


def validate_config(config_path: Path = None) -> None:
    """Validate the config file using Pydantic only. Raises on error."""
    _ = load_user_config(config_path)


def get_config_schema() -> dict:
    """Return the Pydantic-generated JSON schema for UI generation."""
    return UserConfig.model_json_schema()


def materialize_indicator_defaults(
    config_path: Path = None, overwrite: bool = False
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
        # Use dynamic config path if none provided
        if config_path is None:
            config_path = get_config_path()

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
