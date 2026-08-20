"""Three guards, each written against a failure that actually happened on
2026-08-18 during the nine-city sweep.

They are grouped because they are one story: a project database left mid-write
by a hard kill poisoned its spatial index, which wedged a worker for two hours
in native code; and, unrelatedly but in the same run, a border-crossing AOI
resolved to a 32 GB continental extract for a 12 km² city.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import shapely.geometry

from ghsci.loaders.builtins.osm import (
    _MAX_EXTRACT_AOI_RATIO,
    _bbox_area_km2,
    _refuse_extract_that_dwarfs_the_aoi,
)
from ghsci.orchestration.worker_runner import _HEARTBEAT_STALE_S, WorkerHandle

# The DuckDB half of this story — that an InternalException invalidates the
# database rather than returning a connection whose next statement deadlocks —
# is tested in ``tests/unit/storage/test_threadsafe_connection.py``, the file
# architecture permits to import duckdb (03_STORAGE_ABSTRACTION.md).

pytestmark = [pytest.mark.unit]

# Andorra la Vella's buffered AOI, and the two extracts the resolver weighs:
# the cached 469 km² Andorra file (rejected — the buffer crosses into Spain and
# France) and `europe`, the smallest that strictly covers it.
ANDORRA_AOI = shapely.geometry.box(1.45, 42.47, 1.60, 42.56)
EUROPE = shapely.geometry.box(-31.3, 34.0, 69.1, 81.9)
ALPS = shapely.geometry.box(4.0, 43.2, 17.2, 49.1)
RUSSIA = shapely.geometry.box(19.6, 41.2, 180.0, 82.1)


def _extract(name: str, geometry):
    return SimpleNamespace(id=name, geometry=geometry)


def test_a_continental_extract_for_a_city_is_refused() -> None:
    with pytest.raises(ValueError) as caught:
        _refuse_extract_that_dwarfs_the_aoi(
            _extract("geofabrik_europe", EUROPE), ANDORRA_AOI
        )

    message = str(caught.value)
    assert "geofabrik_europe" in message
    # The remedy has to be in the message: this fires deep inside a loader.
    assert "pinning a specific PBF" in message


# Scope — that only the SUBSTITUTED extract is size-checked, never a provider
# pick that already covers — is pinned by
# ``test_osm_loader.py::test_resolve_auto_extract_trusts_a_pick_that_covers``,
# which drives the real ``_resolve_auto_extract`` with a covering stub.


def test_a_regional_extract_is_still_accepted() -> None:
    """Vaduz resolves to `alps` and takes 332 s. The cap must not touch it."""
    _refuse_extract_that_dwarfs_the_aoi(_extract("geofabrik_alps", ALPS), ANDORRA_AOI)


def test_a_genuinely_large_aoi_may_have_a_large_extract() -> None:
    """The cap is a ratio AND a ceiling, so analysing a whole country still
    resolves — otherwise this guard would break the legitimate case to fix the
    absurd one."""
    _refuse_extract_that_dwarfs_the_aoi(_extract("geofabrik_russia", RUSSIA), RUSSIA)


def test_the_ratio_is_what_separates_the_two_cases() -> None:
    """Guards the constant itself: alps/Vaduz and europe/Andorra must land on
    opposite sides, or the cap is arbitrary."""
    aoi = _bbox_area_km2(ANDORRA_AOI)

    assert _bbox_area_km2(ALPS) / aoi < _MAX_EXTRACT_AOI_RATIO
    assert _MAX_EXTRACT_AOI_RATIO < _bbox_area_km2(EUROPE) / aoi


def test_the_guard_never_loads_the_provider_index(monkeypatch) -> None:
    """``_resolve_auto_extract`` deliberately avoids the index when the
    provider's own pick already covers the AOI; a guard that consults it would
    cost every project that download."""

    def _boom(source):
        raise AssertionError("index consulted by the size guard")

    monkeypatch.setattr("quackosm.osm_extracts._get_index_for_sources", _boom)

    _refuse_extract_that_dwarfs_the_aoi(_extract("geofabrik_alps", ALPS), ANDORRA_AOI)


def _handle(**overrides) -> WorkerHandle:
    handle = WorkerHandle.__new__(WorkerHandle)
    handle._resource_lock = threading.Lock()
    for name, value in overrides.items():
        setattr(handle, name, value)
    return handle


def test_silence_is_measured_from_spawn_before_the_first_heartbeat() -> None:
    """The wedge happened 0.3 s in, before any beat. Measuring only from
    ``last_heartbeat_at`` would leave it undetectable — which is the state that
    cost 7200 s."""
    handle = _handle(
        _started_at=datetime.now(UTC) - timedelta(seconds=_HEARTBEAT_STALE_S + 30),
        last_heartbeat_at=None,
    )

    assert handle._heartbeat_silence_s() > _HEARTBEAT_STALE_S


def test_a_beating_worker_is_never_stale() -> None:
    handle = _handle(
        _started_at=datetime.now(UTC) - timedelta(hours=3),
        last_heartbeat_at=datetime.now(UTC),
    )

    assert handle._heartbeat_silence_s() < 1.0


def test_a_handle_with_no_timing_at_all_reports_nothing() -> None:
    """``None`` means "cannot judge", and the monitor must not kill on it."""
    assert _handle()._heartbeat_silence_s() is None
