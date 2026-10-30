"""Every artifact pass carries its dispatch identity, never a caller's UoW."""

from contextvars import ContextVar
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from ghsci.orchestration.publication import RunArtifactPublisher, ServingArtifactConfig
from ghsci.principal import acting_as, current_principal

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "kind", ["pyramid", "tiles", "snapshot-geometry", "snapshot-results"]
)
@pytest.mark.parametrize("principal", ["project-owner", None])
@pytest.mark.parametrize("fails", [False, True])
def test_artifact_threads_bind_only_the_dispatch_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: str,
    principal: str | None,
    fails: bool,
) -> None:
    release = Event()
    transaction: ContextVar[str | None] = ContextVar("caller_transaction", default=None)
    observed: list[tuple[str | None, str | None]] = []
    credits: list[str | None] = []

    def materialize(*args: Any, **kwargs: Any) -> None:
        if not release.wait(timeout=5):
            raise RuntimeError("test did not release artifact thread")
        observed.append((current_principal(), transaction.get()))
        if fails:
            raise RuntimeError("artifact failure")

    def read_credits(*args: Any, **kwargs: Any) -> list[Any]:
        credits.append(current_principal())
        return []

    monkeypatch.setattr("ghsci.spatial.grid_pyramid.ensure_grid_pyramid", materialize)
    monkeypatch.setattr("ghsci.spatial.pmtiles.materialize_pmtiles", materialize)
    monkeypatch.setattr(
        "ghsci.spatial.snapshots.materialize_generation_snapshots", materialize
    )
    monkeypatch.setattr("ghsci.catalog.attribution.read_credits", read_credits)
    # Capture identity at dispatch, not construction, which may happen earlier.
    with acting_as("constructor"):
        publisher = RunArtifactPublisher(
            project_backend=object(),
            artifact_root=tmp_path,
            config=ServingArtifactConfig(),
        )
    with acting_as(principal):
        token = transaction.set("caller-connection")
        try:
            if kind == "pyramid":
                thread = publisher._start_pyramid()
            elif kind == "tiles":
                thread = publisher._start_tiles("generation", tmp_path, ())
            else:
                thread = publisher._start_snapshot(
                    "generation", tmp_path, kind.removeprefix("snapshot-")
                )
        finally:
            transaction.reset(token)
    # The build executes after the initiating scope ends and another principal
    # is bound. Even on failure it must neither borrow nor mutate that identity.
    with acting_as("next-caller"):
        release.set()
        publisher._join(thread)
        assert not thread.is_alive()
        assert current_principal() == "next-caller"
        assert transaction.get() is None
    assert observed == [(principal, None)]
    assert credits == ([principal] if kind == "snapshot-geometry" else [])
