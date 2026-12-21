"""Ingestion-run bookkeeping for the loader runner.

The :class:`~ghsci.loaders.runner.LoaderRunner` delegates its
ingestion-run lifecycle and raw-zone provenance bookkeeping here so the
runner itself stays a thin orchestrator over cohesive, unit-testable
collaborators:

- :func:`ingestion_idempotency_key` — the pure hash over the dimensions
  that uniquely identify a loader's output (the Tier-2 artifact-cache
  key and the ``catalog.ingestion_run`` idempotency key).
- :class:`IngestionRunLifecycle` — open / reuse-on-collision / complete a
  ``catalog.ingestion_run`` row.
- :class:`RawAssetRecorder` — register raw-zone ``catalog.file_asset``
  rows for the external files a loader read/fetched.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci._code_identity import (
    cache_once,
    code_identity,
    import_closure,
    storage_code_files,
)
from ghsci._hashing import sha256_file, tagged_digest
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.types import ExternalFileReportsHook, KeyParamsHook
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    RunId,
)

_LOADERS = Path(__file__).resolve().parent
_SRC = _LOADERS.parents[1]


def loader_code_files(loader_cls: type) -> set[Path]:
    """The code one loader's output depends on: its own module and every
    ``ghsci`` module it imports, transitively; the loader machinery every
    loader runs through (``ghsci/loaders/*.py``); and the storage code it reads
    inputs and writes rows through.

    One loader's code, not all of them: an edit to the GTFS loader used to move
    the identity of the network, the grid and the sample points too, and the
    next run recomputed all of them to the same rows."""
    shared = [p for p in _LOADERS.glob("*.py") if p.name != "__init__.py"]
    own = Path(getattr(sys.modules.get(loader_cls.__module__), "__file__", "") or "")
    roots = [*shared, own.resolve()] if own.is_relative_to(_SRC) else shared
    return import_closure(roots) | storage_code_files()


@cache_once
def loader_code_version(loader_cls: type) -> str:
    """:func:`~ghsci._code_identity.code_identity` of
    :func:`loader_code_files`: what replaced the deployed commit in the reuse
    key. The commit moves with every deploy, including ones that touch nothing
    a loader runs, and each of those made every loader recompute and rewrite
    identical data on the next run."""
    return code_identity(loader_code_files(loader_cls))


# Loader params that say HOW the input was read, not WHAT it is.
_EXECUTION_ONLY_PARAMS = frozenset(
    {
        "source_path",
        "fetch",
        "fetch_cache_dir",
        "fetch_cache_catalog_path",
        "fetch_cache_enabled",
        "fetch_country_alpha2",
        "fetch_link_deadline_s",
        # Whose cache slot a link is read from: its bytes are the pin's.
        "link_project_id",
        # How long the OSM download and its checksum request may take: they read
        # the same bytes, which are in ``source_content_sha256``, however fast.
        "fetch_timeout_seconds",
        "sidecar_timeout_seconds",
        # Which snapshot is reused is in the extract's identity, not this limit.
        "reuse_cached_extract_max_age_days",
    }
)


# Credentials a loader needs at run time and nobody may read back: never hashed
# into the reuse key and never stored in ``ingestion_run.parameters_json``. A
# pasted link's key is one (``link_queries``): its link, kept without it, is in
# the key as before.
_SECRET_PARAMS = frozenset({"transitland_api_key", "link_queries"})

# What names a loader's source (the file, the fetch, the country a fetch is
# for): out of the reuse key, where the digest of the bytes it read stands for
# it, but the only thing that can before a run.
_SOURCE_PARAMS = frozenset({"source_path", "fetch", "fetch_country_alpha2"})


def params_for_key(
    loader_cls: type, params: dict[str, Any], *, source: bool = False
) -> dict[str, Any]:
    """The params that say WHAT a loader's output is: ``params`` without how the
    input was read (``_EXECUTION_ONLY_PARAMS``) or the credentials it was read
    with (``_SECRET_PARAMS``), then through the loader's own ``key_params`` when
    it declares one, for what only it knows: GTFS feeds staged under a new name
    on every apply, the parts of a feed's fetch that name no other file.

    ``source=True`` is the same view compared before a run, with no bytes read
    yet (the phase fingerprints): what names the source (``_SOURCE_PARAMS``)
    stays, and so do the paths ``key_params`` takes out, which are an upload's
    own until a run stages it under a new name. Dropping them there would leave
    a re-uploaded file or a switched provider reading as no change at all.

    The one projection the reuse key and anything that compares a loader's
    settings read, so the two can never disagree about what counts as a change."""
    dropped = (
        _EXECUTION_ONLY_PARAMS - _SOURCE_PARAMS if source else _EXECUTION_ONLY_PARAMS
    )
    kept = {
        k: v for k, v in params.items() if k not in dropped and k not in _SECRET_PARAMS
    }
    if source:
        return kept
    key_params: KeyParamsHook | None = getattr(loader_cls, "key_params", None)
    return key_params(kept) if callable(key_params) else kept


def ingestion_idempotency_key(
    *,
    project_id: ProjectId,
    source_id: DataSourceId,
    loader_cls: type,
    params: dict[str, Any],
    upstream_identities: list[str],
    source_content_sha256: str | None,
    salt: str | None = None,
) -> str:
    """Hash the full set of dimensions that uniquely identify the
    loader's output: project + source + transformation steps +
    the loader's own code (:func:`loader_code_version`) + **validated loader
    params** (:func:`params_for_key`) + its upstreams' outputs + its source's
    content.

    ``params`` is included because user-controlled inputs (region
    bbox, grid cell_size_deg, population source_path/year, etc.)
    flow through ``params_by_role`` and govern the canonical
    rows the loader produces. Excluding them would let an apply
    with a *different* config silently reuse the prior
    succeeded ingestion_run, leaving lineage rows that claim the
    new run used the old logical inputs (caught by the M6
    Codex adversarial review).

    ``upstream_identities`` is included because a downstream loader's output
    depends on its upstreams' output even when the loader's own params are
    constant: region's bbox changes, the grid loader's OWN params do not, but
    its INPUT (the region polygon) does, so the grid's key must differ. Each
    identity names what the upstream stored (the runner's
    ``_output_identity``), not the run that stored it: an upstream that
    recomputes to the same rows leaves its consumers' keys as they were, which
    is the early-cutoff rule the indicators' ``values_sha256`` follows.

    ``phase_run_id`` is intentionally NOT part of the
    key — different orchestrator runs with the same logical
    inputs should collide so the second one short-circuits on
    the first's succeeded row.

    Params are serialized as canonical JSON (sorted keys), so dict ordering
    doesn't perturb the hash and non-JSON types (Path, UUID, tuple) round-trip
    stably. The runner already ran ``_validate_params`` (Pydantic round-trip)
    before this point, so ``params`` is the canonical model_dump form.

    ``source_path`` is excluded from the hash because the API
    stages every uploaded file into a fresh temp path per
    request (TOCTOU defense), so identical applies of the same
    bytes would otherwise get distinct keys and never reuse
    the prior succeeded ingestion_run. Logical content identity
    is already covered by ``source_content_sha256``; the staged
    path is purely an execution/read detail. (Codex M6 review
    #18.)

    The population fetch's own request and plumbing are excluded for the same
    reason (``_EXECUTION_ONLY_PARAMS``): the requested year, the cache paths and
    the country only decide which bytes are downloaded, and the bytes are in
    ``source_content_sha256`` while the product they resolved to is in
    ``fetch_resolved``. Left in, a project whose target year moved from 2023 to
    2024 (both GHSL epoch 2025) or whose cache root changed re-keyed identical
    data and rewrote every observation."""
    spec: LoaderSpec = loader_cls.__loader_spec__  # type: ignore[attr-defined]
    # Hash the (tag, *fields) tuple via canonical JSON: embedding the params
    # dict + id lists directly (rather than a "|"-joined string) keeps field
    # boundaries unambiguous, so a params value containing the old "|"
    # separator can't collide with a different field split. ``salt`` is empty
    # for the normal stable key; a force-refresh apply passes the run id so
    # the key is unique and a fresh ingestion_run always opens.
    # ``impl_version`` participates only when a loader has bumped it off the
    # default (plan decision D2).
    impl_component: list[str] = (
        [f"impl_version={spec.impl_version}"] if spec.impl_version != "1" else []
    )
    return tagged_digest(
        "ingestion_run",
        str(project_id),
        str(source_id),
        spec.integration_role,
        spec.transformation_steps,
        loader_code_version(loader_cls),
        params_for_key(loader_cls, params),
        sorted(upstream_identities),
        source_content_sha256 or "",
        salt or "",
        *impl_component,
    )


class IngestionRunLifecycle:
    """Open / reuse / complete a ``catalog.ingestion_run`` row.

    Owns the runner's ingestion-run bookkeeping for one project apply:
    the deterministic-key open, the reuse-on-collision read-back, and the
    terminal ``complete``. Constructed once per :class:`LoaderRunner` with
    the project-level identity the key derivation and the row writes need.
    """

    def __init__(
        self,
        *,
        backend: Any,
        project_id: ProjectId,
        code_version: str,
        phase_run_id: RunId,
        config_snapshot_id: ConfigSnapshotId,
    ) -> None:
        self._backend = backend
        self._project_id = project_id
        self._code_version = code_version
        self._phase_run_id = phase_run_id
        self._config_snapshot_id = config_snapshot_id

    def open_or_reuse(
        self,
        *,
        loader_cls: type,
        source_id: DataSourceId,
        params: dict[str, Any],
        upstream_identities: list[str],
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

        A reused row becomes this phase's once this phase has settled
        it: :meth:`record_reuse` points its ``phase_run_id`` here when
        the reuse holds (rehydrated, or re-derived and completed). It
        used to keep pointing at the first run that created it for
        good, so a phase's lineage left out every input it reused.
        Until the reuse holds, and when this phase fails, the row keeps
        the phase that last settled it. The phase that first made it is
        the earliest task naming it (``tasks.ingestion_run_id``), and
        its ``started_at`` is that phase's.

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

        salt = str(self._phase_run_id) if force_fresh else None
        spec: LoaderSpec = loader_cls.__loader_spec__  # type: ignore[attr-defined]
        idempotency_key = ingestion_idempotency_key(
            project_id=self._project_id,
            source_id=source_id,
            loader_cls=loader_cls,
            params=params,
            upstream_identities=upstream_identities,
            source_content_sha256=source_content_sha256,
            salt=salt,
        )
        try:
            return (
                self._open(
                    spec=spec,
                    source_id=source_id,
                    params=params,
                    idempotency_key=idempotency_key,
                    source_content_sha256=source_content_sha256,
                ),
                False,
            )
        except DuplicateIngestionError:
            existing = self._backend.ingestion_run.find_by_idempotency_key(
                idempotency_key
            )
            if existing is None or existing.status != "succeeded":
                raise
            return existing, True

    def _open(
        self,
        *,
        spec: LoaderSpec,
        source_id: DataSourceId,
        params: dict[str, Any],
        idempotency_key: str,
        source_content_sha256: str | None,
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
        return self._backend.ingestion_run.start_ingestion_run(
            source_id=source_id,
            orchestrator="loader_runner",
            phase_run_id=self._phase_run_id,
            transformation_step="|".join(spec.transformation_steps),
            code_version=self._code_version,
            idempotency_key=idempotency_key,
            source_content_sha256=source_content_sha256,
            # Persist the validated params alongside the ingestion_run so
            # operators can see exactly what inputs produced this row
            # (and so a follow-up audit can verify the key derivation).
            parameters_json={
                k: v for k, v in params.items() if k not in _SECRET_PARAMS
            },
            config_snapshot_id=self._config_snapshot_id,
        )

    def complete(
        self,
        run_id: IngestionRunId,
        *,
        status: str,
        details_json: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        self._backend.ingestion_run.complete_ingestion_run(
            run_id,
            status=status,
            completed_at=datetime.now(UTC),
            details_json=details_json,
            error=error,
        )

    def record_reuse(self, run_id: IngestionRunId) -> None:
        """Make a reused run this phase's, now that this phase has settled it."""
        self._backend.ingestion_run.record_reuse(
            run_id, phase_run_id=self._phase_run_id
        )


class RawAssetRecorder:
    """Register raw-zone ``catalog.file_asset`` provenance rows.

    Owns the runner's raw-zone inventory write: for one loader, register
    the external files it read/fetched so the Data page can show what the
    project was built from. Constructed once per :class:`LoaderRunner`.
    """

    def __init__(self, *, backend: Any) -> None:
        self._backend = backend

    def record(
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
            repo.register_file_asset(
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                zone="raw",
                storage_uri=str(path),
                format=report.format,
                sha256=sha256_file(path),
                size_bytes=path.stat().st_size,
                metadata_json={**report.metadata_json, "original_name": path.name},
            )


__all__ = [
    "IngestionRunLifecycle",
    "RawAssetRecorder",
    "ingestion_idempotency_key",
]
