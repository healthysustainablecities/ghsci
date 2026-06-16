"""RFC 9457 Problem Details translation for typed errors.

One central mapping per ``17_API_DESIGN.md``. New typed error classes
land here as their domains come online (M2+ for storage ports, M6 for
orchestration).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ghsci.api.body import JsonParseError
from ghsci.api.idempotency import (
    IN_FLIGHT_RETRY_AFTER_S,
    IdempotencyError,
    IdempotencyKeyInFlight,
)
from ghsci.api.pagination import (
    InvalidCursorError,
    UnsupportedCursorVersionError,
)
from ghsci.settings.serialization import YamlParseError
from ghsci.storage.errors import NotFoundError, StorageError
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
    UnknownSnapshotError,
)

_PROBLEM_TYPE_BASE = "https://docs.ghsci.org/errors/"
_log = logging.getLogger("ghsci.api")


class InFlightConfigConflictError(Exception):
    """``POST /apply`` received a config whose hash differs from the
    project's currently-in-flight run. We refuse to silently swap
    snapshots underneath the running orchestrator. Maps to RFC 9457
    409 ``in_flight_config_conflict`` so the client can wait for
    the in-flight run or POST /cancel before retrying."""

    def __init__(
        self,
        *,
        in_flight_run_id: str,
        in_flight_config_hash: str | None,
        request_config_hash: str,
    ) -> None:
        self.in_flight_run_id = in_flight_run_id
        self.in_flight_config_hash = in_flight_config_hash
        self.request_config_hash = request_config_hash
        existing_repr = (
            f"{in_flight_config_hash[:12]}…"
            if in_flight_config_hash is not None
            else "<unknown — non-API origin>"
        )
        super().__init__(
            f"in-flight run {in_flight_run_id} has config_hash="
            f"{existing_repr}; request has {request_config_hash[:12]}…"
        )


class RegionResolutionError(Exception):
    """A region preview/resolve request could not be turned into a valid ROI."""


class IngestRequiredError(Exception):
    """``POST …/indicators/run`` for a project with no successful ingest
    (kind=``apply``) run — there is no data to compute indicators against.
    Maps to RFC 9457 409 ``ingest_required``: build the project first."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(
            f"project {project_id} has no successfully ingested data; "
            "apply the project config first, then compute indicators"
        )


class NoSchedulableIndicatorsError(Exception):
    """``POST …/indicators/run`` resolved zero schedulable indicators against
    the project's ingested data. Maps to RFC 9457 422
    ``no_schedulable_indicators`` — the ingested state satisfies no
    registered indicator's declared inputs (e.g. the ingest was partial)."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(
            f"no registered indicator's inputs are satisfiable from project "
            f"{project_id}'s ingested data; re-run the build and check for "
            "failed loader steps"
        )


class PipelineRunningError(Exception):
    """A project-DB read was attempted while an apply holds the project DB
    lock (the worker owns it read-write exclusively). Maps to RFC 9457 409
    ``pipeline_running`` — the client polls until the apply completes."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(
            f"an apply is in progress for project {project_id}; "
            "project data is unavailable until it completes"
        )


class DraftNotFoundError(Exception):
    """``GET …/draft`` for a project that has no draft yet. Distinct from
    ``UnknownProjectError`` so the 404 body says "no draft" rather than the
    misleading "project not found" (the web store hydrates from defaults on
    this 404 either way)."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} has no draft config")


class UploadRejectedError(Exception):
    """A file upload was rejected before/at storage — uploads disabled (no
    ``uploads_dir``), unknown profile ``kind``, or a disallowed file type.
    Maps to RFC 9457 400."""


class PayloadTooLargeError(Exception):
    """An upload exceeded its profile's ``max_size_bytes`` (enforced mid-stream,
    not from a spoofable ``Content-Length``). Maps to RFC 9457 413."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        super().__init__(
            f"upload exceeds the {max_bytes}-byte limit for this file type"
        )


