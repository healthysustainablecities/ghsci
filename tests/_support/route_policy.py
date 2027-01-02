"""The route-policy registry — every ``/api/v1`` operation, classified.

Lives in ``tests/_support`` deliberately: nothing in ``src`` imports it — it
is the structural test's fixture — and inside ``ghsci.api`` it shipped 300+
lines of test data in the wheel.

Authorization coverage is structural, not a convention (21_MULTI_USER.md
§5.1a): a route ships with a policy entry here or the structural test
(``tests/unit/api/test_route_policy_coverage.py``) fails the build. The
registry is keyed by ``(HTTP method, path template)`` — deliberately not by
route *name*, which can collide or drift silently in refactors.

``LEGACY_PUBLIC`` marks pre-auth routes that phase 2 reclassifies into their
real classes; the phase 2 gate asserts the marker is extinct. ``PUBLIC`` is
the closed, reviewed list of routes that stay unauthenticated forever.

Every class is written for the browser session. A personal access token
(§4.10) reaches only the operations ``ghsci.api.token_scopes`` names for its
scopes; :data:`TOKEN_SCOPE_POLICIES` is the ceiling the coverage test holds
that map to, once per :class:`Credential`.
"""

from __future__ import annotations

from enum import Enum, unique
from typing import Final


@unique
class RoutePolicy(Enum):
    """Who may call a route (21_MULTI_USER.md §5.1a)."""

    #: Anyone, forever: health/ready, login, invite probe/accept, OAuth
    #: start/callback, provider capabilities, the privacy notice.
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
    #: ``ADMIN`` inside the ordinary §4.9 recent-MFA window — the
    #: account-lifecycle mutations (invite create/resend, access-request
    #: approval, user patch/delete/export, usage sweep, deletion resume,
    #: project transfer).
    ADMIN_RECENT = "admin_recent"
    #: Project owner, via AuthorizedProjectDep("read").
    PROJECT_READ = "project_read"
    #: Project owner, via AuthorizedProjectDep("write").
    PROJECT_WRITE = "project_write"
    #: Owner of the project an indirect resource (incident/run/workflow-run)
    #: belongs to, resolved through a typed dependency.
    INDIRECT_OWNER = "indirect_owner"
    #: Administrator; the /system surface (factory reset et al.).
    SYSTEM_ADMIN = "system_admin"
    #: Administrator with MFA inside the catastrophic-action freshness window.
    SYSTEM_ADMIN_RECENT = "system_admin_recent"
    #: Pre-auth behaviour, awaiting phase 2 reclassification. Must not survive
    #: the phase 2 gate.
    LEGACY_PUBLIC = "legacy_public"


@unique
class Credential(Enum):
    """How a request authenticates. The coverage tests run once per credential."""

    #: The browser session cookie, which every policy class is written for.
    COOKIE = "cookie"
    #: ``Authorization: Bearer ghsci_pat_…``: its user, narrowed by its scopes.
    TOKEN = "token"


@unique
class MaintenancePolicy(Enum):
    """Whether a mutating route participates in project maintenance."""

    NONE = "none"
    SHARED = "shared"
    EXCLUSIVE = "exclusive"


#: Which dependency callable name(s) satisfy each policy class. The structural
#: test verifies the route's dependant tree carries at least one; PUBLIC /
#: LEGACY_PUBLIC must carry none of the session gates. OPTIONAL_SESSION is
#: unconstrained (its dependency never rejects). Project classes accept the
#: per-route ``require_project`` guard OR either ownership-enforcing loader
#: (all three now 404 a non-owner); indirect classes name their resolver.
POLICY_DEPENDENCIES: Final[dict[RoutePolicy, frozenset[str]]] = {
    RoutePolicy.SESSION_ANY: frozenset({"current_identity_any"}),
    RoutePolicy.MFA_CHALLENGE: frozenset({"current_identity_pending"}),
    RoutePolicy.AUTHENTICATED: frozenset({"require_session", "current_user"}),
    RoutePolicy.ADMIN: frozenset({"require_admin"}),
    RoutePolicy.ADMIN_RECENT: frozenset({"require_recent_admin"}),
    RoutePolicy.PROJECT_READ: frozenset(
        {"require_project", "open_readable_project_backend"}
    ),
    RoutePolicy.PROJECT_WRITE: frozenset(
        {"require_project", "open_readable_project_backend"}
    ),
    RoutePolicy.INDIRECT_OWNER: frozenset(
        {
            "require_incident_owner",
            "require_workflow_run_owner",
            "require_run_owner",
        }
    ),
    RoutePolicy.SYSTEM_ADMIN: frozenset({"require_admin_gate"}),
    RoutePolicy.SYSTEM_ADMIN_RECENT: frozenset({"require_recent_admin_gate"}),
}

