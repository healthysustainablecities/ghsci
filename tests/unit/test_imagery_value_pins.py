"""Every observation green and heat write on the synthetic scenes, pinned.

The reference for moving the composites into layer loaders: the loaders are called
through ``s2.run_green`` and ``s2.run_heat`` only, so the pins stay as they are while
what is behind those two calls changes. ``GHSCI_WRITE_PINS=1`` writes the file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

PINS = Path(__file__).resolve().parents[1] / "fixtures/imagery/value_pins.json"
CASES: dict[str, tuple[str, dict[str, Any]]] = {
    "green_reviewed": ("green", {}),
    "green_legacy_ee": ("green", {"method": "legacy_ee", "metric_crs": s2.CRS}),
    "heat": (
        "heat",
        {
            "season": "fixed",
            "season_start_month": 6,
            "scale_m": 200.0,
            "metric_crs": s2.CRS,
        },
    ),
}
DETAILS = {
    "green": (
        "method",
        "year",
        "scenes_found",
        "crs",
        "resolution_m",
        "scene_ids",
        "scenes_with_clear_pixels",
        "scenes_without_cloud_mask",
        "clear_observations_median",
        "outcome",
    ),
    "heat": (
        "hot_season",
        "landsat_scene_ids",
        "sentinel2_scene_ids",
        "sentinel2_scenes_with_clear_pixels",
    ),
}


def _run(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    index, params = CASES[case]
    if index == "green":
        upstreams = s2.green_setup(tmp_path, monkeypatch)["upstreams"]
        s2.legacy_bucket(monkeypatch)
        layer, green = s2.run_green_with_layer(tmp_path, upstreams, **params)
        # the composite is the layer's artifact; its folder is named as before
        got = s2.pinned(green, upstreams, layers=[layer])
    else:
        upstreams = s2.heat_setup(tmp_path, monkeypatch)["upstreams"]
        layers, heat = s2.run_heat_with_layers(tmp_path, upstreams, **params)
        got = s2.pinned(heat, upstreams, layers=layers.values())
    got["details"] = {
        k: got["details"][k] for k in DETAILS[index] if k in got["details"]
    }
    # the climate-zone clip is keyed on its map's address, here a temporary folder
    got["artifacts"] = [
        # the rasters only: a layer keeps a ``meta.json`` beside its own
        a
        for a in got["artifacts"]
        if ".tif:" in a and not a.startswith("lcz")
    ]
    text = json.dumps(got)
    if case == "green_legacy_ee":
        # this key holds the region in metres, whose last digits are the platform's:
        # pinned is that the observations name the folder the composite is kept in
        (folder,) = {a.split(":")[1] for a in got["artifacts"]}
        text = text.replace(folder, "composite-key")
    return json.loads(text)  # as the file gives it back


@pytest.mark.parametrize("case", list(CASES))
def test_values_are_the_pinned_ones(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = _run(case, tmp_path, monkeypatch)
    if os.environ.get("GHSCI_WRITE_PINS"):
        pins = json.loads(PINS.read_text()) if PINS.exists() else {}
        PINS.write_text(json.dumps(pins | {case: got}, indent=1, sort_keys=True) + "\n")
        pytest.skip("pins written")
    want = json.loads(PINS.read_text())[case]
    assert got["observations"].keys() == want["observations"].keys()
    for key, (value, *rest) in want["observations"].items():
        seen, *seen_rest = got["observations"][key]
        assert seen_rest == rest, key
        if isinstance(value, float):
            # not zero: the pins must hold on another platform's arithmetic too
            assert seen == pytest.approx(value, rel=1e-12, abs=1e-12), key
        else:
            assert seen == value, key
    assert got["retired"] == want["retired"]
    assert got["details"] == want["details"]
    assert got["artifacts"] == want["artifacts"]
