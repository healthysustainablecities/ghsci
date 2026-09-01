from __future__ import annotations

import pytest

from ghsci.orchestration.network_rollout import select_network_backend
from ghsci.settings import DeploymentConfig

pytestmark = pytest.mark.unit


def test_configured_mode_respects_the_project() -> None:
    assert (
        select_network_backend(configured="columnar_v1", mode="configured")
        == "columnar_v1"
    )


def test_force_modes_override_the_project() -> None:
    assert (
        select_network_backend(configured="columnar_v1", mode="legacy_osmnx_xml")
        == "legacy_osmnx_xml"
    )
    assert (
        select_network_backend(configured="legacy_osmnx_xml", mode="columnar_v1")
        == "columnar_v1"
    )


def test_retired_canary_keys_are_dropped_not_fatal() -> None:
    """A .env still carrying the finished rollout's knobs must load."""
    config = DeploymentConfig.model_validate(
        {
            "executor": {
                "network_backend_canary_percent": 25,
                "network_backend_canary_salt": "old-release",
            }
        }
    )
    assert config.executor.network_backend_rollout_mode == "configured"
