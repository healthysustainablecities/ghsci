"""Evidence-based POI conflation — the ``PoiLoader`` dedup strategy.

Replaces the discredited blind-radius dedup (drop anything within 25/30 m of
a kept same-category POI), which was measured on the frozen Las Palmas
snapshot to delete mostly REAL venues: 20/24 dropped fresh-food POIs and
12/16 convenience POIs carried *different names* than their kept neighbour
(distinct shops on dense commercial streets), and 72/105 dropped PT elements
were same-kind opposite-direction stop pairs at 10–30 m (distinct stops).

**Doctrine (OSM Conflation + POI-matching literature):** merge only on
*identity evidence* — spatial proximity alone is never identity
(arXiv:2310.15320 systematic review; arXiv:2109.06073 end-to-end POI
conflation; OSM wiki "Conflation": flag candidates, don't auto-delete).
Default is KEEP: for nearest-destination accessibility a retained true twin
never changes a min-distance indicator, while a falsely deleted venue can —
the error asymmetry dictates the conservative posture.

Merge rules (a candidate pair merges iff one rule fires):

R1 — containment twin: a node whose ORIGINAL point lies inside the ORIGINAL
     polygon of a same-category way/relation, AND the names are compatible
     (exact normalized equality, one side unnamed, or a strong identity tag
     matches: ``wikidata``, ``website``/``contact:website``,
     ``phone``/``contact:phone``, ``ref``). Substring matching is NOT
     identity ("Dino Shop" node inside the "BP Guanarteme" fuel-station
     polygon are two venues — the measured attack case).
R2 — proximity name twin: within ``dedup_distance_m``, exact normalized
     non-empty name equality PLUS one extra identity signal (same
     ``addr:street``+``addr:housenumber``, same ``brand``+``branch``/``ref``,
     same website/phone). Exact name alone in dense retail only FLAGS
     (brand ≠ venue: two "Relay" kiosks in one station are two venues).
R3 — PTv2 stop pair (PT categories only): ``platform`` ↔ ``stop_position``
     (incl. legacy ``highway=bus_stop`` as the platform-side survivor kind)
     within 10 m merge unconditionally — the ``public_transport`` schema
     defines them as two descriptions of ONE stop; at 10–30 m they merge
     only with equal name or ``ref``. Same-kind pairs NEVER merge
     (opposite-direction stops are distinct); stations/ferry terminals never
     absorb or get absorbed (an interchange is its own destination).
     ``public_transport=stop_area`` relation grouping is the
     schema-authoritative evidence when membership is available; QuackOSM's
     standardized parquet carries tags only (no relation member lists), so
     the v1 pipeline runs the geometric fallback and this module accepts an
     optional precomputed ``stop_area_groups`` for a future membership
     resolver — used as *pair evidence*, never as whole-group collapse.

Mechanics: deterministic — records are ordered by ``prefer`` priority then
``(element_type_rank, numeric id)``; evidence edges are computed on the
ORIGINAL records; absorption happens only via a DIRECT edge to a kept
survivor (an absorbed record's other edges die — no transitive chains, so
"A absorbs B" can never drag in C through B). Survivors carry audit
provenance (merged refs + rule ids); unmerged suspicious pairs are flagged
``possible_duplicate`` instead of dropped.

Modularity contract: pure functions, no I/O, no imports from ``poi.py`` —
``PoiLoader.derive`` has exactly one call site, gated by
``PoiLoaderParams.conflation`` (``"evidence"`` | ``"none"``). Removing or
swapping the strategy touches one line of the loader.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol


class ConflatableRecord(Protocol):
    """The slice of ``poi.OsmRecord`` this module reads (duck-typed to keep
    the module import-free of the loader)."""

    element_type: str
    element_id: str
    tags: dict[str, str]
    centroid_lon: float
    centroid_lat: float
    raw_geometry_wkb_hex: str | None


class ConflatableCategory(Protocol):
    id: str
    dedup_distance_m: float
    prefer: str


#: PTv2 cross-kind auto-merge radius (metres). The schema pairs a
#: ``stop_position`` (on the way) with its ``platform`` (beside it); survey
#: photos and the PTv2 wiki examples put them within a bus-length. Beyond
#: this, cross-kind pairs need name/ref evidence (long rail platforms).
_PT_PAIR_AUTO_M = 10.0

_IDENTITY_TAGS = (
    "wikidata",
    "website",
    "contact:website",
    "phone",
    "contact:phone",
    "ref",
)


@dataclass(frozen=True)
class MergeRecord:
    """Audit provenance for one absorbed element."""

    element_type: str
    element_id: str
    rule_id: str
    distance_m: float


@dataclass
class ConflationResult:
    """Survivors + audit trail. ``merged`` / ``possible_duplicates`` are
    keyed by the survivor's ``(element_type, element_id)``."""

    kept: list[tuple[Any, Any]]
    merged: dict[tuple[str, str], list[MergeRecord]] = field(default_factory=dict)
    possible_duplicates: dict[tuple[str, str], list[str]] = field(default_factory=dict)


