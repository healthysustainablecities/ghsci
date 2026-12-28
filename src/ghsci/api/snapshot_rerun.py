"""Running a saved snapshot again (ADR 0033).

The snapshot's settings and kept files are run by today's code in a hidden project of
their own, so the live project is never touched, and the results are compared with
those the snapshot holds.
"""

from __future__ import annotations

import copy
import json
import logging
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import (
    SnapshotPlan,
    link_or_copy,
    plan_snapshot,
    read_manifest,
    read_rerun,
    save_rerun,
    snapshots_dir,
)
from ghsci.api.deletion_service import ProjectDeletionService
from ghsci.api.errors import SnapshotUnusableError
from ghsci.api.snapshot_compare import IndicatorVerdict, compare_results
from ghsci.loaders.builtins.kept_layers import KEPT_DIR, KEPT_NAME
from ghsci.redaction import redact_secrets
from ghsci.settings.draft import stored_project_config
from ghsci.settings.gtfs_links import feed_source
from ghsci.storage.errors import NotFoundError, ProjectDbUnavailableError
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    SnapshotRerun,
    UnknownProjectError,
)
from ghsci.storage.interfaces.workflow import TERMINAL_WORKFLOW_STATUSES
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.creation import WorkflowRequest

_log = logging.getLogger("ghsci.snapshot_rerun")

RERUN_VERSION = 1


class _Kept:
    """The files of one snapshot, put back under their names in ``folder``: the
    inputs in a folder per loader, as the loaders of kept layers read them."""

    def __init__(self, manifest: dict[str, Any], blobs: Path, folder: Path) -> None:
        self.folder = folder
        self.inputs = {
            entry["role"]: entry
            for entry in manifest["provenance"]["data_preparation"]["inputs"]
        }
        #: Per loader, its downloads by hash.
        self.downloads: dict[str, dict[str, Path]] = {}
        for file in manifest["files"]:
            path, sha256 = file["path"], file["sha256"]
            if not path.startswith(("inputs/", "results/")):
                continue
            blob = blobs / sha256
            if not blob.is_file() or sha256_file(blob) != sha256:
                raise SnapshotUnusableError(
                    f"The snapshot's file {path} is missing or damaged."
                )
            target = folder / path.removeprefix("inputs/")
            target.parent.mkdir(parents=True, exist_ok=True)
            link_or_copy(blob, target)
            if target.name.startswith(f"{sha256[:8]}-"):
                self.downloads.setdefault(target.parent.name, {})[sha256] = target

    def one(self, role: str) -> Path | None:
        """The one file the loader read, if it was kept."""
        return next(iter(self.downloads.get(role, {}).values()), None)

    def needed(self, role: str) -> Path:
        path = self.one(role)
        if path is None:
            raise SnapshotUnusableError(f"The snapshot holds no {role} file.")
        return path

    def layer(self, name: str) -> Any:
        import geopandas as gpd

        return gpd.read_parquet(self.folder / "results" / f"{name}.parquet")


def kept_settings(
    manifest: dict[str, Any], *, blobs: Path, kept: Path
) -> dict[str, Any]:
    """The snapshot's settings, reading the files it keeps and nothing else: the
    files are put in ``kept``, and every download, upload and place name is replaced
    by its file. Raises :class:`SnapshotUnusableError` when one is not whole."""
    kept = kept.resolve()
    files = _Kept(manifest, blobs, kept)
    config: dict[str, Any] = copy.deepcopy(manifest["settings"]["config"])
    # With the presets of the day filled in: today's may say something else.
    sources: dict[str, Any] = {
        slot: [_unpreset(s) for s in value]
        if isinstance(value, list)
        else _unpreset(value)
        for slot, value in manifest["settings"]["resolved_sources"].items()
        if value is not None
    }
    config["sources"] = sources
    sources["osm"]["params"] = _from_file(sources["osm"]["params"], files.needed("osm"))
    sources["population"]["params"] = _population(
        sources["population"]["params"], files
    )
    sources["gtfs"] = _timetables(sources.get("gtfs", []), files)
    config["region"] = _region(config["region"], files)
    if (config.get("custom_areas") or {}).get("path"):
        config["custom_areas"] = _custom_areas(config["custom_areas"], files)
    (kept / KEPT_NAME).write_text(json.dumps(_layer_facts(files.inputs)))
    return config


def _unpreset(source: dict[str, Any]) -> dict[str, Any]:
    return {**source, "preset": None}


def _from_file(params: dict[str, Any], path: Path) -> dict[str, Any]:
    return {k: v for k, v in params.items() if k != "fetch"} | {
        "source_path": str(path)
    }


