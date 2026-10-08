"""Tier 2 — failure envelopes are built correctly, and building one never fails.

Two properties matter here and neither is obvious from reading the factory:

1. The ``default`` role must RESPECT classification. Project-open, migration and
   outer-boundary failures all arrive without an explicit role — if ``default``
   forced ``error`` severity they would be filed as ``unknown_error`` and the UI
   would offer "contact operator" instead of the rebuild action the user needs.

2. ``from_exception`` runs inside handlers of last resort, so it must not raise.
   A failure there would replace the failure being reported, losing the
   diagnosis exactly when it matters most.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.redaction import Redactor
from ghsci.storage.duckdb import connection
from ghsci.storage.errors import (
    DatabaseInvalidatedError,
    DbLockedError,
    ExpectationSuiteFailed,
    UnresolvableConfigError,
)

_FatalException = connection.duckdb.FatalException


def _factory(tmp_path: Path, **kwargs: object) -> FailureEnvelopeFactory:
    return FailureEnvelopeFactory(
        redactor=Redactor(tmp_path),
        runtime_manifest=kwargs.pop("runtime_manifest", lambda: {"duckdb": "1.5.5"}),  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.unit
def test_default_role_treats_a_raw_duckdb_fatal_as_fatal(tmp_path: Path) -> None:
    """The path project-open, migrations and the worker crash guard all take."""
    envelope = _factory(tmp_path).from_exception(
        _FatalException("FATAL Error: instance invalidated"),
        component="worker",
        operation="open_project",
    )

    assert envelope.error_code == "db_invalidated"
    assert envelope.severity == "fatal"
    assert envelope.database_invalidated is True
    assert envelope.retryable is False


@pytest.mark.unit
def test_default_role_treats_a_typed_invalidation_as_fatal(tmp_path: Path) -> None:
    envelope = _factory(tmp_path).from_exception(
        DatabaseInvalidatedError("connection was invalidated"),
        component="loader.sample_point",
        operation="execute",
    )

    assert envelope.error_code == "db_invalidated"
    assert envelope.severity == "fatal"


@pytest.mark.unit
def test_consequence_role_downgrades_only_when_explicitly_asked(
    tmp_path: Path,
) -> None:
    """Later in-flight tasks hit the SAME dead connection as the first one.

    Filing them as fatals too would leave the run with several equally-plausible
    root causes, so they are recorded as consequences — but only because the
    caller, which knows a root already exists, said so.
    """
    envelope = _factory(tmp_path).from_exception(
        DatabaseInvalidatedError("connection was invalidated"),
        component="indicator.walkability",
        operation="compute",
        role="invalidation_consequence",
    )

    assert envelope.error_code == "db_invalidated_consequence"
    assert envelope.severity == "error"
    assert envelope.database_invalidated is True
    assert envelope.retryable is False


@pytest.mark.unit
def test_ordinary_storage_error_keeps_its_stable_code(tmp_path: Path) -> None:
    envelope = _factory(tmp_path).from_exception(
        DbLockedError("locked"), component="loader.osm", operation="execute"
    )

    assert envelope.error_code == "db_locked"
    assert envelope.severity == "error"
    assert envelope.database_invalidated is False
    assert envelope.retryable is True  # the one genuinely transient case


@pytest.mark.unit
def test_unknown_exception_gets_the_fallback_code(tmp_path: Path) -> None:
    envelope = _factory(tmp_path).from_exception(
        ValueError("something odd"), component="loader.osm", operation="execute"
    )

    assert envelope.error_code == "unknown_error"
    assert envelope.severity == "error"
    assert envelope.database_invalidated is False


@pytest.mark.unit
def test_geometry_signature_is_recorded_as_subtype_not_as_the_code(
    tmp_path: Path,
) -> None:
    """The signature narrows WHY a fatal happened; it never decides THAT one did."""
    envelope = _factory(tmp_path).from_exception(
        _FatalException(
            "FATAL Error: Failed to create checkpoint because of error: "
            "Unsupported geometry type in legacy geometry"
        ),
        component="loader.sample_point",
        operation="execute",
    )

    assert envelope.error_code == "db_invalidated"
    assert envelope.error_subtype == "geometry_shredding_checkpoint"


@pytest.mark.unit
def test_a_loader_code_carried_by_an_expectation_failure_is_the_subtype(
    tmp_path: Path,
) -> None:
    """The failure screen picks the setting that fixes it from this subtype."""
    envelope = _factory(tmp_path).from_exception(
        ExpectationSuiteFailed(
            "NetworkLoader: too many nodes",
            context={"error_code": "legacy_fold_too_large", "limit": 1_500_000},
        ),
        component="loader.network",
        operation="execute",
    )

    assert envelope.error_code == "expectation_failure"
    assert envelope.error_subtype == "legacy_fold_too_large"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc", "code"),
    [
        pytest.param(
            ValueError(
                "metric_crs EPSG:5635 (Spain - Canary Islands) does not cover this "
                "region (centroid lon=12.496°, lat=41.903°)"
            ),
            "unknown_error",
            id="loader-coverage",
        ),
        pytest.param(
            UnresolvableConfigError(
                "metric_crs must be a projected (metric) CRS — Got 'EPSG:4326'"
            ),
            "unresolvable_config",
            id="resolver-geographic",
        ),
    ],
)
def test_a_map_projection_failure_is_named_whoever_raised_it(
    tmp_path: Path, exc: Exception, code: str
) -> None:
    """The failure screen sends both to Region."""
    envelope = _factory(tmp_path).from_exception(
        exc, component="loader.region", operation="execute"
    )

    assert envelope.error_code == code
    assert envelope.error_subtype == "metric_crs_invalid"


@pytest.mark.unit
def test_an_indicator_run_refused_for_a_directed_profile_is_named(
    tmp_path: Path,
) -> None:
    """The failure screen sends it to Street network."""
    envelope = _factory(tmp_path).from_exception(
        ValueError(
            "indicator run rejected: street_network.profile='cycling' is a "
            "DIRECTED profile and the accessibility engine routes undirected"
        ),
        component="workflow",
        operation="launch:indicator_computation",
    )

    assert envelope.error_code == "unknown_error"
    assert envelope.error_subtype == "directed_network_profile"


@pytest.mark.unit
def test_technical_summary_is_redacted(tmp_path: Path) -> None:
    envelope = _factory(tmp_path).from_exception(
        ValueError(
            f"failed reading {tmp_path}/projects/x/project.duckdb?api_key=SEKRIT"
        ),
        component="loader.gtfs",
        operation="execute",
    )

    assert "SEKRIT" not in envelope.technical_summary
    assert str(tmp_path) not in envelope.technical_summary


@pytest.mark.unit
def test_from_exception_survives_a_broken_runtime_manifest(tmp_path: Path) -> None:
    """The manifest reads DuckDB state — and DuckDB is exactly what may be broken
    when this runs. A degraded manifest beats no envelope."""

    def boom() -> dict[str, str]:
        raise RuntimeError("duckdb is gone")

    envelope = _factory(tmp_path, runtime_manifest=boom).from_exception(
        ValueError("original failure"), component="worker", operation="run"
    )

    assert envelope.runtime_versions["duckdb"] == "unknown"
    assert envelope.runtime_versions["manifest_error"] == "RuntimeError"
    assert "original failure" in envelope.technical_summary


@pytest.mark.unit
def test_from_exception_survives_a_broken_redactor(tmp_path: Path) -> None:
    class _BrokenRedactor(Redactor):
        def text(self, value: str) -> str:
            raise RuntimeError("redactor exploded")

        def json_value(self, value: object) -> object:
            raise RuntimeError("redactor exploded")

    factory = FailureEnvelopeFactory(
        redactor=_BrokenRedactor(tmp_path),
        runtime_manifest=lambda: {"duckdb": "1.5.5"},
    )

    envelope = factory.from_exception(
        ValueError("original failure"), component="worker", operation="run"
    )

    # Degraded, but present — and crucially it did not raise.
    assert envelope.technical_summary == "ValueError"
    assert envelope.diagnostic_context["exception_type"] == "ValueError"


@pytest.mark.unit
def test_exception_notes_are_carried_into_diagnostic_context(tmp_path: Path) -> None:
    """Secondary failures attached by ``atomic()`` survive into the record."""
    exc = ValueError("original failure")
    exc.add_note("rollback also failed: RuntimeError: gone")

    envelope = _factory(tmp_path).from_exception(
        exc, component="loader.osm", operation="execute"
    )

    assert any(
        "rollback also failed" in n for n in envelope.diagnostic_context["notes"]
    )


@pytest.mark.unit
def test_incident_ids_are_unique_per_failure(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    first = factory.from_exception(ValueError("a"), component="c", operation="o")
    second = factory.from_exception(ValueError("b"), component="c", operation="o")

    assert first.incident_id != second.incident_id


@pytest.mark.unit
def test_a_population_raster_that_misses_the_study_area_is_named(
    tmp_path: Path,
) -> None:
    """The failure screen sends it to Population."""
    envelope = _factory(tmp_path).from_exception(
        ValueError(
            "RasterGridLoader: region bounds (0.0, 0.0, 1.0, 1.0) don't intersect "
            "raster 'pop.tif'."
        ),
        component="loader.population",
        operation="execute",
    )

    assert envelope.error_subtype == "population_source_invalid"


@pytest.mark.unit
def test_an_extraction_error_raised_unwrapped_names_itself(tmp_path: Path) -> None:
    """The network and OSM extraction errors carry their own code."""
    from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionError

    envelope = _factory(tmp_path).from_exception(
        NetworkExtractionError(
            "OSM PBF coverage does not contain the network acquisition area",
            error_code="osm_source_coverage_insufficient",
        ),
        component="loader.osm",
        operation="execute",
    )

    assert envelope.error_subtype == "osm_source_coverage_insufficient"


@pytest.mark.unit
@pytest.mark.parametrize(
    "message",
    [
        "indicators.disabled references unknown slug(s) ['walkability_x']",
        "indicators.overrides['walkability'] is invalid: bad value",
    ],
)
def test_an_indicator_settings_refusal_is_named(tmp_path: Path, message: str) -> None:
    """The failure screen sends it to Indicators."""
    envelope = _factory(tmp_path).from_exception(
        UnresolvableConfigError(message), component="workflow", operation="launch"
    )

    assert envelope.error_subtype == "indicator_settings_invalid"
