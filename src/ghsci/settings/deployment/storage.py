"""Storage, connection-pool, and spatial-serving deployment settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from ghsci.settings.deployment._shared import TransportableSecret, _empty_str_to_none


class ConnectionPoolSettings(BaseModel):
    """Connection-pool sizing for a server-backed storage adapter.

    Defaults are deliberately small. A pool is a *ceiling on concurrent server
    connections*, and the failure it prevents — exhausting the database's own
    ``max_connections`` across every replica — is far worse than queueing briefly
    inside one process. Raising ``max_size`` is a decision to be taken against a
    known server limit, so the default must not quietly consume it.
    """

    model_config = ConfigDict(extra="forbid")

    min_size: int = Field(default=1, ge=0)
    """Connections opened eagerly and kept. Non-zero avoids paying connection
    setup on the first request after an idle period."""
    max_size: int = Field(default=10, ge=1)
    """Ceiling on server connections from this process's pool. Budget against
    the server's ``max_connections`` accordingly."""
    timeout_s: float = Field(default=30.0, gt=0)
    """How long a caller waits for a free connection before failing.

    Bounded rather than infinite on purpose: an unbounded wait turns pool
    exhaustion into a hang that looks like a slow database, which is the harder
    of the two to diagnose."""

    idle_in_transaction_timeout_s: int = Field(default=300, ge=0)
    """Server-side ceiling on a session sitting IDLE IN TRANSACTION.

    The failure this prevents is specific and nasty: a transaction abandoned
    mid-flight holds its locks and pins the oldest xmin, so autovacuum stops
    reclaiming dead tuples across the whole database — the table bloats and
    nothing in the application looks wrong. A pool makes it worse by keeping
    the connection alive indefinitely. ``0`` disables it (Postgres's own
    default)."""

    statement_timeout_s: int = Field(default=0, ge=0)
    """Server-side ceiling on a single statement. ``0`` (the default) is off.

    Off deliberately, not by oversight. A curated apply legitimately runs for
    minutes on a metro-scale city, and a timeout short enough to catch a
    runaway read would kill those writes. This one governs the API's pool;
    apply workers take ``executor.statement_timeout_s`` instead."""

    tile_statement_timeout_s: float = Field(default=15.0, ge=0)
    """Ceiling on one dynamic map-tile read, set per transaction. ``0`` is off.

    A tile is interactive, and the map asks for a dozen at once. Past this a
    503 the client retries serves the user better than a read that holds a
    pool connection and a gate slot for as long as the slowest overview tile
    takes. Scoped to the tile's own transaction, so it never reaches the
    long writes ``statement_timeout_s`` leaves alone."""

    @model_validator(mode="after")
    def _min_within_max(self) -> ConnectionPoolSettings:
        if self.min_size > self.max_size:
            raise ValueError("pool.min_size must not exceed pool.max_size")
        return self


class StorageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: str = "duckdb"
    """Which storage adapter to build, by registry name (``storage/manager.py``).

    Deliberately not a ``Literal``. The selectable set is whatever the running
    process registered, which differs by edition, so a closed type here could only
    be correct by naming an adapter this package must not know about (ADR 0007).
    An unknown name fails at ``open_global_backend`` — i.e. at startup, with the
    registered names listed — rather than being silently accepted."""
    dsn: TransportableSecret | None = None
    """Connection string for a server-backed adapter; ``None`` for an embedded one.

    Separate from ``data_dir`` because they answer different questions and only
    one of them applies at a time: an embedded backend has a path and no server, a
    server-backed one has a server and no path. A ``SecretStr`` wrapping the raw
    driver-specific string (never a parsed URL type, so it passes through
    untouched): it carries a password, and the secret type makes "never logged"
    a property of an accidental ``repr`` rather than a discipline."""
    app_dsn: TransportableSecret | None = None
    """Compatibility bootstrap/runtime split: ``dsn`` bootstraps and this
    restricted login serves requests. Requires ``maintenance_dsn`` on the API.
    Workers receive only this runtime credential and their acting principal.

    Prefer ``dsn`` as the application login, ``runtime_role='application'``
    and ``migrate_on_start=False`` so the runtime has no migration credential.
    """
    maintenance_dsn: SecretStr | None = None
    """Separate trusted-maintenance login. Never sent to computation workers.

    Used by server-owned recovery and explicitly authorized administrative
    operations, not request reads. The PostgreSQL role has deployment-wide DML
    but no ownership, BYPASSRLS or arbitrary DDL.
    """
    runtime_role: Literal["owner", "application", "maintenance"] = "owner"
    """Explicit PostgreSQL login contract. ``owner`` preserves compatibility;
    restricted APIs use ``application``. Maintenance handles are composed by
    the server, not selected for request reads. A mismatched login fails startup.
    """
    migrate_on_start: bool = True
    """Compatibility mode for local/owner deployments. Restricted deployments
    set False and apply migrations offline with a separately supplied credential.
    In that mode startup verifies the complete migration ledger without DDL.
    """
    schema_name: str = "ghsci"
    """Namespace a server-backed adapter owns, for adapters that have one.

    ADR 0008 D1 puts every project of one deployment in ONE shared namespace,
    so this is per DEPLOYMENT and never per project. It exists as a setting
    rather than a constant for a single reason: two deployments sharing one
    server cannot both be `ghsci`. Inert for an embedded backend."""
    pool: ConnectionPoolSettings = Field(
        default_factory=lambda: ConnectionPoolSettings()
    )
    """Sizing for a server-backed adapter's connection pool. Inert for an embedded
    backend, which has no pool to size."""
    data_dir: Path = Path("data")
    global_db_path: Path = Path("data/global.duckdb")
    project_db_dir: Path = Path("data/projects")
    reference_dir: Path = Path("/opt/ghsci/reference")
    """Files an operator keeps by hand, because a run cannot fetch them (GRDI,
    ``docs/DEPLOY.md``). Outside ``data_dir``, so no reset takes them."""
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

    uploads_quota_bytes: int | None = Field(default=20 * 2**30, ge=0)
    """The most one account's uploads may hold together (20 GiB); ``None`` for
    no limit. In ``disabled`` auth mode there is one account, the deployment.
    Nothing deletes an upload yet, so an account at its quota stays there until
    an administrator raises this or removes files (plan SEC-5)."""

    uploads_reserve_bytes: int = Field(default=5 * 2**30, ge=0)
    """Free space an upload must leave on the uploads volume (5 GiB): the
    volume the projects, caches and identity database usually share. An upload
    that would take it is refused as it arrives (507)."""

    uploads_per_hour: int = Field(default=60, ge=1)
    """Uploads one account may start per hour (per address in ``disabled``
    mode); the next is refused with 429 and ``Retry-After``."""

    allow_unrestricted_uploads: bool = False
    """Explicit operator opt-in to "no source-path sandbox" for
    ``create_app_from_deployment``. Default False — the runtime
    refuses to start unless ``uploads_dir`` is set. Set this to
    ``True`` only for development setups where the API process
    runs as a trusted local user and unsandboxed paths are
    intentional."""

    geometry_shredding_min_rows: int = -1
    """DuckDB's ``geometry_minimum_shredding_size``: the row-group size at
    which GEOMETRY shredding kicks in. ``-1`` disables shredding entirely
    (DuckDB's documented "off" value); ``30000`` is DuckDB's own default and
    ``0`` always shreds.

    Off by default because shredding is the suspected trigger for the 1.5.3
    fatal that invalidates a project DB mid-apply ("Unsupported geometry type
    in legacy geometry"), and every real project clears the 30,000-row
    threshold with uniform POINTs (33,598 ``sample_point`` features at Las
    Palmas).

    Today this is belt-and-braces rather than load-bearing: shredding is only
    ever WRITTEN when ``storage_compatibility_version`` is v1.5.0+, and
    ``connection.py`` opens every file at v0.10.2, so project DBs are unshredded
    either way (verified via ``pragma_storage_info``). Keeping this at ``-1``
    means raising the storage version later cannot silently switch shredding
    on. Re-enable with
    ``GHSCI_STORAGE__GEOMETRY_SHREDDING_MIN_ROWS=30000``; no code change."""

    auth_db_path: Path | None = None
    """The identity database (21_MULTI_USER.md §3 D1). ``None`` derives
    ``<data_dir>/auth.sqlite``. Its own file so it survives every reset by
    construction; never listed in any reset target."""

    @field_validator("uploads_dir", "auth_db_path", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, value: Any) -> Any:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def _derive_db_paths_from_data_dir(self) -> StorageSettings:
        """Make ``data_dir`` the single knob for storage location: derive
        ``global_db_path`` / ``project_db_dir`` / ``auth_db_path`` from it
        unless they were set explicitly. Setting only
        ``GHSCI_STORAGE__DATA_DIR`` then relocates the whole tree (otherwise
        the DB silently stays at ``data/`` regardless). ``uploads_dir`` is
        intentionally NOT derived — it's a security gate that must be chosen
        explicitly."""
        if "global_db_path" not in self.model_fields_set:
            self.global_db_path = self.data_dir / "global.duckdb"
        if "project_db_dir" not in self.model_fields_set:
            self.project_db_dir = self.data_dir / "projects"
        if "auth_db_path" not in self.model_fields_set:
            self.auth_db_path = self.data_dir / "auth.sqlite"
        return self

    @model_validator(mode="after")
    def _restricted_roles_do_not_migrate(self) -> StorageSettings:
        if (
            self.backend == "postgres"
            and self.runtime_role != "owner"
            and self.migrate_on_start
        ):
            raise ValueError(
                "Restricted PostgreSQL roles require migrate_on_start=False; run migrations offline"
            )
        return self


class SpatialServingSettings(BaseModel):
    """Build-once spatial serving artifacts."""

    model_config = ConfigDict(extra="forbid")

    pmtiles_enabled: bool = True
    tippecanoe_path: str = "tippecanoe"
    materialization_timeout_s: int = Field(default=600, ge=1)

    snapshots_enabled: bool = True
    """Write per-generation GeoParquet snapshots for the analytics lane.

    On by default now that the cost is measured: ~0.5 s and ~8 MB per
    generation for a 200k-cell city, against
    batch reads that stop touching the transactional store entirely. Nothing
    in the request path reads a snapshot, so turning it off changes build time
    and disk, never serving."""

    snapshot_retention: int = Field(default=2, ge=0)
    """How many superseded generations' snapshots to keep. ``0`` disables
    pruning, for a deployment doing longitudinal work across generations —
    which is a real use, so this is a knob rather than a constant."""
