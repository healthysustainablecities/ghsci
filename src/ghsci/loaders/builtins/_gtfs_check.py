"""A GTFS feed's facts for a study area, read without downloading the feed.

The settings page lists catalogue feeds before anyone adds one, and each row
fills in from this check: the modes, the dates the timetable runs, how many of
its stops fall inside the study area (the polygon, not its box), and those
stops for the map. ``RangeFile`` reads only the zip directory and the few small
members it needs, so a 1.8 GB national feed costs megabytes. ``stop_times`` is
never read here; the full check runs when a feed is added.
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from array import array
from collections.abc import Iterator
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict
from shapely.geometry.base import BaseGeometry

from ghsci.loaders._download import RangeFile, open_public

# A member bigger than this, compressed, is left unread (its fact stays null):
# stops.txt of the largest national feed is 12 MB.
_MAX_MEMBER_BYTES = 16 * 2**20
_MAX_MAP_STOPS = 2000
_HOSTED = "https://files.mobilitydatabase.org/"


class ServiceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str
    end: str


class QuickCheck(BaseModel):
    """What one feed offers a study area. A null field could not be read
    within the size or time limit."""

    model_config = ConfigDict(extra="forbid")

    version: str | None
    dataset_id: str | None
    size_bytes: int
    modes: list[int] | None
    service: ServiceSpan | None
    stops_in_area: int | None
    stops: dict[str, Any] | None
    stops_crc: int | None
    feed_info: dict[str, str] | None


def quick_check(
    url: str,
    area: BaseGeometry,
    *,
    feed_id: str | None = None,
    transport: Any = None,
    deadline_s: float = 10.0,
) -> QuickCheck:
    """The facts of the zip at ``url`` for ``area`` (EPSG:4326)."""
    deadline = time.monotonic() + deadline_s
    remote = RangeFile(url, transport=transport)
    with zipfile.ZipFile(io.BufferedReader(remote, buffer_size=2**16)) as zf:
        members = {info.filename.rsplit("/", 1)[-1]: info for info in zf.infolist()}

        def rows(name: str) -> Iterator[dict[str, str]] | None:
            info = members.get(name)
            if (
                info is None
                or info.compress_size > _MAX_MEMBER_BYTES
                or time.monotonic() > deadline
            ):
                return None
            return csv.DictReader(io.TextIOWrapper(zf.open(info), encoding="utf-8-sig"))

        routes = rows("routes.txt")
        modes = (
            sorted({int(r["route_type"]) for r in routes if _int(r.get("route_type"))})
            if routes is not None
            else None
        )
        info = rows("feed_info.txt")
        feed_info = next(info, None) if info is not None else None
        service = _service_span(rows("calendar.txt"), rows("calendar_dates.txt"))
        stops = rows("stops.txt")
        in_area = _stops_in_area(stops, area) if stops is not None else None
    return QuickCheck(
        version=remote.headers.get("etag") or remote.headers.get("last-modified"),
        dataset_id=_dataset_id(url, feed_id, remote.headers, transport),
        size_bytes=remote.size,
        modes=modes,
        service=service,
        stops_in_area=len(in_area) if in_area is not None else None,
        stops=_feature_collection(in_area) if in_area is not None else None,
        stops_crc=members["stops.txt"].CRC if "stops.txt" in members else None,
        feed_info={k: v for k, v in feed_info.items() if k and v}
        if feed_info
        else None,
    )


def _int(value: str | None) -> bool:
    return bool(value and value.strip().lstrip("-").isdigit())


def _stops_in_area(
    stops: Iterator[dict[str, str]], area: BaseGeometry
) -> list[tuple[float, float]]:
    """Coordinates of the stops and platforms (``location_type`` 0 or blank)
    inside ``area``, in file order. Streams: a national ``stops.txt`` holds
    hundreds of thousands of rows, so only two floats per stop are kept."""
    lon, lat = array("d"), array("d")
    for row in stops:
        if (row.get("location_type") or "0").strip() not in ("", "0"):
            continue
        try:
            x, y = float(row["stop_lon"]), float(row["stop_lat"])
        except (KeyError, TypeError, ValueError):
            continue
        lon.append(x)
        lat.append(y)
    if not lon:
        return []
    xs, ys = np.frombuffer(lon), np.frombuffer(lat)
    shapely.prepare(area)
    inside = np.flatnonzero(shapely.contains_xy(area, xs, ys))
    return [(float(xs[i]), float(ys[i])) for i in inside]


def _feature_collection(points: list[tuple[float, float]]) -> dict[str, Any]:
    step = max(1, -(-len(points) // _MAX_MAP_STOPS))
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(x, 5), round(y, 5)],
                },
            }
            for x, y in points[::step]
        ],
    }


def _service_span(
    calendar: Iterator[dict[str, str]] | None,
    dates: Iterator[dict[str, str]] | None,
) -> ServiceSpan | None:
    """First and last date with service: ``calendar`` ranges plus the dates
    ``calendar_dates`` adds. Streams both; national ``calendar_dates`` run to
    millions of rows."""
    first, last = "99999999", "00000000"
    for row in calendar or ():
        for d in (row.get("start_date", "").strip(), row.get("end_date", "").strip()):
            if len(d) == 8 and d.isdigit():
                first, last = min(first, d), max(last, d)
    for row in dates or ():
        d = row.get("date", "").strip()
        if (
            (row.get("exception_type") or "").strip() == "1"
            and len(d) == 8
            and d.isdigit()
        ):
            first, last = min(first, d), max(last, d)
    return ServiceSpan(start=first, end=last) if first <= last else None


def _dataset_id(
    url: str, feed_id: str | None, headers: Any, transport: Any
) -> str | None:
    """The Mobility Database dataset a ``latest.zip`` currently is, when it can
    be confirmed: datasets are named ``{feed}-{download time, %Y%m%d%H%M}``, the
    time ``latest.zip`` was last modified, and the dataset's own immutable copy
    must answer with the same ETag. Pinning that copy makes the feed
    re-fetchable without an API token."""
    import httpx

    if feed_id is None or url != f"{_HOSTED}{feed_id}/latest.zip":
        return None
    modified, etag = headers.get("last-modified"), headers.get("etag")
    if not modified or not etag:
        return None
    stamp = parsedate_to_datetime(modified).astimezone(UTC).strftime("%Y%m%d%H%M")
    dataset = f"{feed_id}-{stamp}"
    try:
        with open_public(
            f"{_HOSTED}{feed_id}/{dataset}/{dataset}.zip",
            timeout_s=10.0,
            transport=transport,
            headers={"Range": "bytes=0-0"},
        ) as response:
            same = response.status_code == 206 and response.headers.get("etag") == etag
    except (OSError, RuntimeError, ValueError, httpx.HTTPError):
        return None  # an unconfirmed id is just no id
    return dataset if same else None
