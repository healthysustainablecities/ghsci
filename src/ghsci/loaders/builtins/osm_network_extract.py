"""Coverage of an OSM PBF, and the failure a network build reports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import osmium

NETWORK_GUARD_M = 500.0


@dataclass(frozen=True)
class PbfMetadata:
    bounds: tuple[float, float, float, float]
    replication_timestamp: str | None


class NetworkExtractionError(ValueError):
    """The source PBF cannot safely produce the requested network."""

    def __init__(
        self, message: str, *, error_code: str, context: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.context = context or {}


def read_pbf_metadata(path: Path) -> PbfMetadata:
    reader = osmium.io.Reader(str(path))
    try:
        header = reader.header()
        box = header.box()
        if not box.valid():
            raise NetworkExtractionError(
                f"OSM PBF {path!s} has no valid coverage bounds in its header.",
                error_code="osm_source_coverage_unknown",
            )
        bounds = (
            box.bottom_left.lon,
            box.bottom_left.lat,
            box.top_right.lon,
            box.top_right.lat,
        )
        timestamp = header.get("osmosis_replication_timestamp") or header.get(
            "timestamp"
        )
    finally:
        reader.close()
    return PbfMetadata(bounds=bounds, replication_timestamp=timestamp or None)


def validate_pbf_coverage(
    metadata: PbfMetadata,
    required_bounds: tuple[float, float, float, float],
) -> None:
    source_min_x, source_min_y, source_max_x, source_max_y = metadata.bounds
    req_min_x, req_min_y, req_max_x, req_max_y = required_bounds
    covers = (
        source_min_x <= req_min_x
        and source_min_y <= req_min_y
        and source_max_x >= req_max_x
        and source_max_y >= req_max_y
    )
    if not covers:
        raise NetworkExtractionError(
            "OSM PBF coverage does not contain the network acquisition area "
            "plus its 500 m OSMnx guard buffer.",
            error_code="osm_source_coverage_insufficient",
            context={
                "source_bounds": list(metadata.bounds),
                "required_bounds": list(required_bounds),
            },
        )


__all__ = [
    "NETWORK_GUARD_M",
    "NetworkExtractionError",
    "PbfMetadata",
    "read_pbf_metadata",
    "validate_pbf_coverage",
]
