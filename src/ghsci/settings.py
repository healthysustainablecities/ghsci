from pathlib import Path
import json
import yaml

from jsonschema import validate as js_validate, ValidationError as JSValidationError
from pydantic_settings import BaseSettings
from pydantic import ValidationError as PydanticValidationError

# 1) Paths to config files
ROOT = Path(__file__).resolve().parent.parent.parent
YAML_PATH   = ROOT / "config.yaml"
SCHEMA_PATH = ROOT / "config_schema.json"

# 2) Load and JSON-Schema-validate
_raw = yaml.safe_load(YAML_PATH.read_text())

try:
    schema = json.loads(SCHEMA_PATH.read_text())
    js_validate(instance=_raw, schema=schema)
except JSValidationError as e:
    raise RuntimeError(f"Config schema error: {e.message}") from e

# 3) Define your Pydantic Settings
class Settings(BaseSettings): 
    project_root: Path = Path(ROOT)
    data_dir:      Path
    OSM_dir:      Path
    output_dir:    Path 
    working_dir:    Path
    db_dir:    Path
    migrations_dir: Path  
    osm_extract_file: Path
    db_url:        str
    debug:         bool = False
    
# 4) Instantiate with the YAML values (env vars still override if you like)
try:
    settings = Settings(**_raw)
except PydanticValidationError as e:
    raise RuntimeError(f"Pydantic validation error:\n{e}") from e