#: All session-gate names — a PUBLIC/LEGACY_PUBLIC route must carry none.
_ALL_GATES: Final[frozenset[str]] = frozenset(
    name for names in POLICY_DEPENDENCIES.values() for name in names
)

#: The one gate that resolves a personal access token. Every other session
#: gate refuses a bearer credential outright, so an operation a token may call
#: carries this one and none of :data:`COOKIE_ONLY_GATES`.
TOKEN_GATE: Final = "require_session"
COOKIE_ONLY_GATES: Final[frozenset[str]] = frozenset(
    {
        "current_identity_any",
        "current_identity_pending",
        "current_user",
        "require_admin",
        "require_recent_admin",
        "require_admin_gate",
        "require_recent_admin_gate",
    }
)

#: The most a scope may ever reach, by policy class. A token never holds an
#: auth, admin, system, MFA or public class: creating or listing tokens,
#: passwords, TOTP and administration stay with the browser session.
TOKEN_SCOPE_POLICIES: Final[dict[str, frozenset[RoutePolicy]]] = {
    "projects:read": frozenset(
        {
            RoutePolicy.PROJECT_READ,
            RoutePolicy.INDIRECT_OWNER,
            RoutePolicy.AUTHENTICATED,
        }
    ),
    "workflows:run": frozenset({RoutePolicy.PROJECT_WRITE, RoutePolicy.INDIRECT_OWNER}),
}

#: Project reads no token reaches, reviewed one by one. Every other
#: ``PROJECT_READ`` or ``INDIRECT_OWNER`` read is ``projects:read``, and a new
#: one fails the coverage test until it joins the scope map or this list.
#:
#: The GTFS settings page's helpers: they fetch from third parties (the
#: Mobility Database API, a publisher's server) on the caller's behalf, which
#: reading a project does not need; and a download's status, when only a
#: session can start one.
COOKIE_ONLY_PROJECT_READS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("GET", "/api/v1/projects/{project_id}/gtfs/candidates"),
        ("GET", "/api/v1/projects/{project_id}/gtfs/days"),
        ("GET", "/api/v1/projects/{project_id}/gtfs/downloads/{download_id}"),
        ("GET", "/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}"),
        (
            "GET",
            "/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets",
        ),
    }
)

