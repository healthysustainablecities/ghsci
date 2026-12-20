#!/usr/bin/env python3
"""Rollback-safety lint for both migration trees.

Migrations apply forward when the API starts, and nothing reverses them. Rolling
back by flipping the release symlink is therefore safe only while the older
release can still run against the newer schema. A destructive migration -- one
that drops, renames or retypes something the previous release uses, or deletes
rows -- breaks that, and a rollback past it needs a database restore. This
module finds those migrations so the deploy can treat them differently:

    python3 deploy/migration_lint.py check
        CI gate. Every destructive statement must be declared, either in the
        migration's own header (new migrations) or in
        deploy/migration-lint-baseline.txt (history, which is checksum-locked).

    python3 deploy/migration_lint.py report --root <source tree>
        The migration inventory release.sh records in release-manifest.json.

    python3 deploy/migration_lint.py compare --candidate <release> [--live <release>]
        What a candidate release would apply that the serving one has not:
        switch.sh takes a pre-switch snapshot when this is not empty, and
        deploy.sh (with --fail-on-destructive, exit 3) holds a release whose new
        migrations are destructive until someone approves it.

A new destructive migration declares itself with a header comment naming every
rule it trips, followed by the reason:

    -- migration-lint: destructive drop-column -- contract step of #812; the
    --     release before this one no longer reads the column.

Declaring does not make the migration safe. It records that the author knows,
CI passes, and the deploy holds it for approval instead of shipping it at the
next timer tick. See docs/DEPLOY.md, "Writing migrations that roll back".

The lint is lexical, not a SQL parser: comments and string literals are blanked,
statements are split at top-level semicolons, the body of a DO block is linted
like any other statement, and function bodies are not (they run later, not at
migration time). SQL built at runtime (EXECUTE format(...)) cannot be seen.
Tightening constraints (a new UNIQUE or CHECK an older release could violate)
are not judged either.

Standard library only, Python 3.10: root runs this with the host's own
interpreter, from deploy scripts it extracted from git itself.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

#: Each tree's location in a source checkout, by the prefix its migrations carry
#: in every report. ``embedded`` holds four series: ``auth`` and
#: ``control_sqlite`` (SQLite), ``global`` and ``project`` (DuckDB).
TREES = {
    "postgres": Path("src/ghsci_server/storage_postgres/migrations"),
    "embedded": Path("src/ghsci/migrations/v1"),
}

BASELINE = Path(__file__).resolve().with_name("migration-lint-baseline.txt")

#: Every rule, with what it protects. The id is what a declaration names.
RULES = {
    "drop-table": "rows are gone, and an older release still reads the table",
    "drop-column": "the column's data is gone, and an older release still names it",
    "drop-index": (
        "an older release may rely on it (a UNIQUE index backs ON CONFLICT); "
        "allowed without a declaration only when the same migration recreates it"
    ),
    "drop-constraint": (
        "an older release may rely on it (ON CONFLICT needs the unique constraint)"
    ),
    "drop-object": (
        "a view, function, type, sequence, trigger, policy or schema an older "
        "release may use; allowed when the same migration recreates it"
    ),
    "rename": "an older release still uses the old name",
    "alter-column-type": "an older release reads and writes the old type",
    "alter-type": "an older release uses the type as it was",
    "set-not-null": "an older release may still write NULL there",
    "add-column-not-null-without-default": (
        "an older release does not write the column, so its inserts fail"
    ),
    "truncate": "rows are gone",
    "delete-rows": "rows are gone",
    "update-rows": (
        "an older release reads the values as they were; allowed without a "
        "declaration only when every column it sets was added by the same migration"
    ),
    "replace-rows": "an existing row is overwritten (INSERT OR REPLACE, DO UPDATE)",
    "detach-partition": "the partition's rows leave the table an older release reads",
}

_DECLARATION = re.compile(
    r"^\s*--\s*migration-lint:\s*destructive\s+(?P<rules>[a-z-]+(?:\s*,\s*[a-z-]+)*)",
    re.IGNORECASE | re.MULTILINE,
)
_IDENT = r'(?:"[^"]+"|[A-Za-z0-9_@$.]+)'
_DROP_OBJECT_KINDS = (
    "MATERIALIZED VIEW",
    "VIEW",
    "FUNCTION",
    "PROCEDURE",
    "TYPE",
    "DOMAIN",
    "SCHEMA",
    "SEQUENCE",
    "TRIGGER",
    "POLICY",
    "RULE",
)


@dataclass(frozen=True)
class Finding:
    rule: str
    line: int
    statement: str

    def describe(self) -> str:
        return f"line {self.line}: {self.rule} -- {self.statement}"


@dataclass
class Migration:
    """One migration file, identified as ``<tree>/<path within the tree>``."""

    id: str
    path: Path
    findings: list[Finding] = field(default_factory=list)
    declared: frozenset[str] = frozenset()

    @property
    def rules(self) -> list[str]:
        return sorted({finding.rule for finding in self.findings})

    @property
    def destructive(self) -> bool:
        return bool(self.findings)


# --- lexing -------------------------------------------------------------------


@dataclass(frozen=True)
class _Statement:
    line: int
    #: Comments and string literals replaced by spaces; dollar-quoted bodies
    #: replaced too, except a DO block's, which is linted as statements.
    text: str
    bodies: tuple[str, ...]


def _blank(text: str) -> str:
    """Spaces for everything but newlines, so line numbers survive."""

    return re.sub(r"[^\n]", " ", text)


def _scan(sql: str) -> Iterator[tuple[int, str, list[str]]]:
    """Yield ``(line, text, dollar_bodies)`` per top-level statement."""

    out: list[str] = []
    bodies: list[str] = []
    start_line = 1
    line = 1
    i = 0
    n = len(sql)
    started = False
    while i < n:
        ch = sql[i]
        if ch == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(_blank(sql[i:end]))
            i = end
            continue
        if ch == "/" and sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            end = n if end == -1 else end + 2
            chunk = sql[i:end]
            out.append(_blank(chunk))
            line += chunk.count("\n")
            i = end
            continue
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and sql.startswith("''", j):
                    j += 2
                    continue
                if sql[j] == "'":
                    break
                j += 1
            chunk = sql[i : j + 1]
            out.append("'" + _blank(chunk[1:-1]) + "'" if len(chunk) > 1 else chunk)
            line += chunk.count("\n")
            started = True
            i = j + 1
            continue
        if ch == "$":
            tag = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if tag:
                delimiter = tag.group(0)
                end = sql.find(delimiter, i + len(delimiter))
                end = n if end == -1 else end
                body = sql[i + len(delimiter) : end]
                bodies.append(body)
                out.append(delimiter + _blank(body) + delimiter)
                line += body.count("\n")
                started = True
                i = end + len(delimiter)
                continue
        if ch == ";":
            text = "".join(out)
            if text.strip():
                yield start_line, text, bodies
            out, bodies, started = [], [], False
            i += 1
            continue
        if ch == "\n":
            line += 1
        elif not started and not ch.isspace():
            started = True
            start_line = line
        out.append(ch)
        i += 1
    text = "".join(out)
    if text.strip():
        yield start_line, text, bodies


def statements(sql: str) -> list[_Statement]:
    result: list[_Statement] = []
    for line, text, bodies in _scan(sql):
        head = re.sub(r"\s+", " ", text).strip().upper()
        if head.startswith("DO ") or head == "DO":
            # A DO block runs at migration time: lint what it executes, at
            # the line it executes from. Its string literals stay blank.
            for body in bodies:
                offset = line
                for inner_line, inner, _ in _scan(body):
                    result.append(_Statement(offset + inner_line - 1, inner, ()))
            continue
        result.append(_Statement(line, text, tuple(bodies)))
    return result


# --- rules --------------------------------------------------------------------


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _name(identifier: str) -> str:
    """Unqualified, unquoted, lower-case: how a recreation is recognised."""

    return identifier.split(".")[-1].strip('"').lower()


def _names(fragment: str) -> list[str]:
    """The object names a DROP lists, without CASCADE / RESTRICT."""

    return [
        _name(part)
        for part in re.findall(_IDENT, fragment)
        if part.upper() not in ("CASCADE", "RESTRICT")
    ]


def _split_actions(body: str) -> list[str]:
    """ALTER TABLE actions, split at commas outside parentheses."""

    actions, depth, current = [], 0, []
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            actions.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    tail = "".join(current).strip()
    if tail:
        actions.append(tail)
    return actions


def _alter_table_findings(text: str) -> Iterator[str]:
    match = re.search(
        rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_IDENT}\s+(?P<body>.*)$",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return
    for action in _split_actions(match.group("body")):
        upper = action.upper()
        if re.match(r"DROP\s+CONSTRAINT\b", upper):
            yield "drop-constraint"
        elif re.match(r"DROP\b", upper):
            yield "drop-column"
        elif re.match(r"RENAME\b", upper):
            yield "rename"
        elif re.match(r"DETACH\s+PARTITION\b", upper):
            yield "detach-partition"
        elif re.match(r"ALTER\b", upper):
            # ALTER [COLUMN] <name> <what>: judged on <what>, so a column that
            # happens to be called "type" is not a type change.
            column = re.match(
                rf"ALTER\s+(?:COLUMN\s+)?{_IDENT}\s+(?P<what>.*)$",
                action,
                re.IGNORECASE | re.DOTALL,
            )
            what = column.group("what").upper() if column else ""
            if re.match(r"(SET\s+DATA\s+)?TYPE\b", what):
                yield "alter-column-type"
            elif re.match(r"SET\s+NOT\s+NULL\b", what):
                yield "set-not-null"
        elif re.match(r"ADD\b", upper) and not re.match(
            r"ADD\s+(CONSTRAINT|PRIMARY|UNIQUE|FOREIGN|CHECK|EXCLUDE)\b", upper
        ):
            if (
                re.search(r"\bNOT\s+NULL\b", upper)
                and not re.search(r"\bDEFAULT\b", upper)
                and not re.search(r"\bGENERATED\b", upper)
            ):
                yield "add-column-not-null-without-default"


def _created(statements_: Iterable[_Statement], kind: str) -> list[tuple[int, str]]:
    """``(statement index, name)`` for every CREATE of ``kind`` in the file.

    By index, not line: two statements can share a line, and a CREATE before
    the DROP is dropped by it, not a recreation."""

    if kind == "INDEX":
        pattern = (
            rf"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?"
            rf"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{_IDENT})"
        )
    else:
        kind_re = kind.replace(" ", r"\s+")
        pattern = (
            rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP\s+|TEMPORARY\s+)?{kind_re}\s+"
            rf"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{_IDENT})"
        )
    found = []
    for index, statement in enumerate(statements_):
        for match in re.finditer(pattern, statement.text, re.IGNORECASE):
            found.append((index, _name(match.group("name"))))
    return found


def _set_columns(set_clause: str) -> list[str]:
    """The columns an UPDATE's SET clause assigns, ``(a, b) = ...`` included."""

    columns: list[str] = []
    for assignment in _split_actions(set_clause):
        target = assignment.split("=", 1)[0]
        columns.extend(_name(part) for part in re.findall(_IDENT, target))
    return columns


