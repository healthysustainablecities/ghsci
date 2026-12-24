"""Tier 2 — NominatimGeocoder adapter.

Exercises the custom httpx Nominatim adapter offline: request shape +
required headers, areal-result selection (Nominatim returns points for many
places), disambiguation, the ``/lookup`` pin path, retry/backoff on
``429``/``5xx``, and error mapping. ``httpx`` is monkeypatched — no network.

Parsing is validated against a committed, real-shaped Nominatim response
fixture (``tests/fixtures/nominatim_las_palmas.json``) whose first result is
a Point and whose second is the administrative MultiPolygon, so the
areal-selection logic is tested against real payload structure.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from ghsci.geocoding import GeocodingNotFound, GeocodingUnavailable
from ghsci.geocoding.nominatim import NominatimGeocoder

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/nominatim_las_palmas.json"
_FIXTURE_BYTES = _FIXTURE.read_bytes()


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        content: bytes = b"[]",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.content = content
        self.text = content.decode("utf-8", "replace")
        self.headers = headers or {}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make throttle + backoff instant so tests don't wait on real time."""
    import time

    monkeypatch.setattr(time, "sleep", lambda _s: None)


def _geocoder(**overrides: Any) -> NominatimGeocoder:
    kwargs: dict[str, Any] = {
        "endpoint": "https://nominatim.example.org",
        "user_agent": "ghsci-test/1 (+contact)",
        "min_interval_s": 0.0,
    }
    kwargs.update(overrides)
    return NominatimGeocoder(**kwargs)


def _capture_get(
    monkeypatch: pytest.MonkeyPatch, responses: list[_FakeResponse]
) -> list[dict[str, Any]]:
    """Patch ``httpx.get`` to pop canned responses; record each call."""
    calls: list[dict[str, Any]] = []
    queue = list(responses)

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        calls.append({"url": url, **kwargs})
        return queue.pop(0)

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


@pytest.mark.unit
def test_search_request_shape_and_areal_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    result = _geocoder().geocode("Las Palmas de Gran Canaria", country_code="ES")

    # Request shape: /search with the ToS-relevant params + UA header.
    assert calls[0]["url"] == "https://nominatim.example.org/search"
    params = calls[0]["params"]
    assert params["q"] == "Las Palmas de Gran Canaria"
    assert params["polygon_geojson"] == 1
    assert params["addressdetails"] == 1
    assert params["format"] == "jsonv2"
    assert params["limit"] == 10
    assert params["accept-language"] == "en"
    assert params["countrycodes"] == "es"
    assert calls[0]["headers"]["User-Agent"] == "ghsci-test/1 (+contact)"

    # The first fixture result is a Point; the adapter must skip it and
    # return the administrative MultiPolygon (the second result).
    assert result.geojson_geometry["type"] == "MultiPolygon"
    assert result.osm_type == "relation"
    assert result.osm_id == 6543210
    assert result.display_name.startswith("Las Palmas de Gran Canaria")
    assert result.raw_bytes == _FIXTURE_BYTES


@pytest.mark.unit
def test_reverse_country_code_uses_reverse_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = json.dumps({"address": {"country_code": "it"}}).encode()
    calls = _capture_get(monkeypatch, [_FakeResponse(content=body)])

    result = _geocoder().reverse_country_code(7.68, 45.07)

    assert result == "IT"
    assert calls[0]["url"] == "https://nominatim.example.org/reverse"
    assert calls[0]["params"]["addressdetails"] == 1
    assert calls[0]["params"]["zoom"] == 3


@pytest.mark.unit
def test_point_only_response_raises_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    point_only = json.dumps(
        [{"display_name": "A POI", "geojson": {"type": "Point", "coordinates": [0, 0]}}]
    ).encode()
    _capture_get(monkeypatch, [_FakeResponse(content=point_only)])
    with pytest.raises(GeocodingNotFound, match="none is an areal"):
        _geocoder().geocode("Some POI")


@pytest.mark.unit
def test_zero_results_raises_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_get(monkeypatch, [_FakeResponse(content=b"[]")])
    with pytest.raises(GeocodingNotFound, match="no match"):
        _geocoder().geocode("Nowhere at all")


@pytest.mark.unit
def test_which_result_out_of_range_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    with pytest.raises(GeocodingNotFound, match="out of range"):
        _geocoder().geocode("Las Palmas", which_result=9)


