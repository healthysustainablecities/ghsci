"""USGS's Machine-to-Machine API as the replica uses it (``ghsci.imagery.usgs``), on a
fake API that answers as USGS does."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from ghsci.imagery import usgs
from ghsci.retrying import RetryPolicy

pytestmark = pytest.mark.unit

L1_ID = "LC08_L1TP_190025_20250907_20250912_02_T1"
L2_ID = "LC08_L2SP_190025_20250907_20250912_02_T1"
MTL = """GROUP = LEVEL1_RADIOMETRIC_RESCALING
    REFLECTANCE_MULT_BAND_2 = 2.0000E-05
    REFLECTANCE_MULT_BAND_4 = 2.0000E-05
    REFLECTANCE_MULT_BAND_5 = 2.0000E-05
    REFLECTANCE_MULT_BAND_6 = 2.0000E-05
    REFLECTANCE_MULT_BAND_7 = 3.0000E-05
    REFLECTANCE_ADD_BAND_2 = -0.100000
    REFLECTANCE_ADD_BAND_4 = -0.100000
    REFLECTANCE_ADD_BAND_5 = -0.100000
    REFLECTANCE_ADD_BAND_6 = -0.100000
    REFLECTANCE_ADD_BAND_7 = -0.200000
END_GROUP = LEVEL1_RADIOMETRIC_RESCALING
    SUN_ELEVATION = 43.52969981
"""


class FakeM2M:
    """USGS's API for one Level-1 and one Level-2 scene of path 190, row 25, day
    2025-09-07; ``rate_limited`` requests are refused first, as USGS refuses a second
    request while one is open."""

    def __init__(
        self, *, rate_limited: int = 0, login_error: str | None = None
    ) -> None:
        self.rate_limited = rate_limited
        self.login_error = login_error
        self.asked: list[str] = []

    def files(self, display_id: str) -> list[str]:
        level_1 = display_id == L1_ID
        suffixes = (
            [
                "B2.TIF",
                "B4.TIF",
                "B5.TIF",
                "B6.TIF",
                "B7.TIF",
                "QA_PIXEL.TIF",
                "MTL.txt",
                "B10.TIF",
            ]
            if level_1
            else ["ST_B10.TIF", "QA_PIXEL.TIF", "QA_RADSAT.TIF", "MTL.txt", "SR_B2.TIF"]
        )
        return [f"{display_id}_{suffix}" for suffix in suffixes]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "landsatlook.usgs.gov":
            return httpx.Response(200, text=MTL)
        endpoint = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content or b"{}")
        self.asked.append(endpoint)
        if endpoint == "login-token":
            if self.login_error:
                return httpx.Response(
                    200, json={"errorCode": self.login_error, "errorMessage": "no"}
                )
            return httpx.Response(200, json={"data": "session-key"})
        assert request.headers["X-Auth-Token"] == "session-key"
        if self.rate_limited:
            self.rate_limited -= 1
            return httpx.Response(
                200,
                json={
                    "errorCode": "RATE_LIMIT",
                    "errorMessage": "one request at a time",
                },
            )
        if endpoint == "scene-search":
            display = L1_ID if body["datasetName"] == usgs.LEVEL_1 else L2_ID
            other = display.replace("190025", "190026").replace("_T1", "_T2")
            results = [
                {"displayId": display, "entityId": f"E-{display}"},
                {"displayId": other, "entityId": f"E-{other}"},  # Tier 2: not legacy's
            ]
            return httpx.Response(200, json={"data": {"results": results}})
        if endpoint == "download-options":
            display = body["entityIds"][0][2:]
            secondary = [
                {
                    "entityId": f"F-{name}",
                    "displayId": name,
                    "id": f"P-{name}",
                    "available": True,
                }
                for name in self.files(display)
            ]
            return httpx.Response(
                200, json={"data": [{"secondaryDownloads": secondary}]}
            )
        if endpoint == "download-request":
            ready = [
                {
                    "entityId": d["entityId"],
                    "url": "https://landsatlook.usgs.gov/data/"
                    f"{d['entityId'][2:]}?requestSignature=s",
                }
                for d in body["downloads"]
            ]
            return httpx.Response(200, json={"data": {"availableDownloads": ready}})
        raise AssertionError(endpoint)


def _session(fake: FakeM2M) -> usgs.Session:
    return usgs.Session(
        "someone", "token", client=httpx.Client(transport=httpx.MockTransport(fake))
    )


def _listed(correction: str = "L2SP") -> dict[str, Any]:
    """Earth Search's item of the scene: its grid, path, row and day."""
    return {
        "id": L2_ID,
        "properties": {
            "platform": "landsat-8",
            "datetime": "2025-09-07T09:40:00Z",
            "landsat:wrs_path": "190",
            "landsat:wrs_row": "025",
            "landsat:collection_category": "T1",
            "landsat:correction": correction,
            "proj:code": "EPSG:32633",
            "proj:transform": [30, 0, 500000, 0, -30, 5600000],
            "proj:shape": [7801, 7681],
        },
        "assets": {"lwir11": {"href": "s3://usgs-landsat/requester-pays"}},
    }


