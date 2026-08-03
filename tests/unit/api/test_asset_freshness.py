"""Tier 2 — the Data page's freshness verdict.

``05_DATA_PIPELINE.md`` "Source registration checklist" nominates
``expected_update_frequency`` + ``last_known_upstream_version`` as the inputs
that "drive the UI freshness indicator". This is that rule, isolated: a pure
function over a ``DataSourceRow``, so every cadence can be exercised without a
DB or a browser.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ghsci.api.routes.assets import _freshness
from ghsci.storage.ids import DataSourceId
from ghsci.storage.interfaces.source_catalog import DataSourceRow, UpdateFrequency

_NOW = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


def _source(
    *,
    frequency: UpdateFrequency | None = None,
    upstream: str | None = None,
    last_known: str | None = None,
) -> DataSourceRow:
    return DataSourceRow(
        id=DataSourceId("11111111-1111-1111-1111-111111111111"),
        slot_name="population",
        provider="worldpop",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        title="WorldPop",
        attribution="© WorldPop",
        license="CC-BY-4.0",
        upstream_version=upstream,
        last_known_upstream_version=last_known,
        expected_update_frequency=frequency,
        created_at=_NOW,
    )


@pytest.mark.parametrize(
    ("frequency", "age_days", "expected"),
    [
        # Fresh within cadence.
        ("continuous", 0, "current"),
        ("daily", 1, "current"),
        ("weekly", 7, "current"),
        ("monthly", 31, "current"),
        ("annual", 366, "current"),
        # Past cadence.
        ("continuous", 2, "due"),
        ("daily", 2, "due"),
        ("weekly", 8, "due"),
        ("monthly", 32, "due"),
        ("annual", 367, "due"),
        # `static` is never late, however old the copy is.
        ("static", 0, "current"),
        ("static", 10_000, "current"),
        # `irregular` has no cadence to be late against — saying "due" would be
        # inventing a deadline the publisher never declared.
        ("irregular", 0, "unknown"),
        ("irregular", 10_000, "unknown"),
    ],
)
def test_cadence_vs_age(
    frequency: UpdateFrequency, age_days: int, expected: str
) -> None:
    retrieved = _NOW - timedelta(days=age_days)
    assert _freshness(_source(frequency=frequency), retrieved, now=_NOW) == expected


def test_no_declared_cadence_is_unknown() -> None:
    assert _freshness(_source(frequency=None), _NOW, now=_NOW) == "unknown"


def test_changed_upstream_outranks_a_fresh_copy() -> None:
    """A weekly source fetched today is still stale if the publisher moved on."""
    source = _source(frequency="weekly", upstream="v1", last_known="v2")
    assert _freshness(source, _NOW, now=_NOW) == "upstream_changed"


def test_changed_upstream_outranks_static_and_irregular() -> None:
    for frequency in ("static", "irregular", None):
        source = _source(frequency=frequency, upstream="v1", last_known="v2")
        assert _freshness(source, _NOW, now=_NOW) == "upstream_changed"


def test_matching_versions_fall_through_to_the_cadence_rule() -> None:
    source = _source(frequency="weekly", upstream="v1", last_known="v1")
    assert _freshness(source, _NOW - timedelta(days=8), now=_NOW) == "due"
    assert _freshness(source, _NOW, now=_NOW) == "current"


def test_one_sided_version_markers_do_not_trigger_upstream_changed() -> None:
    """``last_known`` alone means nothing has been compared yet, not a change."""
    only_upstream = _source(frequency="static", upstream="v1", last_known=None)
    only_last_known = _source(frequency="static", upstream=None, last_known="v2")
    assert _freshness(only_upstream, _NOW, now=_NOW) == "current"
    assert _freshness(only_last_known, _NOW, now=_NOW) == "current"


def test_naive_timestamps_are_read_as_utc() -> None:
    """DuckDB can hand back a naive datetime; comparing it raw would raise."""
    naive = (_NOW - timedelta(days=8)).replace(tzinfo=None)
    assert _freshness(_source(frequency="weekly"), naive, now=_NOW) == "due"
