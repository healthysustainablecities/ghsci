"""Upload profiles — named (type + size) constraint sets for file uploads.

Defined **once** here and enforced **server-side** by the upload endpoint, so a
client can't dictate its own limits. The same profiles are surfaced read-only to
the browser (``GET /api/v1/uploads/profiles``) so the web file-upload component
derives its ``accept`` + ``maxSizeBytes`` from the *same* definition the server
enforces — client and server constraints can't drift.

Adding a file feature = one entry here. New criteria (e.g. max-features,
required-CRS) extend ``UploadProfile``, not every call site.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

# The region boundary allowlist is owned by the apply-staging path (the single
# authoritative definition); import it so the upload gate and apply can never
# disagree on accepted formats.
from ghsci.orchestration.resolver import _SINGLE_FILE_VECTOR_EXTENSIONS

# A per-profile ceiling well under the global ``storage.uploads_max_size_bytes``
# (1 GiB) — a vector boundary is rarely above a few tens of MB.
_REGION_BOUNDARY_MAX_BYTES = 100 * 1024 * 1024  # 100 MiB


class UploadProfile(BaseModel):
    """A named upload constraint set (the server-authoritative limits)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    extensions: frozenset[str]
    max_size_bytes: int

    def public(self) -> UploadProfileInfo:
        """The browser-facing view (drives the dropzone's accept + size)."""
        return UploadProfileInfo(
            accept=",".join(sorted(self.extensions)),
            max_size_bytes=self.max_size_bytes,
        )


class UploadProfileInfo(BaseModel):
    """Read-only profile shape returned to the browser — `accept` is the HTML
    input filter (the client splits it for its own validation)."""

    model_config = ConfigDict(extra="forbid")

    accept: str
    max_size_bytes: int


UPLOAD_PROFILES: dict[str, UploadProfile] = {
    "region_boundary": UploadProfile(
        kind="region_boundary",
        extensions=_SINGLE_FILE_VECTOR_EXTENSIONS,
        max_size_bytes=_REGION_BOUNDARY_MAX_BYTES,
    ),
}


def public_profiles() -> dict[str, UploadProfileInfo]:
    return {kind: profile.public() for kind, profile in UPLOAD_PROFILES.items()}


__all__ = ["UPLOAD_PROFILES", "UploadProfile", "UploadProfileInfo", "public_profiles"]
