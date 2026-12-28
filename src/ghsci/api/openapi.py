"""The published contract's error model (17_API_DESIGN.md "Error contract").

FastAPI documents what a handler returns when it succeeds and, for any route
with parameters, a 422 ``HTTPValidationError`` this API never sends: every
validation failure answers 400 problem+json (``errors.request_validation_handler``).
A client generated from that had no error type at all. :func:`install_contract`
gives the app a schema that says what it answers:

- every operation answers ``default`` with the shared :class:`Problem`;
- an operation that validates input documents 400, and FastAPI's 422 is dropped;
- each operation documents what its gates answer. A gate declares its statuses
  with :func:`answers` (``auth_dependencies``, ``dependencies``), and the walk
  reads every dependency an operation solves, the router-level ones included:
  a route mounted behind ``require_session`` documents its 401 without saying
  so itself;
- a mutation documents the origin guard's 403 wherever the guard is installed.

A status only the handler knows about is declared on its route with
:func:`problem_responses`. Each error status is one shared response under
``components/responses``, with its description and an example, so the
operations reference it rather than repeat it. Operation IDs are the handlers'
names (:func:`operation_id`).

Two HTTP conventions are documented here too, their header fields once under
``components/headers``:

- a route that charges a quota declares :func:`rate_limited`, which documents
  its 429 and the ``RateLimit`` fields on its success and on the 429;
- an operation that takes ``page_token`` is a paged list, found by that alone
  (:func:`document_paging`): its 200 documents the ``Link`` header and an
  OpenAPI ``next`` link that feeds ``next_page_token`` back into ``page_token``,
  carrying the path and the query.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Final, TypeVar, cast

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from ghsci.api.errors import problem_type
from ghsci.api.origin_guard import MUTATING_METHODS, OriginGuardMiddleware

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"

_PROBLEM_SCHEMA: Final = {"$ref": "#/components/schemas/Problem"}
_DEFAULT_RESPONSE: Final = "Problem"

_F = TypeVar("_F", bound=Callable[..., Any])

_PROJECT_ID = "0198c0de-7a6b-7c1e-9f3a-2b4c6d8e0f12"


def _example(
    status: int,
    code: str,
    title: str,
    detail: str,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A body exactly as ``errors._problem`` writes it."""
    body: dict[str, Any] = {
        "type": problem_type(code),
        "title": title,
        "status": status,
        "detail": detail,
        "code": code,
        "request_id": "4c76dcf9-b5e4-4364-a729-1b956bef4919",
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
    }
    if context:
        body["context"] = context
    return body


_NOT_FOUND = _example(
    404, "not_found", "Project not found", _PROJECT_ID, {"project_id": _PROJECT_ID}
)


class Problem(BaseModel):
    """RFC 9457 problem details: the body of every error this API answers."""

    model_config = ConfigDict(
        extra="allow", json_schema_extra={"examples": [_NOT_FOUND]}
    )

    type: str = Field(
        description="URI of the problem type: the row of the error catalogue "
        "that documents this code."
    )
    title: str = Field(
        description="Short summary of the problem type, in the request's language "
        "where a translation exists."
    )
    status: int = Field(description="The HTTP status code of this response.")
    detail: str = Field(description="What went wrong in this occurrence.")
    code: str = Field(
        description="Stable machine-readable code, one per problem type. Branch "
        "on this, not on the status or the text."
    )
    request_id: str | SkipJsonSchema[None] = Field(
        default=None, description="The request's id, as in X-Request-ID."
    )
    trace_id: str | SkipJsonSchema[None] = Field(
        default=None, description="W3C trace id, as in traceparent."
    )
    context: dict[str, Any] | SkipJsonSchema[None] = Field(
        default=None,
        description="Structured facts about this occurrence; their keys depend "
        "on the code.",
    )


#: The response header fields documented once, under ``components/headers``:
#: those of ``draft-ietf-httpapi-ratelimit-headers-11`` a rate-limited response
#: carries (``ghsci.api.middleware.ratelimit``), and a paged list's ``Link``.
_HEADERS: Final = {
    "RateLimitPolicy": {
        "description": "The quotas this response is subject to, each as "
        '`"<policy>";q=<requests>;w=<seconds>`.',
        "schema": {"type": "string"},
    },
    "RateLimit": {
        "description": "What is left of each quota, as "
        '`"<policy>";r=<requests>;t=<seconds>`: `r` requests for the next `t` '
        "seconds.",
        "schema": {"type": "string"},
    },
    "Link": {
        "description": 'RFC 8288: `<…>; rel="next"` names the next page, this '
        "request with its `page_token`. Absent on the last page.",
        "schema": {"type": "string"},
    },
}


