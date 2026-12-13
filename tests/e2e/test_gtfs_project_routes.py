"""Tier 5 — the settings page's timetable list and per-row checks.

Project-scoped GETs: the study area comes from the project's draft and the
feed from the catalogue, never from the request.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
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
from tests._support.workflow_plane import make_control_plane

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
    with (
        duckdb_backend(tmp_path) as backend,
        TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        ) as c,
    ):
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
    first = client.get(f"{base}/mdb-855")
    assert first.status_code == 200
    # The fields say so before the refusal does (draft-ietf-httpapi-ratelimit-headers).
    assert first.headers["ratelimit-policy"] == '"gtfs-checks";q=1;w=600'
    assert first.headers["ratelimit"].startswith('"gtfs-checks";r=0;t=')
    resp = client.get(f"{base}/mdb-2666")
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) > 0
    assert resp.headers["ratelimit"].startswith('"gtfs-checks";r=0;t=')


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


def _milan_with(client: TestClient, *entries: dict[str, Any], **draft: Any) -> str:
    return _project(
        client,
        region={"kind": "bounds", "bbox": MILAN},
        country={"code": "IT"},
        target_year=2026,
        sources={"gtfs": [_entry(e) for e in entries]},
        **draft,
    )


def test_without_timetables_the_days_route_gives_the_default_hours(
    client: TestClient,
) -> None:
    # Legacy GHSCI 4.16's twelve hours, stated: no longer the default (ADR 0021).
    pid = _project(
        client,
        region={"kind": "bounds", "bbox": MILAN},
        country={"code": "IT"},
        methodology="legacy_v4_16",
        aggregation={"method": "legacy_grid"},
    )
    resp = client.get(f"/api/v1/projects/{pid}/gtfs/days")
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

    def local(url: str, **_: Any) -> Any:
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
    monkeypatch.setattr(routes, "RangeFile", lambda url, **_: feed.open("rb"))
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

    def fetch(spec: Any, *_: Any, **kwargs: Any) -> Path:
        fetched.append(spec)
        downloads_outcome.kwargs.append(kwargs)
        if isinstance(getattr(downloads_outcome, "value", None), Exception):
            raise downloads_outcome.value
        return feed

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fetch)
    monkeypatch.setattr(routes, "_DOWNLOADS", {})
    monkeypatch.setattr(routes, "_DOWNLOAD_OWNERS", {})
    downloads_outcome.value = None
    downloads_outcome.kwargs = []
    yield fetched
    routes.stop_downloads()


class _Outcome:
    value: Any = None
    kwargs: list[dict[str, Any]] = []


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
    downloads_outcome.value = _gtfs_fetch.GtfsFeedRefused("too large")
    pid = _milan(client)
    body = {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads", json=body
    ).json()["id"]
    done = _poll(client, pid, download_id)
    assert (done["state"], done["problem"]) == ("failed", "gtfs_feed_unreadable")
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


# --- Review fixes: each timetable fails on its own; links checked on save --------


def test_one_unreadable_timetable_leaves_the_others_days(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A server without range support, a bad zip, a parser error: that timetable
    has no days of its own, and the others' days are still picked."""
    feed = _feed_zip(tmp_path / "atm.zip", "20260914", "20261019")
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )

    import lzma
    import zlib

    failures: dict[str, Exception] = {
        "mdb-855": PublicFetchRefused("the server does not answer range requests"),
        "mdb-1": ValueError("ArrowInvalid: CSV parse error"),
        "mdb-2": zlib.error("Error -3 while decompressing data"),
        "mdb-6": lzma.LZMAError("Corrupt input data"),
        "mdb-3": RuntimeError("File is encrypted, password required for extraction"),
        "mdb-4": NotImplementedError("That compression method is not supported"),
        "mdb-5": EOFError("Compressed file ended before the end-of-stream marker"),
    }

    def remote(url: str, **_: Any) -> Any:
        failure = failures.get(url.rsplit("/", 1)[1])
        if failure is not None:
            raise failure
        return feed.open("rb")

    monkeypatch.setattr(routes, "RangeFile", remote)
    pid = _milan_with(
        client,
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}},
        *({"fetch": {"provider": "mobilitydatabase", "feed_id": f}} for f in failures),
    )
    resp = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    assert resp.status_code == 200, resp.text
    assert resp.json()["pick"]["shared"]["representative_date"] == "20260914"


