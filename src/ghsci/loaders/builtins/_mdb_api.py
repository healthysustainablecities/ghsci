"""The Mobility Database API, for the one thing the keyless catalogue lacks: a
feed's earlier copies (its datasets), so a study of an earlier year can pin the
copy of that year.

Optional: used only when the deployment has a refresh token
(``GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN``, free with a Mobility Database
account). The refresh token buys an access token (``POST /v1/tokens``, valid an
hour, reused here for 50 minutes); requests go through ``open_public`` like every
other GTFS request, one a second at most. Every reply is read through a model,
so one of another shape is a ``ValueError``, never a crash further on.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from ghsci.loaders._download import open_public

_BASE = "https://api.mobilitydatabase.org/v1"
_TOKEN_REUSE_S = 50 * 60
_MIN_GAP_S = 1.0
_TIMEOUT_S = 20.0
# 500 datasets of a feed are about 300 KB.
_MAX_BODY_BYTES = 16 * 2**20

_lock = threading.Lock()
_access: dict[str, tuple[str, float]] = {}
_last_request = 0.0


class Dataset(BaseModel):
    """One copy of a feed, as the Mobility Database downloaded it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    downloaded_at: str | None
    sha256: str | None
    service_start: str | None
    """First service date, ``YYYYMMDD``."""
    service_end: str | None
    size_bytes: int | None


class _Token(BaseModel):
    """A ``POST /v1/tokens`` reply: the field read (the API sends more)."""

    model_config = ConfigDict(extra="ignore", strict=True)

    access_token: str = Field(min_length=1)


class _DatasetRow(BaseModel):
    """One row of a ``GET /v1/gtfs_feeds/{id}/datasets`` reply: the fields read."""

    model_config = ConfigDict(extra="ignore", strict=True)

    id: str = Field(min_length=1)
    downloaded_at: str | None = None
    hash: str | None = None
    service_date_range_start: str | None = None
    service_date_range_end: str | None = None
    zipped_folder_size_mb: float | None = Field(default=None, ge=0)


_TOKEN: TypeAdapter[_Token] = TypeAdapter(_Token)
_ROWS: TypeAdapter[list[_DatasetRow]] = TypeAdapter(list[_DatasetRow])


def datasets(
    feed_id: str, refresh_token: str, *, transport: Any = None
) -> list[Dataset]:
    """Every copy of ``feed_id`` the Mobility Database holds, newest first. An
    access token the API no longer accepts is dropped and bought again, once."""

    def read() -> Any:
        access = _access_token(refresh_token, transport)
        return _request(
            f"{_BASE}/gtfs_feeds/{feed_id}/datasets?latest=false&limit=500",
            transport=transport,
            headers={
                "Authorization": f"Bearer {access}",
                "Accept": "application/json",
            },
        )

    try:
        body = read()
    except _Unauthorized:
        _access.pop(refresh_token, None)
        body = read()
    return [
        Dataset(
            id=row.id,
            downloaded_at=row.downloaded_at,
            sha256=row.hash,
            service_start=_ymd(row.service_date_range_start),
            service_end=_ymd(row.service_date_range_end),
            size_bytes=round(row.zipped_folder_size_mb * 2**20)
            if row.zipped_folder_size_mb is not None
            else None,
        )
        for row in _reply(_ROWS, body, "datasets")
    ]


class _Unauthorized(RuntimeError):
    """HTTP 401: the token was not accepted."""


def _access_token(refresh_token: str, transport: Any) -> str:
    cached = _access.get(refresh_token)
    if cached is not None and cached[1] > time.monotonic():
        return cached[0]
    body = _request(
        f"{_BASE}/tokens",
        transport=transport,
        method="POST",
        headers={"Content-Type": "application/json"},
        content=json.dumps({"refresh_token": refresh_token}).encode(),
    )
    token = _reply(_TOKEN, body, "token").access_token
    _access[refresh_token] = (token, time.monotonic() + _TOKEN_REUSE_S)
    return token


def _reply[T](adapter: TypeAdapter[T], body: Any, what: str) -> T:
    try:
        return adapter.validate_python(body)
    except ValidationError as exc:
        # Not chained, and the reply left out: a token reply holds one.
        raise ValueError(
            f"Mobility Database API answered a {what} reply of another shape "
            f"({exc.error_count()} problem(s))"
        ) from None


def _request(url: str, *, transport: Any, **options: Any) -> Any:
    global _last_request
    # The next free slot is taken under the lock and waited for outside it: a
    # caller waiting its turn holds no other caller up.
    with _lock:
        start = max(time.monotonic(), _last_request + _MIN_GAP_S)
        _last_request = start
    wait = start - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    with open_public(
        url,
        timeout_s=_TIMEOUT_S,
        transport=transport,
        deadline=time.monotonic() + _TIMEOUT_S,
        **options,
    ) as response:
        if response.status_code != 200:
            raise (_Unauthorized if response.status_code == 401 else RuntimeError)(
                f"Mobility Database API answered HTTP {response.status_code}"
            )
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > _MAX_BODY_BYTES:
                raise RuntimeError("Mobility Database API answered too much")
        return json.loads(body)


def _ymd(value: str | None) -> str | None:
    """``2024-02-08T00:00:00Z`` (or a bare date) as ``20240208``."""
    if not value or len(value) < 10:
        return None
    return value[:10].replace("-", "")
