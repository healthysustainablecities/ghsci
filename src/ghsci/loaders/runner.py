"""Loader runner.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract": the
runner instantiates a loader, invokes its declared transformation
steps in order, and applies any ``CuratedWriteBatch`` atomically to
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

import gc
import hashlib
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci._params import validate_params
from ghsci.loaders.dag import topological_order
from ghsci.loaders.decorator import LoaderDefinitionError, LoaderSpec
from ghsci.loaders.registry import LoaderRegistry, LoaderRegistryError
from ghsci.loaders.types import (
    CuratedWriteBatch,
    DeriveHook,
    ExternalFileReportsHook,
    LoaderContext,
    ResolveRuntimeParamsHook,
    SourceFingerprintHook,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    RunId,
)


class LoaderRunResult(BaseModel):
    """Per-loader outcome of one runner invocation.

    Pydantic-modeled per the codebase's "typed everywhere" posture
    (see CLAUDE.md "Implementation posture"). ``applied`` carries
    backend-typed row objects; we use ``arbitrary_types_allowed``
    + ``frozen`` so callers can rely on immutability without
    Pydantic reflecting over the row models.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    loader_cls: type
    spec: LoaderSpec
    ingestion_run_id: IngestionRunId
    batch: CuratedWriteBatch
    applied: dict[str, list[Any]]
    standardized_asset: Any | None = None
    """The ``StandardizedAsset`` produced by this loader's ``standardize``
    step, when applicable. Populated for external-fetch loaders so
    derived downstream loaders can read the Standardized parquet via
    DuckDB-spatial / pyogrio without re-deriving the path from a private
    convention. ``None`` for derived loaders (they emit Curated rows
    directly with no Standardized intermediate). Typed as ``Any`` to
    avoid a Pydantic-on-Pydantic field reflection cost — runtime is
    always a ``ghsci.loaders.types.StandardizedAsset``."""

    raw_asset: Any | None = None
    """The ``RawAsset`` produced by this loader's ``fetch_raw`` step,
    when applicable. Populated for external-fetch loaders so derived
    downstream loaders that need the raw bytes (e.g. NetworkLoader
    feeding pyrosm a PBF) can reach them via
    ``upstreams[role].raw_asset.path`` rather than re-deriving the
    content-addressed Raw zone path from a private convention.
    ``None`` for derived loaders (no fetch_raw step). Typed as
    ``Any`` for the same reason as ``standardized_asset`` — runtime
    is always a ``ghsci.loaders.types.RawAsset``."""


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
        orchestrator_run_id: RunId,
        scratch_dir: Path,
        artifact_dir: Path | None = None,
        cache_dir: Path | None = None,
        code_version: str = "v1",
        registry: LoaderRegistry | None = None,
        force_refresh: bool = False,
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._orchestrator_run_id = orchestrator_run_id
        self._scratch_dir = scratch_dir
        self._artifact_dir = artifact_dir
        self._cache_dir = cache_dir
        """Durable CROSS-PROJECT cache root (``DeploymentConfig.cache.dir``),
        threaded into ``LoaderContext.cache_dir`` for Tier-1 source downloads
        (OSM extract, population raster). ``None`` → loaders fall back to
        per-run scratch (re-download each run)."""
        self._force_refresh = force_refresh
        """Per-apply 'refresh sources' intent (operational, never snapshotted).
        When True, source-fetch loaders open a fresh ingestion_run and the
        artifact cache rebuilds every artifact — see ``LoaderContext.force_refresh``."""
        """Durable per-project artifact root (default ``None``).
        Threaded into ``LoaderContext.artifact_dir`` so loaders that
        emit durable side-artifacts referenced from canonical rows
        (e.g. ``NetworkLoader``'s pickled graph) write outside
        ``scratch_dir``. The orchestrator typically passes
        ``deployment.storage.data_dir / "artifacts" / <project_id>``;
        leaving ``None`` means loaders that need a durable root
        will raise loud rather than silently fall back to scratch."""
        self._code_version = code_version
        self._registry = registry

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
        resolve_runtime: ResolveRuntimeParamsHook | None = getattr(
            cls, "resolve_runtime_params", None
        )
        if callable(resolve_runtime):
            upstreams_for_hook = {
                role: results[role] for role in spec.upstream_loaders if role in results
            }
            # ``force_refresh`` lets a fetch hook bypass its own cache (e.g.
            # population's ``force_refetch``) so a 'refresh sources' apply pulls
            # the latest upstream. Hooks that don't fetch ignore the kwarg.
            params = self._validate_params(
                spec,
                resolve_runtime(
                    params, upstreams_for_hook, force_refresh=self._force_refresh
                ),
            )

        # Compose the upstream identity for this loader's
        # idempotency key. Without this, a downstream loader (e.g.
        # ``grid_cells`` whose own params are constant) would reuse
        # its prior ingestion_run even when its UPSTREAM ``region``
        # produced different output — bbox change → fresh region
        # ingestion_run → same grid params → grid silently reuses
        # the OLD grid ingestion_run while writing a different
        # tessellation under that old lineage. The Codex M6
        # adversarial review caught this. We thread the upstream
        # ``ingestion_run_id`` values through so downstream keys
        # change when any upstream's identity changes.
        upstream_ingestion_run_ids = sorted(
            str(results[role].ingestion_run_id)
            for role in spec.upstream_loaders
            if role in results
        )

        # Content fingerprint of any external input the loader
        # reads (Codex M6 review #3 + tightened in #5).
        #
        # Contract: loaders that read files / fetch URLs declare
        # ``source_fingerprint(params) -> str`` as a classmethod.
        # The method must return a non-empty hash OR raise — it
        # must NEVER return None for "content missing/unreadable",
        # because a None return would let the idempotency key
        # collapse to params-only and silently reuse a stale
        # succeeded ingestion_run when the source file is now
        # missing or otherwise inaccessible. Loaders without
        # external content (derived loaders like Region / Grid
        # whose inputs are project_config + upstreams) simply
        # don't declare the method.
        fingerprint_fn: SourceFingerprintHook | None = getattr(
            cls, "source_fingerprint", None
        )
        source_content_sha256 = (
            fingerprint_fn(params) if callable(fingerprint_fn) else None
        )

        # Open the ingestion_run; on a deterministic-key collision
        # with a prior ``succeeded`` row, reuse that row's id and
        # re-run the loader's data path against it. The canonical
        # writes are idempotent on (source_record_ref) + retire-then-
        # insert, so the system reaches the same end state.
        #
        # Known limitation (Codex M6 review #27, finding 2):
        # ``bulk_insert_features`` allocates a fresh ``feature_id``
        # for every retire-then-insert pair, so re-applying the
        # same config retires the old current rows and produces
        # replacement rows with NEW feature_ids. Scenarios that
        # reference baseline features by ``feature_id`` (the
        # ``scenario.target_feature_id`` column on
        # ``feature_remove`` / ``observation_set`` deltas) will
        # therefore stop matching the new baseline after a re-apply
        # — the prior baseline rows are now retired and the
        # current rows have different ids.
        #
        # The architecture-aligned fix is to skip the data path
        # entirely on reuse (true read-back) AND/OR make feature
        # IDs deterministic so retire-then-insert collapses to a
        # no-op. Both are v1.x slices — the per-loader read-back
        # plumbing isn't in v1, and changing feature ID semantics
        # touches the canonical schema. v1 callers should treat
        # scenarios as bound to one apply lineage; recreate the
        # scenario after a re-apply.
        # Stable per-loader input fingerprint (params + upstream identity +
        # source content) — the Tier-2 artifact cache key. Computed WITHOUT the
        # force-refresh salt so cache keys stay stable across applies; the
        # refresh bust is handled by ``get_or_build(force=ctx.force_refresh)``.
        input_fingerprint = self._idempotency_key(
            spec,
            source_id,
            params,
            upstream_ingestion_run_ids,
            source_content_sha256,
        )
        ingestion_run, reused = self._open_or_reuse_ingestion_run(
            spec=spec,
            source_id=source_id,
            params=params,
            upstream_ingestion_run_ids=upstream_ingestion_run_ids,
            source_content_sha256=source_content_sha256,
            force_fresh=self._force_refresh,
        )
        ctx = self._build_context(
            spec=spec,
            source_id=source_id,
            ingestion_run_id=ingestion_run.id,
            params=params,
            input_fingerprint=input_fingerprint,
        )

        gc_was_enabled = False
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
            t0 = time.perf_counter()
            batch, std_asset, raw_asset = self._invoke_loader(cls, spec, ctx, results)
            t1 = time.perf_counter()
            self._evaluate_expectations(spec, batch, ingestion_run.id)
            t2 = time.perf_counter()
            applied = self._backend.apply_curated_write_batch(batch)
            t3 = time.perf_counter()
            if os.environ.get("GHSCI_LOADER_TIMING"):
                print(  # noqa: T201 — env-gated dev diagnostic
                    f"  loader {spec.integration_role:>16s} "
                    f"derive={(t1 - t0):.1f}s "
                    f"expect={(t2 - t1):.2f}s "
                    f"apply={(t3 - t2):.1f}s "
                    f"feats={len(batch.features):,} "
                    f"obs={len(batch.observations):,} "
                    f"rels={len(batch.relationships):,}",
                    flush=True,
                )
            if not reused:
                # Raw-zone inventory: record the external files this loader
                # read/fetched, so the Data page can show provenance. Skipped
                # on reuse — an identical re-apply already has its rows
                # (registration is idempotent on storage_uri anyway).
                self._record_file_assets(
                    cls,
                    params=params,
                    source_id=source_id,
                    ingestion_run_id=ingestion_run.id,
                    raw_asset=raw_asset,
                )
                self._complete_ingestion_run(ingestion_run.id, status="succeeded")
        except Exception:
            if not reused:
                self._complete_ingestion_run(ingestion_run.id, status="failed")
            raise
        finally:
            if gc_was_enabled:
                gc.enable()
                gc.collect()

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
            ),
        }

    # ---- internals --------------------------------------------------

    def _record_file_assets(
        self,
        cls: type,
        *,
        params: dict[str, Any],
        source_id: DataSourceId,
        ingestion_run_id: Any,
        raw_asset: Any | None,
    ) -> None:
        """Register raw-zone ``catalog.file_asset`` rows for this loader's
        external inputs (the project's raw-data inventory).

        Two sources, matching the loader taxonomy:
        - External-fetch loaders (OsmLoader) hand back a ``RawAsset`` —
          register it directly (sha256 already computed by the fetch).
        - Derived loaders that read external files declare the optional
          ``external_file_reports(params)`` classmethod (RasterGrid, Gtfs,
          Region ``kind="file"``); each reported file is streamed-hashed +
          stat'ed here. Called with the post-``resolve_runtime_params``
          params so Mode-B population reports the downloaded clip.

        Registration is idempotent on ``storage_uri`` (repository contract),
        so durable cache paths dedupe across applies. Runs inside the
        loader's try-block, before the ingestion_run completes — a failed
        inventory write fails the task rather than silently dropping
        provenance.
        """
        from ghsci.loaders._fingerprint import stream_file_into

        repo = self._backend.file_asset
        if raw_asset is not None:
            path = Path(raw_asset.path)
            fmt = (
                raw_asset.metadata_json.get("format")
                or path.suffix.lstrip(".").lower()
                or "bin"
            )
            repo.register_file_asset(
                source_id=raw_asset.source_id,
                ingestion_run_id=raw_asset.ingestion_run_id,
                zone="raw",
                storage_uri=str(path),
                format=str(fmt),
                sha256=raw_asset.content_sha256,
                size_bytes=path.stat().st_size if path.is_file() else None,
                metadata_json={
                    **raw_asset.metadata_json,
                    "original_name": raw_asset.original_name,
                },
            )
        reports_fn: ExternalFileReportsHook | None = getattr(
            cls, "external_file_reports", None
        )
        if not callable(reports_fn):
            return
        for report in reports_fn(params):
            path = Path(report.path)
            digest = hashlib.sha256()
            stream_file_into(digest, path)
            repo.register_file_asset(
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                zone="raw",
                storage_uri=str(path),
                format=report.format,
                sha256=digest.hexdigest(),
                size_bytes=path.stat().st_size,
                metadata_json={**report.metadata_json, "original_name": path.name},
            )

    def _open_or_reuse_ingestion_run(
        self,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: dict[str, Any],
        upstream_ingestion_run_ids: list[str],
        source_content_sha256: str | None,
        force_fresh: bool = False,
    ) -> tuple[Any, bool]:
        """Open a fresh ingestion_run, or reuse a prior succeeded one
        with the same deterministic idempotency_key. Returns
        ``(row, reused)``.

        Lineage interpretation (slice 4 design choice): one
        ingestion_run row represents the *latest state* of a logical
        ``(project, source, transformation_steps)`` input, not a
        per-apply audit log. Re-applying re-runs the loader's data
        path (canonical writes are idempotent on source_record_ref +
        retire-then-insert), and the new rows tag the SAME
        ingestion_run_id. Historical canonical rows
        (``is_current=False``) tagged with the same ingestion_run
        therefore reflect that input's history over time.

        **Known stale cross-link**: the reused row's
        ``orchestrator_run_id`` still points at the *first*
        orchestrator run that created it. Tasks across subsequent
        runs share the same ``ingestion_run_id`` (correct) but that
        ingestion_run's back-reference to ``orchestrator_run_id`` is
        not updated (consistent with the latest-state-of-a-logical-
        input model: the row pre-dates the new run). Consumers that
        traverse ``ingestion_run.orchestrator_run_id`` for lineage
        should resolve via ``tasks.ingestion_run_id`` from a known
        run instead. Issuing an ``UPDATE orchestrator_run_id`` on
        reuse would lose the original lineage; resolving this for
        real needs a separate ``ingestion_run_attempt`` table, which
        is a v1.x slice.

        Skipping the data path entirely (true architecture-aligned
        reuse) is a v1.x slice — needs per-loader DB read-back so
        downstream loaders still get their upstream LoaderRunResult.

        ``force_fresh`` (the per-apply 'refresh sources' intent) salts the
        idempotency key with the orchestrator run id so it can never collide
        with a prior succeeded row — a fresh ingestion_run always opens, so a
        deliberate refresh re-ingests under new lineage (pairing with the
        artifact cache's ``force`` bust to pull the latest upstream snapshot).

        On ``running`` collision the underlying repo raises
        ``DuplicateIngestionError`` and we propagate (single-process
        v1 should never see a concurrent in-flight loader for the
        same key)."""
        from ghsci.storage.errors import DuplicateIngestionError

        salt = str(self._orchestrator_run_id) if force_fresh else None
        try:
            return (
                self._open_ingestion_run(
                    spec=spec,
                    source_id=source_id,
                    params=params,
                    upstream_ingestion_run_ids=upstream_ingestion_run_ids,
                    source_content_sha256=source_content_sha256,
                    salt=salt,
                ),
                False,
            )
        except DuplicateIngestionError:
            existing = self._backend.ingestion_run.find_by_idempotency_key(
                self._idempotency_key(
                    spec,
                    source_id,
                    params,
                    upstream_ingestion_run_ids,
                    source_content_sha256,
                    salt=salt,
                )
            )
            if existing is None or existing.status != "succeeded":
                raise
            return existing, True

    def _idempotency_key(
        self,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: dict[str, Any],
        upstream_ingestion_run_ids: list[str],
        source_content_sha256: str | None,
        *,
        salt: str | None = None,
    ) -> str:
        """Hash the full set of dimensions that uniquely identify the
        loader's output: project + source + transformation steps +
        code version + **validated loader params**.

        ``params`` is included because user-controlled inputs (region
        bbox, grid cell_size_deg, population source_path/year, etc.)
        flow through ``params_by_role`` and govern the canonical
        rows the loader produces. Excluding them would let an apply
        with a *different* config silently reuse the prior
        succeeded ingestion_run, leaving lineage rows that claim the
        new run used the old logical inputs (caught by the M6
        Codex adversarial review).

        ``upstream_ingestion_run_ids`` is included because a
        downstream loader's output depends on its upstreams' output
        even when the loader's own params are constant. Region's
        bbox change → fresh region ingestion_run → grid loader's
        OWN params unchanged but its INPUT (the region polygon)
        changed → grid's idempotency_key must differ to avoid
        reusing the prior grid ingestion_run for a different
        tessellation. (Also caught by the M6 Codex review.)

        ``orchestrator_run_id`` is intentionally NOT part of the
        key — different orchestrator runs with the same logical
        inputs should collide so the second one short-circuits on
        the first's succeeded row.

        Params are serialized via ``json.dumps(..., sort_keys=True,
        default=str)`` so dict ordering doesn't perturb the hash and
        non-JSON types (Path, UUID, tuple) round-trip stably. The
        runner already ran ``_validate_params`` (Pydantic
        round-trip) before this point, so ``params`` is the
        canonical model_dump form.

        ``source_path`` is excluded from the hash because the API
        stages every uploaded file into a fresh temp path per
        request (TOCTOU defense), so identical applies of the same
        bytes would otherwise get distinct keys and never reuse
        the prior succeeded ingestion_run. Logical content identity
        is already covered by ``source_content_sha256``; the staged
        path is purely an execution/read detail. (Codex M6 review
        #18.)"""
        params_for_key = {k: v for k, v in params.items() if k != "source_path"}
        # Hash the (tag, *fields) tuple via canonical JSON: embedding the params
        # dict + id lists directly (rather than a "|"-joined string) keeps field
        # boundaries unambiguous, so a params value containing the old "|"
        # separator can't collide with a different field split. ``salt`` is empty
        # for the normal stable key; a force-refresh apply passes the run id so
        # the key is unique and a fresh ingestion_run always opens.
        return tagged_digest(
            "ingestion_run",
            str(self._project_id),
            str(source_id),
            spec.integration_role,
            spec.transformation_steps,
            self._code_version,
            params_for_key,
            upstream_ingestion_run_ids,
            source_content_sha256 or "",
            salt or "",
        )

    def _open_ingestion_run(
        self,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: dict[str, Any],
        upstream_ingestion_run_ids: list[str],
        source_content_sha256: str | None,
        salt: str | None = None,
    ) -> Any:
        # One ingestion_run per loader invocation in slice 2; slice 5
        # refines this to one per transformation_step.
        #
        # Deterministic idempotency_key per ``06_CANONICAL_DATA_MODEL.md``
        # "Ingestion idempotency": the key derives from the inputs
        # that uniquely identify a successful run's outputs, so a
        # re-run with identical inputs hits the existing succeeded
        # row (architecture's resume-after-failure model — claim 15
        # in 19_POPULATION_VERTICAL_SLICE.md).
        idempotency_key = self._idempotency_key(
            spec,
            source_id,
            params,
            upstream_ingestion_run_ids,
            source_content_sha256,
            salt=salt,
        )
        return self._backend.ingestion_run.start_ingestion_run(
            source_id=source_id,
            orchestrator="loader_runner",
            orchestrator_run_id=self._orchestrator_run_id,
            transformation_step="|".join(spec.transformation_steps),
            code_version=self._code_version,
            idempotency_key=idempotency_key,
            source_content_sha256=source_content_sha256,
            # Persist the validated params alongside the ingestion_run so
            # operators can see exactly what inputs produced this row
            # (and so a follow-up audit can verify the key derivation).
            parameters_json=params,
            config_snapshot_id=self._config_snapshot_id,
        )

    def _complete_ingestion_run(self, run_id: IngestionRunId, *, status: str) -> None:
        self._backend.ingestion_run.complete_ingestion_run(
            run_id,
            status=status,
            completed_at=datetime.now(UTC),
        )

    def _evaluate_expectations(
        self,
        spec: LoaderSpec,
        batch: CuratedWriteBatch,
        ingestion_run_id: IngestionRunId,
    ) -> None:
        """Suite-level validation gate per ``05_DATA_PIPELINE.md``
        "Validation gate". When the loader declares an
        ``expectation_set``, count the produced rows against the
        declared minimums; on a violation, raise
        ``ExpectationSuiteFailed`` with a context dict that surfaces
        the offending counts.

        v1 ships suite-level checks only; per-record quarantine
        routing is the loader's responsibility (the loader catches
        bad-record errors, builds ``QuarantineWrite`` rows, and
        calls the project backend's ``ingestion_quarantine``
        repository directly inside its ``derive`` / ``to_curated``
        method). Slice 7 adds the write surface; loader-side
        per-record routing is layered in as each loader needs it
        (slice 5's ``RasterGridLoader`` skip-on-unknown-cell-ref is the
        first candidate).
        """
        from ghsci.storage.errors import ExpectationSuiteFailed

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
        if len(batch.features) < expectations.expected_min_features:
            violations.append(
                f"features: got {len(batch.features)}, expected_min "
                f"{expectations.expected_min_features}"
            )
        if len(batch.observations) < expectations.expected_min_observations:
            violations.append(
                f"observations: got {len(batch.observations)}, "
                f"expected_min {expectations.expected_min_observations}"
            )
        if len(batch.relationships) < expectations.expected_min_relationships:
            violations.append(
                f"relationships: got {len(batch.relationships)}, "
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
            input_fingerprint=input_fingerprint,
            force_refresh=self._force_refresh,
            params=dict(params),
            started_at=datetime.now(UTC),
        )

    def _invoke_loader(
        self,
        cls: type,
        spec: LoaderSpec,
        ctx: LoaderContext,
        results: dict[str, LoaderRunResult],
    ) -> tuple[CuratedWriteBatch, Any | None, Any | None]:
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
        results, keyed by ``integration_role``).
        """
        instance = cls()
        upstreams = {role: results[role] for role in spec.upstream_loaders}
        std_asset: Any | None = None
        raw_asset: Any | None = None
        if spec.provider == "derived":
            derive: DeriveHook | None = getattr(instance, "derive", None)
            if derive is None:
                raise LoaderRegistryError(
                    f"derived loader {spec.integration_role!r} must "
                    "expose a derive(ctx, upstreams) method"
                )
            batch = derive(ctx, upstreams)
        else:
            batch, std_asset, raw_asset = self._invoke_external(
                instance, spec, ctx, upstreams
            )
        if not isinstance(batch, CuratedWriteBatch):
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
        bytes; e.g. NetworkLoader feeding a PBF to pyrosm) instead of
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


__all__ = ["LoaderRunResult", "LoaderRunner"]