def normalize_name(value: str | None) -> str:
    """Casefold + accent-strip + whitespace-collapse. Exact equality of the
    result is the only name evidence accepted (substring is NOT identity)."""
    if not value:
        return ""
    folded = unicodedata.normalize("NFD", value.casefold().strip())
    stripped = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return " ".join(stripped.split())


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return float(2 * r * math.asin(math.sqrt(a)))


def _identity_tag_match(a: dict[str, str], b: dict[str, str]) -> bool:
    """A strong shared identifier — the multi-attribute signal the POI
    conflation literature requires beyond location."""
    for key in _IDENTITY_TAGS:
        va, vb = a.get(key), b.get(key)
        if va and vb and va.strip() == vb.strip():
            return True
    return False


def _names_compatible_for_containment(a: dict[str, str], b: dict[str, str]) -> bool:
    na, nb = normalize_name(a.get("name")), normalize_name(b.get("name"))
    if not na or not nb:
        return True  # classic unnamed-node-inside-named-building twin
    return na == nb or _identity_tag_match(a, b)


def _proximity_identity_signal(a: dict[str, str], b: dict[str, str]) -> bool:
    """R2's mandatory second signal next to exact-name equality."""
    if _identity_tag_match(a, b):
        return True
    street_a, street_b = a.get("addr:street"), b.get("addr:street")
    num_a, num_b = a.get("addr:housenumber"), b.get("addr:housenumber")
    if street_a and num_a and street_a == street_b and num_a == num_b:
        return True
    brand_a, brand_b = a.get("brand"), b.get("brand")
    if brand_a and brand_a == brand_b:
        branch_a, branch_b = a.get("branch"), b.get("branch")
        if branch_a and branch_a == branch_b:
            return True
    return False


def pt_kind(tags: dict[str, str]) -> str | None:
    """The PTv2 role of an element. ``bus_stop`` (the pre-PTv2 tag) counts
    as the platform side of a stop pair."""
    pt = tags.get("public_transport")
    if pt in ("platform", "stop_position", "station"):
        return pt
    if tags.get("highway") == "bus_stop":
        return "platform"
    if tags.get("highway") == "platform" or tags.get("railway") == "platform":
        return "platform"
    if tags.get("railway") in ("tram_stop", "stop"):
        return "stop_position"
    if tags.get("amenity") == "ferry_terminal":
        return "station"
    return None


def _node_within_polygon(node: Any, poly: Any) -> bool:
    """Original-geometry containment (R1). Falls back to False when either
    raw geometry is unavailable — proximity alone must never stand in for
    containment (that IS the discredited rule)."""
    node_hex = getattr(node, "raw_geometry_wkb_hex", None)
    poly_hex = getattr(poly, "raw_geometry_wkb_hex", None)
    if not node_hex or not poly_hex:
        return False
    import shapely.wkb

    try:
        node_geom = shapely.wkb.loads(bytes.fromhex(node_hex))
        poly_geom = shapely.wkb.loads(bytes.fromhex(poly_hex))
    except Exception:
        return False
    if poly_geom.geom_type not in ("Polygon", "MultiPolygon"):
        return False
    return bool(poly_geom.covers(node_geom))


def _order_key(record: Any, prefer: str) -> tuple[int, int, int]:
    """Deterministic survivor order: prefer-priority, then element-type
    rank, then numeric id. Input order can never change the outcome."""
    is_polygon = record.element_type in ("way", "relation")
    if prefer == "polygon":
        prio = 0 if is_polygon else 1
    elif prefer == "node":
        prio = 0 if record.element_type == "node" else 1
    else:
        prio = 0
    type_rank = {"node": 0, "way": 1, "relation": 2}.get(record.element_type, 3)
    try:
        num = int(record.element_id)
    except ValueError:
        num = 0
    return (prio, type_rank, num)


def _pair_rule(
    a: Any,
    b: Any,
    distance_m: float,
    *,
    radius_m: float,
    is_pt_category: bool,
    stop_area_pairs: set[frozenset[tuple[str, str]]] | None,
) -> str | None:
    """Which rule (if any) declares this candidate pair one venue."""
    if is_pt_category:
        ka, kb = pt_kind(a.tags), pt_kind(b.tags)
        if ka == "station" or kb == "station":
            return None  # stations/ferry terminals never absorb or merge
        if ka == kb:
            return None  # same-kind = opposite-direction stops, distinct
        if {ka, kb} == {"platform", "stop_position"}:
            key = frozenset(
                {(a.element_type, a.element_id), (b.element_type, b.element_id)}
            )
            if stop_area_pairs is not None and key in stop_area_pairs:
                return "pt_stop_area_pair"
            if distance_m <= _PT_PAIR_AUTO_M:
                return "pt_pair_10m"
            na, nb = (
                normalize_name(a.tags.get("name")),
                normalize_name(b.tags.get("name")),
            )
            ref_a, ref_b = a.tags.get("ref"), b.tags.get("ref")
            if (na and na == nb) or (ref_a and ref_a == ref_b):
                return "pt_pair_named"
        return None

    a_poly = a.element_type in ("way", "relation")
    b_poly = b.element_type in ("way", "relation")
    if a_poly != b_poly:
        node, poly = (b, a) if a_poly else (a, b)
        if _node_within_polygon(node, poly) and _names_compatible_for_containment(
            a.tags, b.tags
        ):
            return "containment_twin"

    # R2 is strictly radius-bounded (the beyond-radius containment window
    # exists only for R1's node-in-large-polygon case).
    if distance_m <= radius_m:
        na, nb = normalize_name(a.tags.get("name")), normalize_name(b.tags.get("name"))
        if na and na == nb and _proximity_identity_signal(a.tags, b.tags):
            return "name_identity_twin"
    return None


def _possible_duplicate(a: Any, b: Any, *, is_pt_category: bool) -> bool:
    """Suspicious-but-unproven pairs get a flag, never a merge."""
    na, nb = normalize_name(a.tags.get("name")), normalize_name(b.tags.get("name"))
    if is_pt_category:
        return pt_kind(a.tags) == pt_kind(b.tags) and pt_kind(a.tags) is not None
    if na and na == nb:
        return True  # exact name, no second signal
    return not na and not nb  # both unnamed within radius


def _candidate_pairs(records: list[tuple[Any, Any]], radius_m: float) -> Any:
    """Deterministic spherical KD-tree candidate pairs within ``radius_m``.

    Unit-sphere XYZ coordinates make the index correct across the antimeridian
    and near the poles. The chord radius is only a conservative candidate gate;
    the evidence loop retains the authoritative haversine distance and rule cap.
    """
    import numpy as np
    from scipy.spatial import cKDTree

    if len(records) < 2:
        return np.empty((0, 2), dtype=np.int64)
    lon = np.radians([record.centroid_lon for _, record in records])
    lat = np.radians([record.centroid_lat for _, record in records])
    cos_lat = np.cos(lat)
    xyz = np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))
    angular_radius = radius_m / 6_371_008.8
    chord_radius = 2.0 * math.sin(angular_radius / 2.0)
    pairs = cKDTree(xyz).query_pairs(chord_radius, output_type="ndarray")
    if pairs.size == 0:
        return np.empty((0, 2), dtype=np.int64)
    # query_pairs returns i<j; lexicographic order reproduces the former nested
    # loop exactly, keeping survivor/merge provenance deterministic.
    return pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]


