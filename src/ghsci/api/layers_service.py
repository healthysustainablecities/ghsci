"""Explore-map layers: manifest builder + response models.

The HTTP layer (``routes/layers.py``) stays thin; this module owns the
manifest assembly (join live feature counts with the static
``layer_registry``, resolve per-layer transport) and the GeoJSON
FeatureCollection shaping.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.api.analysis_state import AnalysisStatus
from ghsci.api.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    LayerStyle,
    TransportHint,
)
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import ProjectBackend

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
    transport: TransportHint
    count: int
    render_as: str
    color: str
    z_index: int
    minzoom: int
    cluster: bool
    default_visible: bool
    scenario_aware: bool
    choropleth_attribute: str | None = None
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
    """The ``config_hash`` of the config that produced the live data (the latest
    succeeded/partial run's snapshot). Doubles as the map's cache key — it changes
    whenever the data is rebuilt from a different config."""
    has_data: bool
    layers: list[LayerManifestEntry]
    pipeline_running: bool = False
    """True while an **apply** (ingest) is in flight for this project: the worker
    owns the project DB exclusively AND the map is being rebuilt, so the API
    can't read layers. The Explore UI shows a "building" state with per-step
    progress and polls until it clears (then layers appear)."""
    compute_running: bool = False
    """True while a NON-ingest run (indicator_only / report_only) holds the
    project DB. The map data is current — only the per-project DB is momentarily
    locked — so ``data_state`` stays at its real verdict (typically ``current``)
    and the materialized layer list is still served. The Explore UI keeps the
    map and shows a subtle "indicators computing" hint; it must NOT follow this
    run's steps (that's the apply-only ``running`` path). Orthogonal to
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


@functools.lru_cache(maxsize=1)
def manifest_schema_version() -> str:
    """A short fingerprint of the manifest's STRUCTURE — the JSON schema of
    ``LayersManifestResponse`` and its nested models. Folded into the materialized-
    manifest cache key (`manifest_cache_version`) so that adding / removing / renaming
    / retyping ANY manifest field (e.g. a new ``choropleth_stats``) changes the key and
    forces a rebuild, even though the config — and thus ``config_hash`` — is unchanged.

    This is what `validate-on-read` alone can't do: a newly-ADDED optional field is
    absent from an old cached blob yet still validates (defaults to None), so the stale
    blob would be served. Keying on the schema fingerprint invalidates it proactively.
    Computed once per process."""
    blob = json.dumps(LayersManifestResponse.model_json_schema(), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def manifest_cache_version(config_hash: str) -> str:
    """The materialized-manifest cache identity = the DATA version (``config_hash``)
    combined with the manifest STRUCTURE version, so a manifest-shape change
    invalidates stale rows with no config change. Also the opaque token the client
    appends to tile URLs (cache-bust) and uses to re-seed the panel — both treat it as
    an equality token, so a composite value is transparent to them."""
    return f"{config_hash}.{manifest_schema_version()}"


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
    scenario_id: ScenarioId | None = None,
    version: str | None = None,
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
        base = f"/api/v1/projects/{project_id}/layers/{slug}"
        layers.append(
            LayerManifestEntry(
                type_slug=slug,
                name=style.name,
                transport=transport,
                count=count,
                render_as=style.render_as,
                color=style.color,
                z_index=style.z_index,
                minzoom=style.minzoom,
                cluster=style.cluster and transport == "geojson",
                default_visible=style.default_visible,
                scenario_aware=style.scenario_aware,
                choropleth_attribute=style.choropleth_attribute,
                choropleth_stats=_choropleth_stats(
                    project_backend,
                    style=style,
                    type_slug=slug,
                    scenario_id=scenario_id,
                ),
                geojson_url=(f"{base}/geojson" if transport == "geojson" else None),
                tile_url_template=(
                    f"/api/v1/projects/{project_id}/tiles/{slug}/{{z}}/{{x}}/{{y}}.mvt"
                    if transport == "mvt"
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
    "manifest_cache_version",
    "LayerFeatureCollection",
    "LayerManifestEntry",
    "LayersManifestResponse",
    "build_layers_manifest",
    "feature_collection",
    "resolve_transport",
]
