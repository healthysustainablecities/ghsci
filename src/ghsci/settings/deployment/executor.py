"""Queue, executor, lineage, and logging deployment settings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.settings.deployment._shared import _drop_retired


class QueueSettings(BaseModel):
    """Where analysis runs are executed.

    ``local`` starts them as crash-isolated subprocesses of this process — the
    single-machine edition, and the only value this package implements. Another
    edition registers its own name (ADR 0007 P0 seam 3, ``RunLauncher``).
    """

    model_config = ConfigDict(extra="forbid")

    backend: str = "local"
    """Run-launcher name. Not a ``Literal``, for the same reason
    ``storage.backend`` is not: the selectable set differs by edition, and a
    closed type here could only be correct by naming another edition's launcher."""


class ExecutorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("executor", data)

    cpu_workers: int = Field(default_factory=lambda: max(1, (os.cpu_count() or 2) - 1))
    max_concurrent_applies: int = Field(default=3, ge=1)
    """Box-wide ceiling on simultaneously executing apply workers (§8.4).

    The apply queue serialises each project on its own; nothing bounded the
    *host*. That was tolerable while one shared unauthenticated instance meant
    one person at a keyboard, and stops being tolerable the moment several
    users each start a workflow: every apply loads GDAL/GEOS/PROJ/OSMnx and
    peaks around 4 GB resident, so N simultaneous applies is N × 4 GB and the
    OOM killer picks the victim — usually the API.

    RAM and free scratch space may derive a stricter live ceiling. Over the cap
    a phase **queues rather than fails**: the engine declines to
    promote it, leaving it ``pending`` with the workflow's own status
    unchanged, and the reconciliation sweep (every 2 s) advances it as soon as
    a slot frees. Nothing is rejected and nothing parks a thread.

    Counted against live apply *subprocesses*, which is the resource that
    actually costs memory — in-process phases (tests, dev) are not capped."""
    worker_memory_limit_bytes: int = Field(default=25_769_803_776, ge=0)
    """Resident-memory ceiling for one apply process tree (default 24 GiB).

    The parent samples the worker and every descendant; exceeding the ceiling
    terminates the whole process group and records a resource-specific failure.
    ``0`` disables enforcement.

    This ceiling has now been raised twice by the same evidence: a real city
    exceeded it. Rome was observed at 6.18 GiB when the envelope was first
    enforced, hit the 6 GiB ceiling, and hit the 12 GiB one at 12.02 GiB — an
    overshoot of 21 MB, which is a ceiling set at the observed peak rather than
    above it. A ceiling calibrated to the largest run seen so far is guaranteed
    to be wrong for the next larger city, and its failure mode is a killed run
    rather than a slow one.

    So this is deliberately not a tight fit. It exists to stop one runaway
    process from taking down a shared host, not to police normal work, and it
    does not need to be accurate to do that job. Raising it costs concurrency
    rather than safety: admission divides host RAM by this number, so a larger
    per-worker ceiling admits fewer simultaneous applies on the same box.
    """
    host_memory_reserve_bytes: int = Field(default=2_147_483_648, ge=0)
    """Memory reserved for the API, DuckDB readers and the operating system.

    Apply admission is the smaller of ``max_concurrent_applies`` and
    ``(host RAM - reserve) / worker limit``. This uses installed RAM, not the
    volatile ``available`` value, so queued work does not oscillate under load.
    """
    worker_scratch_limit_bytes: int = Field(default=42_949_672_960, ge=0)
    """Allocated-disk ceiling under one worker's scratch root (default 40 GiB).

    Allocated blocks are measured rather than logical sparse-file size. ``0``
    disables enforcement.

    Raised with the memory ceiling, and for a related reason: the columnar
    network reader spills more as its memory limit falls, up to 20x the PBF,
    so the two budgets trade against each other. A scratch ceiling tight
    enough to bite would convert a spill into a killed run.
    """
    resource_poll_interval_s: float = Field(default=2.0, ge=0.25, le=60.0)
    """Parent-side worker memory/scratch sampling interval."""
    indicator_workers: int = 1
    """Max indicator kernels computed concurrently within one indicator run
    (the orchestrator's thread pool). ``1`` (sequential) is the measured
    optimum, not a conservative fallback: after shared input resolution,
    shared routing preparation and the digest-based reuse check landed, a
    full 55-indicator Turin recompute walls at 84-87 s at EVERY worker count
    in {1, 2, 4, 8} (reports/benchmarks/indicator_workers_20260808.md). The
    phase is bound by the single-flight density computation plus the
    process-wide DuckDB serialization lock, so extra workers only queue on
    the lock (accumulated db_wait 0 s at 1 worker vs 314 s at 8) and raise
    peak RSS (3.76 GB vs 4.56 GB). Raise only for workloads whose kernels
    are proven lock-light.

    **A PostgreSQL deployment is such a workload, and the default stays 1
    anyway.** The lock named above is a DuckDB artifact; the Postgres adapter
    has no process-wide serialiser, and London measures summed ``db_wait`` of
    0.11 s at 1 worker against 2.74 s at 4 — lock-light by exactly the test
    this docstring asks for. Measured on the London fixture 2026-09-18, n=4
    per arm, all ten result digests identical: 561.3 s at 1 worker, 450.8 s at
    4 (**1.24x**), 482.7 s at 8 (worse — the single-flight shared artifacts are
    the floor, and ``kernel.shared.*.wait`` climbs 0 -> 215 -> 865 s). Peak RSS
    11.51 -> 12.35 GiB, +7.3%, about half the 24 GiB per-tree ceiling.

    The default is NOT raised, because it would be wrong for the embedded
    edition where the original measurement still holds. Set
    ``GHSCI_EXECUTOR__INDICATOR_WORKERS=4`` per deployment on a server
    backend."""
    run_timeout_s: int = 7200
    """Wall-clock ceiling on one data-preparation subprocess.

    There was no per-run or per-task timeout at all: a loader wedged on a socket
    with no read deadline hung its run forever, and the only recovery was
    restarting the API. This converts that into a failure the workflow can see
    and retry.

    Two hours, not the retry policy's 30 minutes, because this is the crude
    outer bound rather than the expected duration — a full chain is ~15 minutes
    on a city-sized region, and a slow-but-progressing run on a large region
    must not be killed for being slow. Set 0 to disable.
    """
    statement_timeout_s: int = Field(default=1800, ge=0)
    """Server-side ceiling on one SQL statement inside an apply worker.

    Under the two-hour run ceiling alone, one runaway statement holds its run
    for two hours before anything fails: a London re-run spent 98 minutes in a
    single cycle-check query (2026-10-01). Production's slowest statement that
    day was 23 s, so thirty minutes leaves a metro-scale write ample room while
    turning a pathological plan into a prompt failure that names the
    statement. Workers only; the API pool keeps
    ``storage.pool.statement_timeout_s``. Set 0 to disable.
    """

    reconcile_orphaned_at_startup: bool = True
    """Run the global-tier reconciliation pass on app construction.

    Default ``True`` is correct for v1's single-process single-machine
    deployment model — the new process knows any non-terminal rows
    are stale from a prior crashed process.

    Set to ``False`` for multi-worker uvicorn or any deployment where
    another process may legitimately have non-terminal rows on the
    same backend. Without leases, a later worker startup can mark
    another worker's active runs/tasks as ``failed``+orphaned mid-
    write, creating split-brain between orchestration rows and
    per-project canonical writes. v1.x will replace this knob with
    per-worker leases (Codex M6 review #6 caught the production
    factory not exposing the underlying ``create_app`` parameter)."""

    apply_in_subprocess: bool = True
    """Run each apply in a separate OS process (the apply worker) instead of a
    background thread in the API process.

    Default ``True``: the apply loads a heavy, fragile native stack
    (DuckDB-spatial, GDAL, GEOS, PROJ, PyOsmium, OSMnx, rasterio, Arrow) and writes the
    project DuckDB; running it in-process alongside concurrent Explore reads
    caused native heap corruption that crashed the whole server. Isolating it in
    a subprocess means a worker crash only fails that run. The worker owns the
    project DB exclusively for the run's duration (DuckDB is single-writer per
    file), so Explore for that project is briefly unavailable while it runs.

    Set ``False`` to keep the legacy in-process dispatch — used by tests that
    stub the loader chain in-process (the stub monkeypatch can't cross a process
    boundary) and only meaningful with a bound deployment (a test app with no
    bound deployment has no deployment and always runs in-process)."""

    admission_marker_path: Path | None = None
    """Deploy-time admission barrier: while this file exists, the API refuses to
    admit **new** mutating work with 503 while existing leases drain to zero.

    A deploy that swapped the release out from under a running apply would leave
    a half-written project database, so the switch has to wait for real
    quiescence — and "we stopped sending traffic" is not evidence of it. The
    marker makes the refusal the API's own, checked inside the coordinator's
    state lock, so there is no window between the check and the lease.

    Placed **outside** ``data_dir`` (default ``/opt/ghsci/.apply-blocked``) so a
    factory reset or a maintenance sweep cannot clear it, and created only by the
    deploy script or an operator with shell access. Configurable because the data
    directory's location is, and a hard-coded path is wrong for anyone whose
    install root is not ``/opt/ghsci``.

    **Assumes a single-worker Uvicorn**, which the API already requires: it is
    the sole writer of the global database. A second worker would have its own
    coordinator, and this one's lease count would describe only half the system.
    """


class LineageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("lineage", data)

    transport: Literal["file", "http"] = "file"
    file_path: Path | None = Path("logs/openlineage")


class LoggingSettings(BaseModel):
    """Application logging. ``format="json"`` emits one structured JSON object per
    record (correlation IDs — request/trace/run/project/task/worker_pid — inline)
    for log aggregation; ``"text"`` is the human-readable dev format. ``level`` is
    any stdlib level name. See ``ghsci.observability``."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["json", "text"] = "json"
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
