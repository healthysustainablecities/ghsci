"""Explore-map layers: manifest builder + response models.

The HTTP layer (``routes/layers.py``) stays thin; this module owns the
manifest assembly (join live feature counts with the static
``layer_registry``, resolve per-layer transport) and the GeoJSON
FeatureCollection shaping.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Mapping, Set
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from ghsci._hashing import canonical_digest
from ghsci.api.analysis_state import AnalysisStatus
from ghsci.orchestration.rasters import (
    attribute_raster_key,
    composite_raster_source,
    raster_files,
)
from ghsci.spatial.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    MAX_TILE_ZOOM,
    POPULATION,
    LayerRole,
    LayerStyle,
    LayerTheme,
    TransportHint,
    ValueUnit,
    grid_attribute_layers,
    layer_rule,
)
from ghsci.spatial.pmtiles import DEFAULT_TILE_BUILDS
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import FeatureId, ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.scenario_overlay import grid_values

if TYPE_CHECKING:
    # Import-time only: ``map_generation`` imports ``manifest_schema_version``
    # from this module, so the runtime edge points one way (identity → manifest).
    from ghsci.api.map_generation import MapGeneration

_log = logging.getLogger("ghsci.api.layers")

# Hard per-layer feature cap for the GeoJSON transport. Slice 1 uses one
# generous default (grid_cell at Las Palmas is ~3,590, well under it); later
# slices may introduce per-type caps. The response flags ``truncated`` when hit.
DEFAULT_FEATURE_CAP = 50_000


class PoiCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str


class LayerManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    """The layer, as the map, its raster and the UI state name it."""
    type_slug: str
    """The feature type its data is fetched by; several layers can share one."""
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
    cluster: bool
    default_visible: bool
    scenario_aware: bool
    choropleth_attribute: str | None = None
    """The grid layer this layer is a choropleth on (a layer-registry fact),
    or ``None`` for a flat-fill layer. CLASSIFICATION is a visualization concern
    owned entirely by the frontend (`$lib/choropleth`): it computes the scheme, class
    count, and colour ramp client-side. The data layer never computes breaks — so a
    viz change needs no backend edit and can't stale the manifest cache."""
    geojson_url: str | None = None
    tile_url_template: str | None = None
    pmtiles_url: str | None = None
    raster_url: str | None = None
    """For a ``raster`` layer (Population and the composites): the TileJSON of the
    value raster the layer shows, present only once its file is written. It names
    the file, so the answer can be kept for good (ADR 0027)."""
    value_unit: ValueUnit | None = None
    unit_label: str | None = None
    categories: list[PoiCategory] | None = None
    """For the ``poi`` layer: the distinct categories of THIS project's POI features
    (an operator may supply their own category file), sorted by label. Drives the
    layer's colour-by-category and show/hide checklist. No counts, by design."""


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


class MaterializedLayersManifest(LayersManifestResponse):
    """The manifest the global DB keeps for a map generation: every raster layer
    listed, with the key of the value raster it shows whether or not its file is
    written yet. Rasters land and go under one generation (an indicator-only run
    publishes them, a prune removes them), so ``served_manifest`` resolves their
    URLs against the disk at every read, never from this cache."""

    raster_keys: dict[str, str] = {}
    """Layer id → the key of the value raster the layer shows."""

    composites: list[str] = []
    """The composite rasters on disk when this was built: one that is neither here
    nor in ``raster_keys`` is news (``composite_unlisted``)."""


def served_manifest(
    materialized: MaterializedLayersManifest, *, artifact_root: Path
) -> LayersManifestResponse:
    """``materialized`` as the map is served it: each raster layer's TileJSON
    resolved against the files on disk, and a composite with no file left out.
    Population stays listed without one: its counts and stats."""
    project_id = ProjectId(UUID(materialized.project_id))
    layers: list[LayerManifestEntry] = []
    for layer in materialized.layers:
        if layer.transport == "raster":
            url = raster_tilejson_url(
                project_id, artifact_root, materialized.raster_keys.get(layer.id)
            )
            style = LAYER_REGISTRY.get(layer.id)
            if url is None and style is not None and style.raster_band is not None:
                continue  # a composite that found no scene, or is not linked yet
            layer = layer.model_copy(update={"raster_url": url})
        layers.append(layer)
    public = {
        name: getattr(materialized, name)
        for name in LayersManifestResponse.model_fields
    }
    return LayersManifestResponse.model_validate(public | {"layers": layers})


class LayerFeatureCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "FeatureCollection"
    features: list[dict[str, Any]]
    count: int
    truncated: bool = False


def choropleth_values(
    project_backend: ProjectBackend,
    style: LayerStyle,
    scenario_id: ScenarioId | None = None,
) -> dict[FeatureId, float | None] | None:
    """The values a choropleth layer is coloured by, from its grid layer. ``None`` for
    a flat layer, and where the grid layer is not available: the map is drawn without
    it, and an export names it."""
    if style.choropleth_attribute is None:
        return None
    try:
        return grid_values(
            project_backend, style.choropleth_attribute, scenario_id=scenario_id
        )
    except GridLayerUnavailable as exc:
        _log.warning("not shown: %s", exc)
        return None


ARCHIVED_LAYERS = frozenset(spec.type_slug for spec in DEFAULT_TILE_BUILDS)
"""The layers the map reads from a PMTiles archive: those the build makes. An
archive of any other layer on disk (left by an older build in a generation
directory a later run reuses) is never advertised."""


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
    land one at a time. Only ``ARCHIVED_LAYERS`` count."""
    advertised = {
        layer.get("type_slug"): _archive_revision(layer["pmtiles_url"])
        for layer in cached.get("layers", [])
        if layer.get("pmtiles_url")
    }
    return advertised == {
        slug: revision
        for slug, revision in published.items()
        if slug in ARCHIVED_LAYERS
    }


def manifest_cache_miss(
    cached: Mapping[str, Any] | None,
    generation: MapGeneration,
    published: Mapping[str, str | None] | None,
) -> str | None:
    """Why the materialized manifest ``cached`` cannot serve ``generation``, or
    ``None`` when it can. ``published`` is the generation's archives on disk
    (``published_archives``); ``None`` skips the coverage check. The value
    rasters it lists need no check: ``served_manifest`` reads them off the disk.

    The version folds in ``manifest_schema_version``, the primary invalidation;
    re-validating the blob against the current schema is only a cheap backstop for
    a malformed stored row. The disk is the authority the version-keyed cache
    lacks: archives land one layer at a time from a build that outlives the data
    it started for, so a manifest materialized mid-build freezes a partial view
    and the client falls back to regenerating whole-city tiles on every pan
    (observed on Rome). The same check catches an archive deleted under a
    manifest that still advertises it."""
    if cached is None:
        return "no_row"
    if cached.get("version") != generation.version:
        return "version_mismatch"
    try:
        MaterializedLayersManifest.model_validate(cached)
    except ValidationError:
        return "shape_invalid"
    if published is not None and not tile_coverage_matches(cached, published):
        return "tile_coverage_changed"
    return None


def composite_unlisted(cached: Mapping[str, Any], composites: Set[str]) -> bool:
    """Whether a composite raster on disk (``published_composites``) is news to the
    materialized manifest ``cached``, which a rebuild may then list.

    A generation is not one set of scenes. A repeated data preparation on the same
    inputs commits loader by loader; stopped, it keeps the published generation
    (``WorkflowEngine._invalidate_partial_applies``) with the scene an optional
    imagery loader found this time, and the next indicator run links it. ``cached``
    still serves everything else, so a caller that cannot read the project DB keeps
    it. What was on disk at the build is never news, listed or not, so a leftover
    does not rebuild it at every read."""
    known = {*cached["composites"], *cached["raster_keys"].values()}
    return not composites <= known


_OPTIONAL_GRID_LAYERS = {
    layer_id: style.choropleth_attribute
    for layer_id, style in grid_attribute_layers()
    if style.choropleth_attribute and style.choropleth_attribute != POPULATION
}
"""Layer id → grid layer, of those listed only when that grid layer is stored. Population
is listed with the grid, for its counts."""


def _stored_grid_layers(project_backend: ProjectBackend) -> set[str]:
    """The ids of the ``_OPTIONAL_GRID_LAYERS`` the project has."""
    digest = project_backend.grid_layers.digest
    return {
        layer_id
        for layer_id, attribute in _OPTIONAL_GRID_LAYERS.items()
        if digest(attribute) is not None
    }


def grid_layers_changed(
    cached: Mapping[str, Any], project_backend: ProjectBackend
) -> bool:
    """Whether the project's ``_OPTIONAL_GRID_LAYERS`` are not those the materialized
    manifest ``cached`` lists: ``composite_unlisted`` for the grid, after the same
    stopped run. No file on disk says which layer it draws, so this reads the project
    DB (a few small rows): only for a caller that may."""
    listed = {layer["id"] for layer in cached["layers"]} & _OPTIONAL_GRID_LAYERS.keys()
    return listed != _stored_grid_layers(project_backend)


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
        "schema": MaterializedLayersManifest.model_json_schema(),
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


def raster_tilejson_url(
    project_id: ProjectId, artifact_root: Path, key: str | None
) -> str | None:
    """The TileJSON address of the value raster ``key``, or ``None`` until its file
    is written: a key alone (no finite value, a failed publication) is a 404."""
    if key is None or raster_files(artifact_root, key) is None:
        return None
    return f"/api/v1/projects/{project_id}/rasters/{key}.json"


def _raster_key_of(project_backend: ProjectBackend, *, style: LayerStyle) -> str | None:
    """The value raster a raster layer shows: the composite band, or the grid's
    choropleth attribute."""
    if style.raster_band is not None:
        source = composite_raster_source(
            project_backend, style.feature_type, style.raster_band
        )
        return source[0] if source is not None else None
    if style.choropleth_attribute is not None:
        return attribute_raster_key(
            project_backend, style.choropleth_attribute, layer_rule(style)
        )
    return None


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


def _poi_categories(project_backend: ProjectBackend) -> list[PoiCategory]:
    found = {
        (str(a["category_id"]), str(a.get("category_label") or a["category_id"]))
        for row in project_backend.feature.list_current_features(
            feature_type_slug="poi"
        )
        if (a := row.attributes_json).get("category_id")
    }
    return [
        PoiCategory(id=i, label=n) for i, n in sorted(found, key=lambda t: (t[1], t[0]))
    ]


def build_layers_manifest(
    project_backend: ProjectBackend,
    *,
    project_id: ProjectId,
    scenario_id: ScenarioId | None = None,
    generation: MapGeneration | None = None,
    data_state: AnalysisStatus = "current",
    last_run: LastRun | None = None,
    tile_revisions: Mapping[str, str | None] | None = None,
    composites: Set[str] = frozenset(),
) -> MaterializedLayersManifest:
    """Join current feature counts with the layer registry into a manifest.

    Only registered layers that the project actually has (count > 0) are
    listed, so the Explore view never advertises an empty/unsupported layer. Counts
    and data URLs go by feature type, identity by layer id.

    ``tile_revisions`` is which archive each layer currently serves, as published
    on disk (``ghsci.spatial.pmtiles.published_archives``): a layer has one
    registered archive per revision, and this picks the live one.

    Raster layers carry the key of the value raster they show, not its URL:
    ``served_manifest`` resolves that against the files on disk at every read.
    ``composites`` is the composite rasters on disk, read before the build.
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
    raster_keys: dict[str, str] = {}
    stored = _stored_grid_layers(project_backend)
    for layer_id, style in LAYER_REGISTRY.items():
        slug = style.feature_type
        count = counts.get(slug, 0)
        if count == 0:
            continue
        if layer_id in _OPTIONAL_GRID_LAYERS and layer_id not in stored:
            continue  # the project has the grid, not this layer of it
        if slug == "network":
            # The sentinel counts as one feature; surface the real edge count
            # (its geometry lives in the sentinel's on-disk GeoParquet).
            rows = project_backend.feature.list_current_features(
                feature_type_slug="network", limit=1
            )
            if rows:
                count = int(rows[0].attributes_json.get("n_edges") or count)
        transport = resolve_transport(style, count)
        if transport == "raster" and scenario_id is not None:
            continue  # the rasters are the baseline's: scenarios are parked
        raster_key = (
            _raster_key_of(project_backend, style=style)
            if transport == "raster"
            else None
        )
        if raster_key is not None:
            raster_keys[layer_id] = raster_key
        if style.raster_band is not None and raster_key is None:
            continue  # a composite that found no scene: never anything to draw
        # An archive is advertised whenever one was BUILT, independently of
        # ``transport``. The two answer different questions: ``transport`` is how the
        # input-layer UI should draw this layer, while the tile URLs are whether the
        # server can serve tiles at all. Conflating them hid a materialized archive
        # from every project under ``GEOJSON_MAX_FEATURES``. Inert for the map:
        # ManifestLayers picks GeoJsonLayer/MvtLayer on ``transport``, and
        # GeoJsonLayer ignores these.
        revision = (tile_revisions or {}).get(slug)
        archive = (
            pmtiles_layers.get((slug, revision)) if slug in ARCHIVED_LAYERS else None
        )
        tiles_available = transport == "mvt" or archive is not None
        base = f"/api/v1/projects/{project_id}/layers/{slug}"
        layers.append(
            LayerManifestEntry(
                id=layer_id,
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
                cluster=style.cluster and transport == "geojson",
                default_visible=style.default_visible,
                scenario_aware=style.scenario_aware,
                choropleth_attribute=style.choropleth_attribute,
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
                value_unit=style.value_unit,
                unit_label=style.unit_label,
                categories=_poi_categories(project_backend) if slug == "poi" else None,
            )
        )
    layers.sort(key=lambda entry: entry.z_index)
    has_data = any(entry.type_slug != "region" for entry in layers)
    return MaterializedLayersManifest(
        project_id=str(project_id),
        scenario_id=str(scenario_id) if scenario_id is not None else None,
        version=version,
        has_data=has_data,
        layers=layers,
        data_state=data_state,
        last_run=last_run,
        raster_keys=raster_keys,
        composites=sorted(composites),
    )


