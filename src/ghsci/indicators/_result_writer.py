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
from ghsci.indicators.idl import IndicatorResultRow
from ghsci.storage.ids import FeatureId, IndicatorResultSetId
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow as PersistedIndicatorResultRow,
)
from ghsci.storage.interfaces.observation import ValueType

_log = logging.getLogger(__name__)


def _is_out_of_bounds(value: float | None, spec: IndicatorSpec) -> bool:
    """Whether a numeric value falls outside the indicator's declared range.

    ``valid_min`` / ``valid_max`` are declared on every ``@indicator`` and
    persisted to ``curated.indicator_definition``, but nothing compared them
    against a computed value — a percentage indicator could emit 4,000 and the
    row was stored as ``ok``. Each bound is independently optional; an
    indicator declaring neither is never flagged.
    """
    if value is None:
        return False
    if spec.valid_min is not None and value < spec.valid_min:
        return True
    return spec.valid_max is not None and value > spec.valid_max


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
        flagged = _is_out_of_bounds(mapped["value_numeric"], spec)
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
    "iter_persisted_rows",
    "map_value_to_columns",
    "to_persisted_rows",
    "validate_kernel_row_value",
]
