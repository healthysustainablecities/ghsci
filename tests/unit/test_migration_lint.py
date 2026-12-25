"""Tier 2 — the rollback-safety lint finds destructive migrations, and only those.

Rolling back by flipping the release symlink is safe only while the older
release can run against the newer schema. ``deploy/migration_lint.py`` is what
tells the deploy which migrations break that, so its two failure modes are both
outages: a missed destructive migration ships at the next timer tick with no way
back, and a false positive holds every deploy for approval. Both trees are
linted as they are in the repository, and every rule is pinned on synthetic SQL.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "deploy" / "migration_lint.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_lint", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["migration_lint"] = module  # dataclasses resolve their module
    spec.loader.exec_module(module)
    return module


lint = _module()


def _rules(sql: str) -> list[str]:
    return sorted({finding.rule for finding in lint.lint_sql(sql)})


# --- the repository's own trees ---------------------------------------------


def test_the_repository_passes_its_own_gate() -> None:
    """The CI gate, run here too, so it holds before ci.yml calls it."""
    assert lint.check(_ROOT, lint.BASELINE) == []


#: Every destructive migration in history, with what makes it destructive.
_KNOWN_DESTRUCTIVE = {
    "postgres/0003_feature_pagination.sql": ["drop-index"],
    "postgres/0004_drop_unused_ingestion_run_indexes.sql": ["drop-index"],
    "postgres/0007_snapshot_version_unique.sql": ["update-rows"],
    "postgres/0008_drop_dataset_preset.sql": ["drop-constraint", "drop-table"],
    "postgres/0010_provenance_side_tables.sql": ["drop-column"],
    "postgres/0011_partition_curated_by_project.sql": ["drop-table", "rename"],
    "postgres/0014_indicator_result_without_feature_fk.sql": [
        "drop-constraint",
        "drop-index",
    ],
    "postgres/0017_pin_implicit_draft_aggregation.sql": ["update-rows"],
    "postgres/0018_pin_implicit_draft_defaults.sql": ["update-rows"],
    "postgres/0020_scrub_gtfs_secret.sql": ["update-rows"],
    "postgres/0025_pin_legacy_defaults.sql": ["update-rows"],
    "postgres/0026_drop_frozen_tables.sql": [
        "drop-column",
        "drop-object",
        "drop-table",
    ],
    "postgres/0027_drop_grid_pyramid.sql": ["drop-table"],
    "postgres/0028_grid_layers.sql": ["delete-rows", "truncate", "update-rows"],
    "postgres/0030_relationship_without_feature_fk.sql": ["drop-constraint"],
    "embedded/control_sqlite/0008_drop_workflow_events.sql": [
        "drop-column",
        "drop-table",
    ],
    "embedded/control_sqlite/0013_unified_source_pins.sql": ["drop-table", "rename"],
    "embedded/control_sqlite/0015_drop_control_plane_import.sql": ["drop-table"],
    "embedded/global/0002_pin_implicit_draft_aggregation.sql": ["update-rows"],
    "embedded/global/0003_pin_implicit_draft_defaults.sql": ["update-rows"],
    "embedded/global/0004_pin_legacy_defaults.sql": ["update-rows"],
    "embedded/global/0005_drop_frozen_tables.sql": ["drop-table"],
    "embedded/project/0013_drop_dataset_preset.sql": ["drop-table"],
    "embedded/project/0015_observation_provenance_side_table.sql": ["drop-column"],
    "embedded/project/0017_scrub_gtfs_secret.sql": ["update-rows"],
    "embedded/project/0019_drop_grid_pyramid.sql": ["drop-index", "drop-table"],
    "embedded/project/0020_grid_layers.sql": ["delete-rows", "update-rows"],
}


def test_every_destructive_migration_in_history_is_detected() -> None:
    found = {m.id: m.rules for m in lint.lint_tree(_ROOT) if m.destructive}
    assert found == _KNOWN_DESTRUCTIVE


def test_both_trees_are_linted_whole() -> None:
    ids = [m.id for m in lint.lint_tree(_ROOT)]
    postgres = sorted(
        (_ROOT / "src/ghsci_server/storage_postgres/migrations").glob("*.sql")
    )
    embedded = sorted((_ROOT / "src/ghsci/migrations/v1").rglob("*.sql"))
    assert len(ids) == len(postgres) + len(embedded)
    assert {"embedded/auth/0001_identity.sql", "postgres/0001_orchestration.sql"} <= (
        set(ids)
    )


@pytest.mark.parametrize(
    "migration_id",
    [
        "postgres/0005_run_launcher_lock.sql",  # ADD COLUMN, nullable
        "postgres/0006_rls_roles_policies.sql",  # DO blocks, EXECUTE format(...)
        "postgres/0009_indicator_result_generations.sql",  # ON COMMIT DROP temp table
        "postgres/0012_index_fillfactor.sql",  # every DROP INDEX recreated
        "postgres/0013_partition_autovacuum.sql",
        "postgres/0015_scoped_partition_statistics.sql",  # function body
        "postgres/0019_grid_pyramid.sql",
        "embedded/auth/0004_invite_delivery.sql",  # NOT NULL *with* DEFAULT
    ],
)
def test_additive_migrations_pass(migration_id: str) -> None:
    migration = next(m for m in lint.lint_tree(_ROOT) if m.id == migration_id)
    assert migration.findings == []


# --- each rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("DROP TABLE x;", ["drop-table"]),
        ("DROP TABLE IF EXISTS s.x CASCADE;", ["drop-table"]),
        ("ALTER TABLE x DROP COLUMN y;", ["drop-column"]),
        ("ALTER TABLE x DROP y;", ["drop-column"]),
        ("ALTER TABLE x DROP CONSTRAINT x_fkey;", ["drop-constraint"]),
        ("DROP INDEX s.ix;", ["drop-index"]),
        ("DROP VIEW s.v;", ["drop-object"]),
        ("DROP FUNCTION s.f(uuid);", ["drop-object"]),
        ("ALTER TABLE x RENAME TO y;", ["rename"]),
        ("ALTER TABLE x RENAME COLUMN a TO b;", ["rename"]),
        ("ALTER INDEX ix RENAME TO iy;", ["rename"]),
        ("ALTER TYPE run_kind RENAME VALUE 'a' TO 'b';", ["rename"]),
        ("ALTER TABLE x ALTER COLUMN y TYPE bigint;", ["alter-column-type"]),
        ("ALTER TABLE x ALTER y SET DATA TYPE text;", ["alter-column-type"]),
        ("ALTER TYPE status_enum DROP ATTRIBUTE a;", ["alter-type"]),
        ("ALTER TABLE x ALTER COLUMN y SET NOT NULL;", ["set-not-null"]),
        (
            "ALTER TABLE x ADD COLUMN y TEXT NOT NULL;",
            ["add-column-not-null-without-default"],
        ),
        ("TRUNCATE x;", ["truncate"]),
        ("DELETE FROM x WHERE true;", ["delete-rows"]),
        ("ALTER TABLE p DETACH PARTITION p1;", ["detach-partition"]),
        # A lexical lint cannot tell a harmless data fix from one that strips
        # what the older release reads (0028_grid_layers), so every UPDATE of
        # an existing column declares itself.
        ("UPDATE x SET a = 1 WHERE b;", ["update-rows"]),
        ("UPDATE s.x AS t SET (a, b) = (1, 2) FROM y;", ["update-rows"]),
        ("UPDATE f SET j = j - 'population_total';", ["update-rows"]),
        ("INSERT OR REPLACE INTO x VALUES (1);", ["replace-rows"]),
        ("REPLACE INTO x VALUES (1);", ["replace-rows"]),
        (
            "INSERT INTO x VALUES (1) ON CONFLICT (id) DO UPDATE SET a = 1;",
            ["replace-rows"],
        ),
        (
            "ALTER TABLE x DROP COLUMN a, ALTER COLUMN b TYPE int, ADD COLUMN c int;",
            ["alter-column-type", "drop-column"],
        ),
    ],
)
def test_each_destructive_pattern_is_found(sql: str, expected: list[str]) -> None:
    assert _rules(sql) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE x ADD COLUMN y TEXT;",
        "ALTER TABLE x ADD COLUMN y TEXT NOT NULL DEFAULT 'a';",
        "ALTER TABLE x ADD COLUMN y int GENERATED ALWAYS AS IDENTITY NOT NULL;",
        "ALTER TABLE x ADD CONSTRAINT c CHECK (y IS NOT NULL);",
        "ALTER TABLE x ALTER COLUMN y DROP NOT NULL;",
        "ALTER TABLE x ALTER COLUMN y SET DEFAULT 0;",
        # A column called "type" is not a type change.
        "ALTER TABLE x ALTER COLUMN type SET DEFAULT 'a';",
        "ALTER TYPE run_kind ADD VALUE 'c';",
        "CREATE TEMP TABLE t ON COMMIT DROP AS SELECT 1;",
        "CREATE TABLE t (id int REFERENCES p(id) ON DELETE CASCADE);",
        "DROP INDEX ix; CREATE UNIQUE INDEX ix ON x (y);",
        "DROP VIEW v; CREATE OR REPLACE VIEW v AS SELECT 1;",
        # Comments and string literals are not statements.
        "-- DROP TABLE x;\nSELECT 'DROP TABLE x';",
        "/* ALTER TABLE x DROP COLUMN y; */ SELECT 1;",
        # A function body runs later, not at migration time.
        "CREATE FUNCTION f() RETURNS void LANGUAGE sql AS $$ DELETE FROM x $$;",
        # Dynamic SQL cannot be seen, and that is documented, not hidden.
        "DO $$ BEGIN EXECUTE format('DROP TABLE %s', 'x'); END $$;",
    ],
)
def test_additive_patterns_pass(sql: str) -> None:
    assert _rules(sql) == []


def test_backfilling_a_column_the_same_migration_added_passes() -> None:
    sql = "ALTER TABLE x ADD COLUMN c int; UPDATE x SET c = a + 1; UPDATE x SET a = 0;"
    assert _rules(sql) == ["update-rows"]  # only the UPDATE of the old column


def test_inserting_or_skipping_a_conflict_passes() -> None:
    assert _rules("INSERT INTO x VALUES (1) ON CONFLICT DO NOTHING;") == []


def test_a_do_block_is_linted_like_any_other_statement() -> None:
    sql = "DO $body$\nBEGIN\n  ALTER TABLE x DROP COLUMN y;\nEND\n$body$;"
    assert _rules(sql) == ["drop-column"]


def test_a_drop_recreated_before_it_is_still_a_drop() -> None:
    """Recreating an index only counts AFTER the drop: before it, the drop
    removes the new one."""
    assert _rules("CREATE INDEX ix ON x (y); DROP INDEX ix;") == ["drop-index"]


def test_findings_carry_the_statement_line() -> None:
    findings = lint.lint_sql("SELECT 1;\n\n-- note\nDROP TABLE x;\n")
    assert [(f.rule, f.line) for f in findings] == [("drop-table", 4)]


# --- declarations and the baseline ---------------------------------------------


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for relative, sql in files.items():
        path = tmp_path / lint.TREES["postgres"] / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sql)
    return tmp_path


def test_an_undeclared_destructive_migration_fails_the_gate(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"0001_a.sql": "ALTER TABLE x DROP COLUMN y;\n"})
    problems = lint.check(root, tmp_path / "no-baseline.txt")
    assert len(problems) == 1
    assert "postgres/0001_a.sql" in problems[0] and "drop-column" in problems[0]
    assert "-- migration-lint: destructive drop-column" in problems[0]


def test_a_declared_destructive_migration_passes_the_gate(tmp_path: Path) -> None:
    sql = (
        "-- migration-lint: destructive drop-column -- contract step; the\n"
        "--     previous release no longer reads it.\n"
        "ALTER TABLE x DROP COLUMN y;\n"
    )
    root = _tree(tmp_path, {"0001_a.sql": sql})
    assert lint.check(root, tmp_path / "no-baseline.txt") == []


def test_a_declaration_covers_only_the_rules_it_names(tmp_path: Path) -> None:
    sql = "-- migration-lint: destructive drop-column -- why\nALTER TABLE x DROP COLUMN y;\nDROP TABLE z;\n"
    root = _tree(tmp_path, {"0001_a.sql": sql})
    problems = lint.check(root, tmp_path / "no-baseline.txt")
    assert len(problems) == 1 and "drop-table" in problems[0]


def test_a_misspelt_declaration_is_refused(tmp_path: Path) -> None:
    sql = "-- migration-lint: destructive drop-colum -- why\nSELECT 1;\n"
    root = _tree(tmp_path, {"0001_a.sql": sql})
    assert any("unknown rule" in p for p in lint.check(root, tmp_path / "none"))


def test_the_baseline_must_stay_true(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"0001_a.sql": "SELECT 1;\n"})
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(
        "postgres/0001_a.sql drop-table\npostgres/0099_gone.sql drop-table\n"
    )
    problems = lint.check(root, baseline)
    assert any("no longer trips" in p for p in problems)
    assert any("does not exist" in p for p in problems)


# --- comparing releases (the deploy's view) -------------------------------------


def _release(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    release = tmp_path / "releases" / name
    _tree(release / "source", files)
    return release


def test_a_new_destructive_migration_holds_the_candidate(tmp_path: Path) -> None:
    live = _release(tmp_path, "live", {"0001_a.sql": "CREATE TABLE x (y int);"})
    candidate = _release(
        tmp_path,
        "new",
        {"0001_a.sql": "CREATE TABLE x (y int);", "0002_b.sql": "DROP TABLE x;"},
    )
    verdict = lint.compare(candidate, live)
    assert verdict["new"] == ["postgres/0002_b.sql"]
    assert verdict["new_destructive"] == {"postgres/0002_b.sql": ["drop-table"]}
    assert verdict["hold"] is True


def test_destructive_history_the_serving_release_already_ran_does_not_hold(
    tmp_path: Path,
) -> None:
    files = {"0001_a.sql": "DROP TABLE x;"}
    live = _release(tmp_path, "live", files)
    candidate = _release(
        tmp_path, "new", {**files, "0002_b.sql": "ALTER TABLE y ADD COLUMN z int;"}
    )
    verdict = lint.compare(candidate, live)
    assert verdict["new"] == ["postgres/0002_b.sql"]
    assert verdict["hold"] is False


def test_the_manifest_inventory_is_read_before_the_source_tree(tmp_path: Path) -> None:
    """release.sh records the inventory; a release built before it falls back
    to its source/ tree, which gives the same answer."""
    live = tmp_path / "releases" / "live"
    live.mkdir(parents=True)
    (live / "release-manifest.json").write_text(
        json.dumps({"migrations": {"files": {"postgres/0001_a.sql": "x"}}})
    )
    candidate = _release(
        tmp_path,
        "new",
        {"0001_a.sql": "SELECT 1;", "0002_b.sql": "ALTER TABLE t RENAME TO u;"},
    )
    verdict = lint.compare(candidate, live)
    assert verdict["new_destructive"] == {"postgres/0002_b.sql": ["rename"]}


def test_nothing_serving_means_nothing_to_hold(tmp_path: Path) -> None:
    candidate = _release(tmp_path, "new", {"0001_a.sql": "DROP TABLE x;"})
    verdict = lint.compare(candidate, None)
    assert verdict["hold"] is False and verdict["live"] is None


def test_a_serving_release_that_records_nothing_holds_a_destructive_candidate(
    tmp_path: Path,
) -> None:
    live = tmp_path / "releases" / "live"
    live.mkdir(parents=True)
    candidate = _release(tmp_path, "new", {"0001_a.sql": "DROP TABLE x;"})
    assert lint.compare(candidate, live)["hold"] is True


def test_a_rollback_target_applies_nothing_new(tmp_path: Path) -> None:
    older = _release(tmp_path, "old", {"0001_a.sql": "SELECT 1;"})
    newer = _release(
        tmp_path, "new", {"0001_a.sql": "SELECT 1;", "0002_b.sql": "DROP TABLE x;"}
    )
    assert lint.compare(older, newer)["new"] == []


def test_the_cli_exits_3_exactly_when_the_deploy_must_hold(tmp_path: Path) -> None:
    live = _release(tmp_path, "live", {"0001_a.sql": "SELECT 1;"})
    candidate = _release(
        tmp_path, "new", {"0001_a.sql": "SELECT 1;", "0002_b.sql": "DROP TABLE x;"}
    )
    args = [sys.executable, str(_SCRIPT), "compare", "--candidate", str(candidate)]
    held = subprocess.run(
        [*args, "--live", str(live), "--fail-on-destructive"],
        capture_output=True,
        text=True,
    )
    assert held.returncode == 3, held.stderr
    assert json.loads(held.stdout)["hold"] is True
    # An empty --live is "nothing serving", not the current directory.
    fresh = subprocess.run(
        [*args, "--live", "", "--fail-on-destructive"], capture_output=True, text=True
    )
    assert fresh.returncode == 0, fresh.stderr


def test_the_report_is_what_the_manifest_records() -> None:
    report = lint.report(_ROOT)
    assert set(report) == {"files", "destructive"}
    assert report["destructive"] == _KNOWN_DESTRUCTIVE
    assert all(len(digest) == 64 for digest in report["files"].values())
