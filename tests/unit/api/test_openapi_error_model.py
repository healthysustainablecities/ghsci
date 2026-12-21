"""Tier 2 — the contract documents the errors the app sends (17_API_DESIGN.md).

FastAPI documents a handler's success and, for any route with parameters, a
422 ``HTTPValidationError`` this app never sends: every validation failure is a
400 problem (``errors.request_validation_handler``). Clients generated from that
contract had no error type at all, and no status a gate answers — 401, 403, 404,
409, 503 — appeared anywhere. Each property of the error model is pinned here
by name, over the canonical documentation app:

- **default** — every operation answers RFC 9457 ``Problem`` for anything else;
- **validation** — 400 ``Problem`` wherever input is validated, never a 422
  ``HTTPValidationError``;
- **policy** — the statuses a route's gates answer, read from the route-policy
  registry (``tests._support.route_policy``), so a route and its documentation
  cannot disagree;
- **media types** — binary and text downloads name what they send;
- **operation IDs** — the handler's name, not ``<name>_api_v1_<path>_<method>``;
- **examples** — the shared schema and each documented error carry one.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ghsci.api.docs_app import build_documentation_app
from tests._support.route_policy import (
    ROUTE_POLICIES,
    MaintenancePolicy,
    RoutePolicy,
    maintenance_policy_for,
)

pytestmark = pytest.mark.unit

_PROBLEM_REF = "#/components/schemas/Problem"
_PROBLEM = "application/problem+json"
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@pytest.fixture(scope="module")
def spec(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return build_documentation_app(tmp_path_factory.mktemp("contract")).openapi()


def _operations(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            yield method.upper(), path, operation


def _resolve(spec: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """A response, or the shared one under ``components/responses`` it names."""
    ref = response.get("$ref")
    if ref is None:
        return response
    resolved: dict[str, Any] = spec["components"]["responses"][ref.rsplit("/", 1)[1]]
    return resolved


def _is_problem(spec: dict[str, Any], response: dict[str, Any]) -> bool:
    content = _resolve(spec, response).get("content", {})
    return bool(content.get(_PROBLEM, {}).get("schema", {}).get("$ref") == _PROBLEM_REF)


def test_the_contract_builds_without_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``make dump-openapi`` and the sync test need the routes, not storage:
    opening DuckDB (and downloading its spatial extension) to print a schema
    made the contract unbuildable on any machine without that network."""
    from ghsci.storage.duckdb import DuckdbBackend

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("building the contract opened a database")

    monkeypatch.setattr(DuckdbBackend, "__init__", _refuse)
    app = build_documentation_app(tmp_path)
    assert app.openapi()["paths"]


def test_every_operation_answers_a_problem_by_default(spec: dict[str, Any]) -> None:
    missing = [
        f"{method} {path}"
        for method, path, operation in _operations(spec)
        if not _is_problem(spec, operation["responses"].get("default", {}))
    ]
    assert not missing, f"no default Problem response: {missing}"
    problem = spec["components"]["schemas"]["Problem"]
    assert set(problem["required"]) == {"type", "title", "status", "detail", "code"}


def test_validation_failures_are_documented_as_400_problems(
    spec: dict[str, Any],
) -> None:
    """Every operation that validates input documents the 400 it answers, and
    none advertises FastAPI's 422 ``HTTPValidationError`` shape."""
    wrong: list[str] = []
    for method, path, operation in _operations(spec):
        responses = operation["responses"]
        if "422" in responses and not _is_problem(spec, responses["422"]):
            wrong.append(f"{method} {path}: 422 is not a Problem")
        validates = bool(operation.get("parameters") or operation.get("requestBody"))
        if validates and not _is_problem(spec, responses.get("400", {})):
            wrong.append(f"{method} {path}: validates input but documents no 400")
    assert not wrong, "\n".join(wrong)
    schemas = spec["components"]["schemas"]
    assert "HTTPValidationError" not in schemas
    assert "ValidationError" not in schemas


#: What the gates behind each policy class answer (21_MULTI_USER.md §5.1a).
#: Every session gate answers 401; ``require_session`` also answers 503 in
#: bootstrap mode. The administrator gates refuse a non-admin with 403. The
#: ownership gates 404 a project the caller cannot see, and wait on the DB gate,
#: which refuses with 503 when it is full.
_POLICY_STATUSES: dict[RoutePolicy, frozenset[int]] = {
    RoutePolicy.PUBLIC: frozenset(),
    RoutePolicy.OPTIONAL_SESSION: frozenset(),
    RoutePolicy.SESSION_ANY: frozenset({401}),
    RoutePolicy.MFA_CHALLENGE: frozenset({401}),
    RoutePolicy.AUTHENTICATED: frozenset({401}),
    RoutePolicy.ADMIN: frozenset({401, 403}),
    RoutePolicy.ADMIN_RECENT: frozenset({401, 403}),
    RoutePolicy.PROJECT_READ: frozenset({401, 404, 503}),
    RoutePolicy.PROJECT_WRITE: frozenset({401, 404, 503}),
    RoutePolicy.INDIRECT_OWNER: frozenset({401, 404, 503}),
    RoutePolicy.SYSTEM_ADMIN: frozenset({401, 403}),
    RoutePolicy.SYSTEM_ADMIN_RECENT: frozenset({401, 403}),
}

