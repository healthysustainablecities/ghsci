"""Weekly closed-beta report from the data the app already records.

Usage::

    make beta-report                        # or: python -m scripts.beta_report
    python -m scripts.beta_report --data-dir /opt/ghsci/data

Writes Markdown to stdout. There is no analytics SDK, no telemetry pipeline and
nothing phones home: every number below is read back out of the SQLite control
plane that the API writes anyway, through the same repository ports the API
uses. WAL is on, so this runs safely against a live instance.

**Scope, stated because a silent bound reads as full coverage:** workflow
throughput is reported for the *latest baseline workflow per project*, because
that is what the ``WorkflowRepository`` port exposes without widening it for a
report. Incidents are complete — every incident of every project is counted.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from ghsci.editions import load_edition_overlay
from ghsci.settings import DeploymentConfig
from ghsci.storage.interfaces.incident import IncidentRecord
from ghsci.storage.interfaces.workflow import PhaseRunRow
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.backend import SqliteControlPlane
from scripts._markdown_table import Column, markdown_table

# The baseline (non-scenario) workflow line, as written by the analysis route.
BASELINE_SCENARIO_KEY = ""

# One page of incidents per keyset step; the loop below pages to exhaustion.
_INCIDENT_PAGE = 200


def _section(rows: list[dict[str, Any]], columns: list[Column]) -> str:
    """A table, or ``_none_`` when there is nothing in it.

    The distinction is the whole point: a bare header reads as "we measured and
    found nothing", which in a beta report is a finding. ``_none_`` reads as
    "there was nothing to measure", which is not.
    """

    return markdown_table(rows, columns) if rows else "_none_\n"


def _duration_s(started: datetime | None, completed: datetime | None) -> float | None:
    if started is None or completed is None:
        return None
    return (completed - started).total_seconds()


def _quantiles(values: list[float]) -> tuple[str, str]:
    """Median and p90 as fixed-point strings. p90 of a short list is the max —
    honest for a handful of samples, and the sample count is printed beside it."""

    if not values:
        return ("—", "—")
    ordered = sorted(values)
    p90 = ordered[min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))]
    return (f"{statistics.median(ordered):.0f}", f"{p90:.0f}")


def _all_incidents(plane: SqliteControlPlane, project_id: str) -> list[IncidentRecord]:
    """Page the keyset cursor to exhaustion — a single 50-row default would
    silently truncate the one section that is meant to be complete."""

    out: list[IncidentRecord] = []
    before: tuple[Any, ...] | None = None
    while True:
        page = plane.incident.list_for_project(
            project_id, limit=_INCIDENT_PAGE, before=before
        )
        out += page
        if len(page) < _INCIDENT_PAGE:
            return out
        last = page[-1]
        # The cursor tuple must match the repository's ORDER BY exactly:
        # (occurred_at, created_at, id). They are different clocks.
        before = (last.occurred_at, last.created_at, last.id)


def _render(plane: SqliteControlPlane) -> str:
    projects = plane.project_config.list_projects()

    project_rows: list[dict[str, Any]] = []
    phase_durations: dict[str, list[float]] = defaultdict(list)
    phase_status: Counter[tuple[str, str]] = Counter()
    task_totals = [0, 0]  # [tasks, succeeded]
    builds: Counter[str] = Counter()
    incidents: list[IncidentRecord] = []

    for project in projects:
        workflow = plane.workflow.get_latest_workflow(
            str(project.id), BASELINE_SCENARIO_KEY
        )
        phases: list[PhaseRunRow] = []
        if workflow is not None:
            builds[workflow.code_version] += 1
            phases = plane.workflow.list_phases(workflow.id)
            stats = plane.workflow.count_task_stats(workflow.id)
            for total, done in stats.values():
                task_totals[0] += total
                task_totals[1] += done
            for phase in phases:
                phase_status[(phase.phase_key, phase.status)] += 1
                seconds = _duration_s(phase.started_at, phase.completed_at)
                if seconds is not None:
                    phase_durations[phase.phase_key].append(seconds)

        project_incidents = _all_incidents(plane, str(project.id))
        incidents += project_incidents
        project_rows.append(
            {
                "codename": project.codename,
                "created": project.created_at.date().isoformat(),
                "status": workflow.status if workflow else "no workflow",
                "phases": len(phases),
                "incidents": len(project_incidents),
            }
        )

    out = ["# GHSCI beta report", ""]
    out.append(f"Control plane: `{plane.path}`")
    out.append(f"Projects: **{len(projects)}** · Incidents: **{len(incidents)}**")
    out.append("")

    out.append("## Projects")
    out.append("")
    out.append(
        _section(
            sorted(project_rows, key=lambda r: str(r["codename"])),
            [
                Column("Project", "codename"),
                Column("Created", "created"),
                Column("Latest workflow", "status"),
                Column("Phases", "phases", numeric=True),
                Column("Incidents", "incidents", numeric=True),
            ],
        )
    )

    out.append("## Phase outcomes (latest workflow per project)")
    out.append("")
    out.append(
        _section(
            [
                {"phase": phase, "status": status, "count": count}
                for (phase, status), count in sorted(phase_status.items())
            ],
            [
                Column("Phase", "phase"),
                Column("Status", "status"),
                Column("Count", "count", numeric=True),
            ],
        )
    )

    out.append("## Phase wall time (seconds)")
    out.append("")
    duration_rows: list[dict[str, Any]] = []
    for phase, values in sorted(phase_durations.items()):
        median, p90 = _quantiles(values)
        duration_rows.append(
            {"phase": phase, "n": len(values), "median": median, "p90": p90}
        )
    out.append(
        _section(
            duration_rows,
            [
                Column("Phase", "phase"),
                Column("n", "n", numeric=True),
                Column("median", "median", numeric=True),
                Column("p90", "p90", numeric=True),
            ],
        )
    )

    tasks, succeeded = task_totals
    rate = f"{100 * succeeded / tasks:.0f}%" if tasks else "—"
    out.append(f"Tasks: **{succeeded}/{tasks}** succeeded ({rate}).")
    out.append("")

    out.append("## Incidents by error code")
    out.append("")
    by_code: Counter[tuple[str, str]] = Counter(
        (incident.error_code, incident.component) for incident in incidents
    )
    out.append(
        _section(
            [
                {"code": code, "component": component, "count": count}
                for (code, component), count in by_code.most_common()
            ],
            [
                Column("Error code", "code"),
                Column("Component", "component"),
                Column("Count", "count", numeric=True),
            ],
        )
    )

    out.append("## Incidents by build")
    out.append("")
    by_build: Counter[str] = Counter(incident.code_version for incident in incidents)
    out.append(
        _section(
            [
                {
                    "version": version,
                    "incidents": count,
                    "projects": builds.get(version, 0),
                }
                for version, count in by_build.most_common()
            ],
            [
                Column("code_version", "version"),
                Column("Incidents", "incidents", numeric=True),
                Column("Projects on this build", "projects", numeric=True),
            ],
        )
    )

    out.append(
        "> HTTP 503 responses from the DB admission gate are not persisted "
        "anywhere queryable, so they are absent here by construction — read them "
        "from the API access log, not from this report."
    )
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        default=None,
        help="override GHSCI_STORAGE__DATA_DIR for this run",
    )
    args = parser.parse_args(argv[1:])

    deployment = DeploymentConfig()
    if args.data_dir:
        deployment = deployment.model_copy(
            update={
                "storage": deployment.storage.model_copy(
                    # model_copy skips the validator that derives the
                    # global store's path from data_dir, and opening the
                    # plane may import from that store.
                    update={
                        "data_dir": Path(args.data_dir),
                        "global_db_path": Path(args.data_dir) / "global.duckdb",
                    }
                )
            }
        )

    # Through the manager, so a first open imports the global store's
    # projects (spec D7) instead of reporting an empty plane.
    load_edition_overlay(deployment.edition)
    manager = StorageManager(deployment=deployment)
    try:
        print(_render(manager.open_control_plane()))
    finally:
        manager.close_control_plane()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
