"""Tier 2 — the route-policy registry covers the API surface, structurally.

Authorization is default-deny by construction (21_MULTI_USER.md §5.1a): every
``/api/v1`` operation must carry exactly one entry in
``tests._support.route_policy.ROUTE_POLICIES``, and that entry must agree with the
dependencies actually attached to the route. Four failure modes, each its own
assertion so the message names the offending operation:

- **missing** — a route shipped without a policy entry;
- **stale** — the registry names an operation that no longer exists;
- **duplicate** — two entries claim the same (method, path);
- **conflict** — the declared policy disagrees with the attached
  dependencies (a public route carrying a session dependency, or a
  protected class missing the dependency ``POLICY_DEPENDENCIES`` names
  for it).

The walk goes over the **canonical enforced app** (the §4.0 documentation
factory) so the auth surface is present, and through the live routing table
rather than ``openapi.json``, so ``include_in_schema=False`` routes cannot
hide from it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from ghsci.api.docs_app import build_documentation_app
from tests._support.route_policy import (
    _ALL_GATES,
    EXCLUSIVE_MAINTENANCE_OPERATIONS,
    NO_MAINTENANCE_OPERATIONS,
    POLICY_DEPENDENCIES,
    ROUTE_POLICIES,
    MaintenancePolicy,
    RoutePolicy,
    maintenance_policy_for,
)

pytestmark = pytest.mark.unit

_UNAUTHENTICATED_POLICIES = frozenset({RoutePolicy.PUBLIC, RoutePolicy.LEGACY_PUBLIC})

#: The one project route that cannot carry the ownership gate (§5.1): the
#: create path must NOT 404 an absent project, so it enforces ownership
#: in-body instead. The gate check is waived here — and only here — because a
#: gate would break creation. A test in ``test_project_isolation`` verifies the
#: in-body enforcement behaviourally.
_IN_BODY_OWNERSHIP = frozenset({("PUT", "/api/v1/projects/{project_id}/draft")})


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FastAPI]:
    yield build_documentation_app(tmp_path_factory.mktemp("docs-app"))


def _iter_operations(
    app: FastAPI,
) -> Iterator[tuple[str, str, APIRoute, frozenset[str]]]:
    """Yield (method, path, route, gate_names) for every /api/v1 operation.

    FastAPI 0.141 keeps included routers as lazy ``_IncludedRouter`` entries
    on ``app.routes``; their ``original_router`` holds the real ``APIRoute``s
    and the **router-level** dependencies (from ``include_router(...,
    dependencies=[...])``) live on ``include_context.dependencies`` — NOT in
    each route's own ``dependant`` tree. Both must be inspected, or a
    router-level guard reads as absent.

    RECURSIVE, because a router may include a router: ``/api/v1/admin`` is one
    prefixed parent over a module per resource. A walker that descended exactly
    one level saw an empty admin surface and passed — every admin route
    unclassified and nothing to say so. The prefix accumulates on the way down
    for the same reason: a nested router's routes carry only their own relative
    path, so ``/invites`` is what the leaf says and ``/api/v1/admin/invites``
    is what it serves.
    """

    yield from _walk_routes(app.routes, prefix="", inherited=frozenset())


def _walk_routes(
    routes: Iterable[object], *, prefix: str, inherited: frozenset[str]
) -> Iterator[tuple[str, str, APIRoute, frozenset[str]]]:
    for entry in routes:
        inner = getattr(entry, "original_router", None)
        if inner is None:
            if not isinstance(entry, APIRoute):
                continue
            path = f"{prefix}{entry.path}"
            if not path.startswith("/api/v1"):
                continue
            names = _route_dependency_names(entry) | inherited
            for method in sorted(entry.methods - {"HEAD", "OPTIONS"}):
                yield method, path, entry, names
            continue
        context = getattr(entry, "include_context", None)
        yield from _walk_routes(
            inner.routes,
            prefix=f"{prefix}{getattr(context, 'prefix', '') or ''}",
            inherited=inherited | _include_dependency_names(context),
        )


def _route_dependency_names(route: APIRoute) -> frozenset[str]:
    """Names of every dependency callable in the route's own solved tree
    (per-route decorator dependencies + parameter dependencies)."""
    names: set[str] = set()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        call = dependant.call
        if call is not None:
            names.add(getattr(call, "__name__", repr(call)))
        stack.extend(dependant.dependencies)
    return frozenset(names)


def _include_dependency_names(context: object) -> frozenset[str]:
    """Router-level dependency names from an ``_IncludedRouter``'s context."""
    if context is None:
        return frozenset()
    names: set[str] = set()
    for dep in getattr(context, "dependencies", []) or []:
        call = getattr(dep, "dependency", None)
        if call is not None:
            names.add(getattr(call, "__name__", repr(call)))
    return frozenset(names)


def test_every_operation_has_exactly_one_policy(app: FastAPI) -> None:
    live = {(m, p) for m, p, _, _ in _iter_operations(app)}
    registered = [(m, p) for m, p, _ in ROUTE_POLICIES]

    duplicates = [op for op, n in Counter(registered).items() if n > 1]
    assert not duplicates, f"duplicate policy entries: {duplicates}"

    missing = sorted(live - set(registered))
    assert not missing, (
        "routes without a policy entry (add them to "
        f"tests._support.route_policy.ROUTE_POLICIES): {missing}"
    )

    stale = sorted(set(registered) - live)
    assert not stale, f"policy entries for routes that no longer exist: {stale}"


def test_policies_agree_with_attached_dependencies(app: FastAPI) -> None:
    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    conflicts: list[str] = []
    for method, path, _route, dep_names in _iter_operations(app):
        policy = policy_by_op[(method, path)]
        gates = dep_names & _ALL_GATES
        if policy in _UNAUTHENTICATED_POLICIES and gates:
            conflicts.append(
                f"{method} {path}: declared {policy.value} but carries {gates}"
            )
        acceptable = POLICY_DEPENDENCIES.get(policy)
        if (
            acceptable is not None
            and (method, path) not in _IN_BODY_OWNERSHIP
            and not (gates & acceptable)
        ):
            conflicts.append(
                f"{method} {path}: declared {policy.value} but none of its "
                f"gates {set(acceptable)} is attached (found {gates or 'none'})"
            )
    assert not conflicts, "policy/dependency conflicts:\n" + "\n".join(conflicts)


def test_no_legacy_public_survives_phase_2() -> None:
    """The phase 2 gate: every route is reclassified into a real policy; the
    transitional ``LEGACY_PUBLIC`` marker must be extinct in the registry."""

    legacy = [
        (m, p) for m, p, pol in ROUTE_POLICIES if pol is RoutePolicy.LEGACY_PUBLIC
    ]
    assert not legacy, f"still LEGACY_PUBLIC (reclassify in §5.1a): {legacy}"


def test_public_set_is_the_reviewed_closed_list(app: FastAPI) -> None:
    """PUBLIC is a closed list; growth is a reviewed decision, not a
    drive-by. LEGACY_PUBLIC is transitional and tracked separately — phase 2
    asserts it is extinct."""

    public = sorted((m, p) for m, p, pol in ROUTE_POLICIES if pol is RoutePolicy.PUBLIC)
    assert public == [
        ("GET", "/api/v1/auth/oauth/{provider}/callback"),
        ("GET", "/api/v1/auth/oauth/{provider}/start"),
        ("GET", "/api/v1/auth/providers"),
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/ready"),
        # The deploy drain probe, and public for the same reason health is:
        # switch.sh polls it from the box with no session. Behind the admin gate
        # it returned 401, which the drain could not tell from a dead socket —
        # so every deploy on an auth-enforced host skipped both the lease count
        # and the marker assertion and switched anyway. It exposes a flag, a
        # count and this deployment's own marker path; no user or project data.
        ("GET", "/api/v1/system/admission"),
        # Templates are packaged code. Adding these was the reviewed decision
        # that anonymous visitors may READ the catalog; running one still
        # requires authentication and creates a private project.
        ("GET", "/api/v1/templates"),
        ("GET", "/api/v1/templates/{template_id}"),
        ("GET", "/api/v1/templates/{template_id}/preview.svg"),
        # Public by necessity: the people who need it have no account yet.
        ("POST", "/api/v1/auth/access-requests"),
        ("POST", "/api/v1/auth/invites/accept"),
        ("POST", "/api/v1/auth/invites/probe"),
        ("POST", "/api/v1/auth/login"),
    ]


def test_admin_routes_are_classified(app: FastAPI) -> None:
    """The admin router's routes each carry an ADMIN-class policy entry —
    added when the router mounts (PR 2), so it cannot slip in unclassified.
    ``ADMIN_RECENT`` is the §4.9 step-up subset; the dependency-agreement test
    above proves each such route actually attaches ``require_recent_admin``."""

    admin_ops = sorted((m, p) for m, p, _, _ in _iter_operations(app) if "/admin/" in p)
    assert admin_ops  # the router mounted
    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    for op in admin_ops:
        assert policy_by_op[op] in (RoutePolicy.ADMIN, RoutePolicy.ADMIN_RECENT), op


def test_every_mutation_has_the_declared_maintenance_admission(app: FastAPI) -> None:
    """Maintenance coverage is structural, like authorization coverage.

    New mutations default to SHARED and therefore fail here until they either
    attach admission or are deliberately reviewed into the closed NONE set.
    """

    overlap = NO_MAINTENANCE_OPERATIONS & EXCLUSIVE_MAINTENANCE_OPERATIONS
    assert not overlap, f"operations have two maintenance policies: {sorted(overlap)}"

    conflicts: list[str] = []
    live_mutations: set[tuple[str, str]] = set()
    for method, path, route, dependencies in _iter_operations(app):
        if method in {"GET", "HEAD", "OPTIONS"}:
            continue
        operation = (method, path)
        live_mutations.add(operation)
        policy = maintenance_policy_for(method, path)
        has_shared = "require_shared_maintenance_lease" in dependencies
        has_exclusive = bool(
            getattr(route.endpoint, "__ghsci_exclusive_maintenance__", False)
        )
        if policy is MaintenancePolicy.NONE and (has_shared or has_exclusive):
            conflicts.append(f"{method} {path}: NONE carries maintenance admission")
        elif policy is MaintenancePolicy.SHARED and (not has_shared or has_exclusive):
            conflicts.append(
                f"{method} {path}: SHARED has_shared={has_shared} "
                f"has_exclusive={has_exclusive}"
            )
        elif policy is MaintenancePolicy.EXCLUSIVE and not has_exclusive:
            conflicts.append(f"{method} {path}: EXCLUSIVE lacks endpoint marker")

    reviewed = NO_MAINTENANCE_OPERATIONS | EXCLUSIVE_MAINTENANCE_OPERATIONS
    stale = sorted(reviewed - live_mutations)
    assert not stale, f"stale explicit maintenance policies: {stale}"
    assert not conflicts, "maintenance-policy conflicts:\n" + "\n".join(conflicts)
