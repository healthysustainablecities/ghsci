"""Instantiating a template into a private, user-owned project (§6.4).

Two databases, no cross-database transaction. DuckDB is authoritative and
SQLite is a mirror, so "atomic" is only ever true within one of them, and the
order is what makes a crash survivable:

1. validate the client approved the template that is actually live;
2. insert the project **and its instantiation record** in DuckDB, in one
   transaction, and commit;
3. reconcile the mirror, idempotently;
4. report success only once the mirror verifies — otherwise a retryable 503
   that preserves the authoritative result.

The idempotency record goes in with the project, not after it. Written
afterwards, a crash in between would leave a project no replay can find, and
the client's retry would create a second one — which is exactly the failure
idempotency exists to prevent.

Instantiation **starts no workflow**. Running is a separate, explicit
confirmation.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.api.errors import (
    IdempotencyKeyConflictError,
    MirrorReconciliationError,
    TemplateAlreadyInstantiatedError,
    TemplateChangedError,
    TemplateDeletionInFlightError,
)
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
    ProjectRecord,
    TemplateOrigin,
)
from ghsci.templates import ProjectTemplate


def normalize_project_name(name: str) -> str:
    """Fold a requested name to its comparison form.

    Unicode-normalized and whitespace-collapsed, so ``"Las  Palmas"`` and
    ``"Las Palmas"`` are the same request rather than two — otherwise a
    cosmetic difference in what the client sent would read as a reused key for
    different work and 409.
    """

    return " ".join(unicodedata.normalize("NFC", name).split())


def request_fingerprint(
    *, owner_id: str, template: ProjectTemplate, project_name: str
) -> str:
    """What makes a replay a replay.

    Everything the created project depends on: who asked, which template at
    which version and content, and the name they chose. A second request that
    differs in any of these is different work, and reusing a key for it is a
    409 rather than a silent hand-back of the first project.
    """

    return canonical_digest(
        {
            "owner_id": owner_id,
            "template_id": template.id,
            "template_version": template.version,
            "template_hash": template.config_hash,
            "project_name": normalize_project_name(project_name),
        }
    )


class TemplateInstantiationService:
    """Creates the private project a template describes."""

    def __init__(self, *, backend: Any, control_plane: Any | None) -> None:
        self._backend = backend
        self._control = control_plane

    def instantiate(
        self,
        template: ProjectTemplate,
        *,
        owner_id: str,
        project_name: str,
        idempotency_key: str,
        approved_version: str,
        approved_hash: str,
    ) -> ProjectRecord:
        if (
            template.version != approved_version
            or template.config_hash != approved_hash
        ):
            raise TemplateChangedError(template.id, template.version)

        fingerprint = request_fingerprint(
            owner_id=owner_id, template=template, project_name=project_name
        )
        authoritative: ProjectConfigRepository = self._backend.project_config

        existing = authoritative.find_instantiation(owner_id, idempotency_key)
        if existing is not None:
            if existing.origin.request_fingerprint != fingerprint:
                raise IdempotencyKeyConflictError(
                    f"idempotency key {idempotency_key!r} was already used "
                    "for a different instantiation; use a new key"
                )
            # A replay. The project is already there; the mirror may not be, if
            # the original attempt died between the two.
            self._reconcile_mirror(existing.record, existing.origin, template)
            return existing.record

        # One project per template per owner, checked AFTER the replay lookup so
        # a retry of a request that already succeeded still resolves to its own
        # project instead of being refused by the copy it just created.
        #
        # This is a *check-then-act*, so two simultaneous requests could both
        # pass it. That is survivable and deliberately not locked: the outcome is
        # two projects, which is what today already does, and the next request
        # converges because `find_project_from_template` orders deterministically.
        # A unique index on (owner_id, origin_template_id) would close it, but it
        # cannot be added while databases predating this rule still hold
        # duplicates — this refusal is what stops new ones accruing.
        duplicate = authoritative.find_project_from_template(owner_id, template.id)
        if duplicate is not None:
            raise TemplateAlreadyInstantiatedError(
                template.id, str(duplicate.id), duplicate.name
            )

        # The authoritative tier says this owner has no such project; if the
        # MIRROR still does, a deletion is mid-flight (it drops the mirror row
        # last). Creating now would commit in DuckDB and then fail the mirror's
        # `(owner_id, codename)` index — a real project left behind and an error
        # that reads like corruption. Checking the mirror costs one indexed
        # lookup and is the same condition the insert would have hit.
        #
        # "Mid-flight" has to be VERIFIED, not assumed from the row's presence.
        # A deletion that died before its last step — a crash, a restart, a
        # deploy landing mid-delete — leaves exactly the same evidence as one
        # still running, and nothing afterwards ever removes it. Refusing on the
        # row alone then makes the template permanently uninstantiable behind a
        # message that promises the opposite ("try again in a moment"), which is
        # the state a deployment reached and could not leave.
        #
        # `project_deletion` is the authority on whether one is actually
        # running, so ask it. If it says no, the authoritative tier's answer
        # stands — this owner has no such project — and the mirror row is
        # garbage from the failed attempt, cleared here through the same seam
        # the deletion route uses.
        if self._control is not None:
            lingering = self._control.project_config.find_project_from_template(
                owner_id, template.id
            )
            if lingering is not None:
                if (
                    self._control.project_deletion.active_deletion_for_project(
                        str(lingering.id)
                    )
                    is not None
                ):
                    raise TemplateDeletionInFlightError(template.id)
                self._control.delete_project_records(str(lingering.id))

        origin = TemplateOrigin(
            template_id=template.id,
            template_version=template.version,
            template_hash=template.config_hash,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
        )
        config = template.config.model_dump(mode="json", by_alias=True)
        config["name"] = project_name
        record = authoritative.create_from_template(
            ProjectId(new_row_id()),
            name=project_name,
            codename=template.config.codename,
            config=config,
            owner_id=owner_id,
            origin=origin,
        )
        self._reconcile_mirror(record, origin, template)
        return record

    def _reconcile_mirror(
        self,
        record: ProjectRecord,
        origin: TemplateOrigin,
        template: ProjectTemplate,
    ) -> None:
        """Bring the control plane into line, then verify it.

        The mirror is lazy elsewhere in this system — a project that never ran
        a workflow has no row — but instantiation writes one eagerly, because
        the idempotency index that makes a replay safe has to exist on both
        sides for either to be authoritative about "already done".
        """

        if self._control is None:
            return
        config = template.config.model_dump(mode="json", by_alias=True)
        config["name"] = record.name
        config["codename"] = record.codename
        try:
            self._control.project_config.create_from_template(
                record.id,
                name=record.name,
                codename=record.codename,
                config=config,
                owner_id=record.owner_id or "",
                origin=origin,
            )
        except Exception as exc:
            raise MirrorReconciliationError(str(record.id)) from exc
        # Verify by the idempotency record rather than by project id: that row
        # is the one a replay looks up, so its absence is the failure that
        # actually matters.
        mirrored = self._control.project_config.find_instantiation(
            record.owner_id or "", origin.idempotency_key
        )
        if mirrored is None or mirrored.record.id != record.id:
            raise MirrorReconciliationError(str(record.id))
