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
def test_country_code_is_parsed_from_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = json.dumps(
        [
            {
                "osm_type": "relation",
                "osm_id": 123,
                "display_name": "Torino, Piemonte, Italia",
                "address": {"country_code": "it"},
                "geojson": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [
                                [7.5, 45.0],
                                [7.8, 45.0],
                                [7.8, 45.2],
                                [7.5, 45.2],
                                [7.5, 45.0],
                            ]
                        ]
                    ],
                },
            }
        ]
    ).encode()
    _capture_get(monkeypatch, [_FakeResponse(content=body)])

    result = _geocoder().geocode("Turin")

    assert result.country_code == "IT"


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
def test_lookup_path_when_osm_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    single = json.dumps(
        [
            {
                "osm_type": "relation",
                "osm_id": 6543210,
                "display_name": "Pinned boundary",
                "geojson": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                },
            }
        ]
    ).encode()
    calls = _capture_get(monkeypatch, [_FakeResponse(content=single)])
    result = _geocoder().geocode("ignored", osm_type="relation", osm_id=6543210)

    assert calls[0]["url"] == "https://nominatim.example.org/lookup"
    assert calls[0]["params"]["osm_ids"] == "R6543210"
    assert result.osm_id == 6543210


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
def test_persistent_5xx_raises_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_get(
        monkeypatch,
        [_FakeResponse(status_code=503) for _ in range(4)],
    )
    with pytest.raises(GeocodingUnavailable, match="unreachable after"):
        _geocoder(max_retries=3).geocode("Las Palmas")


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
def test_cache_dedupes_identical_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    from cachelib import SimpleCache

    calls = _capture_get(
        monkeypatch, [_FakeResponse(content=_FIXTURE_BYTES)]
    )  # ONE response only
    geo = _geocoder(cache=SimpleCache())
    first = geo.geocode("Las Palmas", country_code="ES")
    second = geo.geocode("Las Palmas", country_code="ES")  # served from cache
    assert len(calls) == 1
    assert first.osm_id == second.osm_id == 6543210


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
