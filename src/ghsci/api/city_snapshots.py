"""Saved snapshots of a city: a run's results, its record and its input files.

A project moves on: its next run replaces the results, an update check moves its
pins, and cleaning up removes files nothing current names. A snapshot is a copy that
none of that reaches (ADR 0031).

One folder per project, ``<data_dir>/artifacts/city_snapshots/<project>/``, beside the
project's own files and not among them, so that nothing that tidies those comes here::

    sha256/<hash>               every kept file once, under the hash of its bytes
    <snapshot id>.json          what the snapshot holds, by those hashes
    reruns/<snapshot id>.json   its latest re-run (ADR 0033), if it was run again
    comparisons/<older id>_<newer id>.json   the latest comparison (ADR 0034), if any

The JSON file is the snapshot, and is written last. It says everything itself, so a
folder restored from a backup needs no database to be read. Files are hard links
where the disk allows, so a new snapshot takes little space until the project's own
copies are gone.

Saving is all or nothing. A snapshot that lacks an input cannot be run again, and
that would be found out years later, when nothing can be done about it.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci._hashing import sha256_file
from ghsci.api.errors import SnapshotInputsMissingError, SnapshotNotReadyError
from ghsci.bundled_data import resolve_source_locator
from ghsci.catalog.vintages import SHAPE_ROLES, InputVintage, input_vintages
from ghsci.spatial._publish import durable_link, staged_file
from ghsci.spatial.grid_file import layer_file
from ghsci.spatial.snapshots import (
    MANIFEST_NAME,
    RESULTS_NAME,
    _results_identity,
    published_result_sets,
    snapshots_root,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, FileAssetId, ProjectId, new_row_id
from ghsci.uploads import iter_config_paths
from ghsci.workflow.publication import current_publication

CITY_SNAPSHOT_VERSION = 1


def snapshots_dir(artifacts: Path) -> Path:
    """The folder of the saved snapshots of the project whose files are in
    ``artifacts``."""
    return artifacts.with_name("city_snapshots") / artifacts.name


#: The inputs whose download is kept. The others are worked out from these, or read
#: satellite scenes and worldwide files, of which the finished layer is kept.
_SOURCE_ROLES = frozenset({"osm", "raster_grid", "gtfs"})

#: Built from the OpenStreetMap extract, so its files may be gone.
_REBUILT_ROLES = frozenset({"network"})


class CitySnapshot(BaseModel):
    """One saved snapshot, as lists show it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    saved_at: datetime
    results_at: datetime
    """When the results it holds were published."""
    size_bytes: int
    """The size of its files, some of which other snapshots may share."""


class SnapshotFile(BaseModel):
    """One file of a snapshot."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    size_bytes: int


class CitySnapshotContents(CitySnapshot):
    """A saved snapshot, and what its results were made from."""

    target_year: int
    code_versions: list[str]
    """The software versions that computed the results."""
    inputs: list[InputVintage]
    files: list[SnapshotFile]
    not_kept: list[str]
    """Files the results do not need, which were gone when it was saved."""


@dataclass
class _Wanted:
    """One file to keep. ``sha256`` is ``None`` where only the file itself can say."""

    path: str
    title: str
    sha256: str | None = None
    found: list[Path] = field(default_factory=list)
    required: bool = True


@dataclass
class SnapshotPlan:
    """What a snapshot will hold, read from the databases; no file is touched yet."""

    description: dict[str, Any]
    wanted: list[_Wanted]


def _paths_in(value: Any) -> Iterator[Path]:
    """Every absolute path of a file that is there, in ``value`` at any depth."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _paths_in(item)
    elif isinstance(value, str) and value.startswith("/") and len(value) < 4096:
        path = Path(value)
        if path.is_file():
            yield path


def _uploads(*configs: Any) -> list[Path]:
    """The files the settings name. A run reads a copy of an upload and removes it."""
    found: list[Path] = []
    for _, _, value in (named for c in configs for named in iter_config_paths(c)):
        try:
            path = Path(str(resolve_source_locator(value)))
        except ValueError:  # an example file this version no longer ships
            continue
        if path.is_file() and path not in found:
            found.append(path)
    return found


