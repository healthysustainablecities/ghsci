"""``ProjectConfigRepository`` port.

Implemented by the SQLite control plane, the only store of projects, drafts
and snapshots in both editions (``projects`` and ``project_config_snapshot``).
The per-project tier returns separate backends via
``StorageManager.open_project_backend``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ConfigSnapshotId, ProjectId

SnapshotSource = Literal["web_form", "yaml_import", "api", "cli"]


class ProjectRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ProjectId
    codename: str
    name: str
    created_at: datetime
    owner_id: str | None = None
    #: Set only on projects created from a template. Optional so the many call
    #: sites that build a record from an identity row alone keep working — a
    #: missing value means "not known here", not "created blank".
    origin_template_id: str | None = None


class SnapshotRerun(BaseModel):
    """The hidden project a saved snapshot is run again in (ADR 0033)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: ProjectRecord
    source_id: ProjectId
    """The project whose snapshot it is."""
    snapshot_id: str
    comparison: str | None = None
    """The comparison this run is for (``<older id>_<newer id>``, ADR 0034), or
    ``None`` when the snapshot is run again for itself."""


class TemplateOrigin(BaseModel):
    """Where an instantiated project came from, and what request made it.

    ``template_hash`` is the template BEFORE personalization: the created
    project's config differs by name and codename, and its own hash is recorded
    when its first snapshot is frozen.

    ``request_fingerprint`` is what separates a genuine replay from a different
    request that happens to reuse an idempotency key. Without it, a client that
    reused a key with a new project name would silently receive the *old*
    project and be told it succeeded.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_id: str
    template_version: str
    template_hash: str
    idempotency_key: str
    request_fingerprint: str


class InstantiatedProject(BaseModel):
    """A project plus the instantiation record that created it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record: ProjectRecord
    origin: TemplateOrigin


