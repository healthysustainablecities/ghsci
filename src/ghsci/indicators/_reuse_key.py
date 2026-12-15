"""Cheap structural reuse key from canonical input identity proofs.

The detailed fingerprint (``_input_fingerprint``) is O(input rows) in Python
AFTER full input resolution — on Turin, a fully-cached 55-indicator
validation still paid ~30-60 s of resolution + hashing. This module derives
a key encoding the SAME change signals from per-alias repository proofs. Normal
proofs are transactionally maintained scoped generations; repositories retain
deterministic row-digest fallbacks for missing generation rows. An unchanged
indicator is therefore recognised without materialising a single row.

Correctness stance — conservative by construction:

- Every signal the detailed fingerprint hashes has an identity term here: row
  state per feature/observation alias, projected observation values, a grid
  layer's digest, feature-attribute VALUES, relationship lineage for grouped
  inputs (plus the parent type's row digest, covering the resolver's parent-validity
  filter), each upstream result set's values digest (its
  ``(result_set_id, input_fingerprint)`` when it recorded none; see
  ``_values_digest``), weight observation lineage and coverage-multiplier
  values for weighted means, and the same
  slug/version/code_version/params/network_mode terms.
- Anything this module cannot digest faithfully returns ``None`` — scenario
  runs (overlays rewrite rows Python-side), unknown input kinds, any
  resolution error — and the worker falls back to the full
  resolve-then-fingerprint path unchanged. A ``None`` can cost time, never
  correctness.
- The key is used AS the persisted ``input_fingerprint`` (same column, same
  duplicate guard), so switching key forms invalidates every cached result
  once; the detailed row-level fingerprint is still computed on every real
  compute and stored in the result set's lineage for auditing.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.indicators import _input_fingerprint
from ghsci.indicators._input_resolver import (
    bound_upstream_result_set,
    consumed_weight_aliases,
)
from ghsci.indicators._values_digest import upstream_identity
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.performance import current_task_performance
from ghsci.storage.grid_layers import is_grid_layer
from ghsci.storage.ids import IndicatorResultSetId, ScenarioId

_log = logging.getLogger("ghsci.indicators.reuse_key")


def compute_reuse_key(
    spec: IndicatorSpec,
    params: dict[str, Any],
    *,
    backend: Any,
    registry: Any,
    scenario_id: ScenarioId | None,
    network_mode: str | None,
    unavailable_upstreams: set[str] | None = None,
    input_cache: Any | None = None,
    upstream_result_sets: Mapping[str, IndicatorResultSetId] | None = None,
) -> str | None:
    """The structural reuse key, or ``None`` when the cheap path cannot
    cover this spec faithfully (caller falls back to full resolution)."""
    if scenario_id is not None:
        _count("reuse_key_bail_scenario")
        return None
    try:
        key = _compute(
            spec,
            params,
            backend=backend,
            registry=registry,
            network_mode=network_mode,
            unavailable=unavailable_upstreams or set(),
            input_cache=input_cache,
            upstream_result_sets=upstream_result_sets,
        )
        # A ``None`` from _compute means a required upstream was missing; that
        # origin has already named itself, so only success is counted here.
        # Exactly one reuse_key_* counter fires per call.
        if key is not None:
            _count("reuse_key_derived")
        return key
    except _Unsupported as exc:
        _count(f"reuse_key_bail_{exc.reason}")
        return None
    except Exception:
        # Any surprise means "not cheaply provable unchanged" — full path.
        _log.warning(
            "reuse-key derivation failed for %r; falling back to full input resolution",
            spec.slug,
            exc_info=True,
        )
        _count("reuse_key_bail_derivation_error")
        return None


class _Unsupported(Exception):
    """This spec has a shape the cheap key cannot digest faithfully.

    The reason is required, not decorative: it becomes the counter name that
    says WHY an indicator lost the constant-time path, so an erosion of catalog
    coverage names its own cause instead of showing up as an unexplained
    slowdown."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _count(name: str) -> None:
    """Record one reuse-key outcome on the ambient task recorder, if bound."""
    recorder = current_task_performance()
    if recorder is not None:
        recorder.increment(name)


