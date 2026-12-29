"""``/api/v1/uploads`` — accept a client file and store it under the
operator-controlled ``uploads_dir`` so config (e.g. ``region.path``) can
reference it.

Constraints are enforced **server-side and authoritatively** against the
requested **profile** (see ``ghsci.api.upload_profiles``):

- the file type (extension) must be in the profile's allowlist, and its first
  bytes must match the profile's signatures where it has any;
- a ``.zip`` gets the GTFS archive checks before it is kept, and a vector or
  raster file the content check every run makes (``uploads.content_problem``);
- the server chooses the on-disk name (a uuid), so the client filename can't
  cause path traversal.

Every size limit holds **as the bytes arrive** (plan SEC-5). The body is read
from the request stream (``ghsci.api.multipart_stream``), not parsed into a
form first: FastAPI's ``UploadFile`` spools the whole file into ``/tmp`` on the
root disk before the route runs. The file is written straight to its place
under the uploads root, and the read stops at the first byte past any of:

- the profile's ``max_size_bytes`` (413 ``payload_too_large``);
- the account's ``storage.uploads_quota_bytes`` (413 ``upload_quota_exceeded``);
- the volume's free space less ``storage.uploads_reserve_bytes`` (507
  ``upload_storage_full``).

A declared ``Content-Length`` past one of them is refused before the body is
read at all. An account may start ``storage.uploads_per_hour`` uploads an hour.

This route is exempt from ``BodySizeLimitMiddleware`` (which buffers the whole
body in memory for the small-JSON API surface).
"""

from __future__ import annotations

import errno
import shutil
import threading
import uuid
import zipfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import anyio
from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.auth_errors import RateLimitedProblem
from ghsci.api.dependencies import get_deployment
from ghsci.api.errors import (
    PayloadTooLargeError,
    ProblemError,
    UploadContentRejectedError,
    UploadQuotaExceededError,
    UploadRejectedError,
    UploadStorageFullError,
)
from ghsci.api.maintenance_service import dir_size
from ghsci.api.multipart_stream import receive_file
from ghsci.api.openapi import problem_responses
from ghsci.api.upload_profiles import (
    UPLOAD_PROFILES,
    UploadProfile,
    UploadProfileInfo,
    public_profiles,
)
from ghsci.auth.errors import RateLimitedError
from ghsci.auth.ratelimit import RequestRateLimiter
from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused, check_feed_zip
from ghsci.uploads import content_problem, user_uploads_root

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])

#: What a form adds around its file: the boundaries and the part's headers. A
#: declared length this much over a limit is refused before the body is read.
_FORM_ENVELOPE_BYTES = 128 * 1024

#: The request body, as the browser's ``FormData`` sends it. Declared here
#: because the route reads the stream itself rather than taking ``UploadFile``.
_REQUEST_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {
                        "type": "string",
                        "contentMediaType": "application/octet-stream",
                        "title": "File",
                    }
                },
                "title": "Body_upload_api_v1_uploads_post",
            }
        }
    },
}


class UploadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    """Absolute server path under ``uploads_dir`` — assign to ``region.path``."""
    filename: str
    size_bytes: int
    kind: str
    fits_worldwide_grid: bool | None = None
    """Whether a population raster has the cells of the worldwide grids (GHS-POP's
    100 m, World Mollweide), which take no other. ``None`` for any other kind."""


@router.get("/profiles", status_code=status.HTTP_200_OK)
def list_profiles() -> dict[str, UploadProfileInfo]:
    """The accepted file types + size caps per upload kind — the read-only
    single source the web file-upload component configures itself from."""
    return public_profiles()


def _fits_worldwide_grid(path: Path) -> bool:
    """By the checks the run makes of a raster on a worldwide grid."""
    import rasterio
    from rasterio.errors import RasterioIOError

    from ghsci.loaders.builtins._population_dataset_registry import (
        get_population_dataset,
    )
    from ghsci.loaders.builtins._raster_grid_canonical import certification_mismatch
    from ghsci.loaders.builtins._raster_preflight import validate_raster_source

    certification = get_population_dataset("ghs_pop_2023a")
    try:
        with rasterio.open(path) as raster:
            profile = validate_raster_source(raster, band=1, source_path=path.name)
    except (ValueError, RasterioIOError):  # not a raster the run could read either
        return False
    mismatch = certification_mismatch(certification, profile.crs, profile.transform)
    return mismatch is None


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _limiter(request: Request, per_hour: int) -> RequestRateLimiter:
    """One per app, made on first use. Process-local like the other request
    limiters; nginx's ``limit_req`` is the layer that survives a restart."""
    limiter: RequestRateLimiter | None = getattr(
        request.app.state, "upload_limiter", None
    )
    if limiter is None:
        limiter = RequestRateLimiter(max_requests=per_hour, window_s=3600)
        request.app.state.upload_limiter = limiter
    return limiter


