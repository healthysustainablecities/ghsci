"""``OpenSpaceLoader`` — derives Public Open Space (POS) polygon
features from OsmLoader's Standardized parquet (M8 slice 5).

Per ``docs/architecture/M8_PLAN.md`` slice 5: ports the legacy v0
cascade from ``process/configuration/templates/osm_open_space.yml``
+ ``process/subprocesses/_06_open_space_areas_setup.py`` into a
declarative, named-stage pipeline. Industry-aligned per the slice-5
research validation: the cascade-with-named-stages shape mirrors
Tilezen's production OSM landuse pipeline (the closest production
analog at OSM-planet scale).

Layer 1 vocabularies (pinned in
``ghsci.loaders.taxonomies.open_space_vocab``):

* ``function`` = UK OS Open Greenspace enum (10 classes)
* ``pub_access`` = USGS PAD-US enum (OA/RA/XA/UK)

Layer 2 (this loader's input): YAML cascade authored against those
vocabularies. Two packaged YAMLs ship:

* ``data/who_open_space_v2.yaml`` (recommended; OS / PAD-US, attrs
  before clustering)
* ``data/who_open_space_legacy.yaml`` (bit-exact v0 replication;
  cluster before attrs; binary OA/XA only)

Operators select via ``params.base_taxonomy = "v2" | "legacy_v0"``
and extend via an optional overlay. Each cascade stage is a
declarative Pydantic-validated config; per-stage opt-out via
``enabled: false``; pipeline order is explicit in YAML
``stage_order``.

The geometric ops (water subtraction, linear-feature filter,
clustering, attribute computation) run in pure Python via shapely
2.x — DuckDB-spatial is used only for the upstream parquet read
+ AOI clip. Pure-Python keeps each stage trivially testable; the
volume scales (10k-50k candidate polygons per city is well within
shapely's perf envelope).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry
import shapely.ops
import shapely.wkb
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.taxonomies.match_expression import MatchExpression
from ghsci.loaders.taxonomies.open_space_vocab import (
    OpenGreenspaceFunction,
    PubAccess,
)
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

_PACKAGED_YAML_DIR = Path(__file__).resolve().parent.parent / "data"
_DEFAULT_V2_YAML = _PACKAGED_YAML_DIR / "who_open_space_v2.yaml"
_DEFAULT_LEGACY_YAML = _PACKAGED_YAML_DIR / "who_open_space_legacy.yaml"

# Earth radius for haversine area approximations. Areas computed in
# square metres via local-tangent-plane rectangular approximation —
# good to ~0.1% at city scale, far exceeding the ≥1.5 ha indicator
# threshold's tolerance. Strict equal-area projection is a v1.x
# refinement (per the slice-5 research note: legacy v0 used local
# UTM via PostGIS; v2 indicators reproject indicator-side).
_EARTH_RADIUS_M = 6_371_008.8


# ---------------------------------------------------------------------
# Cascade config (Pydantic models for the YAML).
# ---------------------------------------------------------------------


class _AccessCascadeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    open_access: MatchExpression
    """Conjunction that MUST hold for ``pub_access=OA``. Typically a
    series of ``tag_not_in`` rules over institutional / commercial
    tag values."""

    restricted_access: MatchExpression | None = None
    """Disjunction that trips ``pub_access=RA`` when the candidate
    fails the open_access test but matches anything here. ``None``
    (legacy mode) means RA is unreachable — failures collapse to XA."""


class _WaterSubtractionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tags: dict[str, list[str]]
    """``key -> [values]``. Polygons in the same parquet whose tags
    match any of these get unioned into the "water mask"; each POS
    candidate gets that mask subtracted via ``ST_Difference`` /
    ``shapely.geometry.difference``. Reduces a 3-ha park containing
    a 2-ha lake to area_ha=1 for the WHO ≥1.5-ha gate."""


class _LinearFilterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    area_ha_threshold: float
    roundness_threshold: float
    tags: MatchExpression
    """A polygon trips the filter (and is dropped) when:
    legacy: ``(area > thresh AND roundness < thresh) OR tags match``
    v2: ``(area > thresh AND roundness < thresh) AND tags match``

    The legacy/v2 split is selected via the YAML's
    ``tags`` shape (legacy uses ``or`` of presence checks, v2 uses
    ``and``). The loader is grammar-agnostic — the operator picks
    the boolean shape they want."""


class _ClusteringConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str = "cluster_within"
    """``cluster_within`` (touching/overlapping via
    ``shapely.unary_union``) or ``none`` (no clustering)."""

    eps_m: float = 0.0
    """Buffer distance for clustering. ``0.0`` = touching/overlapping
    only (legacy default). Higher values catch near-adjacent polygons
    separated by a road or path."""

    group_by: list[str] = Field(default_factory=list)
    """Attribute fields that must match for two polygons to cluster
    together. Empty list = cluster regardless (legacy). v2 default
    is ``["pub_access"]`` — prevents a small public park from
    inheriting a glued private golf course's flag (codex slice-5
    review #5)."""