def lint_sql(sql: str) -> list[Finding]:
    parsed = statements(sql)
    findings: list[Finding] = []
    # ponytail: by column name, not table: a backfill of a new column passes even
    # if another table has an old column of that name. Qualify when it bites.
    added: set[str] = set()
    created_cache: dict[str, list[tuple[int, str]]] = {}

    def recreated(kind: str, name: str, after: int) -> bool:
        created = created_cache.setdefault(kind, _created(parsed, kind))
        return any(index > after and made == name for index, made in created)

    for position, statement in enumerate(parsed):
        text = statement.text
        flat = _norm(text)
        summary = flat if len(flat) <= 120 else flat[:117] + "..."
        hits: list[str] = []
        upper = flat.upper()

        if re.search(r"\bDROP\s+TABLE\b", flat, re.I):
            hits.append("drop-table")
        for match in re.finditer(
            r"\bDROP\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+EXISTS\s+)?(?P<names>[^;]*)",
            flat,
            re.I,
        ):
            for name in _names(match.group("names")):
                if not recreated("INDEX", name, position):
                    hits.append("drop-index")
        for kind in _DROP_OBJECT_KINDS:
            kind_re = kind.replace(" ", r"\s+")
            for match in re.finditer(
                rf"\bDROP\s+{kind_re}\s+(?:IF\s+EXISTS\s+)?(?P<name>{_IDENT})",
                flat,
                re.I,
            ):
                # "DROP VIEW" never matches "DROP MATERIALIZED VIEW": DROP has
                # to be followed by the kind directly.
                if not recreated(kind, _name(match.group("name")), position):
                    hits.append("drop-object")
        type_match = re.search(
            rf"\bALTER\s+TYPE\s+{_IDENT}\s+(?P<action>.*)$", flat, re.I | re.S
        )
        if re.search(r"\bALTER\s+TABLE\b", upper):
            hits.extend(_alter_table_findings(flat))
        elif type_match:
            action = type_match.group("action").upper()
            if action.startswith("RENAME"):
                hits.append("rename")
            elif not action.startswith(("ADD VALUE", "OWNER TO")):
                hits.append("alter-type")
        elif re.search(
            r"\bALTER\s+(?:INDEX|VIEW|MATERIALIZED\s+VIEW|SEQUENCE|SCHEMA|FUNCTION|"
            r"PROCEDURE|TRIGGER|POLICY|DOMAIN)\b.*\bRENAME\b",
            upper,
        ):
            hits.append("rename")
        if re.search(r"\bTRUNCATE\b", upper):
            hits.append("truncate")
        if re.search(r"\bDELETE\s+FROM\b", upper):
            hits.append("delete-rows")
        update = re.search(
            rf"\bUPDATE\s+(?:ONLY\s+)?{_IDENT}(?:\s+(?:AS\s+)?(?!SET\b)\w+)?\s+SET\s+"
            r"(?P<set>.*?)(?:\bFROM\b|\bWHERE\b|\bRETURNING\b|$)",
            flat,
            re.I | re.S,
        )
        if update and not set(_set_columns(update.group("set"))) <= added:
            hits.append("update-rows")
        if re.search(
            r"\bINSERT\s+OR\s+REPLACE\b|\bREPLACE\s+INTO\b|\bDO\s+UPDATE\b", upper
        ):
            hits.append("replace-rows")
        if re.search(r"\bALTER\s+TABLE\b", upper):
            added.update(
                _name(m.group("name"))
                for m in re.finditer(
                    rf"\bADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{_IDENT})",
                    flat,
                    re.I,
                )
            )

        for rule in hits:
            findings.append(Finding(rule, statement.line, summary))
    return findings