def test_a_check_that_cannot_parse_the_feed_is_unreadable_not_a_server_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _checking(monkeypatch, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"))
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-2666"
    resp = client.get(url)
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "gtfs_feed_unreadable"


def test_new_days_check_the_added_file_again_without_counting_a_download(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After "Use these days" the card's check is of the new days: the same file,
    checked again (it comes from the cache), and not one more download."""
    monkeypatch.setattr(
        routes,
        "_DOWNLOADS_PER_OWNER",
        RequestRateLimiter(max_requests=1, window_s=3600),
    )
    feed = {"provider": "mobilitydatabase", "feed_id": "mdb-2783"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    first = client.post(url, json=feed).json()["id"]
    _poll(client, pid, first)
    assert client.post(url, json=feed).json()["id"] == first

    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    draft["sources"] = {
        "gtfs": [_entry({"fetch": feed, "representative_date": "20230301"})]
    }
    assert client.put(f"/api/v1/projects/{pid}/draft", json=draft).status_code == 200
    again = client.post(url, json=feed)
    assert again.status_code == 202, again.text
    assert again.json()["id"] != first
    assert _poll(client, pid, again.json()["id"])["state"] == "ready"


def test_a_link_download_has_a_deadline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, downloads: list[Any]
) -> None:
    """The settings page's download of a link stops at the deployment's link
    deadline, the one a run's download of it has too."""
    seen: list[Any] = []
    real = _gtfs_fetch.fetch_feed

    def fetch(spec: Any, *args: Any, **kwargs: Any) -> Path:
        seen.append((spec.timeout_s, kwargs.get("deadline_s")))
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fetch)
    deployment = client.app.state.deployment
    client.app.state.deployment = deployment.model_copy(
        update={
            "gtfs": deployment.gtfs.model_copy(
                update={"link_download_deadline_s": 42.0}
            )
        }
    )
    pid = _milan(client)
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    download_id = client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=link)
    _poll(client, pid, download_id.json()["id"])
    assert seen == [(routes._READ_TIMEOUT_S, 42.0)]


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@feeds.example/g.zip",
        "http://feeds.example/g.zip",
        "https://feeds.example:8443/g.zip",
    ],
)
def test_a_link_the_fetcher_would_refuse_is_never_saved(
    client: TestClient, url: str
) -> None:
    pid = str(uuid4())
    body = {
        "name": "Milan",
        "codename": f"m{pid[:8]}",
        "sources": {
            "gtfs": [
                _entry({"fetch": {"provider": "url", "feed_id": "link-1", "url": url}})
            ]
        },
    }
    resp = client.put(f"/api/v1/projects/{pid}/draft?create_if_absent=true", json=body)
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "request_validation_failed"
    assert "secret" not in resp.text


def _bomb(path: Path) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        # A valid CSV of 1 MB that compresses ~670x: a zip bomb's ratio.
        zf.writestr("trips.txt", "route_id,service_id,trip_id\n" + "R,W,1\n" * 180_000)
    return path


def test_a_downloaded_zip_bomb_is_refused_before_anything_reads_it(
    client: TestClient,
    downloads: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bomb = _bomb(tmp_path / "bomb.zip")
    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", lambda spec, *_, **__: bomb)

    read: list[Any] = []
    monkeypatch.setattr(routes, "service_profile", lambda zf: read.append(zf) or {})
    pid = _milan(client)
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads",
        json={"provider": "mobilitydatabase", "feed_id": "mdb-2666"},
    ).json()["id"]
    done = _poll(client, pid, download_id)
    assert (done["state"], done["problem"]) == ("failed", "gtfs_feed_unreadable")
    assert read == []


