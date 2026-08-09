"""Remove the seeded Las Palmas fixture left behind by the pre-template model.

Before templates, the server seeded a shared ``las-palmas-example`` project row
and reconciled it on every boot. That row has no owner, so once authentication
is enforced it 404s for every user — visible to nobody, deletable by nobody, and
still occupying the codename that made the second user's project
``las-palmas-example_2``. This command removes it.

**Offline.** It opens the DuckDB global tier directly and holds the exclusive
lifecycle lock, so the API must be stopped. That lock is also the interlock: API
startup takes a *shared* lifecycle lock and fails outright while this holds the
exclusive one, so the two cannot race. (``boot_id`` does something narrower —
it lets startup tell a claim left by a dead process from a live one's.)

Deletion runs through ``ProjectDeletionService.run_to_completion()``, the same
stage engine the API uses, so a crash mid-removal resumes from the ledger rather
than orphaning the project database and artifacts.

Refuses rather than guesses. The fixture is matched on its **complete registered
identity** — codename AND the frozen config hash — never on codename alone: a
user's own project called ``las-palmas-example`` is not this row, and deleting it
would be unrecoverable. It also refuses a row that has been adopted by an owner
or materially edited, because at that point somebody has made it theirs.

    python -m ghsci.templates.remove_legacy_example --dry-run
    python -m ghsci.templates.remove_legacy_example --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.examples import las_palmas_template

#: The codename the pre-template server seeded. Deliberately a literal rather
#: than a reference to the live template: this identifies a HISTORICAL row, and
#: it must not start naming something else if the template's codename changes.
LEGACY_CODENAME = "las-palmas-example"

#: Exit codes, so an operator's script can branch without parsing prose.
EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_FAILED = 3


def _draft_hash(draft: dict[str, Any] | None) -> str | None:
    if not draft:
        return None
    # Name and codename are identity, not content: a fixture whose *config* is
    # untouched is still the fixture even if someone renamed the display name.
    content = {k: v for k, v in draft.items() if k not in ("name", "codename")}
    return canonical_digest(content)


def _expected_hash() -> str:
    template = las_palmas_template().model_dump(mode="json", by_alias=True)
    content = {k: v for k, v in template.items() if k not in ("name", "codename")}
    return canonical_digest(content)


def plan(backend: Any) -> dict[str, Any]:
    """What the command would do, and why. Machine-readable, no side effects."""

    candidates = [
        record
        for record in backend.project_config.list_projects()
        if record.codename == LEGACY_CODENAME
    ]
    if not candidates:
        return {"action": "none", "reason": "no legacy fixture row present"}
    if len(candidates) > 1:
        # Impossible under the old unique codename, reachable under owner
        # scoping. Refuse: "which one" is not a decision to make silently.
        return {
            "action": "refuse",
            "reason": f"{len(candidates)} rows share the legacy codename",
            "project_ids": [str(record.id) for record in candidates],
        }

    record = candidates[0]
    common = {"project_id": str(record.id), "codename": record.codename}
    if record.owner_id is not None:
        return {
            **common,
            "action": "refuse",
            "reason": "the fixture has been adopted by an owner; it is theirs now",
            "owner_id": record.owner_id,
        }

    actual = _draft_hash(backend.project_config.get_draft(record.id))
    expected = _expected_hash()
    if actual != expected:
        return {
            **common,
            "action": "refuse",
            "reason": "the config has been materially edited; this is no longer "
            "the registered fixture",
            "expected_config_hash": expected,
            "actual_config_hash": actual,
        }
    return {**common, "action": "delete", "reason": "unowned, unedited legacy fixture"}


def _run(apply: bool) -> int:
    from ghsci.api.deletion_service import ProjectDeletionService
    from ghsci.storage.manager import StorageManager

    deployment = DeploymentConfig()
    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    control_plane = manager.open_control_plane()
    try:
        report = plan(backend)
        if report["action"] != "delete" or not apply:
            report["applied"] = False
            print(json.dumps(report, indent=2))
            return EXIT_REFUSED if report["action"] == "refuse" else EXIT_OK

        service = ProjectDeletionService(
            backend=backend,
            control_plane=control_plane,
            # Not a server boot. A stable id keeps a resumed run recognisable as
            # the same operator process rather than a new one each invocation.
            boot_id="offline-remove-legacy-example",
        )
        operation = service.run_to_completion(report["project_id"])
        report["applied"] = operation.stage == "done"
        report["operation_id"] = operation.id
        report["stage"] = operation.stage
        if operation.error_message:
            report["error"] = operation.error_message
        print(json.dumps(report, indent=2))
        return EXIT_OK if report["applied"] else EXIT_FAILED
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.templates.remove_legacy_example",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would happen and exit without changing anything",
    )
    group.add_argument(
        "--apply", action="store_true", help="perform the removal (API must be stopped)"
    )
    args = parser.parse_args(argv)
    # Required rather than defaulted: this is irreversible, and an operator who
    # typed neither flag has not decided yet.
    return _run(apply=bool(args.apply))


if __name__ == "__main__":
    sys.exit(main())