def declared_rules(sql: str) -> frozenset[str]:
    rules: set[str] = set()
    for match in _DECLARATION.finditer(sql):
        for rule in match.group("rules").split(","):
            rules.add(rule.strip().lower())
    return frozenset(rules)


# --- trees, baseline, comparison ----------------------------------------------


def migration_files(root: Path) -> list[tuple[str, Path]]:
    """``(id, path)`` for every migration under a source tree root."""

    found: list[tuple[str, Path]] = []
    for prefix, relative in TREES.items():
        tree = root / relative
        if not tree.is_dir():
            continue
        for path in sorted(tree.rglob("*.sql")):
            found.append((f"{prefix}/{path.relative_to(tree).as_posix()}", path))
    return found


def lint_tree(root: Path) -> list[Migration]:
    migrations = []
    for migration_id, path in migration_files(root):
        sql = path.read_text(encoding="utf-8")
        migrations.append(
            Migration(
                id=migration_id,
                path=path,
                findings=lint_sql(sql),
                declared=declared_rules(sql),
            )
        )
    return migrations


def load_baseline(path: Path) -> dict[str, frozenset[str]]:
    entries: dict[str, frozenset[str]] = {}
    if not path.is_file():
        return entries
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        migration_id, _, rules = line.partition(" ")
        entries[migration_id] = frozenset(
            rule.strip() for rule in rules.split(",") if rule.strip()
        )
    return entries


