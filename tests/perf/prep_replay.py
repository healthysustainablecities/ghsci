"""Re-run benchmark for one project's data preparation, as production runs it.

Each run clones a template database and runs the production Orchestrator's
data-preparation phase over the clone with a chosen ``code_version``, which is
what a production re-run after a deploy does. It records per-loader timings and
the rows the run inserted and retired in each curated table, so a candidate's
speed and churn can be compared with a baseline's on identical inputs.

    python -m tests.perf.prep_replay --data-root /isolated/fixture run \
        --template ghsci_london_seed \
        --fixture-manifest /isolated/fixture/manifest.json \
        --db ghsci_loader_bench_b1 --catalog bench/catalog.sqlite \
        --code-version baseline-1 --output reports/prep/b1.json
    python -m tests.perf.prep_replay parity \
        --a ghsci_loader_bench_b1 --b ghsci_loader_bench_c1

The seed is made the same way: one run on a fresh fixture clone, after which
that database serves as the template. The catalog persists across runs, so the
first run's OSM pin and cached artifacts serve every later one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3  # noqa: TID251 - seeding a benchmark catalog file, not domain code
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import sql

_REPO = Path(__file__).resolve().parents[2]
_LONDON = "3d6cb464-c489-4326-b239-0e5c32e159eb"
_CURATED_TABLES = ("feature", "observation", "feature_relationship")


def _dsn(host_dsn: str, db: str) -> str:
    return f"{host_dsn.rstrip('/')}/{db}"


def _clone(host_dsn: str, template: str, db: str) -> None:
    if not re.fullmatch(r"ghsci_loader_bench_[a-z0-9_]+", db) or db == template:
        raise ValueError("target must be a new ghsci_loader_bench_* database")
    with psycopg.connect(_dsn(host_dsn, "postgres"), autocommit=True) as conn:
        # CREATE-only: even an existing benchmark database is never overwritten.
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(db), sql.Identifier(template)
            )
        )


def _preflight_fixture(data_root: Path, manifest_path: Path, project: str) -> None:
    """Validate frozen payloads before creating a database or writing a catalog."""
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("project_id") != project or not manifest.get("files"):
        raise ValueError("fixture manifest must identify the project and payloads")
    for member in manifest["files"]:
        path = data_root / member["path"]
        if (
            Path(member["path"]).is_absolute()
            or not path.resolve().is_relative_to(data_root.resolve())
            or path.is_symlink()
        ):
            raise ValueError("fixture payload escapes its isolated root")
        if not path.is_file() or path.stat().st_size != member["size_bytes"]:
            raise ValueError(f"missing or size-mismatched fixture payload: {path}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != member["sha256"]:
            raise ValueError(f"fixture payload checksum mismatch: {path}")


def _catalog(path: Path, project: str, data_root: Path) -> None:
    """The artifact catalog is also the control plane, and its project FK must
    resolve: a project that lives only in Postgres needs a row here."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with (
            sqlite3.connect(
                (data_root / "global.sqlite").as_uri() + "?mode=ro", uri=True
            ) as source,
            sqlite3.connect(path) as destination,
        ):
            source.backup(destination)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO projects (id, codename, name, created_at) "
            "VALUES (?, ?, ?, ?)",
            (project, f"replay-{project[:8]}", "replay", datetime.now(UTC).isoformat()),
        )


def _churn(conn: Any, curated: str, project: str, since: datetime) -> dict[str, Any]:
    """Rows this run inserted and retired, per curated table."""
    out: dict[str, Any] = {}
    for table in _CURATED_TABLES:
        inserted, retired = conn.execute(
            f"SELECT count(*) FILTER (WHERE created_at >= %s), "
            f"count(*) FILTER (WHERE valid_to >= %s) "
            f"FROM {curated}.{table} WHERE project_id = %s",
            (since, since, project),
        ).fetchone()
        out[table] = {"inserted": inserted, "retired": retired}
    (lineage,) = conn.execute(
        f"SELECT count(*) FROM {curated}.observation_lineage l "
        f"JOIN {curated}.observation o "
        f"ON o.project_id = l.project_id AND o.id = l.observation_id "
        f"WHERE l.project_id = %s AND o.created_at >= %s",
        (project, since),
    ).fetchone()
    out["observation_lineage"] = {"inserted": lineage}
    return out


