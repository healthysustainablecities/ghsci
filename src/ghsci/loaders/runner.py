"""Loader runner.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract": the
runner dispatches by provider (derived or external-fetch), and applies any
``CuratedWriteBatch`` atomically to
the project's per-project DB via ``apply_curated_write_batch``.

The runner drives both loader providers. A ``provider="derived"`` loader
declares ``derive(ctx, upstreams) -> CuratedWriteBatch`` and the runner invokes
it with the upstream results dict. An external-fetch loader declares the
``fetch_raw`` → ``standardize`` → ``to_curated`` chain, which the runner runs in
order (``_invoke_external``), raising ``LoaderRegistryError`` if a declared
step's method is missing.

One ``catalog.ingestion_run`` row is emitted per loader invocation, keyed by the
input fingerprint so a re-apply with unchanged inputs reuses the prior run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ghsci.loaders.columnar import ColumnarCuratedBatch

import gc
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ghsci._hashing import tagged_digest
from ghsci._params import validate_params
from ghsci.cache.artifacts import artifact_cache_for
from ghsci.cache.sources import source_catalog_for
from ghsci.domain import SourceUpdateMode
from ghsci.loaders._ingestion import (
    IngestionRunLifecycle,
    RawAssetRecorder,
    ingestion_idempotency_key,
    loader_code_version,
)
from ghsci.loaders.dag import topological_order, upstream_roles
from ghsci.loaders.decorator import LoaderDefinitionError, LoaderSpec
from ghsci.loaders.filters import (
    FeatureFilter,
    ThresholdFilter,
    apply_filters,
)
from ghsci.loaders.pins import pinned_sources_for, step_identity
from ghsci.loaders.registry import LoaderRegistry, LoaderRegistryError
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    BuildFiltersHook,
    CuratedWriteBatch,
    DeriveHook,
    LoaderContext,
    ResolvedSource,
    ResolveRuntimeParamsHook,
    ResolveSourceHook,
    SourceFingerprintHook,
    SourceSelectorHook,
)
from ghsci.performance import current_task_performance
from ghsci.storage.curated_batch import LazyApplied
from ghsci.storage.grid_layers import is_grid_layer
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    RunId,
)

_log = logging.getLogger(__name__)

# Observation and relationship digests ride in the manifest's digest map (no schema
# change, so both storage engines get them): ``observation:<feature type>:<attribute
# key>`` and ``relationship:<child feature type>:<kind>``. A key may itself contain
# ":", so parse with ``split(":", 2)``. ``grid_layer:<attribute key>`` is the digest
# of a layer the step wrote, "" for one it left absent.
_OBSERVATION_DIGEST_PREFIX = "observation:"
_RELATIONSHIP_DIGEST_PREFIX = "relationship:"
_GRID_LAYER_DIGEST_PREFIX = "grid_layer:"


def _observation_pairs(batch: Any, columnar: bool) -> set[tuple[str, str]] | None:
    """``(feature type, attribute key)`` of every observation ``batch`` wrote or
    retired, or ``None`` when a type cannot be resolved from the batch itself. A grid
    layer is not one (``_grid_layer_digests``)."""
    if columnar:
        return (
            {(batch.features.type_slug, batch.observations.attribute_key)}
            if batch.n_observations
            else set()
        )
    type_of = {f.id: f.type_slug for f in batch.features}
    pairs = {s for s in batch.retired_observation_scopes if not is_grid_layer(*s)}
    for observation in batch.observations:
        type_slug = type_of.get(observation.feature_id)
        if type_slug is None:
            return None
        pairs.add((type_slug, observation.attribute_key))
    return pairs


def _relationship_pairs(batch: Any, columnar: bool) -> set[tuple[str, str]] | None:
    """``(child feature type, relationship kind)`` of every relationship ``batch``
    wrote (the scope a relationship generation is kept for), or ``None`` when a child's
    type cannot be resolved from the batch itself."""
    if columnar:
        return (
            {(batch.features.type_slug, batch.relationships.relationship_kind)}
            if batch.n_relationships
            else set()
        )
    type_of = {f.id: f.type_slug for f in batch.features}
    pairs: set[tuple[str, str]] = set()
    for relationship in batch.relationships:
        type_slug = type_of.get(relationship.child_feature_id)
        if type_slug is None:
            return None
        pairs.add((type_slug, relationship.relationship_kind))
    return pairs


def _describe_filters(filters: list[Any]) -> str:
    """Name the filters that ran, for the "removed ALL features" errors.

    Those messages used to guess ("lower the population/area threshold"), which
    is wrong for any loader whose threshold is neither population nor area, and
    wrong again whenever the attribute is simply absent and ``on_missing="drop"``
    did the dropping. A ThresholdFilter already knows its attribute and policy,
    so state them instead of guessing.
    """
    described = [
        (
            f"{flt.attribute} >= {flt.threshold.value}"
            f" (on_missing={flt.threshold.on_missing}"
            f"{', rounded' if flt.round_value else ''})"
        )
        if isinstance(flt, ThresholdFilter)
        else type(flt).__name__
        for flt in filters
    ]
    return ", ".join(described) or "none"


@dataclass(frozen=True)
class _ComposedIdentity:
    """One loader invocation's full input identity (see ``_compose_identity``)."""

    upstream_identities: list[str]
    # Per source part, for a loader that resolves its source; else ``None``.
    selectors: dict[str, str] | None
    resolved_sources: dict[str, ResolvedSource] | None
    source_content_sha256: str | None
    input_fingerprint: str


def _output_identity(
    digests: dict[str, str] | None, *, std_asset: Any, raw_asset: Any
) -> str | None:
    """What a loader stored, as its consumers' reuse keys read it: the digests
    of its output manifest (one per produced feature type, observation and
    relationship scope, and grid layer), which move only when what it stored does.

    ``None`` when there is no such answer, and its consumers key on its run:
    nothing was digested (an empty batch, or the manifest write failed), or it also
    wrote files its consumers read by path (osm's PBF and GeoParquet), which no
    digest describes."""
    if not digests or std_asset is not None or raw_asset is not None:
        return None
    return tagged_digest("loader_output", digests)


def _upstream_identity(role: str, result: LoaderRunResult) -> str:
    """One upstream's term in a consumer's reuse key: what it stored
    (:func:`_output_identity`), else the run that stored it."""
    return f"{role}={result.output_identity or result.ingestion_run_id}"


