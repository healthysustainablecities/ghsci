"""``ghsci.colours``: one file of map colours for the web app and the report."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import ghsci.indicators.builtins  # noqa: F401 - registers the published metrics
from ghsci import colours
from ghsci.indicators._metric_labels import Topic
from ghsci.indicators.metrics import published_metrics
from ghsci.reports import classes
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


def test_the_densities_keep_the_scale_of_amounts() -> None:
    for key in (
        "neighbourhood_population_density",
        "neighbourhood_intersection_density",
        "population_density",
    ):
        assert colours.scale_of_metric(key, "walkability") == "amount"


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


def test_the_number_of_classes_is_the_file_s() -> None:
    assert colours.CLASSES == _FILE["classes"]
    n = _FILE["classes"]
    assert classes.equal_breaks((0, 100)) == pytest.approx(
        [100 * k / n for k in range(1, n)]
    )


_ANOTHER_COUNT = """
import re
import sys
import shapely
from ghsci import colours

count = int(sys.argv[1])
colours.CLASSES = count  # before the report reads it, as from the file
from ghsci.reports import figures

def drawn(name, values, by_areas=False):
    cells = [(shapely.box(i, 0, i + 1, 1), v) for i, v in enumerate(values)]
    report = figures.report_map(name, cells, None, by_areas=by_areas)
    kind = figures.map_kind(name, by_areas)
    bands = list(figures.colour_bar(kind, report).bands)
    assert set(bands) == set(re.findall('fill="(#[0-9a-f]{6})"', report.svg)), name
    return report, bands

for name, by_areas, scale in [
    ("public_transport", False, "access"),
    ("green_cover", False, "vegetation"),
    ("heat_vulnerability", True, "heat"),
    ("population_density", False, "amount"),
    ("population_density", True, "amount"),
]:
    report, bands = drawn(name, range(0, 101, 2), by_areas)
    assert len(report.breaks) == count - 1, name
    assert bands == colours.sample(scale, count), name

# Too few values for every class: the web picks from the ramp of all of them. 101 squares
# are their own percentiles, so no limit falls between two values.
squares, picked = {
    4: ([0] * 41 + [1] * 30 + [2] * 30, [0, 2, 3]),
    7: ([0] * 41 + [1] * 15 + [2] * 30 + [3] * 15, [0, 2, 4, 6]),
}[count]
report, bands = drawn("population_density", squares)
assert report.breaks == tuple(range(1, len(picked)))
assert bands == [colours.sample("amount", count)[at] for at in picked], "collapsed"

report, bands = drawn("heat_vulnerability", [1, 2, 3, 4, 5])
assert report.breaks == (1.5, 2.5, 3.5, 4.5)
assert bands == colours.sample("heat", 5), "heat by grid"
"""


@pytest.mark.parametrize("count", [4, 7])
def test_the_report_follows_the_number_of_classes(count: int) -> None:
    """In the web's colours. All but heat vulnerability by grid, a class for each value
    from 1 to 5. In a program of its own: the report's maps are set when it is
    imported."""
    done = subprocess.run(  # noqa: S603 - fixed program
        [sys.executable, "-c", _ANOTHER_COUNT, str(count)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