def _problem(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    context: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"{_PROBLEM_TYPE_BASE}{code}",
        "title": title,
        "status": status,
        "detail": detail,
        "code": code,
    }
    request_id = getattr(request.state, "request_id", None)
    trace_id = getattr(request.state, "trace_id", None)
    if request_id:
        body["request_id"] = request_id
    if trace_id:
        body["trace_id"] = trace_id
    if context:
        body["context"] = context
    headers: dict[str, str] = {}
    if request_id:
        headers["X-Request-ID"] = request_id
    return JSONResponse(
        body,
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


# FastAPI types the handler signature with the broad ``Exception``;
# concrete handlers are only invoked for the class they were registered
# against, so the asserts narrow safely.
async def unknown_project_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, UnknownProjectError)
    return _problem(
        request,
        status=404,
        code="not_found",
        title="Project not found",
        detail=str(exc),
        context={"project_id": str(exc)},
    )


async def project_in_use_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProjectInUseError)
    return _problem(
        request,
        status=409,
        code="conflict",
        title="Run in progress",
        detail=(
            "A run is in progress, so this operation (delete, reset, or "
            "cleanup) cannot proceed; wait for it to finish or cancel it first."
        ),
        context={"project_id": str(exc)},
    )


async def unresolvable_config_handler(request: Request, exc: Exception) -> JSONResponse:
    """v1 only supports a subset of ``ProjectConfig``; the resolver
    rejects the rest. Maps to RFC 9457 400 with a clear ``code``
    so the SvelteKit frontend can surface a "not yet supported"
    UX rather than treating it as an internal error."""
    return _problem(
        request,
        status=400,
        code="unresolvable_config",
        title="Project config cannot be applied in v1",
        detail=str(exc),
    )


async def in_flight_config_conflict_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """``POST /apply`` received a config whose hash differs from the
    project's currently-in-flight run. Maps to RFC 9457 409 so the
    client can wait or POST /cancel before retrying — never silently
    swap snapshots underneath the running orchestrator."""
    assert isinstance(exc, InFlightConfigConflictError)
    return _problem(
        request,
        status=409,
        code="in_flight_config_conflict",
        title="A run with a different config is already in flight",
        detail=(
            "An apply is already running or pending for this project "
            "under a different config_hash. Cancel it via "
            "POST /api/v1/runs/{id}/cancel or wait for it to terminate "
            "before retrying."
        ),
        context={
            "in_flight_run_id": exc.in_flight_run_id,
            "in_flight_config_hash": exc.in_flight_config_hash,
            "request_config_hash": exc.request_config_hash,
        },
    )


async def pipeline_running_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PipelineRunningError)
    return _problem(
        request,
        status=409,
        code="pipeline_running",
        title="Pipeline running",
        detail=str(exc),
        context={"project_id": exc.project_id},
    )


async def draft_not_found_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DraftNotFoundError)
    return _problem(
        request,
        status=404,
        code="no_draft",
        title="Draft not found",
        detail=str(exc),
        context={"project_id": exc.project_id},
    )


async def ingest_required_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, IngestRequiredError)
    return _problem(
        request,
        status=409,
        code="ingest_required",
        title="No ingested data to compute indicators against",
        detail=str(exc),
        context={"project_id": exc.project_id},
    )


async def no_schedulable_indicators_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    assert isinstance(exc, NoSchedulableIndicatorsError)
    return _problem(
        request,
        status=422,
        code="no_schedulable_indicators",
        title="No indicators are schedulable",
        detail=str(exc),
        context={"project_id": exc.project_id},
    )


async def region_resolution_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RegionResolutionError)
    return _problem(
        request,
        status=400,
        code="region_resolution_failed",
        title="Region could not be resolved",
        detail=str(exc),
    )


async def upload_rejected_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, UploadRejectedError)
    return _problem(
        request,
        status=400,
        code="upload_rejected",
        title="Upload rejected",
        detail=str(exc),
    )


async def payload_too_large_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PayloadTooLargeError)
    return _problem(
        request,
        status=413,
        code="payload_too_large",
        title="Payload Too Large",
        detail=str(exc),
        context={"max_bytes": exc.max_bytes},
    )


async def not_found_handler(request: Request, exc: Exception) -> JSONResponse:
    """Generic 404 mapping for ``NotFoundError`` (run/task/scenario/etc.).
    The two more-specific handlers above keep their domain-specific
    titles for the project_config domain; everything else uses this
    generic mapping."""
    assert isinstance(exc, NotFoundError)
    return _problem(
        request,
        status=404,
        code="not_found",
        title="Resource not found",
        detail=str(exc),
        context=getattr(exc, "context", None) or None,
    )