def test_days_by_range_requests_skip_a_bomb_and_calendars_too_large_to_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Read with range requests, a timetable's zip directory is checked like a
    downloaded one, and calendars over the per-file limit are left for its Add."""
    import zipfile

    small = _feed_zip(tmp_path / "small.zip", "20260914", "20261019")
    large = tmp_path / "large.zip"
    with zipfile.ZipFile(large, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "trips.txt",
            "route_id,service_id,trip_id\n"
            + "".join(f"R{i},W,{i * 7919 % 100003}\n" for i in range(3000)),
        )
    files = {
        "mdb-2666": small,
        "mdb-855": large,
        "mdb-1": _bomb(tmp_path / "bomb.zip"),
    }
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )
    monkeypatch.setattr(
        routes, "RangeFile", lambda url, **_: files[url.rsplit("/", 1)[1]].open("rb")
    )
    monkeypatch.setattr(routes, "_MAX_MEMBER_BYTES", 2000)
    pid = _milan_with(
        client,
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-2666"}},
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-855"}},
        {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-1"}},
    )
    resp = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    assert resp.status_code == 200, resp.text
    assert resp.json()["pick"]["shared"]["representative_date"] == "20260914"


def test_a_new_link_counts_against_the_limits_every_time_it_is_downloaded(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link without its pin is downloaded afresh on each start, so a change of
    days (a new check) cannot be used to download it again and again for free."""
    monkeypatch.setattr(
        routes, "_LINKS_PER_OWNER", RequestRateLimiter(max_requests=1, window_s=3600)
    )
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    _poll(client, pid, client.post(url, json=link).json()["id"])
    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    draft["sources"] = {
        "gtfs": [_entry({"fetch": link, "representative_date": "20230301"})]
    }
    assert client.put(f"/api/v1/projects/{pid}/draft", json=draft).status_code == 200
    assert client.post(url, json=link).status_code == 429


# --- Earlier copies, with a Mobility Database token ---------------------------------


