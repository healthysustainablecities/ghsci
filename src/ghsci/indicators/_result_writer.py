"""Map kernel-yielded indicator rows to storage-shape rows.

Pure translation, extracted from the worker: a kernel emits an
``IndicatorResultRow`` with a single ``value`` field; storage wants the
value-column-union (numeric / text / json) per ``06_CANONICAL_DATA_MODEL.md``
"Value-column-union invariant" — exactly one column populated per row.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultBatch as KernelResultBatch
from ghsci.indicators.idl import IndicatorResultRow
from ghsci.storage.ids import FeatureId, IndicatorResultSetId
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultBatch as PersistedIndicatorResultBatch,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow as PersistedIndicatorResultRow,
)
from ghsci.storage.interfaces.observation import QualityFlag, ValueType

_log = logging.getLogger(__name__)
_AUTO_COLUMNAR_MIN_ROWS = 1_024


def auto_columnar_batch(
    spec: IndicatorSpec,
    rows: list[IndicatorResultRow],
) -> KernelResultBatch | None:
    """Adapt a large uniform numeric row result to the columnar fast path.

    This engine-level fallback means existing indicator authors receive bulk
    persistence automatically. Performance-critical shared kernels can return
    ``IndicatorResultBatch`` directly and also avoid per-row model creation.
    """
    if len(rows) < _AUTO_COLUMNAR_MIN_ROWS or spec.value_type not in {
        "numeric",
        "integer",
    }:
        return None
    first = rows[0]
    if first.value is None or first.quality_flag == "null":
        return None
    quality_flag = first.quality_flag
    confidence = first.confidence
    lineage_json = first.lineage_json
    for row in rows[1:]:
        if (
            row.value is None
            or row.quality_flag != quality_flag
            or row.confidence != confidence
            or row.lineage_json != lineage_json
        ):
            return None
    return KernelResultBatch(
        feature_ids=[row.feature_id for row in rows],
        values=[row.value for row in rows],
        quality_flag=quality_flag,
        confidence=confidence,
        lineage_json=dict(lineage_json),
    )


def to_persisted_batch(
    spec: IndicatorSpec,
    result_set_id: IndicatorResultSetId,
    batch: KernelResultBatch,
) -> PersistedIndicatorResultBatch:
    """Validate and map a numeric columnar kernel batch without row models."""
    import numpy as np

    if spec.value_type not in {"numeric", "integer"}:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: columnar batches currently support "
            "numeric/integer value types"
        )
    # Inspect Python/object values before float64 destroys boolean identity.
    # Native numeric arrays keep their vectorized path and incur no row scan.
    dtype = getattr(batch.values, "dtype", None)
    kind = getattr(dtype, "kind", None)
    has_values = batch.nulls is None or not all(batch.nulls)
    if kind == "b" and has_values:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: boolean value in numeric batch"
        )
    if kind in {"c", "M", "m", "V"} and has_values:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: columnar values must be real numbers"
        )
    if kind not in {"f", "i", "u", "b"}:
        for i, value in enumerate(batch.values):
            if batch.nulls is not None and batch.nulls[i]:
                continue
            if isinstance(value, bool | np.bool_):
                raise IndicatorWorkerError(
                    f"indicator {spec.slug!r}: boolean value in numeric batch"
                )
            if isinstance(
                value, complex | np.complexfloating | np.datetime64 | np.timedelta64
            ):
                raise IndicatorWorkerError(
                    f"indicator {spec.slug!r}: columnar values must be real numbers"
                )
    try:
        values = np.asarray(batch.values, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: columnar values are not numeric"
        ) from exc
    if values.ndim != 1:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: columnar values must be one-dimensional"
        )
    # A null's entry in ``values`` is not a value: nothing below checks it.
    valued = (
        np.ones(len(values), dtype=bool)
        if batch.nulls is None
        else ~np.asarray(batch.nulls, dtype=bool)
    )
    if not np.all(np.isfinite(values[valued])):
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: columnar numeric values must be finite"
        )
    if spec.value_type == "integer" and not np.all(
        values[valued] == np.trunc(values[valued])
    ):
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r}: non-integral value in integer batch"
        )

    values, out_of_bounds = bounds_gate(values, spec, valued)
    quality_flags: Any = batch.quality_flag
    violation_count = int(np.count_nonzero(out_of_bounds))
    if violation_count:
        quality_flags = np.where(out_of_bounds, "suspect", batch.quality_flag)
        _log.warning(
            "indicator %s produced %d batched value(s) outside its declared range",
            spec.slug,
            violation_count,
            extra={
                "event": "indicator_values_out_of_bounds",
                "component": "indicators",
                "indicator_slug": spec.slug,
                "out_of_bounds_count": violation_count,
            },
        )
    return PersistedIndicatorResultBatch(
        result_set_id=result_set_id,
        feature_ids=batch.feature_ids,
        values=values,
        value_type=spec.value_type,
        unit=spec.unit,
        quality_flags=quality_flags,
        confidence=batch.confidence,
        lineage_json=dict(batch.lineage_json or {}),
        computed_at=datetime.now(UTC),
    )


def batch_rows(batch: KernelResultBatch) -> list[IndicatorResultRow]:
    """The rows a batch stands for, for the storage path that writes a row per
    value: a null is ``value=None, quality_flag="null"`` with the batch's null
    lineage; every other value carries the batch's flag, confidence and
    lineage."""
    values = batch.values.tolist() if hasattr(batch.values, "tolist") else batch.values
    nulls = batch.nulls if batch.nulls is not None else [False] * len(values)
    rows: list[IndicatorResultRow] = []
    for feature_id, value, null in zip(batch.feature_ids, values, nulls, strict=True):
        if null:
            rows.append(
                IndicatorResultRow(
                    feature_id=feature_id,
                    value=None,
                    quality_flag="null",
                    lineage_json=dict(batch.null_lineage_json or {}),
                )
            )
        else:
            rows.append(
                IndicatorResultRow(
                    feature_id=feature_id,
                    value=value,
                    quality_flag=batch.quality_flag,
                    confidence=batch.confidence,
                    lineage_json=dict(batch.lineage_json or {}),
                )
            )
    return rows


#: A value this close to a declared bound (absolute, scaled by ``max(1, |bound|)``)
#: is floating-point noise from a mean or sum, not a violation (ADR 0021, decision 6).
BOUND_SNAP_TOLERANCE = 1e-9


def snap_to_bounds(
    values: Any,
    valid_min: float | None,
    valid_max: float | None,
    tol: float = BOUND_SNAP_TOLERANCE,
) -> Any:
    """Move values that overshoot a declared bound by at most ``tol`` onto it.

    A population-weighted mean of cells that are all 100 can come out
    100.00000000000004 and would be flagged ``suspect`` for exceeding
    ``valid_max=100``. The tolerance is absolute, scaled by ``max(1, |bound|)``.
    Values further out are unchanged (and still flagged), values inside the
    bounds are never altered, and an absent bound snaps nothing. Returns the
    input array itself when nothing needs to move.
    """
    if valid_min is None and valid_max is None:
        return values

    out = values
    for bound, sign in ((valid_min, -1.0), (valid_max, 1.0)):
        if bound is None:
            continue
        # Only the outside overshoot moves; a value inside the bounds is left alone.
        excess = sign * (out - bound)
        near = (excess > 0) & (excess <= tol * max(1.0, abs(bound)))
        if near.any():
            if out is values:
                out = values.copy()
            out[near] = bound
    return out


def bounds_gate(values: Any, spec: IndicatorSpec, valued: Any) -> tuple[Any, Any]:
    """The single snap-then-flag rule for an array: ``values`` through
    :func:`snap_to_bounds`, and the mask of the ones still outside the declared
    ``valid_min`` / ``valid_max`` (each optional; none declared flags nothing),
    already ANDed with ``valued`` so a null's entry is never flagged."""
    import numpy as np

    snapped = snap_to_bounds(values, spec.valid_min, spec.valid_max)
    outside = np.zeros(len(snapped), dtype=bool)
    if spec.valid_min is not None:
        outside |= snapped < spec.valid_min
    if spec.valid_max is not None:
        outside |= snapped > spec.valid_max
    return snapped, outside & valued