def check(root: Path, baseline_path: Path) -> list[str]:
    """Every problem that should fail CI, as one message each."""

    problems: list[str] = []
    baseline = load_baseline(baseline_path)
    migrations = lint_tree(root)
    known = {migration.id for migration in migrations}
    for migration_id, rules in baseline.items():
        unknown = sorted(rules - set(RULES))
        if unknown:
            problems.append(
                f"{baseline_path.name}: {migration_id}: unknown rule(s) {unknown}"
            )
        if migration_id not in known:
            problems.append(f"{baseline_path.name}: {migration_id} does not exist")
    for migration in migrations:
        unknown = sorted(migration.declared - set(RULES))
        if unknown:
            problems.append(
                f"{migration.id}: declares unknown rule(s) {unknown}; "
                f"known: {', '.join(sorted(RULES))}"
            )
        accepted = migration.declared | baseline.get(migration.id, frozenset())
        for finding in migration.findings:
            if finding.rule not in accepted:
                problems.append(
                    f"{migration.id} {finding.describe()}\n"
                    f"    {RULES[finding.rule]}. Split it expand-and-contract "
                    "(docs/DEPLOY.md), or declare it in the file's header:\n"
                    f"    -- migration-lint: destructive {finding.rule} -- <why>"
                )
        stale = baseline.get(migration.id, frozenset()) - set(migration.rules)
        if stale:
            problems.append(
                f"{baseline_path.name}: {migration.id} lists {sorted(stale)}, "
                "which the migration no longer trips"
            )
    return problems


