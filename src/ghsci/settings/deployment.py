"""``DeploymentConfig`` — Layer A1 (operator-tunable knobs).

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``. Loaded once at
process start. Environment variables (``GHSCI_*`` prefix, nested
delimiter ``__``) take precedence over any ``deployment.yml`` the
operator drops next to the binary.

The full schema in the architecture doc covers every operator knob;
this module ships the subset M1+ actually consumes (storage, server,
cors, lineage, log, cache, ui). ``executor`` and ``auth`` are sketched
as nested settings models so M6 (orchestration) and v2 (auth) can
populate them without touching the public surface.
"""

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class StorageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["duckdb"] = "duckdb"
    data_dir: Path = Path("data")
    global_db_path: Path = Path("data/global.duckdb")
    project_db_dir: Path = Path("data/projects")
    uploads_dir: Path | None = None
    """Allowlist root for client-supplied file paths (e.g.,
    ``sources.population.params.source_path``). When set, the
    resolver rejects any source path that resolves outside this
    root, plus symlinks that point outside, plus paths exceeding
    ``uploads_max_size_bytes``. When ``None`` (default), no
    restriction is applied — caller has full filesystem access.

    Production deployments (``create_app_from_deployment``) MUST
    set this UNLESS ``allow_unrestricted_uploads=True`` is also
    set explicitly. Codex M6 reviews #11 / #15 caught the
    unrestricted default as a server-side file read + DoS surface;
    the runtime now refuses to start an API process bound to a
    deployment that hasn't made an explicit choice."""

    uploads_max_size_bytes: int = 1_073_741_824
    """1 GiB cap on each uploaded source file when ``uploads_dir``
    is set. Files larger than this are rejected by the resolver
    before any read happens."""

    allow_unrestricted_uploads: bool = False
    """Explicit operator opt-in to "no source-path sandbox" for
    ``create_app_from_deployment``. Default False — the runtime
    refuses to start unless ``uploads_dir`` is set. Set this to
    ``True`` only for development setups where the API process
    runs as a trusted local user and unsandboxed paths are
    intentional."""

    @model_validator(mode="after")
    def _derive_db_paths_from_data_dir(self) -> "StorageSettings":
        """Make ``data_dir`` the single knob for storage location: derive
        ``global_db_path`` / ``project_db_dir`` from it unless they were set
        explicitly. Setting only ``GHSCI_STORAGE__DATA_DIR`` then relocates the
        whole tree (otherwise the DB silently stays at ``data/`` regardless).
        ``uploads_dir`` is intentionally NOT derived — it's a security gate that
        must be chosen explicitly."""
        if "global_db_path" not in self.model_fields_set:
            self.global_db_path = self.data_dir / "global.duckdb"
        if "project_db_dir" not in self.model_fields_set:
            self.project_db_dir = self.data_dir / "projects"
        return self


class ExecutorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpu_workers: int = Field(default_factory=lambda: max(1, (os.cpu_count() or 2) - 1))
    io_concurrency: int = 16
    apply_concurrency_per_project: int = 1
    reconcile_orphaned_at_startup: bool = True
    """Run the global-tier reconciliation pass on app construction.

    Default ``True`` is correct for v1's single-process single-machine
    deployment model — the new process knows any non-terminal rows
    are stale from a prior crashed process.

    Set to ``False`` for multi-worker uvicorn or any deployment where
    another process may legitimately have non-terminal rows on the
    same backend. Without leases, a later worker startup can mark
    another worker's active runs/tasks as ``failed``+orphaned mid-
    write, creating split-brain between orchestration rows and
    per-project canonical writes. v1.x will replace this knob with
    per-worker leases (Codex M6 review #6 caught the production
    factory not exposing the underlying ``create_app`` parameter)."""


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "0.0.0.0"  # noqa: S104 — operator-controlled bind address
    port: int = 8000
    timeout_keep_alive_s: int = 2
    timeout_graceful_shutdown_s: int = 10
    request_timeout_default_s: int = 30
    body_size_limit_mb: int = 10


class CorsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_origins: list[str] = ["*"]
    allow_credentials: bool = False
    max_age_s: int = 86400


class LineageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: Literal["file", "http"] = "file"
    file_path: Path | None = Path("logs/openlineage")
    endpoint_url: AnyUrl | None = None
    emit_per_task: bool = False


class LogSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["json", "text"] = "json"
    audit_log_path: Path | None = Path("logs/audit.jsonl")


class CacheSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tile_ttl_s: int = 3600
    idempotency_ttl_s: int = 86400


class GeocodingSettings(BaseModel):
    """Operator knobs for ``RegionLoader``'s ``kind="place"`` mode.

    The default backend is the public OSM Nominatim endpoint — free, global,
    and the only widely-available open geocoder that returns boundary
    *polygons*. Its usage policy is binding (descriptive User-Agent, ≤1
    request/second, client-side caching); the defaults below keep an
    out-of-the-box deployment compliant, and operators pointing at a
    self-hosted Nominatim override ``endpoint`` (and can relax
    ``min_interval_s``).
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["nominatim"] = "nominatim"
    endpoint: str = "https://nominatim.openstreetmap.org"
    user_agent: str = (
        "ghsci-global-indicators/2 "
        "(+https://github.com/healthysustainablecities/global-indicators)"
    )
    """Descriptive User-Agent sent on every geocoding request. Nominatim's
    usage policy requires one that identifies the application; the default
    identifies GHSCI. Override with a contact address for production use."""

    timeout_s: int = 30
    max_results: int = 10
    min_interval_s: float = 1.0
    """Minimum seconds between requests (Nominatim public-endpoint cap is 1
    req/s). Lower only when targeting a self-hosted instance."""

    max_retries: int = 3
    """Retries with exponential backoff on 429 / 503 / 5xx responses."""

    @field_validator("user_agent")
    @classmethod
    def _non_empty_user_agent(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError(
                "geocoding.user_agent must be a non-empty, descriptive "
                "string (Nominatim usage policy)."
            )
        return value


class UiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_project_codename: str | None = None
    default_timezone: str = "UTC"


class AuthSettings(BaseModel):
    """v2 reservation; v1 leaves provider=none."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["none", "oidc", "api_key"] = "none"
    issuer_url: AnyUrl | None = None
    audience: str | None = None


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_tree() -> dict[str, Any]:
    prefix = "GHSCI_"
    out: dict[str, Any] = {}
    for key, value in os.environ.items():
        if not key.upper().startswith(prefix):
            continue
        path = key[len(prefix) :].lower().split("__")
        cursor = out
        for part in path[:-1]:
            nested = cursor.setdefault(part, {})
            if not isinstance(nested, dict):
                nested = {}
                cursor[part] = nested
            cursor = nested
        cursor[path[-1]] = value
    return out


class DeploymentConfig(BaseModel):
    """Top-level deployment configuration.

    Read once at process start. Environment variables override file
    values; both validate through this model.
    """

    model_config = ConfigDict(extra="forbid")

    storage: StorageSettings = Field(default_factory=StorageSettings)
    executor: ExecutorSettings = Field(default_factory=ExecutorSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    lineage: LineageSettings = Field(default_factory=LineageSettings)
    log: LogSettings = Field(default_factory=LogSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    geocoding: GeocodingSettings = Field(default_factory=GeocodingSettings)
    ui: UiSettings = Field(default_factory=UiSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)

    def __init__(self, **data: Any) -> None:
        super().__init__(**_deep_merge(_env_tree(), data))