def _population(params: dict[str, Any], files: _Kept) -> dict[str, Any]:
    fetched = "source_path" not in params
    params = _from_file(params, files.needed("raster_grid"))
    if fetched:
        # What the download turned out to be, and how a download is read.
        pin = (files.inputs["raster_grid"]["sources"] or {}).get("", {})
        if dataset_id := pin.get("metadata", {}).get("dataset_id"):
            params["dataset_id"] = dataset_id
        params["validate_as_cog"] = False
    return params


def _timetables(entries: list[dict[str, Any]], files: _Kept) -> list[dict[str, Any]]:
    """Each timetable by its own file. One listed twice was read once."""
    pins = (files.inputs.get("gtfs") or {}).get("sources") or {}
    found: dict[str, dict[str, Any]] = {}
    uploads = 0
    for entry in entries:
        params = entry["params"]
        if params.get("source_path"):
            part = f"upload:{uploads}"
            uploads += 1
        else:
            part = feed_source(params["fetch"]).part
        path = files.downloads.get("gtfs", {}).get(
            pins.get(part, {}).get("content_sha256")
        )
        if path is None:
            raise SnapshotUnusableError("The snapshot lacks one of its timetables.")
        found.setdefault(part, {**entry, "params": _from_file(params, path)})
    return list(found.values())


def _region(region: dict[str, Any], files: _Kept) -> dict[str, Any]:
    if region["kind"] == "file" and (path := files.one("region")):
        return {**region, "path": str(path)}
    if region["kind"] not in ("file", "place"):
        return region
    from shapely.geometry import mapping

    results = {path.name: path for path in (files.folder / "results").iterdir()}
    return {
        "kind": "geojson",
        "geojson": mapping(study_area(results)),
        "buffer_m": region["buffer_m"],
    }


def study_area(results: Mapping[str, Path]) -> Any:
    """The study area of a run, from its result files by name."""
    import geopandas as gpd
    import pyarrow.parquet as pq

    scope = pq.read_table(results["scope.parquet"]).to_pylist()
    ids = [row["feature_id"] for row in scope if row["type_slug"] == "region"]
    layer = gpd.read_parquet(results["region.parquet"])
    (city,) = layer.geometry[layer["id"].isin(ids)]
    return city


def _custom_areas(areas: dict[str, Any], files: _Kept) -> dict[str, Any]:
    if path := files.one("custom_areas"):
        return {**areas, "path": str(path)}
    from shapely.geometry import mapping

    layer = files.layer("custom_area")
    path = files.folder / "custom_areas.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": name},
                        "geometry": mapping(geometry),
                    }
                    for name, geometry in zip(
                        layer["name"], layer.geometry, strict=True
                    )
                ],
            }
        )
    )
    return {
        **areas,
        "path": str(path),
        "name_column": "name",
        "layer": None,
        "where": None,
        "source_crs": "EPSG:4326",
    }


