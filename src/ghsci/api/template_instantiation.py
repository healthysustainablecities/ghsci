"""Instantiating a template into a private, user-owned project (§6.4).

1. validate the client approved the template that is actually live;
2. insert the project **and its instantiation record** in the control plane,
   in one transaction, and commit;
3. ensure the project's anchor (spec D3) — after the commit, and again on a
   replay, so a crash between the two heals on the client's retry.

The idempotency record goes in with the project, not after it. Written
afterwards, a crash in between would leave a project no replay can find, and
the client's retry would create a second one — which is exactly the failure
idempotency exists to prevent.

Instantiation **starts no workflow**. Running is a separate, explicit
confirmation.
"""

from __future__ import annotations

import unicodedata

from ghsci._hashing import canonical_digest
from ghsci.api.errors import (
    IdempotencyKeyConflictError,
    TemplateAlreadyInstantiatedError,
    TemplateChangedError,
)
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.project_anchor import ProjectAnchor
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
    ProjectInUseError,
    ProjectRecord,
    TemplateOrigin,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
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

    def __init__(
        self, *, control_plane: SqliteControlPlane, anchor: ProjectAnchor
    ) -> None:
        self._control = control_plane
        self._anchor = anchor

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
        projects: ProjectConfigRepository = self._control.project_config

        # Unfiltered: the key stays bound to its project while that project is
        # being deleted (spec D4), which can then be neither returned nor
        # created again under the same key.
        existing = self._control.project_config.find_instantiation(
            owner_id, idempotency_key, visible=False
        )
        if existing is not None:
            # The fingerprint first: a key reused for different work is a
            # conflict whatever state its project is in.
            if existing.origin.request_fingerprint != fingerprint:
                raise IdempotencyKeyConflictError(
                    f"idempotency key {idempotency_key!r} was already used "
                    "for a different instantiation; use a new key"
                )
            if self._control.project_deletion.active_deletion_for_project(
                str(existing.record.id)
            ):
                raise ProjectInUseError(
                    str(existing.record.id),
                    reason="the project this idempotency key created is being deleted",
                )
            # A replay. The project is already there; its anchor may not be, if
            # the original attempt died between the two (spec D3).
            self._anchor.ensure(existing.record)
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
        # A project whose deletion is active is invisible here (spec D4), so
        # instantiating again while it is deleted creates a fresh project.
        duplicate = projects.find_project_from_template(owner_id, template.id)
        if duplicate is not None:
            raise TemplateAlreadyInstantiatedError(
                template.id, str(duplicate.id), duplicate.name
            )

        origin = TemplateOrigin(
            template_id=template.id,
            template_version=template.version,
            template_hash=template.config_hash,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
        )
        config = template.config.model_dump(mode="json", by_alias=True)
        config["name"] = project_name
        record = projects.create_from_template(
            ProjectId(new_row_id()),
            name=project_name,
            codename=template.config.codename,
            config=config,
            owner_id=owner_id,
            origin=origin,
        )
        self._anchor.ensure(record)
        return record
