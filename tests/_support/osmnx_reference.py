"""The street network as OSMnx and networkx build it: the reference the tests hold
ghsci's own builders to.

GHSCI builds its networks on arrays (``spatial/columnar_network.py`` and
``spatial/columnar_fold_build.py``), and both promise the network this code gives. It
lives with the tests because nothing in the application runs it: the prepared PBF is
written out as the XML OSMnx reads, then OSMnx's buffered graph-from-polygon steps
follow, and for the legacy fold networkx's ``to_undirected`` and legacy GHSCI's own
dead-end prune.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import networkx as nx
import osmium
import osmnx as ox

from ghsci.loaders.builtins.network import (
    LegacyFoldSpec,
    NetworkLoaderParams,
    _guard_polygon,
)
from ghsci.loaders.builtins.network_profiles import NetworkProfileSpec, resolve_profile
from ghsci.loaders.builtins.osm_network_extract import (
    NetworkExtractionError,
    PbfMetadata,
    read_pbf_metadata,
    validate_pbf_coverage,
)


def prune_short_dangles(graph: Any, threshold_m: float) -> tuple[int, int]:
    """Remove short dead-end edges and the nodes they leave alone, in one pass.

    A transcription of legacy's ``prune_short_dangles`` (``_03:231-256``), which
    legacy runs on the folded graph with half the sample-point interval: an edge
    shorter than ``threshold_m`` with an end of degree 1 goes, judged on the degrees
    before any removal, so a chain of short stubs is not eaten from its leaf inward.
    An edge with no ``length`` is never short. Returns ``(edges_removed,
    nodes_removed)``; ``graph`` is changed in place.
    """
    to_remove = [
        (u, v, k)
        for u, v, k, data in graph.edges(keys=True, data=True)
        if float(data.get("length", float("inf"))) < threshold_m
        and (graph.degree(u) == 1 or graph.degree(v) == 1)
    ]
    graph.remove_edges_from(to_remove)
    orphans = list(nx.isolates(graph))
    graph.remove_nodes_from(orphans)
    return len(to_remove), len(orphans)


def merged_distinct_ways(graph: Any) -> int:
    """How many pairs of opposite arcs carry the same key but come from different OSM
    ways. ``to_undirected`` merges such a pair onto one edge whose attributes are the
    last-visited arc's where both have one and the first's where only it does, so a
    street is lost and the survivor is of mixed origin; a two-way street, whose two
    arcs come from one way, is not counted."""

    def ways(data: dict[str, Any]) -> frozenset[Any]:
        osmid = data.get("osmid")
        return frozenset(osmid if isinstance(osmid, list) else [osmid])

    merged = 0
    for u, v, key, data in graph.edges(keys=True, data=True):
        if u < v and graph.has_edge(v, u, key) and ways(graph[v][u][key]) != ways(data):
            merged += 1
    return merged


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


def extract_network_xml(
    *,
    source_pbf: Path,
    required_bounds: tuple[float, float, float, float],
    profile: NetworkProfileSpec,
    work_dir: Path,
    source_metadata: PbfMetadata | None = None,
    require_sorted: bool = False,
) -> Path:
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
    # The selection pass is complete; release the usually much larger AOI seed
    # set before allocating the missing-reference set for the write pass.
    selector.seeded_node_ids.clear()

    xml_path = work_dir / "network.osm"
    writer = _SelectedXmlWriter(xml_path, selector, require_sorted=require_sorted)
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

    return xml_path


@contextmanager
def osmnx_profile_settings(profile: Any) -> Iterator[None]:
    """Set explicit OSMnx tag semantics and restore process-global settings."""

    saved_node_tags = list(ox.settings.useful_tags_node)
    saved_way_tags = list(ox.settings.useful_tags_way)
    try:
        ox.settings.useful_tags_node = list(profile.useful_node_tags)
        ox.settings.useful_tags_way = list(profile.useful_way_tags)
        yield
    finally:
        ox.settings.useful_tags_node = saved_node_tags
        ox.settings.useful_tags_way = saved_way_tags


def build_osmnx_graph(
    *,
    xml_path: Path,
    region_polygon: Any,
    profile: Any,
    simplify: bool,
    retain_all: bool,
    connection_threshold: int | None,
    target_crs: str,
    legacy_fold: LegacyFoldSpec | None = None,
    fold_report: dict[str, int] | None = None,
) -> nx.MultiDiGraph[Any, Any]:
    """Apply OSMnx's canonical buffered graph-from-polygon operation order.

    With ``legacy_fold`` the graph is read directed, as legacy GHSCI's
    ``graph_from_polygon`` does, and after the street counts it is folded into an
    undirected one and pruned (``_03:213, 82-87``) before it is projected. The counts
    of what the fold and the prune did are put in ``fold_report``."""

    guarded_polygon = _guard_polygon(region_polygon)
    if legacy_fold is not None:
        # The fold reads nothing but the way kind and the direction rules: fewer
        # tags mean smaller attribute dicts to copy, and no other tag can change
        # the graph's topology, geometry or lengths.
        profile = profile.model_copy(
            update={"useful_way_tags": ("highway", "junction", "oneway")}
        )
    with osmnx_profile_settings(profile):
        graph_guarded = ox.graph.graph_from_xml(
            xml_path,
            bidirectional=profile.bidirectional and legacy_fold is None,
            simplify=False,
            retain_all=True,
        )
        try:
            graph_guarded = ox.truncate.truncate_graph_polygon(
                graph_guarded, guarded_polygon, truncate_by_edge=False
            )
        except ValueError as exc:
            raise NetworkExtractionError(
                "No selected OSM network nodes fall inside the guarded analysis area.",
                error_code="osm_network_graph_empty",
            ) from exc
        if graph_guarded.number_of_nodes() == 0:
            raise NetworkExtractionError(
                "No selected OSM network nodes fall inside the guarded analysis area.",
                error_code="osm_network_graph_empty",
            )
        if not retain_all:
            graph_guarded = ox.truncate.largest_component(graph_guarded, strongly=False)
        if simplify:
            graph_guarded = ox.simplification.simplify_graph(graph_guarded)

        try:
            graph = ox.truncate.truncate_graph_polygon(
                graph_guarded, region_polygon, truncate_by_edge=False
            )
        except ValueError as exc:
            raise NetworkExtractionError(
                "No selected OSM network nodes fall inside the analysis region.",
                error_code="osm_network_graph_empty",
            ) from exc
        if graph.number_of_nodes() == 0:
            raise NetworkExtractionError(
                "No selected OSM network nodes fall inside the analysis region.",
                error_code="osm_network_graph_empty",
            )
        if not retain_all:
            graph = ox.truncate.largest_component(graph, strongly=False)

        if connection_threshold is not None:
            kept_nodes: set[Any] = set()
            for component in nx.weakly_connected_components(graph):
                if len(component) >= connection_threshold:
                    kept_nodes.update(component)
            graph = graph.subgraph(kept_nodes).copy()
            if graph.number_of_nodes() == 0:
                raise NetworkExtractionError(
                    "The connection threshold removed every network component.",
                    error_code="osm_network_graph_empty",
                    context={"connection_threshold": connection_threshold},
                )

        street_count = ox.stats.count_streets_per_node(graph_guarded, nodes=graph.nodes)
        nx.set_node_attributes(graph, street_count, name="street_count")
        if legacy_fold is not None:
            assert fold_report is not None, "a fold has to report what it did"
            fold_report["arcs_read"] = graph.number_of_edges()
            fold_report["merged_distinct_ways"] = merged_distinct_ways(graph)
            folded = graph.to_undirected()
            fold_report["streets_folded"] = folded.number_of_edges()
            edges_pruned = nodes_pruned = 0
            if legacy_fold.dangle_prune_m is not None:
                edges_pruned, nodes_pruned = prune_short_dangles(
                    folded, legacy_fold.dangle_prune_m
                )
            if folded.number_of_nodes() == 0:
                raise NetworkExtractionError(
                    "The dead-end prune removed every street of the network.",
                    error_code="osm_network_graph_empty",
                    context={"dangle_prune_m": legacy_fold.dangle_prune_m},
                )
            fold_report.update(edges_pruned=edges_pruned, nodes_pruned=nodes_pruned)
            # OSMnx annotates ``project_graph`` for directed graphs only, but it takes an
            # undirected one and returns a directed one with an arc per street, the
            # direction each street was stored in, which is what is wanted.
            return ox.projection.project_graph(cast(Any, folded), to_crs=target_crs)
        return ox.projection.project_graph(graph, to_crs=target_crs)


def build_reference(
    pbf_path: Path,
    region_polygon: Any,
    params: NetworkLoaderParams,
    *,
    target_crs: str,
    work_dir: Path,
    source_metadata: PbfMetadata | None = None,
) -> tuple[nx.MultiDiGraph[Any, Any], dict[str, int]]:
    """The projected graph for ``params``, and the counts of the fold (empty without
    one)."""
    report: dict[str, int] = {}
    min_x, min_y, max_x, max_y = _guard_polygon(region_polygon).bounds
    profile = resolve_profile(params.profile)
    graph = build_osmnx_graph(
        xml_path=extract_network_xml(
            source_pbf=pbf_path,
            required_bounds=(min_x, min_y, max_x, max_y),
            profile=profile,
            work_dir=work_dir,
            source_metadata=source_metadata,
            # The fold's directions and keys follow the order the elements are read in.
            require_sorted=params.legacy_fold is not None,
        ),
        region_polygon=region_polygon,
        profile=profile,
        simplify=params.apply_osmnx_simplify,
        retain_all=params.retain_all,
        connection_threshold=params.connection_threshold,
        target_crs=target_crs,
        legacy_fold=params.legacy_fold,
        fold_report=report,
    )
    return graph, report
