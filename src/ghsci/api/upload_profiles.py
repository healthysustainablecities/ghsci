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
from ghsci.uploads import SINGLE_FILE_VECTOR_EXTENSIONS

# A per-profile ceiling well under the global ``storage.uploads_max_size_bytes``
# (1 GiB) — a vector boundary is rarely above a few tens of MB.
_REGION_BOUNDARY_MAX_BYTES = 100 * 1024 * 1024  # 100 MiB

# OSM ``.pbf`` extracts are far larger than a vector boundary — a city/region
# Geofabrik extract is tens-to-hundreds of MB. Ceiling sits at the global cap
# (``storage.uploads_max_size_bytes``, 1 GiB) so the upload route and the
# apply-time staging (``resolver`` → ``stage_source_file``) reject at the same
# size. Note: ``Path.suffix`` of ``x.osm.pbf`` is ``.pbf``, so the route's
# extension check only ever sees ``.pbf`` — no ``.osm.pbf`` entry is needed.
OSM_PBF_EXTENSIONS = frozenset({".pbf"})
_OSM_PBF_MAX_BYTES = 1024 * 1024 * 1024  # 1 GiB

# Population rasters are GeoTIFF/COG. A regional crop is usually tens of MB, but
# a global GHS-POP tile can be larger, so the ceiling sits at the global cap
# (``storage.uploads_max_size_bytes``) — the same place apply-time staging
# (``resolver`` → ``stage_source_file``) rejects, so the two can't disagree.
POPULATION_RASTER_EXTENSIONS = frozenset({".tif", ".tiff"})
_POPULATION_RASTER_MAX_BYTES = 1024 * 1024 * 1024  # 1 GiB

# A GTFS feed is a `.zip` of CSVs. A single operator's feed is usually a few MB,
# but large multi-agency feeds (e.g. NYC MTA) run into the hundreds of MB, so the
# ceiling sits at the global cap (``storage.uploads_max_size_bytes``) — the same
# place apply-time staging (``resolver`` → ``stage_source_file``) rejects, so the
# two can't disagree.
GTFS_ZIP_EXTENSIONS = frozenset({".zip"})
_GTFS_ZIP_MAX_BYTES = 1024 * 1024 * 1024  # 1 GiB

# Photographs printed in a report. A 2100 x 1000 px JPEG is a few hundred KB;
# 10 MiB leaves room for a large PNG without inviting rasters disguised as
# photographs.
REPORT_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png"})
_REPORT_IMAGE_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB
# The first bytes of a JPEG and of a PNG: an image whose content does not match
# is refused before it is stored, whatever its extension says.
# ponytail: no pixel-dimension cap; the report renderer decodes images in a
# subprocess with a memory limit, which bounds a decompression bomb.
_REPORT_IMAGE_SIGNATURES = frozenset({b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"})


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
    "region_boundary": UploadProfile(
        kind="region_boundary",
        extensions=SINGLE_FILE_VECTOR_EXTENSIONS,
        max_size_bytes=_REGION_BOUNDARY_MAX_BYTES,
    ),
    "osm_pbf": UploadProfile(
        kind="osm_pbf",
        extensions=OSM_PBF_EXTENSIONS,
        max_size_bytes=_OSM_PBF_MAX_BYTES,
    ),
    "population_raster": UploadProfile(
        kind="population_raster",
        extensions=POPULATION_RASTER_EXTENSIONS,
        max_size_bytes=_POPULATION_RASTER_MAX_BYTES,
    ),
    "gtfs_zip": UploadProfile(
        kind="gtfs_zip",
        extensions=GTFS_ZIP_EXTENSIONS,
        max_size_bytes=_GTFS_ZIP_MAX_BYTES,
    ),
    "report_image": UploadProfile(
        kind="report_image",
        extensions=REPORT_IMAGE_EXTENSIONS,
        max_size_bytes=_REPORT_IMAGE_MAX_BYTES,
        signatures=_REPORT_IMAGE_SIGNATURES,
    ),
}


def public_profiles() -> dict[str, UploadProfileInfo]:
    return {kind: profile.public() for kind, profile in UPLOAD_PROFILES.items()}


__all__ = ["UPLOAD_PROFILES", "UploadProfile", "UploadProfileInfo", "public_profiles"]
