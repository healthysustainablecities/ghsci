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
``GeoDataFrame``\\s feed ``osmnx.graph_from_gdfs`` so the rest of
the OSMnx pipeline (``project_graph``, ``consolidate_intersections``,
``compose`` for multi-polygon AOIs, weakly-connected-component
pruning) stays unchanged from legacy.

**Output**: a serialized NetworkX graph artifact (pickle) under
``ctx.work_dir`` referenced from a single sentinel ``network``
feature in ``CuratedWriteBatch``. The sentinel's
``attributes_json`` carries the artifact path + summary stats
(``n_nodes``, ``n_edges``, ``target_crs``,
``intersection_tolerance_m``, ``connection_threshold``,
``network_type``, ``retain_all``, ``apply_osmnx_simplify``) so
downstream accessibility
indicators (slice 7+) can locate and load the graph + audit how
it was built without re-running NetworkLoader. The sentinel
feature is the architectural anchor: it has lifecycle (current /
retired), lineage, and a stable ``source_record_ref`` so re-
applies retire-and-replace cleanly.

**Persistence format** (v1): pickle. Fastest round-trip; we
control both the writer (here) and the reader (slice-7
accessibility kernels). GraphML is portable across tooling
ecosystems but ~10× larger and slower to read; deferred to v1.x
if a need surfaces.

**No PostGIS / pgRouting**: per the plan's "single-tenant
single-machine v1" posture (``16_SECURITY_AND_DEPLOYMENT.md``).
The graph lives on disk; routing happens in-process via NetworkX
or rustworkx (M7 dep already vendored).

**Configurable pipeline.** The graph is built as an ordered
sequence of steps; every step is gated on a parameter so a
``ProjectConfig`` can mix-and-match them per indicator family.
Steps run only if their gate is enabled:

  1. **Read PBF** → pyrosm (current; only reader implemented in
     v1) extracts ``(nodes_gdf, edges_gdf)`` filtered by
     ``network_type``.
  2. **Adapt to osmnx contract** (``_prepare_for_osmnx``):
     normalise pyrosm's column names + index shape; drop dangling
     edges whose endpoints fell outside the bbox clip. Always
     runs — pyrosm output is not directly osmnx-compatible.
  3. **Build NetworkX graph** (``ox.graph_from_gdfs``). Always
     runs.
  4. **Simplify** (``ox.simplify_graph``) — gated on
     ``apply_osmnx_simplify`` (default ``False``). Collapses
     degree-2 chain nodes (shape vertices along straight street
     segments) into edge geometry. Use for legacy-equivalent
     graphs and topology-only indicators.
  5. **Largest-component prune** — gated on ``retain_all=False``
     (default). Drop everything except the largest weakly-
     connected component.
  6. **Component-size threshold prune** — gated on
     ``connection_threshold`` (default ``None``). Drop components
     smaller than the threshold.
  7. **Project to metric CRS** (``ox.project_graph``). Always
     runs (consolidate + length-based metrics need metres).
  8. **Consolidate intersections** (``ox.consolidate_intersections``)
     — gated on ``intersection_tolerance_m`` (default ``10.0``;
     set ``None`` to skip). Merge nodes within the tolerance.

This composition lets a project define one NetworkLoader source
for legacy-parity slugs (e.g., ``apply_osmnx_simplify=True``,
``intersection_tolerance_m=None``) and another for modern slugs
(e.g., ``apply_osmnx_simplify=False``, ``intersection_tolerance_m=12``)
in the same ``ProjectConfig``. Both run on the same input PBF;
each indicator binds to whichever source matches its
expectations.

**Configuration recipes** (M10.6.4 measured on Las Palmas; legacy
target = 14,617 nodes / 20,739 edges):

| Recipe | Knobs | Result |
|---|---|---|
| Modern (current default) | ``apply_osmnx_simplify=False``, ``intersection_tolerance_m=12`` | 15,965 / 19,954 (Δ +9.2% / -3.8%) |
| Legacy-leaning A | ``apply_osmnx_simplify=True``, ``intersection_tolerance_m=None`` | 13,418 / 18,706 (Δ -8.2% / -9.8%) |
| Topology-only | ``apply_osmnx_simplify=True``, ``intersection_tolerance_m=10`` | 9,781 / 14,689 (overshoots) |

