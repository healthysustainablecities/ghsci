"""Explore-map layers: manifest builder + response models.

The HTTP layer (``routes/layers.py``) stays thin; this module owns the
manifest assembly (join live feature counts with the static
``layer_registry``, resolve per-layer transport) and the GeoJSON
FeatureCollection shaping.
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from ghsci._hashing import canonical_digest
from ghsci.api.analysis_state import AnalysisStatus
from ghsci.api.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    MAX_TILE_ZOOM,
    LayerRole,
    LayerStyle,
    TransportHint,
)
from ghsci.spatial.pmtiles import PYRAMID_LAYERS, PYRAMID_NATIVE_Z
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import ProjectBackend

if TYPE_CHECKING:
    # Import-time only: ``map_generation`` imports ``manifest_schema_version``
    # from this module, so the runtime edge points one way (identity → manifest).
    from ghsci.api.map_generation import MapGeneration

_log = logging.getLogger("ghsci.api.layers")

# Hard per-layer feature cap for the GeoJSON transport. Slice 1 uses one
# generous default (grid_cell at Las Palmas is ~3,590, well under it); later
# slices may introduce per-type caps. The response flags ``truncated`` when hit.
DEFAULT_FEATURE_CAP = 50_000


class ChoroplethStats(BaseModel):
    """The DATA summary a choropleth layer needs for CLIENT-SIDE classification — the
    global value distribution the frontend can't derive from vector tiles (which are
    viewport subsets). This is the tilestats-in-TileJSON pattern: a compact summary
    rides the manifest (the TileJSON-equivalent), fetched once + cached, so geojson
    and MVT layers classify identically.

    ``percentiles`` is an evenly-spaced quantile array (0%,1%,…,100% → 101 points): a
    fixed-size sorted resample of the distribution that serves every classification
    method client-side — ``min``/``max`` for equal-interval, interpolation for
    quantile, a faithful input for ckmeans natural breaks — regardless of feature
    count. It is DATA, not a classification DECISION: the frontend still picks the
    method, class count, and ramp and computes the breaks."""

    model_config = ConfigDict(extra="forbid")

    attribute: str
    min: float
    max: float
    percentiles: list[float]


class LayerManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type_slug: str
    name: str
    role: LayerRole = "input"
    """Grouping vocabulary for the layer panel (input / reference / result) — see
    ``LayerStyle.role``. Ordering is still ``z_index``."""
    transport: TransportHint
    count: int
    render_as: str
    color: str
    z_index: int
    minzoom: int
    maxzoom: int | None = None
    """The deepest zoom this layer's tiles actually exist at — the ARCHIVE's
    maximum when served from PMTiles, the dynamic route's own maximum otherwise,
    and ``None`` for a non-tiled (GeoJSON) layer. The client must render from
    this rather than assume a maximum: asking an archive for tiles above its top
    zoom returns nothing and the layer disappears, instead of overzooming the
    last zoom it does have."""
    native_min_zoom: int | None = None
    """First zoom served from native (unaggregated) features, for layers built
    on the aggregation pyramid (``PYRAMID_NATIVE_Z``); ``None`` for everything
    else. Below it, tiles carry overview blocks (averaged members), and the
    client's legend should say so rather than describe native cells."""
    cluster: bool
    default_visible: bool
    scenario_aware: bool
    choropleth_attribute: str | None = None
    baked_indicators: list[str] = []
    """Indicator slugs this layer's PMTiles archive carries as tile attributes.

    A client painting one of these reads it with ``["get", slug]`` and must NOT
    fetch or apply per-feature values: MapLibre rebuilds per-vertex paint arrays
    on every cached tile for any feature-state change, which measured 4,726 ms
    and 16 freeze-frames over a London zoom sequence against 1,062 ms and zero
    for the same metric read from the tile.

    Read from the ARCHIVE's build-time metadata, never re-derived: results can
    be computed after a generation is built, and advertising an attribute the
    tiles lack paints the layer blank instead of falling back."""
    """The observation key this layer is a choropleth on (a layer-registry fact),
    or ``None`` for a flat-fill layer. CLASSIFICATION is a visualization concern
    owned entirely by the frontend (`$lib/choropleth`): it computes the scheme, class
    count, and colour ramp client-side. The data layer never computes breaks — so a
    viz change needs no backend edit and can't stale the manifest cache."""
    choropleth_stats: ChoroplethStats | None = None
    """The value distribution summary for a choropleth layer (``None`` until the layer
    has numeric observations), so the client can classify globally even when geometry
    is delivered as viewport-subset MVT tiles. See ``ChoroplethStats``."""
    geojson_url: str | None = None
    tile_url_template: str | None = None
    pmtiles_url: str | None = None


class LastRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str
    error: str | None = None


class LayersManifestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    scenario_id: str | None = None
    version: str | None = None
    """Opaque immutable map-generation key: config hash + successful apply run
    identity + manifest-schema identity. It changes on every data rebuild,
    including source refreshes whose project configuration is unchanged."""
    has_data: bool
    attributions: list[str] = []
    """Attribution lines for every source this project's map was derived from,
    deduplicated and sorted.

    A legal obligation, not decoration: OpenStreetMap is ODbL, which requires
    produced works to credit it, and GTFS feeds carry their own terms. The
    strings come from each source's registered citation block, so a project
    that adds a source cannot forget to credit it — and a client that renders
    this list is compliant without knowing which sources exist."""
    layers: list[LayerManifestEntry]
    pipeline_running: bool = False
    """True while an **apply** (ingest) is in flight for this project: the worker
    owns the project DB exclusively AND the map is being rebuilt, so the API
    can't read layers. The Explore UI shows a "building" state with per-step
    progress and polls until it clears (then layers appear)."""
    compute_running: bool = False
    """True while a NON-ingest run (indicator_computation / report_generation) holds the
    project DB. The map data is current — only the per-project DB is momentarily
    locked — so ``data_state`` stays at its real verdict (typically ``current``)
    and the materialized layer list is still served. The Explore UI keeps the
    map and shows a subtle "indicators computing" hint; it must NOT follow this
    run's steps (that's the data-preparation ``running`` path). Orthogonal to
    ``pipeline_running`` (mutually exclusive: runs are serialized per project)."""
    data_state: AnalysisStatus = "current"
    """Map-freshness verdict (the ``map_layers`` component of Analysis State,
    surfaced here), computed server-side; the client renders it and auto-builds
    only on ``missing``/``stale``:
    - ``running`` — an apply is in flight (the map is being (re)built);
    - ``missing`` — config is apply-ready but nothing is built yet;
    - ``incomplete`` — the draft config can't be applied (missing/invalid fields);
    - ``stale`` — built data exists but the config changed since it was built;
    - ``current`` — built data reflects the current config;
    - ``failed`` — the most recent apply of the current config failed."""
    last_run: LastRun | None = None
    """The in-flight run while ``running``; otherwise the most recent run —
    powers the failed-state error text and the building-step display."""


class LayerFeatureCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "FeatureCollection"
    features: list[dict[str, Any]]
    count: int
    truncated: bool = False


# Resolution of the percentile summary (0%,1%,…,100% → 101 points). 1% steps give a
# faithful, fixed-size resample of the distribution for any classification method,
# independent of feature count.
_PERCENTILE_STOPS = 101


def _percentiles(values: list[float], stops: int) -> list[float]:
    """A ``stops``-point evenly-spaced quantile array over ``values`` (sorted), linear-
    interpolated. ``stops`` ≥ 2; result[0] == min, result[-1] == max. The client
    classifies from this (equal/quantile/natural) without the full value array."""
    s = sorted(values)
    n = len(s)
    if n == 1:
        return [s[0]] * stops
    out: list[float] = []
    for i in range(stops):
        pos = (i / (stops - 1)) * (n - 1)
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        out.append(s[lo] + (s[hi] - s[lo]) * (pos - lo))
    return out


def _choropleth_stats(
    project_backend: ProjectBackend,
    *,
    style: LayerStyle,
    type_slug: str,
    scenario_id: ScenarioId | None,
) -> ChoroplethStats | None:
    """The value distribution summary for a choropleth layer, or ``None`` when it has
    no numeric values yet (caller renders a flat fill). DATA only — min/max + a
    percentile resample; the frontend owns the classification. Reuses
    ``observation.list_current_values`` (both backends); the same value scan the
    former ``_choropleth_meta`` ran, now yielding a summary instead of baked breaks."""
    attr = style.choropleth_attribute
    if attr is None:
        return None
    values_by_feature = project_backend.observation.list_current_values(
        attribute_key=attr,
        feature_type_slug=type_slug,
        scenario_id=scenario_id,
    )
    values = [v for v in values_by_feature.values() if v is not None]
    if not values:
        return None
    return ChoroplethStats(
        attribute=attr,
        min=min(values),
        max=max(values),
        percentiles=_percentiles(values, _PERCENTILE_STOPS),
    )


def _baked_indicators(archive: dict[str, Any] | None) -> list[str]:
    """The indicator slugs an archive was built with.

    ``archive`` IS the asset's ``metadata_json`` — ``pmtiles_layers`` stores the
    metadata dict itself, not the asset — so the slugs sit directly on it. This
    read used to be ``getattr(archive, "metadata_json", None)``, which on a plain
    dict is always ``None``: the field serialized as ``[]`` for every layer, the
    client never saw a baked metric, and the whole baked path stayed dark while
    looking correctly wired at every other tier.
    """
    if archive is None:
        return []
    raw = archive.get("baked_indicators")
    if not isinstance(raw, list):
        return []
    return [s for s in raw if isinstance(s, str)]


