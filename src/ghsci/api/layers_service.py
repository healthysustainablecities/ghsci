"""Explore-map layers: manifest builder + response models.

The HTTP layer (``routes/layers.py``) stays thin; this module owns the
manifest assembly (join live feature counts with the static
``layer_registry``, resolve per-layer transport) and the GeoJSON
FeatureCollection shaping.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from ghsci._hashing import canonical_digest
from ghsci.api.analysis_state import AnalysisStatus
from ghsci.distributions import percentile_sample
from ghsci.orchestration.rasters import (
    composite_raster_source,
    grid_raster_key,
    rasters_dir,
)
from ghsci.spatial.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    MAX_TILE_ZOOM,
    LayerRole,
    LayerStyle,
    LayerTheme,
    TransportHint,
    ValueUnit,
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
    theme: LayerTheme
    surface: bool = False
    """The layer paints the whole city (see ``LayerStyle.surface``)."""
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
    baked_result_sets: dict[str, list[str]] = {}
    """The result sets this layer's PMTiles archive carries as tile attributes:
    each baked indicator slug, with the result set ids its values came from.

    A client may paint a result set from the archive (``["get", slug]``) only
    when the slug lists exactly that one id. A slug alone is not enough: a
    rerun publishes new result sets before the archive is rebaked, and the old
    archive would paint the previous set's values under the new set's legend.
    A painted metric must not fetch or apply per-feature values: MapLibre
    rebuilds per-vertex paint arrays on every cached tile for any feature-state
    change (docs/adr/0012-metro-results-paint-from-baked-tiles.md).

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
    raster_url: str | None = None
    """For a ``raster`` layer (Population and the composites): the TileJSON of the
    value raster the layer shows, present only once its file is written. It names
    the file, so the answer can be kept for good (ADR 0027)."""
    value_unit: ValueUnit | None = None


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
        percentiles=percentile_sample(values),
    )


def _baked_result_sets(archive: dict[str, Any] | None) -> dict[str, list[str]]:
    """The result set ids an archive was baked from, per baked slug.

    ``archive`` IS the asset's ``metadata_json`` — ``pmtiles_layers`` stores the
    metadata dict itself, not the asset. A ``getattr(archive, "metadata_json")``
    read once turned every layer's baked list empty while looking correctly
    wired at every other tier. The ids are the bake key's ``result_sets``
    (``spatial/pmtiles.py``), limited to the slugs the archive lists as baked.
    """
    if archive is None:
        return {}
    baked = archive.get("baked_indicators")
    inputs = archive.get("bake_inputs")
    if not isinstance(baked, list) or not isinstance(inputs, dict):
        return {}
    result_sets = inputs.get("result_sets")
    if not isinstance(result_sets, dict):
        return {}
    out: dict[str, list[str]] = {}
    for slug in baked:
        ids = result_sets.get(slug) if isinstance(slug, str) else None
        if isinstance(ids, list) and all(isinstance(i, str) for i in ids):
            out[slug] = list(ids)
    return out


def _pmtiles_url(
    project_id: ProjectId, slug: str, version: str | None, revision: str | None
) -> str:
    """The immutable archive URL. ``v`` names the generation; ``r`` names the
    archive's revision (a digest of what it was built from), so a rebuild under
    the same generation is a new URL rather than new bytes under an old one."""
    url = f"/api/v1/projects/{project_id}/tile-archives/{slug}.pmtiles?v={version}"
    return url if revision is None else f"{url}&r={revision}"


def _archive_revision(pmtiles_url: str) -> str | None:
    """The revision a manifest ``pmtiles_url`` names (``None``: a plain archive)."""
    return parse_qs(urlsplit(pmtiles_url).query).get("r", [None])[0]


def tile_coverage_matches(
    cached: Mapping[str, Any], published: Mapping[str, str | None]
) -> bool:
    """Whether a cached manifest advertises exactly the archives that are
    published — the same layers, each at the revision on disk. The manifest cache
    is keyed by generation, and a generation's archives change under it: layers
    land one at a time, and a baked one is republished whenever its results are.
    A raster layer's archive is never advertised, so it is not compared."""
    advertised = {
        layer.get("type_slug"): _archive_revision(layer["pmtiles_url"])
        for layer in cached.get("layers", [])
        if layer.get("pmtiles_url")
    }
    return advertised == {
        slug: revision
        for slug, revision in published.items()
        if slug not in LAYER_REGISTRY or LAYER_REGISTRY[slug].transport_hint != "raster"
    }


