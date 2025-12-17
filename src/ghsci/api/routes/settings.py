"""Settings API endpoints."""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from fastapi import APIRouter, Body, HTTPException
from pydantic import ValidationError

logger = logging.getLogger(__name__)

from ghsci.api.models import SettingsResponse
from ghsci.api.utils.serialization import stable_json_sha256
from ghsci.settings import get_settings, reload_settings
from ghsci.settings.config import UserConfig
from ghsci.settings.loader import (
    get_active_project,
    get_config_path,
    get_config_schema,
    get_projects_root,
)
from ghsci.utils.yaml_formatter import format_config_yaml

router = APIRouter()


def format_validation_errors(e: ValidationError) -> str:
    """Format Pydantic ValidationError into a readable error message.

    Args:
        e: Pydantic ValidationError instance

    Returns:
        Formatted error message with field paths, input values, and error details
    """
    errors = e.errors()
    if not errors:
        return str(e)

    error_parts = []
    for error in errors:
        # Get field path (e.g., ['population', 'year'] -> 'population.year')
        loc = error.get("loc", [])
        field_path = " -> ".join(str(l) for l in loc) if loc else "<root>"

        # Get error type and message
        error_type = error.get("type", "unknown")
        error_msg = error.get("msg", "Validation failed")

        # Get input value if available
        input_value = error.get("input", "N/A")
        if isinstance(input_value, (dict, list)):
            input_str = str(input_value)[:100]  # Truncate long values
        else:
            input_str = str(input_value)

        # Get context (constraints, expected values, etc.)
        ctx = error.get("ctx", {})
        context_info = []
        if ctx:
            if "gt" in ctx:
                context_info.append(f"must be > {ctx['gt']}")
            if "ge" in ctx:
                context_info.append(f"must be >= {ctx['ge']}")
            if "lt" in ctx:
                context_info.append(f"must be < {ctx['lt']}")
            if "le" in ctx:
                context_info.append(f"must be <= {ctx['le']}")
            if "expected" in ctx:
                context_info.append(f"expected: {ctx['expected']}")
            if "pattern" in ctx:
                context_info.append(f"must match pattern: {ctx['pattern']}")
            if "allowed_values" in ctx:
                context_info.append(f"allowed values: {ctx['allowed_values']}")

        # Build error message for this field
        error_detail = f"Field '{field_path}': {error_msg} (type: {error_type})"
        error_detail += f"\n  Input value: {input_str}"
        if context_info:
            error_detail += f"\n  Constraints: {', '.join(context_info)}"

        error_parts.append(error_detail)

    return "Validation errors:\n" + "\n\n".join(error_parts)


@router.get("/settings", response_model=SettingsResponse)
async def get_settings_endpoint() -> SettingsResponse:
    """Get application settings."""
    try:
        settings = get_settings()
        active = get_active_project()
        dynamic_config_path = get_config_path()

        print(f"Active project: {active}")

        if active is None or active == "":
            return SettingsResponse(config={})

        # Debug logging
        logger.info(f"Loading settings for active project: {active}")
        logger.info(f"Config path: {dynamic_config_path}")

        # Convert UserConfig to dict, excluding computed properties
        user_config_dict = {}
        for field_name, field_value in settings.user.model_dump().items():
            # Skip computed properties and internal fields
            if not field_name.startswith("_") and field_name != "model_post_init":
                user_config_dict[field_name] = field_value

        # Convert CoreConfig to dict for output directory info
        # core_config_dict = {}
        # for field_name, field_value in settings.core.model_dump().items():
        #     if not field_name.startswith("_") and field_name != "model_post_init":
        #         # Convert Path objects to strings for JSON serialization
        #         if hasattr(field_value, "__fspath__"):
        #             core_config_dict[field_name] = str(field_value)
        #         else:
        #             core_config_dict[field_name] = field_value

        # Get the JSON schema for UserConfig
        # schema = get_config_schema()

        # Compute meta info for UI
        # needs_setup = not dynamic_config_path.exists()

        # Extract current region from user config
        # current_region = None
        # if hasattr(settings.user, "region") and settings.user.region:
        #     if hasattr(settings.user.region, "name"):
        #         current_region = settings.user.region.name

        # meta = {
        #     "activeProject": active,
        #     "configFilePath": str(dynamic_config_path),
        #     "projectsRoot": str(get_projects_root()),
        #     "needsSetup": needs_setup,
        #     "currentRegion": current_region,
        # }

        return SettingsResponse(
            # config=user_config_dict, core=core_config_dict, jsonSchema=schema, meta=meta
            config=user_config_dict
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to load settings: {str(e)}"
        )