@functools.lru_cache(maxsize=1)
def manifest_schema_version() -> str:
    """Fingerprint the response structure and layer-presentation registry.

    A schema change or a policy change (visibility, zoom, transport, style) must
    invalidate the materialized manifest even when project data is unchanged.

    This is what `validate-on-read` alone can't do: a newly-ADDED optional field is
    absent from an old cached blob yet still validates (defaults to None), so the stale
    blob would be served. Registry-only changes are also schema-valid, so they need
    proactive invalidation too. Computed once per process."""
    identity = {
        # Bump when a FIX changes what a field serializes to without changing the
        # schema or the registry — neither of which moves for a behaviour bug, so
        # the cached blob would otherwise be served forever. `baked_indicators`
        # serialized `[]` for every layer until the metadata read was corrected;
        # nothing in `schema` or `registry` differs before and after that fix.
        # 3: the digest encoding moved onto ghsci._hashing.canonical_digest
        # (this module was the last holdout on ad-hoc json.dumps separators);
        # different bytes, so the bump documents the one-time lazy manifest
        # rebuild rather than leaving it to look accidental.
        "revision": 3,
        "schema": LayersManifestResponse.model_json_schema(),
        "registry": {
            slug: style.model_dump(mode="json")
            for slug, style in sorted(LAYER_REGISTRY.items())
        },
    }
    # [:12] is load-bearing: map_generation's manifest-key regex accepts
    # exactly 12 hex chars.
    return canonical_digest(identity)[:12]


def _tile_maxzoom(tiles_available: bool, archive: dict[str, Any] | None) -> int | None:
    """The deepest zoom this layer's tiles actually exist at.

    A PMTiles-served layer is bounded by what tippecanoe BUILT, read back from
    the archive's registered metadata — never assumed. A dynamically served
    layer is bounded by the tile route itself. An untiled layer has no ceiling
    to state.

    An archive registered without a usable ``maxzoom`` gets ``None`` rather than
    a guess: an invented ceiling either hides zooms the archive has or requests
    tiles it doesn't, and the second one makes the layer vanish.
    """
    if not tiles_available:
        return None
    if archive is None:
        return MAX_TILE_ZOOM
    maxzoom = archive.get("maxzoom")
    return int(maxzoom) if isinstance(maxzoom, int) else None


def resolve_transport(style: LayerStyle, count: int) -> TransportHint:
    """Static hint, with a count-based promotion from geojson → mvt."""
    if style.transport_hint == "geojson" and count > GEOJSON_MAX_FEATURES:
        _log.info(
            "layer %r promoted geojson→mvt (count=%d > %d)",
            style.name,
            count,
            GEOJSON_MAX_FEATURES,
        )
        return "mvt"
    return style.transport_hint


def _source_attributions(project_backend: ProjectBackend) -> list[str]:
    """Deduplicated attribution lines for every registered source.

    Falls back to the source title when a row predates the citation block, and
    tolerates a catalog read failing outright: a map that cannot list its
    sources must still render (with whatever credit it does have), because the
    alternative — refusing to serve — helps nobody and credits nobody."""
    try:
        rows = project_backend.source_catalog.list()
    except Exception:  # noqa: BLE001 - the map must still render
        _log.warning("could not read the source catalog for attribution", exc_info=True)
        return []
    lines = {
        str(
            getattr(row, "attribution", None) or getattr(row, "title", None) or ""
        ).strip()
        for row in rows
    }
    return sorted(line for line in lines if line)


