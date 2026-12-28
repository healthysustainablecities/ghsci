"""Shared e2e fixtures.

`stub_apply_chain` lets orchestration-plumbing tests drive the real workflow
endpoint + orchestrator (phase/task rows, publication, idempotency, resume)
without running the real OSM loader chain: it points the data-preparation
thunk's `resolve_apply_args` at a trivial 2-loader stub chain. The HTTP
endpoint, workflow planning and all orchestration machinery still run for
real — only loader *execution* is cheap.

This keeps these tests agnostic to which sources are mandatory: adding a
mandatory source never touches them. Real full-chain fidelity lives in the
Tier-4 auto-fetch / real-chain tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.orchestration.resolver import ResolvedApplyArgs
from ghsci.settings.deployment import DeploymentConfig
from tests._support.documented_statuses import watch_documented_statuses
from tests._support.geotiff import tiny_geotiff
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_apply_args,
)

# Re-exported, not redefined: these moved to tests/_support/ when the release
# sweep needed the same sequence against a real uvicorn. Every e2e module still
# imports them from here.
from tests._support.workflow_http import (
    WORKFLOW_WAIT_S,
    phase_of,
    seed_draft,
    start_workflow,
    wait_for_workflow,
)

__all__ = [
    "phase_of",
    "run_workflow",
    "seed_draft",
    "start_workflow",
    "wait_for_workflow",
    "watch_documented_statuses",
    "workflow_config",
]


def _install_stub_resolver(
    monkeypatch: pytest.MonkeyPatch, *, failing: bool, optional: bool = False
) -> Iterator[dict[str, Any]]:
    """Monkeypatch the workflow thunk's ``resolve_apply_args`` to return the
    stub chain, seeding the project backend it is handed (per project,
    idempotent). The stub loader classes are created once per test (registered
    in an isolated registry) and reused across repeated workflows."""
    state: dict[str, Any] = {}

    def _fake_resolve(
        config: Any, project_backend: Any, **_kwargs: Any
    ) -> ResolvedApplyArgs:
        if "args" not in state:
            seeded = seed_backend_for_stub_chain(project_backend)
            state["args"] = stub_apply_args(seeded, failing=failing, optional=optional)
        return ResolvedApplyArgs(**state["args"])

    with isolate_loaders():
        # phase_thunks imports this inside the factory (from
        # ghsci.orchestration.resolver import resolve_apply_args), so the
        # package attribute is the live lookup at call time.
        monkeypatch.setattr(
            "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
        )
        # The stub resolver runs in-process, so force the in-process dispatch
        # path — the monkeypatch can't cross into a worker subprocess. The
        # worker gate is from-imported into the workflow launcher; patch that
        # bound name. (Real subprocess behavior is covered by the dedicated
        # worker tests.)
        monkeypatch.setattr(
            "ghsci.workflow.launchers.should_use_worker",
            lambda _deployment, **_kw: False,
        )
        yield state


@pytest.fixture
def stub_apply_chain(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The workflow runs a trivial 2-loader chain (no indicators) that succeeds."""
    yield from _install_stub_resolver(monkeypatch, failing=False)


@pytest.fixture
def stub_apply_chain_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[str, Any]]:
    """The stub chain whose grid loader raises — for tests asserting a loader
    failure fails the phase and skips descendants."""
    yield from _install_stub_resolver(monkeypatch, failing=True)


@pytest.fixture
def stub_apply_chain_optional_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[str, Any]]:
    """The stub chain whose grid loader raises and is declared optional."""
    yield from _install_stub_resolver(monkeypatch, failing=True, optional=True)


# --- Driving a workflow over HTTP -------------------------------------


@pytest.fixture
def workflow_client(tmp_path: Path) -> Iterator[TestClient]:
    with open_workflow_client(tmp_path) as client:
        yield client


@contextmanager
def open_workflow_client(
    tmp_path: Path, *, edition: str = "community", **storage: Any
) -> Iterator[TestClient]:
    """A client whose app can actually run a workflow.

    ``create_app`` wires no phase registry or workflow engine — those are
    assembled only by ``create_app_from_deployment`` — so ``POST /workflow-runs``
    against a bare app cannot start one.
    Any test that starts work needs this fixture rather than the ``create_app``
    one its neighbours use for pure reads.

    Entered as a context manager so the lifespan runs: the periodic
    reconciliation sweep it starts is what advances a workflow whose phase
    completed while nothing was polling. ``storage`` settings choose the engine.
    """
    from ghsci.api.app import create_app_from_deployment

    deployment = DeploymentConfig.model_validate(
        {
            "edition": edition,
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
                **storage,
            },
            "cache": {"dir": str(tmp_path / "cache")},
            # ``stub_apply_chain`` forces these workflows onto the in-process
            # compatibility path, so no resource-limited worker subprocess is
            # created.  Disable subprocess-only admission budgets here to keep
            # this fixture hermetic on CI hosts whose free disk or RAM is below
            # the production defaults.  Dedicated admission/resource suites
            # exercise the real limits independently.
            "executor": {
                "worker_memory_limit_bytes": 0,
                "worker_scratch_limit_bytes": 0,
            },
            # Into the test's own tmp dir. The default is a path relative to the
            # working directory, so leaving it would have every deployment-backed
            # e2e test append run lineage into the repo's ./logs.
            "lineage": {"transport": "file", "file_path": str(tmp_path / "lineage")},
            # No imagery: a report phase would otherwise fetch it over the network.
            "reporting": {"basemap": None},
        }
    )
    with TestClient(create_app_from_deployment(deployment)) as client:
        yield client


def workflow_config(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    """An apply-valid draft for the ``workflow_client`` app.

    Differs from the bare-app configs its neighbours use in one way that
    matters: a real deployment has an ``uploads_dir``, so the population
    ``source_path`` is staged through the uploads sandbox and a path outside it
    is rejected before any phase starts. The factory default (``pop.tif``,
    relative) resolves against the working directory and fails that check, so
    the file is placed inside the sandbox here. The stub chain never reads the
    bytes — only the staging is exercised.
    """
    from ghsci.settings import RegionFromBounds
    from ghsci.testing import make_population_source, make_project_config

    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    raster = uploads / "pop.tif"
    if not raster.exists():
        raster.write_bytes(tiny_geotiff())  # staged; the loader chain is a stub

    defaults: dict[str, Any] = {
        "name": "Workflow Test",
        "codename": "workflow-test",
        "region": RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        "target_year": 2024,
        "population": make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False}
        ),
    }
    return make_project_config(**{**defaults, **overrides}).model_dump(
        mode="json", by_alias=True
    )


def run_workflow(
    client: TestClient,
    project_id: str,
    *,
    timeout_s: float = WORKFLOW_WAIT_S,
    **body: Any,
) -> dict[str, Any]:
    """Start a workflow and block until it is terminal, returning its final state.

    Replaces the retired ``Prefer: wait`` header. Nothing on the workflow API
    blocks: the create call returns 202 the moment the plan is durable, and an
    in-process phase runs on a daemon thread, so a test that asserts on the
    outcome has to poll for it.
    """
    status, created = start_workflow(client, project_id, **body)
    assert status == 202, f"workflow was not accepted ({status}): {created}"
    return wait_for_workflow(client, created["workflow_run_id"], timeout_s=timeout_s)
