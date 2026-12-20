"""Each test file's seconds, for the CI shard weights.

With ``GHSCI_SHARD_TIMES=<file>`` set, a session appends one JSON line: each
test file's seconds (setup + call + teardown). The xdist controller writes it,
since it receives every worker's reports. ``make shard-weights`` sums a CI run's
lines into tests/shard_weights.json, which GHSCI_TEST_SHARD splits by.
"""

from __future__ import annotations

import json
import os

import pytest

_file_seconds: dict[str, float] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    path = report.nodeid.split("::")[0]
    _file_seconds[path] = _file_seconds.get(path, 0.0) + report.duration


def pytest_sessionfinish(session: pytest.Session) -> None:
    out = os.environ.get("GHSCI_SHARD_TIMES")
    if out and _file_seconds and not hasattr(session.config, "workerinput"):
        with open(out, "a") as f:
            f.write(json.dumps(_file_seconds) + "\n")