def report(root: Path) -> dict[str, object]:
    """The inventory release.sh writes into the manifest as ``migrations``."""

    migrations = lint_tree(root)
    return {
        "files": {
            m.id: hashlib.sha256(m.path.read_bytes()).hexdigest() for m in migrations
        },
        "destructive": {m.id: m.rules for m in migrations if m.destructive},
    }


def _release_inventory(release: Path) -> dict[str, object] | None:
    """A release's migrations: from its manifest, else from its source tree.

    ``None`` when neither says. Releases built before the manifest carried
    ``migrations`` still have ``source/``, which is the same answer.
    """

    manifest = release / "release-manifest.json"
    if manifest.is_file():
        try:
            recorded = json.loads(manifest.read_text(encoding="utf-8")).get(
                "migrations"
            )
        except (OSError, ValueError):
            recorded = None
        if isinstance(recorded, dict) and isinstance(recorded.get("files"), dict):
            return recorded
    source = release / "source"
    if source.is_dir():
        return report(source)
    return None


def compare(candidate: Path, live: Path | None) -> dict[str, object]:
    cand = _release_inventory(candidate)
    if cand is None:
        raise SystemExit(f"{candidate}: no manifest inventory and no source tree")
    cand_files = dict(cand["files"])  # type: ignore[arg-type]
    cand_destructive = dict(cand.get("destructive") or {})  # type: ignore[arg-type]
    if live is None or not live.is_dir():
        # Nothing is serving, so there is nothing to roll back to.
        return {
            "live": None,
            "new": sorted(cand_files),
            "new_destructive": {},
            "hold": False,
            "reason": "no serving release",
        }
    live_inventory = _release_inventory(live)
    if live_inventory is None:
        hold = bool(cand_destructive)
        return {
            "live": str(live),
            "new": sorted(cand_files),
            "new_destructive": cand_destructive,
            "hold": hold,
            "reason": "the serving release records no migrations",
        }
    live_files = dict(live_inventory["files"])  # type: ignore[arg-type]
    new = sorted(set(cand_files) - set(live_files))
    new_destructive = {m: cand_destructive[m] for m in new if m in cand_destructive}
    return {
        "live": str(live),
        "new": new,
        "new_destructive": new_destructive,
        "hold": bool(new_destructive),
        "reason": "destructive migrations" if new_destructive else "",
    }


# --- CLI ----------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        prog="migration_lint.py", description="Rollback-safety lint for migrations."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_check = sub.add_parser(
        "check", help="CI gate: every destructive statement declared"
    )
    p_check.add_argument("--root", type=Path, default=repo_root)
    p_check.add_argument("--baseline", type=Path, default=BASELINE)
    p_report = sub.add_parser("report", help="JSON inventory for the release manifest")
    p_report.add_argument("--root", type=Path, default=repo_root)
    p_list = sub.add_parser("list", help="every destructive statement, readable")
    p_list.add_argument("--root", type=Path, default=repo_root)
    p_compare = sub.add_parser(
        "compare", help="what a candidate applies that live has not"
    )
    p_compare.add_argument("--candidate", type=Path, required=True)
    # A string, not a Path: Path("") is ".", which would make an empty value
    # (nothing serving) compare against the current directory.
    p_compare.add_argument("--live", default="")
    p_compare.add_argument(
        "--fail-on-destructive",
        action="store_true",
        help="exit 3 when the deploy must hold the candidate for approval",
    )
    args = parser.parse_args(argv)

    if args.command == "check":
        problems = check(args.root, args.baseline)
        for problem in problems:
            sys.stderr.write(f"FAIL {problem}\n")
        if problems:
            sys.stderr.write(f"{len(problems)} migration lint problem(s)\n")
            return 1
        count = len(migration_files(args.root))
        sys.stdout.write(
            f"ok: {count} migrations, every destructive statement declared\n"
        )
        return 0
    if args.command == "report":
        sys.stdout.write(json.dumps(report(args.root), sort_keys=True) + "\n")
        return 0
    if args.command == "list":
        for migration in lint_tree(args.root):
            for finding in migration.findings:
                sys.stdout.write(f"{migration.id} {finding.describe()}\n")
        return 0
    verdict = compare(args.candidate, Path(args.live) if args.live else None)
    sys.stdout.write(json.dumps(verdict, sort_keys=True) + "\n")
    if args.fail_on_destructive and verdict["hold"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