def run(args: argparse.Namespace) -> dict[str, Any]:
    project = UUID(args.project)
    if not args.data_root:
        raise ValueError("run requires an explicit isolated --data-root")
    catalog = Path(args.catalog).resolve()
    data_root = Path(args.data_root).resolve()
    if catalog.is_relative_to(_REPO):
        raise ValueError(
            "catalog must be an isolated benchmark file outside the checkout"
        )
    if data_root == (_REPO / "data").resolve() or data_root.is_relative_to(_REPO):
        raise ValueError("data-root must be an isolated fixture outside the checkout")
    if not (data_root / "global.sqlite").is_file():
        raise ValueError("fixture needs a SQLite catalog snapshot")
    _preflight_fixture(data_root, Path(args.fixture_manifest), str(project))
    _clone(args.host_dsn, args.template, args.db)
    _catalog(catalog, str(project), data_root)
    work = Path(args.output).resolve().with_suffix("")
    dsn = _dsn(args.host_dsn, args.db)
    os.environ.update(
        {
            "GHSCI_STORAGE__BACKEND": "postgres",
            "GHSCI_STORAGE__DSN": dsn,
            "GHSCI_STORAGE__DATA_DIR": str(work / "data"),
            "GHSCI_EDITION": "server",
            "GHSCI_CACHE__DIR": str(data_root / "cache"),
        }
    )
    from ghsci.editions import load_edition_overlay
    from ghsci.orchestration import Orchestrator
    from ghsci.orchestration.resolver.apply_resolution import resolve_apply_args
    from ghsci.orchestration.worker_adapters import WorkerGlobalBackend
    from ghsci.settings.deployment import DeploymentConfig
    from ghsci.settings.draft import normalize_draft
    from ghsci.settings.project_config import ProjectConfig
    from ghsci.storage.interfaces.run import RunRow
    from ghsci.storage.manager import StorageManager
    from ghsci_server.storage_postgres._connection import schema_names

    deployment = DeploymentConfig()
    load_edition_overlay(deployment.edition)
    curated = schema_names(deployment.storage.schema_name)["curated"]
    with psycopg.connect(dsn) as conn:
        snapshot_id, config_json = conn.execute(
            f"SELECT id, config_json FROM {schema_names(deployment.storage.schema_name)['global']}"
            ".project_config_snapshot WHERE project_id = %s "
            "ORDER BY created_at DESC LIMIT 1",
            (project,),
        ).fetchone()
    backend = StorageManager(deployment=deployment).open_project_backend(project)
    cache = data_root / "cache"
    resolved = resolve_apply_args(
        ProjectConfig.model_validate(normalize_draft(config_json)),
        backend,
        staging_dir=work / "staging",
        population_cache_dir=cache / "population",
        gtfs_cache_dir=cache / "gtfs",
        cache_catalog_path=catalog,
        cache_enabled=True,
    )
    events: list[Any] = []
    run_row = RunRow(
        id=uuid4(),
        project_id=project,
        config_snapshot_id=snapshot_id,
        kind="data_preparation",
        status="pending",
        created_by="prep_replay",
        code_version=args.code_version,
        created_at=datetime.now(UTC),
    )
    orchestrator = Orchestrator(
        global_backend=WorkerGlobalBackend(run_row=run_row, emit=events.append),
        project_backend=backend,
        project_id=project,
        config_snapshot_id=snapshot_id,
        scratch_dir=work / "scratch",
        artifact_dir=work / "artifacts",
        cache_dir=cache,
        cache_catalog_path=catalog,
        cache_enabled=True,
        code_version=args.code_version,
        loader_classes=resolved.loader_classes,
        indicator_slugs=[],
        sources=resolved.sources,
        params_by_role=resolved.params_by_role,
        network_mode=resolved.network_mode,
    )
    orchestrator.prepare(run_row=run_row)
    started = datetime.now(UTC)
    clock = time.perf_counter()
    result = orchestrator.dispatch()
    wall = time.perf_counter() - clock

    def as_dict(value: Any) -> dict[str, Any]:
        return value.model_dump(mode="json") if hasattr(value, "model_dump") else value

    node_of = {
        str(task["id"]): task["node_ref"]
        for event in events
        if getattr(event, "tasks", None)
        for task in map(as_dict, event.tasks)
    }
    tasks = {}
    for event in events:
        perf = getattr(event, "performance_json", None)
        if perf is not None:
            data = as_dict(perf)
            tasks[node_of.get(str(event.task_id), str(event.task_id))] = {
                "status": event.status,
                "wall_seconds": data.get("wall_seconds"),
                "phases": data.get("phases"),
                "counters": data.get("counters"),
            }
    with psycopg.connect(dsn) as conn:
        churn = _churn(conn, curated, str(project), started)
    import ghsci

    report = {
        "ghsci": ghsci.__file__,
        "db": args.db,
        "template": args.template,
        "code_version": args.code_version,
        "status": result.status,
        "dispatch_wall_seconds": wall,
        "tasks": tasks,
        "churn": churn,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, indent=2, default=str))
    return report