def _layer_facts(inputs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What the loaders of the kept layers cannot read in the files. A layer carried
    over from an earlier run was not made for these results."""
    facts: dict[str, dict[str, Any]] = {}
    fresh = {role: e["details"] for role, e in inputs.items() if not e["carried_over"]}
    if "gtfs" in inputs:
        revision = inputs["gtfs"].get("parameters", {}).get("service_revision")
        if revision is not None:
            facts["gtfs"] = {"service_revision": revision}
    if ndvi := fresh.get("ndvi_year"):
        year = int(ndvi["year"])
        facts["ndvi_year"] = {
            "period": [f"{year}-01-01", f"{year + 1}-01-01"],
            "method": ndvi["method"],
            "scenes_found": ndvi["scenes_found"],
        }
    if heat := fresh.get("urban_heat"):
        facts["urban_heat"] = {"hot_season": heat["hot_season"]}
    return facts


# ---- The run ---------------------------------------------------------------

#: A hidden project this old without a run was left by a crash: its files are put in
#: place, and its run is created, in seconds.
_ABANDONED_AFTER = timedelta(minutes=10)


class LibraryChange(BaseModel):
    """A library the snapshot was computed with in another version."""

    model_config = ConfigDict(extra="forbid")

    name: str
    before: str | None
    now: str | None


class RerunState(BaseModel):
    """A snapshot's re-run: the one under way, else the latest."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["running", "succeeded", "failed"]
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    code_versions: list[str] = []
    """The software versions that computed the results this time."""
    libraries: list[LibraryChange] = []
    indicators: list[IndicatorVerdict] = []


def rerun_state(
    plane: SqliteControlPlane, project_id: ProjectId, snapshot_id: UUID, artifacts: Path
) -> RerunState | None:
    """The snapshot's re-run; ``None`` when it was never run again."""
    if rerun := _under_way(plane, project_id, snapshot_id):
        return RerunState(status="running", started_at=rerun.project.created_at)
    record = read_rerun(artifacts, snapshot_id)
    return None if record is None else RerunState.model_validate(record["state"])


def _under_way(
    plane: SqliteControlPlane, project_id: ProjectId, snapshot_id: UUID
) -> SnapshotRerun | None:
    return next(
        (
            rerun
            for rerun in plane.project_config.list_reruns()
            if rerun.source_id == project_id
            and rerun.snapshot_id == str(snapshot_id)
            and rerun.comparison is None
        ),
        None,
    )


def abandoned(rerun: SnapshotRerun) -> bool:
    """Whether a hidden project without a run will never get one."""
    return datetime.now(UTC) - rerun.project.created_at > _ABANDONED_AFTER


def latest_workflow(plane: SqliteControlPlane, rerun: SnapshotRerun) -> Any:
    return plane.workflow.get_latest_workflow(str(rerun.project.id), "")


@dataclass(frozen=True)
class SnapshotReruns:
    """Starts re-runs, stops them, and settles those that ended.

    A re-run is an ordinary project that no list shows, so everything that runs,
    queues, recovers and deletes projects does so for it too. What is left is to
    store its results and ask for its deletion: :meth:`settle`, called over and over,
    which finds its work in the database and so survives a restart."""

    plane: SqliteControlPlane
    deletions: ProjectDeletionService
    artifacts_dir: Callable[[ProjectId], Path]
    open_project_backend: Callable[[ProjectId], Any]
    #: ``ghsci.api.workflow_service``'s, given all but what to run or stop.
    create_run: Callable[[WorkflowRequest], Any]
    cancel_run: Callable[[str], bool]

    def start(self, project_id: ProjectId, snapshot_id: UUID, *, by: str) -> None:
        """Run the snapshot again, in the background.

        Raises :class:`SnapshotUnusableError` when its files or settings cannot be
        run, and ``ProjectInUseError`` while one of the project's snapshots is."""
        manifest = read_manifest(self.artifacts_dir(project_id), snapshot_id)
        self.launch(
            project_id,
            manifest,
            lambda kept: kept_settings(
                manifest, blobs=self.blobs(project_id), kept=kept
            ),
            by=by,
        )

    def blobs(self, project_id: ProjectId) -> Path:
        """The kept files of the project's snapshots, by hash."""
        return snapshots_dir(self.artifacts_dir(project_id)) / "sha256"

    def launch(
        self,
        project_id: ProjectId,
        manifest: dict[str, Any],
        settings: Callable[[Path], dict[str, Any]],
        *,
        by: str,
        comparison: str | None = None,
    ) -> None:
        """Run the snapshot ``manifest`` in a hidden project of its own, with the
        ``settings`` made for the folder its files are put in."""
        owner = self.plane.project_config.get_project(project_id).owner_id
        hidden = ProjectId(new_row_id())
        name = manifest["settings"]["config"]["name"]
        codename = f"rerun-{hidden.hex}"
        self.plane.project_config.create_rerun(
            hidden,
            name=name,
            codename=codename,
            config=manifest["settings"]["config"],
            owner_id=owner,
            source_id=project_id,
            snapshot_id=manifest["id"],
            comparison=comparison,
        )
        try:
            config = settings(self.artifacts_dir(hidden) / KEPT_DIR)
            config["codename"] = codename
            try:
                stored_project_config(config)
            except ValidationError as exc:
                # Not the error's own text: it quotes values, paths among them.
                wrong = "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
                )
                raise SnapshotUnusableError(
                    f"This version cannot read the snapshot's settings ({wrong})."
                ) from exc
            self.plane.project_config.save_draft(
                hidden, name=name, codename=codename, config=config
            )
            self.create_run(
                WorkflowRequest(
                    project_id=str(hidden),
                    scope="required",
                    target_phase="indicator_computation",
                    created_by=by,
                )
            )
        except BaseException:
            self.deletions.request_deletion(str(hidden))
            raise

    def stop(self, project_id: ProjectId, snapshot_id: UUID) -> None:
        """Stop the snapshot's re-run and forget it."""
        rerun = _under_way(self.plane, project_id, snapshot_id)
        if rerun is None:
            raise NotFoundError(
                "this snapshot is not being run again",
                context={"snapshot_id": str(snapshot_id)},
            )
        self.drop(rerun)

    def drop(self, rerun: SnapshotRerun) -> None:
        if workflow := latest_workflow(self.plane, rerun):
            self.cancel_run(workflow.id)
        # Waits for the run to stop, and is out of every list at once.
        self.deletions.request_deletion(str(rerun.project.id))

    def settle(self) -> None:
        """Store the results of each re-run that ended, then have its project
        deleted. Also drop those whose snapshot is gone, or that never started."""
        for rerun in self.plane.project_config.list_reruns():
            if rerun.comparison is not None:
                continue  # settled with the other run of its comparison
            try:
                self._settle(rerun)
            except (ProjectDbUnavailableError, ProjectInUseError):
                continue  # its worker is still letting go of the database
            except Exception:  # one must not keep the others waiting
                _log.exception("settling the re-run %s failed", rerun.project.id)

    def _settle(self, rerun: SnapshotRerun) -> None:
        snapshot_id = UUID(rerun.snapshot_id)
        source = self.artifacts_dir(rerun.source_id)
        try:
            self.plane.project_config.get_project(rerun.source_id)
            manifest = read_manifest(source, snapshot_id)
        except (NotFoundError, UnknownProjectError):
            self.drop(rerun)
            return
        workflow = latest_workflow(self.plane, rerun)
        if workflow is None:
            if abandoned(rerun):
                self.drop(rerun)
            return
        if workflow.status not in TERMINAL_WORKFLOW_STATUSES:
            return
        if workflow.status != "cancelled":
            state, plan = self._outcome(rerun, workflow, manifest)
            record = {
                "version": RERUN_VERSION,
                "state": state.model_dump(mode="json"),
                **plan.description,
            }
            save_rerun(source, snapshot_id, record, plan)
        self.drop(rerun)

    def results(self, rerun: SnapshotRerun) -> SnapshotPlan:
        """The result files of a run that succeeded, and what they were made from."""
        hidden = rerun.project.id
        plan = plan_snapshot(
            self.plane,
            self.open_project_backend(hidden),
            project_id=hidden,
            artifacts=self.artifacts_dir(hidden),
        )
        plan.wanted = [w for w in plan.wanted if w.path.startswith("results/")]
        return plan

    def _outcome(
        self, rerun: SnapshotRerun, workflow: Any, manifest: dict[str, Any]
    ) -> tuple[RerunState, SnapshotPlan]:
        state = RerunState(
            status="failed",
            started_at=rerun.project.created_at,
            finished_at=workflow.completed_at,
            error=workflow.error,
        )
        nothing = SnapshotPlan({}, [])
        if workflow.status != "succeeded":
            return state, nothing
        try:
            plan = self.results(rerun)
            verdicts = compare_results(
                saved_results(manifest, self.blobs(rerun.source_id)), fresh(plan)
            )
        except (ProjectDbUnavailableError, ProjectInUseError):
            raise
        except Exception as exc:  # said, or it would be tried again for ever
            _log.exception("comparing the re-run %s failed", rerun.project.id)
            return state.model_copy(update={"error": redact_secrets(str(exc))}), nothing
        before = manifest["provenance"]["indicator_computation"]
        now = plan.description["provenance"]["indicator_computation"]
        return RerunState(
            status="succeeded",
            started_at=state.started_at,
            finished_at=state.finished_at,
            code_versions=code_versions(plan.description),
            libraries=_library_changes(before, now),
            indicators=verdicts,
        ), plan