def _compute(
    spec: IndicatorSpec,
    params: dict[str, Any],
    *,
    backend: Any,
    registry: Any,
    network_mode: str | None,
    unavailable: set[str],
    input_cache: Any | None,
    upstream_result_sets: Mapping[str, IndicatorResultSetId] | None,
) -> str | None:
    # Deliberately not generic: the loaders below are lambdas carrying default
    # arguments to bind the loop variable, and those do not match a
    # ``Callable[[], T]`` well enough for inference.
    def cached(key: tuple[Any, ...], load: Any) -> Any:
        if input_cache is None:
            return load()
        return input_cache.get_or_load(key, load)

    def feature_digest(type_slug: str) -> str:
        digest: str = cached(
            ("digest_features", type_slug),
            lambda: backend.feature.digest_current_features(
                feature_type_slug=type_slug
            ),
        )
        return digest

    def relationship_terms(
        child_type_slug: str, parent_type_slug: str
    ) -> dict[str, Any]:
        # The resolver filters containment edges by current parents of the
        # requested type; digesting the edges AND the parent rows covers both
        # signals (a parent-set change over-invalidates — safe direction).
        return {
            "relationships": cached(
                ("digest_rels", child_type_slug),
                lambda: (
                    backend.feature_relationship.digest_current_relationship_lineage(
                        relationship_kind="spatial_containment",
                        child_type_slug=child_type_slug,
                    )
                ),
            ),
            "parents": feature_digest(parent_type_slug),
        }

    # The resolver's weight-alias skip: those aliases are consumed BY the
    # owning weighted_mean input and contribute through it.
    weight_alias_skip = consumed_weight_aliases(spec)

    inputs_payload: dict[str, Any] = {}
    for alias, input_obj in spec.inputs.items():
        if alias in weight_alias_skip:
            continue
        entry: dict[str, Any] = {}
        if isinstance(input_obj, FeatureInput):
            entry["rows"] = feature_digest(input_obj.feature_type_slug)
            if input_obj.grouped_by is not None:
                entry.update(
                    relationship_terms(
                        input_obj.feature_type_slug, input_obj.grouped_by
                    )
                )
        elif isinstance(input_obj, ObservationInput):
            if input_obj.feature_type_slug is None:
                raise _Unsupported("observation_missing_feature_type")
            if is_grid_layer(input_obj.feature_type_slug, input_obj.attribute_key):
                layer = cached(
                    ("digest_grid_layer", input_obj.attribute_key),
                    lambda o=input_obj: backend.grid_layers.digest(o.attribute_key),
                )
                if layer is None and input_obj.required:
                    raise _Unsupported("grid_layer_unavailable")
                entry["grid_layer"] = layer or "absent"
            elif (
                input_obj.projection in ("values", "values_with_nulls")
                and input_obj.grouped_by is None
            ):
                include_nulls = input_obj.projection == "values_with_nulls"
                entry["values"] = cached(
                    (
                        "digest_obs_values",
                        input_obj.attribute_key,
                        input_obj.feature_type_slug,
                        include_nulls,
                    ),
                    lambda o=input_obj, n=include_nulls: (
                        backend.observation.digest_current_values(
                            attribute_key=o.attribute_key,
                            feature_type_slug=o.feature_type_slug,
                            include_nulls=n,
                        )
                    ),
                )
            else:
                entry["rows"] = cached(
                    (
                        "digest_obs_rows",
                        input_obj.attribute_key,
                        input_obj.feature_type_slug,
                    ),
                    lambda o=input_obj: backend.observation.digest_current_observations(
                        attribute_key=o.attribute_key,
                        feature_type_slug=o.feature_type_slug,
                    ),
                )
                if input_obj.grouped_by is not None:
                    entry.update(
                        relationship_terms(
                            input_obj.feature_type_slug, input_obj.grouped_by
                        )
                    )
        elif isinstance(input_obj, FeatureAttributeInput):
            entry["attribute_values"] = cached(
                (
                    "digest_feat_attr",
                    input_obj.feature_type_slug,
                    input_obj.attribute_key,
                ),
                lambda o=input_obj: backend.feature.digest_current_feature_attribute(
                    feature_type_slug=o.feature_type_slug,
                    attribute_key=o.attribute_key,
                ),
            )
            if input_obj.grouped_by is not None:
                entry.update(
                    relationship_terms(
                        input_obj.feature_type_slug, input_obj.grouped_by
                    )
                )
        elif isinstance(input_obj, IndicatorResultInput):
            terms = _indicator_result_terms(
                spec,
                alias,
                input_obj,
                backend=backend,
                registry=registry,
                network_mode=network_mode,
                unavailable=unavailable,
                upstream_result_sets=upstream_result_sets,
                cached=cached,
                feature_digest=feature_digest,
                relationship_terms=relationship_terms,
            )
            if terms is None:
                return None
            entry = terms
        else:
            # An input shape this digest cannot describe bails to _Unsupported,
            # which means "recompute" — the safe direction.
            raise _Unsupported("unknown_input_kind")
        inputs_payload[alias] = entry

    return canonical_digest(
        {
            "reuse_key_schema": 2,
            "slug": spec.slug,
            "version": spec.version,
            "code_version": _input_fingerprint.indicator_code_version(spec),
            "scenario_id": None,
            "network_mode": network_mode,
            "params": params,
            "inputs": inputs_payload,
        }
    )


