import json
import logging
import os
from pathlib import Path

import yaml
from pydantic import ValidationError as PydanticValidationError

from ghsci.spatial.region.RegionFactory import RegionFactory
from ghsci.utils.yaml_formatter import format_config_yaml

from .config import UserConfig
from .core_config import CoreConfig

logger = logging.getLogger(__name__)

_core: CoreConfig | None = None


def _get_core() -> CoreConfig:
    """Lazy CoreConfig initialization (avoid import-time side effects)."""
    global _core
    if _core is None:
        _core = CoreConfig()
    return _core


def _meta_path() -> Path:
    return _get_core().projects_root / ".meta.json"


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
    return _get_core().projects_root


# Cache to prevent repeated database queries during module initialization
_project_name_cache: dict[str, str | None] = {}


def get_active_project_name() -> str | None:
    """Get the name of the active project by looking up its UUID.

    WARNING: API/UI-only helper. This depends on global active-project selection.
    Do not use during job execution; execution must rely on runs.context snapshots.

    Returns:
        Name string of active project, or None if no active project or not found
    """
    project_id = get_active_project()
    if not project_id:
        return None

    # Check cache first to prevent repeated queries during initialization
    if project_id in _project_name_cache:
        return _project_name_cache[project_id]

    try:
        from ghsci.db.conn import execute_read

        # Local import to break cycle
        from ghsci.settings.loader import get_project_id_by_name

        sql = "SELECT name FROM projects WHERE id = ?"
        result = execute_read(sql, (project_id,))

        if result.empty:
            logger.warning(
                f"Active project UUID '{project_id}' not found in projects table"
            )
            _project_name_cache[project_id] = None
            return None

        name = str(result.iloc[0]["name"])
        _project_name_cache[project_id] = name
        return name
    except Exception as e:
        logger.error(f"Failed to get project name for UUID '{project_id}': {e}")
        # Don't cache errors - allow retry on next call
        return None


def get_project_id_by_name(project_name: str) -> str | None:
    """Look up project UUID from project name.

    Args:
        project_name: Name of the project

    Returns:
        UUID string of project, or None if not found
    """
    try:
        from ghsci.db.conn import execute_read

        sql = "SELECT id FROM projects WHERE name = ?"
        result = execute_read(sql, (project_name,))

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
        return _get_core().projects_root / "NO_ACTIVE_PROJECT" / "config.yaml"

    # Look up project name from UUID
    active_project_name = get_active_project_name()
    if not active_project_name:
        return _get_core().projects_root / "PROJECT_NOT_FOUND" / "config.yaml"

    return _get_core().projects_root / active_project_name / "config.yaml"


def get_config_path() -> Path:
    """Get the current config path, resolving it dynamically each time."""
    return _resolve_config_path()


def _migrate_config_to_unified_pattern(raw: dict) -> None:
    """Migrate old config format to unified pattern: type: "file" | "service" with service_url.

    Migrates:
    - OSM: type "overpass" → type "service" with service_url "overpass"
    - Population: type "ghspop" → type "service" with service_url "ghspop"
    - Network: missing type → type "service" with service_url "osmnx" (preserve all existing params)

    Args:
        raw: Raw config dictionary (modified in-place)
    """
    # Migrate OSM section
    osm = raw.get("osm")
    if isinstance(osm, dict):
        osm_type = osm.get("type")
        if osm_type == "overpass":
            logger.info(
                "Migrating OSM config: type 'overpass' → type 'service' with service_url 'overpass'"
            )
            osm["type"] = "service"
            osm["service_url"] = "overpass"
        elif osm_type == "service" and "service_url" not in osm:
            # Already migrated type but missing service_url, add default
            logger.info("Migrating OSM config: adding default service_url 'overpass'")
            osm["service_url"] = "overpass"

    # Migrate Population section
    population = raw.get("population")
    if isinstance(population, dict):
        pop_type = population.get("type")
        if pop_type == "ghspop":
            logger.info(
                "Migrating Population config: type 'ghspop' → type 'service' with service_url 'ghspop'"
            )
            population["type"] = "service"
            population["service_url"] = "ghspop"
        elif pop_type == "service" and "service_url" not in population:
            # Already migrated type but missing service_url, add default
            logger.info(
                "Migrating Population config: adding default service_url 'ghspop'"
            )
            population["service_url"] = "ghspop"

    # Migrate Network section
    network = raw.get("network")
    if isinstance(network, dict):
        network_type = network.get("type")
        if network_type is None:
            # No type field - this is the old format, migrate to service
            logger.info(
                "Migrating Network config: adding type 'service' with service_url 'osmnx'"
            )
            network["type"] = "service"
            network["service_url"] = "osmnx"
            # Preserve all existing network parameters (network_type, walk_speed_kmh, etc.)
        elif network_type == "service" and "service_url" not in network:
            # Already migrated type but missing service_url, add default
            logger.info("Migrating Network config: adding default service_url 'osmnx'")
            network["service_url"] = "osmnx"

    # Migrate POIs section
    pois = raw.get("pois")
    if isinstance(pois, dict):
        pois_type = pois.get("type")
        if pois_type is None:
            # No type field - this is the old format
            if "file" in pois and pois.get("file"):
                # If file exists, preserve as file type
                logger.info(
                    "Migrating POIs config: adding type 'file' (file field exists)"
                )
                pois["type"] = "file"
            else:
                # No file, migrate to custom tags (no remote service for POIs in current schema)
                logger.info("Migrating POIs config: adding type 'custom' (inline tags)")
                pois["type"] = "custom"
                # If legacy configs stored service_url, drop it (schema does not support it).
                pois.pop("service_url", None)
        elif pois_type == "service":
            # Legacy invalid value: migrate to supported union type.
            logger.info(
                "Migrating POIs config: type 'service' → type 'custom' (dropping service_url)"
            )
            pois["type"] = "custom"
            pois.pop("service_url", None)
        elif pois_type == "custom":
            # Ensure we don't carry legacy keys that aren't part of the schema.
            pois.pop("service_url", None)
        elif pois_type == "file":
            # Ensure we don't carry legacy keys that aren't part of the schema.
            pois.pop("service_url", None)
        # No other POIs migration rules: schema only supports type in {"file","custom"}.


