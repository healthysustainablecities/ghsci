"""The ``RunLauncher`` seam (ADR 0007 P0): where a prepared run gets started.

These pin the seam, not the local implementation — ``launch_run`` keeps its own
coverage. What matters here is that a substitute launcher is actually reached, and
that an app which binds none behaves exactly as it did before the seam existed.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.launch.run_launcher import LaunchContext, LocalRunLauncher

pytestmark = pytest.mark.unit


class _RecordingLauncher:
    """Stands in for an edition that starts runs somewhere else entirely."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def launch(self, **kwargs: Any) -> tuple[Any, Any, Any]:
        self.calls.append(kwargs)
        return ("orch", None, "run_row")


def test_an_app_binding_no_launcher_still_starts_runs_locally() -> None:
    """The community default. `from_app_state` tolerates a partial app, so a
    context built from one must not acquire a `None` launcher and crash at the
    call site — it gets local subprocesses, which is what it had before."""

    class _BareState:
        pass

    context = LaunchContext.from_app_state(_BareState())

    assert context.run_launcher is None
    assert isinstance(context.launcher(), LocalRunLauncher)


def test_a_launcher_bound_on_app_state_is_the_one_used() -> None:
    """THE seam: the composition root binds a launcher and every run goes through
    it. Without this the port would exist and nothing would consult it."""
    launcher = _RecordingLauncher()

    class _State:
        run_launcher = launcher

    context = LaunchContext.from_app_state(_State())

    assert context.launcher() is launcher


def test_the_launcher_receives_the_launch_arguments_unchanged() -> None:
    """A substitute must see the same contract the local one does, or the two
    editions would start runs from different information."""
    launcher = _RecordingLauncher()
    context = LaunchContext(worker_supervisor=None, run_launcher=launcher)

    result = context.launcher().launch(
        context=context,
        backend=object(),
        run_row=None,
        use_worker=True,
        project_id="p",
        build_job=lambda: "job",
        build_orch=lambda: ("orch", "row"),
    )

    assert result == ("orch", None, "run_row")
    (call,) = launcher.calls
    assert call["use_worker"] is True
    assert call["build_job"]() == "job"