@pytest.mark.unit
def test_which_result_pointing_at_non_areal_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Result #1 in the fixture is the Point; selecting it explicitly fails.
    _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    with pytest.raises(GeocodingNotFound, match="not an areal boundary"):
        _geocoder().geocode("Las Palmas", which_result=1)


@pytest.mark.unit
def test_retry_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_get(
        monkeypatch,
        [
            _FakeResponse(status_code=429, headers={"retry-after": "0"}),
            _FakeResponse(status_code=503),
            _FakeResponse(content=_FIXTURE_BYTES),
        ],
    )
    result = _geocoder(max_retries=3).geocode("Las Palmas")
    assert len(calls) == 3  # two retries then success
    assert result.geojson_geometry["type"] == "MultiPolygon"


@pytest.mark.unit
def test_concurrent_requests_are_serialized(monkeypatch: pytest.MonkeyPatch) -> None:
    active = 0
    max_active = 0
    active_lock = threading.Lock()
    release = threading.Event()

    def fake_get(url: str, **_kwargs: Any) -> _FakeResponse:
        nonlocal active, max_active
        with active_lock:
            active += 1
            max_active = max(max_active, active)
        release.wait(timeout=1.0)
        with active_lock:
            active -= 1
        return _FakeResponse(content=_FIXTURE_BYTES)

    monkeypatch.setattr(httpx, "get", fake_get)
    geocoder = _geocoder()
    results: list[str] = []

    def run(query: str) -> None:
        results.append(geocoder.geocode(query).geojson_geometry["type"])

    threads = [threading.Thread(target=run, args=(q,)) for q in ("One", "Two")]
    for thread in threads:
        thread.start()
    release.set()
    for thread in threads:
        thread.join(timeout=2.0)

    assert sorted(results) == ["MultiPolygon", "MultiPolygon"]
    assert max_active == 1


@pytest.mark.unit
def test_client_4xx_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_get(
        monkeypatch,
        [_FakeResponse(status_code=400, content=b"bad request")],
    )
    with pytest.raises(GeocodingUnavailable, match="400"):
        _geocoder(max_retries=3).geocode("Las Palmas")
    assert len(calls) == 1  # no retry on a non-429 client error


@pytest.mark.unit
def test_transport_error_retries_then_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def always_fail(url: str, **kwargs: Any) -> _FakeResponse:
        raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx, "get", always_fail)
    with pytest.raises(GeocodingUnavailable, match="unreachable after"):
        _geocoder(max_retries=2).geocode("Las Palmas")


@pytest.mark.unit
def test_non_json_payload_raises_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_get(monkeypatch, [_FakeResponse(content=b"<html>nope</html>")])
    with pytest.raises(GeocodingUnavailable, match="non-JSON"):
        _geocoder().geocode("Las Palmas")


@pytest.mark.unit
def test_empty_user_agent_rejected() -> None:
    with pytest.raises(ValueError, match="User-Agent"):
        NominatimGeocoder(endpoint="https://x", user_agent="   ")


# ---- Result caching (Nominatim policy requires it) -----------------


