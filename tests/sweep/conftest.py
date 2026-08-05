"""Sweep-tier options.

The sweep itself is a script, not a pytest suite — cases take minutes, download
hundreds of megabytes, and must run serially. What pytest owns is the assertion
pass over the artifact the script produced.
"""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--sweep-artifact",
        action="store",
        default=None,
        help="JSONL written by `python -m tests.sweep.driver --out ...`",
    )
