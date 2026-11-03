"""Build the canonical GHSCI routable network from a prepared OSM PBF.

The certified ``columnar_v1`` builder is the default and preserves the deployed
OSMnx scientific operation order without XML materialization or NetworkX
allocation during construction. The OSMnx/XML builder remains an explicit
rollback option, and the only one that can build the legacy fold (``legacy_fold``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import resource
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self, cast
from uuid import UUID

import networkx as nx
import shapely
import shapely.wkb
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from ghsci.domain import NetworkProfile
from ghsci.loaders import _artifact_cache as ac
from ghsci.loaders._fingerprint import stream_file_into
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._legacy_network import (
    legacy_network_sha256,
    legacy_single_overpass_request,
    merged_distinct_ways,
    prune_short_dangles,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_METADATA_KEY,
    PreparedOsmAsset,
    validate_prepared_osm_asset,
)
from ghsci.loaders.builtins.osm_network_extract import (
    NETWORK_EXTRACTOR_VERSION,
    NETWORK_GUARD_M,
    NetworkExtractionError,
    NetworkExtractionManifest,
    PbfMetadata,
    extract_network_xml,
)
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, ExpectationSet, LoaderContext
from ghsci.spatial.network_versions import (
    COLUMNAR_FOLD_VERSION,
    COLUMNAR_NETWORK_BUILDER_VERSION,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

if TYPE_CHECKING:
    from ghsci.spatial.columnar_fold_build import ColumnarFoldResult
    from ghsci.spatial.columnar_network import ColumnarNetworkResult
    from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec

NETWORK_BUILDER_VERSION = "prepared-pbf-osmnx-v3"
NETWORK_LOADER_VERSION = "shared-columnar-network-v5"
_OSMNX_SETTINGS_LOCK = threading.Lock()
_log = logging.getLogger(__name__)

NetworkBuilderBackend = Literal["legacy_osmnx_xml", "columnar_v1"]
_COLUMNAR_COMPATIBILITY_FAILURES = frozenset(
    {
        "columnar_backend_unavailable",
        "columnar_simplifier_unavailable",
        # The fold on arrays knows which networks it cannot promise OSMnx's exact
        # result for (spatial/columnar_fold.py:FoldUnsupported) and hands them back.
        "columnar_fold_set_order",
        "columnar_fold_impossible_pattern",
    }
)

LEGACY_FOLD_VERSION: Literal["legacy-fold-v1"] = "legacy-fold-v1"
#: The fold's oracle: OSMnx's and networkx's own code. The fold can also be built on
#: arrays (``columnar_v1``, ``spatial/columnar_fold_build.py``), which is certified
#: against this builder and hands it the networks it cannot promise an equal result
#: for; this stays the builder a project or a deployment names to go back to it.
LEGACY_FOLD_BACKEND: NetworkBuilderBackend = "legacy_osmnx_xml"


class LegacyFoldSpec(BaseModel):
    """Build the network the way legacy GHSCI does (``_03``): read the OSM data as a
    directed graph, fold it into an undirected one with networkx's ``to_undirected``,
    and drop short dead-end edges. The fold keeps one edge per street in the direction
    networkx visited it, and sample points start at an edge's first vertex, so that
    direction decides where they sit. Resolver-owned from the methodology."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["legacy-fold-v1"] = LEGACY_FOLD_VERSION
    dangle_prune_m: PositiveFloat | None = None
    """Drop an edge shorter than this when one of its ends has no other edge, once
    over the folded graph (legacy: half the sample-point interval). ``None`` = keep
    every edge."""