def _input_files(
    record: dict[str, Any],
    *,
    layer: Callable[[str], Path | None],
    payloads: Callable[[str], list[Path]],
    artifact_paths: Callable[[str], dict[str, Path]],
) -> list[_Wanted]:
    """The input files of a data preparation, by its provenance ``record``."""
    wanted: list[_Wanted] = []
    for entry in record["inputs"]:
        role = entry["role"]
        title = entry["dataset"].get("title") or role
        named = {
            file["sha256"]: file["name"] for file in entry["files"] if file["sha256"]
        }
        if role in _SOURCE_ROLES:
            for source in (entry["sources"] or {}).values():
                if sha256 := source.get("content_sha256"):
                    uri = str(source.get("source_uri") or "")
                    named.setdefault(sha256, uri.rsplit("/", 1)[-1] or role)
            standardized = (entry["standardized_asset"] or {}).get("metadata_json", {})
            prepared = standardized.get("prepared_osm")
            if prepared and (path := Path(prepared["path"])).is_file():
                # The city, cut out of the extract: smaller, and all the run read of it.
                named = {prepared["content_sha256"]: path.name}
            if not named:
                wanted.append(_Wanted(f"inputs/{role}", title))
        paths = list(_paths_in(entry))
        for sha256, name in named.items():
            wanted.append(
                _Wanted(
                    f"inputs/{role}/{sha256[:8]}-{name}",
                    f"{title} ({name})",
                    sha256,
                    [*paths, *payloads(sha256)],
                    # The shapes it gave are in the results, so the file may be gone.
                    required=role not in SHAPE_ROLES,
                )
            )
        # A layer carried over from an earlier run is kept where it can be: it may be
        # of a grid that is gone, and then the indicators did not read it either.
        fresh = not entry["carried_over"]
        stored = artifact_paths(entry["ingestion_run_id"]) if entry["artifacts"] else {}
        for artifact in entry["artifacts"]:
            name = artifact["name"]
            wanted.append(
                _Wanted(
                    f"inputs/{role}/{name}",
                    f"{title} ({name})",
                    artifact["sha256"],
                    [stored[name]] if name in stored else [],
                    required=fresh and role not in _REBUILT_ROLES,
                )
            )
        for key, digest in entry["stored"].items():
            # Without a digest the layer has no value anywhere, and no file.
            if digest and key.startswith("grid_layer:"):
                name = key.removeprefix("grid_layer:")
                file = layer(digest)
                wanted.append(
                    _Wanted(
                        f"inputs/{role}/{name}.tif",
                        f"{title} ({name})",
                        found=[file] if file else [],
                        required=fresh,
                    )
                )
    return wanted


