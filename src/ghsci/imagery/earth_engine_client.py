"""The one Earth Engine client: credentials from the server settings, retried requests.

Earth Engine is reached only through ``info`` (and ``cells`` on it), ``asset`` and
``computed`` (read by ``pixels``). Each starts the session
on first use from ``DeploymentConfig().earth_engine``; without it they raise
``EarthEngineUnavailable`` naming the settings to fill in. The key file is read by
Earth Engine's own library, and nothing here puts its contents, or the text of an
error that might carry them, in a message.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Sequence
from time import monotonic
from typing import Any

import ee
import httplib2
import numpy as np
import numpy.typing as npt
from rasterio.io import MemoryFile

from ghsci._ndvi_overlap import request_image
from ghsci.imagery.grid import Grid
from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.settings.deployment import DeploymentConfig

#: What an image holds where it has no value, once unmasked for export.
NO_DATA = -9999.0

#: How long one request may stay silent. Earth Engine itself ends an interactive
#: request after five minutes, so this cuts only one that will never be answered.
REQUEST_LIMIT_SECONDS = 6 * 60.0

#: Whole requests are retried: a quota blip or a dropped connection would otherwise
#: fail a city-year that the next attempt serves. This is the only retrying: the
#: library's own is turned off, or each attempt here would be six waits.
EE_RETRY = RetryPolicy(max_attempts=9, initial_delay_seconds=5.0)

#: No new attempt once a request has been tried for this long: nine quick refusals
#: are a few minutes, nine silent requests would be an hour.
_RETRY_SECONDS = 20 * 60.0

_TRANSIENT = re.compile(
    r"\b(429|500|502|503|504)\b|quota|rate limit|too many requests|timed? ?out|try again|"
    r"internal error|connection",
    re.IGNORECASE,
)

#: The most features Earth Engine lists in one answer ("Collection query aborted
#: after accumulating over 5000 elements"): ``cells`` asks for its squares in parts.
_MAX_LISTED = 5000

#: Earth Engine's metres per degree, to give a scale for a grid in degrees.
_M_PER_DEGREE = 111319.49079327357

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_connected = False


class EarthEngineUnavailable(RuntimeError):
    """Earth Engine cannot be used: not configured, not reachable, or it refused."""


class _Transient(Exception):
    """An Earth Engine failure worth another attempt."""


class _Exhausted(Exception):
    """A transient failure with no time left for another attempt."""


def connect() -> None:
    """Start the session once per process; raise ``EarthEngineUnavailable`` if unset."""
    global _connected
    with _lock:
        if _connected:
            return
        settings = DeploymentConfig().earth_engine
        key_file, project = settings.service_account_key_file, settings.project
        missing = [
            name
            for name, value in (
                ("GHSCI_EARTH_ENGINE__PROJECT", project),
                ("GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE", key_file),
            )
            if value is None
        ]
        if key_file is None or project is None:
            raise EarthEngineUnavailable(
                "Earth Engine is not configured on this server: set "
                + " and ".join(missing)
                + "."
            )
        if not key_file.is_file():
            raise EarthEngineUnavailable(
                f"The Earth Engine key file {key_file} does not exist "
                "(GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE)."
            )
        try:
            credentials = ee.ServiceAccountCredentials(None, key_file=str(key_file))
            # Set before the session starts, whose own requests need the limit too.
            # ``ee.data.setDeadline`` works only on a started one.
            ee.data._get_state().deadline_ms = int(REQUEST_LIMIT_SECONDS * 1000)
            ee.data.setMaxRetries(0)
            _retried(lambda: ee.Initialize(credentials=credentials, project=project))
        except Exception as exc:
            # The cause is left out of the message and the chain: it may quote the key.
            cause = exc.__cause__ if isinstance(exc, (_Transient, _Exhausted)) else exc
            raise EarthEngineUnavailable(
                f"Could not start Earth Engine with key file {key_file} for project "
                f"{project} ({type(cause).__name__})."
            ) from None
        _connected = True


def _retried[T](call: Callable[[], T]) -> T:
    """Run ``call``, retrying transient failures; the last one is raised as
    ``_Transient`` or ``_Exhausted`` (its cause the failure), anything else as it
    came."""
    started = monotonic()

    def failed(message: str) -> Exception:
        spent = monotonic() - started >= _RETRY_SECONDS
        return (_Exhausted if spent else _Transient)(message)

    def attempt() -> T:
        try:
            return call()
        except ee.EEException as exc:
            # The message leaves out the HTTP status of the error it translates.
            status = getattr(exc.__context__, "status_code", 0)
            if status == 429 or status >= 500 or _TRANSIENT.search(str(exc)):
                raise failed(str(exc)) from exc
            raise
        except (OSError, httplib2.HttpLib2Error) as exc:
            # ee.data translates only HTTP errors; a dropped connection or a timeout
            # reaches here as the transport raised it.
            raise failed(f"{type(exc).__name__}: {exc}") from exc

    return retry_transient(
        attempt,
        policy=EE_RETRY,
        retry_on=_Transient,
        # The failure's type only: its text may quote the key.
        on_retry=lambda number, exc, delay: _log.warning(
            "Earth Engine request failed (%s), attempt %d of %d; next in %.0f s",
            type(exc.__cause__).__name__,
            number,
            EE_RETRY.max_attempts,
            delay,
        ),
    )


def _request[T](call: Callable[[], T]) -> T:
    """Run an Earth Engine call, retrying transient failures, naming refusals."""
    try:
        return _retried(call)
    except (_Transient, _Exhausted, ee.EEException) as exc:
        raise EarthEngineUnavailable(str(exc)) from exc


def info(obj: Any) -> Any:
    """``obj.getInfo()`` on the connected session."""
    connect()
    return _request(obj.getInfo)


def asset(asset_id: str) -> dict[str, Any]:
    """``ee.data.getAsset(asset_id)`` on the connected session: an asset's metadata."""
    connect()
    return dict(_request(lambda: ee.data.getAsset(asset_id)))


