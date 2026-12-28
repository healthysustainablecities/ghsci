"""Storage-layer typed errors.

One exception class per stable error code. Mappings follow
``docs/architecture/17_API_DESIGN.md`` "Error contract": every
class carries a class-level ``code`` (machine-readable, stable,
1:1 with the problem+json ``code`` extension), an HTTP ``status``
hint, and an optional ``context`` dict surfaced to clients via the
problem+json ``context`` extension.

Domain code raises these from repository methods; the central
FastAPI handler in ``ghsci.api.errors`` translates them.
"""

from __future__ import annotations

from typing import Any


class StorageError(Exception):
    """Base for typed repository errors.

    Subclasses set ``code``, ``status``, and (optionally) build a
    structured ``context`` dict at construction time.
    """

    code: str = "storage_error"
    status: int = 500

    def __init__(
        self,
        message: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.context: dict[str, Any] = context or {}


# --- 400 Bad Request -------------------------------------------------


class UnresolvableConfigError(StorageError):
    """Raised when the project config can't be turned into an apply
    plan (e.g. an unsupported region kind, missing required params).
    v1's API surface maps this to RFC 9457 400 ``unresolvable_config``.

    Lives here (not in the resolver) so the shared upload-staging
    helpers in ``ghsci.uploads`` can raise it without importing the
    resolver — the resolver re-exports the name for back-compat."""

    code = "unresolvable_config"


# --- 409 Conflict ----------------------------------------------------


class DuplicateRunError(StorageError):
    """``indicator_result_set`` partial-uniqueness violation.

    Raised by ``IndicatorResultRepository.open_result_set`` when an
    open or successful result_set already exists for the same
    ``(indicator_slug, input_fingerprint, scenario_id)`` tuple.
    """

    code = "duplicate_run"
    status = 409


class DuplicateIngestionError(StorageError):
    """``catalog.ingestion_run`` idempotency-key collision.

    Raised by ``IngestionRunRepository.start_ingestion_run`` when a running or
    successful row exists for the same ``idempotency_key``.
    """

    code = "duplicate_ingestion"
    status = 409


class ScenarioImmutabilityError(StorageError):
    """Append after a scenario is referenced by an ``indicator_result_set``.

    Raised by ``ScenarioRepository.add_delta`` when the scenario has
    already been read by an indicator run (per
    ``14_SCENARIO_ARCHITECTURE.md``).
    """

    code = "scenario_immutable"
    status = 409


# --- 422 Unprocessable Entity ----------------------------------------


class CycleDetectedError(StorageError):
    """Closed-loop in a directed-graph contract.

    Raised on ``ScenarioRepository.create_scenario`` (parent chain
    cycle), ``IndicatorCatalogRepository.sync`` (indicator-dependency
    cycle), or ``FeatureRelationshipRepository`` containment writes
    that would create a cycle.
    """

    code = "dependency_cycle"
    status = 422


class ExpectationSuiteFailed(StorageError):
    """Loader expectation suite exceeded the failure threshold.

    Raised by ``IngestionRunRepository.complete_ingestion_run`` when the
    ``ExpectationSet`` evaluation indicates a *suite-level* failure
    (per ``05_DATA_PIPELINE.md`` "Validation gate"). Per-record
    quarantine rows do not raise this; only suite-threshold breaches
    do.
    """

    code = "expectation_failure"
    status = 422


# --- 500 Server (only at startup / catalog sync) ---------------------


class IndicatorDefinitionError(StorageError):
    """Decorator + IDL validation rejected an ``@indicator``.

    Raised at startup catalog sync; never seen mid-request.
    """

    code = "indicator_definition_invalid"
    status = 500


class LoaderDefinitionError(StorageError):
    """Decorator + IDL validation rejected a ``@source_loader``.

    Raised at startup catalog sync.
    """

    code = "loader_definition_invalid"
    status = 500


class CatalogSyncError(StorageError):
    """Catalog sync transaction failed.

    Raised when ``IndicatorCatalogRepository.sync`` cannot complete the
    ``definition`` / ``input`` / ``dependency`` writes atomically.
    """

    code = "catalog_sync_failed"
    status = 500


# --- 404 / 409 (precondition) — used across multiple repositories ----


class NotFoundError(StorageError):
    """A typed-id lookup did not match any row.

    Subclasses (e.g. ``UnknownProjectError``, ``UnknownSnapshotError``)
    set a more specific ``code`` where one of the documented
    ``17_API_DESIGN.md`` codes applies; this base exists so ad-hoc
    repository lookups can raise a typed error without inventing
    new codes.
    """

    code = "not_found"
    status = 404


class PreconditionFailedError(StorageError):
    """A repository invariant rejected a write.

    Examples: out-of-order valid_from on a current observation,
    cross-project FK reference, scenario-write into baseline path.
    """

    code = "precondition_failed"
    status = 409


class DraftChangedError(StorageError):
    """A draft save that would replace settings its sender has not seen.

    Raised by ``ProjectConfigRepository.save_draft`` when the stored draft is not
    the one the save says it replaces: another tab or person saved in between."""

    code = "draft_changed"
    status = 412


class ProjectDbUnavailableError(StorageError):
    """Another process owns the project database right now; ask again shortly.

    Nothing is broken and nothing was learned: a caller retries, waits for the
    next sweep, or answers "unknown". Catch this class, not its members, which
    only say how far the caller got before it met the owner; each has its own
    ``code``, and this class is never raised itself."""

    status = 409


class DbLockedError(ProjectDbUnavailableError):
    """The per-project DuckDB file is locked by another process — typically a
    still-running (or orphaned) apply worker holding the single-writer lock. It
    clears as soon as that process exits, so it's transient: clients retry
    shortly. Raised by ``open_connection`` when ``duckdb.connect`` fails with a
    lock IOException; mapped to RFC 9457 409 ``db_locked`` by the generic
    ``StorageError`` handler (so no dedicated handler is needed)."""

    code = "db_locked"


class DbConnectionClosedError(ProjectDbUnavailableError):
    """The database was closed out from under an in-flight statement.

    One cause in practice: a phase launch hands the project database to an apply
    worker, and ``close_project_backend`` closes the instance while a read is still
    executing on a per-thread cursor. DuckDB raises ``ConnectionException`` there,
    which is neither a fatal nor a lock, so it used to escape as an unclassified
    500 to whoever happened to be looking at the map at that instant.

    It is the most transient failure in this taxonomy — by the time the client
    asks again, the honest answer is available (``pipeline_running`` while the
    worker holds the file, or the data once it lets go). So: 409, retryable, and
    emphatically **not** a reason to poison the connection, unlike
    ``DatabaseInvalidatedError`` — the close was deliberate, not damage.
    """

    code = "db_connection_closed"


class DatabaseInvalidatedError(StorageError):
    """A DuckDB FATAL error invalidated the database instance.

    Every subsequent statement on that instance fails until the owning process
    reopens the file, so this is terminal for the connection — the opposite of
    ``DbLockedError``, which is transient and worth retrying. Consequences:
    the apply must fail, the connection must never be reused (see
    ``storage.duckdb.threadsafe``'s poison state), and the project's derived
    data may need rebuilding.

    Raised by ``ThreadSafeConnection``'s statement guard, chained (``from``) off
    the original ``duckdb.FatalException`` so the raw DuckDB text survives in
    both this message and ``__cause__``.
    """

    code = "db_invalidated"
    status = 500


class GridLayerUnavailable(StorageError):
    """A grid layer was asked for that is not stored for the current grid, or whose
    file is missing or damaged: not computed, never an empty result (ADR 0028)."""

    code = "grid_layer_unavailable"
    status = 409


class TileReadTimeout(StorageError):
    """A dynamic map-tile read ran past its statement timeout.

    Transient by nature: the tile is interactive and the map asks again on the
    next pan, so the read gives up rather than holding a pooled connection and
    a gate slot. 503, and never cached — the next request recomputes it."""

    code = "tile_read_timeout"
    status = 503


class RuntimeIncompatibleError(StorageError):
    """The process is running a DuckDB build or configuration that has not been
    validated for the geometry write path.

    503 rather than 409: this is an unavailable/misconfigured runtime, not a
    conflict with the client's request, and no amount of client retrying fixes
    it. Raised at run admission so a mismatch fails fast without opening a
    project database or creating a run — reads are unaffected and keep serving.
    """

    code = "runtime_incompatible"
    status = 503


class OrchestrationInvariantError(StorageError):
    """An orchestration invariant was violated — e.g. a task marked ``failed``
    with no ``FailureEnvelope`` to explain it.

    Deliberately an exception rather than an ``assert``: assertions are stripped
    under ``python -O``, and an invariant that silently disappears in production
    is worse than no invariant at all.
    """

    code = "orchestration_invariant"
    status = 500


def codename_conflict(codename: str) -> PreconditionFailedError:
    """A new/renamed project's codename is already held by another project.
    Single source for the message, shared by both repository backends so a
    codename collision at apply is a typed 409 rather than a raw UNIQUE 500."""
    return PreconditionFailedError(
        f"Project codename {codename!r} is already in use by another project; "
        "choose a different codename.",
        context={"codename": codename},
    )


def scenario_name_conflict(project_id: str, name: str) -> PreconditionFailedError:
    """A scenario with this name already exists in the project (the
    ``ux_scenario_project_name`` UNIQUE index). Single source for the message,
    shared by both repository backends so a duplicate-name create is a typed 409
    rather than a raw UNIQUE 500 (mirrors ``codename_conflict``)."""
    return PreconditionFailedError(
        f"A scenario named {name!r} already exists in this project; "
        "choose a different name.",
        context={"project_id": project_id, "name": name},
    )


__all__ = [
    "CatalogSyncError",
    "CycleDetectedError",
    "DatabaseInvalidatedError",
    "DbConnectionClosedError",
    "DbLockedError",
    "DraftChangedError",
    "DuplicateIngestionError",
    "DuplicateRunError",
    "ExpectationSuiteFailed",
    "GridLayerUnavailable",
    "IndicatorDefinitionError",
    "LoaderDefinitionError",
    "NotFoundError",
    "OrchestrationInvariantError",
    "PreconditionFailedError",
    "ProjectDbUnavailableError",
    "RuntimeIncompatibleError",
    "ScenarioImmutabilityError",
    "StorageError",
    "TileReadTimeout",
]
