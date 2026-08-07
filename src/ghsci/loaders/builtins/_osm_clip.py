"""Clip a PBF to the buffered AOI before QuackOSM parses it.

The fast path uses ``osmium-tool``'s native ``smart`` extractor. It keeps
complete ways plus complete ``type=multipolygon`` and ``type=boundary``
relations: exactly the relation kinds QuackOSM can materialize as geometries.
Other relation graphs (routes, restrictions, route masters, administrative
super-relation children) are not expanded because QuackOSM never consumes their
members. A pyosmium implementation remains the correctness-preserving fallback
when the executable or enough memory is unavailable.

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

**Why consumer-completeness is not optional.** QuackOSM ANTI-JOINs away any
materialized geometry whose refs are not all resolvable — one missing node
silently deletes the entire way. ``OpenSpaceLoader`` then reads whole polygons
for its area gates, so a boundary park that lost a ring segment would silently
drop below a published threshold. Hence: keep complete ways and complete every
relation geometry QuackOSM can consume, while declining to expand relation
families it ignores.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import osmium
import psutil

from ghsci.loaders.builtins.osm_assets import (
    CONSUMER_SCOPED_STRATEGY,
    LEGACY_FALLBACK_STRATEGY,
    PreparedOsmStrategy,
)
from ghsci.performance import current_task_performance

_log = logging.getLogger(__name__)

MIN_CLIP_BYTES = 32 * 1024 * 1024
"""Extract size above which AOI clipping pays for its setup and memory cost.

Measured against the sweep corpus: at or above this, the OSM task costs >=900 s
today and the clip removes ~85% of it (montenegro 34 MB/915 s, cyprus 37 MB/945 s,
iceland 65 MB/1,974 s, slovenia 311 MB/5,724 s). Below it the task is <=304 s
(malta 8.8 MB/304 s down to monaco 0.7 MB) and the extraction cost is not worth
it. Native osmium has a separate available-memory gate below; the fallback's
dense ID tracker has a measured ~1.5-2 GB peak RSS.
"""

BACKWARD_RELATION_DEPTH = 2
"""Depth 0 completes ways but not relation members, and leaves 367 relations
reference-broken on Slovenia — 134 of them multipolygon/boundary, which QuackOSM
would silently drop. Depth 1 leaves 4. Depth 2 leaves 0, for +0.07% selection
size and no measurable time."""

NATIVE_OSMIUM_MIN_AVAILABLE_BYTES = 6 * 1024**3
"""Available-memory admission floor for native ``osmium extract``.

Measured on the 586 MB Turin source: the consumer-scoped smart strategy peaked
at 3.81 GiB versus 2.17 GiB for the pyosmium fallback. Six GiB leaves headroom
for the worker, OS, decompression threads, and normal measurement noise. The
fallback is slower but safe when this admission gate is not met.
"""

CONSUMER_RELATION_TYPES = ("multipolygon", "boundary")
"""The only relation types QuackOSM turns into geometries."""


@dataclass(frozen=True)
class CompleteExtractStats:
    """Audit metadata for one consumer-complete geographic extraction."""

    seeded_nodes: int | None
    input_bytes: int
    output_bytes: int


@dataclass(frozen=True)
class ClipPbfResult:
    """One completed clip and the exact strategy used to produce it."""

    stats: CompleteExtractStats
    completeness_strategy: PreparedOsmStrategy


class OsmExtractError(ValueError):
    """A PBF cannot safely produce a consumer-complete AOI extract."""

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
    """Write the legacy reference-complete geographic PBF superset.

    This fallback has no size threshold of its own. The dispatcher calls it for
    large inputs only when native osmium is unavailable, lacks admitted memory,
    or fails. It deliberately selects more relation dependencies than the
    consumer-scoped native contract, preserving the prior safe behavior.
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


def _native_osmium_executable() -> str | None:
    """Resolve the optional accelerated extractor from ``PATH``."""
    return shutil.which("osmium")


def _available_memory_bytes() -> int:
    """Return memory available to this host/container for admission control."""
    return int(psutil.virtual_memory().available)


def _pbf_has_objects(path: Path) -> bool:
    """Whether ``path`` contains at least one OSM object."""
    return next(iter(osmium.FileProcessor(str(path))), None) is not None


