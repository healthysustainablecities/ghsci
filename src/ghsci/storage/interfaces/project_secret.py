"""A project's sealed secrets (the key a pasted timetable link needs).

Stored apart from the project's configuration, so no draft, export, snapshot or
stored run holds them. The store keeps ciphertexts only: sealing and opening are
the caller's (``ghsci.launch.gtfs_link_keys``, under the deployment's key ring),
and a ciphertext is bound to its project and name, so a row copied elsewhere
does not open.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import ProjectId


class ProjectSecret(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: ProjectId
    name: str
    """What the secret is for, e.g. ``gtfs_link/{feed_id}``."""
    key_version: str
    """The ring key it is sealed under."""
    ciphertext: bytes
    updated_at: datetime


class ProjectSecretRepository(Protocol):
    def get(self, project_id: ProjectId, name: str) -> ProjectSecret | None: ...

    def put(self, secret: ProjectSecret) -> None:
        """Insert, or replace the one with the same project and name."""
        ...

    def names(self, project_id: ProjectId) -> list[str]: ...

    def delete(self, project_id: ProjectId, names: Iterable[str]) -> int: ...

    def delete_for_project(self, project_id: ProjectId) -> int: ...

    def list_all(self) -> list[ProjectSecret]:
        """Every secret, for the start's re-seal and clean-up."""
        ...
