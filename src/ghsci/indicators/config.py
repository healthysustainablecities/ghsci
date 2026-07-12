"""Resolve ``project_config.indicators`` (per-indicator config) against the
registry — the indicator-side analogue of the loaders' ``params_by_role``.

Kept out of ``settings`` (which must not import the indicator registry) and out
of any single builtin module (this is generic over ALL indicators, not just
accessibility). Used by ``resolve_indicator_run_args``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from ghsci.storage.errors import UnresolvableConfigError

if TYPE_CHECKING:
    from ghsci.settings.project_config import ProjectConfig


def disabled_slugs(project_config: ProjectConfig) -> set[str]:
    """Validated ``indicators.disabled`` set. The planner treats these as
    unschedulable, so composites whose required dependency is disabled cascade
    out of the run instead of failing at compute (or silently consuming a
    frozen prior result). Validates that every disabled slug is real (a typo
    would silently keep computing the slug otherwise)."""
    from ghsci.indicators import indicator_registry

    disabled = set(project_config.indicators.disabled)
    if disabled:
        unknown = {s for s in disabled if s not in indicator_registry}
        if unknown:
            raise UnresolvableConfigError(
                f"indicators.disabled references unknown slug(s) {sorted(unknown)}"
            )
    return disabled


# Thematic config values seeded into every schedulable indicator whose
# parameters model declares the field (by name — no hardcoded slug list, so a
# new indicator adopting the param picks up the seed automatically). Seeds sit
# UNDER per-slug ``indicators.overrides`` in the merge: an explicit override
# entry for the same key wins.
_STREET_NETWORK_SEED_FIELD = "intersection_count_tolerance_m"


def indicator_params_by_slug(
    project_config: ProjectConfig, slugs: list[str]
) -> dict[str, dict[str, Any]]:
    """``{slug: params}`` for every schedulable slug that carries a project
    override or a thematic-config seed (``street_network.intersection_count_
    tolerance_m`` → every slug whose parameters model declares that field).
    Each merged param set is validated against that indicator's ``parameters``
    model (so an unknown param name or bad value fails here, at plan time, not
    mid-dispatch) and merged over the model defaults — the defaults reproduce
    the published methodology, so an absent override → published behaviour.
    Slugs without an override or seed get no entry (the worker runs them on
    spec defaults).
    """
    from ghsci.indicators import indicator_registry

    overrides = project_config.indicators.overrides
    slug_set = set(slugs)

    unknown = set(overrides) - slug_set
    if unknown:
        raise UnresolvableConfigError(
            f"indicators.overrides references non-schedulable indicator slug(s) "
            f"{sorted(unknown)} (not in this run's catalog / disabled / not "
            "produced by the prior ingest)."
        )

    seed_value = project_config.street_network.intersection_count_tolerance_m
    seeds: dict[str, dict[str, Any]] = {}
    for slug in slugs:
        model = indicator_registry.get_spec(slug).parameters_model
        if model is not None and _STREET_NETWORK_SEED_FIELD in model.model_fields:
            seeds[slug] = {_STREET_NETWORK_SEED_FIELD: seed_value}

    out: dict[str, dict[str, Any]] = {}
    for slug in sorted(set(seeds) | set(overrides)):
        override = overrides.get(slug)
        spec = indicator_registry.get_spec(slug)
        model = spec.parameters_model
        if model is None:
            # Only reachable via an explicit override (seeds require a model).
            raise UnresolvableConfigError(
                f"indicator {slug!r} takes no parameters, but an override "
                f"{sorted(override or {})} was given."
            )
        merged = {**seeds.get(slug, {}), **(override or {})}
        try:
            # Pydantic validates the merged keys/values against the model
            # (``extra='forbid'`` → unknown param error) and fills defaults for
            # everything unspecified — yielding the full, validated param set.
            out[slug] = model(**merged).model_dump(mode="json")
        except ValidationError as exc:
            raise UnresolvableConfigError(
                f"indicators.overrides[{slug!r}] is invalid: {exc}"
            ) from exc
    return out