def feature_collection(
    rows: list[Any],
    *,
    cap: int,
    attribute: str | None = None,
    values: Mapping[FeatureId, float | None] | None = None,
) -> LayerFeatureCollection:
    """Shape ``FeatureGeoJSONRow``s into a GeoJSON FeatureCollection,
    truncating to ``cap`` and flagging when the cap was hit. ``values`` by feature
    become the property ``attribute``; a feature with none omits it."""
    truncated = len(rows) > cap
    kept = rows[:cap]
    values = values or {}
    features = [
        {
            "type": "Feature",
            "id": str(row.id),
            "geometry": row.geometry,
            "properties": {
                **row.properties,
                **(
                    {attribute: value}
                    if attribute and (value := values.get(row.id)) is not None
                    else {}
                ),
                "name": row.name,
                "_id": str(row.id),
            },
        }
        for row in kept
    ]
    return LayerFeatureCollection(
        features=features, count=len(kept), truncated=truncated
    )


__all__ = [
    "DEFAULT_FEATURE_CAP",
    "LastRun",
    "manifest_schema_version",
    "LayerFeatureCollection",
    "LayerManifestEntry",
    "LayersManifestResponse",
    "MaterializedLayersManifest",
    "build_layers_manifest",
    "choropleth_values",
    "feature_collection",
    "grid_layers_changed",
    "manifest_cache_miss",
    "raster_tilejson_url",
    "resolve_transport",
    "served_manifest",
    "tile_coverage_matches",
]
