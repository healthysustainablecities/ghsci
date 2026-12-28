"""Comparing two saved snapshots of a city (ADR 0034).

The older one is run again on the terms of the newer (``snapshot_change``), in a hidden
project as a re-run is (``snapshot_rerun``). The newer one is run too when what it holds
was computed by other software or over another area. Both are read-only.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from multiprocessing import get_context
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci.api.city_snapshots import read_comparison, read_manifest, save_comparison
from ghsci.api.errors import SnapshotUnusableError
from ghsci.api.snapshot_change import (
    ChangeFigure,
    SharedPopulation,
    SharedTerms,
    broken_indicators,
    city_values,
    comparison_figures,
    shared_population,
    shared_region,
    shared_terms,
)
from ghsci.api.snapshot_osm import OsmLayerChange, osm_changes
from ghsci.api.snapshot_rerun import (
    SnapshotReruns,
    abandoned,
    code_versions,
    fresh,
    kept_settings,
    latest_workflow,
    saved_results,
    study_area,
)
from ghsci.code_version import code_version
from ghsci.loaders.builtins.kept_layers import KEPT_NAME
from ghsci.redaction import redact_secrets
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import stored_project_config
from ghsci.storage.errors import NotFoundError, ProjectDbUnavailableError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    SnapshotRerun,
    UnknownProjectError,
)
from ghsci.storage.interfaces.workflow import TERMINAL_WORKFLOW_STATUSES

_log = logging.getLogger("ghsci.snapshot_comparison")

COMPARISON_VERSION = 1


class CityComparison(BaseModel):
    """Two snapshots compared: under way, else the latest outcome."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["running", "succeeded", "failed"]
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    code_versions: list[str] = []
    """The software versions both sides were computed with."""
    terms: SharedTerms | None = None
    figures: list[ChangeFigure] = []
    osm: list[OsmLayerChange] | None = None
    """What OpenStreetMap has at each date of the things the indicators read, in the
    area compared. Empty when both snapshots hold the same extract."""


@dataclass(frozen=True)
class _Pair:
    """Two snapshots, and what they are put on to be compared."""

    older: dict[str, Any]
    newer: dict[str, Any]
    blobs: Path
    region: Any
    area_pct: float
    buffer_m: float
    population: SharedPopulation

    @classmethod
    def of(cls, older: dict[str, Any], newer: dict[str, Any], blobs: Path) -> _Pair:
        areas = [study_area(saved_results(m, blobs)) for m in (older, newer)]
        region, area_pct = shared_region(*areas)
        if region is None:
            raise SnapshotUnusableError(
                "The study areas of the two snapshots do not overlap."
            )
        buffers = [
            m["settings"]["config"]["region"]["buffer_m"] for m in (older, newer)
        ]
        return cls(
            older=older,
            newer=newer,
            blobs=blobs,
            region=region,
            area_pct=area_pct,
            # Neither has streets beyond its own.
            buffer_m=min(buffers),
            population=shared_population(older, newer),
        )

    @property
    def same_region(self) -> bool:
        """Whether the newer snapshot is of the area compared."""
        area = study_area(saved_results(self.newer, self.blobs))
        whole, _ = shared_region(area, self.region)
        return (
            whole is area
            and self.buffer_m
            == (self.newer["settings"]["config"]["region"]["buffer_m"])
        )

    def newer_needed(self, version: list[str]) -> bool:
        """Whether the newer snapshot must be run again to compare it with what
        the software ``version`` computes."""
        return code_versions(self.newer) != version or not self.same_region

    def terms(self, *, newer_recomputed: bool) -> SharedTerms:
        return shared_terms(
            self.older,
            self.newer,
            population=self.population,
            area_pct=self.area_pct,
            same_region=self.same_region,
            newer_recomputed=newer_recomputed,
        )

    def osm(self, config: ProjectConfig) -> list[OsmLayerChange]:
        """What changed between the two extracts, as ``config`` reads them."""
        then, now = (
            next(f["sha256"] for f in m["files"] if f["path"].startswith("inputs/osm/"))
            for m in (self.older, self.newer)
        )
        if then == now:
            return []
        # In a process of its own: London takes minutes and 2 GB, and this one
        # answers every page.
        with ProcessPoolExecutor(1, mp_context=get_context("spawn")) as apart:
            return apart.submit(
                osm_changes,
                self.blobs / then,
                self.blobs / now,
                area=self.region,
                config=config,
            ).result()

    def _on_shared_area(self, config: dict[str, Any]) -> dict[str, Any]:
        from shapely.geometry import mapping

        return {
            **config,
            "region": {
                "kind": "geojson",
                "geojson": mapping(self.region),
                "buffer_m": self.buffer_m,
            },
        }

    def newer_settings(self, kept: Path) -> dict[str, Any]:
        """The newer snapshot's own, on the shared area."""
        config = kept_settings(self.newer, blobs=self.blobs, kept=kept)
        if not self.same_region:
            _without(kept, "urban_heat")  # its layers are on the grid of its area
        return self._on_shared_area(config)

    def older_settings(self, kept: Path) -> dict[str, Any]:
        """The newer snapshot's settings, reading the older one's data."""
        data = kept_settings(self.older, blobs=self.blobs, kept=kept)
        config = kept_settings(self.newer, blobs=self.blobs, kept=kept / "newer")
        config["sources"] = data["sources"]
        config["target_year"] = data["target_year"]
        for section in ("green_space", "urban_heat"):
            year = (data.get(section) or {}).get("year")
            config[section] = {**(config.get(section) or {}), "year": year}
        if self.population.fetch is not None:
            source = self.newer["settings"]["resolved_sources"]["population"]
            config["sources"]["population"] = {
                **source,
                "preset": None,
                "params": {**source["params"], "fetch": self.population.fetch},
            }
        broken = self.terms(newer_recomputed=False).broken
        if "vegetation" in broken:
            _without(kept, "ndvi_year")
        if "heat" in broken:
            _without(kept, "urban_heat")
        return self._on_shared_area(config)