class _UploadAdmission:
    """Single-process admission: one upload per owner, short serialized writes."""

    def __init__(self) -> None:
        self.owners: dict[Path, tuple[anyio.Lock, int]] = {}
        self.disk = threading.Lock()

    @asynccontextmanager
    async def owner(self, root: Path) -> AsyncIterator[None]:
        lock, users = self.owners.get(root, (anyio.Lock(), 0))
        self.owners[root] = (lock, users + 1)
        try:
            try:
                with anyio.fail_after(2):
                    await lock.acquire()
            except TimeoutError as exc:
                raise RateLimitedProblem(1) from exc
            try:
                yield
            finally:
                lock.release()
        finally:
            _, users = self.owners[root]
            if users == 1:
                del self.owners[root]
            else:
                self.owners[root] = (lock, users - 1)


class _Destination:
    """The file part, written to its final path as it arrives and held to the
    upload's limits: ``(bytes, refusal)`` pairs, checked in order."""

    def __init__(
        self,
        root: Path,
        profile: UploadProfile,
        limits: list[tuple[int, Callable[[], ProblemError]]],
        disk_lock: threading.Lock,
        reserve_bytes: int,
    ) -> None:
        self._root = root
        self._profile = profile
        self._limits = limits
        self._disk_lock = disk_lock
        self._reserve_bytes = reserve_bytes
        self._signature_bytes = max(map(len, profile.signatures), default=0)
        self._head = b""
        self._out: IO[bytes] | None = None
        self.path: Path | None = None
        self.filename = ""
        self.ext = ""
        self.size = 0
        self.complete = False

    def open(self, filename: str) -> None:
        ext = Path(filename).suffix.lower()
        if ext not in self._profile.extensions:
            allowed = ", ".join(sorted(self._profile.extensions))
            raise UploadRejectedError(
                f"{ext or 'no'} extension is not accepted for "
                f"{self._profile.kind}; allowed: {allowed}."
            )
        self.filename, self.ext = filename, ext
        self.path = self._root / f"{uuid.uuid4().hex}{ext}"
        self._out = self.path.open("wb")

    def write(self, data: bytes) -> None:
        assert self._out is not None
        self.size += len(data)
        for limit, refusal in self._limits:
            if self.size > limit:
                raise refusal()
        if len(self._head) < self._signature_bytes:
            self._head += data[: self._signature_bytes - len(self._head)]
            if len(self._head) == self._signature_bytes:
                self._check_signature()
        with self._disk_lock:
            if len(data) > _free_bytes(self._root) - self._reserve_bytes:
                raise UploadStorageFullError()
            self._out.write(data)
            # Make the next uploader's disk usage measurement see this write.
            self._out.flush()

    def close(self) -> None:
        assert self._out is not None
        if len(self._head) < self._signature_bytes:
            self._check_signature()  # shorter than any signature: refused
        self._out.close()
        self.complete = True

    def _check_signature(self) -> None:
        if not any(self._head.startswith(sig) for sig in self._profile.signatures):
            raise UploadContentRejectedError(self._profile.kind, self.ext)

    def discard(self) -> None:
        if self._out is not None:
            # Closing a buffered stream can repeat the disk-full error that
            # caused refusal. The rejected file must still be unlinked.
            with suppress(OSError):
                self._out.close()
        if self.path is not None:
            self.path.unlink(missing_ok=True)


def _check_archive(path: Path) -> None:
    """The GTFS archive checks, for every zip upload: a zip that would unpack
    like a bomb is refused before it is kept, not when a run first opens it."""
    try:
        check_feed_zip(path)
    except zipfile.BadZipFile as exc:
        raise UploadRejectedError("this .zip file is not a zip archive") from exc
    except GtfsFeedRefused as exc:
        raise UploadRejectedError(str(exc)) from exc


def _declared_length(request: Request) -> int | None:
    try:
        return int(request.headers["content-length"])
    except (KeyError, ValueError):
        return None


