"""``OpenSpaceLoader`` — derives public Areas of Open Space (AOS) from
OsmLoader's Standardized parquet, replicating the legacy GHSCI v0 algorithm.

This is a faithful, simplified port of the legacy reference
``process/subprocesses/_06_open_space_areas_setup.py`` (``aos_setup_queries``)
+ ``osm_open_space.yml``. The "definition of open space" (tag criteria +
thresholds) lives in :mod:`._open_space_def` as a single swappable block; the
pipeline below is the legacy *algorithm* operating on that definition.

Pipeline (all geometry in the project metric CRS; legacy ran in the city's
projected CRS, so every threshold — 800 m, 50 m, 0.4/1.5 ha — is metric):

1. Read every OSM polygon in the AOI; reproject to the metric CRS.
2. **Inclusion** — keep polygons matching the legacy inclusion criteria.
3. **Exclusion-subtract** — subtract the union of excluded polygons
   (military / private / industrial …) from each open space; drop empties.
4. **Flags** — area_ha, roundness (= area / min-bounding-circle area, the
   legacy definition), min-bounding-circle diameter, water_feature,
   linear_features (pure water lines), the singular ``linear_feature``
   OR-rule, and ``public_access`` by tags.
5. **acceptable_linear_feature** — re-admit linear slivers that sit
   within / strongly intersect / run conjoint-to / are big enough to contain a
   real open space (the legacy re-acceptance pass).
6. **within_public corrections** — a private space inside a public one counts
   as within_public (so it bridges clusters); a public space inside a truly
   private one is demoted to not-public.
7. **Cluster → AOS** — dissolve touching/overlapping participating polygons
   into Areas of Open Space (legacy ``ST_ClusterWithin(.001)``).
8. **Emit public AOS** — for each AOS with public area > 0.001 ha, emit one
   ``open_space`` feature: geometry = the full AOS polygon (EPSG:4326),
   ``attributes_json.area_ha`` = the *public* area (legacy ``aos_ha_public``,
   what the accessibility "large park ≥ 1.5 ha" gate reads).

Only *public* AOS are emitted — the accessibility chain consumes only public
open space, and legacy's ``aos_public`` filter (``aos_ha_public > 0.001``)
means not-public-only AOS never produce destinations, so their bookkeeping is
omitted (no change to the public result).
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import shapely
import shapely.geometry
import shapely.ops
import shapely.wkb
from pydantic import BaseModel, ConfigDict, field_validator
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from ghsci.loaders.builtins import _open_space_def as osdef
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._osm_parquet import iter_osm_rows
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.filters import FeatureFilter, ThresholdFilter
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, ExpectationSet, LoaderContext
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.settings.threshold import Threshold
from ghsci.spatial.geo import reproject, reproject_many
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

_DEFINITION = osdef.LEGACY
_LOG = logging.getLogger("ghsci.loaders.open_space")
_GEOMETRY_BATCH_ROWS = 50_000


# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class OpenSpaceLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for the ``open_space``
    feature_type (``geometry_family="polygon"``)."""

    region_record_ref: str = "project_region"
    """Source-record-ref of the upstream region feature used as the AOI clip."""

    metric_crs: str | None = None
    """Projected (metric) CRS for the legacy geometry math. ``None`` auto-picks
    the region's local UTM zone (legacy used the city's projected CRS). Must be
    projected and cover the region — validated via ``assert_crs_covers``."""

    source_record_ref_prefix: str = "open_space"
    """Prefix for synthesized ``source_record_ref`` values (the representative
    OSM element of each AOS is appended)."""

    threshold: Threshold = Threshold()
    """Minimum public area (hectares) of an open space. Applied in the ingestion
    Filter phase over the stamped ``area_ha`` — drops slivers below ``value`` when
    enabled. Off by default (every detected open space is kept)."""

    @field_validator("metric_crs")
    @classmethod
    def _metric_non_empty(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("metric_crs must be a non-empty CRS id or None")
        return value


class OpenSpaceExpectations(ExpectationSet):
    expected_min_features: int = 0
    """``0`` because synthetic test AOIs may produce zero matches; real-city
    applies tighten via project config."""


# ---------------------------------------------------------------------
# Internal AOS-candidate row (geometry in the metric CRS).
# ---------------------------------------------------------------------


@dataclass
class _OS:
    """One open-space polygon walking the legacy pipeline (metric CRS)."""

    element_type: str
    element_id: str
    tags: dict[str, str]
    geom: BaseGeometry
    idx: int = 0  # stable ordering proxy for the legacy SERIAL ``os_id``
    area_ha: float = 0.0
    diameter_m: float = 0.0  # min-bounding-circle diameter (used cross-stage)
    linear_features: bool = False  # plural: pure water line
    linear_feature: bool = False  # singular: morphological OR-rule
    acceptable_linear: bool = False
    public_access: bool = False
    within_public: bool = False


# ---------------------------------------------------------------------
# Tag predicates (legacy ``IN`` / ``IS NOT NULL`` semantics).
# ---------------------------------------------------------------------


def _val(tags: dict[str, str], key: str) -> str | None:
    v = tags.get(key)
    return v if v not in (None, "") else None


def _is_included(tags: dict[str, str], d: osdef.OpenSpaceDefinition) -> bool:
    if any(_val(tags, k) is not None for k in d.include_present_keys):
        return True
    if _val(tags, "place") in d.include_place:
        return True
    if _val(tags, "highway") in d.include_highway:
        return True
    if (_val(tags, "landuse") or "") in d.landuse:
        return True
    if (_val(tags, "boundary") or "") in d.boundary:
        return True
    return False


def _is_excluded(tags: dict[str, str], d: osdef.OpenSpaceDefinition) -> bool:
    if any(_val(tags, k) is not None for k in d.exclude_present_keys):
        return True
    if (_val(tags, "access") or "") in d.exclude_access:
        return True
    if (_val(tags, "landuse") or "") in d.exclude_landuse:
        return True
    return False


def _is_water_feature(tags: dict[str, str], d: osdef.OpenSpaceDefinition) -> bool:
    for key in ("natural", "landuse", "leisure"):
        if (_val(tags, key) or "") in d.water:
            return True
    if (_val(tags, "sport") or "") in d.water_sports:
        return True
    return any(_val(tags, k) is not None for k in d.water_present_keys)


def _is_linear_features(tags: dict[str, str], d: osdef.OpenSpaceDefinition) -> bool:
    return any(
        (_val(tags, key) or "") in d.linear
        for key in ("waterway", "natural", "landuse", "leisure")
    )


def _is_public_by_tags(
    tags: dict[str, str], *, water_feature: bool, d: osdef.OpenSpaceDefinition
) -> bool:
    # public_not_in: for every key, value NULL or NOT IN the excluded set.
    for key, banned in d.public_not_in.items():
        v = _val(tags, key)
        if v is not None and v in banned:
            return False
    # additional_public_criteria: golf IS NULL AND water_feature = FALSE.
    if _val(tags, "golf") is not None:
        return False
    return not water_feature


# ---------------------------------------------------------------------
# Geometry helpers (metric CRS — areas in m², lengths in m).
# ---------------------------------------------------------------------


def _area_ha(geom: BaseGeometry) -> float:
    return float(geom.area) / 10_000.0


def _roundness(geom: BaseGeometry) -> float:
    """Legacy roundness = ``ST_Area(geom) / ST_Area(MinimumBoundingCircle)``.

    NOT the isoperimetric quotient — the legacy SQL uses the bounding-circle
    area ratio, and the 0.25 threshold is calibrated to it."""
    mbc_area = float(shapely.minimum_bounding_circle(geom).area)
    if mbc_area == 0.0:
        return 0.0
    return float(geom.area) / mbc_area


def _diameter_m(geom: BaseGeometry) -> float:
    """Min-bounding-circle diameter in metres (legacy
    ``2*sqrt(mbc_area/pi)`` == ``2 * minimum_bounding_radius``)."""
    return 2.0 * float(shapely.minimum_bounding_radius(geom))


def _line_intersection_length(a: BaseGeometry, b: BaseGeometry) -> float:
    """Total length of the LINE-dimensional parts of ``a ∩ b`` — the shapely
    equivalent of legacy ``ST_Length(ST_CollectionExtract(ST_Intersection,2))``
    (shared boundary length when two polygons touch)."""
    inter = a.intersection(b)
    if inter.is_empty:
        return 0.0
    geoms = getattr(inter, "geoms", [inter])
    total = 0.0
    for g in geoms:
        if g.geom_type in ("LineString", "LinearRing", "MultiLineString"):
            total += float(g.length)
    return total


def _polygonal_or_none(geom: BaseGeometry) -> BaseGeometry | None:
    """Keep only the polygonal part of ``geom`` (a ``difference`` may yield a
    GeometryCollection with line/point slivers); ``None`` if nothing areal
    survives."""
    if geom.is_empty:
        return None
    if geom.geom_type in ("Polygon", "MultiPolygon"):
        return geom
    parts = [
        p
        for p in getattr(geom, "geoms", [])
        if p.geom_type in ("Polygon", "MultiPolygon")
    ]
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else shapely.ops.unary_union(parts)


# ---------------------------------------------------------------------
# Pipeline stages (each pure; operate on lists of ``_OS``).
# ---------------------------------------------------------------------


def _flag_morphology(spaces: list[_OS], d: osdef.OpenSpaceDefinition) -> None:
    """area_ha, roundness, diameter, water/linear flags, the singular
    ``linear_feature`` OR-rule, and tag-based public_access (in place)."""
    for s in spaces:
        s.area_ha = _area_ha(s.geom)
        s.diameter_m = _diameter_m(s.geom)
        roundness = _roundness(s.geom)  # local: only feeds the linear_feature rule
        water_feature = _is_water_feature(s.tags, d)  # local: only feeds public_access
        s.linear_features = _is_linear_features(s.tags, d)
        # linear_feature = (area_ha > 0.5 AND roundness < 0.25)
        #                  OR (waterway IS NOT NULL OR river IS NOT NULL)
        size_thin = s.area_ha > d.linear_area_ha and roundness < d.linear_roundness
        has_water_line = (
            _val(s.tags, "waterway") is not None or _val(s.tags, "river") is not None
        )
        s.linear_feature = size_thin or has_water_line
        s.public_access = _is_public_by_tags(s.tags, water_feature=water_feature, d=d)


def _flag_acceptable_linear(spaces: list[_OS], d: osdef.OpenSpaceDefinition) -> None:
    """Legacy ``acceptable_linear_feature``: re-admit a linear feature when it
    relates strongly enough to a *non-linear* open space (or is big enough to
    contain one). Sets ``acceptable_linear`` in place."""
    non_linear = [s for s in spaces if not s.linear_feature]
    if not non_linear:
        return
    nlf_geoms = [s.geom for s in non_linear]
    nlf_tree = STRtree(nlf_geoms)
    # ``alt`` = ANY other open space (used by the "large enough to contain"
    # branch); index over all spaces for that test.
    all_geoms = [s.geom for s in spaces]
    all_tree = STRtree(all_geoms)

    for s in spaces:
        if not s.linear_feature:
            continue
        accepted = False
        for j in nlf_tree.query(s.geom, predicate="intersects"):
            # ``s`` is always linear here and ``non_linear`` is the complement,
            # so ``nlf`` is never ``s`` — no self-match guard needed.
            nlf = non_linear[int(j)]
            # within a non-linear feature
            if s.geom.within(nlf.geom):
                accepted = True
                break
            if s.diameter_m < d.accept_diameter_m:
                # strong areal overlap with a non-linear feature
                inter_area = float(s.geom.intersection(nlf.geom).area)
                if (
                    s.geom.area > 0
                    and inter_area / float(s.geom.area) > d.accept_intersect_frac
                ):
                    accepted = True
                    break
                # sufficient conjoint (shared-boundary) length with a nlf.
                # ``s.idx < nlf.idx`` is the port of legacy's
                # ``o.os_id < nlf.os_id`` ordering filter (idx mirrors the
                # OSM row order); it genuinely narrows acceptances, so it is
                # kept for fidelity, not a redundant dedup.
                if (
                    s.idx < nlf.idx
                    and s.geom.touches(nlf.geom)
                    and _line_intersection_length(s.geom, nlf.geom)
                    > d.accept_conjoint_m
                ):
                    accepted = True
                    break
        if accepted:
            s.acceptable_linear = True
            continue
        # "large enough to contain an OS of sufficient size" — a non-trivial
        # intersection (> 0.4 ha) with ANY other feature, if not too big.
        if s.diameter_m < d.accept_diameter_m:
            for j in all_tree.query(s.geom, predicate="intersects"):
                alt = spaces[int(j)]
                if alt is s:
                    continue
                if _area_ha(s.geom.intersection(alt.geom)) > d.accept_contain_ha:
                    s.acceptable_linear = True
                    break


def _flag_within_public(spaces: list[_OS]) -> None:
    """Legacy ``within_public`` + the two nested-coverage ``public_access``
    demotions. ``ST_CoveredBy`` ≈ shapely ``covered_by``.

    Each legacy stage is a separate SQL UPDATE with *snapshot* semantics — a row
    demoted in one statement does not cascade within that same statement. We
    replicate that by reading each pass from a frozen snapshot and writing to the
    live objects, rather than mutating in place (which would over-demote in
    chain-coverage arrangements)."""
    geoms = [s.geom for s in spaces]
    tree = STRtree(geoms)

    def _covered_by_other(i: int, eligible: list[bool]) -> bool:
        s = spaces[i]
        for j in tree.query(s.geom, predicate="intersects"):
            jj = int(j)
            if jj != i and eligible[jj] and s.geom.covered_by(spaces[jj].geom):
                return True
        return False

    public = [s.public_access for s in spaces]  # snapshot (stages 1 + 2 read it)

    # 1. within_public: covered by an (originally) public OTHER space.
    for i, s in enumerate(spaces):
        s.within_public = _covered_by_other(i, public)

    # 2. demote a public space covered by an (originally) not-public space.
    not_public = [not p for p in public]
    for i, s in enumerate(spaces):
        if public[i] and _covered_by_other(i, not_public):
            s.public_access = False

    # 3. demote a (still-public after 2) space covered by a now-not-public space
    #    that is itself NOT within a public area. Reads the post-stage-2 state.
    public_2 = [s.public_access for s in spaces]
    eligible_3 = [not p and not spaces[i].within_public for i, p in enumerate(public_2)]
    for i, s in enumerate(spaces):
        if public_2[i] and _covered_by_other(i, eligible_3):
            s.public_access = False


@dataclass
class _AOS:
    """A clustered Area of Open Space and its representative member."""

    members: list[_OS]
    rep: _OS  # lowest (element_id, element_type) member — stable identity
    public_area_ha: float = 0.0  # area of the union of public members (= aos_ha_public)


def _cluster_public_aos(spaces: list[_OS], d: osdef.OpenSpaceDefinition) -> list[_AOS]:
    """Cluster the participating polygons into Areas of Open Space, then keep
    only those with public area > ``min_public_ha`` (legacy ``aos_public``).

    Participation mirrors legacy's cluster CTE branches that can carry public
    area: the clustered "mainstream" pool (branch 1) plus the standalone
    public-unacceptable-linear (branch 3) and pure-water-line (branch 4)
    polygons. The not-public-only pool (branch 2) carries no public area and is
    omitted.
    """
    branch1: list[_OS] = []
    standalone: list[_OS] = []
    for s in spaces:
        if s.linear_features:  # branch 4 — pure water line, kept standalone
            standalone.append(s)
            continue
        if s.linear_feature and not s.acceptable_linear:
            # branch 3 — unacceptable linear; standalone only if public
            if s.public_access:
                standalone.append(s)
            continue
        # branch 1 — mainstream: public, or within-public non-public that is
        # not an unaccepted linear feature. (The second clause is only reached
        # when ``s.public_access`` is False, so no explicit negation is needed.)
        in_branch1 = s.public_access or (
            s.within_public and (s.acceptable_linear or not s.linear_feature)
        )
        if in_branch1:
            branch1.append(s)

    aos_list: list[_AOS] = []
    # Cluster branch 1 by touch/overlap (legacy ST_ClusterWithin ~0).
    for component in _connected_components([s.geom for s in branch1]):
        members = [branch1[i] for i in component]
        aos_list.append(_AOS(members=members, rep=_pick_rep(members)))
    # Standalone members each form their own AOS.
    for s in standalone:
        aos_list.append(_AOS(members=[s], rep=s))

    # Keep AOS with public area > min_public_ha (legacy ``aos_public``). The
    # public-members union is computed ONCE here and stored on the AOS so
    # ``derive`` doesn't recompute it.
    public_aos: list[_AOS] = []
    for aos in aos_list:
        public_geoms = [m.geom for m in aos.members if m.public_access]
        if not public_geoms:
            continue
        aos.public_area_ha = _area_ha(shapely.ops.unary_union(public_geoms))
        if aos.public_area_ha > d.min_public_ha:
            public_aos.append(aos)
    return public_aos


def _in_legacy_aos(s: _OS) -> bool:
    """Whether the polygon is part of ANY Area of Open Space in legacy's
    ``open_space_areas`` (``_06``): the union of the four cluster branches.

    1. public, or not public but inside a public space, and not an unacceptable
       linear feature (``_cluster_public_aos``'s mainstream pool);
    2. not public and not inside a public space, whatever its shape (the pool
       ``_cluster_public_aos`` leaves out because it carries no public area);
    3. an unacceptable linear feature that is public;
    4. a pure water line.

    Not in any branch: a non-public unacceptable linear feature inside a public
    space."""
    if s.linear_features:  # branch 4
        return True
    if not s.public_access and not s.within_public:  # branch 2
        return True
    if s.linear_feature and not s.acceptable_linear:  # branch 3, or no branch
        return s.public_access
    return s.public_access or s.within_public  # branch 1


def _pick_rep(members: list[_OS]) -> _OS:
    """Representative member with the lowest OSM id — stable AOS identity
    independent of input order (mirrors legacy's integer ``min(os_id)``).

    ``element_id`` is the numeric OSM id as a string; sort it numerically (a
    non-numeric id sorts last) so a feature_id can't shift under OSM id growth
    the way a lexicographic sort would."""
    return min(
        members,
        key=lambda m: (
            int(m.element_id) if m.element_id.isdigit() else float("inf"),
            m.element_type,
        ),
    )


def _connected_components(geoms: list[BaseGeometry]) -> list[list[int]]:
    """Union-find connected components of ``geoms`` by intersection, with an
    ``STRtree`` bbox prefilter (O(n log n), not O(n²)).

    This is the faithful port of legacy ``ST_ClusterWithin(geom, .001)``: legacy
    runs in the city's *projected metric* CRS (``ST_Transform(way, crs.srid)``),
    so ``.001`` is 1 mm — i.e. cluster touching/overlapping polygons. The
    ``intersects`` predicate is exactly that; no proximity epsilon is involved."""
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
    # One GEOS bulk query avoids one Python/GEOS transition per polygon.
    pairs = tree.query(np.asarray(geoms, dtype=object), predicate="intersects")
    for i, j in zip(pairs[0], pairs[1], strict=True):
        ii, jj = int(i), int(j)
        if jj > ii:
            union(ii, jj)
    comps: dict[int, list[int]] = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    return list(comps.values())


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
    """Derives public Areas of Open Space from OsmLoader's Standardized
    parquet via the legacy GHSCI v0 algorithm (see module docstring)."""

    @classmethod
    def build_filters(cls, params: dict[str, Any]) -> list[FeatureFilter]:
        """Filter phase: drop open spaces smaller than the configured area
        (stamped ``area_ha``). Off by default."""
        p = OpenSpaceLoaderParams.model_validate(params)
        if not p.threshold.enabled:
            return []
        return [ThresholdFilter("area_ha", p.threshold)]

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Hash the open-space *definition* (criteria + thresholds) so any
        change to it moves the idempotency key and forces a re-derive. The OSM
        bytes arrive via the ``osm`` upstream (its ingestion_run_id is already
        in the key); this loader has no operator file input."""
        material = osdef.fingerprint_material(_DEFINITION)
        return hashlib.sha256(b"OpenSpaceLoader|" + material).hexdigest()

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        started = time.perf_counter()
        stages: dict[str, float] = {}

        def mark(stage: str) -> None:
            nonlocal started
            now = time.perf_counter()
            stages[stage] = round(now - started, 6)
            started = now

        params = OpenSpaceLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        osm_parquet = _upstreams.require_osm_asset(
            osm_result, kind="standardized", loader_name="OpenSpaceLoader"
        )
        region_result: LoaderRunResult = upstreams["region"]
        region_4326 = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="OpenSpaceLoader"
        )

        metric_crs = resolve_metric_crs(region_4326, params.metric_crs)

        all_polys, source_count, source_seconds, reproject_seconds = (
            self._read_metric_polygons(osm_parquet, region_4326, metric_crs)
        )
        stages["source_scan_decode"] = round(source_seconds, 6)
        stages["reproject"] = round(reproject_seconds, 6)
        started = time.perf_counter()

        spaces = self._build_open_spaces(all_polys, _DEFINITION)
        mark("inclusion_exclusion")
        _flag_morphology(spaces, _DEFINITION)
        mark("morphology")
        _flag_acceptable_linear(spaces, _DEFINITION)
        mark("acceptable_linear")
        _flag_within_public(spaces)
        mark("public_containment")
        public_aos = _cluster_public_aos(spaces, _DEFINITION)
        mark("cluster_dissolve")
        _LOG.info(
            "open_space: %d AOI polygons → %d candidates → %d public AOS",
            len(all_polys),
            len(spaces),
            len(public_aos),
        )

        features: list[FeatureWrite] = []
        for aos in public_aos:
            full_geom_metric = shapely.ops.unary_union([m.geom for m in aos.members])
            geom_4326 = reproject(
                full_geom_metric, src_crs=metric_crs, dst_crs="EPSG:4326"
            )
            source_record_ref = (
                f"{params.source_record_ref_prefix}_"
                f"{aos.rep.element_type}_{aos.rep.element_id}"
            )
            feature_id = feature_id_for(
                feature_type_id, ctx.source_id, source_record_ref
            )
            features.append(
                FeatureWrite(
                    id=feature_id,
                    feature_type_id=feature_type_id,
                    type_slug="open_space",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=wkb_hex(geom_4326),
                    name=aos.rep.tags.get("name"),
                    source_record_ref=source_record_ref,
                    attributes_json={
                        "area_ha": aos.public_area_ha,
                        "num_osm_elements": len(aos.members),
                    },
                    valid_from=ctx.started_at,
                )
            )
        mark("encode")
        return CuratedWriteBatch(
            features=features,
            details_json={
                "performance": {
                    "pipeline": "open_space_vectorized_v2",
                    "stages_seconds": stages,
                    "counts": {
                        "source_polygons": source_count,
                        "candidates": len(spaces),
                        "features": len(features),
                    },
                }
            },
        )

    def _read_metric_polygons(
        self, parquet_path: Path, aoi_4326: BaseGeometry, metric_crs: str
    ) -> tuple[list[tuple[str, str, dict[str, str], BaseGeometry]], int, float, float]:
        """The OSM polygons inside ``aoi_4326`` in ``metric_crs``, with the number
        of source rows and the seconds spent decoding and reprojecting.

        Decoded and reprojected in bounded vector batches. This retains the one
        metric geometry collection needed by the downstream spatial indexes,
        but never holds complete 4326 and metric collections simultaneously."""
        source_iter = iter(
            self._read_osm_polygons(parquet_path=parquet_path, aoi_polygon=aoi_4326)
        )
        all_polys: list[tuple[str, str, dict[str, str], BaseGeometry]] = []
        source_count = 0
        source_seconds = 0.0
        reproject_seconds = 0.0
        while True:
            stage_started = time.perf_counter()
            source_batch = list(islice(source_iter, _GEOMETRY_BATCH_ROWS))
            source_seconds += time.perf_counter() - stage_started
            if not source_batch:
                break
            source_count += len(source_batch)
            stage_started = time.perf_counter()
            metric_geoms = reproject_many(
                [row[3] for row in source_batch],
                src_crs="EPSG:4326",
                dst_crs=metric_crs,
            )
            reproject_seconds += time.perf_counter() - stage_started
            all_polys.extend(
                (etype, eid, tags, geom)
                for (etype, eid, tags, _), geom in zip(
                    source_batch, metric_geoms, strict=True
                )
            )
        return all_polys, source_count, source_seconds, reproject_seconds

    def _build_open_spaces(
        self,
        all_polys: list[tuple[str, str, dict[str, str], BaseGeometry]],
        d: osdef.OpenSpaceDefinition,
    ) -> list[_OS]:
        """Legacy ``open_space`` table: included polygons with the excluded
        mask subtracted; empties dropped. Geometry already in the metric CRS."""
        exclusion_geoms = [g for _, _, t, g in all_polys if _is_excluded(t, d)]
        mask = shapely.ops.unary_union(exclusion_geoms) if exclusion_geoms else None
        if mask is not None and not mask.is_valid:
            mask = shapely.make_valid(mask)

        included = [row for row in all_polys if _is_included(row[2], d)]
        results: list[BaseGeometry | None] = [row[3] for row in included]
        if mask is not None and included:
            # Subtracting one city-wide MultiPolygon makes GEOS compare every
            # candidate with thousands of irrelevant components.  Decompose the
            # exact mask, bulk-query its STRtree, and difference each candidate
            # only against components whose envelopes intersect it.
            mask_parts = _polygon_parts(mask)
            if mask_parts:
                candidates = np.asarray([row[3] for row in included], dtype=object)
                pairs = STRtree(mask_parts).query(candidates)
                relevant: dict[int, list[BaseGeometry]] = {}
                for candidate_idx, mask_idx in zip(pairs[0], pairs[1], strict=True):
                    relevant.setdefault(int(candidate_idx), []).append(
                        mask_parts[int(mask_idx)]
                    )
                for candidate_idx, parts in relevant.items():
                    local_mask = (
                        parts[0] if len(parts) == 1 else shapely.ops.unary_union(parts)
                    )
                    results[candidate_idx] = _polygonal_or_none(
                        included[candidate_idx][3].difference(local_mask)
                    )

        spaces: list[_OS] = []
        for (etype, eid, tags, _geom), g in zip(included, results, strict=True):
            if g is None or g.is_empty:
                continue
            spaces.append(
                _OS(
                    element_type=etype,
                    element_id=eid,
                    tags=tags,
                    geom=g,
                    idx=len(spaces),
                )
            )
        return spaces

    def _read_osm_polygons(
        self, *, parquet_path: Path, aoi_polygon: BaseGeometry
    ) -> Iterable[tuple[str, str, dict[str, str], BaseGeometry]]:
        """Stream POLYGON / MULTIPOLYGON OSM features (EPSG:4326) from the
        QuackOSM Standardized parquet, AOI-clipped, via ``iter_osm_rows``."""
        rows = iter_osm_rows(
            parquet_path,
            aoi_polygon.wkb_hex.upper(),
            select_sql="""tags,
            ST_AsWKB(geometry) AS geom_wkb""",
            extra_where=(
                "AND ST_GeometryType(geometry) IN ('POLYGON', 'MULTIPOLYGON') "
                f"AND ({_tag_prefilter_sql(_DEFINITION)})"
            ),
        )
        for element_type, element_id, tags_map, geom_wkb in rows:
            geom = shapely.from_wkb(bytes(geom_wkb))
            # Real OSM has self-intersecting rings; heal them up front (no-op
            # when valid) so the downstream union/difference/intersection/
            # covered_by overlays can't raise GEOSException and abort the run.
            if not geom.is_valid:
                geom = shapely.make_valid(geom)
            yield (
                element_type,
                element_id,
                dict(tags_map) if tags_map else {},
                geom,
            )


def all_areas_of_open_space(
    parquet_path: Path, aoi_4326: BaseGeometry, metric_crs: str
) -> list[BaseGeometry]:
    """Every polygon of every Area of Open Space, public or not, in ``metric_crs``:
    the surface legacy's origins are kept out of (``_07``: ``DELETE ... USING
    open_space_areas ... ST_Intersects``).

    ``derive`` emits the public areas only, and stores them in EPSG:4326. A point
    sitting exactly on a park's corner (a street node that is also an OSM vertex of
    the park) is on the polygon only if the polygon is projected the way the node
    was, and a round trip through 4326 moves it by about a millimetre; so a consumer
    that needs legacy's answer builds the surface here, from the OSM data."""
    loader = OpenSpaceLoader()
    all_polys, *_ = loader._read_metric_polygons(  # noqa: SLF001
        parquet_path, aoi_4326, metric_crs
    )
    spaces = loader._build_open_spaces(all_polys, _DEFINITION)  # noqa: SLF001
    _flag_morphology(spaces, _DEFINITION)
    _flag_acceptable_linear(spaces, _DEFINITION)
    _flag_within_public(spaces)
    return [s.geom for s in spaces if _in_legacy_aos(s)]