@router.put("/settings")
async def update_settings(config_data: dict = Body(...)):
    """Update application settings."""
    # Check if there's an active project - don't create directories if none exists
    active_project = get_active_project()
    if not active_project:
        raise HTTPException(
            status_code=400,
            detail="No active project. Please create and select a project first.",
        )

    try:
        # Filter out core directory fields that users shouldn't modify
        core_fields = ["data_dir", "osm_dir", "population_dir"]
        filtered_config = {k: v for k, v in config_data.items() if k not in core_fields}

        if len(filtered_config) != len(config_data):
            removed_fields = [k for k in config_data.keys() if k in core_fields]
            print(f"Warning: Removed core fields from update: {removed_fields}")

        # Detect and fix incorrectly flattened region fields
        # This can happen if RJSF renders union properties as top-level fields
        # Check for region-specific fields that shouldn't be at top level
        # "place" is unique to PlaceRegion, so if we see it without "region", it's flattened
        has_region_fields = (
            "place" in filtered_config
            or (
                "bounds" in filtered_config
                and isinstance(filtered_config.get("bounds"), list)
            )
            or (
                "file" in filtered_config
                and isinstance(filtered_config.get("file"), str)
                and filtered_config.get("type") == "file"
            )
        )

        if has_region_fields and "region" not in filtered_config:
            logger.warning(
                f"Detected flattened region fields in config data. "
                f"Keys: {list(filtered_config.keys())}. "
                f"Attempting to reconstruct region object."
            )
            # Reconstruct region object based on type
            region_obj = {}
            region_type = filtered_config.pop(
                "type", "place"
            )  # Default to place if type not found

            # Validate type is a valid region type
            if region_type not in ["place", "bounds", "file"]:
                region_type = "place"

            region_obj["type"] = region_type
            region_obj["name"] = "default"  # Always include name field

            if region_type == "place" and "place" in filtered_config:
                region_obj["place"] = filtered_config.pop("place")
            elif region_type == "bounds" and "bounds" in filtered_config:
                region_obj["bounds"] = filtered_config.pop("bounds")
                if "crs" in filtered_config:
                    region_obj["crs"] = filtered_config.pop("crs")
            elif region_type == "file" and "file" in filtered_config:
                region_obj["file"] = filtered_config.pop("file")

            filtered_config["region"] = region_obj

        # Detect and fix incorrectly flattened population fields
        # This can happen if RJSF renders union properties as top-level fields
        # year and resolution together are unique to GHSPOP population provider
        if (
            "year" in filtered_config
            and "resolution" in filtered_config
            and "population" not in filtered_config
        ):
            logger.warning(
                f"Detected flattened population fields (year, resolution) in config data. "
                f"Keys: {list(filtered_config.keys())}. "
                f"Attempting to reconstruct population object."
            )
            # Reconstruct population service object
            population_obj = {}
            # Check for old format (ghspop) or new format (service)
            existing_type = filtered_config.get("type")
            if existing_type == "ghspop":
                # Migrate old format to new format
                population_obj["type"] = "service"
                population_obj["service_url"] = "ghspop"
                filtered_config.pop("type")
            elif existing_type == "service":
                population_obj["type"] = filtered_config.pop("type")
                population_obj["service_url"] = filtered_config.pop(
                    "service_url", "ghspop"
                )
            else:
                # Default to new format
                population_obj["type"] = "service"
                population_obj["service_url"] = "ghspop"
            population_obj["year"] = filtered_config.pop("year")
            population_obj["resolution"] = filtered_config.pop("resolution")
            filtered_config["population"] = population_obj

        # Validate the incoming config data against UserConfig model
        updated_config = UserConfig(**filtered_config)
        validated_snapshot = updated_config.model_dump(mode="json")
        config_hash = stable_json_sha256(validated_snapshot)
        config_loaded_at = datetime.now(timezone.utc).isoformat()

        # Convert Path objects to strings for YAML serialization
        yaml_safe_config = {}
        for key, value in updated_config.model_dump().items():
            if isinstance(value, Path):
                # Convert absolute paths back to relative paths for YAML
                if value.is_absolute():
                    # Try to make it relative to project root
                    try:
                        from ghsci.settings import get_settings

                        settings = get_settings()
                        project_root = settings.core.project_root
                        if value.is_relative_to(project_root):
                            yaml_safe_config[key] = str(value.relative_to(project_root))
                        else:
                            yaml_safe_config[key] = str(value)
                    except:
                        yaml_safe_config[key] = str(value)
                else:
                    yaml_safe_config[key] = str(value)
            else:
                yaml_safe_config[key] = value

        # Save to config.yaml atomically (write temp file then replace)
        # Use the config path from settings to ensure we're writing to the right location
        # Compute config path dynamically to reflect the current active project
        config_path = get_config_path()

        try:
            import os
            import tempfile

            config_dir = config_path.parent
            config_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                delete=False,
                dir=str(config_dir),
                prefix="config.",
                suffix=".yaml",
            ) as tmp:
                tmp_path = Path(tmp.name)
                # Use custom formatter for better YAML structure with comments and spacing
                formatted_yaml = format_config_yaml(yaml_safe_config)
                tmp.write(formatted_yaml)
            os.replace(tmp_path, config_path)
        except Exception as write_err:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to write config.yaml atomically: {str(write_err)}",
            )

        # Reload settings to reflect changes
        reload_settings()

        return {
            "message": "Settings updated successfully and saved to config.yaml",
            "config": validated_snapshot,
            "config_hash": config_hash,
            "config_loaded_at": config_loaded_at,
            "config_file": str(config_path.absolute()),
            "note": "Core directory paths (data_dir, output_dir, osm_dir) are now system-managed and cannot be modified via this endpoint.",
        }
    except ValidationError as e:
        error_detail = format_validation_errors(e)
        logger.error(
            f"Settings validation failed for project {active_project}\n"
            f"Validation errors:\n{error_detail}\n"
            f"Config data keys: {list(config_data.keys())}",
            extra={
                "active_project": active_project,
                "validation_errors": e.errors(),
                "config_data_keys": list(config_data.keys()),
            },
        )
        raise HTTPException(
            status_code=400, detail=f"Invalid configuration:\n\n{error_detail}"
        )
    except Exception as e:
        import traceback

        logger.error(
            f"Failed to update settings for project {active_project}",
            extra={"active_project": active_project, "error": str(e)},
            exc_info=True,
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to update settings: {str(e)}"
        )


