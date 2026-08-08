"""Tier 2 — the route-policy registry covers the API surface, structurally.

Authorization is default-deny by construction (21_MULTI_USER.md §5.1a): every
``/api/v1`` operation must carry exactly one entry in
``ghsci.api.route_policy.ROUTE_POLICIES``, and that entry must agree with the
dependencies actually attached to the route. Four failure modes, each its own
assertion so the message names the offending operation:

- **missing** — a route shipped without a policy entry;
- **stale** — the registry names an operation that no longer exists;
- **duplicate** — two entries claim the same (method, path);
- **conflict** — the declared policy disagrees with the attached dependencies
  (a public route carrying ``require_session``, or — from phase 2 — a
  protected route missing it).

The walk goes through the live app's routing table, not ``openapi.json``, so
``include_in_schema=False`` routes cannot hide from it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from ghsci.api import create_app
from ghsci.api.route_policy import ROUTE_POLICIES, RoutePolicy
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

#: Dependency callables that mean "this route authenticates" — matched by name
#: so the check works before ghsci.api.auth_dependencies exists (phase 1) and
#: keeps working after.
_AUTH_DEPENDENCY_NAMES = frozenset({"require_session", "require_admin"})

#: Policies whose routes must NOT authenticate. Everything else must, once the
#: auth dependencies exist; LEGACY_PUBLIC is the phase-0/1 transitional state.
_UNAUTHENTICATED_POLICIES = frozenset({RoutePolicy.PUBLIC, RoutePolicy.LEGACY_PUBLIC})


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FastAPI]:
    with duckdb_backend(tmp_path_factory.mktemp("db")) as backend:
        yield create_app(backend)


def _iter_operations(app: FastAPI) -> Iterator[tuple[str, str, APIRoute]]:
    """Yield (method, path, route) for every /api/v1 operation on the app.

    FastAPI 0.141 keeps included routers as lazy ``_IncludedRouter`` entries on
    ``app.routes``; their ``original_router`` holds the real ``APIRoute``s.
    Matched via ``getattr`` rather than the private class.
    """
    for entry in app.routes:
        inner = getattr(entry, "original_router", None)
        routes = inner.routes if inner is not None else [entry]
        for route in routes:
            if not isinstance(route, APIRoute):
                continue
            if not route.path.startswith("/api/v1"):
                continue
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, route.path, route


def _dependency_names(route: APIRoute) -> frozenset[str]:
    """Names of every dependency callable in the route's solved tree."""
    names: set[str] = set()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        call = dependant.call
        if call is not None:
            names.add(getattr(call, "__name__", repr(call)))
        stack.extend(dependant.dependencies)
    return frozenset(names)


def test_every_operation_has_exactly_one_policy(app: FastAPI) -> None:
    live = {(m, p) for m, p, _ in _iter_operations(app)}
    registered = [(m, p) for m, p, _ in ROUTE_POLICIES]

    duplicates = [op for op, n in Counter(registered).items() if n > 1]
    assert not duplicates, f"duplicate policy entries: {duplicates}"

    missing = sorted(live - set(registered))
    assert not missing, (
        "routes without a policy entry (add them to "
        f"ghsci.api.route_policy.ROUTE_POLICIES): {missing}"
    )

    stale = sorted(set(registered) - live)
    assert not stale, f"policy entries for routes that no longer exist: {stale}"


def test_policies_agree_with_attached_dependencies(app: FastAPI) -> None:
    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    conflicts: list[str] = []
    for method, path, route in _iter_operations(app):
        policy = policy_by_op[(method, path)]
        auth_deps = _dependency_names(route) & _AUTH_DEPENDENCY_NAMES
        if policy in _UNAUTHENTICATED_POLICIES and auth_deps:
            conflicts.append(
                f"{method} {path}: declared {policy.value} but carries {auth_deps}"
            )
        if policy not in _UNAUTHENTICATED_POLICIES and not auth_deps:
            conflicts.append(
                f"{method} {path}: declared {policy.value} but no auth dependency"
            )
    assert not conflicts, "policy/dependency conflicts:\n" + "\n".join(conflicts)


def test_public_set_is_the_reviewed_closed_list(app: FastAPI) -> None:
    """PUBLIC is a closed list; growth is a reviewed decision, not a drive-by.

    LEGACY_PUBLIC is transitional and tracked separately — phase 2 asserts it
    is extinct.
    """
    public = sorted((m, p) for m, p, pol in ROUTE_POLICIES if pol is RoutePolicy.PUBLIC)
    assert public == [
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/ready"),
    ]
