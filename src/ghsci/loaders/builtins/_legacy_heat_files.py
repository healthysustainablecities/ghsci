"""The legacy heat method's one large file: OpenStreetMap's water polygons, from which
it takes each cell's land share (``ghsci.imagery.legacy_heat_inputs.land_share``).

864 MB for the whole world, downloaded once per machine into the shared download cache
and read by bounding box from inside its zip. The file has no version and is rebuilt
daily, so the day of the download is kept beside it: two machines that downloaded on
different days can differ at a coast that was edited in between.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from zipfile import ZipFile

import httpx

from ghsci._abort import raise_if_aborted
from ghsci._hashing import sha256_file, tagged_digest
from ghsci.loaders._download import download_to_file
from ghsci.loaders.types import LoaderContext
from ghsci.retrying import RetryPolicy, retry_transient

#: © OpenStreetMap contributors, ODbL 1.0 (https://osmdata.openstreetmap.de/data/water-polygons.html).
WATER_URL = "https://osmdata.openstreetmap.de/download/water-polygons-split-4326.zip"
_ZIP = "water-polygons-split-4326.zip"
_SHAPEFILE = "water-polygons-split-4326/water_polygons.shp"
_DAY = "downloaded_on.txt"
KIND = "osm_water_polygons"
_TIMEOUT_S = 120.0
_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def water_polygons(ctx: LoaderContext) -> tuple[str, str]:
    """The water polygons as a path GDAL reads from inside the kept zip, and the day
    (ISO) they were downloaded. Downloaded when absent, never again here: fresh
    sources are downloaded when the source is resolved, and the run reads that copy,
    the one its pin names."""
    from ghsci.loaders import _artifact_cache as ac

    return water_polygons_at(
        ac.durable_base(ctx, KIND, tier=1),
        cache_enabled=ctx.cache_enabled,
        cache_catalog_path=ctx.cache_catalog_path,
        force=False,
    )


def _slot(base: Path) -> tuple[str, Path]:
    from ghsci.loaders import _artifact_cache as ac

    key = ac.fingerprint(KIND, WATER_URL)
    return key, base / key[:16]


def kept_water_polygons(
    base: Path, *, cache_enabled: bool, cache_catalog_path: Path | None
) -> tuple[str, str] | None:
    """``water_polygons_at`` when the file is already there, else ``None``."""
    from ghsci.loaders import _artifact_cache as ac

    key, landing = _slot(base)
    found = ac.lookup_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=landing,
        artifact_key=key,
    )
    if found is None:
        return None
    return (
        f"/vsizip/{found.root_path / _ZIP}/{_SHAPEFILE}",
        (found.root_path / _DAY).read_text(),
    )


def water_polygons_at(
    base: Path, *, cache_enabled: bool, cache_catalog_path: Path | None, force: bool
) -> tuple[str, str]:
    """``water_polygons`` kept under ``base``, the shared download store's folder for
    them: what resolving a source reads, with no run's context."""
    from ghsci.loaders import _artifact_cache as ac

    key, landing = _slot(base)

    def backoff(delay: float) -> None:
        while delay > 0:
            raise_if_aborted()
            time.sleep(min(delay, 0.25))
            delay -= 0.25
        raise_if_aborted()

    def build(staging: Path) -> None:
        raise_if_aborted()
        retry_transient(
            lambda: download_to_file(
                WATER_URL,
                staging / _ZIP,
                timeout_s=_TIMEOUT_S,
                label="water polygons",
            ),
            policy=_RETRY,
            retry_on=httpx.TransportError,
            sleep=backoff,
        )
        # Reject truncated downloads and bad CRCs before publishing a shared
        # generation. Stream the shapefile components with bounded memory.
        with ZipFile(staging / _ZIP) as archive:
            for suffix in (".shp", ".shx", ".dbf"):
                name = _SHAPEFILE.removesuffix(".shp") + suffix
                with archive.open(name) as member:
                    while member.read(1024 * 1024):
                        raise_if_aborted()
        (staging / _DAY).write_text(_today())

    cached = ac.get_or_build_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=landing,
        members=[_ZIP, _DAY],
        build=build,
        artifact_key=key,
        artifact_kind=KIND,
        producer="ghsci.loaders.urban_heat",
        producer_version="1",
        input_manifest={"url": WATER_URL},
        force=force,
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
    return identity_of(*water_polygons(ctx))


def identity_of(path: str, day: str) -> tuple[str, str]:
    """``path`` (as ``water_polygons`` gives it) and its identity."""
    return path, tagged_digest(KIND, day, content_sha256_of(path))


def content_sha256_of(path: str) -> str:
    """The SHA-256 of the kept zip ``path`` reads, hashed once per process per file."""
    zip_path = Path(path.removeprefix("/vsizip/").split(f"/{_SHAPEFILE}")[0])
    stat = zip_path.stat()
    return _digest(zip_path, stat.st_size, stat.st_mtime_ns)
