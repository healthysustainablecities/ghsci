"""The verdict of a re-run, per indicator."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import pytest
from shapely.affinity import translate
from shapely.geometry import Point, box

from ghsci.api.snapshot_compare import compare_results

pytestmark = pytest.mark.unit

CELLS = [box(x, 0, x + 1, 1) for x in range(3)]
#: Two intersections at one place, as a real network has.
POINTS = [Point(0, 0), Point(5, 5), Point(5, 5)]


def _results(
    tmp_path: Path,
    cells: dict[str, list[float | None]],
    points: dict[str, list[float | None]] | None = None,
    *,
    flags: list[str] | None = None,
    shift: float = 0.0,
    order: tuple[int, ...] = (0, 1, 2),
    mode: str | None = "walk",
) -> dict[str, Path]:
    """The files of one run: its features get new ids, in any order."""
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    files: dict[str, Path] = {}

    def layer(name: str, shapes: list[Any]) -> list[str]:
        ids = [str(uuid4()) for _ in shapes]
        files[f"{name}.parquet"] = folder / f"{name}.parquet"
        gpd.GeoDataFrame(
            {"id": ids},
            geometry=[translate(g, shift) for g in shapes],
            crs="EPSG:4326",
        ).iloc[list(order)].to_parquet(files[f"{name}.parquet"])
        return ids

    cell_ids = layer("grid_cell", CELLS)
    files["indicator_results.parquet"] = folder / "indicator_results.parquet"
    rows = pd.DataFrame(
        [
            (cell_ids[i], slug, mode, value)
            for slug, values in cells.items()
            for i, value in enumerate(values)
        ],
        columns=["feature_id", "indicator_slug", "network_mode", "value_numeric"],
    )
    if flags is not None:
        rows["quality_flag"] = flags
    rows.to_parquet(files["indicator_results.parquet"])
    if points is not None:
        point_ids = layer("sample_point", POINTS)
        path = files["sample_point_results.parquet"] = folder / "points.parquet"
        pd.DataFrame(
            {"feature_id": point_ids, "grid_id": cell_ids}
            | {slug: pd.array(v, dtype="Float64") for slug, v in points.items()}
        ).iloc[list(order)].to_parquet(path)
    return files


def _verdicts(before: dict[str, Path], after: dict[str, Path]) -> dict[str, str]:
    return {row.slug: row.verdict for row in compare_results(before, after)}


def test_the_same_values_on_the_same_places_are_identical(tmp_path: Path) -> None:
    cells = {"pop": [1.0, None, 0.1 + 0.2]}
    points = {"sp_bar": [0.0, 1.0, 0.0]}
    before = _results(tmp_path, cells, points)
    # the two points at one place come back the other way round
    after = _results(tmp_path, cells, {"sp_bar": [0.0, 0.0, 1.0]}, order=(2, 0, 1))
    assert _verdicts(before, after) == {"pop": "identical", "sp_bar": "identical"}


def test_a_change_no_reader_would_see_is_within_tolerance(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [1000.0, 1.0, 2.0]})
    after = _results(tmp_path, {"pop": [1000.0 + 5e-4, 1.0, 2.0]}, shift=1e-10)
    (row,) = compare_results(before, after)
    assert row.verdict == "within_tolerance"
    assert (row.values, row.changed) == (3, 1)
    assert row.max_difference == pytest.approx(5e-4)


@pytest.mark.parametrize("now", [2.1, None])
def test_another_value_or_none_is_different(tmp_path: Path, now: float | None) -> None:
    before = _results(tmp_path, {"pop": [1.0, 2.0, 3.0]})
    (row,) = compare_results(before, _results(tmp_path, {"pop": [1.0, now, 3.0]}))
    assert (row.verdict, row.changed) == ("different", 1)
    assert row.max_difference == pytest.approx(0.0 if now is None else 0.1)


def test_a_value_where_there_was_none_is_different(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [1.0, None, 3.0]})
    after = _results(tmp_path, {"pop": [1.0, 2.0, 3.0]})
    assert _verdicts(before, after) == {"pop": "different"}


def test_places_that_moved_are_different(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [1.0, 1.0, 1.0]})
    after = _results(tmp_path, {"pop": [1.0, 1.0, 1.0]}, shift=1e-3)
    (row,) = compare_results(before, after)
    assert (row.verdict, row.changed) == ("different", 6)


def test_an_indicator_that_was_not_computed_is_missing(tmp_path: Path) -> None:
    before = _results(
        tmp_path, {"pop": [1.0] * 3, "heat": [2.0] * 3}, {"sp": [1.0] * 3}
    )
    after = _results(tmp_path, {"pop": [1.0] * 3, "new": [2.0] * 3})
    assert _verdicts(before, after) == {
        "heat": "missing",
        "pop": "identical",
        "sp": "missing",
    }


def test_an_indicator_without_a_travel_mode(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [1.0, 2.0, 3.0]}, mode=None)
    after = _results(tmp_path, {"pop": [1.0, 2.0, 3.0]}, mode=None)
    (row,) = compare_results(before, after)
    assert (row.network_mode, row.verdict) == (None, "identical")


@pytest.mark.parametrize("delta", [0.0, 1e-8])
def test_coverage_change_is_not_rounding(tmp_path: Path, delta: float) -> None:
    before = _results(tmp_path, {"pop": [1.0, 2.0, None]}, flags=["ok", "ok", "null"])
    after = _results(
        tmp_path,
        {"pop": [1.0, 2.0 + delta, None]},
        flags=["ok", "low_coverage", "null"],
        order=(2, 0, 1),
    )
    (row,) = compare_results(before, after)
    assert (row.verdict, row.changed) == ("different", 1)
    assert row.max_difference == pytest.approx(delta)


def test_absent_record_and_changed_flag_are_counted_separately(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [1.0, None]}, flags=["ok", "null"])
    after = _results(tmp_path, {"pop": [1.0]}, flags=["imputed"])
    (row,) = compare_results(before, after)
    assert (row.verdict, row.changed, row.max_difference) == ("different", 2, 0.0)


def test_equal_nulls_with_a_changed_flag_are_different(tmp_path: Path) -> None:
    before = _results(tmp_path, {"pop": [None]}, flags=["null"])
    after = _results(tmp_path, {"pop": [None]}, flags=["low_coverage"])
    (row,) = compare_results(before, after)
    assert (row.verdict, row.changed, row.max_difference) == ("different", 1, None)


def test_a_snapshot_without_flags_is_compared_on_the_values_it_saved(
    tmp_path: Path,
) -> None:
    before = _results(tmp_path, {"pop": [1.0, 2.0, None]})
    for value, verdict in [
        (2.0, "identical"),
        (2.0000001, "within_tolerance"),
        (3.0, "different"),
    ]:
        after = _results(
            tmp_path, {"pop": [1.0, value, None]}, flags=["ok", "ok", "null"]
        )
        assert _verdicts(before, after) == {"pop": verdict}


def test_flags_are_matched_by_place_not_dictionary_order(tmp_path: Path) -> None:
    cells = {"pop": [1.0, 2.0, 3.0]}
    flags = ["suspect", "low_coverage", "ok"]
    before = _results(tmp_path, cells, flags=flags)
    after = _results(
        tmp_path, {"pop": [1.0, 2.0000001, 3.0]}, flags=flags, order=(2, 0, 1)
    )
    path = after["indicator_results.parquet"]
    pd.read_parquet(path).iloc[::-1].to_parquet(path, index=False)
    assert _verdicts(before, after) == {"pop": "within_tolerance"}


def test_an_unrecognized_flag_is_not_silently_counted_as_equal(tmp_path: Path) -> None:
    saved = _results(tmp_path, {"pop": [1.0]}, flags=["unrecognized"])
    with pytest.raises(ValueError, match="quality flag"):
        compare_results(saved, saved)