@pytest.mark.unit
def test_cache_persists_across_instances(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reload/restart proof: a fresh geocoder over the same file cache dir
    returns the boundary with ZERO upstream calls."""
    from cachelib import FileSystemCache

    calls = _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    cache_dir = str(tmp_path / "geocoding")
    _geocoder(cache=FileSystemCache(cache_dir)).geocode("Turin", country_code="IT")
    assert len(calls) == 1

    # New geocoder, new FileSystemCache over the SAME dir — no httpx responses
    # queued, so any HTTP call would raise IndexError.
    revived = _geocoder(cache=FileSystemCache(cache_dir))
    result = revived.geocode("Turin", country_code="IT")
    assert len(calls) == 1  # still one — nothing new hit the network
    assert result.osm_id == 6543210


@pytest.mark.unit
def test_single_flight_collapses_concurrent_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N concurrent identical misses → exactly ONE upstream call (the 1 req/s
    policy would ban us on a stampede)."""
    from cachelib import SimpleCache

    calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_get(url: str, **_kwargs: Any) -> _FakeResponse:
        with calls_lock:
            calls.append(url)
        return _FakeResponse(content=_FIXTURE_BYTES)

    monkeypatch.setattr(httpx, "get", fake_get)
    geo = _geocoder(cache=SimpleCache())

    threads = [
        threading.Thread(target=lambda: geo.geocode("Turin", country_code="IT"))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)

    assert len(calls) == 1


@pytest.mark.unit
def test_cache_version_bump_invalidates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cachelib import FileSystemCache

    cache_dir = str(tmp_path / "geocoding")
    calls = _capture_get(
        monkeypatch,
        [_FakeResponse(content=_FIXTURE_BYTES), _FakeResponse(content=_FIXTURE_BYTES)],
    )
    _geocoder(cache=FileSystemCache(cache_dir), cache_version="v1").geocode("Turin")
    # Same query + same dir but a new schema version → old entry ignored.
    _geocoder(cache=FileSystemCache(cache_dir), cache_version="v2").geocode("Turin")
    assert len(calls) == 2


@pytest.mark.unit
def test_transient_error_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 503-then-success across two separate calls must NOT freeze the error
    — the second call returns the success."""
    from cachelib import SimpleCache

    cache = SimpleCache()
    _capture_get(monkeypatch, [_FakeResponse(status_code=503) for _ in range(4)])
    with pytest.raises(GeocodingUnavailable):
        _geocoder(cache=cache, max_retries=3).geocode("Turin")
    # Nothing cached → a later good response resolves.
    _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    result = _geocoder(cache=cache, max_retries=3).geocode("Turin")
    assert result.osm_id == 6543210


@pytest.mark.unit
def test_fail_open_when_cache_backend_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A faulting cache must degrade to the source, never break the request."""
    from ghsci.caching import _FailOpen

    class _Raising:
        def get(self, key: str) -> Any:
            raise OSError("disk on fire")

        def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
            raise OSError("disk on fire")

    calls = _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    geo = _geocoder(cache=_FailOpen(_Raising(), "geocoding"))
    result = geo.geocode("Turin")
    assert result.osm_id == 6543210
    assert len(calls) == 1


@pytest.mark.unit
def test_retry_after_floors_the_backoff_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Policy compliance: a server-named Retry-After must not be undercut by
    the exponential schedule (which would start at 1s here)."""
    import time

    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    _capture_get(
        monkeypatch,
        [
            _FakeResponse(status_code=429, headers={"retry-after": "7"}),
            _FakeResponse(content=_FIXTURE_BYTES),
        ],
    )

    _geocoder(max_retries=2).geocode("Las Palmas")

    assert slept == [7.0]


@pytest.mark.unit
def test_a_retry_after_longer_than_the_backoff_cap_fails_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The floor is not capped, and the request lock is held while it is slept:
    ``Retry-After: 3600`` would stop every geocoding request, and the run that
    resolves a place, for three hours."""
    import time

    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    calls = _capture_get(
        monkeypatch,
        [_FakeResponse(status_code=429, headers={"retry-after": "3600"})] * 4,
    )

    with pytest.raises(GeocodingUnavailable, match="3600 s"):
        _geocoder(max_retries=3).geocode("Las Palmas")

    assert len(calls) == 1
    assert max(slept, default=0.0) <= 1.0


class _DictCache:
    """Minimal ``Cache`` (get/set) so tests can see which keys were written."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def get(self, key: str) -> Any | None:
        return self.store.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool | None:
        self.store[key] = value
        return True


@pytest.mark.unit
def test_search_returns_areal_candidates_and_counts_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The picker needs both halves: what can be chosen, and how many matches
    were dropped for having no boundary — the second is the difference between
    "no such place" and "narrow the query"."""

    _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    found = _geocoder().search("Las Palmas de Gran Canaria", country_code="ES")

    # The fixture's first result is a Point (a place node), the second the
    # administrative MultiPolygon.
    assert found.filtered_out == 1
    assert len(found.candidates) == 1
    candidate = found.candidates[0]
    assert candidate.osm_type == "relation"
    assert candidate.osm_id == 6543210
    # `addresstype`, not `type`. Real Nominatim answers "administrative" in
    # `type` for BOTH the Las Palmas municipality and the province of the same
    # name; only `addresstype` tells them apart, which is the disambiguation the
    # picker row exists to show. The fixture carries both, and they differ.
    assert candidate.place_type == "city"
    assert candidate.geojson_geometry["type"] == "MultiPolygon"


@pytest.mark.unit
def test_filtered_out_counts_the_dropped_results_not_the_kept_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one payload that tells the two apart: several matches, none areal.
    That is the state the picker branches on — "N places matched but none has a
    boundary" rather than "no places match" — and with one-areal-one-point
    fixtures `len(results) - len(candidates)` and `len(candidates)` agree."""

    payload = json.dumps(
        [
            {
                "osm_type": "node",
                "osm_id": index,
                "addresstype": "suburb",
                "display_name": f"Main Street {index}",
                "geojson": {"type": "Point", "coordinates": [0.0, 0.0]},
            }
            for index in range(3)
        ]
    ).encode()
    _capture_get(monkeypatch, [_FakeResponse(content=payload)])
    found = _geocoder().search("main street")

    assert found.candidates == ()
    assert found.filtered_out == 3


@pytest.mark.unit
def test_search_returns_empty_rather_than_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unlike ``geocode``, a search that matches nothing is a RESULT. A picker
    calls this per keystroke; raising would make "still typing" an error."""

    _capture_get(monkeypatch, [_FakeResponse(content=b"[]")])
    found = _geocoder().search("qqqqqq")

    assert found.candidates == ()
    assert found.filtered_out == 0


@pytest.mark.unit
def test_search_simplifies_its_geometry_and_geocode_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The authoritative request must stay byte-identical: `geocode` and
    `search` share a cache namespace version, so a simplified boundary leaking
    into the geocode path would be unretirable."""

    calls = _capture_get(
        monkeypatch,
        [
            _FakeResponse(content=_FIXTURE_BYTES),
            _FakeResponse(content=_FIXTURE_BYTES),
        ],
    )
    geocoder = _geocoder()
    geocoder.search("Las Palmas", limit=5)
    geocoder.geocode("Las Palmas")

    assert calls[0]["params"]["polygon_threshold"] > 0
    assert calls[0]["params"]["limit"] == 5
    assert "polygon_threshold" not in calls[1]["params"]
    assert calls[1]["params"]["limit"] == 10


@pytest.mark.unit
def test_search_and_geocode_do_not_share_cache_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same query, different payloads (many simplified candidates vs one
    authoritative boundary) — one must never be served for the other."""

    calls = _capture_get(
        monkeypatch,
        [
            _FakeResponse(content=_FIXTURE_BYTES),
            _FakeResponse(content=_FIXTURE_BYTES),
        ],
    )
    cache = _DictCache()
    geocoder = _geocoder(cache=cache)

    geocoder.search("Las Palmas")
    geocoder.geocode("Las Palmas")
    assert len(calls) == 2  # neither answered from the other's entry

    prefixes = {key.split(":", 1)[0] for key in cache.store}
    assert prefixes == {"geocode_search", "geocode"}

    # Both are now warm: a repeat of either costs no request.
    geocoder.search("Las Palmas")
    geocoder.geocode("Las Palmas")
    assert len(calls) == 2


_PINNED_BYTES = json.dumps(
    [
        {
            "osm_type": "relation",
            "osm_id": 6543210,
            "display_name": "Las Palmas de Gran Canaria",
            "address": {"country_code": "es"},
            "geojson": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
            },
        }
    ]
).encode("utf-8")


