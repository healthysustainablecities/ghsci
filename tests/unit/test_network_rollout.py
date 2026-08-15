from __future__ import annotations

import pytest

from ghsci.orchestration.network_rollout import select_network_backend

pytestmark = pytest.mark.unit


def test_explicit_modes_and_configured_mode() -> None:
    common = {"project_id": "rome", "canary_percent": 50, "salt": "release-1"}
    assert (
        select_network_backend(configured="columnar_v1", mode="configured", **common)
        == "columnar_v1"
    )
    assert (
        select_network_backend(
            configured="columnar_v1", mode="legacy_osmnx_xml", **common
        )
        == "legacy_osmnx_xml"
    )


def test_canary_boundaries_and_assignment_are_stable() -> None:
    kwargs = {
        "project_id": "same-project",
        "configured": "legacy_osmnx_xml",
        "mode": "canary",
        "salt": "release-1",
    }
    assert select_network_backend(canary_percent=0, **kwargs) == "legacy_osmnx_xml"
    assert select_network_backend(canary_percent=100, **kwargs) == "columnar_v1"
    first = select_network_backend(canary_percent=37, **kwargs)
    assert select_network_backend(canary_percent=37, **kwargs) == first