BBOX = (17.1, 49.5, 17.4, 49.7)
SEASON = ("2025-06-01", "2025-10-01")


def test_the_season_gives_a_level_1_scene_for_each_and_level_2_for_the_missing() -> (
    None
):
    session = _session(FakeM2M())
    temperature, top_of_atmosphere = usgs.season_scenes(
        session, [_listed()], BBOX, *SEASON, missing=["LC08 190/025 2025-09-07"]
    )
    assert [scene["id"] for scene in temperature] == [L2_ID]
    assert [scene["id"] for scene in top_of_atmosphere] == [L1_ID]
    # the scene's grid is Earth Search's, the same for both levels; no file is asked yet
    assert top_of_atmosphere[0]["properties"]["proj:transform"][2] == 500000
    assert top_of_atmosphere[0]["assets"] == {}


def test_a_scene_not_missing_is_read_from_planetary_computer_not_usgs() -> None:
    temperature, top_of_atmosphere = usgs.season_scenes(
        _session(FakeM2M()), [_listed()], BBOX, *SEASON, missing=[]
    )
    assert temperature == []
    assert len(top_of_atmosphere) == 1


def test_a_scene_without_surface_temperature_still_gives_albedo() -> None:
    _, top_of_atmosphere = usgs.season_scenes(
        _session(FakeM2M()), [_listed("L2SR")], BBOX, *SEASON, missing=[]
    )
    assert [scene["id"] for scene in top_of_atmosphere] == [L1_ID]


def test_a_level_1_scene_resolves_to_its_band_files_and_its_coefficients() -> None:
    session = _session(FakeM2M())
    _, (stub,) = usgs.season_scenes(session, [_listed()], BBOX, *SEASON, missing=[])
    scene = session.resolve(stub)
    assert sorted(scene["assets"]) == [
        "blue",
        "nir08",
        "qa_pixel",
        "red",
        "swir16",
        "swir22",
    ]
    assert scene["assets"]["red"]["href"].startswith(
        f"https://landsatlook.usgs.gov/data/{L1_ID}_B4.TIF?"
    )
    assert scene["properties"]["sun_elevation"] == pytest.approx(43.52969981)
    assert scene["properties"]["toa"]["swir22"] == pytest.approx([3e-05, -0.2])
    assert scene["properties"]["toa"]["red"] == pytest.approx([2e-05, -0.1])


def test_a_level_2_scene_resolves_to_temperature_and_quality_files() -> None:
    session = _session(FakeM2M())
    (stub,), _ = usgs.season_scenes(
        session, [_listed()], BBOX, *SEASON, missing=["LC08 190/025 2025-09-07"]
    )
    scene = session.resolve(stub)
    assert sorted(scene["assets"]) == ["lwir11", "qa_pixel", "qa_radsat"]
    assert "_ST_B10.TIF?" in scene["assets"]["lwir11"]["href"]


def test_a_scene_from_planetary_computer_resolves_to_itself() -> None:
    item = {"id": "x", "properties": {}, "assets": {}}
    assert _session(FakeM2M()).resolve(item) is item


def test_a_request_usgs_refuses_while_another_is_open_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(usgs, "_RATE_LIMIT_WAIT_S", 0.0)
    fake = FakeM2M(rate_limited=2)
    usgs.season_scenes(_session(fake), [_listed()], BBOX, *SEASON, missing=[])
    assert fake.asked.count("scene-search") == 3


def test_a_refused_sign_in_names_the_settings() -> None:
    with pytest.raises(
        ValueError, match="GHSCI_USGS__USERNAME and GHSCI_USGS__M2M_TOKEN"
    ):
        usgs.season_scenes(
            _session(FakeM2M(login_error="AUTH_INVALID")),
            [_listed()],
            BBOX,
            *SEASON,
            missing=[],
        )


def _answering(replies: list[httpx.Response]) -> tuple[usgs.Session, list[int]]:
    """A session whose every post gets the next of ``replies`` (the last, again)."""
    posts: list[int] = []

    def reply(request: httpx.Request) -> httpx.Response:
        posts.append(1)
        return replies[min(len(posts), len(replies)) - 1]

    client = httpx.Client(transport=httpx.MockTransport(reply))
    return usgs.Session("someone", "token", client=client), posts


def test_a_reply_that_is_not_json_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usgs, "_RETRY", RetryPolicy(4, 0.0))
    page = httpx.Response(503, text="<html>Service Unavailable</html>")
    session, posts = _answering([page, page, httpx.Response(200, json={"data": "k"})])
    assert session._post("login-token", {}, {}) == {"data": "k"}
    assert len(posts) == 3


def test_a_reply_never_json_names_usgs_and_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(usgs, "_RETRY", RetryPolicy(2, 0.0))
    session, _ = _answering([httpx.Response(503, text="<html></html>")])
    with pytest.raises(ValueError, match="USGS answered 503 without JSON"):
        session._post("login-token", {}, {})