def bounds_gate_value(
    value: float | None, spec: IndicatorSpec
) -> tuple[float | None, bool]:
    """:func:`bounds_gate` for one value: ``(snapped value, out of bounds)``; a
    ``None`` is ``(None, False)``. A value inside its bounds, the overwhelmingly
    common case, returns without the array round trip."""
    if value is None:
        return None, False
    if (spec.valid_min is None or value >= spec.valid_min) and (
        spec.valid_max is None or value <= spec.valid_max
    ):
        return value, False
    import numpy as np

    snapped, outside = bounds_gate(
        np.asarray([value], dtype=np.float64), spec, np.ones(1, dtype=bool)
    )
    return float(snapped[0]), bool(outside[0])


def to_persisted_rows(
    spec: IndicatorSpec,
    result_set_id: IndicatorResultSetId,
    kernel_rows: Iterable[IndicatorResultRow],
) -> list[PersistedIndicatorResultRow]:
    """Translate kernel-shape rows (single ``value`` field) into storage-shape
    rows (value-column-union: numeric / text / json).

    Eager variant of :func:`iter_persisted_rows`, which carries the kernel
    contract checks and the declared-range gate that both share.
    """
    return list(iter_persisted_rows(spec, result_set_id, kernel_rows))


def iter_persisted_rows(
    spec: IndicatorSpec,
    result_set_id: IndicatorResultSetId,
    kernel_rows: Iterable[IndicatorResultRow],
) -> Iterator[PersistedIndicatorResultRow]:
    """Streaming variant of :func:`to_persisted_rows` for large result sets.

    Also the declared-range gate: a numeric value outside the spec's
    ``valid_min`` / ``valid_max`` is persisted with ``quality_flag='suspect'``
    rather than the kernel's flag. Flag, don't fail — a 45-indicator city run
    must not die because one grid cell lands just outside a bound, and
    ``suspect`` is exactly what the closed ``QualityFlag`` vocabulary carries
    the value for. The violation stays durable, queryable and countable.

    A range violation is data; a contract violation is a bug, so the checks in
    :func:`validate_kernel_row_value` still raise. The per-run out-of-range
    warning is emitted when the iterator is exhausted, so a stream abandoned
    partway reports nothing.
    """
    now = datetime.now(UTC)
    out_of_bounds = 0
    for row in kernel_rows:
        validate_kernel_row_value(spec, row)
        mapped = map_value_to_columns(row.value, spec.value_type)
        # Only the numeric branch has bounds to check: text/categorical/json
        # values have no ordering, and a NULL row is already flagged 'null' by
        # the kernel-row validator.
        mapped["value_numeric"], flagged = bounds_gate_value(
            mapped["value_numeric"], spec
        )
        if flagged:
            out_of_bounds += 1
        yield PersistedIndicatorResultRow(
            result_set_id=result_set_id,
            feature_id=FeatureId(row.feature_id),
            value_type=spec.value_type,
            value_numeric=mapped["value_numeric"],
            value_text=mapped["value_text"],
            value_json=mapped["value_json"],
            unit=spec.unit,
            quality_flag="suspect" if flagged else row.quality_flag,
            confidence=row.confidence,
            status="ok",
            lineage_json=dict(row.lineage_json or {}),
            computed_at=now,
        )
    if out_of_bounds:
        _warn_out_of_bounds(spec, out_of_bounds)


