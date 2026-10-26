"""A GTFS zip cut down to the trips that serve a study area, written while
streaming so a national feed never sits in memory whole.

The loader computes everything per stop: a stop's headway, in-window count and
route metadata depend only on the trips that call at it. So every trip that
calls at a stop inside the area is kept whole, and every other trip's
``stop_times`` rows are dropped, as are the optional ``stop_times`` columns
nothing reads (``_STOP_TIMES_COLUMNS``); the times kept are written with no
leading zero beyond two hour digits (``_canonical_hours``). ``trips``, the
calendars and every other member are copied unchanged (the direction-split
decision and the feed's date span are feed-wide and read them), and
``shapes.txt``, which the loader never reads, is left out. The cut uses the area
grown by ~10 cm, so a stop on the boundary is never lost to a last-digit
difference between two float parsers; the loader's own exact test still decides
which stops it emits.
"""

from __future__ import annotations

import csv
import shutil
import zipfile
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import shapely
from shapely.geometry.base import BaseGeometry

_MARGIN_DEG = 1e-6
# The stop_times columns anything downstream reads: the loader, its legacy
# counters (pickup_type: legacy_corrected) and gtfs-kit's stop statistics and
# frequency expansion. The optional rest (stop_headsign, shape_dist_traveled,
# timepoint, the continuous_* fields) is the bulk of a city feed's memory.
_STOP_TIMES_COLUMNS = (
    "trip_id",
    "arrival_time",
    "departure_time",
    "stop_id",
    "stop_sequence",
    "pickup_type",
    "drop_off_type",
)
# 1 MiB: the reader parses blocks ahead on every core; 16 MiB blocks held ~0.4 GB
# more on a city feed, for 0.6 s less on Rome.
_BLOCK_BYTES = 2**20


def area_slim_zip(
    path: Path, area: BaseGeometry, dest: Path
) -> tuple[Path, frozenset[str]]:
    """Write ``dest``: ``path`` with only the ``stop_times`` rows of trips that
    call inside ``area``, and no ``shapes.txt``. Also returns the trips that have
    a ``stop_times`` row with neither time anywhere in the feed, which the
    loader's ``interpolated`` flag reports feed-wide."""
    with zipfile.ZipFile(path) as src:
        names = {info.filename.rsplit("/", 1)[-1]: info for info in src.infolist()}
        area_stops = _area_stop_ids(src, names["stops.txt"], area.buffer(_MARGIN_DEG))
        member = names["stop_times.txt"]
        trips = set[str]()
        for batch in _batches(src, member, ("trip_id", "stop_id")):
            hit = pc.is_in(batch.column("stop_id"), value_set=area_stops)
            trips.update(pc.unique(batch.column("trip_id").filter(hit)).to_pylist())
        kept = pa.array(sorted(trips), type=pa.string())
        blank_trips = set[str]()
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
            for name, info in names.items():
                if name in ("shapes.txt", "stop_times.txt"):
                    continue
                with src.open(info) as fin, out.open(name, "w") as fout:
                    shutil.copyfileobj(fin, fout, 2**20)
            with out.open("stop_times.txt", "w") as raw:
                header = [c for c in _header(src, member) if c in _STOP_TIMES_COLUMNS]
                timed = {"arrival_time", "departure_time"} <= set(header)
                # pyarrow's writer: no Python string per value (writing them through
                # csv.writer left ~1 GB with the allocator on a city feed).
                writer: pacsv.CSVWriter | None = None
                for batch in _batches(src, member, tuple(header)):
                    if timed:
                        blank = pc.and_(
                            pc.equal(batch.column("arrival_time"), ""),
                            pc.equal(batch.column("departure_time"), ""),
                        )
                        blank_trips.update(
                            pc.unique(batch.column("trip_id").filter(blank)).to_pylist()
                        )
                    rows = batch.filter(
                        pc.is_in(batch.column("trip_id"), value_set=kept)
                    )
                    for name in ("arrival_time", "departure_time"):
                        if name in header:
                            at = rows.schema.get_field_index(name)
                            rows = rows.set_column(
                                at, name, _canonical_hours(rows.column(name))
                            )
                    if writer is None:
                        writer = pacsv.CSVWriter(raw, rows.schema)
                    writer.write_table(rows)
                if writer is None:
                    raw.write((",".join(header) + "\n").encode())
                else:
                    writer.close()
    return dest, frozenset(blank_trips)


def _canonical_hours(times: pa.ChunkedArray) -> pa.ChunkedArray:
    """``times`` with no leading zero beyond two hour digits (``010:00:00`` →
    ``10:00:00``, ``0025:30:00`` → ``25:30:00``), the form the window's bounds are
    stored in (``TimeOfDayWindow``). gtfs-kit and pandas read both alike; legacy's
    counter compares times as text and read ``010:00:00`` as before ``07:00:00``.
    A one-digit hour (``7:15:00``, which GTFS allows) is left as written: legacy
    GHSCI loses it, and ``legacy_corrected`` reads it."""
    return pc.replace_substring_regex(times, pattern=r"^0+(\d{2,}:)", replacement=r"\1")


def _header(src: zipfile.ZipFile, info: zipfile.ZipInfo) -> list[str]:
    """A member's field names, stripped: GTFS asks for no spaces around them,
    some publishers add them, and gtfs-kit (like the canonical validator) strips
    them, so the cut must too."""
    with src.open(info) as fh:
        first = fh.readline().decode("utf-8-sig").rstrip("\r\n")
    return [name.strip() for name in next(csv.reader([first]))]


def _batches(
    src: zipfile.ZipFile, info: zipfile.ZipInfo, columns: tuple[str, ...]
) -> Iterator[pa.Table]:
    """``columns`` of a member as strings, block by block. Empty fields stay
    empty strings, as pandas reads them as blanks (NaN) and so must this."""
    header = _header(src, info)
    with src.open(info) as fh:
        reader = pacsv.open_csv(
            fh,
            read_options=pacsv.ReadOptions(
                column_names=header, skip_rows=1, block_size=_BLOCK_BYTES
            ),
            convert_options=pacsv.ConvertOptions(
                column_types={name: pa.string() for name in header},
                include_columns=list(columns),
                strings_can_be_null=False,
                quoted_strings_can_be_null=False,
            ),
        )
        for batch in reader:
            yield pa.Table.from_batches([batch])


def _area_stop_ids(
    src: zipfile.ZipFile, info: zipfile.ZipInfo, area: BaseGeometry
) -> pa.Array:
    ids: list[str] = []
    lon: list[float] = []
    lat: list[float] = []
    for batch in _batches(src, info, ("stop_id", "stop_lon", "stop_lat")):
        for stop_id, x, y in zip(
            *(batch.column(c).to_pylist() for c in ("stop_id", "stop_lon", "stop_lat")),
            strict=True,
        ):
            try:
                lon.append(float(x))
                lat.append(float(y))
            except ValueError:
                continue
            ids.append(stop_id)
    if not ids:
        return pa.array([], type=pa.string())
    shapely.prepare(area)
    inside = shapely.intersects_xy(area, np.asarray(lon), np.asarray(lat))
    return pa.array([ids[i] for i in np.flatnonzero(inside)], type=pa.string())
