"""Legacy's layers through the app's runner, against legacy's own Earth Engine runs of
the reference cities: the season exactly, each cell within 1e-4 (spec §6.9), and a
rerun that reads nothing. The open route runs with ``GHSCI_NET_TESTS=1``; the Earth
Engine route also needs ``GHSCI_EE_TESTS=1``, set only on the owner's word."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.imagery import legacy_reference as lr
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
CASES = [
    pytest.param(city, method, marks=[_EE] if method == "legacy_ee" else [])
    for city in sorted(lr.reference_cities())
    for method in ("legacy_open", "legacy_ee")
]
#: One folder per case for the whole session: the rerun test reuses the first run.
_RUNS: dict[tuple[str, str], tuple[Path, legacy_runs.LayerRun]] = {}


def _run(city: str, method: str, tmp: pytest.TempPathFactory) -> Any:
    if (city, method) not in _RUNS:
        folder = tmp.mktemp(f"{city}-{method}")
        _RUNS[(city, method)] = (folder, legacy_runs.run_layers(city, method, folder))
    return _RUNS[(city, method)]


@pytest.mark.parametrize(("city", "method"), CASES)
def test_season_is_legacys(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _, run = _run(city, method, tmp_path_factory)
    assert legacy_runs.window(run) == lr.reference_cities()[city].hot_season


@pytest.mark.parametrize(("city", "method"), CASES)
def test_layers_match_legacy(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _, run = _run(city, method, tmp_path_factory)
    frame = legacy_runs.layer_values(run, city)
    for name in ("lst", "albedo", "ndvi", "ndbi"):
        ours, legacy = (
            frame[f"{name}_ours"].to_numpy(),
            frame[f"{name}_legacy"].to_numpy(),
        )
        both = np.isnan(ours) & np.isnan(legacy)
        close = np.abs(ours - legacy) <= 1e-4 * np.maximum(1.0, np.abs(legacy))
        bad = int((~(both | close)).sum())
        assert bad == 0, f"{city} {method} {name}: {bad} of {len(frame)} cells differ"


@pytest.mark.parametrize(("city", "method"), CASES)
def test_rerun_reuses(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder, _ = _run(city, method, tmp_path_factory)
    again = legacy_runs.run_layers(city, method, folder)
    assert all(again.reused.values()), again.reused
    assert sum(again.seconds.values()) <= 60
