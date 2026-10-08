"""Create validated, reference-complete OSM XML for OSMnx network building."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import osmium

from ghsci.loaders.builtins.network_profiles import NetworkProfileSpec

NETWORK_GUARD_M = 500.0
NETWORK_EXTRACTOR_VERSION = "sparse-complete-ways-xml-v2"
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PbfMetadata:
    bounds: tuple[float, float, float, float]
    replication_timestamp: str | None


@dataclass(frozen=True)
class NetworkExtractionManifest:
    extractor_version: str
    filter_version: str
    filter_sha256: str
    source_bounds: tuple[float, float, float, float]
    source_replication_timestamp: str | None
    required_bounds: tuple[float, float, float, float]
    seeded_nodes: int
    selected_nodes: int
    selected_ways: int
    source_bytes: int
    source_passes: int
    xml_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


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


class _SeedNodeCollector(osmium.SimpleHandler):
    def __init__(self, bounds: tuple[float, float, float, float]) -> None:
        super().__init__()
        self.bounds = bounds
        self.node_ids: set[int] = set()

    def node(self, node: Any) -> None:
        min_lon, min_lat, max_lon, max_lat = self.bounds
        location = node.location
        if min_lon <= location.lon <= max_lon and min_lat <= location.lat <= max_lat:
            self.node_ids.add(node.id)


class _WaySelector(osmium.SimpleHandler):
    def __init__(self, profile: NetworkProfileSpec, seeded_node_ids: set[int]) -> None:
        super().__init__()
        self.profile = profile
        self.seeded_node_ids = seeded_node_ids
        self.node_ids: set[int] = set()
        self.way_ids: set[int] = set()

    def way(self, way: Any) -> None:
        if not self.profile.matches(way.tags):
            return
        refs = {node.ref for node in way.nodes}
        if not refs.intersection(self.seeded_node_ids):
            return
        self.way_ids.add(way.id)
        self.node_ids.update(refs)


class _SelectedXmlWriter(osmium.SimpleHandler):
    def __init__(
        self, destination: Path, selector: _WaySelector, *, require_sorted: bool = False
    ) -> None:
        super().__init__()
        self.selector = selector
        self.writer = osmium.SimpleWriter(str(destination), overwrite=True)
        self.missing_node_ids = set(selector.node_ids)
        self.require_sorted = require_sorted
        self.out_of_order: list[str] = []
        self._last_id: dict[str, int] = {}

    def _in_order(self, kind: str, element_id: int) -> None:
        """Note a written element that breaks the type-then-id order (a few examples
        are kept, to say where)."""
        previous = self._last_id.get(kind)
        self._last_id[kind] = element_id
        after_a_way = kind == "node" and "way" in self._last_id
        if (previous is not None and element_id <= previous) or after_a_way:
            if len(self.out_of_order) < 5:
                self.out_of_order.append(f"{kind} {element_id}")

    def node(self, node: Any) -> None:
        if node.id in self.selector.node_ids:
            if self.require_sorted:
                self._in_order("node", node.id)
            self.writer.add_node(node)
            self.missing_node_ids.discard(node.id)

    def way(self, way: Any) -> None:
        if way.id in self.selector.way_ids:
            if self.require_sorted:
                self._in_order("way", way.id)
            self.writer.add_way(way)

    def close(self) -> None:
        self.writer.close()


def _filter_sha256(profile: NetworkProfileSpec) -> str:
    payload = json.dumps(
        profile.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def extract_network_xml(
    *,
    source_pbf: Path,
    required_bounds: tuple[float, float, float, float],
    profile: NetworkProfileSpec,
    work_dir: Path,
    source_metadata: PbfMetadata | None = None,
    require_sorted: bool = False,
) -> tuple[Path, NetworkExtractionManifest]:
    """Create complete, profile-filtered XML suitable for ``graph_from_xml``.

    ``require_sorted`` refuses a PBF whose selected elements are not in type-then-id
    order. Legacy GHSCI built its graph from an Overpass response, which is in that
    order, and the direction the fold stores each street in follows the order the
    elements are read in; the XML keeps the PBF's order, so the PBF has to keep it too.
    """

    metadata = source_metadata or read_pbf_metadata(source_pbf)
    validate_pbf_coverage(metadata, required_bounds)
    work_dir.mkdir(parents=True, exist_ok=True)
    # Sparse, bounded-memory extraction. A dense IdTracker indexes the global
    # OSM node-id range and costs ~1.5–2 GB even for a city; these sets scale
    # with the acquisition area instead. Independent passes also make element
    # ordering irrelevant (valid PBFs need not place every node before ways).
    seeds = _SeedNodeCollector(required_bounds)
    seeds.apply_file(str(source_pbf), locations=False)
    if not seeds.node_ids:
        raise NetworkExtractionError(
            "No OSM nodes exist inside the network acquisition area.",
            error_code="osm_network_filter_empty",
        )

    selector = _WaySelector(profile, seeds.node_ids)
    selector.apply_file(str(source_pbf), locations=False)
    if not selector.way_ids:
        raise NetworkExtractionError(
            "No OSM ways match the selected network profile in the acquisition area.",
            error_code="osm_network_filter_empty",
        )
    seeded_node_count = len(seeds.node_ids)
    # The selection pass is complete; release the usually much larger AOI seed
    # set before allocating the missing-reference set for the write pass.
    selector.seeded_node_ids.clear()

    xml_path = work_dir / "network.osm"
    writer = _SelectedXmlWriter(xml_path, selector, require_sorted=require_sorted)
    selected_node_count = len(selector.node_ids)
    try:
        writer.apply_file(str(source_pbf), locations=False)
    finally:
        writer.close()

    if writer.out_of_order:
        raise NetworkExtractionError(
            "The OSM PBF is not ordered by type then id, which the legacy network "
            f"build needs; first out of order: {writer.out_of_order!r}.",
            error_code="osm_pbf_unsorted",
            context={"first_out_of_order": writer.out_of_order},
        )
    if writer.missing_node_ids:
        sample = sorted(writer.missing_node_ids)[:20]
        raise NetworkExtractionError(
            f"OSM network extraction has {len(writer.missing_node_ids)} missing "
            f"node reference(s); sample={sample!r}.",
            error_code="osm_incomplete_way_references",
            context={
                "missing_node_count": len(writer.missing_node_ids),
                "missing_node_sample": sample,
            },
        )

    _log.info(
        "OSM network extract: %s -> %s (%d ways, %d nodes)",
        source_pbf.name,
        xml_path.name,
        len(selector.way_ids),
        selected_node_count,
        extra={
            "event": "osm_network_extract",
            "component": "loaders",
            "loader_role": "network",
            "profile_version": profile.filter_version,
            "filter_version": profile.filter_version,
            "source_bytes": source_pbf.stat().st_size,
            "output_bytes": xml_path.stat().st_size,
            "feature_count": len(selector.way_ids),
        },
    )

    return xml_path, NetworkExtractionManifest(
        extractor_version=NETWORK_EXTRACTOR_VERSION,
        filter_version=profile.filter_version,
        filter_sha256=_filter_sha256(profile),
        source_bounds=metadata.bounds,
        source_replication_timestamp=metadata.replication_timestamp,
        required_bounds=required_bounds,
        seeded_nodes=seeded_node_count,
        selected_nodes=selected_node_count,
        selected_ways=len(selector.way_ids),
        source_bytes=source_pbf.stat().st_size,
        source_passes=3,
        xml_bytes=xml_path.stat().st_size,
    )


__all__ = [
    "NETWORK_EXTRACTOR_VERSION",
    "NETWORK_GUARD_M",
    "NetworkExtractionError",
    "NetworkExtractionManifest",
    "PbfMetadata",
    "extract_network_xml",
    "read_pbf_metadata",
    "validate_pbf_coverage",
]