def build_layers_manifest(
    project_backend: ProjectBackend,
    *,
    project_id: ProjectId,
    scenario_id: ScenarioId | None = None,
    generation: MapGeneration | None = None,
    data_state: AnalysisStatus = "current",
    last_run: LastRun | None = None,
) -> LayersManifestResponse:
    """Join current feature counts with the layer registry into a manifest.

    Only registered layers that the project actually has (count > 0) are
    listed, so the Explore view never advertises an empty/unsupported layer.
    """
    counts = {
        row.type_slug: row.count
        for row in project_backend.feature.count_current_features_by_type(
            scenario_id=scenario_id
        )
    }
    version = generation.version if generation is not None else None
    attributions = _source_attributions(project_backend)
    # slug → the archive's own registered metadata (zoom range, builder), so the
    # manifest advertises what was BUILT rather than a constant that happens to
    # match today's build settings.
    pmtiles_layers: dict[str, dict[str, Any]] = {}
    if scenario_id is None and generation is not None:
        for asset in project_backend.file_asset.list_assets(zone="serving"):
            metadata = asset.metadata_json
            if (
                asset.format == "pmtiles"
                and metadata.get("data_generation") == generation.data_generation
                and isinstance(metadata.get("type_slug"), str)
            ):
                pmtiles_layers[str(metadata["type_slug"])] = metadata

    layers: list[LayerManifestEntry] = []
    for slug, style in LAYER_REGISTRY.items():
        count = counts.get(slug, 0)
        if count == 0:
            continue
        if slug == "network":
            # The sentinel counts as one feature; surface the real edge count
            # (its geometry lives in the sentinel's on-disk GeoParquet).
            rows = project_backend.feature.list_current_features(
                feature_type_slug="network", limit=1
            )
            if rows:
                count = int(rows[0].attributes_json.get("n_edges") or count)
        transport = resolve_transport(style, count)
        # An archive is advertised whenever one was BUILT, independently of
        # ``transport``. The two answer different questions: ``transport`` is how the
        # input-layer UI should draw this layer, while the tile URLs are whether the
        # server can serve tiles at all. Conflating them hid a materialized archive
        # from every project under ``GEOJSON_MAX_FEATURES`` — and the indicator
        # results surface reads geometry as tiles for ANY project size, so it needs
        # the honest answer. Inert for input layers: ManifestLayers picks
        # GeoJsonLayer/MvtLayer on ``transport``, and GeoJsonLayer ignores these.
        archive = pmtiles_layers.get(slug)
        tiles_available = transport == "mvt" or archive is not None
        base = f"/api/v1/projects/{project_id}/layers/{slug}"
        layers.append(
            LayerManifestEntry(
                type_slug=slug,
                name=style.name,
                role=style.role,
                transport=transport,
                count=count,
                render_as=style.render_as,
                color=style.color,
                z_index=style.z_index,
                minzoom=style.minzoom,
                maxzoom=_tile_maxzoom(tiles_available, archive),
                # transport, not tiles_available: an archive behind a
                # geojson-rendered layer is only the fallback's business —
                # the client shows blocks only when it renders tiles.
                native_min_zoom=(
                    PYRAMID_NATIVE_Z
                    if transport == "mvt" and slug in PYRAMID_LAYERS
                    else None
                ),
                cluster=style.cluster and transport == "geojson",
                default_visible=style.default_visible,
                scenario_aware=style.scenario_aware,
                choropleth_attribute=style.choropleth_attribute,
                baked_indicators=_baked_indicators(archive),
                choropleth_stats=_choropleth_stats(
                    project_backend,
                    style=style,
                    type_slug=slug,
                    scenario_id=scenario_id,
                ),
                geojson_url=(
                    f"{base}/geojson" + (f"?v={version}" if version else "")
                    if transport == "geojson"
                    else None
                ),
                tile_url_template=(
                    f"/api/v1/projects/{project_id}/tiles/{slug}/{{z}}/{{x}}/{{y}}.mvt"
                    if tiles_available
                    else None
                ),
                pmtiles_url=(
                    f"/api/v1/projects/{project_id}/tile-archives/{slug}.pmtiles"
                    f"?v={version}"
                    if archive is not None
                    else None
                ),
            )
        )
    layers.sort(key=lambda entry: entry.z_index)
    has_data = any(entry.type_slug != "region" for entry in layers)
    return LayersManifestResponse(
        project_id=str(project_id),
        scenario_id=str(scenario_id) if scenario_id is not None else None,
        version=version,
        has_data=has_data,
        attributions=attributions,
        layers=layers,
        data_state=data_state,
        last_run=last_run,
    )


def feature_collection(rows: list[Any], *, cap: int) -> LayerFeatureCollection:
    """Shape ``FeatureGeoJSONRow``s into a GeoJSON FeatureCollection,
    truncating to ``cap`` and flagging when the cap was hit."""
    truncated = len(rows) > cap
    kept = rows[:cap]
    features = [
        {
            "type": "Feature",
            "id": str(row.id),
            "geometry": row.geometry,
            "properties": {**row.properties, "name": row.name, "_id": str(row.id)},
        }
        for row in kept
    ]
    return LayerFeatureCollection(
        features=features, count=len(kept), truncated=truncated
    )


__all__ = [
    "DEFAULT_FEATURE_CAP",
    "ChoroplethStats",
    "LastRun",
    "manifest_schema_version",
    "LayerFeatureCollection",
    "LayerManifestEntry",
    "LayersManifestResponse",
    "build_layers_manifest",
    "feature_collection",
    "resolve_transport",
]
