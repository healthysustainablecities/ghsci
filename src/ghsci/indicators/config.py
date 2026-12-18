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
    from ghsci.indicators.methodology import MethodologyPolicy
    from ghsci.settings.project_config import ProjectConfig


def effective_params_json(params: Any, policy: MethodologyPolicy) -> dict[str, Any]:
    """An indicator's settings identity: its validated params (the model, or the
    plain dict of a slug without one) as JSON, with the methodology merged in
    AFTER validation (param models are ``extra="forbid"``).

    ``methodology_policy`` is the SHA-256 of the rules themselves, not their
    name: a version's rules move under it (legacy_v4_16 gains one at every
    parity step), and ``methodology.py`` is out of the code identity because
    they are here. A non-default version is also named, as ``methodology``; its
    absence means ``legacy_v0``.

    The worker persists and keys on this; the phase fingerprints hash the same
    dict, so the two cannot disagree about what counts as a change."""
    from ghsci.indicators.methodology import DEFAULT_METHODOLOGY, policy_sha256

    params_json: dict[str, Any] = (
        params.model_dump(mode="json")
        if hasattr(params, "model_dump")
        else dict(params)
    )
    if policy.version != DEFAULT_METHODOLOGY:
        params_json["methodology"] = policy.version
    params_json["methodology_policy"] = policy_sha256(policy)
    return params_json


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
# entry for the same key wins. A generic field name (``scoring``, ``slope``)
# reaching an unrelated future params model would inherit the seed — name
# params accordingly.
_STREET_NETWORK_SEED_FIELD = "intersection_count_tolerance_m"

_HORIZON_FIELD = "accessibility_distance_m"


def _shared_horizon_pairs() -> tuple[tuple[str, str], ...]:
    from ghsci.indicators.builtins.destinations import (
        ROUTED,
        grid_access_slug,
        grid_distance_slug,
    )

    return tuple((grid_access_slug(d.key), grid_distance_slug(d.key)) for d in ROUTED)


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

    # The tolerance seed is unconditional (its None is meaningful — it
    # disables consolidation); the access-score seeds are skip-None (their
    # None means "no preference": nothing seeded, defaults apply, existing
    # results stay current — the worker hashes the full-defaults param dump,
    # so "no entry" and "entry equal to defaults" fingerprint identically).
    seed_values: dict[str, Any] = {
        _STREET_NETWORK_SEED_FIELD: (
            project_config.street_network.intersection_count_tolerance_m
        ),
    }
    if project_config.access_scores.scoring is not None:
        seed_values["scoring"] = project_config.access_scores.scoring
    if project_config.access_scores.slope is not None:
        seed_values["slope"] = project_config.access_scores.slope
    # Always seeded: its default (2000) equals every ``accessibility_distance_m``
    # default, so a default project fingerprints as if nothing were seeded.
    seed_values[_HORIZON_FIELD] = float(project_config.access_scores.search_limit_m)

    seeds: dict[str, dict[str, Any]] = {}
    for slug in slugs:
        model = indicator_registry.get_spec(slug).parameters_model
        if model is None:
            continue
        hit = {k: v for k, v in seed_values.items() if k in model.model_fields}
        if hit:
            seeds[slug] = hit

    # A grid score and its walking distance share one search, so one horizon:
    # either's override reaches the other; two different overrides are refused.
    for score, distance in _shared_horizon_pairs():
        score_horizon = overrides.get(score, {}).get(_HORIZON_FIELD)
        distance_horizon = overrides.get(distance, {}).get(_HORIZON_FIELD)
        if (
            score_horizon is not None
            and distance_horizon is not None
            and score_horizon != distance_horizon
        ):
            raise UnresolvableConfigError(
                f"indicators.overrides sets {_HORIZON_FIELD} to {score_horizon} on "
                f"{score!r} and to {distance_horizon} on {distance!r}; they share "
                "one search, so set one horizon (or the same value on both)."
            )
        source, target = (
            (score_horizon, distance)
            if score_horizon is not None
            else (distance_horizon, score)
        )
        if source is not None and target in slug_set:
            seeds.setdefault(target, {})[_HORIZON_FIELD] = source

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


def indicator_settings_identities(
    project_config: ProjectConfig,
) -> dict[str, dict[str, Any]]:
    """What each indicator the project computes is asked to compute, by slug:
    :func:`effective_params_json` of its project params (``indicator_params_by_slug``,
    validated as the worker validates them) under the project's methodology.

    Pure, against the catalog rather than the planner's schedulable set (which
    reads the project database): a slug the data cannot satisfy has the settings
    it would run with all the same. A disabled slug has none. Raises
    ``UnresolvableConfigError`` for settings no run could resolve either."""
    import ghsci.indicators.builtins  # noqa: F401 - the catalog the identities are over
    from ghsci._params import validate_params
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.methodology import resolve_methodology
    from ghsci.indicators.planner import catalog_execution_order

    policy = resolve_methodology(project_config.methodology)
    disabled = disabled_slugs(project_config)
    slugs = [slug for slug in catalog_execution_order() if slug not in disabled]
    params = indicator_params_by_slug(project_config, slugs)
    identities: dict[str, dict[str, Any]] = {}
    for slug in slugs:
        spec = indicator_registry.get(slug).__indicator_spec__  # type: ignore[attr-defined]

        def invalid(msg: str, slug: str = slug) -> Exception:
            return UnresolvableConfigError(
                f"indicator {slug!r} params failed validation: {msg}"
            )

        identities[slug] = effective_params_json(
            validate_params(
                spec.parameters_model, params.get(slug, {}), on_error=invalid
            ),
            policy,
        )
    return identities