def plan_snapshot(
    plane: Any, project: Any, *, project_id: ProjectId, artifacts: Path
) -> SnapshotPlan:
    """What a snapshot of the results on show holds.

    Raises :class:`SnapshotNotReadyError` for missing results, stale inputs or
    missing provenance from either phase."""
    pid = str(project_id)
    results, data = (
        current_publication(plane.phase_output, plane.workflow, pid, key)
        for key in ("indicator_computation", "data_preparation")
    )
    if results is None or data is None:
        raise SnapshotNotReadyError()
    if data.output.id not in results.output.upstream_output_ids_json:
        raise SnapshotNotReadyError()
    # A run can publish without provenance, but a saved city needs both records.
    computed = (results.output.artifact_manifest_json or {}).get("provenance")
    prepared = (data.output.artifact_manifest_json or {}).get("provenance")
    if (
        not isinstance(computed, dict)
        or not isinstance(computed.get("results"), dict)
        or not isinstance(prepared, dict)
        or not isinstance(prepared.get("inputs"), list)
    ):
        raise SnapshotNotReadyError()

    results_dir = snapshots_root(artifacts) / data.output.phase_run_id
    try:
        manifest = json.loads((results_dir / MANIFEST_NAME).read_text())
    except (OSError, ValueError):
        raise SnapshotNotReadyError() from None
    files = {
        name: entry
        for name, entry in manifest["files"].items()
        if "missing_reason" not in entry
    }
    published = published_result_sets(project)
    if (
        files.get(RESULTS_NAME, {}).get("identity") != _results_identity(published)
        or not {entry["result_set_id"] for entry in computed["results"].values()}
        <= {str(row.id) for row in published}
        or any(entry.get("missing_layers") for entry in files.values())
    ):
        raise SnapshotNotReadyError()

    def artifact_paths(ingestion_run_id: str) -> dict[str, Path]:
        proof = project.loader_manifest.get_manifest(ingestion_run_id)
        return {
            member.member_name: artifact.root_path / member.member_name
            for artifact in (proof.required_artifacts if proof else [])
            for member in artifact.members
        }

    grid = project.grid_layers.grid()

    def layer(digest: str) -> Path | None:
        """The layer's file, if it is whole. The digest names the values, not the
        file's bytes, so the file is opened."""
        if grid is None or project.grid_layers.problem(digest, grid.grid_digest):
            return None
        return layer_file(artifacts / "grid", digest)

    settings = plane.project_config.get_snapshot(
        ConfigSnapshotId(UUID(results.workflow.config_snapshot_id))
    )
    config = json.loads(settings.config_json)
    downloads: dict[str, list[Path]] = {}
    for artifact in plane.cache_catalog.list_retained_artifacts():
        for member in artifact.members:
            downloads.setdefault(member.content_sha256, []).append(
                Path(artifact.landing_path) / member.member_name
            )
    uploads = _uploads(config, plane.project_config.get_draft(project_id))
    wanted = [
        *(
            _Wanted(f"results/{name}", name, entry["sha256"], [results_dir / name])
            for name, entry in files.items()
        ),
        *_reports(project, results.output.id),
        *_input_files(
            prepared,
            layer=layer,
            payloads=lambda sha256: [*downloads.get(sha256, []), *uploads],
            artifact_paths=artifact_paths,
        ),
    ]
    return SnapshotPlan(
        description={
            "version": CITY_SNAPSHOT_VERSION,
            "project": {"id": pid, "name": config.get("name")},
            "results_at": results.output.created_at.isoformat(),
            "settings": {
                "config_snapshot_id": str(settings.id),
                "config_hash": settings.config_hash,
                "config": config,
                "resolved_sources": json.loads(settings.resolved_sources_json),
            },
            "results": manifest,
            "provenance": {
                "indicator_computation": computed,
                "data_preparation": prepared,
            },
        },
        wanted=wanted,
    )


def _reports(project: Any, output_id: str) -> Iterator[_Wanted]:
    """The PDFs made from the results ``output_id``, where they still exist."""
    for run in project.report_run.list_runs(status="succeeded"):
        made_from = run.sources_json.get("results") or {}
        if made_from.get("phase_output_id") == output_id and run.output_asset_id:
            asset = project.file_asset.get(FileAssetId(UUID(run.output_asset_id)))
            yield _Wanted(
                f"reports/{run.language}.pdf",
                f"report ({run.language})",
                found=[Path(url2pathname(urlsplit(asset.storage_uri).path))],
                required=False,
            )


# ---- The folder ------------------------------------------------------------


@contextmanager
def _locked(store: Path) -> Iterator[None]:
    """Hold the folder against another save or delete, in any process. The lock is
    on the folder itself, so there is no lock file to leave behind."""
    handle = os.open(store, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def _manifests(store: Path) -> dict[str, dict[str, Any]]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in store.glob("[0-9a-f]*.json")
    }


def _sweep(store: Path) -> None:
    """Remove the files no snapshot or re-run names. An unreadable one raises before
    anything is removed: its files would look unused."""
    named = {
        file["sha256"]
        for folder in (store, store / "reruns", store / "comparisons")
        for manifest in _manifests(folder).values()
        for file in manifest["files"]
    }
    for path in (store / "sha256").iterdir():
        if path.name not in named:
            path.unlink()


