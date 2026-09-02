"""Typed contract for the durable, consumer-complete AOI OSM PBF."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from ghsci.loaders._fingerprint import stream_file_into

PREPARED_OSM_METADATA_KEY = "prepared_osm"
PREPARED_OSM_PBF_NAME = "prepared.osm.pbf"
PREPARED_OSM_MANIFEST_NAME = "prepared-osm.json"
PREPARED_OSM_EXTRACTOR_VERSION = "consumer-scoped-prepared-pbf-v2"

CONSUMER_SCOPED_STRATEGY = "consumer_scoped_complete_ways_geometry_relations"
LEGACY_FALLBACK_STRATEGY = "legacy_complete_references_depth_2_fallback"

PreparedOsmStrategy = Literal[
    "consumer_scoped_complete_ways_geometry_relations",
    "legacy_complete_references_depth_2_fallback",
    "source_passthrough",
]

_EXTRACTED_STRATEGIES = frozenset({CONSUMER_SCOPED_STRATEGY, LEGACY_FALLBACK_STRATEGY})


class PreparedOsmManifest(BaseModel):
    """Durable provenance and coverage contract for a prepared OSM PBF."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    requested_bounds: tuple[float, float, float, float] | None
    source_bounds: tuple[float, float, float, float] | None
    source_replication_timestamp: str | None
    extractor_version: str
    completeness_strategy: PreparedOsmStrategy
    input_bytes: NonNegativeInt
    output_bytes: NonNegativeInt
    seeded_nodes: NonNegativeInt | None

    @model_validator(mode="after")
    def _valid_bounds_and_strategy(self) -> PreparedOsmManifest:
        for name, bounds in (
            ("requested_bounds", self.requested_bounds),
            ("source_bounds", self.source_bounds),
        ):
            if bounds is not None and not (
                bounds[0] < bounds[2] and bounds[1] < bounds[3]
            ):
                raise ValueError(f"{name} must satisfy min_x < max_x and min_y < max_y")
        if self.completeness_strategy in _EXTRACTED_STRATEGIES and (
            self.requested_bounds is None
        ):
            raise ValueError(
                f"{self.completeness_strategy} requires exact requested_bounds"
            )
        return self


class PreparedOsmAsset(PreparedOsmManifest):
    """A prepared manifest resolved to its durable file path."""

    path: Path


def validate_prepared_osm_asset(
    asset: PreparedOsmAsset,
    *,
    raw_content_sha256: str,
    required_bounds: tuple[float, float, float, float] | None = None,
    verify_content: bool = False,
) -> None:
    """Fail closed when a durable prepared-PBF contract is not trustworthy.

    Existence, size, raw-source identity and (when applicable) bounds are
    always checked — cheap metadata reads. The full content SHA-256 streams
    the whole PBF and runs only with ``verify_content=True``: the publication
    site passes it once when the digest is first recorded, and the artifact
    cache re-hashes every member on its periodic 7-day full verify. Warm-path
    callers used to re-hash the same bytes on EVERY apply (twice — the OSM
    loader and the network loader back to back), which for a metro extract is
    material I/O hidden inside ``derive_and_filter`` timings.
    """
    if not asset.path.is_file():
        raise ValueError(f"Prepared OSM PBF does not exist: {asset.path!s}")
    if asset.raw_content_sha256 != raw_content_sha256:
        raise ValueError(
            "Prepared OSM PBF belongs to a different raw source "
            f"({asset.raw_content_sha256} != {raw_content_sha256})."
        )
    actual_bytes = asset.path.stat().st_size
    if actual_bytes != asset.output_bytes:
        raise ValueError(
            "Prepared OSM PBF size does not match its manifest "
            f"({actual_bytes} != {asset.output_bytes})."
        )
    if verify_content:
        actual_sha256 = sha256_file(asset.path)
        if actual_sha256 != asset.content_sha256:
            raise ValueError(
                "Prepared OSM PBF checksum does not match its manifest "
                f"({actual_sha256} != {asset.content_sha256})."
            )
    if (
        required_bounds is not None
        and asset.completeness_strategy in _EXTRACTED_STRATEGIES
    ):
        prepared_bounds = asset.requested_bounds
        if prepared_bounds is None or not bounds_contain(
            prepared_bounds, required_bounds
        ):
            raise ValueError(
                "Prepared OSM PBF does not cover the network acquisition area "
                f"({prepared_bounds!r} does not contain {required_bounds!r})."
            )


def sha256_file(path: Path) -> str:
    """Stream ``path`` into SHA-256 without materializing it in memory."""
    digest = hashlib.sha256()
    stream_file_into(digest, path)
    return digest.hexdigest()


def bounds_contain(
    outer: tuple[float, float, float, float],
    inner: tuple[float, float, float, float],
    *,
    tolerance: float = 1e-7,
) -> bool:
    """Whether ``outer`` contains ``inner``, tolerating PBF coordinate rounding."""
    return (
        outer[0] <= inner[0] + tolerance
        and outer[1] <= inner[1] + tolerance
        and outer[2] >= inner[2] - tolerance
        and outer[3] >= inner[3] - tolerance
    )


__all__ = [
    "CONSUMER_SCOPED_STRATEGY",
    "LEGACY_FALLBACK_STRATEGY",
    "PREPARED_OSM_EXTRACTOR_VERSION",
    "PREPARED_OSM_MANIFEST_NAME",
    "PREPARED_OSM_METADATA_KEY",
    "PREPARED_OSM_PBF_NAME",
    "PreparedOsmAsset",
    "PreparedOsmManifest",
    "PreparedOsmStrategy",
    "bounds_contain",
    "sha256_file",
    "validate_prepared_osm_asset",
]
