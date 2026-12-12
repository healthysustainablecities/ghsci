"""Every observation green writes on the synthetic scenes, pinned.

The reference for moving the composite into a layer loader: the loader is called
through ``s2.run_green`` only, so the pins stay as they are while what is behind that
call changes. ``GHSCI_WRITE_PINS=1`` writes the file.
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
        "clear_observations_median",
        "outcome",
    ),
}


def _run(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    index, params = CASES[case]
    upstreams = s2.green_setup(tmp_path, monkeypatch)["upstreams"]
    layer, green = s2.run_green_with_layer(tmp_path, upstreams, **params)
    # the composite is the layer's artifact; its folder is named as before
    got = s2.pinned(green, upstreams, layers=[layer])
    got["details"] = {
        k: got["details"][k] for k in DETAILS[index] if k in got["details"]
    }
    # the rasters only: a layer keeps a ``meta.json`` beside its own
    got["artifacts"] = [a for a in got["artifacts"] if ".tif:" in a]
    return json.loads(json.dumps(got))  # as the file gives it back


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