def link_or_copy(source: Path, target: Path) -> None:
    try:
        durable_link(source, target)
    except OSError:  # another disk
        with staged_file(target) as staged:
            shutil.copyfile(source, staged)


def _keep(blobs: Path, wanted: _Wanted) -> dict[str, Any] | None:
    """Put the file in the folder and describe it; ``None`` when it is not to be had.
    A kept file is hashed again however it got here: it is the last copy."""
    seen = set()
    for source in wanted.found:
        if source in seen or not source.is_file():
            continue
        seen.add(source)
        sha256 = sha256_file(source)
        if wanted.sha256 not in (None, sha256):
            continue
        kept = blobs / sha256
        if not kept.is_file() or sha256_file(kept) != sha256:
            link_or_copy(source, kept)
            if sha256_file(kept) != sha256:
                kept.unlink()
                continue
        return {
            "path": wanted.path,
            "sha256": sha256,
            "size_bytes": kept.stat().st_size,
        }
    return None


def save_snapshot(artifacts: Path, plan: SnapshotPlan, *, label: str) -> CitySnapshot:
    """Keep every file of ``plan`` and publish the snapshot.

    Raises :class:`SnapshotInputsMissingError`, naming them, when files are gone."""
    store = snapshots_dir(artifacts)
    blobs = store / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    with _locked(store):
        kept = [(wanted, _keep(blobs, wanted)) for wanted in plan.wanted]
        missing = [w.title for w, file in kept if file is None and w.required]
        if missing:
            _sweep(store)
            raise SnapshotInputsMissingError(missing)
        if not artifacts.is_dir():  # the project was deleted meanwhile
            _sweep(store)
            raise SnapshotNotReadyError()
        snapshot_id = str(new_row_id())
        manifest = {
            **plan.description,
            "id": snapshot_id,
            "label": label,
            "saved_at": datetime.now(UTC).isoformat(),
            "files": [file for _, file in kept if file is not None],
            # Named, so that nobody has to work out what is absent.
            "not_kept": [
                {"path": w.path, "sha256": w.sha256} for w, file in kept if file is None
            ],
        }
        with staged_file(store / f"{snapshot_id}.json") as staged:
            staged.write_text(
                json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8"
            )
        _sweep(store)
    return _summary(manifest)


def save_rerun(
    artifacts: Path, snapshot_id: UUID, record: dict[str, Any], plan: SnapshotPlan
) -> None:
    """Keep the outcome of a re-run beside its snapshot, with the result files of
    ``plan``, in place of the one before. Nothing when the snapshot is gone."""
    _save_beside(artifacts, "reruns", (snapshot_id,), record, plan.wanted)


def save_comparison(
    artifacts: Path,
    snapshot_ids: tuple[UUID, UUID],
    record: dict[str, Any],
    wanted: list[_Wanted],
) -> None:
    """Keep the outcome of comparing two snapshots (the older first), as
    :func:`save_rerun` keeps a re-run's."""
    _save_beside(artifacts, "comparisons", snapshot_ids, record, wanted)


def _save_beside(
    artifacts: Path,
    folder: str,
    snapshot_ids: tuple[UUID, ...],
    record: dict[str, Any],
    wanted: list[_Wanted],
) -> None:
    store = snapshots_dir(artifacts)
    try:
        with _locked(store):
            if not all(_manifest_path(artifacts, i).is_file() for i in snapshot_ids):
                return
            kept = [_keep(store / "sha256", one) for one in wanted]
            path = store / folder / f"{'_'.join(map(str, snapshot_ids))}.json"
            path.parent.mkdir(exist_ok=True)
            with staged_file(path) as staged:
                staged.write_text(
                    json.dumps(
                        {**record, "files": [file for file in kept if file]},
                        indent=1,
                        sort_keys=True,
                    ),
                    encoding="utf-8",
                )
            _sweep(store)
    except FileNotFoundError:
        if store.is_dir():
            raise


