"""Build a ``FailureEnvelope`` from a live exception.

Several failure boundaries exist where no ``Orchestrator`` does — the apply
worker opens the project database *before* constructing one, and the parent's
reaper handles native crashes from a different process entirely. So envelope construction is a
standalone collaborator, injected, rather than a method on the orchestrator.

**This code runs inside handlers of last resort**, which sets its hardest
requirement: ``from_exception`` must not raise. A failure here would replace the
failure being reported — losing the diagnosis at the exact moment it matters
most. Every fallible step is therefore individually contained, and degrades to a
usable envelope rather than propagating.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from ghsci.redaction import Redactor
from ghsci.storage.errors import ProjectDbUnavailableError, StorageError
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.incident import FailureEnvelope

__all__ = ["FailureEnvelopeFactory", "FailureRole"]

_log = logging.getLogger(__name__)

FailureRole = Literal["default", "invalidation_root", "invalidation_consequence"]

_UNKNOWN_CODE = "unknown_error"

_FETCH_CODE = "source_fetch_failed"
# What a failed download says when it is not an HTTP library's own error: the OSM
# loader's ``_TransientOsmDownloadError`` (a 5xx or a 429), and the population
# fetch where a server that is down answers 200 with a web page instead of the
# file. Matched by text because that fetch is in the raster loader's code identity:
# a typed error there would recompute every project.
_FETCH_MESSAGES = (
    "upstream returned HTTP ",
    "The population data service is unavailable",
    " did not download as a GeoTIFF",
)

_EARTH_ENGINE_CODE = "earth_engine_unavailable"

_BUSY_MESSAGE = "The project database is temporarily in use. Try again shortly."

_USER_MESSAGES = {
    "db_invalidated": (
        "Project storage stopped safely while saving a step. Your project "
        "configuration and uploaded sources are unchanged. The project's derived "
        "data must be rebuilt."
    ),
    "db_invalidated_consequence": (
        "This step could not finish because the project's storage had already stopped."
    ),
    "expectation_failure": (
        "A data check did not pass: a step produced fewer records than this "
        "project requires."
    ),
    "unresolvable_config": (
        "The build configuration is incomplete or inconsistent. Edit the project "
        "settings and try again."
    ),
    _FETCH_CODE: (
        "A data source could not be downloaded: its server did not answer, "
        "refused the request or sent something else, or the connection dropped. "
        "Nothing was changed. Run the analysis again; if it fails again, the source may have moved or its "
        "server may be down."
    ),
    _EARTH_ENGINE_CODE: (
        "Satellite images could not be read from Google Earth Engine, so the green "
        "space or heat results that depend on it were not measured. Ask whoever runs "
        "the server to check the Earth Engine account and its quota, then run again."
    ),
    "worker_process_crash": (
        "The build stopped unexpectedly before it could report a result. Contact "
        "your operator."
    ),
}

_DEFAULT_USER_MESSAGE = "An unexpected error stopped the build."

# ponytail: settings refusals raised as plain errors where a typed code would
# change a code identity, matched by message prefix: the map-projection checks
# (``roi._geometry``, a loader dependency, and the resolver), the population
# raster's coverage checks (the raster grid loader), the indicator planner's
# directed-profile check and the indicator settings checks
# (``indicators.planner`` and ``indicators.config``, in the indicators'
# shared-core hash). Give them a code when that code changes anyway.
_MESSAGE_SUBTYPES = (
    ("metric_crs ", "metric_crs_invalid"),
    ("CustomAreasLoader: ", "custom_areas_source_invalid"),
    ("RasterGridLoader: region bounds ", "population_source_invalid"),
    ("RasterGridLoader: grid cell ", "population_source_invalid"),
    ("indicator run rejected: street_network.profile=", "directed_network_profile"),
    ("indicators.overrides", "indicator_settings_invalid"),
)


class FailureEnvelopeFactory:
    """Turns a caught exception into a persistable, servable failure record."""

    def __init__(
        self,
        *,
        redactor: Redactor,
        runtime_manifest: Callable[[], dict[str, str]],
        diagnostics_log_uri: str | None = None,
    ) -> None:
        self._redactor = redactor
        self._runtime_manifest = runtime_manifest
        self._diagnostics_log_uri = diagnostics_log_uri

    def from_exception(
        self,
        exc: BaseException,
        *,
        component: str,
        operation: str,
        role: FailureRole = "default",
        diagnostic_context: dict[str, Any] | None = None,
    ) -> FailureEnvelope:
        """Classify, redact, stamp and log — without ever raising.

        The traceback is logged **here** rather than left to an outer handler.
        Once the orchestrator catches ``DatabaseInvalidatedError`` to fail-stop,
        the worker's outer crash guard never sees it, so the traceback for the
        failure that most needs one would otherwise be lost entirely.
        """
        code, severity, invalidated, retryable = self._classify(exc, role)
        summary = self._summarize(exc)
        incident_id = str(new_row_id())

        try:
            _log.exception(
                "failure captured",
                extra={
                    "incident_id": incident_id,
                    "component": component,
                    "operation": operation,
                    "database_invalidated": invalidated,
                },
            )
        except Exception:  # noqa: BLE001 - logging must not become the failure
            pass

        return FailureEnvelope(
            incident_id=incident_id,
            error_code=code,
            error_subtype=self._subtype(exc, code),
            severity=severity,
            retryable=retryable,
            database_invalidated=invalidated,
            component=component,
            operation=operation,
            user_message=_BUSY_MESSAGE
            if retryable
            else _USER_MESSAGES.get(code, _DEFAULT_USER_MESSAGE),
            technical_summary=summary,
            runtime_versions=self._manifest(),
            diagnostic_context=self._context(exc, diagnostic_context),
            occurred_at=datetime.now(UTC),
            log_artifact_uri=self._diagnostics_log_uri,
        )

    # --- internals, each independently contained ----------------------

    def _classify(
        self, exc: BaseException, role: FailureRole
    ) -> tuple[str, Literal["error", "fatal"], bool, bool]:
        """Resolve code / severity / flags.

        The ``default`` role **respects classification**: an invalidating failure
        is fatal even when the caller passed no role. That matters because
        project-open, migration and outer-boundary failures all arrive without an
        explicit role — if ``default`` forced ``error`` they would be filed as
        ``unknown_error`` and the UI would offer "contact operator" instead of
        the rebuild action the user actually needs. Only the explicitly selected
        consequence role downgrades an invalidating failure.
        """
        if role == "invalidation_consequence":
            return "db_invalidated_consequence", "error", True, False
        if role == "invalidation_root":
            return "db_invalidated", "fatal", True, False

        code = _UNKNOWN_CODE
        if self._is_earth_engine(exc):
            code = _EARTH_ENGINE_CODE
        elif isinstance(exc, StorageError):
            code = getattr(exc, "code", _UNKNOWN_CODE)
        elif self._is_fetch_failure(exc):
            code = _FETCH_CODE
        if self._is_invalidated(exc):
            return "db_invalidated", "fatal", True, False
        # The one transient failure: the same operation, unchanged, succeeds once
        # the other process lets go. Everything else would only fail again.
        return code, "error", False, isinstance(exc, ProjectDbUnavailableError)

    def _is_invalidated(self, exc: BaseException) -> bool:
        try:
            # Imported lazily: this module is domain-side and must not pull the
            # DuckDB adapter into its import graph at module scope.
            from ghsci.storage.duckdb.connection import (  # noqa: PLC0415
                classify_duckdb_error,
            )

            return classify_duckdb_error(exc) == "invalidated"
        except Exception:  # noqa: BLE001
            return False

    def _is_earth_engine(self, exc: BaseException) -> bool:
        """Earth Engine could not be used, raised directly or ``from`` it."""
        try:
            from ghsci.imagery.earth_engine_client import (  # noqa: PLC0415 - as above
                EarthEngineUnavailable,
            )

            cause: BaseException | None = exc
            seen: set[int] = set()
            while cause is not None and id(cause) not in seen:
                if isinstance(cause, EarthEngineUnavailable):
                    return True
                seen.add(id(cause))
                cause = cause.__cause__
            return False
        except Exception:  # noqa: BLE001
            return False

    def _is_fetch_failure(self, exc: BaseException) -> bool:
        """A download that failed in transport or was refused by its server,
        which no loader gives a code."""
        try:
            import httpx  # noqa: PLC0415 - as the DuckDB import above

            from ghsci.loaders._download import DownloadHTTPError  # noqa: PLC0415

            if isinstance(exc, (httpx.HTTPError, DownloadHTTPError)):
                return True
            text = str(exc)
            return any(message in text for message in _FETCH_MESSAGES)
        except Exception:  # noqa: BLE001
            return False

    def _subtype(self, exc: BaseException, code: str) -> str | None:
        try:
            # A loader names its own failure in the context of the expectation
            # failure it raises (``osm_network_graph_empty``, ``value_out_of_range``):
            # the code is ``expectation_failure`` for all of them, and only this
            # tells the UI which setting fixes it.
            carried = getattr(exc, "context", None)
            if isinstance(carried, dict) and isinstance(carried.get("error_code"), str):
                return str(carried["error_code"])
            # The network and OSM extraction errors name themselves, and reach
            # here unwrapped when raised outside the loaders' expectation checks.
            own = getattr(exc, "error_code", None)
            if isinstance(own, str):
                return own
            if code == _FETCH_CODE:
                import httpx  # noqa: PLC0415

                from ghsci.loaders._download import DownloadHTTPError  # noqa: PLC0415

                if isinstance(
                    exc,
                    (
                        httpx.NetworkError,
                        httpx.TimeoutException,
                        httpx.RemoteProtocolError,
                    ),
                ):
                    return "source_interrupted"
                if isinstance(exc, (DownloadHTTPError, httpx.HTTPStatusError)):
                    status = (
                        exc.status_code
                        if isinstance(exc, DownloadHTTPError)
                        else exc.response.status_code
                    )
                    if status in (401, 403):
                        return "source_access_denied"
                    if status == 429 or 500 <= status < 600:
                        return "source_unavailable"
            text = str(exc)
            for prefix, subtype in _MESSAGE_SUBTYPES:
                if text.startswith(prefix):
                    return subtype
            from ghsci.storage.duckdb.connection import fatal_subtype  # noqa: PLC0415

            return fatal_subtype(exc)
        except Exception:  # noqa: BLE001
            return None

    def _summarize(self, exc: BaseException) -> str:
        try:
            return self._redactor.text(f"{type(exc).__name__}: {exc}")[:2000]
        except Exception:  # noqa: BLE001
            return type(exc).__name__

    def _manifest(self) -> dict[str, str]:
        """A failing manifest degrades to a minimal one.

        The manifest reads DuckDB state, and DuckDB is precisely what may be
        broken when this runs.
        """
        try:
            return self._runtime_manifest()
        except Exception as exc:  # noqa: BLE001
            return {"duckdb": "unknown", "manifest_error": type(exc).__name__}

    def _context(
        self, exc: BaseException, extra: dict[str, Any] | None
    ) -> dict[str, Any]:
        context: dict[str, Any] = {"exception_type": type(exc).__name__}
        notes = getattr(exc, "__notes__", None)
        if notes:
            context["notes"] = list(notes)
        # A StorageError carries the structured detail gathered where the failure
        # happened — for a lock conflict, which process holds the file. Dropping it
        # here left the incident saying only "db_locked", which tells an operator
        # what went wrong but not who to look at. Merged before `extra` so an
        # explicit caller-supplied value still wins, and before redaction so it is
        # scrubbed on the same terms as everything else.
        carried = getattr(exc, "context", None)
        if isinstance(carried, dict):
            context.update(carried)
        if extra:
            context.update(extra)
        try:
            redacted = self._redactor.json_value(context)
        except Exception:  # noqa: BLE001
            return {"exception_type": type(exc).__name__}
        return redacted if isinstance(redacted, dict) else {}
