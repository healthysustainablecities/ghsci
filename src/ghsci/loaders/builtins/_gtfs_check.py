"""A GTFS feed's facts for a study area, read without downloading the feed.

The settings page lists catalogue feeds before anyone adds one, and each row
fills in from this check: the modes, the dates the timetable runs, how many of
its stops fall inside the study area (the polygon, not its box), and those
stops for the map. ``RangeFile`` reads only the zip directory and the few small
members it needs, so a 1.8 GB national feed costs megabytes. ``stop_times`` is
never read here. ``full_check`` runs when a feed is added, on the downloaded
file: the same facts, plus the stops the run will measure.
"""

from __future__ import annotations

import csv
import hashlib
import io
import time
import zipfile
from array import array
from collections.abc import Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict
from shapely.geometry.base import BaseGeometry

from ghsci.loaders._download import RangeFile, RangesUnsupported, open_public
from ghsci.loaders.builtins._gtfs_fetch import check_feed_members, is_zip_of_feeds

if TYPE_CHECKING:
    from ghsci.loaders.builtins.gtfs import GtfsLoaderParams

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
    # Each range request gets only the time left, not only the reading.
    remote = RangeFile(url, transport=transport, deadline=deadline)
    with zipfile.ZipFile(remote) as zf:
        # The same size and ratio check every reader of a GTFS zip makes.
        check_feed_members(zf.infolist())
        if is_zip_of_feeds(zf.infolist()):
            # Its feeds are zips inside it: read once it is downloaded.
            raise RangesUnsupported("a zip of feeds is checked when it is added")
        facts = _facts(zf, area, deadline=deadline)
    return QuickCheck(
        version=remote.headers.get("etag") or remote.headers.get("last-modified"),
        dataset_id=None
        if _late(deadline)
        else _dataset_id(
            url,
            feed_id,
            remote.headers,
            transport,
            timeout_s=deadline - time.monotonic(),
        ),
        size_bytes=remote.size,
        **facts,
    )


class FullCheck(BaseModel):
    """An added feed's facts: the quick check's, read from the downloaded file,
    and the stops the run will measure in the chosen days and hours."""

    model_config = ConfigDict(extra="forbid")

    sha256: str
    dataset_id: str | None
    size_bytes: int
    retrieved_at: str
    modes: list[int] | None
    service: ServiceSpan | None
    stops_in_area: int | None
    stops: dict[str, Any] | None
    stops_crc: int | None
    feed_info: dict[str, str] | None
    representative_date: str | None
    date_range: tuple[str, str] | None
    """The days ``served_stops_in_area`` was measured on."""
    served_stops_in_area: int
    """Stops the run will emit: inside the study area, with a departure in the
    hours on those days. Worked out by the loader itself, so it cannot differ."""
    untimed_stops_in_area: int | None = None
    """Stops inside the study area with no departure time on any trip (GTFS allows
    blank times between timepoints), which the run leaves out unless it interpolates.
    None when the feed runs on none of the days, or for a check stored before it."""


def full_check(
    path: Path,
    area: BaseGeometry,
    params: GtfsLoaderParams | None,
    *,
    dataset_id: str | None,
) -> FullCheck:
    """The facts of the downloaded feed at ``path`` for ``area``. ``params`` are
    the loader's for this feed alone (its days and the project's hours);
    ``None`` when the feed runs on none of the analysed days."""
    from ghsci.loaders.builtins._gtfs_fetch import check_feed_zip, gtfs_parts
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    check_feed_zip(path)
    with path.open("rb") as fh:
        sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    each = []
    with gtfs_parts(path) as parts:
        for part in parts:
            with zipfile.ZipFile(part) as zf:
                each.append(_facts(zf, area, deadline=None))
    facts = each[0] if len(each) == 1 else _together(each)
    # ponytail: the loader's own computation, so the count cannot drift from the
    # run's; costs the loader's memory for the area cut (a city feed's own size).
    loader = GtfsLoader()
    served = (
        sum(
            1
            for _ in loader._compute_one_feed(
                feed_path=path, params=params, region_polygon=area
            )
        )
        if params is not None
        else 0
    )
    return FullCheck(
        sha256=sha256,
        dataset_id=dataset_id,
        size_bytes=path.stat().st_size,
        retrieved_at=datetime.now(UTC).isoformat(timespec="seconds"),
        representative_date=params.representative_date if params else None,
        date_range=params.date_range if params else None,
        served_stops_in_area=served,
        untimed_stops_in_area=loader.untimed_stops_in_area if params else None,
        **facts,
    )