def test_without_a_token_no_earlier_copies_are_offered(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins import _mdb_api

    asked: list[str] = []
    monkeypatch.setattr(
        _mdb_api, "datasets", lambda feed_id, token: asked.append(feed_id)
    )
    resp = client.get(
        f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-2666/datasets"
    )
    assert resp.json() == {"available": False, "datasets": []}
    assert asked == []


def test_with_a_token_the_earlier_copies_are_listed_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ghsci.loaders.builtins import _mdb_api

    client.app.state.deployment = DeploymentConfig.model_validate(
        {
            "cache": {"dir": str(tmp_path / "cache")},
            "gtfs": {"mobilitydatabase_refresh_token": "refresh-1"},
        }
    )
    copy = _mdb_api.Dataset(
        id="mdb-2666-202305010000",
        downloaded_at="2023-05-01T00:00:00Z",
        sha256=None,
        service_start="20230417",
        service_end="20230618",
        size_bytes=1,
    )
    asked: list[tuple[str, str]] = []

    def fake(feed_id: str, token: str) -> list[Any]:
        asked.append((feed_id, token))
        return [copy]

    monkeypatch.setattr(_mdb_api, "datasets", fake)
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-2666/datasets"
    first, second = client.get(url).json(), client.get(url).json()
    assert first == second == {"available": True, "datasets": [copy.model_dump()]}
    assert asked == [("mdb-2666", "refresh-1")]


def test_the_token_never_leaves_the_api_process() -> None:
    deployment = DeploymentConfig.model_validate(
        {"gtfs": {"mobilitydatabase_refresh_token": "refresh-secret-7"}}
    )
    assert "refresh-secret-7" not in deployment.model_dump_json()
    assert "refresh-secret-7" not in repr(deployment)


def test_a_feed_whose_server_sends_it_whole_is_checked_on_add(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders._download import RangesUnsupported

    _checking(monkeypatch, RangesUnsupported("no ranges"))
    url = f"/api/v1/projects/{_milan(client)}/gtfs/feeds/mobilitydatabase/mdb-848"
    resp = client.get(url)
    assert resp.status_code == 422
    assert resp.json()["code"] == "gtfs_checked_on_add"


def test_a_cached_check_is_of_the_copy_that_was_asked_for(
    client: TestClient, downloads: list[Any]
) -> None:
    """Review item j: the latest copy and the same bytes pinned as a dataset share
    a cached full check; the dataset id it carries must be the one asked for."""
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    url = f"/api/v1/projects/{pid}/gtfs/downloads"
    pinned = {
        "provider": "mobilitydatabase",
        "feed_id": "mdb-2783",
        "dataset_id": "mdb-2783-202301010000",
    }
    first = _poll(client, pid, client.post(url, json=pinned).json()["id"])
    latest = _poll(
        client,
        pid,
        client.post(
            url, json={"provider": "mobilitydatabase", "feed_id": "mdb-2783"}
        ).json()["id"],
    )
    assert first["feed"]["dataset_id"] == "mdb-2783-202301010000"
    assert latest["feed"]["dataset_id"] is None


def test_every_timetable_of_a_days_request_shares_one_deadline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The route answers in 10 s whatever the number of timetables: one deadline
    for the request, not one per timetable."""
    feed = _feed_zip(tmp_path / "atm.zip", "20260914", "20261019")
    monkeypatch.setattr(
        _gtfs_fetch, "download_url_for", lambda spec, **_: f"https://h/{spec.feed_id}"
    )
    deadlines: list[float] = []

    def remote(url: str, **kwargs: Any) -> Any:
        deadlines.append(kwargs["deadline"])
        return feed.open("rb")

    monkeypatch.setattr(routes, "RangeFile", remote)
    pid = _milan_with(
        client,
        *(
            {"fetch": {"provider": "mobilitydatabase", "feed_id": f"mdb-{i}"}}
            for i in range(6)
        ),
    )
    assert client.get(f"/api/v1/projects/{pid}/gtfs/days").status_code == 200
    assert len(deadlines) == 6 and len(set(deadlines)) == 1


def test_a_catalogue_download_has_a_deadline_too(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, downloads: list[Any]
) -> None:
    seen: list[Any] = []
    real = _gtfs_fetch.fetch_feed

    def fetch(spec: Any, *args: Any, **kwargs: Any) -> Path:
        seen.append(kwargs.get("deadline_s"))
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fetch)
    pid = _milan(client)
    started = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads",
        json={"provider": "mobilitydatabase", "feed_id": "mdb-2666"},
    )
    _poll(client, pid, started.json()["id"])
    assert seen == [routes._CATALOGUE_DEADLINE_S]


# --- Hours and days that cannot be used (review of 2026-10-15, item 15) ----------


def test_hours_that_cannot_be_used_are_named_as_such_by_the_days_route(
    client: TestClient,
) -> None:
    pid = _milan_with(
        client,
        {
            "fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-2666"},
            "time_window": {"start": "10:00:00", "end": "07:00:00"},
        },
    )
    resp = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "gtfs_service_day_invalid"


def test_a_day_the_hours_do_not_measure_fails_the_check_by_name(
    client: TestClient, downloads: list[Any]
) -> None:
    body = {
        "provider": "mobilitydatabase",
        "feed_id": "mdb-2783",
        "dataset_id": "mdb-2783-202301010000",
    }
    pid = _project(
        client,
        region={"kind": "bounds", "bbox": LAS_PALMAS},
        target_year=2023,
        sources={
            "gtfs": [
                _entry(
                    {
                        "fetch": body,
                        # A Monday, under Saturday's hours.
                        "representative_date": "20230501",
                        "time_window": "saturday_daytime",
                    }
                )
            ]
        },
    )
    download_id = client.post(
        f"/api/v1/projects/{pid}/gtfs/downloads", json=body
    ).json()["id"]
    done = _poll(client, pid, download_id)
    assert (done["state"], done["problem"]) == ("failed", "gtfs_service_day_invalid")


# --- A link's key (plan GTFS-5) --------------------------------------------------

_KEYED = "https://feeds.example/city/g.zip?api_key=s3cr3t&agency=RG"
_KEPT = "https://feeds.example/city/g.zip"


@pytest.fixture
def link_keys(client: TestClient, tmp_path: Path) -> Iterator[Any]:
    """The production wiring: the project's link keys sealed in the control plane
    under a ring of the deployment's."""
    import base64

    from ghsci.auth.key_ring import KeyRing
    from ghsci.launch.gtfs_link_keys import GtfsLinkKeys
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    plane = SqliteControlPlane(tmp_path / "plane" / "global.sqlite")
    ring = "v1:" + base64.urlsafe_b64encode(b"k" * 32).decode()
    keys = GtfsLinkKeys(
        KeyRing(ring, name="GHSCI_GTFS__LINK_SECRET_KEYS"), plane.project_secret
    )
    client.app.state.gtfs_link_keys = keys
    yield keys
    plane.close()


def _keyed_link(**more: Any) -> dict[str, Any]:
    return {"provider": "url", "feed_id": "link-1", "url": _KEYED, **more}


def test_a_link_key_is_saved_apart_and_put_back_by_the_download(
    client: TestClient, downloads: list[Any], link_keys: Any
) -> None:
    pid = _milan_with(client, {"fetch": _keyed_link()})
    draft = client.get(f"/api/v1/projects/{pid}/draft")
    assert "s3cr3t" not in draft.text
    assert draft.json()["sources"]["gtfs"][0]["params"]["fetch"]["url"] == _KEPT
    # The card asks for the link as the page now reads it: the server puts the
    # project's key back for the request, and only there.
    link = {"provider": "url", "feed_id": "link-1", "url": _KEPT}
    _poll(
        client,
        pid,
        client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=link).json()["id"],
    )
    assert [s.url for s in downloads] == [_KEPT]
    assert downloads_outcome.kwargs[0]["link_query"] == "api_key=s3cr3t&agency=RG"


def test_a_link_pasted_with_its_key_is_downloaded_with_it(
    client: TestClient, downloads: list[Any], link_keys: Any
) -> None:
    """Before its page reloads, the card still holds the link as pasted."""
    pid = _milan(client)
    resp = client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=_keyed_link())
    _poll(client, pid, resp.json()["id"])
    assert [s.url for s in downloads] == [_KEPT]
    assert downloads_outcome.kwargs[0]["link_query"] == "api_key=s3cr3t&agency=RG"