#: The create path enforces ownership in its body, so it carries no 404 gate
#: (test_route_policy_coverage._IN_BODY_OWNERSHIP).
_IN_BODY_OWNERSHIP = frozenset({("PUT", "/api/v1/projects/{project_id}/draft")})


def test_every_route_documents_what_its_policy_answers(spec: dict[str, Any]) -> None:
    """Read from the registry, not from the code that writes the schema: a gate
    added to a route without its statuses, or a status dropped from a gate,
    fails here by operation. Mutations add the origin guard's 403 and, unless
    reviewed out of maintenance, the lease's 503."""
    missing: list[str] = []
    for method, path, policy in ROUTE_POLICIES:
        expected = set(_POLICY_STATUSES[policy])
        if (method, path) in _IN_BODY_OWNERSHIP:
            expected.discard(404)
        if method in _MUTATING:
            expected.add(403)
        if maintenance_policy_for(method, path) is not MaintenancePolicy.NONE:
            expected.add(503)
        responses = spec["paths"][path][method.lower()]["responses"]
        documented = {int(code) for code in responses if code.isdigit()}
        undocumented = expected - documented
        if undocumented:
            missing.append(f"{method} {path} ({policy.value}): {sorted(undocumented)}")
        not_problems = [
            code
            for code in sorted(expected)
            if not _is_problem(spec, responses[str(code)])
        ]
        if not_problems:
            missing.append(f"{method} {path}: not Problem bodies {not_problems}")
    assert not missing, "statuses the route policy answers:\n" + "\n".join(missing)


_BINARY = {"type": "string", "format": "binary"}

#: Every response that is not JSON, by what it sends: tiles, archives, cards and
#: reports are bytes; the downloads and YAML renderings are text.
_MEDIA_TYPES: dict[tuple[str, str], dict[str, dict[str, Any] | None]] = {
    (
        "GET",
        "/api/v1/projects/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
    ): {"application/vnd.mapbox-vector-tile": _BINARY},
    (
        "GET",
        "/api/v1/projects/{project_id}/tile-archives/{type_slug}.pmtiles",
    ): {"application/vnd.pmtiles": _BINARY},
    ("GET", "/api/v1/projects/{project_id}/city-card"): {
        "image/png": _BINARY,
        "application/pdf": _BINARY,
    },
    ("GET", "/api/v1/projects/{project_id}/reports/{report_run_id}"): {
        "application/pdf": _BINARY
    },
    ("GET", "/api/v1/templates/{template_id}/preview.svg"): {"image/svg+xml": None},
    ("GET", "/api/v1/projects/{project_id}/layers/{type_slug}/export"): {
        "application/geo+json": None,
        "image/tiff": _BINARY,
    },
    (
        "GET",
        "/api/v1/projects/{project_id}/indicator-results/{result_set_id}/export",
    ): {"text/csv": None, "application/geo+json": None},
    ("POST", "/api/v1/admin/users/export"): {"text/csv": None},
    ("POST", "/api/v1/config/annotate"): {"application/yaml": None},
    ("POST", "/api/v1/config/validate"): {
        "application/json": None,
        "application/yaml": None,
    },
    ("GET", "/api/v1/projects/{project_id}/snapshots/{snapshot_id}"): {
        "application/json": None,
        "application/yaml": None,
    },
}


@pytest.mark.parametrize(("operation", "media_types"), list(_MEDIA_TYPES.items()))
def test_downloads_name_the_media_type_they_send(
    spec: dict[str, Any],
    operation: tuple[str, str],
    media_types: dict[str, dict[str, Any] | None],
) -> None:
    method, path = operation
    content = spec["paths"][path][method.lower()]["responses"]["200"]["content"]
    assert set(content) == set(media_types)
    for media_type, schema in media_types.items():
        if schema is not None:
            assert content[media_type]["schema"] == schema, media_type


_OPERATION_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def test_operation_ids_are_the_handler_names(spec: dict[str, Any]) -> None:
    """``login``, not ``login_api_v1_auth_login_post``: the generated client
    names its operations after these, and FastAPI's default bakes the path and
    method into every one."""
    ids = [operation["operationId"] for _, _, operation in _operations(spec)]
    assert len(ids) == len(set(ids)), "duplicate operation ids"
    unreadable = [i for i in ids if not _OPERATION_ID.match(i) or "_api_v1_" in i]
    assert not unreadable, unreadable


def test_the_error_model_carries_examples(spec: dict[str, Any]) -> None:
    """One example on the shared schema, and one per documented error status
    whose own ``status`` is that status — an example that disagreed with its
    response would teach a client the wrong shape."""
    assert spec["components"]["schemas"]["Problem"]["examples"]
    wrong: list[str] = []
    for method, path, operation in _operations(spec):
        for code, response in operation["responses"].items():
            if not code.isdigit() or not _is_problem(spec, response):
                continue
            example = _resolve(spec, response)["content"][_PROBLEM].get("example")
            if example is None or example.get("status") != int(code):
                wrong.append(f"{method} {path} {code}")
    assert not wrong, f"error responses without a matching example: {wrong}"