def _facts(
    zf: zipfile.ZipFile, area: BaseGeometry, *, deadline: float | None
) -> dict[str, Any]:
    """The stops inside ``area``, the service span, the modes and ``feed_info``, in
    that order of importance. A member over the size limit, or not read by
    ``deadline`` (checked as its rows stream, so one slow member cannot run past
    it), gives a null."""
    members = {info.filename.rsplit("/", 1)[-1]: info for info in zf.infolist()}

    def rows(name: str) -> Iterator[dict[str, str]] | None:
        info = members.get(name)
        if info is None or info.compress_size > _MAX_MEMBER_BYTES or _late(deadline):
            return None
        reader = csv.DictReader(io.TextIOWrapper(zf.open(info), encoding="utf-8-sig"))
        # Field names as gtfs-kit reads them: stripped of the spaces some
        # publishers write around them.
        if reader.fieldnames:
            reader.fieldnames = [name.strip() for name in reader.fieldnames]
        return reader if deadline is None else _until(deadline, reader)

    def read(fact: Any) -> Any:
        try:
            return fact()
        except (_Late, TimeoutError):  # rows past the deadline, or a request cut off
            return None

    in_area = read(
        lambda: (
            _stops_in_area(stops, area)
            if (stops := rows("stops.txt")) is not None
            else None
        )
    )
    service = read(
        lambda: _service_span(rows("calendar.txt"), rows("calendar_dates.txt"))
    )
    modes = read(
        lambda: (
            sorted({int(r["route_type"]) for r in routes if _int(r.get("route_type"))})
            if (routes := rows("routes.txt")) is not None
            else None
        )
    )
    feed_info = read(
        lambda: (
            next(info, None) if (info := rows("feed_info.txt")) is not None else None
        )
    )
    return {
        "modes": modes,
        "service": service,
        "stops_in_area": len(in_area) if in_area is not None else None,
        "stops": _feature_collection(in_area) if in_area is not None else None,
        "stops_crc": members["stops.txt"].CRC if "stops.txt" in members else None,
        "feed_info": {k: v for k, v in feed_info.items() if k and v}
        if feed_info
        else None,
    }


def _together(each: list[dict[str, Any]]) -> dict[str, Any]:
    """The facts of a zip of feeds: its modes, span, stops and first feed_info."""

    def known(key: str) -> list[Any]:
        return [f[key] for f in each if f[key] is not None]

    spans = known("service")
    features = [s for f in known("stops") for s in f["features"]]
    step = max(1, -(-len(features) // _MAX_MAP_STOPS))
    return {
        "modes": sorted({m for modes in known("modes") for m in modes})
        if known("modes")
        else None,
        "service": ServiceSpan(
            start=min(s.start for s in spans), end=max(s.end for s in spans)
        )
        if spans
        else None,
        "stops_in_area": sum(known("stops_in_area"))
        if known("stops_in_area")
        else None,
        "stops": {"type": "FeatureCollection", "features": features[::step]}
        if known("stops")
        else None,
        "stops_crc": None,
        "feed_info": next(iter(known("feed_info")), None),
    }


class _Late(Exception):
    """The deadline passed while a member was being read."""


def _late(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() > deadline


def _until(
    deadline: float, reader: Iterator[dict[str, str]]
) -> Iterator[dict[str, str]]:
    for i, row in enumerate(reader):
        if i % 1000 == 0 and time.monotonic() > deadline:
            raise _Late
        yield row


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
    millions of rows. A field a row leaves out (``csv`` gives None) is no date."""

    def ymd(text: str) -> bool:
        return len(text) == 8 and text.isascii() and text.isdigit()

    first, last = "99999999", "00000000"
    for row in calendar or ():
        for d in (
            (row.get("start_date") or "").strip(),
            (row.get("end_date") or "").strip(),
        ):
            if ymd(d):
                first, last = min(first, d), max(last, d)
    for row in dates or ():
        d = (row.get("date") or "").strip()
        if (row.get("exception_type") or "").strip() == "1" and ymd(d):
            first, last = min(first, d), max(last, d)
    return ServiceSpan(start=first, end=last) if first <= last else None


def _dataset_id(
    url: str,
    feed_id: str | None,
    headers: Any,
    transport: Any,
    *,
    timeout_s: float = 10.0,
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
    try:
        # The server's header: a date it cannot be leaves the copy unconfirmed.
        stamp = parsedate_to_datetime(modified).astimezone(UTC).strftime("%Y%m%d%H%M")
        dataset = f"{feed_id}-{stamp}"
        with open_public(
            f"{_HOSTED}{feed_id}/{dataset}/{dataset}.zip",
            timeout_s=max(0.5, min(10.0, timeout_s)),
            transport=transport,
            headers={"Range": "bytes=0-0"},
        ) as response:
            same = response.status_code == 206 and response.headers.get("etag") == etag
    except (OSError, RuntimeError, ValueError, OverflowError, httpx.HTTPError):
        return None  # an unconfirmed id is just no id
    return dataset if same else None
