"""The route-policy registry — every ``/api/v1`` operation, classified.

Authorization coverage is structural, not a convention (21_MULTI_USER.md
§5.1a): a route ships with a policy entry here or the structural test
(``tests/unit/api/test_route_policy_coverage.py``) fails the build. The
registry is keyed by ``(HTTP method, path template)`` — deliberately not by
route *name*, which can collide or drift silently in refactors.

``LEGACY_PUBLIC`` marks pre-auth routes that phase 2 reclassifies into their
real classes; the phase 2 gate asserts the marker is extinct. ``PUBLIC`` is
the closed, reviewed list of routes that stay unauthenticated forever.
"""

from __future__ import annotations

from enum import Enum, unique
from typing import Final


@unique
class RoutePolicy(Enum):
    """Who may call a route (21_MULTI_USER.md §5.1a)."""

    #: Anyone, forever: health/ready, login, invite probe/accept, OAuth
    #: start/callback, provider capabilities.
    PUBLIC = "public"
    #: Valid with or without a session (idempotent logout).
    OPTIONAL_SESSION = "optional_session"
    #: Active *or* pending-MFA session (`/me` — the SPA resumes the MFA flow).
    SESSION_ANY = "session_any"
    #: Pending-MFA sessions only: TOTP enroll/verify, recovery codes.
    MFA_CHALLENGE = "mfa_challenge"
    #: Any active session.
    AUTHENTICATED = "authenticated"
    #: Active session + confirmed-TOTP administrator.
    ADMIN = "admin"
    #: Project owner, via AuthorizedProjectDep("read").
    PROJECT_READ = "project_read"
    #: Project owner, via AuthorizedProjectDep("write").
    PROJECT_WRITE = "project_write"
    #: Administrator; the /system surface (factory reset et al.).
    SYSTEM_ADMIN = "system_admin"
    #: Pre-auth behaviour, awaiting phase 2 reclassification. Must not survive
    #: the phase 2 gate.
    LEGACY_PUBLIC = "legacy_public"


#: Which dependency callable (by name) implements each policy class. The
#: structural test verifies the route's dependant tree agrees: a class listed
#: here must carry its dependency; PUBLIC/LEGACY_PUBLIC must carry none of
#: them. OPTIONAL_SESSION is unconstrained (its dependency never rejects).
POLICY_DEPENDENCIES: Final[dict[RoutePolicy, str]] = {
    RoutePolicy.SESSION_ANY: "current_identity_any",
    RoutePolicy.MFA_CHALLENGE: "current_identity_pending",
    RoutePolicy.AUTHENTICATED: "current_user",
    RoutePolicy.ADMIN: "require_admin",
    RoutePolicy.PROJECT_READ: "require_session",
    RoutePolicy.PROJECT_WRITE: "require_session",
    RoutePolicy.SYSTEM_ADMIN: "require_admin",
}

#: (method, path template) → policy. One entry per operation; the structural
#: test fails on a missing, stale or duplicate entry and on a policy that
#: conflicts with the dependencies actually attached to the route.
ROUTE_POLICIES: Final[tuple[tuple[str, str, RoutePolicy], ...]] = (
    ("GET", "/api/v1/health", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/ready", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/login", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/logout", RoutePolicy.OPTIONAL_SESSION),
    ("GET", "/api/v1/auth/me", RoutePolicy.SESSION_ANY),
    ("POST", "/api/v1/auth/invites/probe", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/invites/accept", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/password", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/auth/totp/enroll", RoutePolicy.MFA_CHALLENGE),
    ("POST", "/api/v1/auth/totp/verify", RoutePolicy.MFA_CHALLENGE),
    ("GET", "/api/v1/catalog/enums", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/catalog/gtfs-feeds", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/catalog/loaders", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/catalog/metrics", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/catalog/presets", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/config/annotate", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/config/example", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/config/schema", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/config/validate", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/gtfs/discover-verified", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/gtfs/preflight", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/incidents/{incident_id}", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects", RoutePolicy.LEGACY_PUBLIC),
    ("DELETE", "/api/v1/projects/{project_id}", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/analysis/state", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/assets", RoutePolicy.LEGACY_PUBLIC),
    (
        "GET",
        "/api/v1/projects/{project_id}/curated-integrity",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    (
        "POST",
        "/api/v1/projects/{project_id}/curated-integrity/repair",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    ("GET", "/api/v1/projects/{project_id}/draft", RoutePolicy.LEGACY_PUBLIC),
    ("PUT", "/api/v1/projects/{project_id}/draft", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/incidents", RoutePolicy.LEGACY_PUBLIC),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/indicator-results",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/indicator-results/{result_set_id}/export",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/indicator-results/{result_set_id}/values",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    ("GET", "/api/v1/projects/{project_id}/indicators", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/layers", RoutePolicy.LEGACY_PUBLIC),
    (
        "GET",
        "/api/v1/projects/{project_id}/layers/{type_slug}/geojson",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    ("GET", "/api/v1/projects/{project_id}/region", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/projects/{project_id}/reset", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/snapshots", RoutePolicy.LEGACY_PUBLIC),
    (
        "GET",
        "/api/v1/projects/{project_id}/snapshots/{snapshot_id}",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/tile-archives/{type_slug}.pmtiles",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
        RoutePolicy.LEGACY_PUBLIC,
    ),
    ("POST", "/api/v1/projects/{project_id}/workflow-runs", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/projects/{project_id}/workflow-state", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/regions/place/resolve", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/regions/preview", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/runs/{run_id}/diagnostics", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/runs/{run_id}/incidents", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/system/admission", RoutePolicy.LEGACY_PUBLIC),
    ("DELETE", "/api/v1/system/cache", RoutePolicy.LEGACY_PUBLIC),
    ("DELETE", "/api/v1/system/indicator-results", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/system/reset", RoutePolicy.LEGACY_PUBLIC),
    ("DELETE", "/api/v1/system/scratch", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/system/storage", RoutePolicy.LEGACY_PUBLIC),
    ("POST", "/api/v1/uploads", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/uploads/profiles", RoutePolicy.LEGACY_PUBLIC),
    ("GET", "/api/v1/workflow-runs/{workflow_run_id}", RoutePolicy.LEGACY_PUBLIC),
    (
        "POST",
        "/api/v1/workflow-runs/{workflow_run_id}/cancel",
        RoutePolicy.LEGACY_PUBLIC,
    ),
)
