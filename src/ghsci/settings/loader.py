import yaml
import json
import os
import logging
from pathlib import Path
from jsonschema import validate as js_validate, ValidationError as JSValidationError
from pydantic import ValidationError as PydanticValidationError
from .config import Config
from .core_config import CoreConfig

logger = logging.getLogger(__name__)

# Allow override via environment variables
CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", CoreConfig.PROJECT_ROOT / "config.yaml"))
SCHEMA_PATH = Path(os.environ.get("CONFIG_SCHEMA_PATH", CoreConfig.PROJECT_ROOT / "config_schema.json"))


def load_config(config_path: Path = CONFIG_PATH, schema_path: Path = SCHEMA_PATH) -> Config:
    """
    Load and validate config from YAML config and JSON schema.
    Returns a Config instance.
    Logs the config and schema paths used.
    """
    # logger.info(f"Loading config from: {config_path}")
    # logger.info(f"Using schema: {schema_path}")
    try:
        raw = yaml.safe_load(config_path.read_text())
        schema = json.loads(schema_path.read_text())
        js_validate(instance=raw, schema=schema)
        config = Config(**raw)
        # logger.info("Config loaded and validated successfully.")
        return config
    except (PydanticValidationError, JSValidationError) as e:
        logger.error(f"Config validation error in {config_path} (schema: {schema_path}):\n{e}")
        raise RuntimeError(
            f"Config validation error in {config_path} (schema: {schema_path}):\n{e}"
        ) from e

def validate_config(config_path: Path = CONFIG_PATH, schema_path: Path = SCHEMA_PATH) -> None:
    """
    Validate the config file against the JSON schema. Raises on error.
    Logs the config and schema paths used.
    """
    # logger.info(f"Validating config: {config_path} with schema: {schema_path}")
    raw = yaml.safe_load(config_path.read_text())
    schema = json.loads(schema_path.read_text())
    try:
        js_validate(instance=raw, schema=schema)
        # logger.info("Config validated successfully.")
    except JSValidationError as e:
        logger.error(f"Config validation error in {config_path} (schema: {schema_path}):\n{e}")
        raise

def get_config_schema(schema_path: Path = SCHEMA_PATH) -> dict:
    """
    Return the config JSON schema as a dict (for UI generation).
    Logs the schema path used.
    """
    # logger.info(f"Loading config schema from: {schema_path}")
    return json.loads(schema_path.read_text()) 