@router.post("/settings/reload", response_model=SettingsResponse)
async def reload_settings_endpoint() -> SettingsResponse:
    """Reload settings from disk and return updated configuration.

    This endpoint is useful after project switches to refresh the settings
    without requiring a full page reload.
    """
    try:
        # Trigger settings reload
        reload_settings()

        # Return the updated settings
        return await get_settings_endpoint()
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to reload settings: {str(e)}"
        )


# =============================
# Raw YAML read/write endpoints
# =============================


@router.get("/settings/raw")
async def get_settings_raw() -> dict:
    """Return the raw YAML contents of the active config.yaml (preserves comments)."""
    try:
        config_path = get_config_path()
        if not config_path.exists():
            return {"content": "", "path": str(config_path)}
        content = config_path.read_text()
        return {"content": content, "path": str(config_path)}
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to read raw config.yaml: {e}"
        )


@router.put("/settings/raw")
async def update_settings_raw(payload: dict = Body(...)):
    """Validate and write the raw YAML to config.yaml atomically.

    - Parse YAML to a dict and validate with UserConfig (pydantic)
    - If valid, write the original raw string so comments/formatting are kept
    - Requires an active project to write settings
    """
    # Check if there's an active project - don't create directories if none exists
    active_project = get_active_project()
    if not active_project:
        raise HTTPException(
            status_code=400,
            detail="No active project. Please create and select a project first.",
        )

    try:
        raw = payload.get("content")
        if not isinstance(raw, str):
            raise HTTPException(
                status_code=400, detail="'content' must be a YAML string"
            )

        # Validate YAML syntax and semantics
        try:
            data = yaml.safe_load(raw) or {}
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}")

        try:
            validated = UserConfig(**data)
        except ValidationError as e:
            error_detail = format_validation_errors(e)
            logger.error(
                f"Raw settings validation failed for project {active_project}\n"
                f"Validation errors:\n{error_detail}\n"
                f"YAML keys: {list(data.keys()) if isinstance(data, dict) else []}",
                extra={
                    "active_project": active_project,
                    "validation_errors": e.errors(),
                    "yaml_keys": list(data.keys()) if isinstance(data, dict) else [],
                },
            )
            raise HTTPException(
                status_code=400, detail=f"Invalid configuration:\n\n{error_detail}"
            )

        # Write atomically
        import os
        import tempfile

        config_path = get_config_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            dir=str(config_path.parent),
            prefix="config.",
            suffix=".yaml",
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(raw)
        os.replace(tmp_path, config_path)

        # Reload settings
        reload_settings()
        validated_snapshot = validated.model_dump(mode="json")
        config_hash = stable_json_sha256(validated_snapshot)
        config_loaded_at = datetime.now(timezone.utc).isoformat()
        return {
            "message": "Raw settings updated successfully",
            "path": str(config_path),
            "config_hash": config_hash,
            "config_loaded_at": config_loaded_at,
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback

        logger.error(
            f"Failed to write raw config.yaml for project {active_project}",
            extra={"active_project": active_project, "error": str(e)},
            exc_info=True,
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to write raw config.yaml: {e}"
        )


@router.get("/settings/schema")
async def get_settings_schema() -> dict:
    """Get the JSON schema for UserConfig.

    Returns the Pydantic-generated JSON schema that can be used
    to generate UI forms and validate configuration.
    Does not require an active project.
    """
    try:
        schema = get_config_schema()
        return schema
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to retrieve settings schema: {str(e)}"
        )