def saved_results(manifest: dict[str, Any], blobs: Path) -> dict[str, Path]:
    """The result files a snapshot holds, by name."""
    return {
        file["path"].removeprefix("results/"): blobs / file["sha256"]
        for file in manifest["files"]
        if file["path"].startswith("results/")
    }


def fresh(plan: SnapshotPlan) -> dict[str, Path]:
    """The result files of a run, by name."""
    return {w.path.removeprefix("results/"): w.found[0] for w in plan.wanted}


def code_versions(description: dict[str, Any]) -> list[str]:
    """The software versions that computed the results a manifest describes."""
    computed = description["provenance"]["indicator_computation"]["results"]
    return sorted({row["code_version"] for row in computed.values()})


def _library_changes(
    before: dict[str, Any], now: dict[str, Any]
) -> list[LibraryChange]:
    def versions(record: dict[str, Any]) -> dict[str, str]:
        found: dict[str, set[str]] = defaultdict(set)
        for software in record["software"].values():
            for name, version in software.items():
                found[name].add(str(version))
        return {name: ", ".join(sorted(some)) for name, some in found.items()}

    old, new = versions(before), versions(now)
    return [
        LibraryChange(name=name, before=old.get(name), now=new.get(name))
        for name in sorted(old.keys() | new.keys())
        if old.get(name) != new.get(name)
    ]


__all__ = [
    "RerunState",
    "SnapshotReruns",
    "kept_settings",
    "rerun_state",
]