def _indicator_result_terms(
    spec: IndicatorSpec,
    alias: str,
    input_obj: IndicatorResultInput,
    *,
    backend: Any,
    registry: Any,
    network_mode: str | None,
    unavailable: set[str],
    upstream_result_sets: Mapping[str, IndicatorResultSetId] | None,
    cached: Any,
    feature_digest: Any,
    relationship_terms: Any,
) -> dict[str, Any] | None:
    """Digest terms for one upstream-result input, or ``None`` for full-path
    fallback (required dependency missing/unavailable — the full path owns
    the proper error)."""
    if input_obj.dependency_indicator_slug in unavailable:
        if not input_obj.required:
            return {"upstream": "unavailable"}
        _count("reuse_key_bail_upstream_unavailable_required")
        return None
    # Same binding the resolver performs; NOT cached in the run-scoped cache —
    # result sets are created during the phase and this must see them.
    upstream_rs = bound_upstream_result_set(
        backend,
        input_obj.dependency_indicator_slug,
        upstream_result_sets=upstream_result_sets,
        scenario_id=None,
        network_mode=network_mode,
    )
    if upstream_rs is None:
        if not input_obj.required:
            return {"upstream": "absent"}
        _count("reuse_key_bail_upstream_result_set_absent_required")
        return None
    # The values it stored, not its id and fingerprint: an upstream that
    # recomputes to the same values leaves this key alone (early cutoff).
    entry: dict[str, Any] = {"upstream": upstream_identity(upstream_rs)}
    if input_obj.grouped_by is not None:
        upstream_kernel = registry.get(input_obj.dependency_indicator_slug)
        child_type = upstream_kernel.__indicator_spec__.result_grain
        entry.update(relationship_terms(child_type, input_obj.grouped_by))
    if input_obj.aggregation == "weighted_mean":
        weight_obs = spec.inputs.get(input_obj.weight_input or "")
        if weight_obs is None or not isinstance(weight_obs, ObservationInput):
            raise _Unsupported("weight_input_not_observation")
        weight_type = weight_obs.feature_type_slug
        if weight_type is None:
            raise _Unsupported("weight_missing_feature_type")
        entry["weights"] = cached(
            ("digest_obs_rows", weight_obs.attribute_key, weight_type),
            lambda: backend.observation.digest_current_observations(
                attribute_key=weight_obs.attribute_key,
                feature_type_slug=weight_type,
            ),
        )
        if input_obj.weight_multiplier_input is not None:
            multiplier = spec.inputs.get(input_obj.weight_multiplier_input)
            if multiplier is None or not isinstance(multiplier, FeatureAttributeInput):
                raise _Unsupported("weight_multiplier_not_feature_attribute")
            entry["weight_multipliers"] = cached(
                ("digest_feat_attr", weight_type, multiplier.attribute_key),
                lambda: backend.feature.digest_current_feature_attribute(
                    feature_type_slug=weight_type,
                    attribute_key=multiplier.attribute_key,
                ),
            )
    return entry


__all__ = ["compute_reuse_key"]