def _header(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/headers/{name}"}


RATE_LIMIT_HEADERS: Final = {
    "RateLimit-Policy": _header("RateLimitPolicy"),
    "RateLimit": _header("RateLimit"),
}


@dataclass(frozen=True)
class _Status:
    name: str
    description: str
    example: dict[str, Any]
    retry_after: bool = False
    rate_limit: bool = False


#: The shared response of each error status, with a body this API sends for it.
#: Fixed text, not ``HTTPStatus.phrase``: the phrase of 413 and 422 changed in
#: Python 3.13, and the committed contract must not change with the interpreter.
_STATUSES: Final[dict[int, _Status]] = {
    400: _Status(
        "BadRequest",
        "The request is malformed or did not validate.",
        _example(
            400,
            "request_validation_failed",
            "Request validation failed",
            "The request did not validate against the expected schema.",
            {
                "errors": [
                    {
                        "type": "missing",
                        "loc": ["body", "email"],
                        "msg": "Field required",
                    }
                ]
            },
        ),
    ),
    401: _Status(
        "Unauthorized",
        "No active session, or the credentials are invalid.",
        _example(
            401,
            "invalid_credentials",
            "Authentication required or credentials invalid",
            "Sign in to continue.",
        ),
    ),
    403: _Status(
        "Forbidden",
        "Refused: an administrator gate, an authentication too old for the "
        "action, or a mutation from another origin.",
        _example(
            403,
            "not_permitted",
            "Not permitted",
            "This action requires administrator privileges.",
        ),
    ),
    404: _Status(
        "NotFound",
        "The resource does not exist, or the caller may not see it.",
        _NOT_FOUND,
    ),
    409: _Status(
        "Conflict",
        "The request conflicts with the resource's current state.",
        _example(
            409,
            "pipeline_running",
            "Pipeline running",
            f"an apply is in progress for project {_PROJECT_ID}; project data is "
            "unavailable until it completes",
            {"project_id": _PROJECT_ID},
        ),
    ),
    410: _Status(
        "Gone",
        "The resource existed and is gone for good.",
        _example(
            410,
            "superseded_generation",
            "Map generation superseded",
            f"map generation g1 is superseded for project {_PROJECT_ID}; current "
            "generation is g2",
            {
                "project_id": _PROJECT_ID,
                "requested_generation": "g1",
                "current_generation": "g2",
            },
        ),
    ),
    412: _Status(
        "PreconditionFailed",
        "What ``If-Match`` names is no longer what is stored.",
        _example(
            412,
            "draft_changed",
            "Draft Changed",
            "The settings were changed elsewhere since they were read.",
        ),
    ),
    413: _Status(
        "ContentTooLarge",
        "The request body is larger than this operation accepts.",
        _example(
            413,
            "payload_too_large",
            "Payload Too Large",
            "upload exceeds the 104857600-byte limit for this file type",
            {"max_bytes": 104857600},
        ),
    ),
    422: _Status(
        "UnprocessableContent",
        "Well-formed, but not something this operation can do; the code says why.",
        _example(
            422,
            "workflow_request_invalid",
            "The workflow request is not valid",
            "unknown phase 'reporting'",
        ),
    ),
    429: _Status(
        "TooManyRequests",
        "Too many requests. Retry after Retry-After seconds.",
        _example(
            429,
            "rate_limited",
            "Too many attempts",
            "Retry after the indicated delay.",
        ),
        retry_after=True,
        rate_limit=True,
    ),
    503: _Status(
        "ServiceUnavailable",
        "Temporarily unavailable: maintenance, a full database gate, the "
        "multi-user cutover or an upstream outage. Retry after Retry-After "
        "seconds where it is sent.",
        _example(
            503,
            "maintenance_in_progress",
            "Maintenance in progress",
            "Maintenance is in progress; mutating requests are refused. Retry shortly.",
        ),
        retry_after=True,
    ),
    507: _Status(
        "InsufficientStorage",
        "The server has no room to keep what the request sends.",
        _example(
            507,
            "upload_storage_full",
            "Not enough space for this upload",
            "the server is short of disk space; an administrator has to free some",
        ),
    ),
}


def _shared_response(status: _Status) -> dict[str, Any]:
    response: dict[str, Any] = {
        "description": status.description,
        "content": {
            PROBLEM_MEDIA_TYPE: {"schema": _PROBLEM_SCHEMA, "example": status.example}
        },
    }
    headers: dict[str, Any] = {}
    if status.retry_after:
        headers["Retry-After"] = {
            "description": "Seconds to wait before retrying.",
            "schema": {"type": "integer"},
        }
    if status.rate_limit:
        headers |= RATE_LIMIT_HEADERS
    if headers:
        response["headers"] = headers
    return response


def problem_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """``responses=`` for statuses a handler answers itself, which no gate
    documents for it: ``@router.post(..., responses=problem_responses(429))``.
    Each becomes a reference to the status's shared problem response."""
    unknown = sorted(set(statuses) - set(_STATUSES))
    if unknown:
        raise ValueError(f"no shared problem response for {unknown}; add one")
    return {
        status: {"description": _STATUSES[status].description} for status in statuses
    }


def rate_limited(success: int = 200) -> dict[int | str, dict[str, Any]]:
    """``responses=`` for a route that charges a quota: its 429, and the
    ``RateLimit`` fields on its ``success`` response (the 429 carries them in
    its shared response)."""
    return {**problem_responses(429), success: {"headers": dict(RATE_LIMIT_HEADERS)}}


def content(
    *media_types: str, binary: bool = False, description: str = "Successful Response"
) -> dict[str, Any]:
    """A response in ``media_types``: bytes (tiles, archives, PDFs) when
    ``binary``; otherwise text (CSV, YAML, SVG), or an object for a JSON type."""

    def schema(media_type: str) -> dict[str, Any]:
        if binary:
            return {"type": "string", "format": "binary"}
        if media_type.endswith("json"):
            return {"type": "object"}
        return {"type": "string"}

    return {
        "description": description,
        "content": {m: {"schema": schema(m)} for m in media_types},
    }


@dataclass(frozen=True)
class _Answers:
    statuses: frozenset[int]
    methods: frozenset[str] | None


def answers(*statuses: int, methods: Iterable[str] | None = None) -> Callable[[_F], _F]:
    """Mark a route gate with the problem statuses it answers, so every
    operation that solves it documents them. ``methods`` limits that to
    operations of those methods (the maintenance lease refuses mutations only)."""

    marker = _Answers(
        frozenset(statuses), frozenset(methods) if methods is not None else None
    )

    def mark(func: _F) -> _F:
        cast(Any, func).__ghsci_answers__ = marker
        return func

    return mark


def operation_id(route: APIRoute) -> str:
    """The handler's name: ``login``, not ``login_api_v1_auth_login_post``.
    FastAPI's default bakes path and method into every id, and the generated
    client names its operations after them. Uniqueness is pinned by
    ``test_openapi_error_model``; FastAPI also warns on a duplicate."""
    return route.name


def _gate_statuses(dependant: Dependant, method: str) -> set[int]:
    statuses: set[int] = set()
    stack = [dependant]
    while stack:
        current = stack.pop()
        marker = getattr(current.call, "__ghsci_answers__", None)
        if isinstance(marker, _Answers) and (
            marker.methods is None or method in marker.methods
        ):
            statuses |= marker.statuses
        stack.extend(current.dependencies)
    return statuses


def _operations(app: FastAPI) -> Iterator[tuple[str, str, set[int]]]:
    """``(path, METHOD, statuses its gates answer)`` per documented operation."""
    for context in iter_route_contexts(app.routes):
        path, methods = context.path_format, context.methods
        if not isinstance(context.original_route, APIRoute) or path is None:
            continue
        if not context.include_in_schema or methods is None:
            continue
        for method in sorted(methods):
            yield path, method, _gate_statuses(context.dependant, method)


def _is_validation_error(response: dict[str, Any]) -> bool:
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    return bool(schema.get("$ref") == "#/components/schemas/HTTPValidationError")


def _status_order(item: tuple[str, Any]) -> tuple[int, str]:
    code = item[0]
    return (int(code), "") if code.isdigit() else (1000, code)


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/responses/{name}"}


def document_problems(schema: dict[str, Any], app: FastAPI) -> dict[str, Any]:
    """Write the error model into ``schema`` (FastAPI's, for ``app``)."""
    guarded = any(
        cast(object, m.cls) is OriginGuardMiddleware for m in app.user_middleware
    )
    used: set[int] = set()
    for path, method, statuses in _operations(app):
        operation = schema["paths"].get(path, {}).get(method.lower())
        if operation is None:
            continue
        responses: dict[str, Any] = operation["responses"]
        if _is_validation_error(responses.get("422", {})):
            del responses["422"]
        if operation.get("parameters") or operation.get("requestBody"):
            statuses.add(400)
        if guarded and method in MUTATING_METHODS:
            statuses.add(403)
        for status in statuses:
            responses.setdefault(str(status), {})
        for code, response in responses.items():
            # An error the route describes with a body of its own (``/ready``'s
            # report) stays; every other one is the shared problem.
            if code.isdigit() and int(code) >= 400 and "content" not in response:
                responses[code] = _ref(_STATUSES[int(code)].name)
                used.add(int(code))
        responses["default"] = _ref(_DEFAULT_RESPONSE)
        operation["responses"] = dict(sorted(responses.items(), key=_status_order))

    components = schema.setdefault("components", {})
    schemas: dict[str, Any] = components.setdefault("schemas", {})
    # FastAPI's validation-error shapes, once nothing references them.
    for name in ("HTTPValidationError", "ValidationError"):
        if name in schemas and not _referenced(schema, name):
            del schemas[name]
    problem = Problem.model_json_schema(ref_template="#/components/schemas/{model}")
    # Optional members are left out of a problem, never sent as null.
    for member in problem["properties"].values():
        member.pop("default", None)
    components["schemas"] = dict(sorted({**schemas, "Problem": problem}.items()))
    components["headers"] = dict(_HEADERS)
    components["responses"] = {
        _DEFAULT_RESPONSE: {
            "description": "Any other error, as an RFC 9457 problem; the code "
            "says which.",
            "content": {PROBLEM_MEDIA_TYPE: {"schema": _PROBLEM_SCHEMA}},
        },
        **{_STATUSES[s].name: _shared_response(_STATUSES[s]) for s in sorted(used)},
    }
    return schema


def _referenced(schema: dict[str, Any], name: str) -> bool:
    ref = f'"#/components/schemas/{name}"'
    others = {k: v for k, v in schema["components"]["schemas"].items() if k != name}
    return ref in json.dumps(schema["paths"]) or ref in json.dumps(others)


def _repeated(parameter: dict[str, Any]) -> bool:
    schema = parameter.get("schema", {})
    return any(s.get("type") == "array" for s in (schema, *schema.get("anyOf", ())))


def document_paging(schema: dict[str, Any]) -> dict[str, Any]:
    """Document every paged list's ``Link`` header and ``next`` link.

    A paged list is an operation that takes ``page_token``. Its ``next`` link
    repeats the request, path and query (the deprecated ``cursor`` aside), with
    ``page_token`` from the body: what a client, or Schemathesis's state
    machine, follows to the next page. A runtime expression names one value, so
    a repeated parameter (``breaks``) is left out of the link; the ``Link``
    header repeats it.
    """
    for methods in schema["paths"].values():
        for operation in methods.values():
            parameters = operation.get("parameters", [])
            if not any(
                p["in"] == "query" and p["name"] == "page_token" for p in parameters
            ):
                continue
            carried = {
                p["name"]: f"$request.{p['in']}.{p['name']}"
                for p in parameters
                if p["in"] in ("path", "query")
                and p["name"] != "page_token"
                and not p.get("deprecated", False)
                and not _repeated(p)
            }
            success = operation["responses"]["200"]
            success.setdefault("headers", {})["Link"] = _header("Link")
            success.setdefault("links", {})["next"] = {
                "operationId": operation["operationId"],
                "description": "The next page: this request again, from "
                "`next_page_token`.",
                "parameters": {
                    **carried,
                    "page_token": "$response.body#/next_page_token",
                },
            }
    return schema


def install_contract(app: FastAPI) -> None:
    """Serve :func:`document_problems`' and :func:`document_paging`'s schema as
    the app's ``/openapi.json``."""
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        if not app.openapi_schema:
            app.openapi_schema = document_paging(document_problems(generate(), app))
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


__all__ = [
    "MUTATING_METHODS",
    "PROBLEM_MEDIA_TYPE",
    "RATE_LIMIT_HEADERS",
    "Problem",
    "answers",
    "content",
    "document_paging",
    "document_problems",
    "install_contract",
    "operation_id",
    "problem_responses",
    "rate_limited",
]