def test_without_a_ring_a_new_link_with_a_key_is_refused_when_saved(
    client: TestClient,
) -> None:
    pid = str(uuid4())
    body = {
        "name": "Milan",
        "codename": f"m{pid[:8]}",
        "region": {"kind": "bounds", "bbox": MILAN},
        "sources": {"gtfs": [_entry({"fetch": _keyed_link()})]},
    }
    resp = client.put(f"/api/v1/projects/{pid}/draft?create_if_absent=true", json=body)
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "gtfs_link_key_unkept"
    assert "s3cr3t" not in resp.text
    candidates = client.get(f"/api/v1/projects/{_milan(client)}/gtfs/candidates")
    assert candidates.json()["link_keys"] is False


def test_with_a_ring_the_page_is_told_a_link_key_can_be_kept(
    client: TestClient, link_keys: Any
) -> None:
    candidates = client.get(f"/api/v1/projects/{_milan(client)}/gtfs/candidates")
    assert candidates.json()["link_keys"] is True


def _register(plane: Any, pid: str, owner: str | None) -> None:
    """A project's control-plane row, with its owner, unless it exists."""
    from ghsci.storage.sqlite._serde import to_timestamp_text
    from ghsci.storage.sqlite.transaction import atomic

    with atomic(plane._con):  # noqa: SLF001 - the project's control-plane row
        plane._con.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO projects (id, codename, name, created_at, owner_id) "
            "VALUES (?,?,?,?,?)",
            (pid, pid[:8], "P", to_timestamp_text(datetime.now(UTC)), owner),
        )


def _pin_link(
    client: TestClient,
    pid: str,
    link: dict[str, str],
    sha: str,
    owner: str | None = None,
) -> Any:
    """The project's pin of ``link``, in a control plane the app reads."""
    from ghsci.settings.gtfs_links import feed_source

    plane = client.app.state.control_plane
    _register(plane, pid, owner)
    source = feed_source(link)
    from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin

    plane.cache_catalog.pin_project_source(
        ProjectSourcePin(
            project_id=pid,
            loader_role="gtfs",
            source_part=source.part,
            provider="url",
            source_key=source.selector,
            identity_sha256=sha,
            content_sha256=sha,
            selected_at=datetime.now(UTC),
        )
    )
    return plane