None hit sub-1% from a single PBF read alone — the residual gap
is a pyrosm-vs-osmium *reader* difference (pyrosm includes nodes
osmium discards). Closing it would require a second reader
behind a future ``pbf_reader`` knob; deferred.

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
import pickle
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite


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
    ``GridLoader.region_record_ref``."""

    network_type: str = "walking"
    """pyrosm network_type filter. ``walking`` matches OSMnx's
    ``walk`` filter (footways, paths, residential roads, etc.).
    Other supported values per pyrosm: ``driving``, ``cycling``,
    ``walking+cycling``, ``all``. v1 indicators are pedestrian-
    centric so ``walking`` is the production default."""

    pbf_reader: Literal["pyrosm", "overpass"] = "pyrosm"
    """PBF reader implementation.

    ``"pyrosm"`` (default): offline, reproducible — reads the OSM
    bytes from OsmLoader's already-fetched PBF via the ``pyrosm``
    library. Standard v2 behavior; airgapped-deploy compatible.

    ``"overpass"`` (legacy GHSCI v0 reproducibility mode): online —
    queries the Overpass API via ``osmnx.graph_from_polygon`` with
    the project region polygon and a custom highway filter. This
    reproduces legacy ``_03_create_network_resources.py`` exactly,
    including the data-snapshot subtleties (Overpass may filter or
    deduplicate differently than what's encoded in the local PBF).
    Use this when bit-exact parity with a published Boeing & Higgs
    2022 / Liu et al. 2022 reference matters.

    Requires internet connectivity at apply time. Combine with
    ``overpass_date`` to pin a historical snapshot."""

    overpass_date: str | None = None
    """ISO-8601 timestamp (``YYYY-MM-DDTHH:MM:SSZ``) or just date
    (``YYYY-MM-DD``) at which to query Overpass. ``None`` (default)
    uses Overpass current. Translates to
    ``osmnx.settings.overpass_settings = '[out:json][timeout:90]
    [date:"<value>"]'`` per legacy ``_03_create_network_resources.py``.

    Only meaningful when ``pbf_reader="overpass"``. Ignored otherwise.
    """

    overpass_walk_filter: str | None = None
    """Overpass custom_filter (Overpass-QL fragment) for the
    ``ox.graph_from_polygon`` call. ``None`` (default) uses the legacy
    Boeing & Higgs 2022 walk regex::

        ["highway"]["area"!~"yes"]
        ["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]
        ["foot"!~"no"]["service"!~"private"]["access"!~"private"]

    Only meaningful when ``pbf_reader="overpass"``."""

    region_buffer_m: float | None = None
    """Distance in metres to buffer the region polygon before passing
    it to the reader (``pyrosm`` or ``ox.graph_from_polygon``). The
    buffer is computed in the project's metric CRS (typically
    EPSG:5635 / ETRS89-extended for European cities), not in
    EPSG:4326 degrees.

    Legacy GHSCI v0 sets ``study_buffer: 1600`` (1.6 km) in
    ``configuration/templates/config.yml`` (see
    ``_01_create_study_region.py:188`` which applies
    ``ST_Buffer(geom, study_buffer)`` to the urban region before
    network derivation). The 1.6 km buffer captures network nodes
    just outside the urban polygon that pedestrians might walk
    through to reach destinations in the urban area.

    ``None`` (default) uses the bare urban polygon — matches
    pre-v2.6 behavior, no legacy parity.
    """

    network_walk_excludes: list[str] | None = None
    """Override pyrosm's default ``walking`` exclude list (the
    highway tag values pyrosm drops from a "walking" network).

    pyrosm v0.7 default:
        ["cycleway", "motor", "proposed", "construction", "abandoned",
         "platform", "raceway", "motorway", "motorway_link"]

    Legacy GHSCI v0 / Boeing & Higgs 2022 walk filter (matches the
    Overpass ``custom_filter`` regex
    ``["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]``):
        ["motor", "proposed", "construction", "abandoned",
         "platform", "raceway", "motorway", "motorway_link"]
    — i.e. KEEPS ``cycleway`` (pedestrians often walk on them).

    Setting this list overrides pyrosm's default at runtime by
    patching ``pyrosm.config.Conf.network_filters.walking['highway']``.
    ``None`` (default) leaves pyrosm's behaviour unchanged.

    On Las Palmas: removing ``cycleway`` from the excludes closes
    the v2-vs-legacy node-count gap from −8.2% to −6.2% and the
    edge-count gap from −9.8% to −7.0%. The residual ~7% is the
    Overpass-vs-PBF data difference (the legacy reference was built
    from a different OSM snapshot)."""

    retain_all: bool = False
    """When ``False`` (default), drop everything except the largest
    weakly-connected component — the legacy v0 default. When
    ``True``, keep every island (legitimate islands like Hong
    Kong's outlying districts; tradeoff: includes mapping-error
    isolates that may snap origin/destination samples to broken
    networks)."""

    intersection_tolerance_m: float | None = 10.0
    """Pass to ``osmnx.consolidate_intersections``: merge nodes
    within ``tolerance_m`` of each other (legacy default 10 m;
    typical urban range 5–20 m). Set ``None`` to skip
    consolidation entirely (raw OSMnx graph is preserved).
    Consolidation runs AFTER projection so the tolerance is
    metric, not degrees."""

    connection_threshold: int | None = None
    """When set, drop weakly-connected components whose node count
    falls below the threshold. ``None`` (default) keeps every
    component the largest-component / retain_all logic produced.
    Legacy used a threshold-by-distance; node-count is the v2
    simplification — a future v1.x can add edge-length-based
    pruning if needed."""

    target_crs: str = "EPSG:3857"
    """Metric CRS for ``project_graph``. EPSG:3857 (WebMercator) is
    the legacy v0 default for the global benchmark; projects in
    high-latitude or polar regions should override with a local
    UTM zone. Required to be metric — consolidate_intersections
    + edge-length-based indicators all assume metres."""

    apply_osmnx_simplify: bool = False
    """If ``True``, run ``osmnx.simplify_graph`` after
    ``graph_from_gdfs`` and before ``consolidate_intersections`` /
    ``project_graph``. Collapses degree-2 chain nodes (shape
    vertices along straight street segments) into edge geometry.

    Composable with every other graph-construction knob on this
    model (``intersection_tolerance_m``, ``retain_all``,
    ``connection_threshold``, ``target_crs``) — boolean rather
    than enum so future tunables can be combined freely.

    When to enable:

    - **Reproducing legacy v0 numbers**: legacy's osmium → osmnx
      pipeline simplified by default. Combine with
      ``intersection_tolerance_m`` matching the legacy YAML
      (typically 10–12 m). M10.6.4 measured impact on Las Palmas:
      pyrosm (no simplify) yields 15,965 nodes / 19,954 edges;
      pyrosm + osmnx_simplify yields fewer of both — see the
      parity tests for the current numbers and the parity plan
      for tuning notes.

    - **Edge-length-based metrics that need topology-only edges**:
      walkability / route-density indicators that count
      "intersections per km" want each *logical* street to be a
      single edge, not N micro-segments at every shape vertex.

    When to leave ``False`` (default):

    - **Preserving raw OSM topology** for indicators that operate
      on shape-vertex geometry (e.g. visual map rendering,
      route-fidelity simulations).
    - **Modern v2 indicators** that have been calibrated against
      the un-simplified pyrosm graph.

    The choice is per-loader-run, not global; a project can run
    one NetworkLoader configuration for legacy slugs and another
    for modern slugs by parameterizing two separate sources in
    its ``ProjectConfig``.
    """

    @model_validator(mode="after")
    def _consistent_consolidation(self) -> NetworkLoaderParams:
        if (
            self.intersection_tolerance_m is not None
            and self.intersection_tolerance_m <= 0
        ):
            raise ValueError(
                f"intersection_tolerance_m must be > 0; "
                f"got {self.intersection_tolerance_m!r}"
            )
        if self.connection_threshold is not None and self.connection_threshold < 1:
            raise ValueError(
                f"connection_threshold must be >= 1; got {self.connection_threshold!r}"
            )
        return self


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
    raw PBF, persists it as a pickle artifact, emits a single sentinel
    feature carrying the artifact reference + summary stats."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = NetworkLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        if osm_result.raw_asset is None:
            raise ValueError(
                "NetworkLoader: upstream 'osm' loader did not propagate "
                "a raw_asset. Verify OsmLoader's fetch_raw step ran "
                "(it should always — file a bug if you see this)."
            )
        pbf_path = Path(osm_result.raw_asset.path)
        if not pbf_path.exists():
            raise FileNotFoundError(
                f"NetworkLoader: upstream OSM raw PBF {pbf_path!s} not "
                "found on disk. Either the Raw zone was cleaned between "
                "loaders (don't do that) or the apply pipeline is "
                "skipping the OsmLoader fetch_raw step (file a bug)."
            )

        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = self._region_polygon(region_result, params.region_record_ref)

        if params.region_buffer_m is not None and params.region_buffer_m > 0:
            # Legacy GHSCI v0 parity: buffer the urban polygon by
            # ``study_buffer`` metres (default 1600 m) in the project's
            # metric CRS before passing to the network reader. See
            # _01_create_study_region.py:188 in legacy.
            from pyproj import Transformer
            from shapely.ops import transform as _shp_transform

            to_metric = Transformer.from_crs(
                "EPSG:4326", params.target_crs, always_xy=True
            ).transform
            to_geo = Transformer.from_crs(
                params.target_crs, "EPSG:4326", always_xy=True
            ).transform
            poly_metric = _shp_transform(
                lambda x, y, z=None: to_metric(x, y), region_polygon
            )
            poly_buf_metric = poly_metric.buffer(float(params.region_buffer_m))
            region_polygon = _shp_transform(
                lambda x, y, z=None: to_geo(x, y), poly_buf_metric
            )

        graph = self._build_graph(
            pbf_path=pbf_path,
            region_polygon=region_polygon,
            params=params,
        )

        n_nodes = graph.number_of_nodes()
        n_edges = graph.number_of_edges()
        # Validate FIRST — empty / near-empty graphs are almost always
        # a misconfig (wrong AOI, wrong network_type, PBF doesn't cover
        # the region) and we must fail the run BEFORE any artifact
        # lands on disk. Codex slice-4 review #1: the prior order
        # (write-then-validate) could leave a useless pickle in
        # ``work_dir`` even on rejection, and a downstream sentinel
        # that survived would point at potentially-corrupt bytes.
        if n_nodes < 1 or n_edges < 1:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"NetworkLoader: built graph has {n_nodes} nodes and "
                f"{n_edges} edges — at least one of each is required. "
                "Check params.network_type matches your PBF's tagging "
                "and params.region_record_ref points at the right AOI.",
                context={
                    "error_code": "value_out_of_range",
                    "n_nodes": n_nodes,
                    "n_edges": n_edges,
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                },
            )

        # Pickle to a per-run staging file under work_dir, hash the
        # bytes, then atomically promote to a content-addressed
        # durable path under ``ctx.artifact_dir / <sha[:8]> /
        # network.pickle``. ``artifact_dir`` is the deployment-level
        # durable root, distinct from scratch-scoped ``work_dir`` /
        # ``standardized_dir`` (Codex slice-4 review round 2 #1).
        # Same-content re-applies land at the same path → no churn,
        # no overwrite of the file referenced by any historical
        # retired sentinel; different-content runs land at distinct
        # paths. Mirrors OsmLoader's M7 staging+rename pattern.
        artifact_path, content_sha256 = self._persist_graph(graph, ctx)

        # The sentinel carries the AOI polygon as its geometry — the
        # network IS scoped to that polygon, so the natural
        # representative geometry is the polygon itself. Keeps
        # spatial joins on the network sentinel meaningful (e.g.
        # "which network is project X using?" → ``ST_Intersects``).
        source_record_ref = "network"
        feature_id = FeatureId(
            uuid5(
                NAMESPACE_DNS,
                f"ghsci.feature|{feature_type_id}|{ctx.source_id}|{source_record_ref}",
            )
        )
        feature = FeatureWrite(
            id=feature_id,
            feature_type_id=feature_type_id,
            type_slug="network",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=shapely.wkb.dumps(region_polygon).hex().upper(),
            name=None,
            source_record_ref=source_record_ref,
            attributes_json={
                "artifact_path": str(artifact_path),
                "artifact_format": "pickle",
                "artifact_sha256": content_sha256,
                "n_nodes": n_nodes,
                "n_edges": n_edges,
                "target_crs": params.target_crs,
                "network_type": params.network_type,
                "retain_all": params.retain_all,
                "intersection_tolerance_m": params.intersection_tolerance_m,
                "connection_threshold": params.connection_threshold,
                "apply_osmnx_simplify": params.apply_osmnx_simplify,
            },
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(features=[feature])

    def _persist_graph(self, graph: Any, ctx: LoaderContext) -> tuple[Path, str]:
        """Pickle ``graph`` to a per-run staging file, hash the bytes,
        then atomically promote to a content-addressed durable path
        under ``ctx.artifact_dir / <sha[:8]> / network.pickle``.

        Returns ``(landing_path, content_sha256_hex)``. Same content
        produces the same landing path (no overwrite); different
        content lands at a distinct path so historical retired
        sentinels referencing prior bytes stay valid even after a
        re-apply produces new bytes. Mirrors the M7 OsmLoader
        staging+rename lifecycle (per ``05_DATA_PIPELINE.md`` "Raw
        zone is content-addressed"; same posture applies to derived
        artifacts that participate in the curated lineage).

        Codex slice-4 review round 2 #1: ``ctx.artifact_dir`` is the
        deployment-level durable root, distinct from
        ``ctx.standardized_dir`` / ``ctx.work_dir`` (which both live
        under the per-run scratch tree and are vulnerable to TTL
        cleanup). Loaders that produce durable side-artifacts
        referenced from canonical rows MUST land them under
        ``artifact_dir``; ``None`` here is a deployment misconfig
        for any apply that includes NetworkLoader.

        Cleanup: on exception during hashing / promotion, the
        staging file is removed before re-raising so a failed
        derive() never leaves a half-written orphan in work_dir.
        """
        if ctx.artifact_dir is None:
            raise ValueError(
                "NetworkLoader: ctx.artifact_dir is None. The pickled "
                "graph artifact must land in a durable per-project "
                "directory outside the per-run scratch tree (which "
                "operators may clean by TTL). Configure the runner "
                "with `artifact_dir=<deployment.storage.data_dir>/"
                "artifacts/<project_id>` (or analogous) before applying "
                "this loader."
            )
        ctx.work_dir.mkdir(parents=True, exist_ok=True)
        ctx.artifact_dir.mkdir(parents=True, exist_ok=True)

        staging_path = ctx.work_dir / f".staging_network_{ctx.ingestion_run_id}.pickle"
        digest = hashlib.sha256()
        try:
            with staging_path.open("wb") as fp:
                pickle.dump(graph, fp, protocol=pickle.HIGHEST_PROTOCOL)
            with staging_path.open("rb") as fp:
                while True:
                    chunk = fp.read(64 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            content_sha256 = digest.hexdigest()
            landing_dir = ctx.artifact_dir / content_sha256[:8]
            landing_dir.mkdir(parents=True, exist_ok=True)
            landing_path = landing_dir / "network.pickle"
            if landing_path.exists():
                # Same content already on disk (idempotent re-apply
                # or hash collision on the prefix; the full sha256
                # is still recorded on the sentinel so the consumer
                # can verify). Drop the staging file rather than
                # overwriting the durable landing — overwriting
                # would briefly leave callers with partial bytes.
                staging_path.unlink(missing_ok=True)
            else:
                # Atomic rename within the same filesystem moves the
                # staging bytes into the durable location in one
                # syscall — no torn read possible.
                staging_path.rename(landing_path)
            return landing_path, content_sha256
        except Exception:
            staging_path.unlink(missing_ok=True)
            raise

    def _region_polygon(self, region_result: LoaderRunResult, record_ref: str) -> Any:
        """Load the AOI polygon from upstream RegionLoader. Strict
        match on ``source_record_ref`` (same posture as PoiLoader /
        GridLoader)."""
        feats = region_result.applied.get("features", [])
        for feat in feats:
            if feat.source_record_ref == record_ref:
                return shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        raise ValueError(
            f"NetworkLoader: region feature {record_ref!r} not found in "
            f"upstream 'region' loader's results "
            f"(saw {[f.source_record_ref for f in feats]!r})."
        )

    def _build_graph(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        params: NetworkLoaderParams,
    ) -> Any:
        """Read the pedestrian network from ``pbf_path`` clipped to
        ``region_polygon``; build a routable OSMnx graph; apply the
        configured prune/consolidate/project pipeline; return the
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
        the consolidate/prune/project pipeline."""
        import networkx as nx
        import osmnx as ox

        if params.pbf_reader == "overpass":
            # Legacy GHSCI v0 reproducibility mode: query Overpass API
            # via ox.graph_from_polygon, matching legacy
            # ``_03_create_network_resources.py:109-114``. Bypasses the
            # local PBF — the upstream OsmLoader's fetched bytes are
            # ignored; the network is built fresh from Overpass.
            graph = self._read_overpass_to_graph(
                region_polygon=region_polygon,
                walk_filter=params.overpass_walk_filter,
                retain_all=params.retain_all,
                overpass_date=params.overpass_date,
            )
        else:
            nodes_gdf, edges_gdf = self._read_pbf_to_gdfs(
                pbf_path=pbf_path,
                region_polygon=region_polygon,
                network_type=params.network_type,
                network_walk_excludes=params.network_walk_excludes,
            )
            nodes_gdf, edges_gdf = self._prepare_for_osmnx(nodes_gdf, edges_gdf)
            graph = ox.graph_from_gdfs(nodes_gdf, edges_gdf)

        # Short-circuit on empty input — neither the prune nor the
        # consolidate pathways are well-defined on an empty graph
        # (``max()`` over no components raises). The empty-graph
        # gate at the end of ``derive`` will raise
        # ``ExpectationSuiteFailed`` with a structured error_code,
        # which is the right surface for "your AOI doesn't intersect
        # any pedestrian streets".
        if graph.number_of_nodes() == 0:
            return graph

        if params.apply_osmnx_simplify:
            # Collapse degree-2 chain nodes (shape vertices along
            # straight street segments) into edge geometry, mirroring
            # the legacy v0 osmium → osmnx pipeline. Raw pyrosm
            # output carries every non-orphan node; simplified
            # graphs only carry true intersection nodes.
            graph = ox.simplify_graph(graph)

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

        # Project to metric CRS BEFORE consolidation — the
        # tolerance is in metres, so it'd be incorrect to
        # consolidate first (degree-units would warp non-uniformly
        # by latitude).
        source_crs_for_edge_geoms = str(graph.graph.get("crs") or "EPSG:4326")
        graph = ox.project_graph(graph, to_crs=params.target_crs)
        # osmnx.project_graph reprojects node x/y but does NOT touch
        # pre-existing edge ``geometry`` LineStrings carried over from
        # pyrosm's get_network(). With consolidate_intersections ON
        # (rebuild_graph=True), this was masked because consolidate
        # rebuilt edge geometries from projected node positions.
        # With consolidate OFF (legacy-parity mode), the original
        # 4326-degree LineStrings persist alongside 3857-metre node
        # coords — and SamplePointLoader's edge-walk emits sample
        # points in degree-space that no projected grid cell covers,
        # producing 0 containment relationships. Reproject edge
        # geometries explicitly to match the node CRS.
        self._reproject_edge_geoms(
            graph,
            src_crs=source_crs_for_edge_geoms,
            dst_crs=params.target_crs,
        )

        if params.intersection_tolerance_m is not None:
            graph = ox.consolidate_intersections(
                graph,
                tolerance=params.intersection_tolerance_m,
                rebuild_graph=True,
                dead_ends=False,
            )
            # Repair corrupted edge geometries from consolidate_intersections.
            # On Las Palmas (intersection_tolerance_m=12), osmnx rebuilds
            # edges between merged super-nodes by concatenating LineStrings
            # that traverse old (pre-merge) node positions. The resulting
            # geometry can detour wildly, with geom.length 100x+ the
            # straight-line distance between the new endpoints — observed
            # ratio 71% of Las Palmas edges, with 12,470 edges reporting
            # >100 km for sub-100 m straight-line distances. SamplePointLoader
            # then walks geom.length at 30 m intervals and OOMs trying to
            # emit billions of sample points; AccessibilityLoader's Dijkstra
            # weights become meaningless too. Replace corrupted geometries
            # with straight lines + recompute length from endpoints.
            graph = self._repair_consolidated_edges(graph)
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

        Heuristic: check the first edge's first coordinate. If
        ``abs(x) > 180 or abs(y) > 90``, geometry is already projected
        (not lat/lon) and we skip — osmnx already handled it.
        Otherwise reproject every edge.
        """
        import shapely.ops
        from pyproj import Transformer

        if src_crs == dst_crs:
            return
        sample_edge = next(iter(graph.edges(data=True)), None)
        if sample_edge is None:
            return
        sample_geom = sample_edge[2].get("geometry")
        if sample_geom is not None:
            try:
                x0, y0 = next(iter(sample_geom.coords))
                if abs(x0) > 180 or abs(y0) > 90:
                    # Already in a projected CRS — osmnx.project_graph
                    # handled it (typical when simplify_graph ran first).
                    return
            except (AttributeError, StopIteration, TypeError):
                pass
        transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
        project = transformer.transform

        def _xform(x: float, y: float, z: float | None = None) -> tuple[Any, ...]:
            return project(x, y)  # drop z; pedestrian network is 2D

        for _u, _v, data in graph.edges(data=True):
            geom = data.get("geometry")
            if geom is None:
                continue
            data["geometry"] = shapely.ops.transform(_xform, geom)

    @staticmethod
    def _repair_consolidated_edges(graph: Any) -> Any:
        """Detect + replace edges whose post-consolidate geometry has a
        ``geom.length`` wildly larger than the straight-line distance
        between endpoints. Replaces geometry with a 2-point LineString
        and recomputes ``length`` from endpoint Euclidean distance in
        the projected metric CRS.

        Tolerance: geom.length / endpoint_d > 5 OR endpoint_d == 0 with
        geom.length > 100 m. Real urban edges with intermediate
        curvature rarely exceed 2x the straight-line distance; 5x is a
        very permissive cap that still catches the consolidate-bug
        signature (typically 100x-100000x)."""
        import math

        import shapely.geometry

        edges_to_repair: list[tuple[Any, Any, Any]] = []
        for u, v, k, data in graph.edges(keys=True, data=True):
            geom = data.get("geometry")
            if geom is None:
                continue
            try:
                u_data = graph.nodes[u]
                v_data = graph.nodes[v]
                endpoint_d = math.hypot(
                    u_data["x"] - v_data["x"],
                    u_data["y"] - v_data["y"],
                )
            except (KeyError, TypeError):
                continue
            geom_len = float(geom.length)
            if endpoint_d > 0:
                if geom_len > endpoint_d * 5.0:
                    edges_to_repair.append((u, v, k))
            elif geom_len > 100.0:
                # Self-loop (u == v in space) with absurd geom length
                edges_to_repair.append((u, v, k))

        for u, v, k in edges_to_repair:
            u_data = graph.nodes[u]
            v_data = graph.nodes[v]
            new_geom = shapely.geometry.LineString(
                [(u_data["x"], u_data["y"]), (v_data["x"], v_data["y"])]
            )
            graph.edges[u, v, k]["geometry"] = new_geom
            graph.edges[u, v, k]["length"] = float(new_geom.length)
        return graph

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
        if "key" not in edges_gdf.columns and list(edges_gdf.index.names) != [
            "u",
            "v",
            "key",
        ]:
            edges_gdf = edges_gdf.assign(key=0)
        if list(edges_gdf.index.names) != ["u", "v", "key"]:
            edges_gdf = edges_gdf.set_index(["u", "v", "key"])
        # pyrosm preserves OSM `tags` as Python dicts, which are
        # unhashable and break osmnx's consolidate_intersections
        # (which calls set() on column values). Drop it from both —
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
        walk_filter: str | None,
        retain_all: bool,
        overpass_date: str | None,
    ) -> Any:
        """Legacy reader path: query Overpass via osmnx.graph_from_polygon.

        Mirrors ``_03_create_network_resources.py:109-114``. Requires
        internet connectivity at apply time. The returned graph is
        in EPSG:4326 (geographic) and not yet simplified — the
        existing pipeline (simplify → prune → project → consolidate)
        runs on top.

        Held in its own method as a test seam: unit tests
        monkeypatch this to return synthetic graphs without hitting
        Overpass.
        """
        import osmnx as ox

        legacy_walk_filter = (
            '["highway"]["area"!~"yes"]'
            '["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]'
            '["foot"!~"no"]["service"!~"private"]["access"!~"private"]'
        )
        custom_filter = walk_filter or legacy_walk_filter

        # ``ox.settings`` is process-global; snapshot and restore so a
        # date-pinned query here can't bleed into later osmnx calls in the
        # same process.
        saved_overpass_settings = ox.settings.overpass_settings
        try:
            if overpass_date is not None:
                # Pin the Overpass query to a historical snapshot.
                # Translates to overpass_settings ``[date:"..."]``. Per
                # osmnx 2.x convention.
                ox.settings.overpass_settings = (
                    f'[out:json][timeout:90][date:"{overpass_date}"]'
                )

            return ox.graph_from_polygon(
                region_polygon,
                custom_filter=custom_filter,
                retain_all=retain_all,
                network_type="walk",
                simplify=False,
            )
        finally:
            ox.settings.overpass_settings = saved_overpass_settings

    def _read_pbf_to_gdfs(
        self,
        *,
        pbf_path: Path,
        region_polygon: Any,
        network_type: str,
        network_walk_excludes: list[str] | None = None,
    ) -> tuple[Any, Any]:
        """Read ``pbf_path`` clipped to ``region_polygon`` via pyrosm;
        return ``(nodes_gdf, edges_gdf)`` ready for
        ``osmnx.graph_from_gdfs``.

        Held in its own method as a test seam: unit tests
        monkeypatch this to return synthetic GeoDataFrames so the
        consolidate / prune / project pipeline can be exercised
        without a real PBF on disk."""
        from pyrosm import OSM

        # Optionally override pyrosm's built-in walking-exclude list.
        # Legacy GHSCI v0 keeps cycleway in the walk network; pyrosm's
        # default excludes it. ``Conf.network_filters`` is process-global,
        # so snapshot the prior value and restore it after the read —
        # otherwise the override permanently changes pyrosm's filter for
        # every later NetworkLoader run in the same process.
        restore_walk_highway = False
        saved_walk_highway: Any = None
        if network_walk_excludes is not None and network_type == "walking":
            from pyrosm.config import Conf as _PyrosmConf

            saved_walk_highway = _PyrosmConf.network_filters.walking.get("highway")
            restore_walk_highway = True
            _PyrosmConf.network_filters.walking["highway"] = list(network_walk_excludes)

        try:
            # pyrosm's bounding_box accepts shapely geometries directly,
            # including MultiPolygons — no compose loop needed for
            # multi-component AOIs.
            osm = OSM(str(pbf_path), bounding_box=region_polygon)
            nodes_gdf, edges_gdf = osm.get_network(
                network_type=network_type, nodes=True
            )
        finally:
            if restore_walk_highway:
                from pyrosm.config import Conf as _PyrosmConf

                _PyrosmConf.network_filters.walking["highway"] = saved_walk_highway
        if nodes_gdf is None or edges_gdf is None:
            raise ValueError(
                f"NetworkLoader: pyrosm returned no network for "
                f"network_type={network_type!r} on {pbf_path!s}. "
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
