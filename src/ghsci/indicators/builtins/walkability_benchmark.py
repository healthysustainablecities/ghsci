"""Walkability z-score benchmark bootstrap (Layer A bundled data).

Per ``docs/architecture/M10_PLAN.md`` slice 10.5: the bundled 25-city
reference that ``sp_walkability_index`` (Family 3.3) can z-score its three
components against (``reference="benchmark"``, opt-in; the default,
``"within_city"``, is the city's own mean and spread, as legacy GHSCI's) and
that the all-cities walkability figures read. This module owns
the one-time bootstrap that lands the reference into the project
spatial DB:

1. Register a ``data_source`` with ``integration_role="reference_benchmark"``.
2. Upsert a ``benchmark`` ``feature_type`` (singleton).
3. Insert one ``benchmark`` feature row.
4. Insert ONE composite observation on that feature, keyed
   ``attribute_key="walkability_z_reference"``,
   ``value_type="object"``, ``value_json={component: {mean, sd}}``.
   Single-row composite (vs the legacy six-row layout) so the
   indicator's ``ObservationInput(attribute_key="walkability_z_reference")``
   resolves via exact-match against the worker's
   ``list_current_observations`` API — without that, the resolver
   feasibility filter silently excludes the walkability chain.

The bootstrap is **idempotent**: calling it twice produces no
duplicate rows (the source-record-ref + per-kind invariants in
the storage layer enforce this).

Bootstrap is **not** a loader (no DAG, no orchestration). It runs
on demand: apply provisioning calls it on every ingest, and tests
that exercise ``sp_walkability_index`` call it directly. Callers
may pass ``components`` to override the bundled values (there is no
per-project config field for this).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from typing import Any

import yaml

from ghsci.storage.ids import IngestionRunId, new_row_id
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite

_BUNDLED_PATH = ("ghsci.loaders.data", "walkability_benchmark_25city.yaml")
BENCHMARK_TYPE_SLUG = "benchmark"
_BENCHMARK_RECORD_REF = "walkability_25city_v1"
_ATTRIBUTE_PREFIX = "walkability_z_reference"

_REQUIRED_COMPONENTS = frozenset(
    ("pop_density", "intersection_density", "daily_living")
)
_REQUIRED_STATS = frozenset(("mean", "sd"))


class BenchmarkValidationError(ValueError):
    """Raised when bootstrap input fails contract validation.

    Bootstrap is the persistence boundary for benchmark statistics;
    invalid statistics (missing components, non-finite values,
    non-positive sd) would silently corrupt every downstream
    walkability score, so this fails fast BEFORE any rows are
    written.
    """


def _validate_components(components: dict[str, dict[str, float]]) -> None:
    """Reject malformed benchmark inputs before any write occurs."""
    import math

    if set(components) != _REQUIRED_COMPONENTS:
        missing = _REQUIRED_COMPONENTS - set(components)
        extra = set(components) - _REQUIRED_COMPONENTS
        raise BenchmarkValidationError(
            f"benchmark components must be exactly {sorted(_REQUIRED_COMPONENTS)!r}; "
            f"missing={sorted(missing)!r} extra={sorted(extra)!r}"
        )
    for component, stats in components.items():
        missing_stats = _REQUIRED_STATS - set(stats)
        if missing_stats:
            raise BenchmarkValidationError(
                f"benchmark component {component!r} missing stats "
                f"{sorted(missing_stats)!r} (require mean + sd)"
            )
        for stat_name, value in stats.items():
            if not math.isfinite(value):
                raise BenchmarkValidationError(
                    f"benchmark {component}.{stat_name}={value!r} is not finite"
                )
        if stats["sd"] <= 0:
            raise BenchmarkValidationError(
                f"benchmark {component}.sd={stats['sd']!r} must be > 0 "
                "(z-score denominator)"
            )


# Synthetic geometry for the singleton benchmark feature: a
# zero-area point at (0, 0). The benchmark feature is a logical
# anchor for observations, not a spatial entity. We use a
# valid POINT WKB so the canonical feature_type's point geometry
# constraint is satisfied without polluting any spatial query
# with a bogus polygon.
_BENCHMARK_GEOMETRY_WKB_HEX = "010100000000000000000000000000000000000000"  # POINT(0 0)


def load_bundled_benchmark() -> tuple[dict[str, dict[str, float]], str]:
    """Read the bundled YAML and return ``(components, precision)``
    where ``precision`` is the machine-readable provisional/exact
    flag from the YAML (defaults to ``'unspecified'`` if missing).
    """
    package, name = _BUNDLED_PATH
    text = resources.files(package).joinpath(name).read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    components: dict[str, dict[str, float]] = {}
    for component_name, stats in raw.get("components", {}).items():
        components[component_name] = {
            "mean": float(stats["mean"]),
            "sd": float(stats["sd"]),
        }
    precision = str(raw.get("precision", "unspecified"))
    return components, precision


@dataclass(frozen=True)
class Percentiles:
    """25-city p25 / p50 / p75 of one city-level access share (percent)."""

    p25: float
    p50: float
    p75: float


@dataclass(frozen=True)
class Threshold:
    """A neighbourhood threshold: ``value <relationship> criteria`` meets it."""

    relationship: str
    criteria: float


@dataclass(frozen=True)
class Reference25City:
    """The 25-city comparison values printed in legacy's spatial report.

    Verbatim legacy constants (see the bundled YAML for provenance);
    ``access`` and ``thresholds`` are keyed by indicator slug.
    """

    access: dict[str, Percentiles]
    thresholds: dict[str, Threshold]
    walkability_median: float


def load_25city_reference() -> Reference25City:
    """Read the report reference values from the bundled YAML."""
    package, name = _BUNDLED_PATH
    text = resources.files(package).joinpath(name).read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    return Reference25City(
        access={
            slug: Percentiles(float(p["p25"]), float(p["p50"]), float(p["p75"]))
            for slug, p in raw["access_reference"].items()
        },
        thresholds={
            slug: Threshold(str(t["relationship"]), float(t["criteria"]))
            for slug, t in raw["thresholds"].items()
        },
        walkability_median=float(raw["walkability_median"]),
    )


def bootstrap_walkability_benchmark(
    project_backend: Any,
    *,
    components: dict[str, dict[str, float]] | None = None,
    precision: str | None = None,
) -> Any:
    """Idempotently land the walkability benchmark into a project's
    spatial DB.

    Returns the benchmark feature row (whether newly inserted or
    already present). The caller passes ``components`` to override
    the bundled values (e.g. for tests that exercise edge cases or
    for projects with a regional-pool override).

    ``components`` is validated at entry: missing/extra components,
    missing stats, non-finite values, or non-positive sd raise
    ``BenchmarkValidationError`` BEFORE any rows are written. This
    prevents corrupted benchmarks from silently passing through to
    downstream walkability scores.

    ``precision`` (e.g. ``'provisional'`` / ``'exact'``) is recorded
    in the data_source row's ``upstream_version`` so operators and
    result consumers can detect whether they're running against
    refreshed-from-paper or approximate values. Bundled default is
    read from the YAML's ``precision`` field.
    """
    if components is None:
        loaded_components, loaded_precision = load_bundled_benchmark()
        components = loaded_components
        if precision is None:
            precision = loaded_precision
    elif precision is None:
        # Caller-supplied components without a precision flag —
        # default to "override" so it's distinguishable from the
        # bundled provisional value AND from a refreshed exact one.
        precision = "override"

    _validate_components(components)

    upstream_version = f"v1-{precision}"

    # Register the data source. ``register_or_get_source`` is
    # keyed on ``(slot_name, upstream_version)`` — a new
    # ``upstream_version`` (e.g. provisional → exact) creates a new
    # row, preserving the version history. The current
    # observations are then upserted under that new source_id;
    # ``bulk_upsert_current_observations`` retires the prior
    # is_current rows so consumers always see the version label
    # that matches the current observation values.
    source = project_backend.source_catalog.register_or_get_source(
        slot_name="walkability_benchmark",
        provider="ghsci_25city",
        # Bundled YAML is small and tabular in shape (component
        # name + mean + sd); the canonical storage_type enum
        # doesn't include a 'bundled' sentinel, so we record it
        # as tabular — the loader is the bootstrap, not a real
        # ingestion path.
        storage_type="tabular",
        integration_role="reference_benchmark",
        loader="walkability_benchmark_bootstrap",
        upstream_version=upstream_version,
        preset_id=None,
        citation={
            "title": "Boeing et al. 2022 - Spatial indicators of urban design and "
            "transport features for healthy and sustainable cities (25 cities)",
            "attribution": "Boeing G, Higgs C, Liu S, et al., Lancet Global Health",
            "license": "CC-BY-4.0",
            "citations": [
                "doi:10.1016/S2214-109X(22)00072-9",
            ],
        },
    )

    # Upsert the singleton benchmark feature_type.
    feature_type = project_backend.feature_type.upsert_feature_type(
        type_slug=BENCHMARK_TYPE_SLUG,
        name="Reference benchmark (singleton)",
        geometry_family="point",
    )

    # Idempotent insert: if a feature with this source_record_ref
    # already exists for this type, return it. Otherwise create.
    existing = project_backend.feature.list_current_features(
        feature_type_slug=BENCHMARK_TYPE_SLUG,
        scenario_id=None,
    )
    benchmark_feature = None
    for f in existing:
        if f.source_record_ref == _BENCHMARK_RECORD_REF:
            benchmark_feature = f
            break

    if benchmark_feature is None:
        # The bootstrap path runs at the single-writer-per-project
        # boundary, so allocating a fresh ingestion_run id is safe.
        feature_run = IngestionRunId(new_row_id())
        [benchmark_feature] = project_backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=feature_type.id,
                    type_slug=BENCHMARK_TYPE_SLUG,
                    source_id=source.id,
                    ingestion_run_id=feature_run,
                    geometry_wkb_hex=_BENCHMARK_GEOMETRY_WKB_HEX,
                    source_record_ref=_BENCHMARK_RECORD_REF,
                    valid_from=datetime.now(UTC),
                )
            ]
        )

    # Upsert ONE composite observation carrying all components.
    # value_json shape: {component_name: {"mean": float, "sd": float}}.
    # Single-row layout means the indicator's exact-match
    # ObservationInput(attribute_key="walkability_z_reference")
    # resolves via list_current_observations and the resolver
    # feasibility filter recognises it.
    obs_run = IngestionRunId(new_row_id())
    composite_value: dict[str, dict[str, float]] = {
        component: {"mean": float(stats["mean"]), "sd": float(stats["sd"])}
        for component, stats in components.items()
    }
    project_backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=benchmark_feature.id,
                attribute_key=_ATTRIBUTE_PREFIX,
                value_type="object",
                value_json=composite_value,
                source_id=source.id,
                ingestion_run_id=obs_run,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    return benchmark_feature


__all__ = [
    "BENCHMARK_TYPE_SLUG",
    "BenchmarkValidationError",
    "Percentiles",
    "Reference25City",
    "Threshold",
    "bootstrap_walkability_benchmark",
    "load_25city_reference",
    "load_bundled_benchmark",
]
