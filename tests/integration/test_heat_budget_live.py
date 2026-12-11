"""Heat's time budget (spec §6.8): Turin, empty caches, through the app's runner, then
a rerun that reuses every step. The open route runs with ``GHSCI_NET_TESTS=1``; the
Earth Engine route also needs ``GHSCI_EE_TESTS=1``, set only on the owner's word."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

import pytest

from ghsci.testing import legacy_runs

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="reads the satellite archives; set GHSCI_NET_TESTS=1 to run",
    ),
]

_EE = pytest.mark.skipif(
    not os.environ.get("GHSCI_EE_TESTS"),
    reason="runs on Earth Engine; set GHSCI_EE_TESTS=1 (owner's word only)",
)
#: Seconds for a first run on empty caches (spec §6.8); a rerun gets 60.
FIRST_RUN_S = {"legacy_open": 600.0, "legacy_ee": 120.0}
RERUN_S = 60.0


def _turin() -> legacy_runs.Place:
    from shapely.geometry import shape

    from ghsci.geocoding.provider import region_geocoder_from_deployment

    found = region_geocoder_from_deployment().geocode("Torino, Italy")
    return legacy_runs.Place("turin", shape(found.geojson_geometry), "EPSG:32632", 2025)


@pytest.mark.parametrize(
    "method", ["legacy_open", pytest.param("legacy_ee", marks=_EE)]
)
def test_turin_within_budget(
    method: Literal["legacy_open", "legacy_ee"], tmp_path: Path
) -> None:
    turin = _turin()
    first = legacy_runs.run_heat(turin, method, tmp_path)
    again = legacy_runs.run_heat(turin, method, tmp_path)
    print(f"\nBUDGET {method} first {json.dumps(first.seconds)}")
    print(f"BUDGET {method} rerun {json.dumps(again.seconds)}")
    assert sum(first.seconds.values()) <= FIRST_RUN_S[method], first.seconds
    assert all(again.reused.values()), again.reused
    assert sum(again.seconds.values()) <= RERUN_S, again.seconds
