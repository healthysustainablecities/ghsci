"""``NetworkLoader`` — derives a routable pedestrian street network
from OsmLoader's raw PBF (M8 slice 4).

Per ``docs/architecture/M8_PLAN.md`` slice 4: street-network
derivation for accessibility computations. The legacy v0
(``process/subprocesses/_03_create_network_resources.py``) used
``osmnx.graph_from_polygon`` against Overpass at runtime, pinned
to the OSM publication date via ``ox.settings.overpass_settings``.
That breaks reproducibility (Overpass mirrors flake; airgapped
deploys impossible) and ties the loader to a network call.

v2 sources the OSM bytes from OsmLoader's already-fetched Raw
PBF — ``upstreams["osm"].raw_asset.path`` — and reads the
pedestrian network out via ``pyrosm`` (offline PBF reader; no
Overpass dependency). The returned nodes + edges
``GeoDataFrame``\\s feed ``osmnx.graph_from_gdfs`` and the standard
OSMnx routable-network pipeline (``simplify_graph``,
weakly-connected-component pruning, ``project_graph``).

**Routing graph = the simplified graph.** This is the
industry-standard routable representation (OSMnx/Boeing, Pandana,
and engines like OTP/Valhalla/r5): intersection nodes joined by
polyline edges, largest connected component retained. We do **not**
run ``osmnx.consolidate_intersections(rebuild_graph=True)`` to mint
the routing graph — that is an *analysis* convenience for
intersection-density statistics, and rebuilding the graph from it
collapses dense clusters into super-nodes with straight radial
connectors (the "starburst" artifact). The intersection-density
metric that wants consolidation is computed **non-destructively**
by the accessibility density indicator (``intersection_count_tolerance_m``,
``rebuild_graph=False``), so the routing graph stays clean.

**Output**: two **GeoArrow-encoded GeoParquet** files —
``nodes.parquet`` (osmid, x, y, Point) and ``edges.parquet``
(u, v, key, length, LineString) — under the durable
``ctx.artifact_dir``, referenced from a single sentinel ``network``
feature in ``CuratedWriteBatch``. The sentinel's ``attributes_json``
carries ``nodes_path``/``edges_path``/``artifact_sha256`` + summary
stats (``n_nodes``, ``n_edges``, ``target_crs``,
``connection_threshold``, ``profile``, ``retain_all``,
``apply_osmnx_simplify``) so
downstream accessibility indicators can locate + rebuild the graph
+ audit how it was built without re-running NetworkLoader. The
sentinel feature is the architectural anchor: lifecycle (current /
retired), lineage, and a stable ``source_record_ref`` so re-applies
retire-and-replace cleanly.

**Persistence format**: GeoArrow GeoParquet nodes+edges (replacing
the prior pickled NetworkX blob). Rationale: portable, version-safe
(pickle breaks across NetworkX/Python versions), DuckDB/QGIS-
inspectable, and GeoArrow-encodable (homogeneous geom per file →
zero-copy to lonboard/deck.gl). The accessibility indicators rebuild the
in-memory osmnx graph via ``graph_from_gdfs`` on load, so routing
and the intersection-density count path operate on the same
on-disk graph.

**No PostGIS / pgRouting**: per the plan's "single-tenant
single-machine v1" posture (``16_SECURITY_AND_DEPLOYMENT.md``).
The graph lives on disk; routing happens in-process via NetworkX
or rustworkx (M7 dep already vendored).

**Configurable pipeline.** The graph is built as an ordered
sequence of steps; every step is gated on a parameter so a
``ProjectConfig`` can mix-and-match them per indicator family.
Steps run only if their gate is enabled:

  1. **Read PBF** → pyrosm (current; only reader implemented in
     v1) extracts ``(nodes_gdf, edges_gdf)`` filtered by the travel-mode
     ``profile`` (resolved to a pyrosm network_type via ``NETWORK_PROFILES``).
  2. **Adapt to osmnx contract** (``_prepare_for_osmnx``):
     normalise pyrosm's column names + index shape; drop dangling
     edges whose endpoints fell outside the bbox clip. Always
     runs — pyrosm output is not directly osmnx-compatible.
  3. **Build NetworkX graph** (``ox.graph_from_gdfs``). Always
     runs.
  4. **Simplify** — gated on ``apply_osmnx_simplify`` (default
     ``True``). Collapses degree-2 chain nodes (shape vertices
     along straight street segments) into edge geometry, leaving
     true intersection nodes joined by polyline edges. This is the
     standard routable representation; leave ``True`` unless an
     indicator specifically needs raw shape-vertex topology.
     **Two simplify sites, one per reader** — the flag is honoured
     at different points because ordering matters:

     - ``pyrosm``: external ``ox.simplify_graph`` on the clipped
       graph (this step).
     - ``overpass``: passed INTO ``ox.graph_from_polygon``, which
       simplifies the +500 m-buffered download and then truncates
       to the polygon *without re-simplifying* — deliberately
       retaining boundary degree-2 nodes whose cross street lies
       just outside the polygon (legacy v0 relies on exactly this
       internal ordering; an external post-truncation simplify
       collapses those nodes and breaks graph parity).
  5. **Largest-component prune** — gated on ``retain_all=False``
     (default). Drop everything except the largest weakly-
     connected component.
  6. **Component-size threshold prune** — gated on
     ``connection_threshold`` (default ``None``). Drop components
     smaller than the threshold.
  7. **Project to metric CRS** (``ox.project_graph``). Always
     runs (length-based metrics need metres).

The intersection-density indicator does its own non-destructive
intersection count
(``intersection_count_tolerance_m``, ``rebuild_graph=False``); the
routing graph is never rebuilt by consolidation here.

**Reader alternatives evaluated (M10.6.4)**:

- **QuackOSM** (DuckDB-native PBF reader): unsuitable for graph
  extraction. It's a feature extractor — each highway-tagged way
  becomes one LineString, no per-segment OSM node IDs are
  exposed, and there is no ``get_network()`` preset. A custom
  adapter that explodes LineStrings into segments and synthesizes
  node IDs from coordinates was prototyped on Las Palmas: best
  configuration hit +0.7% on edges but +16.5% on nodes, and node
  IDs were synthetic (no feature-level legacy parity possible).
  Read time was 17 s (slower than pyrosm's integrated 9 s). Not
  worth the dependency.

- **pyosmium** (low-level libosmium binding): gives raw node
  refs and would enable feature-level parity. Substantially more
  adapter code than pyrosm; tracked as a future ``pbf_reader``
  option if feature-id parity becomes a hard requirement.
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, PositiveInt

from ghsci.loaders._fingerprint import stream_file_into
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins.network_profiles import NetworkProfile, resolve_profile
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

# ``pyrosm.config.Conf.network_filters`` is process-global; serialize every
# pyrosm read through this lock so a concurrent NetworkLoader run (FastAPI
# threadpool / pytest-xdist) can't observe or corrupt a transiently-patched
# highway-exclude filter. See ``NetworkLoader._read_pbf_to_gdfs``.
_PYROSM_CONF_LOCK = threading.Lock()

# ``osmnx.settings.overpass_settings`` is equally process-global; serialize the
# mutate → query → restore sequence in ``_read_overpass_to_graph`` so a
# concurrent date-pinned Overpass read can't bleed its ``[date:"..."]`` pin
# into (or have its restore clobbered by) another run's query.
_OVERPASS_SETTINGS_LOCK = threading.Lock()


class NetworkLoaderParams(BaseModel):
    """Validated input for ``NetworkLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for the ``network`` sentinel
    feature. Caller is responsible for upserting the feature_type
    (``geometry_family="polygon"`` — the sentinel carries the AOI
    polygon as its geometry)."""

    region_record_ref: str = "project_region"
    """Source-record-ref of the upstream RegionLoader feature whose
    bbox bounds the pyrosm extraction. Same convention as
    ``RasterGridLoader.region_record_ref``."""

    profile: NetworkProfile = "ghsci_pedestrian"
    """Travel-mode profile the network is built for — ``ghsci_pedestrian``
    (default; the published GHSCI methodology pedestrian filter) / ``walking``
    / ``cycling`` / ``driving`` (OSMnx/pyrosm built-in filters). The profile
    drives the OSM edge filter; the concrete mode-specific rules (pyrosm/osmnx
    network_type, edge excludes, overpass filter) come from
    ``network_profiles.NETWORK_PROFILES``, so no mode-specific constant is
    hardcoded in this loader."""

    pbf_reader: Literal["overpass", "pyrosm"] = "overpass"
    """PBF reader implementation.

    ``"overpass"`` (default): online —
    queries the Overpass API via ``osmnx.graph_from_polygon`` with
    the project region polygon and a custom highway filter. This is
    the direct OSMnx path and reproduces legacy
    ``_03_create_network_resources.py`` behavior, including the
    data-snapshot subtleties (Overpass may filter or deduplicate
    differently than what's encoded in the local PBF).

    Requires internet connectivity at apply time. Combine with
    ``overpass_date`` to pin a historical snapshot.

    ``"pyrosm"``: offline, reproducible — reads the OSM bytes from
    OsmLoader's already-fetched PBF via the ``pyrosm`` library. This
    remains useful for airgapped deploys, but it is not
    graph-identical to OSMnx/Overpass for the same AOI."""

    overpass_date: str | None = None
    """ISO-8601 timestamp (``YYYY-MM-DDTHH:MM:SSZ``) or just date
    (``YYYY-MM-DD``) at which to query Overpass — the strict
    reproducibility pin. ``None`` (default) uses Overpass current.
    Translates to ``osmnx.settings.overpass_settings =
    '[out:json][timeout:90][date:"<value>"]'`` per legacy
    ``_03_create_network_resources.py``.

    Only meaningful when ``pbf_reader="overpass"``. Ignored otherwise.

    With ``pbf_reader="overpass"`` the loader has no ``source_fingerprint``
    (there are no local source bytes to hash, and fingerprinting must not
    hit the network), so the runner's idempotency key is built from params
    + upstream ids alone. Freshness of a dateless config is governed by
    ``overpass_cache_window`` (derived by the resolver from
    ``street_network.overpass_max_age_days``); only a dateless config with
    the freshness window disabled pins the first apply's graph forever
    (until "Refresh sources" or a config change)."""

    overpass_cache_window: str | None = None
    """Resolver-owned freshness-window token (e.g. ``"2026-06-21"`` — the
    epoch-anchored start date of the current window derived from
    ``street_network.overpass_max_age_days``). Participates in the ingestion
    idempotency key ONLY — it is never sent to Overpass, so a rebuild always
    queries *current* data. Within a window the token (and thus the key) is
    stable → the cached graph is reused; when the window rolls the token
    changes → the next apply rebuilds. ``None`` = no windowing (explicit
    ``overpass_date`` set, freshness disabled, or the pyrosm reader)."""

    overpass_filter_override: str | None = None
    """Advanced: override the profile's Overpass-QL ``custom_filter`` for the
    ``ox.graph_from_polygon`` call. ``None`` (default) uses the profile's
    filter from ``NETWORK_PROFILES`` (ghsci_pedestrian → the Boeing & Higgs
    2022 pedestrian regex; walking/cycling/driving → osmnx's built-in filter
    for that mode). Only meaningful when ``pbf_reader="overpass"``."""

    edge_filter_overrides: list[str] | None = None
    """Advanced: override the profile's pyrosm highway-exclude list. ``None``
    (default) uses the profile's ``edge_excludes`` from ``NETWORK_PROFILES``.

    ``ghsci_pedestrian`` ships the Boeing & Higgs legacy-parity list
    ``["motor","proposed","construction","abandoned","platform","raceway",
    "motorway","motorway_link"]`` as its profile default — i.e. KEEP
    ``cycleway`` (pedestrians walk on them), which closed the Las Palmas
    v2-vs-legacy node-count gap from −8.2% to −6.2%. ``walking`` uses
    pyrosm's built-in walking filter (``edge_excludes=None``). Applied at
    runtime by patching
    ``pyrosm.config.Conf.network_filters[<network_type>]['highway']``."""

    retain_all: bool = False
    """When ``False`` (default), drop everything except the largest
    weakly-connected component — the legacy v0 default. When
    ``True``, keep every island (legitimate islands like Hong
    Kong's outlying districts; tradeoff: includes mapping-error
    isolates that may snap origin/destination samples to broken
    networks)."""

    connection_threshold: PositiveInt | None = None
    """When set, drop weakly-connected components whose node count
    falls below the threshold. ``None`` (default) keeps every
    component the largest-component / retain_all logic produced.
    Legacy used a threshold-by-distance; node-count is the v2
    simplification — a future v1.x can add edge-length-based
    pruning if needed."""

    target_crs: str | None = None
    """Metric CRS for ``project_graph``. When unset, the loader auto-picks a
    local UTM CRS from the resolved region centroid. Must be metric:
    edge-length-based indicators assume metres."""

    apply_osmnx_simplify: bool = True
    """Run ``osmnx.simplify_graph`` after ``graph_from_gdfs`` and
    before ``project_graph``. Collapses degree-2 chain nodes (shape
    vertices along straight street segments) into edge geometry,
    leaving true intersection nodes joined by polyline edges.

    ``True`` (default) is the standard routable representation used
    across OSMnx/Pandana and routing engines (OTP/Valhalla/r5):
    routing happens between intersections, with each logical street
    a single edge — so "intersections per km" and edge-length
    metrics behave correctly. Without simplification, intersection
    density over-reports badly (every shape vertex counts as a
    node).

    Set ``False`` only for the rare indicator that genuinely needs
    raw shape-vertex topology. The choice is per-loader-run, so a
    project can parameterize two separate NetworkLoader sources in
    its ``ProjectConfig`` if it needs both."""


class NetworkExpectations(ExpectationSet):
    """Validation suite for ``NetworkLoader``.

    The sentinel feature itself doesn't carry the routability — its
    payload (graph artifact + counts) does. We assert minimum graph
    size via a custom check inside ``derive`` rather than via
    ``expected_min_features`` (which would always be 1 here)."""

    expected_min_features: int = 1
    expected_min_nodes: int = 1
    expected_min_edges: int = 1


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
    """Derives a routable pedestrian network from the upstream OsmLoader's
    raw PBF, persists it as GeoArrow GeoParquet nodes+edges, emits a single
    sentinel feature carrying the artifact references + summary stats."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = NetworkLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        pbf_path: Path | None = None
        if params.pbf_reader == "pyrosm":
            osm_result: LoaderRunResult = upstreams["osm"]
            pbf_path = _upstreams.require_osm_asset(
                osm_result, kind="raw", loader_name="NetworkLoader"
            )
            if not pbf_path.exists():
                raise FileNotFoundError(
                    f"NetworkLoader: upstream OSM raw PBF {pbf_path!s} not "
                    "found on disk. Either the Raw zone was cleaned between "
                    "loaders (don't do that) or the apply pipeline is "
                    "skipping the OsmLoader fetch_raw step (file a bug)."
                )

        region_result: LoaderRunResult = upstreams["region"]
        # The edge-effect-mitigation buffer (legacy ``study_buffer``) is applied
        # once, in RegionLoader, as the ``project_region_buffered`` feature. When
        # a buffer is configured the resolver points ``region_record_ref`` at it,
        # so NetworkLoader builds the graph from whatever region it selects — no
        # per-loader buffering here.
        region_polygon = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="NetworkLoader"
        )
        from ghsci.roi._geometry import resolve_metric_crs

        # An explicitly-configured target_crs that doesn't cover the AOI (e.g. a
        # region-specific CRS carried over to a far-away region) projects the
        # network to infinite coordinates — resolve_metric_crs rejects it with the
        # correct local UTM; None auto-picks the zone.
        target_crs = resolve_metric_crs(region_polygon, params.target_crs)

        # Tier-2 **input-addressed** artifact cache. Key off the runner's
        # per-loader input fingerprint (params + upstream OSM/region identity),
        # so a rebuild with unchanged inputs SKIPS the expensive pyrosm/osmnx
        # graph build *entirely* — the old cache content-addressed the OUTPUT
        # bytes, so it could only skip the parquet write, never the build. Any
        # network param (profile, simplify, prune, filters, target_crs) or
        # upstream change → a new fingerprint → a rebuild. ``force_refresh``
        # rebuilds regardless (and, for pbf_reader="overpass", re-queries to pull
        # the latest snapshot). Falls back to a local fingerprint when the
        # context carries none (a caller that bypassed the runner).
        import json

        from ghsci.loaders import _artifact_cache as ac
        from ghsci.spatial.network_io import write_network_parquet
        from ghsci.storage.errors import ExpectationSuiteFailed

        if ctx.artifact_dir is None:
            raise ValueError(
                "NetworkLoader: ctx.artifact_dir is None. The network "
                "GeoParquet artifacts must land in a durable per-project "
                "directory outside the per-run scratch tree (which operators "
                "may clean by TTL). Configure the runner with "
                "`artifact_dir=<deployment.storage.data_dir>/artifacts/"
                "<project_id>` (or analogous) before applying this loader."
            )
        # Validation floors from the spec's ``NetworkExpectations`` (defaults
        # 1/1), enforced inside the build BEFORE any artifact lands on disk — so
        # a misconfigured empty graph fails the run and never caches.
        expectations = self._expectations()
        min_nodes = expectations.expected_min_nodes
        min_edges = expectations.expected_min_edges

        # osmnx (overpass mode) keeps a process-global HTTP cache. Manage it under the
        # deployment cache root (``cache.dir/osmnx``) so it is counted + cleared like
        # every other download, instead of osmnx's stray CWD-relative ``./cache``.
        # ``None`` when there is no managed cache root OR caching is globally disabled
        # (``cache.enabled=False``) — then osmnx caching is turned off rather than
        # left writing to the default location.
        osmnx_cache_dir = (
            ctx.cache_dir / "osmnx"
            if ctx.cache_dir is not None and ctx.cache_enabled
            else None
        )

        def _build(staging: Path) -> None:
            graph = self._build_graph(
                pbf_path=pbf_path,
                region_polygon=region_polygon,
                params=params,
                target_crs=target_crs,
                osmnx_cache_dir=osmnx_cache_dir,
            )
            built_nodes = graph.number_of_nodes()
            built_edges = graph.number_of_edges()
            if built_nodes < min_nodes or built_edges < min_edges:
                raise ExpectationSuiteFailed(
                    f"NetworkLoader: built graph has {built_nodes} nodes and "
                    f"{built_edges} edges — at least {min_nodes} node(s) and "
                    f"{min_edges} edge(s) are required. "
                    "Check params.profile matches your PBF's tagging "
                    "and params.region_record_ref points at the right AOI.",
                    context={
                        "error_code": "value_out_of_range",
                        "n_nodes": built_nodes,
                        "n_edges": built_edges,
                        "expected_min_nodes": min_nodes,
                        "expected_min_edges": min_edges,
                        "ingestion_run_id": str(ctx.ingestion_run_id),
                    },
                )
            stage_nodes = staging / "nodes.parquet"
            stage_edges = staging / "edges.parquet"
            write_network_parquet(graph, stage_nodes, stage_edges)
            digest = hashlib.sha256()
            for part in (stage_nodes, stage_edges):
                stream_file_into(digest, part)
            # ``meta.json`` lets a cache HIT emit the sentinel (counts + artifact
            # sha) without rebuilding the graph.
            (staging / "meta.json").write_text(
                json.dumps(
                    {
                        "n_nodes": built_nodes,
                        "n_edges": built_edges,
                        "artifact_sha256": digest.hexdigest(),
                    }
                )
            )

        key = ctx.input_fingerprint or ac.fingerprint(
            ctx.params, shapely.wkb.dumps(region_polygon).hex(), target_crs
        )
        landing = ac.get_or_build(
            ctx.artifact_dir / "graph" / key[:16],
            ["nodes.parquet", "edges.parquet", "meta.json"],
            _build,
            force=ctx.force_refresh,
        )
        meta = json.loads((landing / "meta.json").read_text())
        n_nodes = int(meta["n_nodes"])
        n_edges = int(meta["n_edges"])
        content_sha256 = str(meta["artifact_sha256"])
        nodes_path = landing / "nodes.parquet"
        edges_path = landing / "edges.parquet"

        # The sentinel carries the AOI polygon as its geometry — the
        # network IS scoped to that polygon, so the natural
        # representative geometry is the polygon itself. Keeps
        # spatial joins on the network sentinel meaningful (e.g.
        # "which network is project X using?" → ``ST_Intersects``).
        source_record_ref = "network"
        feature_id = feature_id_for(feature_type_id, ctx.source_id, source_record_ref)
        feature = FeatureWrite(
            id=feature_id,
            feature_type_id=feature_type_id,
            type_slug="network",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=wkb_hex(region_polygon),
            name=None,
            source_record_ref=source_record_ref,
            attributes_json={
                "nodes_path": str(nodes_path),
                "edges_path": str(edges_path),
                "artifact_format": "geoparquet",
                "artifact_sha256": content_sha256,
                "n_nodes": n_nodes,
                "n_edges": n_edges,
                "target_crs": target_crs,
                "profile": params.profile,
                "retain_all": params.retain_all,
                "connection_threshold": params.connection_threshold,
                "apply_osmnx_simplify": params.apply_osmnx_simplify,
            },
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(features=[feature])

    @classmethod
    def _expectations(cls) -> NetworkExpectations:
        """The node/edge floors for the pre-persist graph gate, read off the
        loader spec's ``expectation_set`` — the same channel
        ``LoaderRunner._evaluate_expectations`` uses — so a subclass that
        re-decorates with a stricter ``NetworkExpectations`` actually gates
        the build (mirrors OsmLoader's ``_expected_min_records`` pattern).
        Falls back to the defaults (1 node / 1 edge) when the class is
        undecorated or carries a non-network expectation set."""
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
        pbf_path: Path | None,
        region_polygon: Any,
        params: NetworkLoaderParams,
        target_crs: str,
        osmnx_cache_dir: Path | None = None,
    ) -> Any:
        """Read the pedestrian network from ``pbf_path`` clipped to
        ``region_polygon``; build a routable OSMnx graph; apply the
        configured simplify/prune/project pipeline; return the
        graph.

        Multi-polygon handling: legacy v0 iterated each component
        polygon and ``nx.compose``-d the per-polygon graphs (Hong
        Kong-style island regions). pyrosm accepts a multi-polygon
        bounding_box directly so we let it handle the AOI clip
        natively — the resulting nodes_gdf already covers all
        components in one read, no compose loop needed.

        Test seam: subclasses / monkeypatching can replace
        ``self._read_pbf_to_gdfs`` (returns ``(nodes_gdf, edges_gdf)``
        for a given PBF path + bounding polygon) without rebuilding
        the simplify/prune/project pipeline."""
        import networkx as nx
        import osmnx as ox

        # Resolve the travel-mode profile → concrete pyrosm/osmnx network types
        # + edge filters. This is the single seam where the mode maps to OSM
        # filter rules; nothing below is mode-specific.
        profile_spec = resolve_profile(params.profile)

        if params.pbf_reader == "overpass":
            # Legacy GHSCI v0 reproducibility mode: query Overpass API
            # via ox.graph_from_polygon, matching legacy
            # ``_03_create_network_resources.py:109-114``. Bypasses the
            # local PBF — the upstream OsmLoader's fetched bytes are
            # ignored; the network is built fresh from Overpass.
            graph = self._read_overpass_to_graph(
                region_polygon=region_polygon,
                osmnx_network_type=profile_spec.osmnx_network_type,
                # ``is not None``, not ``or``: only an ABSENT override falls
                # back to the profile default (a falsy override like "" must
                # not silently resurrect the profile filter).
                custom_filter=(
                    params.overpass_filter_override
                    if params.overpass_filter_override is not None
                    else profile_spec.overpass_filter
                ),
                retain_all=params.retain_all,
                overpass_date=params.overpass_date,
                # Simplify INSIDE graph_from_polygon (legacy-identical
                # ordering: simplify the buffered download, then truncate
                # without re-simplifying). See _read_overpass_to_graph.
                simplify=params.apply_osmnx_simplify,
                osmnx_cache_dir=osmnx_cache_dir,
            )
        else:
            if pbf_path is None:
                raise ValueError("NetworkLoader: pbf_path is required for pyrosm mode.")
            nodes_gdf, edges_gdf = self._read_pbf_to_gdfs(
                pbf_path=pbf_path,
                region_polygon=region_polygon,
                pyrosm_network_type=profile_spec.pyrosm_network_type,
                # ``is not None``, not ``or``: an explicit empty list means
                # "exclude nothing" and must not fall back to the profile's
                # exclude list (ghsci_pedestrian ships a non-empty default).
                edge_excludes=(
                    params.edge_filter_overrides
                    if params.edge_filter_overrides is not None
                    else profile_spec.edge_excludes
                ),
            )
            nodes_gdf, edges_gdf = self._prepare_for_osmnx(nodes_gdf, edges_gdf)
            graph = ox.graph_from_gdfs(nodes_gdf, edges_gdf)

        # Short-circuit on empty input — neither the prune nor the
        # simplify pathways are well-defined on an empty graph
        # (``max()`` over no components raises). The empty-graph
        # gate at the end of ``derive`` will raise
        # ``ExpectationSuiteFailed`` with a structured error_code,
        # which is the right surface for "your AOI doesn't intersect
        # any pedestrian streets".
        if graph.number_of_nodes() == 0:
            return graph

        if params.pbf_reader == "pyrosm" and params.apply_osmnx_simplify:
            # Collapse degree-2 chain nodes (shape vertices along
            # straight street segments) into edge geometry. Raw pyrosm
            # output carries every non-orphan node; simplified graphs
            # only carry true intersection nodes.
            # pyrosm path ONLY: the overpass path simplifies inside
            # graph_from_polygon (pre-truncation, legacy-identical) —
            # re-simplifying here would collapse the boundary degree-2
            # nodes osmnx deliberately retains.
            graph = ox.simplify_graph(graph)
            # simplify can collapse a pathologically tiny graph to
            # nothing; re-check before the prune/project steps (``max()``
            # over components would raise). derive's empty-graph gate then
            # surfaces the structured "no pedestrian streets" error.
            if graph.number_of_nodes() == 0:
                return graph

        if not params.retain_all:
            # Keep only the largest weakly-connected component.
            # ``weakly_connected_components`` is the right primitive
            # for a directed graph that we'll later treat as
            # undirected for pedestrian routing — the legacy v0
            # uses the same call.
            largest = max(nx.weakly_connected_components(graph), key=len)
            graph = graph.subgraph(largest).copy()

        if params.connection_threshold is not None:
            kept_nodes: set[Any] = set()
            for component in nx.weakly_connected_components(graph):
                if len(component) >= params.connection_threshold:
                    kept_nodes.update(component)
            graph = graph.subgraph(kept_nodes).copy()

        # Project to metric CRS (length-based metrics need metres).
        source_crs_for_edge_geoms = str(graph.graph.get("crs") or "EPSG:4326")
        graph = ox.project_graph(graph, to_crs=target_crs)
        # Non-finite geometry from a projection overflow (a metric_crs that doesn't
        # cover the AOI — rejected pre-build by assert_crs_covers — or the
        # edge-reprojection heuristic below misjudging) is caught definitively on the
        # persisted nodes+edges by write_network_parquet's _assert_finite_geometry.
        # osmnx.project_graph reprojects node x/y but its handling of
        # pre-existing edge ``geometry`` LineStrings (carried over from
        # pyrosm's get_network() when simplify is off) is code-path
        # dependent. If those stay in 4326-degree coords alongside the
        # projected metre node coords, SamplePointLoader's edge-walk emits
        # sample points in degree-space that no projected grid cell covers,
        # producing 0 containment relationships. Reproject edge geometries
        # explicitly to match the node CRS (no-ops when osmnx already did).
        self._reproject_edge_geoms(
            graph,
            src_crs=source_crs_for_edge_geoms,
            dst_crs=target_crs,
        )
        return graph

    @staticmethod
    def _reproject_edge_geoms(graph: Any, *, src_crs: str, dst_crs: str) -> None:
        """Reproject each edge's ``geometry`` LineString in-place from
        ``src_crs`` to ``dst_crs``, ONLY for edges whose geometry is
        still in source CRS coordinates.

        Background: ``ox.project_graph(graph, to_crs=...)`` updates
        node x/y but its behavior on edge ``geometry`` attributes is
        version- and code-path-dependent:

        - Without ``ox.simplify_graph``, pyrosm-supplied edge
          geometries are left in the source CRS. Without this
          reproject, SamplePointLoader emits sample points in
          degree-space that no projected grid cell covers.
        - With ``ox.simplify_graph``, osmnx rebuilds edge geometries
          from projected node coords, so they end up in dst_crs
          already. Re-applying the 4326→3857 transform corrupts them
          (treats metres as degrees → coordinates outside the
          ``EPSG:3857`` finite-bounds rectangle → ``geom.bounds ==
          (inf, inf, inf, inf)``).

        Per-edge detection (NOT a single global sample): ``project_graph`` can leave
        edges in a MIXED state — some rebuilt in ``dst_crs`` from the projected nodes,
        some left in ``src_crs`` — so we decide edge-by-edge from each geometry's own
        first coordinate. A single global sample misjudges a mixed graph and
        double-projects the already-projected edges (metres treated as degrees →
        coordinates outside the CRS domain → ``inf`` — the disconnected-network bug).
        A geographic (``src_crs``) coordinate is always ``|lon| <= 180`` and
        ``|lat| <= 90``; a projected one is not — so reproject ONLY the still-geographic
        edges and leave the rest untouched.
        """
        import shapely.ops
        from pyproj import Transformer

        if src_crs == dst_crs:
            return
        transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
        project = transformer.transform

        def _xform(x: float, y: float, z: float | None = None) -> tuple[Any, ...]:
            return project(x, y)  # drop z; pedestrian network is 2D

        for _u, _v, data in graph.edges(data=True):
            geom = data.get("geometry")
            if geom is None:
                continue
            try:
                x0, y0 = next(iter(geom.coords))
            except (AttributeError, StopIteration, TypeError):
                continue
            if abs(x0) <= 180 and abs(y0) <= 90:
                data["geometry"] = shapely.ops.transform(_xform, geom)

    @staticmethod
    def _prepare_for_osmnx(nodes_gdf: Any, edges_gdf: Any) -> tuple[Any, Any]:
        # pyrosm returns nodes with `id`/`lon`/`lat` columns and edges
        # with `u`/`v` columns + flat index. osmnx.graph_from_gdfs
        # requires nodes indexed by `osmid` with explicit `x`/`y`
        # columns, and edges indexed by the MultiIndex (`u`,`v`,`key`).
        if "x" not in nodes_gdf.columns:
            nodes_gdf = nodes_gdf.assign(x=nodes_gdf["lon"], y=nodes_gdf["lat"])
        if nodes_gdf.index.name != "osmid":
            nodes_gdf = nodes_gdf.rename(columns={"id": "osmid"}).set_index("osmid")
        if list(edges_gdf.index.names) != ["u", "v", "key"]:
            if "key" not in edges_gdf.columns:
                edges_gdf = edges_gdf.copy()
                edges_gdf["key"] = edges_gdf.groupby(["u", "v"], sort=False).cumcount()
            edges_gdf = edges_gdf.set_index(["u", "v", "key"])
        if not edges_gdf.index.is_unique:
            edges_gdf = edges_gdf.reset_index()
            edges_gdf["key"] = edges_gdf.groupby(["u", "v"], sort=False).cumcount()
            edges_gdf = edges_gdf.set_index(["u", "v", "key"])
        # pyrosm preserves OSM `tags` as Python dicts, which are
        # unhashable and break osmnx graph ops that call set() on
        # column values (e.g. simplify_graph). Drop it from both —
        # we don't use the raw tags blob downstream.
        if "tags" in nodes_gdf.columns:
            nodes_gdf = nodes_gdf.drop(columns=["tags"])
        if "tags" in edges_gdf.columns:
            edges_gdf = edges_gdf.drop(columns=["tags"])
        # pyrosm's bounding-box clip can drop a few endpoint nodes
        # while keeping their edges (~300 dangling refs on Las Palmas).
        # Drop those edges — osmnx requires every (u,v) to resolve.
        node_ids = set(nodes_gdf.index)
        u_vals = edges_gdf.index.get_level_values(0)
        v_vals = edges_gdf.index.get_level_values(1)
        edge_mask = u_vals.isin(node_ids) & v_vals.isin(node_ids)
        if not edge_mask.all():
            edges_gdf = edges_gdf[edge_mask]
        return nodes_gdf, edges_gdf

    def _read_overpass_to_graph(
        self,
        *,
        region_polygon: Any,
        osmnx_network_type: str,
        custom_filter: str | None,
        retain_all: bool,
        overpass_date: str | None,
        simplify: bool,
        osmnx_cache_dir: Path | None = None,
    ) -> Any:
        """Legacy reader path: query Overpass via osmnx.graph_from_polygon.

        Mirrors ``_03_create_network_resources.py:109-114``. Requires
        internet connectivity at apply time. The returned graph is in
        EPSG:4326 (geographic).

        ``simplify`` is passed THROUGH to ``graph_from_polygon`` rather
        than running ``ox.simplify_graph`` afterwards: osmnx simplifies
        the +500 m-buffered download and then truncates to the polygon
        WITHOUT re-simplifying, deliberately retaining boundary degree-2
        nodes whose other street continues just outside the polygon
        ("don't simplify again" in osmnx ``graph_from_polygon``). An
        external post-truncation simplify collapses those nodes and
        rebuilds boundary edge geometries — diverging from legacy v0,
        which relies on the internal ordering.

        Held in its own method as a test seam: unit tests
        monkeypatch this to return synthetic graphs without hitting
        Overpass.
        """
        import osmnx as ox

        # ``custom_filter`` and ``osmnx_network_type`` come from the resolved
        # travel-mode profile (``NETWORK_PROFILES``); no walking-specific
        # constant is hardcoded here. When ``custom_filter`` is ``None`` osmnx
        # falls back to its built-in filter for ``osmnx_network_type``.
        # ``ox.settings`` is process-global; snapshot and restore — under
        # ``_OVERPASS_SETTINGS_LOCK`` (same discipline as ``_PYROSM_CONF_LOCK``)
        # so a concurrent run can't observe a transient ``[date:"..."]`` pin or
        # race the restore — so a date-pinned query here can't bleed into later
        # osmnx calls in the same process.
        with _OVERPASS_SETTINGS_LOCK:
            saved_overpass_settings = ox.settings.overpass_settings
            # ``ox.settings`` is process-global — snapshot + restore the cache knobs
            # too. A managed cache dir points osmnx at ``cache.dir/osmnx``; ``None``
            # (no managed root / caching disabled) turns persistent caching OFF rather
            # than overriding ``cache_folder`` (leaving osmnx's stray ``./cache``).
            saved_cache_folder = ox.settings.cache_folder
            saved_use_cache = ox.settings.use_cache
            try:
                if osmnx_cache_dir is not None:
                    ox.settings.cache_folder = str(osmnx_cache_dir)
                    ox.settings.use_cache = True
                else:
                    ox.settings.use_cache = False
                if overpass_date is not None:
                    # Pin the Overpass query to a historical snapshot via
                    # ``[date:"..."]``. Keep osmnx's ``{timeout}``/``{maxsize}``
                    # placeholders (osmnx substitutes them per request) —
                    # matching legacy ``_03:30-32``. Attic (historical) queries
                    # are slow; a hardcoded short timeout risks spurious 504s.
                    ox.settings.overpass_settings = (
                        f'[out:json][timeout:{{timeout}}][date:"{overpass_date}"]'
                        "{maxsize}"
                    )

                return ox.graph_from_polygon(
                    region_polygon,
                    custom_filter=custom_filter,
                    retain_all=retain_all,
                    network_type=osmnx_network_type,
                    simplify=simplify,
                )
            finally:
                ox.settings.overpass_settings = saved_overpass_settings
                ox.settings.cache_folder = saved_cache_folder
                ox.settings.use_cache = saved_use_cache

    def _read_pbf_to_gdfs(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        pyrosm_network_type: str,
        edge_excludes: list[str] | None = None,
    ) -> tuple[Any, Any]:
        """Read ``pbf_path`` clipped to ``region_polygon`` via pyrosm;
        return ``(nodes_gdf, edges_gdf)`` ready for
        ``osmnx.graph_from_gdfs``.

        ``pyrosm_network_type`` + ``edge_excludes`` come from the resolved
        travel-mode profile. Held in its own method as a test seam: unit tests
        monkeypatch this to return synthetic GeoDataFrames so the
        simplify / prune / project pipeline can be exercised
        without a real PBF on disk."""
        from pyrosm import OSM

        # ``Conf.network_filters`` is process-global. Optionally override the
        # profile's built-in highway-exclude list (e.g. legacy walk keeps
        # ``cycleway`` that pyrosm drops), then restore it. Even a no-override
        # read consults the global filter, so the whole read is serialized
        # under ``_PYROSM_CONF_LOCK`` to keep concurrent runs from racing.
        with _PYROSM_CONF_LOCK:
            restore_highway = False
            highway_existed = False
            saved_highway: Any = None
            if edge_excludes is not None:
                from pyrosm.config import Conf as _PyrosmConf

                mode_filter = getattr(_PyrosmConf.network_filters, pyrosm_network_type)
                highway_existed = "highway" in mode_filter
                saved_highway = mode_filter.get("highway")
                restore_highway = True
                mode_filter["highway"] = list(edge_excludes)

            try:
                # pyrosm's bounding_box accepts shapely geometries directly,
                # including MultiPolygons — no compose loop needed for
                # multi-component AOIs.
                #
                # pyrosm 0.6.2 predates pandas 3.0's mandatory Copy-on-Write and
                # does internal chained assignment (parse_osm_data /
                # prepare_geodataframe), which floods the log with
                # ChainedAssignmentError warnings — non-fatal (the network still
                # builds), pure noise. Silence them around the pyrosm read ONLY.
                # The durable fix is a non-pyrosm reader (overpass).
                import warnings

                from pandas.errors import (  # type: ignore[attr-defined]
                    ChainedAssignmentError,
                )

                osm = OSM(str(pbf_path), bounding_box=region_polygon)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", ChainedAssignmentError)
                    nodes_gdf, edges_gdf = osm.get_network(
                        network_type=pyrosm_network_type, nodes=True
                    )
            finally:
                if restore_highway:
                    from pyrosm.config import Conf as _PyrosmConf

                    mode_filter = getattr(
                        _PyrosmConf.network_filters, pyrosm_network_type
                    )
                    # Restore exactly: re-set the prior value, or drop the key
                    # entirely if it didn't exist before the override.
                    if highway_existed:
                        mode_filter["highway"] = saved_highway
                    else:
                        mode_filter.pop("highway", None)

        if nodes_gdf is None or edges_gdf is None:
            raise ValueError(
                f"NetworkLoader: pyrosm returned no network for "
                f"network_type={pyrosm_network_type!r} on {pbf_path!s}. "
                "Likely causes: PBF doesn't intersect the AOI, or "
                "the AOI has no streets matching the requested "
                "network type (water-only / desert AOI?)."
            )
        return nodes_gdf, edges_gdf


__all__ = [
    "NetworkExpectations",
    "NetworkLoader",
    "NetworkLoaderParams",
]
