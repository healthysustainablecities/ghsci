"""Build-plane publication of serving artifacts (PMTiles + generation snapshots).

Extracted from the orchestrator's ``_dispatch``: which layers build, WHEN they
may build, and what a failure means are *publication policy*, not task
scheduling — and every future serving artifact was going to grow that method
again. The orchestrator keeps only the join points (after the loader chain,
around the indicator phase, before terminal status); this module owns the
rules:

- **Overlap split is by what a layer CARRIES, not by cost.** A geometry-only
  layer is independent of the indicator phase and overlaps it (tippecanoe is a
  subprocess holding no DB lock; only the per-layer export statements serialize
  with indicator queries). A layer that BAKES indicator values is not safe to
  overlap: the export reads ``is_current = TRUE`` results, which during the
  overlap are still the PREVIOUS run's — baking under the overlap once
  published tiles holding last run's numbers while ``/values`` served this
  run's, silently wrong with no error and no blank. Baked layers therefore
  build strictly after the indicator join, and snapshots follow the same
  geometry-then-results split for the same reason.
- **Serving-artifact failure never invalidates canonical data.** The API keeps
  its dynamic MVT fallback until an archive lands; a snapshot pass that dies
  publishes nothing a reader could mistake for a snapshot (the materializer
  publishes its manifest last). Failures are explicit in structured logs and
  otherwise swallowed.
- **Two build modes, one keying rule.** A single-run dispatch (loaders +
  indicators together) keys the generation by its own run id; a workflow
  indicator phase (no loaders here) keys by the data-preparation generation
  the workflow resolved (``data_generation``). The workflow's data-preparation
  run publishes nothing — its phase completes at the last loader — and
  per-layer ``is_file()`` inside ``materialize_pmtiles`` makes an
  unchanged-generation rebuild a near-no-op, so indicator-only reruns don't
  pay tippecanoe again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ghsci.principal import acting_as, current_principal

if TYPE_CHECKING:
    from ghsci.spatial.pmtiles import TileBuildSpec

_log = logging.getLogger("ghsci.orchestration")


def _tile_attributions(project: Any, data_generation: str) -> list[str]:
    """The data credits a generation's tile archives carry: each source row's
    attribution (or title), urban heat's by the method its run used."""
    from ghsci.catalog.attribution import generation_sources

    try:
        rows = generation_sources(project, data_generation)
    except Exception:  # noqa: BLE001 - never fail a tile build over metadata
        return []
    return [
        str(getattr(r, "attribution", None) or getattr(r, "title", None) or "").strip()
        for r in rows
    ]


@dataclass(frozen=True)
class ServingArtifactConfig:
    """Operator knobs for serving-artifact publication, as one value.

    Mirrors ``DeploymentConfig.spatial_serving`` plus the workflow-resolved
    generation key; built via :meth:`from_spatial_serving` so the three
    construction sites (indicator thunk, subprocess worker, tests) cannot
    drift on defaults — the exact fork that already happened once to
    ``pmtiles_data_generation`` semantics.
    """

    pmtiles_enabled: bool = False
    tippecanoe_path: str = "tippecanoe"
    pmtiles_timeout_s: int = 600
    data_generation: str | None = None
    snapshots_enabled: bool = False
    snapshot_retention: int = 2

    @classmethod
    def from_spatial_serving(
        cls,
        settings: Any | None,
        *,
        data_generation: str | None,
        publish: bool = True,
    ) -> ServingArtifactConfig:
        """Build from ``deployment.spatial_serving`` (or ``None`` in tests).

        ``publish=False`` disables both artifact kinds while keeping the
        paths/timeouts — the data-preparation gate (tiles and snapshots both
        belong to the indicator run, which reads committed results).
        """
        if settings is None:
            return cls(data_generation=data_generation)
        return cls(
            pmtiles_enabled=bool(settings.pmtiles_enabled and publish),
            tippecanoe_path=settings.tippecanoe_path,
            pmtiles_timeout_s=settings.materialization_timeout_s,
            data_generation=data_generation,
            snapshots_enabled=bool(settings.snapshots_enabled and publish),
            snapshot_retention=settings.snapshot_retention,
        )


