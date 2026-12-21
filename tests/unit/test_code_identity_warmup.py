"""Tier 2 — the API hashes its own code in the background when it starts.

The first page that asks what a run would redo needs every loader's and
indicator's code identity. Computed on request it held that page for most of a
minute after each deploy, so the start computes them.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.assets import impact

pytestmark = pytest.mark.unit


def test_warm_up_leaves_nothing_to_hash() -> None:
    # A fresh process: another test may already have imported every loader, which
    # would hide one the warm-up does not reach.
    script = """
import ghsci.api.app
from ghsci.assets.impact import deployed_codes, import_loaders, warm_code_identities
from ghsci.indicators import _input_fingerprint as indicators
from ghsci.loaders._ingestion import loader_code_version
from ghsci.testing.factories import make_project_config

caches = [
    loader_code_version,
    indicators._shared_core_hash,
    indicators._module_source_hash,
]
import_loaders()
assert warm_code_identities() > 100
before = [cache.cache_info().misses for cache in caches]
assert deployed_codes(make_project_config())
assert [cache.cache_info().misses for cache in caches] == before
"""
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_warm_up_stops_when_told() -> None:
    assert impact.warm_code_identities(lambda: True) == 0


def _app(tmp_path: Path) -> Any:
    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    data = tmp_path / "data"
    return create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "storage": {"data_dir": str(data), "uploads_dir": str(data / "up")},
                "cache": {"dir": str(tmp_path / "cache")},
                "lineage": {"file_path": str(tmp_path / "lineage")},
                "auth": {"sentinel_path": str(tmp_path / ".auth-enforced")},
            }
        )
    )


def test_the_api_answers_before_the_warm_up_ends_and_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, stopped = threading.Event(), threading.Event()

    def warm(stopping: Any) -> int:
        started.set()
        while not stopping():
            stopped.wait(0.01)
        stopped.set()
        return 0

    monkeypatch.setattr(impact, "warm_code_identities", warm)
    with TestClient(_app(tmp_path)) as client:
        assert started.wait(10)
        assert client.get("/api/v1/health").status_code == 200
        assert not stopped.is_set()
    assert stopped.is_set()


@pytest.mark.parametrize("step", ["import_loaders", "warm_code_identities"])
def test_a_failing_warm_up_does_not_stop_the_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    called = threading.Event()

    def fail(*_: Any) -> None:
        called.set()
        raise RuntimeError("no source")

    monkeypatch.setattr(impact, step, fail)
    with TestClient(_app(tmp_path)) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert called.wait(10)
