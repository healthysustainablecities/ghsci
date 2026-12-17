"""Tier 2 — a stop's headway counted the way legacy GHSCI counts it (``headway_model="legacy"``).

Legacy does not look at the gap between departures: per stop, direction, mode and service date
it counts the departures in ``[start, end)`` (as text), takes ``round(window_minutes / n)``,
averages the dates and keeps the lowest direction and mode (``_gtfs_utils.get_hlc_stop_frequency``).
The golden file holds what legacy's own function returned (global-indicators @ 08f9614e, see
its ``provenance``) for small feeds that each pin one rule and for the Las Palmas feed ghsci
bundles; these tests replay them.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest
import shapely.geometry as sg

from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._gtfs_legacy_headway import legacy_stop_stats
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams

pytestmark = pytest.mark.unit

GOLDEN = json.loads(
    (
        Path(__file__).parent.parent / "fixtures" / "gtfs_legacy_headway_golden.json"
    ).read_text()
)
CASES = {c["name"]: c for c in GOLDEN["cases"]}
SYNTHETIC = [name for name, c in CASES.items() if "tables" in c]
BUNDLED = (
    Path(__file__).parents[2]
    / "src/ghsci/loaders/data/las_palmas_gtfs_guaguas_20230222.zip"
)


def _feed(case: dict[str, Any]) -> SimpleNamespace:
    tables = {
        k: (pd.DataFrame(v) if v is not None else None)
        for k, v in case["tables"].items()
    }
    return SimpleNamespace(**tables)


def _stats(case: dict[str, Any], **override: Any) -> dict[str, float]:
    kwargs: dict[str, Any] = {
        "dates": case["dates"],
        "time_start": case["window"][0],
        "time_end": case["window"][1],
        "split_directions": True,
    }
    kwargs.update(override)
    stats = legacy_stop_stats(_feed(case), **kwargs)
    return {
        str(s): float(h)
        for s, h in zip(stats["stop_id"], stats["mean_headway"], strict=True)
    }


# ---------------------------------------------------------------------------
# Legacy's own function, replayed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", SYNTHETIC)
def test_every_small_feed_gets_what_legacys_function_gave(name: str) -> None:
    got = _stats(CASES[name])
    expected = CASES[name]["expected"]
    assert sorted(got) == sorted(expected)
    for stop, headway in expected.items():
        # whole minutes are exact; a frequency average is a quotient of sums, equal to numpy's to the last bits
        assert got[stop] == pytest.approx(headway, rel=1e-12, abs=0), (name, stop)


@pytest.mark.pipeline
def test_the_bundled_las_palmas_feed_through_the_loader_gets_what_legacys_function_gave() -> (
    None
):
    case = CASES["las_palmas_2023_feed"]
    assert case["expected"]

    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(BUNDLED)],
        representative_date="20230405",
        date_range=tuple(case["date_range"]),  # type: ignore[arg-type]
        time_window={"start": case["window"][0], "end": case["window"][1]},  # type: ignore[arg-type]
        headway_model="legacy",
    )
    records = GtfsLoader()._compute_one_feed(  # noqa: SLF001
        feed_path=BUNDLED, params=params, region_polygon=sg.box(-16, 27, -15, 29)
    )
    legacy = {r.raw_stop_id: r.headway_min for r in records}
    assert sorted(legacy) == sorted(case["expected"])
    assert all(legacy[s] == h for s, h in case["expected"].items())


# ---------------------------------------------------------------------------
# Pooled directions (every other rule is one of the golden cases above)
# ---------------------------------------------------------------------------


def test_a_trip_with_no_direction_is_a_direction_of_its_own_and_directions_can_be_pooled() -> (
    None
):
    case = CASES["directions_min_and_missing_direction"]
    split = _stats(case)
    assert set(split) == {"D1", "D2", "D3", "D4"}
    pooled = _stats(case, split_directions=False)
    # D1: ten departures one way and two the other. Split: min(round(720/10), round(720/2)) = 72;
    # pooled: round(720 / 12) = 60.
    assert split["D1"] == 72.0
    assert pooled["D1"] == 60.0
    # D4: two departures in direction 0 and four with no direction. They are two groups
    # (-1 is not 0): min(round(720/2), round(720/4)) = 180; pooled: round(720 / 6) = 120.
    assert split["D4"] == 180.0
    assert pooled["D4"] == 120.0


# ---------------------------------------------------------------------------
# The loader: a route type with no mode, the parameter, the methodology
# ---------------------------------------------------------------------------


def _zip_feed(case: dict[str, Any]) -> bytes:
    tables = {k: v for k, v in case["tables"].items() if v is not None}
    stop_ids = sorted({row["stop_id"] for row in tables["stop_times"]})
    tables["stops"] = [
        {
            "stop_id": s,
            "stop_name": s,
            "stop_lat": 28.10 + 0.001 * i,
            "stop_lon": -15.43,
        }
        for i, s in enumerate(stop_ids)
    ]
    tables["agency"] = [
        {
            "agency_id": "A",
            "agency_name": "A",
            "agency_url": "http://a",
            "agency_timezone": "Atlantic/Canary",
        }
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, rows in tables.items():
            z.writestr(f"{name}.txt", pd.DataFrame(rows).to_csv(index=False))
    return buffer.getvalue()


def test_the_loader_counts_only_the_standard_route_types_under_the_legacy_model(
    tmp_path: Path,
) -> None:
    case = CASES["modes_taken_apart"]
    path = tmp_path / "modes.zip"
    path.write_bytes(_zip_feed(case))

    def stops(**extra: Any) -> set[str]:
        params = GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(path)],
            representative_date="20250507",
            date_range=tuple(case["date_range"]),  # type: ignore[arg-type]
            time_window={"start": "07:00:00", "end": "19:00:00"},  # type: ignore[arg-type]
            **extra,
        )
        records = GtfsLoader()._compute_one_feed(  # noqa: SLF001
            feed_path=path, params=params, region_polygon=sg.box(-16, 27, -15, 29)
        )
        return {r.raw_stop_id for r in records}

    assert "M3" in stops()
    assert "M3" not in stops(headway_model="legacy")
    # ...and a route type the project lists itself is respected
    assert stops(headway_model="legacy", route_types=[0]) == {"M1"}


def test_the_loader_pools_the_directions_when_the_project_asks_to(
    tmp_path: Path,
) -> None:
    case = CASES["directions_min_and_missing_direction"]
    path = tmp_path / "directions.zip"
    path.write_bytes(_zip_feed(case))

    def headway(**extra: Any) -> float | None:
        params = GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(path)],
            representative_date="20250507",
            date_range=tuple(case["date_range"]),  # type: ignore[arg-type]
            time_window={"start": "07:00:00", "end": "19:00:00"},  # type: ignore[arg-type]
            headway_model="legacy",
            **extra,
        )
        records = GtfsLoader()._compute_one_feed(  # noqa: SLF001
            feed_path=path, params=params, region_polygon=sg.box(-16, 27, -15, 29)
        )
        return {r.raw_stop_id: r.headway_min for r in records}["D1"]

    assert (
        headway() == 72.0
    )  # ten departures one way, two the other: the lower direction
    assert headway(legacy_no_direction_split=True) == 60.0  # pooled: twelve


def test_the_parameter_is_left_out_of_the_dump_while_it_is_the_default() -> None:
    plain = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["a.zip"],
        representative_date="20250507",
    )
    assert "headway_model" not in plain.model_dump()
    ruled = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["a.zip"],
        representative_date="20250507",
        headway_model="legacy",
    )
    assert ruled.model_dump(mode="json")["headway_model"] == "legacy"
    assert GtfsLoaderParams.model_validate(ruled.model_dump(mode="json")) == ruled


def test_only_legacy_v4_16_asks_for_legacys_headways() -> None:
    assert {
        v: resolve_methodology(v).gtfs_headway_model
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": "gtfs_kit", "v1": "gtfs_kit", "legacy_v4_16": "legacy"}
