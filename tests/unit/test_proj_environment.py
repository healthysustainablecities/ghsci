"""PROJ fetches no transformation grids, whatever the machine's own setting."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import ghsci


@pytest.mark.unit
@pytest.mark.parametrize("imports", ["ghsci, pyproj", "pyproj, ghsci"])
def test_proj_network_is_off_in_every_thread(imports: str) -> None:
    code = (
        f"import {imports}\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "enabled = pyproj.network.is_network_enabled\n"
        "print(enabled(), ThreadPoolExecutor(1).submit(enabled).result())"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(ghsci.__file__).parents[1]),
            "PROJ_NETWORK": "ON",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.split() == ["False", "False"]
