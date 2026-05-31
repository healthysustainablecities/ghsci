"""``PoiLoader`` — derived loader that turns OsmLoader's Standardized
GeoParquet into curated POI features (M8 slice 3).

Per ``docs/architecture/M8_PLAN.md`` "Two-layer POI taxonomy" +
slice 3 spec: Layer 1 is the vendored ``openstreetmap/id-tagging-
schema`` preset library (``data/taxonomies/id_presets/<release>/``,
optional, used only when YAML rules reference ``select_preset``);
Layer 2 is the WHO Healthy Cities destination overlay
(``data/who_destinations.yaml``), with operator-supplied additional
overlays merged on top via ``params.layer2_overlay_path``.

**Design choices** (per the industry-research validation that
landed in the slice-3 plan refinements):

* Declarative-only rule grammar — every category's tag predicate is
  a Pydantic-validated ``MatchExpression`` tree (and/or/not/in/
  is-not-null/matches). NO Lua / Python scripting hooks; this is
  what gives reproducibility + audit-diffability across cities.
* Per-category dedup via ``dedup_distance_m`` + ``prefer``
  (``polygon | node | either``). Mirrors OpenPOIService /
  OpenMapTiles "node + containing way of the same kind → keep one"
  pattern. The dedup distance uses a lightweight haversine
  approximation in lat/lon — sufficient for the urban-block scale
  (≤30 m typical) where the dedup matters; a strict metric-CRS
  reproject is a v1.x optimization.
* Per-POI ``quality_flags`` recorded in ``attributes_json`` (
  ``has_name``, ``has_address``, ``source_element_type``,
  ``name_languages``). Operators can downweight low-confidence
  POIs in indicator computation without re-deriving.
* Multi-language name handling: ``name:<lang>`` tags are flattened
  into ``attributes_json["name_languages"]`` (a dict). The primary
  ``name`` lands on ``FeatureWrite.name`` directly.
* Address flattening: ``addr:*`` tags → ``attributes_json["addr"]``
  dict.

Pure-Python evaluation of MatchExpressions (rather than translating
to SQL) is intentional: city-scale POI extracts are <100k features
in practice, the evaluator is dict-lookup-bound (sub-second), and
the resulting test suite needs no DuckDB at all for the
categorization logic. The SQL translation on
``MatchExpression.to_sql_clause`` is reserved for v1.x where
NetworkLoader / OpenSpaceLoader push category predicates into the
DuckDB scan to avoid materialization.

Upstreams: ``["region", "osm"]``. ``upstreams["osm"]`` carries the
OsmLoader ``LoaderRunResult.standardized_asset`` (the GeoParquet
path); ``upstreams["region"]`` provides the AOI polygon used to
clip non-intersecting POIs (defense-in-depth on top of OsmLoader's
own AOI clip — re-uses M7's "every loader carries its own AOI
gate" pattern).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry
import shapely.wkb
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.taxonomies.id_presets import PresetRegistry, load_preset_registry
from ghsci.loaders.taxonomies.match_expression import (
    MatchExpression,
    SelectPreset,
)
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

# Packaged Layer 2 default — relative to this file's package.
_DEFAULT_WHO_YAML = (
    Path(__file__).resolve().parent.parent / "data" / "who_destinations.yaml"
)


# ---------------------------------------------------------------------
# Layer 2 schema — Pydantic models for the YAML overlay.
# ---------------------------------------------------------------------


class _CategorySpec(BaseModel):
    """One destination category as authored in YAML."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    rule: MatchExpression
    dedup_distance_m: float = 25.0
    prefer: str = "either"

    @field_validator("prefer")
    @classmethod
    def _valid_prefer(cls, value: str) -> str:
        if value not in ("polygon", "node", "either"):
            raise ValueError(
                f"prefer must be one of 'polygon' | 'node' | 'either'; got {value!r}"
            )
        return value