async def storage_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Safety net for typed ``StorageError`` subclasses without a more specific
    handler (precondition_failed, dependency_cycle, duplicate_run, …). Without
    it they fall through to the 500 catch-all, discarding their own
    ``status``/``code``/``context`` — e.g. a 409 codename collision or a 422
    indicator-cycle would surface as an opaque 500. The more-specific handlers
    registered above still win by MRO (Starlette walks the exception's
    ``__mro__``); this only catches the rest."""
    assert isinstance(exc, StorageError)
    return _problem(
        request,
        status=exc.status,
        code=exc.code,
        title=exc.code.replace("_", " ").title(),
        detail=str(exc),
        context=exc.context or None,
    )


async def unknown_snapshot_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, UnknownSnapshotError)
    return _problem(
        request,
        status=404,
        code="not_found",
        title="Snapshot not found",
        detail=str(exc),
        context={"snapshot_id": str(exc)},
    )


async def validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ValidationError)
    # v1 DELIBERATELY maps both "body is unparseable" (JsonParseError /
    # YamlParseError) and "body parses but violates the schema" (this Pydantic
    # ValidationError) to 400, not 422. Rationale: the frontend treats every
    # client-side input error as one "fix your input" surface (problemMessage
    # doesn't branch on status), and the actionable detail is in
    # ``context.errors`` either way. The distinction is carried by ``code``
    # (request_validation_failed vs *_parse_error), not the status. Revisit if a
    # client ever needs to branch syntactic-vs-semantic on status alone.
    return _problem(
        request,
        status=400,
        code="request_validation_failed",
        title="Request validation failed",
        detail="The request body did not validate against the expected schema.",
        # include_context=False drops the raw exception object that custom
        # validators put in ``ctx`` (e.g. a ValueError) — it isn't JSON
        # serializable and would otherwise 500. ``msg`` already carries the text.
        context={"errors": exc.errors(include_url=False, include_context=False)},
    )


async def request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    """FastAPI-raised validation failures (typed body/query/path params) in the
    same RFC 9457 shape as the manual-parse routes — without this, a declared
    body param or an out-of-range query param surfaces FastAPI's default 422
    format, breaking the one-error-shape contract of ``17_API_DESIGN.md``."""
    assert isinstance(exc, RequestValidationError)
    return _problem(
        request,
        status=400,
        code="request_validation_failed",
        title="Request validation failed",
        detail="The request did not validate against the expected schema.",
        # Keep only the always-serializable fields — ``ctx``/``input`` can
        # carry raw exception objects or bytes, which would 500 the handler.
        context={
            "errors": [
                {"type": e["type"], "loc": list(map(str, e["loc"])), "msg": e["msg"]}
                for e in exc.errors()
            ]
        },
    )


async def invalid_cursor_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, InvalidCursorError)
    return _problem(
        request,
        status=400,
        code="invalid_cursor",
        title="Invalid cursor",
        detail="The page_token could not be decoded; re-issue without it.",
    )


async def unsupported_cursor_version_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    assert isinstance(exc, UnsupportedCursorVersionError)
    return _problem(
        request,
        status=400,
        code="cursor_version_unsupported",
        title="Cursor version unsupported",
        detail=(
            "Cursor was issued by an older API release; re-issue without page_token."
        ),
        context={"version": str(exc)},
    )


async def yaml_parse_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, YamlParseError)
    return _problem(
        request,
        status=400,
        code="yaml_parse_error",
        title="Could not parse YAML body",
        detail=str(exc),
    )


async def json_parse_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, JsonParseError)
    return _problem(
        request,
        status=400,
        code="request_validation_failed",
        title="Request body is not valid JSON",
        detail=str(exc),
    )


async def idempotency_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, IdempotencyError)
    response = _problem(
        request,
        status=exc.status,
        code=exc.code,
        title=exc.code.replace("_", " ").title(),
        detail=str(exc),
        context=exc.context or None,
    )
    if isinstance(exc, IdempotencyKeyInFlight):
        response.headers["Retry-After"] = str(IN_FLIGHT_RETRY_AFTER_S)
    return response


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Sanitized 500 — full traceback lands in the log only."""
    request_id = getattr(request.state, "request_id", "unknown")
    _log.exception(
        "unhandled exception in %s %s (request_id=%s)",
        request.method,
        request.url.path,
        request_id,
        exc_info=exc,
    )
    return _problem(
        request,
        status=500,
        code="internal_error",
        title="Internal server error",
        detail=f"An unexpected error occurred. Reference: {request_id}.",
    )
