"""Failing tests as GitHub Actions annotations.

CI runs on the deploy box's self-hosted runners, and a job's log is only one
click away in the browser: the checks tab and the API say no more than "Process
completed with exit code 2". Under GitHub Actions, each failed test is therefore
also written as an ``::error`` workflow command, so the run's annotations name
it, with the tail of its report. Outside Actions nothing is written.

Actions shows ten error annotations per step, so the first ``_DETAILED`` failures
carry their report and one more lists every failure by name.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

import pytest

_DETAILED = 8
_REPORT_TAIL = 3500

_failed: list[str] = []


def _emit(line: str) -> None:
    # The real stdout: pytest captures sys.stdout around each test, and the
    # runner reads workflow commands from the process's own output.
    stream = sys.__stdout__
    if stream is not None:
        stream.write(line)
        stream.flush()


#: Where annotations go; a test replaces it.
emit: Callable[[str], None] = _emit


def _escape(text: str) -> str:
    """A workflow command's data: ``%``, CR and LF escaped (GitHub's rule)."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _annotating() -> bool:
    # xdist workers hand their reports to the controller, which annotates once.
    return bool(os.environ.get("GITHUB_ACTIONS")) and not os.environ.get(
        "PYTEST_XDIST_WORKER"
    )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if not report.failed or not _annotating():
        return
    _failed.append(f"{report.when} {report.nodeid}")
    if len(_failed) <= _DETAILED:
        emit(
            f"\n::error title={_escape(report.nodeid)[:200]}::"
            f"{_escape(report.longreprtext[-_REPORT_TAIL:])}\n"
        )


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _failed and _annotating():
        emit(f"\n::error title=failed tests::{_escape(chr(10).join(_failed))}\n")
