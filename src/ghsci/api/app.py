"""FastAPI application factory.

Two entry points:

- ``create_app(backend, *, control_plane, cors=None)`` — explicit stores; used by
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
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from typing import NoReturn
from uuid import uuid4

import anyio
from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from ghsci.api.auth_dependencies import (
    build_auth_runtime,
    require_admin_gate,
    require_session,
)
from ghsci.api.auth_errors import auth_store_unavailable_handler
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.deletion_service import ProjectDeletionService
from ghsci.api.dependencies import (
    require_incident_owner,
    require_project,
    require_run_owner,
    require_shared_maintenance_lease,
    require_workflow_run_owner,
)
from ghsci.api.errors import (
    ApiRouteNotFoundError,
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
from ghsci.api.lifespan import build_lifespan, close_resource
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
from ghsci.api.middleware.body_size import BodySizeLimitMiddleware
from ghsci.api.middleware.head import HeadMiddleware
from ghsci.api.middleware.observability import RequestContextMiddleware
from ghsci.api.middleware.ratelimit import RateLimitHeadersMiddleware
from ghsci.api.middleware.security import SecurityHeadersMiddleware
from ghsci.api.network_guard import LocalCallersOnlyMiddleware
from ghsci.api.openapi import install_contract, operation_id
from ghsci.api.origin_guard import OriginGuardMiddleware
from ghsci.api.routes.access import router as access_router
from ghsci.api.routes.account import router as account_router
from ghsci.api.routes.address_lookup import router as address_lookup_router
from ghsci.api.routes.admin import router as admin_router
from ghsci.api.routes.analysis import router as analysis_router
from ghsci.api.routes.attribution import router as attribution_router
from ghsci.api.routes.auth import router as auth_router
from ghsci.api.routes.catalog import router as catalog_router
from ghsci.api.routes.city_snapshots import router as city_snapshots_router
from ghsci.api.routes.config import router as config_router
from ghsci.api.routes.custom_areas import router as custom_areas_router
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
from ghsci.api.routes.rasters import router as rasters_router
from ghsci.api.routes.regions import project_router as project_regions_router
from ghsci.api.routes.regions import router as regions_router
from ghsci.api.routes.reports import router as reports_router
from ghsci.api.routes.sources import router as sources_router
from ghsci.api.routes.system import admission_router
from ghsci.api.routes.system import router as system_router
from ghsci.api.routes.templates import router as templates_router
from ghsci.api.routes.tokens import router as tokens_router
from ghsci.api.routes.uploads import router as uploads_router
from ghsci.api.routes.workflow import router as workflow_router
from ghsci.api.routes.workflow import runs_router as workflow_runs_router
from ghsci.api.routes.workspace import router as workspace_router
from ghsci.api.startup_checks import (
    reject_names_that_set_nothing,
    validate_deployment,
)
from ghsci.api.token_scopes import index_token_routes, install_token_security
from ghsci.api.usage_sweep import SweepState
from ghsci.api.workflow_wiring import install_workflow
from ghsci.auth.activation import check_store_marker
from ghsci.auth.key_ring import KeyRing
from ghsci.editions import load_edition_overlay
from ghsci.installed_requirements import check_installed_requirements
from ghsci.launch.run_launcher import (
    LocalRunLauncher,
    build_run_launcher,
)
from ghsci.observability import configure_logging
from ghsci.orchestration import (
    InMemoryLineageEmitter,
    OrchestrationEventBus,
    build_lineage_emitter,
)
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.settings.deployment import (
    AuthSettings,
    CorsSettings,
    DeploymentConfig,
    MailSettings,
)
from ghsci.storage.errors import StorageError
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.identity import AuthStoreUnavailableError
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
)
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.backend import SqliteControlPlane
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


_DEFAULT_CORS = CorsSettings()
_ALLOW_HEADERS = [
    "Content-Type",
    "Idempotency-Key",
    "traceparent",
    "tracestate",
    "X-Request-ID",
    "If-Match",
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


def create_app(
    backend: GlobalBackend,
    *,
    control_plane: SqliteControlPlane,
    cors: CorsSettings | None = None,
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
    maintenance_backend: GlobalBackend | None = None,
    _resources: ExitStack | None = None,
) -> FastAPI:
    """Build the FastAPI app over an already-opened backend."""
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
    app.state.control_plane = control_plane
    app.state.maintenance_backend = (
        maintenance_backend if maintenance_backend is not None else backend
    )
    app.state.event_bus = OrchestrationEventBus()
    # One id per process, so recovery can tell attempts abandoned by a dead
    # process from ones this process is still running.
    app.state.process_boot_id = str(uuid4())
    # Durable project deletion. Always present (spec D5): the route and the
    # offline cleanup command drive the same stage engine — one returning 202,
    # the other running it to completion.
    # On the maintenance backend: on Postgres the app backend is the
    # restricted pool, and the reconciler acts with no principal, so the
    # tenant policy would hide the ``projects`` row ``verified`` must see.
    app.state.deletion_service = ProjectDeletionService(
        backend=app.state.maintenance_backend,
        control_plane=control_plane,
        boot_id=app.state.process_boot_id,
    )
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
    # Raster value tiles render on threads under a limit of their own, so a burst
    # of tiles leaves the rest of the API responsive (ADR 0027).
    app.state.raster_render_limiter = anyio.CapacityLimiter(4)
    # Place and address lookups can hold a thread for a long time (a slow
    # provider, its one-request-a-second lock). Bounded here, they cannot take
    # every thread of the default pool (dependencies.run_with_geocoder).
    app.state.geocoder_limiter = anyio.CapacityLimiter(8)
    # Its own threads, which stay: anyio drops one idle for 10 s, and a new one
    # builds its projections again (about 100 ms on the server, with the GIL held),
    # so the first tiles after every pause waited for them.
    app.state.raster_render_pool = ThreadPoolExecutor(4, "raster-render")
    # (project_id, grain) -> (map generation version, publishable feature ids).
    # The reporting scope costs a full transitive containment closure to derive but
    # changes only when a build publishes, so it is memoized against the same
    # generation identity the tile cache uses. One entry per (project, grain): a new
    # generation replaces its predecessor, so this is bounded by project count.
    app.state.reporting_scope_cache = {}
    # Starlette runs the *last-added* middleware outermost. Runtime order,
    # outermost → innermost, once the factory finishes:
    #   RequestContextMiddleware  (request_id/traceparent — added LAST, further
    #                              down, so even the guards' own rejections
    #                              carry the ids and log with context)
    #   SecurityHeadersMiddleware (all responses, including guard refusals)
    #   HeadMiddleware            (HEAD runs as GET without the content; outside
    #                              GZip, so HEAD's headers are the GET's)
    #   LocalCallersOnlyMiddleware (auth disabled, no opt-in: this machine only)
    #   OriginGuardMiddleware     (every mode; added after the auth block)
    #   GZipMiddleware            (compresses large JSON/MVT responses)
    #   CORSMiddleware            (preflight + CORS headers)
    #   BodySizeLimitMiddleware   (rejects oversized bodies before handlers)
    #   RateLimitHeadersMiddleware (RateLimit fields for the quotas a route
    #                              reported; innermost, on the scope it wrote)
    #   router
    cors_settings = cors if cors is not None else _DEFAULT_CORS
    app.add_middleware(RateLimitHeadersMiddleware)
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_body_bytes=max_body_bytes,
        # File uploads stream to disk under their own per-profile size cap;
        # exempt them from the in-memory buffer-and-count guard.
        streaming_paths=("/api/v1/uploads", "/api/v1/uploads/"),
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
    # The identity store down is 503 auth_unavailable wherever it surfaces (§4.2).
    app.add_exception_handler(AuthStoreUnavailableError, auth_store_unavailable_handler)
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
        if _resources is not None and app.state.auth_runtime.oauth is not None:
            _resources.callback(
                close_resource, "OAuth client", app.state.auth_runtime.oauth.close
            )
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
    app.add_middleware(SecurityHeadersMiddleware, docs_enabled=enable_docs)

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
    project_scoped = protected + [Depends(require_project)]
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
    app.include_router(custom_areas_router, dependencies=protected)
    app.include_router(run_incidents_router, dependencies=run_scoped)
    app.include_router(project_incidents_router, dependencies=project_scoped)
    app.include_router(incidents_router, dependencies=incident_scoped)
    app.include_router(catalog_router, dependencies=protected)
    app.include_router(config_router, dependencies=protected)
    app.include_router(project_gtfs_router, dependencies=project_scoped)
    app.include_router(uploads_router, dependencies=protected)
    app.include_router(indicators_router, dependencies=project_scoped)
    app.include_router(indicator_results_router, dependencies=project_scoped)
    app.include_router(access_router, dependencies=project_scoped)
    app.include_router(address_lookup_router, dependencies=project_scoped)
    app.include_router(sources_router, dependencies=project_scoped)
    app.include_router(attribution_router, dependencies=project_scoped)
    app.include_router(analysis_router, dependencies=project_scoped)
    app.include_router(layers_router, dependencies=project_scoped)
    app.include_router(rasters_router, dependencies=project_scoped)
    app.include_router(workspace_router, dependencies=project_scoped)
    app.include_router(reports_router, dependencies=project_scoped)
    app.include_router(city_snapshots_router, dependencies=project_scoped)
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


def create_app_from_deployment(
    deployment: DeploymentConfig | None = None,
    *,
    cors: CorsSettings | None = None,
) -> FastAPI:
    """Build the production app, unwinding acquisitions if construction fails."""
    with ExitStack() as resources:
        app = _build_app(deployment, cors=cors, resources=resources)
        app.state.resources = resources.pop_all()
        return app


def _build_app(
    deployment: DeploymentConfig | None,
    *,
    cors: CorsSettings | None,
    resources: ExitStack,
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

    if deployment is None:
        reject_names_that_set_nothing(os.environ)
        deployment = DeploymentConfig()
    load_edition_overlay(deployment.edition)
    # Configure structured logging at the composition root, before anything else,
    # so even the startup validation below emits correlated records.
    configure_logging(deployment)
    # A checkout pulled after a dependency bump and not yet synced would fail
    # inside requests; it refuses here instead, naming the packages and the fix.
    check_installed_requirements()
    validate_deployment(deployment)
    if (
        deployment.storage.backend == "postgres"
        and deployment.storage.runtime_role == "maintenance"
    ):
        raise ValueError("The API request backend cannot use the maintenance role")
    auth_settings = deployment.auth

    # The pasted links' key ring is read before anything opens: one that cannot
    # be read stops the start, as the TOTP ring does, rather than failing the
    # first save of a link with a key.
    link_ring_value = deployment.gtfs.link_secret_key_ring()
    link_ring = (
        KeyRing(link_ring_value, name="GHSCI_GTFS__LINK_SECRET_KEYS")
        if link_ring_value
        else None
    )

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    close_backend = getattr(backend, "close", None)
    if callable(close_backend):
        resources.callback(close_resource, "global backend", close_backend)
    maintenance_backend = manager.open_maintenance_backend()
    if maintenance_backend is not backend:
        close_maintenance = getattr(maintenance_backend, "close", None)
        if callable(close_maintenance):
            resources.callback(close_resource, "maintenance backend", close_maintenance)
    auth_store = manager.open_auth_store() if auth_settings.mode != "disabled" else None
    resources.callback(close_resource, "authentication store", manager.close_auth_store)
    if auth_store is not None and auth_settings.mode == "enforced":
        # Sentinel present + no database marker = a restored pre-activation
        # backup; fail closed with the repair instruction (§4.0).
        with auth_store.repository() as _auth_repo:
            check_store_marker(auth_settings, _auth_repo)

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
    # Opened here rather than lazily, so that a schema or migration problem
    # surfaces at startup instead of on the first user action — the same reason
    # the DuckDB backend migrates on construction. Registered first so anything
    # below that fails still closes it.
    resources.callback(close_resource, "control plane", manager.close_control_plane)
    app = create_app(
        backend,
        control_plane=manager.open_control_plane(),
        maintenance_backend=maintenance_backend,
        cors=cors_settings,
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
        frontend_dir=deployment.server.frontend_dir,
        enable_docs=deployment.server.enable_docs,
        auth=auth_settings,
        auth_store=auth_store,
        mail=deployment.mail,
        _resources=resources,
    )
    app.router.lifespan_context = build_lifespan(
        deployment=deployment, backend=maintenance_backend, auth_store=auth_store
    )
    app.state.deployment = deployment
    app.state.map_tile_cache = open_map_tile_cache(deployment)
    close_tiles = getattr(app.state.map_tile_cache, "close", None)
    if callable(close_tiles):
        resources.callback(close_resource, "tile cache", close_tiles)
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

    from ghsci.api.routes.gtfs import stop_downloads
    from ghsci.cache import close_cache_services

    resources.callback(close_resource, "cache services", close_cache_services)
    resources.callback(close_resource, "GTFS downloads", stop_downloads)
    resources.callback(close_resource, "workers", app.state.worker_supervisor.shutdown)
    install_workflow(
        app,
        deployment=deployment,
        manager=manager,
        backend=maintenance_backend,
        auth_store=auth_store,
        link_ring=link_ring,
    )
    return app
