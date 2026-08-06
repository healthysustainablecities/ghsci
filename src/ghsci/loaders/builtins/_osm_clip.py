"""Clip a PBF to the AOI before QuackOSM parses it.

Entirely in-process, through the ``osmium`` **Python package** (pyosmium, a
pip-installable wheel already pinned in ``requirements.lock.txt``). Nothing here
shells out: the host is never assumed to have the ``osmium-tool`` command, or any
other binary, on its PATH. Tippecanoe remains the deployment's only external
executable.

QuackOSM reads the whole file — ``ST_READOSM('<pbf>')`` — and applies the
geometry filter in SQL from there. The filter streams, so intermediate disk stays
bounded, but every element in the file is still decoded and tested. A city inside
a large national extract therefore pays for the whole country: Ljubljana inside
``slovenia-latest`` (311 MB, 41.9 M nodes, 5.3% of them in the AOI) took
**5,724 s** of a 6,062 s run.

Clipping first avoids the decode. Measured on that exact case: 63.8 s to clip
plus 13.0 s to parse, against 5,724 s — **75x** — and **row-identical** output
(355,834 rows both ways, zero differing in either direction).

**Why the size threshold.** The clip's memory is flat, not proportional: libosmium
tracks ids in a dense set spanning OSM's global id space, so seeding 41k nodes
from Monaco costs 1.42 GB and seeding 2.2 M from Slovenia costs 2.00 GB. The time
saved, by contrast, scales with extract size. Below the threshold the trade
inverts — Monaco parses whole in 390 MB / 6.8 s, so clipping it would roughly
quadruple peak memory to save nothing, on exactly the laptops a beta runs on.

**Why reference-completeness is not optional.** QuackOSM ANTI-JOINs away any
element whose refs are not all resolvable — one missing node silently deletes the
entire way, with no warning. ``OpenSpaceLoader`` then reads whole polygons for its
area gates (the 1.5 ha large-park threshold), so a boundary park that lost a node
would silently drop below a published threshold. Hence: keep whole features that
intersect, never clip geometry, and complete every reference.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import osmium

_log = logging.getLogger(__name__)

MIN_CLIP_BYTES = 32 * 1024 * 1024
"""Extract size above which clipping pays for its flat ~1.5-2 GB of peak RSS.

Measured against the sweep corpus: at or above this, the OSM task costs >=900 s
today and the clip removes ~85% of it (montenegro 34 MB/915 s, cyprus 37 MB/945 s,
iceland 65 MB/1,974 s, slovenia 311 MB/5,724 s). Below it the task is <=304 s
(malta 8.8 MB/304 s down to monaco 0.7 MB) and the memory cost is not worth it.
"""

BACKWARD_RELATION_DEPTH = 2
"""Depth 0 completes ways but not relation members, and leaves 367 relations
reference-broken on Slovenia — 134 of them multipolygon/boundary, which QuackOSM
would silently drop. Depth 1 leaves 4. Depth 2 leaves 0, for +0.07% selection
size and no measurable time."""


@dataclass(frozen=True)
class CompleteExtractStats:
    """Audit metadata for one reference-complete geographic extraction."""

    seeded_nodes: int
    input_bytes: int
    output_bytes: int


class OsmExtractError(ValueError):
    """A PBF cannot safely produce a reference-complete AOI extract."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def extract_complete_pbf_to_bbox(
    src: Path,
    bbox: tuple[float, float, float, float],
    dest: Path,
    *,
    relation_depth: int = BACKWARD_RELATION_DEPTH,
) -> CompleteExtractStats:
    """Always write a sorted, reference-complete geographic PBF extract.

    Unlike :func:`clip_pbf_to_bbox`, this correctness primitive has no size
    threshold. Network construction calls it unconditionally so a small,
    boundary-clipped upload cannot silently lose the endpoint nodes of ways.
    """

    size = src.stat().st_size
    min_lon, min_lat, max_lon, max_lat = bbox
    tracker = osmium.IdTracker()
    seeded = 0
    previous_id = 0

    for entity in osmium.FileProcessor(str(src), osmium.osm.NODE):
        node = cast("osmium.osm.Node", entity)
        if node.id < previous_id:
            raise OsmExtractError(
                f"OSM source {src!s} is not sorted by node id; "
                "reference-complete extraction is unsafe.",
                error_code="osm_source_unsorted",
            )
        previous_id = node.id
        location = node.location
        if min_lon <= location.lon <= max_lon and min_lat <= location.lat <= max_lat:
            tracker.add_node(node.id)
            seeded += 1

    if not seeded:
        raise OsmExtractError(
            f"OSM source {src!s} has no nodes inside required bbox {bbox!r}.",
            error_code="osm_network_filter_empty",
        )

    tracker.complete_forward_references(str(src), relation_depth=0)
    tracker.complete_backward_references(str(src), relation_depth=relation_depth)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with osmium.SimpleWriter(str(dest), overwrite=True) as writer:
        for obj in osmium.FileProcessor(str(src)).with_filter(tracker.id_filter()):
            writer.add(obj)

    stats = CompleteExtractStats(
        seeded_nodes=seeded,
        input_bytes=size,
        output_bytes=dest.stat().st_size,
    )
    _log.info(
        "OSM complete extract: %s %.1f MB -> %.1f MB",
        src.name,
        size / 1e6,
        stats.output_bytes / 1e6,
        extra={
            "event": "osm_complete_extract",
            "component": "loaders",
            "loader_role": "osm",
            "input_bytes": size,
            "output_bytes": stats.output_bytes,
            "feature_count": seeded,
        },
    )
    return stats


def clip_pbf_to_bbox(
    src: Path, bbox: tuple[float, float, float, float], dest: Path
) -> bool:
    """Write a reference-complete AOI extract of ``src`` to ``dest``.

    Returns ``False`` — writing nothing — when clipping is skipped or impossible,
    leaving the caller to use ``src`` unchanged. That is the safe direction: the
    original file always produces correct output, just slowly.
    """
    size = src.stat().st_size
    if size < MIN_CLIP_BYTES:
        return False

    try:
        stats = extract_complete_pbf_to_bbox(src, bbox, dest)
    except OsmExtractError as exc:
        _log.warning(
            "OSM pre-clip skipped: %s",
            src.name,
            extra={
                "event": "osm_clip_skipped",
                "component": "loaders",
                "loader_role": "osm",
                "reason": exc.error_code,
            },
        )
        return False

    _log.info(
        "OSM pre-clip: %s %.1f MB -> %.1f MB",
        src.name,
        size / 1e6,
        stats.output_bytes / 1e6,
        extra={
            "event": "osm_clip",
            "component": "loaders",
            "loader_role": "osm",
            "input_bytes": size,
            "output_bytes": stats.output_bytes,
            "feature_count": stats.seeded_nodes,
        },
    )
    return True
