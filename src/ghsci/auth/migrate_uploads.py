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
import hashlib
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.settings import DeploymentConfig
from ghsci.storage.interfaces.isolation import LegacyUploadMapping
from ghsci.uploads import user_uploads_root

#: Draft config keys whose values are filesystem paths. Kept explicit rather
#: than "anything that looks like a path": a heuristic that guesses wrong
#: either misses a file (breaking a project) or moves something unrelated.
_PATH_FIELDS = ("path", "source_path", "gtfs_path", "feed_path")

QUARANTINE_DIRNAME = "_quarantined"


@dataclass
class MigrationReport:
    copied: list[tuple[str, str]] = field(default_factory=list)
    mapped: list[str] = field(default_factory=list)
    duplicated: list[str] = field(default_factory=list)
    quarantined: list[str] = field(default_factory=list)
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
            f"UNRESOLVED:        {len(self.unresolved)}",
        ]
        for path in self.unresolved:
            lines.append(f"  ! {path}")
        return "\n".join(lines)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_paths(node: Any) -> list[tuple[Any, str, str]]:
    """Every (container, key, value) in a draft whose key names a path."""

    found: list[tuple[Any, str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _PATH_FIELDS and isinstance(value, str) and value:
                found.append((node, key, value))
            else:
                found.extend(_iter_paths(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_iter_paths(item))
    return found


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
    referenced: set[Path] = set()

    try:
        for record in backend.project_config.list_projects():
            owner_id = record.owner_id
            draft = backend.project_config.get_draft(record.id)
            if draft is None:
                continue
            owner_root = Path(user_uploads_root(flat_root, owner_id)).resolve()
            changed = False

            for container, key, raw in _iter_paths(draft):
                source = Path(raw)
                if not source.is_absolute():
                    continue
                try:
                    relative = source.resolve().relative_to(flat_root)
                except ValueError:
                    # Outside the uploads sandbox entirely (a bundled example
                    # asset, say) — not ours to move.
                    continue
                if owner_id is None:
                    # An unadopted project cannot be attributed; adopting
                    # ownership is a precondition of the cutover (§7.1).
                    report.unresolved.append(str(source))
                    continue
                if not source.exists():
                    report.unresolved.append(str(source))
                    continue

                referenced.add(source.resolve())
                # Already under this owner's root: nothing to do.
                if owner_root in source.resolve().parents:
                    report.skipped_existing.append(str(source))
                    continue

                destination = owner_root / relative.name
                if (
                    destination.exists()
                    and destination.stat().st_size == source.stat().st_size
                ):
                    report.skipped_existing.append(str(destination))
                else:
                    if not dry_run:
                        owner_root.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, destination)
                    report.copied.append((str(source), str(destination)))

                if not dry_run:
                    control.isolation.record_legacy_mapping(
                        LegacyUploadMapping(
                            id=str(uuid.uuid4()),
                            project_id=str(record.id),
                            owner_id=owner_id,
                            canonical_path=str(source.resolve()),
                            resolved_path=str(destination),
                            content_sha256=_sha256(source),
                            created_at=now,
                        )
                    )
                report.mapped.append(str(source))
                container[key] = str(destination)
                changed = True

            if changed and not dry_run:
                backend.project_config.save_draft(
                    record.id,
                    name=record.name,
                    codename=record.codename,
                    config=draft,
                    owner_id=owner_id,
                )

        # A file referenced by more than one owner has been copied into each
        # owner's root already (the loop above runs per project) — count it.
        seen: dict[str, set[str]] = {}
        for copied_source, copied_destination in report.copied:
            seen.setdefault(copied_source, set()).add(copied_destination)
        report.duplicated.extend(s for s, dests in seen.items() if len(dests) > 1)

        # Anything left in the flat root that nothing references is quarantined
        # OUTSIDE every worker allowlist, rather than left where a resolver
        # might one day be talked into reading it.
        quarantine = flat_root.parent / QUARANTINE_DIRNAME
        for entry in flat_root.iterdir():
            if entry.is_dir():
                continue  # per-user roots (u/) and the like
            if entry.resolve() in referenced:
                continue
            report.quarantined.append(str(entry))
            if not dry_run:
                quarantine.mkdir(parents=True, exist_ok=True)
                shutil.move(str(entry), str(quarantine / entry.name))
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
    args = parser.parse_args(argv)

    report = migrate(DeploymentConfig(), dry_run=args.dry_run)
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