def _extract_consumer_scoped_with_osmium(
    src: Path,
    bbox: tuple[float, float, float, float],
    dest: Path,
    *,
    executable: str,
) -> CompleteExtractStats:
    """Run native complete-way plus geometry-relation AOI extraction."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    bbox_arg = ",".join(format(value, ".17g") for value in bbox)
    relation_types = ",".join(CONSUMER_RELATION_TYPES)
    command = [
        executable,
        "extract",
        "--bbox",
        bbox_arg,
        "--strategy",
        "smart",
        "--option",
        f"types={relation_types}",
        "--overwrite",
        "--output",
        str(dest),
        str(src),
    ]
    completed = subprocess.run(  # noqa: S603 - resolved executable, fixed argv
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip()[-2000:] or "no stderr"
        raise OsmExtractError(
            f"native osmium extraction failed ({completed.returncode}): {detail}",
            error_code="native_osmium_failed",
        )
    if not dest.is_file() or not _pbf_has_objects(dest):
        raise OsmExtractError(
            f"OSM source {src!s} has no objects inside required bbox {bbox!r}.",
            error_code="osm_network_filter_empty",
        )
    return CompleteExtractStats(
        seeded_nodes=None,
        input_bytes=src.stat().st_size,
        output_bytes=dest.stat().st_size,
    )


def clip_pbf_to_bbox(
    src: Path, bbox: tuple[float, float, float, float], dest: Path
) -> ClipPbfResult | None:
    """Write a consumer-complete AOI extract of ``src`` to ``dest``.

    Returns ``None`` — writing nothing — when clipping is skipped or impossible,
    leaving the caller to use ``src`` unchanged. That is the safe direction: the
    original file always produces correct output, just slowly.
    """
    size = src.stat().st_size
    if size < MIN_CLIP_BYTES:
        return None

    # try/finally so a failed extraction still attributes its seconds; the
    # extractor counter is incremented on the branch that produced the result.
    recorder = current_task_performance()
    started = time.perf_counter()
    try:
        result = _clip_pbf_to_bbox_inner(src, bbox, dest, size=size)
    finally:
        if recorder is not None:
            recorder.add_phase("aoi_extract", time.perf_counter() - started)
    if recorder is not None and result is not None:
        native = result.completeness_strategy == CONSUMER_SCOPED_STRATEGY
        recorder.increment("aoi_extract_native" if native else "aoi_extract_fallback")
    return result


def _clip_pbf_to_bbox_inner(
    src: Path,
    bbox: tuple[float, float, float, float],
    dest: Path,
    *,
    size: int,
) -> ClipPbfResult | None:

    executable = _native_osmium_executable()
    available_memory = _available_memory_bytes()
    if executable is not None and (
        available_memory >= NATIVE_OSMIUM_MIN_AVAILABLE_BYTES
    ):
        try:
            stats = _extract_consumer_scoped_with_osmium(
                src, bbox, dest, executable=executable
            )
        except OsmExtractError as exc:
            dest.unlink(missing_ok=True)
            _log.warning(
                "Native OSM AOI extraction failed; using pyosmium fallback: %s",
                exc,
                extra={
                    "event": "osm_native_clip_fallback",
                    "component": "loaders",
                    "loader_role": "osm",
                    "reason": exc.error_code,
                },
            )
        else:
            _log.info(
                "OSM consumer-scoped native extract: %s %.1f MB -> %.1f MB",
                src.name,
                size / 1e6,
                stats.output_bytes / 1e6,
                extra={
                    "event": "osm_clip",
                    "component": "loaders",
                    "loader_role": "osm",
                    "extractor": "native_osmium",
                    "input_bytes": size,
                    "output_bytes": stats.output_bytes,
                    "available_memory_bytes": available_memory,
                },
            )
            return ClipPbfResult(
                stats=stats,
                completeness_strategy=cast(
                    "PreparedOsmStrategy", CONSUMER_SCOPED_STRATEGY
                ),
            )
    else:
        reason = "osmium_unavailable" if executable is None else "memory_admission"
        _log.info(
            "Native OSM AOI extraction unavailable; using pyosmium fallback",
            extra={
                "event": "osm_native_clip_fallback",
                "component": "loaders",
                "loader_role": "osm",
                "reason": reason,
                "available_memory_bytes": available_memory,
                "required_memory_bytes": NATIVE_OSMIUM_MIN_AVAILABLE_BYTES,
            },
        )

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
        return None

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
    return ClipPbfResult(
        stats=stats,
        completeness_strategy=cast("PreparedOsmStrategy", LEGACY_FALLBACK_STRATEGY),
    )
