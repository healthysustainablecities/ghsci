# TODO: Data Source/Backend Flexibility and Extensibility

## Current Focus
- The current design prioritizes flexibility for programmers/developers.
- Programmers can add new data source types and backends by subclassing and registering with the appropriate registry decorators.
- Data source and backend selection is driven by Python configuration (not end-user config files).

## Possible Future Extensions (not implemented yet)
- Allow end-users to configure data sources and backends via YAML/JSON config files.
- Add Pydantic models for config validation and schema enforcement.
- Support dynamic plugin loading (e.g., via setuptools entry points) for third-party backends.
- Provide a CLI or GUI for non-technical users to select/configure data sources.
- Document a clear extension API for third-party developers. 