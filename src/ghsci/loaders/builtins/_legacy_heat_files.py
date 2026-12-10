"""The legacy heat method's one large file: OpenStreetMap's water polygons, from which
it takes each cell's land share (``ghsci.imagery.legacy_heat_inputs.land_share``).

864 MB for the whole world, downloaded once per machine into the shared download cache
and read by bounding box from inside its zip. The file has no version and is rebuilt
daily, so the day of the download is kept beside it: two machines that downloaded on
different days can differ at a coast that was edited in between.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import httpx

from ghsci._hashing import sha256_file, tagged_digest
from ghsci.loaders._download import download_to_file
from ghsci.loaders.types import LoaderContext
from ghsci.retrying import RetryPolicy, retry_transient

#: © OpenStreetMap contributors, ODbL 1.0 (https://osmdata.openstreetmap.de/data/water-polygons.html).
WATER_URL = "https://osmdata.openstreetmap.de/download/water-polygons-split-4326.zip"
_ZIP = "water-polygons-split-4326.zip"
_SHAPEFILE = "water-polygons-split-4326/water_polygons.shp"
_DAY = "downloaded_on.txt"
_KIND = "osm_water_polygons"
_TIMEOUT_S = 120.0
_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def water_polygons(ctx: LoaderContext) -> tuple[str, str]:
    """The water polygons as a path GDAL reads from inside the kept zip, and the day
    (ISO) they were downloaded. Downloaded when absent, and again only when the
    operator asks for fresh sources: a repair rebuilds outputs, not this."""
    from ghsci.loaders import _artifact_cache as ac

    def build(staging: Path) -> None:
        retry_transient(
            lambda: download_to_file(
                WATER_URL,
                staging / _ZIP,
                timeout_s=_TIMEOUT_S,
                label="water polygons",
            ),
            policy=_RETRY,
            retry_on=httpx.TransportError,
        )
        (staging / _DAY).write_text(_today())

    key = ac.fingerprint(_KIND, WATER_URL)
    cached = ac.get_or_build_cached(
        ctx,
        ac.durable_base(ctx, _KIND, tier=1) / key[:16],
        [_ZIP, _DAY],
        build,
        artifact_key=key,
        artifact_kind=_KIND,
        producer="ghsci.loaders.urban_heat",
        producer_version="1",
        input_manifest={"url": WATER_URL},
        force=ctx.source_update_mode == "force_redownload",
    )
    return (
        f"/vsizip/{cached.root_path / _ZIP}/{_SHAPEFILE}",
        (cached.root_path / _DAY).read_text(),
    )


@cache
def _digest(zip_path: Path, size: int, mtime_ns: int) -> str:
    del size, mtime_ns  # in the key: a file downloaded again is hashed again
    return sha256_file(zip_path)


def water_identity(ctx: LoaderContext) -> tuple[str, str]:
    """``water_polygons``' path and the identity a pin holds: the day of the download
    and the SHA-256 of the kept zip, hashed once per process per file."""
    path, day = water_polygons(ctx)
    zip_path = Path(path.removeprefix("/vsizip/").split(f"/{_SHAPEFILE}")[0])
    stat = zip_path.stat()
    return path, tagged_digest(
        _KIND, day, _digest(zip_path, stat.st_size, stat.st_mtime_ns)
    )
