"""Settings API endpoints."""

from fastapi import APIRouter, HTTPException
from ghsci.api.models import SettingsResponse
from ghsci.settings import get_settings, reload_settings
from ghsci.settings.loader import get_config_schema
from ghsci.settings.config import UserConfig
from pydantic import ValidationError
import json
from pathlib import Path
import yaml

router = APIRouter()


@router.get("/settings", response_model=SettingsResponse)
async def get_settings_endpoint() -> SettingsResponse:
    """Get application settings."""
    try:
        settings = get_settings()
        
        # Convert UserConfig to dict, excluding computed properties
        user_config_dict = {}
        for field_name, field_value in settings.user.model_dump().items():
            # Skip computed properties and internal fields
            if not field_name.startswith('_') and field_name != 'model_post_init':
                user_config_dict[field_name] = field_value
        
        # Add core directory information to the response for reference
        # These are now read-only system paths
        user_config_dict.update({
            "_core_paths": {
                "data_dir": str(settings.core.data_dir),
                "output_dir": str(settings.core.output_dir),
                "osm_dir": str(settings.core.osm_dir),
                "population_dir": str(settings.core.population_dir)
            }
        })
        
        # Get the JSON schema for UserConfig
        schema = get_config_schema()
        
        return SettingsResponse(
            config=user_config_dict,
            jsonSchema=schema
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load settings: {str(e)}")


@router.put("/settings")
async def update_settings(config_data: dict):
    """Update application settings."""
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
                        from ghsci.settings.core_config import CoreConfig
                        project_root = CoreConfig().PROJECT_ROOT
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
        
        # Save to config.yaml
        # Use the config path from settings to ensure we're writing to the right location
        from ghsci.settings.loader import CONFIG_PATH
        config_path = CONFIG_PATH
        
        with open(config_path, 'w') as f:
            yaml.dump(yaml_safe_config, f, default_flow_style=False, sort_keys=False)
        
        # Reload settings to reflect changes
        reload_settings()
        
        return {
            "message": "Settings updated successfully and saved to config.yaml", 
            "config": updated_config.model_dump(),
            "config_file": str(config_path.absolute()),
            "note": "Core directory paths (data_dir, output_dir, osm_dir) are now system-managed and cannot be modified via this endpoint."
        }
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=f"Invalid configuration: {str(e)}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update settings: {str(e)}")
