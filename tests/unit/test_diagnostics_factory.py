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
from ghsci.imagery.earth_engine_client import EarthEngineUnavailable
from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionError
from ghsci.redaction import Redactor
from ghsci.storage._crs_agreement import StorageCrsMismatchError
from ghsci.storage.duckdb import connection
from ghsci.storage.errors import (
    DatabaseInvalidatedError,
    DbLockedError,
    ExpectationSuiteFailed,
    ProjectDbUnavailableError,
    UnresolvableConfigError,
)
from ghsci.storage.project_lease import ProjectDbBusy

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
@pytest.mark.parametrize("busy", [DbLockedError, ProjectDbBusy])
def test_a_busy_project_database_is_retryable_and_says_so(
    tmp_path: Path, busy: type[ProjectDbUnavailableError]
) -> None:
    envelope = _factory(tmp_path).from_exception(
        busy("held"), component="loader.osm", operation="execute"
    )

    assert envelope.error_code == busy.code
    assert "temporarily in use" in envelope.user_message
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
            "NetworkLoader: no street left",
            context={"error_code": "osm_network_graph_empty"},
        ),
        component="loader.network",
        operation="execute",
    )

    assert envelope.error_code == "expectation_failure"
    assert envelope.error_subtype == "osm_network_graph_empty"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc", "component", "code", "subtype"),
    [
        # Whoever raised it, a map projection failure goes to Region.
        pytest.param(
            ValueError(
                "metric_crs EPSG:5635 (Spain - Canary Islands) does not cover this "
                "region (centroid lon=12.496°, lat=41.903°)"
            ),
            "loader.region",
            "unknown_error",
            "metric_crs_invalid",
            id="loader-coverage",
        ),
        pytest.param(
            UnresolvableConfigError(
                "metric_crs must be a projected (metric) CRS — Got 'EPSG:4326'"
            ),
            "loader.region",
            "unresolvable_config",
            "metric_crs_invalid",
            id="resolver-geographic",
        ),
        # A projection that measures well, but that the project database misreads.
        pytest.param(
            StorageCrsMismatchError(
                "metric_crs EPSG:10306 cannot be used for maps and downloads"
            ),
            "derived.sample_points",
            "unresolvable_config",
            "metric_crs_not_stored",
            id="storage-engine",
        ),
        # The fishnet's own projection is not the one Map projection sets.
        pytest.param(
            ValueError("aggregation.grid_crs EPSG:3857 (...) does not measure ..."),
            "loader.raster_grid",
            "unknown_error",
            None,
            id="fishnet-projection",
        ),
        pytest.param(
            ValueError(
                "indicator run rejected: street_network.profile='cycling'. Indicators "
                "can be calculated for walking only: set it to ghsci_pedestrian in the "
                "project file."
            ),
            "workflow",
            "unknown_error",
            "directed_network_profile",
            id="directed-profile",
        ),
        pytest.param(
            ValueError(
                "RasterGridLoader: region bounds (0.0, 0.0, 1.0, 1.0) don't intersect "
                "raster 'pop.tif'."
            ),
            "loader.population",
            "unknown_error",
            "population_source_invalid",
            id="population-misses-the-area",
        ),
        # The network and OSM extraction errors carry their own code.
        pytest.param(
            NetworkExtractionError(
                "OSM PBF coverage does not contain the network acquisition area",
                error_code="osm_source_coverage_insufficient",
            ),
            "loader.osm",
            "unknown_error",
            "osm_source_coverage_insufficient",
            id="extraction-error-unwrapped",
        ),
        pytest.param(
            UnresolvableConfigError(
                "indicators.overrides['walkability'] is invalid: bad value"
            ),
            "workflow",
            "unresolvable_config",
            "indicator_settings_invalid",
            id="invalid-override",
        ),
    ],
)
def test_the_subtype_names_the_setting_that_fixes_the_failure(
    tmp_path: Path, exc: Exception, component: str, code: str, subtype: str
) -> None:
    """The failure screen picks the settings page to open from the subtype."""
    envelope = _factory(tmp_path).from_exception(
        exc, component=component, operation="execute"
    )

    assert envelope.error_code == code
    assert envelope.error_subtype == subtype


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
@pytest.mark.parametrize("kind", ["connect", "timeout", "status", "osm_5xx", "file"])
def test_a_failed_download_has_its_own_code_and_says_so(
    tmp_path: Path, kind: str
) -> None:
    """A source that cannot be fetched is the most common real failure. It was
    filed as ``unknown_error`` with "An unexpected error stopped the build."."""
    import httpx

    from ghsci.loaders._download import DownloadHTTPError
    from ghsci.loaders.builtins.osm import _TransientOsmDownloadError

    request = httpx.Request("GET", "https://download.geofabrik.de/x.osm.pbf")
    exc: Exception = {
        "connect": httpx.ConnectError("connection refused", request=request),
        "timeout": httpx.ReadTimeout("timed out", request=request),
        "status": httpx.HTTPStatusError(
            "404", request=request, response=httpx.Response(404, request=request)
        ),
        "osm_5xx": _TransientOsmDownloadError("upstream returned HTTP 503"),
        "file": DownloadHTTPError("x failed: HTTP 503", status_code=503),
    }[kind]

    envelope = _factory(tmp_path).from_exception(
        exc, component="loader.osm", operation="execute"
    )

    assert envelope.error_code == "source_fetch_failed"
    assert "could not be downloaded" in envelope.user_message
    assert envelope.severity == "error"
    assert envelope.database_invalidated is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "source_access_denied"),
        (403, "source_access_denied"),
        (503, "source_unavailable"),
        (404, None),
        (None, "source_interrupted"),
    ],
)
def test_download_guidance_uses_the_cause_not_error_text(
    tmp_path: Path, status: int | None, reason: str | None
) -> None:
    import httpx

    from ghsci.loaders._download import DownloadHTTPError

    detail = "HTTP 403 https://private.invalid/feed"
    exc = (
        httpx.ReadError(detail)
        if status is None
        else DownloadHTTPError(detail, status_code=status)
    )
    failure = _factory(tmp_path).from_exception(
        exc, component="loader.gtfs", operation="download"
    )
    assert failure.error_code == "source_fetch_failed"
    assert failure.error_subtype == reason
    assert "private.invalid" not in failure.user_message


@pytest.mark.unit
@pytest.mark.parametrize("wrapped", [False, True])
def test_an_unusable_earth_engine_has_its_own_code_and_says_so(
    tmp_path: Path, wrapped: bool
) -> None:
    exc: Exception = EarthEngineUnavailable("Earth Engine is not configured")
    if wrapped:
        outer = ExpectationSuiteFailed("HeatLoader: no image")
        outer.__cause__ = exc
        exc = outer

    envelope = _factory(tmp_path).from_exception(
        exc, component="loader.urban_heat", operation="execute"
    )

    assert envelope.error_code == "earth_engine_unavailable"
    assert envelope.user_message == (
        "Satellite images could not be read from Google Earth Engine, so the green "
        "space or heat results that depend on it were not measured. Ask whoever runs "
        "the server to check the Earth Engine account and its quota, then run again."
    )
    assert envelope.retryable is False