@router.post(
    "",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(413, 429, 507),
    openapi_extra={"requestBody": _REQUEST_BODY},
)
async def upload(
    request: Request,
    kind: str = Query(..., description="Upload profile (e.g. region_boundary)"),
) -> UploadResponse:
    deployment = get_deployment(request)
    storage = getattr(deployment, "storage", None)
    uploads_dir = getattr(storage, "uploads_dir", None)
    if storage is None or uploads_dir is None:
        raise UploadRejectedError(
            "file uploads are disabled — set GHSCI_STORAGE__UPLOADS_DIR to the "
            "directory uploaded files should be stored under."
        )

    owner = request_owner_id(request)
    client = request.client.host if request.client else "-"
    try:
        _limiter(request, storage.uploads_per_hour).record(
            owner or client, datetime.now(UTC)
        )
    except RateLimitedError as exc:
        raise RateLimitedProblem(exc.retry_after_s) from exc

    profile = UPLOAD_PROFILES.get(kind)
    if profile is None:
        known = ", ".join(sorted(UPLOAD_PROFILES))
        raise UploadRejectedError(f"unknown upload kind {kind!r}; known: {known}")

    # Per-user root (21_MULTI_USER.md §6.1): uploads used to land in ONE flat
    # shared directory whose absolute path was handed to the client, so any
    # user who learned a path could reference another user's file. In
    # `disabled` mode there is no identity and this stays the legacy flat root.
    root = Path(user_uploads_root(uploads_dir, owner)).resolve()
    admission = getattr(request.app.state, "upload_admission", None)
    if admission is None:
        admission = _UploadAdmission()
        request.app.state.upload_admission = admission
    async with admission.owner(root):
        return await _store_upload(request, root, profile, admission)


async def _store_upload(
    request: Request, root: Path, profile: UploadProfile, admission: _UploadAdmission
) -> UploadResponse:
    deployment = get_deployment(request)
    assert deployment is not None
    storage = deployment.storage
    await run_in_threadpool(root.mkdir, parents=True, exist_ok=True)

    quota: int | None = storage.uploads_quota_bytes
    # The usage page's measure, so the quota enforced is the usage shown.
    used = 0 if quota is None else await run_in_threadpool(dir_size, root)
    room = await run_in_threadpool(_free_bytes, root) - storage.uploads_reserve_bytes
    limits: list[tuple[int, Callable[[], ProblemError]]] = [
        (profile.max_size_bytes, lambda: PayloadTooLargeError(profile.max_size_bytes))
    ]
    if quota is not None:
        limits.append(
            (
                quota - used,
                lambda: UploadQuotaExceededError(used_bytes=used, quota_bytes=quota),
            )
        )
    # Keep the initial per-file ceiling as well as rechecking shared free space
    # at each write; disk usage can increase but a request never expands its cap.
    limits.append((room, UploadStorageFullError))

    declared = _declared_length(request)
    if declared is not None:
        for limit, refusal in limits:
            if declared - _FORM_ENVELOPE_BYTES > limit:
                raise refusal()

    dest = _Destination(
        root, profile, limits, admission.disk, storage.uploads_reserve_bytes
    )
    try:
        await receive_file(
            request, dest, max_body_bytes=profile.max_size_bytes + _FORM_ENVELOPE_BYTES
        )
        if not dest.complete:
            raise UploadRejectedError("the upload ended before its file did")
        assert dest.path is not None
        if dest.ext == ".zip":
            await run_in_threadpool(_check_archive, dest.path)
        elif await run_in_threadpool(content_problem, dest.path):
            raise UploadContentRejectedError(profile.kind, dest.ext)
    except BaseException as exc:
        # Never leave a partial, oversized or refused file behind.
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(dest.discard)
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise UploadStorageFullError() from exc
        if isinstance(exc, ClientDisconnect):
            # A closed tab, not a server fault: refused like any other upload
            # that ended early, not logged as an application error.
            raise UploadRejectedError("the upload was interrupted") from exc
        raise

    assert dest.path is not None
    return UploadResponse(
        path=str(dest.path),
        filename=dest.filename or dest.path.name,
        size_bytes=dest.size,
        kind=profile.kind,
        fits_worldwide_grid=await run_in_threadpool(_fits_worldwide_grid, dest.path)
        if profile.kind == "population_raster"
        else None,
    )
