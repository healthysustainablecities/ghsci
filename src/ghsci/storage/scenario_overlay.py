"""Scenario overlay: apply scenario deltas on top of baseline rows.

Per ``docs/architecture/14_SCENARIO_ARCHITECTURE.md``:

* ``feature_add``: synthesize a new feature row from the delta payload
  and surface it in scenario reads. Payload provides FeatureRow fields.
* ``feature_remove``: filter out a baseline feature_id.
* ``observation_override``: replace the baseline observation row for
  ``(feature_id, attribute_key)`` with one synthesized from the
  delta's payload.
* ``observation_remove``: filter out a baseline observation row by
  ``(feature_id, attribute_key)``.

Deltas are applied in **root-to-leaf** chain order so a leaf scenario
supersedes its ancestors.

This module is backend-agnostic: it consumes a ``ScenarioRepository``
(any implementation) and rows already fetched from baseline. Both
in-memory and DuckDB feature/observation repositories call into here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ObservationId,
    RelationshipId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipMetric,
    RelationshipRow,
)
from ghsci.storage.interfaces.observation import ObservationRow
from ghsci.storage.interfaces.scenario import ScenarioDelta, ScenarioRepository

# ---- Internal helpers ------------------------------------------------


def _resolved_chain_root_to_leaf(
    scenarios: ScenarioRepository, scenario_id: ScenarioId
) -> list[ScenarioId]:
    """Return the chain in **root-to-leaf** order so leaf supersedes."""
    leaf_to_root = scenarios.resolve_ancestor_chain(scenario_id)
    return list(reversed(leaf_to_root))


def _synth_feature_row(delta: ScenarioDelta) -> FeatureRow:
    """Build a ``FeatureRow`` from a ``feature_add`` delta payload.

    Payload contract: must contain all FeatureRow fields except
    ``valid_to`` / ``is_current`` / ``created_at``. ``type_slug`` may
    fall back to ``delta.target_feature_type_slug``.
    """
    p = delta.payload_json
    type_slug = p.get("type_slug") or delta.target_feature_type_slug
    if type_slug is None:
        raise ValueError("feature_add delta missing type_slug")
    src_ref = p.get("source_record_ref")
    if src_ref is None:
        raise ValueError("feature_add delta missing required source_record_ref")
    now = datetime.now(UTC)
    return FeatureRow(
        id=FeatureId(p["id"]) if "id" in p else FeatureId(uuid4()),
        feature_type_id=FeatureTypeId(p["feature_type_id"]),
        type_slug=type_slug,
        source_id=DataSourceId(p["source_id"]),
        ingestion_run_id=IngestionRunId(p["ingestion_run_id"]),
        geometry_wkb_hex=p["geometry_wkb_hex"],
        name=p.get("name"),
        source_record_ref=str(src_ref),
        attributes_json=dict(p.get("attributes_json") or {}),
        valid_from=p.get("valid_from") or now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


def _synth_observation_row(
    delta: ScenarioDelta, *, baseline: ObservationRow | None
) -> ObservationRow:
    """Build an ``ObservationRow`` from an ``observation_override`` delta.

    ``baseline`` carries the source/ingestion identifiers when present
    (overrides typically inherit those); otherwise the payload supplies
    them.
    """
    p = delta.payload_json
    assert delta.target_feature_id is not None
    assert delta.target_attribute_key is not None
    now = datetime.now(UTC)

    src = p.get("source_id") or (baseline.source_id if baseline else None)
    run = p.get("ingestion_run_id") or (baseline.ingestion_run_id if baseline else None)
    if src is None or run is None:
        raise ValueError(
            "observation_override delta missing source_id/ingestion_run_id "
            "and no baseline row to inherit from"
        )

    # DataSourceId/IngestionRunId are NewType wrappers around UUID;
    # the wrapper is a no-op at runtime so call it unconditionally.
    return ObservationRow(
        id=ObservationId(uuid4()),
        feature_id=delta.target_feature_id,
        source_id=DataSourceId(src),
        ingestion_run_id=IngestionRunId(run),
        attribute_key=delta.target_attribute_key,
        value_type=p["value_type"],
        value_numeric=p.get("value_numeric"),
        value_text=p.get("value_text"),
        value_json=p.get("value_json"),
        unit=p.get("unit"),
        quality_flag=p.get("quality_flag", "ok"),
        confidence=p.get("confidence"),
        lineage_json=dict(p.get("lineage_json") or {}),
        valid_from=p.get("valid_from") or now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


# ---- Feature overlay -------------------------------------------------


def apply_feature_overlay(
    *,
    baseline: list[FeatureRow],
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
    feature_type_slug: str | None = None,
) -> list[FeatureRow]:
    """Apply scenario deltas to a baseline list of feature rows."""
    chain = _resolved_chain_root_to_leaf(scenarios, scenario_id)

    removed: set[FeatureId] = set()
    added: list[FeatureRow] = []
    for sid in chain:
        for delta in scenarios.list_deltas(sid):
            if delta.delta_kind == "feature_remove":
                if delta.target_feature_id is not None:
                    removed.add(delta.target_feature_id)
            elif delta.delta_kind == "feature_add":
                row = _synth_feature_row(delta)
                if feature_type_slug is None or row.type_slug == feature_type_slug:
                    added.append(row)

    out = [r for r in baseline if r.id not in removed]
    out.extend(r for r in added if r.id not in removed)
    return out


def apply_feature_get_overlay(
    *,
    baseline: FeatureRow | None,
    feature_id: FeatureId,
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
) -> FeatureRow | None:
    """Resolve a single ``feature_id`` under a scenario chain.

    Returns ``None`` if the feature is removed by the scenario or
    absent from baseline + adds.
    """
    chain = _resolved_chain_root_to_leaf(scenarios, scenario_id)

    add_match: FeatureRow | None = None
    removed: bool = False
    for sid in chain:
        for delta in scenarios.list_deltas(sid):
            if (
                delta.delta_kind == "feature_remove"
                and delta.target_feature_id == feature_id
            ):
                removed = True
                add_match = None
            elif delta.delta_kind == "feature_add":
                row = _synth_feature_row(delta)
                if row.id == feature_id:
                    add_match = row
                    removed = False

    if add_match is not None:
        return add_match
    if removed:
        return None
    return baseline


# ---- Observation overlay ---------------------------------------------


def apply_observation_overlay(
    *,
    baseline: list[ObservationRow],
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
    feature_id: FeatureId | None = None,
    attribute_key: str | None = None,
) -> list[ObservationRow]:
    """Apply scenario deltas to a baseline list of observation rows.

    ``feature_id`` / ``attribute_key`` filter the deltas to the same
    slice the baseline query already filtered (so ``list_for_feature``
    only sees deltas for that feature).
    """
    chain = _resolved_chain_root_to_leaf(scenarios, scenario_id)

    baseline_by_key: dict[tuple[FeatureId, str], ObservationRow] = {
        (r.feature_id, r.attribute_key): r for r in baseline
    }

    # Apply each scenario in order; later scenarios supersede earlier.
    for sid in chain:
        for delta in scenarios.list_deltas(sid):
            target_fid = delta.target_feature_id
            target_attr = delta.target_attribute_key
            if target_fid is None or target_attr is None:
                continue
            if feature_id is not None and target_fid != feature_id:
                continue
            if attribute_key is not None and target_attr != attribute_key:
                continue
            key = (target_fid, target_attr)
            if delta.delta_kind == "observation_remove":
                baseline_by_key.pop(key, None)
            elif delta.delta_kind == "observation_override":
                baseline_by_key[key] = _synth_observation_row(
                    delta, baseline=baseline_by_key.get(key)
                )

    return list(baseline_by_key.values())


# ---- Relationship overlay (slice 6c) ---------------------------------
#
# A relationship is identified at scenario-overlay time by the tuple
# ``(parent, child, kind, metric)`` — metric distinguishes proximity
# rows (containment metric is always None). ``relationship_add``
# synthesizes a new ``RelationshipRow`` from the delta payload;
# ``relationship_remove`` filters baseline rows by tuple match.
#
# For closure (descendants/ancestors), we recompute over the *effective*
# edge set in Python (BFS) rather than walking the baseline closure
# table — the closure table is tagged with ``scenario_id IS NULL``
# rows only; scenario-touched closure is always derived on read.

_RelKey = tuple[FeatureId, FeatureId, RelationshipKind, RelationshipMetric | None]


def _as_feature_id(v: Any) -> FeatureId:
    """Normalize string/UUID values to a UUID-backed FeatureId so key
    tuples compare equal across delta payloads (often serialized as
    str) and baseline rows (always UUID)."""
    if isinstance(v, UUID):
        return FeatureId(v)
    return FeatureId(UUID(v))


def _delta_rel_key(payload: dict[str, Any]) -> _RelKey:
    return (
        _as_feature_id(payload["parent_feature_id"]),
        _as_feature_id(payload["child_feature_id"]),
        payload["relationship_kind"],
        payload.get("relationship_metric"),
    )


def _synth_relationship_row(
    delta: ScenarioDelta, *, scenario_id: ScenarioId
) -> RelationshipRow:
    """Build a ``RelationshipRow`` from a ``relationship_add`` delta.

    Payload contract: ``parent_feature_id``, ``child_feature_id``,
    ``relationship_kind`` required; ``relationship_metric`` /
    ``distance_m`` optional. ``derived_from_ingestion_run_id`` falls
    back to ``delta.derived_from_ingestion_run_id`` then a fresh UUID.
    """
    p = delta.payload_json
    now = datetime.now(UTC)
    run_id_raw = p.get("derived_from_ingestion_run_id") or (
        delta.derived_from_ingestion_run_id
        if delta.derived_from_ingestion_run_id is not None
        else uuid4()
    )
    return RelationshipRow(
        id=RelationshipId(uuid4()),
        parent_feature_id=_as_feature_id(p["parent_feature_id"]),
        child_feature_id=_as_feature_id(p["child_feature_id"]),
        relationship_kind=p["relationship_kind"],
        relationship_metric=p.get("relationship_metric"),
        distance_m=p.get("distance_m"),
        derived_from_ingestion_run_id=IngestionRunId(run_id_raw),
        scenario_id=scenario_id,
        is_removal=False,
        metadata_json=dict(p.get("metadata_json") or {}),
        valid_from=p.get("valid_from") or now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


def _collect_relationship_overlay(
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
    relationship_kind: RelationshipKind,
) -> tuple[set[_RelKey], list[RelationshipRow]]:
    """Walk the chain root-to-leaf, accumulating removed keys + added rows.

    A leaf-side ``relationship_add`` of an edge already in ``removed``
    re-inserts it (and clears the removal). A leaf-side
    ``relationship_remove`` drops any matching prior add and adds the
    key to ``removed``.
    """
    chain = _resolved_chain_root_to_leaf(scenarios, scenario_id)
    removed: set[_RelKey] = set()
    added_by_key: dict[_RelKey, RelationshipRow] = {}

    for sid in chain:
        for delta in scenarios.list_deltas(sid):
            if delta.delta_kind not in ("relationship_add", "relationship_remove"):
                continue
            payload = delta.payload_json
            kind = payload.get("relationship_kind")
            if kind != relationship_kind:
                continue
            key = _delta_rel_key(payload)
            if delta.delta_kind == "relationship_remove":
                removed.add(key)
                added_by_key.pop(key, None)
            else:  # relationship_add
                added_by_key[key] = _synth_relationship_row(delta, scenario_id=sid)
                removed.discard(key)

    return removed, list(added_by_key.values())


def apply_relationship_overlay(
    *,
    baseline: list[RelationshipRow],
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
    relationship_kind: RelationshipKind,
) -> list[RelationshipRow]:
    """Effective relationship set under the scenario chain.

    Callers pass the full set of *baseline current* rows for the kind;
    method-specific filters (parent_feature_id, distance_m, etc.) are
    applied by the caller after this returns.
    """
    removed, added = _collect_relationship_overlay(
        scenarios, scenario_id, relationship_kind
    )

    out: list[RelationshipRow] = []
    for r in baseline:
        key: _RelKey = (
            r.parent_feature_id,
            r.child_feature_id,
            r.relationship_kind,
            r.relationship_metric,
        )
        if key not in removed:
            out.append(r)
    out.extend(added)
    return out


def compute_scenario_closure(
    *,
    baseline: list[RelationshipRow],
    scenarios: ScenarioRepository,
    scenario_id: ScenarioId,
    relationship_kind: RelationshipKind,
    source_feature_id: FeatureId,
    direction: str,  # "descendants" or "ancestors"
    max_depth: int | None = None,
) -> list[RelationshipRow]:
    """BFS over the effective edge set under the scenario chain.

    Detects cycles and raises ``CycleDetectedError`` (deferred import
    to avoid a cycle of imports).

    Returns one synthesized ``RelationshipRow`` per (source, reachable)
    edge with ``relationship_kind``. Depth is the BFS distance from
    ``source_feature_id``; ``max_depth`` caps the walk inclusively.
    """
    from ghsci.storage.errors import CycleDetectedError

    effective = apply_relationship_overlay(
        baseline=baseline,
        scenarios=scenarios,
        scenario_id=scenario_id,
        relationship_kind=relationship_kind,
    )

    # Build adjacency.
    adj: dict[FeatureId, list[RelationshipRow]] = {}
    for r in effective:
        if direction == "descendants":
            adj.setdefault(r.parent_feature_id, []).append(r)
        else:  # ancestors
            adj.setdefault(r.child_feature_id, []).append(r)

    # BFS. Depth tracking: each layer is +1 step.
    out: list[RelationshipRow] = []
    visited: set[FeatureId] = {source_feature_id}
    frontier: list[FeatureId] = [source_feature_id]
    depth = 0
    while frontier:
        depth += 1
        if max_depth is not None and depth > max_depth:
            break
        next_frontier: list[FeatureId] = []
        for node in frontier:
            for edge in adj.get(node, []):
                neighbor = (
                    edge.child_feature_id
                    if direction == "descendants"
                    else edge.parent_feature_id
                )
                if neighbor in visited:
                    # Any revisit closes a cycle in the effective
                    # graph — including downstream-only loops that
                    # don't return to source_feature_id.
                    raise CycleDetectedError(
                        "scenario relationship overlay closes a cycle",
                        context={"feature_id": str(neighbor)},
                    )
                visited.add(neighbor)
                # Synthesize a (source → neighbor) edge for the result.
                out.append(
                    RelationshipRow(
                        id=RelationshipId(uuid4()),
                        parent_feature_id=(
                            source_feature_id
                            if direction == "descendants"
                            else neighbor
                        ),
                        child_feature_id=(
                            neighbor
                            if direction == "descendants"
                            else source_feature_id
                        ),
                        relationship_kind=relationship_kind,
                        relationship_metric=None,
                        distance_m=None,
                        derived_from_ingestion_run_id=edge.derived_from_ingestion_run_id,
                        scenario_id=scenario_id,
                        is_removal=False,
                        metadata_json={},
                        valid_from=edge.valid_from,
                        valid_to=None,
                        is_current=True,
                        created_at=edge.created_at,
                    )
                )
                next_frontier.append(neighbor)
        frontier = next_frontier

    return out


__all__ = [
    "apply_feature_get_overlay",
    "apply_feature_overlay",
    "apply_observation_overlay",
    "apply_relationship_overlay",
    "compute_scenario_closure",
]
