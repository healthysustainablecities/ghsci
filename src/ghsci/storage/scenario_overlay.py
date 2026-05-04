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
from uuid import uuid4

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ObservationId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRow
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
    now = datetime.now(UTC)
    return FeatureRow(
        id=FeatureId(p["id"]) if "id" in p else FeatureId(uuid4()),
        feature_type_id=FeatureTypeId(p["feature_type_id"]),
        type_slug=type_slug,
        source_id=DataSourceId(p["source_id"]),
        ingestion_run_id=IngestionRunId(p["ingestion_run_id"]),
        geometry_wkb_hex=p["geometry_wkb_hex"],
        name=p.get("name"),
        source_record_ref=p.get("source_record_ref"),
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


__all__ = [
    "apply_feature_get_overlay",
    "apply_feature_overlay",
    "apply_observation_overlay",
]
