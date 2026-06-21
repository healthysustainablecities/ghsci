"""Compute an indicator's ``input_fingerprint``.

Extracted from the worker (pure): a SHA-256 over the resolved input identities +
relationships + upstream result_sets + params + indicator version, per
``06_CANONICAL_DATA_MODEL.md`` "input_fingerprint". Recomputing an upstream (new
result_set id) or mutating containment under a scenario forces a downstream
recompute; folding in ``network_mode`` keeps walk/bike/car results distinct.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Protocol

from ghsci._hashing import canonical_digest
from ghsci.indicators._input_resolver import _ResolvedInput
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.storage.ids import IngestionRunId, ScenarioId


class HasLineage(Protocol):
    """A persisted row whose fingerprint identity is ``(id, ingestion_run_id)``.

    Satisfied by ``FeatureRow`` / ``ObservationRow`` (both carry these fields).
    ``IndicatorResultRow`` deliberately does NOT (it has no ``id``), so it is
    fingerprinted via its upstream ``result_set`` identity instead (the
    ``upstream_result_set`` branch in :func:`compute_input_fingerprint`), never
    through this per-row path. Typing the row enumeration against this Protocol
    turns "row type missing a lineage field" from a silent ``("", "")`` collision
    (→ stale-result reuse) into a ``mypy`` error at the boundary."""

    @property
    def id(self) -> object: ...
    @property
    def ingestion_run_id(self) -> IngestionRunId: ...


class HasRelationshipLineage(Protocol):
    """A relationship row whose fingerprint identity is
    ``(id, derived_from_ingestion_run_id)`` — satisfied by ``RelationshipRow``."""

    @property
    def id(self) -> object: ...
    @property
    def derived_from_ingestion_run_id(self) -> IngestionRunId: ...


def compute_input_fingerprint(
    spec: IndicatorSpec,
    params: dict[str, Any],
    resolved_inputs: dict[str, _ResolvedInput],
    scenario_id: ScenarioId | None,
    network_mode: str | None = None,
) -> str:
    """SHA-256 fingerprint per ``06_CANONICAL_DATA_MODEL.md`` "input_fingerprint".

    Composition (sorted, canonicalized JSON): slug + version, scenario_id,
    network_mode, params, and per input alias either the upstream result_set
    identity, the projected (feature_id, value) items, or the sorted per-row
    ``(row_id, ingestion_run_id)`` tuples — plus, for grouped inputs, the sorted
    relationship lineage tuples.
    """
    payload: dict[str, Any] = {
        "slug": spec.slug,
        "version": spec.version,
        "scenario_id": str(scenario_id) if scenario_id else None,
        # Travel mode is a run dimension: a network-agnostic indicator (e.g.
        # population_per_sqkm) has identical inputs across modes, so without this
        # its fingerprint would collide and the second mode's apply would reuse
        # the first mode's result_set. Folding mode in keeps each mode's results
        # distinct (mirrors scenario_id).
        "network_mode": network_mode,
        "params": params,
        "inputs": {},
    }
    for alias, resolved in resolved_inputs.items():
        entry: dict[str, Any] = {}
        # For ``IndicatorResultInput``, identity is fully covered by
        # ``upstream_result_set: (id, input_fingerprint)`` — the upstream
        # result_set id changes whenever its rows do (recomputing always produces
        # a new id). ``IndicatorResultRow`` has no ``id`` / ``ingestion_run_id``
        # fields, so the per-row enumeration produced sorted lists of ``("", "")``
        # tuples — noise that paid 88k Pydantic ``__getattr__`` calls per call.
        # Skip it when an upstream result_set is present.
        if resolved.upstream_result_set is not None:
            rs = resolved.upstream_result_set
            entry["upstream_result_set"] = (
                str(rs.id),
                rs.input_fingerprint,
            )
        elif (
            isinstance(resolved.data, dict)
            and resolved.data
            and all(
                v is None or isinstance(v, int | float) for v in resolved.data.values()
            )
        ):
            # Slice 9 (extended): ObservationInput projection — data is
            # ``dict[FeatureId, float | None]``. Identity is the sorted
            # (feature_id, value) items; no row materialization cost. ``None``
            # (from projection="values_with_nulls") serialises to JSON null —
            # distinct from any numeric value, so the fingerprint correctly
            # differentiates "missing observation" from "value 0.0".
            entry["values"] = sorted(
                (
                    (str(k), float(v) if v is not None else None)
                    for k, v in resolved.data.items()
                ),
                key=lambda t: t[0],
            )
        else:
            row_iter = _iter_rows_for_fingerprint(resolved.data)
            entry["rows"] = sorted(_row_lineage_tuple(r) for r in row_iter)
        if resolved.relationships:
            entry["relationships"] = sorted(
                _relationship_lineage_tuple(r) for r in resolved.relationships
            )
        payload["inputs"][alias] = entry
    return canonical_digest(payload)


def _iter_rows_for_fingerprint(data: Any) -> Iterator[HasLineage]:
    """Flatten the kernel-facing input shape so the fingerprint sees every row
    exactly once whether it came in as a flat list or a grouped dict.

    Aggregate-pushdown case: when ``data`` is ``dict[parent, float]`` (from
    ``IndicatorResultInput(aggregation='mean')``) there are no upstream rows
    materialised; the fingerprint's ``upstream_result_set.input_fingerprint``
    already covers identity for that branch. Yield nothing in that case."""
    if isinstance(data, dict):
        for group_rows in data.values():
            if not isinstance(group_rows, list):
                # Aggregate pushdown — scalar per parent. Identity is covered by
                # the upstream result_set fingerprint.
                return
            yield from group_rows
    else:
        yield from data


def _relationship_lineage_tuple(rel: HasRelationshipLineage) -> tuple[str, str]:
    """``(relationship_id, derived_from_ingestion_run_id)`` — identity tuple for
    a ``RelationshipRow`` carrying lineage for the fingerprint. Both fields are
    guaranteed by the ``HasRelationshipLineage`` Protocol (previously a silent
    ``getattr(..., None)`` → ``""`` fallback that could collide on a row type
    missing the field)."""
    return (str(rel.id), str(rel.derived_from_ingestion_run_id))


def _row_lineage_tuple(row: HasLineage) -> tuple[str, str]:
    """``(row_id, ingestion_run_id)`` — the per-row identity carrying lineage for
    the fingerprint. Both fields are now guaranteed by the ``HasLineage`` Protocol
    (typed, replacing a docstring promise + ``getattr(..., None)`` fallback)."""
    return (str(row.id), str(row.ingestion_run_id))


__all__ = ["compute_input_fingerprint"]
