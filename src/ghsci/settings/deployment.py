"""``DeploymentConfig`` — Layer A1 (operator-tunable knobs).

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``. Loaded once at
process start from environment variables via ``pydantic-settings``:
``GHSCI_<section>__<field>`` (prefix ``GHSCI_``, nested delimiter ``__``;
e.g. ``GHSCI_STORAGE__DATA_DIR``). Ships only the sections v1 actually
consumes: ``storage``, ``executor``, ``server``, ``cors``, ``lineage``,
``geocoding``, ``cache``.
"""

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    SerializationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

_log = logging.getLogger("ghsci.settings")


def _serialize_secret(value: SecretStr, info: SerializationInfo) -> str:
    """Masked everywhere, except for one explicit, opt-in transport.

    ``SecretStr`` exists so logs, ``repr`` and API dumps can never leak a
    credential — but the subprocess worker is handed this SAME config as JSON
    (``WorkerJob.deployment_json``) and must receive the real values: a masked
    DSN reaches libpq verbatim and dies with ``missing "=" after
    "**********"``. Only a dump that explicitly passes
    ``context={"reveal_secrets": True}`` gets the real value; every other
    serialization stays masked, same as before.
    """
    if info.context is not None and info.context.get("reveal_secrets"):
        return value.get_secret_value()
    return str(value)


#: A SecretStr that an explicitly opted-in dump (the worker transport) can
#: serialize with its real value. Use for every deployment secret.
# when_used="json": python-mode dumps must keep returning the SecretStr
# OBJECT (callers like the admin test fixture re-validate that dump), and
# repr/str never go through serializers anyway. Only JSON dumps — logs,
# API surfaces, and the one opted-in worker transport — hit the hook.
TransportableSecret = Annotated[
    SecretStr, PlainSerializer(_serialize_secret, when_used="json")
]


#: Settings this project itself removed, dropped on read instead of refused:
#: `extra="forbid"` is right for a typo, wrong for a stale `.env` key we
#: retired (the SEED_BUILTIN_EXAMPLES removal crash-looped a deploy 113 times).
#: Retire a setting = add it here in the same commit; entries are permanent.
_RETIRED_SETTINGS: dict[str, frozenset[str]] = {
    "executor": frozenset(
        {
            "seed_builtin_examples",
            # The columnar_v1 canary rollout finished; percent-based
            # assignment retired with it.
            "network_backend_canary_percent",
            "network_backend_canary_salt",
            # Declared limits nothing ever enforced — the same hazard the
            # body_size_limit_mb fix closed: a knob that reads as a bound
            # and bounds nothing.
            "io_concurrency",
            "apply_concurrency_per_project",
        }
    ),
    "server": frozenset(
        {
            # The bind address is uvicorn's --host/--port; these were
            # documented as inert, which is what retirement is for.
            "host",
            "port",
            # Unenforced timeouts (uvicorn is launched by CLI, no flag is
            # derived from these).
            "timeout_keep_alive_s",
            "timeout_graceful_shutdown_s",
            "request_timeout_default_s",
        }
    ),
    "lineage": frozenset(
        {
            # Per-task emission was never implemented; the HTTP transport
            # (which endpoint_url would configure) is a reserved v1.x slice
            # that raises at startup.
            "emit_per_task",
            "endpoint_url",
        }
    ),
}


def _drop_retired(section: str, data: Any) -> Any:
    """Strip retired keys before validation, saying so once per key.

    A warning rather than silence: the line is dead weight in their `.env` and
    they should remove it — but on their schedule, not in the middle of a
    deploy.
    """

    retired = _RETIRED_SETTINGS.get(section, frozenset())
    if not retired or not isinstance(data, dict):
        return data
    present = retired.intersection(data)
    if not present:
        return data
    for key in sorted(present):
        _log.warning(
            "ignoring retired setting %s.%s — it no longer does anything and "
            "can be deleted from the environment",
            section,
            key,
        )
    return {key: value for key, value in data.items() if key not in present}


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


class QueueSettings(BaseModel):
    """Where analysis runs are executed.

    ``local`` starts them as crash-isolated subprocesses of this process — the
    single-machine edition, and the only value this package implements. Another
    edition registers its own name (ADR 0007 P0 seam 3, ``RunLauncher``).
    """

    model_config = ConfigDict(extra="forbid")

    backend: str = "local"
    """Run-launcher name. Not a ``Literal``, for the same reason
    ``storage.backend`` is not: the selectable set differs by edition, and a
    closed type here could only be correct by naming another edition's launcher."""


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
    maintenance_dsn: TransportableSecret | None = None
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

    @model_validator(mode="after")
    def _derive_db_paths_from_data_dir(self) -> "StorageSettings":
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
    def _restricted_roles_do_not_migrate(self) -> "StorageSettings":
        if (
            self.backend == "postgres"
            and self.runtime_role != "owner"
            and self.migrate_on_start
        ):
            raise ValueError(
                "Restricted PostgreSQL roles require migrate_on_start=False; run migrations offline"
            )
        return self


class ExecutorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("executor", data)

    cpu_workers: int = Field(default_factory=lambda: max(1, (os.cpu_count() or 2) - 1))
    max_concurrent_applies: int = Field(default=3, ge=1)
    """Box-wide ceiling on simultaneously executing apply workers (§8.4).

    The apply queue serialises each project on its own; nothing bounded the
    *host*. That was tolerable while one shared unauthenticated instance meant
    one person at a keyboard, and stops being tolerable the moment several
    users each start a workflow: every apply loads GDAL/GEOS/PROJ/OSMnx and
    peaks around 4 GB resident, so N simultaneous applies is N × 4 GB and the
    OOM killer picks the victim — usually the API.

    RAM and free scratch space may derive a stricter live ceiling. Over the cap
    a phase **queues rather than fails**: the engine declines to
    promote it, leaving it ``pending`` with the workflow's own status
    unchanged, and the reconciliation sweep (every 2 s) advances it as soon as
    a slot frees. Nothing is rejected and nothing parks a thread.

    Counted against live apply *subprocesses*, which is the resource that
    actually costs memory — in-process phases (tests, dev) are not capped."""
    worker_memory_limit_bytes: int = Field(default=25_769_803_776, ge=0)
    """Resident-memory ceiling for one apply process tree (default 24 GiB).

    The parent samples the worker and every descendant; exceeding the ceiling
    terminates the whole process group and records a resource-specific failure.
    ``0`` disables enforcement.

    This ceiling has now been raised twice by the same evidence: a real city
    exceeded it. Rome was observed at 6.18 GiB when the envelope was first
    enforced, hit the 6 GiB ceiling, and hit the 12 GiB one at 12.02 GiB — an
    overshoot of 21 MB, which is a ceiling set at the observed peak rather than
    above it. A ceiling calibrated to the largest run seen so far is guaranteed
    to be wrong for the next larger city, and its failure mode is a killed run
    rather than a slow one.

    So this is deliberately not a tight fit. It exists to stop one runaway
    process from taking down a shared host, not to police normal work, and it
    does not need to be accurate to do that job. Raising it costs concurrency
    rather than safety: admission divides host RAM by this number, so a larger
    per-worker ceiling admits fewer simultaneous applies on the same box.
    """
    host_memory_reserve_bytes: int = Field(default=2_147_483_648, ge=0)
    """Memory reserved for the API, DuckDB readers and the operating system.

    Apply admission is the smaller of ``max_concurrent_applies`` and
    ``(host RAM - reserve) / worker limit``. This uses installed RAM, not the
    volatile ``available`` value, so queued work does not oscillate under load.
    """
    worker_scratch_limit_bytes: int = Field(default=42_949_672_960, ge=0)
    """Allocated-disk ceiling under one worker's scratch root (default 40 GiB).

    Allocated blocks are measured rather than logical sparse-file size. ``0``
    disables enforcement.

    Raised with the memory ceiling, and for a related reason: the columnar
    network reader spills more as its memory limit falls, up to 20x the PBF,
    so the two budgets trade against each other. A scratch ceiling tight
    enough to bite would convert a spill into a killed run.
    """
    resource_poll_interval_s: float = Field(default=2.0, ge=0.25, le=60.0)
    """Parent-side worker memory/scratch sampling interval."""
    network_backend_rollout_mode: Literal[
        "configured", "legacy_osmnx_xml", "columnar_v1"
    ] = "configured"
    """Deployment override for the street-network backend.

    ``configured`` respects each project. The two backend names force a box-wide
    emergency choice; changing this environment setting and restarting is the
    rollback. (The percent-based ``canary`` mode retired with the finished
    columnar_v1 rollout.)
    """
    legacy_fold_engine: Literal["auto", "oracle"] = "oracle"
    """Which builder makes the street network of a project whose methodology folds it
    the legacy way (``legacy_v4_16``).

    ``auto`` builds it on arrays (the same network, bit for bit, in a fraction of
    the time and memory) and hands OSMnx the few networks the arrays cannot promise
    an equal result for. ``oracle`` builds every one with OSMnx and networkx, the
    code the fold is defined by. Changing this environment setting and restarting is
    the way back to OSMnx; it touches no other project. A project that sets
    ``street_network.builder_backend`` to ``legacy_osmnx_xml`` gets OSMnx whatever this
    says.
    """
    indicator_workers: int = 1
    """Max indicator kernels computed concurrently within one indicator run
    (the orchestrator's thread pool). ``1`` (sequential) is the measured
    optimum, not a conservative fallback: after shared input resolution,
    shared routing preparation and the digest-based reuse check landed, a
    full 55-indicator Turin recompute walls at 84-87 s at EVERY worker count
    in {1, 2, 4, 8} (reports/benchmarks/indicator_workers_20260808.md). The
    phase is bound by the single-flight density computation plus the
    process-wide DuckDB serialization lock, so extra workers only queue on
    the lock (accumulated db_wait 0 s at 1 worker vs 314 s at 8) and raise
    peak RSS (3.76 GB vs 4.56 GB). Raise only for workloads whose kernels
    are proven lock-light.

    **A PostgreSQL deployment is such a workload, and the default stays 1
    anyway.** The lock named above is a DuckDB artifact; the Postgres adapter
    has no process-wide serialiser, and London measures summed ``db_wait`` of
    0.11 s at 1 worker against 2.74 s at 4 — lock-light by exactly the test
    this docstring asks for. Measured on the London fixture 2026-09-18, n=4
    per arm, all ten result digests identical: 561.3 s at 1 worker, 450.8 s at
    4 (**1.24x**), 482.7 s at 8 (worse — the single-flight shared artifacts are
    the floor, and ``kernel.shared.*.wait`` climbs 0 -> 215 -> 865 s). Peak RSS
    11.51 -> 12.35 GiB, +7.3%, about half the 24 GiB per-tree ceiling.

    The default is NOT raised, because it would be wrong for the embedded
    edition where the original measurement still holds. Set
    ``GHSCI_EXECUTOR__INDICATOR_WORKERS=4`` per deployment on a server
    backend."""
    run_timeout_s: int = 7200
    """Wall-clock ceiling on one data-preparation subprocess.

    There was no per-run or per-task timeout at all: a loader wedged on a socket
    with no read deadline hung its run forever, and the only recovery was
    restarting the API. This converts that into a failure the workflow can see
    and retry.

    Two hours, not the retry policy's 30 minutes, because this is the crude
    outer bound rather than the expected duration — a full chain is ~15 minutes
    on a city-sized region, and a slow-but-progressing run on a large region
    must not be killed for being slow. Set 0 to disable.
    """
    statement_timeout_s: int = Field(default=1800, ge=0)
    """Server-side ceiling on one SQL statement inside an apply worker.

    Under the two-hour run ceiling alone, one runaway statement holds its run
    for two hours before anything fails: a London re-run spent 98 minutes in a
    single cycle-check query (2026-10-01). Production's slowest statement that
    day was 23 s, so thirty minutes leaves a metro-scale write ample room while
    turning a pathological plan into a prompt failure that names the
    statement. Workers only; the API pool keeps
    ``storage.pool.statement_timeout_s``. Set 0 to disable.
    """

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

    apply_in_subprocess: bool = True
    """Run each apply in a separate OS process (the apply worker) instead of a
    background thread in the API process.

    Default ``True``: the apply loads a heavy, fragile native stack
    (DuckDB-spatial, GDAL, GEOS, PROJ, PyOsmium, OSMnx, rasterio, Arrow) and writes the
    project DuckDB; running it in-process alongside concurrent Explore reads
    caused native heap corruption that crashed the whole server. Isolating it in
    a subprocess means a worker crash only fails that run. The worker owns the
    project DB exclusively for the run's duration (DuckDB is single-writer per
    file), so Explore for that project is briefly unavailable while it runs.

    Set ``False`` to keep the legacy in-process dispatch — used by tests that
    stub the loader chain in-process (the stub monkeypatch can't cross a process
    boundary) and only meaningful with a bound deployment (a test app with no
    bound deployment has no deployment and always runs in-process)."""

    admission_marker_path: Path | None = None
    """Deploy-time admission barrier: while this file exists, the API refuses to
    admit **new** mutating work with 503 while existing leases drain to zero.

    A deploy that swapped the release out from under a running apply would leave
    a half-written project database, so the switch has to wait for real
    quiescence — and "we stopped sending traffic" is not evidence of it. The
    marker makes the refusal the API's own, checked inside the coordinator's
    state lock, so there is no window between the check and the lease.

    Placed **outside** ``data_dir`` (default ``/opt/ghsci/.apply-blocked``) so a
    factory reset or a maintenance sweep cannot clear it, and created only by the
    deploy script or an operator with shell access. Configurable because the data
    directory's location is, and a hard-coded path is wrong for anyone whose
    install root is not ``/opt/ghsci``.

    **Assumes a single-worker Uvicorn**, which the API already requires: it is
    the sole writer of the global database. A second worker would have its own
    coordinator, and this one's lease count would describe only half the system.
    """


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("server", data)

    body_size_limit_mb: int = 10
    # API-request admission to the process-serialized DuckDB execution gate
    # (ghsci.api.db_gate). These govern request admission, not the executor.
    db_max_pending_requests: int = 16
    """Max DB requests admitted+queued at the gate; excess → 503 immediately."""
    db_admission_timeout_s: float = 2.0
    """Bounded wait for an execution slot; exceeded-before-start → 503."""
    db_max_concurrent_execution: int = 8
    """Worker threads the gate runs DB callables in. A RESOURCE cap, not the DuckDB
    serializer (that is _GLOBAL_LOCK, per statement). >1 so one slow handler (e.g. the
    layers manifest build) can't hold the only slot and starve concurrent DB requests
    into 503s — they interleave on _GLOBAL_LOCK as they did pre-gate. Must be <=
    db_max_pending_requests."""

    enable_docs: bool = True
    """Serve the interactive API docs (``/docs``, ``/redoc`` and Swagger's
    ``/docs/oauth2-redirect``).

    These are not a reference page: Swagger UI's "Try it out" issues real
    requests, including mutating ones, from the visitor's browser. With
    ``auth.mode=disabled`` (the default) there is no authentication
    (``16_SECURITY_AND_DEPLOYMENT.md``), so on any reachable host that is a
    ready-made console handed to whoever finds it. It grants no access the open
    API does not already give — but there is no reason to publish the control
    panel too.

    True by default because a workstation is where they earn their keep; set
    False wherever the host is reachable. ``/openapi.json`` is unaffected — the
    schema is data, and disabling it would also break the docs when they *are*
    enabled (FastAPI registers them only alongside a schema URL)."""

    frontend_dir: Path | None = None
    """Directory holding the built SPA (``adapter-static`` output — a flat tree with
    ``index.html`` at its root). Unset means no frontend is mounted, which is how
    every test and any API-only deployment runs."""

    serve_frontend: bool = False
    """Production assertion that the frontend is actually being served. With
    ``frontend_dir`` optional, a dropped environment variable would otherwise yield a
    perfectly *healthy* API with no UI behind it — health checks cannot see the
    difference. When true, a missing or unreadable ``frontend_dir`` is a startup
    failure instead."""


class CorsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_origins: list[str] = Field(default_factory=list)
    """Empty by default: FastAPI serves the SPA itself, so the browser is
    same-origin and needs no CORS grant at all — including ``expose_headers``,
    which a same-origin ``fetch`` ignores. The previous ``["*"]`` default let any
    web origin call the mutating API and shipped in every deployment that never
    set ``GHSCI_CORS__ALLOW_ORIGINS``.

    Note this is not a CSRF control: CORS governs what *another* origin's
    JavaScript may read from a response, not whether the request was made. Set
    explicitly only for a genuinely split-origin deployment."""

    allow_credentials: bool = False
    max_age_s: int = 86400


class LineageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("lineage", data)

    transport: Literal["file", "http"] = "file"
    file_path: Path | None = Path("logs/openlineage")


class LoggingSettings(BaseModel):
    """Application logging. ``format="json"`` emits one structured JSON object per
    record (correlation IDs — request/trace/run/project/task/worker_pid — inline)
    for log aggregation; ``"text"`` is the human-readable dev format. ``level`` is
    any stdlib level name. See ``ghsci.observability``."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["json", "text"] = "json"
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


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
    user_agent: str = "ghsci/2 (+https://github.com/healthysustainablecities/ghsci)"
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


class CacheNamespacePolicy(BaseModel):
    """Per-namespace cache policy (backend + TTL + size bound)."""

    model_config = ConfigDict(extra="forbid")

    backend: Literal["file", "memory"] = "file"
    ttl_s: int = 604_800  # 7 days
    threshold: int = 2_048
    """Max entries before LRU pruning — bounds the on-disk/in-memory size."""


class MapTileCachePolicy(CacheNamespacePolicy):
    """The ``map_tiles`` policy: the shared fields plus a byte budget.

    Its ``file`` backend is one SQLite database under ``cache.dir/map_tiles/``
    (``ghsci.storage.sqlite.tile_cache``), not cachelib's file per entry, whose
    prune stalled the event loop once the cache was full. There ``threshold``
    is the entry cap (0 for none) and eviction is least recently used, a read
    counting as a use; ``max_bytes`` is a second bound, and whichever is
    reached first evicts. The ``memory`` backend is cachelib's, as before, and
    has no byte budget.
    """

    max_bytes: int = Field(default=536_870_912, ge=1_048_576)
    """Bytes of tiles the ``file`` backend keeps (default 512 MiB). The entry
    cap alone allowed ~1.4 GB if every entry were a metro's largest overview
    tile; at the measured means it is reached first (1024 tiles, 60-230 MB)."""


class CacheSettings(BaseModel):
    """Server-side caching (see ``docs/architecture/CACHING.md``).

    Backed by ``cachelib`` — no Redis in v1 (``file``/``memory`` only) — except
    the ``file`` backend of ``map_tiles``, a SQLite database. The cache is an
    optimization (fail-open): a fault degrades to the source. The
    ``geocoding`` namespace persists to files so a reload/restart serves a
    previously-resolved boundary **without** re-hitting Nominatim (whose policy
    *requires* result caching).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    """Global kill-switch — ``False`` disables all caching (debugging)."""

    dir: Path = Path("data/cache")
    """Root for ``file`` backends. Derived from ``storage.data_dir`` unless set
    explicitly. Must be a persistent path (not ``/tmp``). Disposable."""

    loader_max_bytes: int = Field(default=21_474_836_480, ge=536_870_912)
    """Maximum catalog-managed Tier-1 loader payloads (default 20 GiB).

    Enforced at startup and periodically under per-artifact leases. Oldest
    accessed source artifacts are removed first; derived project artifacts and
    active-run files are never part of this budget.
    """

    geocoding: CacheNamespacePolicy = CacheNamespacePolicy(
        backend="file", ttl_s=604_800
    )
    region_preview: CacheNamespacePolicy = CacheNamespacePolicy(
        backend="file",
        ttl_s=2_592_000,  # 30 days
    )
    custom_area_preview: CacheNamespacePolicy = CacheNamespacePolicy(
        backend="file",
        ttl_s=2_592_000,  # 30 days, as the region preview
    )
    """The custom-areas preview of a file over a region, keyed on the digest of the
    region geometry it clipped to, the rules and shape versions, the file's sha256 and
    its read options: a file cache like ``region_preview``,
    so reopening Settings reads no file again."""
    map_tiles: MapTileCachePolicy = MapTileCachePolicy(
        backend="file",
        ttl_s=604_800,  # one build generation is immutable for seven days
        threshold=1024,
    )
    """Version-keyed baseline MVT responses, one per tile and indicator result
    set. The bounds keep large tiles from growing the disposable cache without
    limit: a mean tile measured 57–223 KB (Las Palmas, Rome), so 1024 entries
    is about 60–230 MB, and ``max_bytes`` caps the metro case. 256 entries
    thrashed once each indicator had tiles of its own (a city view is ~16
    tiles x ~20 indicators)."""
    gtfs_check: CacheNamespacePolicy = CacheNamespacePolicy(
        backend="file",
        ttl_s=21_600,  # the catalogue's hosted copies refresh about daily
        threshold=4096,
    )
    """Per-feed facts for a study area (stops inside it, dates, modes): one
    entry per feed and area, so a settings page reopened the same day reads
    no zip again."""
    default: CacheNamespacePolicy = CacheNamespacePolicy(backend="memory", ttl_s=3_600)
    """Fallback policy for any namespace without an explicit entry."""

    def policy_for(self, namespace: str) -> CacheNamespacePolicy:
        return {
            "geocoding": self.geocoding,
            "region_preview": self.region_preview,
            "custom_area_preview": self.custom_area_preview,
            "map_tiles": self.map_tiles,
            "gtfs_check": self.gtfs_check,
        }.get(namespace, self.default)

    def dir_for(self, namespace: str) -> Path:
        """The on-disk cache subdirectory for a namespace (rooted at ``dir``).
        Single source for file-cache paths — e.g. ``dir_for("population")`` is
        where auto-fetched population rasters land. Mirrors ``policy_for``."""
        return self.dir / namespace