@pytest.mark.unit
def test_pinned_lookup_ignores_a_stale_which_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A draft saved before pinning can still carry `which_result`. /lookup
    answers with exactly one row, so honouring the index would raise for a
    boundary we can resolve exactly — the pin IS the disambiguation."""

    calls = _capture_get(monkeypatch, [_FakeResponse(content=_PINNED_BYTES)])

    result = _geocoder().geocode(
        "Las Palmas", which_result=3, osm_type="relation", osm_id=6543210
    )

    assert calls[0]["url"] == "https://nominatim.example.org/lookup"
    assert calls[0]["params"]["osm_ids"] == "R6543210"
    assert result.osm_id == 6543210
    assert result.country_code == "ES"


@pytest.mark.unit
def test_pinned_cache_key_ignores_which_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Otherwise one boundary gets two cache entries and a legacy draft pays a
    second trip through the 1 req/s throttle for bytes we already hold."""

    calls = _capture_get(monkeypatch, [_FakeResponse(content=_PINNED_BYTES)])
    geocoder = _geocoder(cache=_DictCache())

    geocoder.geocode("x", which_result=2, osm_type="relation", osm_id=6543210)
    geocoder.geocode("x", which_result=None, osm_type="relation", osm_id=6543210)

    assert len(calls) == 1


