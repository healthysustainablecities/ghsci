"""Indicator worker — imperative shell around the pure kernel core.

Per ``docs/architecture/10_INDICATOR_EXECUTION.md`` "Worker contract"
and "Compute kernel contract":

The worker is the only layer that performs canonical I/O. For one
indicator request it:

1. Resolves typed inputs through repository ports (``FeatureRepository``,
   ``ObservationRepository``, ``IndicatorResultRepository``,
   ``FileAssetRepository``).
2. Computes ``input_fingerprint`` (a hash over the resolved input
   identities + parameters + indicator version).
3. Checks ``IndicatorResultRepository.find_active_result_set`` —
   returns the existing row if a ``running``/``succeeded`` set
   matches the fingerprint (the duplicate-run guard from M4 slice 7).
4. Otherwise opens a new result_set with ``status='running'``,
   invokes the kernel, bulk-writes result rows via the repository's
   value-column-union mapping, and transitions to ``succeeded``.
5. On any exception the result_set transitions to ``failed`` and the
   exception re-raises.

Slice 6 ships the **direct-computation-kind** path end-to-end. It
covers the minimum needed for ``population_per_sqkm``:

* ``FeatureInput`` and ``ObservationInput`` resolved through their
  repositories.
* Single-pass resolve → compute → write.
* Simple SHA-256 fingerprint over (slug, version, parameters,
  resolved input identities). The architecture's full fingerprint
  composition (per ``06_CANONICAL_DATA_MODEL.md``
  "input_fingerprint") includes lineage IDs and is a slice-7
  refinement.

Deferred (per architecture but out of slice-6 scope):

* ``IndicatorResultInput`` resolution (composite kind).
* ``AssetInput`` resolution (would need ``FileAssetRepository``
  read).
* Cancellation + OpenLineage emission.
* Materialization triggers.
* ``grouped_by`` resolution (cross-grain aggregation).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow as PersistedIndicatorResultRow,
)
from ghsci.storage.interfaces.observation import ValueType


class IndicatorWorkerError(RuntimeError):
    """Worker-level failure (input resolution, kernel exception,
    persistence error). Wraps the originating exception as the
    cause."""

    code = "indicator_worker"


class IndicatorWorker:
    """Single-indicator imperative shell.

    The worker is stateless across invocations — one call resolves
    inputs, runs the kernel, persists results. The planner +
    orchestrator (full apply path; slice 7) own multi-indicator
    scheduling.
    """

    def __init__(
        self,
        *,
        project_backend: Any,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        registry: IndicatorRegistry,
        scratch_dir: Path,
        code_version: str = "v1",
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._registry = registry
        self._scratch_dir = scratch_dir
        self._code_version = code_version

    def run_indicator(
        self,
        slug: str,
        *,
        task_id: TaskId | None = None,
        scenario_id: ScenarioId | None = None,
        parameters_json: dict[str, Any] | None = None,
    ) -> Any:
        """Run a single indicator end-to-end. Returns the
        ``IndicatorResultSetRow`` for the (running or freshly
        completed) result_set.

        If a matching active result_set already exists for
        ``(slug, fingerprint, scenario_id)`` per the duplicate-run
        guard, the existing row is returned without re-running the
        kernel.
        """
        kernel = self._registry.get(slug)
        spec: IndicatorSpec = kernel.__indicator_spec__  # type: ignore[attr-defined]

        params = self._validate_params(spec, parameters_json or {})
        resolved_inputs = self._resolve_inputs(spec, scenario_id=scenario_id)
        fingerprint = self._compute_fingerprint(
            spec, params, resolved_inputs, scenario_id
        )
        params_hash = hashlib.sha256(
            json.dumps(params, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

        # Duplicate-run guard: if a result_set exists for this
        # (slug, fingerprint, scenario_id), reuse it instead of
        # re-running the kernel.
        existing = self._backend.indicator_result.find_active_result_set(
            indicator_slug=slug,
            input_fingerprint=fingerprint,
            scenario_id=scenario_id,
        )
        if existing is not None:
            return existing

        # Open the result set.
        rs = self._backend.indicator_result.open_result_set(
            indicator_slug=slug,
            task_id=task_id or TaskId(uuid4()),
            scenario_id=scenario_id,
            config_snapshot_id=self._config_snapshot_id,
            parameters_hash=params_hash,
            parameters_json=params,
            input_fingerprint=fingerprint,
            code_version=self._code_version,
        )

        try:
            ctx = self._build_context(spec, rs.id, scenario_id)
            kernel_rows = list(kernel(ctx, resolved_inputs, params))
            persisted_rows = self._to_persisted_rows(spec, rs.id, kernel_rows)
            self._backend.indicator_result.write_indicator_results(
                rs.id, persisted_rows
            )
            return self._backend.indicator_result.complete_result_set(
                rs.id,
                status="succeeded",
                completed_at=datetime.now(UTC),
            )
        except Exception:
            self._backend.indicator_result.complete_result_set(
                rs.id,
                status="failed",
                completed_at=datetime.now(UTC),
            )
            raise

    # ---- internals --------------------------------------------------

    def _validate_params(
        self, spec: IndicatorSpec, raw: dict[str, Any]
    ) -> dict[str, Any]:
        if spec.parameters_model is None:
            return dict(raw)
        from pydantic import ValidationError

        try:
            model = spec.parameters_model.model_validate(raw)
        except ValidationError as exc:
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} params failed validation: "
                f"{exc.errors()[0]['msg'] if exc.errors() else 'invalid'}"
            ) from exc
        return model.model_dump(mode="json")

    def _resolve_inputs(
        self, spec: IndicatorSpec, *, scenario_id: ScenarioId | None
    ) -> dict[str, list[Any]]:
        """Resolve every declared input through the project backend's
        repository ports. Returns a dict keyed by alias; each value
        is the list of resolved rows."""
        out: dict[str, list[Any]] = {}
        for alias, input_obj in spec.inputs.items():
            if isinstance(input_obj, FeatureInput):
                out[alias] = self._backend.feature.list_current_features(
                    feature_type_slug=input_obj.feature_type_slug,
                    scenario_id=scenario_id,
                )
            elif isinstance(input_obj, ObservationInput):
                if input_obj.feature_type_slug is None:
                    raise IndicatorWorkerError(
                        f"ObservationInput {alias!r} on indicator "
                        f"{spec.slug!r} requires feature_type_slug "
                        "(slice 6 doesn't yet support attribute-only "
                        "scoping)"
                    )
                out[alias] = self._backend.observation.list_current_observations(
                    attribute_key=input_obj.attribute_key,
                    feature_type_slug=input_obj.feature_type_slug,
                    scenario_id=scenario_id,
                )
            else:
                # IndicatorResultInput / AssetInput / ParameterInput
                # land in slice 7+; the planner-time validation
                # surface (sync-time) catches this if a builtin
                # uses them prematurely.
                raise IndicatorWorkerError(
                    f"input {alias!r} on indicator {spec.slug!r} has "
                    f"input_kind={input_obj.input_kind!r} which is "
                    "not yet supported by the slice-6 worker"
                )
        return out

    def _compute_fingerprint(
        self,
        spec: IndicatorSpec,
        params: dict[str, Any],
        resolved_inputs: dict[str, list[Any]],
        scenario_id: ScenarioId | None,
    ) -> str:
        """SHA-256 fingerprint per ``06_CANONICAL_DATA_MODEL.md``
        "input_fingerprint":

        Composition (sorted, canonicalized JSON):
        1. ``slug`` + ``version``
        2. ``scenario_id`` (None for baseline)
        3. ``params`` (sorted-keys JSON)
        4. Per input alias: sorted (row_id, ingestion_run_id) tuples
           of every resolved row.

        Including ``ingestion_run_id`` is the slice-7 upgrade — it
        ensures a fresh ingestion that produces *the same* row ids
        (same identity tuple) but a *different* lineage (different
        run id) is detected as a different fingerprint. Without
        lineage IDs, two GhsPopLoader runs with identical CSV
        content but different ingestion_run rows would collide."""
        payload: dict[str, Any] = {
            "slug": spec.slug,
            "version": spec.version,
            "scenario_id": str(scenario_id) if scenario_id else None,
            "params": params,
            "inputs": {},
        }
        for alias, rows in resolved_inputs.items():
            payload["inputs"][alias] = sorted(self._row_lineage_tuple(r) for r in rows)
        serialized = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(serialized).hexdigest()

    def _row_lineage_tuple(self, row: Any) -> tuple[str, str]:
        """``(row_id, ingestion_run_id)`` — the per-row identity
        carrying lineage for the fingerprint. Both fields are
        guaranteed by FeatureRow / ObservationRow."""
        row_id = getattr(row, "id", None)
        ingestion_run_id = getattr(row, "ingestion_run_id", None)
        return (
            str(row_id) if row_id is not None else "",
            str(ingestion_run_id) if ingestion_run_id is not None else "",
        )

    def _build_context(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        scenario_id: ScenarioId | None,
    ) -> IndicatorContext:
        return IndicatorContext(
            project_id=self._project_id,
            task_id=TaskId(uuid4()),
            result_set_id=result_set_id,
            indicator_slug=spec.slug,
            code_version=self._code_version,
            config_snapshot_id=self._config_snapshot_id,
            scenario_id=scenario_id,
            work_dir=self._scratch_dir / spec.slug / "work",
            artifacts_dir=self._scratch_dir / spec.slug / "artifacts",
        )

    def _to_persisted_rows(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        kernel_rows: list[IndicatorResultRow],
    ) -> list[PersistedIndicatorResultRow]:
        """Translate kernel-shape rows (single ``value`` field) into
        storage-shape rows (value-column-union: numeric / text /
        json) per ``06_CANONICAL_DATA_MODEL.md``
        "Value-column-union invariant"."""
        now = datetime.now(UTC)
        out: list[PersistedIndicatorResultRow] = []
        for row in kernel_rows:
            mapped = _map_value_to_columns(row.value, spec.value_type)
            out.append(
                PersistedIndicatorResultRow(
                    result_set_id=result_set_id,
                    feature_id=FeatureId(row.feature_id),
                    value_type=spec.value_type,
                    value_numeric=mapped["value_numeric"],
                    value_text=mapped["value_text"],
                    value_json=mapped["value_json"],
                    unit=spec.unit,
                    quality_flag=row.quality_flag,
                    confidence=row.confidence,
                    status="ok",
                    lineage_json=dict(row.lineage_json or {}),
                    computed_at=now,
                )
            )
        return out


def _map_value_to_columns(value: Any, value_type: ValueType) -> dict[str, Any]:
    """Map a kernel-yielded ``value`` to the storage-shape
    value-column-union per ``06_CANONICAL_DATA_MODEL.md``.

    Exactly one of ``value_numeric`` / ``value_text`` / ``value_json``
    is populated (the others stay ``None``) — the storage layer's
    Pydantic guard enforces this on construction.
    """
    out: dict[str, Any] = {
        "value_numeric": None,
        "value_text": None,
        "value_json": None,
    }
    if value is None:
        # Caller must have set quality_flag='null'; the storage row
        # validator catches a mismatch.
        return out
    if value_type in {"numeric", "integer"}:
        out["value_numeric"] = float(value)
    elif value_type == "boolean":
        out["value_numeric"] = float(bool(value))  # 0/1 by convention
    elif value_type in {"text", "categorical"}:
        out["value_text"] = str(value)
    elif value_type in {"object", "array"}:
        if isinstance(value, BaseModel):
            out["value_json"] = value.model_dump(mode="json")
        else:
            out["value_json"] = value
    else:  # pragma: no cover — exhaustive on closed enum
        raise IndicatorWorkerError(
            f"unsupported value_type {value_type!r} for kernel result mapping"
        )
    return out


__all__ = ["IndicatorWorker", "IndicatorWorkerError"]
