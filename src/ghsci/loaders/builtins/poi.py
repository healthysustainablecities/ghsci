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

MatchExpressions are compiled to parameterized DuckDB predicates for
source pushdown, then evaluated again by the pure-Python grammar as the
authoritative categorization rule. This two-gate design prevents broad
OSM extracts from materializing impossible candidates without coupling
scientific taxonomy semantics to a database implementation; tests prove exact
pushdown for compatible operators and no false-negative pruning for conservative
fallbacks such as Python regular expressions.

Upstreams: ``["region", "osm"]``. ``upstreams["osm"]`` carries the
OsmLoader ``LoaderRunResult.standardized_asset`` (the GeoParquet
path); ``upstreams["region"]`` provides the AOI polygon used to
clip non-intersecting POIs (defense-in-depth on top of OsmLoader's
own AOI clip — re-uses M7's "every loader carries its own AOI
gate" pattern).
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._osm_parquet import iter_osm_rows
from ghsci.loaders.builtins._poi_conflation import (
    ConflationResult,
    MergeRecord,
    conflate,
)
from ghsci.loaders.builtins._yaml_merge import merge_by_id
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.taxonomies.id_presets import PresetRegistry, load_preset_registry
from ghsci.loaders.taxonomies.match_expression import (
    And,
    MatchExpression,
    Not,
    Or,
    SelectPreset,
    TagEq,
    TagIn,
    TagMatches,
    TagNotIn,
    TagNotPresent,
    TagPresent,
)
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

#: OSM keys legacy GHSCI's osm2pgsql import leaves empty. osm2pgsql fills only the
#: columns of its default style (the rest stay in the ``tags`` hstore); legacy's
#: ``_02`` then ADDS a column for every key of its open-space definition, ``supermarket``
#: among them, which nothing ever fills, so a destination rule on it (``supermarket
#: IS NOT NULL``) never matches. Every other key of the destination definitions is a
#: style column.
_LEGACY_UNIMPORTED_KEYS = frozenset({"supermarket"})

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
    dedup_distance_m: float = Field(default=25.0, ge=0.0)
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
    clip. Same convention as ``RasterGridLoader.region_record_ref``."""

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

    osm_model: Literal["ghsci", "legacy"] = Field(
        default="ghsci",
        # Left out of every dump while it is the default, so the stored parameters and
        # the fingerprint (inputs of the ingestion key) of every project that does not
        # ask for it stay byte-identical.
        exclude_if=lambda value: value == "ghsci",
    )
    """How a destination is made from an OSM element. ``"ghsci"``: a node as it is;
    a way or relation as a point on its surface clipped to the study area, one per
    element, whatever its geometry (lines included). ``"legacy"``: as legacy GHSCI's
    osm2pgsql import presents OSM to ``_05``: only nodes and areas (lines are not
    read); an area is split into its outer rings, one destination per ring, each at the
    CENTROID of the whole ring in the project's metric CRS (``ST_Centroid`` on the
    projected geometry, never clipped to the study area); and a ``supermarket`` tag
    is never seen (osm2pgsql does not import it; legacy adds its column empty). The
    resolver sets it from ``destination_osm_model`` of the methodology."""

    metric_crs: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    """The projected CRS the ``legacy`` model takes centroids in (the project's
    ``metric_crs``). ``None``: the local UTM zone, picked from the study area, as the
    network and the open space do. Ignored by the ``ghsci`` model."""

    conflation: Literal["evidence", "none"] = "evidence"
    """Duplicate-handling strategy. ``evidence`` (default) merges only
    provable same-venue twins (see ``_poi_conflation`` — containment +
    name/identity evidence + PTv2 stop pairs; OSM conflation doctrine,
    default keep). ``none`` emits every matched OSM element raw
    (legacy-v0-equivalent counting; also the parity-comparison mode).
    The strategy is a single seam in ``derive`` — swapping or removing
    it never touches the rest of the pipeline."""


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

    categories = list(base.categories)
    if overlay_path is not None:
        overlay_text = overlay_path.read_text(encoding="utf-8")
        overlay = _DestinationsConfig.model_validate(yaml.safe_load(overlay_text))
        categories = merge_by_id(base.categories, overlay.categories)

    # Resolve any ``select_preset`` nodes against the vendored Layer 1.
    resolved: list[_CategorySpec] = []
    for cat in categories:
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
    part: int | None = None
    """Which outer ring of a multi-part area this record is (the ``legacy`` model
    makes one destination per ring); ``None`` for a node or a single-ring area."""
    raw_geometry_wkb_hex: str | None = None
    """The ORIGINAL source geometry (node point / way/relation polygon),
    as opposed to ``geometry_wkb_hex`` which is the emitted representative
    point. The evidence-based conflation's containment rule (node inside
    polygon = same venue candidate) needs the real polygon — a
    representative-point distance test must never stand in for containment
    (that is exactly the discredited blind-radius rule)."""


def classification_counts(
    records: list[OsmRecord],
    matches: list[tuple[_CategorySpec, OsmRecord]],
    kept: list[tuple[_CategorySpec, OsmRecord]],
) -> dict[str, Any]:
    """Per-category acceptance plus the two rejection channels.

    ``matched_by_category`` / ``kept_by_category`` count classifier matches and
    post-conflation survivors per category id; ``conflation_dropped`` is their
    difference; ``unmatched_candidates`` is how many prefiltered source records
    matched no category at all (the SQL prefilter is deliberately wider than
    the Python rules, so this is the honest measure of what the taxonomy
    rejected)."""
    matched: dict[str, int] = {}
    for cat, _rec in matches:
        matched[cat.id] = matched.get(cat.id, 0) + 1
    kept_counts: dict[str, int] = {}
    for cat, _rec in kept:
        kept_counts[cat.id] = kept_counts.get(cat.id, 0) + 1
    matched_refs = {(rec.element_type, rec.element_id) for _cat, rec in matches}
    unmatched = sum(
        1 for rec in records if (rec.element_type, rec.element_id) not in matched_refs
    )
    return {
        "matched_by_category": dict(sorted(matched.items())),
        "kept_by_category": dict(sorted(kept_counts.items())),
        "conflation_dropped": len(matches) - len(kept),
        "unmatched_candidates": unmatched,
    }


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


def _pt_category_ids(categories: list[_CategorySpec]) -> frozenset[str]:
    """Categories whose rules reference public-transport keys — the
    conflation module applies the PTv2 stop-pair rules to these instead of
    the shop rules."""
    pt_ids: set[str] = set()
    for cat in categories:
        keys: set[str] = set()
        _walk_keys(cat.rule, keys)
        if keys & {"public_transport", "railway"}:
            pt_ids.add(cat.id)
    return frozenset(pt_ids)


def _union_absorbed_attributes(
    record: OsmRecord,
    merges: list[MergeRecord],
    records_by_ref: dict[tuple[str, str], OsmRecord],
) -> dict[str, str]:
    """Attribute union: fill survivor gaps (name, addr:*, opening_hours,
    wheelchair) from absorbed twins — the merged representation should be
    at least as informative as its best source (Codex method review #10)."""
    unioned = dict(record.tags)
    fill_keys = ("name", "opening_hours", "wheelchair")
    for merge in merges:
        absorbed = records_by_ref.get((merge.element_type, merge.element_id))
        if absorbed is None:
            continue
        for key, value in absorbed.tags.items():
            if key in fill_keys or key.startswith(("addr:", "name:")):
                unioned.setdefault(key, value)
    return unioned


def _build_attributes(
    record: OsmRecord,
    category: _CategorySpec,
    *,
    merges: list[MergeRecord] | None = None,
    possible_duplicate_refs: list[str] | None = None,
    records_by_ref: dict[tuple[str, str], OsmRecord] | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Extract the canonical name + per-POI attributes_json.

    Returns ``(name, attributes_json)``. ``name`` is the value of the
    ``name`` tag (``None`` when missing); attributes carry the
    category id, multilingual names (``name:<lang>``), flattened
    address (``addr:*``), the quality_flags, and — when conflation merged
    twins into this survivor — the audit provenance (merged refs + rule
    ids) plus attribute union from the absorbed records."""
    if merges and records_by_ref is not None:
        tags = _union_absorbed_attributes(record, merges, records_by_ref)
        record = record.model_copy(update={"tags": tags})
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
    if merges:
        quality_flags["merged_duplicates_count"] = len(merges)
        attributes["merged_duplicate_refs"] = [
            f"{m.element_type}/{m.element_id}" for m in merges
        ]
        attributes["merge_rule_ids"] = sorted({m.rule_id for m in merges})
    if possible_duplicate_refs:
        attributes["possible_duplicate_refs"] = list(possible_duplicate_refs)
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
        from ghsci.loaders._fingerprint import sha256_files_or_constant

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
        return sha256_files_or_constant(
            paths,
            fallback_material=b"PoiLoader:packaged-defaults",
            error_prefix="PoiLoader.source_fingerprint",
        )

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        stage_started = time.perf_counter()
        stages: dict[str, float] = {}

        def mark(stage: str) -> None:
            nonlocal stage_started
            now = time.perf_counter()
            stages[stage] = round(now - stage_started, 6)
            stage_started = now

        params = PoiLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        osm_result: LoaderRunResult = upstreams["osm"]
        osm_parquet = _upstreams.require_osm_asset(
            osm_result, kind="standardized", loader_name="PoiLoader"
        )

        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="PoiLoader"
        )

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
        mark("taxonomy_load")

        records = list(
            self._read_osm_parquet(
                parquet_path=osm_parquet,
                aoi_polygon=region_polygon,
                categories=categories,
                legacy_crs=(
                    resolve_metric_crs(region_polygon, params.metric_crs)
                    if params.osm_model == "legacy"
                    else None
                ),
            )
        )
        mark("source_scan_decode")

        matches = _classify(records, categories)
        mark("classify")
        # THE conflation seam (see PoiLoaderParams.conflation): one call,
        # one gate — the strategy is removable/replaceable without touching
        # anything else in this pipeline.
        conflation: ConflationResult | None = None
        if params.conflation == "evidence":
            result = conflate(matches, pt_category_ids=_pt_category_ids(categories))
            conflation = result
            deduped = result.kept
        else:
            deduped = matches
        mark("conflate")
        records_by_ref = {(r.element_type, r.element_id): r for r in records}

        features: list[FeatureWrite] = []
        for category, record in deduped:
            source_record_ref = (
                f"{params.source_record_ref_prefix}_"
                f"{record.element_type}_{record.element_id}_{category.id}"
                + ("" if record.part is None else f"_part{record.part}")
            )
            # Deterministic ID (Codex M6 review #28 pattern):
            # uuid5 over feature_type|source|record_ref so re-applies
            # produce identical ids and no churn on identical content.
            feature_id = feature_id_for(
                feature_type_id, ctx.source_id, source_record_ref
            )
            ref = (record.element_type, record.element_id)
            name, attributes = _build_attributes(
                record,
                category,
                merges=(conflation.merged.get(ref) if conflation else None),
                possible_duplicate_refs=(
                    conflation.possible_duplicates.get(ref) if conflation else None
                ),
                records_by_ref=records_by_ref,
            )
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
        mark("encode")

        return CuratedWriteBatch(
            features=features,
            details_json={
                "performance": {
                    "pipeline": "poi_vectorized_v2",
                    "stages_seconds": stages,
                    "counts": {
                        "source_candidates": len(records),
                        "category_matches": len(matches),
                        "features": len(features),
                    },
                },
                # Completeness by category: what the classifier accepted, what
                # conflation then dropped, and how many candidates matched
                # nothing — the review's rejection/completeness statistics.
                "classification": classification_counts(records, matches, deduped),
            },
        )

    def _read_osm_parquet(
        self,
        *,
        parquet_path: Path,
        aoi_polygon: Any,
        categories: list[_CategorySpec],
        legacy_crs: str | None = None,
    ) -> Iterable[OsmRecord]:
        """Stream OSM objects from the QuackOSM Standardized
        GeoParquet into ``OsmRecord`` instances.

        Uses DuckDB-spatial (per the v1 storage constraint: no
        application code touches PBF/parquet directly except via the
        DuckDB scan). Compiles the resolved taxonomy to a parameterized
        SQL candidate predicate before geometry decode. Operators with
        identical DuckDB/Python semantics are exact; regex expressions
        use a conservative key-presence fallback so the authoritative
        Python classifier cannot lose a match.

        DuckDB-spatial reads QuackOSM's standardized parquet via the
        ``parquet`` reader; the ``geometry`` column is WKB-encoded.
        The shared ``iter_osm_rows`` scaffolding goes through
        ``ghsci.storage.duckdb.spatial_session`` rather than importing
        ``duckdb`` directly per the 03_STORAGE_ABSTRACTION.md rule
        (single audit point for the spatial bootstrap)."""
        # Compile the complete resolved taxonomy to a parameterized predicate.
        # Python classification remains authoritative and auditable, while SQL
        # no longer materializes rows that merely share a rule key but cannot
        # satisfy any category.
        rule_clause, binds = _categories_sql(categories)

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

        if legacy_crs is not None:
            yield from self._read_legacy_records(
                parquet_path, aoi_wkb_hex, rule_clause, binds, legacy_crs
            )
            return

        rows = iter_osm_rows(
            parquet_path,
            aoi_wkb_hex,
            select_sql="""tags,
            ST_AsWKB(point_geom) AS point_wkb,
            ST_X(point_geom) AS lon,
            ST_Y(point_geom) AS lat,
            ST_AsWKB(geometry) AS raw_wkb""",
            derived_sql="""CASE
                    WHEN ST_GeometryType(geometry) = 'POINT'
                        THEN geometry
                    ELSE ST_PointOnSurface(
                        ST_Intersection(geometry, ST_GeomFromHEXWKB(?))
                    )
                END AS point_geom""",
            derived_binds=(aoi_wkb_hex,),
            extra_where=f"AND ({rule_clause})",
            where_binds=tuple(binds),
        )
        for element_type, element_id, tags_map, point_wkb, lon, lat, raw_wkb in rows:
            yield OsmRecord(
                element_type=element_type,
                element_id=element_id,
                tags=dict(tags_map) if tags_map else {},
                geometry_wkb_hex=bytes(point_wkb).hex().upper(),
                centroid_lon=float(lon),
                centroid_lat=float(lat),
                # Original source geometry — the conflation containment
                # rule needs the real polygon, never a point proxy.
                raw_geometry_wkb_hex=(
                    bytes(raw_wkb).hex().upper() if raw_wkb else None
                ),
            )

    def _read_legacy_records(
        self,
        parquet_path: Path,
        aoi_wkb_hex: str,
        rule_clause: str,
        binds: list[Any],
        metric_crs: str,
    ) -> Iterable[OsmRecord]:
        """The ``legacy`` model of :class:`PoiLoaderParams` ``osm_model``: OSM as
        legacy GHSCI's osm2pgsql import presents it to ``_05_compile_destinations``."""
        import shapely

        from ghsci.spatial.geo import reproject_many

        rows = iter_osm_rows(
            parquet_path,
            aoi_wkb_hex,
            select_sql="tags, ST_AsWKB(geometry) AS raw_wkb",
            # Nodes and areas only: osm2pgsql's point and polygon tables.
            extra_where=(
                "AND ST_GeometryType(geometry) IN ('POINT', 'POLYGON', 'MULTIPOLYGON') "
                f"AND ({rule_clause})"
            ),
            where_binds=tuple(binds),
        )
        for element_type, element_id, tags_map, raw_wkb in rows:
            geometry = shapely.from_wkb(bytes(raw_wkb))
            if geometry.geom_type == "Point":
                points = [geometry]
            else:
                # One polygon row per outer ring, each at its own centroid, taken on
                # the projected geometry (PostGIS ``ST_Centroid(geom)``).
                rings = list(shapely.get_parts(geometry))
                metric = reproject_many(rings, src_crs="EPSG:4326", dst_crs=metric_crs)
                points = list(
                    reproject_many(
                        [ring.centroid for ring in metric],
                        src_crs=metric_crs,
                        dst_crs="EPSG:4326",
                    )
                )
            tags = {
                key: value
                for key, value in (tags_map or {}).items()
                if key not in _LEGACY_UNIMPORTED_KEYS
            }
            for index, point in enumerate(points):
                yield OsmRecord(
                    element_type=element_type,
                    element_id=element_id,
                    tags=tags,
                    geometry_wkb_hex=point.wkb_hex.upper(),
                    centroid_lon=float(shapely.get_x(point)),
                    centroid_lat=float(shapely.get_y(point)),
                    part=index if len(points) > 1 else None,
                    raw_geometry_wkb_hex=bytes(raw_wkb).hex().upper(),
                )


def _expression_sql(expr: MatchExpression, binds: list[Any]) -> tuple[str, bool]:
    """Return candidate SQL and whether it exactly mirrors Python semantics.

    DuckDB uses RE2 while the authoritative grammar uses Python ``re``. Regex
    nodes therefore compile conservatively to key presence. Boolean composition
    preserves candidate-superset semantics; negating an inexact predicate falls
    back to TRUE because negating a superset could create false negatives.
    """

    def value(key: str) -> str:
        binds.append(key)
        return "map_extract_value(tags, ?)"

    if isinstance(expr, TagEq):
        column = value(expr.key)
        binds.append(expr.value)
        return f"{column} = ?", True
    if isinstance(expr, TagIn):
        if not expr.values:
            return "FALSE", True
        column = value(expr.key)
        binds.extend(expr.values)
        return f"{column} IN ({', '.join('?' for _ in expr.values)})", True
    if isinstance(expr, TagPresent):
        return f"{value(expr.key)} IS NOT NULL", True
    if isinstance(expr, TagNotIn):
        if not expr.values:
            return "TRUE", True
        null_column = value(expr.key)
        value_column = value(expr.key)
        binds.extend(expr.values)
        placeholders = ", ".join("?" for _ in expr.values)
        return (
            f"({null_column} IS NULL OR {value_column} NOT IN ({placeholders}))",
            True,
        )
    if isinstance(expr, TagNotPresent):
        return f"{value(expr.key)} IS NULL", True
    if isinstance(expr, TagMatches):
        return f"{value(expr.key)} IS NOT NULL", False
    if isinstance(expr, And):
        if not expr.clauses:
            return "TRUE", True
        compiled = [_expression_sql(clause, binds) for clause in expr.clauses]
        return (
            " AND ".join(f"({sql})" for sql, _exact in compiled),
            all(exact for _sql, exact in compiled),
        )
    if isinstance(expr, Or):
        if not expr.clauses:
            return "FALSE", True
        compiled = [_expression_sql(clause, binds) for clause in expr.clauses]
        return (
            " OR ".join(f"({sql})" for sql, _exact in compiled),
            all(exact for _sql, exact in compiled),
        )
    if isinstance(expr, Not):
        bind_start = len(binds)
        child_sql, exact = _expression_sql(expr.clause, binds)
        if not exact:
            del binds[bind_start:]
            return "TRUE", False
        return f"NOT COALESCE(({child_sql}), FALSE)", True
    raise TypeError(f"unresolved or unsupported POI expression: {type(expr).__name__}")


def _categories_sql(categories: list[_CategorySpec]) -> tuple[str, list[Any]]:
    binds: list[Any] = []
    if not categories:
        return "FALSE", binds
    compiled = [_expression_sql(category.rule, binds) for category in categories]
    sql = " OR ".join(f"({expression})" for expression, _exact in compiled)
    return sql, binds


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
