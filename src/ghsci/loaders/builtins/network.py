"""Build the canonical GHSCI routable network from a prepared OSM PBF.

The network is built on arrays, with no graph object: ``spatial/columnar_network.py``
for ghsci's own network and ``spatial/columnar_fold_build.py`` for the one legacy GHSCI
builds (``legacy_fold``). Both keep OSMnx's operation order and are tested against
OSMnx and networkx themselves (``tests/_support/osmnx_reference.py``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

import shapely
import shapely.wkb
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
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
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_METADATA_KEY,
    PreparedOsmAsset,
    validate_prepared_osm_asset,
)
from ghsci.loaders.builtins.osm_network_extract import (
    NETWORK_GUARD_M,
    NetworkExtractionError,
    read_pbf_metadata,
    validate_pbf_coverage,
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

NETWORK_LOADER_VERSION = "shared-columnar-network-v5"
_log = logging.getLogger(__name__)

LEGACY_FOLD_VERSION: Literal["legacy-fold-v1"] = "legacy-fold-v1"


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
    target_crs: str | None = None
    apply_osmnx_simplify: bool = True
    legacy_fold: LegacyFoldSpec | None = Field(
        default=None,
        # Left out of every dump while unset, so the stored parameters, the ingestion
        # key's parameter term and the artifact cache key of every project that does
        # not use the fold stay byte-identical.
        exclude_if=lambda value: value is None,
    )
    """Build the legacy fold instead of ghsci's own bidirectional network. Resolver-
    owned from ``MethodologyPolicy.network_construction``."""


class NetworkExpectations(ExpectationSet):
    expected_min_features: int = 1
    expected_min_nodes: int = 1
    expected_min_edges: int = 1


def _geometry_sha256(geometry: Any) -> str:
    """Stable identity for geometrically equivalent cache boundaries."""

    normalized = shapely.normalize(geometry)
    return hashlib.sha256(shapely.to_wkb(normalized, output_dimension=2)).hexdigest()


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
        },
        "builder_version": (
            COLUMNAR_NETWORK_BUILDER_VERSION
            if params.legacy_fold is None
            else COLUMNAR_FOLD_VERSION
        ),
        "network_loader_version": NETWORK_LOADER_VERSION,
        "osmnx_version": osmnx_version,
        "runtime_versions": {
            distribution: version(distribution)
            for distribution in (
                "duckdb",
                "geopandas",
                "numpy",
                "pandas",
                "pyarrow",
                "pyproj",
                "pyrosm",
                "scipy",
                "shapely",
            )
        },
    }
    if params.legacy_fold is not None:
        manifest["legacy_fold"] = params.legacy_fold.model_dump(mode="json")
    return ac.fingerprint("prepared_street_network_v1", manifest), manifest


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
) -> PreparedOsmAsset:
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

    return prepared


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
        from ghsci.spatial.columnar_network import (
            process_peak_rss_bytes,
            semantic_network_tables_sha256,
        )
        from ghsci.spatial.network_io import write_network_tables_parquet
        from ghsci.storage.errors import ExpectationSuiteFailed

        params = NetworkLoaderParams.model_validate(ctx.params)
        profile = resolve_profile(params.profile)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="NetworkLoader"
        )
        target_crs = params.target_crs or _upstreams.run_metric_crs(
            region_result, loader_name="NetworkLoader"
        )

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
            prepared_osm = _network_pbf_from_upstream(
                osm_result,
                raw_sha256=source_sha256,
                required_bounds=required_bounds,
            )
            if (
                params.legacy_fold is not None
                and prepared_osm.completeness_strategy == "source_passthrough"
            ):
                # An uploaded file is used as it is: the fold needs the whole area
                # legacy would have fetched, so its header has to say it is there.
                validate_pbf_coverage(
                    read_pbf_metadata(prepared_osm.path), required_bounds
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
            try:
                result = self._build_network(
                    pbf_path=pbf_path,
                    region_polygon=region_polygon,
                    guarded_polygon=guarded_polygon,
                    params=params,
                    target_crs=target_crs,
                    work_dir=ctx.work_dir / "network",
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

            built_nodes = len(result.nodes)
            built_edges = len(result.edges)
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

            nodes_path = staging / "nodes.parquet"
            edges_path = staging / "edges.parquet"
            serialize_started = time.perf_counter()
            write_network_tables_parquet(
                result.nodes,
                result.edges,
                nodes_path,
                edges_path,
                highway=params.legacy_fold is not None,
            )
            if params.legacy_fold is None:
                builder_version = COLUMNAR_NETWORK_BUILDER_VERSION
                scientific_identity = {
                    "semantic_network_sha256": semantic_network_tables_sha256(
                        result.nodes, result.edges
                    )
                }
            else:
                builder_version = COLUMNAR_FOLD_VERSION
                scientific_identity = {
                    "semantic_legacy_network_sha256": legacy_network_sha256(
                        result.nodes, result.edges
                    )
                }
            stage_seconds = dict(sorted(result.stage_seconds.items()))
            core_total = stage_seconds.pop("total")
            peak_rss_bytes = max(result.peak_rss_bytes, process_peak_rss_bytes())
            spill_bytes = result.read_stats.spill_bytes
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
                "network_contract": "network_v1",
                "osmnx_version": osmnx_version,
                "source_pbf_sha256": source_sha256,
                "input_pbf_sha256": input_pbf_sha256,
                # Without its path: a saved snapshot's download holds this file.
                "prepared_osm": prepared_osm.model_dump(mode="json", exclude={"path"}),
                "profile": params.profile,
                "profile_bidirectional": profile.bidirectional,
                "filter_version": profile.filter_version,
                "target_crs": target_crs,
                "n_nodes": built_nodes,
                "n_edges": built_edges,
                # How much network each filter discarded, stage by stage.
                "stage_counts": {
                    name: asdict(count) for name, count in result.stage_counts.items()
                },
                **scientific_identity,
                "artifact_sha256": artifact_digest.hexdigest(),
                "extraction": {
                    "extractor_version": "duckdb-st-readosm-v1",
                    **asdict(result.read_stats),
                },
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
                    **cast("ColumnarFoldResult", result).fold_report,
                    "single_overpass_request": single_overpass_request,
                }
            (staging / "meta.json").write_text(json.dumps(manifest, indent=2))
            if recorder is not None:
                recorder.sample_memory("network_end")
                recorder.increment("network_nodes", built_nodes)
                recorder.increment("network_edges", built_edges)
            _log.info(
                "Street-network artifact built",
                extra={
                    "event": "network_builder_complete",
                    "component": "loaders",
                    "loader_role": "network",
                    "network_builder": builder_version,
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

    def _build_network(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        guarded_polygon: Any,
        params: NetworkLoaderParams,
        target_crs: str,
        work_dir: Path,
    ) -> ColumnarNetworkResult:
        """The network's two tables: the legacy fold's when it is asked for, else
        ghsci's own."""
        from ghsci.spatial.columnar_fold_build import (
            ColumnarFoldOptions,
            build_columnar_fold,
        )
        from ghsci.spatial.columnar_network import (
            ColumnarNetworkBuildError,
            ColumnarNetworkOptions,
            build_columnar_network,
        )
        from ghsci.storage.duckdb.osm_network import (
            DuckDbOsmPbfNetworkReader,
            OsmPbfNetworkReadError,
        )

        reader = DuckDbOsmPbfNetworkReader(temp_parent=work_dir)
        area: dict[str, Any] = {
            "pbf_path": pbf_path,
            "region_polygon": region_polygon,
            "guarded_polygon": guarded_polygon,
            "read_spec": _read_spec(params),
            "target_crs": target_crs,
        }
        settings: dict[str, Any] = {
            "simplify": params.apply_osmnx_simplify,
            "retain_all": params.retain_all,
            "connection_threshold": params.connection_threshold,
        }
        try:
            if params.legacy_fold is None:
                return build_columnar_network(
                    reader=reader, options=ColumnarNetworkOptions(**settings), **area
                )
            return build_columnar_fold(
                reader=reader,
                options=ColumnarFoldOptions(
                    **settings, dangle_prune_m=params.legacy_fold.dangle_prune_m
                ),
                **area,
            )
        except (ColumnarNetworkBuildError, OsmPbfNetworkReadError) as exc:
            raise NetworkExtractionError(str(exc), error_code=exc.error_code) from exc


def _read_spec(params: NetworkLoaderParams) -> OsmNetworkReadSpec:
    """What the reader selects for this project."""
    from ghsci.storage.interfaces.osm_network import (
        OsmNetworkReadSpec,
        OsmTagExclusion,
    )

    profile = resolve_profile(params.profile)
    return OsmNetworkReadSpec(
        required_tags=profile.required_tags,
        exclusions=tuple(
            OsmTagExclusion(key=rule.key, pattern=rule.pattern)
            for rule in profile.exclusions
        ),
        bidirectional=profile.bidirectional,
    )


__all__ = [
    "LEGACY_FOLD_VERSION",
    "NETWORK_LOADER_VERSION",
    "LegacyFoldSpec",
    "NetworkExpectations",
    "NetworkLoader",
    "NetworkLoaderParams",
]
