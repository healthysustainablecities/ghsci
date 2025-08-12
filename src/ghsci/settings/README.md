## Settings and Configuration

This project uses a two-tier configuration system designed for both end users and advanced users:

- User settings (UserConfig): options set via YAML and environment variables. They are validated with Pydantic and are suitable for generating a future configuration UI.
- Core settings (CoreConfig): internal/advanced options and computed constants (e.g., PROJECT_ROOT). These are not typically exposed to end users but can be overridden by skilled users or CI via environment variables.

### Accessing settings

Use the aggregated settings object:

```python
from ghsci.settings import settings

# User config (YAML/env driven)
data_dir = settings.user.data_dir
region = settings.user.region

# Core config (internal/advanced)
root = settings.core.PROJECT_ROOT
```

On startup, you can ensure required directories exist:

```python
from ghsci.settings import settings
settings.user.ensure_directories()
```

### YAML file and environment overrides

- Default config file path: `CONFIG_PATH` env var or `<PROJECT_ROOT>/config.yaml`.
- The YAML file is parsed and validated against the `UserConfig` Pydantic model. No separate jsonschema validation is required.
- Environment variables can override YAML values (Pydantic BaseSettings). Suggested prefix: `G HSCI_`.

### Schema for UI generation

Generate a JSON schema directly from the Pydantic model:

```python
from ghsci.settings.loader import get_config_schema
schema = get_config_schema()
```

This schema can be used to power an admin/web UI for setting configuration properties.

### Testing and overrides

For tests or temporary overrides, use the context manager:

```python
from ghsci.settings import override_settings

with override_settings(region="test", data_dir="/tmp/data"):
    # code here sees the overridden settings
    ...
```

You can also force a reload of settings if the YAML file changes:

```python
from ghsci.settings import reload_settings
reload_settings()
```

### Error semantics for spatial bounds

When specifying bounds, a CRS is required. This is enforced project-wide by `normalize_geometry_input` in `ghsci.spatial.utils.geometry`.

