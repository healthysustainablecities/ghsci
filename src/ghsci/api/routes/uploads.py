"""``/api/v1/uploads`` — accept a client file and store it under the
operator-controlled ``uploads_dir`` so config (e.g. ``region.path``) can
reference it.

Constraints are enforced **server-side and authoritatively** against the
requested **profile** (see ``ghsci.api.upload_profiles``):

- the file type (extension) must be in the profile's allowlist;
- the size is enforced **mid-stream** (counting bytes as they're written —
  never trusting a spoofable ``Content-Length``);
- the server chooses the on-disk name (a uuid), so the client filename can't
  cause path traversal.

This route is exempt from ``BodySizeLimitMiddleware`` (which buffers the whole
body in memory for the small-JSON API surface) — uploads stream to disk and are
bounded by the profile's ``max_size_bytes`` instead.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Query, Request, UploadFile, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.errors import PayloadTooLargeError, UploadRejectedError
from ghsci.api.upload_profiles import (
    UPLOAD_PROFILES,
    UploadProfileInfo,
    public_profiles,
)
from ghsci.uploads import user_uploads_root

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])

_CHUNK_BYTES = 1024 * 1024


class UploadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    """Absolute server path under ``uploads_dir`` — assign to ``region.path``."""
    filename: str
    size_bytes: int
    kind: str


@router.get("/profiles", status_code=status.HTTP_200_OK)
def list_profiles() -> dict[str, UploadProfileInfo]:
    """The accepted file types + size caps per upload kind — the read-only
    single source the web file-upload component configures itself from."""
    return public_profiles()


@router.post("", status_code=status.HTTP_200_OK)
async def upload(
    request: Request,
    file: UploadFile,
    kind: str = Query(..., description="Upload profile (e.g. region_boundary)"),
) -> UploadResponse:
    deployment = getattr(request.app.state, "deployment", None)
    storage = getattr(deployment, "storage", None)
    uploads_dir = getattr(storage, "uploads_dir", None)
    if uploads_dir is None:
        raise UploadRejectedError(
            "file uploads are disabled — set GHSCI_STORAGE__UPLOADS_DIR to the "
            "directory uploaded files should be stored under."
        )

    profile = UPLOAD_PROFILES.get(kind)
    if profile is None:
        known = ", ".join(sorted(UPLOAD_PROFILES))
        raise UploadRejectedError(f"unknown upload kind {kind!r}; known: {known}")

    ext = Path(file.filename or "").suffix.lower()
    if ext not in profile.extensions:
        allowed = ", ".join(sorted(profile.extensions))
        raise UploadRejectedError(
            f"{ext or 'no'} extension is not accepted for {kind}; allowed: {allowed}."
        )

    # Per-user root (21_MULTI_USER.md §6.1): uploads used to land in ONE flat
    # shared directory whose absolute path was handed to the client, so any
    # user who learned a path could reference another user's file. In
    # `disabled` mode there is no identity and this stays the legacy flat root.
    root = Path(user_uploads_root(uploads_dir, request_owner_id(request))).resolve()
    root.mkdir(parents=True, exist_ok=True)
    dest = root / f"{uuid.uuid4().hex}{ext}"

    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(_CHUNK_BYTES):
                if size == 0 and profile.signatures:
                    if not any(chunk.startswith(sig) for sig in profile.signatures):
                        raise UploadRejectedError(
                            f"the file's content is not an accepted {kind} format "
                            f"(its extension says {ext})."
                        )
                size += len(chunk)
                if size > profile.max_size_bytes:
                    raise PayloadTooLargeError(profile.max_size_bytes)
                out.write(chunk)
    except BaseException:
        # Never leave a partial/oversized file behind.
        dest.unlink(missing_ok=True)
        raise

    return UploadResponse(
        path=str(dest),
        filename=file.filename or dest.name,
        size_bytes=size,
        kind=kind,
    )
