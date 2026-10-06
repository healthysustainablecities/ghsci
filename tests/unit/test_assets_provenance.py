"""What the Data page shows about a population source.

Three facts, each of which was wrong after a source switch or a fetch:

* the assets of the run that most recently SUCCEEDED for a source, not simply the
  newest asset rows: a run is one logical input and is reused when it recurs, so
  after A -> B -> A the data are A's although B's assets are the newest;
* the dataset the run actually read, for every grid method (the citation of a
  fishnet run used to be the preset's default);
* the vintage that was fetched, which is not the year the project asked for.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.routes.assets import _certification, _current_rows, _vintage

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


def _asset(source: Any, run: Any, uri: str) -> Any:
    return SimpleNamespace(source_id=source, ingestion_run_id=run, storage_uri=uri)


def _run(minutes: int, status: str = "succeeded") -> Any:
    return SimpleNamespace(
        status=status,
        started_at=NOW + timedelta(minutes=minutes),
        completed_at=NOW + timedelta(minutes=minutes, seconds=30),
    )


def test_after_a_return_to_an_earlier_input_its_assets_are_the_current_ones() -> None:
    source, run_a, run_b = uuid4(), uuid4(), uuid4()
    # B ran later, so its assets are the newest rows (the list is newest-first)...
    rows = [_asset(source, run_b, "b.tif"), _asset(source, run_a, "a.tif")]
    # ...then A recurred and was re-confirmed: it completed most recently.
    runs = {run_a: _run(minutes=20), run_b: _run(minutes=10)}

    assert [r.storage_uri for r in _current_rows(rows, runs)] == ["a.tif"]


def test_the_newest_run_wins_in_the_ordinary_case_and_history_is_dropped() -> None:
    source, old, new = uuid4(), uuid4(), uuid4()
    rows = [_asset(source, new, "new.tif"), _asset(source, old, "old.tif")]
    runs = {old: _run(minutes=1), new: _run(minutes=9)}

    assert [r.storage_uri for r in _current_rows(rows, runs)] == ["new.tif"]


def test_a_failed_run_never_replaces_the_current_assets() -> None:
    source, good, bad = uuid4(), uuid4(), uuid4()
    rows = [_asset(source, bad, "half.tif"), _asset(source, good, "good.tif")]
    runs = {good: _run(minutes=1), bad: _run(minutes=9, status="failed")}

    assert [r.storage_uri for r in _current_rows(rows, runs)] == ["good.tif"]


def test_sources_are_judged_independently_and_unattributed_rows_are_deduped() -> None:
    s1, s2, r1, r2 = uuid4(), uuid4(), uuid4(), uuid4()
    rows = [
        _asset(s1, r1, "pop.tif"),
        _asset(s2, r2, "osm.pbf"),
        _asset(None, None, "stray.bin"),
        _asset(None, None, "stray.bin"),
    ]
    runs = {r1: _run(1), r2: _run(2)}

    assert [r.storage_uri for r in _current_rows(rows, runs)] == [
        "pop.tif",
        "osm.pbf",
        "stray.bin",
    ]


def test_the_citation_is_the_dataset_the_run_read_whatever_the_grid_method() -> None:
    unadj = _certification(
        {"population_source": {"dataset_id": "worldpop_unadj_2000_2020"}}
    )
    assert unadj["release"] == "2000-2020"
    assert "UN-adjusted" in unadj["title"]

    canonical = {
        "allocation_manifest": {"certification": {"title": "From the manifest"}}
    }
    assert _certification(canonical) == {"title": "From the manifest"}


@pytest.mark.parametrize(
    "details",
    [{}, {"population_source": {}}, {"population_source": {"dataset_id": "no-such"}}],
)
def test_a_run_that_names_no_known_dataset_has_no_certification(
    details: dict[str, Any],
) -> None:
    assert _certification(details) == {}


def test_the_vintage_is_what_was_fetched_with_what_differs_from_the_request() -> None:
    vintage = _vintage(
        {
            "population_source": {
                "dataset_id": "ghsl_ghs_pop_r2023a",
                "fetch": {
                    "provider": "ghsl",
                    "variant": None,
                    "year": 2025,
                    "requested_year": 2026,
                    "release": "R2023A",
                    "projection": True,
                },
                "warnings": ["the project's target year is 2026; ..."],
            }
        }
    )

    assert vintage is not None
    assert (vintage.year, vintage.requested_year, vintage.projection) == (
        2025,
        2026,
        True,
    )
    assert vintage.release == "R2023A"
    assert vintage.warnings == ["the project's target year is 2026; ..."]


def test_an_uploaded_raster_has_no_vintage() -> None:
    assert _vintage({"population_source": {"dataset_id": "ghs_pop_2023a"}}) is None
    assert _vintage({}) is None
