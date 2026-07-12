"""Compute an indicator's ``input_fingerprint``.

Extracted from the worker (pure): a SHA-256 over the resolved input identities +
relationships + upstream result_sets + params + indicator version, per
``06_CANONICAL_DATA_MODEL.md`` "input_fingerprint". Recomputing an upstream (new
result_set id) or mutating containment under a scenario forces a downstream
recompute; folding in ``network_mode`` keeps walk/bike/car results distinct.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

from ghsci._hashing import canonical_digest
from ghsci.indicators._input_resolver import _ResolvedInput
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.storage.ids import IngestionRunId, ScenarioId

# Algorithm-bearing helpers OUTSIDE ``ghsci.indicators`` that kernels import
# (accessibility graph build/load + reprojection live with the loaders). Folded
# into the code-identity hash so editing them busts the result cache exactly
# like an in-package edit; ``_shared_helper_files`` fails loud if one moves so
# the list can't rot silently.
_SHARED_HELPER_MODULES = (
    "ghsci.loaders.builtins._geo",
    "ghsci.loaders.builtins._network_io",
)


def _shared_helper_files() -> list[tuple[str, Path]]:
    """``(module_name, source_path)`` for every shared helper hashed into
    :func:`indicator_code_version`."""
    out: list[tuple[str, Path]] = []
    for module_name in _SHARED_HELPER_MODULES:
        spec = importlib.util.find_spec(module_name)
        if spec is None or spec.origin is None:
            raise RuntimeError(
                f"code-version hash: shared helper module {module_name!r} not "
                "found — update _SHARED_HELPER_MODULES to match the move/rename"
            )
        out.append((module_name, Path(spec.origin)))
    return out


@functools.cache
def indicator_code_version() -> str:
    """SHA-256 over the source of the whole ``ghsci.indicators`` package.

    Folded into every indicator's ``input_fingerprint`` so that **changing the
    computation code invalidates the cache** — closing the silent-stale-results
    hole where editing a kernel formula (or a shared helper) without bumping the
    manual ``version`` label would reuse the prior result_set unchanged. This is
    the automatic code-identity term a software-defined-asset engine (Dagster
    code versions, dbt compiled-SQL diff) treats as non-optional.

    **Why package-wide, not per-kernel ``inspect.getsource(fn)``.** The catalog's
    formula logic is centralised in shared modules (``builtins/_kernels.py``,
    ``builtins/_network_io.py``) and most kernels are table-generated thin
    wrappers (``builtins/_factory.py``), so a per-function source hash would miss
    the edits that matter most. Hashing the package captures kernel bodies,
    shared helpers, the resolver, and this fingerprint module alike.

    **Granularity trade-off (intentional).** Any edit under ``ghsci/indicators/``
    busts every indicator's cache on the next run — but it does *not* change on
    unrelated deploys (frontend/API edits leave it constant), and in normal
    operation (no code edits) it is constant so re-running indicators on the same
    data still hits the cache. Within a single process it is computed once
    (``functools.cache``), so the "same inputs ⇒ same fingerprint ⇒ reuse"
    contract holds inside a run.

    Known cross-package helpers the kernels import (``_SHARED_HELPER_MODULES``:
    the accessibility graph I/O + reprojection under ``ghsci.loaders.builtins``)
    are hashed alongside the package, so editing them busts the cache too. The
    residual case NOT caught — an edit to an *unlisted* helper outside this
    package — falls back to the manual ``version`` label (the Dagster
    transitive-helper caveat).
    """
    pkg_dir = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for py in sorted(pkg_dir.rglob("*.py")):
        digest.update(py.relative_to(pkg_dir).as_posix().encode())
        digest.update(b"\0")
        digest.update(py.read_bytes())
        digest.update(b"\0")
    for module_name, path in _shared_helper_files():
        digest.update(module_name.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


class HasLineage(Protocol):
    """A persisted row whose fingerprint identity is ``(id, ingestion_run_id)``.

    Satisfied by ``FeatureRow`` / ``ObservationRow`` (both carry these fields).
    ``IndicatorResultRow`` deliberately does NOT (it has no ``id``), so it is
    fingerprinted via its upstream ``result_set`` identity instead (the
    ``upstream_result_set`` branch in :func:`compute_input_fingerprint`), never
    through this per-row path. Typing the row enumeration against this Protocol
    turns "row type missing a lineage field" from a silent ``("", "")`` collision
    (→ stale-result reuse) into a ``mypy`` error at the boundary."""

    @property
    def id(self) -> object: ...
    @property
    def ingestion_run_id(self) -> IngestionRunId: ...


class HasRelationshipLineage(Protocol):
    """A relationship row whose fingerprint identity is
    ``(id, derived_from_ingestion_run_id)`` — satisfied by ``RelationshipRow``."""

    @property
    def id(self) -> object: ...
    @property
    def derived_from_ingestion_run_id(self) -> IngestionRunId: ...


def compute_input_fingerprint(
    spec: IndicatorSpec,
    params: dict[str, Any],
    resolved_inputs: dict[str, _ResolvedInput],
    scenario_id: ScenarioId | None,
    network_mode: str | None = None,
) -> str:
    """SHA-256 fingerprint per ``06_CANONICAL_DATA_MODEL.md`` "input_fingerprint".

    Composition (sorted, canonicalized JSON): slug + version + code_version,
    scenario_id, network_mode, params, and per input alias either the upstream
    result_set identity, the projected (feature_id, value) items, or the sorted
    per-row ``(row_id, ingestion_run_id)`` tuples — plus, for grouped inputs, the
    sorted relationship lineage tuples, and for ``weighted_mean`` inputs the
    sorted weight-observation lineage tuples.

    ``code_version`` (the hash of the indicator package source) is what makes a
    kernel/helper edit invalidate the cache; the weight-observation lineage is
    what makes a population (weight) re-ingest invalidate Family-5 weighted means.
    """
    payload: dict[str, Any] = {
        "slug": spec.slug,
        "version": spec.version,
        # Automatic code-identity term: a kernel/helper edit changes this, so a
        # forgotten manual ``version`` bump can no longer silently reuse a stale
        # result. Constant when no indicator code changed (full reuse preserved).
        "code_version": indicator_code_version(),
        "scenario_id": str(scenario_id) if scenario_id else None,
        # Travel mode is a run dimension: a network-agnostic indicator (e.g.
        # population_per_sqkm) has identical inputs across modes, so without this
        # its fingerprint would collide and the second mode's apply would reuse
        # the first mode's result_set. Folding mode in keeps each mode's results
        # distinct (mirrors scenario_id).
        "network_mode": network_mode,
        "params": params,
        "inputs": {},
    }
    for alias, resolved in resolved_inputs.items():
        entry: dict[str, Any] = {}
        # For ``IndicatorResultInput``, identity is fully covered by
        # ``upstream_result_set: (id, input_fingerprint)`` — the upstream
        # result_set id changes whenever its rows do (recomputing always produces
        # a new id). ``IndicatorResultRow`` has no ``id`` / ``ingestion_run_id``
        # fields, so the per-row enumeration produced sorted lists of ``("", "")``
        # tuples — noise that paid 88k Pydantic ``__getattr__`` calls per call.
        # Skip it when an upstream result_set is present.
        if resolved.upstream_result_set is not None:
            rs = resolved.upstream_result_set
            entry["upstream_result_set"] = (
                str(rs.id),
                rs.input_fingerprint,
            )
        elif (
            isinstance(resolved.data, dict)
            and resolved.data
            and all(
                v is None or isinstance(v, int | float) for v in resolved.data.values()
            )
        ):
            # Slice 9 (extended): ObservationInput projection — data is
            # ``dict[FeatureId, float | None]``. Identity is the sorted
            # (feature_id, value) items; no row materialization cost. ``None``
            # (from projection="values_with_nulls") serialises to JSON null —
            # distinct from any numeric value, so the fingerprint correctly
            # differentiates "missing observation" from "value 0.0".
            entry["values"] = sorted(
                (
                    (str(k), float(v) if v is not None else None)
                    for k, v in resolved.data.items()
                ),
                key=lambda t: t[0],
            )
        else:
            row_iter = _iter_rows_for_fingerprint(resolved.data)
            entry["rows"] = sorted(_row_lineage_tuple(r) for r in row_iter)
        if resolved.relationships:
            entry["relationships"] = sorted(
                _relationship_lineage_tuple(r) for r in resolved.relationships
            )
        if resolved.weight_observations:
            # weighted_mean reads the *current* weight observations at compute
            # time (SQL pushdown when scenario_id is None, Python under a
            # scenario). Fold their lineage in so a weight (population) re-ingest
            # with an unchanged upstream result_set + containment still forces a
            # recompute. ObservationRow satisfies HasLineage (id, ingestion_run_id).
            entry["weights"] = sorted(
                _row_lineage_tuple(r) for r in resolved.weight_observations
            )
        payload["inputs"][alias] = entry
    return canonical_digest(payload)


def _iter_rows_for_fingerprint(data: Any) -> Iterator[HasLineage]:
    """Flatten the kernel-facing input shape so the fingerprint sees every row
    exactly once whether it came in as a flat list or a grouped dict.

    Aggregate-pushdown case: when ``data`` is ``dict[parent, float]`` (from
    ``IndicatorResultInput(aggregation='mean')``) there are no upstream rows
    materialised; the fingerprint's ``upstream_result_set.input_fingerprint``
    already covers identity for that branch. Yield nothing in that case."""
    if isinstance(data, dict):
        for group_rows in data.values():
            if not isinstance(group_rows, list):
                # Aggregate pushdown — scalar per parent. Identity is covered by
                # the upstream result_set fingerprint.
                return
            yield from group_rows
    else:
        yield from data


def _relationship_lineage_tuple(rel: HasRelationshipLineage) -> tuple[str, str]:
    """``(relationship_id, derived_from_ingestion_run_id)`` — identity tuple for
    a ``RelationshipRow`` carrying lineage for the fingerprint. Both fields are
    guaranteed by the ``HasRelationshipLineage`` Protocol (previously a silent
    ``getattr(..., None)`` → ``""`` fallback that could collide on a row type
    missing the field)."""
    return (str(rel.id), str(rel.derived_from_ingestion_run_id))


def _row_lineage_tuple(row: HasLineage) -> tuple[str, str]:
    """``(row_id, ingestion_run_id)`` — the per-row identity carrying lineage for
    the fingerprint. Both fields are now guaranteed by the ``HasLineage`` Protocol
    (typed, replacing a docstring promise + ``getattr(..., None)`` fallback)."""
    return (str(row.id), str(row.ingestion_run_id))


__all__ = ["compute_input_fingerprint", "indicator_code_version"]
