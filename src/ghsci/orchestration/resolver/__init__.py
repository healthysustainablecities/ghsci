"""Resolve a project's config into orchestrator arguments.

Decomposed into cohesive modules (was one 1400-line file):

- ``source_canonicalization`` — pure: validate the apply config, stage
  operator-supplied source files, compute canonical per-source params.
- ``apply_provisioning`` — side-effecting: idempotent feature-type + source
  provisioning, returning a ``Provisioned`` value (the ids).
- ``apply_resolution`` — pure: shape the loader ``params_by_role`` from the
  provisioned ids + canonical params into ``ResolvedApplyArgs``.

The indicator planner (``resolve_indicator_run_args`` for ``indicator_only``
runs) lives in ``ghsci.indicators.planner`` (it serves the indicator catalog,
not the apply chain); it is re-exported here for back-compat.

``UnresolvableConfigError`` now lives in ``ghsci.storage.errors`` (so the shared
``ghsci.uploads`` staging helpers can raise it without importing the resolver);
re-exported here so existing
``from ghsci.orchestration.resolver import UnresolvableConfigError`` callers
keep working.
"""

from __future__ import annotations

from ghsci.indicators.planner import (
    IndicatorRunArgs,
    _resolve_schedulable_indicator_slugs,
    resolve_analysis_indicator_run_args,
    resolve_indicator_run_args,
)
from ghsci.orchestration.resolver.apply_provisioning import (
    Provisioned,
    provision_apply,
)
from ghsci.orchestration.resolver.apply_resolution import (
    ResolvedApplyArgs,
    resolve_apply_args,
)
from ghsci.orchestration.resolver.source_canonicalization import (
    StaticApplyConfigResult,
    validate_static_apply_config,
)
from ghsci.storage.errors import (
    UnresolvableConfigError as UnresolvableConfigError,  # explicit re-export
)

__all__ = [
    "IndicatorRunArgs",
    "Provisioned",
    "ResolvedApplyArgs",
    "StaticApplyConfigResult",
    "UnresolvableConfigError",
    "_resolve_schedulable_indicator_slugs",
    "provision_apply",
    "resolve_apply_args",
    "resolve_analysis_indicator_run_args",
    "resolve_indicator_run_args",
    "validate_static_apply_config",
]