class ConfigSnapshot(BaseModel):
    """Immutable, reproducible record of one validated ``ProjectConfig``.

    ``config_json`` carries the raw user intent (suitable for re-edit /
    re-export). ``resolved_sources_json`` carries the resolution-time
    expansion of every ``SourceSelection`` against the catalog
    (default_params merged, metadata frozen). Re-applying an old
    snapshot uses the resolved sources so reports cite the metadata
    that was current *at snapshot time*, even if the bundled preset
    catalog has since been revised upstream.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ConfigSnapshotId
    project_id: ProjectId
    config_version: int = Field(ge=1)
    config_hash: str
    config_json: str
    resolved_sources_json: str
    source: SnapshotSource
    code_version: str
    created_by: str | None = None
    created_at: datetime


# --- Typed errors (per 03_STORAGE_ABSTRACTION.md "Typed errors") -----


class UnknownProjectError(LookupError):
    code = "project_not_found"


class UnknownSnapshotError(LookupError):
    code = "snapshot_not_found"


class ProjectInUseError(RuntimeError):
    """A project cannot be deleted while something is working on it — wiping
    its per-project DB out from under a running worker would corrupt state.
    Maps to HTTP 409 Conflict.

    ``reason`` says *what* is working on it (a named workflow and phase, or the
    lease holder's PID). It is optional and additive: ``str(exc)`` is still the
    project id, which is what every existing raise site passes and what the HTTP
    handler reads, so carrying a reason costs no call-site churn.
    """

    code = "project_in_use"

    def __init__(self, project_id: str, reason: str = "") -> None:
        super().__init__(project_id)
        self.reason = reason


class SharedTablesBusyError(ProjectInUseError):
    """Another project's open write holds tables every project shares, and the
    wait for it ran out. Nothing of this project is running, so there is nothing
    to cancel: the same request succeeds once that write ends."""

    def __init__(self, project_id: str) -> None:
        super().__init__(project_id, "another project's data is being written")


# --- Protocol --------------------------------------------------------


class ProjectConfigRepository(Protocol):
    """Project identity + drafts, and immutable config snapshots."""

    def create_snapshot(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        """Snapshot ``config`` for reproducible execution.

        Raises ``UnknownProjectError`` if ``project_id`` has no
        registered project. Re-issuing the same config produces the
        same row idempotently (returned, not raised).
        """

    def get_project(self, project_id: ProjectId) -> ProjectRecord:
        """Fetch one project row. Raises ``UnknownProjectError`` if
        absent. The 404 surface for project-scoped read endpoints
        that don't otherwise touch the project_config repo — without
        this, an unknown project_id silently opens a fresh per-project
        backend on first call."""
        ...

    def list_projects(self) -> list[ProjectRecord]:
        """All projects, newest-first. Used by admin surfaces and the
        legacy (``disabled``-mode) selector."""
        ...

    def list_projects_for_owner(self, owner_id: str) -> list[ProjectRecord]:
        """Projects owned by ``owner_id``, newest-first — the enforced-mode
        selector (21_MULTI_USER.md §5.1). Owner scoping is in the query so a
        caller's list can never contain another user's rows."""
        ...

    def adopt_unowned_projects(
        self, owner_id: str, *, except_codenames: frozenset[str]
    ) -> int:
        """Assign every ``owner_id IS NULL`` project to ``owner_id``, except rows
        whose codename is in ``except_codenames``; return the count. The cutover
        backfill (§7.1) — run once, on the box, after the first administrator is
        confirmed. Not a migration (a migration would freeze a user id that does
        not exist when it runs into a checksum).

        The exception is the built-in example fixtures, unowned by design
        (§6.4). The administrator already owns a copy with the same codename,
        so adopting the fixture as well would break the per-owner codename key
        and roll the whole adoption back."""
        ...

    def delete_project_if_present(self, project_id: ProjectId) -> bool:
        """Delete the project's control-plane rows: the ``projects`` identity
        row and its ``project_config_snapshot`` rows. Does **not** touch the
        per-project DB/filesystem (the ``Backend`` orchestrates those).

        An absent project is success, not a 404: every stage of a resumable
        deletion must re-run cleanly, and the authoritative row is the first
        thing removed, so on a retry "already gone" is the normal case.
        Returns whether a row was actually removed."""
        ...

    def transfer_owner_and_draft(
        self,
        project_id: ProjectId,
        *,
        owner_id: str,
        config: dict[str, object],
    ) -> None:
        """Atomically publish ownership and rewritten upload paths.

        Transfer cannot save the destination paths and then update ``owner_id``
        as two writes: a destination-codename conflict on the second statement
        would leave the source owner's project pointing outside its sandbox.
        Implementations update both columns in one transaction and raise
        ``UnknownProjectError`` for an absent project.
        """

        ...

    def create_from_template(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        owner_id: str,
        origin: TemplateOrigin,
    ) -> ProjectRecord:
        """Create a project and its instantiation record as ONE unit.

        Not `save_draft` followed by an update: a crash between the two would
        leave a project no replay can find, so the client's retry would create
        a second one. Owner is required — instantiation is authenticated, and
        an unowned project is invisible to everyone.

        Raises ``codename_conflict`` if this owner already holds ``codename``.
        """
        ...

    def find_instantiation(
        self, owner_id: str, idempotency_key: str
    ) -> InstantiatedProject | None:
        """The project a previous instantiation created under this key, if any.

        The caller compares fingerprints: equal means replay (return the same
        project), different means the key was reused for different work (409).
        """
        ...

    def find_project_from_template(
        self, owner_id: str, template_id: str
    ) -> ProjectRecord | None:
        """This owner's existing project from ``template_id``, if they have one.

        Distinct from ``find_instantiation``, which answers "is this REQUEST a
        replay" and is keyed on an idempotency key the client mints fresh each
        time. This answers "does this owner already have one of these", which no
        client-supplied value can express.

        Owner-scoped, so it can never reveal that somebody else instantiated the
        same template. If several exist (rows predating the one-per-owner rule),
        the OLDEST is returned — that is the one whose work the user is most
        likely to have continued.
        """
        ...

    def save_draft(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        create_if_absent: bool = False,
        owner_id: str | None = None,
        replaces: str | None = None,
    ) -> ProjectRecord:
        """Save the project's **work-in-progress draft** config.

        ``owner_id`` is stamped on INSERT only (21_MULTI_USER.md §5.1) and
        never rewritten by a later autosave. The route passes the
        authenticated user in enforced mode (so a create can never mint an
        unowned project) and ``None`` in ``disabled`` mode (legacy).

        The draft is **permissive**: ``config`` is
        an arbitrary, possibly-incomplete JSON object stored verbatim
        as ``projects.draft_config_json``. This is the incremental
        authoring path — sections are filled over time and the config
        only needs to be complete at apply. ``name``/``codename`` keep
        the ``projects`` identity row in sync so the selector lists a
        live label.

        ``create_if_absent`` gates the INSERT, and defaults to **False**
        so that saving is update-only unless the caller is explicitly
        creating. This was an unconditional upsert, which made every
        writer able to conjure a project from any id: a draft save
        against a deleted project silently RESURRECTED it under the
        blank default name, so a stale resume pointer or an autosave in
        a tab left open across a delete brought back an "Untitled
        project". Creation is an intent, not a fallback — only the
        create path passes True; autosave and adopt-existing must not,
        and get ``NotFoundError`` when the row is gone.

        ``replaces`` is the ``canonical_digest`` of the draft the caller read:
        a stored draft that is neither that one nor already ``config`` (a retry
        whose first answer was lost) raises ``DraftChangedError``. ``None``
        replaces whatever is stored."""
        ...

    def create_rerun(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        owner_id: str | None,
        source_id: ProjectId,
        snapshot_id: str,
        comparison: str | None = None,
    ) -> ProjectRecord:
        """Create the hidden project a snapshot of ``source_id`` is run again in.
        Raises ``ProjectInUseError`` while another is, other than the second run of
        the same ``comparison``."""

    def list_reruns(self) -> list[SnapshotRerun]:
        """The hidden projects whose deletion nobody has asked for yet."""

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        """The stored draft config object, or ``None`` when the
        project is unknown or has no draft yet. Callers treat ``None``
        as "nothing to hydrate" (fall back to defaults)."""
        ...

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        """Fetch one snapshot. Raises ``UnknownSnapshotError`` if absent."""

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        """Newest-first list of snapshots for ``project_id``."""