def manifest_cache_miss(
    cached: Mapping[str, Any] | None,
    generation: MapGeneration,
    published: Mapping[str, str | None] | None,
) -> str | None:
    """Why the materialized manifest ``cached`` cannot serve ``generation``, or
    ``None`` when it can. ``published`` is the generation's archives on disk
    (``published_archives``); ``None`` skips the coverage check.

    The version folds in ``manifest_schema_version``, the primary invalidation;
    re-validating the blob against the current schema is only a cheap backstop for
    a malformed stored row. The disk is the authority the version-keyed cache
    lacks: archives land one layer at a time from a build that outlives the data
    it started for, so a manifest materialized mid-build freezes a partial view
    and the client falls back to regenerating whole-city tiles on every pan
    (observed on Rome). The same check catches an archive deleted under a
    manifest that still advertises it, and a baked archive republished under the
    same generation by an indicator-only recompute."""
    if cached is None:
        return "no_row"
    if cached.get("version") != generation.version:
        return "version_mismatch"
    try:
        LayersManifestResponse.model_validate(cached)
    except ValidationError:
        return "shape_invalid"
    if published is not None and not tile_coverage_matches(cached, published):
        return "tile_coverage_changed"
    return None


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
        # the cached blob would otherwise be served forever. The baked list
        # (then `baked_indicators`) serialized empty for every layer until the
        # metadata read was corrected;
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


#: How much of a layer file's key its address carries.
RASTER_KEY_LENGTH = 16


def raster_file(project_backend: ProjectBackend, slug: str) -> dict[str, Any] | None:
    """What a raster layer's feature says of its file, or ``None`` when the layer
    was never built or found no scene."""
    rows = project_backend.feature.list_current_features(
        feature_type_slug=slug, limit=1
    )
    facts = rows[0].attributes_json if rows else {}
    return facts if facts.get("path") and facts.get("layer_key") else None


def raster_tilejson_url(
    project_id: ProjectId, artifact_root: Path, key: str | None
) -> str | None:
    """The TileJSON address of the value raster ``key``, or ``None`` until its file
    is written: a key alone (no finite value, a failed publication) is a 404."""
    if key is None or not (rasters_dir(artifact_root) / f"{key}.tif").exists():
        return None
    return f"/api/v1/projects/{project_id}/rasters/{key}.json"


def _raster_url(
    project_backend: ProjectBackend,
    *,
    project_id: ProjectId,
    artifact_root: Path,
    slug: str,
    style: LayerStyle,
    scenario_id: ScenarioId | None,
) -> str | None:
    """A raster layer's TileJSON: the composite band it shows, or the grid's
    choropleth attribute (baseline only: the rasters are)."""
    key: str | None = None
    if style.raster_band is not None:
        source = composite_raster_source(project_backend, slug, style.raster_band)
        key = source[0] if source is not None else None
    elif slug == "grid_cell" and style.choropleth_attribute and scenario_id is None:
        key = grid_raster_key(
            project_backend, None, attribute=style.choropleth_attribute
        )
    return raster_tilejson_url(project_id, artifact_root, key)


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