def _sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _tag_value(key: str) -> str:
    return f"map_extract_value(tags, {_sql_string(key)})"


def _tag_in(key: str, values: Iterable[str]) -> str:
    members = ", ".join(_sql_string(value) for value in sorted(values))
    return f"{_tag_value(key)} IN ({members})"


def _tag_prefilter_sql(d: osdef.OpenSpaceDefinition) -> str:
    """Static SQL predicate for every tag that can enter either legacy pool."""
    clauses = [
        *(_tag_value(key) + " IS NOT NULL" for key in d.include_present_keys),
        _tag_in("place", d.include_place),
        _tag_in("highway", d.include_highway),
        _tag_in("landuse", d.landuse),
        _tag_in("boundary", d.boundary),
        *(_tag_value(key) + " IS NOT NULL" for key in d.exclude_present_keys),
        _tag_in("access", d.exclude_access),
        _tag_in("landuse", d.exclude_landuse),
    ]
    return " OR ".join(f"({clause})" for clause in clauses)


def _polygon_parts(geometry: BaseGeometry) -> list[BaseGeometry]:
    """Flatten a valid mask to polygon components without changing its area."""
    if geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [geometry]
    parts: list[BaseGeometry] = []
    for part in getattr(geometry, "geoms", ()):  # MultiPolygon/collection
        parts.extend(_polygon_parts(part))
    return parts


__all__ = [
    "OpenSpaceExpectations",
    "OpenSpaceLoader",
    "OpenSpaceLoaderParams",
]
