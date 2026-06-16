"""Map kernel-yielded indicator rows to storage-shape rows.

Pure translation, extracted from the worker: a kernel emits an
``IndicatorResultRow`` with a single ``value`` field; storage wants the
value-column-union (numeric / text / json) per ``06_CANONICAL_DATA_MODEL.md``
"Value-column-union invariant" — exactly one column populated per row.
"""

from __future__ import annotations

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


def to_persisted_rows(
    spec: IndicatorSpec,
    result_set_id: IndicatorResultSetId,
    kernel_rows: list[IndicatorResultRow],
) -> list[PersistedIndicatorResultRow]:
    """Translate kernel-shape rows (single ``value`` field) into storage-shape
    rows (value-column-union: numeric / text / json)."""
    now = datetime.now(UTC)
    out: list[PersistedIndicatorResultRow] = []
    for row in kernel_rows:
        mapped = map_value_to_columns(row.value, spec.value_type)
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


__all__ = ["map_value_to_columns", "to_persisted_rows"]