@pytest.mark.unit
def test_search_sheds_instead_of_queueing_behind_the_throttle() -> None:
    """The request lock is held for >= the throttle interval. A keystroke-rate
    caller that waits on it is already superseded, and FastAPI will not cancel
    it on disconnect — so it sheds as an unavailable, not a queued second."""

    geocoder = _geocoder()
    geocoder._request_lock.acquire()
    try:
        with pytest.raises(GeocodingUnavailable):
            geocoder.search("Las Palmas")
    finally:
        geocoder._request_lock.release()


@pytest.mark.unit
def test_search_spends_one_short_attempt_while_it_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A search runs INSIDE the process-wide request lock, and `geocode()` and
    `reverse_country_code()` take that lock untimed. On the authoritative budget
    one keystroke answered `429 Retry-After: 300` would sleep 300 s three times
    before releasing — `retry_transient` treats `Retry-After` as a floor that
    `maximum_delay_seconds` deliberately does not cap — hanging the very resolve
    the picker is about to need. One attempt, short timeout: shed, do not queue."""

    calls = _capture_get(
        monkeypatch,
        [_FakeResponse(429, b"", {"retry-after": "300"}) for _ in range(4)],
    )
    with pytest.raises(GeocodingUnavailable):
        _geocoder().search("Las Palmas")

    assert len(calls) == 1
    assert calls[0]["timeout"] < 30.0


@pytest.mark.unit
def test_geocode_keeps_the_full_retry_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound above is for the keystroke path only. An authoritative resolve
    is worth retrying — it is one request the user is waiting on, not one of
    twenty they typed past."""

    calls = _capture_get(
        monkeypatch,
        [_FakeResponse(503, b"") for _ in range(4)],
    )
    with pytest.raises(GeocodingUnavailable, match="unreachable after"):
        _geocoder().geocode("Las Palmas")

    assert len(calls) == 4


@pytest.mark.unit
def test_a_cached_search_answers_without_taking_the_request_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-typing a query already in the cache must not shed. The bytes are held;
    waiting 0.5 s for a lock a resolve is holding, then answering 503, would make
    the picker fail hardest exactly when it has the answer."""

    geocoder = _geocoder(cache=_DictCache())
    _capture_get(monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)])
    warm = geocoder.search("Las Palmas de Gran Canaria")

    geocoder._request_lock.acquire()
    try:
        again = geocoder.search("Las Palmas de Gran Canaria")
    finally:
        geocoder._request_lock.release()

    assert again == warm


@pytest.mark.unit
def test_candidate_bbox_is_reordered_to_lon_lat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nominatim ships `[south, north, west, east]`; every other bbox in GHSCI
    is `(min_lon, min_lat, max_lon, max_lat)`."""

    body = json.dumps(
        [
            {
                "osm_type": "relation",
                "osm_id": 1,
                "display_name": "Somewhere",
                "boundingbox": ["28.0", "28.2", "-15.5", "-15.3"],
                "addresstype": "city",
                "address": {"country_code": "es"},
                "geojson": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
                },
            }
        ]
    ).encode("utf-8")
    _capture_get(monkeypatch, [_FakeResponse(content=body)])

    candidate = _geocoder().search("Somewhere").candidates[0]

    assert candidate.bbox == (-15.5, 28.0, -15.3, 28.2)
    assert candidate.place_type == "city"
    assert candidate.country_code == "ES"


# ---- locate_address: one address, never cached, never logged -----------------

_ADDRESS = "Calle Mayor de Triana 50"
_HIT = json.dumps(
    [{"lat": "28.1", "lon": "-15.4", "display_name": "Triana 50, Las Palmas"}]
).encode()


class _ExplodingCache:
    def get(self, key: str) -> Any:
        raise AssertionError("an address must never be looked up in the cache")

    def set(self, key: str, value: Any, timeout: int | None = None) -> None:
        raise AssertionError("an address must never be written to the cache")


