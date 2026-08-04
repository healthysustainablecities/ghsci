"""The two bits of `scripts/beta_report.py` that can be silently wrong.

Row counts and error codes come straight from the repositories; the formatting
and the quantile pick are the only places this script can lie without failing.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from scripts.beta_report import _duration_s, _quantiles, _table


def test_empty_table_says_none_rather_than_rendering_a_header() -> None:
    # A header with no rows reads as "measured, found nothing"; `_none_` reads as
    # "nothing to measure". They are different findings in a beta report.
    assert _table(["Phase", "n"], []) == "_none_\n"


def test_table_right_aligns_the_trailing_numeric_columns() -> None:
    rendered = _table(["Phase", "n"], [["data_preparation", "4"]], align_right=1)
    assert rendered.splitlines()[1] == "| --- | ---: |"


def test_quantiles_are_empty_dashes_not_zero_when_nothing_completed() -> None:
    # Zero would read as "instant", which is the opposite of "never finished".
    assert _quantiles([]) == ("—", "—")


def test_p90_of_a_short_sample_is_the_slowest_observation() -> None:
    assert _quantiles([10.0, 20.0, 30.0, 400.0]) == ("25", "400")


def test_duration_is_none_while_a_phase_is_still_running() -> None:
    started = datetime(2026, 8, 4, 10, 0, 0)
    assert _duration_s(started, None) is None
    assert _duration_s(started, started + timedelta(seconds=90)) == 90.0
