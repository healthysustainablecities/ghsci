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

Each check runs once per :class:`Credential`. For a personal access token
(§4.10) the registry is the ceiling and ``ghsci.api.token_scopes`` the grant:
the same four failure modes apply to the scope map, and a last test sends
every operation each credential and asserts the gate let through exactly what
the registry grants it — a route nobody classified is refused to every token.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.api.token_scopes import TOKEN_ROUTE_SCOPES
from ghsci.auth.passwords import PasswordService
from ghsci.storage.ids import AuthUserId
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.route_policy import (
    _ALL_GATES,
    COOKIE_ONLY_GATES,
    COOKIE_ONLY_PROJECT_READS,
    EXCLUSIVE_MAINTENANCE_OPERATIONS,
    NO_MAINTENANCE_OPERATIONS,
    POLICY_DEPENDENCIES,
    ROUTE_POLICIES,
    TOKEN_GATE,
    TOKEN_SCOPE_POLICIES,
    Credential,
    MaintenancePolicy,
    RoutePolicy,
    maintenance_policy_for,
)
from tests._support.workflow_plane import attach_workflow_plane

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


@pytest.mark.parametrize("credential", list(Credential), ids=lambda c: c.value)
def test_every_operation_has_exactly_one_policy(
    app: FastAPI, credential: Credential
) -> None:
    live = {(m, p) for m, p, _, _ in _iter_operations(app)}
    if credential is Credential.TOKEN:
        # The scope map is a dict, so a duplicate cannot exist; a stale entry
        # can, and so can one that names an operation the registry does not.
        granted = set(TOKEN_ROUTE_SCOPES)
        stale = sorted(granted - live)
        assert not stale, f"token scopes for routes that no longer exist: {stale}"
        unregistered = sorted(granted - {(m, p) for m, p, _ in ROUTE_POLICIES})
        assert not unregistered, f"token scopes for unregistered routes: {unregistered}"
        return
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


@pytest.mark.parametrize("credential", list(Credential), ids=lambda c: c.value)
def test_policies_agree_with_attached_dependencies(
    app: FastAPI, credential: Credential
) -> None:
    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    conflicts: list[str] = []
    for method, path, _route, dep_names in _iter_operations(app):
        policy = policy_by_op[(method, path)]
        gates = dep_names & _ALL_GATES
        if credential is Credential.TOKEN:
            scope = TOKEN_ROUTE_SCOPES.get((method, path))
            if scope is None:
                continue
            if policy not in TOKEN_SCOPE_POLICIES[scope]:
                conflicts.append(f"{method} {path}: {scope} cannot hold {policy.value}")
            if scope == "projects:read" and method != "GET":
                conflicts.append(f"{method} {path}: projects:read is for reads")
            if TOKEN_GATE not in dep_names:
                conflicts.append(
                    f"{method} {path}: granted to tokens without {TOKEN_GATE}"
                )
            if dep_names & COOKIE_ONLY_GATES:
                conflicts.append(
                    f"{method} {path}: granted to tokens but carries "
                    f"{dep_names & COOKIE_ONLY_GATES}, which refuse one"
                )
            continue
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


def test_the_token_surface_is_the_reviewed_closed_list(app: FastAPI) -> None:
    """What a token may do, decided here rather than discovered.

    ``workflows:run`` is pinned whole: it is the scope that changes things.
    ``projects:read`` is every project read except the reviewed
    ``COOKIE_ONLY_PROJECT_READS``, plus the owner's project list and its cards, so a new
    project read fails here until somebody says which side it is on. Nothing
    under ``/auth``, ``/admin`` or ``/system`` is ever granted.
    """

    by_scope: dict[str, set[tuple[str, str]]] = {}
    for operation, scope in TOKEN_ROUTE_SCOPES.items():
        by_scope.setdefault(scope, set()).add(operation)
    assert set(by_scope) == set(TOKEN_SCOPE_POLICIES)
    assert by_scope["workflows:run"] == {
        ("POST", "/api/v1/projects/{project_id}/workflow-runs"),
        ("POST", "/api/v1/workflow-runs/{workflow_run_id}/cancel"),
    }

    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    project_reads = {
        (m, p)
        for m, p, _, _ in _iter_operations(app)
        if m == "GET"
        and policy_by_op[(m, p)]
        in (RoutePolicy.PROJECT_READ, RoutePolicy.INDIRECT_OWNER)
    }
    assert COOKIE_ONLY_PROJECT_READS <= project_reads
    assert by_scope["projects:read"] == (project_reads - COOKIE_ONLY_PROJECT_READS) | {
        ("GET", "/api/v1/projects"),
        ("GET", "/api/v1/projects/cards"),
    }

    for method, path in TOKEN_ROUTE_SCOPES:
        assert not path.startswith(
            ("/api/v1/auth/", "/api/v1/admin/", "/api/v1/system/")
        ), (method, path)