class _DestinationsConfig(BaseModel):
    """Top-level Layer 2 file shape."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str
    categories: list[_CategorySpec] = Field(min_length=1)


# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class PoiLoaderParams(BaseModel):
    """Validated input for ``PoiLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for the ``poi`` feature_type."""

    region_record_ref: str = "project_region"
    """Source-record-ref of the upstream region feature used as the AOI
    clip. Same convention as ``GridLoader.region_record_ref``."""

    who_destinations_path: str | None = None
    """Override the packaged Layer 2 YAML. Operators almost never set
    this — it's there for tests + the rare project that needs an
    entirely custom destination set rather than additive overlay."""

    layer2_overlay_path: str | None = None
    """Path to an operator overlay YAML appended to the base Layer 2
    categories. Operators add city-specific destinations here without
    mutating the packaged file. Same schema as the packaged YAML."""

    id_presets_dir: str | None = None
    """Path to a vendored ``openstreetmap/id-tagging-schema`` release
    directory (containing ``presets_version.txt`` + ``presets/``).
    Required ONLY if any rule references ``select_preset``; otherwise
    leave ``None``. v1 ships no vendored release by default — Layer 1
    is opt-in for projects that prefer the OSM-native preset library."""

    source_record_ref_prefix: str = "poi"
    """Prefix for synthesized ``source_record_ref`` values. The OSM
    element type + element id are appended (``poi_node_12345``,
    ``poi_way_67890``)."""


class PoiExpectations(ExpectationSet):
    """Validation suite for ``PoiLoader``.

    ``expected_min_features`` defaults to ``0`` because real apply
    runs against tiny test AOIs may produce zero matches — slice 3
    runs against synthetic fixtures, slice 8+ end-to-end runs against
    real cities will tighten this via project config."""

    expected_min_features: int = 0


# ---------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance in metres between two lon/lat points.

    Sufficient for the urban-block-scale dedup PoiLoader does (≤30 m
    typical). Strict metric-CRS reproject is a v1.x optimization
    when categories with ``dedup_distance_m > 100`` show up — at that
    scale haversine starts disagreeing with planar metric distance
    by >1 % at high latitudes."""
    r = 6_371_008.8  # WGS-84 mean radius
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return float(2 * r * math.asin(math.sqrt(a)))


def _load_destinations(
    *,
    base_path: Path,
    overlay_path: Path | None,
    preset_registry: PresetRegistry | None,
) -> list[_CategorySpec]:
    """Load Layer 2 (base + optional operator overlay) into a flat
    category list. Overlay categories with the same ``id`` as a base
    category REPLACE the base entry (operator-overlay wins, mirroring
    the OpenPOIService ``categories_docker.yml`` pattern). New ids
    in the overlay extend the list."""
    base_text = base_path.read_text(encoding="utf-8")
    base = _DestinationsConfig.model_validate(yaml.safe_load(base_text))

    by_id: dict[str, _CategorySpec] = {c.id: c for c in base.categories}

    if overlay_path is not None:
        overlay_text = overlay_path.read_text(encoding="utf-8")
        overlay = _DestinationsConfig.model_validate(yaml.safe_load(overlay_text))
        for cat in overlay.categories:
            by_id[cat.id] = cat

    # Resolve any ``select_preset`` nodes against the vendored Layer 1.
    resolved: list[_CategorySpec] = []
    for cat in by_id.values():
        if _contains_select_preset(cat.rule):
            if preset_registry is None:
                raise ValueError(
                    f"PoiLoader: category {cat.id!r} uses select_preset but "
                    "no id_presets_dir was provided in PoiLoaderParams. "
                    "Vendor an openstreetmap/id-tagging-schema release "
                    "and set params.id_presets_dir, or rewrite the rule "
                    "to inline tag predicates."
                )
            new_rule = preset_registry.resolve(cat.rule)
            resolved.append(cat.model_copy(update={"rule": new_rule}))
        else:
            resolved.append(cat)
    return resolved


def _contains_select_preset(expr: Any) -> bool:
    """True iff the expression tree references any SelectPreset node."""
    if isinstance(expr, SelectPreset):
        return True
    if hasattr(expr, "clauses"):
        return any(_contains_select_preset(c) for c in expr.clauses)
    if hasattr(expr, "clause"):
        return _contains_select_preset(expr.clause)
    return False


# ---------------------------------------------------------------------
# Pure-Python categorization core (testable without DuckDB).
# ---------------------------------------------------------------------