class RunArtifactPublisher:
    """One run's serving-artifact publication, bracketing the indicator phase.

    Lifecycle: :meth:`start_overlapped` after the loader chain succeeds,
    :meth:`join_overlapped` when the indicator phase settles (in the caller's
    ``finally`` — the run must not report terminal status while a build still
    writes against its backend), then :meth:`finish` for the value-carrying
    artifacts once results are committed and current.
    """

    def __init__(
        self,
        *,
        project_backend: Any,
        artifact_root: Path | None,
        config: ServingArtifactConfig,
    ) -> None:
        self._project = project_backend
        self._artifact_root = artifact_root
        self._config = config
        self._generation: str | None = None
        self._tiles_thread: threading.Thread | None = None
        self._snapshot_thread: threading.Thread | None = None
        self._pyramid_thread: threading.Thread | None = None

    # -- lifecycle ----------------------------------------------------

    def start_overlapped(self, *, run_id: Any, has_loaders: bool) -> None:
        """Start the geometry passes, concurrent with the indicator phase.

        Canonical data preparation is complete at this point and indicators
        never read tiles, so tile building must not delay them (measured
        ~20 s inline on Turin). The generation key: this run's id in
        single-run mode, the workflow-resolved data generation otherwise.
        """
        from ghsci.spatial.pmtiles import DEFAULT_TILE_BUILDS

        # The grid block pyramid is a database artifact, and the dynamic tiles
        # that read it are the path a deployment WITHOUT archives depends on,
        # so it builds before any archive or artifact-root early return. A
        # data-preparation run builds it (its loaders just changed the grid);
        # the indicator phase finds it stored, or retries a build that failed.
        self._pyramid_thread = self._start_pyramid()
        artifact_root = self._artifact_root
        if artifact_root is None:
            return
        if self._config.pmtiles_enabled:
            if has_loaders:
                self._generation = str(run_id)
            elif self._config.data_generation:
                self._generation = self._config.data_generation
            geometry_specs = tuple(
                s for s in DEFAULT_TILE_BUILDS if not s.bake_indicators
            )
            if self._generation is not None and geometry_specs:
                self._tiles_thread = self._start_tiles(
                    self._generation, artifact_root, geometry_specs
                )
        # The snapshot's geometry pass overlaps for the same reason the tile
        # geometry pass does, and accepts the same exposure: an indicator-phase
        # feature write can land between two layer exports. Each file is
        # internally consistent (one statement, one MVCC snapshot), and the
        # values files are written in finish(), after results are committed —
        # so no snapshot file can carry the previous run's numbers.
        if (
            self._config.snapshots_enabled
            and artifact_root
            and self._generation is not None
        ):
            self._snapshot_thread = self._start_snapshot(
                self._generation, artifact_root, "geometry"
            )

    def join_overlapped(self) -> None:
        """Join the geometry passes before the run reports terminal status."""
        self._join(self._pyramid_thread)
        self._join(self._tiles_thread)
        self._join(self._snapshot_thread)
        self._pyramid_thread = None
        self._tiles_thread = None
        self._snapshot_thread = None

    def finish(self, *, cancelled: bool) -> None:
        """Build the value-carrying artifacts, results now committed.

        Skipped on cancel: the build is the expensive half and a cancelled run
        has nothing to publish. Sequential after the geometry join by
        necessity, not choice — ``materialize_pmtiles`` sweeps stale temps in
        the generation directory on entry, which would delete a still-running
        sibling's scratch files.
        """
        from ghsci.spatial.pmtiles import DEFAULT_TILE_BUILDS

        artifact_root = self._artifact_root
        if cancelled or self._generation is None or artifact_root is None:
            return
        baked_specs = tuple(s for s in DEFAULT_TILE_BUILDS if s.bake_indicators)
        if baked_specs:
            self._join(self._start_tiles(self._generation, artifact_root, baked_specs))
        if self._config.snapshots_enabled:
            self._join(self._start_snapshot(self._generation, artifact_root, "results"))

    # -- internals ------------------------------------------------------

    def _start_thread(
        self, *, target: Callable[[], None], name: str
    ) -> threading.Thread:
        # Raw threads do not inherit the worker's project principal. Propagate
        # only identity, not its context: a copied database unit of work would
        # share a transaction/connection across the publisher's threads.
        principal = current_principal()

        def run() -> None:
            with acting_as(principal):
                target()

        thread = threading.Thread(target=run, name=name, daemon=True)
        thread.start()
        return thread

    def _start_pyramid(self) -> threading.Thread:
        """Build the grid block pyramid on a background thread, overlapped with
        the indicator phase like the geometry tiles. A failure is logged and
        swallowed: overview tiles then keep building their blocks per read."""
        from ghsci.spatial.grid_pyramid import ensure_grid_pyramid

        project = self._project

        def _build() -> None:
            try:
                ensure_grid_pyramid(project)
            except Exception:
                _log.exception(
                    "grid block pyramid build failed; overview tiles keep "
                    "building their blocks per read",
                    extra={"event": "grid_pyramid_failed", "component": "orchestrator"},
                )

        return self._start_thread(target=_build, name="grid-pyramid")

    def _start_tiles(
        self,
        data_generation: str,
        artifact_root: Path,
        specs: tuple[TileBuildSpec, ...],
    ) -> threading.Thread:
        """Run ``materialize_pmtiles`` for ``specs`` on a background thread.

        Safe by construction for geometry specs: tippecanoe is a subprocess
        that holds no DB lock; only the per-layer FlatGeobuf export statements
        serialize with indicator queries (per-statement, via the global DuckDB
        lock); archive publication is atomic (staging + fsync + rename).
        Baked specs reach here only from :meth:`finish`.
        """
        from ghsci.spatial.pmtiles import (
            TippecanoeUnavailableError,
            materialize_pmtiles,
        )

        def _materialize() -> None:
            started = time.perf_counter()
            try:
                materialize_pmtiles(
                    attributions=_tile_attributions(self._project, data_generation),
                    project_backend=self._project,
                    artifact_root=artifact_root,
                    data_generation=data_generation,
                    tippecanoe_path=self._config.tippecanoe_path,
                    timeout_s=self._config.pmtiles_timeout_s,
                    specs=specs,
                )
            except TippecanoeUnavailableError:
                _log.warning(
                    "PMTiles materialization skipped: tippecanoe is unavailable",
                    exc_info=True,
                )
            except Exception:
                # Defensive: per-layer failures are already swallowed inside
                # materialize_pmtiles; anything else (e.g. artifact-root I/O)
                # is equally non-fatal — dynamic MVT keeps serving.
                _log.exception(
                    "PMTiles materialization failed; "
                    "dynamic MVT fallback remains available"
                )
            finally:
                _log.info(
                    "PMTiles materialization finished",
                    extra={
                        "event": "pmtiles_materialization",
                        "component": "orchestrator",
                        "duration_seconds": round(time.perf_counter() - started, 3),
                    },
                )

        return self._start_thread(target=_materialize, name="pmtiles-materialize")

    def _start_snapshot(
        self,
        data_generation: str,
        artifact_root: Path,
        phase: str,
    ) -> threading.Thread:
        """Run one snapshot phase on a background thread.

        Optional-task semantics, like the tile build: a snapshot is derived
        data with no request path depending on it, so a failure is logged and
        the run proceeds. What a failure must NOT do is leave something a
        reader mistakes for a snapshot — the materializer guarantees that by
        publishing its manifest last, so an aborted pass is simply absent.
        """
        from ghsci.catalog.attribution import credits_metadata, read_credits
        from ghsci.spatial.snapshots import materialize_generation_snapshots

        def _materialize() -> None:
            started = time.perf_counter()
            try:
                # the layer files credit the generation's data (no timetable:
                # no layer holds any, and the settings are not at hand here)
                metadata = (
                    credits_metadata(
                        read_credits(self._project, data_generation=data_generation)
                    )
                    if phase == "geometry"
                    else None
                )
                materialize_generation_snapshots(
                    project_backend=self._project,
                    artifact_root=artifact_root,
                    data_generation=data_generation,
                    phase=phase,  # type: ignore[arg-type]
                    retention=self._config.snapshot_retention,
                    layer_metadata=metadata,
                )
            except Exception:
                _log.exception(
                    "generation snapshot (%s) failed; the store remains "
                    "authoritative and serving is unaffected",
                    phase,
                )
            finally:
                _log.info(
                    "generation snapshot finished",
                    extra={
                        "event": "generation_snapshot_materialization",
                        "component": "orchestrator",
                        "operation": phase,
                        "duration_seconds": round(time.perf_counter() - started, 3),
                    },
                )

        return self._start_thread(target=_materialize, name=f"snapshot-{phase}")

    def _join(self, thread: threading.Thread | None) -> None:
        """Wait for a build before the run reports terminal status.

        The build is time-bounded by construction (each tippecanoe subprocess
        carries ``timeout_s``); the join timeout is a second belt sized to the
        worst case (three layers), after which the run proceeds and the daemon
        thread finishes or dies with the process — the atomic publication
        cannot leave a torn archive either way.
        """
        if thread is None:
            return
        thread.join(timeout=self._config.pmtiles_timeout_s * 3 + 60)
        if thread.is_alive():
            _log.warning(
                "PMTiles materialization still running at run end; not waiting further",
                extra={
                    "event": "pmtiles_materialization_overrun",
                    "component": "orchestrator",
                },
            )


__all__ = ["RunArtifactPublisher", "ServingArtifactConfig"]
