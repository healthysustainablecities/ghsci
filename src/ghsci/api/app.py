"""FastAPI application factory.

Two entry points:

- ``create_app(backend, *, cors=None)`` — explicit backend; used by
  tests that pass a backend without a deployment, and by anywhere that
  needs fine control over the storage handle.
- ``create_app_from_deployment(deployment=None)`` — production path.
  Constructs a ``StorageManager``, opens the global backend
  (``DuckdbBackend`` when ``DeploymentConfig.storage.backend ==
  'duckdb'``), and registers a FastAPI lifespan handler that closes
  the backend on shutdown.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID, uuid4

import anyio
from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from ghsci.api.account_deletion import AccountDeletionService
from ghsci.api.auth_dependencies import (
    AuthRuntime,
    require_admin_gate,
    require_session,
)
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.deletion_service import DeletionReconciler, ProjectDeletionService
from ghsci.api.dependencies import (
    require_incident_owner,
    require_project,
    require_run_owner,
    require_shared_maintenance_lease,
    require_workflow_run_owner,
)
from ghsci.api.errors import (
    ApiRouteNotFoundError,
    MaintenanceInProgressError,
    ProblemError,
    http_exception_handler,
    problem_error_handler,
    project_in_use_handler,
    register_static_problem_handlers,
    request_validation_handler,
    storage_error_handler,
    unhandled_exception_handler,
    validation_handler,
)
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
from ghsci.api.middleware import (
    BodySizeLimitMiddleware,
    HeadMiddleware,
    RateLimitHeadersMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from ghsci.api.network_guard import LocalCallersOnlyMiddleware
from ghsci.api.openapi import install_contract, operation_id
from ghsci.api.origin_guard import OriginGuardMiddleware
from ghsci.api.region_thumbnails import (
    fill_missing_region_thumbnails,
    record_region_thumbnail,
)
from ghsci.api.routes.account import router as account_router
from ghsci.api.routes.admin import router as admin_router
from ghsci.api.routes.analysis import router as analysis_router
from ghsci.api.routes.assets import router as assets_router
from ghsci.api.routes.attribution import router as attribution_router
from ghsci.api.routes.auth import router as auth_router
from ghsci.api.routes.catalog import router as catalog_router
from ghsci.api.routes.config import router as config_router
from ghsci.api.routes.gtfs import project_router as project_gtfs_router
from ghsci.api.routes.health import router as health_router
from ghsci.api.routes.incidents import (
    incidents_router,
    project_incidents_router,
    run_incidents_router,
)
from ghsci.api.routes.indicator_results import router as indicator_results_router
from ghsci.api.routes.indicators import router as indicators_router
from ghsci.api.routes.layers import router as layers_router
from ghsci.api.routes.privacy import router as privacy_router
from ghsci.api.routes.project_deletions import router as project_deletions_router
from ghsci.api.routes.projects import router as projects_router
from ghsci.api.routes.regions import project_router as project_regions_router
from ghsci.api.routes.regions import router as regions_router
from ghsci.api.routes.reports import router as reports_router
from ghsci.api.routes.system import admission_router
from ghsci.api.routes.system import router as system_router
from ghsci.api.routes.templates import router as templates_router
from ghsci.api.routes.tokens import router as tokens_router
from ghsci.api.routes.uploads import router as uploads_router
from ghsci.api.routes.workflow import router as workflow_router
from ghsci.api.routes.workflow import runs_router as workflow_runs_router
from ghsci.api.routes.workspace import router as workspace_router
from ghsci.api.token_scopes import index_token_routes, install_token_security
from ghsci.api.usage_sweep import SweepState, sweep_forever
from ghsci.auth.activation import check_startup_invariants, check_store_marker
from ghsci.auth.deployment_security import validate_auth_deployment
from ghsci.auth.mail import build_invitation_delivery
from ghsci.auth.oauth import OAuthService
from ghsci.auth.passwords import PasswordService
from ghsci.auth.ratelimit import LoginRateLimiter, RequestRateLimiter
from ghsci.auth.sessions import SESSION_SWEEP_INTERVAL_S, SessionService
from ghsci.auth.tokens import ENDED_TOKEN_RETENTION, AccessTokenService
from ghsci.auth.totp import TotpService
from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.editions import load_edition_overlay
from ghsci.launch.run_launcher import (
    LocalRunLauncher,
    build_run_launcher,
    should_use_worker,
)
from ghsci.observability import configure_logging
from ghsci.orchestration import (
    InMemoryLineageEmitter,
    OrchestrationEventBus,
    build_lineage_emitter,
)
from ghsci.orchestration.resource_budget import ApplyAdmission
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.redaction import Redactor
from ghsci.settings.deployment import (
    AuthSettings,
    CorsSettings,
    DeploymentConfig,
    MailSettings,
)
from ghsci.storage import project_lease
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.errors import StorageError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.incident import IncidentWrite
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
)
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.tile_cache import open_map_tile_cache

# NEVER re-import `logging` inside a function in this module. A local `import
# logging` — even one guarded by an `if` that is usually false — makes the name
# FUNCTION-LOCAL for the whole factory, and `_lifespan` is a closure over it.
# Two such imports existed, both in branches that rarely fire, so every error
# handler inside the lifespan loop raised `NameError` instead of logging. The
# periodic auth sweep then killed the lifespan task, whose teardown closed the
# identity store: authentication returned 503 for every request, permanently,
# about fifteen minutes after each start.
_log = logging.getLogger("ghsci.api.app")


def _warn_about_foreign_project_leases(
    deployment: DeploymentConfig, control_plane: Any
) -> None:
    """Report, at boot, any project database owned by a process that is not us.

    Normally there is none: a worker watches a liveness pipe and exits the moment
    its parent dies, so a `uvicorn --reload` restart leaves nothing behind. But
    "normally" is not "always" — a worker mid-syscall can outlive the restart by a
    moment — and this is the one condition that makes a project inexplicably
    refuse to open. Saying so at startup, with the PID, turns a mystery into a
    one-line diagnosis.

    Deliberately does NOT kill the holder. PIDs are recycled, so signalling one we
    only inferred from a lock file risks killing something unrelated; and the
    process either finishes its run (fine) or exits on its liveness pipe (fine).
    """
    # Locks are the whole safety story here, so a filesystem that cannot hold one
    # has to be said out loud. Loud rather than fatal: refusing to boot would strand
    # an operator whose deployment has worked so far, and the risk only bites when
    # two processes contend.
    unsafe = project_lease.network_filesystem_warning(deployment.storage.data_dir)
    if unsafe is not None:
        _log.error(
            "data_dir is on a %s filesystem; DuckDB and flock locking are "
            "unreliable there, so two processes may write one project database. "
            "Move storage to a local disk.",
            unsafe,
            extra={"event": "unsafe_storage_filesystem", "component": "api"},
        )

    try:
        projects = control_plane.project_config.list_projects()
    except Exception:  # noqa: BLE001 - never block startup on a diagnostic
        return
    for record in projects:
        try:
            holder = project_lease.probe(_resolve_project_path(deployment, record.id))
        except Exception:  # noqa: BLE001
            continue
        if holder is None:
            continue
        _log.warning(
            "project %s database is held by another process at startup: %s",
            record.id,
            holder.describe(),
            extra={
                "event": "foreign_project_lease_at_startup",
                "component": "api",
                "retryable": True,
            },
        )


_DEFAULT_CORS = CorsSettings()
_ALLOW_HEADERS = [
    "Content-Type",
    "Idempotency-Key",
    "traceparent",
    "tracestate",
    "X-Request-ID",
    "If-None-Match",
    "If-Modified-Since",
]
_EXPOSE_HEADERS = [
    "ETag",
    "Last-Modified",
    "Location",
    "Link",
    "RateLimit",
    "RateLimit-Policy",
    "Deprecation",
    "Sunset",
    "Retry-After",
    "Preference-Applied",
    "X-Request-ID",
    "Idempotent-Replayed",
]


_DEFAULT_MAX_BODY_BYTES = 10 * 1024 * 1024  # matches ServerSettings default (10 MB)


def build_auth_runtime(
    auth: AuthSettings, auth_store: AuthStore, mail: MailSettings | None = None
) -> AuthRuntime:
    """Every service the auth surface resolves off ``app.state.auth_runtime``.

    Its own function so a test can stand up the auth routers over a bare app
    without the rest of ``create_app`` — the DuckDB tier included — and still
    get the limiters, TTLs and delivery the real app wires.
    """

    if auth.totp_encryption_keys is None:
        raise ValueError("build_auth_runtime requires totp_encryption_keys")
    # A provider needs BOTH credentials and public_base_url to be usable:
    # redirect_uri comes from config and must match the registered value
    # byte-for-byte (§4.4). A half-configured provider is treated as
    # absent rather than offered and then failing at the callback.
    oauth_service = OAuthService(auth) if auth.public_base_url else None
    if oauth_service is not None and not oauth_service.configured_providers():
        # Construction owns an httpx pool. A canonical base URL without a
        # complete provider is valid configuration, but discarding the
        # unusable service must not discard its open sockets with it.
        oauth_service.close()
        oauth_service = None
    return AuthRuntime(
        settings=auth,
        store=auth_store,
        sessions=SessionService(auth),
        totp=TotpService(auth.totp_encryption_keys),
        passwords=PasswordService(max_concurrency=auth.argon2_max_concurrency),
        limiter_account=LoginRateLimiter(
            max_failures=auth.login_rate_limit_account_attempts,
            window_s=auth.login_rate_limit_window_s,
        ),
        limiter_source=LoginRateLimiter(
            max_failures=auth.login_rate_limit_source_attempts,
            window_s=auth.login_rate_limit_window_s,
        ),
        limiter_public_auth=RequestRateLimiter(
            max_requests=auth.public_auth_max_per_ip_per_hour,
            window_s=3600,
        ),
        limiter_public_auth_global=RequestRateLimiter(
            max_requests=auth.public_auth_max_per_hour,
            window_s=3600,
            max_keys=1,
        ),
        limiter_access_requests=RequestRateLimiter(
            max_requests=auth.access_request_max_per_ip_per_hour,
            window_s=3600,
        ),
        limiter_access_requests_global=RequestRateLimiter(
            max_requests=auth.access_request_max_per_hour,
            window_s=3600,
            # One global counter, so a small map is the whole map.
            max_keys=1,
        ),
        limiter_invite_mint=RequestRateLimiter(
            max_requests=auth.invite_mint_max_per_address_per_hour,
            window_s=3600,
        ),
        limiter_invite_mint_global=RequestRateLimiter(
            max_requests=auth.invite_mint_max_per_hour,
            window_s=3600,
            max_keys=1,
        ),
        limiter_data_export=RequestRateLimiter(
            max_requests=auth.data_export_max_per_account_per_hour,
            window_s=3600,
        ),
        limiter_data_export_global=RequestRateLimiter(
            max_requests=auth.data_export_max_per_hour,
            window_s=3600,
            max_keys=1,
        ),
        tokens=AccessTokenService(auth),
        limiter_token=RequestRateLimiter(
            max_requests=auth.access_token_rate_limit_per_minute, window_s=60
        ),
        limiter_token_user=RequestRateLimiter(
            max_requests=auth.access_token_user_rate_limit_per_minute, window_s=60
        ),
        # Same thresholds as the login source bucket, a bucket of its own:
        # a script stuck on a revoked token must not back off its whole
        # network's sign-ins.
        limiter_token_failures=LoginRateLimiter(
            max_failures=auth.login_rate_limit_source_attempts,
            window_s=auth.login_rate_limit_window_s,
        ),
        limiter_token_create=RequestRateLimiter(
            max_requests=auth.access_token_create_max_per_hour, window_s=3600
        ),
        limiter_token_denial_audit=RequestRateLimiter(max_requests=1, window_s=60),
        oauth=oauth_service,
        invitations=build_invitation_delivery(mail or MailSettings()),
    )


def create_app(
    backend: GlobalBackend,
    *,
    cors: CorsSettings | None = None,
    reconcile_at_startup: bool = True,
    max_body_bytes: int = _DEFAULT_MAX_BODY_BYTES,
    db_max_pending_requests: int = 16,
    db_admission_timeout_s: float = 2.0,
    db_max_concurrent_execution: int = 8,
    admission_marker_path: Path | None = None,
    frontend_dir: Path | None = None,
    enable_docs: bool = True,
    auth: AuthSettings | None = None,
    auth_store: AuthStore | None = None,
    mail: MailSettings | None = None,
) -> FastAPI:
    """Build the FastAPI app over an already-opened backend.

    ``reconcile_at_startup`` (default ``True``) runs the orphaned-
    run/task cleanup pass against the global tier — correct for
    the v1 single-process deployment model. Set to ``False`` for
    multi-worker uvicorn or any setup where another process may
    have legitimate in-flight rows on the same backend; in those
    deployments the reconciliation race documented inline below
    can clobber other workers' active work, and v1.x will replace
    this with per-worker leases. Codex M6 review #5 surfaced the
    risk; the knob makes the trade-off explicit instead of
    implicit.
    """
    app = FastAPI(
        title="GHSCI API",
        version="0.1.0",
        # Swagger UI's "Try it out" issues real mutating requests from the
        # visitor's browser — so on a reachable host the docs are a console,
        # not a reference page. Off in production.
        # `/openapi.json` stays either way (it is data); FastAPI drops
        # `/docs/oauth2-redirect` along with `docs_url`.
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        # Handler names, not `<name>_api_v1_<path>_<method>` (ghsci.api.openapi).
        generate_unique_id_function=operation_id,
        # NEVER add dependencies=[...] here: app.frontend() builds a
        # _FrontendRouteGroup that inherits the app router's dependency list and
        # solves it on every match — an app-wide auth dependency would gate the
        # SPA shell itself and make /login unreachable (21_MULTI_USER.md §4.1).
        # Cross-cutting dependencies attach per-router at the include_router
        # calls below.
    )
    app.state.backend = backend
    app.state.event_bus = OrchestrationEventBus()
    # Shared/exclusive coordinator gating mutations against an in-flight factory reset
    # (the DB gate does not serialize filesystem writers or the gate-free FS phase),
    # and — via the marker — against a deploy about to swap the release underneath a
    # running apply. The marker is re-``exists()``-checked per acquisition rather than
    # read once at startup: the deploy creates it while this process is running, and a
    # cached answer would make the barrier useless.
    app.state.admission_marker_path = admission_marker_path
    app.state.maintenance = MaintenanceCoordinator(
        admission_blocked=lambda: (
            admission_marker_path is not None and admission_marker_path.exists()
        )
    )
    # The storage sweep's status and its request signal. Constructed here, not in
    # the lifespan, so the routes can read the status on an app whose lifespan
    # never ran (a documentation or test app) instead of raising.
    app.state.usage_sweep = SweepState()
    # Live apply-worker subprocesses, owned by a WorkerSupervisor keyed by run_id
    # so cancel can signal the right process and lifespan shutdown can reap any
    # survivors. Unused on the in-process path (a test app with no bound
    # deployment / apply_in_subprocess off). Replaces the bare
    # ``app.state.workers`` dict + per-route drop closures.
    app.state.worker_supervisor = WorkerSupervisor()
    # How a prepared run gets started (ADR 0007 P0 seam 3). Local subprocesses is
    # the default for the same reason the in-memory lineage emitter below is: a
    # bare `create_app` has no deployment to read a choice from, and the choice
    # that needs no external service is the right one to assume.
    # `create_app_from_deployment` overwrites this from `queue.backend`.
    app.state.run_launcher = LocalRunLauncher()

    # Default emitter: in-memory (test-friendly, zero filesystem
    # I/O). create_app_from_deployment overwrites with a
    # FileLineageEmitter pointed at DeploymentConfig.lineage.file_path.
    app.state.lineage_emitter = InMemoryLineageEmitter()
    # Process-serialized DuckDB execution gate: bounds admitted+queued DB requests and
    # keeps synchronous DB work off the event loop (ghsci.api.db_gate).
    app.state.db_gate = DbExecutionGate(
        max_pending=db_max_pending_requests,
        admission_timeout_s=db_admission_timeout_s,
        max_concurrent_execution=db_max_concurrent_execution,
    )
    # Baseline tile responses are keyed by the immutable build version carried
    # in the manifest. Tests and explicitly-unbound apps get a NullCache;
    # create_app_from_deployment replaces it with the configured bounded cache.
    # Striped locks coalesce concurrent misses for the same tile without an
    # unbounded per-key lock registry. Cache calls block (the SQLite tile store
    # reads and writes a file), so the route makes them on worker threads under
    # a limiter of their own: a hit never queues behind the threadpool's other
    # work, and the store's connections are bounded by it.
    app.state.map_tile_cache = open_map_tile_cache()
    app.state.map_tile_locks = tuple(asyncio.Lock() for _ in range(64))
    app.state.map_tile_cache_limiter = anyio.CapacityLimiter(16)
    # (project_id, grain) -> (map generation version, publishable feature ids).
    # The reporting scope costs a full transitive containment closure to derive but
    # changes only when a build publishes, so it is memoized against the same
    # generation identity the tile cache uses. One entry per (project, grain): a new
    # generation replaces its predecessor, so this is bounded by project count.
    app.state.reporting_scope_cache = {}
    # Reconciliation pass per 12_ORCHESTRATION.md "Failure
    # propagation" + 02_DATABASE_ARCHITECTURE.md "Cross-DB references
    # and transaction policy". Marks runs/tasks left in non-terminal
    # states by a previous process death as ``failed``+orphaned so
    # subsequent applies aren't blocked by stale in-flight rows.
    #
    # What "orphaned" means is the adapter's to decide, and the two
    # adapters decide it differently because their evidence differs.
    # DuckDB is single-process by construction, so "this process is
    # starting" IS the evidence: every non-terminal row is stale, and
    # multi-worker uvicorn against it must set
    # ``reconcile_at_startup=False`` (there is no lease to consult).
    # Postgres holds a session advisory lock per live launcher and
    # sweeps only rows whose launcher's lock nobody holds — so its
    # reconcile is safe with concurrent replicas, and running it at
    # startup everywhere is correct rather than merely conventional.
    if reconcile_at_startup:
        run_count = backend.run.reconcile_orphaned()
        task_count = backend.task.reconcile_orphaned()
        if run_count or task_count:
            logging.getLogger("ghsci.api").warning(
                "startup reconciliation marked %d runs and %d tasks "
                "as orphaned; assuming previous process died with "
                "in-flight work",
                run_count,
                task_count,
            )

    # Starlette runs the *last-added* middleware outermost. Runtime order,
    # outermost → innermost, once the factory finishes:
    #   RequestContextMiddleware  (request_id/traceparent — added LAST, further
    #                              down, so even the guards' own rejections
    #                              carry the ids and log with context)
    #   HeadMiddleware            (HEAD runs as GET without the content; outside
    #                              GZip, so HEAD's headers are the GET's)
    #   LocalCallersOnlyMiddleware (auth disabled, no opt-in: this machine only)
    #   OriginGuardMiddleware     (every mode; added after the auth block)
    #   GZipMiddleware            (compresses large JSON/MVT responses)
    #   CORSMiddleware            (preflight + CORS headers)
    #   BodySizeLimitMiddleware   (rejects oversized bodies before handlers)
    #   SecurityHeadersMiddleware (adds HSTS, CSP, etc.)
    #   RateLimitHeadersMiddleware (RateLimit fields for the quotas a route
    #                              reported; innermost, on the scope it wrote)
    #   router
    cors_settings = cors if cors is not None else _DEFAULT_CORS
    app.add_middleware(RateLimitHeadersMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, docs_enabled=enable_docs)
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_body_bytes=max_body_bytes,
        # File uploads stream to disk under their own per-profile size cap;
        # exempt them from the in-memory buffer-and-count guard.
        exempt_prefixes=("/api/v1/uploads",),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_settings.allow_origins,
        allow_credentials=cors_settings.allow_credentials,
        allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=_ALLOW_HEADERS,
        expose_headers=_EXPOSE_HEADERS,
        max_age=cors_settings.max_age_s,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1_024, compresslevel=5)

    # The fixed-shape mappings (project/snapshot/generic not-found, cursor,
    # parse, unresolvable-config) register from errors._STATIC_PROBLEMS.
    register_static_problem_handlers(app)
    app.add_exception_handler(ProjectInUseError, project_in_use_handler)
    # Every app-defined ProblemError subclass shares one handler — each carries
    # its own status/code/title/context; Starlette dispatches subclasses by MRO
    # (the specific handlers above + the StorageError/Exception nets below still
    # win for their own types).
    app.add_exception_handler(ProblemError, problem_error_handler)
    app.add_exception_handler(ValidationError, validation_handler)
    app.add_exception_handler(RequestValidationError, request_validation_handler)
    # Starlette's own 404/405 and any HTTPException a route raises, which
    # FastAPI would otherwise answer as `{"detail": ...}`.
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    # Safety net: any typed StorageError subclass without a specific handler
    # above (PreconditionFailed/CycleDetected/DuplicateRun/…) keeps its own
    # status/code instead of collapsing to the 500 catch-all. Registered last
    # among the typed handlers; the specific ones still win by MRO.
    app.add_exception_handler(StorageError, storage_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    # Every mutating request on these routers takes a shared maintenance lease so
    # a factory reset's exclusive lease drains + blocks them (new mutations → 503).
    # Reads and the factory-reset route itself are exempted inside the dependency.
    # Per-router rather than FastAPI(dependencies=...) so the SPA/static routes
    # never solve it (§4.1 above); phase 2 prepends require_session to this list,
    # in that order, so an unauthenticated mutating request is 401'd before it
    # ever takes a lease. health_router stays bare — it must answer while a
    # reset holds the exclusive lease.
    # ---- Multi-user auth (21_MULTI_USER.md §4.0) ------------------------
    #
    # Mounted only when mode != disabled: in `disabled` the deployment is the
    # legacy shared workspace and no auth surface exists at all. The runtime
    # bundle is built here so every dependency resolves it off app.state; the
    # cross-field startup validation (secret/keys/sentinel) belongs to
    # create_app_from_deployment — this factory trusts its inputs so tests
    # can compose freely.
    if auth is not None and auth.mode != "disabled":
        if auth_store is None:
            raise ValueError("create_app: auth.mode != 'disabled' requires auth_store")
        if auth.secret_key is None or auth.totp_encryption_keys is None:
            raise ValueError(
                "create_app: auth.mode != 'disabled' requires secret_key and "
                "totp_encryption_keys"
            )
        app.state.auth_runtime = build_auth_runtime(auth, auth_store, mail)
        app.include_router(auth_router)
        app.include_router(tokens_router)
        # What the signed-in user can do about their own data: download it,
        # or close the account. Beside the auth router, under the same prefix.
        app.include_router(account_router)
        app.include_router(admin_router)

    # ---- Defence in depth for the auth-off workspace (plan SEC-1) -------
    #
    # `auth=None` is a bare app — tests and tools — and gets exactly what a
    # deployment that says nothing gets: the defaults, which are closed.
    exposure = auth if auth is not None else AuthSettings()
    signed_in = exposure.mode != "disabled"
    # The Origin / Sec-Fetch-Site check (§4.3) runs in EVERY mode. It used to
    # be installed inside the auth block above, so the one mode whose admin
    # gate passes every caller was also the one mode a hostile web page could
    # drive through the local user's browser: a cross-site POST of the reset
    # phrase to localhost was answered by the factory reset. With auth off the
    # comparison is against the request's own Host — public_base_url is an auth
    # setting, dormant and unvalidated in that mode, so it must not decide.
    app.add_middleware(
        OriginGuardMiddleware,
        public_base_url=(
            str(exposure.public_base_url)
            if signed_in and exposure.public_base_url
            else None
        ),
    )
    # And with sign-in off, only this machine is answered unless the operator
    # opted in (network_guard.py says why per request and not at startup). Once
    # sign-in is on, every route has its own session gate, and this would only
    # lock remote administrators out.
    if not signed_in:
        if exposure.allow_unauthenticated_network_access:
            _log.warning(
                "authentication is disabled and auth."
                "allow_unauthenticated_network_access is set: anyone who can "
                "reach this server can read, change and delete every project, "
                "including a factory reset. Keep the port private (compose.yaml "
                "publishes it on 127.0.0.1 only) or turn on accounts.",
                extra={"event": "unauthenticated_network_access_allowed"},
            )
        else:
            app.add_middleware(LocalCallersOnlyMiddleware)

    # Outside the origin guard and GZip, inside the request context.
    app.add_middleware(HeadMiddleware)

    # Added last ⇒ true outermost (see the stack comment above): a BodySize 413
    # or a guard's 403 must carry X-Request-ID/traceparent like every other
    # response — 17_API_DESIGN.md says "echoed on every response, including
    # errors", and rejections produced by the guards themselves are the easy
    # ones to lose.
    app.add_middleware(RequestContextMiddleware)

    # require_session FIRST, then the maintenance lease (§4.1 ordering): an
    # unauthenticated mutating request must be 401'd before it takes a shared
    # lease. In `disabled` mode require_session is a no-op pass-through, so
    # this list is behaviourally identical to today until the flag flips.
    # require_session also stashes the resolved identity on request.state, which
    # the per-route require_project guard and the project loaders read to
    # enforce ownership without re-resolving the session.
    protected = [
        Depends(require_session),
        Depends(require_shared_maintenance_lease),
    ]
    # Wholly project-scoped routers (every route carries {project_id}): the
    # ownership gate rides at router level. read/write is the same owner-only
    # rule today (§5.1), so one guard covers both.
    project_scoped = protected + [Depends(require_project("write"))]
    # Indirect-resource routers resolve the resource → its project → owner.
    workflow_run_scoped = protected + [Depends(require_workflow_run_owner)]
    run_scoped = protected + [Depends(require_run_owner)]
    incident_scoped = protected + [Depends(require_incident_owner)]
    # /system/* reads are admin-only (system_admin); each mutation additionally
    # carries the named system_admin_recent dependency at route level. The
    # mode-aware base gate passes through in disabled mode (legacy) and requires
    # a confirmed admin once auth is on — always mounted, so it must not 401 a
    # disabled-mode deployment.
    system_protected = [
        Depends(require_admin_gate),
        Depends(require_shared_maintenance_lease),
    ]
    # projects_router is MIXED (GET /projects is authenticated-not-owned); its
    # {project_id} routes attach require_project per-route in the decorator.
    app.include_router(workflow_router, dependencies=project_scoped)
    app.include_router(workflow_runs_router, dependencies=workflow_run_scoped)
    app.include_router(health_router)
    # Bare for the same reason health_router is: `switch.sh` polls this from the
    # box with no session, and an admin gate here does not protect the drain —
    # it blinds it. Under enforced auth the 401 read as "API unreachable", so
    # the deploy skipped both the lease count and the marker assertion and tore
    # the tree out from under whatever was in flight. It carries no user or
    # project data. The rest of system_router keeps the admin gate below.
    app.include_router(admission_router)
    # Bare, like health_router: the catalog is public, so an app-level auth
    # dependency here would gate the one surface a logged-out visitor is meant
    # to reach. The instantiate route carries its own `require_session` in the
    # decorator rather than inheriting one from the mount.
    app.include_router(templates_router)
    # Bare and mounted in every mode: the privacy notice is for people the app
    # holds data about, signed in or not — the access-request form links it to
    # visitors with no account, and a `disabled` deployment still logs.
    app.include_router(privacy_router)
    app.include_router(projects_router, dependencies=protected)
    # NOT project_scoped: the operation outlives the project, so there is no
    # owner row left to resolve. `requested_by` on the ledger is the check.
    app.include_router(project_deletions_router, dependencies=protected)
    app.include_router(regions_router, dependencies=protected)
    app.include_router(project_regions_router, dependencies=project_scoped)
    app.include_router(run_incidents_router, dependencies=run_scoped)
    app.include_router(project_incidents_router, dependencies=project_scoped)
    app.include_router(incidents_router, dependencies=incident_scoped)
    app.include_router(catalog_router, dependencies=protected)
    app.include_router(config_router, dependencies=protected)
    app.include_router(project_gtfs_router, dependencies=project_scoped)
    app.include_router(uploads_router, dependencies=protected)
    app.include_router(indicators_router, dependencies=project_scoped)
    app.include_router(indicator_results_router, dependencies=project_scoped)
    app.include_router(assets_router, dependencies=project_scoped)
    app.include_router(attribution_router, dependencies=project_scoped)
    app.include_router(analysis_router, dependencies=project_scoped)
    app.include_router(layers_router, dependencies=project_scoped)
    app.include_router(workspace_router, dependencies=project_scoped)
    app.include_router(reports_router, dependencies=project_scoped)
    app.include_router(system_router, dependencies=system_protected)

    # KEEP LAST among normal routes. Any router included below this point would be
    # shadowed by the catch-all, which matches every unclaimed /api path.
    #
    # It exists because the SPA is mounted at "/" (below): FastAPI's frontend
    # fallback returns index.html for any request whose Accept admits HTML *or a
    # bare */* — the default for curl and requests — so `GET /api/v1/typo` would
    # answer HTML 200 instead of a problem document.
    #
    # GET/HEAD only, which is the entire method set the frontend mount serves, so
    # every other method still reaches Starlette's own 405 handling untouched. The
    # one behaviour this *could* change is a GET against a path that exists but has
    # no GET handler — 404 here instead of 405. No such route exists today (every
    # POST path also serves GET); test_api_fallback.py pins that, so adding one
    # fails loudly rather than silently downgrading its 405.
    # response_model=None: the handler only ever raises, and FastAPI would
    # otherwise try to build a response field out of the NoReturn annotation.
    @app.api_route(
        "/api", methods=["GET", "HEAD"], include_in_schema=False, response_model=None
    )
    @app.api_route(
        "/api/{rest:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
        response_model=None,
    )
    async def _api_path_not_found(rest: str = "") -> NoReturn:
        raise ApiRouteNotFoundError(f"no API route matches {rest!r}")

    # Personal access tokens (§4.10): resolve the closed scope map onto the routes
    # just included, and publish the bearer scheme on the operations it grants.
    # After every router, or a route included later would be missing from both.
    if auth is not None and auth.mode != "disabled":
        index_token_routes(app)
        install_token_security(app)

    # The schema documents the errors the handlers send: a default problem, 400
    # for validation, and what each route's gates answer. Installed after the
    # bearer scheme, so the statuses it adds become shared problems too.
    install_contract(app)

    # Low-priority by contract: FastAPI checks every path operation above first and
    # only falls back to the static build, so this cannot shadow the API. Mounted
    # only when configured — `check_dir=True` would otherwise raise at construction
    # for the many callers that build an app with no frontend present.
    if frontend_dir is not None:
        app.frontend("/", directory=frontend_dir, fallback="index.html")

    return app


# Moved to `ghsci.editions` so the worker subprocess — which selects a storage
# backend from the deployment it was handed, without ever building an app — can
# load the same overlay the composition root does. Re-exported under the old
# name: this module is where existing callers and tests look for it.
_load_edition_overlay = load_edition_overlay


def build_app(
    deployment: DeploymentConfig | None = None,
    *,
    cors: CorsSettings | None = None,
) -> FastAPI:
    """Production entry point — builds a StorageManager + lifespan-managed backend.

    The ``DeploymentConfig.storage.backend`` setting selects the
    backend; default ``duckdb`` opens the global DuckDB file under
    ``DeploymentConfig.storage.global_db_path`` and applies the v1
    migrations on construction.

    The edition overlay loads FIRST, because registration has to precede
    selection: ``storage.backend`` and ``queue.backend`` are resolved below, and
    an adapter that has not registered by then does not exist yet.
    """

    deployment = deployment or DeploymentConfig()
    _load_edition_overlay(deployment.edition)
    # Configure structured logging at the composition root, before anything else,
    # so even the startup validation below emits correlated records.
    configure_logging(deployment)
    # Production safety: require ``uploads_dir`` unless the operator
    # has explicitly opted into unrestricted source paths
    # (``allow_unrestricted_uploads=True``). Codex M6 review #15
    # caught the prior default — None ``uploads_dir`` silently
    # disabled the path sandbox at runtime, so a default-config
    # deployment was a server-side file read + DoS surface.
    if (
        deployment.storage.uploads_dir is None
        and not deployment.storage.allow_unrestricted_uploads
    ):
        raise ValueError(
            "DeploymentConfig.storage.uploads_dir is required for "
            "production API deployments. Set it to the operator-"
            "controlled directory under which client source paths "
            "must resolve, OR set "
            "DeploymentConfig.storage.allow_unrestricted_uploads=True "
            "to explicitly opt in to unsandboxed paths (dev only)."
        )
    # Production safety: ``frontend_dir`` is optional so tests and API-only
    # deployments can skip it, but that makes a dropped environment variable
    # indistinguishable from a healthy API — /health passes either way and the
    # UI is simply gone. ``serve_frontend`` turns that into a startup failure.
    frontend_dir = deployment.server.frontend_dir
    if deployment.server.serve_frontend:
        if frontend_dir is None:
            raise ValueError(
                "DeploymentConfig.server.serve_frontend is True but "
                "server.frontend_dir is unset. Point it at the built SPA "
                "(adapter-static output), or set serve_frontend=False for an "
                "API-only deployment."
            )
        if not (frontend_dir / "index.html").is_file():
            raise ValueError(
                f"DeploymentConfig.server.frontend_dir ({frontend_dir}) has no "
                "readable index.html. Expected the adapter-static build output; "
                "run `npm run build` in svelte/ or correct the path."
            )
    # ---- Multi-user auth startup invariants (21_MULTI_USER.md §4.0) -----
    #
    # The symmetric sentinel check runs in EVERY mode — `disabled` after the
    # cutover must refuse just as `enforced` before it does — and the
    # cross-field requirements (secret ≥32 bytes, TOTP key ring) are
    # startup failures, not silent downgrades.
    auth_settings = deployment.auth
    check_startup_invariants(auth_settings)
    validate_auth_deployment(auth_settings, deployment.mail)
    if auth_settings.mode != "disabled":
        if (
            auth_settings.secret_key is None
            or len(auth_settings.secret_key.get_secret_value().encode("utf-8")) < 32
        ):
            raise ValueError(
                "GHSCI_AUTH__SECRET_KEY must be set (>=32 bytes) whenever "
                "GHSCI_AUTH__MODE is not 'disabled'. Generate one with: "
                'python -c "import secrets;print(secrets.token_urlsafe(48))"'
            )
        if auth_settings.totp_encryption_keys is None:
            raise ValueError(
                "GHSCI_AUTH__TOTP_ENCRYPTION_KEYS must be set whenever "
                "GHSCI_AUTH__MODE is not 'disabled' (format: "
                "'v1:<urlsafe-b64 32-byte key>[,older...]'). Generate one "
                'with: python -c "import base64,secrets;'
                "print('v1:'+base64.urlsafe_b64encode(secrets.token_bytes(32))"
                '.decode())"'
            )

    # The pasted links' key ring is read before anything opens: one that cannot
    # be read stops the start, as the TOTP ring does, rather than failing the
    # first save of a link with a key.
    from ghsci.auth.key_ring import KeyRing

    link_ring_value = deployment.gtfs.link_secret_key_ring()
    link_ring = (
        KeyRing(link_ring_value, name="GHSCI_GTFS__LINK_SECRET_KEYS")
        if link_ring_value
        else None
    )

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    auth_store = manager.open_auth_store() if auth_settings.mode != "disabled" else None
    if auth_store is not None and auth_settings.mode == "enforced":
        # Sentinel present + no database marker = a restored pre-activation
        # backup; fail closed with the repair instruction (§4.0).
        with auth_store.repository() as _auth_repo:
            check_store_marker(auth_settings, _auth_repo)

    def _sweep_auth_store(store: Any) -> None:
        from datetime import timedelta

        from ghsci.auth.sessions import utcnow

        now = utcnow()
        with store.repository() as repo:
            removed = repo.sweep_expired(now)
            # Handled access requests age out; PENDING ones never do — an
            # unanswered request is the queue, not litter.
            retired = repo.sweep_access_requests(
                handled_before=now
                - timedelta(days=deployment.auth.access_request_retention_days)
            )
            # Unaccepted and long expired. Accepted rows stay — they record who
            # vouched for whom.
            collected = repo.sweep_invites(
                expired_before=now
                - timedelta(days=deployment.auth.invite_retention_days)
            )
            # Revoked or expired a month ago: long enough for the token list to
            # say "expired", and for a refusal to say why.
            ended = repo.sweep_access_tokens(ended_before=now - ENDED_TOKEN_RETENTION)
        if retired:
            logging.getLogger("ghsci.auth").info(
                "auth sweep retired %d handled access request(s)", retired
            )
        if collected:
            logging.getLogger("ghsci.auth").info(
                "auth sweep collected %d expired invite(s)", collected
            )
        if ended:
            logging.getLogger("ghsci.auth").info(
                "auth sweep removed %d ended access token(s)", ended
            )
        if removed:
            logging.getLogger("ghsci.auth").info(
                "auth sweep removed %d expired records", removed
            )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stop_reconciliation = asyncio.Event()

        async def _reconcile_workflows() -> None:
            """Periodic safety sweep; callbacks remain the fast path."""

            next_cache_maintenance = asyncio.get_running_loop().time() + 900.0
            next_session_sweep = (
                asyncio.get_running_loop().time() + SESSION_SWEEP_INTERVAL_S
            )
            while not stop_reconciliation.is_set():
                try:
                    await asyncio.wait_for(stop_reconciliation.wait(), timeout=2.0)
                except TimeoutError:
                    reconciler = getattr(_app.state, "workflow_reconciler", None)
                    if reconciler is not None:
                        try:
                            await asyncio.to_thread(reconciler.periodically)
                        except Exception:
                            # Reconciliation is a safety sweep. A transient
                            # failure is observable and retried on the next
                            # interval; it must not tear down the API process.
                            logging.getLogger("ghsci.workflow.recovery").exception(
                                "periodic workflow reconciliation failed"
                            )
                    if (
                        deployment.cache.enabled
                        and asyncio.get_running_loop().time() >= next_cache_maintenance
                    ):
                        from ghsci.cache.maintenance import (
                            enforce_shared_cache_budget,
                        )

                        try:
                            await asyncio.to_thread(
                                enforce_shared_cache_budget,
                                deployment.cache.dir,
                                _app.state.control_plane.cache_catalog,
                                max_bytes=deployment.cache.loader_max_bytes,
                            )
                        except Exception:  # noqa: BLE001 - retention is fail-open
                            logging.getLogger("ghsci.cache").exception(
                                "periodic cache maintenance failed"
                            )
                        finally:
                            next_cache_maintenance = (
                                asyncio.get_running_loop().time() + 900.0
                            )
                    if (
                        auth_store is not None
                        and asyncio.get_running_loop().time() >= next_session_sweep
                    ):
                        # Expired sessions, consumed OAuth transactions and
                        # spent invite flows accumulate forever otherwise:
                        # nothing else deletes them, and every one of them is a
                        # row that once carried a credential fingerprint.
                        # Expiry is enforced on read, so this is hygiene rather
                        # than a security control — hence fail-open, on the
                        # same loop, in a thread (the store is sync).
                        try:
                            await asyncio.to_thread(_sweep_auth_store, auth_store)
                        except Exception:  # noqa: BLE001 - hygiene is fail-open
                            logging.getLogger("ghsci.auth").exception(
                                "periodic auth session sweep failed"
                            )
                        finally:
                            next_session_sweep = (
                                asyncio.get_running_loop().time()
                                + SESSION_SWEEP_INTERVAL_S
                            )

        async def _reconcile_deletions() -> None:
            """Durable deletion, on its own task rather than the workflow loop.

            A multi-gigabyte ``rmtree`` inside ``_reconcile_workflows`` would
            delay workflow recovery and every slow-lane task queued behind it,
            so this is a sibling task under the same ``TaskGroup`` — still no
            new scheduler.

            One durable stage per pass, under a **shared** maintenance lease so
            an exclusive operation (a factory reset) drains it rather than
            racing it. The claim is released every pass, so a crash leaves work
            claimable by the next boot instead of held by a dead process.
            """

            reconciler = getattr(_app.state, "deletion_reconciler", None)
            if reconciler is None:  # a backend without a deletion ledger
                return
            try:
                recovered = await asyncio.to_thread(reconciler.on_startup)
                if recovered:
                    logging.getLogger("ghsci.deletion").info(
                        "released %d deletion claim(s) from a previous boot",
                        recovered,
                    )
            except Exception:  # noqa: BLE001 - recovery must not stop the task
                logging.getLogger("ghsci.deletion").exception(
                    "startup deletion claim recovery failed"
                )
            while not stop_reconciliation.is_set():
                try:
                    await asyncio.wait_for(stop_reconciliation.wait(), timeout=2.0)
                except TimeoutError:
                    coordinator = getattr(_app.state, "maintenance", None)
                    try:
                        if coordinator is None:
                            await asyncio.to_thread(reconciler.run_once)
                        else:
                            async with coordinator.shared():
                                await asyncio.to_thread(reconciler.run_once)
                    except MaintenanceInProgressError:
                        # A reset or deploy owns the box. Skip this pass; the
                        # ledger is durable and the next one picks it up.
                        continue
                    except Exception:
                        # Deletion is durable and retried from the ledger. A
                        # transient failure is recorded there and must not tear
                        # down the API process.
                        logging.getLogger("ghsci.deletion").exception(
                            "deletion reconciliation pass failed"
                        )

        # Every TOTP secret bound to its user before the first request (plan
        # SEC-8): ciphertexts sealed before binding are re-sealed, and from then
        # on an unbound one is refused, so one copied from another user's row or
        # an old backup cannot open. Fail-open: if the sweep fails, unbound ones
        # stay accepted as before, rather than locking administrators out.
        totp_runtime: AuthRuntime | None = getattr(_app.state, "auth_runtime", None)
        if totp_runtime is not None and auth_store is not None:

            def _bind_totp_secrets() -> int:
                with auth_store.repository() as repo:
                    return totp_runtime.totp.rewrap_unbound(repo)

            try:
                bound = await asyncio.to_thread(_bind_totp_secrets)
                if bound:
                    logging.getLogger("ghsci.auth").info(
                        "bound %d TOTP secret(s) to their users", bound
                    )
            except Exception:  # noqa: BLE001 - must not stop the API starting
                logging.getLogger("ghsci.auth").exception(
                    "binding TOTP secrets to their users failed; unbound ones "
                    "stay accepted until the next start"
                )

        # Built-in example fixtures converge to their frozen definition on every
        # boot — the same "converge state to the desired shape at startup" job
        # the orphaned-run reconcile does, but here rather than beside it: the
        # drift check reads the config hash the materialized data was built
        # under off the CONTROL PLANE, which exists only inside this function.
        # With no plane the check returns None and never wipes, so a changed
        # definition would re-save the draft and leave stale results under it.
        #
        # Ungated on purpose: it is idempotent, cheap on the steady state, and
        # isolates each fixture so a broken factory logs instead of failing the
        # boot. `reconcile_orphaned_at_startup` is not the flag for it — that
        # one answers a different question, about lease evidence for in-flight
        # runs.
        from ghsci.api.builtin_examples import reconcile_builtin_examples

        await asyncio.to_thread(
            reconcile_builtin_examples,
            backend,
            getattr(_app.state, "control_plane", None),
        )

        # A link saved with its key before keys were kept apart (plan GTFS-5)
        # loses it here, before any request: sealed in the project's store, and
        # the project and the control plane's copy saved without it. Idempotent;
        # fail-open, as a save and a run keep the key out of anything new anyway.
        control = getattr(_app.state, "control_plane", None)
        if control is not None:
            try:
                moved = await asyncio.to_thread(
                    _app.state.gtfs_link_keys.move_out,
                    backend.project_config,
                    control.project_config,
                )
                if moved:
                    logging.getLogger("ghsci.gtfs.link_keys").info(
                        "moved the timetable link keys of %d project draft(s) "
                        "out of their configuration",
                        moved,
                    )
            except Exception:  # noqa: BLE001 - never block startup on the sweep
                logging.getLogger("ghsci.gtfs.link_keys").exception(
                    "moving timetable link keys out of the projects failed"
                )

        async def _fill_region_thumbnails() -> None:
            """Thumbnails for projects prepared before they existed: one pass per
            start, in the background, never blocking or failing it."""
            control = getattr(_app.state, "control_plane", None)
            if control is None:
                return
            try:
                drawn = await asyncio.to_thread(
                    fill_missing_region_thumbnails,
                    control,
                    backend.open_project_backend,
                )
                if drawn:
                    logging.getLogger("ghsci.api.region_thumbnails").info(
                        "drew the region thumbnails of %d project(s)", drawn
                    )
            except Exception:  # noqa: BLE001 - cards fall back to a placeholder
                logging.getLogger("ghsci.api.region_thumbnails").exception(
                    "filling missing region thumbnails failed"
                )

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(
                    _reconcile_workflows(), name="workflow-reconciliation"
                )
                tasks.create_task(_fill_region_thumbnails(), name="region-thumbnails")
                tasks.create_task(
                    _reconcile_deletions(), name="deletion-reconciliation"
                )
                # Third child, same shape: it races `stop_reconciliation` rather
                # than parking on its request event, because TaskGroup.__aexit__
                # awaits children and a task blocked forever would hang shutdown.
                tasks.create_task(
                    sweep_forever(_app, stop_reconciliation), name="usage-sweep"
                )
                try:
                    yield
                finally:
                    stop_reconciliation.set()
        finally:
            # Terminate — then kill — any live apply workers before releasing the
            # backend. A worker also self-exits when the API dies (it watches a
            # parent-liveness pipe, see worker_runner.spawn_worker), so this is the
            # fast path for a graceful stop; the watchdog covers crashes/kill -9.
            # The worker treats SIGTERM as a cooperative-cancel request and may not
            # exit, so escalate to SIGKILL after a short grace.
            _app.state.worker_supervisor.shutdown()
            from ghsci.api.routes.gtfs import stop_downloads

            stop_downloads()
            from ghsci.cache import close_cache_services

            close_cache_services()
            close_tile_cache = getattr(_app.state.map_tile_cache, "close", None)
            if callable(close_tile_cache):
                close_tile_cache()
            auth_runtime = getattr(_app.state, "auth_runtime", None)
            oauth = getattr(auth_runtime, "oauth", None)
            if oauth is not None:
                try:
                    oauth.close()
                except Exception:  # noqa: BLE001 - continue closing local stores
                    logging.getLogger("ghsci.auth").exception(
                        "failed to close OAuth HTTP client"
                    )
            control = getattr(_app.state, "control_plane", None)
            if control is not None:
                control.close()
            manager.close_auth_store()
            close = getattr(backend, "close", None)
            if callable(close):
                close()

    cors_settings = cors if cors is not None else deployment.cors
    # Wildcard CORS lets any web origin POST to the mutating API. Fine for a
    # local single-tenant dev box (the v1 model), but surface it so it isn't
    # silently shipped to a networked deployment.
    if "*" in cors_settings.allow_origins:
        logging.getLogger("ghsci.api").warning(
            "CORS allow_origins includes '*' — any origin can call the API. "
            "Set DeploymentConfig.cors.allow_origins explicitly for any "
            "non-local deployment."
        )
    # Reconciliation-at-startup is configurable via
    # ``DeploymentConfig.executor.reconcile_orphaned_at_startup``
    # (default True for single-process v1; multi-worker
    # deployments must set it False until v1.x adds leases).
    app = create_app(
        backend,
        cors=cors_settings,
        reconcile_at_startup=deployment.executor.reconcile_orphaned_at_startup,
        max_body_bytes=deployment.server.body_size_limit_mb * 1024 * 1024,
        db_max_pending_requests=deployment.server.db_max_pending_requests,
        db_admission_timeout_s=deployment.server.db_admission_timeout_s,
        # On a server backend the pool's max_size is the real concurrency
        # ceiling: execution slots beyond it add no parallelism, they turn into
        # waits inside the pool where the gate's admission timeout cannot see
        # them. Clamping keeps every wait in the one place that reports it.
        # Embedded DuckDB keeps the configured value — its serializer is the
        # process-global lock underneath, not the pool it doesn't have.
        db_max_concurrent_execution=(
            deployment.server.db_max_concurrent_execution
            if deployment.storage.backend == "duckdb"
            else min(
                deployment.server.db_max_concurrent_execution,
                deployment.storage.pool.max_size,
            )
        ),
        admission_marker_path=deployment.executor.admission_marker_path,
        frontend_dir=frontend_dir,
        enable_docs=deployment.server.enable_docs,
        auth=auth_settings,
        auth_store=auth_store,
        mail=deployment.mail,
    )
    app.router.lifespan_context = _lifespan
    app.state.deployment = deployment
    app.state.map_tile_cache = open_map_tile_cache(deployment)
    # Production lineage emitter: strict — a transport the runtime can't honor
    # fails fast at startup (the apply worker, by contrast, builds it best-effort:
    # lineage must never stop an apply). Selection lives in
    # orchestration.lineage.build_lineage_emitter.
    app.state.lineage_emitter = build_lineage_emitter(deployment, strict=True)
    # Resolved at startup, not at first launch: a deployment configured for a
    # launcher that never registered should refuse to start rather than accept an
    # apply and fail once someone is waiting on it. Same reasoning as the strict
    # lineage emitter above.
    app.state.run_launcher = build_run_launcher(deployment.queue.backend)

    # ---- Server-owned workflow (ADR 0003) -------------------------------
    #
    # The control plane is opened here rather than lazily, so that a schema or
    # migration problem surfaces at startup instead of on the first user action
    # — the same reason the DuckDB backend migrates on construction.
    #
    # Registered even when the analysis-state service is absent (a test app
    # wired with a bare backend): the route reads it off app.state and would
    # fail clearly, which beats a router that silently is not there.
    from ghsci.code_version import code_version
    from ghsci.launch.run_launcher import LaunchContext
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.workflow.engine import WorkflowExecutionEngine
    from ghsci.workflow.launchers import make_launcher
    from ghsci.workflow.phase_thunks import (
        PhaseAlreadyFailedError,
        data_preparation_thunks,
        indicator_thunks,
        report_thunks,
    )
    from ghsci.workflow.progress import WorkflowProgressBackend
    from ghsci.workflow.publication import PhasePublisher, validate_required_tasks
    from ghsci.workflow.recovery import WorkflowReconciler
    from ghsci.workflow.registry import build_default_registry

    control_plane = SqliteControlPlane.for_deployment(deployment)
    app.state.control_plane = control_plane
    from ghsci.launch.gtfs_link_keys import GtfsLinkKeys

    app.state.gtfs_link_keys = GtfsLinkKeys(link_ring, control_plane.project_secret)
    if deployment.cache.enabled:
        from ghsci.cache.maintenance import enforce_shared_cache_budget

        try:
            pruned = enforce_shared_cache_budget(
                deployment.cache.dir,
                control_plane.cache_catalog,
                max_bytes=deployment.cache.loader_max_bytes,
            )
            if pruned.artifacts_removed:
                logging.getLogger("ghsci.cache").info(
                    "startup cache retention removed %d artifacts (%d -> %d bytes)",
                    pruned.artifacts_removed,
                    pruned.bytes_before,
                    pruned.bytes_after,
                    extra={"event": "cache_retention"},
                )
        except Exception:  # noqa: BLE001 - cache retention is fail-open
            logging.getLogger("ghsci.cache").exception(
                "startup cache retention failed; continuing without pruning"
            )
    # One id per process, so recovery can tell attempts abandoned by a dead
    # process from ones this process is still running.
    app.state.process_boot_id = str(uuid4())

    def _advance(phase_run_id: str) -> None:
        """Advance the workflow that owns a phase which has just gone terminal."""
        phase = control_plane.workflow.get_phase(phase_run_id)
        if phase is not None:
            app.state.workflow_engine.advance(phase.workflow_run_id)

    # Admission policy lives beside its arithmetic (orchestration/
    # resource_budget.ApplyAdmission); the factory only binds the supervisor.
    admission = ApplyAdmission(
        executor=deployment.executor,
        scratch_root=Path(deployment.storage.data_dir) / "scratch",
        live_count=lambda: app.state.worker_supervisor.live_count(),
        live_scratch_bytes=lambda: tuple(
            int(snapshot["scratch_bytes"])
            for snapshot in app.state.worker_supervisor.snapshots()
        ),
    )

    def _admit_phase(phase_key: str) -> bool:
        # A deploy is draining: start nothing. The phase stays pending, and the
        # sweep starts it once the marker is gone — in the next process after a
        # switch, in this one if the deploy gave up. Started, a deploy would stop
        # it seconds later.
        if app.state.maintenance.admission_blocked:
            return False
        # Only a phase that spawns an apply worker spends a slot; the report
        # phase runs here and never waits on other projects' workers.
        return (
            not should_use_worker(deployment, run_kind=phase_key)
            or admission.available()
        )

    def _admit_reason() -> str:
        if app.state.maintenance.admission_blocked:
            return "the server is installing an update; this step starts right after"
        return admission.reason()

    # Every phase is wired, so a `required` workflow runs the whole chain
    # server-side. The callables are placeholders for the registry's own
    # validation — availability is what the engine reads, and the real work is
    # in the thunks below.
    def _validate_phase_output(*, phase: Any, **_: Any) -> dict[str, Any]:
        # The gate itself lives beside the publisher so it is testable and
        # reusable; this closure only binds the control plane.
        return validate_required_tasks(control_plane.workflow, phase)

    _wired = {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "",
        "output_validator": _validate_phase_output,
    }
    registry = build_default_registry(
        data_preparation=dict(_wired),
        indicator_computation=dict(_wired),
        # a project may configure no reports: the phase then renders none
        report_generation=dict(
            _wired,
            output_validator=lambda *, phase, **_: validate_required_tasks(
                control_plane.workflow, phase, allow_empty=True
            ),
        ),
    )
    app.state.phase_registry = registry

    def _project_backend(project_id: str) -> Any:
        # Resolved per call rather than cached: the data-preparation subprocess
        # takes the project's exclusive writer lock, so a handle held across a
        # phase would be the wrong one by the time publication needs it.
        return manager.open_global_backend().open_project_backend(
            ProjectId(UUID(project_id))
        )

    publisher = PhasePublisher(
        workflows=control_plane.workflow,
        outputs=control_plane.phase_output,
        registry=registry,
        unit_of_work=control_plane.unit_of_work,
        # The marker lives in the project's own database, because that is where
        # the analytical state it attests to lives.
        markers_for=lambda project_id: _project_backend(project_id).phase_output_marker,
    )

    phase_failures = FailureEnvelopeFactory(
        redactor=Redactor(deployment.storage.data_dir),
        runtime_manifest=dict,
    )
    """Publication and launch failures need an incident like any other failure.

    Task failures record one through ``WorkflowProgressBackend``; publication
    ran outside that path and recorded nothing, so a workflow could fail with
    ``incident_count: 0`` and the failure UI — ``GET /runs/{id}/diagnostics``,
    the one surface built to explain a failure to a non-developer — had nothing
    at all to show. Observed for real: a 36-minute run whose data preparation
    succeeded reported only "failed", with the cause visible solely in the
    server log.
    """

    def _publish_phase(workflow: Any, phase: Any) -> None:
        """Publish one succeeded phase.

        The fingerprint is the one stamped when the workflow was planned. A
        phase that somehow has none publishes an empty string rather than
        nothing — a published output with no fingerprint compares unequal to
        every desired one, so the next run recomputes it, which is the safe
        direction to be wrong in.
        """

        implementation = registry.get(phase.phase_key, version=phase.phase_version)
        assert implementation.output_validator is not None
        validation = implementation.output_validator(workflow=workflow, phase=phase)
        try:
            output = publisher.publish(
                phase,
                project_id=workflow.project_id,
                scenario_id=workflow.scenario_id,
                scenario_key=workflow.scenario_key,
                input_fingerprint=phase.desired_input_fingerprint or "",
                validation_result=validation,
                invalidates=list(
                    registry.pinned_descendants(
                        workflow.workflow_definition_json, phase.phase_key
                    )
                ),
            )
        except Exception as exc:
            # Recorded here rather than in the engine: this is where the project
            # id lives, and the engine deliberately knows nothing about opening
            # project databases. Re-raised unchanged — the engine still decides
            # whether the failure is deferrable, retryable or terminal.
            _record_phase_incident(
                workflow, phase, exc, operation=f"publish:{phase.phase_key}"
            )
            raise
        if phase.phase_key == "data_preparation":
            # The project's card shows the study area this preparation wrote.
            # A convenience: it never fails the publication it follows.
            try:
                record_region_thumbnail(
                    control_plane, _project_backend(workflow.project_id), output.id
                )
            except Exception:  # noqa: BLE001 - the card falls back to a placeholder
                logging.getLogger("ghsci.api.region_thumbnails").exception(
                    "could not draw the region thumbnail of project %s",
                    workflow.project_id,
                )

    def _recording_launch_failures(launch: Any) -> Any:
        """The engine's launcher, recording an incident for a phase refused at
        launch: a configuration the resolver rejects before any worker starts
        (a map projection in degrees, say) otherwise failed the phase with
        nothing for the failure screen to show. Re-raised unchanged; the engine
        still fails the phase."""

        def _launch(request: Any) -> None:
            try:
                launch(request)
            except PhaseAlreadyFailedError:
                # A relaunch refused because a task already failed: that task's
                # incident is the cause, and a run-scoped one would outrank it.
                raise
            except Exception as exc:
                _record_phase_incident(
                    request.workflow,
                    request.phase,
                    exc,
                    operation=f"launch:{request.phase.phase_key}",
                )
                raise

        return _launch

    def _record_phase_incident(
        workflow: Any, phase: Any, exc: Exception, *, operation: str
    ) -> None:
        """Persist one incident for a failed publication or launch. Never raises.

        A failure while recording a failure must not replace the original, so
        this swallows its own errors and leaves the real exception to propagate.
        """
        try:
            envelope = phase_failures.from_exception(
                exc,
                component="workflow",
                operation=operation,
                diagnostic_context={
                    "workflow_run_id": workflow.id,
                    "phase_run_id": phase.id,
                    "phase_key": phase.phase_key,
                },
            )
            control_plane.incident.record(
                IncidentWrite.from_envelope(
                    envelope,
                    project_id=workflow.project_id,
                    code_version=code_version(),
                    run_id=phase.id,
                )
            )
        except Exception:
            _log.exception("failed to record a phase incident")

    app.state.workflow_engine = WorkflowExecutionEngine(
        workflows=control_plane.workflow,
        registry=registry,
        launch=_recording_launch_failures(
            make_launcher(
                context=LaunchContext.from_app_state(app.state),
                backend=manager.open_global_backend(),
                progress_for=lambda workflow, phase, use_worker: (
                    WorkflowProgressBackend(
                        workflows=control_plane.workflow,
                        phase=phase,
                        project_id=workflow.project_id,
                        config_snapshot_id=workflow.config_snapshot_id,
                        code_version=code_version(),
                        incidents=control_plane.incident,
                        on_phase_terminal=_advance,
                        # A subprocess still holds the project database when it reports
                        # terminal; the supervisor fires this once it has exited.
                        advance_on_terminal=not use_worker,
                    )
                ),
                thunks_for={
                    "data_preparation": data_preparation_thunks(
                        workflows=control_plane.workflow,
                        plane_incidents=control_plane.incident,
                        on_phase_terminal=_advance,
                        isolation=control_plane.isolation,
                        link_keys=app.state.gtfs_link_keys,
                    ),
                    "indicator_computation": indicator_thunks(
                        workflows=control_plane.workflow,
                        phase_outputs=control_plane.phase_output,
                        plane_incidents=control_plane.incident,
                        on_phase_terminal=_advance,
                        isolation=control_plane.isolation,
                    ),
                    "report_generation": report_thunks(
                        workflows=control_plane.workflow,
                        phase_outputs=control_plane.phase_output,
                        plane_incidents=control_plane.incident,
                        on_phase_terminal=_advance,
                        isolation=control_plane.isolation,
                    ),
                },
            )
        ),
        boot_id=app.state.process_boot_id,
        outputs=control_plane.phase_output,
        publish=_publish_phase,
        admit=_admit_phase,
        admit_reason=_admit_reason,
    )

    def _project_db_owned_elsewhere(project_id: str) -> bool:
        """Whether some other process owns this project's database right now.

        Read from the advisory lease, so it sees an apply worker that outlived a
        previous API process — which the in-memory supervisor cannot, and which is
        exactly the case that used to burn relaunch attempts against a project
        that was busy rather than abandoned.
        """
        try:
            return (
                project_lease.probe(
                    _resolve_project_path(deployment, ProjectId(UUID(project_id)))
                )
                is not None
            )
        except Exception:  # noqa: BLE001 - a probe must never break the sweep
            return False

    app.state.workflow_reconciler = WorkflowReconciler(
        workflows=control_plane.workflow,
        engine=app.state.workflow_engine,
        publisher=publisher,
        boot_id=app.state.process_boot_id,
        is_project_busy=_project_db_owned_elsewhere,
    )
    # Durable project deletion. The service is also the route's front door, so
    # an HTTP DELETE and the offline cleanup command drive the same stage
    # engine — one returning 202, the other running it to completion.
    app.state.deletion_service = ProjectDeletionService(
        backend=backend,
        control_plane=control_plane,
        boot_id=app.state.process_boot_id,
    )
    # Account deletion delegates project work to the service above rather than
    # reimplementing a stage order that is already load-bearing.
    app.state.account_deletion_service = (
        AccountDeletionService(
            backend=backend,
            control_plane=control_plane,
            auth_store=auth_store,
            deployment=deployment,
            projects=app.state.deletion_service,
            boot_id=app.state.process_boot_id,
        )
        if auth_store is not None
        else None
    )
    # ONE runner, two operation kinds. PR 4 extends it rather than forking a
    # second lifespan task: one claim, backoff and stale-recovery
    # implementation instead of two near-identical ones across two databases.
    app.state.deletion_reconciler = DeletionReconciler(
        projects=app.state.deletion_service,
        ledger=control_plane.project_deletion,
        boot_id=app.state.process_boot_id,
        accounts=app.state.account_deletion_service,
        auth_store=auth_store,
    )
    _warn_about_foreign_project_leases(deployment, control_plane)
    # Deployment preflight: never resume a pinned workflow with a different
    # implementation. Keeping the service unready is safer than silently
    # changing semantics halfway through a durable request.
    for active in control_plane.workflow.list_non_terminal_workflows():
        registry.assert_can_resume(active.workflow_definition_json)
    # Recover work a previous process abandoned, before serving anything. An
    # interrupted phase whose attempts remain is requeued, not failed — the
    # blanket sweep this replaces destroyed in-flight work on every restart.
    #
    # Gated by the same flag as the legacy sweep above, and for the same
    # reason (ADR D20): startup recovery assumes everything non-terminal
    # belongs to a dead process, which is only true with one API process.
    # A second worker booting would reset a phase the first is executing and
    # spawn a second writer against the same project database.
    if deployment.executor.reconcile_orphaned_at_startup:
        app.state.workflow_reconciler.on_startup()
    else:
        unresolved = control_plane.workflow.list_non_terminal_workflows()
        if unresolved:
            logging.getLogger("ghsci.workflow.recovery").warning(
                "startup reconciliation disabled; %d non-terminal workflows "
                "await the periodic sweep or a reconciling process",
                len(unresolved),
            )

    return app


# The deployed entry point (`deploy/systemd/ghsci-api.service`,
# `uvicorn ghsci.api:create_app_from_deployment --factory`) and every existing
# caller name this symbol. Kept as an alias of `build_app` rather than renamed, so
# the overlay hook reaches production without a deploy change — a rename would
# have left the running server on a code path that never loads an edition.
create_app_from_deployment = build_app