# Current curated state by logical identity, never by row id: a kept row and a
# re-issued identical row must compare equal. Text forms are exact: PostgreSQL
# prints float8 shortest-round-trip and jsonb in a canonical key order.
_PARITY = {
    "feature": (
        "SELECT f.type_slug, f.source_record_ref, md5(ST_AsBinary(f.geometry)), "
        "f.name, f.attributes_json::text FROM {c}.feature f "
        "WHERE f.project_id = %s AND f.is_current ORDER BY 1, 2"
    ),
    "observation": (
        "SELECT f.type_slug, f.source_record_ref, o.attribute_key, o.value_type, "
        "o.value_numeric::text, o.value_text, o.value_json::text, o.unit, "
        "o.quality_flag FROM {c}.observation o JOIN {c}.feature f "
        "ON f.project_id = o.project_id AND f.id = o.feature_id "
        "WHERE o.project_id = %s AND o.is_current ORDER BY 1, 2, 3"
    ),
    # The values on the grid are files named by their digest, which holds the ids of
    # the squares: clones of one template agree unless a run re-issued them.
    "grid_input": (
        "SELECT attribute_key, digest, unit, lineage_json::text "
        "FROM {c}.grid_input WHERE project_id = %s ORDER BY 1"
    ),
    "feature_relationship": (
        "SELECT p.type_slug, p.source_record_ref, c.type_slug, c.source_record_ref, "
        "r.relationship_kind::text, r.relationship_metric, r.distance_m::text "
        "FROM {c}.feature_relationship r "
        "JOIN {c}.feature p ON p.project_id = r.project_id AND p.id = r.parent_feature_id "
        "JOIN {c}.feature c ON c.project_id = r.project_id AND c.id = r.child_feature_id "
        "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
        "ORDER BY 1, 2, 3, 4, 5"
    ),
}


def parity(args: argparse.Namespace) -> bool:
    from ghsci_server.storage_postgres._connection import schema_names

    curated = schema_names(args.schema)["curated"]
    same = True
    for table, query in _PARITY.items():
        rows = []
        for db in (args.a, args.b):
            with psycopg.connect(_dsn(args.host_dsn, db)) as conn:
                rows.append(
                    conn.execute(query.format(c=curated), (args.project,)).fetchall()
                )
        a, b = rows
        if a == b:
            print(f"{table}: identical ({len(a)} current rows)")
            continue
        same = False
        only_a = set(a) - set(b)
        only_b = set(b) - set(a)
        print(
            f"{table}: DIFFERS ({len(a)} vs {len(b)} rows; {len(only_a)} only in a, {len(only_b)} only in b)"
        )
        for row in sorted(only_a, key=str)[:3]:
            print("  a:", row)
        for row in sorted(only_b, key=str)[:3]:
            print("  b:", row)
    return same


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--host-dsn", default="postgresql://rschifan@127.0.0.1:5432")
    parser.add_argument("--project", default=_LONDON)
    parser.add_argument(
        "--data-root",
        help="holds global.sqlite and the artifact cache (a worktree has neither)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--template", required=True)
    r.add_argument("--fixture-manifest", required=True)
    r.add_argument("--db", required=True)
    r.add_argument("--catalog", required=True)
    r.add_argument("--code-version", required=True)
    r.add_argument("--output", required=True)
    p = sub.add_parser("parity")
    p.add_argument("--a", required=True)
    p.add_argument("--b", required=True)
    p.add_argument("--schema", default="ghsci")
    args = parser.parse_args()
    if args.command == "run":
        report = run(args)
        print(
            json.dumps(
                {k: report[k] for k in ("status", "dispatch_wall_seconds", "churn")},
                indent=2,
            )
        )
    elif not parity(args):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
