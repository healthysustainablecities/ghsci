"""Tier 4 (network-gated) — the legacy heat replica's index, against the parity
study's protocol in the seven reference cities (design of 2026-11-13, proof 3).

**Asserted: the arithmetic.** ``ghsci.imagery.legacy_heat_index`` is a port of the
study's ``lf_guhvi_x.py``. In the three cities where the study kept its lattice layers
(``LFU/layers_lat.npz``), the port run on the study's own layers gives the study's
ranges, scores, sub-indices, index, quintiles and classes. Any difference means the
port is wrong.

**Reported: the protocol.** The whole replica, run by the app's runner under
``legacy_open`` (``ghsci.testing.legacy_runs.run_heat``: its imagery, climate zones,
deprivation, land share, and population from the project's own layer), against legacy's
cells
(``<city>_R-A.gpkg``), with the study's frozen statistics and margins
(``compare_all_x.py``, ``class5_membership.py``). One line per city, ``PROOF3``, and
beside it the study's own replica without an account (arm ``LF``): a ``WORSE`` line for
each outcome where this code ranks below it. A second run in three cities takes the
study's population inputs instead, ``PROOF3-STUDY-POPULATION``: an outcome that is
worse with the project's layer and not with the study's is population's.

The decisions are the record (``METHODOLOGY_DECISIONS.md``), not a gate: the test
asserts the arithmetic and that every city produced an index.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.imagery import legacy_reference as lr
from ghsci.imagery.ee_emulation import Layer
from ghsci.imagery.legacy_heat_index import INPUTS, SUB_INDICES, Index, index
from ghsci.testing import legacy_runs
from tests.integration import _legacy_heat_live as live

pytestmark = live.gates(
    "a hot season of Landsat and Sentinel-2 scenes, the climate zone map and "
    "population files for seven cities"
)

#: The cities whose lattice layers the study kept.
KEPT = ("lp", "olo", "wlg")
#: A folder to write each city's cells to (``<city>_cells.csv``).
OUT = os.environ.get("GHSCI_PROOF3_OUT", "")
RANK = {"FAIL": 0, "INCONCLUSIVE": 1, "PASS": 2}
POPULATION_INPUTS = ("popd", "popv", "cdr")

Replica = Callable[[str], dict[str, Any]]


def _studys_layers(city: str, found: dict[str, Any]) -> dict[str, Any]:
    """The study's own layers for a city of ``KEPT`` (arm ``LFU``): per input its
    cells from ``cells.csv`` and its lattice from ``layers_lat.npz``, the land share,
    and the density's range, which the study took apart from the lattice."""
    cells, lattice = found["grids"]["cells"], found["grids"]["lattice"]
    frame, log = live.study(city, ("LFU",))  # type: ignore[misc]
    kept = np.load(live.root() / "open-arm" / city / "LFU" / "layers_lat.npz")
    np.testing.assert_allclose(lattice.x, kept["LX"], atol=1e-9)
    np.testing.assert_allclose(lattice.y, kept["LY"], atol=1e-9)
    rows, cols = live.at(cells, frame)

    def on_cells(column: str, fill: float = np.nan) -> np.ndarray:
        out = np.full(cells.x.shape, fill)
        out[rows, cols] = frame[column].to_numpy(float)
        return out

    # the lattice layers are kept transformed
    back = {"lsa": lambda v: 1 - v, "ndvi": lambda v: -v}
    listed = np.isfinite(on_cells("land"))
    layers: dict[str, dict[str, Layer]] = {}
    for item in INPUTS:
        raw, score = on_cells(f"{item.key}_raw"), on_cells(f"{item.key}_norm")
        # the study wrote no mask: a score means the mask was above 0, and where
        # nobody is 0 a missing score means a mask above 0 on a missing value
        mask = (
            (np.isfinite(raw) | (np.isnan(score) & listed))
            if item.nobody_is_zero
            else (np.isfinite(raw) & np.isfinite(score))
        )
        layers[item.key] = {
            "cells": (raw, mask.astype(float)),
            "lattice": (
                back.get(item.key, lambda v: v)(kept[f"{item.key}_v"]),
                kept[f"{item.key}_m"],
            ),
        }
    return {
        "layers": layers,
        "land": on_cells("land", 100.0),
        "ranges": {"popd": tuple(log["minmax"]["popd"])},
        "frame": frame,
        "log": log,
        "at": (rows, cols),
    }


@pytest.mark.parametrize("city", KEPT)
def test_the_arithmetic_is_the_studys(city: str) -> None:
    found = live.city_setup(city)
    theirs = _studys_layers(city, found)
    ours = index(
        theirs["layers"],
        found["grids"],
        found["region"],
        found["buffer"],
        theirs["land"],
        ranges=theirs["ranges"],
    )
    frame, log, where = theirs["frame"], theirs["log"], theirs["at"]
    for key, expected in log["minmax"].items():
        assert ours.ranges[key] == pytest.approx(tuple(expected), abs=1e-9), key
    assert ours.quintiles == pytest.approx(tuple(log["quintiles"]), abs=1e-9)
    columns = {f"{i.key}_norm": ours.scores[i.key] for i in INPUTS} | {
        key: ours.cells[key] for key in (*SUB_INDICES, "guhvi", "guhvi_class")
    }
    for column, values in columns.items():
        np.testing.assert_allclose(
            values[where],
            frame[column].to_numpy(float),
            atol=1e-6,
            rtol=0,
            equal_nan=True,
            err_msg=f"{city} {column}",
        )
    print(f"\nARITHMETIC {city}: {len(frame)} cells, {len(columns)} columns equal")


