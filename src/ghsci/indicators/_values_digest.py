"""The digest of a result set's values, which its consumers are keyed on.

A consumer was keyed on its upstream's result set id and input fingerprint.
Both move whenever the upstream recomputes, and the fingerprint carries the
upstream's code identity, so an edit to one family module that left its values
exactly as they were recomputed every indicator reading them. A consumer is now
keyed on :data:`VALUES_DIGEST_KEY`, the digest of the rows its upstream stored:
when an upstream recomputes to the same values, its consumers are not
invalidated. This is the early-cutoff rule of build systems such as Bazel.

The digest stands in for the upstream's identity and nothing else. The
consumer's own code identity, version, parameters (its methodology among them),
scenario and travel mode stay in its key, as do its other inputs, so a consumer
whose own rules changed recomputes whatever its upstream did.

What is digested is everything a consumer can read from the stored rows: each
row's feature id, value columns, quality flag (after the declared-range gate),
confidence and lineage, with the indicator's value type and unit, sorted by
feature id, the result set's natural key. Nothing of the run enters it: not the
result set id, a row id or a timestamp, so the same rows digest the same
whichever run stored them, and whether the kernel returned rows or a columnar
batch. A compute intermediate, which stores no rows, is digested the same way
from the rows it would have stored.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from ghsci._hashing import canonical_blob, canonical_json
from ghsci.indicators._result_writer import (
    batch_rows,
    is_out_of_bounds,
    map_value_to_columns,
    snap_to_bounds,
    snapped_value,
    validate_kernel_row_value,
)
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultBatch, IndicatorResultRow

if TYPE_CHECKING:
    import numpy as np

VALUES_DIGEST_KEY = "values_sha256"
"""Where a succeeded result set records its values digest, in ``lineage_json``.