def intermediate_values(
    spec: IndicatorSpec, kernel_rows: Iterable[IndicatorResultRow]
) -> tuple[dict[FeatureId, float | None], dict[FeatureId, QualityFlag]]:
    """``{feature_id: value}`` of a numeric result that stores no rows, and the flag
    of each value that is not ``ok``, under exactly the checks
    :func:`iter_persisted_rows` applies.

    Building a storage row per value only to read ``value_numeric`` back cost
    ~4.7 s per 1.6M-point London distance producer. The storage row re-checks
    nothing a numeric kernel row has not already had checked: the kernel model
    ties ``value=None`` to ``quality_flag='null'``, and the contract checks and
    the declared-range count below are the ones the row path runs.
    """
    values: dict[FeatureId, float | None] = {}
    flags: dict[FeatureId, QualityFlag] = {}
    out_of_bounds = 0
    for row in kernel_rows:
        if row.feature_id in values:
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r}: duplicate feature_id={row.feature_id}"
            )
        validate_kernel_row_value(spec, row)
        value, flagged = bounds_gate_value(
            map_value_to_columns(row.value, spec.value_type)["value_numeric"], spec
        )
        if flagged:
            out_of_bounds += 1
        fid = FeatureId(row.feature_id)
        values[fid] = value
        if flagged or row.quality_flag not in ("ok", "null"):
            flags[fid] = "suspect" if flagged else row.quality_flag
    if out_of_bounds:
        _warn_out_of_bounds(spec, out_of_bounds)
    return values, flags


