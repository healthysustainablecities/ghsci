"""The report phase: a project's published results, rendered as its reports.

Runs in the API process (``workflow.phase_thunks.report_thunks``) after the
indicator phase, against the current data generation:

1. the generation snapshot is brought up to date with the published results
   (a file whose inputs are unchanged is kept), so the report reads exactly
   what the map and the results pages show;
2. the context is built from it (``build.build_context``), the maps' imagery
   frozen once per window (``basemap.freeze``, cached beside the PDFs and
   linked into each later generation's; a window whose fetch fails is
   drawn on white, and when the first fails the others don't try), and its
   "About these figures" page from what the results and the generation's
   ingestion runs record (``about``);
3. one task per language renders a PDF in a subprocess
   (``render.render_in_subprocess``), named by its inputs
   (``reports/<generation>/spatial.<language>.<revision>.pdf``; an unchanged
   report is not rendered again, and one an earlier generation rendered is
   linked from it), registered as a ``report`` file asset and
   recorded as a ``report_run``, dated by the results it prints (so a report
   whose results are unchanged keeps its name);
4. retention, after a run that succeeded: a generation's reports go when its
   snapshot does (``spatial_serving.snapshot_retention``), and in the current
   generation each language keeps its newest two renderings, this run's and
   the one before.

Every language is a required task: a report that cannot be rendered (a
language without its fonts) fails the phase visibly rather than publishing a
partial set. A project with no report configured (``reporting.templates``
empty) has no tasks, and the phase succeeds having rendered none.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from ghsci._hashing import sha256_file, tagged_digest
from ghsci.reports.context import ReportBasemap, ReportContext
from ghsci.settings import ProjectConfig
from ghsci.settings.deployment import ReportingSettings
from ghsci.spatial._publish import durable_link, durable_replace, published_elsewhere
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import IndicatorResultSetId, ReportRunId, RunId, TaskId
from ghsci.storage.interfaces.report_run import ReportRun
from ghsci.storage.interfaces.task import TaskWrite

if TYPE_CHECKING:
    from ghsci.reports.build import Window

_log = logging.getLogger("ghsci.reports.phase")

TEMPLATE = "spatial"
TEMPLATE_NAME = "Spatial indicators for healthy and sustainable cities"
# how many of a report's windows are fetched at a time, once the first has the day
_IMAGERY_FETCHES = 4
_SETTLED = frozenset({"succeeded", "failed", "skipped", "cancelled"})


def task_id(phase_run_id: str, language: str) -> TaskId:
    """Deterministic, so a relaunched phase adopts its own rows."""
    return TaskId(
        uuid5(NAMESPACE_URL, f"ghsci:{phase_run_id}:report:{TEMPLATE}:{language}")
    )


def node_ref(language: str) -> str:
    return f"report.{TEMPLATE}.{language}"


def reports_dir(artifact_root: Path, data_generation: str) -> Path:
    return artifact_root / "reports" / data_generation


class ReportPhase:
    """One report phase run. ``dispatch`` does the work; the workflow's
    in-process launcher calls it on a supervisor thread."""

    def __init__(
        self,
        *,
        progress: Any,
        project_backend: Any,
        project: ProjectConfig,
        phase_run_id: str,
        config_snapshot_id: str | None,
        data_generation: str,
        artifact_root: Path,
        settings: ReportingSettings | None,
        local_paths: Callable[[], AbstractContextManager[Callable[[str, str], str]]],
        snapshot_retention: int = 2,
        is_cancelled: Callable[[], bool] = lambda: False,
        forget_cancellation: Callable[[], None] = lambda: None,
        envelopes: Any,
        lineage: Callable[[str], None] = lambda status: None,
        provenance: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
    ) -> None:
        self._progress = progress
        self._project_backend = project_backend
        self._project = project
        self._phase_run_id = phase_run_id
        self._run_id = RunId(UUID(phase_run_id))
        self._config_snapshot_id = config_snapshot_id or str(uuid4())
        self._generation = data_generation
        self._artifact_root = artifact_root
        self._settings = settings or ReportingSettings(basemap=None)
        fonts_dir = self._settings.fonts_dir
        self._font_paths = (fonts_dir,) if fonts_dir is not None else ()
        # opens the reader of the configured files (photographs, boundary
        # layers) for one context build; closing it drops what it staged
        self._local_paths = local_paths
        self._retention = snapshot_retention
        self._is_cancelled = is_cancelled
        self._forget_cancellation = forget_cancellation
        self._envelopes = envelopes
        self._lineage = lineage
        # the published results it prints, by output and record digest
        # (``workflow.provenance.provenance_reference``)
        self._provenance = provenance
        # the record of the data behind those results
        self._inputs = inputs
        # none when the project renders no report (``reporting.templates`` empty)
        self._languages = (
            list(project.reporting.languages)
            if TEMPLATE in project.reporting.templates
            else []
        )

    # --- planning ---------------------------------------------------------

    def prepare(self) -> Any:
        """Plan one task per language (once: a relaunch keeps its rows)."""
        tasks = [
            TaskWrite(
                id=task_id(self._phase_run_id, language),
                run_id=self._run_id,
                kind="materialize",
                node_ref=node_ref(language),
            )
            for language in self._languages
        ]
        if not self._progress.task.list_for_run(self._run_id):
            self._progress.task.bulk_insert_tasks(tasks)
        return self._progress.run.get(self._run_id)

    # --- running ----------------------------------------------------------

    def dispatch(self) -> None:
        """Run the phase to a terminal status. Whatever escapes the per-language
        handling (the snapshot unreadable, a store refusing a write) fails the
        run with an incident: the in-process launcher only logs what reaches it."""
        try:
            self._dispatch()
        except Exception as exc:  # noqa: BLE001 - the phase fails with an incident
            failure = self._envelopes.from_exception(
                exc, component="reports", operation="report_phase"
            )
            # The verdicts a stopped phase gives its tasks (``complete_phase``, which
            # settles whatever is left here): what had begun did not finish, what
            # had not did not run.
            for task in self._progress.task.list_for_run(self._run_id):
                if task.status not in _SETTLED:
                    self._progress.task.complete_task(
                        task.id,
                        status="failed" if task.status == "running" else "skipped",
                        completed_at=datetime.now(UTC),
                    )
            self._progress.complete_run_with_incident(
                self._run_id,
                failure=failure,
                status="failed",
                completed_at=datetime.now(UTC),
                error=str(exc),
            )
            self._lineage("failed")
        finally:
            self._forget_cancellation()

    def _dispatch(self) -> None:
        self._progress.run.mark_run_running(self._run_id, started_at=datetime.now(UTC))
        self._lineage("START")
        if not self._languages:
            self._progress.run.complete_run(
                self._run_id, status="succeeded", completed_at=datetime.now(UTC)
            )
            self._lineage("succeeded")
            return
        done = {
            str(t.id)
            for t in self._progress.task.list_for_run(self._run_id)
            if t.status == "succeeded"
        }
        context, result_sets = self._context()
        self._project_backend.report_run.ensure_definition(
            TEMPLATE, TEMPLATE_NAME, self._languages
        )
        self._progress.task.transition_ready([])
        failed = False
        for language in self._languages:
            tid = task_id(self._phase_run_id, language)
            if str(tid) in done:
                continue
            if self._is_cancelled():
                self._settle_rest(language, "cancelled")
                self._progress.run.complete_run(
                    self._run_id, status="cancelled", completed_at=datetime.now(UTC)
                )
                self._lineage("cancelled")
                return
            failed |= not self._render(context, result_sets, language, tid)
        if not failed:
            # after a failure the previous publication stays listed: keep its files
            self._prune()
        status = "failed" if failed else "succeeded"
        self._progress.run.complete_run(
            self._run_id,
            status=status,
            completed_at=datetime.now(UTC),
            error="a report could not be rendered" if failed else None,
        )
        self._lineage(status)

    def _prune(self) -> None:
        """Drop the reports retention no longer keeps (the module docstring's
        step 4). The one before this run's stays for a page still showing its
        link; anything older answers the download route's 404."""
        from ghsci.spatial.snapshots import snapshots_root

        reports = self._artifact_root / "reports"
        try:
            kept = {d.name for d in snapshots_root(self._artifact_root).iterdir()}
            for directory in reports.iterdir():
                if directory.is_dir() and directory.name not in kept | {
                    self._generation
                }:
                    shutil.rmtree(directory)
            by_language: dict[str, list[Path]] = {}
            for pdf in reports_dir(self._artifact_root, self._generation).glob(
                f"{TEMPLATE}.*.pdf"
            ):
                by_language.setdefault(pdf.name.split(".")[1], []).append(pdf)
            for renderings in by_language.values():
                renderings.sort(key=lambda pdf: pdf.stat().st_mtime, reverse=True)
                for old in renderings[2:]:
                    old.unlink(missing_ok=True)
        except OSError:
            # a report kept too long costs disk, never the phase
            _log.warning("report retention failed", exc_info=True)

    def _settle_rest(self, first: str, status: str) -> None:
        pending = self._languages[self._languages.index(first) :]
        for language in pending:
            self._progress.task.complete_task(
                task_id(self._phase_run_id, language),
                status=status,
                completed_at=datetime.now(UTC),
            )

    def _context(self) -> tuple[ReportContext, list[str]]:
        from ghsci.analytics.snapshots import open_generation_snapshot
        from ghsci.catalog.attribution import credits_metadata, read_credits
        from ghsci.reports.about import about_figures, heat_run_method
        from ghsci.reports.build import (
            build_context,
            grid_layers_drawn,
            large_green_spaces,
            report_slugs,
            reports_by_areas,
            result_set_ids,
            results_methodology,
        )
        from ghsci.spatial.snapshots import (
            OBSERVATIONS_NAME,
            RESULTS_NAME,
            materialize_generation_snapshots,
            result_name,
        )

        # the layer files credited as the run's publisher credits them: what the
        # database names (no timetable, which no layer file holds)
        layers = credits_metadata(
            read_credits(self._project_backend, data_generation=self._generation)
        )
        for stage in ("geometry", "results"):
            materialize_generation_snapshots(
                project_backend=self._project_backend,
                artifact_root=self._artifact_root,
                data_generation=self._generation,
                phase=stage,
                retention=self._retention,
                layer_metadata=layers if stage == "geometry" else None,
            )
        snapshot = open_generation_snapshot(self._artifact_root, self._generation)
        mode = self._project.street_network.profile
        files = snapshot.manifest["files"]
        left_out = files[RESULTS_NAME].get("missing_layers", [])
        missing = [
            slug
            for slug in sorted(report_slugs(by_areas=reports_by_areas(self._project)))
            if result_name(slug, mode) in left_out
        ]
        layers_left_out = files[OBSERVATIONS_NAME].get("missing_layers", [])
        # by areas too, as for the results: without area values it draws the grid maps
        missing_layers = [
            key for key in grid_layers_drawn(snapshot, mode) if key in layers_left_out
        ]
        if missing or missing_layers:
            raise GridLayerUnavailable(
                "the report needs values that cannot be read: "
                f"{', '.join([*missing, *missing_layers])}. Run the analysis again",
                context={"indicator_slugs": missing, "attribute_keys": missing_layers},
            )
        sets = self._project_backend.indicator_result
        # what only a report by areas reads: a grid report's inputs stay as they are
        methodology = (
            results_methodology(snapshot, mode, sets.get_result_set)
            if reports_by_areas(self._project)
            else None
        )
        with self._local_paths() as local_path:
            context = build_context(
                snapshot,
                self._project,
                imagery=self._imagery,
                local_path=local_path,
                green_spaces=large_green_spaces(self._project_backend),
                methodology=methodology,
                heat_method=heat_run_method(self._project_backend, self._generation),
                result_sets=sets.current_succeeded_sets_by_slug(network_mode=mode),
            )
        result_sets = result_set_ids(snapshot, mode, by_areas=context.areas is not None)
        # dated by its results, not by the snapshot rewritten above: the date
        # is printed, so it names the PDF, which an unchanged report reuses
        published = [
            sets.get_result_set(IndicatorResultSetId(UUID(i))) for i in result_sets
        ]
        if published:
            context = context.model_copy(
                update={
                    "created_at": max(s.completed_at or s.created_at for s in published)
                }
            )
        about = about_figures(
            self._project_backend,
            self._project,
            data_generation=self._generation,
            result_sets=published,
            inputs=self._inputs,
        )
        return context.model_copy(update={"about": about}), result_sets

    def _imagery(
        self, windows: Sequence[Window], crs: str
    ) -> list[ReportBasemap | None]:
        """Each window's imagery, frozen once beside the PDFs with its STAC Item
        (which carries its credit and the day it shows), and linked from there
        into a later generation that draws the same window. The first window
        fetched is fetched alone: it picks the day unless a kept one has, and
        finds out whether the source answers. The others are fetched together."""
        source = self._settings.basemap
        if source is None:
            return [None] * len(windows)
        directory = reports_dir(self._artifact_root, self._generation)
        keys = [
            tagged_digest("basemap", source.url, list(extent), crs, greyscale)[:16]
            for extent, greyscale in windows
        ]
        frozen: dict[str, ReportBasemap | None] = {}
        missing: dict[str, Window] = {}
        day: str | None = None
        for key, window in zip(keys, windows, strict=True):
            kept = _kept_imagery(directory, key)
            if kept is None:
                missing[key] = window
            else:
                frozen[key], day = kept
        if missing and day is None and source.stac_collection:
            # the day first, without its pictures: every window is then fetched
            # together, and a source that does not answer is asked once
            day = self._pick_day(next(iter(missing.values())), crs)
            if day is None:
                missing.clear()
        elif missing:  # alone: it finds out whether the source answers
            first = next(iter(missing))
            fetched = self._fetch_imagery(
                directory, first, missing.pop(first), crs, day
            )
            if fetched is None:  # don't wait for the source again, window by window
                missing.clear()
            else:
                frozen[first], day = fetched
        if missing:
            with ThreadPoolExecutor(
                min(_IMAGERY_FETCHES, len(missing)), thread_name_prefix="report-imagery"
            ) as pool:
                # each in its own copy of the context, which the log lines carry
                fetches = {
                    key: pool.submit(
                        copy_context().run,
                        self._fetch_imagery,
                        directory,
                        key,
                        window,
                        crs,
                        day,
                    )
                    for key, window in missing.items()
                }
            for key, fetch in fetches.items():
                fetched = fetch.result()
                frozen[key] = fetched[0] if fetched else None
        return [frozen.get(key) for key in keys]

    def _pick_day(self, window: Window, crs: str) -> str | None:
        """The day the report's imagery shows, chosen over ``window``; None when
        the source does not give one."""
        from ghsci.reports.basemap import BasemapUnavailable, clear_day

        source = self._settings.basemap
        assert source is not None
        started = time.perf_counter()
        try:
            return clear_day(
                source, window[0], crs, timeout_s=self._settings.basemap_timeout_s
            )
        except BasemapUnavailable as exc:
            _log.warning(
                "report imagery unavailable; the maps are drawn on white: %s",
                exc,
                extra={
                    "event": "report_basemap_unavailable",
                    "component": "reports",
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )
            return None

    def _fetch_imagery(
        self,
        directory: Path,
        key: str,
        window: Window,
        crs: str,
        day: str | None,
    ) -> tuple[ReportBasemap, str] | None:
        """The window's imagery fetched and kept in ``directory``, and the day it
        shows; None when the source does not give it."""
        from ghsci.reports.basemap import BasemapUnavailable, freeze

        source = self._settings.basemap
        assert source is not None
        extent, greyscale = window
        started = time.perf_counter()
        try:
            frozen, stac = freeze(
                source,
                extent,
                crs,
                greyscale=greyscale,
                timeout_s=self._settings.basemap_timeout_s,
                day=day,
            )
        except BasemapUnavailable as exc:
            _log.warning(
                "report imagery unavailable; the maps are drawn on white: %s",
                exc,
                extra={
                    "event": "report_basemap_unavailable",
                    "component": "reports",
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )
            return None
        image, item = _imagery_files(directory, key)
        directory.mkdir(parents=True, exist_ok=True)
        stac["assets"]["image"]["href"] = image.name
        _write(image, frozen.jpeg)
        _write(item, json.dumps(stac, indent=1).encode())
        _log.info(
            "report imagery frozen",
            extra={
                "event": "report_basemap_frozen",
                "component": "reports",
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "output_bytes": len(frozen.jpeg),
            },
        )
        return frozen, stac["properties"]["datetime"][:10]

    def _render(
        self, context: ReportContext, result_sets: list[str], language: str, tid: TaskId
    ) -> bool:
        from ghsci.reports.figures import report_files
        from ghsci.reports.render import render_in_subprocess, report_revision
        from ghsci.reports.view import build_view

        self._progress.task.mark_task_running(tid, started_at=datetime.now(UTC))
        run = ReportRun(
            id=str(uuid4()),
            report_slug=TEMPLATE,
            task_run_id=str(tid),
            config_snapshot_id=self._config_snapshot_id,
            language=language,
            status="running",
            started_at=datetime.now(UTC),
            indicator_result_set_ids=result_sets,
            sources_json={"results": self._provenance} if self._provenance else {},
        )
        self._project_backend.report_run.record_run(run)
        started = time.perf_counter()
        try:
            view = build_view(context, language, font_paths=self._font_paths)
            files = report_files(context)
            revision = report_revision(view, files, font_paths=self._font_paths)
            out = reports_dir(self._artifact_root, self._generation) / (
                f"{TEMPLATE}.{language}.{revision}.pdf"
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            rendered_before = (
                None if out.is_file() else published_elsewhere(out.parent, out.name)
            )
            if rendered_before is not None:
                try:
                    durable_link(rendered_before, out)
                except OSError:
                    pass  # rendered again below
            if out.is_file():  # named by its inputs: unchanged, not re-rendered
                out.touch()  # its age is its last use, which retention keeps
            else:
                render_in_subprocess(view, files, out, font_paths=self._font_paths)
            asset = self._project_backend.file_asset.register_file_asset(
                source_id=None,
                ingestion_run_id=None,
                zone="report",
                storage_uri=out.resolve().as_uri(),
                format="pdf",
                sha256=sha256_file(out),
                size_bytes=out.stat().st_size,
                metadata_json={
                    "kind": "report",
                    "template": TEMPLATE,
                    "language": language,
                    "data_generation": self._generation,
                    "revision": revision,
                },
            )
        except Exception as exc:  # noqa: BLE001 - this language fails, the rest go on
            failure = self._envelopes.from_exception(
                exc, component="reports", operation=f"render.{language}"
            )
            self._project_backend.report_run.record_run(
                run.model_copy(
                    update={
                        "status": "failed",
                        "error": str(exc)[:2_000],
                        "completed_at": datetime.now(UTC),
                    }
                )
            )
            self._progress.complete_task_with_incident(
                tid,
                failure=failure,
                status="failed",
                completed_at=datetime.now(UTC),
                report_run_id=ReportRunId(UUID(run.id)),
            )
            _log.warning(
                "report %s could not be rendered: %s",
                language,
                exc,
                extra={
                    "event": "report_render_failed",
                    "component": "reports",
                    "operation": language,
                },
            )
            return False
        self._project_backend.report_run.record_run(
            run.model_copy(
                update={
                    "status": "succeeded",
                    "output_asset_id": str(asset.id),
                    "completed_at": datetime.now(UTC),
                    "parameters_json": {
                        "template": TEMPLATE,
                        "data_generation": self._generation,
                        "revision": revision,
                    },
                }
            )
        )
        self._progress.task.complete_task(
            tid,
            status="succeeded",
            completed_at=datetime.now(UTC),
            report_run_id=ReportRunId(UUID(run.id)),
        )
        _log.info(
            "report rendered",
            extra={
                "event": "report_rendered",
                "component": "reports",
                "operation": language,
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "output_bytes": out.stat().st_size,
            },
        )
        return True


def _imagery_files(directory: Path, key: str) -> tuple[Path, Path]:
    return directory / f"basemap-{key}.jpg", directory / f"basemap-{key}.json"


def _kept_imagery(directory: Path, key: str) -> tuple[ReportBasemap, str] | None:
    """The imagery already frozen for a window, here or in an earlier generation
    (linked from it), and the day it shows; None when it is to be fetched."""
    image, item = _imagery_files(directory, key)
    frozen_before = (
        None if image.is_file() else published_elsewhere(directory, image.name)
    )
    if frozen_before is not None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            durable_link(frozen_before.with_name(item.name), item)
            durable_link(frozen_before, image)
        except OSError:
            pass  # fetched again
    if not (image.is_file() and item.is_file()):
        return None
    properties = json.loads(item.read_bytes())["properties"]
    return (
        ReportBasemap(jpeg=image.read_bytes(), attribution=properties["attribution"]),
        properties["datetime"][:10],
    )


def _write(path: Path, data: bytes) -> None:
    staged = path.with_name(f".{path.name}.{uuid4().hex}")
    staged.write_bytes(data)
    durable_replace(staged, path)


__all__ = ["TEMPLATE", "ReportPhase", "node_ref", "reports_dir", "task_id"]
