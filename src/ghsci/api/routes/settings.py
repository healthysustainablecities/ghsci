"""Settings API endpoints."""

import json
import logging
from pathlib import Path

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

logger = logging.getLogger(__name__)

from ghsci.api.models import SettingsResponse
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


@router.get("/settings", response_model=SettingsResponse)
async def get_settings_endpoint() -> SettingsResponse:
    """Get application settings."""
    try:
        settings = get_settings()
        active = get_active_project()
        dynamic_config_path = get_config_path()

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
        core_config_dict = {}
        for field_name, field_value in settings.core.model_dump().items():
            if not field_name.startswith("_") and field_name != "model_post_init":
                # Convert Path objects to strings for JSON serialization
                if hasattr(field_value, "__fspath__"):
                    core_config_dict[field_name] = str(field_value)
                else:
                    core_config_dict[field_name] = field_value

        # Get the JSON schema for UserConfig
        schema = get_config_schema()

        # Compute meta info for UI
        needs_setup = not dynamic_config_path.exists()

        # Extract current region from user config
        current_region = None
        if hasattr(settings.user, "region") and settings.user.region:
            if hasattr(settings.user.region, "name"):
                current_region = settings.user.region.name

        meta = {
            "activeProject": active,
            "configFilePath": str(dynamic_config_path),
            "projectsRoot": str(get_projects_root()),
            "needsSetup": needs_setup,
            "currentRegion": current_region,
        }

        return SettingsResponse(
            config=user_config_dict, core=core_config_dict, jsonSchema=schema, meta=meta
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to load settings: {str(e)}"
        )


@router.put("/settings")
async def update_settings(config_data: dict):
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
        core_fields = ["data_dir", "output_dir", "osm_dir", "population_dir"]
        filtered_config = {k: v for k, v in config_data.items() if k not in core_fields}

        if len(filtered_config) != len(config_data):
            removed_fields = [k for k in config_data.keys() if k in core_fields]
            print(f"Warning: Removed core fields from update: {removed_fields}")

        # Validate the incoming config data against UserConfig model
        updated_config = UserConfig(**filtered_config)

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
                        project_root = settings.core.PROJECT_ROOT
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
            "config": updated_config.model_dump(),
            "config_file": str(config_path.absolute()),
            "note": "Core directory paths (data_dir, output_dir, osm_dir) are now system-managed and cannot be modified via this endpoint.",
        }
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=f"Invalid configuration: {str(e)}")
    except Exception as e:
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
async def update_settings_raw(payload: dict):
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
            _ = UserConfig(**data)
        except ValidationError as e:
            raise HTTPException(
                status_code=400, detail=f"Invalid configuration: {str(e)}"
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
        return {
            "message": "Raw settings updated successfully",
            "path": str(config_path),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to write raw config.yaml: {e}"
        )