def conflate(
    pairs: list[tuple[Any, Any]],
    *,
    pt_category_ids: frozenset[str] = frozenset(),
    stop_area_pairs: set[frozenset[tuple[str, str]]] | None = None,
) -> ConflationResult:
    """Apply the evidence rules per category. ``pairs`` is the classifier
    output ``[(category, record), ...]``; the same record may legitimately
    appear under several categories and is conflated per category."""
    by_cat: dict[str, list[tuple[Any, Any]]] = {}
    for cat, rec in pairs:
        by_cat.setdefault(cat.id, []).append((cat, rec))

    result = ConflationResult(kept=[])
    for cat_id in sorted(by_cat):
        group = by_cat[cat_id]
        cat = group[0][0]
        is_pt = cat_id in pt_category_ids
        ordered = sorted(group, key=lambda cr: _order_key(cr[1], cat.prefer))

        # Candidate edges on ORIGINAL records (deterministic, precomputed).
        # Non-containment evidence is bounded by the category radius; the
        # containment test additionally covers node-in-LARGE-polygon pairs
        # whose centroids sit beyond it, capped at 250 m — a node inside a
        # polygon lies within half the polygon's diameter of its centroid,
        # and no shop/PT destination polygon approaches 500 m across. The
        # cap keeps the shapely containment tests O(candidates), not O(n²).
        containment_cap_m = max(cat.dedup_distance_m, 250.0)
        edges: dict[int, list[tuple[int, str, float]]] = {}
        max_candidate_m = cat.dedup_distance_m if is_pt else containment_cap_m
        candidate_pairs = _candidate_pairs(ordered, max_candidate_m)
        for i_raw, j_raw in candidate_pairs:
            i, j = int(i_raw), int(j_raw)
            ri, rj = ordered[i][1], ordered[j][1]
            d = _haversine_m(
                ri.centroid_lon, ri.centroid_lat, rj.centroid_lon, rj.centroid_lat
            )
            mixed_shape = (ri.element_type in ("way", "relation")) != (
                rj.element_type in ("way", "relation")
            )
            cap = (
                containment_cap_m
                if (not is_pt and mixed_shape)
                else (cat.dedup_distance_m)
            )
            if d > cap:
                continue
            rule = _pair_rule(
                ri,
                rj,
                d,
                radius_m=cat.dedup_distance_m,
                is_pt_category=is_pt,
                stop_area_pairs=stop_area_pairs,
            )
            if rule is not None:
                edges.setdefault(i, []).append((j, rule, d))
                edges.setdefault(j, []).append((i, rule, d))

        absorbed: dict[int, tuple[int, str, float]] = {}
        for i in range(len(ordered)):
            if i in absorbed:
                continue
            # ``i`` survives; absorb direct neighbours not yet absorbed.
            for j, rule, d in edges.get(i, ()):  # direct edges only
                if j > i and j not in absorbed:
                    absorbed[j] = (i, rule, d)

        for i in range(len(ordered)):
            if i in absorbed:
                continue
            cat_i, rec_i = ordered[i]
            result.kept.append((cat_i, rec_i))
            key = (rec_i.element_type, rec_i.element_id)
            merges = [
                MergeRecord(
                    element_type=ordered[j][1].element_type,
                    element_id=ordered[j][1].element_id,
                    rule_id=rule,
                    distance_m=round(d, 2),
                )
                for j, (surv, rule, d) in absorbed.items()
                if surv == i
            ]
            if merges:
                result.merged[key] = sorted(
                    merges, key=lambda m: (m.element_type, m.element_id)
                )

        # Flags: suspicious unmerged pairs among survivors.
        survivors = [i for i in range(len(ordered)) if i not in absorbed]
        survivor_set = set(survivors)
        for i_raw, j_raw in candidate_pairs:
            i, j = int(i_raw), int(j_raw)
            if i not in survivor_set or j not in survivor_set:
                continue
            ri, rj = ordered[i][1], ordered[j][1]
            # Keep no Python tuple-keyed distance cache: dense urban candidate
            # sets can contain millions of pairs. Exact distance is cheap to
            # recompute for the much smaller survivor subset and keeps working
            # memory in NumPy's compact pair array.
            d = _haversine_m(
                ri.centroid_lon, ri.centroid_lat, rj.centroid_lon, rj.centroid_lat
            )
            if d <= cat.dedup_distance_m and _possible_duplicate(
                ri, rj, is_pt_category=is_pt
            ):
                if is_pt and d > _PT_PAIR_AUTO_M:
                    continue  # same-kind stops beyond 10 m: normal fabric
                result.possible_duplicates.setdefault(
                    (ri.element_type, ri.element_id), []
                ).append(f"{rj.element_type}/{rj.element_id}")

    return result


__all__ = [
    "ConflationResult",
    "MergeRecord",
    "conflate",
    "normalize_name",
    "pt_kind",
]