def get_project_dir() -> Path | None:
    """Get the project directory for the active project.

    WARNING: API/UI-only helper. This depends on global active-project selection.
    Do not use during job execution; execution must rely on runs.context snapshots.

    Returns:
        Path to project directory, or None if no active project
    """
    try:
        project_id = get_active_project()
        if project_id:
            project_name = get_active_project_name()
            if project_name:
                return get_projects_root() / project_name
    except Exception as e:
        logger.error(f"Failed to get project directory for active project: {e}")
    return None


def get_output_dir() -> Path:
    """Get the project-specific output directory for the active project.

    WARNING: API/UI-only helper. This depends on global active-project selection.
    Do not use during job execution; execution must rely on runs.context snapshots.
    """
    project_dir = get_project_dir()
    if project_dir:
        return project_dir / "output"
    raise RuntimeError("No active project selected. Cannot determine output directory.")


def get_project_region_name() -> str:
    """Compatibility helper: return active project's region.name.

    WARNING: API/UI-only helper. Depends on active project selection and reads config.yaml.
    Do not use during job execution; execution must rely on runs.context snapshots.
    """
    cfg = load_user_config()
    region = getattr(cfg, "region", None)
    name = getattr(region, "name", None) if region is not None else None
    return str(name or "").strip() or "default"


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

        # Migrate old config format to unified pattern (type: "file" | "service" with service_url)
        if isinstance(raw, dict):
            _migrate_config_to_unified_pattern(raw)

        cfg = UserConfig(**(raw or {}))
        # Eagerly validate region by constructing it (will raise on invalid)
        try:
            region_dict = cfg.region.model_dump()
            # Resolve relative region.file paths relative to the config directory (project directory).
            RegionFactory.from_settings(region_dict, base_dir=config_path.parent)
        except Exception as e:
            logger.error(f"Invalid region configuration: {e}")
            raise

        # Validate + normalize sample_points (if present).
        # IMPORTANT: resolve paths at config-load time so jobs snapshot absolute paths and do not
        # need any active-project/path-resolution logic during execution.
        if (
            cfg.sample_points is not None
            and getattr(cfg.sample_points, "type", None) == "file"
        ):
            project_dir = config_path.parent
            sampling_dir = (project_dir / "data" / "sampling").resolve()

            file_val = getattr(cfg.sample_points, "file", None)
            if not isinstance(file_val, str) or not file_val.strip():
                raise RuntimeError(
                    "sample_points.type=file requires a non-empty 'file' path"
                )

            candidate = Path(file_val)
            resolved = (
                candidate if candidate.is_absolute() else (project_dir / candidate)
            )
            resolved = resolved.resolve()

            # Enforce convention: sample points must live under <project>/data/sampling/
            try:
                _ = resolved.relative_to(sampling_dir)
            except Exception as e:
                raise RuntimeError(
                    "sample_points.file must be located under data/sampling/ "
                    f"(got: {resolved}, expected under: {sampling_dir})"
                ) from e

            if not resolved.exists():
                raise RuntimeError(f"sample_points.file does not exist: {resolved}")

            # Store the resolved absolute path back into the config model so the run snapshot
            # contains an absolute path.
            cfg.sample_points.file = str(resolved)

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
        from ghsci.spatial.indicators.registry import list_indicators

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
                "year": 2020,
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

        for indicator_id, schema in list_indicators().items():
            if overwrite or indicator_id not in indicators_section:
                # Use schema.parameters directly (dict of ParameterSchema objects)
                # Convert ParameterSchema to dict for YAML serialization
                params_dict = {}
                if schema.parameters:
                    for param_name, param_schema in schema.parameters.items():
                        # Extract default value if available
                        if (
                            hasattr(param_schema, "default")
                            and param_schema.default is not None
                        ):
                            params_dict[param_name] = param_schema.default
                        elif (
                            isinstance(param_schema, dict) and "default" in param_schema
                        ):
                            params_dict[param_name] = param_schema["default"]
                indicators_section[indicator_id] = params_dict

        data["indicators"] = indicators_section
        config_path.write_text(format_config_yaml(data, add_blank_lines=True))
        return config_path
    except Exception as e:
        logger.error(
            f"Failed to materialize indicator defaults into {config_path}: {e}"
        )
        raise
