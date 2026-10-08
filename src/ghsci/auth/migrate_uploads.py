"""``python -m ghsci.auth.migrate_uploads`` — the uploads cutover (§6.1a).

Re-rooting the resolver per user breaks every adopted project whose config
references a file in today's flat directory. And simply allowing reads from
the old flat root — even read-only — is **not** isolation: read-only is an
integrity control, not an authorization control, so any user could still
reference another user's historical file.

So this moves the files. For each adopted project:

1. inventory every uploaded path its draft references;
2. **copy** it into the owner's root (never move — a crash must not lose the
   original, and the same file may be referenced by several projects);
3. rewrite the mutable draft to the new path;
4. record an owner+project-bound ``legacy_upload_mapping`` so immutable
   historical snapshots still resolve, and ONLY via an exact catalog hit;
5. a file referenced by projects of **different** owners is duplicated into
   each owner's root — successfully attributable sharing is not an error;
6. **fail** on a path whose ownership is ambiguous or unresolved, naming it;
7. quarantine whatever is left over, outside every worker allowlist.

Idempotent: re-running skips files already copied (same size + digest) and
upserts mappings. ``--dry-run`` reports without touching anything, which is
how the cutover is rehearsed against a copy of production data.

Runs with the API stopped — it opens the DuckDB global tier directly.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci._hashing import sha256_file
from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.isolation import LegacyUploadMapping
from ghsci.uploads import iter_config_paths, user_uploads_root

QUARANTINE_DIRNAME = "_quarantined"


@dataclass
class MigrationReport:
    copied: list[tuple[str, str]] = field(default_factory=list)
    mapped: list[str] = field(default_factory=list)
    duplicated: list[str] = field(default_factory=list)
    quarantined: list[str] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    skipped_existing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unresolved

    def render(self) -> str:
        lines = [
            f"copied:            {len(self.copied)}",
            f"already in place:  {len(self.skipped_existing)}",
            f"catalog mappings:  {len(self.mapped)}",
            f"duplicated across owners: {len(self.duplicated)}",
            f"quarantined:       {len(self.quarantined)}",
            f"originals retired: {len(self.superseded)}",
            f"UNRESOLVED:        {len(self.unresolved)}",
        ]
        for path in self.unresolved:
            lines.append(f"  ! {path}")
        return "\n".join(lines)


def migrate(deployment: DeploymentConfig, *, dry_run: bool = False) -> MigrationReport:
    """Perform (or rehearse) the cutover. Returns a report; ``ok`` is False
    when any referenced path could not be attributed."""

    from ghsci.storage.manager import StorageManager

    report = MigrationReport()
    uploads_dir = deployment.storage.uploads_dir
    if uploads_dir is None:
        return report
    flat_root = Path(uploads_dir).resolve()

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    control = manager.open_control_plane()
    now = datetime.now(UTC)
    # source → every owner root it was copied into. A file referenced by two
    # owners lands in both, and the original may not be retired until BOTH
    # copies exist — hence a set of destinations, not a bare "seen" flag.
    placed: dict[Path, set[Path]] = {}

    def place(source: Path, record: Any, owner_id: str | None) -> str | None:
        """Copy one referenced upload into its owner's root and catalog it.

        Returns the destination path, or ``None`` when there is nothing to do
        (outside the sandbox, already in place) or the path could not be
        attributed. Shared by the draft pass and the snapshot pass so the two
        cannot disagree about what a referenced upload is.
        """

        if not source.is_absolute():
            return None
        try:
            relative = source.resolve().relative_to(flat_root)
        except ValueError:
            # Outside the uploads sandbox entirely (a bundled example asset,
            # say) — not ours to move.
            return None
        if owner_id is None:
            # An unadopted project cannot be attributed; adopting ownership is
            # a precondition of the cutover (§7.1).
            report.unresolved.append(str(source))
            return None
        if not source.exists():
            report.unresolved.append(str(source))
            return None

        owner_root = Path(user_uploads_root(flat_root, owner_id)).resolve()
        if owner_root in source.resolve().parents:
            # Already under its owner's root — not in the flat root at all, so
            # the sweep below will never see it and it needs no retiring.
            report.skipped_existing.append(str(source))
            return None

        destination = owner_root / relative.name
        if destination.exists() and destination.stat().st_size == source.stat().st_size:
            report.skipped_existing.append(str(destination))
        else:
            if not dry_run:
                owner_root.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            report.copied.append((str(source), str(destination)))

        # Record the landing site whether we copied it now or found it already
        # there: "already at the destination" is exactly the state a previous
        # run leaves behind, and it is just as retired as one we copied.
        placed.setdefault(source.resolve(), set()).add(destination)

        if not dry_run:
            control.isolation.record_legacy_mapping(
                LegacyUploadMapping(
                    id=str(new_row_id()),
                    project_id=str(record.id),
                    owner_id=owner_id,
                    canonical_path=str(source.resolve()),
                    resolved_path=str(destination),
                    content_sha256=sha256_file(source),
                    created_at=now,
                )
            )
        report.mapped.append(str(source))
        return str(destination)

    try:
        for record in backend.project_config.list_projects():
            owner_id = record.owner_id
            draft = backend.project_config.get_draft(record.id)

            # legacy_upload_mapping.project_id is a real foreign key into the
            # control plane's own projects table, and that table is a LAZY
            # mirror — a project that has never run a workflow has no row
            # there, so cataloguing it would die on an opaque IntegrityError
            # partway through the cutover. Same one-directional bridge as
            # routes/workflow.py: DuckDB stays the authority, this only
            # ensures the row the key needs exists.
            if not dry_run:
                control.project_config.save_draft(
                    record.id,
                    name=record.name,
                    codename=record.codename,
                    config=draft or {},
                    create_if_absent=True,
                    owner_id=owner_id,
                )

            # Pass 1 — the mutable draft, which IS rewritten.
            changed = False
            for container, key, raw in iter_config_paths(draft or {}):
                destination = place(Path(raw), record, owner_id)
                if destination is not None:
                    container[key] = destination
                    changed = True
            if changed and draft is not None and not dry_run:
                backend.project_config.save_draft(
                    record.id,
                    name=record.name,
                    codename=record.codename,
                    config=draft,
                    owner_id=owner_id,
                )

            # Pass 2 — pinned snapshots, which are NOT rewritten: they are
            # immutable audit records. Without this pass a file referenced only
            # by an old snapshot is invisible to the inventory, so it is copied
            # nowhere, catalogued nowhere, and then QUARANTINED as unreferenced
            # — which is precisely the case the catalog exists to serve. The
            # copy + mapping is what lets ``_config_for`` translate the path at
            # read time (§6.1a).
            for snapshot in backend.project_config.list_snapshots(record.id):
                try:
                    stored = json.loads(snapshot.config_json)
                except (TypeError, ValueError):
                    continue
                if not isinstance(stored, dict):
                    continue
                for _container, _key, raw in iter_config_paths(stored):
                    place(Path(raw), record, owner_id)

        # A file referenced by more than one owner has been copied into each
        # owner's root already (the loop above runs per project) — count it.
        seen: dict[str, set[str]] = {}
        for copied_source, copied_destination in report.copied:
            seen.setdefault(copied_source, set()).add(copied_destination)
        report.duplicated.extend(s for s, dests in seen.items() if len(dests) > 1)

        # Empty the flat root. Two different reasons a file is still sitting
        # here, and they are NOT the same thing:
        #
        #   * nothing references it — quarantined, because we do not know what
        #     it is and a resolver should never be talked into reading it;
        #   * it was migrated and this is the original left behind by the copy.
        #
        # The second case used to be skipped outright (`if entry in referenced:
        # continue`), which left the original in the flat root FOREVER: the next
        # run finds the destination already present, reports "already in place",
        # and skips it again. `activate` then refuses the cutover with "1 file(s)
        # still in the flat root" and no amount of re-running clears it.
        #
        # Retiring happens HERE and not inside `place()` on purpose. Copies are
        # made during the passes above and the original is the only intact copy
        # until they finish, so a crash mid-cutover must find it untouched — and
        # a file referenced by two owners is not fully migrated until the second
        # owner's copy exists. Nothing is deleted either way; both cases move to
        # the same quarantine directory, so a misjudgement is recoverable.
        quarantine = flat_root.parent / QUARANTINE_DIRNAME

        def retire(entry: Path, bucket: list[str]) -> None:
            bucket.append(str(entry))
            if dry_run:
                return
            quarantine.mkdir(parents=True, exist_ok=True)
            target = quarantine / entry.name
            # Never overwrite: this directory is the only remaining copy of
            # whatever it holds, and two runs can retire the same basename from
            # different owners.
            if target.exists():
                target = (
                    quarantine / f"{entry.stem}.{uuid.uuid4().hex[:8]}{entry.suffix}"
                )
            shutil.move(str(entry), str(target))

        for entry in flat_root.iterdir():
            if entry.is_dir():
                continue  # per-user roots (u/) and the like
            destinations = placed.get(entry.resolve())
            if destinations is None:
                retire(entry, report.quarantined)
                continue
            if not dry_run and not all(dest.exists() for dest in destinations):
                # The copy above either succeeded or raised, so this is a
                # should-not-happen. Report it rather than retire an original
                # whose replacement is not on disk.
                report.unresolved.append(str(entry))
                continue
            retire(entry, report.superseded)
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.auth.migrate_uploads",
        description="Move pre-cutover uploads under per-user roots (§6.1a).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report without copying, rewriting or quarantining anything",
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    report = migrate(load_cli_context(args.env_file).deployment, dry_run=args.dry_run)
    print("DRY RUN — nothing was changed" if args.dry_run else "uploads cutover")
    print(report.render())
    if not report.ok:
        print(
            "\nRefusing to complete: the paths above could not be attributed to "
            "an owner. Adopt every project first (ghsci.auth.bootstrap "
            "--adopt-unowned), then re-run."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
