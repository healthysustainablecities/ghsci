"""Compute an indicator's ``input_fingerprint``.

Extracted from the worker (pure): a SHA-256 over the resolved input identities +
relationships + upstream result_sets' values + params + indicator version, per
``06_CANONICAL_DATA_MODEL.md`` "input_fingerprint". An upstream recompute that
stores other values, or mutating containment under a scenario, forces a
downstream recompute; one that stores the same values does not; folding in
``network_mode`` keeps walk/bike/car results distinct.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from ghsci._code_identity import (
    code_identity,
    files_digest,
    import_closure,
    source_digest,
    storage_code_files,
)
from ghsci._hashing import canonical_digest
from ghsci.indicators._input_resolver import _ResolvedInput
from ghsci.indicators._values_digest import upstream_identity
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import FeatureAttributeInput
from ghsci.storage.ids import IngestionRunId, ScenarioId


def _shared_core_files() -> list[Path]:
    """Source files whose edit busts EVERY indicator's cache (the shared level
    of the two-level code hash):

    - the engine itself: ``ghsci/indicators/*.py`` (IDL, decorator, registry,
      planner, worker, resolver, this module, …)
    - shared builtin helpers: ``ghsci/indicators/builtins/_*.py`` +
      ``builtins/__init__.py`` (kernel formula library, factory, param models,
      accessibility core/config, generated rollup table)
    - the spatial core: the whole ``ghsci.spatial`` package (graph I/O +
      reprojection — consumed by the accessibility kernels)

    Convention (load-bearing): a **public** module in ``builtins/`` (e.g.
    ``accessibility.py``, ``city_profile.py``) is a *family* module — its edits
    bust the slugs it defines and dependent families (the per-module level). A
    public module may also be a data table the families import (the destination
    registry, ``destinations.py``): its edits bust only its importers. An **underscore**
    module in ``builtins/`` is shared plumbing — its edits bust everything.
    ``_rollups.py`` defines slugs AND sits in the shared bucket; its edits are
    table-wide by nature, so bust-all is the correct grain there.

    ``methodology.py`` is left out: it is the table of rules, and the rules an
    indicator was computed under are in its key as data (``methodology_policy``,
    the SHA-256 of the resolved policy, which the worker puts in its params). Its
    bytes in the hash recomputed every indicator of every project whenever any
    version's rules moved, the project's own or not.
    """
    ind_dir = Path(__file__).resolve().parent
    spatial_spec = importlib.util.find_spec("ghsci.spatial")
    if spatial_spec is None or spatial_spec.origin is None:
        raise RuntimeError(
            "code-version hash: ghsci.spatial package not found — the spatial "
            "core is hashed into every indicator's cache identity"
        )
    spatial_dir = Path(spatial_spec.origin).resolve().parent

    files = [p for p in ind_dir.glob("*.py") if p.name != "methodology.py"]
    files += [
        p
        for p in (ind_dir / "builtins").glob("*.py")
        if p.name.startswith("_") or p.name == "__init__.py"
    ]
    files += list(spatial_dir.rglob("*.py"))
    files += _outside_dependency_files(ind_dir, spatial_dir)
    return sorted(set(files))


def _outside_dependency_files(ind_dir: Path, spatial_dir: Path) -> list[Path]:
    """Every ``ghsci`` module outside the indicator and spatial packages that
    the indicator code imports, transitively, plus the storage code inputs are
    read through (:func:`~ghsci._code_identity.storage_code_files`).

    Without them an edit to, say, ``ghsci.roi._geometry`` (geodesic areas) or
    a loader module the kernels import left the cache key unchanged, so a
    re-run could reuse a result the new code would compute differently. The
    walk goes through the family modules to find their imports, but adds no
    module inside ``ghsci.indicators``: that package keeps its two levels.
    """
    reached = import_closure([*ind_dir.rglob("*.py"), *spatial_dir.rglob("*.py")])
    outside = [
        p
        for p in reached
        if not p.is_relative_to(ind_dir) and not p.is_relative_to(spatial_dir)
    ]
    return [*outside, *storage_code_files()]


@functools.cache
def _shared_core_hash() -> str:
    """SHA-256 over the shared level (see ``_shared_core_files``) and the
    library versions."""
    return code_identity(_shared_core_files())


@functools.lru_cache(maxsize=256)
def _module_source_hash(module_name: str) -> str:
    """The defining module and its transitive builtin dependencies.

    Stop at the shared engine. An explicit import of a function from the builtin
    package facade conservatively includes its registration imports; skipping
    that facade would hide the function's defining module. Ordinary submodule
    imports remain scoped by the existing import-closure walker.
    """
    spec = importlib.util.find_spec(module_name)
    if spec is None or spec.origin is None or not Path(spec.origin).is_file():
        return "no-source"
    builtins = Path(__file__).resolve().parent / "builtins"
    path = Path(spec.origin).resolve()
    if not path.is_relative_to(builtins):
        # External definitions (including standalone test kernels) need no
        # source-tree-relative path; retain their defining-module identity.
        return source_digest(path.read_bytes())
    return files_digest(
        import_closure(
            [Path(spec.origin)],
            within=lambda p: p.is_relative_to(builtins),
        )
    )


def indicator_code_version(spec: IndicatorSpec) -> str:
    """Two-level code-identity term for one indicator, folded into its
    ``input_fingerprint`` so that **changing the computation code invalidates
    the cache** — the automatic term a software-defined-asset engine (Dagster
    ``code_version``, dbt compiled-SQL diff) treats as non-optional, without
    requiring authors to bump the manual ``version`` label.

    Composition: ``shared-core hash ⊕ defining-module hash`` —

    - the **shared level** (``_shared_core_files``: engine + underscore builtin
      helpers + ``ghsci.spatial``) busts every slug when the machinery or a
      shared formula changes;
    - the **per-module level** (the source file of ``spec.implementation_ref``'s
      module) busts only the slugs a family module defines — editing
      ``city_profile.py`` no longer forces the ~13-minute accessibility Dijkstras
      to recompute.

    The family level includes imported builtin helpers and families. Scientific
    resources are explicit, byte-addressed dependencies; absent resources fail
    closed instead of silently allowing reuse.
    """
    module_name = spec.implementation_ref.split(":", 1)[0]
    digest = hashlib.sha256()
    digest.update(_shared_core_hash().encode())
    digest.update(b"\0")
    digest.update(module_name.encode())
    digest.update(b"\0")
    digest.update(_module_source_hash(module_name).encode())
    for resource in sorted(spec.scientific_resources):
        package, name = resource.split(":", 1)
        digest.update(b"\0")
        digest.update(resource.encode())
        digest.update(b"\0")
        digest.update(
            hashlib.sha256(
                resources.files(package).joinpath(name).read_bytes()
            ).digest()
        )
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
    result_set's values digest, the projected (feature_id, value) items, or the
    sorted per-row ``(row_id, ingestion_run_id)`` tuples — plus, for grouped
    inputs, the sorted relationship lineage tuples, and for ``weighted_mean``
    inputs the sorted weight-observation lineage tuples.

    ``code_version`` (two-level: shared engine/helper hash ⊕ the slug's
    defining-module hash) is what makes a kernel/helper edit invalidate the
    cache; the weight-observation lineage is what makes a population (weight)
    re-ingest invalidate Family-5 weighted means.
    """
    payload: dict[str, Any] = {
        "slug": spec.slug,
        "version": spec.version,
        # Automatic code-identity term (two-level: shared core ⊕ defining
        # module), so a kernel/helper edit invalidates the cache without a
        # manual ``version`` bump — and an edit to one family module no longer
        # busts every other family's results. Constant when no indicator code
        # changed (full reuse preserved).
        "code_version": indicator_code_version(spec),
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
        declared = spec.inputs.get(alias)
        if resolved.database_digests:
            # Projection/aggregation pushdowns deliberately never materialise the
            # rows they summarize. Repository digests encode the same current-row
            # and relationship lineage and are retained as the compute audit term.
            entry["database_digests"] = dict(sorted(resolved.database_digests.items()))
            payload["inputs"][alias] = entry
            continue
        # ``FeatureAttributeInput`` is dispatched on its **declared type**, not on the
        # runtime shape of ``resolved.data``. Shape-sniffing is what made this branch
        # fragile in the first place: the ``elif`` below admits a dict only when every
        # value is numeric, so a grouped attribute (``dict[parent, dict[child, value]]``)
        # fell through to the row path, which yields nothing for a dict-of-dicts — the
        # attribute contributed *silently nothing* to the fingerprint, and changing an
        # overlap fraction would not have invalidated the result that was weighted by
        # it. Shape is also ambiguous at the edges: an empty grouped dict is
        # indistinguishable from an empty projection dict. Handling BOTH attribute
        # shapes by type here means neither can ever reach the shape tests.
        if isinstance(declared, FeatureAttributeInput):
            entry["attribute_values"] = _attribute_fingerprint_items(
                resolved.data, grouped=declared.grouped_by is not None
            )
            if resolved.relationships:
                entry["relationships"] = sorted(
                    _relationship_lineage_tuple(r) for r in resolved.relationships
                )
            payload["inputs"][alias] = entry
            continue
        # For ``IndicatorResultInput``, identity is the digest of the values the
        # upstream stored (``upstream_identity``), not its result_set id and
        # fingerprint: those move whenever it recomputes, and the fingerprint
        # carries its code identity, so a recompute to the same values used to
        # invalidate every consumer (early cutoff, ``_values_digest``).
        # ``IndicatorResultRow`` has no ``id`` / ``ingestion_run_id``
        # fields, so the per-row enumeration produced sorted lists of ``("", "")``
        # tuples — noise that paid 88k Pydantic ``__getattr__`` calls per call.
        # Skip it when an upstream result_set is present.
        if resolved.upstream_result_set is not None:
            entry["upstream_result_set"] = upstream_identity(
                resolved.upstream_result_set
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
        if resolved.weight_multipliers:
            # The coverage multipliers (each cell's analysis_region_overlap_fraction)
            # behind a weighted_mean. These are *values*, not row lineage: the
            # multiplier lives in curated.feature.attributes_json, so a re-derivation
            # that changes a fraction leaves row ids and ingestion runs looking
            # untouched — only the number moves. Fingerprinting the numbers is
            # therefore the only thing that makes "changing only the overlap fraction"
            # invalidate every population-weighted regional result.
            #
            # Conservatively the WHOLE current set, not just the cells that
            # participated: the pushdown returns aggregates, so the resolver cannot
            # know which children the SQL actually touched without another query. Over-
            # invalidation is safe; under-invalidation serves stale science.
            #
            # `float(m)` alone would crash here — the repository deliberately preserves
            # a missing attribute as None (distinct from 0.0), so None must survive
            # into the payload rather than blow up on the way in.
            entry["weight_multipliers"] = sorted(
                (
                    (str(feature_id), float(m) if m is not None else None)
                    for feature_id, m in resolved.weight_multipliers.items()
                ),
                key=lambda t: t[0],
            )
        payload["inputs"][alias] = entry
    return canonical_digest(payload)


def _attribute_fingerprint_items(
    data: Any, *, grouped: bool
) -> list[tuple[str, float | None]] | list[tuple[str, str, float | None]]:
    """A ``FeatureAttributeInput``'s resolved values, as sorted identity tuples.

    Flat: ``(feature_id, value)``. Grouped: ``(parent_id, feature_id, value)``.

    ``None`` survives into the payload rather than being coerced — the repository
    deliberately keeps a *missing* attribute distinct from ``0.0``, and the fingerprint
    must keep them distinct too, or a cell losing its coverage fraction would look
    identical to a cell legitimately outside the region."""
    if grouped:
        return sorted(
            (
                (str(parent_id), str(child_id), None if v is None else float(v))
                for parent_id, children in data.items()
                for child_id, v in children.items()
            ),
            key=lambda t: (t[0], t[1]),
        )
    return sorted(
        ((str(k), None if v is None else float(v)) for k, v in data.items()),
        key=lambda t: t[0],
    )


def _iter_rows_for_fingerprint(data: Any) -> Iterator[HasLineage]:
    """Flatten the kernel-facing input shape so the fingerprint sees every row
    exactly once whether it came in as a flat list or a grouped dict.

    Aggregate-pushdown case: when ``data`` is ``dict[parent, float]`` (from
    ``IndicatorResultInput(aggregation='mean')``) there are no upstream rows
    materialised; the fingerprint's ``upstream_result_set`` term (the upstream's
    values digest) already covers identity for that branch. Yield nothing in
    that case."""
    if isinstance(data, dict):
        for group_rows in data.values():
            if not isinstance(group_rows, list):
                # Aggregate pushdown — scalar per parent. Identity is covered by
                # the upstream result_set's values digest.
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
