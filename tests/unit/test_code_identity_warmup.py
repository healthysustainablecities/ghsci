"""The code identities are hashed in the background when the API starts.

Hashing them takes tens of seconds on the server and used to happen inside the
first request after every restart, which the home page gave up waiting for.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.assets import impact
from ghsci.indicators import _input_fingerprint
from ghsci.loaders import _ingestion
from ghsci.settings.deployment import DeploymentConfig
from ghsci.testing.factories import make_project_config

pytestmark = pytest.mark.unit

_LEAVES_NOTHING = """
from ghsci.assets.impact import deployed_codes, import_all_loaders, warm_code_identities
from ghsci.indicators._input_fingerprint import _module_source_hash, _shared_core_hash
from ghsci.loaders._ingestion import loader_code_version
from ghsci.testing.factories import make_project_config

caches = (loader_code_version, _module_source_hash, _shared_core_hash)
import_all_loaders()
assert warm_code_identities() > 15
before = [cache.cache_info().misses for cache in caches]
assert deployed_codes(make_project_config())
assert [cache.cache_info().misses for cache in caches] == before
"""


def test_warm_up_leaves_nothing_to_hash() -> None:
    """In a fresh process: another test may already have imported a loader the
    API process would not have, which would hide the gap."""
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", _LEAVES_NOTHING], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


def test_warm_up_stops_when_told() -> None:
    assert impact.warm_code_identities(lambda: True) == 0


def test_requests_and_the_warm_up_share_one_computation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``functools.cache`` computes twice when two threads miss together."""
    running = 0
    most = 0
    counting = threading.Lock()

    def slow(_: object) -> str:
        nonlocal running, most
        with counting:
            running += 1
            most = max(most, running)
        time.sleep(0.001)
        with counting:
            running -= 1
        return "code"

    monkeypatch.setattr(_ingestion, "loader_code_version", slow)
    monkeypatch.setattr(_input_fingerprint, "indicator_code_version", slow)
    config = make_project_config()
    with ThreadPoolExecutor(3) as pool:
        jobs = [
            pool.submit(impact.warm_code_identities),
            pool.submit(impact.deployed_codes, config),
            pool.submit(impact.deployed_codes, config),
        ]
        for job in jobs:
            job.result()
    assert most == 1


def test_a_failing_warm_up_does_not_stop_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ghsci.api.app import create_app_from_deployment

    called = threading.Event()
    imported: list[bool] = []
    monkeypatch.setattr(impact, "import_all_loaders", lambda: imported.append(True))

    def broken(*_: object) -> int:
        called.set()
        raise RuntimeError("no source")

    monkeypatch.setattr(impact, "warm_code_identities", broken)
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            },
            "cache": {"dir": str(tmp_path / "cache")},
        }
    )
    with TestClient(create_app_from_deployment(deployment)) as client:
        assert imported, "the loaders are imported before serving"
        assert called.wait(10)
        assert client.get("/api/v1/health").status_code == 200