class OsmRecord(BaseModel):
    """One OSM object materialized from QuackOSM's GeoParquet.

    The PoiLoader DuckDB read step lifts each row into one of these
    so the categorization core is pure-Python and trivially testable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    element_type: str  # "node" | "way" | "relation"
    element_id: str
    tags: dict[str, str]
    geometry_wkb_hex: str
    centroid_lon: float
    centroid_lat: float


def _classify(
    records: Iterable[OsmRecord], categories: list[_CategorySpec]
) -> list[tuple[_CategorySpec, OsmRecord]]:
    """Walk records × categories; return matched (category, record)
    pairs. A single OSM object may appear under multiple categories
    (e.g. a supermarket that also tags ``amenity=marketplace``)."""
    matches: list[tuple[_CategorySpec, OsmRecord]] = []
    for record in records:
        for cat in categories:
            if cat.rule.matches(record.tags):
                matches.append((cat, record))
    return matches


def _dedup_within_category(
    pairs: list[tuple[_CategorySpec, OsmRecord]],
) -> list[tuple[_CategorySpec, OsmRecord]]:
    """Per-category dedup honoring ``prefer`` + ``dedup_distance_m``.

    Algorithm: group by category id; sort each group by
    ``prefer``-priority (winners first); for each candidate, drop any
    later candidate within ``dedup_distance_m`` haversine metres.
    O(n²) per category but n is in the low thousands for real cities."""
    by_cat: dict[str, list[tuple[_CategorySpec, OsmRecord]]] = {}
    for cat, rec in pairs:
        by_cat.setdefault(cat.id, []).append((cat, rec))

    kept: list[tuple[_CategorySpec, OsmRecord]] = []
    for group in by_cat.values():
        cat = group[0][0]
        ordered = sorted(group, key=lambda gr: _prefer_priority(gr[1], cat.prefer))
        local_kept: list[tuple[_CategorySpec, OsmRecord]] = []
        for candidate in ordered:
            cand_rec = candidate[1]
            duplicate = False
            for held in local_kept:
                held_rec = held[1]
                if (
                    _haversine_m(
                        cand_rec.centroid_lon,
                        cand_rec.centroid_lat,
                        held_rec.centroid_lon,
                        held_rec.centroid_lat,
                    )
                    <= cat.dedup_distance_m
                ):
                    duplicate = True
                    break
            if not duplicate:
                local_kept.append(candidate)
        kept.extend(local_kept)
    return kept


def _prefer_priority(record: OsmRecord, prefer: str) -> int:
    """Lower number = higher priority (kept). ``either`` is a tie."""
    is_polygon = record.element_type in ("way", "relation")
    if prefer == "polygon":
        return 0 if is_polygon else 1
    if prefer == "node":
        return 0 if record.element_type == "node" else 1
    return 0  # either


def _build_attributes(
    record: OsmRecord, category: _CategorySpec
) -> tuple[str | None, dict[str, Any]]:
    """Extract the canonical name + per-POI attributes_json.

    Returns ``(name, attributes_json)``. ``name`` is the value of the
    ``name`` tag (``None`` when missing); attributes carry the
    category id, multilingual names (``name:<lang>``), flattened
    address (``addr:*``), and the quality_flags."""
    name = record.tags.get("name")
    name_languages = {
        k[len("name:") :]: v for k, v in record.tags.items() if k.startswith("name:")
    }
    addr = {
        k[len("addr:") :]: v for k, v in record.tags.items() if k.startswith("addr:")
    }
    has_address = any(
        k in record.tags
        for k in ("addr:housenumber", "addr:street", "addr:full", "addr:place")
    )
    quality_flags = {
        "has_name": name is not None,
        "has_address": has_address,
        "source_element_type": record.element_type,
        "name_language_count": len(name_languages),
    }
    attributes = {
        "category_id": category.id,
        "category_label": category.label,
        "osm_element_type": record.element_type,
        "osm_element_id": record.element_id,
        "name_languages": name_languages,
        "addr": addr,
        "quality_flags": quality_flags,
    }
    return name, attributes


# ---------------------------------------------------------------------
# Loader.
# ---------------------------------------------------------------------


@source_loader(
    provider="derived",
    integration_role="poi",
    upstream_loaders=["region", "osm"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["poi"],
    parameters=PoiLoaderParams,
    expectation_set=PoiExpectations,
)
class PoiLoader:
    """Derives Curated POI features from OsmLoader's Standardized
    GeoParquet under the WHO destinations Layer 2 taxonomy."""

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Content fingerprint of the operator-supplied taxonomy files.

        The primary input (OSM features) arrives via the ``osm`` upstream,
        whose ingestion_run_id the runner already folds into the
        idempotency key. The params-supplied files this loader reads —
        ``who_destinations_path``, ``layer2_overlay_path`` and every file
        under ``id_presets_dir`` — are NOT covered by upstream lineage, so
        a change to one at the same path must move the fingerprint (runner
        contract). When none are set the loader uses packaged, immutable
        taxonomies (tracked by code_version); return a stable constant so
        the key is deterministic and never ``None``.
        """
        import hashlib

        from ghsci.loaders._fingerprint import sha256_files

        paths: list[str] = []
        for key in ("who_destinations_path", "layer2_overlay_path"):
            value = params.get(key)
            if value:
                paths.append(value)
        presets_dir = params.get("id_presets_dir")
        if presets_dir:
            paths.extend(
                str(f) for f in sorted(Path(presets_dir).rglob("*")) if f.is_file()
            )
        if paths:
            return sha256_files(paths, error_prefix="PoiLoader.source_fingerprint")
        return hashlib.sha256(b"PoiLoader:packaged-defaults").hexdigest()

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = PoiLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        if osm_result.standardized_asset is None:
            raise ValueError(
                "PoiLoader: upstream 'osm' loader did not propagate a "
                "standardized_asset. Check that OsmLoader's "
                "standardize step ran (it should always — file a bug "
                "if you see this)."
            )
        osm_parquet = Path(osm_result.standardized_asset.path)

        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = self._region_polygon(region_result, params.region_record_ref)

        # Load Layer 2 (base + overlay) and the optional Layer 1
        # registry. PresetRegistry is needed only when any rule
        # references ``select_preset``.
        base_yaml = (
            Path(params.who_destinations_path)
            if params.who_destinations_path is not None
            else _DEFAULT_WHO_YAML
        )
        overlay_yaml = (
            Path(params.layer2_overlay_path)
            if params.layer2_overlay_path is not None
            else None
        )
        preset_registry: PresetRegistry | None = None
        if params.id_presets_dir is not None:
            preset_registry = load_preset_registry(Path(params.id_presets_dir))
        categories = _load_destinations(
            base_path=base_yaml,
            overlay_path=overlay_yaml,
            preset_registry=preset_registry,
        )

        records = list(
            self._read_osm_parquet(
                parquet_path=osm_parquet,
                aoi_polygon=region_polygon,
                rule_keys=_collect_rule_keys(categories),
            )
        )

        matches = _classify(records, categories)
        deduped = _dedup_within_category(matches)

        features: list[FeatureWrite] = []
        for category, record in deduped:
            source_record_ref = (
                f"{params.source_record_ref_prefix}_"
                f"{record.element_type}_{record.element_id}_{category.id}"
            )
            # Deterministic ID (Codex M6 review #28 pattern):
            # uuid5 over feature_type|source|record_ref so re-applies
            # produce identical ids and no churn on identical content.
            feature_id = FeatureId(
                uuid5(
                    NAMESPACE_DNS,
                    f"ghsci.feature|{feature_type_id}|"
                    f"{ctx.source_id}|{source_record_ref}",
                )
            )
            name, attributes = _build_attributes(record, category)
            features.append(
                FeatureWrite(
                    id=feature_id,
                    feature_type_id=feature_type_id,
                    type_slug="poi",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=record.geometry_wkb_hex,
                    name=name,
                    source_record_ref=source_record_ref,
                    attributes_json=attributes,
                    valid_from=ctx.started_at,
                )
            )

        return CuratedWriteBatch(features=features)

    def _region_polygon(self, region_result: LoaderRunResult, record_ref: str) -> Any:
        """Load the AOI polygon from upstream RegionLoader. Strict
        match on ``source_record_ref`` (same posture as GridLoader)."""
        feats = region_result.applied.get("features", [])
        for feat in feats:
            if feat.source_record_ref == record_ref:
                return shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        raise ValueError(
            f"PoiLoader: region feature {record_ref!r} not found in "
            f"upstream 'region' loader's results "
            f"(saw {[f.source_record_ref for f in feats]!r})."
        )

    def _read_osm_parquet(
        self,
        *,
        parquet_path: Path,
        aoi_polygon: Any,
        rule_keys: set[str],
    ) -> Iterable[OsmRecord]:
        """Stream OSM objects from the QuackOSM Standardized
        GeoParquet into ``OsmRecord`` instances.

        Uses DuckDB-spatial (per the v1 storage constraint: no
        application code touches PBF/parquet directly except via the
        DuckDB scan). Pre-filters rows in SQL to those whose ``tags``
        carry at least one key referenced by any active rule —
        bounds the materialization to "potentially classifiable"
        objects regardless of how broad QuackOSM's tag retention was.

        DuckDB-spatial reads QuackOSM's standardized parquet via the
        ``parquet`` reader; the ``geometry`` column is WKB-encoded.
        Goes through ``ghsci.storage.duckdb.spatial_session`` rather
        than importing ``duckdb`` directly per the
        03_STORAGE_ABSTRACTION.md rule (single audit point for the
        spatial bootstrap)."""
        from ghsci.storage.duckdb.spatial_session import spatial_session

        # Build a `tags` ANY-key filter so SQL prunes obviously-
        # irrelevant rows (e.g. a generic building polygon with no
        # shop/amenity tag). Conservative — relies on `element_at`
        # which returns NULL when the key is absent.
        if rule_keys:
            key_clause = " OR ".join(
                "element_at(tags, ?) IS NOT NULL" for _ in rule_keys
            )
            binds: list[Any] = list(rule_keys)
        else:
            key_clause = "TRUE"
            binds = []

        # Geometry contract:
        # - The POI feature_type is registered as ``geometry_family=
        #   "point"`` (POIs are addresses on the map, not extents).
        #   We MUST emit point WKB regardless of whether the source
        #   OSM object is a node or a way/relation polygon.
        # - For non-point sources, the representative point is
        #   ``ST_PointOnSurface(ST_Intersection(geometry, aoi))`` —
        #   NOT just ``ST_PointOnSurface(geometry)``. The clipped
        #   intersection guarantees the point lies inside the AOI
        #   even for boundary-crossing polygons (e.g. a supermarket
        #   straddling the project edge whose centroid is outside).
        #   Without the clip, round-1's "keep boundary-crossing
        #   polygons" fix would silently emit POIs at points outside
        #   the project region. (Codex slice-3 review round 2 #1.)
        # - For point sources, the WHERE-clause ``ST_Intersects``
        #   already guarantees the point is inside the AOI, so the
        #   ``CASE`` passes the geometry through unchanged.
        # - ``lon`` / ``lat`` are derived from the SAME representative
        #   point so dedup distance and emitted geometry stay
        #   consistent.
        aoi_wkb_hex = aoi_polygon.wkb_hex.upper()

        sql = f"""
            SELECT
                feature_id,
                tags,
                ST_AsHEXWKB(point_geom) AS point_hex,
                ST_X(point_geom) AS lon,
                ST_Y(point_geom) AS lat
            FROM (
                SELECT
                    feature_id,
                    tags,
                    CASE
                        WHEN ST_GeometryType(geometry) = 'POINT'
                            THEN geometry
                        ELSE ST_PointOnSurface(
                            ST_Intersection(geometry, ST_GeomFromHEXWKB(?))
                        )
                    END AS point_geom
                FROM read_parquet(?)
                WHERE
                    tags IS NOT NULL
                    AND ({key_clause})
                    AND ST_Intersects(geometry, ST_GeomFromHEXWKB(?))
            ) sub
        """
        all_binds = [aoi_wkb_hex, str(parquet_path), *binds, aoi_wkb_hex]

        with spatial_session() as con:
            cursor = con.execute(sql, all_binds)
            for row in cursor.fetchall():
                feature_id, tags_map, point_hex, lon, lat = row
                # QuackOSM's `feature_id` is composite like
                # "node/12345" or "way/67890"; split on "/".
                element_type, _, element_id = str(feature_id).partition("/")
                if not element_type or not element_id:
                    # Defensive: row without the canonical OSM id
                    # shape — skip rather than emit a malformed POI.
                    continue
                yield OsmRecord(
                    element_type=element_type,
                    element_id=element_id,
                    tags=dict(tags_map) if tags_map else {},
                    geometry_wkb_hex=str(point_hex).upper(),
                    centroid_lon=float(lon),
                    centroid_lat=float(lat),
                )


def _collect_rule_keys(categories: list[_CategorySpec]) -> set[str]:
    """Walk every rule and collect the OSM tag keys it references.
    Used for the SQL pre-filter — drops parquet rows whose ``tags``
    map carries none of the keys any rule cares about."""
    keys: set[str] = set()
    for cat in categories:
        _walk_keys(cat.rule, keys)
    return keys


def _walk_keys(expr: Any, sink: set[str]) -> None:
    if hasattr(expr, "key"):
        sink.add(expr.key)
    if hasattr(expr, "clauses"):
        for c in expr.clauses:
            _walk_keys(c, sink)
    if hasattr(expr, "clause"):
        _walk_keys(expr.clause, sink)


__all__ = [
    "OsmRecord",
    "PoiExpectations",
    "PoiLoader",
    "PoiLoaderParams",
]