def computed(image: Any, grid: Grid) -> bytes:
    """``image`` computed on ``grid``, as GeoTIFF bytes."""
    connect()
    scale_x, shear_x, translate_x, shear_y, scale_y, translate_y = tuple(
        grid.transform
    )[:6]
    request = {
        "expression": image,
        "fileFormat": "GEO_TIFF",
        "grid": {
            "dimensions": {"width": grid.width, "height": grid.height},
            "affineTransform": {
                "scaleX": scale_x,
                "shearX": shear_x,
                "translateX": translate_x,
                "shearY": shear_y,
                "scaleY": scale_y,
                "translateY": translate_y,
            },
            "crsCode": grid.crs,
        },
    }
    return bytes(_request(lambda: ee.data.computePixels(request)))


def cells(image: Any, grid: Grid, bands: Sequence[str]) -> npt.NDArray[np.float64]:
    """``image``'s ``bands`` on ``grid``, float64, (bands, rows, columns), as legacy
    reads its cells (``legacy:2121``): ``reduceRegions`` with the mean over each of
    the grid's squares, at its scale in metres on its CRS's own lattice (where the
    grid must lie); NaN where a band has no value. Earth Engine can answer a stated
    pixel transform differently for the same cells (Djibouti's Sentinel-2 season),
    so none is given. The squares go in parts of at most ``_MAX_LISTED``; each
    square's mean is its own, so the parts change no value."""
    from pyproj import CRS

    for corner in (grid.west, grid.north):
        if abs(corner / grid.res - round(corner / grid.res)) > 1e-6:
            raise ValueError(f"{grid} is off its CRS's own lattice")
    metres = grid.res * (_M_PER_DEGREE if CRS(grid.crs).is_geographic else 1.0)
    connect()
    rows, columns = grid.shape
    squares = [
        ee.Feature(
            ee.Geometry.Rectangle(
                [
                    grid.west + c * grid.res,
                    grid.north - (r + 1) * grid.res,
                    grid.west + (c + 1) * grid.res,
                    grid.north - r * grid.res,
                ],
                grid.crs,
                False,
            ),
            {"i": r * columns + c},
        )
        for r in range(rows)
        for c in range(columns)
    ]
    read = np.full((len(bands), rows * columns), np.nan)
    for start in range(0, len(squares), _MAX_LISTED):
        found = info(
            image.reduceRegions(
                collection=ee.FeatureCollection(squares[start : start + _MAX_LISTED]),
                reducer=ee.Reducer.mean().forEach(list(bands)),
                crs=grid.crs,
                scale=metres,
            )
        )
        for feature in found["features"]:
            values = feature["properties"]
            for b, band in enumerate(bands):
                if values.get(band) is not None:
                    read[b, values["i"]] = values[band]
    return read.reshape(len(bands), rows, columns)


def pixels(image: Any, grid: Grid, *, values: Sequence[int]) -> npt.NDArray[np.float64]:
    """``image``'s bands on ``grid``, float64, (bands, rows, columns): the bands at
    ``values`` (0-based) are NaN where they hold ``NO_DATA``; the others, masks and
    counts, are as Earth Engine wrote them."""
    with (
        MemoryFile(request_image(lambda: computed(image, grid))) as memory,
        memory.open() as src,
    ):
        read: npt.NDArray[np.float64] = src.read().astype(np.float64)
    for band in values:
        read[band][read[band] == NO_DATA] = np.nan
    return read
