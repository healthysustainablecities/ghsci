"""What a personal access token may call, route by route (21_MULTI_USER.md §4.10).

A token acts as its user, narrowed by its scopes. Which operations a scope
reaches is this closed map, keyed like the route-policy registry by
``(method, path template)``. An operation it does not name is refused to every
token — so a route added later is cookie-only until somebody classifies it
here, and ``tests/unit/api/test_route_policy_coverage.py`` holds the map to the
registry: no auth, admin, system, MFA or public class, ``projects:read`` for
reads only, and every project read either granted or listed as cookie-only.

``require_session`` is the one gate that resolves a token; it reads the scope
for the matched route from :func:`required_scope`. Every other session gate
refuses a bearer credential outright.

The map also writes the contract: :func:`install_token_security` adds the
bearer scheme to ``openapi.json`` on exactly these operations, with the scope
each needs, beside the cookie scheme FastAPI declares.
"""

from __future__ import annotations

from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute, iter_route_contexts

from ghsci.storage.interfaces.identity import AccessTokenScope

#: The name of the bearer scheme in ``components/securitySchemes``.
BEARER_SCHEME: Final = "PersonalAccessToken"

#: What the bearer path answers besides the session gate's 401: a token sent
#: with the session cookie (400), a token this operation does not take or a
#: scope it lacks (403), and the token budgets (429).
_BEARER_STATUSES: Final = (400, 403, 429)

_PROJECT = "/api/v1/projects/{project_id}"

#: Reading what the account owns: its projects, their configuration, results,
#: layers, tiles, reports and runs. Not the GTFS settings helpers, which fetch
#: from third parties on the caller's behalf.
_PROJECTS_READ: Final[tuple[str, ...]] = (
    "/api/v1/projects",
    "/api/v1/projects/cards",
    f"{_PROJECT}/access/{{key}}/view",
    f"{_PROJECT}/analysis/state",
    f"{_PROJECT}/area-summary",
    f"{_PROJECT}/sources",
    f"{_PROJECT}/attribution",
    f"{_PROJECT}/city-snapshots",
    f"{_PROJECT}/city-snapshots/{{snapshot_id}}",
    f"{_PROJECT}/city-snapshots/{{snapshot_id}}/export",
    f"{_PROJECT}/city-snapshots/{{older_id}}/compared-with/{{newer_id}}",
    f"{_PROJECT}/city-summary",
    f"{_PROJECT}/curated-integrity",
    f"{_PROJECT}/draft",
    f"{_PROJECT}/exports/legacy/{{layer}}",
    f"{_PROJECT}/incidents",
    f"{_PROJECT}/indicator-results/{{result_set_id}}/export",
    f"{_PROJECT}/indicator-results/{{result_set_id}}/values",
    f"{_PROJECT}/indicators",
    f"{_PROJECT}/layers",
    f"{_PROJECT}/layers/{{type_slug}}/export",
    f"{_PROJECT}/layers/{{type_slug}}/geojson",
    f"{_PROJECT}/metrics",
    f"{_PROJECT}/rasters/{{key}}.json",
    f"{_PROJECT}/rasters/{{key}}/{{z}}/{{x}}/{{y}}.png",
    f"{_PROJECT}/region",
    f"{_PROJECT}/reports/{{report_run_id}}",
    f"{_PROJECT}/snapshots",
    f"{_PROJECT}/snapshots/{{snapshot_id}}",
    f"{_PROJECT}/tile-archives/{{type_slug}}.pmtiles",
    f"{_PROJECT}/tiles/{{type_slug}}/{{z}}/{{x}}/{{y}}.mvt",
    f"{_PROJECT}/workflow-state",
    f"{_PROJECT}/workflow-runs",
    f"{_PROJECT}/workspace",
    "/api/v1/incidents/{incident_id}",
    "/api/v1/runs/{run_id}/diagnostics",
    "/api/v1/runs/{run_id}/incidents",
    "/api/v1/workflow-runs/{workflow_run_id}",
)

#: Starting and cancelling a project's analysis — and nothing that edits the
#: project: a script runs what the project's owner configured.
_WORKFLOWS_RUN: Final[tuple[tuple[str, str], ...]] = (
    ("POST", f"{_PROJECT}/workflow-runs"),
    ("POST", "/api/v1/workflow-runs/{workflow_run_id}/cancel"),
)

TOKEN_ROUTE_SCOPES: Final[dict[tuple[str, str], AccessTokenScope]] = {
    **{("GET", path): "projects:read" for path in _PROJECTS_READ},
    **{operation: "workflows:run" for operation in _WORKFLOWS_RUN},
}

_STATE_KEY = "token_route_scopes"


def index_token_routes(app: FastAPI) -> None:
    """Resolve the map onto this app's route objects, once, after every router
    is included. A request then finds its scope by the route it matched, never
    by re-deriving a template from its URL."""

    index: dict[tuple[int, str], tuple[AccessTokenScope, str]] = {}
    # Each context carries the real ``APIRoute`` (the one a request's
    # ``scope["route"]`` names) and its full path template, prefixes included.
    for context in iter_route_contexts(app.routes):
        route, path = context.original_route, context.path
        if not isinstance(route, APIRoute) or path is None:
            continue
        for method in route.methods or ():
            scope = TOKEN_ROUTE_SCOPES.get((method, path))
            if scope is not None:
                index[(id(route), method)] = (scope, f"{method} {path}")
    setattr(app.state, _STATE_KEY, index)


def required_scope(request: Request) -> tuple[AccessTokenScope, str] | None:
    """The scope the matched operation needs and its ``METHOD template`` name,
    or ``None`` when no token may call it. ``HEAD`` is a ``GET``."""

    index: dict[tuple[int, str], tuple[AccessTokenScope, str]] = getattr(
        request.app.state, _STATE_KEY, {}
    )
    method = "GET" if request.method == "HEAD" else request.method
    return index.get((id(request.scope.get("route")), method))


def install_token_security(app: FastAPI) -> None:
    """Declare the bearer scheme where a scope reaches.

    FastAPI declares a security scheme for every operation whose dependencies
    use it, and ``require_session`` serves routes no token may call as well,
    so a native ``HTTPBearer`` dependency would publish the scheme on all of
    them. Added to the generated schema instead, from the same map the gate
    enforces, with the statuses the bearer path answers; ``install_contract``,
    installed after, writes those as shared problems. Wraps whatever
    ``app.openapi`` is, and adds only once.
    """

    generate = app.openapi

    def openapi() -> dict[str, Any]:
        schema = generate()
        schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
        if BEARER_SCHEME in schemes:
            return schema
        schemes[BEARER_SCHEME] = {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "ghsci_pat_…",
            "description": (
                "A personal access token, created in Preferences → API access. "
                "It acts as its user, narrowed by its scopes; the scope an "
                "operation needs is named in its security requirement. Never "
                "sent with the session cookie."
            ),
        }
        for (method, path), scope in TOKEN_ROUTE_SCOPES.items():
            operation = schema.get("paths", {}).get(path, {}).get(method.lower())
            if operation is not None:
                operation.setdefault("security", []).append({BEARER_SCHEME: [scope]})
                for status in _BEARER_STATUSES:
                    operation["responses"].setdefault(str(status), {})
        return schema

    app.openapi = openapi  # type: ignore[method-assign]


__all__ = [
    "BEARER_SCHEME",
    "TOKEN_ROUTE_SCOPES",
    "index_token_routes",
    "install_token_security",
    "required_scope",
]
