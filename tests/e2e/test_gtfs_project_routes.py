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
        "default_hours": {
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


# --- Download on Add ------------------------------------------------------------


def _poll(client: TestClient, pid: str, download_id: str) -> dict[str, Any]:
    import time

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/projects/{pid}/gtfs/downloads/{download_id}")
        assert resp.status_code == 200, resp.text
        if resp.json()["state"] in ("ready", "failed"):
            return resp.json()
        time.sleep(0.05)
    raise AssertionError("the download never finished")


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Fetches answered by the bundled Las Palmas feed; the registry starts empty."""
    from ghsci.bundled_data import (
        LAS_PALMAS_GTFS_ZIP,
        bundled_data_locator,
        resolve_source_locator,
    )

    feed = Path(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))
    fetched: list[Any] = []

    def fetch(spec: Any, *_: Any, **__: Any) -> Path:
        fetched.append(spec)
        if isinstance(getattr(downloads_outcome, "value", None), Exception):
            raise downloads_outcome.value
        return feed

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fetch)
    monkeypatch.setattr(routes, "_DOWNLOADS", {})
    monkeypatch.setattr(routes, "_DOWNLOAD_OWNERS", {})
    downloads_outcome.value = None
    yield fetched
    routes.stop_downloads()


class _Outcome:
    value: Any = None


downloads_outcome = _Outcome()

LAS_PALMAS = [-15.47, 28.05, -15.40, 28.18]


def test_a_feed_is_downloaded_and_checked_in_the_background(
    client: TestClient, downloads: list[Any]
) -> None:
    pid = _project(
        client,
        region={"kind": "bounds", "bbox": LAS_PALMAS},
        target_year=2023,
    )
    body = {
        "provider": "mobilitydatabase",
        "feed_id": "mdb-2783",
        "dataset_id": "mdb-2783-202301010000",
    }
    resp = client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=body)
    assert resp.status_code == 202, resp.text
    download_id = resp.json()["id"]
    done = _poll(client, pid, download_id)
    assert done["state"] == "ready", done
    feed = done["feed"]
    assert feed["dataset_id"] == "mdb-2783-202301010000"
    assert len(feed["sha256"]) == 64
    # No timetable yet states days: the feed's own pick, the week of 1 May 2023.
    assert feed["date_range"] == ["20230501", "20230508"]
    assert 0 < feed["served_stops_in_area"] <= feed["stops_in_area"]
    # Starting it again is the same download.
    again = client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=body)
    assert again.json() == {"id": download_id}
    assert [s.dataset_id for s in downloads] == ["mdb-2783-202301010000"]


def test_a_failed_download_names_its_problem_and_can_be_tried_again(
    client: TestClient, downloads: list[Any]
) -> None:
    downloads_outcome.value = _gtfs_fetch.GtfsFeedChanged("changed")
    pid = _milan(client)
    body = {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads", json=body
    ).json()["id"]
    done = _poll(client, pid, download_id)
    assert (done["state"], done["problem"]) == ("failed", "gtfs_feed_changed")
    downloads_outcome.value = None
    client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=body)
    assert _poll(client, pid, download_id)["state"] == "ready"
    assert len(downloads) == 2


def test_a_download_is_seen_only_from_its_own_project(
    client: TestClient, downloads: list[Any]
) -> None:
    pid, other = _milan(client), _milan(client)
    body = {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads", json=body
    ).json()["id"]
    resp = client.get(f"/api/v1/projects/{other}/gtfs/downloads/{download_id}")
    assert resp.status_code == 404


def test_a_dataset_of_another_feed_is_refused(
    client: TestClient, downloads: list[Any]
) -> None:
    body = {
        "provider": "mobilitydatabase",
        "feed_id": "mdb-2666",
        "dataset_id": "mdb-1-202601010000",
    }
    resp = client.post(f"/api/v1/projects/{_milan(client)}/gtfs/downloads", json=body)
    assert resp.status_code == 422
    assert resp.json()["code"] == "gtfs_feed_unreadable"
    assert downloads == []


def test_downloads_are_rate_limited_per_user(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        routes,
        "_DOWNLOADS_PER_OWNER",
        RequestRateLimiter(max_requests=1, window_s=3600),
    )
    pid = _milan(client)
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    first = client.post(
        url, json={"provider": "mobilitydatabase", "feed_id": "mdb-2666"}
    )
    assert first.status_code == 202
    resp = client.post(url, json={"provider": "mobilitydatabase", "feed_id": "mdb-855"})
    assert resp.status_code == 429


def test_finished_downloads_are_forgotten_beyond_a_limit(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "_KEPT_DOWNLOADS", 2)
    pid = _milan(client)
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    ids = []
    for feed_id in ("mdb-1", "mdb-2", "mdb-3"):
        ids.append(
            client.post(
                url, json={"provider": "mobilitydatabase", "feed_id": feed_id}
            ).json()["id"]
        )
        _poll(client, pid, ids[-1])
    assert client.get(f"{url}/{ids[0]}").status_code == 404
    assert client.get(f"{url}/{ids[2]}").status_code == 200


def test_the_default_hours_are_the_methods(client: TestClient) -> None:
    """legacy_v4_16 measures legacy's 07:00-19:00; v1 has no default band, so the
    loader's weekday morning peak applies."""
    pid = _project(
        client,
        region={"kind": "bounds", "bbox": MILAN},
        methodology="v1",
    )
    body = client.get(f"/api/v1/projects/{pid}/gtfs/days").json()
    assert body["default_hours"] == {
        "start": "07:00:00",
        "end": "10:00:00",
        "days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
        "is_default": True,
    }
    assert body["hours"] == body["default_hours"]


# --- A pasted link ---------------------------------------------------------------


def test_a_link_that_is_not_plain_https_is_refused_at_once(
    client: TestClient, downloads: list[Any]
) -> None:
    body = {"provider": "url", "feed_id": "link-1", "url": "http://10.0.0.1/gtfs.zip"}
    resp = client.post(f"/api/v1/projects/{_milan(client)}/gtfs/downloads", json=body)
    assert resp.status_code == 422
    assert resp.json()["code"] == "gtfs_link_refused"
    assert downloads == []


def test_a_new_link_is_always_downloaded_and_a_pinned_one_may_come_from_the_cache(
    client: TestClient, downloads: list[Any]
) -> None:
    pid = _milan(client)
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    link = {
        "provider": "url",
        "feed_id": "link-1",
        "url": "https://feeds.example/g.zip",
    }
    first = client.post(url, json=link).json()["id"]
    _poll(client, pid, first)
    pinned = client.post(url, json={**link, "sha256": "a" * 64}).json()["id"]
    _poll(client, pid, pinned)
    assert [(s.url, s.force_refetch) for s in downloads] == [
        ("https://feeds.example/g.zip", True),
        ("https://feeds.example/g.zip", False),
    ]


def test_a_link_to_a_private_address_fails_with_its_code(
    client: TestClient, downloads: list[Any]
) -> None:
    downloads_outcome.value = PublicFetchRefused("private address")
    pid = _milan(client)
    link = {
        "provider": "url",
        "feed_id": "link-1",
        "url": "https://intranet.example/g.zip",
    }
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads", json=link
    ).json()["id"]
    done = _poll(client, pid, download_id)
    assert (done["state"], done["problem"]) == ("failed", "gtfs_link_refused")


def test_links_are_rate_limited_per_user(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        routes, "_LINKS_PER_OWNER", RequestRateLimiter(max_requests=1, window_s=3600)
    )
    pid = _milan(client)
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    for i, expected in ((1, 202), (2, 429)):
        link = {
            "provider": "url",
            "feed_id": f"link-{i}",
            "url": f"https://f.example/{i}.zip",
        }
        assert client.post(url, json=link).status_code == expected