def test_the_contract_declares_the_bearer_scheme_where_a_scope_reaches(
    app: FastAPI,
) -> None:
    """``openapi.json`` says which credential each operation takes: the cookie
    everywhere a session is, and the bearer scheme, with the scope it needs,
    on exactly the operations the scope map grants — no more."""

    schema = app.openapi()
    scheme = schema["components"]["securitySchemes"]["PersonalAccessToken"]
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            security = operation.get("security", [])
            bearer = [r for r in security if "PersonalAccessToken" in r]
            scope = TOKEN_ROUTE_SCOPES.get((method.upper(), path))
            if scope is None:
                assert not bearer, (method, path)
                continue
            assert bearer == [{"PersonalAccessToken": [scope]}], (method, path)
            assert {"APIKeyCookie": []} in security, (method, path)


def _concrete(path: str, project_id: str) -> str:
    """A request path for a template: the project id given, every other
    parameter a throwaway value the route's own lookup refuses."""

    filled = path.replace("{project_id}", project_id)
    filled = re.sub(r"\{(z|x|y)\}", "0", filled)
    filled = filled.replace("{provider}", "google")
    return re.sub(r"\{[a-z_]+\}", str(uuid.uuid4()), filled)


def _code(response: object) -> str | None:
    try:
        body = response.json()  # type: ignore[attr-defined]
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None


@pytest.mark.parametrize("credential", list(Credential), ids=lambda c: c.value)
def test_each_credential_reaches_exactly_what_the_registry_grants_it(
    tmp_path: Path, credential: Credential
) -> None:
    """Sent, not inferred: every operation, once, with one credential and no
    body. A project id nobody owns keeps every handler from running, so what
    answers is the gate.

    - cookie (a member's session): every session class lets it through, and
      every administrator class refuses it with ``not_permitted``;
    - token (an ADMINISTRATOR's, with every scope): exactly the scope map's
      operations let it through; every other gated one answers
      ``token_not_accepted``, administration included, and the public ones
      and logout ignore the header.
    """

    app = attach_workflow_plane(build_documentation_app(tmp_path))
    client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    runtime = app.state.auth_runtime
    hasher = PasswordService(max_concurrency=1)
    with runtime.store.repository() as repo:
        for email, role in (("admin@x.it", "admin"), ("member@x.it", "member")):
            repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email=email,
                email_normalized=email,
                email_verified=True,
                display_name=None,
                password_hash=hasher.hash(DEFAULT_PASSWORD),
                role=role,  # type: ignore[arg-type]
                created_at=datetime.now(UTC),
            )

    headers: dict[str, str] = {}
    if credential is Credential.TOKEN:
        signed_in = TestClient(app)
        signed_in.post(
            "/api/v1/auth/login",
            json={"email": "admin@x.it", "password": DEFAULT_PASSWORD},
        )
        enroll_and_verify_totp(signed_in)
        created = signed_in.post(
            "/api/v1/auth/tokens",
            json={"name": "sweep", "scopes": ["projects:read", "workflows:run"]},
        )
        assert created.status_code == 201, created.text
        headers = {"Authorization": f"Bearer {created.json()['token']}"}
    else:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "member@x.it", "password": DEFAULT_PASSWORD},
        )
        assert login.status_code == 200, login.text

    policy_by_op = {(m, p): pol for m, p, pol in ROUTE_POLICIES}
    admin_classes = {
        RoutePolicy.ADMIN,
        RoutePolicy.ADMIN_RECENT,
        RoutePolicy.SYSTEM_ADMIN,
        RoutePolicy.SYSTEM_ADMIN_RECENT,
    }
    nobodys_project = str(uuid.uuid4())
    wrong: list[str] = []
    for method, path, _route, _deps in sorted(_iter_operations(app)):
        policy = policy_by_op[(method, path)]
        if credential is Credential.COOKIE and policy is RoutePolicy.OPTIONAL_SESSION:
            continue  # logout: it would end the session the sweep runs on
        response = client.request(
            method, _concrete(path, nobodys_project), headers=headers
        )
        code = _code(response)
        if credential is Credential.TOKEN:
            granted = (method, path) in TOKEN_ROUTE_SCOPES
            if granted:
                ok = response.status_code != 401 and code not in (
                    "token_not_accepted",
                    "insufficient_scope",
                    "not_permitted",
                )
            elif policy in (RoutePolicy.PUBLIC, RoutePolicy.OPTIONAL_SESSION):
                ok = code != "token_not_accepted"
            else:
                ok = response.status_code == 403 and code == "token_not_accepted"
        elif policy in admin_classes:
            ok = response.status_code == 403 and code == "not_permitted"
        elif policy is RoutePolicy.PUBLIC:
            ok = True
        else:
            ok = response.status_code != 401
        if not ok:
            wrong.append(
                f"{method} {path} [{policy.value}]: {response.status_code} {code}"
            )
    assert not wrong, f"{credential.value} reached the wrong surface:\n" + "\n".join(
        wrong
    )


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
        # The privacy notice: the access-request form links it for people with
        # no account, and it carries settings and retention periods, no user or
        # project data.
        ("GET", "/api/v1/privacy"),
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
        # Forgotten password (§4.5): the same two rules as Create account.
        ("POST", "/api/v1/auth/password-reset"),
        ("POST", "/api/v1/auth/password-reset/confirm"),
        # Create account (§4.5): one 202 for every address; the link is a token.
        ("POST", "/api/v1/auth/signup"),
        ("POST", "/api/v1/auth/signup/confirm"),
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
