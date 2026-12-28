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

# The region boundary allowlist is owned by the shared upload-staging module
# (the single authoritative definition); import it so the upload gate and apply
# can never disagree on accepted formats.
from ghsci.uploads import RASTER_EXTENSIONS, SINGLE_FILE_VECTOR_EXTENSIONS

# OSM extracts, population rasters and GTFS feeds can each run to hundreds of
# MB, so their ceiling sits at the global cap (``storage.uploads_max_size_bytes``,
# 1 GiB) — the same place apply-time staging (``resolver`` →
# ``stage_source_file``) rejects, so the upload route and apply can't disagree.
_GIB = 1024**3


class UploadProfile(BaseModel):
    """A named upload constraint set (the server-authoritative limits)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    extensions: frozenset[str]
    max_size_bytes: int
    signatures: frozenset[bytes] = frozenset()
    """Accepted leading bytes of the file's content; empty accepts any."""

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
    p.kind: p
    for p in (
        # A per-profile ceiling well under the global cap — a vector boundary is
        # rarely above a few tens of MB.
        UploadProfile(
            kind="region_boundary",
            extensions=SINGLE_FILE_VECTOR_EXTENSIONS,
            max_size_bytes=100 * 1024 * 1024,
        ),
        # ``Path.suffix`` of ``x.osm.pbf`` is ``.pbf``, so the route's extension
        # check only ever sees ``.pbf`` — no ``.osm.pbf`` entry is needed.
        UploadProfile(
            kind="osm_pbf", extensions=frozenset({".pbf"}), max_size_bytes=_GIB
        ),
        UploadProfile(
            kind="population_raster",
            extensions=RASTER_EXTENSIONS,
            max_size_bytes=_GIB,
        ),
        UploadProfile(
            kind="gtfs_zip", extensions=frozenset({".zip"}), max_size_bytes=_GIB
        ),
        # Photographs printed in a report. A 2100 x 1000 px JPEG is a few hundred
        # KB; 10 MiB leaves room for a large PNG without inviting rasters disguised
        # as photographs. The signatures are the first bytes of a JPEG and of a
        # PNG: an image whose content does not match is refused before it is
        # stored, whatever its extension says.
        # ponytail: no pixel-dimension cap; the report renderer decodes images in
        # a subprocess with a memory limit, which bounds a decompression bomb.
        UploadProfile(
            kind="report_image",
            extensions=frozenset({".jpg", ".jpeg", ".png"}),
            max_size_bytes=10 * 1024 * 1024,
            signatures=frozenset({b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"}),
        ),
    )
}


def public_profiles() -> dict[str, UploadProfileInfo]:
    return {kind: profile.public() for kind, profile in UPLOAD_PROFILES.items()}


__all__ = ["UPLOAD_PROFILES", "UploadProfile", "UploadProfileInfo", "public_profiles"]
