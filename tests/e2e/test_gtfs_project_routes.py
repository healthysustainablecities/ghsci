"""Tier 5 — the settings page's timetable list and per-row checks.

Project-scoped GETs: the study area comes from the project's draft and the
feed from the catalogue, never from the request.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.routes import gtfs as routes
from ghsci.auth.ratelimit import RequestRateLimiter
from ghsci.loaders._download import PublicFetchRefused
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_check import QuickCheck
from ghsci.settings import DeploymentConfig
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.e2e

ROWS = _gtfs_fetch._catalogue(
    (Path(__file__).parents[1] / "fixtures/gtfs_catalogue_sample.csv").read_text()
)
MILAN = [9.041, 45.387, 9.278, 45.536]
CHECK = QuickCheck(
    version='"v1"',
    dataset_id=None,
    size_bytes=10,
    modes=[0, 1, 3],
    service={"start": "20260914", "end": "20261019"},
    stops_in_area=2,
    stops={"type": "FeatureCollection", "features": []},
    stops_crc=1,
    feed_info=None,
)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(_gtfs_fetch, "catalogue_rows", lambda **_: ROWS)
    with duckdb_backend(tmp_path) as backend, TestClient(create_app(backend)) as c:
        c.app.state.deployment = DeploymentConfig.model_validate(
            {"cache": {"dir": str(tmp_path / "cache")}}
        )
        yield c


def _project(client: TestClient, **draft: Any) -> str:
    pid = str(uuid4())
    body = {"name": "Milan", "codename": f"m{pid[:8]}", **draft}
    resp = client.put(f"/api/v1/projects/{pid}/draft?create_if_absent=true", json=body)
    assert resp.status_code == 200, resp.text
    return pid


def _milan(client: TestClient) -> str:
    return _project(
        client, region={"kind": "bounds", "bbox": MILAN}, country={"code": "IT"}
    )


def test_candidates_rank_the_city_operator_first(client: TestClient) -> None:
    resp = client.get(f"/api/v1/projects/{_milan(client)}/gtfs/candidates")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["feeds"][0]["feed_id"] == "mdb-2666"
    west, south, east, north = body["area_bbox"]
    # The buffered area, as the loader reads it: wider than the region itself.
    assert west < MILAN[0] and north > MILAN[3]


def test_a_project_without_a_study_area_is_told_to_set_one(client: TestClient) -> None:
    resp = client.get(f"/api/v1/projects/{_project(client)}/gtfs/candidates")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "gtfs_no_study_area"


def _checking(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )

    def fake(url: str, area: Any, **_: Any) -> QuickCheck:
        calls.append(url)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(routes, "quick_check", fake)
    return calls


def test_a_check_is_answered_once_then_from_the_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _checking(monkeypatch, CHECK)
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-2666"
    first, second = client.get(url), client.get(url)
    assert first.status_code == second.status_code == 200, first.text
    assert first.json() == second.json() == CHECK.model_dump(mode="json")
    assert calls == ["https://h/mdb-2666"]


def test_an_unknown_feed_is_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unknown(spec: Any, **_: Any) -> str:
        raise ValueError("no feed")

    monkeypatch.setattr(_gtfs_fetch, "download_url_for", unknown)
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-404"
    assert client.get(url).status_code == 404


def test_a_feed_that_cannot_be_read_is_a_coded_problem(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _checking(monkeypatch, PublicFetchRefused("no ranges"))
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-2666"
    resp = client.get(url)
    assert resp.status_code == 422
    assert resp.json()["code"] == "gtfs_feed_unreadable"
    assert "ranges" not in resp.text  # the reason stays in the logs


def test_when_every_check_slot_is_taken_the_client_is_asked_to_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _checking(monkeypatch, CHECK)
    pid = _milan(client)
    for _ in range(4):
        routes._CHECK_SLOTS.acquire()
    try:
        resp = client.get(f"/api/v1/projects/{pid}/gtfs/feeds/mobilitydatabase/mdb-855")
    finally:
        for _ in range(4):
            routes._CHECK_SLOTS.release()
    assert resp.status_code == 503
    assert resp.json()["code"] == "gtfs_busy"
    assert resp.headers["retry-after"] == "2"


def test_checks_are_rate_limited_per_user(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _checking(monkeypatch, CHECK)
    monkeypatch.setattr(
        routes, "_CHECKS_PER_OWNER", RequestRateLimiter(max_requests=1, window_s=600)
    )
    pid = _milan(client)
    base = f"/api/v1/projects/{pid}/gtfs/feeds/mobilitydatabase"
    assert client.get(f"{base}/mdb-855").status_code == 200
    resp = client.get(f"{base}/mdb-2666")
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) > 0


def test_a_feed_id_cannot_carry_a_path(client: TestClient) -> None:
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/..%2Fx"
    assert client.get(url).status_code in (404, 422)


# --- The days and hours --------------------------------------------------------


def _feed_zip(path: Path, start: str, end: str) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("trips.txt", "route_id,service_id,trip_id\nR,W,1\nR,W,2\n")
        zf.writestr(
            "calendar.txt",
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            f"start_date,end_date\nW,1,1,1,1,1,1,0,{start},{end}\n",
        )
    return path


def _entry(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "loader": "gtfs_loader",
        "preset": None,
        "metadata": {
            "title": "ATM",
            "attribution": "ATM",
            "license": "CC-BY-4.0",
            "citations": ["ATM"],
        },
        "params": params,
    }


def _milan_with(client: TestClient, *entries: dict[str, Any]) -> str:
    return _project(
        client,
        region={"kind": "bounds", "bbox": MILAN},
        country={"code": "IT"},
        target_year=2026,
        sources={"gtfs": [_entry(e) for e in entries]},
    )


def test_without_timetables_the_days_route_gives_the_default_hours(
    client: TestClient,
) -> None:
    resp = client.get(f"/api/v1/projects/{_milan(client)}/gtfs/days")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "hours": {
            "start": "07:00:00",
            "end": "19:00:00",
            "days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
            "is_default": True,
        },
        "pick": None,
    }


def test_the_days_are_picked_from_the_timetables_and_read_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    files = {
        "mdb-2666": _feed_zip(tmp_path / "atm.zip", "20260914", "20261019"),
        "mdb-855": _feed_zip(tmp_path / "trenord.zip", "20260727", "20261212"),
    }
    read: list[str] = []
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )

    def local(url: str) -> Any:
        read.append(url)
        return files[url.rsplit("/", 1)[1]].open("rb")

    monkeypatch.setattr(routes, "RangeFile", local)
    pid = _milan_with(
        client,
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}},
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-855"}},
    )
    first = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    second = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    body = first.json()
    assert body["hours"]["is_default"] is True
    # The week both run nearest 5 May 2026: the first of ATM's.
    assert body["pick"] == {
        "kind": "week",
        "shared": {
            "representative_date": "20260914",
            "date_range": ["20260914", "20260921"],
        },
        "per_feed": None,
    }
    assert sorted(read) == ["https://h/mdb-2666", "https://h/mdb-855"]


def test_a_saturday_window_picks_a_saturday(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    feed = _feed_zip(tmp_path / "atm.zip", "20260914", "20261019")
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )
    monkeypatch.setattr(routes, "RangeFile", lambda url: feed.open("rb"))
    pid = _milan_with(
        client,
        {
            "fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-2666"},
            "time_window": "saturday_daytime",
        },
    )
    body = client.get(f"/api/v1/projects/{pid}/gtfs/days").json()
    assert body["hours"]["days"] == ["saturday"]
    assert body["hours"]["is_default"] is False
    assert body["pick"]["shared"]["representative_date"] == "20260919"
