"""Ephemeral workflow control plane for app-level tests.

``create_app`` wires no control plane (production attaches the durable one in
``create_app_from_deployment``), but the read model is workflow-authoritative
now, so any test app that serves /analysis/state, /layers or /indicators needs
one. This mirrors the production state wiring with an ephemeral SQLite file
and a stub-implemented registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


def attach_workflow_plane(app: Any, tmp_path: Path) -> Any:
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.workflow.registry import build_default_registry

    app.state.control_plane = SqliteControlPlane(tmp_path / "control.sqlite")
    app.state.phase_registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    return app


__all__ = ["attach_workflow_plane"]