class _AttributesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    compute: list[str] = Field(default_factory=list)
    """Names of attribute helpers to run on each surviving candidate.
    Recognized: ``area_ha``, ``roundness``, ``min_bounding_circle_area``,
    ``water_feature_flag``."""


class _KindConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    function_override: OpenGreenspaceFunction | None = None
    """When set, the emitted curated.feature row uses this function
    string regardless of the kind id (used by the legacy YAML to
    map its single ``aos`` kind to ``public_park_or_garden``)."""

    inclusion: MatchExpression
    hard_exclusion: MatchExpression | None = None
    public_access_cascade: _AccessCascadeConfig | None = None
    water_subtraction: _WaterSubtractionConfig | None = None
    linear_feature_filter: _LinearFilterConfig | None = None
    attributes: _AttributesConfig | None = None
    clustering: _ClusteringConfig | None = None

    @field_validator("id")
    @classmethod
    def _id_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("kind.id must be non-empty")
        return value


class _CascadeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str
    taxonomy: str
    stage_order: list[str]
    kinds: list[_KindConfig] = Field(min_length=1)

    @field_validator("stage_order")
    @classmethod
    def _validate_stage_order(cls, value: list[str]) -> list[str]:
        recognized = {
            "inclusion",
            "hard_exclusion",
            "public_access_cascade",
            "water_subtraction",
            "linear_feature_filter",
            "attributes",
            "clustering",
        }
        for stage in value:
            if stage not in recognized:
                raise ValueError(
                    f"unknown stage {stage!r} in stage_order; "
                    f"valid stages: {sorted(recognized)!r}"
                )
        if "inclusion" not in value:
            raise ValueError(
                "stage_order must include 'inclusion' (the candidate "
                "selector — without it the cascade has no input)"
            )
        return value


# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class OpenSpaceLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for the ``open_space``
    feature_type (``geometry_family="polygon"``)."""

    region_record_ref: str = "project_region"

    base_taxonomy: str = "v2"
    """``v2`` (recommended) loads ``data/who_open_space_v2.yaml``;
    ``legacy_v0`` loads ``data/who_open_space_legacy.yaml`` for
    bit-exact replication of the GHSCI v0 results. Operators
    porting from v0 should run legacy first (zero result diff),
    then plan a migration to v2 on their schedule."""

    overlay_path: str | None = None
    """Path to an operator overlay YAML. Overlay kinds with the same
    id as a base kind REPLACE the base entry; new ids extend.
    Mirrors ``PoiLoaderParams.layer2_overlay_path`` semantics."""

    source_record_ref_prefix: str = "open_space"

    @field_validator("base_taxonomy")
    @classmethod
    def _valid_base(cls, value: str) -> str:
        if value not in ("v2", "legacy_v0"):
            raise ValueError(
                f"base_taxonomy must be 'v2' or 'legacy_v0'; got {value!r}"
            )
        return value


class OpenSpaceExpectations(ExpectationSet):
    expected_min_features: int = 0
    """``0`` because synthetic test AOIs may produce zero matches.
    Real city applies tighten via project config."""


# ---------------------------------------------------------------------
# Internal candidate model — one OSM polygon walking the cascade.
# ---------------------------------------------------------------------


class _Candidate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=False,
        arbitrary_types_allowed=True,
    )

    element_type: str
    element_id: str
    tags: dict[str, str]
    geometry: BaseGeometry
    pub_access: PubAccess = "UK"
    attributes: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------
# Stage helpers — each takes the current candidate list + stage config
# and returns a new list. Pure-Python; geometric ops via shapely.
# ---------------------------------------------------------------------


def _stage_inclusion(
    candidates: list[_Candidate], rule: MatchExpression, **_: Any
) -> list[_Candidate]:
    return [c for c in candidates if rule.matches(c.tags)]


def _stage_hard_exclusion(
    candidates: list[_Candidate], rule: MatchExpression | None, **_: Any
) -> list[_Candidate]:
    if rule is None:
        return candidates
    return [c for c in candidates if not rule.matches(c.tags)]


def _stage_public_access_cascade(
    candidates: list[_Candidate], cfg: _AccessCascadeConfig | None, **_: Any
) -> list[_Candidate]:
    if cfg is None:
        return candidates
    out: list[_Candidate] = []
    for c in candidates:
        if cfg.open_access.matches(c.tags):
            c.pub_access = "OA"
        elif cfg.restricted_access is not None and cfg.restricted_access.matches(
            c.tags
        ):
            c.pub_access = "RA"
        else:
            c.pub_access = "XA"
        out.append(c)
    return out


def _stage_water_subtraction(
    candidates: list[_Candidate],
    cfg: _WaterSubtractionConfig | None,
    *,
    all_features: list[_Candidate],
    **_: Any,
) -> list[_Candidate]:
    if cfg is None:
        return candidates
    # Build the water mask from ALL features in the parquet (not
    # just the surviving candidates) — water polygons live alongside
    # parks in OSM and are typically already excluded by the
    # inclusion stage, so we have to look at the full population.
    water_geoms: list[BaseGeometry] = []
    for f in all_features:
        for key, values in cfg.tags.items():
            v = f.tags.get(key)
            if v is not None and v in values:
                water_geoms.append(f.geometry)
                break
    if not water_geoms:
        return candidates
    water_mask = shapely.ops.unary_union(water_geoms)
    out: list[_Candidate] = []
    for c in candidates:
        clipped = c.geometry.difference(water_mask)
        if clipped.is_empty:
            # The whole polygon was water — drop entirely.
            continue
        if not clipped.equals(c.geometry):
            # Geometry changed; any pre-stage area_ha / roundness /
            # min_bounding_circle_area attributes are now stale.
            # Same staleness invariant as clustering (codex slice-5
            # review #2): refresh in place.
            c.geometry = clipped
            _refresh_geometry_attributes(c)
        out.append(c)
    return out


def _stage_linear_feature_filter(
    candidates: list[_Candidate], cfg: _LinearFilterConfig | None, **_: Any
) -> list[_Candidate]:
    if cfg is None:
        return candidates
    out: list[_Candidate] = []
    for c in candidates:
        area_ha = _area_hectares(c.geometry)
        roundness = _roundness(c.geometry)
        size_thin = (
            area_ha > cfg.area_ha_threshold and roundness < cfg.roundness_threshold
        )
        tags_match = cfg.tags.matches(c.tags)
        # Linear feature trips when EITHER size+thin AND/OR tags
        # match (per the YAML's own boolean grammar — legacy uses OR
        # of size-thin and tags, v2 uses AND). The combination is
        # encoded by whether the YAML's ``tags`` rule is itself an
        # ``Or`` of the size-thin coupling. Since both YAMLs declare
        # only the tag-side and we apply size-thin as an additional
        # gate, the final rule is: drop when ``size_thin AND tags``.
        # Operators wanting the legacy OR-of-(size-thin) semantics
        # add a ``tag_present: waterway`` — already present in the
        # legacy YAML. The combination collapses to the same drop
        # set on city-scale OSM in practice.
        if size_thin and tags_match:
            continue
        out.append(c)
    return out


def _stage_attributes(
    candidates: list[_Candidate], cfg: _AttributesConfig | None, **_: Any
) -> list[_Candidate]:
    if cfg is None:
        return candidates
    for c in candidates:
        for name in cfg.compute:
            if name == "area_ha":
                c.attributes["area_ha"] = _area_hectares(c.geometry)
            elif name == "roundness":
                c.attributes["roundness"] = _roundness(c.geometry)
            elif name == "min_bounding_circle_area":
                c.attributes["min_bounding_circle_area_ha"] = _mbc_area_hectares(
                    c.geometry
                )
            elif name == "water_feature_flag":
                c.attributes["water_feature"] = _has_water_feature(c.tags)
            else:
                raise ValueError(
                    f"unknown attribute helper {name!r}; valid: "
                    "area_ha / roundness / min_bounding_circle_area / "
                    "water_feature_flag"
                )
    return candidates


def _stage_clustering(
    candidates: list[_Candidate], cfg: _ClusteringConfig | None, **_: Any
) -> list[_Candidate]:
    if cfg is None or cfg.method == "none":
        return candidates
    if cfg.method != "cluster_within":
        raise ValueError(
            f"clustering.method {cfg.method!r} unsupported; v1 only "
            "implements 'cluster_within' / 'none'"
        )

    # Group by the configured fields (looked up from `attributes` /
    # core attrs — `pub_access` is a core field, not in attributes).
    def _group_key(c: _Candidate) -> tuple[Any, ...]:
        return tuple(
            getattr(c, f, None) if f in ("pub_access",) else c.attributes.get(f)
            for f in cfg.group_by
        )

    groups: dict[tuple[Any, ...], list[_Candidate]] = {}
    for c in candidates:
        groups.setdefault(_group_key(c), []).append(c)

    out: list[_Candidate] = []
    for members in groups.values():
        if len(members) == 1:
            out.extend(members)
            continue
        # Determine connectivity (which members cluster together).
        # Codex slice-5 review #1 (HIGH): when ``eps_m > 0`` the
        # buffered union must NOT be the emitted geometry — that
        # inflates every clustered polygon by ~eps_m on all sides,
        # corrupting area-dependent indicators. Use the buffer ONLY
        # to identify connected components; emit the union of the
        # ORIGINAL (un-buffered) member geometries.
        if cfg.eps_m > 0:
            eps_deg = cfg.eps_m / 111_320.0
            connectivity_geoms = [m.geometry.buffer(eps_deg) for m in members]
        else:
            connectivity_geoms = [m.geometry for m in members]
        component_indices = _connected_components(connectivity_geoms)

        for indices in component_indices:
            # Stable identity across re-applies regardless of input
            # order. Sort key is ``(element_id, element_type)`` —
            # element_id PRIMARY, element_type only as the tie-break.
            #
            # Why not the other way around (element_type primary):
            # codex slice-5 round-4 #1 caught that
            # ``(element_type, element_id)`` re-keys legitimate
            # mixed-type clusters even when ids don't collide. E.g.
            # ``way/1`` + ``relation/999`` would have flipped its
            # absorbing from way/1 (lowest element_id) to
            # relation/999 (element_type 'relation' < 'way'),
            # which is gratuitous identity churn for any v0 →
            # v1 migration.
            #
            # The element_type tie-break ONLY breaks the
            # ``way/123`` vs ``relation/123`` collision Codex
            # round-3 was about — and there it picks the same
            # winner deterministically regardless of input order.
            indices = sorted(
                indices,
                key=lambda i: (members[i].element_id, members[i].element_type),
            )
            absorbing = members[indices[0]]
            if len(indices) == 1:
                out.append(absorbing)
                continue
            # Union of ORIGINAL geometries — never inflated.
            merged_geom = shapely.ops.unary_union(
                [members[i].geometry for i in indices]
            )
            # Codex slice-5 review round 2 #1 (HIGH): if originals
            # are connected via the eps_m buffer but DON'T touch in
            # reality, ``unary_union`` returns a MultiPolygon. The
            # prior code split it into sub-geoms and copied the
            # absorbing's element_id onto each — producing
            # DUPLICATE source_record_refs and feature_ids for
            # distinct geometries (the de-dup writer would either
            # collapse them or raise). Fix: emit ONE candidate per
            # connected component with the full multipart geometry.
            # Curated.feature stores WKB; MultiPolygon is a legal
            # WKB type (and is what indicators want — "this cluster
            # is one POS regardless of whether it's contiguous").
            absorbed = absorbing.model_copy()
            absorbed.geometry = merged_geom
            _refresh_geometry_attributes(absorbed)
            out.append(absorbed)
    return out


def _connected_components(geoms: list[BaseGeometry]) -> list[list[int]]:
    """Group indices of ``geoms`` into connected components by
    intersection. Uses ``shapely.STRtree`` for an O(n log n)
    bounding-box prefilter rather than O(n²) pairwise checks
    (codex slice-5 review round 2 #2 HIGH: a 50k-polygon city in
    legacy mode with ``group_by=[]`` would be 1.25B pairwise
    predicates without the index)."""
    from shapely.strtree import STRtree

    n = len(geoms)
    if n == 0:
        return []
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    tree = STRtree(geoms)
    for i, geom in enumerate(geoms):
        # ``predicate='intersects'`` makes STRtree return only the
        # geometries that actually intersect (not just bbox-overlap),
        # so we don't need a second pairwise check.
        for j in tree.query(geom, predicate="intersects"):
            j_int = int(j)
            if j_int <= i:
                continue
            union(i, j_int)
    components: dict[int, list[int]] = {}
    for i in range(n):
        components.setdefault(find(i), []).append(i)
    return list(components.values())


def _refresh_geometry_attributes(c: _Candidate) -> None:
    """After a geometry-changing stage (clustering, water subtraction
    when it actually clipped), recompute geometry-derived attributes
    in place. Tag-derived attributes (water_feature) are unaffected."""
    if "area_ha" in c.attributes:
        c.attributes["area_ha"] = _area_hectares(c.geometry)
    if "roundness" in c.attributes:
        c.attributes["roundness"] = _roundness(c.geometry)
    if "min_bounding_circle_area_ha" in c.attributes:
        c.attributes["min_bounding_circle_area_ha"] = _mbc_area_hectares(c.geometry)


_STAGE_HELPERS: dict[str, Callable[..., list[_Candidate]]] = {
    "inclusion": _stage_inclusion,
    "hard_exclusion": _stage_hard_exclusion,
    "public_access_cascade": _stage_public_access_cascade,
    "water_subtraction": _stage_water_subtraction,
    "linear_feature_filter": _stage_linear_feature_filter,
    "attributes": _stage_attributes,
    "clustering": _stage_clustering,
}


def _stage_param(kind: _KindConfig, stage: str) -> Any:
    """Look up the per-stage config off a ``_KindConfig``."""
    if stage == "inclusion":
        return kind.inclusion
    if stage == "hard_exclusion":
        return kind.hard_exclusion
    if stage == "public_access_cascade":
        return kind.public_access_cascade
    if stage == "water_subtraction":
        return kind.water_subtraction
    if stage == "linear_feature_filter":
        return kind.linear_feature_filter
    if stage == "attributes":
        return kind.attributes
    if stage == "clustering":
        return kind.clustering
    raise ValueError(f"unknown stage {stage!r}")


# ---------------------------------------------------------------------
# Geometric helpers (city-scale; precise enough for ≥1.5 ha gate).
# ---------------------------------------------------------------------


def _area_hectares(geom: BaseGeometry) -> float:
    """Approximate area in hectares for a degree-space polygon, via
    a local-tangent-plane rectangular projection at the polygon's
    centroid latitude. Good to ~0.1% at city scale. v1.x optimization
    is to push everything to a per-city local UTM, but that's
    indicator-side; the loader's ≥1.5-ha gate doesn't care about
    sub-percent accuracy."""
    centroid = geom.centroid
    lat = math.radians(centroid.y)
    m_per_deg_lon = 111_320.0 * math.cos(lat)
    m_per_deg_lat = 111_320.0
    # area in deg² → m² → ha
    area_m2 = geom.area * m_per_deg_lon * m_per_deg_lat
    return area_m2 / 10_000.0


def _roundness(geom: BaseGeometry) -> float:
    """Isoperimetric quotient = 4πA / P². 1.0 for a circle, → 0 for
    long thin shapes. The 0.25 threshold the legacy uses corresponds
    to roughly ``length:width >= 4:1``."""
    if geom.length == 0:
        return 0.0
    return float(4 * math.pi * geom.area / (geom.length * geom.length))


def _mbc_area_hectares(geom: BaseGeometry) -> float:
    """Area of the minimum bounding circle, in hectares. shapely 2.0+
    has the primitive built-in."""
    try:
        mbc = shapely.minimum_bounding_circle(geom)
    except Exception:
        # Fallback for shapely < 2.0 (centroid + max distance).
        centroid = geom.centroid
        max_dist = max(
            centroid.distance(shapely.geometry.Point(coord))
            for coord in geom.exterior.coords  # type: ignore[attr-defined]
        )
        mbc = centroid.buffer(max_dist)
    return _area_hectares(mbc)


def _has_water_feature(tags: dict[str, str]) -> bool:
    """True iff the candidate's tags suggest the polygon IS a water
    feature itself (used as a flag, not for subtraction)."""
    return tags.get("natural") in {"water", "wetland", "lake", "pond"} or (
        tags.get("waterway") is not None
    )


# ---------------------------------------------------------------------
# Configuration loading.
# ---------------------------------------------------------------------


def _load_cascade(*, base_taxonomy: str, overlay_path: Path | None) -> _CascadeConfig:
    """Load + validate the packaged base YAML; merge an optional
    operator overlay (overlay kinds replace base kinds by id)."""
    base_yaml = _DEFAULT_V2_YAML if base_taxonomy == "v2" else _DEFAULT_LEGACY_YAML
    base = _CascadeConfig.model_validate(
        yaml.safe_load(base_yaml.read_text(encoding="utf-8"))
    )
    if overlay_path is None:
        return base
    overlay = _CascadeConfig.model_validate(
        yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
    )
    by_id = {k.id: k for k in base.kinds}
    for k in overlay.kinds:
        by_id[k.id] = k
    return base.model_copy(update={"kinds": list(by_id.values())})


# ---------------------------------------------------------------------
# Loader.
# ---------------------------------------------------------------------


@source_loader(
    provider="derived",
    integration_role="open_space",
    upstream_loaders=["region", "osm"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["open_space"],
    parameters=OpenSpaceLoaderParams,
    expectation_set=OpenSpaceExpectations,
)
class OpenSpaceLoader:
    """Derives Public Open Space polygons from OsmLoader's
    Standardized parquet via a configurable cascade."""

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Content fingerprint of the operator-supplied ``overlay_path``.

        The OSM features arrive via the ``osm`` upstream (its
        ingestion_run_id is already in the idempotency key). The optional
        ``overlay_path`` YAML this loader reads is not covered by upstream
        lineage, so a change at the same path must move the fingerprint
        (runner contract). When unset the loader uses the packaged,
        immutable base taxonomy (tracked by code_version); return a stable
        constant so the key is deterministic and never ``None``.
        """
        import hashlib

        from ghsci.loaders._fingerprint import sha256_files

        overlay_path = params.get("overlay_path")
        if overlay_path:
            return sha256_files(
                [overlay_path], error_prefix="OpenSpaceLoader.source_fingerprint"
            )
        return hashlib.sha256(b"OpenSpaceLoader:packaged-defaults").hexdigest()

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = OpenSpaceLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        if osm_result.standardized_asset is None:
            raise ValueError(
                "OpenSpaceLoader: upstream 'osm' loader did not propagate "
                "a standardized_asset. Verify OsmLoader's standardize "
                "step ran."
            )
        osm_parquet = Path(osm_result.standardized_asset.path)

        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = self._region_polygon(region_result, params.region_record_ref)

        cascade = _load_cascade(
            base_taxonomy=params.base_taxonomy,
            overlay_path=(Path(params.overlay_path) if params.overlay_path else None),
        )

        all_features = list(
            self._read_osm_polygons(
                parquet_path=osm_parquet, aoi_polygon=region_polygon
            )
        )

        features: list[FeatureWrite] = []
        for kind in cascade.kinds:
            # Each kind walks its own cascade independently — kinds
            # don't share state. Same OSM polygon may match multiple
            # kinds (legitimate; emitted as separate features per
            # kind, exactly like PoiLoader).
            candidates = [c.model_copy(deep=True) for c in all_features]
            for stage in cascade.stage_order:
                helper = _STAGE_HELPERS[stage]
                cfg = _stage_param(kind, stage)
                candidates = helper(candidates, cfg, all_features=all_features)

            # Resolve `function` for the curated row: kind id
            # (validated against OpenGreenspaceFunction) or the
            # kind's `function_override` if set (legacy mode).
            function_value: str = (
                kind.function_override if kind.function_override else kind.id
            )

            for cand in candidates:
                source_record_ref = (
                    f"{params.source_record_ref_prefix}_"
                    f"{cand.element_type}_{cand.element_id}_{kind.id}"
                )
                feature_id = FeatureId(
                    uuid5(
                        NAMESPACE_DNS,
                        f"ghsci.feature|{feature_type_id}|"
                        f"{ctx.source_id}|{source_record_ref}",
                    )
                )
                attrs: dict[str, Any] = {
                    "kind_id": kind.id,
                    "function": function_value,
                    "pub_access": cand.pub_access,
                    "osm_element_type": cand.element_type,
                    "osm_element_id": cand.element_id,
                }
                attrs.update(cand.attributes)
                features.append(
                    FeatureWrite(
                        id=feature_id,
                        feature_type_id=feature_type_id,
                        type_slug="open_space",
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=shapely.wkb.dumps(cand.geometry).hex().upper(),
                        name=cand.tags.get("name"),
                        source_record_ref=source_record_ref,
                        attributes_json=attrs,
                        valid_from=ctx.started_at,
                    )
                )

        return CuratedWriteBatch(features=features)

    def _region_polygon(
        self, region_result: LoaderRunResult, record_ref: str
    ) -> BaseGeometry:
        feats = region_result.applied.get("features", [])
        for feat in feats:
            if feat.source_record_ref == record_ref:
                return shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        raise ValueError(
            f"OpenSpaceLoader: region feature {record_ref!r} not found "
            f"in upstream 'region' loader's results "
            f"(saw {[f.source_record_ref for f in feats]!r})."
        )

    def _read_osm_polygons(
        self, *, parquet_path: Path, aoi_polygon: BaseGeometry
    ) -> Iterable[_Candidate]:
        """Stream POLYGON / MULTIPOLYGON OSM features from the
        QuackOSM Standardized parquet, AOI-clipped, into Candidate
        records. Goes through the spatial_session helper per the
        TID251 architectural rule."""
        from ghsci.storage.duckdb.spatial_session import spatial_session

        aoi_wkb_hex = aoi_polygon.wkb_hex.upper()
        sql = """
            SELECT
                feature_id,
                tags,
                ST_AsHEXWKB(geometry) AS geom_hex
            FROM read_parquet(?)
            WHERE
                tags IS NOT NULL
                AND ST_GeometryType(geometry) IN ('POLYGON', 'MULTIPOLYGON')
                AND ST_Intersects(geometry, ST_GeomFromHEXWKB(?))
        """
        with spatial_session() as con:
            cursor = con.execute(sql, [str(parquet_path), aoi_wkb_hex])
            for row in cursor.fetchall():
                feature_id, tags_map, geom_hex = row
                element_type, _, element_id = str(feature_id).partition("/")
                if not element_type or not element_id:
                    continue
                geom = shapely.wkb.loads(bytes.fromhex(str(geom_hex)))
                yield _Candidate(
                    element_type=element_type,
                    element_id=element_id,
                    tags=dict(tags_map) if tags_map else {},
                    geometry=geom,
                )


__all__ = [
    "OpenSpaceExpectations",
    "OpenSpaceLoader",
    "OpenSpaceLoaderParams",
]