class NetworkLoaderParams(BaseModel):
    """Validated, reader-independent input for ``NetworkLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    region_record_ref: str = "project_region"
    profile: NetworkProfile = "ghsci_pedestrian"
    retain_all: bool = False
    connection_threshold: PositiveInt | None = None
    component_min_nodes: PositiveInt | None = None
    """Methodology v1: retain every weak component with at least this many
    nodes at the final stage (``None`` = legacy largest-only). Resolver-owned
    from ``ProjectConfig.methodology``; the explicit ``connection_threshold``
    knob still applies afterwards."""
    edge_intersection_truncation: bool = False
    """Methodology v1: AOI truncation keeps edges whose geometry intersects the
    region, with boundary nodes, instead of both-endpoints-inside."""
    target_crs: str | None = None
    apply_osmnx_simplify: bool = True
    builder_backend: NetworkBuilderBackend = "columnar_v1"
    fallback_to_legacy_on_compatibility_error: bool = False
    legacy_fold: LegacyFoldSpec | None = Field(
        default=None,
        # Left out of every dump while unset, so the stored parameters, the ingestion
        # key's parameter term and the artifact cache key of every project that does
        # not use the fold stay byte-identical.
        exclude_if=lambda value: value is None,
    )
    """Build the legacy fold instead of ghsci's own bidirectional network. Resolver-
    owned from ``MethodologyPolicy.network_construction``."""

    @model_validator(mode="after")
    def _legacy_fold_shape(self) -> Self:
        if self.legacy_fold is None:
            return self
        # Either builder folds, to the same network. The fold takes any travel mode,
        # simplification and component threshold: legacy GHSCI's own network is the
        # fold with the defaults (``ghsci_pedestrian``, the only profile that mirrors
        # legacy's tag filter; simplified; no threshold), and other settings build a
        # different network because the project asked for one. It has no v1 shape:
        # legacy keeps the largest component and cuts by node.
        if self.component_min_nodes is not None or self.edge_intersection_truncation:
            raise ValueError(
                "legacy_fold builds the legacy network shape; component_min_nodes / "
                "edge_intersection_truncation (methodology v1) do not apply to it"
            )
        return self

    @model_validator(mode="after")
    def _fallback_requires_columnar(self) -> Self:
        if (
            self.fallback_to_legacy_on_compatibility_error
            and self.builder_backend != "columnar_v1"
        ):
            raise ValueError(
                "fallback_to_legacy_on_compatibility_error requires "
                "builder_backend='columnar_v1'"
            )
        return self

    @model_validator(mode="after")
    def _v1_shape_requires_columnar(self) -> Self:
        # The legacy OSMnx builder cannot express either policy; silently
        # building the v0 shape under a v1 methodology would be exactly the
        # kind of quiet science drift the versioning exists to prevent.
        if self.builder_backend != "columnar_v1" and (
            self.component_min_nodes is not None or self.edge_intersection_truncation
        ):
            raise ValueError(
                "component_min_nodes / edge_intersection_truncation (methodology "
                "v1 network shape) require builder_backend='columnar_v1'"
            )
        return self


class NetworkExpectations(ExpectationSet):
    expected_min_features: int = 1
    expected_min_nodes: int = 1
    expected_min_edges: int = 1


def _canonical_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, dict):
        return {
            str(key): _canonical_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple, set)):
        return sorted((_canonical_value(item) for item in value), key=repr)
    if hasattr(value, "wkb_hex"):
        return {"wkb_hex": value.wkb_hex}
    if hasattr(value, "item"):
        return _canonical_value(value.item())
    return str(value)


def _geometry_sha256(geometry: Any) -> str:
    """Stable identity for geometrically equivalent cache boundaries."""

    normalized = shapely.normalize(geometry)
    return hashlib.sha256(shapely.to_wkb(normalized, output_dimension=2)).hexdigest()


def _installed_version(distribution: str) -> str | None:
    """Return optional runtime identity without breaking the legacy rollback."""

    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


def _network_artifact_key(
    *,
    input_pbf_sha256: str,
    region_polygon: Any,
    guarded_polygon: Any,
    target_crs: str,
    params: NetworkLoaderParams,
    profile: Any,
    osmnx_version: str,
) -> tuple[str, dict[str, Any]]:
    """Return the project-independent scientific cache identity and manifest."""

    # The fold on arrays is its own builder: only fold artifacts take its version,
    # and a fold built by OSMnx keeps the key it always had.
    columnar_version = (
        COLUMNAR_NETWORK_BUILDER_VERSION
        if params.legacy_fold is None
        else COLUMNAR_FOLD_VERSION
    )
    builder_versions = (
        {"requested": columnar_version, "fallback": NETWORK_BUILDER_VERSION}
        if params.builder_backend == "columnar_v1"
        and params.fallback_to_legacy_on_compatibility_error
        else {
            "requested": (
                columnar_version
                if params.builder_backend == "columnar_v1"
                else NETWORK_BUILDER_VERSION
            )
        }
    )
    manifest = {
        "input_pbf_sha256": input_pbf_sha256,
        "region_geometry_sha256": _geometry_sha256(region_polygon),
        "guarded_geometry_sha256": _geometry_sha256(guarded_polygon),
        "target_crs": target_crs,
        "profile": profile.model_dump(mode="json"),
        "options": {
            "simplify": params.apply_osmnx_simplify,
            "retain_all": params.retain_all,
            "connection_threshold": params.connection_threshold,
            # v1 shape policies are part of the artifact's scientific
            # identity: a v1 project must never reuse a cached v0 network.
            "component_min_nodes": params.component_min_nodes,
            "edge_intersection_truncation": params.edge_intersection_truncation,
        },
        "builder_backend": params.builder_backend,
        "fallback_to_legacy_on_compatibility_error": (
            params.fallback_to_legacy_on_compatibility_error
        ),
        "builder_versions": builder_versions,
        "network_extractor_version": (
            NETWORK_EXTRACTOR_VERSION
            if params.builder_backend == "legacy_osmnx_xml"
            or params.fallback_to_legacy_on_compatibility_error
            else None
        ),
        "network_loader_version": NETWORK_LOADER_VERSION,
        "osmnx_version": osmnx_version,
        "table_runtime_versions": {
            distribution: _installed_version(distribution)
            for distribution in (
                "geopandas",
                "numpy",
                "pandas",
                "pyarrow",
                "scipy",
                "shapely",
            )
        },
        "duckdb_version": (
            _installed_version("duckdb")
            if params.builder_backend == "columnar_v1"
            else None
        ),
        "pyrosm_version": (
            _installed_version("pyrosm")
            if params.builder_backend == "columnar_v1"
            else None
        ),
    }
    if params.legacy_fold is not None:
        # Only when set, so no other network's key moves. The fold is networkx's own
        # code, and which edge keeps its attributes where two streets merge (and so
        # which way it is stored) follows its node and set iteration order: the
        # network is a function of the networkx version and, for colliding ids, of
        # the interpreter's set layout.
        manifest["legacy_fold"] = {
            **params.legacy_fold.model_dump(mode="json"),
            "networkx_version": _installed_version("networkx"),
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        }
    return ac.fingerprint("prepared_street_network_v1", manifest), manifest


def semantic_graph_sha256(graph: nx.MultiDiGraph[Any, Any]) -> str:
    """Hash graph semantics independently of insertion and set-derived order."""

    graph_attrs = {
        key: value for key, value in graph.graph.items() if key != "created_date"
    }
    payload = {
        "graph": _canonical_value(graph_attrs),
        "nodes": [
            [str(node), _canonical_value(data)]
            for node, data in sorted(
                graph.nodes(data=True), key=lambda row: str(row[0])
            )
        ],
        "edges": [
            [str(u), str(v), str(key), _canonical_value(data)]
            for u, v, key, data in sorted(
                graph.edges(keys=True, data=True),
                key=lambda row: (str(row[0]), str(row[1]), str(row[2])),
            )
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _described_network(meta: dict[str, Any]) -> dict[str, Any]:
    """The cached manifest without what measures a build rather than describes
    the network: stage timings, peak RSS and DuckDB spill bytes differ every
    time the same network is rebuilt, which made an identical network read as a
    changed sentinel. They stay in ``meta.json`` and in the build log."""
    described = {k: v for k, v in meta.items() if k != "performance"}
    extraction = described.get("extraction")
    if isinstance(extraction, dict):
        described["extraction"] = {
            k: v for k, v in extraction.items() if k != "spill_bytes"
        }
    return described


def _process_peak_rss_bytes() -> int:
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak if sys.platform == "darwin" else peak * 1024


@contextmanager
def _osmnx_profile_settings(profile: Any) -> Iterator[None]:
    """Set explicit OSMnx tag semantics and restore process-global settings."""

    import osmnx as ox

    with _OSMNX_SETTINGS_LOCK:
        saved_node_tags = list(ox.settings.useful_tags_node)
        saved_way_tags = list(ox.settings.useful_tags_way)
        try:
            ox.settings.useful_tags_node = list(profile.useful_node_tags)
            ox.settings.useful_tags_way = list(profile.useful_way_tags)
            yield
        finally:
            ox.settings.useful_tags_node = saved_node_tags
            ox.settings.useful_tags_way = saved_way_tags


def _guard_polygon(region_polygon: Any) -> Any:
    import osmnx as ox

    projected, projected_crs = ox.projection.project_geometry(region_polygon)
    guarded_projected = cast(Any, projected).buffer(NETWORK_GUARD_M)
    guarded, _ = ox.projection.project_geometry(
        guarded_projected, crs=projected_crs, to_latlong=True
    )
    return guarded


def _network_pbf_from_upstream(
    osm_result: LoaderRunResult,
    *,
    raw_sha256: str,
    required_bounds: tuple[float, float, float, float],
) -> tuple[PreparedOsmAsset, PbfMetadata | None]:
    """Resolve and validate the mandatory prepared-PBF contract."""
    standardized = osm_result.standardized_asset
    if standardized is None:
        raise NetworkExtractionError(
            "Upstream OsmLoader did not publish a standardized asset.",
            error_code="osm_prepared_artifact_missing",
        )
    payload = standardized.metadata_json.get(PREPARED_OSM_METADATA_KEY)
    if payload is None:
        raise NetworkExtractionError(
            f"Upstream OsmLoader metadata is missing required "
            f"{PREPARED_OSM_METADATA_KEY!r}.",
            error_code="osm_prepared_artifact_missing",
        )

    from ghsci.performance import current_task_performance

    verify_started = time.perf_counter()
    try:
        prepared = PreparedOsmAsset.model_validate(payload)
        validate_prepared_osm_asset(
            prepared,
            raw_content_sha256=raw_sha256,
            required_bounds=required_bounds,
        )
        recorder = current_task_performance()
        if recorder is not None:
            recorder.add_phase(
                "network.pbf_verify", time.perf_counter() - verify_started
            )
    except (TypeError, ValueError) as exc:
        raise NetworkExtractionError(
            f"Prepared OSM artifact is invalid: {exc}",
            error_code="osm_prepared_artifact_invalid",
        ) from exc

    metadata: PbfMetadata | None = None
    if prepared.completeness_strategy != "source_passthrough":
        # Neither prepared extractor relies on HeaderBBox. The manifest is the
        # trusted coverage assertion because it was atomically committed with
        # the consumer-complete extract and verified above.
        assert prepared.requested_bounds is not None
        metadata = PbfMetadata(
            bounds=prepared.requested_bounds,
            replication_timestamp=prepared.source_replication_timestamp,
        )
    return prepared, metadata


def _build_osmnx_graph(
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

    import osmnx as ox

    guarded_polygon = _guard_polygon(region_polygon)
    if legacy_fold is not None:
        # The fold reads nothing but the way kind and the direction rules: fewer
        # tags mean smaller attribute dicts to copy, and no other tag can change
        # the graph's topology, geometry or lengths.
        profile = profile.model_copy(
            update={"useful_way_tags": ("highway", "junction", "oneway")}
        )
    with _osmnx_profile_settings(profile):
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


@source_loader(
    provider="derived",
    integration_role="network",
    upstream_loaders=["region", "osm"],
    transformation_steps=["derive"],
    standardized_contract="network_v1",
    produces_feature_types=["network"],
    parameters=NetworkLoaderParams,
    expectation_set=NetworkExpectations,
)
class NetworkLoader:
    """Build and atomically publish the canonical compact network artifact."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.performance import current_task_performance
        from ghsci.roi._geometry import resolve_metric_crs
        from ghsci.spatial.network_io import (
            write_network_parquet,
            write_network_tables_parquet,
        )
        from ghsci.storage.errors import ExpectationSuiteFailed

        params = NetworkLoaderParams.model_validate(ctx.params)
        profile = resolve_profile(params.profile)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="NetworkLoader"
        )
        target_crs = resolve_metric_crs(region_polygon, params.target_crs)

        expectations = self._expectations()
        raw_asset = osm_result.raw_asset
        if raw_asset is None:
            raise ValueError("NetworkLoader: upstream OSM raw_asset is missing.")
        source_sha256 = str(raw_asset.content_sha256)
        guarded_polygon = _guard_polygon(region_polygon)
        min_x, min_y, max_x, max_y = guarded_polygon.bounds
        required_bounds = (
            float(min_x),
            float(min_y),
            float(max_x),
            float(max_y),
        )
        try:
            prepared_osm, source_metadata = _network_pbf_from_upstream(
                osm_result,
                raw_sha256=source_sha256,
                required_bounds=required_bounds,
            )
        except NetworkExtractionError as exc:
            raise ExpectationSuiteFailed(
                f"NetworkLoader: {exc}",
                context={
                    "error_code": exc.error_code,
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                    **exc.context,
                },
            ) from exc
        osmnx_version = version("osmnx")
        pbf_path = prepared_osm.path
        input_pbf_sha256 = prepared_osm.content_sha256
        single_overpass_request: bool | None = None
        if params.legacy_fold is not None:
            single_overpass_request = legacy_single_overpass_request(guarded_polygon)
            if not single_overpass_request:
                _log.warning(
                    "This region is large enough that legacy GHSCI would have fetched "
                    "its network from Overpass in several requests, in an order a PBF "
                    "cannot reproduce: the directions and keys of the legacy build "
                    "may differ from legacy's here."
                )

        def _build(staging: Path) -> None:
            recorder = current_task_performance()
            if recorder is not None:
                recorder.sample_memory("network_start")
            requested_backend = params.builder_backend
            used_backend: NetworkBuilderBackend = requested_backend
            fallback_used = False
            fallback_error_code: str | None = None
            graph: nx.MultiDiGraph[Any, Any] | None = None
            fold_report: dict[str, int] = {}
            columnar_result: ColumnarNetworkResult | ColumnarFoldResult | None = None
            extraction_manifest: NetworkExtractionManifest | None = None
            extraction_payload: dict[str, Any] | None = None
            backend_started = time.perf_counter()
            legacy_build_seconds = 0.0
            try:
                if requested_backend == "columnar_v1":
                    try:
                        columnar_result = (
                            self._build_columnar(
                                pbf_path=pbf_path,
                                region_polygon=region_polygon,
                                guarded_polygon=guarded_polygon,
                                params=params,
                                target_crs=target_crs,
                                work_dir=ctx.work_dir / "network-columnar",
                            )
                            if params.legacy_fold is None
                            else self._build_columnar_fold(
                                pbf_path=pbf_path,
                                region_polygon=region_polygon,
                                guarded_polygon=guarded_polygon,
                                params=params,
                                target_crs=target_crs,
                                work_dir=ctx.work_dir / "network-columnar",
                                fold_report=fold_report,
                            )
                        )
                    except NetworkExtractionError as exc:
                        if not (
                            params.fallback_to_legacy_on_compatibility_error
                            and exc.error_code in _COLUMNAR_COMPATIBILITY_FAILURES
                        ):
                            raise
                        fallback_used = True
                        fallback_error_code = exc.error_code
                        used_backend = "legacy_osmnx_xml"
                        _log.warning(
                            "Columnar network builder is incompatible; using the "
                            "explicitly enabled legacy fallback",
                            extra={
                                "event": "network_builder_fallback",
                                "component": "loaders",
                                "loader_role": "network",
                                "network_builder": requested_backend,
                                "network_builder_used": used_backend,
                                "fallback_used": True,
                                "error_code": exc.error_code,
                            },
                        )
                if used_backend == "legacy_osmnx_xml":
                    graph, extraction = self._build_graph(
                        pbf_path=pbf_path,
                        region_polygon=region_polygon,
                        params=params,
                        target_crs=target_crs,
                        work_dir=ctx.work_dir / "network",
                        required_bounds=required_bounds,
                        source_metadata=source_metadata,
                        fold_report=fold_report,
                    )
                    legacy_build_seconds = time.perf_counter() - backend_started
                    extraction_manifest = extraction
                else:
                    assert columnar_result is not None
                    extraction_payload = {
                        "extractor_version": "duckdb-st-readosm-v1",
                        "source_passes": 1,
                        "xml_bytes": 0,
                        **asdict(columnar_result.read_stats),
                    }
            except NetworkExtractionError as exc:
                raise ExpectationSuiteFailed(
                    f"NetworkLoader: {exc}",
                    context={
                        "error_code": exc.error_code,
                        "ingestion_run_id": str(ctx.ingestion_run_id),
                        **exc.context,
                    },
                ) from exc

            if columnar_result is not None and used_backend == "columnar_v1":
                built_nodes = len(columnar_result.nodes)
                built_edges = len(columnar_result.edges)
            else:
                assert graph is not None
                built_nodes = graph.number_of_nodes()
                built_edges = graph.number_of_edges()
            if (
                built_nodes < expectations.expected_min_nodes
                or built_edges < expectations.expected_min_edges
            ):
                raise ExpectationSuiteFailed(
                    f"NetworkLoader: built graph has {built_nodes} nodes and "
                    f"{built_edges} edges.",
                    context={
                        "error_code": "value_out_of_range",
                        "n_nodes": built_nodes,
                        "n_edges": built_edges,
                        "expected_min_nodes": expectations.expected_min_nodes,
                        "expected_min_edges": expectations.expected_min_edges,
                        "ingestion_run_id": str(ctx.ingestion_run_id),
                    },
                )

            if used_backend == "legacy_osmnx_xml":
                assert extraction_manifest is not None
                extraction_payload = extraction_manifest.to_dict()
            assert extraction_payload is not None

            nodes_path = staging / "nodes.parquet"
            edges_path = staging / "edges.parquet"
            serialize_started = time.perf_counter()
            if columnar_result is not None and used_backend == "columnar_v1":
                from ghsci.spatial.columnar_network import (
                    ColumnarNetworkResult,
                    columnar_manifest,
                )

                if params.legacy_fold is None:
                    assert isinstance(columnar_result, ColumnarNetworkResult)
                    write_network_tables_parquet(
                        columnar_result.nodes,
                        columnar_result.edges,
                        nodes_path,
                        edges_path,
                    )
                    columnar_metadata = columnar_manifest(columnar_result)
                    scientific_identity = {
                        "semantic_network_sha256": columnar_metadata[
                            "semantic_network_sha256"
                        ]
                    }
                    # Per-stage node/edge counts (guarded_raw → guarded_component →
                    # guarded_simplified → final_truncated → final_component): the
                    # only record of how much network each filter discarded.
                    # Computed all along and previously thrown away here, which
                    # left component/truncation losses invisible to users.
                    stage_counts = columnar_metadata["stage_counts"]
                    builder_version = COLUMNAR_NETWORK_BUILDER_VERSION
                else:
                    write_network_tables_parquet(
                        columnar_result.nodes,
                        columnar_result.edges,
                        nodes_path,
                        edges_path,
                        highway=True,
                    )
                    # The identity the OSMnx build of the fold has, over the same
                    # tables, so the two builders' networks compare by it.
                    scientific_identity = {
                        "semantic_legacy_network_sha256": legacy_network_sha256(
                            columnar_result.nodes, columnar_result.edges
                        )
                    }
                    stage_counts = {
                        name: asdict(count)
                        for name, count in columnar_result.stage_counts.items()
                    }
                    builder_version = COLUMNAR_FOLD_VERSION
                stage_seconds = dict(sorted(columnar_result.stage_seconds.items()))
                core_total = stage_seconds.pop("total")
                peak_rss_bytes = max(
                    columnar_result.peak_rss_bytes, _process_peak_rss_bytes()
                )
                spill_bytes = columnar_result.read_stats.spill_bytes
            else:
                assert graph is not None
                if params.legacy_fold is None:
                    write_network_parquet(graph, nodes_path, edges_path)
                    scientific_identity = {
                        "semantic_graph_sha256": semantic_graph_sha256(graph)
                    }
                else:
                    nodes_flat, edges_flat = write_network_parquet(
                        graph, nodes_path, edges_path, highway=True
                    )
                    # The fold's identity is the written tables (keys, the direction
                    # each edge is stored in, way kinds): a whole-graph payload costs
                    # as much memory again on a city-sized network.
                    scientific_identity = {
                        "semantic_legacy_network_sha256": legacy_network_sha256(
                            nodes_flat, edges_flat
                        )
                    }
                    del nodes_flat, edges_flat
                stage_counts = None  # legacy builder does not stage-count
                builder_version = NETWORK_BUILDER_VERSION
                stage_seconds = {"legacy_build": legacy_build_seconds}
                core_total = legacy_build_seconds
                peak_rss_bytes = _process_peak_rss_bytes()
                spill_bytes = 0
            stage_seconds["serialize_and_hash"] = (
                time.perf_counter() - serialize_started
            )
            checksum_started = time.perf_counter()
            artifact_digest = hashlib.sha256()
            for part in (nodes_path, edges_path):
                stream_file_into(artifact_digest, part)
            stage_seconds["artifact_checksum"] = time.perf_counter() - checksum_started
            stage_seconds["total"] = (
                core_total
                + stage_seconds["serialize_and_hash"]
                + stage_seconds["artifact_checksum"]
            )
            if recorder is not None:
                for name, seconds in stage_seconds.items():
                    if name != "total":
                        recorder.add_phase(f"network.{name}", seconds)
            manifest = {
                "network_builder_version": builder_version,
                "network_builder_backend_requested": requested_backend,
                "network_builder_backend_used": used_backend,
                "network_builder_fallback_used": fallback_used,
                "network_builder_fallback_error_code": fallback_error_code,
                "network_contract": "network_v1",
                "osmnx_version": osmnx_version,
                "source_pbf_sha256": source_sha256,
                "input_pbf_sha256": input_pbf_sha256,
                "prepared_osm": prepared_osm.model_dump(mode="json"),
                "profile": params.profile,
                "profile_bidirectional": profile.bidirectional,
                "filter_version": profile.filter_version,
                "target_crs": target_crs,
                "n_nodes": built_nodes,
                "n_edges": built_edges,
                "stage_counts": stage_counts,
                **scientific_identity,
                "artifact_sha256": artifact_digest.hexdigest(),
                "extraction": extraction_payload,
                "performance": {
                    "stage_seconds": stage_seconds,
                    "peak_rss_bytes": peak_rss_bytes,
                    "spill_bytes": spill_bytes,
                },
            }
            if params.legacy_fold is not None:
                # The request, counts of what the build did and whether legacy would
                # have fetched the region in one request; no timings, because this
                # block is part of the sentinel and an identical network must read as
                # an identical sentinel.
                manifest["legacy_fold"] = {
                    **params.legacy_fold.model_dump(mode="json"),
                    **fold_report,
                    "single_overpass_request": single_overpass_request,
                }
            (staging / "meta.json").write_text(json.dumps(manifest, indent=2))
            if recorder is not None:
                recorder.sample_memory("network_end")
                recorder.increment("network_nodes", built_nodes)
                recorder.increment("network_edges", built_edges)
                recorder.increment("network_fallbacks", int(fallback_used))
            _log.info(
                "Street-network artifact built",
                extra={
                    "event": "network_builder_complete",
                    "component": "loaders",
                    "loader_role": "network",
                    "network_builder": requested_backend,
                    "network_builder_used": used_backend,
                    "fallback_used": fallback_used,
                    "node_count": built_nodes,
                    "edge_count": built_edges,
                    "peak_rss_bytes": peak_rss_bytes,
                    "spill_bytes": spill_bytes,
                    "stage_seconds": stage_seconds,
                },
            )

        key, cache_identity = _network_artifact_key(
            input_pbf_sha256=input_pbf_sha256,
            region_polygon=region_polygon,
            guarded_polygon=guarded_polygon,
            target_crs=target_crs,
            params=params,
            profile=profile,
            osmnx_version=osmnx_version,
        )
        if ctx.cache_enabled and ctx.cache_dir is not None:
            cache_base = ctx.cache_dir / "prepared_network"
            landing_dir = cache_base / key[:2] / key
            artifact_scope = "shared"
        elif ctx.artifact_dir is not None:
            # The global cache kill switch disables cross-project reuse, but a
            # published sentinel must still point at durable project storage.
            cache_base = ctx.artifact_dir / "graph"
            landing_dir = cache_base / key
            artifact_scope = "project"
        else:
            raise ValueError(
                "NetworkLoader requires cache_dir or artifact_dir for durable "
                "network publication."
            )
        cached = ac.get_or_build_cached(
            ctx,
            landing_dir,
            ["nodes.parquet", "edges.parquet", "meta.json"],
            _build,
            artifact_key=key,
            artifact_kind="prepared_street_network",
            producer="ghsci.loaders.network",
            producer_version=NETWORK_LOADER_VERSION,
            input_manifest=cache_identity,
            force=ctx.force_refresh,
        )
        landing = cached.root_path
        meta = json.loads((landing / "meta.json").read_text())

        feature = FeatureWrite(
            id=feature_id_for(feature_type_id, ctx.source_id, "network"),
            feature_type_id=feature_type_id,
            type_slug="network",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=wkb_hex(region_polygon),
            name=None,
            source_record_ref="network",
            attributes_json={
                **_described_network(meta),
                "nodes_path": str(landing / "nodes.parquet"),
                "edges_path": str(landing / "edges.parquet"),
                "artifact_format": "geoparquet",
                "network_cache_key": key,
                "network_artifact_scope": artifact_scope,
                "retain_all": params.retain_all,
                "connection_threshold": params.connection_threshold,
                "apply_osmnx_simplify": params.apply_osmnx_simplify,
                "builder_backend": params.builder_backend,
                "fallback_to_legacy_on_compatibility_error": (
                    params.fallback_to_legacy_on_compatibility_error
                ),
            },
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(
            features=[feature],
            required_artifacts=[
                ac.required_artifact(
                    cached, ["nodes.parquet", "edges.parquet", "meta.json"]
                )
            ],
        )

    @classmethod
    def _expectations(cls) -> NetworkExpectations:
        spec = getattr(cls, "__loader_spec__", None)
        expectation_set = getattr(spec, "expectation_set", None)
        if expectation_set is not None:
            expectations = expectation_set()
            if isinstance(expectations, NetworkExpectations):
                return expectations
        return NetworkExpectations()

    def _build_graph(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        params: NetworkLoaderParams,
        target_crs: str,
        work_dir: Path,
        required_bounds: tuple[float, float, float, float] | None = None,
        source_metadata: PbfMetadata | None = None,
        fold_report: dict[str, int] | None = None,
    ) -> tuple[nx.MultiDiGraph[Any, Any], NetworkExtractionManifest]:
        profile = resolve_profile(params.profile)
        if required_bounds is None:
            guarded_polygon = _guard_polygon(region_polygon)
            min_x, min_y, max_x, max_y = guarded_polygon.bounds
            required_bounds = (
                float(min_x),
                float(min_y),
                float(max_x),
                float(max_y),
            )
        fold = params.legacy_fold
        xml_path, extraction = extract_network_xml(
            source_pbf=pbf_path,
            required_bounds=required_bounds,
            profile=profile,
            work_dir=work_dir,
            source_metadata=source_metadata,
            # The fold's directions and keys follow the order the elements are read in.
            require_sorted=fold is not None,
        )
        graph = _build_osmnx_graph(
            xml_path=xml_path,
            region_polygon=region_polygon,
            profile=profile,
            simplify=params.apply_osmnx_simplify,
            retain_all=params.retain_all,
            connection_threshold=params.connection_threshold,
            target_crs=target_crs,
            legacy_fold=fold,
            fold_report=fold_report,
        )
        return graph, extraction

    def _build_columnar(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        guarded_polygon: Any,
        params: NetworkLoaderParams,
        target_crs: str,
        work_dir: Path,
    ) -> ColumnarNetworkResult:
        from ghsci.spatial.columnar_network import (
            ColumnarNetworkBuildError,
            ColumnarNetworkOptions,
            build_columnar_network,
        )
        from ghsci.storage.duckdb.osm_network import (
            DuckDbOsmPbfNetworkReader,
            OsmPbfNetworkReadError,
        )

        spec = _columnar_read_spec(params)
        try:
            return build_columnar_network(
                reader=DuckDbOsmPbfNetworkReader(temp_parent=work_dir),
                pbf_path=pbf_path,
                region_polygon=region_polygon,
                guarded_polygon=guarded_polygon,
                read_spec=spec,
                target_crs=target_crs,
                options=ColumnarNetworkOptions(
                    simplify=params.apply_osmnx_simplify,
                    retain_all=params.retain_all,
                    connection_threshold=params.connection_threshold,
                    component_min_nodes=params.component_min_nodes,
                    edge_intersection_truncation=params.edge_intersection_truncation,
                ),
            )
        except (ColumnarNetworkBuildError, OsmPbfNetworkReadError) as exc:
            raise NetworkExtractionError(
                str(exc),
                error_code=exc.error_code,
                context={"network_builder_backend": "columnar_v1"},
            ) from exc

    def _build_columnar_fold(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        guarded_polygon: Any,
        params: NetworkLoaderParams,
        target_crs: str,
        work_dir: Path,
        fold_report: dict[str, int],
    ) -> ColumnarFoldResult:
        """The legacy fold on arrays: the network ``_build_graph`` gives, without a
        graph object. What it cannot promise OSMnx's exact result for it refuses with
        a code in ``_COLUMNAR_COMPATIBILITY_FAILURES``, and the caller builds the
        network with OSMnx."""
        from ghsci.spatial.columnar_fold_build import (
            ColumnarFoldOptions,
            build_columnar_fold,
        )
        from ghsci.spatial.columnar_network import ColumnarNetworkBuildError
        from ghsci.storage.duckdb.osm_network import (
            DuckDbOsmPbfNetworkReader,
            OsmPbfNetworkReadError,
        )

        assert params.legacy_fold is not None
        spec = _columnar_read_spec(params)
        try:
            result = build_columnar_fold(
                reader=DuckDbOsmPbfNetworkReader(temp_parent=work_dir),
                pbf_path=pbf_path,
                region_polygon=region_polygon,
                guarded_polygon=guarded_polygon,
                read_spec=spec,
                target_crs=target_crs,
                options=ColumnarFoldOptions(
                    simplify=params.apply_osmnx_simplify,
                    retain_all=params.retain_all,
                    connection_threshold=params.connection_threshold,
                    dangle_prune_m=params.legacy_fold.dangle_prune_m,
                ),
            )
        except (ColumnarNetworkBuildError, OsmPbfNetworkReadError) as exc:
            raise NetworkExtractionError(
                str(exc),
                error_code=exc.error_code,
                context={"network_builder_backend": "columnar_v1"},
            ) from exc
        fold_report.update(result.fold_report)
        return result


def _columnar_read_spec(params: NetworkLoaderParams) -> OsmNetworkReadSpec:
    """What the columnar reader selects for this project, after checking that the
    simplifier the columnar builders use is installed."""
    from ghsci.storage.interfaces.osm_network import (
        OsmNetworkReadSpec,
        OsmTagExclusion,
    )

    profile = resolve_profile(params.profile)
    if params.apply_osmnx_simplify:
        try:
            from pyrosm.graph_simplify import simplify_graph as _simplify_graph
        except ImportError as exc:
            raise NetworkExtractionError(
                "The columnar network backend requires pyrosm 0.13 or newer.",
                error_code="columnar_simplifier_unavailable",
                context={"network_builder_backend": "columnar_v1"},
            ) from exc
        del _simplify_graph
    return OsmNetworkReadSpec(
        required_tags=profile.required_tags,
        exclusions=tuple(
            OsmTagExclusion(key=rule.key, pattern=rule.pattern)
            for rule in profile.exclusions
        ),
        bidirectional=profile.bidirectional,
    )


__all__ = [
    "LEGACY_FOLD_BACKEND",
    "LEGACY_FOLD_VERSION",
    "NETWORK_BUILDER_VERSION",
    "NETWORK_LOADER_VERSION",
    "LegacyFoldSpec",
    "NetworkBuilderBackend",
    "NetworkExpectations",
    "NetworkLoader",
    "NetworkLoaderParams",
    "semantic_graph_sha256",
]