# --- the whole replica -----------------------------------------------------------------


@pytest.fixture(scope="module")
def replica(tmp_path_factory: pytest.TempPathFactory) -> Replica:
    """Per city, once: the app's run of legacy's index (``legacy_open``) and what it
    computed on legacy's two grids."""
    cities: dict[str, dict[str, Any]] = {}

    def build(city: str) -> dict[str, Any]:
        if city in cities:
            return cities[city]
        folder = tmp_path_factory.mktemp(city)
        heat = legacy_runs.run_heat(city, "legacy_open", folder)
        run = legacy_runs.legacy_cells(heat, folder)
        details = getattr(heat.results["urban_heat"].batch, "details_json", {}) or {}
        cities[city] = live.city_setup(city) | {
            "grids": run.grids,
            "region": run.region_m,
            "buffer": run.buffer_m,
            "layers": run.layers,
            "land": run.land,
            "index": run.index,
            "scenes": details.get("scene_ids", {}),
            "seconds": heat.seconds,
        }
        return cities[city]

    return build


def _studys_decisions(city: str, arm: str) -> dict[str, str]:
    """The study's own decisions for one of its arms, per outcome."""
    folder = live.root() / "open-arm" / city
    for name in ("results_x.json", "results.json"):
        if (folder / name).is_file():
            cells = json.loads((folder / name).read_text()).get("L2d_cells", {})
            if arm in cells:
                found = {k: v["decision"] for k, v in cells[arm].items()}
                membership = json.loads(
                    (folder / "class5_membership.json").read_text()
                ).get(arm)
                if membership:
                    found["class5_membership"] = membership["decision"]
                return found
    return {}


def _report(tag: str, city: str, outcomes: dict[str, Any]) -> dict[str, str]:
    decisions = {key: value["decision"] for key, value in outcomes.items()}
    figures = {
        "decisions": decisions,
        "guhvi": {k: outcomes["guhvi"][k] for k in ("n", "bias", "ccc", "rmse")},
        "guhvi_class": {
            k: outcomes["guhvi_class"][k] for k in ("n", "kw", "exact", "within1")
        },
        "class5_membership": outcomes["class5_membership"],
    }
    print(f"\n{tag} {city} {json.dumps(figures, default=float)}")
    return decisions


@pytest.mark.parametrize("city", live.CITIES)
def test_the_replica_against_legacy_under_the_protocol(
    city: str, replica: Replica
) -> None:
    found = replica(city)
    result: Index = found["index"]
    decisions = _report(
        "PROOF3", city, lr.compare_heat(city, found["grids"]["cells"], result)
    )
    counts = {k: len(v) for k, v in found["scenes"].items()}
    print(
        f"SCENES {city} {json.dumps(counts)} "
        f"seconds={json.dumps(found['seconds'])} "
        f"ranges={json.dumps(result.ranges)} quintiles={result.quintiles}"
    )
    for arm in ("LF", "LFU", "LFXU"):
        theirs = _studys_decisions(city, arm)
        if not theirs:
            continue
        print(f"STUDY {city} {arm} {json.dumps(theirs)}")
        if arm != "LF":
            continue
        for outcome, mine in decisions.items():
            bar = theirs.get(outcome)
            if bar in RANK and mine in RANK and RANK[mine] < RANK[bar]:
                print(f"WORSE {city} {outcome} ours={mine} LF={bar}")
    if OUT:
        # for the city figures, which need the study's legacy databases
        frame = lr.cells_frame(found["grids"]["cells"], result)
        cells = found["grids"]["cells"]
        touching = np.isfinite(result.cells["land"])
        frame["cx"], frame["cy"] = cells.x[touching], cells.y[touching]
        frame.drop(columns="key").to_csv(Path(OUT) / f"{city}_cells.csv", index=False)
    assert np.isfinite(result.cells["guhvi"]).any()
    assert result.quintiles is not None


@pytest.mark.parametrize("city", KEPT)
def test_what_the_projects_population_costs_is_reported(
    city: str, replica: Replica
) -> None:
    """The same replica with the study's three population inputs in place of the
    project's: what is left is not population's."""
    found = replica(city)
    theirs = _studys_layers(city, found)
    layers = found["layers"] | {key: theirs["layers"][key] for key in POPULATION_INPUTS}
    result = index(
        layers,
        found["grids"],
        found["region"],
        found["buffer"],
        found["land"],
        ranges=theirs["ranges"],
    )
    _report(
        "PROOF3-STUDY-POPULATION",
        city,
        lr.compare_heat(city, found["grids"]["cells"], result),
    )
    assert np.isfinite(result.cells["guhvi"]).any()
