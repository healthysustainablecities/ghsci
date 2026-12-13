"""Liveness + readiness probes (``17_API_DESIGN.md`` "Health").

``/health`` is dependency-free and never touches the DB or the shared threadpool — it
answers whenever the process and event loop can schedule the request, so a wedged loop
(the failure mode this whole change targets) makes it stop answering. ``/ready`` does one
bounded admission through the DB gate + a minimal non-mutating query, so it reports
storage contention/deadlock *without* being a restart signal.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from ghsci.api.db_gate import DbAdmissionError
from ghsci.api.openapi import content
from ghsci.code_version import code_version
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1", tags=["health"])


# ONE authority for the deployed revision, shared with every ``runs`` and
# ``incidents`` row. It used to be computed here separately, and returned the bare
# sha while the row writer returned ``<sha>/<pkgver>`` — so an operator comparing
# health against an incident saw two different answers for one question. The
# release build asserts these agree before it ships.
#
# Resolved once at import, never per request: ``code_version`` is ``lru_cache``d
# and process-constant by design.
_CODE_VERSION = code_version()
_NO_PROJECT = ProjectId(UUID(int=0))


@router.get("/health")
async def health(response: Response) -> dict[str, str]:
    """Liveness only — no DB, no shared threadpool."""
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok", "code_version": _CODE_VERSION}


@router.get(
    "/ready",
    responses={
        503: content(
            "application/json",
            description="Storage cannot accept work within the probe's deadline "
            "(status not_ready). A readiness report, not a problem: a load "
            "balancer reads it as one.",
        )
    },
)
async def ready(request: Request, response: Response) -> dict[str, Any]:
    """Readiness — one bounded admission + a minimal non-mutating query via the DB gate.

    Returns ``503`` (``code=not_ready``) when storage cannot accept work within the short
    admission deadline, without starting a query or leaving a worker behind.
    """
    response.headers["Cache-Control"] = "no-store"
    gate = request.app.state.db_gate
    backend = request.app.state.backend

    def _probe() -> None:
        # Minimal non-mutating read that proves the global store answers.
        backend.project_layers_manifest.get(_NO_PROJECT)

    try:
        await gate.run(_probe, label="ready", timeout_s=1.0)
    except DbAdmissionError:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "not_ready",
            "code": "not_ready",
            "checks": {"db": "unavailable"},
        }
    return {"status": "ready", "checks": {"db": "ok"}}
