"""The one Earth Engine client: credentials from the server settings, retried requests.

Earth Engine is reached only through ``info`` and ``geotiff``. Both start the session
on first use from ``DeploymentConfig().earth_engine``; without it they raise
``EarthEngineUnavailable`` naming the settings to fill in. The key file is read by
Earth Engine's own library, and nothing here puts its contents, or the text of an
error that might carry them, in a message.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import ee
import httplib2

from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.settings.deployment import DeploymentConfig

#: Whole requests are retried: a quota blip or a dropped connection would otherwise
#: fail a city-year that the next attempt serves.
EE_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)

_TRANSIENT = re.compile(
    r"\b(429|500|502|503|504)\b|quota|too many requests|timed? ?out|try again|"
    r"internal error|connection",
    re.IGNORECASE,
)

_lock = threading.Lock()
_connected = False


class EarthEngineUnavailable(RuntimeError):
    """Earth Engine cannot be used: not configured, not reachable, or it refused."""


class _Transient(Exception):
    """An Earth Engine failure worth another attempt."""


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
            _retried(lambda: ee.Initialize(credentials=credentials, project=project))
        except Exception as exc:
            # The cause is left out of the message and the chain: it may quote the key.
            cause = exc.__cause__ if isinstance(exc, _Transient) else exc
            raise EarthEngineUnavailable(
                f"Could not start Earth Engine with key file {key_file} for project "
                f"{project} ({type(cause).__name__})."
            ) from None
        _connected = True


def _retried[T](call: Callable[[], T]) -> T:
    """Run ``call``, retrying transient failures; the last one is raised as
    ``_Transient`` (its cause the failure), anything else as it came."""

    def attempt() -> T:
        try:
            return call()
        except ee.EEException as exc:
            if _TRANSIENT.search(str(exc)):
                raise _Transient(str(exc)) from exc
            raise
        except (OSError, httplib2.HttpLib2Error) as exc:
            # ee.data translates only HTTP errors; a dropped connection or a timeout
            # reaches here as the transport raised it.
            raise _Transient(f"{type(exc).__name__}: {exc}") from exc

    return retry_transient(attempt, policy=EE_RETRY, retry_on=_Transient)


def _request[T](call: Callable[[], T]) -> T:
    """Run an Earth Engine call, retrying transient failures, naming refusals."""
    try:
        return _retried(call)
    except (_Transient, ee.EEException) as exc:
        raise EarthEngineUnavailable(str(exc)) from exc


def info(obj: Any) -> Any:
    """``obj.getInfo()`` on the connected session."""
    connect()
    return _request(obj.getInfo)


def asset(asset_id: str) -> dict[str, Any]:
    """``ee.data.getAsset(asset_id)`` on the connected session: an asset's metadata."""
    connect()
    return dict(_request(lambda: ee.data.getAsset(asset_id)))


def geotiff(
    image: Any,
    crs: str,
    transform: tuple[float, float, float, float, float, float],
    width: int,
    height: int,
    dest: Path,
) -> None:
    """Write ``image`` on the given grid (rasterio's affine order) to ``dest`` as GeoTIFF."""
    connect()
    scale_x, shear_x, translate_x, shear_y, scale_y, translate_y = transform
    request = {
        "expression": image,
        "fileFormat": "GEO_TIFF",
        "grid": {
            "dimensions": {"width": width, "height": height},
            "affineTransform": {
                "scaleX": scale_x,
                "shearX": shear_x,
                "translateX": translate_x,
                "shearY": shear_y,
                "scaleY": scale_y,
                "translateY": translate_y,
            },
            "crsCode": crs,
        },
    }
    dest.write_bytes(_request(lambda: ee.data.computePixels(request)))
