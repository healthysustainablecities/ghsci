"""Legacy's layers through the app's runner, against legacy's own Earth Engine runs of
the reference cities: the season exactly; under ``legacy_ee`` each cell within 1e-4
(spec §6.9); under both routes the owner's pass values, and a rerun that reads
nothing. The open route runs with ``GHSCI_NET_TESTS=1``; the Earth
Engine route also needs ``GHSCI_EE_TESTS=1``, set only on the owner's word."""

from __future__ import annotations

import json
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
#: Under ``legacy_ee``, held to 1e-4 on legacy's cells (spec §6.9): every input but
#: population density, which the project reads from its own population layer, and the
#: two sub-indices it does not enter. ``legacy_open`` reads other sources: only the
#: owner's pass values judge it.
_EXACT = (
    "lst",
    "lsa",
    "ndvi",
    "ndbi",
    "lcz",
    "popv",
    "cdr",
    "shdi",
    "imr",
    "hei",
    "aci",
)
EE_CASES = [case for case in CASES if case.values[1] == "legacy_ee"]
#: Each composite band, as the parity rule names it.
_BANDS = {"lst": "lst", "albedo": "lsa", "ndvi": "ndvi", "ndbi": "ndbi"}


def _run(city: str, method: str, tmp: pytest.TempPathFactory) -> Any:
    """The whole chain, index included: the layer tests read its first four loaders."""
    if (city, method) not in _RUNS:
        folder = tmp.mktemp(f"{city}-{method}")
        _RUNS[(city, method)] = (folder, legacy_runs.run_heat(city, method, folder))
    return _RUNS[(city, method)]


@pytest.mark.parametrize(("city", "method"), CASES)
def test_season_is_legacys(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _, run = _run(city, method, tmp_path_factory)
    assert legacy_runs.window(run) == lr.reference_cities()[city].hot_season


@pytest.mark.parametrize(("city", "method"), EE_CASES)
def test_layers_match_legacy(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _, run = _run(city, method, tmp_path_factory)
    frame = legacy_runs.layer_values(run, city)
    for band, key in _BANDS.items():
        ours = frame[["key", f"{band}_ours"]].rename(columns={f"{band}_ours": key})
        found = lr.parity(city, ours, key)
        assert found["off"] == 0, f"{city} {method} {band}: {found}"


@pytest.mark.parametrize(("city", "method"), EE_CASES)
def test_index_matches_legacy(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder, run = _run(city, method, tmp_path_factory)
    legacy = legacy_runs.legacy_cells(run, folder)
    ours = lr.cells_frame(legacy.grids["cells"], legacy.index)
    off = {key: lr.parity(city, ours, key) for key in _EXACT}
    assert all(found["off"] == 0 for found in off.values()), f"{city} {method} {off}"


@pytest.mark.parametrize(("city", "method"), CASES)
def test_index_meets_pass_values(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The owner's pass values for the route (``heat_pass_values.json``)."""
    values = lr.pass_values(method)
    if not values:
        pytest.skip(f"no pass values for {method} in {lr.VALUES_FILE}")
    folder, run = _run(city, method, tmp_path_factory)
    failed = lr.judge(legacy_runs.index_outcomes(run, folder, city), values)
    print(f"\nJUDGED {city} {method} {sorted(values)}")
    assert failed == [], f"{city} {method}: {failed}"


@pytest.mark.parametrize(("city", "method"), CASES)
def test_index_under_the_protocol(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The study's protocol, recorded: the owner's pass values gate it in slice 4."""
    folder, run = _run(city, method, tmp_path_factory)
    outcomes = legacy_runs.index_outcomes(run, folder, city)
    decisions = {key: value["decision"] for key, value in outcomes.items()}
    print(f"\nPROTOCOL {city} {method} {json.dumps(decisions)}")
    assert outcomes


@pytest.mark.parametrize(("city", "method"), CASES)
def test_rerun_reuses(
    city: str, method: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder, _ = _run(city, method, tmp_path_factory)
    again = legacy_runs.run_heat(city, method, folder)
    assert all(again.reused.values()), again.reused
    assert sum(again.seconds.values()) <= 60


@_EE
def test_percentile_against_earth_engine() -> None:
    """``weighted_quantile`` against Earth Engine's weighted percentile on three fixed
    arrays: the difference is recorded (spec §6.9), not asserted."""
    import ee

    from ghsci.imagery import earth_engine_client
    from ghsci.imagery.legacy_heat_index import weighted_quantile

    earth_engine_client.connect()
    rng = np.random.default_rng(7)
    arrays = {
        "uniform": (np.linspace(0, 100, 101), np.ones(101)),
        "weighted": (rng.normal(50, 15, 500), rng.uniform(0.1, 1, 500)),
        "ties": (np.repeat([1.0, 2.0, 3.0, 4.0], 25), np.linspace(0.2, 1, 100)),
    }
    for name, (values, weights) in arrays.items():
        table = ee.FeatureCollection(
            [
                ee.Feature(None, {"v": float(v), "w": float(w)})
                for v, w in zip(values, weights, strict=True)
            ]
        )
        for q in (0.2, 0.4, 0.6, 0.8):
            theirs = earth_engine_client.info(
                table.reduceColumns(
                    ee.Reducer.percentile([q * 100]).setOutputs(["p"]),
                    ["v"],
                    ["w"],
                ).get("p")
            )
            ours = weighted_quantile(values, weights, q)
            print(f"\nPERCENTILE {name} q={q} ours={ours} ee={theirs}")
