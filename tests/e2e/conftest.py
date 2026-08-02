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
from typing import Any

import pytest

from ghsci.orchestration.resolver import ResolvedApplyArgs
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_apply_args,
)


def _install_stub_resolver(
    monkeypatch: pytest.MonkeyPatch, *, failing: bool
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
            state["args"] = stub_apply_args(seeded, failing=failing)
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
