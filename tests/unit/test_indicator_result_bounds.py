"""Tier 2 — the declared-range gate in ``to_persisted_rows``.

``valid_min`` / ``valid_max`` are declared on every ``@indicator`` and written
to ``curated.indicator_definition``, but until this gate existed nothing ever
compared them against a computed value: a ``percent_0_100`` indicator could
emit 4,000 and the row was persisted as ``quality_flag='ok'``.

The gate flags rather than fails — a 45-indicator city run must not die because
one grid cell lands just outside a bound — so these tests pin *both* halves:
the flag is applied when it should be, and the run is never interrupted.

Specs come from the real registry rather than hand-built ``IndicatorSpec``
literals, so the tests exercise bounds the catalog actually declares.
"""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest

import ghsci.indicators.builtins  # noqa: F401  — registers the builtin specs
from ghsci.indicators import indicator_registry
from ghsci.indicators._result_writer import to_persisted_rows
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultRow
from ghsci.storage.ids import FeatureId, IndicatorResultSetId

pytestmark = pytest.mark.unit

# 0.0–100.0, numeric. Picked from the registry so the bounds under test are the
# ones the catalog ships, not a fixture's invention.
BOUNDED_SLUG = "pct_access_500m_convenience_score"
UNBOUNDED_SLUG = "pop_daily_living"


def _spec(slug: str) -> IndicatorSpec:
    return indicator_registry.get_spec(slug)


def _rows(*values: float | None) -> list[IndicatorResultRow]:
    return [
        IndicatorResultRow(
            feature_id=FeatureId(uuid4()),
            value=value,
            quality_flag="null" if value is None else "ok",
        )
        for value in values
    ]


def _persist(slug: str, *values: float | None) -> list[str]:
    """Flags of the persisted rows, in order."""
    persisted = to_persisted_rows(
        _spec(slug), IndicatorResultSetId(uuid4()), _rows(*values)
    )
    return [row.quality_flag for row in persisted]


def test_the_declared_bounds_are_the_ones_this_test_assumes() -> None:
    """Guard the fixtures: if the catalog re-declares either slug, the cases
    below would silently stop testing what they claim to."""
    bounded = _spec(BOUNDED_SLUG)
    assert (bounded.valid_min, bounded.valid_max) == (0.0, 100.0)
    unbounded = _spec(UNBOUNDED_SLUG)
    assert (unbounded.valid_min, unbounded.valid_max) == (None, None)


@pytest.mark.parametrize("value", [100.001, 150.0, 4000.0])
def test_a_value_above_valid_max_is_flagged_suspect(value: float) -> None:
    assert _persist(BOUNDED_SLUG, value) == ["suspect"]


@pytest.mark.parametrize("value", [-0.001, -1.0])
def test_a_value_below_valid_min_is_flagged_suspect(value: float) -> None:
    assert _persist(BOUNDED_SLUG, value) == ["suspect"]


@pytest.mark.parametrize("value", [0.0, 50.0, 100.0])
def test_a_value_inside_the_bounds_keeps_the_kernel_flag(value: float) -> None:
    """Bounds are INCLUSIVE. An exclusive reading would flag every indicator
    that legitimately saturates at 0% or 100%, which is most of them."""
    assert _persist(BOUNDED_SLUG, value) == ["ok"]


def test_an_indicator_declaring_no_bounds_is_never_flagged() -> None:
    assert _persist(UNBOUNDED_SLUG, -1e9, 0.0, 1e9) == ["ok", "ok", "ok"]


def test_a_null_row_is_untouched() -> None:
    """``value=None`` carries ``quality_flag='null'`` by IDL validator. There is
    nothing to compare, and overwriting the flag would break the
    value-column-union invariant the storage row asserts."""
    assert _persist(BOUNDED_SLUG, None) == ["null"]


def test_only_the_offending_rows_are_flagged() -> None:
    """The whole point of flagging over failing: one bad cell does not
    contaminate the other 30,000."""
    assert _persist(BOUNDED_SLUG, 50.0, 150.0, 75.0) == ["ok", "suspect", "ok"]


def test_out_of_bounds_rows_are_still_persisted_with_their_value() -> None:
    """Flag, don't drop. A discarded row would leave a hole no one can audit."""
    persisted = to_persisted_rows(
        _spec(BOUNDED_SLUG), IndicatorResultSetId(uuid4()), _rows(150.0)
    )
    assert [row.value_numeric for row in persisted] == [150.0]
    assert persisted[0].status == "ok"


def test_one_warning_per_indicator_run_not_per_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A systematically broken kernel would otherwise emit one line per grid
    cell and drown the log it is meant to alert."""
    with caplog.at_level(logging.WARNING, logger="ghsci.indicators._result_writer"):
        _persist(BOUNDED_SLUG, 150.0, 200.0, 250.0)

    records = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(records) == 1
    assert records[0].out_of_bounds_count == 3
    assert records[0].indicator_slug == BOUNDED_SLUG
    assert records[0].event == "indicator_values_out_of_bounds"


def test_no_warning_when_every_value_is_in_range(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="ghsci.indicators._result_writer"):
        _persist(BOUNDED_SLUG, 0.0, 50.0, 100.0)

    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []
