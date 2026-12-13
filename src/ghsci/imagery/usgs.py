"""Landsat 8 files from USGS, for the scenes the open catalogues lack (ADR 0019;
heat's ``legacy_open`` route).

Planetary Computer misses some Level-2 scenes, and no open catalogue serves Level-1, from
which legacy computes albedo (Earth Engine's ``T1_TOA``). USGS serves both to a free
account through its Machine-to-Machine API (https://m2m.cr.usgs.gov). The API answers one
request at a time per account and refuses a second while one is open, so a ``Session``
asks one at a time, and asks again after a refusal.

A scene enters as a stub: Earth Search's item for it, which carries the scene's grid (the
same for both levels), with no file. ``Session.resolve`` asks USGS for the files' links
just before the scene is read, so reading one scene overlaps asking for the next. A link
is signed in its query string; its path is the file's, so the image block store keeps
the blocks it reads like any other's.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date, timedelta
from typing import Any

import httpx

from ghsci.retrying import RetryPolicy, retry_transient

URL = "https://m2m.cr.usgs.gov/api/api/json/stable/"
LEVEL_1 = "landsat_ot_c2_l1"
LEVEL_2 = "landsat_ot_c2_l2"
#: The files a scene is read from, by the asset name the readers use.
FILES = {
    LEVEL_1: {
        "blue": "_B2.TIF",
        "red": "_B4.TIF",
        "nir08": "_B5.TIF",
        "swir16": "_B6.TIF",
        "swir22": "_B7.TIF",
        "qa_pixel": "_QA_PIXEL.TIF",
        "mtl": "_MTL.txt",
    },
    LEVEL_2: {
        "lwir11": "_ST_B10.TIF",
        "qa_pixel": "_QA_PIXEL.TIF",
        "qa_radsat": "_QA_RADSAT.TIF",
    },
}
#: Each Level-1 band's number in the metadata file.
_BAND = {"blue": 2, "red": 4, "nir08": 5, "swir16": 6, "swir22": 7}
_SPEC = "ghsci:usgs"
_TIMEOUT_S = 300.0
_RETRY = RetryPolicy(max_attempts=4, initial_delay_seconds=5.0)
#: Another request of the account is open (another run, say): wait, and ask again.
_RATE_LIMIT_WAIT_S = 5.0
_RATE_LIMIT_ATTEMPTS = 60
#: A file USGS is still preparing appears in ``download-retrieve`` later.
_PREPARING_WAIT_S = 15.0
_PREPARING_ATTEMPTS = 40


class _NotJson(ValueError):
    """USGS answered with something other than JSON: its maintenance page, say."""


class Session:
    """One account's session. ``username`` and ``token`` are the account's name and
    an application token with the M2M scope; ``client`` is for tests."""

    def __init__(
        self, username: str, token: str, *, client: httpx.Client | None = None
    ) -> None:
        self._credentials = {"username": username, "token": token}
        self._client = client or httpx.Client(timeout=_TIMEOUT_S)
        self._key: str | None = None
        self._lock = threading.Lock()

    def _post(
        self, endpoint: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> Any:
        def attempt() -> Any:
            answer = self._client.post(URL + endpoint, json=payload, headers=headers)
            try:
                return answer.json()
            except ValueError as error:  # a 5xx page, an empty body
                raise _NotJson(
                    f"USGS answered {answer.status_code} without JSON"
                ) from error

        return retry_transient(
            attempt, policy=_RETRY, retry_on=(httpx.TransportError, _NotJson)
        )

    def _api(self, endpoint: str, payload: dict[str, Any]) -> Any:
        with self._lock:
            if self._key is None:
                answer = self._post("login-token", self._credentials, {})
                if answer.get("errorCode"):
                    raise ValueError(
                        f"USGS refused the sign-in ({answer['errorCode']}): check "
                        "GHSCI_USGS__USERNAME and GHSCI_USGS__M2M_TOKEN"
                    )
                self._key = str(answer["data"])
            for _ in range(_RATE_LIMIT_ATTEMPTS):
                answer = self._post(endpoint, payload, {"X-Auth-Token": self._key})
                if answer.get("errorCode") != "RATE_LIMIT":
                    break
                time.sleep(_RATE_LIMIT_WAIT_S)
            if answer.get("errorCode"):
                raise ValueError(
                    f"USGS {endpoint}: {answer['errorCode']} {answer.get('errorMessage')}"
                )
            return answer["data"]

    def scenes(
        self, dataset: str, bbox: tuple[float, ...], start: str, end: str
    ) -> dict[str, tuple[str, str]]:
        """Landsat 8 Tier 1 scenes over ``bbox`` sensed from ``start`` to the day
        before ``end``, as ``{"<path><row>_<yyyymmdd>": (entity id, display id)}``."""
        last = (date.fromisoformat(end) - timedelta(days=1)).isoformat()
        found = self._api(
            "scene-search",
            {
                "datasetName": dataset,
                "maxResults": 1000,
                "sceneFilter": {
                    "spatialFilter": {
                        "filterType": "mbr",
                        "lowerLeft": {"longitude": bbox[0], "latitude": bbox[1]},
                        "upperRight": {"longitude": bbox[2], "latitude": bbox[3]},
                    },
                    "acquisitionFilter": {"start": start, "end": last},
                },
            },
        )
        return {
            _key(scene["displayId"]): (scene["entityId"], scene["displayId"])
            for scene in found["results"]
            if scene["displayId"].startswith("LC08_")
            and scene["displayId"].endswith("_T1")
        }

    def _links(self, dataset: str, entity_id: str) -> dict[str, str]:
        """The scene's files this module reads, by asset name, as signed links."""
        files = FILES[dataset]
        options = self._api(
            "download-options", {"datasetName": dataset, "entityIds": [entity_id]}
        )
        wanted = {
            file["entityId"]: (asset, file["id"])
            for option in options
            for file in option.get("secondaryDownloads") or []
            if file.get("available")
            for asset, suffix in files.items()
            if file["displayId"].endswith(suffix)
        }
        label = f"ghsci-{entity_id}-{time.time_ns()}"
        answer = self._api(
            "download-request",
            {
                "label": label,
                "downloads": [
                    {"entityId": entity, "productId": product}
                    for entity, (_, product) in wanted.items()
                ],
            },
        )
        links = {
            wanted[a["entityId"]][0]: a["url"]
            for a in answer.get("availableDownloads") or []
            if a["entityId"] in wanted
        }
        for _ in range(_PREPARING_ATTEMPTS):
            if len(links) == len(wanted):
                break
            time.sleep(_PREPARING_WAIT_S)
            ready = self._api("download-retrieve", {"label": label})
            for a in (ready.get("available") or []) + (ready.get("requested") or []):
                if a.get("entityId") in wanted and a.get("url"):
                    links[wanted[a["entityId"]][0]] = a["url"]
        lacking = sorted(set(files) - set(links))
        if lacking:
            raise ValueError(f"USGS gave no {', '.join(lacking)} file for {entity_id}")
        return links

    def resolve(self, item: dict[str, Any]) -> dict[str, Any]:
        """``item`` with its files' links, and for Level-1 its reflectance coefficients
        (``toa``: per band, multiplier and offset) and ``sun_elevation``; an item that
        is not a USGS stub as it is."""
        spec = item["properties"].get(_SPEC)
        if spec is None:
            return item
        links = self._links(spec["dataset"], spec["entity_id"])
        properties = dict(item["properties"])
        if "mtl" in links:
            text = retry_transient(
                lambda: self._client.get(links.pop("mtl"), follow_redirects=True).text,
                policy=_RETRY,
                retry_on=httpx.TransportError,
            )
            properties["toa"] = {
                asset: [
                    _number(text, f"REFLECTANCE_MULT_BAND_{band}"),
                    _number(text, f"REFLECTANCE_ADD_BAND_{band}"),
                ]
                for asset, band in _BAND.items()
            }
            properties["sun_elevation"] = _number(text, "SUN_ELEVATION")
        return {
            **item,
            "properties": properties,
            "assets": {asset: {"href": href} for asset, href in links.items()},
        }


def _number(text: str, name: str) -> float:
    found = re.search(rf"\b{name} = (\S+)", text)
    if found is None:
        raise ValueError(f"USGS's metadata file has no {name}")
    return float(found.group(1))


def _key(display_id: str) -> str:
    """``"<path><row>_<yyyymmdd>"`` of a USGS display id."""
    parts = display_id.split("_")
    return f"{parts[2]}_{parts[3]}"


def _listed_key(item: dict[str, Any]) -> str:
    props = item["properties"]
    day = str(props["datetime"])[:10].replace("-", "")
    return (
        f"{int(props['landsat:wrs_path']):03d}{int(props['landsat:wrs_row']):03d}_{day}"
    )


def named(item: dict[str, Any]) -> str:
    """The scene as ``landsat.missing_from_planetary`` names it."""
    props = item["properties"]
    return (
        f"LC08 {props['landsat:wrs_path']}/{props['landsat:wrs_row']} "
        f"{str(props['datetime'])[:10]}"
    )


def _stub(
    listed: dict[str, Any], dataset: str, scene: tuple[str, str]
) -> dict[str, Any]:
    entity_id, display_id = scene
    return {
        "id": display_id,
        "properties": {
            **listed["properties"],
            _SPEC: {"dataset": dataset, "entity_id": entity_id},
        },
        "assets": {},
    }


def season_scenes(
    session: Session,
    listed: list[dict[str, Any]],
    bbox: tuple[float, ...],
    start: str,
    end: str,
    *,
    missing: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """From Earth Search's Landsat 8 Tier 1 items of a season (``listed``): stubs of
    the Level-2 scenes Planetary Computer lacks (``missing``, as
    ``landsat.missing_from_planetary`` names them), and of the Level-1 scene of every
    listed scene, legacy's top-of-atmosphere set."""
    level_1 = session.scenes(LEVEL_1, bbox, start, end)
    level_2 = session.scenes(LEVEL_2, bbox, start, end) if missing else {}
    temperature = [
        _stub(item, LEVEL_2, level_2[_listed_key(item)])
        for item in listed
        if named(item) in missing
        and item["properties"].get("landsat:correction") == "L2SP"
        and _listed_key(item) in level_2
    ]
    top_of_atmosphere = [
        _stub(item, LEVEL_1, level_1[_listed_key(item)])
        for item in listed
        if _listed_key(item) in level_1
    ]
    return temperature, top_of_atmosphere


__all__ = ["FILES", "LEVEL_1", "LEVEL_2", "Session", "named", "season_scenes"]