def _without(kept: Path, role: str) -> None:
    """Take a satellite layer out of the kept files: the run does without it."""
    facts = json.loads((kept / KEPT_NAME).read_text())
    facts.pop(role, None)
    (kept / KEPT_NAME).write_text(json.dumps(facts))


@dataclass(frozen=True)
class SnapshotComparisons:
    """Starts comparisons, stops them, and settles those whose runs ended."""

    reruns: SnapshotReruns

    def _artifacts(self, project_id: ProjectId) -> Path:
        return self.reruns.artifacts_dir(project_id)

    def _runs(self, project_id: ProjectId, name: str) -> list[SnapshotRerun]:
        return [
            rerun
            for rerun in self.reruns.plane.project_config.list_reruns()
            if rerun.source_id == project_id and rerun.comparison == name
        ]

    def state(
        self, project_id: ProjectId, older_id: UUID, newer_id: UUID
    ) -> CityComparison | None:
        """The comparison of the two; ``None`` when they were never compared."""
        artifacts = self._artifacts(project_id)
        for snapshot_id in (older_id, newer_id):
            read_manifest(artifacts, snapshot_id)  # 404
        if runs := self._runs(project_id, _name(older_id, newer_id)):
            return CityComparison(
                status="running", started_at=runs[0].project.created_at
            )
        record = read_comparison(artifacts, (older_id, newer_id))
        return (
            None if record is None else CityComparison.model_validate(record["state"])
        )

    def start(
        self, project_id: ProjectId, older_id: UUID, newer_id: UUID, *, by: str
    ) -> None:
        """Compare the two, in the background.

        Raises :class:`SnapshotUnusableError` when they cannot be, and
        ``ProjectInUseError`` while a snapshot of the project is run again."""
        if older_id == newer_id:
            raise SnapshotUnusableError("A snapshot cannot be compared with itself.")
        artifacts = self._artifacts(project_id)
        pair = _Pair.of(
            read_manifest(artifacts, older_id),
            read_manifest(artifacts, newer_id),
            self.reruns.blobs(project_id),
        )
        name = _name(older_id, newer_id)
        self.reruns.launch(
            project_id, pair.older, pair.older_settings, by=by, comparison=name
        )
        if not pair.newer_needed([code_version()]):
            return
        try:
            self.reruns.launch(
                project_id, pair.newer, pair.newer_settings, by=by, comparison=name
            )
        except BaseException:
            self._drop(self._runs(project_id, name))
            raise

    def stop(self, project_id: ProjectId, older_id: UUID, newer_id: UUID) -> None:
        """Stop the comparison and forget it."""
        runs = self._runs(project_id, _name(older_id, newer_id))
        if not runs:
            raise NotFoundError(
                "these snapshots are not being compared",
                context={"older_id": str(older_id), "newer_id": str(newer_id)},
            )
        self._drop(runs)

    def _drop(self, runs: list[SnapshotRerun]) -> None:
        for run in runs:
            self.reruns.drop(run)

    def settle(self) -> None:
        """Store the outcome of each comparison whose runs ended, then have their
        projects deleted. Also drop those whose snapshots are gone."""
        groups: dict[tuple[ProjectId, str], list[SnapshotRerun]] = defaultdict(list)
        for rerun in self.reruns.plane.project_config.list_reruns():
            if rerun.comparison is not None:
                groups[rerun.source_id, rerun.comparison].append(rerun)
        for (project_id, name), runs in groups.items():
            try:
                self._settle(project_id, name, runs)
            except (ProjectDbUnavailableError, ProjectInUseError):
                continue  # a worker is still letting go of its database
            except Exception:  # one must not keep the others waiting
                _log.exception("settling the comparison %s failed", name)

    def _settle(
        self, project_id: ProjectId, name: str, runs: list[SnapshotRerun]
    ) -> None:
        plane, artifacts = self.reruns.plane, self._artifacts(project_id)
        older_id, newer_id = (UUID(part) for part in name.split("_"))
        try:
            plane.project_config.get_project(project_id)
            older, newer = (read_manifest(artifacts, i) for i in (older_id, newer_id))
        except (NotFoundError, UnknownProjectError):
            self._drop(runs)
            return
        workflows = [latest_workflow(plane, run) for run in runs]
        if None in workflows:
            if any(
                workflow is None and abandoned(run)
                for run, workflow in zip(runs, workflows, strict=True)
            ):
                self._drop(runs)
            return
        failed = next((w for w in workflows if w.status == "failed"), None)
        if any(w.status == "cancelled" for w in workflows):
            self._drop(runs)
            return
        if failed is None and any(
            w.status not in TERMINAL_WORKFLOW_STATUSES for w in workflows
        ):
            return
        started = min(run.project.created_at for run in runs)
        wanted: list[Any] = []
        if failed is not None:
            state = _failed(started, failed.error)
        else:
            try:
                state, wanted = self._outcome(started, older, newer, runs)
            except (ProjectDbUnavailableError, ProjectInUseError):
                raise
            except Exception as exc:  # said, or it would be tried again for ever
                _log.exception("comparing %s failed", name)
                state = _failed(started, redact_secrets(str(exc)))
        record = {
            "version": COMPARISON_VERSION,
            "state": state.model_dump(mode="json"),
        }
        save_comparison(artifacts, (older_id, newer_id), record, wanted)
        self._drop(runs)

    def _outcome(
        self,
        started: datetime,
        older: dict[str, Any],
        newer: dict[str, Any],
        runs: list[SnapshotRerun],
    ) -> tuple[CityComparison, list[Any]]:
        pair = _Pair.of(older, newer, self.reruns.blobs(runs[0].source_id))
        plans = {run.snapshot_id: self.reruns.results(run) for run in runs}
        then, now = plans.get(older["id"]), plans.get(newer["id"])
        versions = {tuple(code_versions(plan.description)) for plan in plans.values()}
        if then is None or len(versions) != 1:
            return _failed(started, _UPDATED), []
        (version,) = versions
        if now is None and pair.newer_needed(list(version)):
            return _failed(started, _UPDATED), []
        published = tuple(
            city_values(saved_results(m, pair.blobs)) for m in (older, newer)
        )
        terms = pair.terms(newer_recomputed=now is not None)
        # The settings both sides followed.
        config = stored_project_config(
            self.reruns.plane.project_config.get_draft(
                next(r.project.id for r in runs if r.snapshot_id == older["id"])
            )
        )
        figures = comparison_figures(
            published=(published[0], published[1]),
            shared=(
                city_values(fresh(then)),
                published[1] if now is None else city_values(fresh(now)),
            ),
            broken=broken_indicators(config, terms.broken),
        )
        wanted = []
        for side, plan in (("older", then), ("newer", now)):
            for one in plan.wanted if plan else []:
                one.path = f"{side}/{one.path}"
                wanted.append(one)
        return CityComparison(
            status="succeeded",
            started_at=started,
            finished_at=datetime.now(UTC),
            code_versions=list(version),
            terms=terms,
            figures=figures,
            osm=pair.osm(config),
        ), wanted


_UPDATED = "The software was updated while the snapshots were compared. Compare again."


def _failed(started: datetime, error: str | None) -> CityComparison:
    return CityComparison(
        status="failed",
        started_at=started,
        finished_at=datetime.now(UTC),
        error=error,
    )


def _name(older_id: UUID, newer_id: UUID) -> str:
    return f"{older_id}_{newer_id}"


__all__ = ["CityComparison", "SnapshotComparisons"]
