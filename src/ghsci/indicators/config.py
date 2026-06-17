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


def filter_disabled(slugs: list[str], project_config: ProjectConfig) -> list[str]:
    """Drop slugs the project turned off via ``indicators.disabled`` (variant
    selection). Order preserved. Validates that every disabled slug is real
    (a typo would silently keep computing the slug otherwise)."""
    from ghsci.indicators import indicator_registry

    disabled = set(project_config.indicators.disabled)
    if disabled:
        unknown = {s for s in disabled if s not in indicator_registry}
        if unknown:
            raise UnresolvableConfigError(
                f"indicators.disabled references unknown slug(s) {sorted(unknown)}"
            )
    return [s for s in slugs if s not in disabled]


def indicator_params_by_slug(
    project_config: ProjectConfig, slugs: list[str]
) -> dict[str, dict[str, Any]]:
    """``{slug: params}`` for every schedulable slug that carries a project
    override. Each override is validated against that indicator's
    ``parameters`` model (so an unknown param name or bad value fails here, at
    plan time, not mid-dispatch) and merged over the model defaults — the
    defaults reproduce the published methodology, so an absent override →
    published behaviour. Slugs without an override get no entry (the worker runs
    them on spec defaults).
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

    out: dict[str, dict[str, Any]] = {}
    for slug, override in overrides.items():
        spec = indicator_registry.get_spec(slug)
        model = spec.parameters_model
        if model is None:
            raise UnresolvableConfigError(
                f"indicator {slug!r} takes no parameters, but an override "
                f"{sorted(override)} was given."
            )
        try:
            # Pydantic validates the override keys/values against the model
            # (``extra='forbid'`` → unknown param error) and fills defaults for
            # everything unspecified — yielding the full, validated param set.
            out[slug] = model(**override).model_dump(mode="json")
        except ValidationError as exc:
            raise UnresolvableConfigError(
                f"indicators.overrides[{slug!r}] is invalid: {exc}"
            ) from exc
    return out
