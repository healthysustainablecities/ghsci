"""Liveness + readiness probes (``17_API_DESIGN.md`` "Health").

``/health`` is dependency-free and never touches the DB or the shared threadpool — it
answers whenever the process and event loop can schedule the request, so a wedged loop
(the failure mode this whole change targets) makes it stop answering. ``/ready`` does one
bounded admission through the DB gate + a minimal non-mutating query, so it reports
storage contention/deadlock *without* being a restart signal.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Request, Response, status

from ghsci.api.db_gate import DbAdmissionError

router = APIRouter(prefix="/api/v1", tags=["health"])


def _compute_code_version() -> str:
    """Once, at import (never per request). Env override, else a single short git
    call, else ``unknown``."""
    env = os.environ.get("GHSCI_CODE_VERSION")
    if env:
        return env.strip()
    try:
        import subprocess

        out = subprocess.run(  # noqa: S603,S607 — fixed argv, bounded timeout, at import
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return out.stdout.strip() or "unknown"
    except Exception:  # pragma: no cover — git absent / not a repo
        return "unknown"


_CODE_VERSION = _compute_code_version()


@router.get("/health")
async def health(response: Response) -> dict[str, str]:
    """Liveness only — no DB, no shared threadpool."""
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok", "code_version": _CODE_VERSION}


@router.get("/ready")
async def ready(request: Request, response: Response) -> dict[str, Any]:
    """Readiness — one bounded admission + a minimal non-mutating query via the DB gate.

    Returns ``503`` (``code=not_ready``) when storage cannot accept work within the short
    admission deadline, without starting a query or leaving a worker behind.
    """
    response.headers["Cache-Control"] = "no-store"
    gate = request.app.state.db_gate
    backend = request.app.state.backend

    def _probe() -> None:
        # Minimal non-mutating read that proves the DB answers.
        backend.project_config.list_projects()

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