def test_a_pinned_link_is_checked_from_its_pinned_copy_and_not_counted_again(
    client: TestClient,
    downloads: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A project's pinned link is checked from its cached pinned copy, never
    downloaded afresh over it (the next run would find another copy), and a check
    again after a change of days counts as no new link."""
    monkeypatch.setattr(
        routes, "_LINKS_PER_OWNER", RequestRateLimiter(max_requests=1, window_s=3600)
    )
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    plane = _pin_link(client, pid, link, "a" * 64)
    try:
        url = f"/api/v1/projects/{pid}/gtfs/downloads"
        _poll(client, pid, client.post(url, json=link).json()["id"])
        draft = client.get(f"/api/v1/projects/{pid}/draft").json()
        draft["sources"] = {
            "gtfs": [_entry({"fetch": link, "representative_date": "20230301"})]
        }
        assert (
            client.put(f"/api/v1/projects/{pid}/draft", json=draft).status_code == 200
        )
        # The limit is one link an hour, and neither check counted.
        again = client.post(url, json=link)
        assert again.status_code == 202, again.text
        _poll(client, pid, again.json()["id"])
        assert [s.force_refetch for s in downloads] == [False, False]
        assert [k.get("expected_sha256") for k in downloads_outcome.kwargs] == [
            "a" * 64,
            "a" * 64,
        ]
    finally:
        plane.close()


def test_a_link_pinned_by_no_project_is_downloaded_afresh(
    client: TestClient, downloads: list[Any]
) -> None:
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    _poll(
        client,
        pid,
        client.post(f"/api/v1/projects/{pid}/gtfs/downloads", json=link).json()["id"],
    )
    assert [s.force_refetch for s in downloads] == [True]
    assert downloads_outcome.kwargs[0].get("expected_sha256") is None


def test_a_link_another_project_pins_is_not_downloaded_over_its_copy(
    client: TestClient, downloads: list[Any], tmp_path: Path
) -> None:
    """A copied project of the same owner shares its link's cache slot: a check
    from the copy reads the cached file and never replaces the copy the other
    project pinned."""
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    plane = _pin_link(client, str(uuid4()), link, "a" * 64)
    try:
        url = f"/api/v1/projects/{pid}/gtfs/downloads"
        _poll(client, pid, client.post(url, json=link).json()["id"])
        assert [s.force_refetch for s in downloads] == [False]
        assert downloads_outcome.kwargs[0].get("expected_sha256") is None
    finally:
        plane.close()


def test_a_link_another_owner_pins_is_downloaded_afresh_beside_its_copy(
    client: TestClient, downloads: list[Any], tmp_path: Path
) -> None:
    """Nobody learns from the cache what someone else fetched: owner B's check of
    a link owner A's project pins is downloaded afresh (and counts), never served
    A's copy, and lands in a cache slot of its own, so A's pinned copy stays."""
    link = {"provider": "url", "feed_id": "link-1", "url": "https://f.example/g.zip"}
    pid = _project(
        client, region={"kind": "bounds", "bbox": LAS_PALMAS}, target_year=2023
    )
    plane = _pin_link(client, str(uuid4()), link, "a" * 64, owner="alice")
    _register(plane, pid, "bob")
    try:
        url = f"/api/v1/projects/{pid}/gtfs/downloads"
        _poll(client, pid, client.post(url, json=link).json()["id"])
        assert [s.force_refetch for s in downloads] == [True]
        kwargs = downloads_outcome.kwargs[0]
        assert kwargs.get("expected_sha256") is None
        assert kwargs.get("cache_scope") is not None
    finally:
        plane.close()


def test_each_new_link_counts_against_the_link_limit(
    client: TestClient, downloads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new link counts against the 10 an hour; a ``sha256`` no longer rides in
    the request (which copy is read is the run's pin)."""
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
    pinned = {**link, "feed_id": "link-3", "sha256": "a" * 64}
    assert client.post(url, json=pinned).status_code == 400


def test_the_days_of_a_keyed_link_are_read_with_its_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    link_keys: Any,
) -> None:
    feed = _feed_zip(tmp_path / "g.zip", "20260914", "20261019")
    read: list[str] = []

    def remote(url: str, **_: Any) -> Any:
        read.append(url)
        return feed.open("rb")

    monkeypatch.setattr(routes, "RangeFile", remote)
    pid = _milan_with(client, {"fetch": _keyed_link()})
    resp = client.get(f"/api/v1/projects/{pid}/gtfs/days")
    assert resp.status_code == 200, resp.text
    assert read == [_KEYED]
    assert resp.json()["pick"]["shared"]["representative_date"] == "20260914"


def test_the_configuration_downloaded_as_yaml_has_no_link_key(
    client: TestClient, link_keys: Any
) -> None:
    """The page may still hold the link as pasted; what it downloads does not."""
    body = {"name": "Milan", "sources": {"gtfs": [_entry({"fetch": _keyed_link()})]}}
    resp = client.post("/api/v1/config/annotate", json=body)
    assert resp.status_code == 200, resp.text
    assert "s3cr3t" not in resp.text and _KEPT in resp.text