class LoaderRunner:
    """Runs a topo-ordered chain of loaders against a project backend.

    The runner is stateful per project apply: it accumulates upstream
    results in memory so each derived loader's ``derive`` method
    receives a ``upstreams`` dict keyed by ``integration_role``.
    """

    def __init__(
        self,
        *,
        project_backend: Any,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        phase_run_id: RunId,
        scratch_dir: Path,
        artifact_dir: Path | None = None,
        cache_dir: Path | None = None,
        cache_catalog_path: Path | None = None,
        cache_enabled: bool = True,
        code_version: str = "v1",
        registry: LoaderRegistry | None = None,
        force_refresh: bool = False,
        source_update_mode: SourceUpdateMode = "use_available",
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._phase_run_id = phase_run_id
        self._scratch_dir = scratch_dir
        self._artifact_dir = artifact_dir
        self._cache_dir = cache_dir
        self._cache_catalog_path = cache_catalog_path
        self._cache_enabled = cache_enabled
        # Cache policy and source freshness are independent operational inputs.
        self._force_refresh = force_refresh
        self._source_update_mode = source_update_mode
        self._code_version = code_version
        self._registry = registry
        self._ingestion = IngestionRunLifecycle(
            backend=project_backend,
            project_id=project_id,
            code_version=code_version,
            phase_run_id=phase_run_id,
            config_snapshot_id=config_snapshot_id,
        )
        self._asset_recorder = RawAssetRecorder(backend=project_backend)

    def run(
        self,
        loaders: list[type],
        *,
        sources: dict[str, DataSourceId] | None = None,
        params_by_role: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, LoaderRunResult]:
        """Run ``loaders`` in topological order; return results keyed by
        ``integration_role``.

        ``sources`` maps integration_role → already-registered
        ``DataSourceId``. Required for any loader that writes to
        ``catalog.data_source`` rows; if a role is missing the runner
        raises before invoking the loader.

        ``params_by_role`` maps integration_role → loader params dict
        (the value lands on ``LoaderContext.params``). When the
        loader declares a ``parameters`` Pydantic model on its
        ``LoaderSpec``, the runner validates the params against it
        and raises if validation fails (decorator-time-only typing
        is insufficient — values come from project config at
        runtime). When no params dict is supplied for a role, the
        loader receives an empty params dict.
        """
        sources = dict(sources or {})
        params_by_role = dict(params_by_role or {})
        ordered = topological_order(loaders, registry=self._registry)
        results: dict[str, LoaderRunResult] = {}
        for cls in ordered:
            results = self.run_one(
                cls,
                results=results,
                sources=sources,
                params_by_role=params_by_role,
            )
        return results

    def run_one(
        self,
        cls: type,
        *,
        results: dict[str, LoaderRunResult],
        sources: dict[str, DataSourceId],
        params_by_role: dict[str, dict[str, Any]],
    ) -> dict[str, LoaderRunResult]:
        """Run a single loader with the given upstream ``results``;
        return a *new* dict containing the original results plus the
        new loader's result keyed by integration_role.

        Used by the M6 orchestrator (``ghsci.orchestration``) to
        drive loaders one at a time so each ``loader_step`` task can
        be transitioned through ``ready → running → succeeded|failed``
        independently. The full-chain ``run()`` method composes by
        repeatedly calling this.
        """
        performance_started = time.perf_counter()
        recorder = current_task_performance()

        # Top-level phases must stay EXCLUSIVE so they sum to wall time
        # (performance.py module docstring). Download/extract/parse primitives
        # record their own top-level phases from inside the spans below
        # (population/GTFS download inside resolve_runtime_params, OSM
        # download + AOI extract + QuackOSM inside _invoke_loader), so each
        # span subtracts whatever the primitives attributed during it.
        _primitive_names = ("fetch_raw", "aoi_extract", "standardize")

        def _primitive_seconds() -> float:
            if recorder is None:
                return 0.0
            return sum(recorder.phase_total(name) for name in _primitive_names)

        span_t = performance_started
        span_p = _primitive_seconds()

        def _record_span(name: str) -> None:
            nonlocal span_t, span_p
            now_t = time.perf_counter()
            now_p = _primitive_seconds()
            if recorder is not None:
                recorder.add_phase(name, max(0.0, (now_t - span_t) - (now_p - span_p)))
            span_t, span_p = now_t, now_p

        spec: LoaderSpec = cls.__loader_spec__  # type: ignore[attr-defined]
        source_id = sources.get(spec.integration_role)
        if source_id is None:
            raise LoaderRegistryError(
                f"loader {spec.integration_role!r} requires a "
                "registered data_source; none provided in sources",
            )

        # Validate params BEFORE opening an ingestion_run so a
        # malformed config doesn't leave an orphan 'running' row
        # behind. Per 09_INDICATOR_LIFECYCLE.md "Validation surfaces"
        # surface 2 (sync/plan-time equivalent).
        params = self._validate_params(
            spec, params_by_role.get(spec.integration_role, {})
        )

        # Optional runtime-params hook: a loader may need a value that
        # is only known once its upstreams have run (e.g. OsmLoader's
        # ``aoi_bbox`` derived from the resolved region geometry, which
        # for place/file regions is not known at plan time). The hook
        # runs AFTER param validation and BEFORE the fingerprint +
        # idempotency key, so the injected value flows into both. It
        # must return params that still satisfy the spec's parameters
        # model — the runner re-validates immediately below, so an
        # injected-key typo fails loud here rather than passing
        # through silently. No-op for the loaders that don't declare
        # it.
        params = self._resolve_runtime_params(cls, spec, params, results)
        _record_span("resolve_params")

        identity = self._compose_identity(
            cls,
            spec=spec,
            source_id=source_id,
            params=params,
            results=results,
            record_span=_record_span,
        )
        source_content_sha256 = identity.source_content_sha256
        input_fingerprint = identity.input_fingerprint

        ingestion_run, reused, reused_results = self._try_reuse(
            cls,
            spec=spec,
            source_id=source_id,
            params=params,
            identity=identity,
            results=results,
            recorder=recorder,
            record_span=_record_span,
        )
        if reused_results is not None:
            return reused_results

        ctx = self._build_context(
            spec=spec,
            source_id=source_id,
            ingestion_run_id=ingestion_run.id,
            params=params,
            input_fingerprint=input_fingerprint,
            source_content_sha256=source_content_sha256,
            resolved_sources=identity.resolved_sources,
        )
        if reused and self._requires_artifact_repair(ingestion_run.id):
            # Only damaged declared outputs require bypassing file-cache hits.
            # Canonical drift or an evicted raw extract must not bypass a usable
            # pinned clip: a rebuild is not a request to advance source data.
            ctx = ctx.model_copy(update={"force_refresh": True})

        _record_span("build_context")

        gc_was_enabled = False
        run_details: dict[str, Any] = {}
        try:
            # Loader derives build long Python lists of small Pydantic
            # objects (FeatureWrite, RelationshipWrite). Generational GC
            # rescans the growing pool repeatedly — sample analysis of
            # the Las Palmas SamplePointLoader stack showed >80% of
            # wall-time in gc_collect_main / deduce_unreachable. Disable
            # GC for the duration of the derive + apply (a single
            # explicit collect happens at the end). Standard Python
            # perf pattern for bulk-construction workloads.
            gc_was_enabled = gc.isenabled()
            gc.disable()
            batch, applied, std_asset, raw_asset, t3 = self._build_and_persist(
                cls,
                spec,
                ctx,
                results,
                ingestion_run.id,
                reused,
                recorder,
                _primitive_seconds,
                run_details,
            )
            digests = self._complete_output(
                cls,
                spec,
                params,
                source_id,
                ingestion_run.id,
                reused,
                batch,
                std_asset,
                raw_asset,
                run_details,
            )
        except Exception as exc:
            self._record_failure(exc, ingestion_run.id, reused, run_details)
            raise
        finally:
            if gc_was_enabled:
                gc.enable()
                gc.collect()

        # A source becomes the project's durable pin only after its complete
        # loader transaction succeeded. A failed download or validation must
        # leave the last usable source selected.
        self._pin_source(identity, spec, raw_asset)

        # Post-persist bookkeeping (asset inventory, ingestion completion,
        # source pin) — attributed so top-level phases sum to task wall time.
        # Re-anchor the span marks at persist end: derive/validate/persist were
        # recorded via t0..t3 above, and their primitive share is already
        # subtracted there (no primitives run after t3).
        span_t = t3
        span_p = _primitive_seconds()
        _record_span("finalize")

        return {
            **results,
            spec.integration_role: LoaderRunResult(
                loader_cls=cls,
                spec=spec,
                ingestion_run_id=ingestion_run.id,
                batch=batch,
                applied=applied,
                standardized_asset=std_asset,
                raw_asset=raw_asset,
                output_identity=_output_identity(
                    digests, std_asset=std_asset, raw_asset=raw_asset
                ),
                params=params,
                source_content_sha256=source_content_sha256,
            ),
        }

    # ---- internals --------------------------------------------------

    def _resolve_runtime_params(
        self,
        cls: type,
        spec: LoaderSpec,
        params: dict[str, Any],
        results: dict[str, LoaderRunResult],
    ) -> dict[str, Any]:
        """Resolve dynamic inputs before composing any ingestion identity."""
        resolve_runtime: ResolveRuntimeParamsHook | None = getattr(
            cls, "resolve_runtime_params", None
        )
        if callable(resolve_runtime):
            upstreams_for_hook = {
                role: results[role]
                for role in upstream_roles(spec, results)
                if role in results
            }
            # ``force_refresh`` lets a fetch hook bypass its own cache (e.g.
            # population's ``force_refetch``) so a 'refresh sources' apply pulls
            # the latest upstream. Hooks that don't fetch ignore the kwarg.
            params = self._validate_params(
                spec,
                resolve_runtime(
                    params,
                    upstreams_for_hook,
                    # OSM performs cheap validator checks through its contextual
                    # fingerprint. GTFS/population providers do not consistently
                    # expose validators, so an explicit update check must fetch
                    # their candidate payload and let the content hash decide
                    # whether downstream work is actually stale.
                    force_refresh=(
                        self._force_refresh
                        or self._source_update_mode == "check_for_updates"
                        or not self._cache_enabled
                    ),
                ),
            )
        return params

    def _build_and_persist(
        self,
        cls: type,
        spec: LoaderSpec,
        ctx: LoaderContext,
        results: dict[str, LoaderRunResult],
        ingestion_run_id: Any,
        reused: bool,
        recorder: Any,
        primitive_seconds: Callable[[], float],
        run_details: dict[str, Any],
    ) -> tuple[Any, Any, Any, Any, float]:
        """Build, filter, validate, then atomically publish canonical rows."""

        t0 = time.perf_counter()
        p0 = primitive_seconds()
        batch, std_asset, raw_asset = self._invoke_loader(cls, spec, ctx, results)
        # The code the rows were computed with, by the identity the reuse key
        # hashed: what a later comparison of this run against the deployed
        # code reads, since ``code_version`` is the deployed commit.
        run_details.update(
            {
                **batch.details_json,
                "loader_code_version": loader_code_version(cls),
            }
        )
        from ghsci.loaders.columnar import batch_counts as _batch_counts

        # Filter phase: drop features the layer's configured filters reject
        # (cascading their observations + relationships), before Validate +
        # Persist. No-op for loaders that declare no ``build_filters`` hook.
        batch = self._apply_filter_phase(cls, ctx, batch)
        t1 = time.perf_counter()
        p1 = primitive_seconds()
        self._evaluate_expectations(spec, batch, ingestion_run_id)
        t2 = time.perf_counter()
        applied = self._backend.apply_curated_write_batch(batch)
        t3 = time.perf_counter()
        n_feat, n_obs, n_rel, n_layers = _batch_counts(batch)
        if recorder is not None:
            recorder.add_phase("derive_and_filter", max(0.0, (t1 - t0) - (p1 - p0)))
            recorder.add_phase("validate", t2 - t1)
            recorder.add_phase("persist_curated", t3 - t2)
            recorder.increment("features", n_feat)
            recorder.increment("observations", n_obs)
            recorder.increment("relationships", n_rel)
            recorder.increment("grid_layers", n_layers)
            recorder.increment("reused_ingestion", int(reused))
        if os.environ.get("GHSCI_LOADER_TIMING"):
            print(  # noqa: T201 — env-gated dev diagnostic
                f"  loader {spec.integration_role:>16s} "
                f"derive={(t1 - t0):.1f}s "
                f"expect={(t2 - t1):.2f}s "
                f"apply={(t3 - t2):.1f}s "
                f"feats={n_feat:,} "
                f"obs={n_obs:,} "
                f"rels={n_rel:,} "
                f"layers={n_layers}",
                flush=True,
            )
        return batch, applied, std_asset, raw_asset, t3

    def _complete_output(
        self,
        cls: type,
        spec: LoaderSpec,
        params: dict[str, Any],
        source_id: DataSourceId,
        ingestion_run_id: Any,
        reused: bool,
        batch: Any,
        std_asset: Any,
        raw_asset: Any,
        run_details: dict[str, Any],
    ) -> dict[str, str] | None:
        """Inventory and completion precede best-effort manifest publication."""

        if not reused:
            # Raw-zone inventory: record the external files this loader
            # read/fetched, so the Data page can show provenance. Skipped
            # on reuse — an identical re-apply already has its rows
            # (registration is idempotent on storage_uri anyway).
            self._asset_recorder.record(
                cls,
                params=params,
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                raw_asset=raw_asset,
            )
        # A REUSED run reaches here only when the store had diverged from it (the
        # manifest check failed: A -> B -> A) and the batch was derived and written
        # again, so this run is once more the one that produced what is in the store.
        # Its ``completed_at`` and details say so; left as they were, B stays the
        # newest settled run and everything that asks "which run is current" (the
        # Data page) keeps describing B. A no-op reuse never gets here and rewrites
        # nothing.
        self._ingestion.complete(
            ingestion_run_id,
            status="succeeded",
            details_json=run_details,
        )
        if reused:
            self._ingestion.record_reuse(ingestion_run_id)
        # Durable output manifest — the reuse no-op path's rehydration
        # source. Written after EVERY successful persist (idempotent
        # replace), including reused-identity full-path runs: a project
        # whose ingestion identity predates the manifest table would
        # otherwise never populate one and never reach the no-op path.
        # Best-effort: a write failure only costs the next identical
        # apply the old full-recompute path.
        return self._write_output_manifest(
            spec=spec,
            source_id=source_id,
            ingestion_run_id=ingestion_run_id,
            batch=batch,
            std_asset=std_asset,
            raw_asset=raw_asset,
        )

    def _record_failure(
        self,
        exc: Exception,
        ingestion_run_id: Any,
        reused: bool,
        run_details: dict[str, Any],
    ) -> None:
        """A secondary bookkeeping failure must not replace the original."""

        # Recording WHY a loader failed must never replace the failure
        # itself, and must never be attempted on a database the failure just
        # killed — this write targets ``catalog.ingestion_run`` in the
        # project DB, i.e. the very connection a fatal invalidates.
        #
        # ``reused`` is deliberately still honoured: a reused ingestion_run
        # is a previously SUCCESSFUL logical input, and a later attempt
        # failing while reapplying it must not rewrite that row.
        if not reused:
            if getattr(self._backend, "is_database_invalidated", False):
                # Explicit property, zero native calls. Asking a poisoned
                # connection anything through the normal surface would raise
                # here — inside the handler for the original failure.
                exc.add_note(
                    "ingestion_run completion skipped: project database "
                    "was invalidated by a fatal error"
                )
            else:
                try:
                    self._ingestion.complete(
                        ingestion_run_id,
                        status="failed",
                        details_json=getattr(exc, "details_json", run_details),
                        error=str(exc),
                    )
                except Exception:  # noqa: BLE001
                    # Secondary failures are evidence, not the headline: log
                    # and attach, then re-raise the original below. A bare
                    # `pass` here would protect the original but destroy the
                    # only record of why bookkeeping also failed.
                    _log.exception("failed to record ingestion_run failure")
                    exc.add_note("recording the ingestion_run failure also failed")

    def _pin_source(
        self, identity: _ComposedIdentity, spec: LoaderSpec, raw_asset: Any | None
    ) -> None:
        """Record the project's durable pin of every source part after a
        successful (or successfully reused) loader pass, and drop the pins of
        parts the step no longer reads. Pins are provenance, not cache: they
        need only the control plane.

        Part ``""`` also records the raw SHA-256 the identity resolved to: once
        an OSM extract has left the cache, those bytes are how a rerun finds
        the clipped PBF that was cut from them (``OsmLoader.fetch_raw``)."""
        resolved = identity.resolved_sources
        if resolved is None or self._cache_catalog_path is None:
            return
        catalog = source_catalog_for(str(self._cache_catalog_path.resolve()))
        project_id, role = str(self._project_id), spec.integration_role
        previous = {
            pin.source_part: pin.identity_sha256
            for pin in catalog.list_project_sources(project_id, role)
        }
        for part, source in resolved.items():
            if part == "" and raw_asset is not None:
                # the stored pin is the whole record: the bytes go in it too
                source = source.model_copy(
                    update={"content_sha256": raw_asset.content_sha256}
                )
            catalog.pin_project_source(
                project_id=project_id,
                loader_role=role,
                source_part=part,
                provider=source.provider,
                source_key=source.source_key,
                identity_sha256=source.identity_sha256,
                content_sha256=source.content_sha256,
                resolved_json=source.model_dump_json(),
            )
        for part in previous.keys() - (identity.selectors or {}).keys():
            catalog.drop_project_source(project_id, role, part)
        moved = sum(
            1
            for part, source in resolved.items()
            if part in previous and previous[part] != source.identity_sha256
        )
        recorder = current_task_performance()
        if moved and recorder is not None:
            recorder.increment("source_pin_moved", moved)

    def _write_output_manifest(
        self,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        ingestion_run_id: Any,
        batch: CuratedWriteBatch | ColumnarCuratedBatch,
        std_asset: Any,
        raw_asset: Any,
    ) -> dict[str, str] | None:
        """Persist what this succeeded run produced (see migration 0011), and
        return its digests (``None`` when the write failed, or a layer the batch wrote
        cannot be read back).

        The digests are read AFTER persist, so they describe exactly the
        canonical state a later identical apply must find to trust the
        manifest."""
        try:
            from ghsci.loaders.columnar import ColumnarCuratedBatch as _Col
            from ghsci.storage.interfaces.loader_manifest import LoaderOutputManifest

            if isinstance(batch, _Col):
                # Columnar batches are single-type by construction: `type_slug`
                # is a batch-uniform scalar, not a column.
                produced_types = [batch.features.type_slug]
                n_features = batch.n_features
                n_observations = batch.n_observations
                n_relationships = batch.n_relationships
            else:
                produced_types = sorted({f.type_slug for f in batch.features})
                n_features = len(batch.features)
                n_observations = len(batch.observations)
                n_relationships = len(batch.relationships)
            digests = {
                t: self._backend.feature.digest_current_features(feature_type_slug=t)
                for t in produced_types
            }
            # A canonical grid carries its population ONLY as observations on
            # features whose ids and lineage do not change when the source does, so
            # the feature digest alone cannot tell "same lattice, other source"
            # apart. Without these a return to an earlier source (A -> B -> A)
            # rehydrated B's observations under A's identity.
            pairs = _observation_pairs(batch, isinstance(batch, _Col))
            if pairs is None:
                # Written on features other loaders keep (greenness): the batch
                # cannot name their types, and the store can without one row per
                # observation coming back.
                pairs = self._backend.observation.list_current_observation_scopes(
                    source_id=source_id
                )
            for type_slug, attribute_key in sorted(pairs):
                digests[f"{_OBSERVATION_DIGEST_PREFIX}{type_slug}:{attribute_key}"] = (
                    self._backend.observation.digest_current_observations(
                        attribute_key=attribute_key, feature_type_slug=type_slug
                    )
                )
            # The same for the edges: the grid's containment edges point at the REGION,
            # and a region that was edited and reverted is re-derived under a fresh id,
            # which retires them without touching a cell or an observation.
            for type_slug, kind in sorted(
                _relationship_pairs(batch, isinstance(batch, _Col)) or ()
            ):
                digests[f"{_RELATIONSHIP_DIGEST_PREFIX}{type_slug}:{kind}"] = (
                    self._backend.feature_relationship.digest_current_relationship_lineage(
                        relationship_kind=cast(Any, kind), child_type_slug=type_slug
                    )
                )
            if isinstance(batch, CuratedWriteBatch):
                digests |= self._grid_layer_digests(batch)
            self._backend.loader_manifest.commit_manifest(
                LoaderOutputManifest(
                    ingestion_run_id=str(ingestion_run_id),
                    integration_role=spec.integration_role,
                    produced_feature_types=produced_types,
                    feature_digests=digests,
                    feature_count=n_features,
                    observation_count=n_observations,
                    relationship_count=n_relationships,
                    batch_details_json=dict(batch.details_json),
                    required_artifacts=batch.required_artifacts,
                    standardized_asset_json=(
                        std_asset.model_dump(mode="json")
                        if std_asset is not None
                        else None
                    ),
                    raw_asset_json=(
                        raw_asset.model_dump(mode="json")
                        if raw_asset is not None
                        else None
                    ),
                )
            )
        except Exception:  # noqa: BLE001
            _log.warning(
                "loader output manifest write failed for %r; the next identical "
                "apply will take the full recompute path",
                spec.integration_role,
                exc_info=True,
            )
            return None
        return digests

    def _grid_layer_digests(self, batch: CuratedWriteBatch) -> dict[str, str]:
        """The store's digest of each layer ``batch`` wrote, "" for each it retired.
        Raises when a written layer is not there."""
        digests = {
            f"{_GRID_LAYER_DIGEST_PREFIX}{key}": ""
            for type_slug, key in batch.retired_observation_scopes
            if is_grid_layer(type_slug, key)
        }
        for layer in batch.grid_layers:
            key = layer.attribute_key
            digest = self._backend.grid_layers.digest(key)
            if digest is None:
                raise RuntimeError(f"the grid layer {key!r} was not stored")
            digests[f"{_GRID_LAYER_DIGEST_PREFIX}{key}"] = digest
        return digests

    # Sole ``batch.features`` consumer downstream is the region bbox helper
    # (_upstreams._selected_region_feature); rehydrating the staged batch is
    # therefore only needed for small outputs. Cap keeps a 100k-row loader's
    # rehydration from paying a pointless FeatureWrite conversion.
    _BATCH_REHYDRATE_MAX_FEATURES = 16

    def _compose_identity(
        self,
        cls: type,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: Any,
        results: dict[str, LoaderRunResult],
        record_span: Callable[[str], None],
    ) -> _ComposedIdentity:
        """The loader's full input identity, as one testable unit.

        This is the subtlest correctness surface in the runner and used to be
        inline in ``run_one`` where it could not be exercised in isolation.

        Upstream identity: without threading each upstream's identity into the
        idempotency key, a downstream loader (e.g. ``grid_cells`` whose own
        params are constant) would reuse its prior ingestion_run even when its
        UPSTREAM ``region`` produced different output — bbox change → same
        grid params → grid silently reuses the OLD grid ingestion_run while
        writing a different tessellation under that old lineage. The Codex M6
        adversarial review caught this. The identity is what the upstream
        stored (:func:`_upstream_identity`), so an upstream that re-derives
        the same rows leaves its consumers' keys, and their output, as they
        were.

        Source content: loaders that read files / fetch URLs declare
        ``source_fingerprint(params) -> str``. The method must return a
        non-empty hash OR raise — it must NEVER return None for "content
        missing/unreadable", because a None return would let the idempotency
        key collapse to params-only and silently reuse a stale succeeded
        ingestion_run when the source file is now missing or otherwise
        inaccessible. Loaders without external content simply don't declare
        the method. ``resolve_source_with_context`` supersedes it for loaders
        that select their source once per attempt and read what they selected
        (OSM's pinned extract, a layer loader's scene list): such a loader names
        its source parts (``source_selector``), is handed the parts pinned for
        them (:func:`pinned_sources_for`), and the step's identity is
        :func:`step_identity` of what it resolved.

        The returned ``input_fingerprint`` (params + upstream identity +
        source content) is also the Tier-2 artifact cache key — computed
        WITHOUT the force-refresh salt so cache keys stay stable across
        applies; the refresh bust is handled by
        ``get_or_build(force=ctx.force_refresh)``.
        """
        upstream_identities = sorted(
            _upstream_identity(role, results[role])
            for role in upstream_roles(spec, results)
            if role in results
        )

        resolve_source: ResolveSourceHook | None = getattr(
            cls, "resolve_source_with_context", None
        )
        fingerprint_fn: SourceFingerprintHook | None = getattr(
            cls, "source_fingerprint", None
        )
        selectors: dict[str, str] | None = None
        resolved_sources: dict[str, ResolvedSource] | None = None
        source_content_sha256: str | None
        if callable(resolve_source):
            # The decorator guarantees it alongside ``resolve_source_with_context``.
            select: SourceSelectorHook = cls.source_selector  # type: ignore[attr-defined]
            selectors = select(params)
            resolved_sources = resolve_source(
                params,
                cache_catalog_path=self._cache_catalog_path,
                cache_enabled=self._cache_enabled,
                source_update_mode=self._source_update_mode,
                pinned=pinned_sources_for(
                    catalog=(
                        None
                        if self._cache_catalog_path is None
                        else source_catalog_for(str(self._cache_catalog_path.resolve()))
                    ),
                    project_id=str(self._project_id),
                    loader_role=spec.integration_role,
                    selectors=selectors,
                    mode=self._source_update_mode,
                ),
            )
            # Pins are found by selector and stored by source_key: a stray part
            # or key would make every rerun resolve again, silently.
            for part in resolved_sources.keys() | selectors.keys():
                got = resolved_sources.get(part)
                if got is None or got.source_key != selectors.get(part):
                    raise LoaderRegistryError(
                        f"{cls.__name__}.resolve_source_with_context: part "
                        f"{part!r} does not match source_selector "
                        f"(selector {selectors.get(part)!r}, resolved "
                        f"{None if got is None else got.source_key!r})"
                    )
            source_content_sha256 = step_identity(resolved_sources)
        else:
            source_content_sha256 = (
                fingerprint_fn(params) if callable(fingerprint_fn) else None
            )
        if (callable(resolve_source) or callable(fingerprint_fn)) and (
            not isinstance(source_content_sha256, str)
            or not source_content_sha256.strip()
        ):
            raise LoaderRegistryError(
                f"{cls.__name__}.source_fingerprint must return a non-empty string"
            )
        record_span("resolve_source")

        return _ComposedIdentity(
            upstream_identities=upstream_identities,
            selectors=selectors,
            resolved_sources=resolved_sources,
            source_content_sha256=source_content_sha256,
            input_fingerprint=ingestion_idempotency_key(
                project_id=self._project_id,
                source_id=source_id,
                loader_cls=cls,
                params=params,
                upstream_identities=upstream_identities,
                source_content_sha256=source_content_sha256,
            ),
        )

    def _try_reuse(
        self,
        cls: type,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: Any,
        identity: _ComposedIdentity,
        results: dict[str, LoaderRunResult],
        recorder: Any,
        record_span: Callable[[str], None],
    ) -> tuple[Any, bool, dict[str, LoaderRunResult] | None]:
        """Open the ingestion_run; on an exact identity hit, try the true
        reuse no-op. Returns ``(ingestion_run, reused,
        results-with-rehydrated)``; the last element is ``None`` when the full
        data path must run (``reused`` then still feeds the run-details
        telemetry — an identity hit that could not rehydrate re-derives under
        the reused run id).

        On a deterministic-key collision with a prior ``succeeded`` row the
        run's id is reused and — when the durable output manifest still
        matches canonical state — the prior result is rehydrated instead of
        re-deriving and rewriting canonical rows: an identical re-apply
        performs ZERO canonical writes, so observation/relationship ids stop
        churning and scenarios stay attached. Validation is content-level
        (stored per-type feature digests recomputed against canonical state)
        and any doubt — missing manifest, digest drift, missing artifact
        files — falls back to the full recompute path, which is always
        correct.

        Fallback uses ordinary change-aware persistence: identical rows keep
        their IDs; changed rows receive new temporal versions. Scenario
        references stay bound to their original rows, never silently rebound
        to replacements.
        """
        ingestion_run, reused = self._ingestion.open_or_reuse(
            loader_cls=cls,
            source_id=source_id,
            params=params,
            upstream_identities=identity.upstream_identities,
            source_content_sha256=identity.source_content_sha256,
            force_fresh=self._force_refresh,
        )
        record_span("cache_lookup")

        if reused and self._cache_enabled:
            rehydrated = self._rehydrate_reused_result(
                cls,
                spec=spec,
                ingestion_run_id=ingestion_run.id,
                params=params,
                source_content_sha256=identity.source_content_sha256,
            )
            if rehydrated is not None:
                if recorder is not None:
                    recorder.increment("reused_ingestion")
                    recorder.increment("rehydrated_noop")
                self._pin_source(identity, spec, rehydrated.raw_asset)
                self._ingestion.record_reuse(ingestion_run.id)
                record_span("rehydrate_reuse")
                return (
                    ingestion_run,
                    reused,
                    {**results, spec.integration_role: rehydrated},
                )
        return ingestion_run, reused, None

    def _requires_artifact_repair(self, ingestion_run_id: Any) -> bool:
        """A failed rehydrate is not necessarily a failed file generation.

        Recheck only declared output proof on the fallback path. Source assets
        have their own pinned-source recovery policy; never force those merely
        because a manifest is old, missing or disagrees with canonical rows.
        """
        from ghsci.loaders._artifact_cache import required_artifacts_available

        if not self._cache_enabled:
            return False
        try:
            manifest = self._backend.loader_manifest.get_manifest(str(ingestion_run_id))
            artifacts = getattr(manifest, "required_artifacts", [])
            return bool(artifacts) and not required_artifacts_available(
                artifacts, self._cache_catalog_path
            )
        except Exception:  # noqa: BLE001 - manifest availability is best-effort
            _log.warning(
                "could not inspect output artifact proof; retaining source-cache policy",
                exc_info=True,
            )
            return False

    def _rehydrate_reused_result(
        self,
        cls: type,
        *,
        spec: LoaderSpec,
        ingestion_run_id: Any,
        params: dict[str, Any],
        source_content_sha256: str | None,
    ) -> LoaderRunResult | None:
        """Rebuild a ``LoaderRunResult`` from the durable manifest + canonical
        state, or ``None`` when anything fails validation (caller falls back
        to the full recompute path). ``params`` and ``source_content_sha256``
        are this apply's, as a fresh run's result carries them."""
        from ghsci.loaders.types import RawAsset, StandardizedAsset
        from ghsci.storage.interfaces.feature import FeatureWrite

        try:
            manifest = self._backend.loader_manifest.get_manifest(str(ingestion_run_id))
            if manifest is None or getattr(manifest, "manifest_version", 2) != 2:
                return None
            from ghsci.loaders._artifact_cache import required_artifacts_available

            artifacts = getattr(manifest, "required_artifacts", [])
            if not required_artifacts_available(
                artifacts, getattr(self, "_cache_catalog_path", None)
            ):
                return None
            if not self._manifest_matches(manifest, spec):
                return None
            std_asset = raw_asset = None
            if manifest.standardized_asset_json is not None:
                std_asset = StandardizedAsset.model_validate(
                    manifest.standardized_asset_json
                )
                if not std_asset.path.exists():
                    return None
            if manifest.raw_asset_json is not None:
                raw_asset = RawAsset.model_validate(manifest.raw_asset_json)
                if not raw_asset.path.exists():
                    return None
            # Reuse IS an access. This path never goes through ``get_or_build``
            # (no catalog touch), so the access-time retention would otherwise
            # read these still-referenced artifacts as stale and prune them on
            # the next real run. Best-effort: a failed touch costs at worst a
            # rebuild later, never this reuse.
            self._touch_rehydrated_assets(
                [asset.path for asset in (std_asset, raw_asset) if asset is not None]
            )

            # Reuse must reproduce what the upstream run produced — features AND
            # observations. This used to hand downstream loaders a hardcoded
            # ``"observations": []``, which is a lie the manifest itself
            # contradicts (it records the count). A canonical grid carries its
            # population ONLY as observations, so on every re-apply the
            # sample-point loader saw no population at all and dropped 100% of
            # origins. Attribute keys are not in the manifest, so list all
            # observations of each produced type. Read only when a downstream
            # loader asks (``LazyApplied``): the digests above already proved
            # these rows are the ones the original run wrote.
            produced = list(manifest.produced_feature_types)
            features = self._backend.feature
            observations = self._backend.observation
            applied = LazyApplied(
                {
                    "features": lambda: [
                        row
                        for type_slug in produced
                        for row in features.list_current_features(
                            feature_type_slug=type_slug
                        )
                    ],
                    "observations": lambda: [
                        row
                        for type_slug in produced
                        for row in observations.list_current_observations(
                            attribute_key=None, feature_type_slug=type_slug
                        )
                    ],
                    # ponytail: relationships are still fabricated as empty. The
                    # manifest records neither attribute keys nor relationship
                    # kinds, and the relationship repository lists by kind only.
                    # Record produced kinds in the manifest the day a downstream
                    # loader reads upstream relationships from ``applied``.
                    "relationships": list,
                }
            )
            batch_features: list[FeatureWrite] = []
            # The count the digests just proved, so a 100k-row loader never lists.
            if 0 < manifest.feature_count <= self._BATCH_REHYDRATE_MAX_FEATURES:
                batch_features = [
                    FeatureWrite(
                        id=row.id,
                        feature_type_id=row.feature_type_id,
                        type_slug=row.type_slug,
                        source_id=row.source_id,
                        ingestion_run_id=row.ingestion_run_id,
                        geometry_wkb_hex=row.geometry_wkb_hex,
                        name=row.name,
                        source_record_ref=row.source_record_ref,
                        attributes_json=dict(row.attributes_json),
                        valid_from=row.valid_from,
                    )
                    for row in applied["features"]
                ]
            return LoaderRunResult(
                loader_cls=cls,
                spec=spec,
                ingestion_run_id=ingestion_run_id,
                batch=CuratedWriteBatch(
                    features=batch_features,
                    details_json=dict(manifest.batch_details_json),
                    required_artifacts=artifacts,
                ),
                applied=applied,
                standardized_asset=std_asset,
                raw_asset=raw_asset,
                output_identity=_output_identity(
                    manifest.feature_digests, std_asset=std_asset, raw_asset=raw_asset
                ),
                params=params,
                source_content_sha256=source_content_sha256,
            )
        except Exception:  # noqa: BLE001
            _log.warning(
                "loader manifest rehydration failed for %r; recomputing",
                spec.integration_role,
                exc_info=True,
            )
            return None

    def _manifest_matches(self, manifest: Any, spec: LoaderSpec) -> bool:
        """Prove that current canonical content still matches this generation."""

        # Content-level validation: canonical state must match what the
        # original run persisted, per produced type.
        for key, stored_digest in manifest.feature_digests.items():
            if key.startswith(_OBSERVATION_DIGEST_PREFIX):
                _, type_slug, attribute_key = key.split(":", 2)
                current = self._backend.observation.digest_current_observations(
                    attribute_key=attribute_key, feature_type_slug=type_slug
                )
            elif key.startswith(_RELATIONSHIP_DIGEST_PREFIX):
                _, type_slug, kind = key.split(":", 2)
                current = self._backend.feature_relationship.digest_current_relationship_lineage(
                    relationship_kind=cast(Any, kind), child_type_slug=type_slug
                )
            elif key.startswith(_GRID_LAYER_DIGEST_PREFIX):
                # A missing file is a mismatch, as a missing row is.
                layer_key = key.removeprefix(_GRID_LAYER_DIGEST_PREFIX)
                current = self._backend.grid_layers.digest(layer_key) or ""
            else:
                type_slug = key
                current = self._backend.feature.digest_current_features(
                    feature_type_slug=type_slug
                )
            if current != stored_digest:
                _log.info(
                    "loader manifest for %r stale (%r digest drift); recomputing",
                    spec.integration_role,
                    key,
                )
                return False
        if manifest.observation_count and not any(
            key.startswith(_OBSERVATION_DIGEST_PREFIX)
            for key in manifest.feature_digests
        ):
            # Written before observations were digested: nothing proves the
            # stored values are still the current ones. Recompute once; that
            # rewrites the manifest with digests.
            _log.info(
                "loader manifest for %r has observations but no observation "
                "digest; recomputing",
                spec.integration_role,
            )
            return False
        return True

    def _touch_rehydrated_assets(self, asset_paths: list[Path]) -> None:
        """Stamp catalog access for reused durable assets (best-effort).

        The catalog rows live at the assets' *generation directories* (the
        parent of each member file). Silent no-op without a catalog, for
        uncatalogued landings, and on any failure — retention accuracy must
        never break a reuse.
        """
        if not asset_paths or not self._cache_enabled:
            return
        if self._cache_catalog_path is None:
            return
        try:
            cache = artifact_cache_for(str(self._cache_catalog_path.resolve()))
            for path in asset_paths:
                cache.touch_path(path.parent)
        except Exception:  # noqa: BLE001 - liveness stamp only
            _log.debug("catalog access stamp for reused assets failed", exc_info=True)

    def _apply_filter_phase(
        self,
        cls: type,
        ctx: LoaderContext,
        batch: CuratedWriteBatch | ColumnarCuratedBatch,
    ) -> CuratedWriteBatch | ColumnarCuratedBatch:
        """The Filter phase: apply the layer's configured filters to the built
        batch. A loader declares them via the optional ``build_filters(params)``
        classmethod; loaders without it are unfiltered (the common case)."""
        build_filters: BuildFiltersHook | None = getattr(cls, "build_filters", None)
        if not callable(build_filters):
            return batch
        filters: list[FeatureFilter] = build_filters(ctx.params)
        if not filters:
            return batch
        from ghsci.loaders.columnar import (
            ColumnarCuratedBatch,
            apply_filters_columnar,
        )

        if isinstance(batch, ColumnarCuratedBatch):
            remaining_filters = [
                flt
                for flt in filters
                if not (
                    isinstance(flt, ThresholdFilter)
                    and flt.identity() in batch.preapplied_filter_identities
                )
            ]
            if not remaining_filters:
                return batch
            filtered_col = apply_filters_columnar(batch, remaining_filters)
            if batch.n_features and not filtered_col.n_features:
                raise ValueError(
                    f"{cls.__name__}: a filter removed all "
                    f"{batch.n_features:,} feature(s) — "
                    f"{_describe_filters(remaining_filters)}. Relax or disable "
                    "it, or check the data it filters on is present."
                )
            return filtered_col
        filtered = apply_filters(batch, filters)
        # Distinguish "a policy filter removed everything" from "the loader built
        # nothing" — otherwise an on-by-default threshold (e.g. the origin
        # min-population gate) on a sparse AOI trips the generic min-features
        # expectation with a message indistinguishable from a broken loader.
        if batch.features and not filtered.features:
            raise ValueError(
                f"{cls.__name__}: a filter removed all "
                f"{len(batch.features):,} feature(s) — "
                f"{_describe_filters(filters)}. Relax or disable it, or check "
                "the data it filters on is present."
            )
        return filtered

    def _evaluate_expectations(
        self,
        spec: LoaderSpec,
        batch: CuratedWriteBatch | ColumnarCuratedBatch,
        ingestion_run_id: IngestionRunId,
    ) -> None:
        """Suite-level validation gate per ``05_DATA_PIPELINE.md``
        "Validation gate". When the loader declares an
        ``expectation_set``, count the produced rows against the
        declared minimums; on a violation, raise
        ``ExpectationSuiteFailed`` with a context dict that surfaces
        the offending counts.

        v1 ships suite-level checks only; per-record quarantine routing
        is not built (the ``catalog.ingestion_quarantine`` table exists,
        nothing writes it).
        """
        # Empty output is reported for EVERY loader, before and independent of
        # the declared minimums. Several loaders declare
        # ``expected_min_features=0`` for good reasons — a ``route_types``
        # filter with no matching service, an AOI with genuinely no open space
        # — which means the gate is *skipped*, and a city that silently yields
        # zero POIs looks identical to one that yields thousands. Downstream
        # accessibility indicators then compute against nothing and report it
        # as a result. A floor would turn those legitimate zeros into failed
        # runs; a warning leaves the judgement to whoever reads the log, and
        # gives the release sweep something to key a per-region assertion on.
        from ghsci.loaders.columnar import batch_counts as _counts
        from ghsci.storage.errors import ExpectationSuiteFailed

        n_feat, n_obs, n_rel, n_layers = _counts(batch)
        if not (n_feat or n_obs or n_rel or n_layers):
            _log.warning(
                "loader %s produced an empty batch: no features, observations, "
                "relationships or grid layers",
                spec.integration_role,
                extra={
                    "event": "loader_empty_batch",
                    "component": "loaders",
                    "loader_role": spec.integration_role,
                    "feature_count": 0,
                    "observation_count": 0,
                    "relationship_count": 0,
                },
            )

        if spec.expectation_set is None:
            return
        try:
            expectations = spec.expectation_set()
        except Exception as exc:
            # Loader bug — surface as a definition error rather than
            # a run-time gate trip.
            raise LoaderDefinitionError(
                f"loader {spec.integration_role!r} bug: expectation_set() "
                "must be constructible with no required arguments"
            ) from exc

        violations: list[str] = []
        if n_feat < expectations.expected_min_features:
            violations.append(
                f"features: got {n_feat}, expected_min "
                f"{expectations.expected_min_features}"
            )
        if n_obs < expectations.expected_min_observations:
            violations.append(
                f"observations: got {n_obs}, "
                f"expected_min {expectations.expected_min_observations}"
            )
        if n_rel < expectations.expected_min_relationships:
            violations.append(
                f"relationships: got {n_rel}, "
                f"expected_min {expectations.expected_min_relationships}"
            )
        if violations:
            raise ExpectationSuiteFailed(
                f"loader {spec.integration_role!r} expectation suite "
                f"failed: {'; '.join(violations)}",
                context={
                    "integration_role": spec.integration_role,
                    "ingestion_run_id": str(ingestion_run_id),
                    "violations": violations,
                },
            )

    def _validate_params(
        self, spec: LoaderSpec, raw_params: dict[str, Any]
    ) -> dict[str, Any]:
        """If the spec declares a parameters_model, validate against it and
        return the model_dump; otherwise return the raw dict unchanged."""
        validated = validate_params(
            spec.parameters_model,
            raw_params,
            on_error=lambda msg: LoaderRegistryError(
                f"loader {spec.integration_role!r} params failed validation: {msg}"
            ),
        )
        if isinstance(validated, dict):
            return validated
        return validated.model_dump(mode="json")

    def _build_context(
        self,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        ingestion_run_id: IngestionRunId,
        params: dict[str, Any],
        input_fingerprint: str | None = None,
        source_content_sha256: str | None = None,
        resolved_sources: dict[str, ResolvedSource] | None = None,
    ) -> LoaderContext:
        role_dir = self._scratch_dir / spec.integration_role
        artifact_dir: Path | None = None
        if self._artifact_dir is not None:
            artifact_dir = self._artifact_dir / spec.integration_role
        return LoaderContext(
            project_id=self._project_id,
            source_id=source_id,
            ingestion_run_id=ingestion_run_id,
            config_snapshot_id=self._config_snapshot_id,
            scenario_id=None,
            raw_dir=role_dir / "raw",
            standardized_dir=role_dir / "standardized",
            work_dir=role_dir / "work",
            artifact_dir=artifact_dir,
            # ``cache_dir`` is the shared cross-project root — NOT role-suffixed;
            # each loader picks its own namespace (e.g. ctx.cache_dir/"osm").
            cache_dir=self._cache_dir,
            cache_catalog_path=self._cache_catalog_path,
            cache_enabled=self._cache_enabled,
            input_fingerprint=input_fingerprint,
            source_content_sha256=source_content_sha256,
            resolved_sources=resolved_sources or {},
            force_refresh=self._force_refresh,
            source_update_mode=self._source_update_mode,
            params=dict(params),
            started_at=datetime.now(UTC),
        )

    def _invoke_loader(
        self,
        cls: type,
        spec: LoaderSpec,
        ctx: LoaderContext,
        results: dict[str, LoaderRunResult],
    ) -> tuple[CuratedWriteBatch | ColumnarCuratedBatch, Any | None, Any | None]:
        """Construct the loader instance and dispatch on provider.

        Two paths:

        * **Derived** (``provider="derived"``) — calls
          ``loader.derive(ctx, upstreams) -> CuratedWriteBatch``.
        * **External-fetch** (any other provider) — calls
          ``loader.fetch_raw(ctx) -> RawAsset`` →
          ``loader.standardize(ctx, raw) -> StandardizedAsset`` →
          ``loader.to_curated(ctx, std, upstreams) -> CuratedWriteBatch``.
          Each step is an in-process Python call; per-step
          ``ingestion_run`` lifecycle (architecture's "one
          ingestion_run per transformation_step") is a slice-5.x
          follow-up — for now the whole chain runs under the loader's
          single ingestion_run.

        Both paths receive ``upstreams`` (the dict of prior loaders'
        results, keyed by ``integration_role``): every required upstream and
        each optional one that ran (``upstream_roles``).
        """
        instance = cls()
        upstreams = {role: results[role] for role in upstream_roles(spec, results)}
        std_asset: Any | None = None
        raw_asset: Any | None = None
        if spec.provider == "derived":
            # Plan P5: a loader may expose ``derive_columnar`` returning either
            # a ColumnarCuratedBatch (the metro-scale hot loaders' fast form)
            # or a plain CuratedWriteBatch (its non-columnar branches). The
            # runner prefers it; ``derive`` remains the row contract for
            # direct callers and loaders that never opted in.
            derive_columnar = getattr(instance, "derive_columnar", None)
            derive: DeriveHook | None = getattr(instance, "derive", None)
            if callable(derive_columnar):
                batch = derive_columnar(ctx, upstreams)
            elif derive is not None:
                batch = derive(ctx, upstreams)
            else:
                raise LoaderRegistryError(
                    f"derived loader {spec.integration_role!r} must "
                    "expose a derive(ctx, upstreams) method"
                )
        else:
            batch, std_asset, raw_asset = self._invoke_external(
                instance, spec, ctx, upstreams
            )
        from ghsci.loaders.columnar import ColumnarCuratedBatch

        if not isinstance(batch, (CuratedWriteBatch, ColumnarCuratedBatch)):
            raise LoaderRegistryError(
                f"{cls.__name__} loader must return a CuratedWriteBatch; "
                f"got {type(batch).__name__}"
            )
        return batch, std_asset, raw_asset

    def _invoke_external(
        self,
        instance: Any,
        spec: LoaderSpec,
        ctx: LoaderContext,
        upstreams: dict[str, LoaderRunResult],
    ) -> tuple[CuratedWriteBatch, Any, Any]:
        """External-fetch chain: fetch_raw → standardize → to_curated.

        Returns ``(batch, standardized_asset, raw_asset)`` so the caller
        can propagate both handles into ``LoaderRunResult``. Derived
        downstream loaders consume them via
        ``upstreams[<role>].standardized_asset.path`` (parsed/curated
        view) and ``upstreams[<role>].raw_asset.path`` (the original
        bytes; e.g. NetworkLoader feeding a PBF to OSMnx) instead of
        re-deriving the file paths from a private convention."""
        # Materialize the role-scoped scratch dirs lazily so loaders
        # that don't actually use them don't pay for fs ops.
        ctx.raw_dir.mkdir(parents=True, exist_ok=True)
        ctx.standardized_dir.mkdir(parents=True, exist_ok=True)
        ctx.work_dir.mkdir(parents=True, exist_ok=True)

        fetch_raw = getattr(instance, "fetch_raw", None)
        standardize = getattr(instance, "standardize", None)
        to_curated = getattr(instance, "to_curated", None)
        if fetch_raw is None or standardize is None or to_curated is None:
            raise LoaderRegistryError(
                f"external-fetch loader {spec.integration_role!r} "
                "must expose fetch_raw, standardize, and to_curated "
                "methods"
            )

        raw_asset = fetch_raw(ctx)
        std_asset = standardize(ctx, raw_asset)
        result = to_curated(ctx, std_asset, upstreams)
        if not isinstance(result, CuratedWriteBatch):
            raise LoaderRegistryError(
                f"external-fetch loader {spec.integration_role!r} "
                "to_curated() must return a CuratedWriteBatch; "
                f"got {type(result).__name__}"
            )
        return result, std_asset, raw_asset


__all__ = ["LoaderRunner"]
