from datetime import datetime, timedelta, timezone

from ghsci.api.utils.datetime_utils import as_aware_utc, to_naive_utc


def test_to_naive_utc_converts_aware_to_naive():
    aware = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    naive = to_naive_utc(aware)
    assert naive.tzinfo is None
    # Values equal in UTC
    assert naive == datetime(2025, 1, 1, 12, 0, 0)


def test_as_aware_utc_converts_naive_to_aware():
    naive = datetime(2025, 1, 1, 12, 0, 0)
    aware = as_aware_utc(naive)
    assert aware.tzinfo is not None
    assert aware.tzinfo == timezone.utc
    assert aware == datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
