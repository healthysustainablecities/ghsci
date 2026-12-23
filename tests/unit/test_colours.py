"""``ghsci.colours``: one file of map colours for the web app and the report."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

import ghsci.indicators.builtins  # noqa: F401 - registers the published metrics
from ghsci import colours
from ghsci.indicators._metric_labels import Topic
from ghsci.indicators.metrics import published_metrics
from ghsci.spatial.layer_registry import LAYER_REGISTRY

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_FILE = json.loads((_ROOT / "src/ghsci/colours.json").read_text())
#: The web app's tests read it too: both languages take colours off a scale alike.
_SAMPLES = json.loads((_ROOT / "tests/fixtures/colour_samples.json").read_text())


@pytest.mark.parametrize("row", _SAMPLES, ids=lambda r: f"{r['scale']}-{r['n']}")
def test_samples_match_the_shared_table(row: dict[str, object]) -> None:
    assert colours.sample(row["scale"], row["n"]) == row["colours"]  # type: ignore[arg-type]


def test_the_shared_table_covers_every_scale() -> None:
    assert {(r["scale"], r["n"]) for r in _SAMPLES} == {
        (scale, n) for scale in _FILE["scales"] for n in (1, 4, 5, 9)
    }


def test_every_published_metric_has_a_scale() -> None:
    for metric in published_metrics():
        assert colours.scale_of_metric(metric.key, metric.topic) in _FILE["scales"]


def test_every_named_exception_exists() -> None:
    assert set(_FILE["metrics"]) <= {m.key for m in published_metrics()}
    assert set(_FILE["topics"]) == {str(t.value) for t in Topic}


def test_a_midpoint_scale_has_limits_around_zero() -> None:
    """Without them its middle colour would drift off 0, the average."""
    for metric in _FILE["metrics"].values():
        if metric["scale"] == "midpoint":
            low, high = metric["range"]
            assert low == -high


def test_an_unknown_topic_is_an_error() -> None:
    with pytest.raises(KeyError):
        colours.scale_of_metric("new_metric", "new_topic")


def test_every_raster_layer_has_a_scale() -> None:
    assert set(_FILE["layers"]) == {
        key for key, s in LAYER_REGISTRY.items() if s.transport_hint == "raster"
    }
    assert {colours.scale_of_layer(key) for key in _FILE["layers"]} <= set(
        _FILE["scales"]
    )


def test_the_study_area_is_the_layer_s_colour() -> None:
    assert LAYER_REGISTRY["region"].color == colours.STUDY_AREA


def test_the_file_ships_with_the_package() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    assert "colours.json" in project["tool"]["setuptools"]["package-data"]["ghsci"]