def build_layers_manifest(
    project_backend: ProjectBackend,
    *,
    project_id: ProjectId,
    artifact_root: Path,
    scenario_id: ScenarioId | None = None,
    generation: MapGeneration | None = None,
    data_state: AnalysisStatus = "current",
    last_run: LastRun | None = None,
    tile_revisions: Mapping[str, str | None] | None = None,
) -> LayersManifestResponse:
    """Join current feature counts with the layer registry into a manifest.

    Only registered layers that the project actually has (count > 0) are
    listed, so the Explore view never advertises an empty/unsupported layer.

    ``tile_revisions`` is which archive each layer currently serves, as published
    on disk (``ghsci.spatial.pmtiles.published_archives``): a baked layer has one
    registered archive per revision, and this picks the live one.

    ``artifact_root`` is the project's serving-artifact directory: a raster layer
    is given its TileJSON only once its file is there.
    """
    counts = {
        row.type_slug: row.count
        for row in project_backend.feature.count_current_features_by_type(
            scenario_id=scenario_id
        )
    }
    version = generation.version if generation is not None else None
    # slug → the archive's own registered metadata (zoom range, builder), so the
    # manifest advertises what was BUILT rather than a constant that happens to
    # match today's build settings.
    pmtiles_layers: dict[tuple[str, str | None], dict[str, Any]] = {}
    if scenario_id is None and generation is not None:
        for asset in project_backend.file_asset.list_assets(zone="serving"):
            metadata = asset.metadata_json
            if (
                asset.format == "pmtiles"
                and metadata.get("data_generation") == generation.data_generation
                and isinstance(metadata.get("type_slug"), str)
            ):
                slug_revision = (str(metadata["type_slug"]), metadata.get("revision"))
                pmtiles_layers[slug_revision] = metadata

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
        raster_url = (
            _raster_url(
                project_backend,
                project_id=project_id,
                artifact_root=artifact_root,
                slug=slug,
                style=style,
                scenario_id=scenario_id,
            )
            if transport == "raster"
            else None
        )
        if style.raster_band is not None and raster_url is None:
            # A composite that found no scene, or whose band is not linked yet,
            # has nothing to draw. Population stays listed: its counts and stats.
            continue
        # An archive is advertised whenever one was BUILT, independently of
        # ``transport``. The two answer different questions: ``transport`` is how the
        # input-layer UI should draw this layer, while the tile URLs are whether the
        # server can serve tiles at all. Conflating them hid a materialized archive
        # from every project under ``GEOJSON_MAX_FEATURES`` — and the indicator
        # results surface reads geometry as tiles for ANY project size, so it needs
        # the honest answer. Inert for input layers: ManifestLayers picks
        # GeoJsonLayer/MvtLayer on ``transport``, and GeoJsonLayer ignores these.
        #
        # For the same reason a pyramid layer always has tiles: with no archive
        # (pmtiles disabled, or its build failed) the dynamic route serves them,
        # and without it a small grid had no results map at all.
        # A raster layer has no vector tiles, whatever archive was built for it.
        vector = transport != "raster"
        revision = (tile_revisions or {}).get(slug)
        archive = pmtiles_layers.get((slug, revision)) if vector else None
        pyramid = vector and slug in PYRAMID_LAYERS
        tiles_available = transport == "mvt" or archive is not None or pyramid
        base = f"/api/v1/projects/{project_id}/layers/{slug}"
        layers.append(
            LayerManifestEntry(
                type_slug=slug,
                name=style.name,
                role=style.role,
                theme=style.theme,
                surface=style.surface,
                transport=transport,
                count=count,
                render_as=style.render_as,
                color=style.color,
                z_index=style.z_index,
                minzoom=style.minzoom,
                maxzoom=_tile_maxzoom(tiles_available, archive),
                # Whenever the tiles exist, which for a pyramid layer is always:
                # the results surface reads them whatever ``transport`` says.
                # ManifestLayers honours it only for an mvt-drawn input layer;
                # GeoJSON shows native features at every zoom.
                native_min_zoom=PYRAMID_NATIVE_Z if pyramid else None,
                cluster=style.cluster and transport == "geojson",
                default_visible=style.default_visible,
                scenario_aware=style.scenario_aware,
                choropleth_attribute=style.choropleth_attribute,
                baked_result_sets=_baked_result_sets(archive),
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
                    _pmtiles_url(project_id, slug, version, revision)
                    if archive is not None
                    else None
                ),
                raster_url=raster_url,
                value_unit=style.value_unit,
            )
        )
    layers.sort(key=lambda entry: entry.z_index)
    has_data = any(entry.type_slug != "region" for entry in layers)
    return LayersManifestResponse(
        project_id=str(project_id),
        scenario_id=str(scenario_id) if scenario_id is not None else None,
        version=version,
        has_data=has_data,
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
    "manifest_cache_miss",
    "RASTER_KEY_LENGTH",
    "raster_file",
    "raster_tilejson_url",
    "resolve_transport",
    "tile_coverage_matches",
]
