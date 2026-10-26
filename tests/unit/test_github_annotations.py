"""Tier 1 — a failed test is named in GitHub Actions' annotations."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests._support import github_annotations as annotations

pytestmark = pytest.mark.unit


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(annotations, "emit", lines.append)
    monkeypatch.setattr(annotations, "_failed", [])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    return lines


def _report(nodeid: str, *, failed: bool = True, text: str = "boom") -> Any:
    return SimpleNamespace(failed=failed, when="call", nodeid=nodeid, longreprtext=text)


def test_a_failure_becomes_an_error_annotation_with_its_report(
    written: list[str],
) -> None:
    annotations.pytest_runtest_logreport(
        _report("tests/x.py::test_y", text="assert 1 == 2\n100% wrong")
    )
    assert written == [
        "\n::error title=tests/x.py::test_y::assert 1 == 2%0A100%25 wrong\n"
    ]


def test_the_session_lists_every_failure(written: list[str]) -> None:
    for n in range(annotations._DETAILED + 2):
        annotations.pytest_runtest_logreport(_report(f"t.py::test_{n}"))
    annotations.pytest_sessionfinish(SimpleNamespace())  # type: ignore[arg-type]
    detailed, summary = written[:-1], written[-1]
    assert len(detailed) == annotations._DETAILED
    assert summary.startswith("\n::error title=failed tests::call t.py::test_0%0A")
    assert summary.rstrip("\n").endswith(f"test_{annotations._DETAILED + 1}")


def test_nothing_is_written_outside_actions_or_on_a_worker(
    written: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    annotations.pytest_runtest_logreport(_report("t.py::passes", failed=False))
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    annotations.pytest_runtest_logreport(_report("t.py::on_a_worker"))
    monkeypatch.delenv("PYTEST_XDIST_WORKER")
    monkeypatch.delenv("GITHUB_ACTIONS")
    annotations.pytest_runtest_logreport(_report("t.py::locally"))
    annotations.pytest_sessionfinish(SimpleNamespace())  # type: ignore[arg-type]
    assert written == []
