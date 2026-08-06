"""Tier 2 — typed storage errors map cleanly to the API problem+json shape."""

from __future__ import annotations

import pytest

from ghsci.storage.errors import (
    CatalogSyncError,
    CycleDetectedError,
    DatabaseInvalidatedError,
    DbLockedError,
    DuplicateIngestionError,
    DuplicateRunError,
    ExpectationSuiteFailed,
    IndicatorDefinitionError,
    LoaderDefinitionError,
    NotFoundError,
    OrchestrationInvariantError,
    PreconditionFailedError,
    RuntimeIncompatibleError,
    ScenarioImmutabilityError,
    StorageError,
)

# Each row mirrors 17_API_DESIGN.md "Mapping from typed Python errors
# to HTTP problem responses" so a doc/code drift surfaces here.
_CASES = [
    (DuplicateRunError, "duplicate_run", 409),
    (DuplicateIngestionError, "duplicate_ingestion", 409),
    (ScenarioImmutabilityError, "scenario_immutable", 409),
    (CycleDetectedError, "dependency_cycle", 422),
    (ExpectationSuiteFailed, "expectation_failure", 422),
    (IndicatorDefinitionError, "indicator_definition_invalid", 500),
    (LoaderDefinitionError, "loader_definition_invalid", 500),
    (CatalogSyncError, "catalog_sync_failed", 500),
    (NotFoundError, "not_found", 404),
    (PreconditionFailedError, "precondition_failed", 409),
    # Transient vs terminal, and the pair is the point: a lock conflict clears
    # on its own and is worth retrying; an invalidated instance never does, so
    # the connection must be discarded rather than retried.
    (DbLockedError, "db_locked", 409),
    (DatabaseInvalidatedError, "db_invalidated", 500),
    # 503, not 409: an unvalidated DuckDB build is an unavailable runtime, not
    # a conflict with the client's request.
    (RuntimeIncompatibleError, "runtime_incompatible", 503),
    (OrchestrationInvariantError, "orchestration_invariant", 500),
]


@pytest.mark.unit
@pytest.mark.parametrize("cls,code,status", _CASES)
def test_class_carries_stable_code_and_status(
    cls: type[StorageError], code: str, status: int
) -> None:
    assert cls.code == code
    assert cls.status == status


@pytest.mark.unit
@pytest.mark.parametrize("cls,code,status", _CASES)
def test_problem_dict_renders_extension_fields(
    cls: type[StorageError], code: str, status: int
) -> None:
    err = cls("boom", context={"hint": "look here"})
    payload = err.to_problem_dict()
    assert payload["code"] == code
    assert payload["status"] == status
    assert payload["context"] == {"hint": "look here"}


@pytest.mark.unit
def test_problem_dict_omits_empty_context() -> None:
    err = DuplicateRunError("boom")
    payload = err.to_problem_dict()
    assert "context" not in payload


@pytest.mark.unit
def test_subclasses_are_storage_error_subclasses() -> None:
    """Central FastAPI handler registers against StorageError and relies
    on isinstance dispatch to catch every typed subclass."""
    for cls, _, _ in _CASES:
        assert issubclass(cls, StorageError)