#: (method, path template) → policy. One entry per operation; the structural
#: test fails on a missing, stale or duplicate entry and on a policy that
#: conflicts with the dependencies actually attached to the route.
ROUTE_POLICIES: Final[tuple[tuple[str, str, RoutePolicy], ...]] = (
    ("GET", "/api/v1/health", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/ready", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/login", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/logout", RoutePolicy.OPTIONAL_SESSION),
    ("GET", "/api/v1/auth/me", RoutePolicy.SESSION_ANY),
    ("PATCH", "/api/v1/auth/me/preferences", RoutePolicy.AUTHENTICATED),
    # The account's own data: a copy, and closing it. AUTHENTICATED, with the
    # re-authentication `DELETE /me` needs checked in the handler — it depends on
    # what the account has (a password, an authenticator, or neither), which no
    # single dependency can know before the body is read.
    ("POST", "/api/v1/auth/me/export", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/auth/me/deletion", RoutePolicy.AUTHENTICATED),
    ("DELETE", "/api/v1/auth/me", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/auth/invites/probe", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/invites/accept", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/password", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/auth/totp/enroll", RoutePolicy.MFA_CHALLENGE),
    ("POST", "/api/v1/auth/totp/verify", RoutePolicy.MFA_CHALLENGE),
    # Personal access tokens: a browser session manages them, never a token.
    ("GET", "/api/v1/auth/tokens", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/auth/tokens", RoutePolicy.AUTHENTICATED),
    ("DELETE", "/api/v1/auth/tokens/{token_id}", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/auth/providers", RoutePolicy.PUBLIC),
    # "May I have an account?" — public by necessity: the people who need it
    # have no account yet. It answers one generic 202 to every outcome, so it
    # is not an enumeration oracle (§4.5).
    ("POST", "/api/v1/auth/access-requests", RoutePolicy.PUBLIC),
    # Create account: public for the same reason, and the same one 202 for
    # every address; the confirm link is a 256-bit token (§4.5).
    ("POST", "/api/v1/auth/signup", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/signup/confirm", RoutePolicy.PUBLIC),
    # Forgotten password: the same two rules (§4.5).
    ("POST", "/api/v1/auth/password-reset", RoutePolicy.PUBLIC),
    ("POST", "/api/v1/auth/password-reset/confirm", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/auth/oauth/{provider}/start", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/auth/oauth/{provider}/callback", RoutePolicy.PUBLIC),
    # The template catalog is code, not project data (21_MULTI_USER.md §6.4).
    # These two are the only PUBLIC routes that are not auth or health, and
    # they serve packaged definitions — no project, result, tile, layer or
    # workflow endpoint becomes public, and anonymous computation stays
    # forbidden. Instantiation, which creates a private project, is not public.
    ("GET", "/api/v1/templates", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/templates/{template_id}", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/templates/{template_id}/preview.svg", RoutePolicy.PUBLIC),
    # The privacy notice's facts. Public by necessity, like the access-request
    # form that links to it: the people it informs include ones with no account.
    # Settings and retention periods, no user or project data.
    ("GET", "/api/v1/privacy", RoutePolicy.PUBLIC),
    (
        "POST",
        "/api/v1/templates/{template_id}/instantiate",
        RoutePolicy.AUTHENTICATED,
    ),
    ("POST", "/api/v1/admin/invites", RoutePolicy.ADMIN_RECENT),
    ("POST", "/api/v1/admin/invites/approvals", RoutePolicy.ADMIN_RECENT),
    ("GET", "/api/v1/admin/invites", RoutePolicy.ADMIN),
    ("POST", "/api/v1/admin/invites/{invite_id}/resend", RoutePolicy.ADMIN_RECENT),
    ("DELETE", "/api/v1/admin/invites/{invite_id}", RoutePolicy.ADMIN),
    ("GET", "/api/v1/admin/access-requests", RoutePolicy.ADMIN),
    (
        "POST",
        "/api/v1/admin/access-requests/{request_id}/invite",
        RoutePolicy.ADMIN_RECENT,
    ),
    ("PATCH", "/api/v1/admin/access-requests/{request_id}", RoutePolicy.ADMIN),
    ("GET", "/api/v1/admin/users", RoutePolicy.ADMIN),
    ("POST", "/api/v1/admin/users/export", RoutePolicy.ADMIN_RECENT),
    ("POST", "/api/v1/admin/users/usage/refresh", RoutePolicy.ADMIN_RECENT),
    ("GET", "/api/v1/admin/users/usage/refresh", RoutePolicy.ADMIN),
    ("GET", "/api/v1/admin/users/{user_id}", RoutePolicy.ADMIN),
    ("GET", "/api/v1/admin/users/{user_id}/projects", RoutePolicy.ADMIN),
    ("PATCH", "/api/v1/admin/users/{user_id}", RoutePolicy.ADMIN_RECENT),
    ("DELETE", "/api/v1/admin/users/{user_id}", RoutePolicy.ADMIN_RECENT),
    ("GET", "/api/v1/admin/user-deletions/{operation_id}", RoutePolicy.ADMIN),
    (
        "POST",
        "/api/v1/admin/user-deletions/{operation_id}/resume",
        RoutePolicy.ADMIN_RECENT,
    ),
    ("POST", "/api/v1/admin/projects/{project_id}/transfer", RoutePolicy.ADMIN_RECENT),
    ("GET", "/api/v1/catalog/enums", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/catalog/grids", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/catalog/languages", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/catalog/metrics", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/catalog/presets", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/config/annotate", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/config/schema", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/config/validate", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/custom-areas/preview", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/incidents/{incident_id}", RoutePolicy.INDIRECT_OWNER),
    ("GET", "/api/v1/projects", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/projects/cards", RoutePolicy.AUTHENTICATED),
    ("DELETE", "/api/v1/projects/{project_id}", RoutePolicy.PROJECT_WRITE),
    ("POST", "/api/v1/projects/{project_id}/duplicate", RoutePolicy.PROJECT_WRITE),
    # The operation outlives the project, so there is no owner row left to
    # resolve — `requested_by` on the ledger row is the check, in the handler.
    ("GET", "/api/v1/project-deletions/{operation_id}", RoutePolicy.AUTHENTICATED),
    (
        "POST",
        "/api/v1/project-deletions/{operation_id}/resume",
        RoutePolicy.AUTHENTICATED,
    ),
    ("GET", "/api/v1/projects/{project_id}/analysis/state", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/sources", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/attribution", RoutePolicy.PROJECT_READ),
    (
        "GET",
        "/api/v1/projects/{project_id}/curated-integrity",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "POST",
        "/api/v1/projects/{project_id}/curated-integrity/repair",
        RoutePolicy.PROJECT_WRITE,
    ),
    ("GET", "/api/v1/projects/{project_id}/draft", RoutePolicy.PROJECT_READ),
    ("PUT", "/api/v1/projects/{project_id}/draft", RoutePolicy.PROJECT_WRITE),
    ("GET", "/api/v1/projects/{project_id}/incidents", RoutePolicy.PROJECT_READ),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/indicator-results",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/indicator-results/{result_set_id}/export",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/exports/legacy/{layer}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/access/{key}/view",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "POST",
        "/api/v1/projects/{project_id}/address-lookup",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/indicator-results/{result_set_id}/values",
        RoutePolicy.PROJECT_READ,
    ),
    ("GET", "/api/v1/projects/{project_id}/indicators", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/metrics", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/city-summary", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/area-summary", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/layers", RoutePolicy.PROJECT_READ),
    (
        "GET",
        "/api/v1/projects/{project_id}/layers/{type_slug}/export",
        RoutePolicy.PROJECT_READ,
    ),
    ("GET", "/api/v1/projects/{project_id}/workspace", RoutePolicy.PROJECT_READ),
    (
        "GET",
        "/api/v1/projects/{project_id}/layers/{type_slug}/geojson",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/rasters/{key}.json",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/rasters/{key}/{z}/{x}/{y}.png",
        RoutePolicy.PROJECT_READ,
    ),
    ("GET", "/api/v1/projects/{project_id}/region", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/gtfs/candidates", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/gtfs/days", RoutePolicy.PROJECT_READ),
    ("POST", "/api/v1/projects/{project_id}/gtfs/downloads", RoutePolicy.PROJECT_WRITE),
    (
        "GET",
        "/api/v1/projects/{project_id}/gtfs/downloads/{download_id}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/reports/{report_run_id}",
        RoutePolicy.PROJECT_READ,
    ),
    ("POST", "/api/v1/projects/{project_id}/reset", RoutePolicy.PROJECT_WRITE),
    ("GET", "/api/v1/projects/{project_id}/snapshots", RoutePolicy.PROJECT_READ),
    ("GET", "/api/v1/projects/{project_id}/city-snapshots", RoutePolicy.PROJECT_READ),
    (
        "POST",
        "/api/v1/projects/{project_id}/city-snapshots",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}/export",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "POST",
        "/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}/rerun",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/city-snapshots/{snapshot_id}/rerun",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/city-snapshots/{older_id}/compared-with/{newer_id}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "POST",
        "/api/v1/projects/{project_id}/city-snapshots/{older_id}/compared-with/{newer_id}",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/city-snapshots/{older_id}/compared-with/{newer_id}",
        RoutePolicy.PROJECT_WRITE,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/snapshots/{snapshot_id}",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/tile-archives/{type_slug}.pmtiles",
        RoutePolicy.PROJECT_READ,
    ),
    (
        "GET",
        "/api/v1/projects/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
        RoutePolicy.PROJECT_READ,
    ),
    ("POST", "/api/v1/projects/{project_id}/workflow-runs", RoutePolicy.PROJECT_WRITE),
    ("GET", "/api/v1/projects/{project_id}/workflow-runs", RoutePolicy.PROJECT_READ),
    (
        "DELETE",
        "/api/v1/projects/{project_id}/workflow-runs",
        RoutePolicy.PROJECT_WRITE,
    ),
    ("GET", "/api/v1/projects/{project_id}/workflow-state", RoutePolicy.PROJECT_READ),
    ("POST", "/api/v1/regions/place/resolve", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/regions/place/search", RoutePolicy.AUTHENTICATED),
    ("POST", "/api/v1/regions/preview", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/runs/{run_id}/diagnostics", RoutePolicy.INDIRECT_OWNER),
    ("GET", "/api/v1/runs/{run_id}/incidents", RoutePolicy.INDIRECT_OWNER),
    # PUBLIC on purpose: the deploy drain polls it with no credential, and an
    # admin gate here blinds the barrier rather than protecting anything —
    # the payload is a flag, a count and this deployment's marker path.
    ("GET", "/api/v1/system/admission", RoutePolicy.PUBLIC),
    ("GET", "/api/v1/system/capacity", RoutePolicy.SYSTEM_ADMIN),
    ("DELETE", "/api/v1/system/cache", RoutePolicy.SYSTEM_ADMIN_RECENT),
    ("GET", "/api/v1/system/cache/pinned-projects", RoutePolicy.SYSTEM_ADMIN),
    (
        "DELETE",
        "/api/v1/system/indicator-results",
        RoutePolicy.SYSTEM_ADMIN_RECENT,
    ),
    (
        "POST",
        "/api/v1/system/projects/{project_id}/reclaim",
        RoutePolicy.SYSTEM_ADMIN_RECENT,
    ),
    ("POST", "/api/v1/system/reset", RoutePolicy.SYSTEM_ADMIN_RECENT),
    ("DELETE", "/api/v1/system/scratch", RoutePolicy.SYSTEM_ADMIN_RECENT),
    ("GET", "/api/v1/system/storage", RoutePolicy.SYSTEM_ADMIN),
    ("POST", "/api/v1/uploads", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/uploads/profiles", RoutePolicy.AUTHENTICATED),
    ("GET", "/api/v1/workflow-runs/{workflow_run_id}", RoutePolicy.INDIRECT_OWNER),
    ("DELETE", "/api/v1/workflow-runs/{workflow_run_id}", RoutePolicy.INDIRECT_OWNER),
    (
        "POST",
        "/api/v1/workflow-runs/{workflow_run_id}/cancel",
        RoutePolicy.INDIRECT_OWNER,
    ),
)

# Mutations default to SHARED admission. This is deliberately fail-safe: a new
# POST/PUT/PATCH/DELETE route must either carry the lease or be reviewed into
# this closed set as an auth/control-only mutation. Exclusive owners are also
# explicit because their own dependency marker makes the inherited shared
# dependency a no-op.
NO_MAINTENANCE_OPERATIONS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/logout"),
        ("POST", "/api/v1/auth/invites/probe"),
        ("POST", "/api/v1/auth/invites/accept"),
        ("POST", "/api/v1/auth/password"),
        ("PATCH", "/api/v1/auth/me/preferences"),
        ("POST", "/api/v1/auth/totp/enroll"),
        ("POST", "/api/v1/auth/totp/verify"),
        ("POST", "/api/v1/auth/tokens"),
        ("DELETE", "/api/v1/auth/tokens/{token_id}"),
        ("POST", "/api/v1/auth/access-requests"),
        ("POST", "/api/v1/auth/signup"),
        ("POST", "/api/v1/auth/signup/confirm"),
        ("POST", "/api/v1/auth/password-reset"),
        ("POST", "/api/v1/auth/password-reset/confirm"),
        ("POST", "/api/v1/admin/invites"),
        ("POST", "/api/v1/admin/invites/approvals"),
        ("POST", "/api/v1/admin/invites/{invite_id}/resend"),
        ("DELETE", "/api/v1/admin/invites/{invite_id}"),
        ("POST", "/api/v1/admin/access-requests/{request_id}/invite"),
        ("PATCH", "/api/v1/admin/access-requests/{request_id}"),
        ("PATCH", "/api/v1/admin/users/{user_id}"),
        # A POST that mutates nothing: it reads the console and returns a file.
        # The admin router carries no router-level lease, so a POST in neither
        # maintenance set would default to SHARED and fail the structural test.
        ("POST", "/api/v1/admin/users/export"),
        # The same for the account's own copy. POST so that the origin guard
        # covers it: each export spends the account's hourly allowance.
        ("POST", "/api/v1/auth/me/export"),
        # Returns before any work happens; the SWEEP takes the shared lease
        # itself, per account, so a deploy drains between accounts instead of
        # waiting out the whole walk.
        ("POST", "/api/v1/admin/users/usage/refresh"),
        ("POST", "/api/v1/admin/user-deletions/{operation_id}/resume"),
    }
)

EXCLUSIVE_MAINTENANCE_OPERATIONS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("DELETE", "/api/v1/admin/users/{user_id}"),
        # The same freeze, started by the account itself.
        ("DELETE", "/api/v1/auth/me"),
        ("DELETE", "/api/v1/system/cache"),
        ("DELETE", "/api/v1/system/indicator-results"),
        ("POST", "/api/v1/system/projects/{project_id}/reclaim"),
        ("POST", "/api/v1/system/reset"),
        ("DELETE", "/api/v1/system/scratch"),
    }
)


def maintenance_policy_for(method: str, path: str) -> MaintenancePolicy:
    """Fail-safe project-maintenance policy for one live operation."""

    operation = (method, path)
    if method in {"GET", "HEAD", "OPTIONS"} or operation in NO_MAINTENANCE_OPERATIONS:
        return MaintenancePolicy.NONE
    if operation in EXCLUSIVE_MAINTENANCE_OPERATIONS:
        return MaintenancePolicy.EXCLUSIVE
    return MaintenancePolicy.SHARED