Lineage rather than a column: both storage engines carry it unchanged, and a
set computed before the digest existed simply has none, which
:func:`upstream_identity` keys as before."""

# Bumped when what is digested, or how, changes: consumers then recompute once.
_FORM = 1

_LOW_64 = (1 << 64) - 1


def upstream_identity(result_set: Any) -> str:
    """What a consumer is keyed on for one upstream result set.

    The upstream's values digest when it recorded one. A set from before the
    digest keeps its ``id|input_fingerprint``, which no recompute can match, so
    such a set never stands in for values nobody digested."""
    digest = (getattr(result_set, "lineage_json", None) or {}).get(VALUES_DIGEST_KEY)
    if isinstance(digest, str) and digest:
        return f"values:{digest}"
    return f"{result_set.id}|{result_set.input_fingerprint}"


@dataclass(frozen=True)
class _Strings:
    """A column of strings (or nulls) as its distinct values and, per row, the
    index of its value: a batch's column is a handful of distinct values over a
    million rows, which a list of strings would hold a million times."""

    values: list[str | None]
    codes: np.ndarray


@dataclass(frozen=True)
class _Columns:
    """The stored rows as columns, in the order the kernel returned them."""

    feature_ids: Sequence[Any]
    numeric: np.ndarray  # value_numeric, 0.0 where it is null
    numeric_null: np.ndarray
    text: _Strings
    json: _Strings  # canonical JSON of value_json
    quality_flag: _Strings
    confidence: np.ndarray  # 0.0 where it is null
    confidence_null: np.ndarray
    lineage: _Strings  # canonical JSON of the row's lineage_json


def result_values_digest(
    spec: IndicatorSpec, output: IndicatorResultBatch | list[IndicatorResultRow]
) -> str:
    """SHA-256 of the rows the worker stores for ``output``, sorted by feature
    id. ``output`` is the kernel's, after every worker step that changes it
    (the analysed-cell restriction). The same rows digest the same as a batch
    and as rows."""
    columns = (
        _batch_columns(spec, output)
        if isinstance(output, IndicatorResultBatch)
        else _row_columns(spec, output)
    )
    order, feature_ids = _sorted_feature_ids(columns.feature_ids)
    digest = hashlib.sha256(
        canonical_blob(
            {
                "form": _FORM,
                "value_type": spec.value_type,
                "unit": spec.unit,
                "rows": len(order),
            }
        )
    )

    # One column at a time, so only one sorted copy is alive at once.
    def update(payload: bytes) -> None:
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)

    update(feature_ids)
    del feature_ids
    update(columns.numeric_null[order].tobytes())
    update(columns.numeric[order].astype("<f8").tobytes())
    update(_strings_payload(columns.text, order))
    update(_strings_payload(columns.json, order))
    update(_strings_payload(columns.quality_flag, order))
    update(columns.confidence_null[order].tobytes())
    update(columns.confidence[order].astype("<f8").tobytes())
    update(_strings_payload(columns.lineage, order))
    return digest.hexdigest()


def _sorted_feature_ids(feature_ids: Sequence[Any]) -> tuple[np.ndarray, bytes]:
    """The order that sorts the rows by feature id, and the sorted ids.

    A UUID is taken as its 128 bits, big-endian, which sort as its text does:
    two 64-bit columns sort a million ids several times faster than their text,
    and hold no Python object per id (85 MiB at most for London's 1.6 million
    sample points, against 234 MiB for their bytes). An id given as text is
    parsed; one that is not a UUID (a hand-built test double) is taken as its
    text."""
    import numpy as np

    count = len(feature_ids)
    try:
        high = np.fromiter(
            (fid.int >> 64 for fid in feature_ids), dtype=np.uint64, count=count
        )
        low = np.fromiter(
            (fid.int & _LOW_64 for fid in feature_ids), dtype=np.uint64, count=count
        )
    except AttributeError:
        try:
            parsed = [UUID(str(fid)) for fid in feature_ids]
        except ValueError:
            text = np.asarray([str(fid) for fid in feature_ids], dtype=object)
            order = np.argsort(text, kind="stable")
            return order, b"text:" + json.dumps(text[order].tolist()).encode()
        return _sorted_feature_ids(parsed)
    order = np.lexsort((low, high))
    packed = np.empty((count, 2), dtype=">u8")
    packed[:, 0] = high[order]
    packed[:, 1] = low[order]
    return order, packed.tobytes()


def _strings_payload(column: _Strings, order: np.ndarray) -> bytes:
    """A string column in row order, canonically: its distinct values in the
    order they first appear, then each row's index into them. Two columns
    encode alike exactly when they hold the same value in every row."""
    import numpy as np

    codes = column.codes[order]
    present, first = np.unique(codes, return_index=True)
    appearance = present[np.argsort(first, kind="stable")]
    rank = np.zeros(len(column.values), dtype=np.int64)
    rank[appearance] = np.arange(len(appearance))
    values = [column.values[code] for code in appearance.tolist()]
    indices: bytes = rank[codes].astype("<u4").tobytes()
    return json.dumps(values, separators=(",", ":")).encode() + b"\0" + indices


def _strings(values: Sequence[str | None], codes: np.ndarray | None = None) -> _Strings:
    """``_Strings`` of ``values`` indexed by ``codes`` (one value per row when
    there are none), each distinct value once: ``values`` may repeat one (a
    batch whose null lineage is its lineage), and two codes for one value would
    encode a column apart from the same column with one."""
    import numpy as np

    if codes is None:
        codes = np.arange(len(values))

    index: dict[str | None, int] = {}
    remap = np.fromiter(
        (index.setdefault(value, len(index)) for value in values),
        dtype=np.int64,
        count=len(values),
    )
    return _Strings(values=list(index), codes=remap[codes])


def _row_columns(spec: IndicatorSpec, rows: list[IndicatorResultRow]) -> _Columns:
    """The columns of the rows ``iter_persisted_rows`` stores, through the same
    contract checks, mapping and range gate."""
    import numpy as np

    numeric: list[float] = []
    numeric_null: list[bool] = []
    text: list[str | None] = []
    value_json: list[str | None] = []
    flags: list[str | None] = []
    confidence: list[float] = []
    confidence_null: list[bool] = []
    lineage: list[str | None] = []
    for row in rows:
        validate_kernel_row_value(spec, row)
        mapped = map_value_to_columns(row.value, spec.value_type)
        value = snapped_value(mapped["value_numeric"], spec)
        numeric.append(0.0 if value is None else value)
        numeric_null.append(value is None)
        text.append(mapped["value_text"])
        stored_json = mapped["value_json"]
        value_json.append(None if stored_json is None else canonical_json(stored_json))
        flags.append("suspect" if is_out_of_bounds(value, spec) else row.quality_flag)
        confidence.append(0.0 if row.confidence is None else row.confidence)
        confidence_null.append(row.confidence is None)
        lineage.append(canonical_json(row.lineage_json or {}))
    return _Columns(
        feature_ids=[row.feature_id for row in rows],
        numeric=np.asarray(numeric, dtype=np.float64),
        numeric_null=np.asarray(numeric_null, dtype=bool),
        text=_strings(text),
        json=_strings(value_json),
        quality_flag=_strings(flags),
        confidence=np.asarray(confidence, dtype=np.float64),
        confidence_null=np.asarray(confidence_null, dtype=bool),
        lineage=_strings(lineage),
    )


def _batch_columns(spec: IndicatorSpec, batch: IndicatorResultBatch) -> _Columns:
    """The columns of the rows a batch is stored as, without a row per value:
    ``to_persisted_batch``'s mapping and range gate when it has no nulls, and
    the rows ``batch_rows`` makes of it when it has. A batch the columnar path
    would refuse is digested as those rows, whose checks raise what the writer
    would."""
    import numpy as np

    if spec.value_type not in {"numeric", "integer"}:
        return _row_columns(spec, batch_rows(batch))
    try:
        values = np.asarray(batch.values, dtype=np.float64)
    except (TypeError, ValueError):
        return _row_columns(spec, batch_rows(batch))
    count = len(values)
    null = (
        np.zeros(count, dtype=bool)
        if batch.nulls is None
        else np.asarray(batch.nulls, dtype=bool)
    )
    values = snap_to_bounds(values, spec.valid_min, spec.valid_max)
    out_of_bounds = np.zeros(count, dtype=bool)
    if spec.valid_min is not None:
        out_of_bounds |= values < spec.valid_min
    if spec.valid_max is not None:
        out_of_bounds |= values > spec.valid_max
    out_of_bounds &= ~null
    # Codes into [the batch's flag, "suspect", "null"].
    flag_codes = np.where(null, 2, np.where(out_of_bounds, 1, 0))
    # A null row carries no confidence and the batch's null lineage.
    confidence_null = null | (batch.confidence is None)
    nothing = _Strings(values=[None], codes=np.zeros(count, dtype=np.int64))
    return _Columns(
        feature_ids=batch.feature_ids,
        numeric=np.where(null, 0.0, values),
        numeric_null=null,
        text=nothing,
        json=nothing,
        quality_flag=_strings([batch.quality_flag, "suspect", "null"], flag_codes),
        confidence=np.where(confidence_null, 0.0, batch.confidence or 0.0),
        confidence_null=confidence_null,
        lineage=_strings(
            [
                canonical_json(batch.lineage_json or {}),
                canonical_json(batch.null_lineage_json or {}),
            ],
            null.astype(np.int64),
        ),
    )


__all__ = ["VALUES_DIGEST_KEY", "result_values_digest", "upstream_identity"]