def _summary(manifest: dict[str, Any]) -> CitySnapshot:
    sizes = {file["sha256"]: file["size_bytes"] for file in manifest["files"]}
    return CitySnapshot(
        id=manifest["id"],
        label=manifest["label"],
        saved_at=manifest["saved_at"],
        results_at=manifest["results_at"],
        size_bytes=sum(sizes.values()),
    )


def list_snapshots(artifacts: Path) -> list[CitySnapshot]:
    """The project's snapshots, newest first."""
    found: Iterable[dict[str, Any]] = _manifests(snapshots_dir(artifacts)).values()
    return sorted(map(_summary, found), key=lambda s: s.saved_at, reverse=True)


def read_manifest(artifacts: Path, snapshot_id: UUID) -> dict[str, Any]:
    """All a snapshot says, for this server only: it names files by their paths."""
    # One of the files that are there: the id of a request never makes a path.
    for path in snapshots_dir(artifacts).glob("*.json"):
        if path.name == f"{snapshot_id}.json":
            try:
                manifest: dict[str, Any] = json.loads(path.read_text("utf-8"))
            except FileNotFoundError:  # deleted just now
                break
            return manifest
    raise _not_found(snapshot_id)


def read_rerun(artifacts: Path, snapshot_id: UUID) -> dict[str, Any] | None:
    """The snapshot's latest re-run; ``None`` when it was never run again."""
    return _read_beside(artifacts, "reruns", (snapshot_id,))


def read_comparison(
    artifacts: Path, snapshot_ids: tuple[UUID, UUID]
) -> dict[str, Any] | None:
    """The latest comparison of two snapshots, the older first; ``None`` when they
    were never compared."""
    return _read_beside(artifacts, "comparisons", snapshot_ids)


def _read_beside(
    artifacts: Path, folder: str, snapshot_ids: tuple[UUID, ...]
) -> dict[str, Any] | None:
    name = f"{'_'.join(map(str, snapshot_ids))}.json"
    path = snapshots_dir(artifacts) / folder / name
    try:
        record: dict[str, Any] = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return None
    return record


def read_snapshot(artifacts: Path, snapshot_id: UUID) -> CitySnapshotContents:
    """What one snapshot holds. Its record names files by paths of this server,
    so only what is picked here leaves it."""
    manifest = read_manifest(artifacts, snapshot_id)
    settings, provenance = manifest["settings"], manifest["provenance"]
    computed = provenance["indicator_computation"]["results"].values()
    return CitySnapshotContents(
        **_summary(manifest).model_dump(),
        target_year=settings["config"]["target_year"],
        code_versions=sorted({row["code_version"] for row in computed}),
        inputs=input_vintages(
            provenance["data_preparation"], settings["resolved_sources"]
        ),
        files=manifest["files"],
        not_kept=[file["path"] for file in manifest["not_kept"]],
    )


def _manifest_path(artifacts: Path, snapshot_id: UUID) -> Path:
    return snapshots_dir(artifacts) / f"{snapshot_id}.json"


def _not_found(snapshot_id: UUID) -> NotFoundError:
    return NotFoundError(
        "snapshot not found", context={"snapshot_id": str(snapshot_id)}
    )


def delete_snapshot(artifacts: Path, snapshot_id: UUID) -> None:
    """Remove one snapshot, its re-run and its comparisons, and the files no other
    one names."""
    path = _manifest_path(artifacts, snapshot_id)
    if not path.is_file():
        raise _not_found(snapshot_id)
    store = path.parent
    with _locked(store):
        path.unlink(missing_ok=True)
        (store / "reruns" / path.name).unlink(missing_ok=True)
        for compared in (store / "comparisons").glob(f"*{snapshot_id}*.json"):
            compared.unlink()
        _sweep(store)


__all__ = [
    "CITY_SNAPSHOT_VERSION",
    "CitySnapshot",
    "CitySnapshotContents",
    "SnapshotPlan",
    "delete_snapshot",
    "link_or_copy",
    "list_snapshots",
    "plan_snapshot",
    "read_manifest",
    "read_comparison",
    "read_rerun",
    "read_snapshot",
    "save_rerun",
    "save_snapshot",
    "snapshots_dir",
]