@pytest.mark.unit
def test_locate_address_bypasses_cache_and_sends_bounded_viewbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture_get(monkeypatch, [_FakeResponse(content=_HIT)])
    found = _geocoder(cache=_ExplodingCache()).locate_address(
        _ADDRESS, viewbox=(-15.5, 28.0, -15.3, 28.2)
    )

    assert found is not None
    assert (found.lon, found.lat, found.label) == (-15.4, 28.1, "Triana 50, Las Palmas")
    assert calls[0]["url"] == "https://nominatim.example.org/search"
    params = calls[0]["params"]
    assert params["q"] == _ADDRESS
    assert (params["format"], params["limit"], params["bounded"]) == ("jsonv2", 1, 1)
    assert params["viewbox"] == "-15.5,28.0,-15.3,28.2"
    assert calls[0]["headers"]["User-Agent"] == "ghsci-test/1 (+contact)"


@pytest.mark.unit
def test_locate_address_without_a_hit_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_get(monkeypatch, [_FakeResponse(content=b"[]")])
    assert _geocoder().locate_address(_ADDRESS, viewbox=(0, 0, 1, 1)) is None


@pytest.mark.unit
def test_locate_address_is_one_attempt_and_sheds_when_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture_get(monkeypatch, [_FakeResponse(status_code=503)] * 4)
    with pytest.raises(GeocodingUnavailable):
        _geocoder().locate_address(_ADDRESS, viewbox=(0, 0, 1, 1))
    assert len(calls) == 1

    geocoder = _geocoder()
    geocoder._request_lock.acquire()
    monkeypatch.setattr("ghsci.geocoding.nominatim._ADDRESS_LOCK_TIMEOUT_S", 0.01)
    with pytest.raises(GeocodingUnavailable):
        geocoder.locate_address(_ADDRESS, viewbox=(0, 0, 1, 1))


@pytest.mark.unit
def test_locate_address_waits_its_turn_longer_than_a_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """People asking in the same second are all answered, at one request a second."""
    _capture_get(monkeypatch, [_FakeResponse(content=_HIT)])
    monkeypatch.setattr("ghsci.geocoding.nominatim._SEARCH_LOCK_TIMEOUT_S", 0.01)
    geocoder = _geocoder()
    geocoder._request_lock.acquire()
    threading.Timer(0.1, geocoder._request_lock.release).start()
    assert geocoder.locate_address(_ADDRESS, viewbox=(0, 0, 1, 1)) is not None


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome",
    [
        _FakeResponse(content=_HIT),
        _FakeResponse(status_code=400, content=f"bad q={_ADDRESS}".encode()),
        _FakeResponse(status_code=500, content=_ADDRESS.encode()),
        _FakeResponse(content=f"not json {_ADDRESS}".encode()),
        httpx.ConnectError(f"cannot reach for {_ADDRESS}"),
    ],
    ids=["hit", "4xx-echo", "5xx", "non-json", "connect-error"],
)
def test_locate_address_keeps_the_address_out_of_logs_and_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: Any,
) -> None:
    def fake_get(url: str, **kwargs: Any) -> Any:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(httpx, "get", fake_get)
    caplog.set_level("DEBUG")
    try:
        _geocoder().locate_address(_ADDRESS, viewbox=(0, 0, 1, 1))
    except GeocodingUnavailable as exc:
        import traceback

        shown = "".join(traceback.format_exception(exc))
        assert "Triana" not in shown
        assert exc.__cause__ is None and exc.__suppress_context__
    assert "Triana" not in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(
    "hit",
    [
        {"lat": "28.1", "lon": "-15.4"},
        {"lat": "north", "lon": "-15.4", "display_name": "x"},
        {"lat": "28.1", "display_name": "x"},
        {"lat": "28.1", "lon": "-15.4", "display_name": None},
    ],
)
def test_locate_address_malformed_hit_is_unavailable_not_not_found(
    monkeypatch: pytest.MonkeyPatch, hit: dict[str, Any]
) -> None:
    _capture_get(monkeypatch, [_FakeResponse(content=json.dumps([hit]).encode())])
    with pytest.raises(GeocodingUnavailable) as raised:
        _geocoder().locate_address(_ADDRESS, viewbox=(0, 0, 1, 1))
    assert raised.value.__cause__ is None