def _warn_out_of_bounds(spec: IndicatorSpec, out_of_bounds: int) -> None:
    # One record per indicator run, not per row: a systematically broken
    # kernel would otherwise emit one line per grid cell.
    _log.warning(
        "indicator %s produced %d value(s) outside its declared range "
        "[%s, %s]; persisted with quality_flag='suspect'",
        spec.slug,
        out_of_bounds,
        spec.valid_min,
        spec.valid_max,
        extra={
            "event": "indicator_values_out_of_bounds",
            "component": "indicators",
            "indicator_slug": spec.slug,
            "out_of_bounds_count": out_of_bounds,
        },
    )


def validate_kernel_row_value(spec: IndicatorSpec, row: IndicatorResultRow) -> None:
    """Fail closed when a kernel emits a value outside its declared contract.

    Shape and finiteness only. A value that is outside ``valid_min`` /
    ``valid_max`` is still in-contract, just out-of-range — that case is the
    ``suspect`` flag in :func:`iter_persisted_rows`, not an exception.
    """
    value = row.value
    if row.quality_flag == "null":
        if value is not None:
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted quality_flag='null' with "
                f"a non-null value for feature_id={row.feature_id!r}"
            )
        return
    if value is None:
        return

    if spec.value_type in {"numeric", "integer"}:
        if isinstance(value, bool):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted boolean value for "
                f"{spec.value_type} result at feature_id={row.feature_id!r}"
            )
        try:
            # float() already rejects a dict/list at runtime; raising the same
            # TypeError explicitly is what narrows the union for the type
            # checker, so one error message covers both routes.
            if isinstance(value, dict | list):
                raise TypeError(value)
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-numeric value "
                f"{value!r} for value_type={spec.value_type!r} at "
                f"feature_id={row.feature_id!r}"
            ) from exc
        if not math.isfinite(numeric):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-finite value {numeric!r} "
                f"at feature_id={row.feature_id!r}"
            )
        if spec.value_type == "integer" and not numeric.is_integer():
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-integral value {value!r} "
                f"for integer result at feature_id={row.feature_id!r}"
            )
        return

    if spec.value_type == "boolean":
        if not isinstance(value, bool):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-boolean value {value!r} "
                f"for boolean result at feature_id={row.feature_id!r}"
            )
        return

    if spec.value_type in {"text", "categorical"}:
        if not isinstance(value, str):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-string value {value!r} "
                f"for value_type={spec.value_type!r} at feature_id={row.feature_id!r}"
            )
        return

    if spec.value_type == "object":
        if not isinstance(value, dict | BaseModel):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-object value {value!r} "
                f"at feature_id={row.feature_id!r}"
            )
        return

    if spec.value_type == "array":
        if not isinstance(value, list):
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} emitted non-array value {value!r} "
                f"at feature_id={row.feature_id!r}"
            )
        return


def map_value_to_columns(value: Any, value_type: ValueType) -> dict[str, Any]:
    """Map a kernel-yielded ``value`` to the storage value-column-union per
    ``06_CANONICAL_DATA_MODEL.md``. Exactly one of ``value_numeric`` /
    ``value_text`` / ``value_json`` is populated (the others stay ``None``) — the
    storage layer's Pydantic guard enforces this on construction.
    """
    out: dict[str, Any] = {
        "value_numeric": None,
        "value_text": None,
        "value_json": None,
    }
    if value is None:
        # Caller must have set quality_flag='null'; the storage row validator
        # catches a mismatch.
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


__all__ = [
    "auto_columnar_batch",
    "bounds_gate",
    "bounds_gate_value",
    "intermediate_values",
    "iter_persisted_rows",
    "map_value_to_columns",
    "snap_to_bounds",
    "to_persisted_batch",
    "to_persisted_rows",
    "validate_kernel_row_value",
]