class EarthEngineSettings(BaseModel):
    """Google Earth Engine access for the green index (the yearly NDVI average).

    Both are needed to use Earth Engine; with either missing, a green run says so
    instead of starting. Only the key file's path is held here, never its contents."""

    model_config = ConfigDict(extra="forbid")

    project: str | None = None
    """The Google Cloud project Earth Engine bills and authorises the requests to
    (``GHSCI_EARTH_ENGINE__PROJECT``)."""
    service_account_key_file: Path | None = None
    """Path to the service account's JSON key
    (``GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE``), registered for Earth Engine
    in that project."""

    @field_validator("project", "service_account_key_file", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        # an env file's ``KEY=`` is not a project named "" or the key file "."
        return value or None


class UsgsSettings(BaseModel):
    """A USGS account for heat's open route: with it the route reads from USGS the
    Landsat scenes the open catalogues lack and legacy's top-of-atmosphere albedo
    (``ghsci.imagery.usgs``); without it the route names those scenes and stands surface
    reflectance in for the albedo. Optional."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = None
    """The account's user name (``GHSCI_USGS__USERNAME``)."""
    m2m_token: TransportableSecret | None = None
    """An application token of that account with the Machine-to-Machine scope
    (``GHSCI_USGS__M2M_TOKEN``). Masked in every dump but the worker transport."""

    @field_validator("username", "m2m_token", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        # an env file's ``KEY=`` is not an account named ""
        return value or None

    def credentials(self) -> tuple[str, str] | None:
        """The user name and token, for the session that signs in; ``None`` without
        both."""
        if self.username is None or self.m2m_token is None:
            return None
        return self.username, self.m2m_token.get_secret_value()


class GtfsSettings(BaseModel):
    """Public-transport (GTFS) service-fetch settings.

    The keyless Mobility Database provider needs nothing here. Discovery no
    longer offers Transitland, but projects that already fetch a Transitland
    feed still download it with this key (``GHSCI_GTFS__TRANSITLAND_API_KEY``)."""

    model_config = ConfigDict(extra="forbid")

    transitland_api_key: TransportableSecret | None = None
    mobilitydatabase_refresh_token: SecretStr | None = None
    """Optional, free with a Mobility Database account
    (``GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN``). With it the settings page
    offers a feed's earlier copies, for a study of an earlier year; without it
    everything else works the same. Used by the API process only: masked in every
    dump, the worker transport included."""
    link_secret_keys: SecretStr | None = None
    """The key ring that seals the key a pasted timetable link carries in its
    query string (``GHSCI_GTFS__LINK_SECRET_KEYS``): ``version:urlsafe-b64,...``
    of 32-byte keys, the first one sealing, in the TOTP ring's format. The
    project keeps the link without its query; the query is sealed in the
    project's store, bound to the project and the link. Without a ring, a link
    with a query string is refused when it is added. A ring of its own, not the
    TOTP one, so rotating either leaves the other's secrets alone. Used by the
    API process only: masked in every dump, the worker transport included."""
    link_download_deadline_s: float = Field(default=600.0, gt=0)
    """How long a pasted link's download may take in all, in a run and on the
    settings page, however steadily its server sends
    (``GHSCI_GTFS__LINK_DOWNLOAD_DEADLINE_S``); each read has a timeout of its
    own besides. A pasted link is a city's feed, not a national catalogue one."""

    def transitland_key(self) -> str | None:
        """The key's value, for the one request that sends it."""
        key = self.transitland_api_key
        return key.get_secret_value() if key is not None else None

    def mobilitydatabase_token(self) -> str | None:
        """The refresh token's value, for the API client that exchanges it."""
        token = self.mobilitydatabase_refresh_token
        return token.get_secret_value() if token is not None else None

    def link_secret_key_ring(self) -> str | None:
        """The link key ring's value, for the API process's ``KeyRing``."""
        ring = self.link_secret_keys
        return ring.get_secret_value() if ring is not None else None


class AuthSettings(BaseModel):
    """Multi-user authentication (docs/architecture/21_MULTI_USER.md).

    ``mode`` is deliberately a tristate, not a boolean (§4.0): ``disabled`` is
    today's shared single-workspace behaviour with the auth routers unmounted;
    ``bootstrap`` exists only for the cutover maintenance window (auth surfaces
    live, project APIs answer 503); ``enforced`` requires a session and
    ownership everywhere. Production reaches ``enforced`` only through
    ``python -m ghsci.auth.activate`` — the startup sentinel check is symmetric,
    so editing this value cannot skip the cutover validations.

    Validation of the cross-field startup requirements (secret present and
    ≥32 bytes when ``mode != "disabled"``, TOTP keys present, sentinel state)
    lives in ``create_app_from_deployment`` — constructing a config object
    stays side-effect-free so tests can build partial ones freely.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["disabled", "bootstrap", "enforced"] = "disabled"

    allow_unauthenticated_network_access: bool = False
    """Explicit opt-in for serving OTHER machines while ``mode="disabled"``.

    With sign-in off the API trusts its caller — any caller may read, change
    and delete every project, factory reset included. So by default it answers
    only requests from its own machine (a loopback client address, after the
    trusted proxy's ``X-Forwarded-For``) and refuses the rest with 403
    ``unauthenticated_network_access_refused`` (``api/network_guard.py``).

    True restores the open shared workspace for a team that accepts exactly
    that, and inside a container, where every connection arrives from Docker's
    network: ``compose.yaml`` sets it AND publishes the port on 127.0.0.1 only,
    and only the two together are safe. Ignored once sign-in is on, where every
    route carries its own session gate. A deliberate act rather than a
    side-effect of ``--host 0.0.0.0``, which is a one-word change somebody makes
    to let a colleague look."""

    secret_key: TransportableSecret | None = None
    """≥32 bytes. HMACs ip/user-agent hashes, OAuth browser bindings,
    invite-flow cookies (§4.8) and, under a derived key, personal access
    tokens (§4.10). Rotating it signs nobody out of the browser, but it does
    end every personal access token. A secret type for the same reason as
    ``mail.password``: an accidental ``repr`` of the config must not print
    it."""

    totp_encryption_keys: str | None = None
    """Versioned AEAD key ring for TOTP secrets (§4.9), distinct from
    ``secret_key`` so the two rotate independently. Format:
    ``version:urlsafe-b64,version:urlsafe-b64,...`` — first entry is the
    active write key, the rest stay readable for decrypt-old/encrypt-new
    rotation."""

    access_requests_enabled: bool = True
    """Serve the public "request access" form (§4.5). Off leaves the endpoint
    returning 404, for a deployment whose members are provisioned elsewhere."""

    access_request_max_pending: int = Field(default=500, ge=1)
    """Queue capacity. Past it a submission is DROPPED and still answered with
    the same generic 202 — telling a stranger the queue is full is telling them
    the flood worked. An admin metric records the drop."""

    access_request_max_per_ip_per_hour: int = 5
    access_request_max_per_hour: int = 200
    """Two counters, and the global one is the one that matters under a
    botnet: per-IP alone is defeated by using more IPs. Both count EVERY
    request, duplicates and honeypot hits included."""

    signup_max_per_ip_per_hour: int = 20
    """``POST /auth/signup`` requests per client address per hour, counted for
    every address alike (a weak-password 400 is not counted). Its own bucket,
    wider than the access-request one, so a department behind one NAT address
    is not locked out after five tries; the deployment-wide ceiling is the
    access-request one above, shared with ``POST /auth/access-requests``.
    Accepted cost: an unknown address typed here still becomes an access
    request, so one client address can file up to this many an hour this
    way — bounded by that shared ceiling and the pending-queue cap."""

    signup_max_per_address_per_hour: int = 3
    """Emails ``POST /auth/signup`` sends one address per hour, and apart from
    those the ones ``POST /auth/password-reset`` does, **from one client address**: keyed on the (address, source) pair, so
    someone else typing the colleague's address cannot use up the colleague's
    own budget. Past it the request still answers the same 202 and sends
    nothing: a visible 429 keyed on an address the caller typed would say
    whether it is approved."""

    signup_max_per_address_all_sources_per_hour: int = 20
    """Emails of each of those two kinds one address can be sent per hour from
    every client address together: the ceiling on mailbox flooding. Denying a colleague
    their mail then takes this many requests an hour, sustained, from several
    addresses. Past it the same silent 202."""

    access_request_retention_days: int = 90
    """How long a handled (invited/dismissed) request is kept. Pending rows are
    never swept — an unanswered request is the queue, not litter."""

    sentinel_path: Path = Path("/opt/ghsci/.auth-enforced")
    """The activation sentinel (§4.0) — outside data_dir, resets and backups
    by design. Written only by ``ghsci.auth.activate``."""

    cookie_name: str = "ghsci_session"
    """Production sets ``__Host-ghsci_session`` (browser-enforced Secure +
    Path=/ + no Domain); dev keeps a plain name because ``__Host-`` requires
    Secure, which http://localhost cannot carry (§4.2)."""

    cookie_secure: bool = True
    """Off only for http://localhost development."""

    session_idle_ttl_s: int = 7 * 24 * 3600
    session_absolute_ttl_s: int = 30 * 24 * 3600
    admin_session_idle_ttl_s: int = 12 * 3600
    admin_session_absolute_ttl_s: int = 7 * 24 * 3600
    recent_mfa_window_s: int = Field(default=60 * 60, ge=30)
    """How fresh a password/TOTP verification must be for sensitive admin
    mutations (§4.9).

    An hour, not the quarter it was. The control is against a walk-away
    session, and an hour is still well inside that; fifteen minutes made an
    ordinary administration session — work through the invite queue, look at
    who owns what, close an account — re-verify several times over, which
    trains the habit of typing a TOTP code at any prompt that asks."""

    catastrophic_recent_mfa_window_s: int = Field(default=10 * 60, ge=30)
    """Maximum age of MFA for system-wide destructive operations.

    Kept separate from the ordinary administration window: reading and working
    through the user console can remain usable for an hour, while deleting all
    projects, results or shared working data requires evidence of the admin's
    presence within ten minutes.
    """

    @model_validator(mode="after")
    def _catastrophic_window_is_not_weaker(self) -> "AuthSettings":
        if self.catastrophic_recent_mfa_window_s > self.recent_mfa_window_s:
            raise ValueError(
                "catastrophic_recent_mfa_window_s must not exceed recent_mfa_window_s"
            )
        return self

    invite_ttl_s: int = 7 * 24 * 3600

    invite_mint_max_per_address_per_hour: int = 5
    invite_mint_max_per_hour: int = 200
    """Bounds how often an invitation can be MINTED for one address, and how
    many can be minted at all.

    Named for minting rather than delivery because it also fires in the default
    ``manual`` mode, where nothing is sent — claiming it bounds outbound mail
    while it fires with the mail system off would be a lie about a control.
    Bounding minting is worth wanting on its own: ``require_recent_admin`` bounds
    *who* can invite, not *how often*, and 5/hour x N addresses is otherwise
    unbounded outbound mail from one stolen admin session, which is how a
    self-hosted relay gets blocklisted.

    The global counter matches ``access_request_max_per_hour``: 100 leaves
    little headroom once a 25-person workshop, its resends and the
    access-request queue share an hour.
    """

    invite_retention_days: int = 90
    """How long an unaccepted, expired invite is kept before the sweep drops
    it. Accepted rows are never swept — they record who vouched for whom."""

    invite_max_lifetime_s: int = 30 * 24 * 3600
    invite_min_resend_lifetime_s: int = 3600
    """The ceiling on extension by resend, and the floor below which a resend
    is refused instead of clamped.

    Without the cap, 5 resends an hour against a 7-day TTL keeps an invitation
    alive forever and the sweep never collects it — an unbounded-extension
    credential. The floor stops the clamp handing back a link with seconds to
    live *after* rotation has destroyed the previous one, and subsumes the
    "already past the cap" case. Past it the answer is 409, not a longer
    extension: a month-old unanswered invitation should be re-decided.
    """

    public_base_url: AnyUrl | None = None
    """The deployment's canonical origin. Required when any OAuth provider is
    configured — ``redirect_uri`` derives from config, never from request
    headers (§4.4)."""

    google_client_id: str | None = None
    google_client_secret: TransportableSecret | None = None
    github_client_id: str | None = None
    github_client_secret: TransportableSecret | None = None

    allowed_email_domains: list[str] = Field(default_factory=list)
    """Empty = no restriction. Non-empty: invites and OAuth identities must
    match one of these domains (§4.7)."""

    login_rate_limit_account_attempts: int = 10
    login_rate_limit_source_attempts: int = 50
    login_rate_limit_window_s: int = 15 * 60

    public_auth_max_per_ip_per_hour: int = Field(default=120, ge=1)
    public_auth_max_per_hour: int = Field(default=2000, ge=1)
    """Request-count budgets for invite probe/accept, sign-up confirm, password
    reset and OAuth start/callback.

    These endpoints have no reliable authentication-failure signal, so the
    login backoff limiter cannot protect them. The per-IP budget bounds one
    source; the global budget remains effective when a flood rotates sources.
    An edge-proxy request limit is still the outer, multi-process control.
    """

    argon2_max_concurrency: int = 3
    """Permits on the process-wide Argon2 semaphore (§4.8): each verify costs
    ~46 MiB, so this bounds hashing memory at ~140 MiB. Benchmark on the
    production host before raising."""

    access_token_default_ttl_days: int = Field(default=90, ge=1)
    access_token_max_ttl_days: int = Field(default=365, ge=1, le=365)
    """A personal access token's lifetime when none is asked for, and the most
    one may be given (§4.10). Every token expires: there is no "never". The
    ceiling can be lowered, not raised past a year."""

    access_token_rate_limit_per_minute: int = Field(default=600, ge=1)
    access_token_user_rate_limit_per_minute: int = Field(default=1200, ge=1)
    """Requests a minute, counted for each token and for all of one account's
    tokens together, so minting another token does not buy another budget.
    Browser sessions are not counted."""

    access_token_create_max_per_hour: int = Field(default=20, ge=1)
    """Tokens one account may create an hour, charged before the password is
    checked, so creating cannot be used to make the server run Argon2 at will."""

    data_export_max_per_account_per_hour: int = Field(default=5, ge=1)
    data_export_max_per_hour: int = Field(default=100, ge=1)
    """How often an account may download its own data (``GET /auth/me/export``),
    and how many downloads the deployment serves an hour in all.

    Counted per REQUEST, like invitation minting: an export succeeds, so a
    failure-count limiter would never fire. Bounded at all because each one
    walks the account's upload and project directories to report their sizes,
    and a loop of them is disk I/O the box pays for.
    """

    @model_validator(mode="after")
    def _token_default_within_ceiling(self) -> "AuthSettings":
        if self.access_token_default_ttl_days > self.access_token_max_ttl_days:
            raise ValueError(
                "access_token_default_ttl_days must not exceed access_token_max_ttl_days"
            )
        return self


class BasemapSource(BaseModel):
    """Imagery the report's maps are drawn on. It is fetched once per data
    generation and frozen into the report's files (``ghsci.reports.basemap``),
    so rendering never touches the network."""

    model_config = ConfigDict(extra="forbid")

    url: str
    """An XYZ tile template (``{z}``, ``{x}``, ``{y}``; Web Mercator tiles),
    any raster GDAL reads (a cloud-optimised GeoTIFF URL as ``/vsicurl/...``, a
    file), or, with ``stac_collection``, a STAC API."""
    stac_collection: str | None = None
    """A STAC collection of scenes with a true-colour ``visual`` asset (such as
    Sentinel-2's): the maps draw one clear day of it (``ghsci.reports.basemap``)."""
    attribution: str
    """The credit printed on the maps. For a STAC source, ``{year}`` and
    ``{date}`` become the year and date the scenes were taken."""
    licence: str
    """The imagery's licence (an SPDX identifier, or ``other``), recorded with
    the frozen file."""
    licence_url: str | None = None
    """Where the licence is written, linked from the frozen file."""
    max_zoom: int = 17
    """The deepest tile level requested (the finest resolution worth fetching)."""


#: Copernicus Sentinel-2 (level 2A, 10 m) from Earth Search, Element 84's
#: STAC API over the AWS open-data copy: one clear day of the last year, no
#: account. Copernicus data is free and open, commercial use included, with
#: this credit.
COPERNICUS_SENTINEL2 = BasemapSource(
    url="https://earth-search.aws.element84.com/v1",
    stac_collection="sentinel-2-c1-l2a",
    attribution="Contains modified Copernicus Sentinel data {year} (Sentinel-2, {date})",
    licence="other",
    licence_url="https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice",
    max_zoom=14,  # about 10 m, Sentinel-2's own resolution
)


class ReportingSettings(BaseModel):
    """Operator knobs for the PDF reports."""

    model_config = ConfigDict(extra="forbid")

    basemap: BasemapSource | None = COPERNICUS_SENTINEL2
    """The maps' imagery; null draws the maps on white. Override with
    ``GHSCI_REPORTING__BASEMAP='{"url": ..., "attribution": ..., "licence": ...}'``
    or ``GHSCI_REPORTING__BASEMAP=null``."""
    basemap_timeout_s: int = 30
    """Seconds to wait for each imagery request before the report goes ahead
    without a basemap; a connection not made within 5 s gives up sooner, and
    when the first map's fetch fails the report's other maps don't try."""
    fonts_dir: Path | None = None
    """A directory of fonts the reports use beside the shipped ones: the
    Chinese and Japanese ones (Noto Sans SC / TC / JP), which
    ``deploy/install-report-fonts.sh`` installs and ``deploy/release.sh`` points
    this at. Without them a report in ja, zh or zh-Hant is refused, never
    printed with missing glyphs."""


class I18nSettings(BaseModel):
    """Which of the app's languages this deployment offers."""

    model_config = ConfigDict(extra="forbid")

    preview_languages: list[str] = []
    """Languages whose translations are still drafts (``preview`` in
    ``ghsci/i18n/languages.json``) that this deployment offers anyway, for
    development and review: ``GHSCI_I18N__PREVIEW_LANGUAGES='["es"]'``. Empty
    in production, so nobody meets an unreviewed translation."""

    @field_validator("preview_languages")
    @classmethod
    def _previews_only(cls, value: list[str]) -> list[str]:
        from ghsci.i18n.languages import ui_languages

        previews = {lang.tag for lang in ui_languages() if lang.status == "preview"}
        unknown = sorted(set(value) - previews)
        if unknown:
            raise ValueError(
                f"{unknown} are not preview languages; preview languages: {sorted(previews)}"
            )
        return value


class PrivacySettings(BaseModel):
    """What the privacy notice says about whoever runs this deployment.

    The notice (``GET /api/v1/privacy``, the app's ``/privacy`` page) states
    what the APPLICATION does from the code and the settings that drive it.
    What only the operator knows — who they are, how to reach them, on what
    legal basis they process, where it is hosted, who supervises them, how
    long the host keeps logs and backups — differs per deployment, because
    GHSCI is open source and self-hosters run it too. So it is configured
    here, and every field left ``None`` is rendered as "the operator of this
    deployment has not stated …", never filled with a guess.

    Free text, shown as text (never as markup or a link): the operator writes
    it in the words they want readers to see.
    """

    model_config = ConfigDict(extra="forbid")

    controller_name: str | None = None
    """Who decides why and how personal data is processed here (GDPR Art.
    13(1)(a)) — usually the institution running the deployment."""

    controller_contact: str | None = None
    """How to reach the controller, and where requests to see, correct or
    delete data go: an address, an email, or both."""

    dpo_contact: str | None = None
    """The data protection officer's contact (Art. 13(1)(b)), where the
    controller has one."""

    legal_basis: str | None = None
    """The legal basis for processing (Art. 13(1)(c)). The operator's to
    state: the application cannot know whether it runs under a contract, a
    public task or a legitimate interest."""

    hosting_provider: str | None = None
    """Who hosts the server, a recipient of everything on it (Art. 13(1)(e))."""

    third_country_transfers: str | None = None
    """Whether data leaves the EEA and on what safeguards (Art. 13(1)(f)) — for
    example through the hosting provider or an enabled Google/GitHub sign-in."""

    supervisory_authority: str | None = None
    """The data protection authority a person may complain to (Art.
    13(2)(d))."""

    log_retention_days: int | None = Field(default=None, ge=1)
    """How long the host keeps the system journal and the web server's logs.
    Host configuration, not the application's: set it to what the installed
    journald and logrotate settings enforce (``deploy/journald``,
    ``deploy/logrotate``; docs/DEPLOY.md)."""

    access_log_addresses: Literal["network", "full"] | None = None
    """What the web server's access log keeps of a visitor's IP address:
    ``network`` once ``deploy/nginx/ghsci-privacy-http.conf`` is installed and
    the vhost logs with it (the /24 or /48), ``full`` with the distro's
    default format. Host configuration again, so the operator states it."""

    backup_retention_days: int | None = Field(default=None, ge=1)
    """The longest any backup keeps a copy of the data. An erased account
    stays in older backups until they age out, and the deletion page says so
    with this number."""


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


def _named(*fields: tuple[str, object], keep: Callable[[object], bool]) -> list[str]:
    """The names of the fields matching ``keep``, sorted.

    Empty when none match, so a caller can branch on it directly. Shared by the
    two halves of ``MailSettings._validate_smtp``, which ask opposite questions
    of the same shape of data — one about what is set under a mode that sends
    nothing, one about what is missing under the mode that does.

    A list rather than a joined string: one caller has a field it must append
    for a reason no predicate over a value can express.
    """

    return sorted(name for name, value in fields if keep(value))


class MailSettings(BaseModel):
    """Invitation delivery (21_MULTI_USER.md §9).

    A **declared** section, not an ad-hoc one: ``DeploymentConfig`` is
    ``extra="forbid"``, so an undeclared ``GHSCI_MAIL__*`` would be rejected at
    startup rather than quietly ignored.

    Mode and transport are ORTHOGONAL. ``mode`` answers "do we send email at
    all"; ``transport`` answers "how", and only matters in ``smtp`` mode.
    Collapsing them into one enum makes "manual" and "unencrypted" adjacent
    values of the same setting, which is how somebody ends up one typo away
    from sending credentials in clear text.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["manual", "smtp"] = "manual"
    """``manual`` (default) hands the administrator a URL to pass on
    themselves. Shipping SMTP off by default means a deployment cannot leak
    invitations through a mail server nobody configured on purpose."""

    transport: Literal["tls", "starttls", "plain_dev"] | None = None
    """Required in ``smtp`` mode. ``tls`` is implicit TLS (port 465),
    ``starttls`` upgrades an open connection (587). ``plain_dev`` encrypts
    NOTHING and is refused outside a declared development environment."""

    host: str | None = None
    port: int = 587
    """Required EXPLICITLY in ``smtp`` mode, default or not. Conventionally 465
    for ``tls`` and 587 for ``starttls``, and the default is one of those — so
    a deployment that sets ``transport='tls'`` and says nothing about the port
    inherits 587 and hangs until the timeout with no diagnostic. Inheriting the
    wrong half of a pair is the failure this forbids; a deliberate 8465 is
    still allowed, because relays on non-standard ports are real."""

    username: str | None = None
    password: TransportableSecret | None = None
    """A secret type, so it cannot be printed by an accidental ``repr`` of the
    config — which is exactly what a startup diagnostic does."""

    from_address: str | None = None
    timeout_seconds: float = 10.0
    """The per-socket-operation timeout, and the budget for STARTING attempts.

    Not a ceiling on wall time, and stating it as one would be a promise the
    standard library does not keep: ``smtplib.SMTP(..., timeout=)`` applies per
    socket operation, so connect, EHLO, STARTTLS, AUTH and DATA can each
    consume it. The honest worst case for one delivery is roughly
    ``2 x timeout_seconds x protocol steps``, plus a 250 ms pause between
    attempts — the retry is bounded at two, and a second one only starts with
    at least a second of budget left.

    What the value does bound is how long an administrator waits before the
    answer comes back. Delivery happens after the invite has already committed,
    so exhausting it costs the message, never the invite.
    """

    allow_plain_dev: bool = False
    """Explicit opt-in for ``transport="plain_dev"``. Two settings rather than
    one: an unencrypted transport should take a deliberate second act, not a
    single value somebody copied from a tutorial."""

    @model_validator(mode="after")
    def _validate_smtp(self) -> "MailSettings":
        """A half-configured mail server FAILS STARTUP.

        The same convention as a half-configured OAuth provider (§4.6a), and
        for a stronger reason: a provider that is absent simply does not
        appear, whereas a mail server missing its host fails at the moment an
        administrator invites somebody — long after the deploy that broke it.
        """

        if self.mode != "smtp":
            # Not merely ignored. A deployment carrying SMTP settings under
            # `manual` sends nothing, and the operator who set GHSCI_MAIL__HOST
            # has no way to discover that except by noticing invitations never
            # arrive — which is the same silent failure the `smtp` branch below
            # exists to prevent, pointing the other way.
            #
            # `is not None` here, `not value` there, and the difference is load
            # bearing: an explicitly EMPTY host is a misconfiguration under
            # `smtp` but not something to complain about under `manual`.
            configured = _named(
                ("transport", self.transport),
                ("host", self.host),
                ("username", self.username),
                ("password", self.password),
                keep=lambda value: value is not None,
            )
            if configured:
                raise ValueError(
                    "mail.mode='manual' sends nothing, so it rejects "
                    + ", ".join(configured)
                    + "; set mail.mode='smtp' to use them"
                )
            return self
        missing = _named(
            ("transport", self.transport),
            ("host", self.host),
            ("from_address", self.from_address),
            keep=lambda value: not value,
        )
        # `port` has a usable default, so it can never be "missing" — it can
        # only be inherited, which is the dangerous case. Stated here rather
        # than smuggled through the filter above as a falsy value: the condition
        # is about whether the operator SAID anything, which no predicate over
        # the value itself can express.
        if "port" not in self.model_fields_set:
            missing.append("port")
        if missing:
            raise ValueError("mail.mode='smtp' requires " + ", ".join(sorted(missing)))
        if self.transport == "plain_dev" and not self.allow_plain_dev:
            raise ValueError(
                "mail.transport='plain_dev' sends credentials unencrypted; set "
                "mail.allow_plain_dev=true to confirm this is a development "
                "deployment"
            )
        if (self.username is None) != (self.password is None):
            raise ValueError("mail username and password must be set together")
        return self


class DeploymentConfig(BaseSettings):
    """Top-level deployment configuration.

    Read once at process start. Standard ``pydantic-settings`` loading:
    ``GHSCI_<section>__<field>`` environment variables populate the nested
    models (precedence: explicit kwargs > env > defaults). ``extra="forbid"``
    rejects unknown ``GHSCI_*`` vars (typo / removed-knob detection); env vars
    without the ``GHSCI_`` prefix are ignored, so web-server vars (``PORT``,
    ``ORIGIN``, …) can share the same ``.env`` without colliding.
    """

    model_config = SettingsConfigDict(
        env_prefix="GHSCI_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    edition: str = "community"
    """Which build this process is. Selects the composition — and, for the
    server edition, the storage default that goes with it (see
    ``_server_edition_defaults_to_postgres``).

    The single-machine build is ``community`` and must stay the default: an
    install that sets no environment at all gets the edition that needs no
    external services. Another edition sets its own name, and the composition root
    is the only thing that reads this — no branch on it belongs in a route, a
    repository, or an indicator (ADR 0007).

    A plain string rather than a ``Literal`` so this package does not have to name
    an edition it does not contain."""

    storage: StorageSettings = Field(default_factory=StorageSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)

    @model_validator(mode="before")
    @classmethod
    def _server_edition_defaults_to_postgres(cls, data: Any) -> Any:
        """The server edition's storage default IS Postgres.

        A default is a claim about what a thing is for, and the server edition
        exists to run against a database server — leaving its default at the
        embedded engine meant every deployment carried one extra setting to
        say the obvious, and forgetting it silently ran the wrong storage.

        Edition-scoped on purpose, in ``mode="before"`` so it fills only a
        genuinely ABSENT value: an explicit ``storage.backend`` — kwarg or
        ``GHSCI_STORAGE__BACKEND`` — always wins, so a server-edition install
        can still opt back to DuckDB by saying so. The community edition is
        untouched: its default stays the engine that needs no external
        services, which is the reason it is the default edition at all.
        """
        if isinstance(data, dict) and data.get("edition") == "server":
            storage = data.get("storage")
            if storage is None:
                data["storage"] = {"backend": "postgres"}
            elif isinstance(storage, dict):
                storage.setdefault("backend", "postgres")
        return data

    executor: ExecutorSettings = Field(default_factory=ExecutorSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    lineage: LineageSettings = Field(default_factory=LineageSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    geocoding: GeocodingSettings = Field(default_factory=GeocodingSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    gtfs: GtfsSettings = Field(default_factory=GtfsSettings)
    earth_engine: EarthEngineSettings = Field(default_factory=EarthEngineSettings)
    usgs: UsgsSettings = Field(default_factory=UsgsSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    mail: MailSettings = Field(default_factory=MailSettings)
    spatial_serving: SpatialServingSettings = Field(
        default_factory=SpatialServingSettings
    )
    reporting: ReportingSettings = Field(default_factory=ReportingSettings)
    i18n: I18nSettings = Field(default_factory=I18nSettings)
    privacy: PrivacySettings = Field(default_factory=PrivacySettings)

    @model_validator(mode="after")
    def _derive_cache_dir_from_data_dir(self) -> "DeploymentConfig":
        """Keep ``storage.data_dir`` the single storage-root knob.

        Cache and file-lineage paths follow it unless an operator explicitly
        configured either path.  In particular, the lineage default must not be
        CWD-relative: releases and containers commonly have a read-only working
        directory, and an offline reset of a relocated data tree must not leave
        application-owned lineage files behind elsewhere.
        """
        if "dir" not in self.cache.model_fields_set:
            self.cache.dir = self.storage.data_dir / "cache"
        if (
            self.lineage.transport == "file"
            and "file_path" not in self.lineage.model_fields_set
        ):
            self.lineage.file_path = self.storage.data_dir / "logs" / "openlineage"
        return self
